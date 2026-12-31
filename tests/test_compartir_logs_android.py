# coding=utf-8
"""
En Android, el botón de la pantalla de logs comparte los logs.

El botón decía "Abrir archivo" y abría el log con el programa predeterminado
del sistema. En un teléfono eso no hace nada: se intentaba ejecutar `xdg-open`
(que en Android no existe) y, aunque existiera, el log está en la carpeta
privada de la app, que ninguna otra app puede leer.

Cuando algo no imprime, lo que pide soporte es "mandame los logs". En Android
el botón ahora es "Compartir": abre el "Compartir con..." del sistema con lo
que se ve en pantalla, más la versión de la app y el equipo.

Android se reemplaza por dobles (el módulo `jnius`).
"""

import sys
import types

import pytest

from test_boton_servicio_android import _acomodar, _botones, pantalla_principal  # noqa: F401

LOG = "2026-12-04 22:00:01 INFO Impresora conectada\n2026-12-04 22:00:05 ERROR Sin papel"
# Lo de antes, que en pantalla ya no entra (se ven los últimos 16 KB).
LOG_DE_ANTES = "2026-12-04 21:00:00 INFO Impresora USB conectada: idVendor 0fe6, idProduct 811e"


class _Intent:
    ACTION_SEND = "android.intent.action.SEND"
    EXTRA_SUBJECT = "android.intent.extra.SUBJECT"
    EXTRA_TEXT = "android.intent.extra.TEXT"

    def __init__(self):
        self.accion = None
        self.tipo = None
        self.extras = {}
        self.selector_de = None

    def setAction(self, accion):
        self.accion = accion

    def setType(self, tipo):
        self.tipo = tipo

    def putExtra(self, clave, valor):
        self.extras[clave] = valor

    @staticmethod
    def createChooser(intent, titulo):
        selector = _Intent()
        selector.selector_de = intent
        selector.extras["titulo"] = titulo
        return selector


@pytest.fixture
def android(monkeypatch):
    """Un Android de mentira: guarda lo que la app le pide que abra."""
    abiertos = []

    class Activity:
        def startActivity(self, intent):
            abiertos.append(intent)

    class PythonActivity:
        mActivity = Activity()

    class Build:
        MANUFACTURER = "samsung"
        MODEL = "SM-A125M"

    class Version:
        RELEASE = "12"

    clases = {
        "android.content.Intent": _Intent,
        "java.lang.String": str,
        "org.kivy.android.PythonActivity": PythonActivity,
        "android.os.Build": Build,
        "android.os.Build$VERSION": Version,
    }
    jnius = types.ModuleType("jnius")
    jnius.autoclass = lambda nombre: clases[nombre]
    jnius.cast = lambda _tipo, objeto: objeto
    monkeypatch.setitem(sys.modules, "jnius", jnius)
    return types.SimpleNamespace(abiertos=abiertos, clases=clases, Activity=Activity)


@pytest.fixture
def logs(pantalla_principal, monkeypatch):  # noqa: F811
    """La pantalla de logs real mostrando un log de mentira."""
    from fiscalberry.ui import log_screen

    monkeypatch.setattr(log_screen, "getLogFilePath", lambda: "/data/fiscalberry.log")
    monkeypatch.setattr(
        log_screen, "readLogTail",
        lambda max_bytes=16384, path=None: LOG if max_bytes == 16384 else LOG_DE_ANTES + "\n" + LOG)
    pantalla = log_screen.LogScreen(name="logs")
    pantalla.update_logs(0)
    return pantalla


def _tocar(pantalla, texto):
    _acomodar(pantalla)
    _botones(pantalla)[texto].dispatch("on_press")


def test_en_android_el_boton_abre_el_compartir_con_lo_que_se_ve(logs, android):
    logs.en_android = True

    _tocar(logs, "Compartir")

    assert len(android.abiertos) == 1
    enviado = android.abiertos[0].selector_de
    assert enviado is not None, "tiene que dejar elegir con qué app compartir"
    assert enviado.accion == _Intent.ACTION_SEND
    assert enviado.tipo == "text/plain"
    assert LOG in enviado.extras[_Intent.EXTRA_TEXT]


