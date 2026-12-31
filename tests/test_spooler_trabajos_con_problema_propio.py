# coding=utf-8
"""
Los tickets que fallan por lo suyo no pueden frenar a una impresora que anda.

Con un solo ticket malo ya andaba: tras el primer fallo se prueba enseguida con
otro. Con dos o más, la impresora llegaba a "dos fallos seguidos", se la daba
por caída y esperaba 20 o 30 segundos; el ticket bueno que salía después
borraba esa espera, los malos volvían a probarse primero y todo se repetía:
una impresora sana sacaba un ticket cada 20 a 30 segundos mientras los malos
siguieran en la cola (horas).

Ahora un trabajo que ya había fallado y vuelve a fallar justo después de que
la impresora imprimió otro queda apartado: se sigue reintentando, pero solo
cuando no hay nada más para esa impresora, y sus fallos no la frenan.
"""

import threading
import time

import pytest

from fiscalberry.common.print_spooler import DurablePrintSpooler


# Estos tests miran cómo se reparten los intentos mientras un trabajo sigue en
# la cola, no cuándo se lo borra. Van con el tope que había hasta la 3.7.2 (mil
# intentos) para que nada se borre en el medio; el de ahora, tres, tiene sus
# tests en test_spooler_tres_intentos.py.
SIN_TOPE = 1000


def _wait_until(predicate, timeout=5.0, interval=0.01):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "spool_propios.db")


class Cocina:
    """Impresora sana: imprime todo menos los tickets de `malos`."""

    def __init__(self, malos):
        self.malos = set(malos)
        self.intentos = []
        self.impresos = []
        self.caida = False

    def __call__(self, ticket):
        n = ticket["n"]
        self.intentos.append(n)
        if self.caida or n in self.malos:
            raise RuntimeError("este ticket no sale")
        self.impresos.append(n)


def _encolar(sp, nombres):
    for n in nombres:
        sp.enqueue(n, {"n": n, "jobId": n}, "cocina")


def _apartar_a_los_malos(sp, cocina, malos):
    """Deja la cola con los malos ya reconocidos como tales."""
    _encolar(sp, malos + ["b0", "b1", "b2", "b3"])
    assert _wait_until(lambda: cocina.impresos == ["b0", "b1", "b2", "b3"], timeout=6.0)


def test_dos_tickets_malos_no_frenan_a_los_buenos_que_llegan_despues(db_path):
    cocina = Cocina(["m0", "m1"])
    sp = DurablePrintSpooler(cocina, db_path=db_path, base_delay=0.2, max_delay=0.4, max_attempts=SIN_TOPE)
    try:
        _apartar_a_los_malos(sp, cocina, ["m0", "m1"])
        buenos = ["c%d" % i for i in range(10)]
        t0 = time.monotonic()

        _encolar(sp, buenos)

        assert _wait_until(lambda: cocina.impresos[4:] == buenos, timeout=5.0)
        # Antes: una espera de 0,4 s por cada ticket bueno (más de 4 s).
        assert time.monotonic() - t0 < 1.0
        assert sp.pending_count() == 2
    finally:
        sp.stop()


def test_un_ticket_bueno_que_llega_suelto_no_espera_a_los_malos(db_path):
    """Con solo los malos en la cola, la impresora no puede quedar "caída"."""
    cocina = Cocina(["m0", "m1", "m2"])
    sp = DurablePrintSpooler(cocina, db_path=db_path, base_delay=0.2, max_delay=0.4, max_attempts=SIN_TOPE)
    try:
        _apartar_a_los_malos(sp, cocina, ["m0", "m1", "m2"])
        for n in ("s1", "s2", "s3"):
            time.sleep(0.25)            # los malos siguen fallando en el medio
            t0 = time.monotonic()
            _encolar(sp, [n])
            assert _wait_until(lambda: cocina.impresos[-1] == n, timeout=2.0)
            assert time.monotonic() - t0 < 0.2, n
    finally:
        sp.stop()


