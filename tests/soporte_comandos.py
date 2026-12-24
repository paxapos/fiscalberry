# coding=utf-8
"""
Un Paxapós y una impresora de red falsos, pero por sockets de verdad, para
probar los comandos que esperan respuesta (buscarImpresoras y probarImpresora).
"""

import configparser
import json
import queue
import socket
import struct
import threading
import time
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UUID_EQUIPO = "11111111-2222-3333-4444-555555555555"


class Servidor:
    """
    Paxapós: contesta la hora (HEAD) y recibe las respuestas (POST).

    `hora` es a propósito de otro año: si el código usara el reloj de la PC,
    los tests lo notarían.
    """

    def __init__(self):
        self.hora = 1924992000            # 1-ene-2031
        self.edad = None                  # encabezado Age
        self.manda_hora = True
        self.estado_hora = 200
        self.pedidos_de_hora = []
        self.estados = []                 # status de cada POST; al agotarse, 200
        self.posts = []
        self.respuestas = queue.Queue()
        yo = self

        class Manejador(BaseHTTPRequestHandler):
            def do_HEAD(self):
                yo.pedidos_de_hora.append(self.path)
                self.send_response_only(yo.estado_hora)
                if yo.manda_hora:
                    self.send_header("Date", formatdate(yo.hora, usegmt=True))
                if yo.edad is not None:
                    self.send_header("Age", str(yo.edad))
                self.send_header("Location", yo.url + "/otro-lado")
                self.end_headers()

            def do_POST(self):
                cuerpo = self.rfile.read(int(self.headers["Content-Length"]))
                yo.posts.append((self.path, dict(self.headers), json.loads(cuerpo)))
                estado = yo.estados.pop(0) if yo.estados else 200
                self.send_response(estado)
                self.send_header("Content-Length", "0")
                self.end_headers()
                if estado == 200:
                    yo.respuestas.put(yo.posts[-1][2])

            def log_message(self, *args):
                pass

        self._http = ThreadingHTTPServer(("127.0.0.1", 0), Manejador)
        self._http.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self._http.server_port
        threading.Thread(target=self._http.serve_forever, args=(0.05,), daemon=True).start()

    def esperar_respuesta(self, segundos=15):
        return self.respuestas.get(timeout=segundos)

    def cerrar(self):
        self._http.shutdown()
        self._http.server_close()


class Impresora:
    """
    Una térmica de red: contesta DLE EOT n con `estado[n]` y guarda aparte lo
    que le mandan a imprimir y las consultas de estado.
    """

    def __init__(self, estado=None, contesta=True, corta_a_los=None, de_a_una=False):
        self.estado = dict({1: 0x12, 2: 0x12, 4: 0x12}, **(estado or {}))
        self.contesta = contesta
        self.corta_a_los = corta_a_los    # cierra con datos sin leer
        # Atiende una conexión sola y tarda en soltarla: mientras, corta las demás.
        self.de_a_una = threading.Lock() if de_a_una else None
        self.impreso = b""
        self.consultas = []
        self.conexiones = 0
        self._srv = socket.create_server(("127.0.0.1", 0))
        self.puerto = self._srv.getsockname()[1]
        threading.Thread(target=self._aceptar, daemon=True).start()

    def _aceptar(self):
        while True:
            try:
                conexion, _ = self._srv.accept()
            except OSError:
                return
            self.conexiones += 1
            if self.de_a_una and not self.de_a_una.acquire(blocking=False):
                conexion.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                conexion.close()
                continue
            threading.Thread(target=self._atender_y_soltar, args=(conexion,), daemon=True).start()

    def _atender_y_soltar(self, conexion):
        self._atender(conexion)
        if self.de_a_una:
            time.sleep(0.1)
            self.de_a_una.release()

    def _atender(self, conexion):
        pendiente = b""
        with conexion:
            while True:
                try:
                    datos = conexion.recv(64 if self.corta_a_los else 4096)
                except OSError:
                    return
                if not datos:
                    return
                pendiente += datos
                while b"\x10\x04" in pendiente:
                    antes, _, resto = pendiente.partition(b"\x10\x04")
                    self.impreso += antes
                    if not resto:
                        break
                    self.consultas.append(resto[0])
                    if self.contesta:
                        conexion.sendall(bytes([self.estado[resto[0]]]))
                    pendiente = resto[1:]
                else:
                    self.impreso += pendiente
                    pendiente = b""
                if self.corta_a_los and len(self.impreso) >= self.corta_a_los:
                    return

    def cerrar(self):
        self._srv.close()


def puerto_cerrado():
    with socket.create_server(("127.0.0.1", 0)) as s:
        return s.getsockname()[1]


def esperar(condicion, segundos=5):
    limite = time.monotonic() + segundos
    while not condicion() and time.monotonic() < limite:
        time.sleep(0.01)
    return condicion()


def config_aislada(monkeypatch, tmp_path, servidor):
    """Un Configberry de verdad, con su propio config.ini y apuntando al servidor falso."""
    from fiscalberry.common import ComandosHandler
    from fiscalberry.common.Configberry import Configberry

    parser = configparser.ConfigParser()
    parser.optionxform = str
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(Configberry, "config", parser)
    monkeypatch.setattr(Configberry, "_instance", None)
    config = Configberry()
    config.set("SERVIDOR", {"uuid": UUID_EQUIPO, "sio_host": servidor.url})
    monkeypatch.setattr(ComandosHandler, "configberry", config)
    return config
