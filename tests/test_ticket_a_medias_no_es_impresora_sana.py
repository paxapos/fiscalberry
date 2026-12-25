# coding=utf-8
"""
Un ticket en modo JSON que la impresora corta no puede dejarla "sana".

`EscPComandos.run()` ataja el error de cada acción y sigue, y el trabajo se da
por terminado ("impreso con errores") para no reimprimir un ticket parcial. Eso
tenía dos agujeros:

- Si la impresora aceptaba la conexión y cortaba ANTES de recibir un solo byte,
  el ticket se perdía entero: no había nada impreso que duplicar, así que tiene
  que reintentarse como cualquier impresora caída.
- El trabajo "terminado" borraba el problema anotado de esa impresora: en
  pantalla no aparecía nada aunque no estuviera saliendo ningún ticket.

Lo que no cambia: si ya salió algo, no se reintenta (saldría dos veces).
"""

import socket

import escpos.printer.network as network
import pytest

from fiscalberry.common import ComandosHandler as ch
from fiscalberry.common.confirmacion_impresion import errores_en_resultado
from fiscalberry.common.printer_health import PrinterHealth

COMANDA = {"printComanda": {"comanda": {"id": 7, "platos": [{"cant": 1, "nombre": "Milanesa"}]}}}


class RedFalsa:
    """Reemplaza al módulo socket de printer.Network: acepta la conexión y la
    corta (Broken pipe) al pasar `corta_tras` bytes."""

    AF_INET, SOCK_STREAM, SHUT_RDWR, error = (
        socket.AF_INET, socket.SOCK_STREAM, socket.SHUT_RDWR, OSError)

    def __init__(self):
        self.corta_tras = None
        self.conexiones = []

    def socket(self, *_):
        return _Conexion(self)


class _Conexion:
    def __init__(self, red):
        self.red = red
        self.datos = bytearray()

    def settimeout(self, _):
        pass

    def connect(self, _):
        self.red.conexiones.append(self.datos)

    def sendall(self, msg):
        if self.red.corta_tras is not None and len(self.datos) + len(msg) > self.red.corta_tras:
            raise BrokenPipeError(32, "Broken pipe")
        self.datos += msg

    def recv(self, *_):
        raise socket.timeout("timed out")       # conectada y callada: anda

    def shutdown(self, _):
        pass

    def close(self):
        pass


@pytest.fixture
def red(monkeypatch):
    red = RedFalsa()
    monkeypatch.setattr(network, "socket", red)
    monkeypatch.setattr(ch.configberry, "get_config_for_printer",
                        lambda nombre: {"driver": "Network", "host": "127.0.0.1", "port": "9100"})
    monkeypatch.setattr(ch.PrinterErrorDetector, "detect_and_publish_error",
                        classmethod(lambda cls, **kw: ("X", "x")))
    red.salud = PrinterHealth(publicar=lambda **kw: None)
    monkeypatch.setattr(ch, "get_printer_health", lambda: red.salud)
    return red


def _impresoras_con_problemas(red):
    return [p["impresora"] for p in red.salud.problemas()]


def _ticket(**acciones):
    return dict(acciones or COMANDA, printerName="cocina", jobId="j1")


def test_si_corta_antes_del_primer_byte_el_trabajo_falla_y_se_reintenta(red):
    red.corta_tras = 0

    with pytest.raises(Exception) as error:
        ch._spooler_print_fn(_ticket())

    assert not isinstance(error.value, ch.PermanentJobError)
    assert red.conexiones == [bytearray()], "no salió nada: reintentar no duplica"
    assert _impresoras_con_problemas(red) == ["cocina"]


def test_si_corta_con_parte_del_ticket_impreso_no_se_reintenta_pero_queda_el_problema(red):
    red.corta_tras = 20

    resultado = ch._spooler_print_fn(_ticket())

    assert errores_en_resultado(resultado), "impreso con errores"
    assert red.conexiones[0], "llegó parte del ticket"
    assert _impresoras_con_problemas(red) == ["cocina"]


def test_un_ticket_a_medias_no_borra_el_problema_que_ya_tenia_la_impresora(red):
    red.salud.reportar_falla("cocina", OSError("timed out"))
    red.corta_tras = 20

    ch._spooler_print_fn(_ticket())

    assert _impresoras_con_problemas(red) == ["cocina"]


def test_un_ticket_que_sale_entero_borra_el_problema(red):
    red.salud.reportar_falla("cocina", OSError("timed out"))

    resultado = ch._spooler_print_fn(_ticket())

    assert errores_en_resultado(resultado) == []
    assert _impresoras_con_problemas(red) == []


def test_un_error_de_los_datos_del_ticket_no_es_un_problema_de_la_impresora(red):
    """Un ticket mal armado no se arregla reintentando ni tocando la impresora."""
    resultado = ch._spooler_print_fn(_ticket(printComanda={"comanda": None}))

    assert errores_en_resultado(resultado)
    assert _impresoras_con_problemas(red) == []


def test_la_impresora_queda_como_estaba_despues_de_contar_los_bytes(red):
    """Para saber si salió algo se cuenta lo que acepta la impresora; al
    terminar, el driver tiene que quedar con su método de siempre."""
    from escpos import printer

    driver = printer.Network(host="127.0.0.1", port=9100, timeout=1)
    ch.EscPComandos(driver).run(dict(COMANDA))

    assert "_raw" not in vars(driver)
