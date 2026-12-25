# coding=utf-8
"""
El heartbeat (#240) tiene que arrancar con el servicio cuando
`[Heartbeat] enabled = true`, y detenerse al cerrar. Sin red: se mockea
el cliente MQTT y todo lo demás que arranca el servicio.
"""

import threading

import pytest

pytest.importorskip("paho")

from fiscalberry.common import heartbeat as hb
from fiscalberry.common import service_controller as sc
from soporte_sio import SioFalso, esperar_hasta


class FakeConfig:
    def __init__(self, values=None):
        self._v = values or {}

    def get(self, section, key, fallback=None):
        return self._v.get((section, key), fallback)

    def is_comercio_adoptado(self):
        return True


@pytest.fixture
def servicio(monkeypatch):
    """ServiceController real, con todo lo ajeno al heartbeat anulado."""
    creados = []

    class PublisherFalso(hb.HeartbeatPublisher):
        """El de verdad, pero sin abrir thread ni red."""

        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.arrancado = False
            self.detenido = False
            creados.append(self)

        def start(self):
            if not self.is_enabled():
                return False
            self.arrancado = True
            return True

        def stop(self):
            self.detenido = True

    monkeypatch.setattr(hb, "HeartbeatPublisher", PublisherFalso)
    monkeypatch.setattr(
        "fiscalberry.common.single_instance.acquire_single_instance_lock", lambda: True)
    monkeypatch.setattr(sc, "send_discover_in_thread",
                        lambda: threading.Thread(target=lambda: None))
    monkeypatch.setattr(sc, "clear_status", lambda: None)
    monkeypatch.setattr(sc, "write_status", lambda **k: None)
    for nombre in ("_start_updater", "_start_print_spooler", "_stop_updater",
                   "_stop_print_spooler"):
        monkeypatch.setattr(sc.ServiceController, nombre, lambda self: None)
    monkeypatch.setattr(sc.ServiceController, "PASO_SECONDS", 0.01)

    def crear(config):
        s = object.__new__(sc.ServiceController)
        s._estado_inicial()
        s.configberry = FakeConfig(config)
        s.sio = SioFalso()
        s._update_confirmed = True
        return s

    return crear, creados


def _arrancar(s):
    """start() no retorna hasta que lo detienen: corre en un hilo."""
    hilo = threading.Thread(target=s.start, daemon=True)
    hilo.start()
    assert esperar_hasta(lambda: s.socketio_thread is not None)
    return hilo


def test_arranca_el_heartbeat_si_esta_habilitado(servicio):
    crear, creados = servicio
    s = crear({("Heartbeat", "enabled"): "true"})
    hilo = _arrancar(s)
    assert len(creados) == 1 and creados[0].arrancado
    assert creados[0]._process_handler is s.sio.rabbit_handler

    s._stop_services_only()
    hilo.join(timeout=3)
    assert creados[0].detenido
    assert s.heartbeat is None


def test_no_arranca_si_esta_deshabilitado(servicio):
    crear, creados = servicio
    s = crear({})
    hilo = _arrancar(s)
    assert all(not c.arrancado for c in creados)

    s._stop_services_only()
    hilo.join(timeout=3)
