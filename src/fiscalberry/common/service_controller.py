from fiscalberry.common.fiscalberry_logger import getLogger
import sys
import os
import signal
import socketio
from fiscalberry.common.fiscalberry_sio import FiscalberrySio
from fiscalberry.common.discover import send_discover_hasta_registrar, send_discover_in_thread
from fiscalberry.common.Configberry import Configberry
from fiscalberry.common.service_status import write_status, clear_status, atender_pedido
import time
import threading

logger = getLogger("ServiceController")

class ServiceController:
    """
    Controla el inicio y detención del servicio socketio de Fiscalberry.
    El servicio controla 2 cosas: por un lado el socketio queda como daemond, el discover se ejecuta y finaliza.
    SocketIO sirve para mensajear y recibir mensajes de la aplicación cliente. Sirve para comunicarse y enviarle comandos de managment bidireccionales.
        Por ejemplo un event importante que tiene el servicio de SocketIO es inicializar el cliente de RabbitMQ (RabbitMQProcessHandler)
    El discover:  es un request donde envia informacion como la IP, el UUID y datos de las impresoras instaladas en esta PC. Envia el request y el thread deberia finalizar.
    
    El servicio de socketio queda corriendo en segundo plano y se encarga de recibir mensajes y enviar respuestas.
    """
    
    sio: FiscalberrySio = None
    _instance = None

    # Watchdog: segundos con MQTT caído (y SIO "conectado") antes de asumir
    # conexión zombie y forzar la reconexión completa de SocketIO.
    SIO_ZOMBIE_RABBIT_DOWN_SECONDS = 180
    # Tope de reciclados seguidos sin que MQTT levante. Si reciclar el socket no
    # resuelve, el problema está en el broker: seguir cortando SIO solo agrega
    # carga al backend (y a escala de flota, justo cuando la infra ya está mal).
    SIO_ZOMBIE_MAX_RECONNECTS = 3
    # Cada cuánto publica el estado para que lo lea la UI (otro proceso).
    STATUS_WRITE_INTERVAL_SECONDS = 5
    # Cada cuánto deja un latido en el log. Sirve para saber, leyendo el log
    # al otro día, hasta qué hora estuvo vivo el servicio y en qué estado.
    HEARTBEAT_LOG_SECONDS = 300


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
            # NO se limpia _stop_event acá a propósito: si quedara algún hilo
            # vivo de la vuelta anterior, des-señalizar el stop hace que siga
            # corriendo. start() estrena uno igual, ya con los hilos viejos
            # joineados.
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
            from fiscalberry.common.fiscalberry_sio import FiscalberrySio
            FiscalberrySio.reset_singleton()
        except Exception:
            pass
    
    def __init__(self):
        # getattr (no hasattr): reset_singleton() setea initialized=False y el
        # atributo sigue existiendo — con hasattr el re-init jamás ocurría.
        if getattr(self, 'initialized', False):
            return

        self.initialized = True
        self.socketio_thread = None
        self.discover_thread = None
        self._zombie_reconnects = 0
        self.updater = None
        self.heartbeat = None
        # Una actualización recién se da por buena cuando el servicio conecta.
        # Ver updater/commit_guard.py: "el binario ejecuta" no es lo mismo que
        # "el servicio funciona", y solo lo segundo evita la reversión.
        self._update_confirmed = False

        try:
            self.configberry = Configberry()
            self._stop_event = threading.Event()
            self.initial_retries = 0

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

    def _setup_signal_handlers(self):
        """Configura los manejadores de señales para detener limpiamente."""
        # Guardar las referencias a los manejadores originales
        self._original_sigint_handler = signal.getsignal(signal.SIGINT)
        self._original_sigterm_handler = signal.getsignal(signal.SIGTERM)
        
        # Registrar nuestros manejadores
        signal.signal(signal.SIGINT, self._signal_handler)
        signal.signal(signal.SIGTERM, self._signal_handler)
        
    def _signal_handler(self, sig, frame):
        """Manejador de señales para cierre graceful."""
        logger.debug(f"Recibida señal {signal.Signals(sig).name}. Deteniendo servicios...")
        
        # Solicitar detención limpia (sin sys.exit)
        self._stop_services_only()
        
        # Terminar inmediatamente después de la limpieza
        logger.info("Terminando aplicación...")
        os._exit(0)  # Terminar de forma inmediata y definitiva

    def is_service_running(self):
        """Verifica si el servicio ya está en ejecución."""
        # Verifica si el hilo está activo
        if self.socketio_thread and self.socketio_thread.is_alive():
            return True
        return False

    def isSocketIORunning(self):
        """
        Verifica si el hilo de SIO está en ejecución.
        """
        return self.sio.isSioRunning()
    
    def isRabbitRunning(self):
        """
        Verifica si el hilo de RabbitMQ está en ejecución.
        """
        return self.sio.isRabbitMQRunning()
    
    def toggle_service(self):
        """Alterna el estado del servicio."""
        if self.is_service_running():
            logger.debug("Deteniendo el servicio...")
            return self.stop()
        else:
            logger.debug("Iniciando el servicio...")
            return self.start()

    def _sio_looks_zombie(self, rabbit_down_since):
        """
        True solo si conviene forzar la reconexión de SocketIO.

        Exige TRES condiciones, porque cortar una conexión sana es caro (por el
        canal SIO también llegan comandos de impresión, y cada reconexión hace
        que el backend reenvíe start_rabbit → reinicio del consumer):

        1. MQTT lleva caído más de SIO_ZOMBIE_RABBIT_DOWN_SECONDS.
        2. SocketIO se cree CONECTADO. Si SIO ya sabe que está caído, su propio
           ciclo de reconexión se encarga; el caso zombie es justamente que el
           flag diga conectado sobre un socket muerto. Sin este chequeo, un
           broker MQTT caído (mantenimiento, firewall del local) hacía que todos
           los dispositivos reciclaran SIO cada 3 minutos contra el backend.
        3. Comercio adoptado: antes de la adopción MQTT no corre legítimamente.

        Además se corta tras SIO_ZOMBIE_MAX_RECONNECTS intentos seguidos sin
        que MQTT levante: si reciclar no ayuda, el problema no es el socket.
        """
        if rabbit_down_since is None:
            return False
        if time.monotonic() - rabbit_down_since <= self.SIO_ZOMBIE_RABBIT_DOWN_SECONDS:
            return False
        if self._zombie_reconnects >= self.SIO_ZOMBIE_MAX_RECONNECTS:
            return False
        if not self.configberry.is_comercio_adoptado():
            return False
        if self.sio.isRabbitMQRunning():
            return False
        return self.sio.isSioConnected()

    def _run_sio_instance(self):
        """Ejecuta una instancia/conexión de FiscalberrySio y ESPERA a que termine."""
        sio_internal_thread = None # Para almacenar el hilo devuelto por sio.start()
        try:
            # sio.start() crea y arranca el hilo interno (_run) y lo devuelve
            sio_internal_thread = self.sio.start()

            # ¡IMPORTANTE! Esperar a que el hilo interno de SIO termine.
            if sio_internal_thread and isinstance(sio_internal_thread, threading.Thread):
                # Usar join con timeout para poder verificar periódicamente si hay una solicitud de stop
                while sio_internal_thread.is_alive() and not self._stop_event.is_set():
                    sio_internal_thread.join(timeout=1.0)
                
                if self._stop_event.is_set() and sio_internal_thread.is_alive():
                    logger.debug("Stop event detected during SIO internal thread join")
                else:
                    logger.debug("FiscalberrySio internal thread finished.")
            else:
                logger.warning("self.start() did not return a running thread to wait for.")

        except socketio.exceptions.ConnectionError as e:
            logger.error(f"SIO Connection Error in instance thread: {e}", exc_info=False)
        except Exception as e:
            logger.error(f"Unhandled Exception in SIO instance thread: {e}", exc_info=True)
        finally:
            logger.debug("Exiting _run_sio_instance.")

    # Un poco más que el timeout HTTP del discover (30s): no bloquear para
    # siempre si la red cuelga, pero sí darle al POST la chance de terminar.
    DISCOVER_WAIT_TIMEOUT = 35

    def _esperar_discover(self):
        """Espera a que termine el discover antes de conectar SocketIO."""
        hilo = self.discover_thread
        if not hilo:
            return
        hilo.join(timeout=self.DISCOVER_WAIT_TIMEOUT)
        if hilo.is_alive():
            logger.warning(
                "El discover sigue en curso tras %ss; se conecta SocketIO igual.",
                self.DISCOVER_WAIT_TIMEOUT)

    # Si falla el discover del arranque: primer reintento y tope de la espera.
    DISCOVER_REINTENTO_SECONDS = 60
    DISCOVER_REINTENTO_MAX_SECONDS = 600

    def _seguir_con_el_discover(self, stop_event):
        """
        El discover del arranque falló: se sigue intentando en otro hilo.

        Con la PC ya vinculada nadie más lo manda, y Paxapós se quedaría con la
        versión y los comandos de antes hasta el próximo reinicio. Sin vincular
        no hace falta: la pantalla de vinculación manda el suyo.
        """
        try:
            if not self.configberry.is_comercio_adoptado():
                return
        except Exception as e:
            logger.debug(f"No se sabe si la PC está vinculada: {e}")
        logger.warning(f"Falló el discover del arranque: se reintenta en {self.DISCOVER_REINTENTO_SECONDS} s")
        threading.Thread(target=self._reintentar_discover, args=(stop_event,),
                         name="discover-reintento", daemon=True).start()

    def _reintentar_discover(self, stop_event):
        # Primero se espera: ahora está conectando SocketIO, y el discover no
        # puede salir a la vez (ver start()).
        if not stop_event.wait(self.DISCOVER_REINTENTO_SECONDS):
            send_discover_hasta_registrar(stop_event,
                                          espera_inicial=self.DISCOVER_REINTENTO_SECONDS * 2,
                                          espera_max=self.DISCOVER_REINTENTO_MAX_SECONDS)

    def start(self):
        """Inicia y mantiene vivo el proceso de conexión SIO."""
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

        # Uno nuevo y no clear(): un discover colgado de antes de detener tiene
        # que seguir viendo el suyo activado.
        stop_event = self._stop_event = threading.Event()
        self.initial_retries = 0
        self._zombie_reconnects = 0

        if self._stop_event.is_set():
            logger.debug("Stop requested during initial check.")
            return

        # Enviar el discover al servidor
        self.discover_thread = send_discover_in_thread(
            al_fallar=lambda: self._seguir_con_el_discover(stop_event))
        self.discover_thread.start()

        self._start_updater()
        self._start_print_spooler()
        self._start_heartbeat()

        # SocketIO NO puede conectar mientras el discover está en vuelo.
        #
        # Los dos crean la Paxaprinter si no existe: el discover en el backend
        # PHP y el connect de SocketIO en el gateway de Nest (getOrCreate), y
        # `machine_uuid` no es único en la base. Lanzados a la vez, con un uuid
        # nuevo ambos ven "no existe" y crean DOS filas. Después la vinculación
        # adopta una (PHP toma la primera) y el gateway sigue mirando la otra,
        # sin comercio: nunca manda start_rabbit, la app se queda en "Vincular
        # comercio", y al volver a apretar el botón el servidor responde 404
        # "Paxaprinter ya adoptada".
        self._esperar_discover()

        # Bucle principal de reconexión
        while not self._stop_event.is_set():
            self.socketio_thread = threading.Thread(
                target=self._run_sio_instance,
                daemon=True
            )
            logger.info("* * * * * SocketIO thread start.")
            self.socketio_thread.start()

            # Watchdog anti-zombie: si SocketIO se cree conectado pero MQTT
            # lleva demasiado tiempo caído, lo más probable es un socket
            # half-open tras una suspensión (Doze en Android): el backend ve a
            # este cliente desconectado y nunca reenvía start_rabbit, así que
            # MQTT no se reconfigura jamás. Forzamos el cierre de SocketIO para
            # reciclar el ciclo completo (cliente nuevo + start_rabbit fresco).
            rabbit_down_since = None
            last_status_write = 0.0
            started_at = time.monotonic()
            # 0.0 fuerza un latido inmediato: deja constancia de que el
            # ciclo arrancó, sin esperar los primeros 5 minutos.
            last_heartbeat = 0.0
            while self.socketio_thread.is_alive() and not self._stop_event.is_set():
                self.socketio_thread.join(timeout=1.0)

                # Publicar estado para la UI: en Android corre en otro proceso y
                # no puede ver estos objetos.
                now = time.monotonic()
                if self._atender_pedido_de_la_pantalla():
                    last_status_write = 0.0
                if now - last_status_write >= self.STATUS_WRITE_INTERVAL_SECONDS:
                    last_status_write = now
                    try:
                        from fiscalberry.common.ComandosHandler import print_status_snapshot
                        write_status(
                            sio_connected=self.sio.isSioConnected(),
                            mqtt_connected=self.sio.isRabbitMQRunning(),
                            extra=print_status_snapshot(),
                        )
                    except Exception as e:
                        logger.debug(f"No se pudo publicar el estado: {e}")

                # Primera conexión efectiva: el servicio anda de verdad, así que
                # si veníamos de actualizar, la damos por buena y se borra el
                # respaldo. Si nunca llegamos acá, al tercer arranque fallido el
                # binario anterior vuelve solo.
                if not self._update_confirmed and self.sio.isSioConnected():
                    self._update_confirmed = True
                    try:
                        from fiscalberry.common.updater.service import on_services_ready
                        on_services_ready()
                    except Exception as e:
                        logger.debug(f"No se pudo confirmar la actualización: {e}")

                # Latido periódico al log. Un servicio sano e inactivo no escribe
                # NADA, así que un log sin líneas no distingue "anduvo toda la
                # noche" de "Android lo mató a los 10 minutos". Con esto, la
                # última marca de tiempo dice hasta cuándo estuvo vivo, y en qué
                # estado — que es justo lo que hace falta para diagnosticar el
                # comportamiento con la pantalla apagada.
                if now - last_heartbeat >= self.HEARTBEAT_LOG_SECONDS:
                    last_heartbeat = now
                    minutos = int((now - started_at) / 60)
                    logger.info(
                        f"Servicio vivo (hace {minutos} min) | SocketIO: "
                        f"{'conectado' if self.sio.isSioConnected() else 'DESCONECTADO'} | "
                        f"MQTT: {'conectado' if self.sio.isRabbitMQRunning() else 'DESCONECTADO'}"
                    )

                try:
                    if self._sio_looks_zombie(rabbit_down_since):
                        rabbit_down_since = None
                        self._zombie_reconnects += 1
                        logger.warning(
                            f"MQTT caído hace más de {self.SIO_ZOMBIE_RABBIT_DOWN_SECONDS}s con "
                            "SocketIO conectado: posible conexión zombie. Forzando reconexión "
                            f"completa de SocketIO (intento {self._zombie_reconnects}/"
                            f"{self.SIO_ZOMBIE_MAX_RECONNECTS})..."
                        )
                        self.sio.force_reconnect()
                    elif self.sio.isRabbitMQRunning():
                        rabbit_down_since = None
                        self._zombie_reconnects = 0
                    elif rabbit_down_since is None:
                        rabbit_down_since = time.monotonic()
                except Exception as e:
                    logger.error(f"Error en watchdog SIO/MQTT: {e}")

            logger.debug("SocketIO thread finished or stop requested.")

            if self._stop_event.is_set():
                logger.debug("Stop event received. Exiting SIO loop.")
                break

            logger.warning("SIO thread terminated. Reconnecting in 5 seconds...")
            # Interrumpible: un stop() durante la espera corta al instante.
            self._stop_event.wait(5.0)

        logger.debug("Fiscalberry SIO Service Loop finished.")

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
        from fiscalberry.common.ComandosHandler import ejecutar_comando_de_cola
        return atender_pedido(ejecutar_comando_de_cola)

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
            self._stop_services_only()
        finally:
            os._exit(0)

    def _shutdown_for_restart(self):
        """Cierre ordenado para que el supervisor (systemd) lo vuelva a levantar."""
        logger.warning("Reiniciando el servicio por pedido remoto.")
        try:
            self._stop_services_only()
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
        """Detiene el bucle de servicios y la instancia SIO."""
        # Detectar automáticamente si estamos en modo GUI o CLI
        if self._is_gui_mode():
            return self.stop_for_gui()
        else:
            return self.stop_for_cli()

    def stop_for_cli(self):
        """Detiene el bucle de servicios específicamente para modo CLI."""
        logger.debug("Requesting SIO services stop (CLI mode)...")
        self._stop_event.set()
        self._stop_updater()
        self._stop_heartbeat()
        self._stop_print_spooler()

        self.sio.stop()
        
        if self.socketio_thread and self.socketio_thread.is_alive():
            # Dar tiempo para que termine limpiamente
            for _ in range(5):  # Esperar hasta 5 segundos en incrementos de 1 segundo
                if not self.socketio_thread.is_alive():
                    break
                time.sleep(1)
                    
            if self.socketio_thread.is_alive():
                logger.warning("SIO thread did not stop within the timeout period.")
        else:
            logger.debug("SIO thread already stopped or not started.")
                
        # Detener el hilo de discover si está activo
        if self.discover_thread and self.discover_thread.is_alive():
            logger.debug("Stopping discover thread...")
            self.discover_thread.join(timeout=2)
            if self.discover_thread.is_alive():
                logger.warning("Discover thread did not stop within the timeout period.")
        else:
            logger.debug("Discover thread already stopped or not started.")
                
        logger.info("SIO services stopped (CLI mode).")
        
        # Para CLI usamos sys.exit(0)
        sys.exit(0)
        
        return True  # Esta línea ya no se ejecutará, pero la dejamos por compatibilidad

    def stop_for_gui(self):
        """Detiene el bucle de servicios específicamente para modo GUI."""
        logger.debug("Requesting SIO services stop (GUI mode)...")
        self._stop_event.set()
        self._stop_updater()
        self._stop_heartbeat()
        self._stop_print_spooler()

        self.sio.stop()
        
        if self.socketio_thread and self.socketio_thread.is_alive():
            # Dar tiempo para que termine limpiamente
            for _ in range(5):  # Esperar hasta 5 segundos en incrementos de 1 segundo
                if not self.socketio_thread.is_alive():
                    break
                time.sleep(1)
                    
            if self.socketio_thread.is_alive():
                logger.warning("SIO thread did not stop within the timeout period.")
        else:
            logger.debug("SIO thread already stopped or not started.")
                
        # Detener el hilo de discover si está activo
        if self.discover_thread and self.discover_thread.is_alive():
            logger.debug("Stopping discover thread...")
            self.discover_thread.join(timeout=2)
            if self.discover_thread.is_alive():
                logger.warning("Discover thread did not stop within the timeout period.")
        else:
            logger.debug("Discover thread already stopped or not started.")
                
        logger.info("SIO services stopped (GUI mode).")
        
        # Para GUI NO intentar cerrar Kivy desde aquí - evitar recursión
        # La aplicación GUI debe manejar su propio cierre desde on_stop()
        return True

    def _stop_services_only(self):
        """Detiene solo los servicios sin llamar a sys.exit() - para uso interno."""
        logger.debug("Requesting SIO services stop...")
        self._stop_updater()
        self._stop_heartbeat()
        # Antes que _stop_event (#224): con él termina el bucle principal y, en la
        # CLI, el proceso, aunque el spooler siga esperando al trabajo en vuelo.
        self._stop_print_spooler()
        self._stop_event.set()

        self.sio.stop()
        
        if self.socketio_thread and self.socketio_thread.is_alive():
            # Dar tiempo para que termine limpiamente
            for _ in range(5):  # Esperar hasta 5 segundos en incrementos de 1 segundo
                if not self.socketio_thread.is_alive():
                    break
                time.sleep(1)
                    
            if self.socketio_thread.is_alive():
                logger.warning("SIO thread did not stop within the timeout period.")
        else:
            logger.debug("SIO thread already stopped or not started.")
                
        # Detener el hilo de discover si está activo
        if self.discover_thread and self.discover_thread.is_alive():
            logger.debug("Stopping discover thread...")
            self.discover_thread.join(timeout=2)
            if self.discover_thread.is_alive():
                logger.warning("Discover thread did not stop within the timeout period.")
        else:
            logger.debug("Discover thread already stopped or not started.")
                
        # No dejar un estado que diga "conectado" con el servicio ya detenido.
        clear_status()

        logger.debug("SIO services stopped.")

        return True



