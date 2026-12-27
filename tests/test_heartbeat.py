# coding=utf-8
"""
Tests del heartbeat local (Fase 7). Requiere paho (heartbeat importa mqtt_compat).
"""

import pytest

pytest.importorskip("paho")

from fiscalberry.common import heartbeat as hb


class FakeConfig:
    def __init__(self, values=None):
        self._v = values or {}

    def get(self, section, key, fallback=None):
        return self._v.get((section, key), fallback)


def test_build_payload_has_expected_fields_and_no_secrets():
    p = hb.build_heartbeat_payload(
        uuid="uuid-1", tenant="demo", mqtt_connected=True,
        pending=3, failed=1, version="3.1.0", ts=12345)
    assert p == {
        "uuid": "uuid-1", "tenant": "demo", "mqtt_connected": True,
        "pending": 3, "failed": 1, "version": "3.1.0", "ts": 12345,
    }
    # Sin claves sensibles.
    assert not any(k in p for k in ("password", "user", "token", "credentials"))


def test_is_enabled_reads_config():
    off = hb.HeartbeatPublisher(configberry=FakeConfig())
    assert off.is_enabled() is False

    on = hb.HeartbeatPublisher(
        configberry=FakeConfig({("Heartbeat", "enabled"): "true"}))
    assert on.is_enabled() is True


def test_interval_has_minimum():
    p = hb.HeartbeatPublisher(
        configberry=FakeConfig({("Heartbeat", "interval"): "1"}))
    assert p.interval() == hb.HeartbeatPublisher.MIN_INTERVAL

    p2 = hb.HeartbeatPublisher(
        configberry=FakeConfig({("Heartbeat", "interval"): "120"}))
    assert p2.interval() == 120.0


def test_start_returns_false_when_disabled():
    p = hb.HeartbeatPublisher(configberry=FakeConfig())
    assert p.start() is False
    assert p._thread is None


def test_current_payload_uses_spooler_counts():
    class FakeSpooler:
        def pending_count(self):
            return 7

        def failed_count(self):
            return 2

    cfg = FakeConfig({
        ("Paxaprinter", "tenant"): "demo",
        ("SERVIDOR", "uuid"): "uuid-9",
    })
    p = hb.HeartbeatPublisher(
        configberry=cfg, process_handler=None,
        spooler_getter=lambda: FakeSpooler())
    payload = p.current_payload()
    assert payload["pending"] == 7
    assert payload["failed"] == 2
    assert payload["tenant"] == "demo"
    assert payload["uuid"] == "uuid-9"
    assert payload["mqtt_connected"] is False


# ---------------------------------------------------------------------------
# Conexión propia del heartbeat
# ---------------------------------------------------------------------------

class ClienteLatido:
    def __init__(self):
        self.credenciales = None
        self.publicados = []
        self.rc = 0
        self.cerrado = False

    def username_pw_set(self, user, password):
        self.credenciales = (user, password)

    def connect(self, host, port, keepalive=60):
        pass

    def loop_start(self):
        pass

    def loop_stop(self):
        pass

    def disconnect(self):
        self.cerrado = True

    def publish(self, topic, payload, qos=0):
        self.publicados.append(topic)

        class Info:
            rc = self.rc
        return Info()


class HandlerFalso:
    def __init__(self, conectado=True, password="p1"):
        self.conectado = conectado
        self.password = password

    def esta_conectado(self):
        return self.conectado

    def get_active_rabbitmq_credentials(self):
        return {"host": "broker.ejemplo.com", "port": "1883",
                "user": "u", "password": self.password}


@pytest.fixture
def clientes(monkeypatch):
    creados = []

    def fake_make_client(**opciones):
        creados.append(ClienteLatido())
        return creados[-1]

    monkeypatch.setattr(hb.mqtt_compat, "make_client", fake_make_client)
    return creados


def _latido(handler):
    cfg = FakeConfig({("Paxaprinter", "tenant"): "demo", ("SERVIDOR", "uuid"): "uuid-9"})
    return hb.HeartbeatPublisher(configberry=cfg, process_handler=handler)


def test_informa_mqtt_conectado_solo_si_el_handler_esta_conectado():
    assert _latido(HandlerFalso(conectado=True)).current_payload()["mqtt_connected"] is True
    assert _latido(HandlerFalso(conectado=False)).current_payload()["mqtt_connected"] is False


def test_un_latido_publica_en_el_topic_del_equipo(clientes):
    p = _latido(HandlerFalso())

    p._latir()
    p._latir()

    assert len(clientes) == 1, "mientras ande, se reusa la conexión"
    assert clientes[0].publicados == ["fiscalberry/heartbeat/demo/uuid-9"] * 2


def test_si_no_pudo_publicar_reconecta_en_el_proximo_latido(clientes):
    """paho no reconecta solo: sin esto, tras un corte no volvía a latir nunca."""
    p = _latido(HandlerFalso())
    p._latir()
    clientes[0].rc = 4   # MQTT_ERR_NO_CONN

    p._latir()
    assert clientes[0].cerrado
    p._latir()

    assert len(clientes) == 2
    assert clientes[1].publicados == ["fiscalberry/heartbeat/demo/uuid-9"]


def test_si_cambian_las_credenciales_del_broker_reconecta_con_las_nuevas(clientes):
    """Con las viejas quedaba reintentando para siempre contra un broker que las rechaza."""
    handler = HandlerFalso(password="p1")
    p = _latido(handler)
    p._latir()

    handler.password = "p2"
    p._latir()

    assert clientes[0].cerrado
    assert clientes[1].credenciales == ("u", "p2")


def test_sin_credenciales_no_conecta_ni_rompe(clientes):
    class SinCredenciales(HandlerFalso):
        def get_active_rabbitmq_credentials(self):
            return None

    _latido(SinCredenciales())._latir()

    assert clientes == []
