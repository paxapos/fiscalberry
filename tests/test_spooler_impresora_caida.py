# coding=utf-8
"""
Una impresora caída no puede costar más que un intento cada tanto.

Antes cada trabajo reintentaba por su cuenta: con la cocina apagada y 50
comandas en la cola eran 50 intentos (cada uno con su hilo, su escritura en
disco y su línea de log) cada 30 segundos, casi todos sin tocar la impresora.
Medido: 976 intentos en 10 minutos, 14 reales. El log de 4 MB se pisaba en
horas y se perdía el rastro de las caídas de conexión.

Ahora la espera es del aparato (el carril), no del trabajo: con la impresora
caída se prueba con UN trabajo por espera, haya los que haya en la cola. Lo que
no cambia: un trabajo que falla solo no frena a los demás de su impresora, y
cada trabajo se da por perdido al mismo tiempo que antes.
"""

import logging
import sqlite3
import threading
import time

import pytest

from fiscalberry.common import print_spooler as ps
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
    return str(tmp_path / "spool_caida.db")


class Impresora:
    """print_fn de prueba: anota cada intento y falla mientras esté `caida`."""

    def __init__(self, caida=True):
        self.caida = caida
        self.intentos = []

    def __call__(self, ticket):
        self.intentos.append(ticket["n"])
        if self.caida:
            raise OSError("timed out")


def _encolar(sp, nombres, impresora="cocina"):
    for n in nombres:
        sp.enqueue(n, {"n": n, "jobId": n}, impresora)


# ---------------------------------------------------------------- un intento por espera

def test_con_la_impresora_caida_se_prueba_de_a_un_trabajo_por_espera(db_path):
    cocina = Impresora()
    sp = DurablePrintSpooler(cocina, db_path=db_path, base_delay=0.15, max_delay=0.15,
                             idle_wait=0.02, max_attempts=SIN_TOPE)
    try:
        _encolar(sp, ["j%02d" % i for i in range(30)])
        time.sleep(1.0)
        # 1 s con esperas de 0,15 s: el primero, el segundo enseguida (para
        # distinguir "falla este trabajo" de "no anda la impresora") y uno por
        # espera. Antes eran los 30 de entrada y 30 más por espera.
        assert 3 <= len(cocina.intentos) <= 10, cocina.intentos
    finally:
        sp.stop()


def test_el_que_llega_con_la_impresora_caida_no_la_toca_hasta_la_proxima_prueba(db_path):
    cocina = Impresora()
    sp = DurablePrintSpooler(cocina, db_path=db_path, base_delay=1000.0, max_delay=1000.0,
                             idle_wait=0.02, max_attempts=SIN_TOPE)
    try:
        _encolar(sp, ["a", "b"])
        assert _wait_until(lambda: cocina.intentos == ["a", "b"])
        _encolar(sp, ["c", "d"])
        time.sleep(0.3)
        assert cocina.intentos == ["a", "b"]
        assert sp.pending_count() == 4
    finally:
        sp.stop()


def test_cuando_vuelve_sale_todo_sin_esperar_trabajo_por_trabajo(db_path):
    cocina = Impresora()
    sp = DurablePrintSpooler(cocina, db_path=db_path, base_delay=0.1, max_delay=0.1,
                             idle_wait=0.02, max_attempts=SIN_TOPE)
    try:
        _encolar(sp, ["a", "b", "c", "d", "e"])
        assert _wait_until(lambda: len(cocina.intentos) >= 3)
        cocina.caida = False
        t0 = time.monotonic()
        assert _wait_until(lambda: sp.pending_count() == 0, timeout=3.0)
        assert time.monotonic() - t0 < 1.0, "una sola espera, no una por trabajo"
    finally:
        sp.stop()


