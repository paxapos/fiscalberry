# coding=utf-8
"""
Buscar y probar impresoras desde Paxapós: el pedido entra por
ComandosHandler.send_command(), como llega por MQTT, y la respuesta sale por
HTTP a un servidor de mentira. La impresora de red es un socket de verdad.

Lo que fijan estos tests:

- Una prueba sale una sola vez, tal cual la armó Paxapós, y nunca tarde: un
  pedido vencido, repetido o sin poder saber la hora no se ejecuta.
- El hilo de MQTT no espera nunca: send_command vuelve enseguida.
- La búsqueda se corta a tiempo y la respuesta entra en el tope.
- Buscar y probar no tocan config.ini, no pasan por la cola de impresión y no
  mandan errores al servidor.
- La prueba y una comanda nunca usan la misma impresora a la vez, y una prueba
  colgada no deja las comandas sin salir.
"""

import base64
import gzip
import json
import sys
import threading
import time
import uuid
from collections import OrderedDict
from types import SimpleNamespace

import pytest

from fiscalberry.common import ComandosHandler as ch
from fiscalberry.common import impresoras_remotas as ir
from fiscalberry.common import network_discovery as nd
from fiscalberry.common import printer_detector, respuesta_comando, usb_discovery
from fiscalberry.common.print_spooler import DurablePrintSpooler
from fiscalberry.version import VERSION
from soporte_comandos import (UUID_EQUIPO, Impresora, Servidor, config_aislada, esperar,
                              puerto_cerrado)

RAW = b"\x1b@PRUEBA\nCODIGO K7QX\n\x1dV\x00"


@pytest.fixture
def servidor():
    s = Servidor()
    yield s
    s.cerrar()


@pytest.fixture(autouse=True)
def config(monkeypatch, tmp_path, servidor):
    monkeypatch.setattr(ir, "_vistos", OrderedDict())
    monkeypatch.setattr(ir, "_en_curso", {})
    monkeypatch.setattr(ch, "_print_spooler", None)
    monkeypatch.setattr(respuesta_comando, "ESPERAS_REINTENTO", (0, 0, 0))
    # La red de la máquina que corre los tests no cuenta.
    monkeypatch.setattr(nd, "list_adapters", lambda: [])
    return config_aislada(monkeypatch, tmp_path, servidor)


@pytest.fixture
def impresora():
    i = Impresora()
    yield i
    i.cerrar()


@pytest.fixture
def pedir(servidor):
    """Manda un comando como llega de Paxapós. Devuelve (rta, request_id, segundos)."""
    def pedir(comando, argumentos=True, vence=None, request_id=None):
        request_id = request_id or str(uuid.uuid4())
        inicio = time.monotonic()
        rta = ch.ComandosHandler().send_command({
            comando: argumentos, "request_id": request_id,
            "vence": servidor.hora + 120 if vence is None else vence})
        return rta, request_id, time.monotonic() - inicio
    return pedir


def _ticket(raw=RAW):
    return {"data": base64.b64encode(gzip.compress(raw)).decode(), "encoding": "gzip+base64"}


def _en_red(puerto):
    return {"driver": "Network", "host": "127.0.0.1", "port": str(puerto)}


@pytest.fixture
def probar(pedir, servidor):
    def probar(conexion, ticket=None):
        _, request_id, _ = pedir("probarImpresora",
                                 {"conexion": conexion, "ticket": ticket or _ticket()})
        cuerpo = servidor.esperar_respuesta()
        assert cuerpo["uuid"] == UUID_EQUIPO
        assert cuerpo["request_id"] == request_id
        return cuerpo["respuesta"]
    return probar


# --------------------------------------------------------------------------
# Probar
# --------------------------------------------------------------------------

def test_la_prueba_sale_una_vez_y_tal_cual(probar, impresora, config):
    antes = config.get_actual_config()

    r = probar(_en_red(impresora.puerto))

    assert r.pop("segundos") >= 0
    assert r == {
        "ok": True, "version": VERSION, "impresa": True, "problema": "", "detalle": "",
        "avisos": [],
        "conexion": {"driver": "Network", "host": "127.0.0.1", "port": str(impresora.puerto),
                     "timeout": "10"},
        "diagnostico": {"tipo": "misma_subred", "host": "127.0.0.1", "port": impresora.puerto,
                        "red_pc": "", "marcas": [], "es_router": False},
    }
    assert impresora.impreso == RAW
    assert impresora.consultas == [1, 2, 4] * 2        # estado antes y después
    assert config.get_actual_config() == antes


@pytest.mark.parametrize("estado, problema", [
    ({4: 0x72}, "sin_papel"),
    ({2: 0x16}, "tapa_abierta"),
    ({1: 0x1a}, "fuera_de_linea"),
])
def test_con_un_problema_a_la_vista_no_imprime(probar, impresora, estado, problema):
    impresora.estado.update(estado)

    r = probar(_en_red(impresora.puerto))

    assert (r["ok"], r["impresa"], r["problema"]) == (True, False, problema)
    assert impresora.impreso == b""


def test_poco_papel_va_como_aviso(probar, impresora):
    impresora.estado[4] = 0x1e
    r = probar(_en_red(impresora.puerto))
    assert r["impresa"] is True
    assert r["avisos"] == ["papel_por_acabarse"]


