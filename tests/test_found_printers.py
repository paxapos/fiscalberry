# coding=utf-8
"""`found_printers` en el discover (#203), con resultados simulados de cada fuente."""

import json
import threading

import pytest

from fiscalberry.common import discover, found_printers
from fiscalberry.common.network_discovery import NetworkPrinter, NetworkSearchResult
from fiscalberry.common.usb_discovery import (IncompatibleUsb, SerialPort, UsbPrintDevice,
                                              UsbSearchResult)
from fiscalberry.common.windows_queues import ResultadoListado, clasificar


class RespuestaOk:
    status_code = 200
    text = "ok"


@pytest.fixture
def enviados(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    from fiscalberry.common.Configberry import Configberry
    Configberry._instance = None
    monkeypatch.setattr(discover, "configberry", Configberry())
    monkeypatch.setattr(discover, "listar_impresoras", lambda: ["Caja"])
    monkeypatch.setattr(discover, "_encontradas", None)
    monkeypatch.setattr(discover, "_busqueda", None)
    cuerpos = []

    def post(url, data, **kw):
        cuerpos.append(json.loads(json.loads(data)["raw_data"]))
        return RespuestaOk()

    monkeypatch.setattr(discover.requests, "post", post)
    yield cuerpos
    Configberry._instance = None


def _usb():
    return UsbSearchResult(
        usbprint=[UsbPrintDevice("ruta", 0x04B8, 0x0E15, serial="ABC123", port_name="USB001",
                                 bus_description="EPSON TM-T20II")],
        serial=[SerialPort("COM3", vendor_id=0x1A86, product_id=0x7523),
                SerialPort("COM1", kind="placa")],
        incompatible=[IncompatibleUsb(0x04B8, 0x0202, "sin_driver")])


def _colas():
    return ResultadoListado(colas=[clasificar(
        {"nombre": "EPSON TM-T20II Receipt", "puerto": "USB001", "driver": "EPSON"})])


def _red():
    return NetworkSearchResult(printers=[NetworkPrinter(
        "192.168.1.50", model="TM-T20III", brand="Epson", mac="00:26:AB:11:22:33",
        snmp={"x": "y"})])


def test_forma_del_payload():
    r = found_printers.agregar_red(found_printers.buscar_usb_y_colas(_usb, _colas), _red)

    assert r["searched_at"].endswith("Z")
    assert r["network"] == [{
        "host": "192.168.1.50", "port": 9100, "title": "TM-T20III", "brand": "Epson",
        "same_subnet": False, "snmp_model": "TM-T20III", "mac_oui": "00:26:AB",
        "connection": {"driver": "Network", "host": "192.168.1.50", "port": "9100",
                       "timeout": "10"}}]
    assert r["usbprint"] == [{
        "vendor_id": "04B8", "product_id": "0E15", "serial": "ABC123", "title": "EPSON TM-T20II",
        "windows_port": "USB001",
        "connection": {"driver": "UsbPrint", "idVendor": "0x04b8", "idProduct": "0x0e15",
                       "serial_number": "ABC123"}}]
    assert r["serial"] == [{
        "port": "COM3", "vendor_id": "1A86", "product_id": "7523", "chip": "CH340",
        "connection": {"driver": "Serial", "devfile": "COM3", "baudrate": "9600"}}]
    assert r["windows_queues"] == [{
        "name": "EPSON TM-T20II Receipt", "port": "USB001", "driver": "EPSON", "virtual": False,
        "offline": False,
        "connection": {"driver": "Win32Raw", "printer_name": "EPSON TM-T20II Receipt"}}]
    assert r["incompatible"] == [{"vendor_id": "04B8", "product_id": "0202",
                                  "reason": "sin_driver"}]
    assert r["notes"] == []
    assert "11:22:33" not in json.dumps(r)


def test_sin_impresoras_las_listas_van_vacias():
    r = found_printers.agregar_red(
        found_printers.buscar_usb_y_colas(UsbSearchResult, ResultadoListado),
        NetworkSearchResult)

    for clave in ("network", "usbprint", "serial", "windows_queues", "incompatible", "notes"):
        assert r[clave] == []


def test_una_fuente_rota_no_tapa_a_las_demas():
    def explota():
        raise OSError("sin permisos")

    r = found_printers.agregar_red(found_printers.buscar_usb_y_colas(explota, _colas), explota)

    assert [c["name"] for c in r["windows_queues"]] == ["EPSON TM-T20II Receipt"]
    assert r["network"] == []
    assert len(r["notes"]) == 2


@pytest.mark.parametrize("platform, android, esperado", [
    ("win32", False, (True, True)),
    ("linux", False, (False, True)),
    ("linux", True, (False, False)),
    ("darwin", False, (False, False)),
])
def test_que_se_busca_en_cada_plataforma(platform, android, esperado):
    assert found_printers.fuentes_disponibles(platform, android) == esperado


def test_primero_lo_rapido_y_despues_la_red(monkeypatch):
    rapido = found_printers.buscar_usb_y_colas(_usb, _colas)
    completo = found_printers.agregar_red(rapido, _red)
    monkeypatch.setattr(found_printers, "buscar_usb_y_colas", lambda: rapido)
    monkeypatch.setattr(found_printers, "agregar_red", lambda r: completo)
    informes = []

    found_printers.buscar(informes.append, platform="win32", android=False)

    assert informes == [rapido, completo]
    assert rapido["network"] == []


def test_el_registro_no_espera_a_la_busqueda(enviados, monkeypatch):
    liberar = threading.Event()

    def buscar_lento(informar):
        liberar.wait(5)
        informar(found_printers.vacio())

    monkeypatch.setattr(found_printers, "buscar", buscar_lento)

    hilo = discover.send_discover_in_thread()
    hilo.start()
    hilo.join(2)

    assert not hilo.is_alive()
    assert len(enviados) == 1
    assert "found_printers" not in enviados[0]

    liberar.set()
    discover._busqueda.join(2)

    assert enviados[1]["installed_printers"] == ["Caja"]
    assert enviados[1]["found_printers"]["network"] == []


def test_se_busca_una_sola_vez_por_arranque(enviados, monkeypatch):
    llamadas = []
    monkeypatch.setattr(found_printers, "buscar", lambda informar: llamadas.append(1))

    for _ in range(2):
        hilo = discover.send_discover_in_thread()
        hilo.start()
        hilo.join(2)
        discover._busqueda.join(2)

    assert llamadas == [1]


def test_una_busqueda_que_falla_no_rompe_el_discover(enviados, monkeypatch):
    def explota(informar):
        raise RuntimeError("roto")

    monkeypatch.setattr(found_printers, "buscar", explota)

    discover.buscar_impresoras_en_segundo_plano().join(2)

    assert discover.send_discover() is True
    assert "found_printers" not in enviados[0]
