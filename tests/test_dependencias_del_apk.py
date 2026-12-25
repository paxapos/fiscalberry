# coding=utf-8
"""
Lo que va adentro de cada APK: la lista `requirements` de los buildozer*.spec.

python-for-android instala con `pip install --no-deps`: lo que no está escrito
en esa lista no entra, aunque una biblioteca lo pida. Una dependencia nueva de
una biblioteca no rompe el build ni los tests de PC (ahí pip sí la trae): el
APK compila y el servicio se cae al arrancar. Así salieron v3.6.8, v3.6.9 y
v3.7.0, sin el typing-extensions que bidict empezó a pedir.
"""

import configparser
import os
import re
from importlib import metadata

import pytest
from packaging.requirements import Requirement

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# El Python que compila cada versión de python-for-android (p4a.branch).
PYTHON_DE_P4A = {"v2024.01.21": "3.11", "v2026.05.09": "3.14"}

# requests detecta la codificación con charset_normalizer o con chardet: el APK
# lleva chardet, que se consigue en Python puro.
CUBIERTAS_POR_OTRA = {("requests", "charset-normalizer"): "chardet"}

# kivy se compila con su receta, y lo que pide por pip (docutils, pygments,
# kivy-garden) es para widgets que la app no usa.
CON_RECETA_PROPIA = {"kivy"}

SPECS = ["buildozer.spec", "buildozer.ui.android.spec", "buildozer.cli.android.spec",
         "buildozer.play.android.spec"]


def _nombre(texto):
    return re.sub(r"[-_.]+", "-", texto).lower()


def _app(spec):
    parser = configparser.RawConfigParser(strict=False, inline_comment_prefixes=("#",))
    parser.read(os.path.join(RAIZ, spec), encoding="utf-8")
    return dict(parser["app"])


def _faltantes(requerimientos, python):
    """[(biblioteca, lo que pide y no está)] según los metadatos de lo instalado
    en este entorno, evaluados como si fuera el Python del APK."""
    entorno = {"python_version": python, "python_full_version": python + ".5",
               "sys_platform": "linux", "platform_system": "Linux", "os_name": "posix",
               "implementation_name": "cpython", "platform_python_implementation": "CPython"}
    en_el_apk = {_nombre(r.name): r for r in requerimientos}
    faltantes = []
    for nombre, requerimiento in en_el_apk.items():
        if nombre in CON_RECETA_PROPIA:
            continue
        try:
            pedidos = metadata.requires(nombre) or []
        except metadata.PackageNotFoundError:
            continue
        for pedido in map(Requirement, pedidos):
            extras = requerimiento.extras or {""}
            if pedido.marker and not any(
                    pedido.marker.evaluate(dict(entorno, extra=extra)) for extra in extras):
                continue
            falta = _nombre(pedido.name)
            if falta not in en_el_apk and CUBIERTAS_POR_OTRA.get((nombre, falta)) not in en_el_apk:
                faltantes.append((nombre, str(pedido)))
    return faltantes


@pytest.mark.parametrize("spec", SPECS)
def test_el_apk_lleva_todo_lo_que_piden_sus_bibliotecas(spec):
    app = _app(spec)
    requerimientos = [Requirement(r.strip()) for r in app["requirements"].split(",")]

    assert metadata.version("bidict"), "sin las bibliotecas instaladas no hay nada que mirar"
    assert _faltantes(requerimientos, PYTHON_DE_P4A[app["p4a.branch"].strip()]) == []