def test_una_impresora_que_no_informa_estado_imprime_igual(probar, impresora):
    impresora.contesta = False
    assert probar(_en_red(impresora.puerto))["impresa"] is True
    assert impresora.impreso == RAW


def test_una_impresora_que_atiende_una_conexion_sola(probar):
    """El diagnóstico abre su propia conexión: no le puede tapar la entrada al ticket."""
    impresora = Impresora(de_a_una=True)
    try:
        assert probar(_en_red(impresora.puerto))["impresa"] is True
        assert impresora.impreso == RAW
    finally:
        impresora.cerrar()


def test_direccion_que_rechaza(probar):
    r = probar(_en_red(puerto_cerrado()))
    assert (r["ok"], r["impresa"], r["problema"]) == (True, False, "rechazada")
    assert r["diagnostico"]["tipo"] == "puerto_cerrado"


@pytest.mark.parametrize("host, tcp, problema, tipo, marcas", [
    ("192.168.1.77", nd.TCP_SIN_RESPUESTA, "no_responde", "apagada", []),
    ("10.1.2.3", nd.TCP_SIN_RESPUESTA, "otra_red", "otra_subred_desconocida", []),
    ("192.168.192.168", nd.TCP_SIN_RESPUESTA, "otra_red", "otra_subred_marca_conocida", ["Epson"]),
])
def test_si_la_direccion_no_contesta_se_explica_y_no_se_intenta(
        probar, monkeypatch, host, tcp, problema, tipo, marcas):
    placa = nd.NetworkAdapter(name="Ethernet", address="192.168.1.10", prefix=24,
                              gateways=("192.168.1.1",))
    monkeypatch.setattr(nd, "list_adapters", lambda: [placa])
    diagnosticar = nd.diagnose_address
    monkeypatch.setattr(nd, "diagnose_address", lambda h, p, adapters: diagnosticar(
        h, p, adapters=adapters, probe=lambda *a: tcp))
    monkeypatch.setattr(ch, "build_driver", lambda conf: pytest.fail("no había que imprimir"))

    r = probar({"driver": "Network", "host": host, "port": "9100"})

    assert (r["impresa"], r["problema"]) == (False, problema)
    assert r["diagnostico"] == {"tipo": tipo, "host": host, "port": 9100, "red_pc": "192.168.1.x",
                                "marcas": marcas, "es_router": False}


def test_la_direccion_de_la_propia_pc_no_es_una_impresora(probar, impresora, monkeypatch):
    monkeypatch.setattr(nd, "list_adapters",
                        lambda: [nd.NetworkAdapter(name="lo", address="127.0.0.1", prefix=8)])
    r = probar(_en_red(impresora.puerto))

    assert (r["ok"], r["impresa"], r["problema"]) == (True, False, "error")
    assert "esta computadora" in r["detalle"]
    assert impresora.impreso == b""


def test_en_un_com_devuelve_la_velocidad_que_contesto(probar, monkeypatch):
    from test_ticket_prueba import ImpresoraSerie
    serie = ImpresoraSerie(19200)
    monkeypatch.setattr(ch, "build_driver", serie)

    r = probar({"driver": "serial", "devfile": "COM3", "baudrate": "9600"})

    assert r["impresa"] is True
    assert r["conexion"] == {"driver": "Serial", "devfile": "COM3", "baudrate": "19200"}
    assert r["diagnostico"] is None
    assert [d.output for b, d in serie.drivers if d.impreso] == [RAW]


def test_en_una_cola_de_windows_que_no_imprime_no_queda_nada_pendiente(probar, monkeypatch):
    from test_ticket_prueba import DriverWin32Falso, Win32PrintFalso
    w32 = Win32PrintFalso([ir.tp.JOB_STATUS_PAPEROUT])
    monkeypatch.setitem(sys.modules, "win32print", w32)
    driver = DriverWin32Falso()
    monkeypatch.setattr(ch, "build_driver", lambda conf: (driver, "Win32Raw", {}, None))

    r = probar({"driver": "Win32Raw", "printer_name": "Caja & Barra"})

    assert driver.output == RAW
    assert (r["impresa"], r["problema"]) == (False, "sin_papel")
    assert w32.borrados == [("Caja & Barra", 42)]


@pytest.mark.parametrize("conexion, driver", [
    ({"driver": "win32raw", "printer_name": "Caja & Barra"}, "Win32Raw"),
    ({"driver": "USBPRINT", "idVendor": "0x04b8", "idProduct": "0x0e15",
      "serial_number": "ABC"}, "UsbPrint"),
    ({"driver": "cups", "printer_name": "Cocina"}, "Cups"),
    ({"driver": "Bluetooth", "mac_address": "00:11:22:AA:BB:CC"}, "Bluetooth"),
])
def test_cada_conexion_llega_al_driver_con_su_nombre_canonico(probar, monkeypatch, conexion, driver):
    usadas = []

    def sin_equipo(conf):
        usadas.append(conf)
        raise ch.DriverError("no hay impresora password=secreta")
    monkeypatch.setattr(ch, "build_driver", sin_equipo)

    r = probar(conexion)

    assert usadas == [dict(conexion, driver=driver)] == [r["conexion"]]
    assert (r["ok"], r["impresa"], r["problema"]) == (True, False, "error")
    assert r["detalle"] == "no hay impresora password=***"


