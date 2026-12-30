# coding=utf-8
"""Canal de respuesta de comandos (#205), con el POST simulado."""

import json
import threading

import pytest

pytest.importorskip("paho")
pytest.importorskip("escpos")

import fiscalberry.common.ComandosHandler as CH  # noqa: E402
from fiscalberry.common import respuestas  # noqa: E402

SERVIDOR = {"uuid": "uuid-de-prueba", "sio_host": "https://servidor.example/"}


class Config:
    def __init__(self, valores=None):
        self.valores = SERVIDOR if valores is None else valores

    def get(self, seccion, clave, fallback=""):
        return self.valores.get(clave, fallback)

    def get_ssl_verify(self):
        return True


class Respuesta:
    def __init__(self, status_code=200):
        self.status_code = status_code


@pytest.fixture
def posts(monkeypatch):
    enviados = []

    def post(url, data, **kw):
        enviados.append((url, json.loads(data)))
        return Respuesta()

    monkeypatch.setattr(respuestas.requests, "post", post)
    monkeypatch.setattr(respuestas, "Configberry", Config)
    monkeypatch.setattr(respuestas, "ESPERAS", (0, 0))
    monkeypatch.setattr(CH, "publish_error", lambda *a, **kw: None)
    return enviados


def _esperar_envios():
    for hilo in threading.enumerate():
        if hilo.name == respuestas.NOMBRE_DEL_HILO:
            hilo.join(5)


def _mandar(comando):
    respuesta = CH.ComandosHandler().send_command(comando)
    _esperar_envios()
    return respuesta


def test_contesta_un_comando_que_salio_bien(posts):
    _mandar(json.dumps({"getStatus": True, "request_id": "pedido-1"}))

    assert posts == [("https://servidor.example/paxaprinteres/recibir_respuesta.json", {
        "uuid": "uuid-de-prueba", "request_id": "pedido-1", "action": "getStatus",
        "ok": True, "rta": {}, "error": None})]


def test_contesta_un_comando_rechazado(posts):
    _mandar({"reboot": "si", "request_id": "pedido-2"})

    [(_, cuerpo)] = posts
    assert cuerpo["action"] == "reboot"
    assert cuerpo["ok"] is False
    assert "reboot requiere el valor true" in cuerpo["error"]
    assert cuerpo["rta"] == {}


def test_contesta_un_comando_que_no_existe(posts):
    _mandar({"action": "bailar", "request_id": "pedido-3"})

    [(_, cuerpo)] = posts
    assert (cuerpo["action"], cuerpo["ok"]) == ("bailar", False)
    assert cuerpo["error"]


@pytest.mark.parametrize("request_id", [None, "", "   ", 7])
def test_sin_request_id_no_contesta(posts, request_id):
    comando = {"getStatus": True}
    if request_id is not None:
        comando["request_id"] = request_id

    assert "err" not in _mandar(comando)
    assert posts == []


def test_un_trabajo_de_impresion_no_se_contesta(posts, monkeypatch):
    monkeypatch.setattr(CH, "_is_sync_print_mode", lambda: False)

    class Spooler:
        enqueue = staticmethod(lambda *a: True)
        pending_count = failed_count = staticmethod(lambda: 0)

    monkeypatch.setattr(CH, "get_print_spooler", Spooler)
    _mandar({"printerName": "Caja", "printRaw": "eA==", "request_id": "pedido-4"})

    assert posts == []


def test_no_espera_al_servidor(posts, monkeypatch):
    libre = threading.Event()
    monkeypatch.setattr(respuestas.requests, "post",
                        lambda *a, **kw: libre.wait(5) and Respuesta())
    try:
        respuesta = CH.ComandosHandler().send_command(
            {"getStatus": True, "request_id": "pedido-5"})
        assert "rta" in respuesta
        assert any(h.name == respuestas.NOMBRE_DEL_HILO for h in threading.enumerate())
    finally:
        libre.set()
        _esperar_envios()


def test_servidor_caido_reintenta_y_no_lanza(posts, monkeypatch):
    intentos = []

    def post(*a, **kw):
        intentos.append(1)
        raise ConnectionError("sin red")

    monkeypatch.setattr(respuestas.requests, "post", post)

    assert respuestas.enviar({"request_id": "p"}, {"rta": ""}) is False
    assert len(intentos) == 3
    assert "err" not in _mandar({"getStatus": True, "request_id": "pedido-6"})


@pytest.mark.parametrize("codigo, intentos", [(500, 3), (404, 1)])
def test_reintenta_solo_si_puede_cambiar(posts, monkeypatch, codigo, intentos):
    hechos = []
    monkeypatch.setattr(respuestas.requests, "post",
                        lambda *a, **kw: hechos.append(1) or Respuesta(codigo))

    assert respuestas.enviar({"request_id": "p"}, {"rta": ""}) is False
    assert len(hechos) == intentos


def test_sin_servidor_configurado_no_intenta(posts, monkeypatch):
    monkeypatch.setattr(respuestas, "Configberry", lambda: Config({}))

    assert respuestas.enviar({"request_id": "p"}, {"rta": ""}) is False
    assert posts == []


def test_no_salen_credenciales_ni_configuracion():
    seccion = {"action": "getPrinterInfo",
               "rta": {"host": "192.168.1.50", "sio_password": "x", "password": "x",
                       "user": "x", "token": "x"}}
    cuerpo = respuestas.armar({"getPrinterInfo": "S", "request_id": "p"},
                              {"rta": seccion}, "u")
    assert cuerpo["rta"] == {"host": "192.168.1.50"}

    config = {"action": "getActualConfig", "rta": {"SERVIDOR": {"uuid": "u"}}}
    cuerpo = respuestas.armar({"getActualConfig": "x", "request_id": "p"},
                              {"rta": config}, "u")
    assert (cuerpo["ok"], cuerpo["rta"]) == (False, {})
