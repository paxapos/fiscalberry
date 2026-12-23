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


def test_una_impresora_bluetooth_sin_permiso_tiene_su_aviso_con_el_nombre():
    """Si dijeron que no al permiso, la impresora no imprime y nada en la
    pantalla decía por qué ni dónde arreglarlo."""
    aviso = salud_en_pantalla.aviso_para(SANO, impresora_sin_bluetooth="Cocina")

    assert aviso.problema == salud_en_pantalla.BLUETOOTH
    assert "Bluetooth" in aviso.mensaje and "«Cocina»" in aviso.mensaje
    assert "Dispositivos cercanos" in aviso.mensaje
    assert 0 < len(aviso.boton) <= 22


def test_el_aviso_de_bluetooth_va_despues_de_la_bateria_restringida_y_antes_del_resto():
    """Con la batería restringida no imprime ninguna; sin el permiso, esa sí
    o sí no imprime; lo demás es lo que puede pasar con la app cerrada."""
    todo_mal = {"sin_restriccion_de_bateria": False, "segundo_plano_restringido": True,
                "notificaciones": False, "arranque_rechazado": {"ts": 1.0}}

    assert salud_en_pantalla.aviso_para(
        todo_mal, impresora_sin_bluetooth="Cocina").problema == salud.SEGUNDO_PLANO
    sin_el_peor = {**todo_mal, "segundo_plano_restringido": False}
    assert salud_en_pantalla.aviso_para(
        sin_el_peor, impresora_sin_bluetooth="Cocina").problema == salud_en_pantalla.BLUETOOTH


def test_cada_aviso_sabe_que_pantalla_de_android_lo_arregla():
    """El permiso de Bluetooth se da en los datos de la app, la misma pantalla
    que arregla la batería restringida."""
    assert salud_en_pantalla.ajuste_de(salud_en_pantalla.BLUETOOTH) == salud.SEGUNDO_PLANO
    for problema in (salud.SEGUNDO_PLANO, salud.BATERIA, salud.ARRANQUE_RECHAZADO,
                     salud.NOTIFICACIONES):
        assert salud_en_pantalla.ajuste_de(problema) == problema


def test_un_problema_que_la_pantalla_no_conoce_no_rompe():

    assert salud_en_pantalla.aviso_de(["algo_nuevo"]) == salud_en_pantalla.SIN_AVISO
    assert salud_en_pantalla.aviso_de(["algo_nuevo", salud.BATERIA]).problema == salud.BATERIA


# ---------------------------------------------------------------------------
# Permisos: una sola vez
# ---------------------------------------------------------------------------

class Android:
    """Lo que la pantalla usa de `fiscalberry.android.permissions`."""

    def __init__(self, faltan):
        self.faltan = list(faltan)
        self.dialogos = 0
        self.falla = False
        self._al_contestar = None

    def verificar(self):
        return {"all_granted": not self.faltan, "missing": list(self.faltan)}

    def pedir(self, al_contestar):
        if self.falla:
            al_contestar(False)
            return False
        if not self.faltan:
            al_contestar(True)
            return True
        self.dialogos += 1
        self._al_contestar = al_contestar
        return True

    def contestar(self):
        self._al_contestar(not self.faltan)


BLUETOOTH = "android.permission.BLUETOOTH_CONNECT"
AVISOS = "android.permission.POST_NOTIFICATIONS"


class Arranques:
    """Lo que hace la app con los permisos cada vez que se abre."""

    def __init__(self, android, ruta):
        self.android = android
        self.ruta = str(ruta)
        self.contestados = 0

    def abrir_la_app(self):
        """Devuelve los permisos por los que se abrió el diálogo."""
        faltan = permisos_android.sin_pedir(self.android.verificar, self.ruta)
        if faltan:
            permisos_android.pedir(lambda: self._contestaron(faltan), self.android.pedir)
        return faltan

    def _contestaron(self, permisos):
        self.contestados += 1
        permisos_android.anotar(permisos, self.ruta)


@pytest.fixture
def arranques(tmp_path):
    return Arranques(Android([BLUETOOTH, AVISOS]), tmp_path / "p.json")


def test_la_primera_vez_pide_los_permisos_que_faltan(arranques):
    assert arranques.abrir_la_app() == [BLUETOOTH, AVISOS]
    assert arranques.android.dialogos == 1


