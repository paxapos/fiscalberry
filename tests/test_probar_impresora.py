# coding=utf-8
"""Comando `probarImpresora` (#206), con la red y la impresora simuladas."""

import socket
import threading

import pytest

pytest.importorskip("paho")
pytest.importorskip("escpos")

from escpos import printer  # noqa: E402

import fiscalberry.common.ComandosHandler as CH  # noqa: E402
from fiscalberry.common import network_discovery as nd  # noqa: E402
from fiscalberry.common import printer_setup, probar_impresora, respuestas  # noqa: E402

CONEXION = {"driver": "Network", "host": "192.168.1.50", "port": 9100}
ADAPTADOR = nd.NetworkAdapter("eth0", "192.168.1.10", 24)


class Termica(printer.Dummy):
    """Contesta DLE EOT; `causa` es el byte de tapa/papel/error."""

    def __init__(self, causa=0x12, papel=0x12, **kw):
        super().__init__(**kw)
        self.causa, self.papel = causa, papel
        self.consulta = None

    def _raw(self, msg):
        if msg.startswith(b"\x10\x04"):
            self.consulta = msg[2]
        else:
            super()._raw(msg)

    def _read(self):
        return bytes([{1: 0x12, 2: self.causa, 4: self.papel}[self.consulta]])


@pytest.fixture
def lugar(monkeypatch):
    """Red e impresora simuladas, y las respuestas que habrían salido."""
    estado = {"tcp": None, "termica": Termica(), "respuestas": [], "drivers": [],
              "conexiones": []}

    def conectar(destino, espera):
        estado["conexiones"].append(destino)
        if estado["tcp"] is not None:
            raise estado["tcp"]
        return socket.socket()

    def build_driver(config):
        estado["drivers"].append(config)
        return estado["termica"], "Network", {}, None

    monkeypatch.setattr(printer_setup.socket, "create_connection", conectar)
    monkeypatch.setattr(nd, "list_adapters", lambda: [ADAPTADOR])
    monkeypatch.setattr(CH, "build_driver", build_driver)
    monkeypatch.setattr(CH, "publish_error", lambda *a, **kw: None)
    monkeypatch.setattr(respuestas, "responder",
                        lambda comando, r: estado["respuestas"].append(
                            respuestas.armar(comando, r, "u")))
    return estado


def _pedir(args, request_id="pedido-1"):
    respuesta = CH.ComandosHandler().send_command(
        {"action": "probarImpresora", "request_id": request_id, "args": args})
    for hilo in threading.enumerate():
        if hilo.name == probar_impresora.NOMBRE_DEL_HILO:
            hilo.join(5)
    return respuesta


def _args(**cambios):
    return dict({"connection": CONEXION, "codigo": "K7QX", "comercio": "Comercio de prueba",
                 "nombre": "Caja"}, **cambios)


def _unica(lugar):
    [cuerpo] = lugar["respuestas"]
    assert (cuerpo["action"], cuerpo["request_id"]) == ("probarImpresora", "pedido-1")
    return cuerpo


def test_alcanzable_imprime_el_codigo_pedido(lugar):
    assert "err" not in _pedir(_args())

    cuerpo = _unica(lugar)
    assert cuerpo["ok"] is True
    assert cuerpo["rta"] == {
        "diagnostico": "ok", "red_pc": "192.168.1.x", "marcas_ip_fabrica": [], "impreso": True,
        "problema": None, "avisos": [],
        "connection": {"driver": "Network", "host": "192.168.1.50", "port": "9100",
                       "timeout": "10"}}
    ticket = lugar["termica"].output
    assert b"K7QX" in ticket and b"Comercio de prueba" in ticket and b"Caja" in ticket
    assert b"pantalla de Fiscalberry" not in ticket


