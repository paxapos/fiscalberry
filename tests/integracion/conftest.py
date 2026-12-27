# coding=utf-8
"""
Soporte de las pruebas de integración: el banco con los servidores de verdad,
las mediciones que quedan al final de la corrida y, cuando un caso falla, lo
último que dijo cada proceso.
"""

import os
import shutil
import sys
import tempfile

import pytest

_RAIZ = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(_RAIZ, "build_tools"))

from servidores_de_prueba.banco import Banco, esperar  # noqa: E402

# Lo que tardó cada cosa, en segundos: {caso: {medida: segundos}}.
MEDICIONES = {}
# Si está definida, el banco trabaja ahí y no se borra al terminar (para
# guardar los logs de una corrida de CI que falló).
VARIABLE_DE_CARPETA = "FISCALBERRY_CARPETA_DE_INTEGRACION"


@pytest.fixture(scope="module")
def banco():
    carpeta_pedida = os.environ.get(VARIABLE_DE_CARPETA)
    # Corta a propósito: al lado del config.ini va un socket Unix, y su ruta
    # no puede pasar de 108 caracteres.
    carpeta = carpeta_pedida or tempfile.mkdtemp(prefix="fb-int-")
    banco = Banco(carpeta)
    try:
        banco.levantar()
        banco.equipo.levantar()
        # Lo que tardó en quedar conectado a todo desde que arrancó el proceso.
        banco.arranque = esperar(banco.equipo.conectado, 60)
        yield banco
    finally:
        banco.detener()
        if not carpeta_pedida:
            shutil.rmtree(carpeta, ignore_errors=True)


@pytest.fixture
def medir(request):
    """`medir(nombre, segundos)` deja una medición del caso para el resumen final."""
    def anotar(nombre, segundos):
        MEDICIONES.setdefault(request.node.name, {})[nombre] = round(segundos, 1)
        return segundos
    return anotar


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    resultado = yield
    informe = resultado.get_result()
    banco = getattr(item, "funcargs", {}).get("banco")
    if informe.failed and banco is not None:
        informe.sections.append(("procesos del banco de pruebas", banco.informe()))


def pytest_terminal_summary(terminalreporter):
    if not MEDICIONES:
        return
    terminalreporter.section("mediciones de conexión (segundos)")
    for caso, medidas in MEDICIONES.items():
        terminalreporter.write_line(caso)
        for nombre, segundos in medidas.items():
            terminalreporter.write_line(f"    {nombre}: {segundos}")
