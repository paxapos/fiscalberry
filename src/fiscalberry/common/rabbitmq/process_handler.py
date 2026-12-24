"""
Dueño de la conexión MQTT con el broker: cuándo conectar, cuándo esperar y qué
se le informa al resto del servicio.

Un solo lugar decide los reintentos. paho no reconecta por su cuenta (ver
`mqtt_compat.make_client`): cada intento es un `RabbitMQConsumer` nuevo y entre
intentos se espera con `Reintentos`, que se puede adelantar cuando vuelve la red.

Estados:

    detenido --configurar--> conectando --suscripción confirmada--> conectado
                                 ^  |                                   |
                                 |  +--falló el intento--> esperando <--+ se cortó
                                 +--------venció o adelantaron la espera--+

Cada `configurar` que cambia la conexión abre una corrida nueva, con su propia
señal de stop que no se limpia ni se reusa: un hilo viejo que tarda en salir no
conecta ni toca nada de la corrida que lo reemplazó.

Ningún hilo de acá queda atado a lo que tarde la red: resolver el nombre y
abrir el socket corre en un hilo aparte que el consumer deja de esperar cuando
vence su plazo o le piden cortar (ver `mqtt_compat.Apertura`).
"""

import functools
import logging
import threading
import time

from fiscalberry.common.Configberry import Configberry
from fiscalberry.common.reintentos import Reintentos
from fiscalberry.common.rabbitmq import config_del_servidor
from fiscalberry.common.rabbitmq.consumer import RabbitMQConsumer

logger = logging.getLogger(__name__)

# Espera entre intentos de conexión (segundos). El tope es bajo a propósito:
# un equipo que imprime comandas no puede pasar minutos sin probar.
MINIMO_ENTRE_INTENTOS = 1.0
MAXIMO_ENTRE_INTENTOS = 30.0
# Cuánto tiene que durar una conexión para que el próximo corte vuelva a
# arrancar de la espera mínima. Un broker que acepta y corta enseguida tiene
# que seguir subiendo la espera en vez de recibir un intento por segundo.
CONEXION_ESTABLE = 60.0
# Cuánto espera una corrida nueva a que termine el hilo de la anterior antes de
# conectar igual (el client id es el mismo: mejor no pisarse).
ESPERA_DEL_HILO_ANTERIOR = 5.0
# Con el broker caído se avisan los primeros intentos y después uno de cada tantos.
_AVISAR_LOS_PRIMEROS = 3
_AVISAR_CADA = 10


class _Espera(Reintentos):
    """`Reintentos` que avisa cuánto va a esperar, para dejarlo en el log."""

    def __init__(self, minimo, maximo, avisar):
        super().__init__(minimo=minimo, maximo=maximo)
        self._avisar = avisar

    def al_esperar(self, segundos):
        self._avisar(segundos)


class _Corrida:
    """El loop de conexión desde un `configurar` hasta el siguiente (o el stop)."""

    def __init__(self, config, hilo_anterior):
        self.config = config
        # No se limpia ni se reusa: una vez activado, esta corrida no conecta más.
        self.parar = threading.Event()
        self.hilo = None
        self.hilo_anterior = hilo_anterior
        self.reintentos = None
        # Tras un rechazo de credenciales se reintenta siempre al tope.
        self.reintentos_tras_rechazo = None
        self.esperando_con = None
        self.consumer = None
        self.reconectar_ya = False
        self.rechazada = False
        self.sin_conexion_desde = time.monotonic()
        self.conectado_desde = None
        # Cuándo empezó el intento en curso, mientras no haya conectado.
        self.intento_desde = None
        self.fallos = 0
        self.ultimo_motivo = None
        self.corte = None


