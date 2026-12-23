# coding=utf-8
"""
Lo que la pantalla le dice a quien está en la caja cuando Android puede
cortarle la impresión, y cuándo le pide permisos.

Antes, al abrir la app se encimaban dos diálogos del sistema (el de batería y
el de permisos) en cada arranque, sin ninguna explicación y antes de vincular
el equipo. Si alguien los cerraba, en la pantalla no quedaba nada que dijera
que Android iba a frenar la impresión con la app cerrada.
"""

import json

import pytest

from fiscalberry.android import salud
from fiscalberry.ui import permisos_android, salud_en_pantalla

SANO = {"sin_restriccion_de_bateria": True, "segundo_plano_restringido": False,
        "notificaciones": True, "arranque_rechazado": None}


def test_con_el_equipo_sano_no_hay_aviso():
    assert salud_en_pantalla.aviso_para(SANO) == salud_en_pantalla.SIN_AVISO
    assert salud_en_pantalla.SIN_AVISO.problema == ""


def test_lo_que_no_se_sabe_no_se_muestra_como_problema():
    desconocido = dict.fromkeys(SANO)

    assert salud_en_pantalla.aviso_para(desconocido) == salud_en_pantalla.SIN_AVISO
    assert salud_en_pantalla.aviso_para(None) == salud_en_pantalla.SIN_AVISO


@pytest.mark.parametrize("cambio, problema", [
    ({"segundo_plano_restringido": True}, salud.SEGUNDO_PLANO),
    ({"sin_restriccion_de_bateria": False}, salud.BATERIA),
    ({"arranque_rechazado": {"ts": 1.0, "origen": "vigia", "motivo": "x"}},
     salud.ARRANQUE_RECHAZADO),
    ({"notificaciones": False}, salud.NOTIFICACIONES),
])
def test_cada_problema_tiene_una_frase_y_un_boton(cambio, problema):
    aviso = salud_en_pantalla.aviso_para({**SANO, **cambio})

    assert aviso.problema == problema
    assert len(aviso.mensaje) > 30 and aviso.mensaje.endswith(".")
    assert 0 < len(aviso.boton) <= 22


def test_con_varios_problemas_se_muestra_el_mas_grave():
    todo_mal = {"sin_restriccion_de_bateria": False, "segundo_plano_restringido": True,
                "notificaciones": False, "arranque_rechazado": {"ts": 1.0}}

    assert salud_en_pantalla.aviso_para(todo_mal).problema == salud.SEGUNDO_PLANO
    sin_el_peor = {**todo_mal, "segundo_plano_restringido": False}
    assert salud_en_pantalla.aviso_para(sin_el_peor).problema == salud.BATERIA


def test_el_aviso_de_bateria_explica_para_que_es_antes_de_pedir_nada():
    """Google Play pide que el usuario sepa por qué antes del diálogo del sistema."""
    aviso = salud_en_pantalla.aviso_para({**SANO, "sin_restriccion_de_bateria": False})

    assert "batería" in aviso.mensaje
    assert "imprim" in aviso.mensaje or "comandas" in aviso.mensaje


def test_los_textos_son_para_la_caja_no_para_un_programador():
    jerga = ("doze", "foreground", "background", "servicio en primer plano", "api ",
             "optimización", "comercio", "mqtt", "socket")
    for problema in salud_en_pantalla.TEXTOS:
        mensaje, boton = salud_en_pantalla.TEXTOS[problema]
        texto = (mensaje + " " + boton).lower()
        assert not [p for p in jerga if p in texto], texto


def test_un_problema_que_la_pantalla_no_conoce_no_rompe():

    assert salud_en_pantalla.aviso_de(["algo_nuevo"]) == salud_en_pantalla.SIN_AVISO
    assert salud_en_pantalla.aviso_de(["algo_nuevo", salud.BATERIA]).problema == salud.BATERIA


# ---------------------------------------------------------------------------
# Permisos: una sola vez
# ---------------------------------------------------------------------------

class Android:
    def __init__(self, faltan):
        self.faltan = list(faltan)
        self.pedidos = 0

    def verificar(self):
        return {"all_granted": not self.faltan, "missing": list(self.faltan)}

    def pedir(self):
        self.pedidos += 1
        return True


BLUETOOTH = "android.permission.BLUETOOTH_CONNECT"
AVISOS = "android.permission.POST_NOTIFICATIONS"


def _pedir(android, ruta):
    return permisos_android.pedir_una_vez(android.verificar, android.pedir, str(ruta))


def test_la_primera_vez_pide_los_permisos_que_faltan(tmp_path):
    android = Android([BLUETOOTH, AVISOS])

    assert _pedir(android, tmp_path / "p.json") is True
    assert android.pedidos == 1


def test_si_ya_se_pidieron_no_vuelve_a_preguntar_en_cada_arranque(tmp_path):
    """El usuario dijo que no: el diálogo no puede volver cada vez que abre la app."""
    android = Android([BLUETOOTH])
    ruta = tmp_path / "p.json"
    _pedir(android, ruta)

    assert _pedir(android, ruta) is False
    assert _pedir(android, ruta) is False
    assert android.pedidos == 1


def test_un_permiso_nuevo_si_se_pide(tmp_path):
    """Android se actualizó (o la app) y ahora hace falta uno que nunca se pidió."""
    android = Android([BLUETOOTH])
    ruta = tmp_path / "p.json"
    _pedir(android, ruta)

    android.faltan = [BLUETOOTH, AVISOS]

    assert _pedir(android, ruta) is True
    assert android.pedidos == 2
    assert _pedir(android, ruta) is False


def test_sin_permisos_faltantes_no_pide_nada(tmp_path):
    android = Android([])

    assert _pedir(android, tmp_path / "p.json") is False
    assert android.pedidos == 0


def test_si_no_se_pudo_hacer_el_pedido_se_reintenta_en_el_proximo_arranque(tmp_path):
    android = Android([BLUETOOTH])
    ruta = tmp_path / "p.json"
    android.pedir = lambda: False

    assert _pedir(android, ruta) is False

    android.pedir = Android.pedir.__get__(android)
    assert _pedir(android, ruta) is True


def test_una_marca_ilegible_no_impide_pedir(tmp_path):
    ruta = tmp_path / "p.json"
    ruta.write_text("{no es json")
    android = Android([BLUETOOTH])

    assert _pedir(android, ruta) is True
    assert json.loads(ruta.read_text()) == [BLUETOOTH]
