from kivy.uix.screenmanager import Screen
from kivy.properties import BooleanProperty, StringProperty
from kivy.clock import Clock
from kivy.utils import platform as plataforma_kivy
from fiscalberry.common.fiscalberry_logger import getLogFilePath, getLogger, readLogTail
from fiscalberry.version import VERSION
import platform
import os
import subprocess

logger = getLogger("GUI.LogScreen")

TITULO_AL_COMPARTIR = "Logs de Fiscalberry"

# Escape en la PC; el botón o el gesto de "Atrás" en Android.
TECLA_ATRAS = 27

# Cada cuánto se relee el log mientras la pantalla está a la vista.
INTERVALO_SEGUNDOS = 1
# Tope de renglones en pantalla, por si las líneas son muy cortas.
MAX_LINEAS = 300

# Al compartir va más registro que el que entra en pantalla: lo que hace falta
# para diagnosticar suele haber pasado un rato antes (al abrir la app, en el
# primer intento de impresión). El tope es el de un mensaje de WhatsApp, que
# no acepta más de 65.536 caracteres.
BYTES_AL_COMPARTIR = 60_000


def _equipo_android():
    """Marca, modelo y versión de Android: lo primero que pregunta soporte."""
    from jnius import autoclass

    Build = autoclass("android.os.Build")
    Version = autoclass("android.os.Build$VERSION")
    return "%s %s, Android %s" % (Build.MANUFACTURER, Build.MODEL, Version.RELEASE)


def _compartir_texto_android(titulo, texto):
    """Abre el "Compartir con..." de Android con un texto (WhatsApp, mail...).

    Es texto y no el archivo adjunto a propósito: el log está en la carpeta
    privada de la app, y para que otra app pueda leerlo haría falta publicar
    esa carpeta con un FileProvider.
    """
    from jnius import autoclass, cast

    Intent = autoclass("android.content.Intent")
    String = autoclass("java.lang.String")
    PythonActivity = autoclass("org.kivy.android.PythonActivity")

    def java(cadena):
        return cast("java.lang.CharSequence", String(cadena))

    intent = Intent()
    intent.setAction(Intent.ACTION_SEND)
    intent.setType("text/plain")
    intent.putExtra(Intent.EXTRA_SUBJECT, java(titulo))
    intent.putExtra(Intent.EXTRA_TEXT, java(texto))
    PythonActivity.mActivity.startActivity(Intent.createChooser(intent, java(titulo)))


