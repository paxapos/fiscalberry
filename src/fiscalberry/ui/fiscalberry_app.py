from kivy.config import Config

from fiscalberry.common.updater.install_kind import is_android

# En Android la pantalla casi no cambia (un estado que se renueva cada 2 s) y
# queda abierta todo el día en el mostrador. A 60 cuadros por segundo el bucle
# de Kivy despierta al procesador 60 veces por segundo para no dibujar nada;
# con este tope despierta la mitad y deslizar el registro se sigue viendo bien.
FPS_EN_ANDROID = 30


def configurar_kivy(en_android):
    """Tiene que correr antes de que se importe el resto de Kivy."""
    # Escape NO cierra la app. Por defecto Kivy cierra la ventana con Escape
    # (exit_on_escape=1), y en un local la tecla se toca todo el tiempo para
    # cerrar diálogos del punto de venta: si la ventana de Fiscalberry quedó al
    # frente, se dejaban de imprimir comandas por un Escape.
    Config.set("kivy", "exit_on_escape", "0")
    if en_android:
        Config.set("graphics", "maxfps", str(FPS_EN_ANDROID))


configurar_kivy(is_android())

from kivy.app import App  # noqa: E402
from kivy.uix.screenmanager import ScreenManager  # noqa: E402
from kivy.clock import Clock, mainthread  # noqa: E402
from kivy.lang import Builder  # noqa: E402
from kivy.properties import StringProperty, BooleanProperty, NumericProperty  # noqa: E402
from threading import Thread  # noqa: E402
import time  # noqa: E402
import sys  # noqa: E402
import os  # noqa: E402
import signal  # noqa: E402

from fiscalberry.common.Configberry import Configberry  # noqa: E402
from fiscalberry.common.fiscalberry_logger import getLogger, setup_file_logging  # noqa: E402
from fiscalberry.ui import estado_en_pantalla, servicio_de_impresion  # noqa: E402
from fiscalberry.ui.adopt_screen import AdoptScreen  # noqa: E402
from fiscalberry.ui.enlaces import POLITICA_DE_PRIVACIDAD, abrir_url  # noqa: E402
from fiscalberry.ui.log_screen import LogScreen  # noqa: E402
from fiscalberry.ui.main_screen import MainScreen  # noqa: E402
from fiscalberry.ui.segundo_plano import en_segundo_plano  # noqa: E402

# Log a archivo también desde la UI.
setup_file_logging(role="app")
from fiscalberry.version import VERSION  # noqa: E402

logger = getLogger("GUI.App")

# Cada cuánto la pantalla relee el estado del servicio.
SONDEO_SECONDS = 2