class RabbitMQProcessHandler:
    """Mantiene viva la conexión MQTT y expone su estado. Uno por proceso."""

    _instance = None
    _lock = threading.Lock()

    def __new__(cls, *args, **kwargs):
        with cls._lock:
            if not cls._instance:
                cls._instance = super().__new__(cls)
                cls._instance._initialized = False
            return cls._instance

    @classmethod
    def reset_singleton(cls):
        """Frena la conexión y olvida la config del broker que había en memoria.

        Para cuando el servicio se reinicia dentro del mismo proceso (Android):
        el próximo `configurar` arranca de cero.
        """
        with cls._lock:
            instancia = cls._instance
        if instancia is not None and instancia._initialized:
            instancia.stop()
            with instancia._estado_lock:
                instancia._broker = None

    def __init__(self):
        if self._initialized:
            return
        self.config = Configberry()
        self._estado_lock = threading.Lock()
        self._corrida = None
        self._ultimo_hilo = None
        # Config efectiva del broker, credenciales incluidas. Solo en memoria.
        self._broker = None
        self._estado = "detenido"
        self._desde = time.time()
        self._ultimo_error = None
        self._conexiones = 0
        self._ultimo_mensaje = None
        self._initialized = True

    # -- API pública ---------------------------------------------------------
    def configurar(self, data: dict) -> None:
        """Aplica lo que mandó el servidor en `start_rabbit`.

        Guarda en config.ini lo que corresponde (nunca credenciales) y deja la
        conexión apuntando a ese broker. El servidor repite el mismo mensaje en
        cada reconexión de Socket.IO: si la config es la que ya está en uso y el
        loop está vivo, no se toca la conexión; a lo sumo se adelanta el
        reintento que estuviera esperando. Si cambió, la conexión se reemplaza.

        No bloquea: la conexión vieja se cierra y la nueva se abre en su hilo.
        """
        config_del_servidor.persistir(data, self.config)
        nueva = config_del_servidor.broker_efectivo(data, self.config)
        with self._estado_lock:
            actual = self._corrida
            misma = (actual is not None and actual.config == nueva
                     and actual.hilo.is_alive())
            rechazada = misma and actual.rechazada
            self._broker = nueva
            if not misma:
                self._abrir_corrida(nueva)
        if not misma:
            logger.info(
                "MQTT: conectando a %s:%s (topic '%s', TLS %s)",
                nueva["host"], nueva["port"], nueva["topic"],
                "sí" if nueva["use_tls"] else "no")
        elif rechazada:
            logger.warning(
                "MQTT: el servidor mandó las mismas credenciales que el broker ya "
                "rechazó; se sigue reintentando despacio")
        else:
            self.adelantar_reintento("el servidor repitió la misma configuración")

    def stop(self, timeout: float = 5) -> None:
        """Frena la conexión y espera, como mucho `timeout` segundos, a su hilo.

        Un intento que estaba resolviendo el nombre o abriendo el socket se
        abandona sin esperarlo: sale solo cuando el sistema lo suelta, sin
        llegar a presentarse al broker.
        """
        with self._estado_lock:
            corrida, self._corrida = self._corrida, None
            if corrida is not None:
                self._frenar(corrida)
            if self._estado != "detenido":
                self._estado = "detenido"
                self._desde = time.time()
                self._ultimo_error = None
        if corrida is None:
            return
        corrida.hilo.join(timeout)
        if corrida.hilo.is_alive():
            logger.warning(
                "MQTT: el hilo de conexión no terminó en %s s; queda frenado y "
                "sale solo", timeout)
        logger.info("MQTT detenido.")

    def estado(self) -> dict:
        """Estado de la conexión, listo para el archivo de estado del servicio.

        `ultimo_error` es por qué falló o se cortó el último intento. Estando
        'conectado' es None, salvo que a la conexión le falte algo para recibir
        trabajos (el binding AMQP de una cola nueva): MQTT anda, pero no hay
        que darlo por listo.
        """
        with self._estado_lock:
            corrida = self._corrida
            estado = self._estado
            error = self._ultimo_error
            consumer = corrida.consumer if estado == "conectado" else None
            proximo = None
            if estado == "esperando":
                proximo = corrida.esperando_con.segundos_restantes()
                if proximo is None:
                    # La espera todavía no arrancó o recién terminó. Se informa
                    # 'esperando' solo mientras corre: ahí hay un próximo
                    # intento que mostrar y que adelantar.
                    estado = "conectando"
            informe = {
                "estado": estado,
                "desde": self._desde,
                "ultimo_error": error,
                "proximo_intento_en": None if proximo is None else round(proximo, 1),
                "reconexiones": max(0, self._conexiones - 1),
                "ultimo_mensaje": self._ultimo_mensaje,
            }
        if consumer is not None and error is None:
            informe["ultimo_error"] = consumer.falta_para_recibir()
        return informe

    def esta_conectado(self) -> bool:
        """True solo con la suscripción confirmada por el broker: recién ahí llegan trabajos."""
        with self._estado_lock:
            return self._estado == "conectado"

    def adelantar_reintento(self, motivo: str) -> None:
        """Corta la espera entre intentos (por ejemplo, volvió la red).

        Con las credenciales rechazadas no adelanta nada: reintentar ya con las
        mismas es martillar al broker.
        """
        with self._estado_lock:
            corrida = self._corrida
            if corrida is None or corrida.rechazada:
                return
            esperando = self._estado == "esperando"
        corrida.reintentos.adelantar()
        if esperando:
            logger.info("MQTT: se adelanta el reintento (%s)", motivo)

    def reconectar(self, motivo: str) -> None:
        """Tira el socket actual y conecta de nuevo ya (el equipo cambió de red).

        Un intento que todavía estaba resolviendo el nombre o abriendo el
        socket también se abandona: salió por la red anterior y puede tardar
        lo que tarde en vencer. Detenido, no hace nada.
        """
        with self._estado_lock:
            corrida = self._corrida
            if corrida is None:
                return
            corrida.reconectar_ya = True
            consumer = corrida.consumer
        logger.info("MQTT: reconexión pedida (%s)", motivo)
        corrida.reintentos.adelantar()
        corrida.reintentos_tras_rechazo.adelantar()
        if consumer is not None:
            consumer.cortar(motivo)

    def revivir(self) -> None:
        """Vuelve a levantar el hilo de conexión si murió sin que nadie lo frenara.

        `_atender` ataja los errores, así que no debería pasar; pero sin ese
        hilo no se conecta más hasta que el servidor repita `start_rabbit`.
        """
        with self._estado_lock:
            corrida = self._corrida
            if corrida is None or corrida.hilo.is_alive():
                return
            logger.error("MQTT: el hilo de conexión no estaba corriendo; se lo vuelve a levantar")
            self._abrir_corrida(corrida.config)

    def necesita_credenciales(self) -> bool:
        """True si el broker rechazó las credenciales en uso (CONNACK 4 o 5).

        Vuelve a False cuando una conexión se confirma, cuando `configurar`
        trae otra config o con `stop`.
        """
        with self._estado_lock:
            return self._corrida is not None and self._corrida.rechazada

    def get_active_rabbitmq_credentials(self):
        """Config efectiva del broker (con credenciales) del último `configurar`, o None.

        Para los otros clientes MQTT del proceso (errores, heartbeat). No loguear.
        """
        with self._estado_lock:
            return dict(self._broker) if self._broker else None

    # -- corridas ------------------------------------------------------------
    def _abrir_corrida(self, config):
        """Reemplaza la corrida actual por una nueva. Con `_estado_lock` tomado."""
        if self._corrida is not None:
            self._frenar(self._corrida)
        corrida = _Corrida(config, self._ultimo_hilo)
        avisar = functools.partial(self._avisar_espera, corrida)
        corrida.reintentos = _Espera(MINIMO_ENTRE_INTENTOS, MAXIMO_ENTRE_INTENTOS, avisar)
        corrida.reintentos_tras_rechazo = _Espera(
            MAXIMO_ENTRE_INTENTOS, MAXIMO_ENTRE_INTENTOS, avisar)
        corrida.hilo = threading.Thread(
            target=self._atender, args=(corrida,), name="mqtt-consumer", daemon=True)
        self._corrida = corrida
        self._ultimo_hilo = corrida.hilo
        self._estado = "conectando"
        self._desde = time.time()
        self._ultimo_error = None
        corrida.hilo.start()

    @staticmethod
    def _frenar(corrida):
        """Pide el stop de una corrida. No espera: solo activa señales."""
        corrida.parar.set()
        if corrida.consumer is not None:
            corrida.consumer.cortar("detenido")

    def _atender(self, corrida):
        """Hilo de una corrida: conectar, atender, esperar y volver a conectar."""
        self._esperar_al_hilo_anterior(corrida)
        while not corrida.parar.is_set():
            consumer = None
            corrida.intento_desde = time.monotonic()
            try:
                consumer = self._crear_consumer(corrida)
                with self._estado_lock:
                    # Un reconectar() que llegó sin conexión en curso (durante
                    # la espera) queda cumplido con esta, que recién empieza.
                    corrida.reconectar_ya = False
                    corrida.consumer = consumer
                    if corrida is self._corrida and self._estado != "conectando":
                        self._estado = "conectando"
                        self._desde = time.time()
                motivo = consumer.atender()
            except Exception as e:
                logger.exception("MQTT: error inesperado en el loop de conexión")
                motivo = f"error interno: {e}"
            if corrida.parar.is_set() or not self._anotar_corte(corrida, consumer, motivo):
                break
            espera = corrida.esperando_con
            if espera is not None and espera.esperar(corrida.parar, desde=corrida.intento_desde):
                break
        logger.debug("MQTT: fin del hilo de conexión")

    @staticmethod
    def _esperar_al_hilo_anterior(corrida):
        anterior, corrida.hilo_anterior = corrida.hilo_anterior, None
        vence = time.monotonic() + ESPERA_DEL_HILO_ANTERIOR
        while (anterior is not None and anterior.is_alive()
               and not corrida.parar.is_set() and time.monotonic() < vence):
            anterior.join(0.1)

    def _crear_consumer(self, corrida):
        config = corrida.config
        return RabbitMQConsumer(
            host=config["host"],
            port=config["port"],
            user=config["user"],
            password=config["password"],
            queue_name=config["topic"],
            tls=config,
            parar=corrida.parar,
            al_suscribirse=functools.partial(self._suscripto, corrida),
            al_recibir=self._mensaje_recibido,
        )

    def _anotar_corte(self, corrida, consumer, motivo):
        """Una conexión terminó: anota por qué y deja en `corrida.esperando_con`
        la espera hasta el próximo intento (None si pidieron reconectar ya).
        Devuelve False si la corrida fue reemplazada."""
        ahora = time.monotonic()
        with self._estado_lock:
            corrida.consumer = None
            if corrida is not self._corrida:
                return False
            duracion = None
            if corrida.conectado_desde is not None:
                duracion = ahora - corrida.conectado_desde
                corrida.conectado_desde = None
                # Andaba y se cortó: la espera va desde el corte. Si nunca
                # conectó, lo que tardó en fallar ya cuenta como espera.
                corrida.intento_desde = None
                corrida.sin_conexion_desde = ahora
                corrida.fallos = 0
                if duracion >= CONEXION_ESTABLE:
                    corrida.reintentos.reiniciar()
            else:
                corrida.fallos += 1
            if getattr(consumer, "credenciales_rechazadas", False):
                corrida.rechazada = True
            reconectar_ya, corrida.reconectar_ya = corrida.reconectar_ya, False
            if reconectar_ya:
                corrida.esperando_con = None
            else:
                corrida.corte = (motivo, duracion)
                corrida.esperando_con = (corrida.reintentos_tras_rechazo
                                         if corrida.rechazada else corrida.reintentos)
            self._estado = "conectando" if reconectar_ya else "esperando"
            self._desde = time.time()
            self._ultimo_error = motivo
        return True

    def _avisar_espera(self, corrida, segundos):
        """Deja en el log el corte y cuánto falta para el próximo intento."""
        motivo, duracion = corrida.corte
        config = corrida.config
        if duracion is not None:
            logger.warning(
                "MQTT desconectado tras %.0f s conectado: %s; reintenta en %.1f s",
                duracion, motivo, segundos)
            corrida.ultimo_motivo = None
            return
        callado = (corrida.fallos > _AVISAR_LOS_PRIMEROS
                   and corrida.fallos % _AVISAR_CADA != 0
                   and motivo == corrida.ultimo_motivo)
        corrida.ultimo_motivo = motivo
        sin_conexion = time.monotonic() - corrida.sin_conexion_desde
        if corrida.rechazada:
            logger.log(
                logging.DEBUG if callado else logging.ERROR,
                "MQTT: el broker %s:%s rechazó las credenciales (%s). Hacen falta "
                "credenciales nuevas del servidor; reintenta en %.1f s, lleva %.0f s "
                "sin conexión", config["host"], config["port"], motivo, segundos,
                sin_conexion)
        else:
            logger.log(
                logging.DEBUG if callado else logging.WARNING,
                "MQTT no conecta a %s:%s (%s); reintenta en %.1f s, lleva %.0f s "
                "sin conexión (intento %d)", config["host"], config["port"], motivo,
                segundos, sin_conexion, corrida.fallos)

    # -- avisos del consumer (corren en el hilo de red de paho) -------------
    def _suscripto(self, corrida):
        ahora = time.monotonic()
        with self._estado_lock:
            if corrida is not self._corrida or corrida.parar.is_set():
                return
            sin_conexion = ahora - corrida.sin_conexion_desde
            corrida.conectado_desde = ahora
            corrida.rechazada = False
            corrida.fallos = 0
            self._conexiones += 1
            self._estado = "conectado"
            self._desde = time.time()
            self._ultimo_error = None
        config = corrida.config
        logger.info(
            "MQTT conectado y suscripto a '%s' en %s:%s; estuvo %.1f s sin conexión",
            config["topic"], config["host"], config["port"], sin_conexion)

    def _mensaje_recibido(self):
        self._ultimo_mensaje = time.time()
