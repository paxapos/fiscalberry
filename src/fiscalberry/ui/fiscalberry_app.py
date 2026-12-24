# Escape NO cierra la app. Por defecto Kivy cierra la ventana con Escape
# (exit_on_escape=1), y en un local la tecla se toca todo el tiempo para cerrar
# diálogos del punto de venta: si la ventana de Fiscalberry quedó al frente, se
# dejaban de imprimir comandas por un Escape. Va antes de importar la App.
from kivy.config import Config
Config.set("kivy", "exit_on_escape", "0")

from kivy.app import App
from kivy.uix.screenmanager import ScreenManager
from fiscalberry.ui.main_screen import MainScreen
from fiscalberry.ui.login_screen import LoginScreen
from fiscalberry.ui.adopt_screen import AdoptScreen
from kivy.clock import Clock, mainthread
import threading
import queue
from fiscalberry.common.Configberry import Configberry
from fiscalberry.common.service_controller import ServiceController
from kivy.lang import Builder
from kivy.properties import StringProperty, BooleanProperty, NumericProperty
from fiscalberry.ui.log_screen import LogScreen
from threading import Thread
import time
import sys
import os
import signal

from fiscalberry.common.fiscalberry_logger import getLogger, setup_file_logging

# Log a archivo también desde la UI (comparte archivo con el servicio).
setup_file_logging(role="app")
from fiscalberry.version import VERSION

logger = getLogger("GUI.App")