def test_la_prueba_va_rotando_y_despues_sale_del_mas_viejo_al_mas_nuevo(db_path):
    cocina = Impresora()
    sp = DurablePrintSpooler(cocina, db_path=db_path, base_delay=0.3, max_delay=0.3,
                             idle_wait=0.02, max_attempts=SIN_TOPE)
    try:
        _encolar(sp, ["a", "b"])
        assert _wait_until(lambda: cocina.intentos == ["a", "b"])
        _encolar(sp, ["c", "d"])
        cocina.caida = False
        assert _wait_until(lambda: sp.pending_count() == 0, timeout=3.0)
        # La prueba le toca al que sigue al último que falló (así un trabajo
        # que falla siempre no acapara las pruebas); el resto, por orden de llegada.
        assert cocina.intentos[2:] == ["c", "a", "b", "d"]
    finally:
        sp.stop()


def test_imprimir_pendientes_saca_todo_por_orden_de_llegada(db_path):
    cocina = Impresora()
    sp = DurablePrintSpooler(cocina, db_path=db_path, base_delay=1000.0, max_delay=1000.0,
                             idle_wait=0.02, max_attempts=SIN_TOPE)
    try:
        _encolar(sp, ["a", "b"])
        assert _wait_until(lambda: cocina.intentos == ["a", "b"])
        _encolar(sp, ["c", "d"])
        cocina.caida = False
        sp.retry_now()
        assert _wait_until(lambda: sp.pending_count() == 0, timeout=3.0)
        assert cocina.intentos[2:] == ["a", "b", "c", "d"]
    finally:
        sp.stop()


def test_un_trabajo_que_falla_solo_no_frena_a_los_demas_de_su_impresora(db_path):
    """El primer fallo no alcanza para dar por caída a la impresora."""
    impresos = []

    def print_fn(ticket):
        if ticket["n"] == "roto":
            raise RuntimeError("no se puede armar el ticket")
        impresos.append(ticket["n"])

    sp = DurablePrintSpooler(print_fn, db_path=db_path, base_delay=1000.0, max_delay=1000.0,
                             idle_wait=0.02, max_attempts=SIN_TOPE)
    try:
        _encolar(sp, ["roto", "b", "c"])
        assert _wait_until(lambda: impresos == ["b", "c"], timeout=2.0)
        assert sp.pending_count() == 1
    finally:
        sp.stop()


def test_retry_now_cuenta_los_que_esperaban_a_la_impresora(db_path):
    intentos = []

    def print_fn(ticket):
        intentos.append(ticket["n"])
        if ticket["n"] != "barra-1":
            raise OSError("timed out")

    sp = DurablePrintSpooler(print_fn, db_path=db_path, base_delay=1000.0, max_delay=1000.0,
                             idle_wait=0.02, max_attempts=SIN_TOPE)
    try:
        _encolar(sp, ["a", "b", "c"])
        assert _wait_until(lambda: intentos == ["a", "b"])
        _encolar(sp, ["barra-1"], impresora="barra")
        assert _wait_until(lambda: sp.pending_count() == 3)

        requeued, retried = sp.retry_now()

        assert (requeued, retried) == (0, 3)
    finally:
        sp.stop()


# ---------------------------------------------------------------- el log no se inunda

def test_el_log_no_se_llena_con_una_impresora_caida(db_path, caplog):
    cocina = Impresora()
    with caplog.at_level(logging.INFO):
        sp = DurablePrintSpooler(cocina, db_path=db_path, base_delay=0.02, max_delay=0.02,
                                 idle_wait=0.02, max_attempts=SIN_TOPE)
        try:
            _encolar(sp, ["j%02d" % i for i in range(10)])
            assert _wait_until(lambda: len(cocina.intentos) >= 15, timeout=5.0)
        finally:
            sp.stop()
    avisos = [r.getMessage() for r in caplog.records
              if r.levelno >= logging.WARNING and "Spooler" in r.getMessage()]
    # El primer fallo y el aviso de impresora caída; después, uno cada 5 minutos.
    assert len(avisos) <= 3, avisos
    assert any("no imprime" in a for a in avisos)


