# coding=utf-8
"""
Salud de Fiscalberry en Android: lo que el sistema puede estar haciendo para
cortarle el servicio de impresión.

Que el servicio siga vivo con la app cerrada depende de ajustes del equipo que
no se ven desde la app y que el usuario puede cambiar (o negar) sin saber qué
está tocando. Acá se leen, para que el servicio los deje en su estado y en el
log, y para que la pantalla los muestre y lleve al ajuste que los arregla.

Lo usan los dos procesos (la pantalla y el servicio). Nada de acá lanza: fuera
de Android, o si una consulta falla, el dato queda en None ("no se sabe"), y lo
que no se sabe nunca cuenta como problema.
"""

import json
import os
from datetime import datetime

from fiscalberry.common.android_context import get_android_context
from fiscalberry.common.fiscalberry_logger import getLogger

logger = getLogger("SaludAndroid")

# Los problemas, del más grave al menos grave.
SEGUNDO_PLANO = "segundo_plano"
BATERIA = "bateria"
ARRANQUE_RECHAZADO = "arranque_rechazado"
NOTIFICACIONES = "notificaciones"

# Qué significa cada uno para quien lee el log.
EXPLICACIONES = {
    SEGUNDO_PLANO: ("la batería de la app está en \"Restringido\": Android no deja que el "
                    "servicio pase a primer plano, ni siquiera con la app abierta, y lo cierra"),
    BATERIA: ("falta el permiso \"sin restricciones de batería\": si el servicio se cae con "
              "la app cerrada, desde Android 12 el sistema no deja volver a iniciarlo"),
    ARRANQUE_RECHAZADO: "Android no dejó iniciar el servicio de impresión con la app cerrada",
    NOTIFICACIONES: ("las notificaciones de la app están apagadas: no se ve la del servicio "
                     "ni el aviso de que dejó de imprimir"),
}

# Lo escribe el Java (EstadoEnDisco.anotarRechazo) cuando Android no deja
# iniciar el servicio, al lado del config.ini: {"ts", "origen", "motivo"}.
ARCHIVO_DE_RECHAZO = "arranque_rechazado.json"

# android.provider.Settings
_PEDIR_PERMISO_DE_BATERIA = "android.settings.REQUEST_IGNORE_BATTERY_OPTIMIZATIONS"
_LISTA_DE_BATERIA = "android.settings.IGNORE_BATTERY_OPTIMIZATION_SETTINGS"
_DATOS_DE_LA_APP = "android.settings.APPLICATION_DETAILS_SETTINGS"
_NOTIFICACIONES_DE_LA_APP = "android.settings.APP_NOTIFICATION_SETTINGS"
_EXTRA_PAQUETE = "android.provider.extra.APP_PACKAGE"

_SI_NO = {True: "sí", False: "no"}


def nivel_de_api():
    """La versión de Android del equipo (Build.VERSION.SDK_INT). Solo en Android."""
    from jnius import autoclass

    return autoclass("android.os.Build$VERSION").SDK_INT


def _carpeta_de_config():
    from fiscalberry.common.Configberry import Configberry

    return os.path.dirname(Configberry().getConfigFIle())


def _consultar(pregunta):
    try:
        return bool(pregunta())
    except Exception as e:
        logger.debug(f"No se pudo consultar la salud en Android: {e}")
        return None


def _leer_rechazo():
    try:
        with open(os.path.join(_carpeta_de_config(), ARCHIVO_DE_RECHAZO),
                  encoding="utf-8") as archivo:
            rechazo = json.load(archivo)
    except FileNotFoundError:
        return None
    except Exception as e:
        logger.debug(f"No se pudo leer {ARCHIVO_DE_RECHAZO}: {e}")
        return None
    return rechazo if isinstance(rechazo, dict) else None


def _contexto():
    try:
        return get_android_context()
    except Exception as e:
        logger.debug(f"Sin contexto de Android: {e}")
        return None


def leer_salud():
    """
    Cómo está el equipo para que el servicio siga vivo:

    - `sin_restriccion_de_bateria`: la app tiene el permiso "sin restricciones
      de batería" (PowerManager.isIgnoringBatteryOptimizations).
    - `segundo_plano_restringido`: el usuario puso la batería de la app en
      "Restringido" (ActivityManager.isBackgroundRestricted, Android 9+; antes
      no existe y es False).
    - `notificaciones`: la app puede mostrar notificaciones.
    - `arranque_rechazado`: lo que anotó el Java la última vez que Android no
      dejó iniciar el servicio, o None.

    Los tres primeros son True, False o None si no se pudo saber.
    """
    salud = {
        "sin_restriccion_de_bateria": None,
        "segundo_plano_restringido": None,
        "notificaciones": None,
        "arranque_rechazado": _leer_rechazo(),
    }
    contexto = _contexto()
    if contexto is None:
        return salud

    salud["sin_restriccion_de_bateria"] = _consultar(
        lambda: contexto.getSystemService("power")
        .isIgnoringBatteryOptimizations(contexto.getPackageName()))
    salud["segundo_plano_restringido"] = _consultar(
        lambda: nivel_de_api() >= 28
        and contexto.getSystemService("activity").isBackgroundRestricted())
    salud["notificaciones"] = _consultar(
        lambda: contexto.getSystemService("notification").areNotificationsEnabled())
    return salud