class FiscalberryApp(App):
    name = StringProperty("Servidor de Impresión")
    uuid = StringProperty("")
    host = StringProperty("")
    tenant = StringProperty("")
    siteName = StringProperty("")
    siteAlias = StringProperty("")
    version = StringProperty( VERSION )

    
    
    assetpath = os.path.join(os.path.dirname(__file__), "assets")
    
    # Configurar el icono de la aplicación para la barra de tareas (solo Desktop)
    icon = os.path.join(assetpath, "fiscalberry.ico")
    
    # UI Minimalista - Propiedades de imágenes como strings vacíos
    # Mantener las propiedades para compatibilidad con archivos KV
    # pero con valores vacíos para no mostrar imágenes ni cargar texturas
    background_image = StringProperty("")
    logo_image = StringProperty("")
    disconnected_image = StringProperty("")
    connected_image = StringProperty("")
    
    sioConnected: bool = BooleanProperty(False)
    rabbitMqConnected: bool = BooleanProperty(False)

    # Estado del servicio local (Desktop) / foreground (Android).
    # Reactivo para que el botón Iniciar/Detener refleje el estado real.
    serviceRunning: bool = BooleanProperty(False)

    # Nivel global de salud para la UI status-centric:
    #   'ok'    -> ambos canales conectados (verde)
    #   'warn'  -> solo uno conectado (ámbar)
    #   'error' -> ningún canal conectado (rojo)
    status_level = StringProperty("error")

    status_message = StringProperty("Esperando conexión...")

    # Problema de impresión activo, en palabras simples (vacío = todo bien).
    # Tiene prioridad sobre el estado de conexión: si no sale el ticket, eso
    # es lo único que le importa al cajero.
    printer_problem_title = StringProperty("")
    printer_problem_message = StringProperty("")
    printer_problem_hint = StringProperty("")
    printer_has_problem = BooleanProperty(False)
    # Trabajos en la cola sin imprimir; con el aviso visible habilita los botones.
    queued_jobs = NumericProperty(0)
    queue_busy = BooleanProperty(False)
    logs = StringProperty("")  # Logs en tiempo real para MainScreen
    start_minimized = BooleanProperty(False)

    # Espacio que ocupan la barra de estado y la de navegación del sistema, en
    # píxeles. Desde Android 15 la app dibuja debajo de ellas (edge-to-edge), así
    # que las pantallas suman estos valores a su padding para no quedar tapadas.
    inset_top = NumericProperty(0)
    inset_bottom = NumericProperty(0)

    # Asistente de impresoras (#173): solo si se lo pide (ver onboarding.py).
    printer_wizard_available = BooleanProperty(False)

    # Botón "Iniciar/Detener servicio": solo en escritorio (ver _preparar_botonera).
    service_toggle_available = BooleanProperty(True)
    
    def __init__(self, **kwargs):
        logger.debug("Inicializando FiscalberryApp...")
        super().__init__(**kwargs)
        
        try:
            # Inicializar variables básicas primero
            self.message_queue = queue.Queue()
            self._stopping = False
            self._is_android = False
            logger.debug("Variables básicas inicializadas")
            
            # Detectar si estamos en Android de forma segura
            try:
                self._is_android = self._detect_android()
                logger.debug(f"Detección de Android: {self._is_android}")
            except Exception as e:
                logger.warning(f"Error detectando Android: {e}")
                self._is_android = False
            
            # CRÍTICO: Resetear singletons en Android para evitar estado corrupto
            # Cuando la app se cierra y reabre, el proceso Python puede sobrevivir
            # y los singletons mantienen estado previo causando freeze
            if self._is_android:
                try:
                    from fiscalberry.common import service_controller as sc_module
                    sc_module.ServiceController.reset_singleton()
                    logger.debug("Singletons reseteados para reinicio Android")
                except Exception as e:
                    logger.warning(f"Error reseteando singletons: {e}")
            
            # Solicitar permisos de Android de forma segura
            if self._is_android:
                logger.debug("✓ Ejecutando en Android")
                try:
                    self._request_android_permissions()
                except Exception as e:
                    logger.error(f"Error solicitando permisos Android: {e}")
            
            # Inicializar controladores de forma segura
            try:
                self._service_controller = ServiceController()
                logger.debug("ServiceController inicializado")
            except Exception as e:
                logger.error(f"Error inicializando ServiceController: {e}")
                self._service_controller = None
            
            try:
                self._configberry = Configberry()
                logger.debug("Configberry inicializado")
            except Exception as e:
                logger.error(f"Error inicializando Configberry: {e}")
                self._configberry = None

            # Actualizar propiedades de configuración de forma segura
            try:
                self.updatePropertiesWithConfig()
                logger.debug("Propiedades de configuración actualizadas")
            except Exception as e:
                logger.error(f"Error actualizando propiedades: {e}")
            
            # Programar verificación de estado de forma segura
            try:
                Clock.schedule_interval(self._check_sio_status, 5)
                Clock.schedule_interval(self._check_rabbit_status, 5)
                Clock.schedule_interval(self._check_printer_status, 3)
                Clock.schedule_interval(self._update_logs, 1)  # Actualizar logs cada segundo
                logger.debug("Schedulers de verificación de estado configurados")
            except Exception as e:
                logger.error(f"Error configurando schedulers: {e}")

            # Configurar manejadores de señales (solo en escritorio)
            if not self._is_android:
                try:
                    self._setup_signal_handlers()
                    logger.debug("Manejadores de señales configurados")
                except Exception as e:
                    logger.warning(f"Error configurando manejadores de señales: {e}")
            
            # NOTA: El servicio Android se inicia en on_start() donde la Activity ya existe
            # No iniciar aquí porque PythonActivity.mActivity es None durante __init__
            
            logger.info("FiscalberryApp inicializada exitosamente")
            
        except Exception as e:
            logger.error(f"Error crítico durante inicialización de FiscalberryApp: {e}", exc_info=True)
            # Inicializar valores mínimos para evitar errores adicionales
            if not hasattr(self, 'message_queue'):
                self.message_queue = queue.Queue()
            if not hasattr(self, '_stopping'):
                self._stopping = False
            if not hasattr(self, '_is_android'):
                self._is_android = False
            # No re-lanzar la excepción para evitar crash total
    
    def _detect_android(self):
        """Detecta si la app está corriendo en Android"""
        try:
            from jnius import autoclass
            return True
        except ImportError:
            return False
    
    def _request_android_permissions(self):
        """
        No pide permisos: solo deja constancia.

        Los permisos se piden en on_start(), que es donde ya existe la Activity
        (requestPermissions necesita una Activity en primer plano; desde
        __init__ el pedido se pierde). Este método intentaba importar
        fiscalberry.common.android_permissions, un módulo que NO EXISTE en el
        repo: el ImportError se tragaba con un warning y nunca pedía nada, lo
        que hacía parecer que el sistema de permisos estaba cubierto acá.
        """
        logger.debug("Permisos Android: se solicitan en on_start (con Activity disponible)")
    
    def _start_android_service(self):
        """
        Inicia el servicio Android en segundo plano.
        
        IMPORTANTE: El servicio está registrado en buildozer.spec como:
        services = fiscalberryservice:fiscalberry/android/app/service.py:foreground:sticky
        
        p4a genera una clase de servicio con el nombre:
        com.paxapos.fiscalberry.ServiceFiscalberryservice
        
        NO se puede usar android.start_service() porque ese método busca
        org.kivy.android.PythonService que no existe cuando se usa un servicio nombrado.
        """
        try:
            from jnius import autoclass
            
            PythonActivity = autoclass('org.kivy.android.PythonActivity')
            
            activity = PythonActivity.mActivity
            if activity is None:
                logger.warning("mActivity es None")
                return
            
            package_name = activity.getPackageName()
            service_class_name = f"{package_name}.ServiceFiscalberryservice"
            
            ServiceClass = autoclass(service_class_name)
            ServiceClass.start(activity, "")
            
            logger.debug("Servicio Android iniciado")
                
        except ImportError:
            pass
        except Exception as e:
            logger.error(f"Error servicio Android: {e}")
    
    def build(self):
        """Construye la aplicación de forma optimizada."""
        logger.debug("Construyendo interfaz de usuario...")
        
        # Detectar plataforma
        is_android = 'ANDROID_STORAGE' in os.environ or 'ANDROID_ARGUMENT' in os.environ
        logger.debug(f"Plataforma: {'Android' if is_android else 'Desktop'}")
        
        # Configurar título y icono
        self.title = "Servidor de Impresión"
        
        # Configurar el icono de la ventana de forma optimizada (solo Desktop)
        if not is_android:
            try:
                icon_path = os.path.join(self.assetpath, "fiscalberry.ico")
                if os.path.exists(icon_path):
                    self.icon = icon_path
                    logger.debug(f"Icono configurado: {icon_path}")
                    
                    # Configuración específica para Windows
                    if sys.platform == 'win32':
                        self._set_windows_icon(icon_path)
                else:
                    # Fallback a PNG si ICO no existe
                    png_icon = os.path.join(self.assetpath, "fiscalberry.png")
                    if os.path.exists(png_icon):
                        self.icon = png_icon
                        logger.debug(f"Usando icono PNG fallback: {png_icon}")
            except Exception as e:
                logger.error(f"Error configurando icono: {e}")
        else:
            logger.debug("Android detectado - configuración de icono omitida")
        
        # Cargar el archivo KV de forma optimizada
        try:
            kv_path = os.path.join(os.path.dirname(__file__), "kv", "main.kv")
            if os.path.exists(kv_path):
                Builder.load_file(kv_path)
                logger.debug("Archivo KV cargado")
        except Exception as e:
            logger.error(f"Error cargando archivo KV: {e}")

        self._preparar_botonera(is_android)

        # Las impresoras se configuran en Paxapós; el asistente (#173) solo
        # existe con FISCALBERRY_PRINTER_WIZARD=1.
        try:
            from fiscalberry.common.onboarding import wizard_supported
            self.printer_wizard_available = (not is_android) and wizard_supported()
            if self.printer_wizard_available:
                Builder.load_file(os.path.join(os.path.dirname(__file__), "kv",
                                               "printer_setup.kv"))
        except Exception as e:
            logger.error(f"No se pudo preparar el asistente de impresoras: {e}")
            self.printer_wizard_available = False
        
        # Escuchar cambios en configberry
        self._configberry.add_listener(self._on_config_change)
        
        # Crear el ScreenManager y las pantallas de forma optimizada
        sm = ScreenManager()
        
        # Agregar pantallas en orden de uso más probable
        sm.add_widget(AdoptScreen(name='adopt'))
        sm.add_widget(MainScreen(name='main'))
        sm.add_widget(LoginScreen(name='login'))
        sm.add_widget(LogScreen(name='logs'))  # Consistencia en naming
        if self.printer_wizard_available:
            from fiscalberry.ui.printer_setup_screen import PrinterSetupScreen
            sm.add_widget(PrinterSetupScreen(name='printer_setup'))
        
        # Configurar el cierre de ventana (solo Desktop)
        if not is_android:
            try:
                from kivy.core.window import Window
                Window.bind(on_request_close=self._on_window_close)
            except Exception as e:
                logger.debug(f"No se pudo configurar cierre de ventana: {e}")
        
        # CRÍTICO: Determinar pantalla inicial basada en estado de adopción
        # (Los permisos se solicitan automáticamente en __init__)
        if self._configberry.is_comercio_adoptado():
            # Comercio YA adoptado → ir a main (o al asistente de impresoras,
            # si se lo pidió y todavía no hay ninguna, #173).
            destino = self._pantalla_tras_adopcion()
            if destino == 'printer_setup':
                sm.get_screen('printer_setup').open_fresh()
            sm.current = destino
            logger.debug(f"Iniciando en '{destino}' (comercio adoptado)")
            self.on_start_service()
            if self._is_android:
                logger.debug("Iniciando servicio Android...")
                Clock.schedule_once(lambda dt: self._start_android_service(), 0.5)
        else:
            # Comercio NO adoptado → la pantalla de adopción registra el
            # dispositivo (discover) en segundo plano y muestra el QR recién
            # cuando el servidor lo confirma. SocketIO conecta después: los dos
            # crean la Paxaprinter si no existe y a la vez la duplican (ver
            # ServiceController.start).
            logger.debug("Comercio no adoptado. Mostrando pantalla de adopción...")
            sm.get_screen('adopt').al_registrar = self._start_socketio_for_adoption

            # Ahora sí, mostrar pantalla de adopción
            # NOTA: El servicio Android se iniciará DESPUÉS de adoptar en _go_to_main()
            sm.current = 'adopt'
            logger.debug("Mostrando pantalla de adopción")
        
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
                    from ctypes import wintypes
                    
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
    
    def _start_socketio_for_adoption(self):
        """
        Inicia solo SocketIO (sin RabbitMQ) para recibir el evento de adopción.
        Solo inicia la conexión SocketIO para escuchar el evento start_rabbit.
        """
        try:
            from fiscalberry.common.fiscalberry_sio import FiscalberrySio
            
            uuid_value = self._configberry.get("SERVIDOR", "uuid", fallback="")
            sio_host = self._configberry.get("SERVIDOR", "sio_host", fallback="")
            
            if not uuid_value or not sio_host:
                logger.error("UUID o sio_host no configurados")
                return
            
            logger.debug(f"Conectando SocketIO para adopción - Host: {sio_host}")
            
            # Crear instancia de SocketIO
            sio_client = FiscalberrySio(
                server_url=sio_host,
                uuid=uuid_value,
                namespaces='/paxaprinter'
            )
            
            # Iniciar en thread separado
            Thread(target=sio_client.start, daemon=True).start()
            
            logger.debug("SocketIO iniciado para adopción")
            
        except Exception as e:
            logger.error(f"Error iniciando SocketIO para adopción: {e}", exc_info=True)
    
    def refresh_system_insets(self, *args):
        """
        Recalcula el espacio de las barras del sistema.

        Se llama al arrancar, al volver de background y al rotar: los valores
        cambian con la orientación y con el modo de navegación (gestos vs
        botones).
        """
        try:
            from fiscalberry.ui.android_insets import get_system_insets

            margenes = get_system_insets()
            self.inset_top = margenes.get("top", 0)
            self.inset_bottom = margenes.get("bottom", 0)
        except Exception as e:
            logger.warning(f"No se pudieron aplicar los márgenes del sistema: {e}")

    def on_start(self):
        """Se ejecuta después de que la aplicación inicie."""
        logger.debug("Aplicación iniciada")

        # Dejar libre el espacio de la barra de estado / navegación. Android 15
        # dibuja la app debajo de ellas y taparían la primera y última fila.
        self.refresh_system_insets()
        try:
            from kivy.core.window import Window

            Window.bind(on_resize=self.refresh_system_insets)
        except Exception as e:
            logger.debug(f"No se pudo escuchar el resize de la ventana: {e}")


        # Detectar si estamos en Android
        is_android = 'ANDROID_STORAGE' in os.environ or 'ANDROID_ARGUMENT' in os.environ
        
        if is_android:
            logger.debug("Android detectado - configurando permisos y servicios...")
            
            # CRÍTICO: Verificar Battery Exemption PRIMERO (antes de permisos regulares)
            # Sin esto, Doze mode matará el servicio en background
            self._check_and_request_battery_exemption()
            
            # Verificar y solicitar permisos regulares en Android
            try:
                from fiscalberry.android.permissions import (
                    check_all_permissions, 
                    request_all_permissions
                )
                
                perms = check_all_permissions()
                if not perms['all_granted']:
                    logger.warning("No todos los permisos están otorgados")
                    request_all_permissions()
            except Exception as e:
                logger.error(f"Error gestionando permisos Android: {e}")
            
            # NOTA: El servicio Android YA NO se inicia aquí.
            # Se inicia DESPUÉS de la adopción en:
            # - build() si ya está adoptado
            # - adopt_screen._go_to_main() después de adoptar
        else:
            # Configuración de icono para Desktop (Windows)
            logger.debug("Desktop detectado - configurando icono...")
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
                controlador = getattr(self, '_service_controller', None)
                if controlador is not None:
                    controlador._stop_services_only()
            except Exception as e:
                logger.error(f"Error deteniendo los servicios al salir: {e}")
            try:
                bandeja = getattr(self, '_bandeja', None)
                if bandeja is not None:
                    bandeja.detener()
            finally:
                self._immediate_force_exit_standalone()

        Thread(target=salir, daemon=True, name="fiscalberry-salida").start()
    
    def _check_and_request_battery_exemption(self):
        """
        Verifica y solicita exclusión de optimización de batería.
        
        CRÍTICO: Esta es la defensa principal contra Doze mode.
        Sin esto, Android cortará la red del servicio después de 30 minutos.
        """
        try:
            from jnius import autoclass, cast
            
            PythonActivity = autoclass('org.kivy.android.PythonActivity')
            Settings = autoclass('android.provider.Settings')
            PowerManager = autoclass('android.os.PowerManager')
            Intent = autoclass('android.content.Intent')
            Uri = autoclass('android.net.Uri')
            Context = autoclass('android.content.Context')
            
            # NOTA: En jnius, clases internas de Java se acceden con $ (Build$VERSION)
            BuildVersion = autoclass('android.os.Build$VERSION')
            
            # Solo necesario en API 23+ (Android 6.0+)
            if BuildVersion.SDK_INT < 23:
                logger.debug("API < 23 - Battery exemption no requerida")
                return
            
            activity = PythonActivity.mActivity
            if not activity:
                logger.warning("Activity no disponible para battery exemption")
                return
            
            package_name = activity.getPackageName()
            
            power_manager = activity.getSystemService(Context.POWER_SERVICE)
            power_manager = cast(PowerManager, power_manager)
            
            if power_manager.isIgnoringBatteryOptimizations(package_name):
                logger.debug("App ya excluida de optimización de batería")
                return
            
            # Mostrar warning al usuario
            logger.critical("⚠️ App NO excluida de optimización de batería")
            logger.critical("⚠️ El servicio puede ser terminado por Android en background")
            
            # Solicitar exclusión via Intent del sistema
            intent = Intent()
            intent.setAction(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS)
            intent.setData(Uri.parse(f"package:{package_name}"))
            
            try:
                activity.startActivity(intent)
                logger.debug("Diálogo de exclusión de batería mostrado")
            except Exception as e:
                logger.error(f"Error mostrando diálogo de battery exemption: {e}")
                # Mostrar popup manual como fallback
                self._show_battery_exemption_warning()
                
        except ImportError:
            logger.debug("jnius no disponible - no es Android")
        except Exception as e:
            logger.error(f"Error verificando battery exemption: {e}", exc_info=True)
    
    def _show_battery_exemption_warning(self):
        """Muestra advertencia sobre battery exemption si el Intent falla."""
        try:
            from kivy.uix.popup import Popup
            from kivy.uix.label import Label
            from kivy.uix.button import Button
            from kivy.uix.boxlayout import BoxLayout
            
            content = BoxLayout(orientation='vertical', padding=10, spacing=10)
            content.add_widget(Label(
                text='⚠️ CONFIGURACIÓN CRÍTICA REQUERIDA ⚠️\n\n'
                     'Para que Fiscalberry funcione en segundo plano,\n'
                     'debes desactivar la optimización de batería:\n\n'
                     '1. Ir a Configuración → Apps → Fiscalberry\n'
                     '2. Batería → Sin restricciones\n\n'
                     'Sin esto, el servicio se detendrá automáticamente.',
                size_hint_y=0.8,
                halign='center'
            ))
            
            btn = Button(text='Entendido', size_hint_y=0.2)
            content.add_widget(btn)
            
            popup = Popup(
                title='Configuración Requerida',
                content=content,
                size_hint=(0.9, 0.6),
                auto_dismiss=False
            )
            
            btn.bind(on_press=popup.dismiss)
            popup.open()
            
        except Exception as e:
            logger.error(f"Error mostrando warning de battery exemption: {e}")
    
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
        
        TAMBIÉN CRÍTICO: Cuando la app se cierra desde el menú de recents,
        el proceso Python puede sobrevivir con _stopping=True y singletons
        en estado corrupto. Debemos resetear todo para permitir reinicio.
        
        El decorador @mainthread es OBLIGATORIO.
        """
        logger.debug("App resumida - recuperando contexto OpenGL")
        
        # CRÍTICO: Resetear estado de cierre si la app fue cerrada desde recents
        # pero el proceso sigue vivo
        if self._stopping:
            logger.warning("App resumida después de cerrar desde recents - reseteando estado")
            self._stopping = False
            
            # Resetear singletons para permitir reinicio de servicios
            try:
                from fiscalberry.common.service_controller import ServiceController
                ServiceController.reset_singleton()
                logger.debug("Singletons reseteados en on_resume")
            except Exception as e:
                logger.warning(f"Error reseteando singletons en on_resume: {e}")
            
            # Re-inicializar service controller si es necesario
            try:
                if hasattr(self, '_service_controller') and self._service_controller:
                    # Limpiar eventos de stop
                    if hasattr(self._service_controller, '_stop_event'):
                        self._service_controller._stop_event.clear()
                    if hasattr(self._service_controller, 'sio') and self._service_controller.sio:
                        if hasattr(self._service_controller.sio, 'stop_event'):
                            self._service_controller.sio.stop_event.clear()
                    logger.debug("Stop events limpiados")
            except Exception as e:
                logger.warning(f"Error limpiando stop events: {e}")
            
            # Re-programar verificación de estado
            try:
                Clock.schedule_interval(self._check_sio_status, 5)
                Clock.schedule_interval(self._check_rabbit_status, 5)
                Clock.schedule_interval(self._check_printer_status, 3)
                logger.debug("Schedulers re-programados")
            except Exception as e:
                logger.warning(f"Error re-programando schedulers: {e}")
            
            # Reiniciar servicio si el comercio está adoptado
            try:
                if self._configberry and self._configberry.is_comercio_adoptado():
                    logger.debug("Reiniciando servicio después de resume desde recents...")
                    self.on_start_service()
            except Exception as e:
                logger.warning(f"Error reiniciando servicio: {e}")

        # Android: asegurar en CADA resume que el servicio foreground real esté
        # vivo. on_start_service() en Android solo actualiza flags de UI (el
        # ServiceController corre en el proceso separado del servicio), así que
        # si Android mató el servicio mientras la app estaba en background /
        # pantalla apagada, nadie lo relanzaba. _start_android_service() es
        # idempotente: si el servicio ya corre, PythonService ignora el start.
        if self._is_android:
            try:
                if self._configberry and self._configberry.is_comercio_adoptado():
                    self._start_android_service()
            except Exception as e:
                logger.warning(f"Error relanzando servicio Android en on_resume: {e}")

            # Pueden haber cambiado (rotación, modo de navegación) mientras la
            # app estuvo en segundo plano.
            self.refresh_system_insets()

        try:
            from kivy.core.window import Window
            from kivy.cache import Cache
            
            # PASO 1: Limpiar caches de Kivy
            # Cuando SDL destruye la surface, las texturas en cache apuntan a memoria inválida
            logger.debug("Limpiando caches de Kivy...")
            
            try:
                Cache.remove('kv.texture')
                logger.debug("Cache kv.texture limpiada")
            except:
                pass
            
            try:
                Cache.remove('kv.image')
                logger.debug("Cache kv.image limpiada")
            except:
                pass
            
            try:
                Cache.remove('kv.atlas')
                logger.debug("Cache kv.atlas limpiada")
            except:
                pass
            
            # PASO 2: Forzar actualización de ventana
            Window.canvas.ask_update()
            logger.debug("Canvas de ventana actualizado")
            
            # PASO 3: Programar refrescos diferidos para asegurar recreación
            def refresh_ui(dt):
                try:
                    Window.canvas.ask_update()
                    if self.root and hasattr(self.root, 'canvas'):
                        self.root.canvas.ask_update()
                    logger.debug("UI refrescada")
                except Exception as e:
                    logger.error(f"Error refrescando UI: {e}")
            
            # Múltiples refreshes para asegurar éxito
            Clock.schedule_once(refresh_ui, 0.1)
            Clock.schedule_once(refresh_ui, 0.3)
            Clock.schedule_once(refresh_ui, 0.5)
            
            # PASO 4: Lógica específica de adopción
            if not hasattr(self, 'root') or not self.root:
                logger.warning("on_resume: self.root no disponible")
                return
            
            current_screen = self.root.current
            logger.debug(f"Pantalla actual: {current_screen}")
            
            if current_screen == 'adopt':
                logger.debug("Verificando adopción después de resumir...")
                screen = self.root.get_screen('adopt')
                if hasattr(screen, 'manual_check_adoption'):
                    Clock.schedule_once(
                        lambda dt: screen.manual_check_adoption(), 
                        0.5
                    )
            
            logger.debug("Recuperación de contexto OpenGL completada")
            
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

    def _on_permissions_result(self, success):
        """Callback cuando se completa la solicitud de permisos"""
        if success:
            logger.debug("Todos los permisos otorgados")
        else:
            logger.warning("⚠️ Algunos permisos fueron denegados")
            logger.warning("La aplicación puede tener funcionalidad limitada")
            # Mostrar toast o notificación en la UI actual
            self._show_permission_warning()
    
    def _show_permission_warning(self):
        """Muestra advertencia sobre permisos faltantes en la UI actual"""
        try:
            from kivy.uix.popup import Popup
            from kivy.uix.label import Label
            from kivy.uix.button import Button
            from kivy.uix.boxlayout import BoxLayout
            
            content = BoxLayout(orientation='vertical', padding=10, spacing=10)
            content.add_widget(Label(
                text='Algunos permisos no fueron otorgados.\n\n'
                     'La aplicación puede tener funcionalidad limitada.\n\n'
                     'Puedes otorgar los permisos desde:\n'
                     'Configuración → Apps → Fiscalberry → Permisos',
                size_hint_y=0.8
            ))
            
            btn = Button(text='Entendido', size_hint_y=0.2)
            content.add_widget(btn)
            
            popup = Popup(
                title='Permisos Faltantes',
                content=content,
                size_hint=(0.9, 0.5),
                auto_dismiss=False
            )
            
            btn.bind(on_press=popup.dismiss)
            popup.open()
            
        except Exception as e:
            logger.error(f"Error mostrando advertencia de permisos: {e}")

    def _on_permissions_denied(self, missing_permissions):
        """Callback cuando el usuario deniega permisos (legacy - no usado)"""
        logger.warning(f"Usuario denegó {len(missing_permissions)} permisos")
        logger.warning(f"Permisos faltantes: {missing_permissions}")

    def _service_status_snapshot(self):
        """
        Estado real del servicio. En Android vive en otro proceso, así que se lee
        del archivo que publica (None = sin datos frescos ⇒ servicio caído).
        En Desktop el ServiceController es local y se consulta directo.
        """
        if not self._is_android:
            from fiscalberry.common.ComandosHandler import print_status_snapshot

            snap = {
                "sio_connected": self._service_controller.isSocketIORunning(),
                "mqtt_connected": self._service_controller.isRabbitRunning(),
            }
            snap.update(print_status_snapshot())
            return snap
        from fiscalberry.common.service_status import read_status

        return read_status() or {"sio_connected": False, "mqtt_connected": False}

    def _check_sio_status(self, dt):
        """Verifica el estado de la conexión SocketIO de forma optimizada."""
        try:
            previous_status = self.sioConnected
            # Check más eficiente sin llamadas costosas innecesarias
            new_status = bool(self._service_status_snapshot().get("sio_connected"))

            if previous_status != new_status:
                self.sioConnected = new_status
                if new_status:
                    logger.info("SocketIO conectado")
                else:
                    logger.warning("SocketIO desconectado")
                self._recompute_status()

        except Exception as e:
            # Manejo de errores silencioso para evitar spam en logs
            if self.sioConnected:  # Solo log si cambia de conectado a error
                logger.error(f"Error verificando SocketIO: {e}")
            self.sioConnected = False
            self._recompute_status()

    def _check_rabbit_status(self, dt):
        """Verifica el estado de la conexión RabbitMQ de forma optimizada."""
        try:
            previous_status = self.rabbitMqConnected
            new_status = bool(self._service_status_snapshot().get("mqtt_connected"))

            if previous_status != new_status:
                self.rabbitMqConnected = new_status
                if new_status:
                    logger.info("RabbitMQ conectado")
                else:
                    logger.warning("RabbitMQ desconectado")
                self._recompute_status()

        except Exception as e:
            # Manejo de errores silencioso para evitar spam en logs
            if self.rabbitMqConnected:  # Solo log si cambia de conectado a error
                logger.error(f"Error verificando RabbitMQ: {e}")
            self.rabbitMqConnected = False
            self._recompute_status()

    def _check_printer_status(self, dt):
        """Muestra en grande si una impresora dejó de imprimir y qué hacer."""
        try:
            from fiscalberry.common.printer_health import resumen_para_pantalla

            snap = self._service_status_snapshot()
            problemas = snap.get("printer_problems") or []
            pendientes = snap.get("pending_jobs") or 0
            resumen = resumen_para_pantalla(problemas, pendientes,
                                            snap.get("failed_jobs") or 0)
        except Exception as e:
            logger.debug(f"Error verificando impresoras: {e}")
            return

        titulo, mensaje, aviso = resumen or ("", "", "")
        self.queued_jobs = pendientes
        if (titulo, mensaje, aviso, bool(problemas)) != (self.printer_problem_title,
                                                         self.printer_problem_message,
                                                         self.printer_problem_hint,
                                                         self.printer_has_problem):
            self.printer_has_problem = bool(problemas)
            self.printer_problem_title = titulo
            self.printer_problem_message = mensaje
            self.printer_problem_hint = aviso
            self._recompute_status()

    def _recompute_status(self):
        """
        Recalcula el nivel global de salud y el mensaje para la UI
        status-centric, en base al estado de ambos canales (Socket.IO + RabbitMQ).
        """
        sio = self.sioConnected
        rabbit = self.rabbitMqConnected

        if self.printer_has_problem:
            self.status_level = "error"
            self.status_message = "No está imprimiendo"
        elif sio and rabbit and self.printer_problem_title:
            self.status_level = "warn"
            self.status_message = "Hay tickets sin imprimir"
        elif sio and rabbit:
            self.status_level = "ok"
            self.status_message = "Listo para imprimir"
        elif sio and not rabbit:
            self.status_level = "warn"
            self.status_message = "Conectado - esperando cola de impresión..."
        elif rabbit and not sio:
            self.status_level = "warn"
            self.status_message = "Cola activa - reconectando con el servidor..."
        else:
            self.status_level = "error"
            self.status_message = "Sin conexión - verificando..."
    
    def imprimir_pendientes(self):
        """Botón «Imprimir todos»: mismo camino que el comando imprimirPendientes."""
        self._accion_sobre_la_cola({"imprimirPendientes": True})

    def descartar_pendientes(self, hasta):
        """Mismo camino que el comando descartarPendientes."""
        self._accion_sobre_la_cola({"descartarPendientes": True, "hasta": hasta})

    def confirmar_descarte(self):
        """Botón «Descartar»: pide confirmación antes de vaciar la cola."""
        from kivy.metrics import dp
        from kivy.uix.boxlayout import BoxLayout
        from kivy.uix.button import Button
        from kivy.uix.label import Label
        from kivy.uix.popup import Popup

        # Se descarta lo que había al tocar el botón, no lo que llegue después.
        hasta = int(time.time())

        content = BoxLayout(orientation='vertical', padding=dp(10), spacing=dp(10))
        texto = Label(text='Los tickets pendientes no se van a imprimir\n'
                           '(comandas y comprobantes).\n\n'
                           'No se puede deshacer.', halign='center', valign='middle')
        texto.bind(size=lambda w, size: setattr(w, 'text_size', size))
        content.add_widget(texto)
        botones = BoxLayout(size_hint_y=None, height=dp(48), spacing=dp(10))
        cancelar = Button(text='Cancelar')
        descartar = Button(text='Descartar', background_color=(0.8, 0.2, 0.2, 1))
        botones.add_widget(cancelar)
        botones.add_widget(descartar)
        content.add_widget(botones)

        popup = Popup(title='¿Descartar los tickets?', content=content,
                      size_hint=(0.9, 0.5), auto_dismiss=False)

        def _descartar(*_):
            popup.dismiss()
            self.descartar_pendientes(hasta)

        cancelar.bind(on_release=popup.dismiss)
        descartar.bind(on_release=_descartar)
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
        self._check_printer_status(0)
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

    def _update_logs(self, dt):
        """
        Actualiza la propiedad logs con el final del archivo.

        Solo el final y solo si cambió: esto corre cada segundo en el hilo de la
        UI, y asignar el archivo entero a la StringProperty hace que Kivy
        recalcule una textura de texto gigante en cada vuelta.
        """
        try:
            from fiscalberry.common.fiscalberry_logger import readLogTail

            cola = readLogTail()
            if cola and cola != self.logs:
                self.logs = cola
        except Exception:
            pass  # Silenciar errores de lectura de logs
    
    @mainthread  # Decorar el método
    def _on_config_change(self, data):
        """
        Callback que se llama cuando hay un cambio en la configuración.
        hay que renderizar las pantallas de nuevo para que se vean los cambios.
        """

        self.updatePropertiesWithConfig()
        
        # Usar el ScreenManager existente (self.root)
        sm = self.root
        if sm: # Verificar que self.root ya existe
            current_screen = sm.current
            
            if self.tenant and self.tenant.strip():
                # Recién vinculado: salir de la pantalla de vinculación. Solo
                # desde ahí: cualquier otro cambio del config (guardar una
                # impresora en el asistente, un `configure` del backend) sacaba
                # a la persona de la pantalla en la que estaba.
                if current_screen == "adopt":
                    self.after_adoption()
            else:
                # Si no hay tenant, ir a la pantalla de adopción (solo si no estamos ya ahí)
                if current_screen != "adopt" and sm.has_screen("adopt"):
                    sm.current = "adopt"
                    self.on_stop_service() # Detener servicio si se des-adopta
                elif not sm.has_screen("adopt"):
                    print("Advertencia: No se encontró la pantalla 'adopt'.")
        else:
            print("Error: self.root (ScreenManager) aún no está disponible.")
        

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
        El comercio se acaba de vincular: se arranca el servicio y se va a la
        pantalla principal (o al asistente de impresoras, si se lo pidió). El
        servicio (MQTT incluido) queda activo aunque se esté en el asistente.

        Lo disparan la pantalla de vinculación y el cambio de configuración:
        solo el primero que llega hace algo.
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
        logger.info(f"Comercio vinculado: se sigue en '{destino}'")

        self.on_start_service()
        if self._is_android:
            try:
                self._start_android_service()
            except Exception as e:
                logger.error(f"Error servicio Android: {e}")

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

    def _stop_local_sio(self):
        """
        Cierra la conexión SocketIO/MQTT del proceso de la UI (la que se abre
        para escuchar la adopción). En Android las conexiones reales viven en el
        proceso del servicio: dejar viva también la de la UI significa dos
        clientes con el mismo client id MQTT peleándose contra el broker.
        Idempotente: si no hay nada abierto, no hace nada.
        """
        try:
            from fiscalberry.common.fiscalberry_sio import FiscalberrySio

            instancia = FiscalberrySio._instance
            if instancia is None:
                return

            logger.debug("Cerrando SocketIO local de la UI (lo maneja el servicio)")
            FiscalberrySio._instance = None

            def cerrar():
                # En un hilo aparte: stop() joinea el consumer MQTT (hasta 5s) y
                # el hilo de SIO (2s). Bloquear el hilo de la UI ese tiempo
                # durante el arranque congela la app y Android puede matarla.
                try:
                    instancia.stop()
                    FiscalberrySio.reset_singleton()
                    FiscalberrySio._instance = None
                except Exception as e:
                    logger.warning(f"Error cerrando SocketIO local de la UI: {e}")

            Thread(target=cerrar, daemon=True).start()
        except Exception as e:
            logger.warning(f"Error cerrando SocketIO local de la UI: {e}")

    def _preparar_botonera(self, is_android):
        """Decide qué botones de la pantalla principal tienen sentido acá.

        En Android la impresión corre en el servicio en primer plano, que es
        otro proceso: desde la pantalla no se lo detiene (`on_stop_service`
        solo cambiaba un texto). Un botón "Detener servicio" que no detiene
        nada confunde, así que en Android no se muestra.
        """
        self.service_toggle_available = not is_android

    def on_toggle_service(self):
        """Llamado desde la GUI para alternar el estado del servicio."""
        if self._service_controller.is_service_running():
            # Si el servicio está corriendo, detenerlo
            self.on_stop_service()
        else:
            # Si el servicio no está corriendo, iniciarlo
            self.on_start_service()
        

    def on_start_service(self):
        """
        Llamado desde la GUI para iniciar el servicio.
        
        CRÍTICO: En Android, las conexiones SocketIO/RabbitMQ deben ser manejadas
        SOLO por el servicio foreground (proceso separado) que sobrevive cuando
        la Activity se cierra. Si las iniciamos aquí en la UI, cuando Kivy cierra
        desde el menú de recents, esas conexiones mueren y la app se traba al reabrir.
        
        En Desktop no hay servicio foreground, así que iniciamos el ServiceController aquí.
        """
        if self._is_android:
            # En Android: Solo iniciar el servicio foreground
            # El servicio foreground (service.py) tiene su propio ServiceController
            # que maneja SocketIO/RabbitMQ independientemente
            logger.debug("Android: delegando a servicio foreground")
            # Soltar la conexión que la UI abrió para la adopción: si sigue viva,
            # este proceso y el del servicio quedan con dos clientes usando el
            # mismo uuid (y el mismo client id MQTT), y el broker patea a uno
            # cada vez que el otro conecta — parpadeo infinito de "conectado /
            # esperando cola". Todo el tráfico va por el proceso del servicio.
            self._stop_local_sio()
            self.serviceRunning = True
            self.status_message = "Servicio activo (foreground)"
            # El servicio Android ya fue iniciado en build() o _go_to_main()
            # No necesitamos hacer nada más aquí
        else:
            # En Desktop: Iniciar el ServiceController local
            if not self._service_controller.is_service_running():
                logger.debug("Desktop: Iniciando servicios desde GUI...")
                self.serviceRunning = True
                self.status_message = "Iniciando servicios..."
                Thread(target=self._service_controller.start, daemon=True).start()
            else:
                self.serviceRunning = True
                logger.debug("Desktop: Servicio ya en ejecución, omitiendo inicio")


    def on_stop_service(self):
        """Llamado desde la GUI para detener el servicio de forma optimizada."""
        # Evitar múltiples llamadas
        if self._stopping:
            return
        
        if self._is_android:
            # En Android: No podemos detener el servicio foreground desde la UI
            # El servicio foreground maneja su propio ciclo de vida
            logger.debug("Android: No se puede detener el servicio foreground desde UI")
            self.status_message = "Servicio foreground activo"
            return

        # Desktop: Detener el ServiceController local
        logger.debug("Desktop: Deteniendo servicios desde GUI...")
        self.status_message = "Deteniendo servicios..."

        try:
            # Usar el método específico para GUI que no causa problemas de cierre
            if hasattr(self._service_controller, 'stop_for_gui'):
                self._service_controller.stop_for_gui()
            else:
                # Fallback al método más seguro
                self._service_controller._stop_services_only()

            self.serviceRunning = False
            self.status_message = "Servicios detenidos"
            logger.debug("Servicios detenidos desde GUI")
        except Exception as e:
            logger.error(f"Error al detener servicios desde GUI: {e}")
            self.status_message = "Error deteniendo servicios"
    
    def restart_service(self):
        """Reiniciar el servicio completamente."""
        print("Reiniciando servicio...")
        
        def do_restart():
            try:
                # Primero detener el servicio
                if hasattr(self._service_controller, 'stop_for_gui'):
                    self._service_controller.stop_for_gui()
                else:
                    self._service_controller._stop_services_only()
                
                # Esperar un momento para que se detengan completamente
                time.sleep(2)
                
                # Luego iniciarlo de nuevo
                self._service_controller.start()
                print("Servicio reiniciado correctamente")
                
            except Exception as e:
                print(f"Error al reiniciar servicio: {e}")
        
        # Ejecutar en un hilo separado para no bloquear la UI
        Thread(target=do_restart, daemon=True).start()
    
    
    def on_stop(self):
        """Este método se llama al cerrar la aplicación."""
        if self._stopping:
            return True

        logger.debug("App cerrándose...")
        self._stopping = True

        try:
            Clock.unschedule(self._check_sio_status)
            Clock.unschedule(self._check_rabbit_status)
            Clock.unschedule(self._check_printer_status)
        except:
            pass

        # CRÍTICO para Android: NO detener servicios aquí.
        # El servicio Android foreground (fiscalberryservice) mantiene los servicios vivos.
        # Si los detenemos aquí, al reabrir la app desde recents, los servicios 
        # estarán en estado corrupto y la app se quedará trabada.
        # Solo detener servicios en Desktop donde no hay servicio foreground.
        if not self._is_android:
            # Detener servicios en background sin bloquear (solo Desktop)
            try:
                def stop_services_background():
                    try:
                        if hasattr(self, '_service_controller') and self._service_controller:
                            self._service_controller._stop_event.set()
                            if hasattr(self._service_controller, 'sio') and self._service_controller.sio:
                                self._service_controller.sio.stop()
                    except:
                        pass

                thread = threading.Thread(target=stop_services_background, daemon=True)
                thread.start()
            except:
                pass
        else:
            logger.debug("Android: servicios no detenidos (servicio foreground activo)")

        logger.info("=== Finalizando Fiscalberry GUI ===")
        return True  # Dejar que Kivy maneje el cierre normalmente
    
    def _immediate_force_exit(self, dt):
        """Solo se usa para cierre de emergencia."""
        pass
    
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