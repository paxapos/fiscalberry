# coding=utf-8
"""
La política de privacidad se abre desde la app. Google Play la exige adentro,
además de en la ficha, y rechaza la que no la tenga. Tiene que verse también sin
vincular el equipo: es la primera pantalla que abre quien revisa la app.
"""

import types

import pytest

from test_boton_servicio_android import _acomodar, _botones, pantalla_principal  # noqa: F401
from test_pantallas_en_telefono import _se_ve, vinculacion  # noqa: F401

DIRECCION = "https://www.paxapos.com/privacy"
TEXTO = "Política de privacidad"


@pytest.mark.parametrize("cual", ["vinculacion", "pantalla_principal"])
def test_el_enlace_esta_en_la_pantalla_y_abre_la_pagina(cual, request, monkeypatch):
    from fiscalberry.ui import fiscalberry_app

    app, pantalla = request.getfixturevalue(cual)
    abiertas = []
    monkeypatch.setattr(fiscalberry_app, "abrir_url", lambda url: abiertas.append(url) or True)
    type(app).abrir_politica_de_privacidad = (
        fiscalberry_app.FiscalberryApp.abrir_politica_de_privacidad)
    _acomodar(pantalla)

    enlace = _botones(pantalla)[TEXTO]
    assert _se_ve(enlace, pantalla)
    enlace.dispatch("on_press")

    assert abiertas == [DIRECCION]
    assert enlace.text == TEXTO


def test_sin_navegador_se_ve_la_direccion(monkeypatch):
    pytest.importorskip("kivy")
    from fiscalberry.ui import fiscalberry_app

    monkeypatch.setattr(fiscalberry_app, "abrir_url", lambda url: False)
    enlace = types.SimpleNamespace(text=TEXTO)

    fiscalberry_app.FiscalberryApp.abrir_politica_de_privacidad(None, enlace)

    assert enlace.text == DIRECCION


def test_en_android_un_error_al_abrir_no_rompe_la_pantalla(monkeypatch):
    from fiscalberry.ui import enlaces

    def sin_navegador(url):
        raise RuntimeError("ActivityNotFoundException")

    monkeypatch.setattr(enlaces, "is_android", lambda: True)
    monkeypatch.setattr(enlaces, "_abrir_en_android", sin_navegador)

    assert enlaces.abrir_url(DIRECCION) is False
