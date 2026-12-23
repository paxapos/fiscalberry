import os
import threading
from kivy.uix.screenmanager import Screen
from kivy.app import App
from kivy.clock import Clock
from kivy.properties import StringProperty, BooleanProperty

from fiscalberry.common.Configberry import Configberry
from fiscalberry.common.fiscalberry_logger import getLogger
from fiscalberry.common.updater.install_kind import is_android

logger = getLogger("GUI.AdoptScreen")


configberry = Configberry()
host = configberry.get("SERVIDOR", "sio_host", "https://beta.paxapos.com")
uuid = configberry.get("SERVIDOR", "uuid", fallback="")

# Fallback remoto: solo si por algún motivo no se puede generar el QR local.
QRGENLINK = "https://codegenerator.paxapos.com/?bcid=qrcode&text="
ADOP_LINK = host + "/adopt/" + uuid


def link_de_adopcion_valido(url):
    """
    ¿Este link identifica a un dispositivo?

    Un link que termina en `/adopt/` (sin uuid) hace que el servidor responda
    500 — `ArgumentCountError: Too few arguments to adopt()` — y el usuario ve
    una pantalla de error sin ninguna pista. Pasó en producción: el config.ini
    se quedó sin uuid y la pantalla ofreció igual el botón de vincular.
    """
    if not url:
        return False
    return not url.rstrip("/").endswith("/adopt")


def generar_qr(texto):
    """
    Genera el QR de vinculación LOCALMENTE y devuelve la ruta del PNG.

    Antes se cargaba como imagen remota desde codegenerator.paxapos.com: si el
    DNS o la red fallan justo al abrir la app (pasa seguido en el arranque, o en
    un local con la wifi todavía negociando), la pantalla de vinculación muestra
    una imagen rota y no hay forma de vincular. La librería qrcode ya viene
    empaquetada en el APK, así que no hace falta pedirlo por red.

    Cargar la librería y dibujar el código tarda (más en un equipo lento): se
    llama desde otro hilo, y si el archivo ya está no se vuelve a generar.
    """
    try:
        import hashlib

        # El nombre incluye un hash del link: Kivy cachea las imágenes por ruta,
        # así que un archivo de nombre fijo mostraría el QR viejo si cambia el
        # uuid o el host.
        firma = hashlib.sha1(texto.encode("utf-8")).hexdigest()[:8]
        destino = os.path.join(
            os.path.dirname(configberry.getConfigFIle()), f"adopt_qr_{firma}.png"
        )
        if os.path.exists(destino):
            return destino

        import qrcode

        qr = qrcode.QRCode(box_size=10, border=2)
        qr.add_data(texto)
        qr.make(fit=True)
        # A un temporal y después se le pone el nombre: si el proceso muere a
        # mitad de camino no queda un PNG cortado que se tome por bueno.
        temporal = destino + ".tmp"
        with open(temporal, "wb") as archivo:
            qr.make_image(fill_color="black", back_color="white").save(archivo, "PNG")
        os.replace(temporal, destino)
        logger.debug(f"QR generado localmente en {destino}")
        return destino
    except Exception as e:
        logger.error(f"No se pudo generar el QR local, se usa el remoto: {e}")
        return QRGENLINK + texto


