# coding=utf-8
"""
La salud de Fiscalberry en Android: qué puede estar haciendo el sistema para
cortarle el servicio de impresión.

Tres ajustes del equipo deciden si el servicio sobrevive con la app cerrada, y
ninguno se veía en ningún lado:

- sin el permiso "sin restricciones de batería", Android 12+ no deja volver a
  iniciar el servicio si se cae con la app cerrada;
- con la batería en "Restringido", Android ni siquiera lo deja pasar a primer
  plano, aunque la app esté abierta;
- sin notificaciones no se ve ni la notificación fija ni el aviso de que no se
  está imprimiendo.

Además, cuando Android rechaza un arranque el Java deja anotado el rechazo
(arranque_rechazado.json): también es parte de la salud.

Lo usan los dos procesos: el servicio lo publica en su estado y lo deja en el
log; la pantalla lo consulta y abre el ajuste que corresponde.

Android se reemplaza por dobles.
"""

import json
import os
import sys
import types

import pytest

from fiscalberry.android import salud

PAQUETE = "com.paxapos.fiscalberry"


class _Bateria:
    def __init__(self, sin_restriccion):
        self._sin_restriccion = sin_restriccion

    def isIgnoringBatteryOptimizations(self, paquete):
        assert paquete == PAQUETE
        return self._sin_restriccion


class _Actividad:
    def __init__(self, restringido):
        self._restringido = restringido

    def isBackgroundRestricted(self):
        if isinstance(self._restringido, Exception):
            raise self._restringido
        return self._restringido


class _Notificaciones:
    def __init__(self, habilitadas):
        self._habilitadas = habilitadas

    def areNotificationsEnabled(self):
        return self._habilitadas


class _Contexto:
    def __init__(self, bateria=True, restringido=False, notificaciones=True):
        self._servicios = {
            "power": _Bateria(bateria),
            "activity": _Actividad(restringido),
            "notification": _Notificaciones(notificaciones),
        }
        self.abiertos = []
        self.rechaza = set()

    def getPackageName(self):
        return PAQUETE

    def getSystemService(self, nombre):
        return self._servicios[nombre]

    def startActivity(self, pedido):
        if pedido.accion in self.rechaza:
            raise RuntimeError("ActivityNotFoundException")
        self.abiertos.append(pedido)


class _Intent:
    def __init__(self, accion):
        self.accion = accion
        self.datos = None
        self.extras = {}

    def setData(self, datos):
        self.datos = datos

    def putExtra(self, clave, valor):
        self.extras[clave] = valor


class _Uri:
    @staticmethod
    def parse(texto):
        return texto


@pytest.fixture
def android(monkeypatch, tmp_path):
    """Un Android de mentira. `android.contexto` se puede cambiar en cada test."""
    equipo = types.SimpleNamespace(contexto=_Contexto(), api=36, carpeta=tmp_path)

    class Version:
        pass

    def autoclass(nombre):
        Version.SDK_INT = equipo.api
        return {
            "android.os.Build$VERSION": Version,
            "android.content.Intent": _Intent,
            "android.net.Uri": _Uri,
        }[nombre]

    jnius = types.ModuleType("jnius")
    jnius.autoclass = autoclass
    monkeypatch.setitem(sys.modules, "jnius", jnius)
    monkeypatch.setattr(salud, "get_android_context", lambda: equipo.contexto)
    monkeypatch.setattr(salud, "_carpeta_de_config", lambda: str(tmp_path))
    return equipo


def _anotar_rechazo(carpeta, **datos):
    rechazo = {"ts": 1797984000.123, "origen": "vigia",
               "motivo": "ForegroundServiceStartNotAllowedException: no permitido"}
    rechazo.update(datos)
    (carpeta / salud.ARCHIVO_DE_RECHAZO).write_text(json.dumps(rechazo), encoding="utf-8")
    return rechazo


# ---------------------------------------------------------------------------
# leer_salud
# ---------------------------------------------------------------------------

def test_fuera_de_android_no_se_sabe_nada_y_no_rompe(monkeypatch, tmp_path):
    monkeypatch.setattr(salud, "_carpeta_de_config", lambda: str(tmp_path))

    assert salud.leer_salud() == {
        "sin_restriccion_de_bateria": None,
        "segundo_plano_restringido": None,
        "notificaciones": None,
        "arranque_rechazado": None,
    }


def test_un_equipo_bien_configurado(android):
    assert salud.leer_salud() == {
        "sin_restriccion_de_bateria": True,
        "segundo_plano_restringido": False,
        "notificaciones": True,
        "arranque_rechazado": None,
    }
    assert salud.problemas(salud.leer_salud()) == []


def test_lee_lo_que_dice_android(android):
    android.contexto = _Contexto(bateria=False, restringido=True, notificaciones=False)

    leida = salud.leer_salud()

    assert leida["sin_restriccion_de_bateria"] is False
    assert leida["segundo_plano_restringido"] is True
    assert leida["notificaciones"] is False


