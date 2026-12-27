# coding=utf-8
"""
Regresión: un trabajo que falla no puede darse por impreso.

Visto en un dispositivo real:

    Spooler: job remito-463-c0-55ccf67b encolado (impresora=comandera)
    ERROR Printer not found in configuration: 'comandera'
    Spooler: job remito-463-c0-55ccf67b impreso OK      <-- mentira

runTraductor no siempre lanza: ante "impresora no encontrada" o config inválida
DEVUELVE {"error": ...}. El spooler solo entiende excepciones, así que marcaba
el trabajo como impreso y lo descartaba: el ticket se perdía en silencio y no se
reintentaba ni después de configurar la impresora. En un POS eso es una comanda
que nunca sale y nadie se entera.
"""

import pytest

from fiscalberry.common import ComandosHandler as ch


@pytest.fixture
def salud(monkeypatch):
    """Anota qué se dijo de cada impresora, en vez del registro real."""

    class SaludAnotada:
        def __init__(self):
            self.fallos = []
            self.exitos = []

        def reportar_falla(self, nombre, _exc):
            self.fallos.append(nombre)

        def reportar_ok(self, nombre):
            self.exitos.append(nombre)

    anotada = SaludAnotada()
    monkeypatch.setattr(ch, "get_printer_health", lambda: anotada)
    return anotada


def test_impresora_no_encontrada_es_un_fallo(monkeypatch, salud):
    monkeypatch.setattr(
        ch, "runTraductor", lambda *a, **k: {"error": "Impresora no encontrada: comandera"}
    )

    with pytest.raises(ch.PrintJobError, match="comandera"):
        ch._spooler_print_fn({"printerName": "comandera"})

    assert salud.fallos == ["comandera"], "debe contar como fallo de esa impresora"
    assert salud.exitos == []


def test_error_de_configuracion_es_un_fallo(monkeypatch, salud):
    monkeypatch.setattr(
        ch, "runTraductor", lambda *a, **k: {"error": "Error de configuración: falta host"}
    )

    with pytest.raises(ch.PrintJobError):
        ch._spooler_print_fn({"printerName": "cocina"})


def test_impresion_exitosa_sigue_siendo_exito(monkeypatch, salud):
    monkeypatch.setattr(
        ch, "runTraductor", lambda *a, **k: {"message": "Impresión exitosa", "result": "ok"}
    )

    resultado = ch._spooler_print_fn({"printerName": "cocina"})

    assert resultado["message"] == "Impresión exitosa"
    assert salud.exitos == ["cocina"]
    assert salud.fallos == []


def test_error_vacio_no_se_confunde_con_error(monkeypatch, salud):
    """Un 'error' vacío o None no debe hacer fallar un trabajo que salió bien."""
    monkeypatch.setattr(ch, "runTraductor", lambda *a, **k: {"error": "", "result": "ok"})

    ch._spooler_print_fn({"printerName": "cocina"})

    assert salud.exitos == ["cocina"]
