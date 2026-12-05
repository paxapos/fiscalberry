# coding=utf-8
"""
En Android la pantalla no toma el candado de "una sola instancia".

En la PC, abrir Fiscalberry dos veces levantaba dos servidores de impresión con
el mismo client id MQTT; por eso hay un candado: el segundo que arranca avisa
al primero y termina.

En Android Fiscalberry SIEMPRE son dos procesos: la pantalla y el servicio de
impresión. La pantalla entra por el mismo `desktop/main.py` que la GUI de la PC
y tomaba el candado al arrancar. Lo que se vio en el emulador (Android 11):

- Con la app abierta, el servicio no podía arrancar: "Ya hay otro Fiscalberry
  corriendo en esta maquina", y reintentaba cada vez más espaciado, hasta cada
  5 minutos. Mientras la pantalla estuviera abierta no se imprimía nada.
- Y al revés: si el servicio ya estaba corriendo (arranca solo al prender el
  equipo), la pantalla no conseguía el candado y la app se cerraba al abrirla.

En Android el que imprime es el servicio, y Android ya garantiza que hay uno
solo. El candado es del que imprime: lo toma el servicio (ServiceController), y
la pantalla no.
"""

import sys
import types

import pytest

from fiscalberry.common import single_instance
from fiscalberry.desktop import main as gui_main

from test_arranque_gui import _con_candado, arranque  # noqa: F401


@pytest.fixture
def android(monkeypatch):
    """Lo que python-for-android le deja en el entorno a la pantalla."""
    monkeypatch.setenv("ANDROID_ARGUMENT", "/data/user/0/com.paxapos.fiscalberry/files/app")
    monkeypatch.setattr(gui_main.sys, "argv", ["main.pyc"])


@pytest.fixture
def app(arranque, monkeypatch):  # noqa: F811
    """La app de Kivy, de mentira: anota que arrancó."""
    class AppFalsa:
        start_minimized = None

        def mostrar_ventana(self):
            pass

        def run(self):
            arranque.orden.append("run")

    modulo = types.ModuleType("fiscalberry.ui.fiscalberry_app")
    modulo.FiscalberryApp = AppFalsa
    monkeypatch.setitem(sys.modules, "fiscalberry.ui.fiscalberry_app", modulo)
    return AppFalsa


def test_la_pantalla_abre_aunque_el_servicio_ya_tenga_el_candado(
        arranque, app, android, monkeypatch):  # noqa: F811
    """El servicio arrancó solo al prender el equipo; después alguien abre la app."""
    _con_candado(monkeypatch, arranque, False)

    gui_main.main()

    assert "run" in arranque.orden
    assert "aviso" not in arranque.orden


def test_la_pantalla_no_le_saca_el_candado_al_servicio(
        arranque, app, android, monkeypatch):  # noqa: F811
    """La app se abre primero: el servicio, que arranca después, tiene que poder
    tomar el candado."""
    _con_candado(monkeypatch, arranque, True)

    gui_main.main()

    assert arranque.orden == ["on_process_start", "run"]


def test_el_candado_de_verdad_queda_libre_para_el_servicio(
        arranque, app, android, monkeypatch, tmp_path):  # noqa: F811
    """Sin simular el candado: después de arrancar la pantalla, otro proceso (el
    del servicio) lo puede tomar."""
    import subprocess

    candado = tmp_path / "fiscalberry.lock"
    monkeypatch.setattr(single_instance, "_lock_file_path", lambda: str(candado))
    monkeypatch.setattr(single_instance, "_lock_file", None)

    gui_main.main()

    otro_proceso = subprocess.run(
        [sys.executable, "-c",
         "import fcntl, sys; f = open(sys.argv[1], 'w'); "
         "fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)", str(candado)],
        capture_output=True, text=True)
    assert otro_proceso.returncode == 0, otro_proceso.stderr


def test_en_la_pc_la_segunda_instancia_sigue_sin_abrir(arranque, app, monkeypatch):  # noqa: F811
    monkeypatch.delenv("ANDROID_ARGUMENT", raising=False)
    monkeypatch.delenv("ANDROID_APP_PATH", raising=False)
    monkeypatch.setattr(gui_main.sys, "argv", ["fiscalberry-gui.exe"])
    _con_candado(monkeypatch, arranque, False)

    gui_main.main()

    assert arranque.orden == ["candado", "aviso"]
