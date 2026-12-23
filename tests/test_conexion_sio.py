# coding=utf-8
"""
Una conexión de Socket.IO de principio a fin.

Cada intento de conexión es un objeto nuevo que conecta una sola vez: quien lo
usa decide cuándo reintentar. Antes reconectaba la librería por su cuenta, con
un segundo de margen para el namespace, y en un local con internet lento no
volvía a conectar nunca.

Y cerrar no puede colgar a quien lo pide: contra una red muerta la librería
tarda hasta 48 segundos en soltar la conexión.
"""

import logging
import threading
import time

import pytest

pytest.importorskip("socketio")

from fiscalberry.common import conexion_sio  # noqa: E402
from fiscalberry.common.conexion_sio import ConexionSio  # noqa: E402
from fiscalberry.version import VERSION  # noqa: E402
from soporte_sio import ClienteFalso, esperar_hasta  # noqa: E402


@pytest.fixture(autouse=True)
def cliente_falso(monkeypatch):
    ClienteFalso.reiniciar()
    monkeypatch.setattr(conexion_sio.socketio, "Client", ClienteFalso)
    yield
    colgada = ClienteFalso.desconexion_colgada
    if colgada is not None:
        colgada.set()


def _conexion(**kwargs):
    return ConexionSio("http://servidor", "uuid-de-prueba", "/paxaprinter", **kwargs)


def _correr_en_hilo(conexion):
    hilo = threading.Thread(target=conexion.correr, daemon=True)
    hilo.start()
    return hilo


def _conectada(conexion):
    hilo = _correr_en_hilo(conexion)
    assert esperar_hasta(lambda: conexion.conectada)
    return hilo, ClienteFalso.creados[-1]


def test_el_cliente_no_reconecta_solo_y_todo_pedido_tiene_un_limite():
    hilo, cliente = _conectada(_conexion())

    assert cliente.opciones["reconnection"] is False
    assert cliente.opciones["request_timeout"] == conexion_sio.ESPERA_DE_PEDIDOS
    assert cliente.connect_kwargs["wait_timeout"] == conexion_sio.ESPERA_DEL_NAMESPACE == 15

    cliente.cortar()
    hilo.join(timeout=3)


def test_se_presenta_con_el_uuid_y_la_version():
    hilo, cliente = _conectada(_conexion())

    assert cliente.connect_url == "http://servidor"
    assert cliente.connect_kwargs["namespaces"] == "/paxaprinter"
    assert cliente.connect_kwargs["headers"] == {"x-uuid": "uuid-de-prueba", "x-version": VERSION}

    cliente.cortar()
    hilo.join(timeout=3)


def test_cuando_el_servidor_corta_la_conexion_termina_y_dice_por_que():
    conexion = _conexion()
    hilo, cliente = _conectada(conexion)

    cliente.cortar("transport error")
    hilo.join(timeout=3)

    assert not hilo.is_alive(), "sin reconexión propia, correr() tiene que retornar"
    assert conexion.conectada is False
    assert "transport error" in conexion.error
    assert len(ClienteFalso.creados) == 1, "una conexión por objeto: no reintenta"


def test_termina_aunque_la_libreria_no_avise_del_corte():
    conexion = _conexion()
    hilo, cliente = _conectada(conexion)

    cliente.morir_en_silencio()
    hilo.join(timeout=3)

    assert not hilo.is_alive()
    assert conexion.conectada is False


def test_si_no_puede_conectar_no_lanza_y_deja_el_error():
    def falla(cliente):
        raise RuntimeError("One or more namespaces failed to connect")

    ClienteFalso.al_conectar = falla
    conexion = _conexion()

    conexion.correr()

    assert conexion.conectada is False
    assert "namespaces failed" in conexion.error
    assert conexion.duracion == 0


def test_avisa_al_conectar_con_el_transporte_y_lo_deja_en_el_log(caplog):
    avisos = []
    conexion = _conexion(al_conectar=lambda: avisos.append(conexion.transporte))
    ClienteFalso.transporte = "polling"

    with caplog.at_level(logging.INFO):
        hilo, cliente = _conectada(conexion)

    assert avisos == ["polling"]
    assert any("polling" in r.getMessage() for r in caplog.records if r.levelno == logging.INFO)

    cliente.cortar()
    hilo.join(timeout=3)