def test_cuando_vuelve_queda_dicho_en_el_log(db_path, caplog):
    cocina = Impresora()
    with caplog.at_level(logging.INFO):
        sp = DurablePrintSpooler(cocina, db_path=db_path, base_delay=0.02, max_delay=0.02,
                                 idle_wait=0.02, max_attempts=SIN_TOPE)
        try:
            _encolar(sp, ["a", "b", "c"])
            assert _wait_until(lambda: len(cocina.intentos) >= 4)
            cocina.caida = False
            assert _wait_until(lambda: sp.pending_count() == 0)
        finally:
            sp.stop()
    assert any("volvió a imprimir" in r.getMessage() for r in caplog.records)


# ---------------------------------------------------------------- avisos al servidor

def test_cada_trabajo_que_espera_a_una_impresora_caida_se_avisa_una_vez(db_path):
    """El mozo tiene que enterarse de que SU comanda no salió, aunque el
    spooler esté probando con otra."""
    cocina = Impresora()
    fallos = []
    sp = DurablePrintSpooler(cocina, db_path=db_path, base_delay=0.03, max_delay=0.03,
                             idle_wait=0.02,
                             on_failure=lambda *a: fallos.append((a[0], a[3], a[4])), max_attempts=SIN_TOPE)
    try:
        _encolar(sp, ["a", "b", "c", "d"])
        assert _wait_until(lambda: len(cocina.intentos) >= 8)
    finally:
        sp.stop()
    primeros = [f for f in fallos if f[1] == 1]
    assert sorted(f[0] for f in primeros) == ["a", "b", "c", "d"]
    assert all(final is False for _, _, final in fallos)


def test_un_fallo_suelto_no_se_les_avisa_a_los_que_estan_detras(db_path):
    fallos = []
    impresos = []

    def print_fn(ticket):
        if ticket["n"] == "roto":
            raise RuntimeError("no se puede armar el ticket")
        impresos.append(ticket["n"])

    sp = DurablePrintSpooler(print_fn, db_path=db_path, base_delay=1000.0, max_delay=1000.0,
                             idle_wait=0.02, on_failure=lambda *a: fallos.append(a[0]), max_attempts=SIN_TOPE)
    try:
        _encolar(sp, ["roto", "b", "c"])
        assert _wait_until(lambda: impresos == ["b", "c"])
    finally:
        sp.stop()
    assert set(fallos) == {"roto"}


# ---------------------------------------------------------------- cuándo se da por perdido

def test_los_que_esperan_detras_se_dan_por_perdidos_junto_con_el_primero(db_path):
    """Cada fallo de la impresora caída les cuenta a todos los que la esperan:
    el plazo de cada trabajo es el de siempre, no uno detrás del otro."""
    cocina = Impresora()
    finales = []
    sp = DurablePrintSpooler(cocina, db_path=db_path, max_attempts=4, base_delay=0.02,
                             max_delay=0.02, idle_wait=0.02,
                             on_failure=lambda *a: a[4] and finales.append(a[0]))
    try:
        _encolar(sp, ["a", "b", "c"])
        assert _wait_until(lambda: len(finales) == 3, timeout=3.0)
        assert len(cocina.intentos) <= 6, "con un plazo por trabajo serían 12"
        assert sp.pending_count() == 0
        assert sp.failed_count() == 0
    finally:
        sp.stop()
    assert sorted(finales) == ["a", "b", "c"]


# ---------------------------------------------------------------- el reloj del equipo

class _RelojQueSalta:
    """El módulo `time` con un reloj de pared que se puede mover."""

    def __init__(self):
        self.salto = 0.0

    def time(self):
        return time.time() + self.salto

    def __getattr__(self, nombre):
        return getattr(time, nombre)


