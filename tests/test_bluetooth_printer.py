# coding=utf-8
"""
Impresión por Bluetooth (Android).

El driver Bluetooth no heredaba de `escpos.Escpos`: solo tenía `_raw()`. El
traductor le pide a la impresora lo mismo que a cualquier otra (`set`, `text`,
`cut`, `qr`...), así que TODA impresión por Bluetooth terminaba en
"'BluetoothPrinter' object has no attribute 'set'" y no salía nada.

No hay Bluetooth en la máquina de tests: se reemplaza la conexión de Android
(`BluetoothConnection`) por una que anota los bytes enviados.
"""

import pytest
from escpos.escpos import Escpos
from escpos.exceptions import DeviceNotFoundError

from fiscalberry.common import ComandosHandler as CH
from fiscalberry.common import bluetooth_printer as bt

MAC = "00:11:22:AA:BB:CC"

COMANDA = {
    "printComanda": {
        "comanda": {
            "id": "629", "created": "2024-09-02 08:48:20",
            "platos": [{"nombre": "MILANESA NAPOLITANA", "cant": "2"}],
        },
        "setTrailer": ["Mozo: Ana", "Mesa: 12"],
    }
}


class ConexionFalsa:
    """Hace de BluetoothConnection: anota lo que se le manda."""

    instancias = []
    falla_al_conectar = None

    def __init__(self, mac_address, timeout=10):
        self.mac_address = mac_address
        self.timeout = timeout
        self.connected = False
        self.enviado = b""
        self.cerrada = False
        ConexionFalsa.instancias.append(self)

    def connect(self):
        if ConexionFalsa.falla_al_conectar:
            raise RuntimeError(ConexionFalsa.falla_al_conectar)
        self.connected = True
        return True

    def write(self, data):
        self.enviado += bytes(data)

    def read(self, size=1):
        return b""

    def close(self):
        self.connected = False
        self.cerrada = True


@pytest.fixture
def bluetooth(monkeypatch):
    ConexionFalsa.instancias = []
    ConexionFalsa.falla_al_conectar = None
    monkeypatch.setattr(bt, "BluetoothConnection", ConexionFalsa)

    class ConfigDePrueba:
        def get_config_for_printer(self, name):
            return {"driver": "Bluetooth", "mac_address": MAC}

    monkeypatch.setattr(CH, "configberry", ConfigDePrueba())
    return ConexionFalsa


def test_el_driver_bluetooth_es_una_impresora_escpos():
    """Tiene que ofrecer la misma API que el resto de los drivers."""
    assert issubclass(bt.BluetoothPrinter, Escpos)


def test_una_comanda_sale_por_bluetooth(bluetooth):
    resp = CH.runTraductor({**COMANDA, "printerName": "bt"}, None)

    assert "error" not in resp
    assert len(bluetooth.instancias) == 1
    conexion = bluetooth.instancias[0]
    assert conexion.mac_address == MAC
    assert b"MILANESA NAPOLITANA" in conexion.enviado
    assert b"\x1dV" in conexion.enviado, "falta el corte de papel"


def test_un_printraw_sale_por_bluetooth(bluetooth):
    import base64

    crudo = b"\x1b@HOLA BLUETOOTH\n\x1dV\x00"
    ticket = {"printerName": "bt",
              "printRaw": {"data": base64.b64encode(crudo).decode(), "encoding": "base64"}}

    CH.runTraductor(ticket, None)

    assert crudo in bluetooth.instancias[0].enviado


def test_no_poder_conectar_es_impresora_no_encontrada(bluetooth):
    """Impresora apagada o fuera de alcance: mismo error que una de red caída,
    para que el spooler reintente y la pantalla diga qué pasa."""
    bluetooth.falla_al_conectar = "read failed, socket might closed or timeout"

    with pytest.raises(DeviceNotFoundError) as error:
        CH.runTraductor({**COMANDA, "printerName": "bt"}, None)

    assert MAC in str(error.value)


def test_cerrar_suelta_la_conexion_y_se_puede_volver_a_imprimir(bluetooth):
    impresora = bt.BluetoothPrinter(mac_address=MAC)
    impresora.text("uno\n")
    primera = bluetooth.instancias[0]

    impresora.close()
    impresora.close()  # cerrar dos veces no es un error
    assert primera.cerrada

    impresora.text("dos\n")
    assert len(bluetooth.instancias) == 2
    assert b"dos" in bluetooth.instancias[1].enviado


def test_el_timeout_del_config_llega_como_numero(bluetooth, monkeypatch):
    """Del config.ini todo llega como texto."""

    class ConfigConTimeout:
        def get_config_for_printer(self, name):
            return {"driver": "Bluetooth", "macAddress": MAC, "timeout": "15"}

    monkeypatch.setattr(CH, "configberry", ConfigConTimeout())

    CH.runTraductor({**COMANDA, "printerName": "bt"}, None)

    assert bluetooth.instancias[0].timeout == 15.0
