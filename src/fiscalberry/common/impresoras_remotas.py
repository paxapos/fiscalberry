# coding=utf-8
"""
Buscar y probar impresoras desde Paxapós (comandos buscarImpresoras y
probarImpresora). Diseño y contrato de la respuesta:
docs/superpowers/specs/2026-12-24-impresoras-desde-paxapos-design.md

Usa lo mismo que el asistente de la pantalla (PrinterSearch, diagnose_address y
ticket_prueba) y contesta por HTTP. No escribe config.ini, no pasa por la cola
de impresión y no manda errores al servidor: que una prueba falle es normal.

Cada pedido corre en su propio hilo, así durante una búsqueda se sigue
imprimiendo, y sale una sola vez y a tiempo: MQTT puede entregar dos veces el
mismo mensaje, o entregarlo recién cuando prenden la PC.
"""

import json
import sys
import threading
import time
import uuid
from collections import OrderedDict

from fiscalberry.common import printer_setup as ps
from fiscalberry.common import ticket_prueba as tp
from fiscalberry.common.Configberry import Configberry
from fiscalberry.common.confirmacion_impresion import motivo_de_excepcion, sanear_texto
from fiscalberry.common.fiscalberry_logger import getLogger
from fiscalberry.common.respuesta_comando import hora_del_servidor, responder
from fiscalberry.version import VERSION

logger = getLogger("ImpresorasRemotas")

# Se anuncian en el discover: Paxapós solo los manda a quien los entiende.
COMANDOS = ("buscarImpresoras", "probarImpresora")

TOPE_BUSQUEDA = 25.0          # segundos
MAX_BYTES_RESPUESTA = 50000
MAX_VISTOS = 200

# Un pedido que lleva más que esto quedó colgado en una impresora (Paxapós ya lo
# dio por vencido): no puede dejar la PC "en curso" hasta reiniciar Fiscalberry.
TOPE_COLGADO = 120.0          # segundos

# Una prueba espera a la comanda que está saliendo en esa impresora, y mientras
# prueba las comandas esperan. Una prueba tarda menos de TOPE_OCUPADA: si no
# volvió se colgó, y las comandas salen igual.
ESPERA_COMANDA = 10.0         # segundos
TOPE_OCUPADA = 60.0           # segundos

# Hay impresoras de red que atienden una conexión sola: entre la del diagnóstico,
# la del ticket y la de la comanda que estaba esperando hay que darles tiempo a
# soltarla, o rechazan la siguiente.
PAUSA_CONEXION = 0.5          # segundos

_candado = threading.Lock()   # cuida los dos de abajo
_vistos = OrderedDict()       # request_id de los últimos pedidos
_en_curso = {}                # comando -> cuándo empezó el que está corriendo


# --------------------------------------------------------------------------
# El pedido
# --------------------------------------------------------------------------

def atender(comando):
    """Toma un pedido y vuelve enseguida: se llama desde el hilo de MQTT."""
    nombre = next(c for c in COMANDOS if c in comando)
    request_id, vence = comando.get("request_id"), comando.get("vence")
    if (not _es_uuid(request_id) or isinstance(vence, bool)
            or not isinstance(vence, (int, float))):
        return {"rta": "", "err": f"{nombre} sin un request_id y un vence válidos: ignorado"}
    if _repetido(request_id):
        logger.info("%s: el pedido %s ya se atendió, se ignora", nombre, request_id)
        return {"rta": {"action": nombre, "rta": {"accepted": False, "reason": "repetido"}}}
    threading.Thread(target=_ejecutar, args=(nombre, comando[nombre], request_id, vence),
                     name=f"fiscalberry-{nombre}", daemon=True).start()
    return {"rta": {"action": nombre, "rta": {"accepted": True}}}


def _es_uuid(valor):
    try:
        return isinstance(valor, str) and bool(uuid.UUID(valor))
    except ValueError:
        return False


def _repetido(request_id):
    with _candado:
        repetido = request_id in _vistos
        _vistos[request_id] = True
        _vistos.move_to_end(request_id)
        while len(_vistos) > MAX_VISTOS:
            _vistos.popitem(last=False)
        return repetido


def _ejecutar(nombre, argumentos, request_id, vence):
    ahora = hora_del_servidor()
    if ahora is None:
        logger.warning("%s: no se ejecuta el pedido %s, no se sabe la hora del servidor",
                       nombre, request_id)
        return
    if not ahora < vence:
        logger.warning("%s: no se ejecuta el pedido %s, está vencido", nombre, request_id)
        return
    # El envío va después de liberar el turno: sus reintentos no pueden hacer que
    # el próximo pedido encuentre uno "en curso" que ya terminó.
    responder(request_id, _de_a_uno(nombre, argumentos))