@pytest.mark.parametrize("conexion", [
    {"driver": "File", "devfile": "/tmp/salida"},
    {"driver": "Fiscalberry", "host": "127.0.0.1"},
    {"driver": "Dummy"},
    {"driver": "Network", "host": "no-es-una-ip"},
    {"driver": "Network"},
    {"driver": "Win32Raw"},
    {"driver": "Bluetooth"},
    {"driver": "UsbPrint", "idVendor": "x", "idProduct": "y"},
    {"driver": "Usb", "idVendor": "0x04b8", "idProduct": "0x0e15"},
    {},
    "driver=Network&host=127.0.0.1",
    None,
])
def test_una_conexion_que_no_sirve_es_invalida(probar, monkeypatch, conexion):
    monkeypatch.setattr(ch, "build_driver", lambda conf: pytest.fail("no había que abrir nada"))
    r = probar(conexion)
    assert (r["ok"], r["error"]) == (False, "invalido")
    assert r["detalle"]


@pytest.mark.parametrize("ticket", [
    {"data": "esto no es base64", "encoding": "gzip+base64"},
    {"data": base64.b64encode(b"sin comprimir").decode()},
    {"encoding": "gzip+base64"},
    {"data": "AA==", "encoding": "zip"},
    "texto suelto",
])
def test_un_ticket_que_no_se_puede_leer_no_abre_la_impresora(probar, impresora, ticket):
    r = probar(_en_red(impresora.puerto), ticket)
    assert (r["ok"], r["error"]) == (False, "invalido")
    assert impresora.consultas == [] and impresora.impreso == b""


def test_una_prueba_que_falla_no_pasa_por_la_cola_ni_avisa_errores(probar, monkeypatch):
    avisos = []
    monkeypatch.setattr(ch, "publish_error", lambda **kw: avisos.append(kw))
    monkeypatch.setattr(ch, "get_print_spooler", lambda: pytest.fail("no va por la cola"))
    probar(_en_red(puerto_cerrado()))
    assert avisos == []


# --------------------------------------------------------------------------
# Probar una impresora que también recibe comandas
# --------------------------------------------------------------------------

@pytest.fixture
def cola(monkeypatch, tmp_path):
    """La cola de impresión de verdad; la comanda "lenta" no termina hasta `soltar`."""
    salieron, saliendo, soltar = [], threading.Event(), threading.Event()

    def imprimir(ticket):
        if ticket["jobId"] == "lenta":
            saliendo.set()
            soltar.wait(20)
        salieron.append(ticket["jobId"])
    spooler = DurablePrintSpooler(imprimir, db_path=str(tmp_path / "cola.db"), idle_wait=0.05,
                                  lane_fn=ch._carril_de_impresora)
    monkeypatch.setattr(ch, "_print_spooler", spooler)

    def comanda(conexion, job_id):
        # Como la carga Paxapós en la impresora: driver=Network&host=...
        nombre = "&".join(f"{k}={v}" for k, v in conexion.items())
        spooler.enqueue(job_id, {"jobId": job_id}, nombre)
        if job_id == "lenta":
            assert saliendo.wait(5)
        time.sleep(0.002)               # el orden es por hora de llegada
    yield SimpleNamespace(comanda=comanda, salieron=salieron, soltar=soltar)
    soltar.set()
    spooler.stop()


def test_la_prueba_espera_a_la_comanda_que_esta_saliendo(pedir, servidor, impresora, cola):
    cola.comanda(_en_red(impresora.puerto), "lenta")

    pedir("probarImpresora", _prueba(impresora))
    assert esperar(lambda: "probarImpresora" in ir._en_curso)
    time.sleep(0.3)
    # Ni siquiera el diagnóstico: hay impresoras que atienden una conexión sola.
    assert impresora.conexiones == 0

    cola.soltar.set()
    assert servidor.esperar_respuesta()["respuesta"]["impresa"] is True
    assert impresora.impreso == RAW


CONEXIONES = {
    "Network": {"driver": "Network", "host": "127.0.0.1", "port": "9100"},
    "UsbPrint": {"driver": "UsbPrint", "idVendor": "0x04b8", "idProduct": "0x0e15"},
    "Serial": {"driver": "Serial", "devfile": "COM3", "baudrate": "9600"},
    "Bluetooth": {"driver": "Bluetooth", "mac_address": "00:11:22:AA:BB:CC"},
    "Win32Raw": {"driver": "Win32Raw", "printer_name": "Cocina"},
    "Cups": {"driver": "Cups", "printer_name": "Cocina"},
}


@pytest.mark.parametrize("driver", ["Network", "UsbPrint", "Serial", "Bluetooth"])
def test_si_la_impresora_no_se_desocupa_no_se_prueba(probar, cola, monkeypatch, driver):
    abiertas = []
    monkeypatch.setattr(ir, "ESPERA_COMANDA", 0.2)
    monkeypatch.setattr(ch, "build_driver", abiertas.append)
    monkeypatch.setattr(nd, "diagnose_address",
                        lambda *a, **kw: nd.AddressDiagnosis(nd.KIND_SAME_SUBNET))
    cola.comanda(CONEXIONES[driver], "lenta")

    r = probar(CONEXIONES[driver])
    if driver == "Network":     # contesta: está imprimiendo
        assert r == {"ok": False, "error": "en_curso", "detalle": ""}
    else:                       # por ejemplo, un COM con el cable flojo: la comanda no termina nunca
        assert (r["ok"], r["impresa"], r["problema"]) == (True, False, "timeout")
    assert abiertas == []

    cola.comanda(CONEXIONES[driver], "otra")
    cola.soltar.set()
    assert esperar(lambda: cola.salieron == ["lenta", "otra"])


