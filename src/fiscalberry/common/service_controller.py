from fiscalberry.common.fiscalberry_logger import getLogger
import json
import sys
import os
import signal
from fiscalberry.common import certificados
from fiscalberry.common.fiscalberry_sio import FiscalberrySio
from fiscalberry.common.discover import send_discover_in_thread
from fiscalberry.common.Configberry import Configberry
from fiscalberry.common.monitor_de_red import CAMBIO_DE_RED, VOLVIO_LA_RED, crear_monitor
from fiscalberry.common.reintentos import Reintentos
from fiscalberry.common.service_status import write_status, clear_status, atender_pedido
import time
import threading

logger = getLogger("ServiceController")

SIN_RED = "el equipo se quedó sin red"


class _Dosificador:
    """
    Deja pasar una acción cada vez más espaciada: `minimo` segundos entre las
    dos primeras, el doble entre las siguientes, hasta `maximo`. Nunca en
    ráfaga, y nunca deja de permitirla.
    """

    def __init__(self, minimo, maximo, reloj=time.monotonic):
        self._minimo = minimo
        self._maximo = maximo
        self._reloj = reloj
        self._espera = minimo
        self._ultima = None
        self._proxima = None

    def permite(self):
        ahora = self._reloj()
        if self._proxima is not None and ahora < self._proxima:
            return False
        self._ultima = ahora
        self._proxima = ahora + self._espera
        self._espera = min(self._espera * 2, self._maximo)
        return True

    def reiniciar(self):
        """El problema se resolvió: si vuelve, el espaciado arranca de `minimo`.
        Igual nunca pasan menos de `minimo` segundos entre dos acciones."""
        self._espera = self._minimo
        if self._ultima is not None:
            self._proxima = self._ultima + self._minimo


