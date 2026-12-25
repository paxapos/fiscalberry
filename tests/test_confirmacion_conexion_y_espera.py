# coding=utf-8
"""
El confirmador de impresión, cuando no hay nada que confirmar y cuando hay mucho.

- Sin tickets, su hilo se despertaba una vez por segundo para mirar una cola
  vacía, todo el día.
- Cada confirmación abría una conexión nueva con el servidor (con su saludo
  TLS): una comanda con cuatro copias eran cuatro conexiones seguidas.
"""

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytest.importorskip("requests")

from fiscalberry.common.confirmacion_impresion import ConfirmadorImpresion  # noqa: E402

TICKET = {"printerName": "cocina", "jobId": "comanda-77", "printComanda": {"x": 1}}


class Config:
    def __init__(self, host="https://server.test"):
        self.valores = {("SERVIDOR", "uuid"): "uuid-del-equipo",
                        ("SERVIDOR", "sio_host"): host,
                        ("Paxaprinter", "tenant"): "demo"}
        self.verify = True

    def get(self, seccion, clave, fallback=None):
        return self.valores.get((seccion, clave), fallback)

    def get_ssl_verify(self):
        return self.verify


class Respuesta:
    status_code = 200


def _esperar(condicion, timeout=3.0):
    limite = time.monotonic() + timeout
    while time.monotonic() < limite:
        if condicion():
            return True
        time.sleep(0.01)
    return condicion()


# ------------------------------------------------------------------ la espera

def test_sin_nada_que_confirmar_el_hilo_duerme_hasta_que_llegue_algo():
    enviados = []
    c = ConfirmadorImpresion(configberry=Config(),
                             post=lambda url, **kw: enviados.append(url) or Respuesta())
    esperas = []
    tomar = c._cola.get

    def tomar_anotando(*args, **kwargs):
        esperas.append(kwargs.get("timeout", args[1] if len(args) > 1 else None))
        return tomar(*args, **kwargs)

    c._cola.get = tomar_anotando
    try:
        c.reportar_exito("j", TICKET, None, 1)
        assert _esperar(lambda: len(enviados) == 1)
        assert _esperar(lambda: len(esperas) == 2)
        time.sleep(0.2)

        assert esperas == [None, None], "tiene que esperar sin plazo, no sondear"
        assert c._worker.is_alive()
    finally:
        c.detener()


def test_detener_despierta_al_hilo_dormido_y_lo_termina():
    c = ConfirmadorImpresion(configberry=Config(), post=lambda url, **kw: Respuesta())
    c.reportar_exito("j", TICKET, None, 1)
    assert _esperar(lambda: c._cola.unfinished_tasks == 0)

    c.detener()
    c._worker.join(timeout=2.0)

    assert not c._worker.is_alive()


def test_detener_con_la_cola_llena_tambien_lo_termina():
    soltar, entro = threading.Event(), threading.Event()
    enviados = []

    def post_lento(url, **kw):
        entro.set()
        soltar.wait(timeout=5.0)
        enviados.append(kw["data"])
        return Respuesta()

    c = ConfirmadorImpresion(configberry=Config(), post=post_lento, max_cola=2)
    try:
        c.reportar_exito("j0", dict(TICKET, jobId="j0"), None, 1)
        assert entro.wait(timeout=2.0)
        for jid in ("j1", "j2"):
            c.reportar_exito(jid, dict(TICKET, jobId=jid), None, 1)

        c.detener()
    finally:
        soltar.set()
    c._worker.join(timeout=2.0)

    assert not c._worker.is_alive()
    assert len(enviados) == 1, "lo pendiente no se envía: detener es sin esperar"


def test_despues_de_detener_no_se_acepta_nada_mas():
    c = ConfirmadorImpresion(configberry=Config(), post=lambda url, **kw: Respuesta())
    c.detener()

    assert c.reportar_exito("j", TICKET, None, 1) is False
    assert c._worker is None


# ---------------------------------------------------------------- la conexión

class Servidor:
    """Servidor HTTP local que cuenta conexiones y pedidos."""

    def __init__(self):
        servidor = self

        class Pedido(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def setup(self):
                super().setup()
                servidor.conexiones += 1

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                servidor.pedidos += 1
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        self.conexiones = 0
        self.pedidos = 0
        self._http = ThreadingHTTPServer(("127.0.0.1", 0), Pedido)
        self._http.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self._http.server_address[1]
        threading.Thread(target=self._http.serve_forever, daemon=True).start()

    def apagar(self):
        self._http.shutdown()
        self._http.server_close()


@pytest.fixture
def servidor(monkeypatch):
    for variable in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    s = Servidor()
    yield s
    s.apagar()


def test_varias_confirmaciones_seguidas_usan_la_misma_conexion(servidor):
    c = ConfirmadorImpresion(configberry=Config(host=servidor.url))
    try:
        for n in range(4):
            c.reportar_exito("j%d" % n, dict(TICKET, jobId="j%d" % n), None, 1)
        assert _esperar(lambda: servidor.pedidos == 4)
    finally:
        c.detener()

    assert servidor.conexiones == 1


def test_despues_de_un_error_de_red_se_conecta_de_nuevo(servidor):
    """La conexión guardada puede haber quedado muerta (cambió la red del
    equipo): el reintento no puede volver a usarla."""
    cfg = Config(host=servidor.url)
    c = ConfirmadorImpresion(configberry=cfg, esperas=(0.01,))
    try:
        c.reportar_exito("j0", dict(TICKET, jobId="j0"), None, 1)
        assert _esperar(lambda: servidor.pedidos == 1)
        sesion = c._sesion

        def cortada(*args, **kwargs):
            raise OSError("Connection reset by peer")

        sesion.post = cortada
        c.reportar_exito("j1", dict(TICKET, jobId="j1"), None, 1)
        assert _esperar(lambda: servidor.pedidos == 2)
    finally:
        c.detener()

    assert c._sesion is not sesion
    assert servidor.conexiones == 2


def test_si_cambia_la_verificacion_tls_no_se_reusa_la_conexion(servidor):
    """Una conexión abierta sin verificar el certificado no puede servir para
    un envío que sí lo exige."""
    cfg = Config(host=servidor.url)
    c = ConfirmadorImpresion(configberry=cfg)
    try:
        c.reportar_exito("j0", dict(TICKET, jobId="j0"), None, 1)
        assert _esperar(lambda: servidor.pedidos == 1)
        cfg.verify = False
        c.reportar_exito("j1", dict(TICKET, jobId="j1"), None, 1)
        assert _esperar(lambda: servidor.pedidos == 2)
    finally:
        c.detener()

    assert servidor.conexiones == 2


def test_al_detener_se_suelta_la_conexion(servidor):
    c = ConfirmadorImpresion(configberry=Config(host=servidor.url))
    c.reportar_exito("j0", TICKET, None, 1)
    assert _esperar(lambda: servidor.pedidos == 1)

    c.detener()
    c._worker.join(timeout=2.0)

    assert c._sesion is None