def _de_a_uno(nombre, argumentos):
    inicio = time.monotonic()
    with _candado:
        if inicio - _en_curso.get(nombre, -TOPE_COLGADO) < TOPE_COLGADO:
            return _error("en_curso")
        _en_curso[nombre] = inicio
    try:
        if nombre == "buscarImpresoras":
            respuesta = _buscar()
        else:
            respuesta = _probar(argumentos if isinstance(argumentos, dict) else {})
        if respuesta["ok"]:
            respuesta.update(version=VERSION, segundos=round(time.monotonic() - inicio, 1))
        return respuesta
    except Exception as e:
        logger.error("%s falló: %s", nombre, e, exc_info=True)
        return _error("error", motivo_de_excepcion(e))
    finally:
        with _candado:
            # Si este estaba colgado, el turno ya puede ser de otro.
            if _en_curso.get(nombre) == inicio:
                del _en_curso[nombre]


def _error(codigo, detalle=""):
    return {"ok": False, "error": codigo, "detalle": sanear_texto(detalle)}


def _conexion(driver_config):
    """La conexión como viaja: sin metadatos ("_...") y todo texto."""
    return {k: str(v) for k, v in driver_config.items() if not k.startswith("_")}


# --------------------------------------------------------------------------
# Buscar
# --------------------------------------------------------------------------

# El aviso original manda a un botón que solo está en el asistente.
OTRO_RANGO = (
    "Si la impresora está conectada al router y no aparece, puede tener una dirección "
    "de otra red. Imprimí su hoja de configuración (prendela con el botón FEED "
    "apretado) y escribí a mano la dirección que figura ahí, o llamá a soporte.")

SIN_BLUETOOTH = (
    "Si la impresora es Bluetooth, fijate que el celular o la tablet con Fiscalberry tenga el "
    "Bluetooth prendido y la impresora vinculada en Ajustes, y buscá de nuevo.")


def _buscar():
    from fiscalberry.common import printer_detector, printer_search

    limite = time.monotonic() + TOPE_BUSQUEDA
    service = ps.PrinterSetupService(Configberry())
    otras, fallas = [], []

    def del_sistema():
        try:
            otras.extend(_del_sistema(service, fallas))
        except Exception as e:
            logger.warning("No se pudieron listar las impresoras del sistema: %s", e)
            fallas.append("No se pudieron revisar las impresoras instaladas.")

    hilo = threading.Thread(target=del_sistema, daemon=True, name="fiscalberry-busqueda-sistema")
    hilo.start()
    cancelar = threading.Event()
    corte = threading.Timer(TOPE_BUSQUEDA, cancelar.set)
    corte.daemon = True
    corte.start()
    try:
        resultado = printer_search.PrinterSearch(service).run(cancel=cancelar)
    finally:
        corte.cancel()
    hilo.join(max(0.0, limite - time.monotonic()))

    impresoras = [_impresora(
        f.key, f.source, f.title, f.subtitle, detalles=f.details, nota=f.note,
        conexion=f.candidate.driver_config if f.candidate else None,
        configurada_como=f.configured_as, oculta=f.hidden, motivo_oculta=f.hidden_reason)
        for f in resultado.found] + list(otras)
    impresoras.sort(key=lambda i: i["oculta"])
    avisos = [OTRO_RANGO if a == printer_search.OTRO_RANGO else sanear_texto(a, 300)
              for a in resultado.notes[:10]] + fallas
    if (printer_detector.ANDROID and not fallas
            and not any(i["origen"] == "bluetooth" for i in impresoras)):
        avisos.append(SIN_BLUETOOTH)
    return _acotar({"ok": True,
                    "parcial": (resultado.cancelled or resultado.incomplete or hilo.is_alive()
                                or bool(fallas)),
                    "impresoras": impresoras, "avisos": avisos})


def _acotar(respuesta):
    """Saca impresoras del final (primero las ocultas) hasta que entre en el tope."""
    impresoras = respuesta["impresoras"]
    # Margen para `version` y `segundos`, que se agregan después.
    while impresoras and len(json.dumps(respuesta)) > MAX_BYTES_RESPUESTA - 200:
        impresoras.pop()
        respuesta["parcial"] = True
    return respuesta