class FiscalberryApp(App):
    """
    La pantalla de Fiscalberry.

    En escritorio el servicio de impresión corre en este mismo proceso. En
    Android no: la pantalla solo muestra lo que publica el servicio (otro
    proceso, dueño de Socket.IO y de MQTT) y nunca abre conexiones del camino
    de impresión. Esa diferencia vive en `servicio_de_impresion`.
    """

    name = StringProperty("Servidor de Impresión")
    uuid = StringProperty("")
    host = StringProperty("")
    tenant = StringProperty("")
    siteName = StringProperty("")
    siteAlias = StringProperty("")
    version = StringProperty(VERSION)

    assetpath = os.path.join(os.path.dirname(__file__), "assets")

    # Configurar el icono de la aplicación para la barra de tareas (solo Desktop)
    icon = os.path.join(assetpath, "fiscalberry.ico")

    # El servicio está corriendo: es lo que dice el botón Iniciar/Detener.
    serviceRunning: bool = BooleanProperty(False)
    # Pidieron detenerlo y todavía no terminó (espera al ticket en curso).
    deteniendo_servicio = BooleanProperty(False)

    # Lo que se ve del servicio, calculado por estado_en_pantalla:
    #   'ok' verde, 'warn' ámbar, 'error' rojo.
    status_level = StringProperty("warn")
    status_message = StringProperty("Iniciando…")
    status_detail = StringProperty("")
    # Cada conexión por separado: con el servidor (Socket.IO) y la cola por la
    # que llegan los trabajos (MQTT).
    servidor_texto = StringProperty("")
    servidor_nivel = StringProperty("warn")
    impresion_texto = StringProperty("")
    impresion_nivel = StringProperty("warn")

    # Problema de impresión activo, en palabras simples (vacío = todo bien).
    # Tiene prioridad sobre el estado de conexión: si no sale el ticket, eso
    # es lo único que le importa al cajero.
    printer_problem_title = StringProperty("")
    printer_problem_message = StringProperty("")
    printer_problem_hint = StringProperty("")
    # Tickets en la cola; con el aviso a la vista habilita los botones.
    queued_jobs = NumericProperty(0)
    queue_busy = BooleanProperty(False)

    # Aviso de que Android puede frenar la impresión (vacío = todo bien), con
    # el texto del botón que lleva al ajuste que lo arregla.
    salud_mensaje = StringProperty("")
    salud_boton = StringProperty("")

    start_minimized = BooleanProperty(False)

    # Espacio que ocupan la barra de estado y la de navegación del sistema, en
    # píxeles. Desde Android 15 la app dibuja debajo de ellas (edge-to-edge), así
    # que las pantallas suman estos valores a su padding para no quedar tapadas.
    inset_top = NumericProperty(0)
    inset_bottom = NumericProperty(0)

    # Asistente de impresoras (#173): solo si se lo pide (ver onboarding.py).
    printer_wizard_available = BooleanProperty(False)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._stopping = False
        self._is_android = is_android()
        self._configberry = Configberry()
        self._servicio = servicio_de_impresion.crear(self._is_android)
        self._escucha = None
        self._hilo_de_escucha = None
        self._sondeo = None
        self._estaba_vinculado = self._configberry.is_comercio_adoptado()
        self._salud_problema = ""
        # De cuándo es la lectura de salud que se muestra (epoch).
        self._salud_al = 0.0
        self._abriendo_ajuste = False
        # Impresora Bluetooth configurada a la que no se puede imprimir porque
        # falta el permiso ("" si no hay): tiene su propio aviso.
        self._impresora_sin_bluetooth = ""
        self._hilo_de_android = None

        self.updatePropertiesWithConfig()

        # Acá, en el hilo principal: en escritorio el controlador instala sus
        # manejadores de señales (y después van los de la app, que son los que
        # tienen que quedar); en Android es el único hilo donde se encuentran
        # las clases de Java de la app.
        self._servicio.preparar()
        if not self._is_android:
            self._setup_signal_handlers()

    def build(self):
        """Arma las pantallas y decide en cuál se empieza."""
        self.title = "Servidor de Impresión"

        # Configurar el icono de la ventana de forma optimizada (solo Desktop)
        if not self._is_android:
            try:
                icon_path = os.path.join(self.assetpath, "fiscalberry.ico")
                if os.path.exists(icon_path):
                    self.icon = icon_path
                    # Configuración específica para Windows
                    if sys.platform == 'win32':
                        self._set_windows_icon(icon_path)
                else:
                    # Fallback a PNG si ICO no existe
                    png_icon = os.path.join(self.assetpath, "fiscalberry.png")
                    if os.path.exists(png_icon):
                        self.icon = png_icon
            except Exception as e:
                logger.error(f"Error configurando icono: {e}")

        Builder.load_file(os.path.join(os.path.dirname(__file__), "kv", "main.kv"))

        # Las impresoras se configuran en Paxapós; el asistente (#173) solo
        # existe con FISCALBERRY_PRINTER_WIZARD=1.
        try:
            from fiscalberry.common.onboarding import wizard_supported
            self.printer_wizard_available = (not self._is_android) and wizard_supported()
            if self.printer_wizard_available:
                Builder.load_file(os.path.join(os.path.dirname(__file__), "kv",
                                               "printer_setup.kv"))
        except Exception as e:
            logger.error(f"No se pudo preparar el asistente de impresoras: {e}")
            self.printer_wizard_available = False

        self._configberry.add_listener(self._al_cambiar_la_config)

        sm = ScreenManager()
        vinculacion = AdoptScreen(name='adopt')
        # Se escucha la vinculación recién cuando el servidor registró el
        # equipo (discover). Los dos crean el registro del equipo si no existe
        # y, lanzados a la vez, lo duplican (ver ServiceController.start).
        vinculacion.al_registrar = self._escuchar_la_vinculacion
        sm.add_widget(vinculacion)
        sm.add_widget(MainScreen(name='main'))
        sm.add_widget(LogScreen(name='logs'))
        if self.printer_wizard_available:
            from fiscalberry.ui.printer_setup_screen import PrinterSetupScreen
            sm.add_widget(PrinterSetupScreen(name='printer_setup'))

        # Configurar el cierre de ventana (solo Desktop)
        if not self._is_android:
            try:
                from kivy.core.window import Window
                Window.bind(on_request_close=self._on_window_close)
            except Exception as e:
                logger.debug(f"No se pudo configurar cierre de ventana: {e}")

        if self._configberry.is_comercio_adoptado():
            # Ya vinculado: a la principal (o al asistente de impresoras, si se
            # lo pidió y todavía no hay ninguna, #173).
            destino = self._pantalla_tras_adopcion()
            if destino == 'printer_setup':
                sm.get_screen('printer_setup').open_fresh()
            sm.current = destino
            self._servicio.asegurar()
            self._sondear()
        else:
            sm.current = 'adopt'

        return sm

    def _set_windows_icon(self, icon_path):
        """Configura el icono específicamente para Windows."""
        try:
            import platform
            if platform.system() == 'Windows':
                # Intentar configurar el icono usando kivy
                from kivy.core.window import Window
                Window.set_icon(icon_path)
                logger.debug("Icono de ventana configurado con Kivy")
                
                # Para el icono de la barra de tareas en Windows
                try:
                    import ctypes

                    # Obtener el handle de la ventana
                    hwnd = ctypes.windll.user32.GetActiveWindow()
                    if hwnd:
                        # Cargar el icono
                        hicon = ctypes.windll.user32.LoadImageW(
                            None, icon_path, 1, 0, 0, 0x00000010 | 0x00008000
                        )
                        if hicon:
                            # Configurar icono pequeño y grande
                            ctypes.windll.user32.SendMessageW(hwnd, 0x0080, 0, hicon)  # WM_SETICON, ICON_SMALL
                            ctypes.windll.user32.SendMessageW(hwnd, 0x0080, 1, hicon)  # WM_SETICON, ICON_BIG
                            logger.debug("Icono de barra de tareas configurado")
                except Exception as e:
                    logger.debug(f"No se pudo configurar icono de barra de tareas: {e}")
                    
        except Exception as e:
            logger.error(f"Error configurando icono de Windows: {e}")
    
    def refresh_system_insets(self, *args):
        """
        Recalcula el espacio de las barras del sistema.

        Se llama al arrancar, al volver de background y al rotar: los valores
        cambian con la orientación y con el modo de navegación (gestos vs
        botones). Se le pregunta a Android en otro hilo.
        """
        if not self._is_android:
            return
        from fiscalberry.ui.android_insets import get_system_insets

        en_segundo_plano(get_system_insets, self._aplicar_margenes, "margenes-del-sistema")

    def _aplicar_margenes(self, margenes):
        self.inset_top = margenes.get("top", 0)
        self.inset_bottom = margenes.get("bottom", 0)

    def on_start(self):
        """Se ejecuta después de que la aplicación inicie."""
        # Dejar libre el espacio de la barra de estado / navegación. Android 15
        # dibuja la app debajo de ellas y taparían la primera y última fila.
        self.refresh_system_insets()
        try:
            from kivy.core.window import Window

            Window.bind(on_resize=self.refresh_system_insets)
        except Exception as e:
            logger.debug(f"No se pudo escuchar el resize de la ventana: {e}")

        self._iniciar_sondeo()

        if self._is_android:
            # Acá, con la ventana ya creada: SDL pide su orientación al crearla
            # y pisaría esta.
            from fiscalberry.ui import giro_de_pantalla

            giro_de_pantalla.girar_como_el_equipo()
            self._revisar_android(pedir_permisos=True)
        else:
            # Configuración de icono para Desktop (Windows)
            try:
                icon_path = os.path.join(self.assetpath, "fiscalberry.ico")
                if os.path.exists(icon_path) and sys.platform == 'win32':
                    # Esperar un poco para que la ventana esté completamente inicializada
                    Clock.schedule_once(lambda dt: self._set_windows_icon_delayed(icon_path), 1)
            except Exception as e:
                logger.error(f"Error en on_start configurando icono: {e}")

            self._iniciar_bandeja()

            if self.start_minimized:
                if self._bandeja is not None:
                    logger.info("Fiscalberry arrancó con la sesión: queda en la "
                                "bandeja del sistema, con la ventana oculta.")
                elif sys.platform == 'win32':
                    # La ventana arrancó oculta (window_state=hidden) pero no
                    # hay ícono desde donde abrirla: se muestra minimizada.
                    Clock.schedule_once(self._mostrar_minimizada, 0)

    # ------------------------------------------------------------------
    # Bandeja del sistema y visibilidad de la ventana (escritorio)
    # ------------------------------------------------------------------

    _bandeja = None
    _aviso_segundo_plano_mostrado = False

    def _ventana(self):
        from kivy.core.window import Window
        return Window

    def _es_windows_escritorio(self):
        return sys.platform == 'win32' and not getattr(self, '_is_android', False)

    def _iniciar_bandeja(self):
        """Ícono en la bandeja (solo Windows). Sin él, la X minimiza."""
        if not self._es_windows_escritorio():
            return
        try:
            from fiscalberry.desktop.tray import BandejaDelSistema

            bandeja = BandejaDelSistema(
                al_abrir=self.mostrar_ventana,
                al_salir=self.salir_desde_bandeja,
                icono=os.path.join(self.assetpath, "fiscalberry.ico"),
                al_configurar=(self.abrir_asistente_desde_bandeja
                               if self.printer_wizard_available else None),
            )
            if bandeja.iniciar():
                self._bandeja = bandeja
                return
        except Exception as e:
            logger.error(f"Error iniciando la bandeja del sistema: {e}")
        logger.warning("Sin ícono en la bandeja: cerrar la ventana la va a "
                       "minimizar en vez de ocultarla.")

    def _bandeja_activa(self):
        bandeja = getattr(self, '_bandeja', None)
        return bool(bandeja is not None and bandeja.activa)

    def mostrar_ventana(self):
        """
        Muestra y trae al frente la ventana. Se puede llamar desde cualquier
        hilo: la bandeja y el pedido de una segunda instancia llegan en hilos
        propios, y la ventana solo se toca desde el hilo de Kivy.
        """
        Clock.schedule_once(self._mostrar_ventana_ahora, 0)

    def _mostrar_ventana_ahora(self, *_):
        ventana = self._ventana()
        for accion in ("show", "restore", "raise_window"):
            try:
                getattr(ventana, accion)()
            except Exception as e:
                logger.debug(f"Window.{accion}() falló: {e}")
        logger.info("Ventana de Fiscalberry mostrada.")

    def _mostrar_minimizada(self, *_):
        ventana = self._ventana()
        try:
            ventana.show()
            ventana.minimize()
            logger.info("Fiscalberry arrancó con la sesión, minimizado.")
        except Exception as e:
            logger.warning(f"No se pudo minimizar la ventana al iniciar: {e}")

    def salir_desde_bandeja(self):
        """
        "Salir (deja de imprimir)" ya confirmado. Corre en el hilo de la
        bandeja: el cierre ordenado del servicio puede tardar unos segundos y
        no tiene que congelar ni la bandeja ni la ventana.
        """
        logger.warning("Salida pedida desde la bandeja: Fiscalberry deja de "
                       "imprimir hasta que se vuelva a abrir.")

        def salir():
            try:
                self._servicio.detener()
            except Exception as e:
                logger.error(f"Error deteniendo los servicios al salir: {e}")
            try:
                bandeja = getattr(self, '_bandeja', None)
                if bandeja is not None:
                    bandeja.detener()
            finally:
                self._immediate_force_exit_standalone()

        Thread(target=salir, daemon=True, name="fiscalberry-salida").start()

    # ------------------------------------------------------------------
    # Estado del servicio en pantalla
    # ------------------------------------------------------------------

    def _iniciar_sondeo(self):
        if self._sondeo is None:
            self._sondeo = Clock.schedule_interval(self._sondear, SONDEO_SECONDS)
        self._sondear()

    def _sondear(self, *_):
        """
        El único lugar que lee el estado del servicio y lo pasa a la pantalla.
        Corre cada SONDEO_SECONDS, al arrancar y al volver al frente. Todo lo
        que hace es barato: un `stat` del config y leer un archivo chico.
        """
        try:
            # Lo que haya escrito el otro proceso (en Android, el servicio:
            # desvincular el equipo, pasarlo a otro local).
            self._configberry.refrescar()
            vinculado = self._configberry.is_comercio_adoptado()

            estado = self._servicio.leer_estado()
            falta = self._servicio.revisar(estado, vinculado)
            if self.deteniendo_servicio:
                # Mientras termina sigue conectado: mostrarlo "listo" confunde.
                self._mostrar(estado_en_pantalla.sin_servicio(estado_en_pantalla.DETENIENDO))
            elif falta is None:
                self._mostrar(estado_en_pantalla.resumir(estado))
            else:
                self._mostrar(estado_en_pantalla.sin_servicio(*falta))
            self.serviceRunning = self._servicio.corriendo()

            if self._is_android:
                self._mostrar_salud_publicada(estado)
            self._atender_la_vinculacion(estado, vinculado)
        except Exception as e:
            # Corre en el reloj de Kivy: una excepción acá tumbaría la app.
            logger.error(f"Error leyendo el estado del servicio: {e}", exc_info=True)

    def _mostrar(self, resumen):
        self.status_level = resumen.nivel
        self.status_message = resumen.mensaje
        self.status_detail = resumen.detalle
        self.servidor_texto, self.servidor_nivel = resumen.servidor
        self.impresion_texto, self.impresion_nivel = resumen.impresion
        self.printer_problem_title = resumen.problema_titulo
        self.printer_problem_message = resumen.problema_mensaje
        self.printer_problem_hint = resumen.problema_aviso
        self.queued_jobs = resumen.pendientes

    # ------------------------------------------------------------------
    # Vinculación
    # ------------------------------------------------------------------

    def _escuchar_la_vinculacion(self):
        """La pantalla de vinculación avisa que el servidor ya conoce el equipo."""
        self._atender_la_vinculacion(self._servicio.leer_estado(),
                                     self._configberry.is_comercio_adoptado())

    def _atender_la_vinculacion(self, estado, vinculado):
        sm = self.root
        if sm is None:
            return
        if vinculado:
            # Un equipo vinculado no se queda en la pantalla de vincular: es
            # lo que la saca de ahí cuando el aviso llegó estando en otra
            # pantalla (el registro) o lo escribió el otro proceso.
            if sm.current == "adopt":
                self.after_adoption()
            return
        # Con el servicio publicando (en Android, un equipo que desvincularon
        # con el servicio corriendo) es él quien recibe la vinculación, con
        # este mismo uuid: una segunda conexión acá no hace falta.
        if estado is None and sm.get_screen("adopt").registrado:
            self._pedir_la_escucha()

    def _pedir_la_escucha(self):
        if self._escucha is not None:
            # Si ya está escuchando no hace nada; si se cortó, vuelve a empezar.
            self._escucha.iniciar()
            return
        if self._hilo_de_escucha is not None:
            return

        def cargar():
            # Trae la librería de Socket.IO: en un equipo lento tarda, y no
            # tiene por qué congelar la pantalla.
            from fiscalberry.common.escucha_de_adopcion import EscuchaDeAdopcion

            return EscuchaDeAdopcion()

        def lista(escucha):
            self._escucha = escucha
            if not self._stopping and not self._configberry.is_comercio_adoptado():
                escucha.iniciar()

        self._hilo_de_escucha = en_segundo_plano(cargar, lista, "escucha-de-adopcion-carga")

    def _dejar_de_escuchar_la_vinculacion(self):
        escucha = getattr(self, "_escucha", None)
        if escucha is not None:
            escucha.detener()

    def _al_cambiar_la_config(self, datos):
        """Listener del config: llega en el hilo de quien lo escribió."""
        try:
            vinculado = self._configberry.is_comercio_adoptado()
            recien_vinculado = vinculado and not self._estaba_vinculado
            self._estaba_vinculado = vinculado
            if recien_vinculado:
                # Acá, sin importar qué pantalla esté al frente (puede ser el
                # registro) y sin esperar al hilo de la pantalla, que en
                # Android está detenido si la persona se fue al navegador a
                # vincular: si el sistema deja iniciarlo desde ahí, las
                # comandas salen aunque no vuelva a la app. Si no deja, se
                # inicia cuando vuelve.
                self._servicio.iniciar()
        except Exception as e:
            logger.error(f"Error atendiendo un cambio del config: {e}", exc_info=True)
        self._on_config_change(datos)

    # ------------------------------------------------------------------
    # Android: permisos y avisos de salud
    # ------------------------------------------------------------------

    def _revisar_android(self, pedir_permisos=False):
        """
        Lee cómo está el equipo para que el servicio siga vivo y si hay una
        impresora Bluetooth sin permiso; al arrancar, además, qué permisos
        falta pedir. Y pide el permiso de las impresoras enchufadas por USB.
        Le habla a Android: corre en otro hilo.
        """
        def revisar():
            from fiscalberry.android import salud
            from fiscalberry.common import usb_android_printer
            from fiscalberry.ui import permisos_android

            faltan = permisos_android.sin_pedir() if pedir_permisos else []
            # Con el diálogo por abrirse todavía nadie dijo que no.
            sin_bluetooth = "" if faltan else permisos_android.impresora_bluetooth_sin_permiso()
            # El cartel del USB es otro, del sistema: con el de los permisos de
            # la app por abrirse quedarían uno encima del otro. Cuando contestan
            # ese se vuelve a pasar por acá.
            if not faltan:
                usb_android_printer.pedir_permisos_pendientes()
            return salud.leer_salud(), time.time(), sin_bluetooth, faltan

        def revisado(leido):
            lectura, cuando, self._impresora_sin_bluetooth, faltan = leido
            self._mostrar_salud(lectura, cuando)
            if faltan:
                self._pedir_permisos(faltan)

        self._hilo_de_android = en_segundo_plano(revisar, revisado, "salud-android")

    def _pedir_permisos(self, permisos):
        """
        Abre el diálogo de permisos del sistema. Corre en el hilo de la
        pantalla, que es el único desde el que Android lo atiende (ver
        permisos_android).
        """
        from fiscalberry.ui import permisos_android

        def contestados():
            en_segundo_plano(lambda: permisos_android.anotar(permisos),
                             nombre="permisos-anotados")
            # Lo que acaban de permitir (las notificaciones) saca su aviso.
            self._revisar_android()

        logger.info(f"Se piden los permisos que faltan: {permisos}")
        permisos_android.pedir(contestados)

    def _mostrar_salud(self, lectura, cuando):
        from fiscalberry.ui import salud_en_pantalla

        aviso = salud_en_pantalla.aviso_para(lectura, self._impresora_sin_bluetooth)
        if aviso.problema != self._salud_problema:
            if aviso.problema:
                logger.warning(f"Aviso en pantalla: {aviso.mensaje}")
            else:
                logger.info("Ya no hay avisos de Android en pantalla.")
        self._salud_problema = aviso.problema
        self.salud_mensaje = aviso.mensaje
        self.salud_boton = aviso.boton
        self._salud_al = cuando

    def _mostrar_salud_publicada(self, estado):
        """
        La salud que publica el servicio, si es más nueva que la última leída
        acá. Es la que hace desaparecer el aviso de "Android frenó la
        impresión" cuando el servicio logra arrancar.
        """
        if not estado:
            return
        publicada, ts = estado.get("salud"), estado.get("ts")
        if isinstance(publicada, dict) and isinstance(ts, (int, float)) and ts > self._salud_al:
            self._mostrar_salud(publicada, ts)

    def resolver_problema_de_salud(self):
        """Botón del aviso: abre el ajuste de Android que arregla el problema."""
        problema = self._salud_problema
        # Con un pedido en curso no se hace otro: quedarían dos pantallas de
        # ajustes (o dos diálogos del sistema) una encima de la otra.
        if not problema or self._abriendo_ajuste:
            return
        self._abriendo_ajuste = True

        def abrir():
            from fiscalberry.android import salud
            from fiscalberry.ui import salud_en_pantalla

            try:
                return salud.abrir_ajuste(salud_en_pantalla.ajuste_de(problema))
            except Exception as e:
                logger.warning(f"No se pudo abrir el ajuste para '{problema}': {e}")
                return False

        def abierto(se_abrio):
            self._abriendo_ajuste = False
            if not se_abrio and self._salud_problema == problema:
                from fiscalberry.ui import salud_en_pantalla

                self.salud_mensaje = salud_en_pantalla.NO_SE_PUDO_ABRIR

        self._hilo_de_android = en_segundo_plano(abrir, abierto, "salud-ajuste")

    def on_pause(self):
        """
        Llamado cuando la app pasa a background en Android.
        Retornar True para permitir pause sin cerrar la app.
        """
        logger.debug("App pausada (background)")
        return True

    @mainthread
    def on_resume(self):
        """
        Llamado cuando la app vuelve de background en Android.

        CRÍTICO: Android destruye el contexto OpenGL (surfaceDestroyed en SDL).
        Un simple canvas.ask_update() NO es suficiente - debemos limpiar caches.

        El decorador @mainthread es OBLIGATORIO.
        """
        logger.debug("App resumida - recuperando contexto OpenGL")
        self._stopping = False

        if self._is_android:
            # En CADA vuelta al frente: si Android cerró el servicio mientras
            # la app estaba en segundo plano o con la pantalla apagada, este es
            # el momento en que el sistema deja iniciarlo. Con el servicio
            # corriendo el pedido no hace nada.
            try:
                if self._configberry.is_comercio_adoptado():
                    self._servicio.asegurar()
            except Exception as e:
                logger.warning(f"Error relanzando servicio Android en on_resume: {e}")

            # Pueden haber cambiado (rotación, modo de navegación, un permiso
            # dado desde los ajustes) mientras la app estuvo en segundo plano.
            self.refresh_system_insets()
            self._revisar_android()

        self._iniciar_sondeo()

        try:
            from kivy.core.window import Window
            from kivy.cache import Cache

            # Cuando SDL destruye la surface, las texturas en cache apuntan a
            # memoria inválida.
            for cache in ('kv.texture', 'kv.image', 'kv.atlas'):
                try:
                    Cache.remove(cache)
                except Exception:
                    pass

            Window.canvas.ask_update()

            def refresh_ui(dt):
                try:
                    Window.canvas.ask_update()
                    if self.root and hasattr(self.root, 'canvas'):
                        self.root.canvas.ask_update()
                except Exception as e:
                    logger.error(f"Error refrescando UI: {e}")

            # Múltiples refreshes para asegurar éxito
            Clock.schedule_once(refresh_ui, 0.1)
            Clock.schedule_once(refresh_ui, 0.3)
            Clock.schedule_once(refresh_ui, 0.5)
        except Exception as e:
            logger.error(f"Error en on_resume: {e}", exc_info=True)

    def _set_windows_icon_delayed(self, icon_path):
        """Configura el icono de Windows con un retraso para asegurar que la ventana esté lista."""
        try:
            if sys.platform == 'win32':
                import ctypes
                from ctypes import wintypes
                
                # Buscar la ventana de Fiscalberry
                def enum_windows_proc(hwnd, lParam):
                    length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
                    if length > 0:
                        buffer = ctypes.create_unicode_buffer(length + 1)
                        ctypes.windll.user32.GetWindowTextW(hwnd, buffer, length + 1)
                        if "Servidor de Impresión" in buffer.value or "Fiscalberry" in buffer.value:
                            # Cargar y configurar el icono
                            hicon = ctypes.windll.user32.LoadImageW(
                                None, icon_path, 1, 0, 0, 0x00000010 | 0x00008000
                            )
                            if hicon:
                                ctypes.windll.user32.SendMessageW(hwnd, 0x0080, 0, hicon)  # ICON_SMALL
                                ctypes.windll.user32.SendMessageW(hwnd, 0x0080, 1, hicon)  # ICON_BIG
                                logger.debug("Icono de barra de tareas configurado")
                            return False  # Detener enumeración
                    return True
                
                # Enumerar ventanas para encontrar la nuestra
                enum_windows_proc_type = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
                ctypes.windll.user32.EnumWindows(enum_windows_proc_type(enum_windows_proc), 0)
                
        except Exception as e:
            logger.error(f"Error configurando icono de barra de tareas: {e}")
        
    def updatePropertiesWithConfig(self):
        """
        Actualiza las propiedades de la aplicación con los valores de configuración.
        """
        try:
            self.uuid = self._configberry.get("SERVIDOR", "uuid", fallback="")
            self.host = self._configberry.get("SERVIDOR", "sio_host", fallback="")
            self.tenant = self._configberry.get("Paxaprinter", "tenant", fallback="")
            self.siteName = self._configberry.get("Paxaprinter", "site_name", fallback="")
            self.siteAlias = self._configberry.get("Paxaprinter", "alias", fallback="")
        except Exception as e:
            logger.error(f"Error config: {e}")
            # Establecer valores por defecto en caso de error
            self.uuid = ""
            self.host = ""
            self.tenant = ""
            self.siteName = ""
            self.siteAlias = ""

    # ------------------------------------------------------------------
    # Cola de impresión
    # ------------------------------------------------------------------

    def imprimir_pendientes(self):
        """Botón «Imprimir todos»: mismo camino que el comando imprimirPendientes."""
        self._accion_sobre_la_cola({"imprimirPendientes": True})

    def descartar_pendientes(self, hasta):
        """Mismo camino que el comando descartarPendientes."""
        self._accion_sobre_la_cola({"descartarPendientes": True, "hasta": hasta})

    def confirmar_descarte(self):
        """Botón «Descartar»: pide confirmación antes de vaciar la cola."""
        # Se descarta lo que había al tocar el botón, no lo que llegue después.
        hasta = int(time.time())
        self._confirmar(
            titulo='¿Descartar los tickets?',
            texto='Los tickets pendientes no se van a imprimir\n'
                  '(comandas y comprobantes).\n\n'
                  'No se puede deshacer.',
            boton='Descartar', accion=lambda: self.descartar_pendientes(hasta))

    @staticmethod
    def _confirmar(titulo, texto, boton, accion):
        from kivy.metrics import dp
        from kivy.uix.boxlayout import BoxLayout
        from kivy.uix.button import Button
        from kivy.uix.label import Label
        from kivy.uix.popup import Popup

        content = BoxLayout(orientation='vertical', padding=dp(10), spacing=dp(10))
        mensaje = Label(text=texto, halign='center', valign='middle')
        mensaje.bind(size=lambda w, size: setattr(w, 'text_size', size))
        content.add_widget(mensaje)
        botones = BoxLayout(size_hint_y=None, height=dp(48), spacing=dp(10))
        cancelar = Button(text='Cancelar')
        confirmar = Button(text=boton, background_color=(0.8, 0.2, 0.2, 1))
        botones.add_widget(cancelar)
        botones.add_widget(confirmar)
        content.add_widget(botones)

        popup = Popup(title=titulo, content=content,
                      size_hint=(0.9, 0.5), auto_dismiss=False)

        def _confirmado(*_):
            popup.dismiss()
            accion()

        cancelar.bind(on_release=popup.dismiss)
        confirmar.bind(on_release=_confirmado)
        popup.open()

    def _accion_sobre_la_cola(self, comando):
        """En escritorio el spooler es de este proceso; en Android, del servicio."""
        if self.queue_busy:
            return
        self.queue_busy = True
        try:
            if self._is_android:
                from fiscalberry.common import service_status

                self._esperar_respuesta_del_servicio(service_status.pedir_al_servicio(comando))
                return
            from fiscalberry.common.ComandosHandler import ejecutar_comando_de_cola

            respuesta = ejecutar_comando_de_cola(comando)
        except Exception as e:
            logger.error(f"Error sobre la cola de impresión: {e}", exc_info=True)
            respuesta = {"err": str(e)}
        self._terminar_accion_de_cola(respuesta)

    def _esperar_respuesta_del_servicio(self, pedido_id, intentos=40):
        def _revisar(_dt):
            from fiscalberry.common import service_status

            respuesta = service_status.leer_respuesta(pedido_id)
            if respuesta is not None:
                self._terminar_accion_de_cola(respuesta)
            elif intentos > 1:
                self._esperar_respuesta_del_servicio(pedido_id, intentos - 1)
            else:
                service_status.cancelar_pedido()
                self._terminar_accion_de_cola(None)

        Clock.schedule_once(_revisar, 0.5)

    def _terminar_accion_de_cola(self, respuesta):
        self.queue_busy = False
        if respuesta is None:
            texto = "El servicio de impresión no respondió. Probá de nuevo."
        elif respuesta.get("err"):
            texto = "No se pudo hacer. Probá de nuevo."
        elif respuesta["action"] == "descartarPendientes":
            n = respuesta["rta"]["discarded"]
            texto = "Se descartó 1 ticket." if n == 1 else f"Se descartaron {n} tickets."
        else:
            rta = respuesta["rta"]
            n = max(rta["pending_count"], rta["requeued_failed"] + rta["retried_now"])
            texto = ("Se mandó a imprimir 1 ticket." if n == 1
                     else f"Se mandaron a imprimir {n} tickets.")
        self._sondear()
        self._mostrar_aviso_de_cola(texto)

    def _mostrar_aviso_de_cola(self, texto):
        from kivy.metrics import dp
        from kivy.uix.boxlayout import BoxLayout
        from kivy.uix.button import Button
        from kivy.uix.label import Label
        from kivy.uix.popup import Popup

        content = BoxLayout(orientation='vertical', padding=dp(10), spacing=dp(10))
        etiqueta = Label(text=texto, halign='center', valign='middle')
        etiqueta.bind(size=lambda w, size: setattr(w, 'text_size', size))
        content.add_widget(etiqueta)
        boton = Button(text='Entendido', size_hint_y=None, height=dp(48))
        content.add_widget(boton)
        popup = Popup(title='Cola de impresión', content=content, size_hint=(0.9, 0.4))
        boton.bind(on_release=popup.dismiss)
        popup.open()

    @mainthread
    def _on_config_change(self, data):
        """
        Cambió el config: se actualiza lo que se muestra y, si el equipo quedó
        vinculado o desvinculado, se pasa a la pantalla que corresponde.
        """
        self.updatePropertiesWithConfig()

        sm = self.root
        if sm is None:
            return

        if self.tenant and self.tenant.strip():
            # Recién vinculado: salir de la pantalla de vinculación. Solo
            # desde ahí: cualquier otro cambio del config (guardar una
            # impresora en el asistente, un `configure` del backend) sacaba
            # a la persona de la pantalla en la que estaba.
            if sm.current == "adopt":
                self.after_adoption()
        elif sm.current != "adopt" and sm.has_screen("adopt"):
            # Lo desvincularon: a vincular de nuevo.
            sm.current = "adopt"
            # En Android se da cuenta solo y termina.
            if self._servicio.corre_en_este_proceso:
                self.on_stop_service()

    # -- Después de vincular y asistente de impresoras (#173) ---------------

    def _pantalla_tras_adopcion(self):
        """'main', o 'printer_setup' si se pidió el asistente y no hay impresoras."""
        if not self.printer_wizard_available:
            return "main"
        try:
            from fiscalberry.common.onboarding import should_show_wizard
            if should_show_wizard(self._configberry):
                return "printer_setup"
        except Exception as e:
            logger.error(f"No se pudo decidir si mostrar el asistente: {e}")
        return "main"

    def after_adoption(self):
        """
        El equipo se acaba de vincular: se arranca el servicio y se va a la
        pantalla principal (o al asistente de impresoras, si se lo pidió). El
        servicio (MQTT incluido) queda activo aunque se esté en el asistente.

        Lo disparan la pantalla de vinculación, el cambio de configuración y el
        sondeo: solo el primero que llega hace algo.
        """
        sm = self.root
        if sm is None or sm.current != "adopt":
            return
        self.updatePropertiesWithConfig()

        if self.printer_wizard_available:
            try:
                from fiscalberry.common.onboarding import OnboardingStore
                OnboardingStore().mark_pending()
            except Exception as e:
                logger.error(f"No se pudo marcar el asistente como pendiente: {e}")

        destino = self._pantalla_tras_adopcion()
        if destino == "printer_setup":
            sm.get_screen("printer_setup").open_fresh()
        sm.current = destino
        logger.info(f"Equipo vinculado: se sigue en '{destino}'")

        self.on_start_service()

    def abrir_politica_de_privacidad(self, enlace):
        """Si el equipo no tiene navegador, el enlace muestra la dirección."""
        if not abrir_url(POLITICA_DE_PRIVACIDAD):
            enlace.text = POLITICA_DE_PRIVACIDAD

    def open_printer_setup(self):
        """Botón "Impresoras" de la principal y de la bandeja, si se pidió el asistente."""
        sm = self.root
        if not self.printer_wizard_available or sm is None or not sm.has_screen("printer_setup"):
            return
        if not self._configberry.is_comercio_adoptado():
            sm.current = "adopt"
            return
        sm.get_screen("printer_setup").open_fresh()
        sm.current = "printer_setup"

    def abrir_asistente_desde_bandeja(self):
        """"Configurar impresoras" en la bandeja. Llega en el hilo de la bandeja."""
        self.mostrar_ventana()
        Clock.schedule_once(lambda _dt: self.open_printer_setup(), 0)

    def leave_printer_setup(self, motivo):
        """
        Fin del asistente. "Configurar después" lo deja omitido (se puede
        reabrir desde la pantalla principal o la bandeja); nada de esto toca
        el servicio.
        """
        try:
            from fiscalberry.common.onboarding import OnboardingStore
            from fiscalberry.common.printer_wizard import EXIT_SKIPPED

            store = OnboardingStore()
            if motivo == EXIT_SKIPPED:
                store.mark_skipped()
            else:
                store.mark_done()
        except Exception as e:
            logger.error(f"No se pudo actualizar el estado del asistente: {e}")
        if self.root is not None:
            self.root.current = "main"

    # ------------------------------------------------------------------
    # Iniciar y detener el servicio
    # ------------------------------------------------------------------

    def on_toggle_service(self):
        """
        Botón Iniciar/Detener de la pantalla principal. En Android detenerlo
        pide confirmación: es una tablet en el mostrador o la cocina, y un
        toque sin querer deja al local sin comandas.
        """
        if self.deteniendo_servicio:
            return
        if not self._servicio.corriendo():
            self.on_start_service()
        elif self._is_android:
            self._confirmar(
                titulo='¿Detener la impresión?',
                texto='Este equipo no va a imprimir hasta que toques\n'
                      '«Iniciar servicio» o lo reinicies.',
                boton='Detener', accion=self.on_stop_service)
        else:
            self.on_stop_service()

    def on_start_service(self):
        """
        Inicia el servicio de impresión: en escritorio, en este proceso; en
        Android, pidiéndole al sistema el servicio en primer plano. Con el
        servicio ya corriendo no hace nada.
        """
        # El servicio va a conectar con el mismo uuid: la conexión que
        # esperaba la vinculación no tiene que convivir con la suya.
        self._dejar_de_escuchar_la_vinculacion()
        self._servicio.iniciar()
        self._sondear()

    def on_stop_service(self):
        if self._stopping or self.deteniendo_servicio:
            return
        logger.info("Se detiene el servicio de impresión desde la pantalla.")
        self.deteniendo_servicio = True
        self._sondear()
        # En otro hilo: espera al ticket que se esté imprimiendo.
        en_segundo_plano(self._servicio.detener, self._servicio_detenido, "servicio-detener")

    def _servicio_detenido(self, _nada=None):
        self.deteniendo_servicio = False
        self._sondear()

    def restart_service(self):
        """Comando remoto `restart` con la ventana abierta (ver ComandosHandler)."""
        logger.info("Reinicio del servicio de impresión pedido desde el servidor.")
        self._servicio.reiniciar()

    def on_stop(self):
        """Este método se llama al cerrar la aplicación."""
        if self._stopping:
            return True

        logger.debug("App cerrándose...")
        self._stopping = True

        if self._sondeo is not None:
            self._sondeo.cancel()
            self._sondeo = None
        self._dejar_de_escuchar_la_vinculacion()

        # En Android el servicio de impresión es otro proceso y sigue
        # corriendo con la pantalla cerrada: desde acá no se lo toca.
        if self._servicio.corre_en_este_proceso:
            en_segundo_plano(self._servicio.detener, nombre="servicio-detener")

        logger.info("=== Finalizando Fiscalberry GUI ===")
        return True  # Dejar que Kivy maneje el cierre normalmente

    def _setup_signal_handlers(self):
        """Configurar manejadores de señales para cierre limpio."""
        try:
            def signal_handler(signum, frame):
                logger.warning(f"Señal {signum} recibida: se cierra Fiscalberry.")
                os._exit(0)

            # Registrar manejadores para las señales comunes
            signal.signal(signal.SIGINT, signal_handler)
            if hasattr(signal, 'SIGTERM'):
                signal.signal(signal.SIGTERM, signal_handler)
            if hasattr(signal, 'SIGBREAK'):  # Windows
                signal.signal(signal.SIGBREAK, signal_handler)

        except Exception as e:
            print(f"Error configurando manejadores de señales: {e}")
    
    def _on_window_close(self, *args, **kwargs):
        """
        Maneja el pedido de cierre de la ventana.

        Kivy manda `source="keyboard"` cuando el pedido viene de Escape; sin
        `**kwargs` eso era un TypeError que tumbaba la app entera.

        El cierre queda en el log a propósito: `os._exit()` no deja rastro, y un
        cierre hecho por alguien (X, Alt+F4, "Finalizar tarea") era indistinguible
        de un crash al mirar el registro.
        """
        from fiscalberry.desktop import tray

        accion = tray.accion_al_cerrar(
            es_windows=FiscalberryApp._es_windows_escritorio(self),
            bandeja_activa=FiscalberryApp._bandeja_activa(self),
            origen=kwargs.get("source"),
        )

        if accion == tray.IGNORAR:
            # Con exit_on_escape desactivado no debería llegar acá. Si llega, un
            # servidor de impresión no se cierra por una tecla.
            logger.info("Se ignoró un pedido de cierre por teclado (Escape).")
            return True

        if accion == tray.OCULTAR:
            # El servicio vive en este proceso: la ventana se esconde y MQTT,
            # el websocket y el spooler siguen. Se vuelve desde la bandeja o
            # abriendo Fiscalberry otra vez.
            self._ventana().hide()
            logger.info("Ventana oculta en la bandeja; Fiscalberry sigue "
                        "imprimiendo en segundo plano.")
            if not getattr(self, '_aviso_segundo_plano_mostrado', False):
                self._aviso_segundo_plano_mostrado = True
                self._bandeja.avisar(tray.AVISO_SEGUNDO_PLANO)
            return True

        if accion == tray.MINIMIZAR:
            self._ventana().minimize()
            logger.info("Ventana minimizada (sin bandeja); Fiscalberry sigue "
                        "imprimiendo.")
            return True

        logger.warning(
            "Ventana cerrada por el usuario (X, Alt+F4 o Finalizar tarea). "
            "No se imprimen comandas hasta volver a abrir Fiscalberry.")
        self._immediate_force_exit_standalone()
        return True

    def _immediate_force_exit_standalone(self):
        """Sale inmediatamente sin esperar procesos"""
        try:
            os._exit(0)  # Salida inmediata sin cleanup
        except Exception:
            sys.exit(1)
        
        


if __name__ == "__main__":
    FiscalberryApp().run()