@pytest.mark.parametrize("falla, diagnostico", [
    (socket.timeout(), "sin_respuesta"),
    (ConnectionRefusedError(), "rechazado"),
])
def test_si_no_se_llega_no_imprime(lugar, falla, diagnostico):
    lugar["tcp"] = falla
    _pedir(_args())

    cuerpo = _unica(lugar)
    assert cuerpo["ok"] is True
    assert cuerpo["rta"]["diagnostico"] == diagnostico
    assert cuerpo["rta"]["impreso"] is False
    assert lugar["drivers"] == []


def test_otra_subred_informa_la_red_y_la_marca(lugar, monkeypatch):
    monkeypatch.setattr(nd, "FACTORY_ADDRESSES", {"192.168.192.168": ("Epson",)})
    lugar["tcp"] = socket.timeout()
    _pedir(_args(connection=dict(CONEXION, host="192.168.192.168")))

    rta = _unica(lugar)["rta"]
    assert (rta["diagnostico"], rta["red_pc"], rta["marcas_ip_fabrica"]) == (
        "otra_subred", "192.168.1.x", ["Epson"])
    assert lugar["drivers"] == []


def test_timeout_al_imprimir(lugar, monkeypatch):
    class Lenta(Termica):
        def textln(self, *a):
            raise socket.timeout("timed out")

    lugar["termica"] = Lenta()
    _pedir(_args())

    rta = _unica(lugar)["rta"]
    assert (rta["diagnostico"], rta["impreso"], rta["problema"]) == ("ok", False, "timeout")


@pytest.mark.parametrize("termica, problema", [
    (Termica(causa=0x16), "tapa_abierta"), (Termica(causa=0x32), "sin_papel")])
def test_con_un_problema_no_imprime(lugar, termica, problema):
    lugar["termica"] = termica
    _pedir(_args())

    rta = _unica(lugar)["rta"]
    assert (rta["impreso"], rta["problema"]) == (False, problema)
    assert b"K7QX" not in termica.output


def test_los_avisos_son_codigos(lugar):
    lugar["termica"] = Termica(papel=0x1E)
    _pedir(_args())

    assert _unica(lugar)["rta"]["avisos"] == ["papel_por_acabarse"]


def test_otro_transporte_no_diagnostica_la_red(lugar):
    _pedir(_args(connection={"driver": "Win32Raw", "printer_name": "Cola"}))

    rta = _unica(lugar)["rta"]
    assert (rta["diagnostico"], rta["red_pc"]) == ("ok", "")
    assert lugar["conexiones"] == []
    assert lugar["drivers"] == [{"driver": "Win32Raw", "printer_name": "Cola"}]


@pytest.mark.parametrize("conexion", [
    None,
    "192.168.1.50",
    {"driver": "File", "devfile": "/tmp/x"},
    {"driver": "Network", "host": "no-es-una-ip"},
    {"driver": "Network", "host": "192.168.1.10"},  # la propia PC
    {"driver": "Network", "host": "192.168.1.50", "port": 70000},
    {"driver": "Serial"},
])
def test_conexion_invalida(lugar, conexion):
    _pedir(_args(connection=conexion))

    cuerpo = _unica(lugar)
    assert cuerpo["ok"] is True
    assert cuerpo["rta"]["diagnostico"] == "invalida"
    assert lugar["drivers"] == []


@pytest.mark.parametrize("args", [None, {"connection": CONEXION}, _args(codigo="  ")])
def test_sin_codigo_se_rechaza(lugar, args):
    assert "err" in _pedir(args)

    cuerpo = _unica(lugar)
    assert cuerpo["ok"] is False
    assert cuerpo["error"]
    assert lugar["drivers"] == []


def test_un_fallo_inesperado_tambien_se_contesta(lugar, monkeypatch):
    monkeypatch.setattr(nd, "diagnose_address", lambda *a, **kw: 1 / 0)
    _pedir(_args())

    cuerpo = _unica(lugar)
    assert cuerpo["ok"] is False and "division" in cuerpo["error"]