class ServiceController:
    """
    Mantiene vivo el servicio de impresión.

    Al arrancar registra el equipo en el servidor (discover) y levanta el
    actualizador, el spooler y el heartbeat. Después mantiene la conexión de
    Socket.IO, que es por donde llegan los comandos de gestión y `start_rabbit`
    con la configuración del broker MQTT (los trabajos de impresión llegan por
    MQTT, que maneja RabbitMQProcessHandler).

    Dos hilos:
      - el de reintentos: conecta Socket.IO, espera a que esa conexión termine,
        hace la pausa que diga `Reintentos` y vuelve a conectar. Para siempre:
        no hay un máximo de intentos después del cual se rinda.
      - el de `start()`: una vuelta por segundo. Mira si cambió la red, si hace
        falta pedirle de nuevo al servidor la configuración del broker, y
        publica el estado para la pantalla.
    """

    sio: FiscalberrySio = None
    _instance = None

    # Cada cuánto da una vuelta el bucle de start().
    PASO_SECONDS = 1.0
    # Cada cuánto publica el estado para que lo lea la UI (otro proceso). Si
    # algo cambia (se conectó, se cayó) lo publica en la vuelta siguiente.
    STATUS_WRITE_INTERVAL_SECONDS = 5
    # Cada cuánto deja un latido en el log. Sirve para saber, leyendo el log
    # al otro día, hasta qué hora estuvo vivo el servicio y en qué estado.
    HEARTBEAT_LOG_SECONDS = 300
    # Una conexión que duró menos que esto no cuenta como estable: la espera
    # entre reintentos sigue creciendo. Si no, un servidor que acepta y corta
    # enseguida recibiría un intento por segundo de cada equipo.
    CONEXION_ESTABLE_SECONDS = 60
    # Todo este tiempo con Socket.IO conectado, MQTT sin conectar y sin que el
    # servidor mande `start_rabbit` por esta conexión: algo quedó a medias del
    # lado del servidor. Se recicla la conexión para que lo mande.
    SEGUNDOS_SIN_START_RABBIT = 30
    # Espaciado de los reciclados de Socket.IO que se hacen para que el
    # servidor vuelva a mandar la configuración del broker.
    RECICLADO_MINIMO_SECONDS = 30
    RECICLADO_MAXIMO_SECONDS = 300
    # Cada cuánto se mira que sigan corriendo los hilos de MQTT y de impresión.
    REVISION_DE_HILOS_SECONDS = 10

    # Del proceso y no de la instancia: el servicio de Android rearma el
    # controlador en cada reinicio de los servicios, y ni el pedido de reinicio
    # (que se consume después de rearmar) ni lo que se agregó al estado pueden
    # perderse en el camino.
    _reinicio_lock = threading.Lock()
    _reinicio_solicitado = False
    _proveedores_de_estado = {}
    _aviso_de_vuelta = None
    # Publicar y borrar el estado no se pueden cruzar: lo último que queda al
    # detener el servicio es el archivo borrado. `_estado_cerrado` es para
    # siempre: el proceso está terminando y nadie más lo escribe.
    _estado_lock = threading.Lock()
    _estado_cerrado = False
    # Una detención por vez. El bucle del servicio detiene en cuanto start()
    # termina, y rearma: si no esperara a la detención que lo hizo terminar,
    # esa cerraría las conexiones nuevas.
    _detencion_lock = threading.Lock()

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(ServiceController, cls).__new__(cls)
        return cls._instance

    @classmethod
    def reset_singleton(cls):
        """
        Resetea el estado del singleton para permitir reinicialización.

        CRÍTICO para Android: Cuando la app se cierra y reabre, el proceso Python
        puede sobrevivir y el singleton mantiene estado previo (_stop_event.set(),
        initialized=True) causando que el servicio no reinicie.

        Debe llamarse desde FiscalberryApp.__init__() en Android.
        """
        if cls._instance:
            # Marcar como no inicializado para forzar re-init completo
            if hasattr(cls._instance, 'initialized'):
                cls._instance.initialized = False
            # Limpiar referencias a threads muertos
            if hasattr(cls._instance, 'socketio_thread'):
                cls._instance.socketio_thread = None
            if hasattr(cls._instance, 'discover_thread'):
                cls._instance.discover_thread = None
        # Resetear también el singleton de FiscalberrySio
        try:
            FiscalberrySio.reset_singleton()
        except Exception:
            pass

    def __init__(self):
        # getattr (no hasattr): reset_singleton() setea initialized=False y el
        # atributo sigue existiendo — con hasattr el re-init jamás ocurría.
        if getattr(self, 'initialized', False):
            return

        self.initialized = True
        self._estado_inicial()

        try:
            self.configberry = Configberry()

            sio_host = self.configberry.get("SERVIDOR", "sio_host")
            if not sio_host:
                logger.error("sio_host no configurado")
                # No matar el proceso (rompería la GUI sin feedback). Propagar para
                # que el caller (GUI/CLI) lo maneje.
                raise RuntimeError("sio_host no configurado en config.ini")

            uuidval = self.configberry.get("SERVIDOR", "uuid", fallback="")

        except Exception as e:
            logger.error(f"Error ServiceController init: {e}")
            # Permitir re-init en el próximo intento (el singleton quedó marcado initialized)
            if hasattr(self, 'initialized'):
                del self.initialized
            raise
        if not uuidval:
            logger.error("UUID no encontrado")
            del self.initialized
            raise RuntimeError("UUID no configurado en config.ini")

        logger.debug(f"ServiceController: {sio_host} uuid={uuidval[:8]}...")
        self.sio = FiscalberrySio(sio_host, uuidval)

        # Configurar manejo de señales
        self._setup_signal_handlers()

    def _estado_inicial(self):
        """Todo lo que no depende del config.ini."""
        self.socketio_thread = None
        self.discover_thread = None
        self.updater = None
        self.heartbeat = None
        # Una actualización recién se da por buena cuando el servicio conecta.
        # Ver updater/commit_guard.py: "el binario ejecuta" no es lo mismo que
        # "el servicio funciona", y solo lo segundo evita la reversión.
        self._update_confirmed = False

        self._cerrando_por_senal = False
        self._stop_event = threading.Event()
        self._reintentos = Reintentos()
        self._monitor = crear_monitor()
        self._habia_red = None
        self._reloj = time.monotonic
        self._reciclado_sin_start_rabbit = _Dosificador(
            self.RECICLADO_MINIMO_SECONDS, self.RECICLADO_MAXIMO_SECONDS)
        self._reciclado_por_credenciales = _Dosificador(
            self.RECICLADO_MINIMO_SECONDS, self.RECICLADO_MAXIMO_SECONDS)
        self._revision_de_hilos = _Dosificador(
            self.REVISION_DE_HILOS_SECONDS, self.REVISION_DE_HILOS_SECONDS)
        # La última vuelta en la que a MQTT no le faltaba la configuración.
        self._config_del_broker_al_dia = None
        # start() y stop() corren en hilos distintos: sin esto, un intento de
        # conexión lanzado justo después del stop quedaba vivo.
        self._conexion_lock = threading.Lock()

        self._fase = "iniciando"
        self._ultima_publicacion = None
        self._ultimo_resumen = None
        self._inicio = time.monotonic()
        self._ultimo_latido = None
        self._fallos_avisados = {}

    def _setup_signal_handlers(self):
        """Configura los manejadores de señales para detener limpiamente."""
        signal.signal(signal.SIGINT, self._signal_handler)
        signal.signal(signal.SIGTERM, self._signal_handler)

    def _signal_handler(self, sig, frame):
        """Manejador de señales para cierre graceful."""
        logger.debug(f"Recibida señal {signal.Signals(sig).name}. Deteniendo servicios...")
        if self._cerrando_por_senal:
            return
        self._cerrando_por_senal = True
        # En un hilo aparte: la señal interrumpe al hilo principal en cualquier
        # punto, incluso con un lock tomado que la detención necesita, y
        # detener desde acá mismo dejaría al proceso colgado. No es daemon: el
        # proceso espera a que termine aunque el hilo principal ya haya salido.
        threading.Thread(target=self._cerrar_por_senal, name="cierre-por-senal").start()

    def _cerrar_por_senal(self):
        try:
            # Detención limpia (sin sys.exit)
            self._stop_services_only(termina_el_proceso=True)
        finally:
            logger.info("Terminando aplicación...")
            os._exit(0)  # Terminar de forma inmediata y definitiva

    # --- estado -----------------------------------------------------------------

    @classmethod
    def agregar_al_estado(cls, clave, proveedor):
        """
        Suma un dato al estado que se publica para la pantalla. `proveedor()`
        se llama en cada publicación, desde el hilo de start(), y devuelve algo
        que se pueda escribir como JSON.

        Queda registrado para todo el proceso: no hace falta un controlador
        armado y sigue valiendo después de rearmarlo. Registrar de nuevo la
        misma clave la reemplaza.
        """
        ServiceController._proveedores_de_estado[clave] = proveedor

    @classmethod
    def avisar_en_cada_vuelta(cls, aviso):
        """
        `aviso()` se llama en cada vuelta de start(), una por segundo, mientras
        el servicio avance: si deja de llamarse, está colgado. Es para quien
        puede reiniciar el proceso desde afuera. Vale para todo el proceso,
        como `agregar_al_estado`.
        """
        ServiceController._aviso_de_vuelta = staticmethod(aviso)

    def estado(self):
        """
        El estado de las conexiones, como va al archivo de estado:
        `sio_connected`, `mqtt_connected`, `fase`, `sio`, `mqtt` y `red`.
        Detalle en docs/conexion-y-estado-del-servicio.md.
        """
        sio = self._estado_de_sio()
        mqtt, mqtt_conectado = self._estado_de_mqtt()
        return {
            "sio_connected": sio["conectado"],
            "mqtt_connected": mqtt_conectado,
            "fase": self._fase_actual(sio),
            "sio": sio,
            "mqtt": mqtt,
            "red": self._monitor.hay_red(),
        }

    def _estado_de_sio(self):
        sio = dict(self.sio.estado())
        restante = self._reintentos.segundos_restantes()
        sio["proximo_intento_en"] = None if restante is None else round(restante, 1)
        return sio

    def _estado_de_mqtt(self):
        try:
            mqtt = self.sio.rabbit_handler
            return mqtt.estado(), bool(mqtt.esta_conectado())
        except Exception as e:
            logger.debug(f"No se pudo leer el estado de MQTT: {e}")
            return None, False

    def _fase_actual(self, sio):
        if sio["conectado"]:
            return "conectado"
        if sio["proximo_intento_en"] is not None:
            return "reintentando"
        return self._fase

    def _publicar_estado(self, estado=None):
        """Escribe el estado si cambió algo o si ya pasó el intervalo."""
        estado = estado or self.estado()
        ahora = time.monotonic()
        resumen = (estado["fase"], estado["sio_connected"], estado["mqtt_connected"])
        al_dia = (self._ultima_publicacion is not None
                  and ahora - self._ultima_publicacion < self.STATUS_WRITE_INTERVAL_SECONDS)
        if al_dia and resumen == self._ultimo_resumen:
            return

        extra = self._datos_agregados()
        extra.update(estado)
        with self._estado_lock:
            if self._stop_event.is_set() or self._estado_cerrado:
                return
            write_status(
                sio_connected=estado["sio_connected"],
                mqtt_connected=estado["mqtt_connected"],
                extra=extra,
            )
        self._ultima_publicacion = ahora
        self._ultimo_resumen = resumen

    @classmethod
    def publicar_espera(cls, motivo, segundos, desde):
        """
        Para quien corre `start()` en un bucle (el servicio de Android):
        publica que los servicios están detenidos y vuelven a arrancar en
        `segundos` (None si todavía no se sabe). `motivo` dice por qué terminó
        la última corrida y `desde` (epoch) cuándo.

        Mientras no corre `start()` nadie más escribe el archivo, y la
        pantalla, que está en otro proceso, da por muerto a un servicio que
        deja de escribirlo. Va con la misma forma que `estado()`, como la
        pausa entre dos intentos de conexión, que es lo que es para quien
        mira la pantalla. No hace falta un controlador armado: la corrida
        pudo terminar justamente porque no se lo pudo armar.
        """
        extra = cls._datos_agregados()
        extra.update({
            "fase": "reintentando",
            "sio": {
                "conectado": False,
                "desde": desde,
                "transporte": None,
                "reconexiones": 0,
                "ultimo_error": motivo,
                "proximo_intento_en": None if segundos is None else round(segundos, 1),
            },
            "mqtt": {
                "estado": "detenido",
                "desde": desde,
                "ultimo_error": None,
                "proximo_intento_en": None,
                "reconexiones": 0,
                "ultimo_mensaje": None,
            },
            "red": None,
        })
        with cls._estado_lock:
            if cls._estado_cerrado:
                return
            write_status(sio_connected=False, mqtt_connected=False, extra=extra)

    @staticmethod
    def _datos_agregados():
        datos = {}
        try:
            from fiscalberry.common.ComandosHandler import print_status_snapshot
            datos.update(print_status_snapshot())
        except Exception as e:
            logger.debug(f"No se pudo leer el estado de impresión: {e}")
        for clave, proveedor in list(ServiceController._proveedores_de_estado.items()):
            try:
                valor = proveedor()
                # Un valor que no se puede escribir dejaría a la pantalla sin
                # NINGÚN estado: se descarta ese dato y se publica el resto.
                json.dumps(valor)
                datos[clave] = valor
            except Exception as e:
                logger.debug(f"No se pudo agregar '{clave}' al estado: {e}")
        return datos

    # --- reinicio pedido ----------------------------------------------------------

    def solicitar_reinicio(self, motivo):
        """
        Detiene los servicios y deja anotado que fue a pedido: quien corre
        start() en un bucle (el servicio de Android) lo consulta con
        `consumir_reinicio_solicitado()` para volver a arrancar enseguida, sin
        la espera que aplica cuando start() termina por un error.
        """
        logger.warning(f"Reinicio de los servicios pedido: {motivo}")
        with ServiceController._reinicio_lock:
            ServiceController._reinicio_solicitado = True
        self.detener_para_reiniciar()

    def consumir_reinicio_solicitado(self):
        """True (una sola vez) si hubo un `solicitar_reinicio` sin atender."""
        with ServiceController._reinicio_lock:
            solicitado = ServiceController._reinicio_solicitado
            ServiceController._reinicio_solicitado = False
        return solicitado

    # --- arranque y bucles -----------------------------------------------------------

    # Un poco más que el timeout HTTP del discover (30s): no bloquear para
    # siempre si la red cuelga, pero sí darle al POST la chance de terminar.
    DISCOVER_WAIT_TIMEOUT = 35

    def _esperar_discover(self):
        """Espera a que termine el discover antes de conectar SocketIO."""
        hilo = self.discover_thread
        if not hilo:
            return
        limite = time.monotonic() + self.DISCOVER_WAIT_TIMEOUT
        while hilo.is_alive() and not self._stop_event.is_set():
            restante = limite - time.monotonic()
            if restante <= 0:
                logger.warning(
                    "El discover sigue en curso tras %ss; se conecta SocketIO igual.",
                    self.DISCOVER_WAIT_TIMEOUT)
                return
            hilo.join(timeout=min(self.PASO_SECONDS, restante))
            self._dar_paso(self._publicar_estado)

    def start(self):
        """Inicia el servicio y lo mantiene vivo hasta que pidan detenerlo."""
        logger.debug("Iniciando Fiscalberry SIO Service Loop")

        # Instancia única por máquina: dos fiscalberry con el mismo config.ini
        # comparten client id MQTT y se patean mutuamente contra el broker.
        # Re-entrante: si el entry point (cli/main) ya tomó el candado, pasa.
        from fiscalberry.common.single_instance import acquire_single_instance_lock
        if not acquire_single_instance_lock():
            raise RuntimeError(
                "Ya hay otro Fiscalberry corriendo en esta maquina; "
                "detene el otro proceso antes de iniciar este."
            )

        # Un Event nuevo por corrida, que el hilo de reintentos recibe como
        # argumento: si uno de una corrida anterior siguiera vivo, se queda con
        # el suyo (ya activado) y no revive.
        parar = self._stop_event = threading.Event()
        self._inicio = time.monotonic()
        self._ultimo_latido = None
        self._ultima_publicacion = None
        self._fase = "iniciando"
        # Desde el primer momento: sin esto la pantalla no distingue "está
        # arrancando" de "no hay servicio".
        self._dar_paso(self._publicar_estado)
        logger.info(f"Certificados raíz para TLS: {certificados.en_uso()}")

        # Enviar el discover al servidor
        self.discover_thread = send_discover_in_thread()
        self.discover_thread.start()

        self._start_updater()
        self._start_print_spooler()
        self._start_heartbeat()

        # En un equipo que todavía no está vinculado, SocketIO NO puede
        # conectar mientras el discover está en vuelo.
        #
        # Los dos crean la Paxaprinter si no existe: el discover en el backend
        # PHP y el connect de SocketIO en el gateway de Nest (getOrCreate), y
        # `machine_uuid` no es único en la base. Lanzados a la vez, con un uuid
        # nuevo ambos ven "no existe" y crean DOS filas. Después la vinculación
        # adopta una (PHP toma la primera) y el gateway sigue mirando la otra,
        # sin tenant: nunca manda start_rabbit, la app se queda en "Vincular"
        # y al volver a apretar el botón el servidor responde 404 "Paxaprinter
        # ya adoptada".
        #
        # Un equipo vinculado ya tiene su fila: no espera. Si no, cada reinicio
        # del servicio con el backend lento demoraba la impresión hasta 35 s.
        if not self.configberry.is_comercio_adoptado():
            self._fase = "registrando"
            self._esperar_discover()

        self._fase = "conectando"
        self._lanzar_reintentos(parar)
        while not parar.wait(self.PASO_SECONDS):
            self._dar_una_vuelta()
            if not self.socketio_thread.is_alive() and not parar.is_set():
                logger.error("El hilo de reconexión de Socket.IO terminó solo; se relanza.")
                self._lanzar_reintentos(parar)

        logger.debug("Fiscalberry SIO Service Loop finished.")

    def _lanzar_reintentos(self, parar):
        self.socketio_thread = threading.Thread(
            target=self._mantener_socketio, args=(parar,),
            daemon=True, name="socketio-reintentos")
        self.socketio_thread.start()

    def _mantener_socketio(self, parar):
        """Conecta Socket.IO una y otra vez hasta que pidan parar."""
        while not parar.is_set():
            empezo = time.monotonic()
            # Lo que tardó en fallar un intento que no conectó ya cuenta como
            # espera; tras una conexión que anduvo, la espera va desde el corte.
            esperar_desde = empezo
            try:
                with self._conexion_lock:
                    if parar.is_set():
                        break
                    hilo = self.sio.start()
                while hilo.is_alive() and not parar.is_set():
                    hilo.join(timeout=1.0)
                if parar.is_set():
                    break
                duracion = self.sio.duracion_de_la_ultima_conexion()
                if duracion > 0:
                    esperar_desde = None
                if duracion >= self.CONEXION_ESTABLE_SECONDS:
                    self._reintentos.reiniciar()
            except Exception as e:
                logger.error(f"Error en el intento de conexión de Socket.IO: {e}", exc_info=True)
            if self._reintentos.esperar(parar, desde=esperar_desde):
                break
        logger.debug("Hilo de reconexión de Socket.IO terminado.")

    def _dar_una_vuelta(self):
        self._dar_paso(self._avisar_que_sigue)
        self._dar_paso(self._atender_pedido_de_la_pantalla)
        estado = None
        try:
            estado = self.estado()
        except Exception as e:
            self._avisar_fallo("estado", e)
        if estado is not None:
            self._dar_paso(self._confirmar_actualizacion, estado)
            self._dar_paso(self._dejar_latido_en_el_log, estado)
            self._dar_paso(self._publicar_estado, estado)
        self._dar_paso(self._atender_la_red)
        self._dar_paso(self._vigilar_la_config_del_broker)
        if self._revision_de_hilos.permite():
            self._dar_paso(self.sio.rabbit_handler.revivir)
            self._dar_paso(self._revivir_la_impresion)

    def _avisar_que_sigue(self):
        if self._aviso_de_vuelta is not None:
            self._aviso_de_vuelta()

    @staticmethod
    def _revivir_la_impresion():
        from fiscalberry.common.ComandosHandler import revivir_print_spooler
        revivir_print_spooler()

    def _dar_paso(self, paso, *args):
        """Un paso que falla no puede frenar a los demás ni al servicio."""
        try:
            paso(*args)
        except Exception as e:
            self._avisar_fallo(paso.__name__, e)

    def _avisar_fallo(self, nombre, error):
        # Como mucho una vez por minuto por paso: el bucle da una vuelta por
        # segundo y un fallo que se repite llenaría el log.
        ahora = time.monotonic()
        ultimo = self._fallos_avisados.get(nombre)
        if ultimo is not None and ahora - ultimo < 60:
            return
        self._fallos_avisados[nombre] = ahora
        logger.error(f"Error en el bucle del servicio ({nombre}): {error}", exc_info=True)

    def _atender_la_red(self):
        """Reacciona cuando el sistema avisa que la red se fue, volvió o cambió."""
        novedad = self._monitor.novedad()
        hay_red = self._monitor.hay_red()
        se_fue = hay_red is False and self._habia_red is not False
        self._habia_red = hay_red
        mqtt = self.sio.rabbit_handler

        if se_fue:
            logger.warning("Red: el equipo se quedó sin red")
            # Los sockets de la red que se fue no sirven más. Sin cerrarlos,
            # las conexiones figuran establecidas hasta que vence su ping.
            self.sio.reconectar(SIN_RED)
            mqtt.reconectar(SIN_RED)
        if novedad is None:
            return

        logger.info(f"Red: {novedad}")
        # En los dos casos vale la pena probar ya, sin cumplir la espera.
        self._reintentos.adelantar()
        if novedad == VOLVIO_LA_RED:
            mqtt.adelantar_reintento(novedad)
        elif novedad == CAMBIO_DE_RED:
            # Los sockets de la red anterior quedaron muertos aunque parezcan
            # abiertos: no se espera a que venza su ping.
            self.sio.reconectar(novedad)
            mqtt.reconectar(novedad)

    def _vigilar_la_config_del_broker(self):
        """
        Recicla Socket.IO cuando hace falta que el servidor vuelva a mandar
        `start_rabbit`, que es la única forma de recibir la configuración del
        broker MQTT:

        - El broker rechazó las credenciales: hacen falta unas nuevas.
        - MQTT no está conectado y el servidor no mandó `start_rabbit` por
          esta conexión.

        Con MQTT conectado no falta nada y no se recicla nunca. Cada motivo
        tiene su dosificador: reciclar corta un canal sano, así que se hace
        espaciado, y sin tope de intentos (el servidor puede tardar horas en
        arreglarse y el equipo tiene que seguir probando).
        """
        if not self.sio.estado()["conectado"]:
            # Sin conexión no hay nada que reciclar: el próximo intento ya trae
            # su `start_rabbit`.
            return

        ahora = self._reloj()
        mqtt = self.sio.rabbit_handler
        if mqtt.esta_conectado():
            self._reciclado_por_credenciales.reiniciar()
            self._config_del_broker_esta_al_dia(ahora)
            return
        if mqtt.necesita_credenciales():
            if self._reciclado_por_credenciales.permite():
                self.sio.reconectar("el broker rechazó las credenciales")
            return

        esperando = self.sio.segundos_esperando_start_rabbit()
        # Sin vincular el servidor no lo manda, y está bien.
        if esperando is None or not self.configberry.is_comercio_adoptado():
            self._config_del_broker_esta_al_dia(ahora)
            return
        # Los segundos corren desde que empezó a faltar: desde que conectó,
        # desde que vincularon el equipo o desde que se cayó MQTT, lo último
        # que haya pasado.
        if self._config_del_broker_al_dia is not None:
            esperando = min(esperando, ahora - self._config_del_broker_al_dia)
        if (esperando >= self.SEGUNDOS_SIN_START_RABBIT
                and self._reciclado_sin_start_rabbit.permite()):
            self.sio.reconectar(
                f"el servidor no mandó la configuración del broker en {esperando:.0f}s")

    def _config_del_broker_esta_al_dia(self, ahora):
        self._config_del_broker_al_dia = ahora
        self._reciclado_sin_start_rabbit.reiniciar()

    def _confirmar_actualizacion(self, estado):
        # Primera conexión efectiva: el servicio anda de verdad, así que si
        # veníamos de actualizar, la damos por buena y se borra el respaldo. Si
        # nunca llegamos acá, al tercer arranque fallido el binario anterior
        # vuelve solo.
        if self._update_confirmed or not estado["sio_connected"]:
            return
        self._update_confirmed = True
        try:
            from fiscalberry.common.updater.service import on_services_ready
            on_services_ready()
        except Exception as e:
            logger.debug(f"No se pudo confirmar la actualización: {e}")

    def _dejar_latido_en_el_log(self, estado):
        # Un servicio sano e inactivo no escribe NADA, así que un log sin
        # líneas no distingue "anduvo toda la noche" de "Android lo mató a los
        # 10 minutos". Con esto, la última marca de tiempo dice hasta cuándo
        # estuvo vivo, y en qué estado — que es justo lo que hace falta para
        # diagnosticar el comportamiento con la pantalla apagada. El primero
        # sale enseguida: deja constancia de que el ciclo arrancó.
        ahora = time.monotonic()
        if (self._ultimo_latido is not None
                and ahora - self._ultimo_latido < self.HEARTBEAT_LOG_SECONDS):
            return
        self._ultimo_latido = ahora
        minutos = int((ahora - self._inicio) / 60)
        sio = estado["sio"]
        socketio = f"conectado por {sio['transporte']}" if sio["conectado"] else "DESCONECTADO"
        mqtt = "conectado" if estado["mqtt_connected"] else "DESCONECTADO"
        red = {True: "sí", False: "NO"}.get(estado["red"], "sin datos")
        logger.info(
            f"Servicio vivo (hace {minutos} min) | SocketIO: {socketio} | "
            f"MQTT: {mqtt} | red: {red}"
        )

    def _start_updater(self):
        """
        Arranca el hilo de auto-actualización.

        Que falle no puede impedir que el servicio de impresión levante: un
        problema en el updater dejaría al local sin imprimir, que es mucho peor
        que quedarse en una versión vieja.
        """
        try:
            from fiscalberry.common.updater.service import UpdaterService
            self.updater = UpdaterService(
                config=self.configberry,
                shutdown_cb=self._shutdown_for_update,
            )
            self.updater.start()
        except Exception as e:
            logger.warning(f"No se pudo iniciar el auto-actualizador: {e}")

    def _stop_updater(self):
        if self.updater is not None:
            try:
                self.updater.stop()
            except Exception as e:
                logger.debug(f"Error deteniendo el actualizador: {e}")

    def _start_heartbeat(self):
        """
        Arranca el heartbeat MQTT si `[Heartbeat] enabled = true` (opt-in).

        Que falle no puede impedir que el servicio de impresión levante.
        """
        try:
            from fiscalberry.common.heartbeat import HeartbeatPublisher
            from fiscalberry.common.ComandosHandler import get_print_spooler
            self._stop_heartbeat()
            self.heartbeat = HeartbeatPublisher(
                configberry=self.configberry,
                process_handler=self.sio.rabbit_handler,
                spooler_getter=get_print_spooler,
            )
            self.heartbeat.start()
        except Exception as e:
            logger.warning(f"No se pudo iniciar el heartbeat: {e}")

    def _stop_heartbeat(self):
        heartbeat = getattr(self, 'heartbeat', None)
        if heartbeat is not None:
            try:
                heartbeat.stop()
            except Exception as e:
                logger.debug(f"Error deteniendo el heartbeat: {e}")
            self.heartbeat = None

    def _start_print_spooler(self):
        """
        Fuerza la creación (lazy hasta ahora) del spooler durable al arrancar
        el servicio, en vez de esperar al primer ticket que llegue por MQTT.

        Dos motivos (issue #166):
          1. Loguear al arrancar si quedó algo sin imprimir de la sesión
             anterior — hoy eso solo pasaba dentro de `DurablePrintSpooler.
             __init__`, que nadie disparaba hasta el primer print.
          2. Que `_stop_print_spooler()` tenga algo que cerrar de forma
             ordenada aunque el equipo nunca haya recibido un ticket.

        Que falle no puede impedir que el resto del servicio levante: sin
        spooler el camino de impresión igual funciona (falla recién al
        encolar), y eso es preferible a que el servicio no arranque.
        """
        try:
            from fiscalberry.common.ComandosHandler import get_print_spooler
            get_print_spooler()
        except Exception as e:
            logger.warning(f"No se pudo iniciar el spooler durable: {e}")

    def _atender_pedido_de_la_pantalla(self):
        """«Imprimir todos» y «Descartar», pedidos desde la pantalla de Android."""
        from fiscalberry.common.ComandosHandler import ejecutar_comando_de_cola
        if atender_pedido(ejecutar_comando_de_cola):
            # La cola cambió: que la pantalla lo vea ya.
            self._ultima_publicacion = None

    def _stop_print_spooler(self):
        """
        Cierre ordenado del spooler durable (issue #165, propuesta 3).

        Antes el proceso terminaba con `os._exit()` sin tocar el spooler en
        absoluto. Con PRAGMA synchronous=FULL los jobs ya son durables sin
        esto, pero cerrar bien evita dejar el WAL creciendo entre reinicios
        (ej. cada auto-actualización).
        """
        try:
            from fiscalberry.common.ComandosHandler import shutdown_print_spooler
            shutdown_print_spooler()
        except Exception as e:
            logger.debug(f"Error deteniendo el spooler durable: {e}")

    def _shutdown_for_update(self):
        """Cierre ordenado para que arranque la versión nueva."""
        logger.warning("Cerrando el servicio para tomar la versión actualizada.")
        try:
            self._stop_services_only(termina_el_proceso=True)
        finally:
            os._exit(0)

    def _shutdown_for_restart(self):
        """Cierre ordenado para que el supervisor (systemd) lo vuelva a levantar."""
        logger.warning("Reiniciando el servicio por pedido remoto.")
        try:
            self._stop_services_only(termina_el_proceso=True)
        finally:
            os._exit(0)

    def _is_gui_mode(self):
        """Detecta si la aplicación está ejecutándose en modo GUI."""
        try:
            # Intentar importar kivy para verificar si está disponible
            import kivy
            from kivy.app import App
            # Si hay una app de Kivy ejecutándose, estamos en modo GUI
            return App.get_running_app() is not None
        except ImportError:
            # Si no se puede importar Kivy, definitivamente es CLI
            return False
        except:
            # Si hay cualquier otro error, asumir CLI
            return False

    def stop(self):
        """Detiene los servicios. Fuera de la GUI, además termina el proceso."""
        self._stop_services_only()
        if self._is_gui_mode():
            # La aplicación maneja su propio cierre desde on_stop(): cerrar
            # Kivy desde acá entraría en recursión.
            return True
        sys.exit(0)

    def stop_for_gui(self):
        """Detiene los servicios sin terminar el proceso."""
        return self._stop_services_only()

    def _stop_services_only(self, termina_el_proceso=False):
        """
        Detiene los servicios y borra el archivo de estado: no van a volver a
        arrancar sin que alguien lo pida. No termina el proceso; con
        `termina_el_proceso`, quien llama lo hace a continuación y el estado
        no se vuelve a escribir.
        """
        self.detener_para_reiniciar()
        # No dejar un estado que diga "conectado" con el servicio ya detenido.
        with self._estado_lock:
            if termina_el_proceso:
                ServiceController._estado_cerrado = True
            clear_status()
        return True

    def detener_para_reiniciar(self):
        """
        La única rutina de detención; todas las formas de detener pasan por
        acá. No termina el proceso.

        No borra el archivo de estado. Llamada directamente es para quien
        corre `start()` en un bucle y va a arrancar los servicios de nuevo en
        este mismo proceso: el proceso sigue a cargo de imprimir, y sin el
        archivo la pantalla lo daría por caído. Ver `publicar_espera`.
        """
        with ServiceController._detencion_lock:
            logger.debug("Deteniendo los servicios...")
            self._stop_updater()
            self._stop_heartbeat()
            # Antes que _stop_event (#224): con él termina el bucle principal,
            # que es el que publica el estado, y en la CLI el proceso, aunque
            # el spooler siga esperando al trabajo en vuelo.
            self._stop_print_spooler()
            self._stop_event.set()
            self._cerrar_conexiones()
            logger.info("Servicios detenidos.")

    def _cerrar_conexiones(self):
        with self._conexion_lock:
            self.sio.stop()

        hilo = self.socketio_thread
        if hilo and hilo.is_alive() and hilo is not threading.current_thread():
            hilo.join(timeout=5)
            if hilo.is_alive():
                logger.warning("SIO thread did not stop within the timeout period.")

        if self.discover_thread and self.discover_thread.is_alive():
            logger.debug("Stopping discover thread...")
            self.discover_thread.join(timeout=2)
            if self.discover_thread.is_alive():
                logger.warning("Discover thread did not stop within the timeout period.")
