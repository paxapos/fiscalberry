# coding=utf-8
"""El mismo ticket sin `jobId` tiene un solo job_id, entre por MQTT o por Socket.IO."""

import json
from types import SimpleNamespace

import pytest

pytest.importorskip("paho")
pytest.importorskip("escpos")

import fiscalberry.common.ComandosHandler as CH  # noqa: E402
from fiscalberry.common.rabbitmq.consumer import RabbitMQConsumer  # noqa: E402

CUERPO = '{"printerName":"cocina","printTexto":{"texto":"café","ancho":32}}'


class SpoolerFalso:
    def __init__(self):
        self.ids = []
        self.nuevos = []

    def enqueue(self, job_id, ticket, printer_name=None):
        self.nuevos.append(job_id not in self.ids)
        self.ids.append(job_id)
        return self.nuevos[-1]

    cerrado = False

    def reanudar(self):
        return True

    def pending_count(self):
        return len(set(self.ids))

    def failed_count(self):
        return 0


@pytest.fixture
def spooler(monkeypatch):
    falso = SpoolerFalso()
    monkeypatch.setattr(CH, "_print_spooler", falso)
    monkeypatch.setattr(CH, "_is_sync_print_mode", lambda: False)
    return falso


def _por_mqtt(cuerpo):
    consumer = RabbitMQConsumer("localhost", 1883, "u", "p", "cola")
    cliente = SimpleNamespace(ack=lambda mid, qos: None)
    consumer._on_message(
        cliente, None, SimpleNamespace(payload=cuerpo.encode("utf-8"), mid=1, qos=1))


@pytest.mark.parametrize("por_sio", [json.loads(CUERPO), CUERPO], ids=["dict", "str"])
def test_mismo_ticket_por_mqtt_y_sio_tiene_un_solo_id(spooler, por_sio):
    _por_mqtt(CUERPO)
    respuesta = CH.ComandosHandler().send_command(por_sio)

    assert spooler.ids[0] == spooler.ids[1]
    assert spooler.nuevos == [True, False]
    assert respuesta["rta"]["duplicate"] is True
