#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Servicio de impresión en Android.

Corre en su propio proceso, como servicio en primer plano, y es el dueño de
las conexiones de Socket.IO y MQTT: la pantalla puede cerrarse o quedar
congelada en segundo plano sin que se deje de imprimir.

Lo que hace este archivo es mantener eso vivo:

- mientras el equipo esté vinculado, arma el ServiceController y lo vuelve a
  armar cada vez que termina, sea por un error o porque pidieron reiniciarlo;
- retiene la CPU y el WiFi para que las conexiones no se duerman;
- mantiene al día el texto de la notificación fija;
- deja en el log lo que hace falta para entender por qué Android lo cortó.

Cuando el equipo no está vinculado no hay nada que imprimir y el servicio se
detiene: la pantalla lo vuelve a iniciar al vincular. También se detiene si lo
piden desde la pantalla, y ahí no vuelve hasta que toquen «Iniciar servicio» o
se reinicie el equipo.
"""

import faulthandler
import logging
import os
import shutil
import signal
import sys
import threading
import time
import traceback

ARCHIVO_DE_CAIDAS = "crash-servicio.log"
# La copia entera del último rastro que se pasó al log.
ARCHIVO_DE_CAIDAS_ANTERIOR = "crash-servicio.anterior.log"

# Si el servicio falla en cada arranque antes de tener log, cada intento agrega
# su traza y nadie vacía el archivo: pasado esto se empieza de nuevo.
TOPE_DEL_ARCHIVO_DE_CAIDAS = 512 * 1024

# Cuánto de un rastro se copia al log, y cuánto de eso es el principio.
MAXIMO_DEL_RASTRO = 30000
_COMIENZO_DEL_RASTRO = 20000

# Cómo empiezan las dos líneas que deja el arranque sobre el proceso anterior.
# El diagnóstico para soporte las busca en el log (common/support_report.py):
# tienen que coincidir.
CAIDA_ANTERIOR = "El proceso anterior del servicio se cayó y dejó este rastro"
SALIDA_ANTERIOR = "La vez anterior el servicio terminó"

# Abierto mientras viva el proceso: faulthandler escribe ahí directamente
# desde C, justo cuando Python ya no puede loguear nada.
_archivo_de_caidas = None


def _carpeta_de_caidas():
    """
    La carpeta privada de la app, que python-for-android deja en esta variable
    antes de arrancar Python. Saberla no depende de ningún import del
    proyecto, que es justo lo que puede estar fallando.
    """
    return os.environ.get("ANDROID_PRIVATE")


def _anotar_caida(titulo, tipo, valor, traza):
    """Al log; y si este proceso no llegó a tener log, al archivo de caídas."""
    try:
        from fiscalberry.common import fiscalberry_logger

        if fiscalberry_logger.hay_log_en_archivo():
            logging.getLogger("AndroidService").critical(
                titulo, exc_info=(tipo, valor, traza))
            return
    except Exception:
        pass
    if _archivo_de_caidas is None:
        return
    try:
        _archivo_de_caidas.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {titulo}\n")
        traceback.print_exception(tipo, valor, traza, file=_archivo_de_caidas)
        _archivo_de_caidas.flush()
    except Exception:
        pass


def registrar_caidas(carpeta=None):
    """
    Deja rastro de lo que termina el proceso sin pasar por el log.

    Sin esto, lo único que quedaba era logcat, que nadie en el local puede
    leer: un import que falla después de una actualización, una excepción en
    un hilo o un error nativo de una librería se veían como "dejó de imprimir"
    y nada más.

    - Excepción sin atajar, en el hilo principal o en cualquier otro: al log
      con su traza. Si el proceso todavía no tiene log (falló antes), al
      archivo de caídas.
    - Error nativo (señal fatal): faulthandler deja la pila de cada hilo en el
      archivo de caídas. El próximo arranque lo copia al log.
    - Servicio colgado: lo mismo, cuando lo pide Autocontrol.java.
    """
    global _archivo_de_caidas
    try:
        carpeta = carpeta or _carpeta_de_caidas()
        if carpeta:
            os.makedirs(carpeta, exist_ok=True)
            ruta = os.path.join(carpeta, ARCHIVO_DE_CAIDAS)
            crecio_demasiado = (os.path.exists(ruta)
                                and os.path.getsize(ruta) > TOPE_DEL_ARCHIVO_DE_CAIDAS)
            _archivo_de_caidas = open(ruta, "w" if crecio_demasiado else "a", encoding="utf-8")
            faulthandler.enable(file=_archivo_de_caidas, all_threads=True)
            # La manda Autocontrol.java antes de reiniciar un servicio colgado.
            if hasattr(faulthandler, "register"):
                faulthandler.register(signal.SIGUSR2, file=_archivo_de_caidas, all_threads=True)
    except Exception as e:
        print(f"No se pudo activar el registro de caídas: {e}")

    anterior = sys.excepthook

    def excepcion_sin_atajar(tipo, valor, traza):
        if not issubclass(tipo, (SystemExit, KeyboardInterrupt)):
            _anotar_caida("El servicio de impresión terminó por un error sin atajar",
                          tipo, valor, traza)
        anterior(tipo, valor, traza)

    def excepcion_en_un_hilo(args):
        if issubclass(args.exc_type, SystemExit):
            return
        nombre = args.thread.name if args.thread else "?"
        _anotar_caida(f"Excepción sin atajar en el hilo {nombre}",
                      args.exc_type, args.exc_value, args.exc_traceback)

    sys.excepthook = excepcion_sin_atajar
    threading.excepthook = excepcion_en_un_hilo


def _recortado(rastro):
    """
    Un rastro, a un tamaño que entre en el log. Se conserva el principio:
    faulthandler escribe primero la señal y la pila del hilo que se cayó, y
    recién después la de todos los demás hilos. Y el final, que es lo último
    que se anotó. Se recorta el medio.
    """
    if len(rastro) <= MAXIMO_DEL_RASTRO:
        return rastro
    final = MAXIMO_DEL_RASTRO - _COMIENZO_DEL_RASTRO
    return (rastro[:_COMIENZO_DEL_RASTRO]
            + f"\n[... {len(rastro) - MAXIMO_DEL_RASTRO} caracteres recortados ...]\n"
            + rastro[-final:])


def informar_caida_anterior(carpeta=None):
    """
    Copia al log lo que el proceso anterior dejó en el archivo de caídas y lo
    vacía. Es la única forma de que un error nativo llegue a "Ver Logs". El
    rastro entero queda en ARCHIVO_DE_CAIDAS_ANTERIOR.
    """
    registro = logging.getLogger("AndroidService")
    try:
        carpeta = carpeta or _carpeta_de_caidas()
        if not carpeta:
            return
        ruta = os.path.join(carpeta, ARCHIVO_DE_CAIDAS)
        if not os.path.exists(ruta) or os.path.getsize(ruta) == 0:
            return
        try:
            shutil.copyfile(ruta, os.path.join(carpeta, ARCHIVO_DE_CAIDAS_ANTERIOR))
            entero = f" (entero en {ARCHIVO_DE_CAIDAS_ANTERIOR})"
        except Exception as e:
            registro.warning(f"No se pudo guardar la copia del archivo de caídas: {e}")
            entero = ""
        # No se lo renombra ni se lo borra: este proceso ya lo tiene abierto
        # para sus propias caídas.
        with open(ruta, "r+", encoding="utf-8", errors="replace") as archivo:
            rastro = archivo.read()
            archivo.truncate(0)
        registro.error(f"{CAIDA_ANTERIOR}{entero}:\n{_recortado(rastro)}")
    except Exception as e:
        registro.warning(f"No se pudo leer el archivo de caídas: {e}")


# Antes que el resto de los imports, que son justamente lo que puede fallar.
# Solo como servicio: importado desde otro lado (los tests) no toca al proceso.
if __name__ == "__main__":
    registrar_caidas()

from fiscalberry.common.fiscalberry_logger import (
    getLogger, hay_log_en_archivo, setup_file_logging)

# A archivo desde el arranque: este proceso no tiene UI y sus logs solo irían a
# logcat, invisible para el usuario. La pantalla "Ver Logs" lee este archivo.
setup_file_logging(role="service")
logger = getLogger("AndroidService")

# Apenas hay log, y antes de los imports que quedan: si el que revienta es uno
# de esos, cada arranque dejaría su rastro y ninguno llegaría nunca al log. Sin
# log en archivo no se toca: copiarlo sería perderlo.
if __name__ == "__main__" and hay_log_en_archivo():
    informar_caida_anterior()

from fiscalberry.android import salud
from fiscalberry.common.Configberry import Configberry
from fiscalberry.common.printer_health import resumen_para_pantalla
from fiscalberry.common.reintentos import Reintentos
from fiscalberry.common.service_controller import ServiceController
from fiscalberry.common.service_status import clear_status, parada_pedida, read_status

try:
    from jnius import autoclass
    ANDROID_AVAILABLE = True
except ImportError:
    autoclass = None
    ANDROID_AVAILABLE = False


# Argumento con el que el Java inicia el servicio cuando lo levanta el sistema
# (equipo recién prendido, app recién actualizada, reinicio de Android o el
# vigía) y no la app. python-for-android lo deja en PYTHON_SERVICE_ARGUMENT.
INICIADO_POR_EL_SISTEMA = "arranque-del-sistema"

# La notificación fija del servicio. La publica el Java al pasar a primer plano
# (Avisos.java); acá solo se le cambia el texto. Tienen que coincidir.
CANAL_DEL_SERVICIO = "fiscalberry_service"
NOMBRE_DEL_CANAL = "Servicio de impresión"
ID_DEL_SERVICIO = 1

# Constantes de Android, por valor: pyjnius solo expone las de la propia clase
# y varias de estas viven en clases distintas de las que se usan acá.
_PARTIAL_WAKE_LOCK = 1              # PowerManager
_WIFI_MODE_FULL_HIGH_PERF = 3       # WifiManager
_IMPORTANCE_LOW = 2                 # NotificationManager
_PRIORITY_LOW = -1                  # Notification
_FLAG_UPDATE_CURRENT = 0x08000000   # PendingIntent
_FLAG_IMMUTABLE = 0x04000000        # PendingIntent
_TODOS = 2147483647                 # Integer.MAX_VALUE

# Los textos de la notificación.
LISTO = "Listo para imprimir"
CONECTANDO = "Conectando…"
SIN_CONEXION = "Sin conexión, reintentando…"
NO_IMPRIME = "No está imprimiendo"
FALTA_PERMISO = "Falta un permiso: tocá para abrir"
SIN_CONFIGURACION = "No se puede leer la configuración"

# ApplicationExitInfo.getReason(), en palabras.
_MOTIVOS_DE_SALIDA = {
    1: "el proceso terminó solo",
    2: "lo mató una señal",
    3: "Android lo cerró por falta de memoria",
    4: "error sin atajar en la app",
    5: "error nativo",
    6: "dejó de responder",
    7: "falló al iniciar",
    8: "cambió un permiso",
    9: "Android lo cerró por gastar demasiados recursos",
    10: "lo pidió el usuario (forzar detención o cerrar desde la lista de apps activas)",
    11: "se detuvo al usuario del equipo",
    12: "murió un proceso del que dependía",
    13: "el sistema lo cerró",
    14: "el sistema lo congeló",
    15: "cambió el estado del paquete",
    16: "se actualizó la app",
}

# Cuánto puede decir "Conectando…" la notificación sin que haya fallado nada.
# Conectar lleva segundos; pasado esto, algo no anda aunque nadie haya
# informado un error (el servidor no mandó los datos del broker, por ejemplo).
PLAZO_PARA_CONECTAR_SEGUNDOS = 60

# Una corrida de los servicios que duró esto no terminó por un problema de
# arranque: si después falla, la espera vuelve a empezar de abajo.
CORRIDA_ESTABLE_SEGUNDOS = 60

# Cada cuánto se repite en el log la traza completa de un mismo error.
TRAZA_CADA_SEGUNDOS = 3600

# Tope del motivo que va al archivo de estado mientras se espera para volver a
# arrancar: el archivo se reescribe y se lee cada pocos segundos.
LARGO_DEL_MOTIVO = 300

# Cómo empieza la línea del log de cada caída de los servicios. La cuenta
# build_tools/probar_en_emulador.sh: tienen que coincidir.
SERVICIOS_DETENIDOS = "Los servicios se detuvieron"

service_controller = None
_wakelock = None
_wifi_lock = None


def _lo_inicio_el_sistema():
    return os.environ.get("PYTHON_SERVICE_ARGUMENT", "") == INICIADO_POR_EL_SISTEMA


def _servicio():
    """El Service de Android de este proceso, o None fuera de Android."""
    if not ANDROID_AVAILABLE:
        return None
    return autoclass("org.kivy.android.PythonService").mService


def _nivel_de_api():
    try:
        return salud.nivel_de_api() if ANDROID_AVAILABLE else 0
    except Exception as e:
        logger.warning(f"No se pudo leer la versión de Android: {e}")
        return 0


def en_primer_plano(servicio=None):
    """
    Si Android tiene a este servicio en primer plano: True, False, o None si no
    lo informa. `servicio`: el Service de este proceso, para quien ya lo tiene.

    Que el Java lo haya pedido no alcanza: con la batería de la app en
    "Restringido" Android ignora el pedido sin dar error, y si el usuario la
    restringe con el servicio corriendo le saca el primer plano y la
    notificación. Se le pregunta a Android, igual que hace el Java
    (FiscalberryService.androidIgnoroElPrimerPlano).
    """
    try:
        servicio = servicio or _servicio()
        if servicio is None:
            return None
        # Desde Android 8 solo trae los servicios de la propia app. El de
        # impresión es el único que corre en este proceso.
        corriendo = servicio.getSystemService("activity").getRunningServices(_TODOS)
        if corriendo is None:
            return None
        for i in range(corriendo.size()):
            informe = corriendo.get(i)
            if informe.pid == os.getpid():
                return bool(informe.foreground)
    except Exception as e:
        logger.debug(f"No se pudo ver si el servicio está en primer plano: {e}")
    return None


def detener_servicio():
    """
    Le dice a Android que este servicio terminó (stopSelf).

    Volver de run_service_logic() no alcanza: python-for-android termina el
    proceso con exit() sin avisarle a Android, y como el servicio es "sticky"
    Android lo vuelve a levantar a los pocos segundos.

    Es lo último que se hace: python-for-android mata el proceso apenas
    Android destruye el servicio.
    """
    try:
        servicio = _servicio()
        if servicio is not None:
            servicio.stopSelf()
    except Exception as e:
        logger.error(f"No se pudo detener el servicio: {e}")


# --- autocontrol ---------------------------------------------------------------

_autocontrol = None


def iniciar_autocontrol():
    """
    Desde acá, si este proceso deja de llamar a latir() cinco minutos, el Java
    lo termina y Android lo reinicia (Autocontrol.java). En el APK de GitHub,
    que no trae ese Java, no hay autocontrol.
    """
    global _autocontrol
    try:
        servicio = _servicio()
        if servicio is None:
            return
        autocontrol = autoclass("com.paxapos.fiscalberry.Autocontrol")
        autocontrol.vigilar(servicio)
        _autocontrol = autocontrol
    except Exception as e:
        logger.warning(f"El servicio no se va a reiniciar solo si se cuelga: {e}")


def latir():
    """El servicio avanza. La llama cada bucle por el que puede estar pasando."""
    if _autocontrol is not None:
        _autocontrol.latir()


# --- CPU y WiFi ----------------------------------------------------------------

def retener_cpu():
    """
    Retiene la CPU (PARTIAL_WAKE_LOCK) mientras el equipo esté vinculado.

    Hace falta: los keepalive de MQTT y de Socket.IO son temporizadores de este
    proceso. Con la pantalla apagada Android suspende la CPU, los
    temporizadores no corren, el servidor da la conexión por muerta y los
    tickets no llegan hasta que alguien prende la pantalla. Que el servicio
    esté en primer plano no lo impide.

    Costo conocido: Google Play mide el tiempo con la CPU retenida (Android
    vitals, "excessive partial wake locks": más de 2 horas por día) y puede
    marcarlo en la ficha de la app. Un servidor de impresión que recibe
    tickets a toda hora lo supera siempre. Se decidió que la conexión va
    primero; ver docs/FISCALBERRY_ANDROID_CONTEXT.md.
    """
    global _wakelock
    try:
        servicio = _servicio()
        if servicio is None:
            return False
        candado = servicio.getSystemService("power").newWakeLock(
            _PARTIAL_WAKE_LOCK, "Fiscalberry:ServiceWakeLock")
        # Sin cuenta de referencias: un solo release() lo suelta, se haya
        # tomado las veces que se haya tomado.
        candado.setReferenceCounted(False)
        candado.acquire()
        _wakelock = candado
        logger.info(f"CPU retenida: {'sí' if candado.isHeld() else 'NO'}")
        return True
    except Exception as e:
        logger.error(f"No se pudo retener la CPU: {e}")
        return False


def retener_wifi():
    """
    Le pide al WiFi que no entre en ahorro de energía.

    Siempre WIFI_MODE_FULL_HIGH_PERF, en todas las versiones: es el único modo
    que vale con la pantalla apagada o la app en segundo plano. El más nuevo
    (LOW_LATENCY) solo vale con la pantalla prendida y la app al frente, que
    es justo cuando no hace falta. Desde Android 14 el sistema lo trata como
    LOW_LATENCY y ningún modo evita el ahorro con la pantalla apagada: ahí la
    conexión depende de los keepalive y de reconectar rápido cuando vuelve la
    red.
    """
    global _wifi_lock
    try:
        servicio = _servicio()
        if servicio is None:
            return False
        candado = servicio.getSystemService("wifi").createWifiLock(
            _WIFI_MODE_FULL_HIGH_PERF, "Fiscalberry:ServiceWifiLock")
        candado.setReferenceCounted(False)
        candado.acquire()
        _wifi_lock = candado
        logger.info(f"WiFi retenido en alto rendimiento: {'sí' if candado.isHeld() else 'NO'}")
        return True
    except Exception as e:
        logger.error(f"No se pudo retener el WiFi: {e}")
        return False


def soltar_cpu_y_wifi():
    global _wakelock, _wifi_lock
    for nombre, candado in (("la CPU", _wakelock), ("el WiFi", _wifi_lock)):
        try:
            if candado is not None and candado.isHeld():
                candado.release()
        except Exception as e:
            logger.error(f"No se pudo soltar {nombre}: {e}")
    _wakelock = None
    _wifi_lock = None


# --- por qué se cayó la vez anterior -------------------------------------------------

def _nombre_del_proceso():
    with open("/proc/self/cmdline", "rb") as archivo:
        return archivo.read().split(b"\0")[0].decode("utf-8", errors="replace")


def informar_salida_anterior(api):
    """
    Deja en el log por qué terminó la última vez el proceso del servicio según
    Android (ApplicationExitInfo, Android 11+): falta de memoria, el usuario,
    un error nativo. Sin esto, "dejó de imprimir a las 3 de la mañana" no
    tiene respuesta.
    """
    if api < 30:
        return
    try:
        servicio = _servicio()
        if servicio is None:
            return
        salidas = servicio.getSystemService("activity").getHistoricalProcessExitReasons(
            servicio.getPackageName(), 0, 10)
        proceso = _nombre_del_proceso()
        for i in range(salidas.size()):
            salida = salidas.get(i)
            if salida.getProcessName() != proceso:
                continue
            cuando = time.strftime("%Y-%m-%d %H:%M:%S",
                                   time.localtime(salida.getTimestamp() / 1000))
            motivo = _MOTIVOS_DE_SALIDA.get(salida.getReason(), "motivo desconocido")
            detalle = salida.getDescription()
            logger.info(
                f"{SALIDA_ANTERIOR} el {cuando}: {motivo} "
                f"(motivo {salida.getReason()}, estado {salida.getStatus()}"
                + (f", {detalle}" if detalle else "") + ")")
            return
    except Exception as e:
        logger.warning(f"No se pudo leer por qué terminó el servicio la vez anterior: {e}")


# --- salud ---------------------------------------------------------------------------

class SaludDelServicio:
    """
    La salud de Android vista desde el servicio: se publica en el estado y
    cada cambio queda en el log, para que leyéndolo se entienda por qué
    Android pudo haber cortado el servicio.
    """

    def __init__(self):
        self.ultima = None

    def leer(self):
        """Lo que se publica en el estado (ver ServiceController.agregar_al_estado)."""
        leida = salud.leer_salud()
        if leida != self.ultima:
            explicaciones = [salud.EXPLICACIONES[p] for p in salud.problemas(leida)]
            logger.info(
                f"Salud en Android: {salud.describir(leida)}. "
                + ("Android puede cortar el servicio: " + "; ".join(explicaciones)
                   if explicaciones else "Sin problemas."))
        if leida.get("arranque_rechazado") and en_primer_plano() is not False:
            # Quien lee es el servicio, o sea que ya está corriendo: el rechazo
            # quedó en el log y dejó de ser un problema. La marca no la borra
            # nadie más. Salvo que Android no lo tenga en primer plano: ahí el
            # arranque no fue bueno (lo cierra apenas la app deja de verse), el
            # Java dejó la marca a propósito y la pantalla la tiene que mostrar.
            salud.borrar_arranque_rechazado()
            leida = dict(leida, arranque_rechazado=None)
        self.ultima = leida
        return leida


# --- vinculación ---------------------------------------------------------------------

class Vinculacion:
    """
    Si el equipo está vinculado, según el config.ini.

    La consulta relee el archivo, que puede quedar ilegible (un valor que
    configparser no sabe interpretar, bytes inválidos). Eso no es una
    respuesta: no dice que el equipo se desvinculó. Vale la última que hubo.

    `abrir_config()` devuelve el Configberry; que no se pueda abrir tampoco es
    una respuesta.
    """

    def __init__(self, abrir_config):
        self._abrir_config = abrir_config
        self._ultima = None
        self._ultimo_error = None
        # La consultan el bucle del servicio y el hilo de seguimiento.
        self._candado = threading.Lock()

    def consultar(self):
        """True, False, o None si todavía no se pudo saber ni una vez."""
        with self._candado:
            try:
                self._ultima = bool(self._abrir_config().is_comercio_adoptado())
                self._ultimo_error = None
            except Exception as e:
                if repr(e) != self._ultimo_error:
                    self._ultimo_error = repr(e)
                    logger.error(
                        f"No se pudo consultar si el equipo está vinculado "
                        f"({type(e).__name__}: {e}); "
                        + ("se sigue como estaba." if self._ultima is not None
                           else "se vuelve a consultar."), exc_info=True)
            return self._ultima


def esperar_a_saber_si_esta_vinculado(vinculacion, al_no_saber):
    """
    Al arrancar no hay una respuesta anterior a la que volver: se insiste
    hasta que la haya. Terminar el proceso lo dejaría a merced de que Android
    quiera reiniciar el servicio, y con la app cerrada puede no querer.
    `al_no_saber()` se llama una vez, si la primera consulta no contesta.
    """
    reintentos = Reintentos()
    nunca = threading.Event()
    avisado = False
    while True:
        latir()
        vinculado = vinculacion.consultar()
        if vinculado is not None:
            return vinculado
        if not avisado:
            avisado = True
            al_no_saber()
        reintentos.esperar(nunca)


# --- notificación -----------------------------------------------------------------

def recibe_tickets(estado):
    """
    Si con este estado le llegan tickets al equipo. Llegan por MQTT, y no
    alcanza con que esté conectado: suscripto pero sin algo que le falte para
    recibir (lo dice su `ultimo_error`) no llega ninguno.
    """
    if not estado or not estado.get("mqtt_connected"):
        return False
    return not (estado.get("mqtt") or {}).get("ultimo_error")


def aviso_para(estado, problemas_de_salud, segundos_sin_recibir):
    """
    (título, texto) de la notificación para el estado que publicó el servicio
    (None: no hay ninguno reciente de este proceso).
    `segundos_sin_recibir`: hace cuánto que el equipo no está en condiciones
    de recibir tickets.
    """
    texto = FALTA_PERMISO if problemas_de_salud else ""
    if not estado:
        return SIN_CONEXION, texto

    problema = resumen_para_pantalla(estado.get("printer_problems") or [],
                                     estado.get("pending_jobs") or 0,
                                     estado.get("failed_jobs") or 0)
    if problema and estado.get("printer_problems"):
        return NO_IMPRIME, problema[0]
    if recibe_tickets(estado):
        # Tickets que no salieron, sin una impresora con problemas.
        return problema[:2] if problema else (LISTO, texto)

    sio = estado.get("sio") or {}
    mqtt = estado.get("mqtt") or {}
    ya_fallo = (sio.get("ultimo_error") or mqtt.get("ultimo_error")
                or estado.get("red") is False
                # Esperando el próximo intento: el anterior no anduvo, haya
                # dejado o no un texto de error.
                or estado.get("fase") == "reintentando" or mqtt.get("estado") == "esperando")
    if ya_fallo or segundos_sin_recibir >= PLAZO_PARA_CONECTAR_SEGUNDOS:
        return SIN_CONEXION, texto
    return CONECTANDO, texto


class Notificacion:
    """
    La notificación fija del servicio. Ya está publicada (la arma el Java al
    pasar el servicio a primer plano); acá solo se la reemplaza por otra con
    el mismo número cuando cambia lo que hay que decir.
    """

    def __init__(self, servicio, api):
        self._servicio = servicio
        self._api = api
        self._gestor = servicio.getSystemService("notification")
        self._Builder = autoclass("android.app.Notification$Builder")
        self._abrir = self._pedido_para_abrir_la_app()
        self._mostrado = None
        self._ultimo_error = None
        self._sin_primer_plano = False
        self._quitada = False
        # La publica el hilo de seguimiento y la quita el del servicio.
        self._candado = threading.Lock()
        self._asegurar_canal()

    def _asegurar_canal(self):
        # El APK que no trae FiscalberryService.java (el de GitHub) arranca con
        # la notificación de python-for-android y este canal no existe: sin
        # canal, Android descarta la notificación sin avisar.
        if self._api < 26 or self._gestor.getNotificationChannel(CANAL_DEL_SERVICIO) is not None:
            return
        canal = autoclass("android.app.NotificationChannel")(
            CANAL_DEL_SERVICIO, NOMBRE_DEL_CANAL, _IMPORTANCE_LOW)
        self._gestor.createNotificationChannel(canal)

    def _pedido_para_abrir_la_app(self):
        # El mismo pedido que hace el ícono de la app: si ya está abierta la
        # trae al frente en vez de arrancarla de nuevo.
        try:
            pantalla = self._servicio.getPackageManager().getLaunchIntentForPackage(
                self._servicio.getPackageName())
            if pantalla is None:
                return None
            return autoclass("android.app.PendingIntent").getActivity(
                self._servicio, 0, pantalla, _FLAG_IMMUTABLE | _FLAG_UPDATE_CURRENT)
        except Exception as e:
            logger.warning(f"La notificación no va a abrir la app al tocarla: {e}")
            return None

    def mostrar(self, titulo, texto):
        """
        Cambia el texto de la notificación, si es distinto del que tiene. Si
        Android sacó al servicio del primer plano también se llevó la
        notificación: al recuperarlo el Java publica la de arranque.
        """
        with self._candado:
            if self._quitada:
                return
            if (titulo, texto) == self._mostrado and en_primer_plano(self._servicio) is not False:
                return
            try:
                self._publicar(titulo, texto)
                self._ultimo_error = None
            except Exception as e:
                # Se reintenta en la vuelta siguiente; al log va una sola vez.
                if str(e) != self._ultimo_error:
                    self._ultimo_error = str(e)
                    logger.warning(f"No se pudo actualizar la notificación: {e}")

    def quitar(self):
        """
        El servicio termina: no se publica más y se saca de la bandeja lo que
        haya. Con el servicio en primer plano Android no hace caso (esa
        notificación se va sola con el servicio); si no lo estaba, lo que quedó
        es una notificación común y esto es lo único que la saca.
        """
        with self._candado:
            self._quitada = True
            try:
                self._gestor.cancel(ID_DEL_SERVICIO)
            except Exception as e:
                logger.warning(f"No se pudo quitar la notificación del servicio: {e}")

    def _publicar(self, titulo, texto):
        if en_primer_plano(self._servicio) is False:
            self._quedo_sin_primer_plano(recien_publicada=False)
            return
        notificacion = self._armar(titulo, texto)
        self._gestor.notify(ID_DEL_SERVICIO, notificacion)
        if en_primer_plano(self._servicio) is False:
            # Lo perdió entre la consulta y la publicación.
            self._quedo_sin_primer_plano(recien_publicada=True)
            return
        self._mostrado = (titulo, texto)
        self._sin_primer_plano = False

    def _quedo_sin_primer_plano(self, recien_publicada):
        """
        Sin primer plano no hay notificación fija que actualizar: publicar con
        su número crea una común, que queda en la bandeja diciendo "Listo para
        imprimir" cuando Android cierra el servicio. No se publica, y se saca
        la que haya quedado. Se vuelve a mirar en cada vuelta.
        """
        self._mostrado = None
        if recien_publicada or not self._sin_primer_plano:
            self._gestor.cancel(ID_DEL_SERVICIO)
        if not self._sin_primer_plano:
            self._sin_primer_plano = True
            logger.warning("Android no tiene al servicio en primer plano (pasa con la batería "
                           "de la app en \"Restringido\"): no se actualiza su notificación.")

    def _armar(self, titulo, texto):
        if self._api >= 26:
            notificacion = self._Builder(self._servicio, CANAL_DEL_SERVICIO)
        else:
            notificacion = self._Builder(self._servicio)
            notificacion.setPriority(_PRIORITY_LOW)
        notificacion.setSmallIcon(self._servicio.getApplicationInfo().icon)
        notificacion.setContentTitle(titulo)
        if texto:
            notificacion.setContentText(texto)
        notificacion.setOngoing(True)
        notificacion.setOnlyAlertOnce(True)
        if self._abrir is not None:
            notificacion.setContentIntent(self._abrir)
        return notificacion.build()


def crear_notificacion(api):
    """La notificación de este servicio, o None si no se puede (fuera de Android)."""
    try:
        servicio = _servicio()
        return Notificacion(servicio, api) if servicio is not None else None
    except Exception as e:
        logger.warning(f"No se va a actualizar la notificación del servicio: {e}")
        return None


class Seguimiento:
    """
    Un hilo que, cada pocos segundos, mira lo que el servicio publicó en su
    archivo de estado y lo refleja en la notificación, y si el servicio tiene
    que terminar: porque lo detuvieron desde la pantalla o, más espaciado,
    porque el equipo ya no está vinculado. Va aparte del bucle del servicio para
    que la notificación diga la verdad también cuando los servicios están
    detenidos entre un intento y el siguiente.
    """

    CADA_SEGUNDOS = 5.0
    # is_comercio_adoptado() relee el config.ini.
    VINCULACION_CADA_SEGUNDOS = 30.0

    def __init__(self, notificacion, vinculacion, salud_del_servicio, terminar,
                 leer_estado=read_status, reloj=time.monotonic):
        self._notificacion = notificacion
        self._vinculacion = vinculacion
        self._salud = salud_del_servicio
        self._terminar = terminar
        self._leer_estado = leer_estado
        self._reloj = reloj
        self._arrancando = True
        self._recibia = reloj()
        self._ultima_revision = reloj()
        self._errores = {}
        self._parar = threading.Event()
        self._hilo = None

    def iniciar(self):
        self._hilo = threading.Thread(target=self._correr, daemon=True,
                                      name="seguimiento-del-servicio")
        self._hilo.start()

    def detener(self):
        self._parar.set()
        if self._hilo is not None and self._hilo is not threading.current_thread():
            self._hilo.join(timeout=2)

    def _correr(self):
        while not self._parar.wait(self.CADA_SEGUNDOS):
            self.dar_una_vuelta()

    def dar_una_vuelta(self):
        for paso in (self._actualizar_notificacion, self._revisar_si_termina):
            try:
                paso()
                self._errores.pop(paso.__name__, None)
            except Exception as e:
                # Al log, pero una vez por error: esto corre cada 5 segundos.
                if self._errores.get(paso.__name__) != repr(e):
                    self._errores[paso.__name__] = repr(e)
                    logger.warning(
                        f"Error en el seguimiento del servicio ({paso.__name__}): {e!r}")

    def _actualizar_notificacion(self):
        if self._notificacion is None:
            return
        estado = self._leer_estado()
        if estado is not None and estado.get("pid") != os.getpid():
            # Lo dejó el proceso anterior del servicio: no habla de este.
            estado = None
        if estado is None and self._arrancando:
            # Queda el "Iniciando…" que puso el Java.
            return
        self._arrancando = False
        ahora = self._reloj()
        if recibe_tickets(estado):
            self._recibia = ahora
        self._notificacion.mostrar(*aviso_para(estado, salud.problemas(self._salud.ultima),
                                               ahora - self._recibia))

    def los_servicios_terminaron(self):
        """
        Lo avisa el bucle del servicio cada vez que los servicios terminan. Si
        el archivo de estado no se puede escribir, sin esto la notificación
        seguiría diciendo "Iniciando…" mientras el bucle reintenta para siempre.
        """
        self._arrancando = False

    def _revisar_si_termina(self):
        if parada_pedida():
            self._terminar()
            return
        ahora = self._reloj()
        if ahora - self._ultima_revision < self.VINCULACION_CADA_SEGUNDOS:
            return
        self._ultima_revision = ahora
        if self._vinculacion.consultar() is False:
            self._terminar()


# --- el bucle del servicio ------------------------------------------------------------

def _por_que_termina():
    return ("lo detuvieron desde la pantalla" if parada_pedida()
            else "el equipo no está vinculado")


def _terminar_los_servicios():
    controlador = service_controller
    if controlador is not None:
        # Corta start(); el bucle ve que no hay que seguir y sale.
        controlador.solicitar_reinicio(_por_que_termina())


def _publicar_espera(motivo, segundos, desde):
    try:
        ServiceController.publicar_espera(motivo, segundos, desde)
    except Exception as e:
        logger.debug(f"No se pudo publicar que los servicios están detenidos: {e}")


def _detener_publicando(controlador):
    """
    Detiene los servicios y, mientras tanto, publica que no hay conexión: lo
    último que publicó la corrida puede ser "conectado". Detener puede llevar
    más de lo que la pantalla espera antes de dar al servicio por caído.

    Acá no se late: lo que se detiene tiene plazo, y si no termina nunca es un
    cuelgue.
    """
    def detener():
        try:
            # No stop(): fuera de la GUI termina el proceso, y con él el
            # servicio. Y sin borrar el estado: este proceso sigue a cargo de
            # imprimir, y sin el archivo la pantalla lo da por caído.
            controlador.detener_para_reiniciar()
        except Exception as e:
            logger.error(f"Error al detener los servicios: {e}")

    desde = time.time()
    hilo = threading.Thread(target=detener, daemon=True, name="detener-los-servicios")
    hilo.start()
    while True:
        _publicar_espera("los servicios se están deteniendo", None, desde)
        hilo.join(ServiceController.STATUS_WRITE_INTERVAL_SECONDS)
        if not hilo.is_alive():
            return


def _detener_servicios():
    """
    Frena los servicios y espera a sus hilos. Devuelve True si se detuvieron
    porque alguien pidió reiniciarlos.
    """
    global service_controller
    controlador, service_controller = service_controller, None
    pedido = False
    if controlador is not None:
        _detener_publicando(controlador)
        try:
            pedido = controlador.consumir_reinicio_solicitado()
        except Exception as e:
            logger.error(f"No se pudo consultar si pidieron reiniciar: {e}")
    # Recién ahora que los hilos murieron, estado limpio para la próxima. El
    # orden importa: los hilos viejos leen el Event de stop del singleton, y si
    # se lo resetea antes de que mueran pasan a mirar uno nuevo (en limpio),
    # nunca ven el stop y siguen vivos: dos consumers MQTT con el mismo client
    # id peleándose contra el broker.
    ServiceController.reset_singleton()
    return pedido


def _en_palabras(segundos):
    segundos = int(segundos)
    if segundos < 60:
        return f"{segundos} s"
    minutos = segundos // 60
    if minutos < 60:
        return f"{minutos} min"
    return f"{minutos // 60} h {minutos % 60} min"


def _esperar_publicando(segundos, motivo, reloj, dormir):
    """
    La espera antes de volver a arrancar los servicios; si lo detienen desde la
    pantalla, no se la termina. Mientras dura no hay quien publique el estado, y
    la pantalla, que corre en otro proceso, da por caído a un servicio que deja
    de publicarlo: se publica desde acá, apenas empieza la espera y con la
    frecuencia de siempre.
    """
    desde = time.time()
    vence = reloj() + segundos
    while True:
        falta = vence - reloj()
        if falta <= 0 or parada_pedida():
            return
        latir()
        _publicar_espera(motivo, falta, desde)
        dormir(min(falta, ServiceController.STATUS_WRITE_INTERVAL_SECONDS))


def mantener_servicios(vinculacion, salud_del_servicio, al_terminar=lambda: None,
                       reloj=time.monotonic, dormir=time.sleep):
    """
    Corre los servicios mientras el equipo siga vinculado; vuelve recién
    cuando se desvinculó o lo detuvieron desde la pantalla. No hay error que
    lo haga salir, tampoco el de no poder consultar la vinculación: un servicio
    que termina deja la notificación a la vista y nada imprimiendo detrás.
    `al_terminar()` se llama cada vez que los servicios terminan, por lo que sea.

    - Si los servicios terminan porque pidieron reiniciarlos, arrancan de
      nuevo enseguida.
    - Si terminan por un error, queda en el log y se espera lo que diga
      `Reintentos` (la misma regla que usan las conexiones: de 1 a 30
      segundos), publicando el estado mientras tanto.
    """
    global service_controller
    reintentos = Reintentos()
    fallos = 0
    ultimo_error = None
    ultima_traza = None
    # Antes de armar el primer controlador: si no se llega a armar, la espera
    # para volver a intentarlo también la publica.
    ServiceController.agregar_al_estado("salud", salud_del_servicio.leer)
    ServiceController.avisar_en_cada_vuelta(latir)

    def hay_que_seguir():
        return vinculacion.consultar() is not False and not parada_pedida()

    while hay_que_seguir():
        latir()
        inicio = reloj()
        error = None
        try:
            service_controller = ServiceController()
            # Bloqueante: vuelve cuando alguien detiene los servicios.
            service_controller.start()
        except Exception as e:
            error = e
        finally:
            reinicio_pedido = _detener_servicios()
        al_terminar()

        if reinicio_pedido:
            if not hay_que_seguir():
                break
            logger.info("Servicios detenidos a pedido: arrancan de nuevo.")
            continue

        ahora = reloj()
        estable = ahora - inicio >= CORRIDA_ESTABLE_SEGUNDOS
        if estable:
            reintentos.reiniciar()
            fallos = 0
        fallos += 1
        descripcion = repr(error) if error is not None else "terminaron sin que nadie lo pidiera"
        # Toda caída después de andar un rato deja su línea: es lo único que
        # explica un "se corta cada tanto". Lo que se dosifica es lo que
        # llenaría el log en un día y taparía todo lo demás: la traza del
        # mismo error, y las caídas seguidas de un equipo mal configurado.
        con_traza = (descripcion != ultimo_error
                     or ahora - ultima_traza >= TRAZA_CADA_SEGUNDOS)
        if con_traza or estable:
            logger.error(f"{SERVICIOS_DETENIDOS} después de {_en_palabras(ahora - inicio)} "
                         f"({descripcion}); se vuelven a iniciar.",
                         exc_info=error if con_traza else None)
            if con_traza:
                ultimo_error = descripcion
                ultima_traza = ahora
        elif fallos % 10 == 0:
            logger.error(f"Los servicios siguen sin quedar andando tras {fallos} intentos "
                         f"({descripcion}).")
        _esperar_publicando(reintentos.proxima_espera(),
                            f"los servicios se detuvieron: {descripcion}"[:LARGO_DEL_MOTIVO],
                            reloj, dormir)


def run_service_logic():
    """Lo que corre el proceso del servicio, de principio a fin."""
    logger.info("=== Iniciando Fiscalberry Android Service ===")
    api = _nivel_de_api()
    logger.info(f"Android API {api}; iniciado por "
                + ("el sistema" if _lo_inicio_el_sistema() else "la app"))
    informar_salida_anterior(api)
    iniciar_autocontrol()

    seguimiento = None
    notificacion = None
    termino = False

    def avisar_que_no_hay_configuracion():
        # Si no, queda el "Iniciando…" del arranque mientras dure.
        nonlocal notificacion
        notificacion = crear_notificacion(api)
        if notificacion is not None:
            notificacion.mostrar(NO_IMPRIME, SIN_CONFIGURACION)

    try:
        vinculacion = Vinculacion(Configberry)
        if (esperar_a_saber_si_esta_vinculado(vinculacion, avisar_que_no_hay_configuracion)
                and not parada_pedida()):
            salud_del_servicio = SaludDelServicio()
            salud_del_servicio.leer()

            # Recién acá: sin vincular no hay ninguna conexión que mantener.
            retener_cpu()
            retener_wifi()

            notificacion = notificacion or crear_notificacion(api)
            seguimiento = Seguimiento(notificacion, vinculacion, salud_del_servicio,
                                      _terminar_los_servicios)
            seguimiento.iniciar()

            logger.info("Comercio adoptado. Iniciando servicios...")
            mantener_servicios(vinculacion, salud_del_servicio,
                               seguimiento.los_servicios_terminaron)

        # Nunca se vinculó, lo desvincularon o lo detuvieron: no hay nada que
        # imprimir. Quedarse sería una notificación fija y la CPU y el WiFi
        # retenidos en el equipo de alguien que no usa la app. Lo vuelve a
        # iniciar la pantalla.
        termino = True
        logger.info(f"El servicio no queda corriendo: {_por_que_termina()}.")
    except KeyboardInterrupt:
        logger.debug("Interrupción detectada")
    except Exception as e:
        logger.error(f"Error fatal en el servicio: {e}", exc_info=True)
    finally:
        if seguimiento is not None:
            seguimiento.detener()
        if notificacion is not None:
            notificacion.quitar()
        _detener_servicios()
        # Recién acá: mientras el bucle corre, el archivo de estado es lo que
        # le dice a la pantalla que este proceso sigue a cargo de imprimir.
        clear_status()
        soltar_cpu_y_wifi()
        logger.info("=== Finalizando Fiscalberry Android Service ===")

    if termino:
        detener_servicio()


if __name__ == "__main__":
    run_service_logic()