def test_los_apartados_se_prueban_de_a_uno_por_espera(db_path):
    cocina = Cocina(["m0", "m1", "m2", "m3"])
    sp = DurablePrintSpooler(cocina, db_path=db_path, base_delay=0.2, max_delay=0.2, max_attempts=SIN_TOPE)
    try:
        _apartar_a_los_malos(sp, cocina, ["m0", "m1", "m2", "m3"])
        antes = len(cocina.intentos)

        time.sleep(1.0)

        # Una prueba por espera entre los cuatro, no cuatro por espera.
        assert len(cocina.intentos) - antes <= 7, cocina.intentos[antes:]
    finally:
        sp.stop()


def test_con_la_impresora_caida_los_apartados_no_suman_pruebas(db_path):
    """Una prueba por espera para la impresora, no una más por los apartados."""
    cocina = Cocina(["m0", "m1"])
    sp = DurablePrintSpooler(cocina, db_path=db_path, base_delay=0.2, max_delay=0.2, max_attempts=SIN_TOPE)
    try:
        _apartar_a_los_malos(sp, cocina, ["m0", "m1"])
        cocina.caida = True
        _encolar(sp, ["n0", "n1", "n2"])
        assert _wait_until(lambda: cocina.intentos[-2:] == ["n0", "n1"])
        antes = len(cocina.intentos)

        time.sleep(0.7)

        despues = cocina.intentos[antes:]
        assert 2 <= len(despues) <= 4, despues
        assert not {"m0", "m1"} & set(despues), despues
    finally:
        sp.stop()


def test_un_apartado_que_deja_de_fallar_se_imprime(db_path):
    cocina = Cocina(["m0", "m1"])
    sp = DurablePrintSpooler(cocina, db_path=db_path, base_delay=0.05, max_delay=0.05, max_attempts=SIN_TOPE)
    try:
        _apartar_a_los_malos(sp, cocina, ["m0", "m1"])

        cocina.malos.clear()

        assert _wait_until(lambda: sp.pending_count() == 0, timeout=3.0)
        assert sorted(cocina.impresos[4:]) == ["m0", "m1"]
    finally:
        sp.stop()


def test_los_apartados_tambien_se_dan_por_perdidos(db_path):
    cocina = Cocina(["m0", "m1"])
    finales = []
    sp = DurablePrintSpooler(cocina, db_path=db_path, base_delay=0.02, max_delay=0.02,
                             max_attempts=8,
                             on_failure=lambda *a: a[4] and finales.append(a[0]))
    try:
        _apartar_a_los_malos(sp, cocina, ["m0", "m1"])

        assert _wait_until(lambda: sorted(finales) == ["m0", "m1"], timeout=5.0)
        assert sp.pending_count() == 0

        # Dados por perdidos, ya no molestan: lo nuevo sale enseguida.
        _encolar(sp, ["z"])
        assert _wait_until(lambda: cocina.impresos[-1] == "z", timeout=2.0)
    finally:
        sp.stop()


def test_descartar_la_cola_tambien_olvida_a_los_apartados(db_path):
    cocina = Cocina(["m0", "m1"])
    sp = DurablePrintSpooler(cocina, db_path=db_path, base_delay=0.05, max_delay=0.05, max_attempts=SIN_TOPE)
    try:
        _apartar_a_los_malos(sp, cocina, ["m0", "m1"])
        assert sorted(sp.discard_all()) == ["m0", "m1"]

        # El mismo jobId vuelve a entrar (se descartó a propósito) y ya anda.
        cocina.malos.clear()
        _encolar(sp, ["m0", "x"])

        assert _wait_until(lambda: cocina.impresos[4:] == ["m0", "x"], timeout=2.0), \
            "un trabajo nuevo no hereda el apartado del que se descartó"
    finally:
        sp.stop()