def test_un_salto_del_reloj_no_adelanta_ni_atrasa_los_reintentos(db_path, monkeypatch):
    reloj = _RelojQueSalta()
    monkeypatch.setattr(ps, "time", reloj)
    cocina = Impresora()
    sp = DurablePrintSpooler(cocina, db_path=db_path, base_delay=1000.0, max_delay=1000.0,
                             idle_wait=0.02, max_attempts=SIN_TOPE)
    try:
        _encolar(sp, ["a", "b"])
        assert _wait_until(lambda: cocina.intentos == ["a", "b"])

        reloj.salto = 7 * 24 * 3600.0          # el equipo sincroniza la hora
        time.sleep(0.2)
        assert cocina.intentos == ["a", "b"], "el salto no puede disparar reintentos"

        reloj.salto = -7 * 24 * 3600.0
        cocina.caida = False
        sp.retry_now()
        assert _wait_until(lambda: sp.pending_count() == 0, timeout=2.0)
    finally:
        sp.stop()


def test_el_orden_es_el_de_llegada_aunque_el_reloj_vaya_para_atras(db_path, monkeypatch):
    reloj = _RelojQueSalta()
    monkeypatch.setattr(ps, "time", reloj)
    soltar = threading.Event()
    impresos = []

    def print_fn(ticket):
        soltar.wait(timeout=5.0)
        impresos.append(ticket["n"])

    sp = DurablePrintSpooler(print_fn, db_path=db_path, idle_wait=0.02, max_attempts=SIN_TOPE)
    try:
        for i, n in enumerate(["a", "b", "c", "d"]):
            reloj.salto = -3600.0 * i
            sp.enqueue(n, {"n": n}, "cocina")
        soltar.set()
        assert _wait_until(lambda: len(impresos) == 4)
        assert impresos == ["a", "b", "c", "d"]
    finally:
        soltar.set()
        sp.stop()


def test_un_trabajo_recien_impreso_no_se_reimprime_aunque_el_reloj_salte(db_path, monkeypatch):
    """Equipo sin pila de reloj: arranca con una fecha vieja, imprime, y recién
    después toma la hora de la red. La reentrega del mismo jobId no sale otra vez."""
    reloj = _RelojQueSalta()
    reloj.salto = -5 * 365 * 24 * 3600.0
    monkeypatch.setattr(ps, "time", reloj)
    impresos = []
    sp = DurablePrintSpooler(lambda t: impresos.append(t["jobId"]), db_path=db_path,
                             idle_wait=0.02, max_attempts=SIN_TOPE)
    try:
        sp.enqueue("J1", {"jobId": "J1"}, "cocina")
        assert _wait_until(lambda: impresos == ["J1"] and sp.pending_count() == 0)

        reloj.salto = 0.0
        sp._purge_done()
        assert sp.enqueue("J1", {"jobId": "J1"}, "cocina") is False
        time.sleep(0.1)
        assert impresos == ["J1"]
    finally:
        sp.stop()


def test_el_tope_de_completados_recorta_por_orden_de_llegada(db_path):
    sp = DurablePrintSpooler(lambda t: None, db_path=db_path, idle_wait=0.02,
                             done_max_rows=3, done_min_rows=0, max_attempts=SIN_TOPE)
    try:
        ahora = time.time()
        con = sqlite3.connect(db_path)
        # Los primeros tienen fecha del futuro (reloj adelantado al imprimirlos).
        filas = [("f1", ahora + 9e6), ("f2", ahora + 9e6), ("n1", ahora), ("n2", ahora),
                 ("n3", ahora)]
        con.executemany("INSERT INTO done_jobs (job_id, done_at) VALUES (?,?)", filas)
        con.commit()
        sp._purge_done()
        quedan = {r[0] for r in con.execute("SELECT job_id FROM done_jobs")}
        con.close()
        assert quedan == {"n1", "n2", "n3"}
    finally:
        sp.stop()


# ---------------------------------------------------------------- el despachador no muere

