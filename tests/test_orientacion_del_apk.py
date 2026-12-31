# coding=utf-8
"""
Ningún APK con pantalla puede exigir una sola orientación.

Con `orientation = portrait`, el manifiesto pide pantalla vertical. En un
equipo de mostrador, que tiene la pantalla horizontal y no la gira, pasa una de
dos cosas:

  - Android le da a la app una franja vertical en el medio de la pantalla; o
  - (equipos con Android modificado por el fabricante) le da la pantalla
    horizontal igual. Ahí SDL, que es quien arranca Python, descarta la pantalla
    porque no es la que se pidió («Skip .. Surface is not ready.» en logcat) y se
    queda esperando una vertical que no llega nunca: la app queda en el ícono de
    carga para siempre, sin haber arrancado Python y sin dejar nada en el log.

Con las dos orientaciones permitidas el manifiesto no pide ninguna, SDL acepta
la pantalla que haya y la app se acomoda a ella.
"""

import configparser
import os

import pytest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Los que abren una pantalla de Kivy (p4a.bootstrap = sdl2).
SPECS_CON_PANTALLA = ["buildozer.spec", "buildozer.ui.android.spec",
                      "buildozer.play.android.spec"]


def _app(spec):
    parser = configparser.RawConfigParser(strict=False, inline_comment_prefixes=("#",))
    parser.read(os.path.join(RAIZ, spec), encoding="utf-8")
    return dict(parser["app"])


def _orientaciones(spec):
    return {valor.strip() for valor in _app(spec).get("orientation", "").split(",")
            if valor.strip()}


@pytest.mark.parametrize("spec", SPECS_CON_PANTALLA)
def test_la_pantalla_puede_ser_vertical_u_horizontal(spec):
    assert {"portrait", "landscape"} <= _orientaciones(spec), (
        f"{spec} exige una sola orientación: en un equipo con la pantalla fija "
        "en la otra, la app queda en el ícono de carga sin arrancar")


@pytest.mark.parametrize("spec", SPECS_CON_PANTALLA)
def test_el_manifiesto_no_fija_la_orientacion_por_otro_lado(spec):
    # `android.manifest.orientation` pisa lo que python-for-android calcula a
    # partir de `orientation`: con eso el manifiesto volvería a pedir una sola.
    assert "android.manifest.orientation" not in _app(spec)


def test_los_specs_con_pantalla_son_los_que_usan_sdl2():
    con_sdl2 = [spec for spec in sorted(os.listdir(RAIZ))
                if spec.startswith("buildozer") and spec.endswith(".spec")
                and _app(spec).get("p4a.bootstrap") == "sdl2"]
    assert con_sdl2 == sorted(SPECS_CON_PANTALLA)