def test_lo_compartido_dice_la_version_y_el_equipo(logs, android):
    """Lo primero que pregunta soporte: qué versión y en qué equipo."""
    from fiscalberry.version import VERSION

    logs.en_android = True

    _tocar(logs, "Compartir")

    primera_linea = android.abiertos[0].selector_de.extras[_Intent.EXTRA_TEXT].split("\n")[0]
    assert VERSION in primera_linea
    assert "samsung SM-A125M" in primera_linea
    assert "Android 12" in primera_linea


def test_si_no_se_puede_saber_el_equipo_se_comparte_igual(logs, android):
    del android.clases["android.os.Build"]
    logs.en_android = True

    _tocar(logs, "Compartir")

    assert LOG in android.abiertos[0].selector_de.extras[_Intent.EXTRA_TEXT]


def test_si_android_no_puede_compartir_la_app_sigue_y_queda_en_el_log(logs, android,
                                                                     monkeypatch):
    from fiscalberry.ui import log_screen

    def sin_apps(self, intent):
        raise RuntimeError("No Activity found to handle Intent")

    errores = []
    monkeypatch.setattr(android.Activity, "startActivity", sin_apps)
    monkeypatch.setattr(log_screen.logger, "error",
                        lambda mensaje, *args: errores.append(mensaje % args))
    logs.en_android = True

    _tocar(logs, "Compartir")

    assert errores and "No Activity found" in errores[0]


def test_en_la_pc_el_boton_sigue_abriendo_el_archivo(logs, android, monkeypatch):
    from fiscalberry.ui import log_screen

    ordenes = []
    monkeypatch.setattr(log_screen.platform, "system", lambda: "Linux")
    monkeypatch.setattr(log_screen.subprocess, "Popen", lambda orden: ordenes.append(orden))

    _tocar(logs, "Abrir archivo")

    assert ordenes == [["xdg-open", "/data/fiscalberry.log"]]
    assert android.abiertos == []


def test_se_comparte_mas_registro_que_el_que_entra_en_pantalla(logs, android):
    """Lo que hace falta para diagnosticar suele haber pasado un rato antes: al
    abrir la app, o en el primer intento de impresión."""
    logs.en_android = True
    assert LOG_DE_ANTES not in logs.logs

    _tocar(logs, "Compartir")

    enviado = android.abiertos[0].selector_de.extras[_Intent.EXTRA_TEXT]
    assert LOG_DE_ANTES in enviado and LOG in enviado


def test_lo_compartido_entra_en_un_mensaje_y_conserva_lo_ultimo(logs, android, monkeypatch):
    """WhatsApp no acepta mensajes de más de 65.536 caracteres."""
    from fiscalberry.ui import log_screen

    largo = "\n".join("2026-12-04 22:00:00 INFO linea %06d" % n for n in range(4000))
    monkeypatch.setattr(log_screen, "readLogTail", lambda max_bytes=16384, path=None: largo)
    logs.en_android = True

    _tocar(logs, "Compartir")

    enviado = android.abiertos[0].selector_de.extras[_Intent.EXTRA_TEXT]
    assert len(enviado) <= 65000
    assert enviado.endswith("linea 003999")
    assert "linea 000000" not in enviado


def test_si_no_se_puede_leer_mas_registro_se_comparte_lo_que_se_ve(logs, android, monkeypatch):
    from fiscalberry.ui import log_screen

    def falla(max_bytes=16384, path=None):
        raise OSError("disco lleno")

    monkeypatch.setattr(log_screen, "readLogTail", falla)
    logs.en_android = True

    _tocar(logs, "Compartir")

    assert LOG in android.abiertos[0].selector_de.extras[_Intent.EXTRA_TEXT]
