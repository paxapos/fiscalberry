# coding=utf-8
"""
Tests del monitor de red.

El servicio le pregunta una vez por segundo si la red cambió. Sirve para dos
cosas: reintentar ya mismo cuando vuelve la conexión (en vez de esperar el
resto de la pausa) y reciclar los sockets cuando el equipo cambió de red (los
de la red anterior quedan muertos aunque todavía parezcan abiertos).
"""

from fiscalberry.common import monitor_de_red
from fiscalberry.common.monitor_de_red import (
    CAMBIO_DE_RED, VOLVIO_LA_RED, EstadoDeRed, MonitorDeRed)


def monitor_con(lecturas):
    pendientes = list(lecturas)
    return MonitorDeRed(leer=lambda: pendientes.pop(0))


WIFI = EstadoDeRed(red="100", validada=True)
WIFI_SIN_INTERNET = EstadoDeRed(red="100", validada=False)
DATOS = EstadoDeRed(red="200", validada=True)
SIN_RED = EstadoDeRed(red=None, validada=False)


def test_sin_lector_nunca_hay_novedad_ni_se_sabe_si_hay_red():
    monitor = MonitorDeRed()

    assert monitor.novedad() is None
    assert monitor.hay_red() is None


def test_la_primera_lectura_no_es_novedad():
    monitor = monitor_con([WIFI])

    assert monitor.novedad() is None
    assert monitor.hay_red() is True


def test_misma_red_no_es_novedad():
    monitor = monitor_con([WIFI, WIFI, WIFI])

    assert [monitor.novedad() for _ in range(3)] == [None, None, None]


def test_avisa_cuando_vuelve_la_red():
    monitor = monitor_con([WIFI, SIN_RED, SIN_RED, WIFI])

    assert [monitor.novedad() for _ in range(4)] == [None, None, None, VOLVIO_LA_RED]


def test_perder_la_red_no_es_novedad_pero_se_informa():
    monitor = monitor_con([WIFI, SIN_RED])

    monitor.novedad()
    assert monitor.novedad() is None
    assert monitor.hay_red() is False


def test_avisa_cuando_cambia_de_red_sin_pasar_por_sin_red():
    monitor = monitor_con([WIFI, DATOS])

    monitor.novedad()
    assert monitor.novedad() == CAMBIO_DE_RED


def test_volver_por_otra_red_cuenta_como_que_volvio():
    monitor = monitor_con([WIFI, SIN_RED, DATOS])

    monitor.novedad()
    monitor.novedad()
    assert monitor.novedad() == VOLVIO_LA_RED


def test_avisa_cuando_la_misma_red_recupera_internet():
    """Portal cautivo o módem que se reinicia: la red sigue, internet vuelve."""
    monitor = monitor_con([WIFI, WIFI_SIN_INTERNET, WIFI])

    assert [monitor.novedad() for _ in range(3)] == [None, None, VOLVIO_LA_RED]


def test_una_red_sin_validar_cuenta_como_red():
    """Hay redes locales que Android nunca valida; no se las trata como caídas."""
    monitor = monitor_con([WIFI_SIN_INTERNET])

    monitor.novedad()
    assert monitor.hay_red() is True


def test_si_el_lector_falla_no_hay_novedad_ni_se_pierde_el_estado():
    lecturas = [WIFI, RuntimeError("jni"), DATOS]

    def leer():
        valor = lecturas.pop(0)
        if isinstance(valor, Exception):
            raise valor
        return valor

    monitor = MonitorDeRed(leer=leer)

    assert monitor.novedad() is None
    assert monitor.novedad() is None
    assert monitor.hay_red() is True
    assert monitor.novedad() == CAMBIO_DE_RED


def test_fuera_de_android_el_monitor_no_lee_nada(monkeypatch):
    monkeypatch.setattr(monitor_de_red, "_es_android", lambda: False)

    monitor = monitor_de_red.crear_monitor()

    assert monitor.novedad() is None
    assert monitor.hay_red() is None


class _RedFalsa:
    def __init__(self, handle):
        self._handle = handle

    def getNetworkHandle(self):
        return self._handle


class _CapacidadesFalsas:
    def __init__(self, validada):
        self._validada = validada

    def hasCapability(self, capacidad):
        assert capacidad == 16  # NET_CAPABILITY_VALIDATED
        return self._validada


class _ConnectivityManagerFalso:
    def __init__(self, red, capacidades):
        self._red, self._capacidades = red, capacidades

    def getActiveNetwork(self):
        return self._red

    def getNetworkCapabilities(self, red):
        assert red is self._red
        return self._capacidades


class _ContextoFalso:
    def __init__(self, cm):
        self._cm = cm

    def getSystemService(self, nombre):
        assert nombre == "connectivity"
        return self._cm


def test_lectura_en_android_con_red_validada(monkeypatch):
    cm = _ConnectivityManagerFalso(_RedFalsa(4321), _CapacidadesFalsas(True))
    monkeypatch.setattr(monitor_de_red, "get_android_context", lambda: _ContextoFalso(cm))

    assert monitor_de_red.leer_red_de_android() == EstadoDeRed(red="4321", validada=True)


def test_lectura_en_android_sin_red_activa(monkeypatch):
    cm = _ConnectivityManagerFalso(None, None)
    monkeypatch.setattr(monitor_de_red, "get_android_context", lambda: _ContextoFalso(cm))

    assert monitor_de_red.leer_red_de_android() == EstadoDeRed(red=None, validada=False)


def test_lectura_en_android_sin_capacidades_no_esta_validada(monkeypatch):
    cm = _ConnectivityManagerFalso(_RedFalsa(7), None)
    monkeypatch.setattr(monitor_de_red, "get_android_context", lambda: _ContextoFalso(cm))

    assert monitor_de_red.leer_red_de_android() == EstadoDeRed(red="7", validada=False)
