# coding=utf-8
"""
Una impresora que no responde no puede demorar a las demás.

El spooler durable drenaba TODA la cola con un solo hilo: mientras ese hilo
esperaba a una impresora colgada (el connect de python-escpos espera hasta
60 s), los tickets de las impresoras sanas quedaban detrás. Medido con tres
comandas para una impresora que no contesta y una para otra que anda: la de la
impresora sana salió a los 301 segundos.

Ahora cada impresora tiene su carril: se imprime de a un trabajo por impresora
(como siempre), pero las impresoras no se esperan entre sí.
"""

import sqlite3
import threading
import time

import pytest

from fiscalberry.common.print_spooler import DurablePrintSpooler


def _wait_until(predicate, timeout=5.0, interval=0.02):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "spool_carriles.db")


def test_una_impresora_colgada_no_demora_a_las_demas(db_path):
    """Con la cocina colgada, el ticket de la barra sale igual, enseguida."""
    cocina_colgada = threading.Event()
    impresos = []

    def print_fn(ticket):
        if ticket["printerName"] == "cocina":
            # Como un connect a una impresora que no contesta: no vuelve.
            cocina_colgada.wait(timeout=10.0)
            raise OSError("timed out")
        impresos.append(ticket["jobId"])

    sp = DurablePrintSpooler(print_fn, db_path=db_path, base_delay=0.05, idle_wait=0.05)
    try:
        for i in range(3):
            sp.enqueue(f"cocina-{i}", {"jobId": f"cocina-{i}", "printerName": "cocina"}, "cocina")
        sp.enqueue("barra-1", {"jobId": "barra-1", "printerName": "barra"}, "barra")

        assert _wait_until(lambda: impresos == ["barra-1"], timeout=2.0), (
            "el ticket de la barra quedó esperando a la cocina, que no responde")
    finally:
        cocina_colgada.set()
        sp.stop()


def test_los_que_llegan_despues_tampoco_esperan(db_path):
    """Un ticket que llega MIENTRAS otra impresora está colgada sale enseguida."""
    cocina_colgada = threading.Event()
    en_la_cocina = threading.Event()
    impresos = []

    def print_fn(ticket):
        if ticket["printerName"] == "cocina":
            en_la_cocina.set()
            cocina_colgada.wait(timeout=10.0)
            raise OSError("timed out")
        impresos.append(ticket["jobId"])

    sp = DurablePrintSpooler(print_fn, db_path=db_path, base_delay=0.05, idle_wait=5.0)
    try:
        sp.enqueue("cocina-1", {"jobId": "cocina-1", "printerName": "cocina"}, "cocina")
        assert en_la_cocina.wait(timeout=2.0)

        sp.enqueue("barra-1", {"jobId": "barra-1", "printerName": "barra"}, "barra")
        # idle_wait de 5 s: si el despachador no se despertara, esto no llega.
        assert _wait_until(lambda: impresos == ["barra-1"], timeout=2.0)
    finally:
        cocina_colgada.set()
        sp.stop()


def test_una_impresora_imprime_de_a_un_trabajo_y_en_orden(db_path):
    """Los carriles no cambian lo de siempre: por impresora, de a uno y en orden."""
    lock = threading.Lock()
    a_la_vez = {"ahora": 0, "maximo": 0}
    orden = []

    def print_fn(ticket):
        with lock:
            a_la_vez["ahora"] += 1
            a_la_vez["maximo"] = max(a_la_vez["maximo"], a_la_vez["ahora"])
        time.sleep(0.03)
        with lock:
            orden.append(ticket["jobId"])
            a_la_vez["ahora"] -= 1

    sp = DurablePrintSpooler(print_fn, db_path=db_path, idle_wait=0.05)
    try:
        esperado = [f"job-{i}" for i in range(6)]
        for jid in esperado:
            sp.enqueue(jid, {"jobId": jid, "printerName": "cocina"}, "cocina")
            time.sleep(0.002)  # created_at distinto: el orden es por llegada

        assert _wait_until(lambda: len(orden) == 6, timeout=5.0)
        assert orden == esperado
        assert a_la_vez["maximo"] == 1, "dos trabajos a la vez en la misma impresora"
    finally:
        sp.stop()