def _impresora(clave, origen, titulo, subtitulo, detalles=(), nota="", conexion=None,
               configurada_como="", oculta=False, motivo_oculta=""):
    return {
        "id": sanear_texto(clave, 300), "origen": origen,
        "titulo": sanear_texto(titulo, 120), "subtitulo": sanear_texto(subtitulo, 120),
        "detalles": [sanear_texto(d, 200) for d in detalles[:10]],
        "nota": sanear_texto(nota, 300),
        "conexion": _conexion(conexion) if conexion else None,
        "configurada_como": configurada_como, "oculta": oculta,
        "motivo_oculta": sanear_texto(motivo_oculta, 200),
    }


def _del_sistema(service, fallas):
    """Lo que PrinterSearch no mira: colas de CUPS (Linux) y USB y Bluetooth (Android)."""
    if sys.platform == "win32":
        return []           # las colas de Windows ya las trae PrinterSearch
    from fiscalberry.common.printer_detector import listar_impresoras
    return [_de_cups(p, service) if isinstance(p, str) else _de_android(p, service)
            for p in listar_impresoras(fallas)]


def _de_cups(nombre, service):
    from escpos.printer import CupsPrinter
    from fiscalberry.common.windows_queues import clasificar

    conexion = {"driver": "Cups", "printer_name": nombre}
    se_puede = CupsPrinter.is_usable()
    virtual = clasificar({"nombre": nombre}).virtual
    return _impresora(
        f"cups:{nombre}", "cups", nombre, "Instalada en Linux",
        nota="" if se_puede else "Fiscalberry no puede usar esta impresora. Llamá a soporte.",
        conexion=conexion if se_puede else None,
        configurada_como=_nombre_en_config(conexion, service), oculta=virtual,
        motivo_oculta="No es una impresora de tickets (PDF o fax)" if virtual else "")


def _de_android(p, service):
    if p["connection"] == "Bluetooth":
        conexion = {"driver": "Bluetooth", "mac_address": p["mac_address"]}
        return _impresora(
            f"bluetooth:{p['mac_address']}", "bluetooth", p["name"], "Conectada por Bluetooth",
            conexion=conexion, configurada_como=_nombre_en_config(conexion, service))
    # Sin conexión: Android solo deja usar un equipo USB a través de su propio
    # servicio, y el driver Usb (PyUSB) no puede abrirla.
    from fiscalberry.common.usb_discovery import IncompatibleUsb

    usb = IncompatibleUsb(p["vendor_id"], p["product_id"], "")
    return _impresora(
        f"usb:{usb.ids}", "usb", usb.title, "Conectada por USB", detalles=[f"USB {usb.ids}"],
        nota="En Android no se puede imprimir por USB. Conectala por Bluetooth o por red.")


def _nombre_en_config(conexion, service):
    """Con qué nombre está en config.ini, o "" (buscar_duplicado no conoce estos drivers)."""
    from fiscalberry.common.ComandosHandler import _carril_de_impresora

    aparato = _carril_de_impresora(conexion)
    return next((nombre for nombre in service.impresoras_configuradas()
                 if _carril_de_impresora(nombre) == aparato), "")


# --------------------------------------------------------------------------
# Probar
# --------------------------------------------------------------------------

def _candidato(conexion):
    """
    La conexión que mandó Paxapós, validada. Solo los drivers que devuelve la
    búsqueda, y solo con los datos que usa cada uno.
    """
    if not isinstance(conexion, dict):
        raise ps.SetupValidationError("Falta la conexión de la impresora")
    driver = str(conexion.get("driver", "")).lower()
    dato = conexion.get
    if driver == "network":
        return ps.PrinterCandidate.network(dato("host"), dato("port") or ps.PUERTO_RAW)
    if driver == "win32raw":
        return ps.PrinterCandidate.windows_queue(dato("printer_name") or "")
    if driver == "usbprint":
        return ps.PrinterCandidate.usbprint(dato("idVendor"), dato("idProduct"),
                                            dato("serial_number"), dato("device_path"))
    if driver == "serial":
        return ps.PrinterCandidate.serial(dato("devfile"), baudrate=dato("baudrate") or 9600)
    if driver in ("cups", "bluetooth"):
        clave = "printer_name" if driver == "cups" else "mac_address"
        valor = str(dato(clave) or "").strip()
        if not valor:
            raise ps.SetupValidationError(f"Falta {clave} en la conexión")
        # Sin estado: a CUPS se le imprimiría la consulta, y por Bluetooth no
        # se espera la respuesta.
        return ps.PrinterCandidate(
            display_name=valor, connection=driver, stable_id=f"{driver}:{valor.casefold()}",
            driver_config={"driver": driver.capitalize(), clave: valor})
    raise ps.SetupValidationError(f"No se puede probar una impresora con el driver {driver!r}")