@pytest.mark.parametrize("tipo,esperado", [
    (nd.KIND_HOST_OFF, "no_responde"), (nd.KIND_OTHER_UNKNOWN, "otra_red"),
    # Una impresora que está imprimiendo puede rechazar otra conexión: no dice nada.
    (nd.KIND_PORT_CLOSED, None),
])
def test_si_la_comanda_no_sale_porque_la_impresora_no_esta_se_dice(probar, cola, monkeypatch,
                                                                   tipo, esperado):
    """Prueba justamente porque no salen las comandas: "en curso" no le explica nada."""
    monkeypatch.setattr(ir, "ESPERA_COMANDA", 0.2)
    monkeypatch.setattr(nd, "diagnose_address", lambda host, port, **kw: nd.AddressDiagnosis(
        tipo, host=host, port=port))
    cola.comanda(CONEXIONES["Network"], "lenta")

    r = probar(CONEXIONES["Network"])
    if esperado is None:
        assert r["error"] == "en_curso"
    else:
        assert (r["ok"], r["impresa"], r["problema"]) == (True, False, esperado)
        assert r["diagnostico"]["tipo"] == tipo


@pytest.mark.parametrize("ocupada", [nd.KIND_PORT_CLOSED, nd.KIND_HOST_OFF])
def test_recien_salida_una_comanda_un_rechazo_no_es_definitivo(probar, impresora, cola,
                                                               monkeypatch, ocupada):
    """La cola la da por impresa, pero la impresora la sigue leyendo y no atiende a otro."""
    monkeypatch.setattr(ir, "PAUSA_CONEXION", 0.05)
    diagnosticar, intentos = nd.diagnose_address, []

    def ocupada_al_principio(host, port, **kw):
        intentos.append(port)
        if len(intentos) < 3:
            return nd.AddressDiagnosis(ocupada, host=host, port=port)
        return diagnosticar(host, port, **kw)
    monkeypatch.setattr(nd, "diagnose_address", ocupada_al_principio)
    cola.comanda(_en_red(impresora.puerto), "1")
    assert esperar(lambda: cola.salieron == ["1"])

    assert probar(_en_red(impresora.puerto))["impresa"] is True
    assert impresora.impreso == RAW


def test_la_comanda_que_espero_a_la_prueba_sale_al_primer_intento(pedir, servidor, monkeypatch,
                                                                  tmp_path):
    """La impresora atiende una conexión sola y tarda en soltar la de la prueba."""
    impresora, fallas = Impresora(de_a_una=True), []
    spooler = DurablePrintSpooler(ch._spooler_print_fn, db_path=str(tmp_path / "cola.db"),
                                  lane_fn=ch._carril_de_impresora,
                                  on_failure=lambda *a: fallas.append(a))
    monkeypatch.setattr(ch, "_print_spooler", spooler)
    try:
        pedir("probarImpresora", _prueba(impresora))
        assert esperar(lambda: impresora.conexiones)
        ch.ComandosHandler().send_command({"printerName": json.dumps(_en_red(impresora.puerto)),
                                           "printRaw": _ticket(b"COMANDA")})
        assert servidor.esperar_respuesta()["respuesta"]["impresa"] is True
        assert esperar(lambda: spooler.pending_count() == 0)
    finally:
        spooler.stop()
        impresora.cerrar()
    assert fallas == []
    assert impresora.impreso == RAW + b"COMANDA"


@pytest.mark.parametrize("driver", ["Win32Raw", "Cups"])
def test_en_una_cola_del_sistema_la_prueba_no_espera(probar, cola, monkeypatch, driver):
    """Ahí ya ordena el sistema, y seguir el trabajo de Windows frenaría las comandas 20 s."""
    monkeypatch.setattr(ir.tp, "probar", lambda candidato, alias, raw: ir.tp.ResultadoPrueba(
        exito_tecnico=True, codigo=""))
    cola.comanda(CONEXIONES[driver], "lenta")
    assert probar(CONEXIONES[driver])["impresa"] is True
    assert cola.salieron == []


def test_las_comandas_esperan_a_la_prueba_y_salen_en_orden(pedir, servidor, impresora, cola,
                                                           monkeypatch):
    probando, terminar = threading.Event(), threading.Event()
    probar_de_verdad = ir.tp.probar

    def lenta(*args, **kwargs):
        probando.set()
        terminar.wait(20)
        return probar_de_verdad(*args, **kwargs)
    monkeypatch.setattr(ir.tp, "probar", lenta)
    try:
        pedir("probarImpresora", _prueba(impresora))
        assert probando.wait(5)
        for job_id in ("1", "2", "3"):
            cola.comanda(_en_red(impresora.puerto), job_id)
        cola.comanda(_en_red(1), "otra impresora")
        assert esperar(lambda: cola.salieron)
        time.sleep(0.2)
        assert cola.salieron == ["otra impresora"]
    finally:
        terminar.set()
    assert servidor.esperar_respuesta()["respuesta"]["impresa"] is True
    assert esperar(lambda: cola.salieron == ["otra impresora", "1", "2", "3"])