def test_un_error_de_la_base_no_mata_al_despachador(db_path, caplog):
    impresos = []
    sp = DurablePrintSpooler(lambda t: impresos.append(t["n"]), db_path=db_path,
                             base_delay=0.02, max_delay=0.05, idle_wait=0.02, max_attempts=SIN_TOPE)
    try:
        original = sp._claim_next
        fallas = {"n": 3}

        def claim_con_fallas():
            if fallas["n"]:
                fallas["n"] -= 1
                raise sqlite3.OperationalError("disk I/O error")
            return original()

        sp._claim_next = claim_con_fallas
        with caplog.at_level(logging.ERROR):
            sp.enqueue("a", {"n": "a"}, "cocina")
            assert _wait_until(lambda: impresos == ["a"], timeout=3.0)
        assert sp._worker.is_alive()
        errores = [r for r in caplog.records if "disk I/O error" in r.getMessage()]
        assert len(errores) == 1, "se avisa una vez, no en cada vuelta"
    finally:
        sp.stop()


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_si_el_despachador_murio_el_proximo_trabajo_lo_vuelve_a_levantar(db_path):
    impresos = []
    sp = DurablePrintSpooler(lambda t: impresos.append(t["n"]), db_path=db_path, idle_wait=0.02, max_attempts=SIN_TOPE)
    try:
        original = sp._claim_next

        def claim_fatal():
            raise SystemExit("hilo cortado")

        sp._claim_next = claim_fatal
        sp._wake.set()
        sp._worker.join(timeout=2.0)
        assert not sp._worker.is_alive()
        sp._claim_next = original

        sp.enqueue("a", {"n": "a"}, "cocina")
        assert _wait_until(lambda: impresos == ["a"], timeout=2.0)
    finally:
        sp.stop()


def test_sin_nada_que_imprimir_el_despachador_duerme(db_path):
    sp = DurablePrintSpooler(lambda t: None, db_path=db_path, max_attempts=SIN_TOPE)
    try:
        time.sleep(0.1)
        original = sp._claim_next
        vueltas = []

        def contar():
            vueltas.append(1)
            return original()

        sp._claim_next = contar
        time.sleep(0.5)
        assert len(vueltas) == 0, "no tiene que despertarse solo con la cola vacía"
        sp.enqueue("a", {"n": "a"}, "cocina")
        assert _wait_until(lambda: sp.pending_count() == 0, timeout=2.0)
    finally:
        sp.stop()


# ---------------------------------------------------------------- pausa sin reimprimir

def test_stop_con_un_trabajo_en_vuelo_deja_el_spooler_en_pausa_y_reanudar_no_lo_repite(db_path):
    soltar = threading.Event()
    empezados, impresos = [], []

    def print_fn(ticket):
        empezados.append(ticket["n"])
        if ticket["n"] == "lento":
            soltar.wait(timeout=5.0)
        impresos.append(ticket["n"])

    sp = DurablePrintSpooler(print_fn, db_path=db_path, idle_wait=0.02, max_attempts=SIN_TOPE)
    try:
        sp.enqueue("lento", {"n": "lento"}, "cocina")
        assert _wait_until(lambda: empezados == ["lento"])

        assert sp.stop(timeout=0.1) is False
        assert sp.cerrado is False
        sp.enqueue("despues", {"n": "despues"}, "barra")
        time.sleep(0.1)
        assert empezados == ["lento"], "en pausa no se despacha nada"

        assert sp.reanudar() is True
        assert _wait_until(lambda: "despues" in impresos)
        soltar.set()
        assert _wait_until(lambda: sp.pending_count() == 0)
        assert empezados.count("lento") == 1
    finally:
        soltar.set()
        assert sp.stop() is True
    assert sp.cerrado is True
    assert sp.reanudar() is False


def test_durante_el_cierre_no_se_puede_reanudar(db_path):
    soltar = threading.Event()
    empezo = threading.Event()

    def print_fn(ticket):
        empezo.set()
        soltar.wait(timeout=5.0)

    sp = DurablePrintSpooler(print_fn, db_path=db_path, idle_wait=0.02, max_attempts=SIN_TOPE)
    sp.enqueue("lento", {"n": "lento"}, "cocina")
    assert empezo.wait(timeout=2.0)
    resultado = []
    hilo = threading.Thread(target=lambda: resultado.append(sp.stop(timeout=2.0)), daemon=True)
    hilo.start()
    time.sleep(0.1)
    assert sp.reanudar() is False
    soltar.set()
    hilo.join(timeout=3.0)
    assert resultado == [True]
