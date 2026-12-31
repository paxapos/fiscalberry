# coding=utf-8
"""
En Android la pantalla gira como el resto del equipo (ui/giro_de_pantalla.py).

Lo crítico: que pida FULL_USER y no deje el FULL_SENSOR de SDL 2.28, y que nunca
lance, porque corre al abrir la pantalla.
"""

import logging
import os

from fiscalberry.ui import giro_de_pantalla

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# android.content.pm.ActivityInfo
FULL_SENSOR = 10
FULL_USER = 13


class Actividad:
    def __init__(self, pedida):
        self.pedida = pedida
        self.pedidos = []

    def getRequestedOrientation(self):
        return self.pedida

    def setRequestedOrientation(self, orientacion):
        self.pedidos.append(orientacion)
        self.pedida = orientacion


def test_pide_la_orientacion_del_equipo_en_lugar_de_la_del_sensor(caplog):
    actividad = Actividad(FULL_SENSOR)

    with caplog.at_level(logging.INFO):
        assert giro_de_pantalla.girar_como_el_equipo(lambda: actividad) is True

    assert actividad.pedidos == [FULL_USER]
    assert giro_de_pantalla.GIRA_COMO_EL_EQUIPO in caplog.text


def test_si_ya_la_pide_no_la_vuelve_a_pedir(caplog):
    """La variante de Google Play: su SDL ya pide FULL_USER."""
    actividad = Actividad(FULL_USER)

    with caplog.at_level(logging.INFO):
        assert giro_de_pantalla.girar_como_el_equipo(lambda: actividad) is True

    assert actividad.pedidos == []
    # La prueba en el emulador busca esta frase con las dos variantes.
    assert giro_de_pantalla.GIRA_COMO_EL_EQUIPO in caplog.text


def test_en_escritorio_no_hace_nada():
    assert giro_de_pantalla.girar_como_el_equipo() is False


def test_sin_actividad_no_hace_nada():
    assert giro_de_pantalla.girar_como_el_equipo(lambda: None) is False


def test_no_lanza_si_android_falla(caplog):
    class ActividadRota:
        def getRequestedOrientation(self):
            raise RuntimeError("jnius roto")

    with caplog.at_level(logging.WARNING):
        assert giro_de_pantalla.girar_como_el_equipo(ActividadRota) is False

    assert "jnius roto" in caplog.text
    assert giro_de_pantalla.GIRA_COMO_EL_EQUIPO not in caplog.text


def test_la_pantalla_lo_pide_al_abrir_en_android():
    """Con la ventana ya creada (on_start): antes, SDL pisaría el pedido."""
    with open(os.path.join(RAIZ, "src", "fiscalberry", "ui", "fiscalberry_app.py"),
              encoding="utf-8") as archivo:
        codigo = archivo.read()
    on_start = codigo.split("    def on_start(self):")[1].split("\n    def ")[0]

    assert "giro_de_pantalla.girar_como_el_equipo()" in on_start
