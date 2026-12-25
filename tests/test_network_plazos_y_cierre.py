# coding=utf-8
"""
Impresoras de red: el plazo es por avance, y una que cierra al conectar no
pierde el ticket.

Dos problemas que solo se ven con un socket TCP de verdad:

- El `timeout` de la impresora (10 s si la sección no trae uno) era el plazo
  para mandar el ticket ENTERO: socket.sendall() lo cuenta desde que empieza.
  Una impresora que imprime despacio un ticket largo se cortaba a los 10 s con
  parte ya impresa, y el reintento volvía a imprimir el comienzo. Ahora es el
  plazo sin avanzar: se manda por tandas y cada una tiene el suyo.

- Una impresora ocupada acepta la conexión y la cierra. El primer envío entra
  igual al buffer del sistema, sin error, y recién el segundo falla: parecía un
  ticket cortado a medias (que no se reintenta) cuando no había salido nada.
  Ahora se mira antes del primer byte si la impresora ya cerró.
"""

import socket
import struct
import threading
import time

import pytest

from fiscalberry.common import ComandosHandler as ch
from fiscalberry.common.confirmacion_impresion import errores_en_resultado
from fiscalberry.common.printer_health import PrinterHealth

COMANDA = {"printComanda": {"comanda": {"id": 7, "platos": [{"cant": 1, "nombre": "Milanesa"}]}}}


class Impresora:
    """Impresora de red en localhost. `al_conectar(conexion)` decide qué hace."""

    def __init__(self, al_conectar, buffer_chico=False):
        self.al_conectar = al_conectar
        self.recibido = bytearray()
        self.conexiones = 0
        self._escucha = socket.socket()
        if buffer_chico:        # lo heredan las conexiones aceptadas
            self._escucha.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        self._escucha.bind(("127.0.0.1", 0))
        self._escucha.listen(5)
        self.puerto = self._escucha.getsockname()[1]
        self.cerrar = threading.Event()
        threading.Thread(target=self._aceptar, daemon=True).start()

    def _aceptar(self):
        while True:
            try:
                conexion, _ = self._escucha.accept()
            except OSError:
                return
            self.conexiones += 1
            try:
                self.al_conectar(self, conexion)
            finally:
                conexion.close()

    def leer_todo(self, conexion, pausa=0.0, de_a=65536):
        while not self.cerrar.is_set():
            datos = conexion.recv(de_a)
            if not datos:
                return
            self.recibido += datos
            if pausa:
                time.sleep(pausa)

    def apagar(self):
        self.cerrar.set()
        self._escucha.close()


def _cierra(impresora, conexion):
    pass                        # close() sin leer nada: FIN


def _corta(impresora, conexion):
    conexion.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))   # RST


def _lee(impresora, conexion):
    impresora.leer_todo(conexion)


def _saluda_y_lee(impresora, conexion):
    conexion.sendall(b"\x12")   # un byte de estado que nadie pidió
    impresora.leer_todo(conexion)


def _lee_despacio(impresora, conexion):
    impresora.leer_todo(conexion, pausa=0.02, de_a=16384)


def _no_lee(impresora, conexion):
    impresora.cerrar.wait(10.0)


@pytest.fixture
def impresora(monkeypatch):
    creadas = []

    def crear(al_conectar, timeout=None, **kw):
        imp = Impresora(al_conectar, **kw)
        creadas.append(imp)
        seccion = {"driver": "Network", "host": "127.0.0.1", "port": str(imp.puerto)}
        if timeout is not None:
            seccion["timeout"] = str(timeout)
        monkeypatch.setattr(ch.configberry, "get_config_for_printer", lambda nombre: seccion)
        imp.seccion = seccion
        return imp

    monkeypatch.setattr(ch.PrinterErrorDetector, "detect_and_publish_error",
                        classmethod(lambda cls, **kw: ("X", "x")))
    salud = PrinterHealth(publicar=lambda **kw: None)
    monkeypatch.setattr(ch, "get_printer_health", lambda: salud)
    crear.salud = salud
    yield crear
    for imp in creadas:
        imp.apagar()


def _ticket():
    return dict(COMANDA, printerName="cocina", jobId="j1")


# --------------------------------------------- la impresora cierra al conectar

@pytest.mark.parametrize("al_conectar", [_cierra, _corta], ids=["FIN", "RST"])
def test_si_la_impresora_acepta_y_cierra_el_ticket_json_se_reintenta(impresora, al_conectar):
    imp = impresora(al_conectar)

    with pytest.raises(Exception) as error:
        ch._spooler_print_fn(_ticket())

    assert not isinstance(error.value, ch.PermanentJobError)
    assert imp.recibido == b"", "no salió nada: reintentar no duplica"
    assert [p["impresora"] for p in impresora.salud.problemas()] == ["cocina"]


@pytest.mark.parametrize("al_conectar", [_lee, _saluda_y_lee], ids=["callada", "manda-estado"])
def test_una_impresora_que_anda_imprime_el_ticket_json_entero(impresora, al_conectar):
    imp = impresora(al_conectar)

    resultado = ch._spooler_print_fn(_ticket())

    assert errores_en_resultado(resultado) == []
    assert _wait_until(lambda: b"Milanesa" in imp.recibido)
    assert imp.conexiones == 1
    assert impresora.salud.problemas() == []


# --------------------------------------------------- el plazo es por avance

def _driver(imp):
    driver, _, _, _ = ch.build_driver(imp.seccion)
    driver.open()
    # Con los buffers del sistema (varios MB en localhost) el envío nunca espera.
    driver.device.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
    return driver


def test_un_ticket_largo_en_una_impresora_lenta_no_se_corta_por_el_plazo(impresora):
    """Tarda varias veces el plazo en salir, pero nunca deja de avanzar."""
    imp = impresora(_lee_despacio, timeout=0.2, buffer_chico=True)
    datos = bytes(range(256)) * 1024            # 256 KB
    driver = _driver(imp)
    try:
        t0 = time.monotonic()
        driver._raw(datos)
        tardo = time.monotonic() - t0
    finally:
        driver.close()

    assert tardo > 0.4, "si no tardó más que el plazo, no prueba nada (%.2fs)" % tardo
    assert _wait_until(lambda: len(imp.recibido) == len(datos))
    assert bytes(imp.recibido) == datos


def test_una_impresora_que_deja_de_leer_corta_al_plazo(impresora):
    imp = impresora(_no_lee, timeout=0.3, buffer_chico=True)
    driver = _driver(imp)
    try:
        t0 = time.monotonic()
        with pytest.raises(socket.timeout):
            driver._raw(b"x" * (4 * 1024 * 1024))
        assert time.monotonic() - t0 < 2.0
    finally:
        driver.close()


def test_sin_timeout_en_la_seccion_el_plazo_sin_avanzar_es_el_de_fiscalberry(impresora):
    imp = impresora(_lee)

    driver, _, opciones, _ = ch.build_driver(imp.seccion)

    assert opciones["timeout"] == ch.TIMEOUT_NETWORK == 10.0
    assert isinstance(driver, ch.printer.Network), "el corte tras un printRaw lo sigue mirando"


def _wait_until(predicate, timeout=5.0, interval=0.01):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()