def test_no_se_da_por_conectada_hasta_terminar_de_avisar():
    """Quien mira `conectada` ya tiene que encontrar anotado lo que el aviso
    anota (desde cuándo, por qué transporte)."""
    entro, seguir = threading.Event(), threading.Event()

    def avisar():
        entro.set()
        seguir.wait(timeout=3)

    conexion = _conexion(al_conectar=avisar)
    hilo = _correr_en_hilo(conexion)

    assert entro.wait(timeout=3)
    assert conexion.conectada is False
    assert conexion.transporte == "websocket"

    seguir.set()
    assert esperar_hasta(lambda: conexion.conectada)
    ClienteFalso.creados[-1].cortar()
    hilo.join(timeout=3)


def test_registra_los_eventos_de_quien_la_usa():
    recibidos = []

    def registrar(cliente, conexion):
        @cliente.event(namespace=conexion.namespace)
        def start_rabbit(data):
            recibidos.append(data)

    hilo, cliente = _conectada(_conexion(registrar=registrar))

    cliente.recibir("start_rabbit", {"RabbitMq": {}})
    assert recibidos == [{"RabbitMq": {}}]

    cliente.cortar()
    hilo.join(timeout=3)


def test_cerrar_devuelve_el_control_aunque_la_red_este_muerta(monkeypatch):
    monkeypatch.setattr(conexion_sio, "ESPERA_DE_CIERRE", 0.2)
    ClienteFalso.desconexion_colgada = threading.Event()
    conexion = _conexion()
    hilo, cliente = _conectada(conexion)

    inicio = time.monotonic()
    conexion.cerrar("prueba")
    assert time.monotonic() - inicio < 0.1, "cerrar() no espera a la red"
    hilo.join(timeout=2)

    assert not hilo.is_alive(), "correr() no puede quedar colgado de una red muerta"
    assert conexion.conectada is False
    assert conexion.error is None, "un cierre pedido no es un error"


def test_cerrar_despide_al_servidor_cuando_la_red_anda():
    conexion = _conexion()
    hilo, cliente = _conectada(conexion)

    conexion.cerrar("prueba")
    hilo.join(timeout=3)

    assert cliente.disconnect_calls == 1
    assert conexion.cerrada


def test_cerrada_antes_de_correr_no_conecta():
    conexion = _conexion()
    conexion.cerrar("prueba")

    conexion.correr()

    assert ClienteFalso.creados == []


def test_si_la_cierran_mientras_conecta_no_queda_conectada():
    conectando, seguir = threading.Event(), threading.Event()

    def saludo_lento(cliente):
        conectando.set()
        seguir.wait(timeout=3)

    ClienteFalso.al_conectar = saludo_lento
    avisos = []
    conexion = _conexion(al_conectar=lambda: avisos.append("conectó"))
    hilo = _correr_en_hilo(conexion)
    assert conectando.wait(timeout=3)

    conexion.cerrar("prueba")
    seguir.set()
    hilo.join(timeout=3)

    assert not hilo.is_alive()
    assert conexion.conectada is False
    assert avisos == []
    assert ClienteFalso.creados[-1].connected is False, "la conexión tardía se suelta"


def test_cuenta_cuanto_duro_conectada():
    conexion = _conexion()
    hilo, cliente = _conectada(conexion)
    time.sleep(0.15)

    cliente.cortar()
    hilo.join(timeout=3)

    assert 0.1 < conexion.duracion < 2


def test_el_error_de_red_se_resume_en_la_causa():
    """El texto de `requests` arranca con la URL entera y deja la causa al
    final; cortado a lo bruto, lo único que importa no entraba."""
    def sin_servidor(cliente):
        raise RuntimeError(
            "HTTPSConnectionPool(host='servidor', port=443): Max retries exceeded with url: "
            "/socket.io/?transport=polling&EIO=4&t=1797976276.4411337 (Caused by "
            "NameResolutionError(\"Failed to resolve 'servidor' ([Errno -2] Name or service "
            "not known)\"))")

    ClienteFalso.al_conectar = sin_servidor
    conexion = _conexion()

    conexion.correr()

    assert "Name or service not known" in conexion.error
    assert "Max retries exceeded" not in conexion.error
    assert len(conexion.error) <= 200


def test_si_el_servidor_rechaza_el_namespace_queda_su_motivo():
    def rechazo(cliente):
        cliente.recibir("connect_error", {"message": "uuid desconocido"})
        raise RuntimeError("One or more namespaces failed to connect: /paxaprinter")

    ClienteFalso.al_conectar = rechazo
    conexion = _conexion()

    conexion.correr()

    assert "namespaces failed to connect" in conexion.error
    assert "uuid desconocido" in conexion.error