class LogScreen(Screen):
    # El final del log tal como se leyó; es también lo que se comparte.
    logs = StringProperty("")
    logFilePath = StringProperty("")  # Propiedad para almacenar la ruta del log
    # En un teléfono "Abrir archivo" no hacía nada: no hay con qué abrir un
    # archivo de la carpeta privada de la app. Ahí el botón es "Compartir".
    en_android = BooleanProperty(plataforma_kivy == "android")
    # A qué pantalla vuelve el botón "Volver". Antes estaba fijo en 'main', que
    # es inalcanzable si el comercio todavía no se vinculó: quien entrara a los
    # logs desde la pantalla de vinculación quedaba sin salida.
    volver_a = StringProperty("main")

    # El log se relee solo mientras la pantalla está a la vista: oculta no
    # hay nadie que lo lea, y armar renglones en el hilo de la pantalla traba
    # a la principal justo cuando hay movimiento.
    _reloj = None

    # -- "Atrás" ----------------------------------------------------------------
    # En Android el botón o el gesto de "Atrás" llega como la tecla 27 (Escape),
    # y Kivy por su cuenta manda la app a segundo plano. Desde los logs lo que se
    # espera es volver a la pantalla anterior, así que mientras esta pantalla
    # está a la vista la tecla se atiende acá.

    def on_pre_enter(self, *args):
        self._escuchar_teclado(True)
        self._seguir_el_log(True)

    def on_leave(self, *args):
        self._escuchar_teclado(False)
        self._seguir_el_log(False)
        # Sin texto no quedan renglones dibujados ocupando memoria.
        self._mostrar("")

    def _seguir_el_log(self, activo):
        if self._reloj is not None:
            self._reloj.cancel()
            self._reloj = None
        if activo:
            self.update_logs(0)
            self._reloj = Clock.schedule_interval(self.update_logs, INTERVALO_SEGUNDOS)

    def _escuchar_teclado(self, activo):
        try:
            from kivy.core.window import Window
        except Exception:
            return
        # unbind primero: bind dos veces dejaría la tecla atendida dos veces.
        Window.unbind(on_keyboard=self._tecla)
        if activo:
            Window.bind(on_keyboard=self._tecla)

    def _tecla(self, _ventana, tecla, *_args):
        if tecla != TECLA_ATRAS:
            return False
        self.volver()
        return True

    def volver(self):
        """A la pantalla desde la que se entró a los logs."""
        if self.manager is not None:
            self.manager.current = self.volver_a


    def compartir_logs(self):
        """Android: manda lo que se ve en pantalla por la app que elija el
        usuario. Es lo que pide soporte cuando algo no imprime."""
        try:
            try:
                equipo = _equipo_android()
            except Exception:
                equipo = "Android"
            texto = "Fiscalberry %s - %s\n\n%s" % (VERSION, equipo, self._registro_para_compartir())
            _compartir_texto_android(TITULO_AL_COMPARTIR, texto)
        except Exception as e:
            # Al log: en un segundo aparece en esta misma pantalla.
            logger.error("No se pudieron compartir los logs: %s", e)

    def _registro_para_compartir(self):
        """El final del log, más largo que el que se ve; si no se puede leer,
        lo que hay en pantalla."""
        try:
            registro = readLogTail(max_bytes=BYTES_AL_COMPARTIR,
                                   path=self.logFilePath or None)
        except Exception as e:
            logger.warning("No se pudo leer más registro para compartir: %s", e)
            return self.logs
        if len(registro) > BYTES_AL_COMPARTIR:
            # Lo último, desde un comienzo de renglón.
            registro = registro[-BYTES_AL_COMPARTIR:].split("\n", 1)[-1]
        return registro or self.logs

    def open_log_file(self):
        """Abre el archivo de log en el editor de texto predeterminado."""
        if self.en_android:
            self.compartir_logs()
            return
        if self.logFilePath:

            try:
                system = platform.system()
                if system == "Windows":
                    # os.startfile opens the file with the default application on Windows
                    os.startfile(self.logFilePath)
                elif system == "Darwin":  # macOS
                    subprocess.Popen(["open", self.logFilePath])
                else:  # Linux and other Unix-like systems
                    # xdg-open opens the file with the default application on Linux
                    subprocess.Popen(["xdg-open", self.logFilePath])
            except FileNotFoundError:
                self._mostrar(f"Error: No se encontró el archivo de log en {self.logFilePath}")
            except OSError as e:
                # Catch errors like 'xdg-open' or 'open' not found, or no default app associated
                self._mostrar(f"Error al abrir el log con la aplicación predeterminada: {e}")
            except Exception as e:
                self._mostrar(f"Error inesperado al abrir el log: {e}")
        else:
            self._mostrar("No se ha encontrado la ruta del archivo de log.")

    def update_logs(self, dt):
        """Relee el final del log y, si cambió, lo muestra."""
        # Corre en un Clock: una excepción acá se propaga y tumba la app. Todo
        # el cuerpo va protegido.
        try:
            log_path = getLogFilePath()
        except Exception as e:
            self._mostrar(f"Error obteniendo la ruta del log: {e}")
            return
        self.logFilePath = log_path if log_path else ""

        if not self.logFilePath:
            self._mostrar("No hay archivo de log configurado.\n"
                          "Los logs se muestran solo en consola.")
            return

        try:
            # Solo el final del archivo, nunca entero.
            self._mostrar(readLogTail(path=self.logFilePath))
        except Exception as e:
            self._mostrar(f"Error al leer log: {e}")

    def _mostrar(self, texto):
        """
        Pone `texto` en la lista, un renglón por línea. La lista solo dibuja
        los renglones que se ven, así que una línea nueva cuesta un renglón y
        no volver a dibujar todo el log.
        """
        if texto == self.logs:
            return
        self.logs = texto
        lista = self.ids.get("lista")
        if lista is None:
            return
        # Quien subió a leer algo no es arrastrado al final con cada línea.
        estaba_al_final = lista.scroll_y <= 0.01 or not lista.data
        lineas = [linea for linea in texto.splitlines() if linea.strip()]
        lista.data = [{"text": linea} for linea in lineas[-MAX_LINEAS:]]
        if estaba_al_final:
            lista.scroll_y = 0
