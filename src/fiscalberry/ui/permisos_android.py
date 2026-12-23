# coding=utf-8
"""
Los permisos de Android se piden solos una única vez.

El diálogo del sistema aparece la primera vez que se abre la app. Cuando la
persona lo contestó, aunque haya dicho que no, queda anotado qué permisos se
pidieron y no vuelve a aparecer en cada arranque: solo se pregunta de nuevo si
falta uno que nunca se pidió (una versión nueva de Android o de la app). Si
nadie llegó a contestar (la app se cerró con el diálogo abierto) no se anota
nada, y se pregunta en el arranque siguiente.

Son tres pasos, porque no todos pueden correr en el mismo hilo:

  1. `sin_pedir()` averigua qué falta: varias consultas a Android y un
     archivo. Fuera del hilo de la pantalla.
  2. `pedir()` abre el diálogo. Solo desde el hilo de la pantalla: para
     recibir la respuesta, python-for-android arma un objeto de Java con
     clases propias de la app, y Android solo las encuentra desde ese hilo.
     Desde cualquier otro el pedido falla sin mostrar nada.
  3. `anotar()` guarda lo que se pidió, cuando contestaron. Escribe un
     archivo: fuera del hilo de la pantalla.

El permiso de batería no pasa por acá: se pide desde el aviso de la pantalla
principal, cuando la persona toca el botón (ver salud_en_pantalla).

Como el diálogo no vuelve, un permiso rechazado tiene que verse de otra forma:
`impresora_bluetooth_sin_permiso()` le dice a la pantalla cuándo avisar que
una impresora Bluetooth no va a imprimir por eso.
"""

import json
import os

from fiscalberry.common.fiscalberry_logger import getLogger

logger = getLogger("GUI.Permisos")

ARCHIVO = "permisos_pedidos.json"

# Sin este permiso, desde Android 12 no se puede conectar con una impresora
# Bluetooth. En versiones anteriores no existe y nunca figura como faltante.
CONECTAR_POR_BLUETOOTH = "android.permission.BLUETOOTH_CONNECT"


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


def sin_pedir(verificar=None, ruta=None):
    """Los permisos que faltan y nunca se pidieron, en el orden de Android."""
    if verificar is None:
        from fiscalberry.android import permissions

        verificar = permissions.check_all_permissions
    faltan = verificar().get("missing") or []
    if not faltan:
        return []
    ya_pedidos = _ya_pedidos(ruta or _ruta_de_la_marca())
    return [permiso for permiso in faltan if permiso not in ya_pedidos]


def pedir(al_contestar, pedir=None):
    """
    Abre el diálogo de permisos del sistema. `al_contestar()` se llama, en el
    hilo de la pantalla, cuando la persona terminó de contestarlo.
    """
    if pedir is None:
        from fiscalberry.android import permissions

        pedir = permissions.request_all_permissions

    abierto = []

    def respondio(_todos_otorgados):
        # También avisa cuando el pedido falló o no había nada que pedir: en
        # esos casos llega antes de que `pedir` vuelva, y nadie contestó nada.
        if abierto:
            al_contestar()

    if pedir(respondio):
        abierto.append(True)


def anotar(permisos, ruta=None):
    """Deja anotado que `permisos` ya se pidieron y los contestaron."""
    ruta = ruta or _ruta_de_la_marca()
    pedidos = _ya_pedidos(ruta) | set(permisos)
    try:
        tmp = ruta + ".tmp"
        with open(tmp, "w", encoding="utf-8") as archivo:
            json.dump(sorted(pedidos), archivo)
        os.replace(tmp, ruta)
    except Exception as e:
        logger.warning(f"No se pudo anotar qué permisos ya se pidieron: {e}")


def _secciones_del_config():
    from fiscalberry.common.Configberry import Configberry

    return Configberry().get_actual_config()


def impresora_bluetooth_sin_permiso(verificar=None, secciones=_secciones_del_config):
    """
    El nombre de una impresora Bluetooth configurada a la que no se puede
    imprimir porque falta el permiso; "" si no hay ninguna. Le pregunta a
    Android: no llamar desde el hilo de la pantalla.
    """
    bluetooth = [nombre for nombre, valores in secciones().items()
                 if str(valores.get("driver", "")).strip().lower() == "bluetooth"]
    if not bluetooth:
        return ""
    if verificar is None:
        from fiscalberry.android import permissions

        verificar = permissions.check_all_permissions
    if CONECTAR_POR_BLUETOOTH not in (verificar().get("missing") or []):
        return ""
    return bluetooth[0]
