# coding=utf-8
"""
Comando `probarImpresora` (#206): diagnostica una conexión e imprime el ticket
de prueba con el código que manda el servidor.

    {"action": "probarImpresora", "request_id": "...",
     "args": {"connection": {"driver": "Network", "host": "192.168.1.50", "port": 9100},
              "codigo": "K7QX", "comercio": "...", "nombre": "Caja"}}

Contesta por el canal de respuesta (#205), en `rta`:

    {"diagnostico": "ok|otra_subred|rechazado|sin_respuesta|invalida",
     "red_pc": "192.168.1.x", "marcas_ip_fabrica": [], "impreso": true,
     "problema": null, "avisos": [], "connection": {...}}

Son códigos, no textos. No toca config.ini. Corre en su propio hilo para no
frenar la llegada de los trabajos de impresión.
"""

import threading

from fiscalberry.common import network_discovery as nd
from fiscalberry.common import respuestas
from fiscalberry.common import ticket_prueba
from fiscalberry.common.fiscalberry_logger import getLogger
from fiscalberry.common.printer_setup import PrinterCandidate, SetupValidationError

logger = getLogger("ProbarImpresora")

ACCION = "probarImpresora"
NOMBRE_DEL_HILO = "fiscalberry-probar-impresora"

DIAGNOSTICOS = {
    nd.KIND_SAME_SUBNET: "ok",
    nd.KIND_ROUTED: "ok",
    nd.KIND_OTHER_KNOWN: "otra_subred",
    nd.KIND_OTHER_UNKNOWN: "otra_subred",
    nd.KIND_PORT_CLOSED: "rechazado",
    nd.KIND_HOST_OFF: "sin_respuesta",
    nd.KIND_INVALID: "invalida",
}
AVISOS = {ticket_prueba.AVISO_PAPEL_POR_ACABARSE: "papel_por_acabarse"}


def candidato_desde(connection):
    """
    La conexión pedida, validada. Solo los transportes de una impresora: un
    driver como File escribiría en cualquier ruta del equipo.
    """
    if not isinstance(connection, dict):
        raise SetupValidationError("Falta la conexión")
    c = connection
    driver = str(c.get("driver", "")).lower()
    if driver == "network":
        return PrinterCandidate.network(c.get("host", ""), c.get("port", nd.PUERTO_RAW))
    if driver == "win32raw":
        return PrinterCandidate.windows_queue(c.get("printer_name", ""))
    if driver == "serial":
        return PrinterCandidate.serial(c.get("devfile", ""), baudrate=c.get("baudrate", 9600))
    if driver == "usbprint":
        return PrinterCandidate.usbprint(c.get("idVendor"), c.get("idProduct"),
                                         c.get("serial_number", ""), c.get("device_path", ""))
    if driver == "usb":
        return PrinterCandidate.usb(c.get("idVendor"), c.get("idProduct"))
    raise SetupValidationError(f"Conexión no soportada: {driver or '(sin driver)'}")


def _red_de(diagnostico):
    """La red de la PC, como "192.168.1.x"."""
    if diagnostico.adapter is not None and diagnostico.adapter.network is not None:
        red = str(diagnostico.adapter.network)
    elif diagnostico.local_networks:
        red = diagnostico.local_networks[0]
    else:
        return ""
    base, _, prefijo = red.partition("/")
    return base.rsplit(".", 1)[0] + ".x" if prefijo == "24" else red


def _diagnosticar(candidato):
    try:
        adaptadores = nd.list_adapters()
    except Exception as e:
        logger.warning(f"No se pudieron leer los adaptadores de red: {e}")
        adaptadores = []
    config = candidato.driver_config
    return nd.diagnose_address(config["host"], config["port"], adapters=adaptadores)


def probar(args):
    """Diagnostica e imprime. Devuelve la `rta` de la respuesta."""
    rta = {"diagnostico": "invalida", "red_pc": "", "marcas_ip_fabrica": [], "impreso": False,
           "problema": None, "avisos": [], "connection": args.get("connection")}
    try:
        candidato = candidato_desde(args.get("connection"))
    except SetupValidationError as e:
        logger.warning(f"probarImpresora: {e}")
        return rta
    rta["connection"] = candidato.driver_config

    rta["diagnostico"] = "ok"
    if candidato.driver_config["driver"] == "Network":
        diagnostico = _diagnosticar(candidato)
        rta["diagnostico"] = DIAGNOSTICOS.get(diagnostico.kind, "invalida")
        rta["red_pc"] = _red_de(diagnostico)
        rta["marcas_ip_fabrica"] = list(diagnostico.brands)
        if rta["diagnostico"] != "ok":
            return rta

    resultado = ticket_prueba.probar(
        candidato, str(args.get("nombre") or ""), comercio=str(args.get("comercio") or ""),
        codigo=args["codigo"], confirmar_en="la pantalla donde pediste la prueba")
    if resultado.candidato is not None:  # puerto COM: a la velocidad que contestó
        rta["connection"] = resultado.candidato.driver_config
    rta["impreso"] = resultado.exito_tecnico
    rta["problema"] = resultado.problema
    rta["avisos"] = [AVISOS.get(a, a) for a in resultado.avisos]
    if resultado.problema:
        logger.warning(f"probarImpresora: {resultado.problema} {resultado.detalle}")
    return rta


def _correr(comando):
    try:
        respuesta = {"rta": probar(comando["args"])}
    except Exception as e:
        logger.error(f"probarImpresora falló: {e}", exc_info=True)
        respuesta = {"err": f"No se pudo probar la impresora: {e}"}
    respuestas.responder(comando, respuesta)


def lanzar(comando):
    """Arranca la prueba. Lanza ValueError si el pedido no sirve."""
    args = comando.get("args")
    if not isinstance(args, dict):
        raise ValueError("probarImpresora requiere 'args'")
    codigo = args.get("codigo")
    if not isinstance(codigo, str) or not codigo.strip():
        raise ValueError("probarImpresora requiere 'codigo'")
    hilo = threading.Thread(target=_correr, args=(comando,), daemon=True, name=NOMBRE_DEL_HILO)
    hilo.start()
    return hilo