class AdoptScreen(Screen):
    """
    Pantalla de adopción de dispositivo.
    Compatible con Android y Desktop.
    """
    
    adoptarLink = StringProperty(ADOP_LINK)
    qrCodeLink = StringProperty("")
    # Mensaje visible cuando la vinculación no se puede preparar. Vacío = todo ok.
    linkError = StringProperty("")
    # True mientras se registra el dispositivo en segundo plano (botón deshabilitado).
    registrando = BooleanProperty(False)
    # True en pantallas angostas (teléfonos): el layout pasa a una sola columna.
    # La calcula main.kv a partir del ancho.
    angosta = BooleanProperty(False)
    
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # Si el discover del arranque ya registró el dispositivo. Mientras sea
        # False, abrir el link reintenta el registro antes de mandar al usuario
        # a una página que va a fallar.
        self._registrado = False
        self._registro_thread = None
        self._qr_thread = None
        # Lo que corre recién cuando el servidor registró el dispositivo (la App
        # empieza ahí a escuchar la vinculación).
        self.al_registrar = None

    @property
    def registrado(self):
        """El servidor ya conoce este equipo."""
        return self._registrado

    def marcar_registrado(self, registrado=True):
        """
        Informa el resultado del discover que hizo la app al arrancar.

        Sin esto la pantalla nunca se enteraba de que el dispositivo ya estaba
        registrado y cada click en "Abrir vinculación" volvía a mandar el
        discover (ver issue #191).
        """
        self._registrado = bool(registrado)
    
    def on_pre_enter(self):
        """Se llama justo antes de entrar a la pantalla - útil para Android."""
        # Forzar refresh de la UI
        try:
            from kivy.core.window import Window
            Window.canvas.ask_update()
        except Exception as e:
            logger.debug(f"No se pudo actualizar canvas: {e}")

    def on_enter(self):
        """Prepara los links y, si hace falta, registra el equipo en el servidor."""
        self._update_links()

        if not self._registrado:
            self._registrar_en_segundo_plano()

    def _update_links(self):
        """
        Actualiza los links de adopción con la configuración actual.

        Si falta el uuid hay que RECUPERARSE, no solo avisar al log: antes, sin
        uuid, la pantalla dejaba el link de clase (`host + "/adopt/" + ""`), o
        sea `/adopt/` sin identificador. El usuario veía un botón normal, lo
        apretaba y el servidor respondía 500 (`ArgumentCountError: Too few
        arguments to adopt()`), sin ninguna pista de qué había pasado. Y el QR
        quedaba en blanco por el mismo motivo.
        """
        try:
            host = configberry.get("SERVIDOR", "sio_host", "https://beta.paxapos.com")
            uuid_val = configberry.get("SERVIDOR", "uuid", fallback="")

            if not uuid_val:
                logger.warning("No hay uuid en la configuración; se regenera.")
                uuid_val = self._regenerar_uuid()

            if uuid_val:
                self.adoptarLink = f"{host}/adopt/{uuid_val}"
                # Antes de que el servidor registre el dispositivo, el QR lleva
                # a "Paxaprinter no encontrada".
                if self._registrado:
                    self._preparar_qr(self.adoptarLink)
                else:
                    self.qrCodeLink = ""
                self.linkError = ""
                logger.debug(f"Links actualizados - UUID: {uuid_val[:8]}...")
            else:
                # Mejor un mensaje explícito que un botón que lleva a un error
                # del servidor.
                self.adoptarLink = ""
                self.qrCodeLink = ""
                self.linkError = ("No se pudo generar el identificador de este "
                                  "dispositivo. Reiniciá la aplicación.")
                logger.error("UUID no disponible ni regenerable: "
                             "la vinculación no puede continuar.")
        except Exception as e:
            logger.error(f"Error actualizando links: {e}", exc_info=True)
            self.linkError = f"Error preparando la vinculación: {e}"

    def _preparar_qr(self, link):
        """Genera el QR en otro hilo y lo muestra cuando está listo."""
        def mostrar(ruta):
            # Mientras se generaba pudo cambiar el link (otro uuid u otro host).
            if self._registrado and self.adoptarLink == link:
                self.qrCodeLink = ruta

        def generar():
            ruta = generar_qr(link)
            Clock.schedule_once(lambda dt: mostrar(ruta), 0)

        self._qr_thread = threading.Thread(target=generar, daemon=True, name="qr-de-vinculacion")
        self._qr_thread.start()

    def ir_a_logs(self):
        """
        Abre el registro desde la pantalla de vinculación.

        Hasta ahora los logs solo eran accesibles desde la pantalla principal,
        a la que se llega **después** de vincular. O sea que cuando la
        vinculación fallaba —el único momento en que hacen falta— no había
        forma de verlos desde el dispositivo.
        """
        try:
            if not self.manager:
                logger.error("Sin ScreenManager: no se puede abrir el registro.")
                return
            pantalla_logs = self.manager.get_screen("logs")
            # Para que "Volver" traiga de vuelta acá y no a 'main', que todavía
            # no es un destino válido.
            pantalla_logs.volver_a = self.name or "adopt"
            self.manager.current = "logs"
        except Exception as e:
            logger.error(f"No se pudo abrir la pantalla de registro: {e}",
                         exc_info=True)
            self.linkError = f"No se pudo abrir el registro: {e}"

    def registrar_en_servidor(self):
        """
        Reintenta el registro (discover) y refleja el resultado en pantalla.

        Sin registro previo, el servidor no tiene una Paxaprinter con este uuid
        y la vinculación termina en ":: Paxaprinter no encontrada" — un error
        del servidor que no le dice nada al usuario sobre qué falló ni qué
        hacer. Con esto el estado queda a la vista y se puede reintentar sin
        reinstalar.
        """
        ok, mensaje = self._intentar_registro()
        self.linkError = mensaje
        return ok

    def _intentar_registro(self):
        """
        Manda el discover y devuelve (ok, mensaje_de_error).

        No toca la UI: se puede llamar desde un hilo que no es el de Kivy.
        """
        try:
            from fiscalberry.common.discover import send_discover

            if send_discover():
                logger.info("Dispositivo registrado en el servidor.")
                return True, ""

            logger.error("El discover no pudo registrar el dispositivo.")
            return False, ("No se pudo registrar el dispositivo en el "
                           "servidor. Revisá la conexión y reintentá.")
        except Exception as e:
            logger.error(f"Error registrando el dispositivo: {e}", exc_info=True)
            return False, f"No se pudo contactar al servidor: {e}"

    def _registrar_en_segundo_plano(self):
        """
        Reintenta el discover hasta que el servidor confirme el registro.

        Mientras tanto no hay QR y "Abrir vinculación" queda deshabilitado: los
        dos llevan a una página que todavía no encuentra el dispositivo.
        """
        if self.registrando or configberry.is_comercio_adoptado():
            return

        from fiscalberry.common.discover import send_discover_hasta_registrar

        def on_intento_fallido(intento, espera):
            texto = (f"No se pudo registrar el dispositivo en el servidor (intento "
                     f"{intento}). Reintentando en {espera} s; revisá la conexión.")
            Clock.schedule_once(lambda dt: setattr(self, "linkError", texto), 0)

        def registrar():
            if send_discover_hasta_registrar(on_intento_fallido=on_intento_fallido):
                Clock.schedule_once(self._registrado_en_servidor, 0)

        self.registrando = True
        self._registro_thread = threading.Thread(target=registrar, daemon=True)
        self._registro_thread.start()

    def _registrado_en_servidor(self, dt=None):
        """Hilo de Kivy: el servidor ya conoce el dispositivo, se muestra el QR."""
        logger.info("Dispositivo registrado en el servidor: se muestra el QR de adopción.")
        self.registrando = False
        self.marcar_registrado(True)
        self._update_links()
        if self.al_registrar:
            self.al_registrar()

    def _regenerar_uuid(self):
        """
        Vuelve a darle identidad al dispositivo cuando el config.ini la perdió.

        En Android es recuperable sin costo: el uuid se deriva de ANDROID_ID, así
        que el que se regenera es EL MISMO de antes y no hay que re-vincular.
        """
        try:
            from fiscalberry.common.device_uuid import generate_device_uuid

            nuevo = generate_device_uuid()
            configberry.set("SERVIDOR", {"uuid": nuevo})
            # Si faltaba el uuid, el resto de [SERVIDOR] tampoco está: sin
            # sio_host el discover no sabe a qué servidor registrar el equipo.
            configberry.asegurar_claves_servidor()
            logger.info(f"UUID regenerado: {nuevo[:8]}...")
            return nuevo
        except Exception as e:
            logger.error(f"No se pudo regenerar el uuid: {e}", exc_info=True)
            return ""
    
    def open_adoption_link(self):
        """
        Abre el link de adopción en el navegador.
        Usa Intent para Android o webbrowser para Desktop.

        El link se abre SIEMPRE que sea válido, igual que el QR (issue #191).
        Antes, si el dispositivo no figuraba como registrado, se reenviaba el
        discover en el hilo de Kivy (UI congelada hasta 30 s) y, si fallaba,
        el botón se negaba a abrir el link: la adopción solo andaba con el QR,
        aunque el dispositivo ya estuviera registrado en el servidor.
        """
        try:
            url = self.adoptarLink

            if not link_de_adopcion_valido(url):
                self.linkError = ("La vinculación todavía no está lista. "
                                  "Reiniciá la aplicación.")
                logger.error("Se intentó abrir un link de adopción sin uuid: %r", url)
                return

            if self._registrado:
                self._abrir_link(url)
                return

            # Ya hay un reintento en curso: un segundo click no lanza otro.
            if self.registrando:
                return

            # El servidor solo conoce este dispositivo si el discover llegó, así
            # que se reintenta antes de abrir; pero en otro hilo, y sin que un
            # fallo impida abrir el link.
            self.registrando = True
            self.linkError = ""
            self._registro_thread = threading.Thread(
                target=self._registrar_y_abrir, args=(url,), daemon=True
            )
            self._registro_thread.start()

        except Exception as e:
            self.registrando = False
            self.linkError = f"No se pudo abrir la vinculación: {e}"
            logger.error(f"Error al abrir navegador: {e}", exc_info=True)

    def _registrar_y_abrir(self, url):
        """Hilo de fondo: reintenta el discover y vuelve al hilo de Kivy."""
        ok, mensaje = self._intentar_registro()
        Clock.schedule_once(lambda dt: self._fin_registro(url, ok, mensaje), 0)

    def _fin_registro(self, url, ok, mensaje):
        """Hilo de Kivy: refleja el resultado del registro y abre el link."""
        self.registrando = False
        self._registrado = ok
        if not ok:
            # Aviso, no bloqueo: el dispositivo puede estar registrado de antes
            # (el QR funciona justamente por eso).
            self.linkError = (f"{mensaje} Se abrió la vinculación igual; si la "
                              "página no encuentra el dispositivo, reintentá.")
        self._abrir_link(url)

    def _abrir_link(self, url):
        """
        Abre la URL en el navegador del sistema.

        Si no se puede, lo dice en pantalla con el link y la alternativa del
        QR, en vez de dejarlo solo en el log.
        """
        try:
            if is_android():
                abierto = self._open_url_android(url)
            else:
                import webbrowser
                abierto = webbrowser.open(url)
        except Exception as e:
            logger.error(f"Error al abrir navegador: {e}", exc_info=True)
            abierto = False

        if not abierto:
            logger.error("No se pudo abrir el navegador con %s", url)
            self.linkError = ("No se pudo abrir el navegador. Escaneá el QR "
                              f"o entrá a:\n{url}")
        return abierto
    
    def _open_url_android(self, url):
        """
        Abre una URL usando Intent de Android.
        
        Args:
            url: URL a abrir
            
        Returns:
            bool: True si se abrió exitosamente, False en caso contrario
        """
        try:
            from jnius import autoclass

            Intent = autoclass('android.content.Intent')
            Uri = autoclass('android.net.Uri')
            
            intent = Intent()
            intent.setAction(Intent.ACTION_VIEW)
            intent.setData(Uri.parse(url))
            
            # Obtener la actividad actual usando PythonActivity
            PythonActivity = autoclass('org.kivy.android.PythonActivity')
            currentActivity = PythonActivity.mActivity
            currentActivity.startActivity(intent)
            
            logger.debug("Intent de Android lanzado")
            return True
            
        except Exception as e:
            logger.error(f"Error abriendo URL con Intent: {e}", exc_info=True)
            return False
    
    def manual_check_adoption(self):
        """Botón "Ya completé la vinculación": mira si el equipo quedó vinculado."""
        try:
            if configberry.is_comercio_adoptado():
                logger.info("Verificación manual: el equipo está vinculado.")
                app = App.get_running_app()
                if app is not None:
                    app.after_adoption()
            else:
                logger.info("Verificación manual: el equipo todavía no está vinculado.")
                self.linkError = ("Todavía no figura la vinculación. Terminá el paso en "
                                  "la página y esperá unos segundos.")
        except Exception as e:
            logger.error(f"Error en verificación manual: {e}", exc_info=True)