def test_una_prueba_colgada_no_frena_las_comandas_para_siempre(pedir, servidor, impresora, cola,
                                                               monkeypatch):
    probando, terminar = threading.Event(), threading.Event()
    monkeypatch.setattr(ir, "TOPE_OCUPADA", 0.5)
    monkeypatch.setattr(ir.tp, "probar", lambda *a, **kw: probando.set() or terminar.wait(20))
    try:
        pedir("probarImpresora", _prueba(impresora))
        assert probando.wait(5)
        cola.comanda(_en_red(impresora.puerto), "1")
        assert esperar(lambda: cola.salieron == ["1"])
        assert "probarImpresora" in ir._en_curso        # la prueba sigue colgada
    finally:
        terminar.set()
        servidor.esperar_respuesta()                    # que no conteste en otro test


def test_una_prueba_que_se_rompe_desocupa_la_impresora(probar, impresora, cola, monkeypatch):
    def rota(*args, **kwargs):
        raise RuntimeError("algo raro")
    monkeypatch.setattr(ir.tp, "probar", rota)
    assert probar(_en_red(impresora.puerto))["error"] == "error"
    cola.comanda(_en_red(impresora.puerto), "1")
    assert esperar(lambda: cola.salieron == ["1"])


# --------------------------------------------------------------------------
# Cuándo se ejecuta
# --------------------------------------------------------------------------

def _prueba(impresora):
    return {"conexion": _en_red(impresora.puerto), "ticket": _ticket()}


def test_un_pedido_vencido_ni_se_ejecuta_ni_se_contesta(pedir, servidor, impresora):
    """La PC estuvo apagada y el pedido llegó cuando la prendieron."""
    pedir("probarImpresora", _prueba(impresora), vence=servidor.hora - 1)

    assert esperar(lambda: servidor.pedidos_de_hora)
    time.sleep(0.3)
    assert impresora.impreso == b"" and impresora.consultas == []
    assert servidor.posts == []


def test_sin_la_hora_del_servidor_no_se_ejecuta(pedir, servidor, impresora):
    servidor.manda_hora = False
    pedir("probarImpresora", _prueba(impresora))

    assert esperar(lambda: len(servidor.pedidos_de_hora) == 2)
    time.sleep(0.3)
    assert impresora.impreso == b""
    assert servidor.posts == []


def test_un_pedido_repetido_se_imprime_una_sola_vez(pedir, servidor, impresora):
    """MQTT entrega "al menos una vez"."""
    _, request_id, _ = pedir("probarImpresora", _prueba(impresora))
    rta, _, _ = pedir("probarImpresora", _prueba(impresora), request_id=request_id)
    servidor.esperar_respuesta()
    pedir("probarImpresora", _prueba(impresora), request_id=request_id)

    time.sleep(0.3)
    assert "err" not in rta
    assert impresora.impreso == RAW
    assert len(servidor.posts) == 1


def test_se_recuerdan_solo_los_ultimos_pedidos(monkeypatch):
    monkeypatch.setattr(ir, "MAX_VISTOS", 3)
    assert [ir._repetido(i) for i in "abca"] == [False, False, False, True]
    assert ir._repetido("d") is False          # sale "b", el más viejo sin repetir
    assert [ir._repetido(i) for i in "acd"] == [True, True, True]
    assert ir._repetido("b") is False
    assert len(ir._vistos) == 3


@pytest.mark.parametrize("faltante", [
    {"request_id": "x"}, {"request_id": None}, {"request_id": 5},
    {"vence": None}, {"vence": "1924992120"}, {"vence": True},
])
@pytest.mark.parametrize("comando", ir.COMANDOS)
def test_sin_pedido_o_vencimiento_validos_se_rechaza(servidor, comando, faltante):
    pedido = {comando: True, "request_id": str(uuid.uuid4()), "vence": servidor.hora + 120}
    rta = ch.ComandosHandler().send_command(dict(pedido, **faltante))
    assert "err" in rta
    time.sleep(0.05)
    assert servidor.pedidos_de_hora == []


# --------------------------------------------------------------------------
# Buscar
# --------------------------------------------------------------------------

@pytest.fixture
def equipos(monkeypatch):
    """Lo que hay para encontrar. La búsqueda es la de verdad."""
    hay = {"red": [], "usb": usb_discovery.UsbSearchResult(), "sistema": [], "tarda": None}

    def red(cancel=None):
        if hay["tarda"]:
            hay["tarda"].wait(20)
        return nd.NetworkSearchResult(printers=list(hay["red"]))
    monkeypatch.setattr(nd, "search_network", red)
    monkeypatch.setattr(usb_discovery, "search_usb", lambda: hay["usb"])
    monkeypatch.setattr(printer_detector, "listar_impresoras", lambda fallas=None: hay["sistema"])
    return hay


def _buscar(pedir, servidor):
    pedir("buscarImpresoras")
    return servidor.esperar_respuesta()["respuesta"]