def test_dos_nombres_del_mismo_equipo_comparten_carril(db_path):
    """`cocina` y `comandas` pueden ser el mismo aparato: nunca a la vez.

    Dos conexiones simultáneas a una misma impresora mezclan los tickets o
    hacen que rechace una. Quien crea el spooler dice qué nombres son el mismo
    equipo con `lane_fn`.
    """
    lock = threading.Lock()
    a_la_vez = {"ahora": 0, "maximo": 0}
    impresos = []

    def print_fn(ticket):
        with lock:
            a_la_vez["ahora"] += 1
            a_la_vez["maximo"] = max(a_la_vez["maximo"], a_la_vez["ahora"])
        time.sleep(0.05)
        with lock:
            impresos.append(ticket["jobId"])
            a_la_vez["ahora"] -= 1

    mismo_equipo = {"cocina": "192.168.0.50:9100", "comandas": "192.168.0.50:9100"}
    sp = DurablePrintSpooler(print_fn, db_path=db_path, idle_wait=0.05,
                             lane_fn=lambda nombre: mismo_equipo.get(nombre, nombre))
    try:
        for i in range(3):
            sp.enqueue(f"c-{i}", {"jobId": f"c-{i}", "printerName": "cocina"}, "cocina")
            sp.enqueue(f"m-{i}", {"jobId": f"m-{i}", "printerName": "comandas"}, "comandas")

        assert _wait_until(lambda: len(impresos) == 6, timeout=5.0)
        assert a_la_vez["maximo"] == 1
    finally:
        sp.stop()


def test_un_lane_fn_que_falla_no_frena_la_cola(db_path):
    """Si no se puede averiguar el equipo, el carril es el nombre de la impresora."""
    impresos = []

    def lane_fn(nombre):
        raise RuntimeError("config.ini ilegible")

    sp = DurablePrintSpooler(lambda t: impresos.append(t["jobId"]), db_path=db_path,
                             idle_wait=0.05, lane_fn=lane_fn)
    try:
        sp.enqueue("job-1", {"jobId": "job-1", "printerName": "cocina"}, "cocina")
        assert _wait_until(lambda: impresos == ["job-1"], timeout=2.0)
    finally:
        sp.stop()


def test_stop_espera_a_todas_las_impresoras_en_vuelo(db_path):
    """El cierre ordenado espera a cada trabajo que ya se estaba imprimiendo."""
    soltar = threading.Event()
    empezaron = []
    terminaron = []

    def print_fn(ticket):
        empezaron.append(ticket["jobId"])
        soltar.wait(timeout=5.0)
        time.sleep(0.05)
        terminaron.append(ticket["jobId"])

    sp = DurablePrintSpooler(print_fn, db_path=db_path, idle_wait=0.05)
    sp.enqueue("cocina-1", {"jobId": "cocina-1", "printerName": "cocina"}, "cocina")
    sp.enqueue("barra-1", {"jobId": "barra-1", "printerName": "barra"}, "barra")
    assert _wait_until(lambda: len(empezaron) == 2, timeout=2.0), (
        "las dos impresoras tendrían que estar imprimiendo a la vez")

    threading.Timer(0.1, soltar.set).start()
    sp.stop(timeout=5.0)

    assert sorted(terminaron) == ["barra-1", "cocina-1"]
    # Los dos quedaron registrados como impresos antes de cerrar la base.
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    finally:
        conn.close()


def test_stop_no_se_cuelga_si_una_impresora_no_vuelve(db_path):
    """Si un trabajo no termina dentro del plazo, stop() vuelve igual."""
    colgada = threading.Event()

    def print_fn(ticket):
        colgada.wait(timeout=10.0)

    sp = DurablePrintSpooler(print_fn, db_path=db_path, idle_wait=0.05)
    sp.enqueue("cocina-1", {"jobId": "cocina-1", "printerName": "cocina"}, "cocina")
    time.sleep(0.2)

    t0 = time.time()
    sp.stop(timeout=0.3)
    assert time.time() - t0 < 2.0
    colgada.set()


