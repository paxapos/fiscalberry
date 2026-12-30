# coding=utf-8
"""
printRaw por Network (paxapos/fiscalberry#223): si la impresora corta la
conexión antes de leer todo el ticket, no puede darse por impreso. Tampoco se
reintenta: el ticket ya se mandó entero, y hay impresoras que cortan así
DESPUÉS de imprimirlo. Reintentando, una comanda salía una y otra vez.

sendall() vuelve apenas los bytes entran al buffer del socket, así que el corte
no se ve al escribir. Una impresora sana que no contesta ni cierra, o que cierra
después de leer todo, sigue siendo OK.
"""

import base64
import gzip
import socket
import struct
import threading
import time

import pytest

from fiscalberry.common import ComandosHandler as ch
from fiscalberry.common import printer_health as ph
from fiscalberry.common.print_spooler import DurablePrintSpooler

TICKET = b"\x1b@" + b"REMITO 0001-00001234\n" * 22 + b"\x1dV\x00"


class Impresora:
    """Impresora de red falsa en 127.0.0.1: lee hasta `lee` bytes y cierra; sin
    `lee`, hasta que el cliente cierra. Si cierra con datos sin leer, el sistema
    le manda un RST al cliente. Con `fin`, antes de cerrar hace shutdown(), y el
    cliente recibe un FIN y enseguida el RST."""

    def __init__(self, lee=None, fin=False):
        self.fin = fin
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port = self.srv.getsockname()[1]
        self.recibido = b""
        self.hilo = threading.Thread(target=self._atender, args=(lee,), daemon=True)
        self.hilo.start()

    def _atender(self, lee):
        conn, _ = self.srv.accept()
        with conn:
            while lee is None or len(self.recibido) < lee:
                trozo = conn.recv(lee - len(self.recibido) if lee else 4096)
                if not trozo:
                    break
                self.recibido += trozo
            if self.fin:
                conn.shutdown(socket.SHUT_RDWR)
        self.srv.close()


@pytest.fixture
def imprimir(monkeypatch):
    monkeypatch.setattr(ch.PrinterErrorDetector, "detect_and_publish_error",
                        classmethod(lambda cls, **kw: ("X", "x")))

    def imprimir(impresora):
        monkeypatch.setattr(ch.configberry, "get_config_for_printer", lambda nombre: {
            "driver": "Network", "host": "127.0.0.1", "port": str(impresora.port), "timeout": "5"})
        cmd = {"data": base64.b64encode(gzip.compress(TICKET)).decode()}
        return ch.runTraductor({"printerName": "caja", "printRaw": cmd}, None)

    return imprimir


@pytest.mark.parametrize("fin", [False, True], ids=["rst", "fin-y-rst"])
def test_corte_a_mitad_no_se_da_por_impreso(imprimir, fin):
    impresora = Impresora(lee=200, fin=fin)

    with pytest.raises(ph.ImpresionSinConfirmar):
        imprimir(impresora)
    assert len(impresora.recibido) == 200


@pytest.mark.parametrize("lee, fin", [(None, False), (len(TICKET), False), (len(TICKET), True)],
                         ids=["no-contesta", "cierra-tras-leer-todo", "fin-tras-leer-todo"])
def test_impresora_sana_es_ok(imprimir, lee, fin):
    impresora = Impresora(lee=lee, fin=fin)

    rta = imprimir(impresora)

    impresora.hilo.join(2)
    assert rta["result"] == "ok"
    assert impresora.recibido == TICKET


class ImpresoraQueCortaDeGolpe:
    """Lee e imprime cada ticket entero y cierra con RST. Con `ocupada`, a las
    primeras N conexiones las cierra sin leer nada."""

    def __init__(self, ocupada=0):
        self.ocupada = ocupada
        self.impresos = []
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._atender, daemon=True).start()

    def _atender(self):
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            with conn:
                if self.ocupada:
                    self.ocupada -= 1
                    continue
                datos = b""
                while len(datos) < len(TICKET):
                    datos += conn.recv(4096)
                self.impresos.append(datos)
                conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))


@pytest.fixture
def en_el_spooler(monkeypatch, tmp_path):
    """Pasa un printRaw por el spooler y devuelve (fallos, exitos, health, spooler)."""
    monkeypatch.setattr(ch.PrinterErrorDetector, "detect_and_publish_error",
                        classmethod(lambda cls, **kw: ("X", "x")))
    health = ph.PrinterHealth(publicar=lambda **k: None)
    monkeypatch.setattr(ch, "get_printer_health", lambda: health)
    spoolers = []

    def correr(impresora):
        monkeypatch.setattr(ch.configberry, "get_config_for_printer", lambda nombre: {
            "driver": "Network", "host": "127.0.0.1", "port": str(impresora.port), "timeout": "5"})
        fallos, exitos = [], []
        sp = DurablePrintSpooler(ch._spooler_print_fn, db_path=str(tmp_path / "s.db"),
                                 base_delay=0.01, max_delay=0.02, idle_wait=0.02,
                                 on_success=lambda *a: exitos.append(a),
                                 on_failure=lambda *a: fallos.append(a))
        spoolers.append(sp)
        ticket = {"printerName": "caja", "jobId": "comanda-1",
                  "printRaw": {"data": base64.b64encode(gzip.compress(TICKET)).decode()}}
        sp.enqueue("comanda-1", ticket, "caja")
        fin = time.time() + 10
        while time.time() < fin and not exitos and not any(f[4] for f in fallos):
            time.sleep(0.01)
        # Una reentrega del mismo trabajo por MQTT tampoco puede imprimirlo otra vez.
        sp.enqueue("comanda-1", ticket, "caja")
        time.sleep(0.8)
        return fallos, exitos, health

    yield correr
    for sp in spoolers:
        sp.stop()


def test_impresora_que_corta_despues_de_imprimir_no_repite_el_ticket(en_el_spooler):
    impresora = ImpresoraQueCortaDeGolpe()

    fallos, _, health = en_el_spooler(impresora)

    assert impresora.impresos == [TICKET], "sale una sola vez"
    assert [f[4] for f in fallos] == [True], "se avisa al servidor, sin reintento"
    assert [p["tipo"] for p in health.problemas()] == [ph.SIN_CONFIRMAR]


def test_impresora_ocupada_que_cierra_sin_leer_se_reintenta(en_el_spooler):
    """No recibió nada: reintentar no duplica, y no hacerlo perdería la comanda."""
    impresora = ImpresoraQueCortaDeGolpe(ocupada=2)

    fallos, _, _ = en_el_spooler(impresora)

    assert [f[4] for f in fallos] == [False, False, True]
    assert impresora.impresos == [TICKET]
