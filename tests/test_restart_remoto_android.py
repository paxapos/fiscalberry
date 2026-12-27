# coding=utf-8
"""
El comando remoto `restart` en Android.

Soporte no tenía cómo destrabar un equipo a distancia: el comando llega al
proceso del servicio, que no tiene GUI ni systemd, y contestaba "no hay quién
vuelva a levantar Fiscalberry". En Android sí hay quién: el bucle del servicio
vuelve a levantar todo apenas el controlador se lo pide.
"""

import sys
import threading

import pytest

pytest.importorskip("paho")
pytest.importorskip("escpos")

import fiscalberry.common.ComandosHandler as CH  # noqa: E402
from fiscalberry.common import service_controller  # noqa: E402


class ControladorFalso:
    """Lo único que el comando necesita del ServiceController."""

    pedidos = []
    hilos = []
    atendido = threading.Event()

    def solicitar_reinicio(self, motivo):
        type(self).pedidos.append(motivo)
        type(self).hilos.append(threading.current_thread())
        type(self).atendido.set()


@pytest.fixture
def en_android(monkeypatch):
    monkeypatch.setenv("ANDROID_ARGUMENT", "/data/app")
    monkeypatch.setattr(CH, "_remote_power_commands_enabled", lambda: True)
    monkeypatch.setattr(CH, "DEMORA_REINICIO_SEG", 0.05)
    ControladorFalso.pedidos, ControladorFalso.hilos = [], []
    ControladorFalso.atendido = threading.Event()
    monkeypatch.setattr(service_controller, "ServiceController", ControladorFalso)
    return ControladorFalso


def test_restart_en_android_le_pide_el_reinicio_al_controlador(en_android):
    resp = CH.ComandosHandler().send_command({"restart": True})

    assert "err" not in resp
    assert resp["rta"]["action"] == "restart"
    assert en_android.atendido.wait(timeout=2.0)
    assert en_android.pedidos == ["comando remoto restart"]


def test_el_reinicio_corre_despues_de_contestar_y_en_otro_hilo(en_android, monkeypatch):
    """El comando llega por el hilo de la conexión que el reinicio va a cortar."""
    monkeypatch.setattr(CH, "DEMORA_REINICIO_SEG", 0.3)

    CH.ComandosHandler().send_command({"restart": True})

    assert not en_android.atendido.is_set(), "tiene que contestar antes de reiniciar"
    assert en_android.atendido.wait(timeout=2.0)
    hilo = en_android.hilos[0]
    assert hilo is not threading.current_thread()
    # threading.Timer redefine run(), y pyjnius solo desengancha de Java a los
    # hilos que corren Thread.run: uno que termina enganchado mata el proceso.
    assert type(hilo) is threading.Thread


def test_restart_en_android_no_carga_la_interfaz_en_el_proceso_del_servicio(en_android,
                                                                            monkeypatch):
    def gui():
        raise AssertionError("no hay que buscar la GUI: el servicio no la tiene")

    monkeypatch.setattr(CH.ComandosHandler, "_app_gui_en_ejecucion", staticmethod(gui))

    resp = CH.ComandosHandler().send_command({"restart": True})

    assert "err" not in resp
    assert en_android.atendido.wait(timeout=2.0)


def test_si_el_reinicio_falla_queda_en_el_log_y_el_hilo_no_revienta(en_android, monkeypatch,
                                                                    caplog):
    def roto(self, motivo):
        en_android.atendido.set()
        raise RuntimeError("no se pudo")

    monkeypatch.setattr(en_android, "solicitar_reinicio", roto)
    excepciones = []
    monkeypatch.setattr(threading, "excepthook", lambda args: excepciones.append(args))

    CH.ComandosHandler().send_command({"restart": True})
    assert en_android.atendido.wait(timeout=2.0)
    for hilo in threading.enumerate():
        if hilo.name == "reinicio-remoto":
            hilo.join(timeout=2.0)

    assert excepciones == []
    assert any("No se pudieron reiniciar los servicios" in r.getMessage()
               for r in caplog.records)


def test_restart_sigue_apagado_por_defecto_tambien_en_android(en_android, monkeypatch):
    monkeypatch.setattr(CH, "_remote_power_commands_enabled", lambda: False)

    resp = CH.ComandosHandler().send_command({"restart": True})

    assert "deshabilitados" in resp["err"]
    assert not en_android.atendido.wait(timeout=0.2)