# ---------------------------------------------------------------------------
# Usar una impresora por fuera de la cola: ocupar()
# ---------------------------------------------------------------------------

@pytest.fixture
def cocina(db_path):
    """Un spooler con el control de cuándo termina la primera comanda, "c-0"."""
    class Cocina:
        def __init__(self):
            self.impresos = []
            self.saliendo, self.soltar = threading.Event(), threading.Event()
            self.sp = DurablePrintSpooler(self.imprimir, db_path=db_path, idle_wait=0.05)

        def imprimir(self, ticket):
            if ticket["jobId"] == "c-0":
                self.saliendo.set()
                self.soltar.wait(timeout=10.0)
            self.impresos.append(ticket["jobId"])

        def comanda(self, jid, impresora="cocina"):
            self.sp.enqueue(jid, {"jobId": jid, "printerName": impresora}, impresora)
            time.sleep(0.002)  # created_at distinto: el orden es por llegada

    c = Cocina()
    yield c
    c.soltar.set()
    c.sp.stop()


def test_ocupar_espera_a_la_que_esta_saliendo_y_respeta_el_orden(cocina):
    cocina.sp._idle_wait = 5.0      # la de siempre: si ocupar() no avisa al soltar, se nota
    cocina.comanda("c-0")
    assert cocina.saliendo.wait(timeout=2.0)
    for jid in ("c-1", "c-2", "c-3"):
        cocina.comanda(jid)
    threading.Timer(0.2, cocina.soltar.set).start()

    inicio = time.monotonic()
    with cocina.sp.ocupar("cocina", espera=5.0, tope=10.0) as libre:
        assert libre is True
        assert time.monotonic() - inicio < 2.0       # entra apenas termina
        # Terminó la que estaba saliendo, y es el turno de quien lo pidió.
        assert cocina.impresos == ["c-0"]
        cocina.comanda("barra-1", "barra")
        assert _wait_until(lambda: "barra-1" in cocina.impresos, timeout=2.0)
        time.sleep(0.2)
        assert cocina.impresos == ["c-0", "barra-1"]

    assert _wait_until(lambda: len(cocina.impresos) == 5, timeout=2.0)
    assert cocina.impresos == ["c-0", "barra-1", "c-1", "c-2", "c-3"]


def test_si_no_se_libera_a_tiempo_no_queda_ocupada(cocina):
    cocina.comanda("c-0")
    assert cocina.saliendo.wait(timeout=2.0)

    inicio = time.monotonic()
    with cocina.sp.ocupar("cocina", espera=0.2, tope=10.0) as libre:
        assert libre is False
    assert 0.2 <= time.monotonic() - inicio < 2.0

    cocina.comanda("c-1")
    cocina.soltar.set()
    assert _wait_until(lambda: cocina.impresos == ["c-0", "c-1"], timeout=2.0)


def test_un_error_no_deja_ocupada_la_impresora(cocina):
    with pytest.raises(OSError):
        with cocina.sp.ocupar("cocina", espera=1.0, tope=10.0):
            raise OSError("se cortó")
    cocina.comanda("c-1")
    assert _wait_until(lambda: cocina.impresos == ["c-1"], timeout=2.0)


def test_quien_la_ocupa_y_se_cuelga_no_frena_las_comandas_sin_fin(cocina):
    colgada = cocina.sp.ocupar("cocina", espera=1.0, tope=0.3)
    assert colgada.__enter__() is True
    cocina.comanda("c-1")
    time.sleep(0.1)
    assert cocina.impresos == []
    assert _wait_until(lambda: cocina.impresos == ["c-1"], timeout=2.0)

    # Volvió tarde: no puede soltar la impresora que ahora ocupa otro.
    with cocina.sp.ocupar("cocina", espera=1.0, tope=10.0) as libre:
        assert libre is True
        colgada.__exit__(None, None, None)
        with cocina.sp.ocupar("cocina", espera=0.0, tope=10.0) as libre_para_otro:
            assert libre_para_otro is False
        cocina.comanda("c-2")
        time.sleep(0.2)
        assert cocina.impresos == ["c-1"]
    assert _wait_until(lambda: cocina.impresos == ["c-1", "c-2"], timeout=2.0)