def problemas(salud):
    """
    Los problemas de una lectura de `leer_salud()`, del más grave al menos
    grave. Lista vacía: todo bien, o no se sabe.
    """
    if not isinstance(salud, dict):
        return []
    encontrados = []
    if salud.get("segundo_plano_restringido") is True:
        encontrados.append(SEGUNDO_PLANO)
    if salud.get("sin_restriccion_de_bateria") is False:
        encontrados.append(BATERIA)
    if salud.get("arranque_rechazado"):
        encontrados.append(ARRANQUE_RECHAZADO)
    if salud.get("notificaciones") is False:
        encontrados.append(NOTIFICACIONES)
    return encontrados


def describir(salud):
    """La lectura en una línea, para el log."""
    salud = salud if isinstance(salud, dict) else {}
    partes = [
        "sin restricción de batería: "
        + _SI_NO.get(salud.get("sin_restriccion_de_bateria"), "sin datos"),
        "segundo plano restringido: "
        + _SI_NO.get(salud.get("segundo_plano_restringido"), "sin datos"),
        "notificaciones: " + _SI_NO.get(salud.get("notificaciones"), "sin datos"),
    ]
    rechazo = salud.get("arranque_rechazado")
    if rechazo:
        partes.append(describir_rechazo(rechazo))
    return " | ".join(partes)


def describir_rechazo(rechazo):
    """El `arranque_rechazado` de una lectura, en una línea."""
    try:
        cuando = datetime.fromtimestamp(rechazo["ts"]).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        cuando = "fecha desconocida"
    return (f"Android rechazó un arranque del servicio ({cuando}, "
            f"origen: {rechazo.get('origen', '?')}): {rechazo.get('motivo', 'sin motivo')}")


def borrar_arranque_rechazado():
    """
    El Java anota el rechazo y nunca lo borra. Lo borra el servicio cuando
    logra arrancar en primer plano: de ahí en más ya no es un problema, es
    historia (y queda en el log).
    """
    try:
        os.unlink(os.path.join(_carpeta_de_config(), ARCHIVO_DE_RECHAZO))
    except FileNotFoundError:
        pass
    except Exception as e:
        logger.debug(f"No se pudo borrar {ARCHIVO_DE_RECHAZO}: {e}")


def abrir_ajuste(problema):
    """
    Abre la pantalla del sistema donde se arregla `problema`. Devuelve True si
    se abrió alguna. Es para la pantalla: desde el servicio Android no deja
    abrir nada.
    """
    try:
        contexto = _contexto()
        if contexto is None:
            return False
        for pedido in _pedidos_para(problema, contexto):
            try:
                contexto.startActivity(pedido)
                return True
            except Exception as e:
                # Hay equipos sin alguna de estas pantallas: se prueba la siguiente.
                logger.debug(f"No se pudo abrir un ajuste para '{problema}': {e}")
    except Exception as e:
        logger.warning(f"No se pudo abrir el ajuste para '{problema}': {e}")
    return False


def _pedidos_para(problema, contexto):
    """Las pantallas que sirven para `problema`, de la más directa a la más general."""
    from jnius import autoclass

    Intent = autoclass("android.content.Intent")
    Uri = autoclass("android.net.Uri")
    paquete = contexto.getPackageName()

    def de_la_app(accion):
        pedido = Intent(accion)
        pedido.setData(Uri.parse("package:" + paquete))
        return pedido

    if problema == ARRANQUE_RECHAZADO:
        # Casi siempre es por el permiso de batería. Si ya está dado, pedirlo
        # de nuevo no muestra nada: lo que queda por revisar está en los datos
        # de la app.
        problema = SEGUNDO_PLANO if leer_salud()["sin_restriccion_de_bateria"] else BATERIA

    if problema == BATERIA:
        return [de_la_app(_PEDIR_PERMISO_DE_BATERIA), Intent(_LISTA_DE_BATERIA),
                de_la_app(_DATOS_DE_LA_APP)]
    if problema == SEGUNDO_PLANO:
        return [de_la_app(_DATOS_DE_LA_APP)]
    if problema == NOTIFICACIONES:
        pedidos = []
        if nivel_de_api() >= 26:
            notificaciones = Intent(_NOTIFICACIONES_DE_LA_APP)
            notificaciones.putExtra(_EXTRA_PAQUETE, paquete)
            pedidos.append(notificaciones)
        return pedidos + [de_la_app(_DATOS_DE_LA_APP)]
    return []
