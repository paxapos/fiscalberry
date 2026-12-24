"""
SocketIO no conecta mientras el discover está en vuelo.

Los dos crean la Paxaprinter en el servidor si no existe (PHP en el discover,
Nest en el connect) y `machine_uuid` no es único: lanzados a la vez generaban
filas duplicadas. La vinculación adoptaba una, el gateway seguía mirando la
otra, la app nunca recibía start_rabbit y al reintentar el link el servidor
respondía 404 "Paxaprinter ya adoptada".
"""

import threading
import time
from types import SimpleNamespace

import pytest

from fiscalberry.common import discover, service_controller
from fiscalberry.common.service_controller import ServiceController
from soporte_comandos import esperar


def _controller_con_discover(hilo):
    ctrl = ServiceController.__new__(ServiceController)
    ctrl.discover_thread = hilo
    return ctrl


def test_espera_a_que_termine_el_discover():
    terminado = threading.Event()

    def discover_lento():
        time.sleep(0.3)
        terminado.set()

    hilo = threading.Thread(target=discover_lento, daemon=True)
    hilo.start()

    _controller_con_discover(hilo)._esperar_discover()

    assert terminado.is_set()


def test_no_bloquea_para_siempre_si_el_discover_cuelga(monkeypatch):
    liberar = threading.Event()
    hilo = threading.Thread(target=liberar.wait, daemon=True)
    hilo.start()

    monkeypatch.setattr(ServiceController, "DISCOVER_WAIT_TIMEOUT", 0.1)
    inicio = time.monotonic()
    _controller_con_discover(hilo)._esperar_discover()

    assert time.monotonic() - inicio < 2
    liberar.set()


def test_sin_hilo_de_discover_no_falla():
    _controller_con_discover(None)._esperar_discover()


# -- Si falla el discover del arranque ----------------------------------------
#
# Es el único que se manda con la PC ya vinculada, y lleva la versión y los
# comandos que entiende: si se perdía, Paxapós seguía pidiendo actualizar un
# FiscalBerry actualizado hasta el próximo reinicio.

class Arranque:
    """start() de verdad en un hilo, con un discover de mentira y sin red."""

    def __init__(self, monkeypatch, respuestas, vinculada=lambda: True):
        self.respuestas = list(respuestas)
        self.envios = []                    # ¿SocketIO ya estaba conectando?
        self.conectando = threading.Event()
        monkeypatch.setattr(discover, "send_discover", self._send_discover)
        monkeypatch.setattr(
            "fiscalberry.common.single_instance.acquire_single_instance_lock", lambda: True)
        for nombre in ("_start_updater", "_start_print_spooler", "_start_heartbeat"):
            monkeypatch.setattr(ServiceController, nombre, lambda ctrl: None)
        monkeypatch.setattr(ServiceController, "_atender_pedido_de_la_pantalla", lambda ctrl: False)
        monkeypatch.setattr(ServiceController, "_run_sio_instance", self._conectar)
        monkeypatch.setattr(service_controller, "write_status", lambda **kw: None)

        self.ctrl = object.__new__(ServiceController)
        self.ctrl.configberry = SimpleNamespace(is_comercio_adoptado=vinculada)
        self.ctrl.sio = SimpleNamespace(isSioConnected=lambda: True, isRabbitMQRunning=lambda: True)
        self.ctrl._update_confirmed = True
        self.ctrl._stop_event = threading.Event()
        self.arrancar()

    def _send_discover(self):
        self.envios.append(self.conectando.is_set())
        respuesta = self.respuestas.pop(0)
        return respuesta() if callable(respuesta) else respuesta

    def _conectar(self, _ctrl=None):
        self.conectando.set()
        self.ctrl._stop_event.wait()

    def arrancar(self):
        self.conectando.clear()
        self.hilo = threading.Thread(target=self.ctrl.start, daemon=True)
        self.hilo.start()

    def detener(self):
        self.ctrl._stop_event.set()
        self.hilo.join(5)


def _reintentando():
    return [h for h in threading.enumerate() if h.name == "discover-reintento"]


@pytest.fixture
def arranque(monkeypatch):
    creados = []

    def crear(*args, **kw):
        creados.append(Arranque(monkeypatch, *args, **kw))
        return creados[-1]

    yield crear
    for a in creados:
        a.detener()
    assert esperar(lambda: not _reintentando())


def test_si_falla_se_reintenta_sin_demorar_socketio(arranque, monkeypatch):
    monkeypatch.setattr(ServiceController, "DISCOVER_REINTENTO_SECONDS", 0.5)
    a = arranque([False, True])

    assert a.conectando.wait(0.4)
    assert esperar(lambda: len(a.envios) == 2)
    assert a.envios == [False, True]                 # el reintento, con SocketIO en marcha
    assert esperar(lambda: not _reintentando())      # al primer éxito se corta


def test_si_sale_bien_no_queda_ningun_hilo(arranque):
    a = arranque([True])
    assert a.conectando.wait(5)
    assert a.envios == [False]
    assert _reintentando() == []


def test_sin_vincular_no_se_reintenta(arranque):
    """La pantalla de vinculación manda el suyo hasta que sale."""
    a = arranque([False], vinculada=lambda: False)
    assert a.conectando.wait(5)
    assert _reintentando() == []


def test_si_no_se_sabe_si_esta_vinculada_se_reintenta(arranque):
    def ilegible():
        raise OSError("config.ini ocupado")

    a = arranque([ilegible], vinculada=ilegible)
    assert a.conectando.wait(5)
    assert [h.daemon for h in _reintentando()] == [True]     # no traba la salida del programa


def test_detener_el_servicio_corta_los_reintentos(arranque):
    a = arranque([False])
    assert a.conectando.wait(5)
    assert len(_reintentando()) == 1

    a.detener()
    assert esperar(lambda: not _reintentando())
    assert len(a.envios) == 1


def test_un_discover_colgado_de_antes_de_detener_no_deja_reintentos(arranque, monkeypatch):
    """Detener y volver a iniciar mientras el discover anterior sigue en curso."""
    monkeypatch.setattr(ServiceController, "DISCOVER_WAIT_TIMEOUT", 0.1)
    colgado = threading.Event()
    a = arranque([lambda: colgado.wait(10) and False, True])
    assert a.conectando.wait(5)
    anterior = a.ctrl.discover_thread
    a.detener()

    a.arrancar()
    assert a.conectando.wait(5)
    colgado.set()
    anterior.join(5)
    assert len(a.envios) == 2
    assert esperar(lambda: not _reintentando(), 1)


def test_las_esperas_van_de_un_minuto_a_diez(monkeypatch):
    respuestas = iter([False] * 5 + [True])
    monkeypatch.setattr(discover, "send_discover", lambda: next(respuestas))
    esperas = []
    stop = SimpleNamespace(is_set=lambda: False, wait=esperas.append)

    object.__new__(ServiceController)._reintentar_discover(stop)

    assert esperas == [60, 120, 240, 480, 600, 600]