# ---------------------------------------------------------------------------
# Carril = aparato físico (ComandosHandler._carril_de_impresora)
# ---------------------------------------------------------------------------

@pytest.fixture
def impresoras(monkeypatch):
    """Reemplaza el config.ini por un diccionario de impresoras."""
    from fiscalberry.common import ComandosHandler as CH

    secciones = {}

    class ConfigDePrueba:
        def get_config_for_printer(self, nombre):
            return secciones[nombre]

    monkeypatch.setattr(CH, "configberry", ConfigDePrueba())
    return secciones


def test_dos_nombres_con_la_misma_ip_son_el_mismo_carril(impresoras):
    from fiscalberry.common.ComandosHandler import _carril_de_impresora

    impresoras["cocina"] = {"driver": "Network", "host": "192.168.0.50", "port": "9100"}
    impresoras["comandas"] = {"driver": "network", "host": "192.168.0.50"}  # puerto por defecto
    impresoras["barra"] = {"driver": "Network", "host": "192.168.0.51", "port": "9100"}

    assert _carril_de_impresora("cocina") == _carril_de_impresora("comandas")
    assert _carril_de_impresora("cocina") != _carril_de_impresora("barra")


def test_misma_ip_y_otro_puerto_son_carriles_distintos(impresoras):
    from fiscalberry.common.ComandosHandler import _carril_de_impresora

    impresoras["a"] = {"driver": "Network", "host": "192.168.0.50", "port": "9100"}
    impresoras["b"] = {"driver": "Network", "host": "192.168.0.50", "port": "9101"}

    assert _carril_de_impresora("a") != _carril_de_impresora("b")


@pytest.mark.parametrize("una, otra", [
    ({"driver": "Usb", "idVendor": "0x04B8", "idProduct": "0x0202"},
     {"driver": "Usb", "idVendor": "0x04b8", "idProduct": "0x0202", "out_ep": "0x01"}),
    ({"driver": "Bluetooth", "mac_address": "00:11:22:AA:BB:CC"},
     {"driver": "Bluetooth", "macAddress": "00:11:22:aa:bb:cc"}),
    ({"driver": "Win32Raw", "printer_name": "EPSON TM-T20"},
     {"driver": "Win32Raw", "printer_name": "epson tm-t20"}),
    ({"driver": "Serial", "devfile": "/dev/ttyUSB0"},
     {"driver": "Serial", "devfile": "/dev/ttyUSB0", "baudrate": "9600"}),
    # La misma cola de Linux, con los dos drivers que la usan.
    ({"driver": "LP", "printer_name": "Cocina"},
     {"driver": "Cups", "printer_name": "cocina"}),
    # El driver lee los dos números en hexadecimal, con 0x o sin él.
    ({"driver": "UsbPrint", "idVendor": "04B8", "idProduct": "e15"},
     {"driver": "UsbPrint", "idVendor": "0x04b8", "idProduct": "0x0e15"}),
])
def test_el_mismo_aparato_con_otro_nombre_comparte_carril(impresoras, una, otra):
    from fiscalberry.common.ComandosHandler import _carril_de_impresora

    impresoras["uno"], impresoras["dos"] = una, otra

    assert _carril_de_impresora("uno") == _carril_de_impresora("dos")


def test_sin_destino_reconocible_el_carril_es_el_nombre(impresoras):
    from fiscalberry.common.ComandosHandler import _carril_de_impresora

    impresoras["prueba"] = {"driver": "Dummy"}
    impresoras["sin_ip"] = {"driver": "Network"}

    assert _carril_de_impresora("prueba") == "prueba"
    assert _carril_de_impresora("sin_ip") == "sin_ip"
    # Impresora que no está en el config.ini: no lanza, el spooler sigue.
    assert _carril_de_impresora("no_existe") == "no_existe"
