# coding=utf-8
"""
Monitor de red: le dice al servicio cuándo conviene reconectar YA.

El servicio lo consulta una vez por segundo desde su bucle principal. No usa
callbacks de Android a propósito: pyjnius no puede extender la clase abstracta
`ConnectivityManager.NetworkCallback`, y una consulta por segundo desde Python
funciona en las dos variantes del APK, desde Android 6.0, sin código Java de por
medio. En Android 5.1 `getActiveNetwork` no existe: no hay novedades y
`hay_red()` da None.

Avisa de dos cosas:

- VOLVIO_LA_RED: no había red (o no tenía internet) y ahora sí. Sirve para
  cortar la espera entre reintentos en vez de cumplirla entera.
- CAMBIO_DE_RED: el equipo pasó de una red a otra (wifi a datos, otro wifi).
  Los sockets de la red anterior quedan muertos aunque parezcan abiertos, así
  que hay que reciclar las conexiones.

Perder la red no es novedad: las conexiones se enteran solas y no hay nada que
hacer hasta que vuelva.
"""

from collections import namedtuple

from fiscalberry.common.android_context import get_android_context
from fiscalberry.common.fiscalberry_logger import getLogger

logger = getLogger("MonitorDeRed")

VOLVIO_LA_RED = "volvió la red"
CAMBIO_DE_RED = "cambió la red"

# NetworkCapabilities.NET_CAPABILITY_VALIDATED: Android comprobó que la red
# llega a internet.
_NET_CAPABILITY_VALIDATED = 16

# red: identificador de la red por defecto, o None si no hay ninguna.
# validada: Android comprobó que esa red tiene salida a internet.
EstadoDeRed = namedtuple("EstadoDeRed", ["red", "validada"])


class MonitorDeRed:
    """
    Compara cada lectura de la red con la anterior. `leer` devuelve un
    EstadoDeRed; sin lector (escritorio) nunca hay novedad.
    """

    def __init__(self, leer=None):
        self._leer = leer
        self._anterior = None

    def novedad(self):
        """VOLVIO_LA_RED, CAMBIO_DE_RED o None si no hay nada que hacer."""
        if self._leer is None:
            return None
        try:
            actual = self._leer()
        except Exception as e:
            logger.debug(f"No se pudo leer el estado de la red: {e}")
            return None

        anterior, self._anterior = self._anterior, actual
        if anterior is None or actual.red is None:
            return None
        if anterior.red is None:
            return VOLVIO_LA_RED
        if anterior.red != actual.red:
            return CAMBIO_DE_RED
        if actual.validada and not anterior.validada:
            return VOLVIO_LA_RED
        return None

    def hay_red(self):
        """True/False según la última lectura; None si no se sabe."""
        if self._anterior is None:
            return None
        return self._anterior.red is not None


def leer_red_de_android():
    """Estado de la red por defecto según ConnectivityManager (API 23+)."""
    contexto = get_android_context()
    if contexto is None:
        raise RuntimeError("sin contexto de Android")
    cm = contexto.getSystemService("connectivity")
    red = cm.getActiveNetwork()
    if red is None:
        return EstadoDeRed(red=None, validada=False)
    capacidades = cm.getNetworkCapabilities(red)
    validada = bool(capacidades is not None
                    and capacidades.hasCapability(_NET_CAPABILITY_VALIDATED))
    return EstadoDeRed(red=str(red.getNetworkHandle()), validada=validada)


def _es_android():
    try:
        from jnius import autoclass  # noqa: F401
        return True
    except ImportError:
        return False


def crear_monitor():
    """El monitor que corresponde a la plataforma."""
    return MonitorDeRed(leer=leer_red_de_android if _es_android() else None)