def test_buscar_junta_todo_y_marca_lo_que_ya_esta(pedir, servidor, equipos, config):
    placa = nd.NetworkAdapter(name="Ethernet", address="192.168.1.10", prefix=24)
    equipos["red"] = [nd.NetworkPrinter(host="192.168.1.50", adapter=placa, model="EPSON TM-T20II")]
    equipos["usb"].serial = [
        usb_discovery.SerialPort(device="COM3", vendor_id=0x1A86, product_id=0x7523),
        usb_discovery.SerialPort(device="COM1", kind="placa")]
    equipos["usb"].incompatible = [usb_discovery.IncompatibleUsb(0x04B8, 0x0E15, "sin_driver")]
    config.set("Cocina", {"driver": "Network", "host": "192.168.1.50", "port": "9100"})

    r = _buscar(pedir, servidor)

    assert (r["ok"], r["version"], r["parcial"]) == (True, VERSION, False)
    assert r["segundos"] >= 0
    por_id = {i["id"]: i for i in r["impresoras"]}
    red = por_id["network:192.168.1.50:9100"]
    assert red == {
        "id": "network:192.168.1.50:9100", "origen": "red", "titulo": "EPSON TM-T20II",
        "subtitulo": "Conectada a la red",
        "detalles": ["Dirección IP: 192.168.1.50", "Puerto: 9100", "Encontrada por: Ethernet"],
        "nota": "",
        "conexion": {"driver": "Network", "host": "192.168.1.50", "port": "9100", "timeout": "10"},
        "configurada_como": "Cocina", "oculta": False, "motivo_oculta": ""}
    assert por_id["serial:com3"]["conexion"] == {
        "driver": "Serial", "devfile": "COM3", "baudrate": "9600"}
    assert por_id["serial:com1"]["oculta"] is True and por_id["serial:com1"]["motivo_oculta"]
    sin_driver = por_id["incompatible:04B8:0E15"]
    assert sin_driver["conexion"] is None and sin_driver["nota"]
    # Lo que no parece una ticketera, al final.
    assert [i["oculta"] for i in r["impresoras"]] == [False, False, False, True]


def test_lo_encontrado_se_puede_probar_tal_cual(pedir, probar, servidor, equipos, impresora):
    equipos["red"] = [nd.NetworkPrinter(host="127.0.0.1", port=impresora.puerto)]
    conexion = _buscar(pedir, servidor)["impresoras"][0]["conexion"]

    r = probar(conexion)

    assert r["impresa"] is True
    assert r["conexion"] == conexion
    assert impresora.impreso == RAW


@pytest.mark.parametrize("driver", ["Cups", "LP"])
def test_colas_de_cups(pedir, servidor, equipos, config, monkeypatch, driver):
    from escpos import printer
    monkeypatch.setattr(printer.CupsPrinter, "is_usable", staticmethod(lambda: True))
    equipos["sistema"] = ["Barra", "Cocina", "PDF"]
    equipos["usb"].serial = [usb_discovery.SerialPort(device="COM1", kind="placa")]
    config.set("cocina del fondo", {"driver": driver, "printer_name": "Cocina"})

    barra, cocina, _com, pdf = _buscar(pedir, servidor)["impresoras"]

    assert (barra["origen"], barra["titulo"], barra["conexion"], barra["configurada_como"]) == (
        "cups", "Barra", {"driver": "Cups", "printer_name": "Barra"}, "")
    assert cocina["configurada_como"] == "cocina del fondo"
    assert pdf["oculta"] is True and pdf["motivo_oculta"]


def test_cups_sin_su_biblioteca_se_ve_pero_no_se_puede_probar(pedir, servidor, equipos, monkeypatch):
    from escpos import printer
    monkeypatch.setattr(printer.CupsPrinter, "is_usable", staticmethod(lambda: False))
    equipos["sistema"] = ["Barra"]
    barra, = _buscar(pedir, servidor)["impresoras"]
    assert barra["conexion"] is None and barra["nota"]


def test_impresoras_de_android(pedir, servidor, equipos, config):
    equipos["sistema"] = [
        {"name": "BT-58", "mac_address": "00:11:22:AA:BB:CC", "connection": "Bluetooth"},
        {"name": "USB Printer 04b8:0e15", "vendor_id": 0x04B8, "product_id": 0x0E15,
         "connection": "USB"}]
    config.set("Barra", {"driver": "Bluetooth", "macAddress": "00:11:22:aa:bb:cc"})

    bt, usb = _buscar(pedir, servidor)["impresoras"]

    assert (bt["origen"], bt["titulo"], bt["configurada_como"]) == ("bluetooth", "BT-58", "Barra")
    assert bt["conexion"] == {"driver": "Bluetooth", "mac_address": "00:11:22:AA:BB:CC"}
    assert (usb["origen"], usb["titulo"]) == ("usb", "Impresora USB Epson")
    assert usb["conexion"] is None and usb["nota"]


def test_si_falla_la_lista_del_sistema_queda_lo_demas(pedir, servidor, equipos, monkeypatch):
    def rota(fallas=None):
        raise RuntimeError("lpstat")
    monkeypatch.setattr(printer_detector, "listar_impresoras", rota)
    equipos["red"] = [nd.NetworkPrinter(host="192.168.1.50")]
    r = _buscar(pedir, servidor)
    assert r["ok"] is True and len(r["impresoras"]) == 1
    assert r["parcial"] is True


