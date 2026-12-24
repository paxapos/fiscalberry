# coding=utf-8
"""
Comando `buscarImpresoras` (#207): la búsqueda del discover, a pedido.

    {"action": "buscarImpresoras", "request_id": "...",
     "args": {"fuentes": ["red", "usb", "colas"]}}

Contesta por el canal de respuesta (#205) con el formato de `found_printers`
(#203) más `parcial`, y actualiza lo que se manda en el discover. Sin
`fuentes` se buscan todas. Hay una sola búsqueda a la vez y corre en sus
propios hilos, sin frenar la impresión.
"""

import threading
import time

from fiscalberry.common import found_printers
from fiscalberry.common import respuestas
from fiscalberry.common.fiscalberry_logger import getLogger

logger = getLogger("BuscarImpresoras")

ACCION = "buscarImpresoras"
NOMBRE_DEL_HILO = "fiscalberry-buscar-impresoras"

# El pedido tiene que contestarse en menos de 20 s: a los TOPE se cancela el
# barrido y se le da MARGEN para entregar lo que encontró.
TOPE = 18.0
MARGEN = 1.0

# Lo que completa cada fuente en `found_printers`.
CLAVES = {
    "red": ("network",),
    "usb": ("usbprint", "serial", "incompatible"),
    "colas": ("windows_queues",),
}

_lock = threading.Lock()
_en_curso = None  # el request_id de la búsqueda que está corriendo


class _Fuente(threading.Thread):
    """Una fuente en su hilo. `fallo` queda en True si no se pudo buscar."""

    def __init__(self, nombre, cancelar):
        super().__init__(daemon=True, name=f"{NOMBRE_DEL_HILO}-{nombre}")
        self.nombre = nombre
        self.cancelar = cancelar
        self.encontradas = None
        self.fallo = False

    def run(self):
        try:
            self.encontradas = getattr(self, "_" + self.nombre)()
        except Exception as e:
            logger.error(f"Falló la búsqueda ({self.nombre}): {e}", exc_info=True)
            self.fallo = True

    def _anotando(self, buscar):
        # found_printers atrapa el error y deja una nota: acá se lo registra.
        def envuelta():
            try:
                return buscar()
            except Exception:
                self.fallo = True
                raise
        return envuelta

    def _usb(self):
        from fiscalberry.common.usb_discovery import search_usb
        from fiscalberry.common.windows_queues import ResultadoListado
        return found_printers.buscar_usb_y_colas(usb=self._anotando(search_usb),
                                                 queues=ResultadoListado)

    def _colas(self):
        from fiscalberry.common.printer_search import _colas_de_windows
        from fiscalberry.common.usb_discovery import UsbSearchResult
        return found_printers.buscar_usb_y_colas(usb=UsbSearchResult,
                                                 queues=self._anotando(_colas_de_windows))

    def _red(self):
        from fiscalberry.common.network_discovery import search_network

        def barrer():
            resultado = search_network(cancel=self.cancelar)
            self.fallo = bool(resultado.error)
            return resultado

        return found_printers.agregar_red(found_printers.vacio(),
                                          network=self._anotando(barrer))


def _disponibles():
    rapidas, red = found_printers.fuentes_disponibles()
    return (["usb", "colas"] if rapidas else []) + (["red"] if red else [])


def buscar(fuentes):
    """
    Busca en esas fuentes, con tope de tiempo.

    Returns:
        (rta, completas, error): `completas` son las claves de `rta` que se
        buscaron hasta el final; `error` solo si no se pudo buscar en nada.
    """
    cancelar = threading.Event()
    hilos = [_Fuente(f, cancelar) for f in fuentes if f in _disponibles()]
    for hilo in hilos:
        hilo.start()

    limite = time.monotonic() + TOPE
    for hilo in hilos:
        hilo.join(max(0.0, limite - time.monotonic()))
    parcial = any(h.is_alive() for h in hilos)
    if parcial:
        cancelar.set()
        limite = time.monotonic() + MARGEN
        for hilo in hilos:
            hilo.join(max(0.0, limite - time.monotonic()))

    rta = dict(found_printers.vacio(), parcial=parcial)
    completas = []
    for hilo in hilos:
        encontradas = hilo.encontradas
        if encontradas is None:
            continue
        for clave in CLAVES[hilo.nombre]:
            rta[clave] = encontradas[clave]
        rta["notes"] += encontradas["notes"]
        # Un barrido cancelado por tiempo está incompleto: no pisa lo que ya
        # se sabía. usb y colas, si terminaron, están completas.
        if not hilo.fallo and not (hilo.nombre == "red" and cancelar.is_set()):
            completas += CLAVES[hilo.nombre]

    if not hilos:
        rta["notes"].append("En este equipo no se pueden buscar esas impresoras.")
    error = None
    if hilos and all(h.fallo for h in hilos):
        error = "No se pudo buscar impresoras"
    return rta, completas, error


def _liberar():
    global _en_curso
    with _lock:
        _en_curso = None


def _correr(comando, fuentes):
    completas = []
    try:
        rta, completas, error = buscar(fuentes)
        respuesta = {"rta": rta}
        if error:
            respuesta["err"] = error
    except Exception as e:
        logger.error(f"buscarImpresoras falló: {e}", exc_info=True)
        respuesta = {"err": f"No se pudo buscar impresoras: {e}"}
    finally:
        _liberar()
    respuestas.responder(comando, respuesta)

    if completas:
        try:
            from fiscalberry.common import discover
            claves = completas + ["searched_at", "notes"]
            discover.actualizar_encontradas({k: rta[k] for k in claves})
        except Exception as e:
            logger.error(f"No se pudo actualizar el discover: {e}")


def lanzar(comando):
    """
    Arranca la búsqueda. Devuelve la respuesta inmediata si no arranca otra
    (`en_curso`), o None si contesta al terminar. Lanza ValueError si el pedido
    no sirve.
    """
    global _en_curso
    args = comando.get("args") or {}
    if not isinstance(args, dict):
        raise ValueError("'args' no es válido")
    pedidas = args.get("fuentes") or list(CLAVES)
    if not isinstance(pedidas, list):
        raise ValueError("'fuentes' tiene que ser una lista")
    fuentes = [f for f in CLAVES if f in pedidas]
    if not fuentes:
        raise ValueError(f"Fuentes desconocidas: {pedidas}")

    request_id = respuestas.request_id_de(comando) or ""
    with _lock:
        if _en_curso is not None:
            if request_id == _en_curso:
                return None  # el broker reentregó el mismo pedido: no se contesta
            return {"err": "en_curso", "rta": {"request_id_en_curso": _en_curso}}
        _en_curso = request_id
    try:
        threading.Thread(target=_correr, args=(comando, fuentes), daemon=True,
                         name=NOMBRE_DEL_HILO).start()
    except Exception:
        _liberar()
        raise
    return None
