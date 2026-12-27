# coding=utf-8
"""
FiscalberrySio contra un servidor Socket.IO de verdad (en esta misma máquina).

Los demás tests usan un doble de la librería; este comprueba que lo que se
asume de ella es cierto: que sin reconexión propia el hilo termina cuando el
servidor se va, que el intento siguiente conecta aunque el servidor tarde más
de un segundo en confirmar el namespace (el caso que dejaba a los equipos sin
volver a conectar), que la conexión sube a websocket, que `start_rabbit`
llega al manejador de MQTT y que un saludo que el servidor deja a medias se
puede cortar.
"""

import asyncio
import socket
import threading
import time

import pytest

pytest.importorskip("aiohttp")
socketio = pytest.importorskip("socketio")

from aiohttp import web  # noqa: E402

from fiscalberry.common import conexion_sio  # noqa: E402
from fiscalberry.common import fiscalberry_sio as sio_module  # noqa: E402
from fiscalberry.common.fiscalberry_sio import FiscalberrySio  # noqa: E402
from soporte_sio import esperar_hasta  # noqa: E402
from test_sio_reconnect import ManejadorMqttFalso  # noqa: E402

# Más que el segundo que espera python-socketio por defecto.
DEMORA_DEL_NAMESPACE = 1.3


class Servidor:
    def __init__(self, puerto, demora=DEMORA_DEL_NAMESPACE):
        self.puerto = puerto
        self.demora = demora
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
                await asyncio.sleep(self.demora)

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

        async def cerrar():
            await self._runner.cleanup()
            # Lo que el servidor dejó a medias (un `connect` que todavía duerme,
            # sus pings) se cancela acá: si no, se destruye más tarde, en
            # cualquier hilo, y ensucia la salida de los tests.
            pendientes = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            for tarea in pendientes:
                tarea.cancel()
            await asyncio.gather(*pendientes, return_exceptions=True)

        asyncio.run_coroutine_threadsafe(cerrar(), self._loop).result(timeout=10)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._loop = None


def _puerto_libre():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _sin_hilos_de_conexiones_viejas():
    nombres = [h.name for h in threading.enumerate()]
    return not any(n.startswith(("sio-", "socketio")) or "_read_loop" in n or "_write_loop" in n
                   for n in nombres)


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


def test_un_saludo_que_el_servidor_no_termina_se_corta_al_detener(sio, puerto, monkeypatch):
    """El servidor abre el transporte y no confirma el namespace. La librería,
    dejada sola, espera su plazo entero y después despide al servidor sin tope
    de tiempo: detener tardaba más de 20 segundos y dejaba el hilo vivo."""
    monkeypatch.setattr(conexion_sio, "ESPERA_DE_CIERRE", 0.5)
    servidor = Servidor(puerto, demora=60)
    servidor.iniciar()
    try:
        hilo = sio.start()
        assert esperar_hasta(lambda: servidor.uuids, segundos=10), "el transporte abrió"
        assert sio.estado()["conectado"] is False

        inicio = time.monotonic()
        sio.stop()

        assert time.monotonic() - inicio < 2
        assert not hilo.is_alive(), "no queda un intento vivo después de detener"
        assert sio.estado()["ultimo_error"] is None
        assert sio.start() is not hilo, "el arranque siguiente no espera a la conexión vieja"
        sio.stop()
        # El servidor no contestó la despedida: la librería, sola, se queda
        # leyendo ese websocket hasta que vence el ping (45 s).
        assert esperar_hasta(_sin_hilos_de_conexiones_viejas, segundos=5), \
            [h.name for h in threading.enumerate()]
    finally:
        servidor.detener()


def test_reciclar_corta_un_saludo_en_curso(sio, puerto, monkeypatch):
    monkeypatch.setattr(conexion_sio, "ESPERA_DE_CIERRE", 0.5)
    servidor = Servidor(puerto, demora=60)
    servidor.iniciar()
    try:
        hilo = sio.start()
        assert esperar_hasta(lambda: servidor.uuids, segundos=10)

        sio.reconectar("cambió la red")
        hilo.join(timeout=2)

        assert not hilo.is_alive(), "el cambio de red no espera los 15 s del namespace"
    finally:
        servidor.detener()


def test_si_el_servidor_no_confirma_el_namespace_el_intento_termina_y_lo_dice(
        sio, puerto, monkeypatch):
    monkeypatch.setattr(conexion_sio, "ESPERA_DEL_NAMESPACE", 0.5)
    monkeypatch.setattr(conexion_sio, "ESPERA_DE_CIERRE", 0.5)
    servidor = Servidor(puerto, demora=60)
    servidor.iniciar()
    try:
        hilo = sio.start()
        hilo.join(timeout=5)

        assert not hilo.is_alive()
        assert "no confirmó la conexión en 0.5 s" in sio.estado()["ultimo_error"]
    finally:
        servidor.detener()
