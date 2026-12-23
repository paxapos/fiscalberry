# coding=utf-8
"""
Los permisos de Android se piden solos una única vez.

El diálogo del sistema aparece la primera vez que se abre la app. Si la persona
dice que no, no vuelve a aparecer en cada arranque: queda anotado qué permisos
ya se pidieron y solo se vuelve a preguntar si falta uno que nunca se pidió
(una versión nueva de Android o de la app).

El permiso de batería no pasa por acá: se pide desde el aviso de la pantalla
principal, cuando la persona toca el botón (ver salud_en_pantalla).
"""

import json
import os

from fiscalberry.common.fiscalberry_logger import getLogger

logger = getLogger("GUI.Permisos")

ARCHIVO = "permisos_pedidos.json"


def _ruta_de_la_marca():
    from fiscalberry.common.Configberry import Configberry

    return os.path.join(os.path.dirname(Configberry().getConfigFIle()), ARCHIVO)


def _ya_pedidos(ruta):
    try:
        with open(ruta, encoding="utf-8") as archivo:
            pedidos = json.load(archivo)
        return set(pedidos) if isinstance(pedidos, list) else set()
    except FileNotFoundError:
        return set()
    except Exception as e:
        logger.debug(f"No se pudo leer {ARCHIVO}: {e}")
        return set()


def _anotar(ruta, pedidos):
    try:
        tmp = ruta + ".tmp"
        with open(tmp, "w", encoding="utf-8") as archivo:
            json.dump(sorted(pedidos), archivo)
        os.replace(tmp, ruta)
    except Exception as e:
        logger.warning(f"No se pudo anotar qué permisos ya se pidieron: {e}")


def pedir_una_vez(verificar=None, pedir=None, ruta=None):
    """
    Abre el diálogo de permisos si falta alguno que nunca se pidió. Devuelve
    True si lo abrió. Habla con Android: no llamar desde el hilo de la pantalla.
    """
    if verificar is None or pedir is None:
        from fiscalberry.android import permissions

        verificar = verificar or permissions.check_all_permissions
        pedir = pedir or permissions.request_all_permissions
    ruta = ruta or _ruta_de_la_marca()

    faltan = set(verificar().get("missing") or [])
    ya_pedidos = _ya_pedidos(ruta)
    if not faltan - ya_pedidos:
        return False
    if not pedir():
        return False
    _anotar(ruta, ya_pedidos | faltan)
    return True