def test_una_vez_contestado_no_vuelve_a_preguntar_en_cada_arranque(arranques):
    """El usuario dijo que no: el diálogo no puede volver cada vez que abre la app."""
    arranques.abrir_la_app()
    arranques.android.contestar()

    assert arranques.abrir_la_app() == []
    assert arranques.abrir_la_app() == []
    assert arranques.android.dialogos == 1


def test_si_la_app_se_cerro_con_el_dialogo_abierto_se_vuelve_a_preguntar(arranques):
    """Nadie contestó nada: antes quedaba anotado como pedido apenas se abría
    el diálogo, y el Bluetooth no se volvía a pedir nunca."""
    arranques.abrir_la_app()

    assert arranques.abrir_la_app() == [BLUETOOTH, AVISOS]
    assert arranques.android.dialogos == 2


def test_un_permiso_nuevo_si_se_pide(arranques):
    """Android se actualizó (o la app) y ahora hace falta uno que nunca se pidió."""
    arranques.android.faltan = [BLUETOOTH]
    arranques.abrir_la_app()
    arranques.android.contestar()

    arranques.android.faltan = [BLUETOOTH, AVISOS]

    assert arranques.abrir_la_app() == [AVISOS]
    arranques.android.contestar()
    assert arranques.abrir_la_app() == []
    assert arranques.android.dialogos == 2


def test_sin_permisos_faltantes_no_pide_nada(arranques):
    arranques.android.faltan = []

    assert arranques.abrir_la_app() == []
    assert arranques.android.dialogos == 0


def test_si_no_se_pudo_hacer_el_pedido_se_reintenta_en_el_proximo_arranque(arranques):
    """`request_all_permissions` avisa también cuando falla: ahí nadie contestó."""
    arranques.android.falla = True

    arranques.abrir_la_app()

    assert arranques.contestados == 0
    arranques.android.falla = False
    assert arranques.abrir_la_app() == [BLUETOOTH, AVISOS]
    assert arranques.android.dialogos == 1


def test_si_al_pedir_ya_no_faltaba_nada_no_se_da_por_contestado(arranques):
    """Los dieron desde los ajustes entre la consulta y el pedido."""
    faltan = permisos_android.sin_pedir(arranques.android.verificar, arranques.ruta)
    arranques.android.faltan = []
    contestados = []

    permisos_android.pedir(lambda: contestados.append(faltan), arranques.android.pedir)

    assert contestados == []


def test_una_marca_ilegible_no_impide_pedir(arranques):
    with open(arranques.ruta, "w") as marca:
        marca.write("{no es json")
    arranques.android.faltan = [BLUETOOTH]

    assert arranques.abrir_la_app() == [BLUETOOTH]
    arranques.android.contestar()
    with open(arranques.ruta) as marca:
        assert json.load(marca) == [BLUETOOTH]


# ---------------------------------------------------------------------------
# Una impresora Bluetooth sin el permiso para conectarse
# ---------------------------------------------------------------------------

IMPRESORAS = {
    "SERVIDOR": {"uuid": "x"},
    "Paxaprinter": {"tenant": "pizzeria"},
    "Barra": {"driver": "Network", "host": "10.0.0.5"},
    "Cocina": {"driver": "bluetooth", "mac_address": "00:11:22:AA:BB:CC"},
}


def _bluetooth_sin_permiso(faltan, secciones=IMPRESORAS):
    return permisos_android.impresora_bluetooth_sin_permiso(
        Android(faltan).verificar, lambda: secciones)


def test_con_una_impresora_bluetooth_y_sin_el_permiso_dice_cual():
    assert _bluetooth_sin_permiso([BLUETOOTH, AVISOS]) == "Cocina"


def test_con_el_permiso_dado_no_hay_nada_que_avisar():
    assert _bluetooth_sin_permiso([AVISOS]) == ""


def test_sin_impresoras_bluetooth_el_permiso_no_importa_y_ni_se_consulta():
    sin_bluetooth = {k: v for k, v in IMPRESORAS.items() if k != "Cocina"}

    def verificar():
        raise AssertionError("no hace falta preguntarle a Android")

    assert permisos_android.impresora_bluetooth_sin_permiso(
        verificar, lambda: sin_bluetooth) == ""