@pytest.mark.parametrize("falla", ["red", "usb"])
def test_si_no_se_pudo_revisar_todo_no_se_da_por_completa(pedir, servidor, equipos, monkeypatch,
                                                           falla):
    if falla == "red":
        monkeypatch.setattr(nd, "search_network", lambda cancel=None: nd.NetworkSearchResult(
            error="No se pudo revisar la red."))
    else:
        equipos["usb"].errors = ["No se pudieron revisar las impresoras USB."]
    r = _buscar(pedir, servidor)
    assert (r["ok"], r["parcial"], len(r["avisos"])) == (True, True, 1)


def test_en_android_sin_bluetooth_dice_que_revisar(pedir, servidor, equipos, monkeypatch):
    assert _buscar(pedir, servidor)["avisos"] == []     # en una PC no
    monkeypatch.setattr(printer_detector, "ANDROID", True)
    aviso, = _buscar(pedir, servidor)["avisos"]
    assert "Bluetooth prendido" in aviso and "buscá de nuevo" in aviso
    equipos["sistema"] = [{"name": "BT-58", "mac_address": "00:11:22:AA:BB:CC",
                           "connection": "Bluetooth"}]
    assert _buscar(pedir, servidor)["avisos"] == []


def test_si_no_se_pudo_revisar_el_bluetooth_lo_dice(pedir, servidor, equipos, monkeypatch):
    def sin_permiso(fallas):
        fallas.append("No se pudo revisar el Bluetooth.")
        return []
    monkeypatch.setattr(printer_detector, "ANDROID", True)
    monkeypatch.setattr(printer_detector, "listar_impresoras", sin_permiso)
    r = _buscar(pedir, servidor)
    # sin el consejo de prenderlo: puede estar prendido
    assert (r["ok"], r["parcial"], r["avisos"]) == (True, True, ["No se pudo revisar el Bluetooth."])


def test_la_busqueda_se_corta_a_tiempo_con_lo_encontrado(pedir, servidor, equipos, monkeypatch):
    monkeypatch.setattr(ir, "TOPE_BUSQUEDA", 0.5)
    equipos["tarda"] = threading.Event()
    equipos["usb"].serial = [usb_discovery.SerialPort(device="COM3", vendor_id=1, product_id=2)]
    try:
        inicio = time.monotonic()
        r = _buscar(pedir, servidor)
        assert time.monotonic() - inicio < 3
    finally:
        equipos["tarda"].set()
    assert (r["ok"], r["parcial"]) == (True, True)
    assert [i["origen"] for i in r["impresoras"]] == ["com"]


def test_una_lista_del_sistema_colgada_no_frena_la_busqueda(pedir, servidor, equipos, monkeypatch):
    monkeypatch.setattr(ir, "TOPE_BUSQUEDA", 0.5)
    soltar = threading.Event()
    monkeypatch.setattr(printer_detector, "listar_impresoras", lambda: soltar.wait(20) and [])
    try:
        assert _buscar(pedir, servidor)["parcial"] is True
    finally:
        soltar.set()


def test_send_command_no_espera_a_la_busqueda(pedir, servidor, equipos):
    equipos["tarda"] = threading.Event()
    try:
        rta, _, segundos = pedir("buscarImpresoras")
        assert segundos < 0.5           # la búsqueda tarda 20 s
        assert "err" not in rta and rta["rta"]["action"] == "buscarImpresoras"
        assert servidor.posts == []
    finally:
        equipos["tarda"].set()
    servidor.esperar_respuesta()


def test_el_hilo_de_mqtt_no_espera_ni_se_rompe(servidor, equipos, monkeypatch):
    from fiscalberry.common.rabbitmq import consumer
    avisos = []
    monkeypatch.setattr(consumer, "publish_error", lambda **kw: avisos.append(kw["error_type"]))
    cliente = consumer.RabbitMQConsumer(host="localhost", port=1883, user="u", password="p",
                                        queue_name=UUID_EQUIPO)

    def llega(pedido):
        inicio = time.monotonic()
        cliente._on_message(None, None, SimpleNamespace(payload=json.dumps(pedido).encode()))
        return time.monotonic() - inicio

    equipos["tarda"] = threading.Event()
    try:
        assert llega({"buscarImpresoras": True, "request_id": str(uuid.uuid4()),
                      "vence": servidor.hora + 120}) < 0.5
        assert avisos == []
        assert llega({"buscarImpresoras": True}) < 0.5          # sin request_id ni vence
        assert avisos == ["COMMAND_EXECUTION_ERROR"]
    finally:
        equipos["tarda"].set()
    assert servidor.esperar_respuesta()["respuesta"]["ok"] is True