def test_una_falla_pasajera_no_aparta_al_trabajo(db_path):
    """Falla una vez, sale otro, y al reintento imprime: sigue en su lugar."""
    fallar = {"a"}
    impresos = []

    def print_fn(ticket):
        n = ticket["n"]
        if n in fallar:
            fallar.discard(n)
            raise OSError("timed out")
        impresos.append(n)

    sp = DurablePrintSpooler(print_fn, db_path=db_path, base_delay=1000.0, max_delay=1000.0, max_attempts=SIN_TOPE)
    try:
        _encolar(sp, ["a", "b", "c", "d"])

        assert _wait_until(lambda: len(impresos) == 4, timeout=2.0)
        assert impresos == ["b", "a", "c", "d"]
    finally:
        sp.stop()


def test_una_impresora_que_se_vuelve_a_caer_no_recibe_una_rafaga(db_path):
    """Tras una caída todos los que esperaban ya tienen fallos contados. Si la
    impresora imprime uno y se cae otra vez, no se los prueba a todos seguidos."""
    cocina = Cocina([])
    cocina.caida = True
    sp = DurablePrintSpooler(cocina, db_path=db_path, base_delay=1000.0, max_delay=1000.0, max_attempts=SIN_TOPE)
    try:
        _encolar(sp, ["j%02d" % i for i in range(20)])
        assert _wait_until(lambda: len(cocina.intentos) == 2)

        soltar = threading.Event()
        original = cocina.__call__

        def imprime_uno_y_se_cae(ticket):
            if not soltar.is_set():
                soltar.set()
                cocina.caida = False
                try:
                    return original(ticket)
                finally:
                    cocina.caida = True
            return original(ticket)

        sp._print_fn = imprime_uno_y_se_cae
        sp.retry_now()

        assert _wait_until(lambda: len(cocina.impresos) == 1)
        time.sleep(0.3)
        # El que imprimió, y como mucho tres pruebas antes de volver a esperar.
        assert len(cocina.intentos) <= 2 + 1 + 3, cocina.intentos
        assert sp.pending_count() == 19
    finally:
        sp.stop()


# ------------------------------------------------------ cuándo se da por perdido

def test_el_plazo_para_darlo_por_perdido_no_depende_de_cuanto_tarda_cada_intento(db_path):
    """El plazo es max_attempts × max_delay de impresora caída. Un intento que
    tarda en rendirse (el timeout de una impresora apagada) es tiempo de
    impresora caída igual que la espera: antes no se contaba, y con intentos de
    10 s los tickets se daban por perdidos unas 3 horas más tarde."""
    intentos = []

    def print_fn(ticket):
        intentos.append(ticket["n"])
        time.sleep(0.1)
        raise OSError("timed out")

    finales = []
    sp = DurablePrintSpooler(print_fn, db_path=db_path, base_delay=0.1, max_delay=0.1,
                             max_attempts=12,
                             on_failure=lambda *a: a[4] and finales.append(a[0]))
    try:
        t0 = time.monotonic()
        _encolar(sp, ["a", "b", "c"])

        assert _wait_until(lambda: sp.pending_count() == 0, timeout=5.0)
        # Cada vuelta dura 0,2 s (0,1 de intento y 0,1 de espera) y vale por
        # dos: 6 intentos reales y ~1,2 s, no 12 intentos y ~2,4 s.
        assert len(intentos) <= 8, intentos
        assert time.monotonic() - t0 < 1.9
        # El aviso de cada ticket sale después de anotarlo como perdido.
        assert _wait_until(lambda: sorted(finales) == ["a", "b", "c"], timeout=2.0), finales
    finally:
        sp.stop()


def test_un_intento_que_tarda_poco_no_adelanta_el_plazo(db_path):
    """Con fallas instantáneas (conexión rechazada) cada intento vale por uno."""
    intentos = []

    def print_fn(ticket):
        intentos.append(ticket["n"])
        raise OSError("connection refused")

    sp = DurablePrintSpooler(print_fn, db_path=db_path, base_delay=0.01, max_delay=0.2,
                             max_attempts=6)
    try:
        _encolar(sp, ["a"])

        assert _wait_until(lambda: sp.pending_count() == 0, timeout=5.0)
        assert len(intentos) == 6
    finally:
        sp.stop()
