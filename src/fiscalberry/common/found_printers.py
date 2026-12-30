"""
`found_printers` del discover (#203): las impresoras que ve esta PC, en una
forma que el servidor puede convertir en impresora sin adivinar.

Cada entrada usable trae `connection`: las mismas claves que irían a config.ini.

Windows informa red, USB directo, COM por USB y colas; Linux solo la red (sus
colas ya van en `installed_printers`); en Android no se busca.
"""

import sys
from datetime import datetime, timezone

from fiscalberry.common.fiscalberry_logger import getLogger
from fiscalberry.common.printer_detector import ANDROID

logger = getLogger("FoundPrinters")


def fuentes_disponibles(platform=None, android=None):
    """(rapidas, red): qué se puede buscar en esta plataforma."""
    platform = sys.platform if platform is None else platform
    android = ANDROID if android is None else android
    if android:
        return False, False
    if platform == "win32":
        return True, True
    return False, platform.startswith("linux")


def _hex(valor):
    return None if valor is None else f"{valor:04X}"


def _conexion(entrada):
    return dict(entrada.candidate().driver_config)


def _red(p):
    from fiscalberry.common.printer_search import _titulo_de_red
    return {"host": p.host, "port": p.port, "title": _titulo_de_red(p), "brand": p.brand,
            "same_subnet": p.same_subnet, "snmp_model": p.model if p.snmp else "",
            "mac_oui": p.mac[:8], "connection": _conexion(p)}


def _usbprint(d):
    return {"vendor_id": _hex(d.vendor_id), "product_id": _hex(d.product_id), "serial": d.serial,
            "title": d.title, "windows_port": d.port_name, "connection": _conexion(d)}


def _serial(p):
    return {"port": p.device, "vendor_id": _hex(p.vendor_id), "product_id": _hex(p.product_id),
            "chip": p.chip, "connection": _conexion(p)}


def _cola(c):
    return {"name": c.nombre, "port": c.puerto, "driver": c.driver, "virtual": c.virtual,
            "offline": c.fuera_de_linea, "connection": dict(c.candidato().driver_config)}


def _incompatible(i):
    return {"vendor_id": _hex(i.vendor_id), "product_id": _hex(i.product_id), "reason": i.reason}


def vacio():
    return {
        "searched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "network": [], "usbprint": [], "serial": [], "windows_queues": [],
        "incompatible": [], "notes": [],
    }


def _agregar(destino, clave, entradas, convertir):
    """Una entrada rota no deja afuera a las demás."""
    for entrada in entradas:
        try:
            destino[clave].append(convertir(entrada))
        except Exception as e:
            logger.warning(f"No se pudo informar una impresora ({clave}): {e}")


def buscar_usb_y_colas(usb=None, queues=None):
    """La parte rápida: USB directo, COM y colas de Windows. No lanza."""
    encontradas = vacio()
    try:
        if usb is None:
            from fiscalberry.common.usb_discovery import search_usb as usb
        r = usb()
        _agregar(encontradas, "usbprint", r.usbprint, _usbprint)
        # Solo los COM por USB: los de la placa, módems y Bluetooth no son impresoras.
        _agregar(encontradas, "serial", [p for p in r.serial if not p.hidden], _serial)
        _agregar(encontradas, "incompatible", r.incompatible, _incompatible)
        encontradas["notes"] += r.errors
    except Exception as e:
        logger.error(f"Falló la búsqueda de impresoras USB: {e}")
        encontradas["notes"].append("No se pudieron revisar las impresoras USB.")
    try:
        if queues is None:
            from fiscalberry.common.printer_search import _colas_de_windows as queues
        r = queues()
        _agregar(encontradas, "windows_queues", r.colas, _cola)
        from fiscalberry.common.windows_queues import ERROR_NO_WINDOWS
        if r.error != ERROR_NO_WINDOWS and r.explicacion:
            encontradas["notes"].append(r.explicacion)
    except Exception as e:
        logger.error(f"Falló la lectura de las impresoras de Windows: {e}")
        encontradas["notes"].append("No se pudieron leer las impresoras instaladas en Windows.")
    return encontradas


def agregar_red(encontradas, network=None):
    """Suma el barrido de red (2-3 s por /24). No lanza."""
    encontradas = {k: list(v) if isinstance(v, list) else v for k, v in encontradas.items()}
    try:
        if network is None:
            from fiscalberry.common.network_discovery import search_network as network
        r = network()
        _agregar(encontradas, "network", r.printers, _red)
        encontradas["notes"] += r.notes + ([r.error] if r.error else [])
    except Exception as e:
        logger.error(f"Falló la búsqueda de impresoras de red: {e}")
        encontradas["notes"].append("No se pudo revisar la red.")
    encontradas["searched_at"] = vacio()["searched_at"]
    return encontradas


def buscar(informar, platform=None, android=None):
    """
    Busca y llama a `informar(found_printers)`: primero con lo rápido y otra
    vez cuando termina el barrido de red.
    """
    rapidas, red = fuentes_disponibles(platform, android)
    encontradas = vacio()
    if rapidas:
        encontradas = buscar_usb_y_colas()
        informar(encontradas)
    if red:
        informar(agregar_red(encontradas))
