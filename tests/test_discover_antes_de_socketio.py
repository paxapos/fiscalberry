"""
SocketIO no conecta mientras el discover está en vuelo, en un equipo sin vincular.

Los dos crean la Paxaprinter en el servidor si no existe (PHP en el discover,
Nest en el connect) y `machine_uuid` no es único: lanzados a la vez generaban
filas duplicadas. La vinculación adoptaba una, el gateway seguía mirando la
otra, la app nunca recibía start_rabbit y al reintentar el link el servidor
respondía 404 "Paxaprinter ya adoptada".

Un equipo ya vinculado tiene su fila y no espera: ver
test_estado_del_servicio.py (test_un_equipo_vinculado_no_espera_al_discover_para_conectar).
"""

import threading
import time

import pytest

from fiscalberry.common import service_controller as sc
from fiscalberry.common.service_controller import ServiceController
from soporte_sio import SioFalso


@pytest.fixture
def controller_con_discover(monkeypatch):
    monkeypatch.setattr(sc, "write_status", lambda **k: None)

    def crear(hilo):
        ctrl = ServiceController.__new__(ServiceController)
        ctrl._estado_inicial()
        ctrl.sio = SioFalso()
        ctrl.discover_thread = hilo
        return ctrl

    return crear


def test_espera_a_que_termine_el_discover(controller_con_discover):
    terminado = threading.Event()

    def discover_lento():
        time.sleep(0.3)
        terminado.set()

    hilo = threading.Thread(target=discover_lento, daemon=True)
    hilo.start()

    controller_con_discover(hilo)._esperar_discover()

    assert terminado.is_set()


def test_no_bloquea_para_siempre_si_el_discover_cuelga(controller_con_discover, monkeypatch):
    liberar = threading.Event()
    hilo = threading.Thread(target=liberar.wait, daemon=True)
    hilo.start()

    monkeypatch.setattr(ServiceController, "DISCOVER_WAIT_TIMEOUT", 0.1)
    inicio = time.monotonic()
    controller_con_discover(hilo)._esperar_discover()

    assert time.monotonic() - inicio < 2
    liberar.set()


def test_si_piden_detener_deja_de_esperar(controller_con_discover):
    liberar = threading.Event()
    hilo = threading.Thread(target=liberar.wait, daemon=True)
    hilo.start()
    ctrl = controller_con_discover(hilo)
    threading.Timer(0.1, ctrl._stop_event.set).start()

    inicio = time.monotonic()
    ctrl._esperar_discover()

    assert time.monotonic() - inicio < 2
    liberar.set()


def test_sin_hilo_de_discover_no_falla(controller_con_discover):
    controller_con_discover(None)._esperar_discover()
