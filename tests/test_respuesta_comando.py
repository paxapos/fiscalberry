# coding=utf-8
"""
La respuesta a un comando y la hora del servidor, contra un HTTP de verdad.

Lo que fijan estos tests:

- La hora sale siempre del servidor (Date), nunca del reloj de la PC, y se
  pregunta cada vez, sin que pueda contestar una caché. Si no se puede saber, se dice: no se inventa.
- La respuesta se reintenta a los 2, 4 y 8 s solo si falla la red o el
  servidor (5xx). Un 4xx no se arregla insistiendo.
"""

import re

import pytest

from fiscalberry.common import respuesta_comando as rc
from soporte_comandos import UUID_EQUIPO, Servidor, config_aislada, puerto_cerrado

PEDIDO = "0a1b2c3d-0000-4000-8000-000000000001"


@pytest.fixture
def servidor():
    s = Servidor()
    yield s
    s.cerrar()


@pytest.fixture(autouse=True)
def config(monkeypatch, tmp_path, servidor):
    return config_aislada(monkeypatch, tmp_path, servidor)


@pytest.fixture
def esperas(monkeypatch):
    lista = []
    monkeypatch.setattr(rc, "_dormir", lista.append)
    return lista


# -- La hora ------------------------------------------------------------------

@pytest.mark.parametrize("estado", [200, 301, 404, 500])
def test_la_hora_es_la_del_servidor_con_cualquier_status(servidor, estado):
    servidor.estado_hora = estado
    assert rc.hora_del_servidor() == servidor.hora
    assert len(servidor.pedidos_de_hora) == 1               # no sigue el redirect


def test_cada_pedido_de_hora_es_distinto_para_que_no_conteste_una_cache(servidor):
    servidor.manda_hora = False
    rc.hora_del_servidor()
    rc.hora_del_servidor()
    pedidos = servidor.pedidos_de_hora
    assert len(set(pedidos)) == 4
    assert all(re.fullmatch(r"/favicon\.ico\?t=[0-9a-f-]{32,36}", p) for p in pedidos)


def test_age_no_adelanta_la_hora(servidor):
    """Hay CDN que mandan la hora actual en Date y además Age."""
    servidor.edad = 5000
    assert rc.hora_del_servidor() == servidor.hora


def test_la_hora_no_se_guarda(servidor):
    """Una PC que estuvo suspendida tendría una hora vieja."""
    primera = rc.hora_del_servidor()
    servidor.hora += 3600
    assert rc.hora_del_servidor() == primera + 3600


def test_sin_date_no_hay_hora_y_se_reintenta_una_vez(servidor):
    servidor.manda_hora = False
    assert rc.hora_del_servidor() is None
    assert len(servidor.pedidos_de_hora) == 2


def test_sin_servidor_no_hay_hora(config):
    config.set("SERVIDOR", {"sio_host": "http://127.0.0.1:%d" % puerto_cerrado()})
    assert rc.hora_del_servidor() is None


# -- La respuesta -------------------------------------------------------------

def test_manda_uuid_pedido_y_respuesta(servidor, esperas):
    assert rc.responder(PEDIDO, {"ok": True, "titulo": "Impresión"}) is True

    ruta, headers, cuerpo = servidor.posts[0]
    assert ruta == "/paxaprinteres/recibir_respuesta.json"
    assert headers["Content-Type"] == "application/json"
    assert cuerpo == {"uuid": UUID_EQUIPO, "request_id": PEDIDO,
                      "respuesta": {"ok": True, "titulo": "Impresión"}}
    assert esperas == []


def test_reintenta_si_falla_el_servidor(servidor, esperas):
    servidor.estados = [500, 503]
    assert rc.responder(PEDIDO, {"ok": True}) is True
    assert len(servidor.posts) == 3
    assert esperas == [2, 4]


def test_deja_de_insistir_despues_de_tres_reintentos(servidor, esperas):
    servidor.estados = [500] * 10
    assert rc.responder(PEDIDO, {"ok": True}) is False
    assert len(servidor.posts) == 4
    assert esperas == [2, 4, 8]


def test_reintenta_si_no_hay_red(config, esperas):
    config.set("SERVIDOR", {"sio_host": "http://127.0.0.1:%d" % puerto_cerrado()})
    assert rc.responder(PEDIDO, {"ok": True}) is False
    assert esperas == [2, 4, 8]


@pytest.mark.parametrize("estado", [400, 404])
def test_un_rechazo_no_se_reintenta(servidor, esperas, estado):
    servidor.estados = [estado]
    assert rc.responder(PEDIDO, {"ok": True}) is False
    assert len(servidor.posts) == 1
    assert esperas == []


def test_el_uuid_y_el_servidor_se_leen_en_cada_envio(servidor, config):
    rc.responder(PEDIDO, {"ok": True})
    config.set("SERVIDOR", {"uuid": "otro-uuid", "sio_host": servidor.url + "/"})
    rc.responder(PEDIDO, {"ok": True})

    assert [p[2]["uuid"] for p in servidor.posts] == [UUID_EQUIPO, "otro-uuid"]
    assert servidor.posts[1][0] == "/paxaprinteres/recibir_respuesta.json"
