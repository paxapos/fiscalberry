# coding=utf-8
"""Comando `buscarImpresoras` (#207), con las fuentes simuladas."""

import threading

import pytest

pytest.importorskip("paho")
pytest.importorskip("escpos")

import fiscalberry.common.ComandosHandler as CH  # noqa: E402
from fiscalberry.common import (buscar_impresoras, discover, found_printers,  # noqa: E402
                                network_discovery, printer_search, respuestas, usb_discovery)
from fiscalberry.common.network_discovery import NetworkPrinter, NetworkSearchResult  # noqa: E402
from fiscalberry.common.usb_discovery import SerialPort, UsbSearchResult  # noqa: E402
from fiscalberry.common.windows_queues import ResultadoListado, clasificar  # noqa: E402


@pytest.fixture
def fuentes(monkeypatch):
    estado = {"barridos": 0, "respuestas": [], "discover": [], "libre": threading.Event()}
    estado["libre"].set()

    def red(cancel=None):
        estado["barridos"] += 1
        while not estado["libre"].wait(0.01):
            if cancel.is_set():
                break
        return NetworkSearchResult(printers=[NetworkPrinter("192.168.1.50")])

    def usb():
        return UsbSearchResult(serial=[SerialPort("COM3", vendor_id=0x1A86, product_id=0x7523)])

    def colas(cancel=None):
        return ResultadoListado(colas=[clasificar(
            {"nombre": "Cola", "puerto": "USB001", "driver": "EPSON"})])

    monkeypatch.setattr(network_discovery, "search_network", red)
    monkeypatch.setattr(usb_discovery, "search_usb", usb)
    monkeypatch.setattr(printer_search, "_colas_de_windows", colas)
    monkeypatch.setattr(found_printers, "fuentes_disponibles", lambda: (True, True))
    monkeypatch.setattr(discover, "_encontradas", None)
    monkeypatch.setattr(discover, "send_discover",
                        lambda: estado["discover"].append(discover._encontradas))
    monkeypatch.setattr(buscar_impresoras, "_en_curso", None)
    monkeypatch.setattr(CH, "publish_error", lambda *a, **kw: None)
    monkeypatch.setattr(respuestas, "responder",
                        lambda comando, r: estado["respuestas"].append(
                            respuestas.armar(comando, r, "u")))
    yield estado
    estado["libre"].set()
    _esperar()


def _pedir(request_id="pedido-1", **args):
    return CH.ComandosHandler().send_command(
        {"action": "buscarImpresoras", "request_id": request_id, "args": args})


def _esperar():
    for hilo in threading.enumerate():
        if hilo.name.startswith(buscar_impresoras.NOMBRE_DEL_HILO):
            hilo.join(5)


def test_busca_contesta_y_actualiza_el_discover(fuentes):
    assert "err" not in _pedir(fuentes=["red", "usb", "colas"], puertos=[9100, 6001])
    _esperar()

    [cuerpo] = fuentes["respuestas"]
    rta = cuerpo["rta"]
    assert (cuerpo["ok"], cuerpo["action"], cuerpo["request_id"]) == (
        True, "buscarImpresoras", "pedido-1")
    assert rta["parcial"] is False
    assert rta["network"][0]["host"] == "192.168.1.50"
    assert rta["serial"][0]["port"] == "COM3"
    assert rta["windows_queues"][0]["name"] == "Cola"
    [enviado] = fuentes["discover"]
    assert enviado["network"] == rta["network"] and "parcial" not in enviado


def test_una_fuente_sola_no_borra_las_demas(fuentes, monkeypatch):
    previas = dict(found_printers.vacio(), network=[{"host": "192.168.1.77"}])
    monkeypatch.setattr(discover, "_encontradas", previas)

    _pedir(fuentes=["usb"])
    _esperar()

    assert fuentes["barridos"] == 0
    [enviado] = fuentes["discover"]
    assert enviado["network"] == [{"host": "192.168.1.77"}]
    assert enviado["serial"][0]["port"] == "COM3"


def test_un_pedido_mientras_busca_contesta_en_curso(fuentes):
    fuentes["libre"].clear()
    _pedir("pedido-1")
    _pedir("pedido-2")
    _pedir("pedido-1")  # reentrega del mismo pedido: no se contesta de más

    [cuerpo] = fuentes["respuestas"]
    assert (cuerpo["request_id"], cuerpo["ok"], cuerpo["error"]) == ("pedido-2", False, "en_curso")
    assert cuerpo["rta"] == {"request_id_en_curso": "pedido-1"}

    fuentes["libre"].set()
    _esperar()
    assert fuentes["barridos"] == 1
    assert [c["request_id"] for c in fuentes["respuestas"]] == ["pedido-2", "pedido-1"]

    _pedir("pedido-3")
    _esperar()
    assert fuentes["barridos"] == 2


def test_con_el_tope_vencido_contesta_lo_que_hay(fuentes, monkeypatch):
    monkeypatch.setattr(buscar_impresoras, "TOPE", 0.2)
    fuentes["libre"].clear()
    _pedir()
    _esperar()

    [cuerpo] = fuentes["respuestas"]
    assert cuerpo["ok"] is True and cuerpo["rta"]["parcial"] is True
    assert cuerpo["rta"]["serial"]
    [enviado] = fuentes["discover"]
    assert enviado["network"] == []  # el barrido incompleto no se guarda


def test_si_falla_una_fuente_contesta_las_otras(fuentes, monkeypatch):
    monkeypatch.setattr(usb_discovery, "search_usb", lambda: 1 / 0)
    _pedir()
    _esperar()

    [cuerpo] = fuentes["respuestas"]
    assert cuerpo["ok"] is True
    assert cuerpo["rta"]["network"] and cuerpo["rta"]["notes"]


def test_si_falla_la_busqueda_contesta_error_y_libera(fuentes, monkeypatch):
    monkeypatch.setattr(network_discovery, "search_network", lambda cancel=None: 1 / 0)
    _pedir(fuentes=["red"])
    _esperar()

    [cuerpo] = fuentes["respuestas"]
    assert (cuerpo["ok"], cuerpo["error"]) == (False, "No se pudo buscar impresoras")
    assert fuentes["discover"] == []
    assert buscar_impresoras._en_curso is None


@pytest.mark.parametrize("args", [{"fuentes": ["bluetooth"]}, {"fuentes": "red"}])
def test_fuentes_invalidas(fuentes, args):
    assert "err" in _pedir(**args)

    [cuerpo] = fuentes["respuestas"]
    assert cuerpo["ok"] is False
    assert fuentes["barridos"] == 0