def test_una_busqueda_a_la_vez_y_se_puede_probar_mientras(pedir, probar, servidor, equipos,
                                                          impresora):
    equipos["tarda"] = threading.Event()
    try:
        _, primera, _ = pedir("buscarImpresoras")
        assert esperar(lambda: "buscarImpresoras" in ir._en_curso)
        _, segunda, _ = pedir("buscarImpresoras")

        cuerpo = servidor.esperar_respuesta()
        assert cuerpo["request_id"] == segunda
        assert cuerpo["respuesta"] == {"ok": False, "error": "en_curso", "detalle": ""}
        assert probar(_en_red(impresora.puerto))["impresa"] is True
    finally:
        equipos["tarda"].set()
    assert servidor.esperar_respuesta()["request_id"] == primera
    # Terminó: la próxima ya no encuentra una en curso.
    assert _buscar(pedir, servidor)["ok"] is True


def test_una_busqueda_colgada_no_traba_la_pc_para_siempre(pedir, servidor, equipos, monkeypatch):
    entro, soltar = threading.Event(), threading.Event()
    red = nd.search_network

    def colgada(cancel=None):
        monkeypatch.setattr(nd, "search_network", red)       # solo la primera
        entro.set()
        soltar.wait(20)
        return nd.NetworkSearchResult(printers=[])
    monkeypatch.setattr(nd, "search_network", colgada)
    try:
        _, primera, _ = pedir("buscarImpresoras")
        assert entro.wait(10)
        monkeypatch.setattr(ir, "TOPE_COLGADO", 0.0)         # ya pasó el tope
        _, segunda, _ = pedir("buscarImpresoras")
        assert servidor.esperar_respuesta()["request_id"] == segunda
        ir._en_curso["buscarImpresoras"] = time.monotonic()  # ahora corre otra
    finally:
        soltar.set()
    assert servidor.esperar_respuesta()["request_id"] == primera
    assert "buscarImpresoras" in ir._en_curso                # no le sacó el turno


def test_un_error_inesperado_se_contesta_y_no_deja_trabado(pedir, servidor, equipos, monkeypatch):
    from fiscalberry.common import printer_search
    correr = printer_search.PrinterSearch.run

    def rota(self, cancel=None):
        raise RuntimeError("algo raro")
    monkeypatch.setattr(printer_search.PrinterSearch, "run", rota)
    assert _buscar(pedir, servidor) == {"ok": False, "error": "error",
                                        "detalle": "RuntimeError: algo raro"}

    monkeypatch.setattr(printer_search.PrinterSearch, "run", correr)
    assert _buscar(pedir, servidor)["ok"] is True


def test_la_respuesta_entra_en_el_tope_y_se_sacan_primero_las_ocultas(pedir, servidor, equipos):
    equipos["usb"].serial = (
        [usb_discovery.SerialPort(device=f"COM{n}", vendor_id=1, product_id=n,
                                  description="ñandú " * 200) for n in range(1, 11)]
        + [usb_discovery.SerialPort(device=f"COM{n}", kind="placa", description="ñandú " * 200)
           for n in range(50, 150)])

    r = _buscar(pedir, servidor)

    assert len(json.dumps(r, ensure_ascii=True)) <= 50000
    assert r["parcial"] is True
    assert sum(not i["oculta"] for i in r["impresoras"]) == 10
    assert 0 < sum(i["oculta"] for i in r["impresoras"]) < 100


def test_el_aviso_de_otro_rango_no_nombra_botones_de_fiscalberry(pedir, servidor, monkeypatch,
                                                                 equipos):
    placa = nd.NetworkAdapter(name="Ethernet", address="192.168.1.10", prefix=24)
    monkeypatch.setattr(nd, "search_network",
                        lambda cancel=None: nd.NetworkSearchResult(adapters=[placa]))
    aviso, = _buscar(pedir, servidor)["avisos"]
    assert "hoja de configuración" in aviso
    assert "Sé la dirección" not in aviso
    assert "llamá a soporte" in aviso


# --------------------------------------------------------------------------
# Imprimir con una conexión en JSON
# --------------------------------------------------------------------------

def test_print_raw_con_la_conexion_en_json(impresora):
    ch.runTraductor({"printerName": json.dumps(_en_red(impresora.puerto)), "printRaw": _ticket()},
                    None)
    assert esperar(lambda: impresora.impreso == RAW)


def test_print_raw_a_una_cola_con_signos_en_el_nombre(monkeypatch):
    usadas = []

    def sin_equipo(conf):
        usadas.append(conf)
        raise ch.DriverError("no hay impresora")
    monkeypatch.setattr(ch, "build_driver", sin_equipo)
    conexion = {"driver": "Win32Raw", "printer_name": "Caja & Barra = 80mm"}

    with pytest.raises(ch.DriverError):
        ch.runTraductor({"printerName": json.dumps(conexion), "printRaw": _ticket()}, None)
    assert usadas == [conexion]


def test_un_ticket_con_la_conexion_en_json_pasa_por_la_cola(impresora, monkeypatch, tmp_path):
    spooler = DurablePrintSpooler(ch._spooler_print_fn, db_path=str(tmp_path / "cola.db"),
                                  lane_fn=ch._carril_de_impresora)
    monkeypatch.setattr(ch, "_print_spooler", spooler)
    try:
        rta = ch.ComandosHandler().send_command(
            {"printerName": json.dumps(_en_red(impresora.puerto)), "printRaw": _ticket()})
        assert rta["rta"]["accepted"] is True
        assert esperar(lambda: spooler.pending_count() == 0)
    finally:
        spooler.stop()
    assert impresora.impreso == RAW