@pytest.mark.parametrize("api", [24, 26, 27])
def test_antes_de_android_9_no_existe_la_restriccion_de_segundo_plano(android, api):
    """isBackgroundRestricted es de API 28: antes no se pregunta, y la
    respuesta es que no está restringido."""
    android.api = api
    android.contexto = _Contexto(restringido=AttributeError("no existe en esta versión"))

    assert salud.leer_salud()["segundo_plano_restringido"] is False


def test_una_consulta_que_falla_queda_sin_dato_y_las_demas_se_leen(android):
    android.contexto = _Contexto(bateria=False, restringido=RuntimeError("jni"))

    leida = salud.leer_salud()

    assert leida["segundo_plano_restringido"] is None
    assert leida["sin_restriccion_de_bateria"] is False
    assert leida["notificaciones"] is True


def test_si_no_se_puede_obtener_el_contexto_tampoco_rompe(android, monkeypatch):
    def sin_contexto():
        raise RuntimeError("jni")

    monkeypatch.setattr(salud, "get_android_context", sin_contexto)

    assert salud.leer_salud()["sin_restriccion_de_bateria"] is None


def test_el_arranque_rechazado_es_lo_que_anoto_el_java(android):
    rechazo = _anotar_rechazo(android.carpeta)

    assert salud.leer_salud()["arranque_rechazado"] == rechazo


@pytest.mark.parametrize("contenido", ["", "{no es json", "[1, 2]", '"texto"'])
def test_un_archivo_de_rechazo_roto_no_cuenta(android, contenido):
    (android.carpeta / salud.ARCHIVO_DE_RECHAZO).write_text(contenido, encoding="utf-8")

    assert salud.leer_salud()["arranque_rechazado"] is None


def test_se_puede_escribir_en_el_archivo_de_estado(android):
    """El servicio la publica tal cual con agregar_al_estado('salud', ...)."""
    _anotar_rechazo(android.carpeta)

    assert json.loads(json.dumps(salud.leer_salud())) == salud.leer_salud()


def test_borrar_el_rechazo_lo_saca_de_la_salud(android):
    _anotar_rechazo(android.carpeta)

    salud.borrar_arranque_rechazado()

    assert salud.leer_salud()["arranque_rechazado"] is None
    assert not (android.carpeta / salud.ARCHIVO_DE_RECHAZO).exists()


def test_borrar_el_rechazo_cuando_no_hay_no_rompe(android):
    salud.borrar_arranque_rechazado()


def test_el_archivo_de_rechazo_se_llama_igual_que_en_el_java():
    raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(raiz, "android_src", "com", "paxapos", "fiscalberry",
                           "EstadoEnDisco.java"), encoding="utf-8") as fuente:
        java = fuente.read()

    assert 'ARCHIVO_DE_RECHAZO = "%s"' % salud.ARCHIVO_DE_RECHAZO in java


# ---------------------------------------------------------------------------
# problemas
# ---------------------------------------------------------------------------

def test_los_problemas_salen_del_mas_grave_al_menos_grave():
    todo_mal = {
        "sin_restriccion_de_bateria": False,
        "segundo_plano_restringido": True,
        "notificaciones": False,
        "arranque_rechazado": {"ts": 1.0, "origen": "vigia", "motivo": "x"},
    }

    assert salud.problemas(todo_mal) == [
        "segundo_plano", "bateria", "arranque_rechazado", "notificaciones"]
    assert salud.problemas(todo_mal) == [
        salud.SEGUNDO_PLANO, salud.BATERIA, salud.ARRANQUE_RECHAZADO, salud.NOTIFICACIONES]


def test_lo_que_no_se_sabe_nunca_es_un_problema():
    assert salud.problemas({
        "sin_restriccion_de_bateria": None,
        "segundo_plano_restringido": None,
        "notificaciones": None,
        "arranque_rechazado": None,
    }) == []


@pytest.mark.parametrize("leida", [None, {}, "basura", 3])
def test_problemas_tolera_lo_que_venga_del_archivo_de_estado(leida):
    """La pantalla le pasa `estado.get('salud')`, que puede no estar."""
    assert salud.problemas(leida) == []


def test_cada_problema_tiene_su_explicacion_para_el_log():
    for problema in (salud.SEGUNDO_PLANO, salud.BATERIA, salud.ARRANQUE_RECHAZADO,
                     salud.NOTIFICACIONES):
        assert salud.EXPLICACIONES[problema]


# ---------------------------------------------------------------------------
# describir
# ---------------------------------------------------------------------------

