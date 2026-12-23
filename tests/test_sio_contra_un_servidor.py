# coding=utf-8
"""
FiscalberrySio contra un servidor Socket.IO de verdad (en esta misma máquina).

Los demás tests usan un doble de la librería; este comprueba que lo que se
asume de ella es cierto: que sin reconexión propia el hilo termina cuando el
servidor se va, que el intento siguiente conecta aunque el servidor tarde más
de un segundo en confirmar el namespace (el caso que dejaba a los equipos sin
volver a conectar), que la conexión sube a websocket y que `start_rabbit`
llega al manejador de MQTT.
"""

import asyncio
import socket
import threading

import pytest

pytest.importorskip("aiohttp")
socketio = pytest.importorskip("socketio")

from aiohttp import web  # noqa: E402

from fiscalberry.common import fiscalberry_sio as sio_module  # noqa: E402
from fiscalberry.common.fiscalberry_sio import FiscalberrySio  # noqa: E402
from soporte_sio import esperar_hasta  # noqa: E402
from test_sio_reconnect import ManejadorMqttFalso  # noqa: E402

# Más que el segundo que espera python-socketio por defecto.
DEMORA_DEL_NAMESPACE = 1.3


class Servidor:
    def __init__(self, puerto):
        self.puerto = puerto
        self.uuids = []
        self._loop = None
        self._runner = None

    def iniciar(self):
        listo = threading.Event()

        def correr():
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)
            servidor = socketio.AsyncServer(async_mode="aiohttp", cors_allowed_origins="*")
            app = web.Application()
            servidor.attach(app)

            @servidor.event(namespace="/paxaprinter")
            async def connect(sid, environ):
                self.uuids.append(environ.get("HTTP_X_UUID"))
                await servidor.emit("start_rabbit", {"RabbitMq": {"host": "broker"}},
                                    to=sid, namespace="/paxaprinter")
                await asyncio.sleep(DEMORA_DEL_NAMESPACE)

            async def levantar():
                # Sin esperar a que los clientes se vayan solos: es una caída.
                self._runner = web.AppRunner(app, shutdown_timeout=0.1)
                await self._runner.setup()
                await web.TCPSite(self._runner, "127.0.0.1", self.puerto).start()

            self._loop.run_until_complete(levantar())
            listo.set()
            self._loop.run_forever()

        threading.Thread(target=correr, daemon=True).start()
        assert listo.wait(timeout=10)

    def detener(self):
        if self._loop is None:
            return
        asyncio.run_coroutine_threadsafe(self._runner.cleanup(), self._loop).result(timeout=10)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._loop = None


def _puerto_libre():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def puerto():
    return _puerto_libre()


@pytest.fixture
def sio(monkeypatch, puerto):
    monkeypatch.setattr(sio_module, "RabbitMQProcessHandler", ManejadorMqttFalso)
    FiscalberrySio.reset_singleton()
    monkeypatch.setattr(FiscalberrySio, "_hilo", None)
    monkeypatch.setattr(FiscalberrySio, "_conexiones_logradas", 0)
    instancia = FiscalberrySio(f"http://127.0.0.1:{puerto}", "uuid-de-prueba")
    yield instancia
    instancia.stop()
    FiscalberrySio.reset_singleton()


def test_conecta_se_entera_de_la_caida_y_el_intento_siguiente_vuelve_a_conectar(sio, puerto):
    servidor = Servidor(puerto)
    servidor.iniciar()
    try:
        hilo = sio.start()
        assert esperar_hasta(lambda: sio.estado()["conectado"], segundos=10)
        assert sio.estado()["transporte"] == "websocket"
        assert servidor.uuids == ["uuid-de-prueba"]
        assert esperar_hasta(lambda: sio.rabbit_handler.configuraciones, segundos=5)
        assert sio.rabbit_handler.configuraciones[0] == {"RabbitMq": {"host": "broker"}}
        assert sio.segundos_esperando_start_rabbit() is None

        servidor.detener()
        hilo.join(timeout=10)
        assert not hilo.is_alive(), "sin reconexión de la librería, el hilo termina"
        assert sio.estado()["conectado"] is False
        assert sio.estado()["ultimo_error"]

        # Con el servidor caído, el intento falla y también termina.
        hilo = sio.start()
        hilo.join(timeout=10)
        assert not hilo.is_alive()
        assert sio.estado()["conectado"] is False

        servidor = Servidor(puerto)
        servidor.iniciar()
        sio.start()
        assert esperar_hasta(lambda: sio.estado()["conectado"], segundos=10), \
            "el intento siguiente a una caída tiene los mismos 15 s para el namespace"
        assert sio.estado()["reconexiones"] == 1
        assert sio.estado()["ultimo_error"] is None
    finally:
        servidor.detener()


def test_stop_cierra_la_conexion_del_lado_del_servidor(sio, puerto):
    servidor = Servidor(puerto)
    servidor.iniciar()
    try:
        hilo = sio.start()
        assert esperar_hasta(lambda: sio.estado()["conectado"], segundos=10)

        sio.stop()

        assert not hilo.is_alive()
        assert sio.estado()["conectado"] is False
        assert sio.rabbit_handler.stops == 1
    finally:
        servidor.detener()