def _probar(argumentos):
    from fiscalberry.common import ComandosHandler as ch

    try:
        candidato = _candidato(argumentos.get("conexion"))
        raw = ch.decode_raw_payload(argumentos.get("ticket"))
    except (ps.SetupValidationError, ch.InvalidPayloadError) as e:
        return _error("invalido", str(e))

    spooler = ch._print_spooler
    # En Windows y en CUPS ya ordena la cola del sistema.
    if spooler is None or candidato.connection in (ps.WINDOWS, "cups"):
        return _probar_candidato(candidato, raw)
    es_de_red = candidato.connection == ps.NETWORK
    with spooler.ocupar(candidato.driver_config, ESPERA_COMANDA, TOPE_OCUPADA) as libre:
        if libre:
            hace = spooler.desde_el_ultimo_impreso(candidato.driver_config)
            try:
                return _probar_candidato(candidato, raw, ESPERA_COMANDA - hace)
            finally:
                if es_de_red:
                    time.sleep(PAUSA_CONEXION)
    # La comanda puede estar trabada porque la impresora no está o tiene el cable
    # flojo, y eso es lo que la persona quiere saber.
    if not es_de_red:
        return dict(_respuesta(candidato), problema=tp.TIMEOUT)
    d = _diagnosticar(candidato)
    # Un rechazo no dice nada: puede estar imprimiendo.
    if d.printable or _problema_de_red(d) == tp.RECHAZADA:
        return _error("en_curso")
    return _sin_llegar(candidato, d)


def _respuesta(candidato):
    return {"ok": True, "impresa": False, "problema": "", "detalle": "", "avisos": [],
            "conexion": _conexion(candidato.driver_config), "diagnostico": None}


def _sin_llegar(candidato, d):
    return dict(_respuesta(candidato), diagnostico=_como_dict(d), problema=_problema_de_red(d),
                detalle=sanear_texto(d.error))


def _probar_candidato(candidato, raw, insistir=0.0):
    """insistir: segundos en que puede no atender porque sigue leyendo la comanda anterior."""
    respuesta = _respuesta(candidato)
    if candidato.connection == ps.NETWORK:
        hasta = time.monotonic() + insistir
        d = _diagnosticar(candidato)
        while (_problema_de_red(d) in (tp.RECHAZADA, tp.NO_RESPONDE)
               and time.monotonic() < hasta):
            time.sleep(PAUSA_CONEXION)
            d = _diagnosticar(candidato)
        if not d.printable:
            return _sin_llegar(candidato, d)
        respuesta["diagnostico"] = _como_dict(d)
        time.sleep(PAUSA_CONEXION)

    r = tp.probar(candidato, "", raw=raw)
    if r.candidato is not None:       # puerto COM: a la velocidad que contestó
        respuesta["conexion"] = _conexion(r.candidato.driver_config)
    if r.estado_despues is not None and r.estado_despues.papel_por_acabarse:
        respuesta["avisos"].append("papel_por_acabarse")
    respuesta.update(impresa=r.exito_tecnico, problema=r.problema or "",
                     detalle=sanear_texto(r.detalle))
    return respuesta


def _diagnosticar(candidato):
    from fiscalberry.common import network_discovery as nd
    try:
        adaptadores = nd.list_adapters()
    except Exception as e:
        logger.warning("No se pudieron leer los adaptadores de red: %s", e)
        adaptadores = []
    return nd.diagnose_address(candidato.driver_config["host"],
                               int(candidato.driver_config["port"]), adapters=adaptadores)


def _como_dict(d):
    from fiscalberry.common.printer_wizard import _red_de
    return {"tipo": d.kind, "host": d.host, "port": d.port, "red_pc": _red_de(d),
            "marcas": list(d.brands), "es_router": d.is_gateway}


def _problema_de_red(d):
    from fiscalberry.common import network_discovery as nd
    return {
        nd.KIND_PORT_CLOSED: tp.RECHAZADA,
        nd.KIND_HOST_OFF: tp.NO_RESPONDE,
        nd.KIND_OTHER_KNOWN: "otra_red",
        nd.KIND_OTHER_UNKNOWN: "otra_red",
    }.get(d.kind, tp.ERROR)