def test_la_descripcion_dice_cada_dato_en_una_linea():
    texto = salud.describir({
        "sin_restriccion_de_bateria": False,
        "segundo_plano_restringido": True,
        "notificaciones": None,
        "arranque_rechazado": None,
    })

    assert "\n" not in texto
    assert "sin restricción de batería: no" in texto
    assert "segundo plano restringido: sí" in texto
    assert "notificaciones: sin datos" in texto


def test_la_descripcion_cuenta_el_arranque_rechazado():
    texto = salud.describir({
        "sin_restriccion_de_bateria": True,
        "segundo_plano_restringido": False,
        "notificaciones": True,
        "arranque_rechazado": {"ts": 1797984000.0, "origen": "vigia",
                               "motivo": "ForegroundServiceStartNotAllowedException: no"},
    })

    assert "vigia" in texto
    assert "ForegroundServiceStartNotAllowedException" in texto


def test_la_descripcion_tolera_un_rechazo_con_datos_raros():
    assert "Android rechazó" in salud.describir({"arranque_rechazado": {"ts": "ayer"}})


# ---------------------------------------------------------------------------
# abrir_ajuste
# ---------------------------------------------------------------------------

BATERIA_PEDIR = "android.settings.REQUEST_IGNORE_BATTERY_OPTIMIZATIONS"
BATERIA_LISTA = "android.settings.IGNORE_BATTERY_OPTIMIZATION_SETTINGS"
DETALLES = "android.settings.APPLICATION_DETAILS_SETTINGS"
NOTIFICACIONES = "android.settings.APP_NOTIFICATION_SETTINGS"


def test_la_bateria_se_arregla_con_el_pedido_directo_del_sistema(android):
    android.contexto = _Contexto(bateria=False)

    assert salud.abrir_ajuste(salud.BATERIA) is True

    (pedido,) = android.contexto.abiertos
    assert pedido.accion == BATERIA_PEDIR
    assert pedido.datos == "package:" + PAQUETE


def test_si_el_equipo_no_tiene_el_pedido_directo_abre_la_lista_de_bateria(android):
    android.contexto.rechaza = {BATERIA_PEDIR}

    assert salud.abrir_ajuste(salud.BATERIA) is True

    assert [p.accion for p in android.contexto.abiertos] == [BATERIA_LISTA]


def test_si_tampoco_abre_los_datos_de_la_app(android):
    android.contexto.rechaza = {BATERIA_PEDIR, BATERIA_LISTA}

    assert salud.abrir_ajuste(salud.BATERIA) is True

    (pedido,) = android.contexto.abiertos
    assert pedido.accion == DETALLES
    assert pedido.datos == "package:" + PAQUETE


def test_el_segundo_plano_restringido_se_arregla_en_los_datos_de_la_app(android):
    assert salud.abrir_ajuste(salud.SEGUNDO_PLANO) is True

    (pedido,) = android.contexto.abiertos
    assert pedido.accion == DETALLES
    assert pedido.datos == "package:" + PAQUETE


def test_las_notificaciones_abren_las_notificaciones_de_la_app(android):
    assert salud.abrir_ajuste(salud.NOTIFICACIONES) is True

    (pedido,) = android.contexto.abiertos
    assert pedido.accion == NOTIFICACIONES
    assert pedido.extras == {"android.provider.extra.APP_PACKAGE": PAQUETE}


def test_antes_de_android_8_las_notificaciones_estan_en_los_datos_de_la_app(android):
    """La pantalla de notificaciones de una app es de API 26."""
    android.api = 24

    assert salud.abrir_ajuste(salud.NOTIFICACIONES) is True

    assert [p.accion for p in android.contexto.abiertos] == [DETALLES]


def test_un_arranque_rechazado_sin_permiso_de_bateria_pide_ese_permiso(android):
    """Es la causa en Android 12+: sin ese permiso no se puede volver a
    iniciar el servicio con la app cerrada."""
    android.contexto = _Contexto(bateria=False)

    assert salud.abrir_ajuste(salud.ARRANQUE_RECHAZADO) is True

    assert [p.accion for p in android.contexto.abiertos] == [BATERIA_PEDIR]


def test_un_arranque_rechazado_con_el_permiso_dado_abre_los_datos_de_la_app(android):
    """Pedir de nuevo un permiso que ya está no muestra nada."""
    android.contexto = _Contexto(bateria=True)

    assert salud.abrir_ajuste(salud.ARRANQUE_RECHAZADO) is True

    assert [p.accion for p in android.contexto.abiertos] == [DETALLES]


def test_si_no_se_pudo_abrir_nada_lo_dice(android):
    android.contexto.rechaza = {DETALLES}

    assert salud.abrir_ajuste(salud.SEGUNDO_PLANO) is False


def test_un_problema_desconocido_no_abre_nada(android):
    assert salud.abrir_ajuste("otra-cosa") is False
    assert android.contexto.abiertos == []


def test_fuera_de_android_abrir_un_ajuste_no_rompe():
    assert salud.abrir_ajuste(salud.BATERIA) is False
