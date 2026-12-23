import threading
import time

from fiscalberry.common.ComandosHandler import ComandosHandler
from fiscalberry.common.Configberry import Configberry
from fiscalberry.common.conexion_sio import ConexionSio, ESPERA_DE_CIERRE
from fiscalberry.common.fiscalberry_logger import getLogger
from fiscalberry.common.rabbitmq.process_handler import RabbitMQProcessHandler

logger = getLogger("SocketIO")

# Tope para esperar a lo que se esté haciendo con MQTT antes de detenerlo
# (`configurar` promete volver en unos 6 segundos).
ESPERA_DE_CONFIGURACION_MQTT = 8


class FiscalberrySio:
    """
    El canal de Socket.IO del servicio de impresión: por acá llegan los
    comandos de gestión y `start_rabbit`, que trae la configuración del broker
    MQTT.

    Cada `start()` hace UN intento de conexión y su hilo termina cuando esa
    conexión se cae. Reintentar es trabajo de quien lo llama (ServiceController),
    que es el único que sabe de esperas, de red y de cuándo parar.
    """

    _instance = None
    _lock = threading.Lock()

    # Del proceso y no de la instancia: el servicio de Android rearma el
    # controlador (y con él esta clase) sin reiniciar el proceso, y ni la cuenta
    # de reconexiones ni el hilo de una conexión que todavía se está cerrando
    # pueden perderse en el camino.
    _hilo = None
    _conexiones_logradas = 0

    def __new__(cls, *a, **k):
        with cls._lock:
            if not cls._instance:
                cls._instance = super().__new__(cls)
                cls._instance._initialized = False
            return cls._instance

    @classmethod
    def reset_singleton(cls):
        """
        La próxima construcción arma una instancia nueva. La anterior no se
        toca: si le queda una conexión cerrándose, termina sola.
        """
        with cls._lock:
            cls._instance = None
        RabbitMQProcessHandler.reset_singleton()

    def __init__(self, server_url: str, uuid: str, namespaces='/paxaprinter'):
        if self._initialized:
            return

        logger.info(f"FiscalberrySio: {server_url} ns={namespaces}")

        self.server_url = server_url
        self.uuid = uuid
        self.namespaces = namespaces
        self.config = Configberry()
        self.rabbit_handler = RabbitMQProcessHandler()

        self._detenido = threading.Event()
        self._conexion = None

        self._estado_lock = threading.Lock()
        self._desde = None
        self._ultimo_error = None
        self._ultima_duracion = 0.0
        self._conecto_en = None
        self._caida_desde = None
        self._con_start_rabbit = None

        # Lo que el servidor manda hacer con MQTT (`start_rabbit` lo configura,
        # `adopt` lo detiene) se aplica de a una cosa por vez, en el orden en
        # que llegó. Si llegan varios `start_rabbit` juntos, el que espera es
        # siempre el más nuevo.
        self._rabbit_lock = threading.Lock()
        self._desvincular_pendiente = False
        self._config_pendiente = None
        self._hilo_rabbit = None

        self._initialized = True

    # --- conexión -------------------------------------------------------------

    def start(self) -> threading.Thread:
        """
        Lanza un intento de conexión y devuelve su hilo. Si todavía hay una
        conexión en curso (o terminando de cerrarse) devuelve ese hilo: nunca
        hay dos conexiones del mismo equipo a la vez.
        """
        with FiscalberrySio._lock:
            hilo = FiscalberrySio._hilo
            if hilo is not None and hilo.is_alive():
                return hilo
            self._detenido.clear()
            conexion = ConexionSio(
                self.server_url, self.uuid, self.namespaces,
                registrar=self._registrar_eventos,
                al_conectar=self._al_conectar,
            )
            self._conexion = conexion
            hilo = threading.Thread(target=self._run, args=(conexion,),
                                    daemon=True, name="socketio")
            FiscalberrySio._hilo = hilo
            hilo.start()
            return hilo

    def _run(self, conexion):
        try:
            conexion.correr()
        finally:
            self._al_terminar(conexion)

    def _al_conectar(self):
        ahora = time.monotonic()
        with self._estado_lock:
            caida_desde, self._caida_desde = self._caida_desde, None
            self._desde = time.time()
            self._conecto_en = ahora
            self._ultimo_error = None
            with FiscalberrySio._lock:
                FiscalberrySio._conexiones_logradas += 1
        if caida_desde is not None:
            logger.info(f"Socket.IO volvió después de {ahora - caida_desde:.0f} s sin conexión")

    def _al_terminar(self, conexion):
        estuvo_conectada = conexion.duracion > 0
        with self._estado_lock:
            self._ultima_duracion = conexion.duracion
            if conexion.error is not None:
                self._ultimo_error = conexion.error
            if estuvo_conectada:
                self._desde = time.time()
                self._caida_desde = time.monotonic()
        if conexion.error is None:
            logger.info("Socket.IO: conexión cerrada")
        elif estuvo_conectada:
            logger.warning(
                f"Socket.IO desconectado tras {conexion.duracion:.0f} s: {conexion.error}")
        else:
            logger.warning(f"Socket.IO: no se pudo conectar: {conexion.error}")

    def reconectar(self, motivo):
        """
        Cierra la conexión actual para que el próximo intento arme una nueva.
        Vuelve enseguida; si no hay conexión en curso no hace nada.
        """
        conexion = self._conexion
        hilo = FiscalberrySio._hilo
        if conexion is None or conexion.cerrada or hilo is None or not hilo.is_alive():
            return
        logger.warning(f"Socket.IO: se recicla la conexión ({motivo})")
        conexion.cerrar(motivo)

    def stop(self, timeout=ESPERA_DE_CIERRE + 2):
        """Cierra la conexión y detiene MQTT. Vuelve en un tiempo acotado."""
        self._detenido.set()
        conexion = self._conexion
        if conexion is not None:
            conexion.cerrar("se detiene el servicio")

        # Primero termina lo que se estuviera haciendo con MQTT: si se
        # detuviera antes, una configuración en curso lo volvería a levantar.
        self._esperar_al_hilo_de_mqtt()
        try:
            self.rabbit_handler.stop()
        except Exception as e:
            logger.error(f"Error al detener MQTT: {e}")

        hilo = FiscalberrySio._hilo
        if hilo is not None and hilo.is_alive() and hilo is not threading.current_thread():
            hilo.join(timeout)
            if hilo.is_alive():
                logger.warning(
                    f"Socket.IO: la conexión no terminó de cerrarse en {timeout}s; "
                    "sigue cerrándose en segundo plano")

    # --- estado -----------------------------------------------------------------

    def estado(self):
        """
        `conectado`; `desde`: cuándo conectó o se cayó por última vez (epoch,
        None si nunca conectó); `transporte`: 'websocket' o 'polling' (None sin
        conexión); `reconexiones`: conexiones logradas en este proceso después
        de la primera; `ultimo_error`: por qué falló o se cayó la última vez
        (None una vez que vuelve a conectar).
        """
        with self._estado_lock:
            conexion = self._conexion
            conectado = bool(conexion is not None and conexion.conectada)
            return {
                "conectado": conectado,
                "desde": self._desde,
                "transporte": conexion.transporte if conectado else None,
                "reconexiones": max(0, FiscalberrySio._conexiones_logradas - 1),
                "ultimo_error": self._ultimo_error,
            }

    def duracion_de_la_ultima_conexion(self):
        """Segundos que estuvo conectado el último intento (0 si no conectó)."""
        with self._estado_lock:
            return self._ultima_duracion

    def segundos_esperando_start_rabbit(self):
        """
        Cuánto lleva conectado sin que el servidor mande `start_rabbit` por
        esta conexión. None si no está conectado o si ya lo mandó.
        """
        with self._estado_lock:
            conexion = self._conexion
            if conexion is None or not conexion.conectada or self._conecto_en is None:
                return None
            if self._con_start_rabbit is conexion:
                return None
            return time.monotonic() - self._conecto_en

    # --- eventos ----------------------------------------------------------------

    def _registrar_eventos(self, cliente, conexion):
        ns = conexion.namespace

        @cliente.event(namespace=ns)
        def error(err):
            logger.error(f"SocketIO error: {err}")

        @cliente.event(namespace=ns)
        def start_sio():
            logger.info("Recibido evento start_sio")

        @cliente.event(namespace=ns)
        def adopt(*datos):
            self._al_adopt(conexion)

        @cliente.event(namespace=ns)
        def command(cfg: dict):
            logger.debug("Comando SocketIO recibido")
            try:
                handler = ComandosHandler()

                def process_command():
                    try:
                        start_time = time.time()
                        result = handler.send_command(cfg)
                        processing_time = time.time() - start_time

                        if processing_time > 1.0:
                            logger.warning(f"Comando lento procesado en {processing_time:.2f}s")
                        else:
                            logger.debug(f"Comando procesado en {processing_time:.2f}s")

                        if result and "err" in result:
                            logger.error(f"Error procesando comando: {result['err']}")
                        else:
                            logger.debug("Comando procesado exitosamente")

                    except Exception as e:
                        logger.error(f"Error procesando comando: {e}", exc_info=True)

                # En hilo aparte para no bloquear SocketIO
                threading.Thread(target=process_command, daemon=True).start()

            except Exception as e:
                logger.error(f"Error en manejo de comando SocketIO: {e}", exc_info=True)

        @cliente.event(namespace=ns)
        def start_rabbit(cfg: dict):
            self._al_start_rabbit(conexion, cfg)

    def _ya_no_se_atiende(self, conexion):
        # Un evento puede venir en camino por una conexión que ya se cerró (la
        # librería atiende cada mensaje en su propio hilo). Atenderlo levantaría
        # o bajaría MQTT con el servicio detenido o por cuenta de una conexión
        # que ya no es la vigente.
        return conexion.cerrada or self._detenido.is_set()

    def _al_start_rabbit(self, conexion, cfg):
        if self._ya_no_se_atiende(conexion):
            logger.debug("start_rabbit ignorado: llegó por una conexión que ya se cerró")
            return
        with self._estado_lock:
            self._con_start_rabbit = conexion
        logger.info("Configuración del broker recibida (start_rabbit)")
        with self._rabbit_lock:
            self._config_pendiente = cfg
            self._atender_mqtt_en_su_hilo()

    def _al_adopt(self, conexion):
        """El servidor desvinculó el equipo: se olvida la vinculación."""
        if self._ya_no_se_atiende(conexion):
            logger.debug("adopt ignorado: llegó por una conexión que ya se cerró")
            return
        logger.info("El servidor desvinculó el equipo (adopt)")
        with self._rabbit_lock:
            self._desvincular_pendiente = True
            # La configuración que estaba esperando era de la vinculación que
            # se acaba de terminar.
            self._config_pendiente = None
            self._atender_mqtt_en_su_hilo()

    def _atender_mqtt_en_su_hilo(self):
        # Con `_rabbit_lock` tomado. En un hilo aparte: configurar o detener
        # MQTT puede tardar varios segundos y el hilo del evento tiene que
        # quedar libre.
        if self._hilo_rabbit is not None:
            return
        self._hilo_rabbit = threading.Thread(
            target=self._atender_mqtt, daemon=True, name="mqtt-config")
        self._hilo_rabbit.start()

    def _atender_mqtt(self):
        while True:
            with self._rabbit_lock:
                desvincular, self._desvincular_pendiente = self._desvincular_pendiente, False
                cfg, self._config_pendiente = self._config_pendiente, None
                if self._detenido.is_set():
                    # Detenido no se levanta MQTT. Desvincular sí: es un dato
                    # del servidor que no puede perderse.
                    cfg = None
                if not desvincular and cfg is None:
                    self._hilo_rabbit = None
                    return
            # Si están las dos, la configuración llegó después del `adopt`
            # (que descarta la que hubiera antes).
            if desvincular:
                self._desvincular()
            if cfg is not None:
                try:
                    self.rabbit_handler.configurar(cfg)
                except Exception as e:
                    logger.error(f"Error configurando MQTT: {e}", exc_info=True)

    def _desvincular(self):
        try:
            self.rabbit_handler.stop()
            self.config.delete_section("Paxaprinter")
            logger.debug("Adopt: MQTT detenido y vinculación borrada")
        except Exception as e:
            logger.error(f"Error en adopt: {e}", exc_info=True)

    def _esperar_al_hilo_de_mqtt(self):
        hilo = self._hilo_rabbit
        if hilo is None or not hilo.is_alive() or hilo is threading.current_thread():
            return
        hilo.join(ESPERA_DE_CONFIGURACION_MQTT)
        if hilo.is_alive():
            logger.warning(
                f"Lo que se estaba haciendo con MQTT no terminó en "
                f"{ESPERA_DE_CONFIGURACION_MQTT}s; se detiene MQTT igual")
