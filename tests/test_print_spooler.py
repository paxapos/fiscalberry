# coding=utf-8
"""
Tests del spooler durable (DurablePrintSpooler).

Cubren el contrato central de "nunca perder impresiones":
  - dedup por job_id (INSERT OR IGNORE)
  - trabajo OK se borra
  - trabajo que falla reintenta y, al agotar sus intentos, se borra
  - recuperación al reiniciar (_recover_on_start re-encola los 'failed' que
    dejó una versión anterior)
  - el payload (incluido RAW) se serializa/deserializa sin mutar
  - durabilidad ante power-cycle (issue #165): PRAGMA synchronous=FULL y
    visibilidad de lo persistido sin depender de un cierre ordenado
  - discard_all() / retry_now() sin romper la dedup (issue #166)

El spooler corre un worker en un thread daemon. Los tests usan un print_fn
controlado y hacen polling con timeout corto para ser deterministas sin sleeps
frágiles.
"""

import logging
import sqlite3
import threading
import time

import pytest

from fiscalberry.common.print_spooler import DurablePrintSpooler, PermanentJobError


def _wait_until(predicate, timeout=5.0, interval=0.02):
    """Espera hasta que predicate() sea verdadero o se agote el timeout."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "spool_test.db")


def test_enqueue_new_returns_true_duplicate_returns_false(db_path):
    """enqueue del mismo job_id inserta una sola vez (dedup QoS1)."""
    printed = []
    block = threading.Event()

    def print_fn(ticket):
        # Bloquea para que el worker no drene la cola durante las aserciones.
        block.wait(timeout=2.0)
        printed.append(ticket)

    sp = DurablePrintSpooler(print_fn, db_path=db_path, base_delay=0.05, idle_wait=0.1)
    try:
        assert sp.enqueue("job-1", {"a": 1}, "printerA") is True
        assert sp.enqueue("job-1", {"a": 1}, "printerA") is False
    finally:
        block.set()
        sp.stop()


def test_successful_job_is_deleted(db_path):
    """Un trabajo impreso OK se borra de la cola (pending_count -> 0)."""
    printed = []

    def print_fn(ticket):
        printed.append(ticket)

    sp = DurablePrintSpooler(print_fn, db_path=db_path, base_delay=0.05, idle_wait=0.1)
    try:
        sp.enqueue("job-ok", {"hello": "world"}, "printerA")
        assert _wait_until(lambda: sp.pending_count() == 0)
        assert printed == [{"hello": "world"}]
        assert sp.failed_count() == 0
    finally:
        sp.stop()


def test_failing_job_retries_then_is_deleted(db_path):
    """Un trabajo que siempre falla reintenta y, al agotar sus intentos, se
    borra: no queda guardado como 'failed' (ver test_spooler_tres_intentos.py)."""
    attempts = {"n": 0}
    finales = []

    def print_fn(ticket):
        attempts["n"] += 1
        raise RuntimeError("impresora offline")

    sp = DurablePrintSpooler(
        print_fn, db_path=db_path, max_attempts=2, base_delay=0.02,
        max_delay=0.05, idle_wait=0.05,
        on_failure=lambda *a: a[4] and finales.append(a[0]),
    )
    try:
        sp.enqueue("job-fail", {"x": 1}, "printerA")
        assert _wait_until(lambda: finales == ["job-fail"], timeout=5.0)
        assert attempts["n"] == 2
        assert sp.pending_count() == 0
        assert sp.failed_count() == 0
    finally:
        sp.stop()


def _dejar_fallido(db_path, job_id, ticket, printer_name="printerA", attempts=1):
    """Un 'failed' como los que guardaba una versión hasta la 3.7.2: desde la
    3.7.3 el trabajo que agota sus intentos se borra y ya no queda ninguno."""
    import json

    ahora = time.time()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO jobs (job_id, printer_name, payload, status, attempts, "
            "created_at, updated_at) VALUES (?,?,?,'failed',?,?,?)",
            (job_id, printer_name, json.dumps(ticket), attempts, ahora, ahora))
        conn.commit()
    finally:
        conn.close()


def test_recover_on_start_requeues_failed_jobs(db_path):
    """Al reiniciar, los 'failed' que dejó una versión anterior se re-encolan
    a 'pending' (recuperación)."""
    # 1) La base de una versión anterior, con un trabajo 'failed'.
    sp1 = DurablePrintSpooler(lambda ticket: None, db_path=db_path, idle_wait=0.05)
    sp1.stop()
    _dejar_fallido(db_path, "job-recover", {"y": 2})

    # 2) Segundo spooler sobre la misma DB: print_fn bloquea para poder observar
    #    el estado recuperado antes de que el worker lo drene.
    release = threading.Event()

    def blocking_fn(ticket):
        release.wait(timeout=3.0)

    sp2 = DurablePrintSpooler(blocking_fn, db_path=db_path, base_delay=0.05, idle_wait=0.1)
    try:
        # _recover_on_start corre en __init__ antes de arrancar el worker.
        assert sp2.failed_count() == 0
        assert sp2.pending_count() == 1
    finally:
        release.set()
        sp2.stop()


def test_payload_roundtrip_preserves_raw_fields(db_path):
    """El ticket (incluido payload RAW) llega intacto a print_fn."""
    captured = []
    done = threading.Event()

    def print_fn(ticket):
        captured.append(ticket)
        done.set()

    raw_ticket = {
        "printerName": "printerA",
        "printRaw": {
            "data": "H4sIAAAAAAAA/wtJLS7hAgAAAP//",
            "encoding": "gzip+base64",
        },
        "unicode": "áéí ñ €",
    }

    sp = DurablePrintSpooler(print_fn, db_path=db_path, base_delay=0.05, idle_wait=0.1)
    try:
        sp.enqueue("job-raw", raw_ticket, "printerA")
        assert done.wait(timeout=5.0)
        assert captured[0] == raw_ticket
    finally:
        sp.stop()


# ---------------------------------------------------------------------------
# Regresión #165: durabilidad ante power-cycle.
#
# Un power-cycle real (o un `kill -9`) no se puede reproducir de forma
# determinista en un test de proceso único: eso requeriría interceptar fsync()
# a nivel de SO. Lo que SÍ se puede verificar sin ambigüedad es la causa raíz
# encontrada en la issue: la conexión abría en WAL sin fijar `synchronous`, y
# el default de SQLite en WAL (NORMAL) no hace fsync en cada commit. Estos
# tests fijan esa regresión a nivel de PRAGMA, y además documentan que lo
# persistido es visible para OTRA conexión sin pasar por un stop() prolijo
# (que es exactamente lo que un corte de luz NO permite hacer).
# ---------------------------------------------------------------------------

def test_synchronous_pragma_is_full(db_path):
    """La conexión del spooler debe quedar en synchronous=FULL (no el NORMAL
    por default de WAL). Es el fix directo de la hipótesis de la #165: con
    NORMAL el commit no fsyncea el WAL y un corte de energía puede perder
    todo lo escrito desde el último checkpoint."""
    sp = DurablePrintSpooler(lambda t: None, db_path=db_path, idle_wait=0.1)
    try:
        mode = sp._conn.execute("PRAGMA journal_mode").fetchone()[0]
        synchronous = sp._conn.execute("PRAGMA synchronous").fetchone()[0]
        assert str(mode).lower() == "wal"
        # SQLite: OFF=0, NORMAL=1, FULL=2, EXTRA=3. Debe ser FULL o superior,
        # nunca NORMAL (el default sin este fix) ni OFF.
        assert synchronous >= 2, (
            f"synchronous={synchronous} (se esperaba FULL=2): con NORMAL/OFF "
            "el commit no fsyncea y un power-cycle puede perder jobs (#165)")
    finally:
        sp.stop()


def test_pending_job_visible_to_other_connection_without_clean_stop(db_path):
    """Un job 'pending' debe ser visible desde OTRA conexión al mismo .db sin
    que el proceso original haya pasado por un stop() prolijo (que hace
    checkpoint + close). Reproduce la consulta exacta de la issue #165
    (`SELECT status, COUNT(*) FROM jobs GROUP BY status`) para confirmar que
    lo persistido no depende de un cierre ordenado."""

    def offline_print_fn(ticket):
        raise RuntimeError("impresora offline")

    sp = DurablePrintSpooler(
        offline_print_fn, db_path=db_path, max_attempts=1000, base_delay=0.02,
        max_delay=0.05, idle_wait=0.05,
    )
    try:
        sp.enqueue("job-a", {"a": 1}, "printerA")
        sp.enqueue("job-b", {"b": 2}, "printerA")
        assert _wait_until(lambda: sp.pending_count() == 2, timeout=5.0)

        # Conexión de solo lectura independiente: NO pasa por sp.stop().
        raw = sqlite3.connect(db_path)
        try:
            counts = dict(raw.execute(
                "SELECT status, COUNT(*) FROM jobs GROUP BY status").fetchall())
        finally:
            raw.close()
        assert counts.get("pending") == 2
        assert counts.get("failed") is None
    finally:
        sp.stop()


def test_stop_closes_connection_cleanly(db_path):
    """stop() debe cerrar la conexión y dejar la cola consistente para que un
    reinicio inmediato (nueva instancia sobre el mismo archivo) no choque con
    un lock ni pierda datos."""

    def offline_print_fn(ticket):
        raise RuntimeError("impresora offline")

    sp = DurablePrintSpooler(
        offline_print_fn, db_path=db_path, max_attempts=1000, base_delay=0.02,
        max_delay=0.05, idle_wait=0.05,
    )
    assert sp.enqueue("job-x", {"x": 1}, "printerA") is True
    assert _wait_until(lambda: sp.pending_count() == 1, timeout=5.0)
    sp.stop()

    # La conexión interna quedó cerrada: ejecutar sobre ella debe fallar.
    with pytest.raises(sqlite3.ProgrammingError):
        sp._conn.execute("SELECT 1")

    # Una instancia nueva sobre el mismo archivo debe abrir sin bloquearse
    # (sin "database is locked") y ver el job que quedó sin imprimir.
    sp2 = DurablePrintSpooler(offline_print_fn, db_path=db_path, idle_wait=5.0)
    try:
        assert sp2.pending_count() == 1
    finally:
        sp2.stop()


def test_stop_con_un_trabajo_que_no_termina_avisa_y_no_cierra_la_base(db_path, caplog):
    """#224: si vence el tope de stop() con un trabajo imprimiéndose, se avisa y
    la conexión queda abierta: si el trabajo termina después, queda impreso en
    vez de romper el worker y volver a imprimirse al reiniciar."""
    en_vuelo, soltar = threading.Event(), threading.Event()

    def print_fn(ticket):
        en_vuelo.set()
        soltar.wait(timeout=5.0)

    sp = DurablePrintSpooler(print_fn, db_path=db_path, idle_wait=0.05)
    sp.enqueue("job-1", {"x": 1}, "printerA")
    assert en_vuelo.wait(timeout=2.0)

    with caplog.at_level(logging.WARNING):
        sp.stop(timeout=0.1)
    assert any("no terminó" in r.getMessage() for r in caplog.records
               if r.levelno >= logging.WARNING)

    soltar.set()
    # El trabajo se imprime en el hilo del carril de su impresora, no en el
    # despachador (sp._worker), que ya terminó con el stop().
    assert _wait_until(lambda: sp.printing_count() == 0, timeout=2.0)
    assert not sp._worker.is_alive()
    con = sqlite3.connect(db_path)
    try:
        assert con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    finally:
        con.close()


def test_sin_despachador_revivirlo_saca_lo_que_quedo_pendiente(db_path):
    """Lo revisa el bucle del servicio: un reintento pendiente no puede quedar
    esperando a que entre un ticket nuevo."""
    intentos = []

    def print_fn(ticket):
        intentos.append(ticket)
        if len(intentos) == 1:
            raise RuntimeError("impresora offline")

    sp = DurablePrintSpooler(print_fn, db_path=db_path, base_delay=0.5, idle_wait=0.05)
    try:
        sp.enqueue("job-1", {"x": 1}, "printerA")
        assert _wait_until(lambda: len(intentos) == 1 and sp.printing_count() == 0)
        sp._parar.set()             # como si el despachador hubiera muerto solo
        sp._worker.join(timeout=2)
        assert not _wait_until(lambda: len(intentos) > 1, timeout=0.8)

        sp.revivir_despachador()

        assert _wait_until(lambda: len(intentos) == 2)
    finally:
        sp.stop(timeout=2.0)


def test_revivir_no_reanuda_un_spooler_detenido(db_path):
    sp = DurablePrintSpooler(lambda ticket: None, db_path=db_path, idle_wait=0.05)
    sp.stop(timeout=2.0)

    sp.revivir_despachador()

    assert not sp._worker.is_alive()


# ---------------------------------------------------------------------------
# Regresión #166: discard_all() / retry_now() sin romper la dedup.
# ---------------------------------------------------------------------------

def test_discard_all_clears_pending_and_failed(db_path):
    """discard_all() vacía tanto 'pending' como 'failed' y devuelve cuántos."""

    block = threading.Event()

    def blocking_fn(ticket):
        block.wait(timeout=3.0)

    sp = DurablePrintSpooler(blocking_fn, db_path=db_path, base_delay=0.02,
                             max_delay=0.05, idle_wait=0.05)
    try:
        # Uno 'pending' y un 'failed' de una versión anterior.
        sp.enqueue("job-pending", {"x": 1}, "printerA")
        _dejar_fallido(db_path, "job-fail", {"x": 2})
        assert sp.failed_count() == 1

        assert sorted(sp.discard_all()) == ["job-fail", "job-pending"]
        assert sp.pending_count() == 0
        assert sp.failed_count() == 0
    finally:
        block.set()
        sp.stop()


def test_discard_all_then_same_job_id_is_accepted_again(db_path):
    """La dedup es por fila viva: tras descartar, el mismo job_id ya NO está
    en la tabla, así que un reenvío (ej. reintento del servidor) se vuelve a
    aceptar como job nuevo. Es el comportamiento esperado de "descartar": no
    debe quedar un tombstone que bloquee reintentos futuros legítimos."""
    block = threading.Event()

    def blocking_fn(ticket):
        block.wait(timeout=3.0)

    sp = DurablePrintSpooler(blocking_fn, db_path=db_path, base_delay=0.05, idle_wait=0.1)
    try:
        assert sp.enqueue("job-1", {"a": 1}, "printerA") is True
        assert sp.enqueue("job-1", {"a": 1}, "printerA") is False  # dedup normal

        assert sp.discard_all() == ["job-1"]

        assert sp.enqueue("job-1", {"a": 1}, "printerA") is True
    finally:
        block.set()
        sp.stop()


def _fechar(sp, job_id, created_at):
    with sp._lock:
        sp._conn.execute("UPDATE jobs SET created_at=? WHERE job_id=?", (created_at, job_id))
        sp._conn.commit()


def test_discard_all_con_hasta_solo_descarta_los_anteriores_al_corte(db_path):
    """#225: con `hasta` se descarta solo lo creado hasta ese instante; lo que
    llegó después de apretar "descartar" sigue en la cola."""

    def offline_print_fn(ticket):
        raise RuntimeError("impresora offline")

    sp = DurablePrintSpooler(offline_print_fn, db_path=db_path, base_delay=60.0, idle_wait=0.05)
    try:
        for job_id, creado in (("antes", 1000.0), ("en-el-corte", 1500.0), ("despues", 1500.5)):
            sp.enqueue(job_id, {"jobId": job_id}, "printerA")
            _fechar(sp, job_id, creado)

        assert sorted(sp.discard_all(hasta=1500)) == ["antes", "en-el-corte"]
        assert sp.pending_count() + sp.failed_count() == 1
        assert sp.enqueue("despues", {"jobId": "despues"}, "printerA") is False  # sigue en la cola
    finally:
        sp.stop()


def test_discard_all_avisa_cada_descartado_con_on_discard(db_path):
    """#225: cada trabajo descartado se avisa con (job_id, ticket, intentos)."""
    avisos = []

    sp = DurablePrintSpooler(
        lambda ticket: None, db_path=db_path, base_delay=0.02,
        max_delay=0.05, idle_wait=0.05, on_discard=lambda *a: avisos.append(a),
    )
    try:
        _dejar_fallido(db_path, "job-1", {"jobId": "job-1", "printerName": "printerA"})

        assert sp.discard_all() == ["job-1"]
    finally:
        sp.stop()

    assert avisos == [("job-1", {"jobId": "job-1", "printerName": "printerA"}, 1)]


def test_retry_now_moves_failed_back_to_pending_and_wakes_worker(db_path):
    """retry_now() (issue #166, 'imprimir todos') re-encola los 'failed'
    y despierta al worker: no hace falta esperar el idle_wait para que se
    reintenten."""
    impresos = []

    sp = DurablePrintSpooler(
        impresos.append, db_path=db_path, base_delay=0.02,
        max_delay=0.05, idle_wait=5.0,  # idle_wait largo: sin wake, tardaría
    )
    try:
        # Un 'failed' de una versión anterior, que llega con el spooler ya
        # andando: el arranque no lo vio.
        _dejar_fallido(db_path, "job-flaky", {"x": 1})
        assert sp.failed_count() == 1

        assert sp.retry_now() == (1, 0)

        assert _wait_until(lambda: sp.pending_count() == 0 and sp.failed_count() == 0,
                            timeout=2.0)
        assert impresos == [{"x": 1}]
    finally:
        sp.stop()


def _intentos(sp, job_id):
    with sp._lock:
        fila = sp._conn.execute("SELECT attempts FROM jobs WHERE job_id=?", (job_id,)).fetchone()
    return fila and fila[0]


def test_retry_now_reintenta_enseguida_los_pending_en_backoff(db_path):
    """#226 ("imprimir pendientes"): un 'pending' que espera su backoff se
    reintenta ya, sin esperar la espera entre reintentos ni el idle_wait."""
    attempts = {"n": 0}

    def flaky_fn(ticket):
        attempts["n"] += 1
        if attempts["n"] <= 1:
            raise RuntimeError("impresora offline")

    sp = DurablePrintSpooler(flaky_fn, db_path=db_path, base_delay=60.0, max_delay=60.0,
                             idle_wait=5.0)
    try:
        sp.enqueue("job-1", {"x": 1}, "printerA")
        assert _wait_until(lambda: _intentos(sp, "job-1") == 1, timeout=2.0)

        assert sp.retry_now() == (0, 1)

        assert _wait_until(lambda: sp.pending_count() == 0, timeout=2.0)
        assert attempts["n"] == 2
    finally:
        sp.stop()


# ---------------------------------------------------------------------------
# Callbacks opcionales on_success / on_failure (confirmación de impresión)
# ---------------------------------------------------------------------------

def test_on_success_recibe_job_ticket_resultado_e_intento_1(db_path):
    """Al imprimir bien se avisa con lo que devolvió print_fn, tras borrar el job."""
    llamadas = []
    pendientes_al_avisar = []
    sp_ref = {}

    def print_fn(ticket):
        return {"message": "Impresión exitosa", "result": ["ok"]}

    def on_success(job_id, ticket, result, intentos):
        pendientes_al_avisar.append(sp_ref["sp"].pending_count())
        llamadas.append((job_id, ticket, result, intentos))

    sp = DurablePrintSpooler(print_fn, db_path=db_path, base_delay=0.05, idle_wait=0.1,
                             on_success=on_success)
    sp_ref["sp"] = sp
    try:
        sp.enqueue("job-ok", {"jobId": "job-ok", "a": 1}, "printerA")
        assert _wait_until(lambda: len(llamadas) == 1)
    finally:
        sp.stop()

    assert llamadas == [("job-ok", {"jobId": "job-ok", "a": 1},
                         {"message": "Impresión exitosa", "result": ["ok"]}, 1)]
    assert pendientes_al_avisar == [0], "el aviso llega con el job ya borrado de la cola"


def test_callbacks_cuentan_intentos_y_final_hasta_el_exito(db_path):
    """Falla dos veces (no finales, intentos 1 y 2) y anda al tercero (intento 3)."""
    n = {"n": 0}
    fallos, exitos = [], []

    def print_fn(ticket):
        n["n"] += 1
        if n["n"] <= 2:
            raise RuntimeError("sin papel %d" % n["n"])
        return "listo"

    sp = DurablePrintSpooler(
        print_fn, db_path=db_path, base_delay=0.01, max_delay=0.05, idle_wait=0.05,
        on_success=lambda *a: exitos.append(a),
        on_failure=lambda *a: fallos.append(a))
    try:
        sp.enqueue("job-flaky", {"k": 1}, "printerA")
        assert _wait_until(lambda: len(exitos) == 1)
    finally:
        sp.stop()

    assert [(f[0], f[1], str(f[2]), f[3], f[4]) for f in fallos] == [
        ("job-flaky", {"k": 1}, "sin papel 1", 1, False),
        ("job-flaky", {"k": 1}, "sin papel 2", 2, False),
    ]
    assert exitos == [("job-flaky", {"k": 1}, "listo", 3)]


def test_on_failure_final_al_agotar_los_intentos(db_path):
    """El último fallo llega con final=True y el job se borra de la cola."""
    fallos = []

    def print_fn(ticket):
        raise RuntimeError("impresora offline")

    sp = DurablePrintSpooler(
        print_fn, db_path=db_path, max_attempts=3, base_delay=0.01, max_delay=0.05,
        idle_wait=0.05, on_failure=lambda *a: fallos.append(a))
    try:
        sp.enqueue("job-fail", {"x": 1}, "printerA")
        assert _wait_until(lambda: len(fallos) == 3)
        assert sp.pending_count() == 0
        assert sp.failed_count() == 0
    finally:
        sp.stop()

    assert [(f[3], f[4]) for f in fallos] == [(1, False), (2, False), (3, True)]
    assert all(isinstance(f[2], RuntimeError) for f in fallos)


def test_on_failure_con_payload_ilegible_recibe_ticket_none(db_path):
    """Si ni siquiera se puede leer el payload guardado no hay ticket que confirmar."""
    fallos = []
    sp = DurablePrintSpooler(lambda t: None, db_path=db_path, max_attempts=1, base_delay=0.01,
                             idle_wait=0.05, on_failure=lambda *a: fallos.append(a))
    try:
        con = sqlite3.connect(db_path)
        ahora = time.time()
        con.execute(
            "INSERT INTO jobs (job_id, printer_name, payload, status, attempts, next_attempt_at,"
            " created_at, updated_at) VALUES ('roto', 'p', 'esto no es json', 'pending', 0, 0, ?, ?)",
            (ahora, ahora))
        con.commit()
        con.close()
        sp._wake.set()
        assert _wait_until(lambda: len(fallos) == 1)
    finally:
        sp.stop()

    job_id, ticket, exc, intentos, final = fallos[0]
    assert (job_id, ticket, intentos, final) == ("roto", None, 1, True)
    assert isinstance(exc, PermanentJobError)


def test_callback_que_lanza_no_rompe_el_spooler_en_exito(db_path):
    """Un on_success que explota no afecta al trabajo ni a los siguientes."""
    impresos = []

    def on_success(*a):
        raise RuntimeError("el callback explotó")

    sp = DurablePrintSpooler(lambda t: impresos.append(t["n"]), db_path=db_path,
                             base_delay=0.02, idle_wait=0.05, on_success=on_success)
    try:
        sp.enqueue("j1", {"n": 1}, "printerA")
        sp.enqueue("j2", {"n": 2}, "printerA")
        assert _wait_until(lambda: sp.pending_count() == 0)
        assert _wait_until(lambda: impresos == [1, 2])
        assert sp.failed_count() == 0
        assert sp._worker.is_alive()
    finally:
        sp.stop()

    assert impresos == [1, 2], "el job no se reimprime por culpa del callback"


def test_callback_que_lanza_no_rompe_el_spooler_en_fallo(db_path):
    """Un on_failure que explota no cambia el reintento ni el borrado final."""
    intentos = {"n": 0}

    def print_fn(ticket):
        intentos["n"] += 1
        raise RuntimeError("offline")

    def on_failure(*a):
        raise RuntimeError("el callback explotó")

    sp = DurablePrintSpooler(print_fn, db_path=db_path, max_attempts=3, base_delay=0.01,
                             max_delay=0.05, idle_wait=0.05, on_failure=on_failure)
    try:
        sp.enqueue("job-fail", {"x": 1}, "printerA")
        assert _wait_until(lambda: intentos["n"] == 3 and sp.pending_count() == 0)
        assert sp._worker.is_alive()
        assert sp.failed_count() == 0
    finally:
        sp.stop()

    assert intentos["n"] == 3


def test_sin_callbacks_el_spooler_se_comporta_como_siempre(db_path):
    """Los callbacks son opcionales: print_fn de un argumento y sin on_* sigue andando."""
    impresos = []
    sp = DurablePrintSpooler(lambda t: impresos.append(t), db_path=db_path,
                             base_delay=0.05, idle_wait=0.1)
    try:
        sp.enqueue("j", {"a": 1}, "printerA")
        assert _wait_until(lambda: impresos == [{"a": 1}])
    finally:
        sp.stop()


def test_payload_corrupto_es_fallo_final_sin_reintento(db_path):
    """Un JSON guardado que no se puede parsear sale de la cola sin reintentos."""
    llamadas, fallos = [], []
    sp = DurablePrintSpooler(lambda t: llamadas.append(t), db_path=db_path,
                             base_delay=0.01, idle_wait=0.05,
                             on_failure=lambda *a: fallos.append(a))
    try:
        now = time.time()
        con = sqlite3.connect(db_path)
        con.execute(
            "INSERT INTO jobs (job_id, printer_name, payload, status, attempts, "
            "next_attempt_at, created_at, updated_at) VALUES (?,?,?,'pending',0,0,?,?)",
            ("corrupto", "p", "{no es json", now, now))
        con.commit()
        con.close()
        assert _wait_until(lambda: fallos)
        time.sleep(0.3)
        assert llamadas == []
        assert len(fallos) == 1
        job_id, ticket, exc, intentos, final = fallos[0]
        assert job_id == "corrupto" and ticket is None and final is True
        assert sp.pending_count() == 0 and sp.failed_count() == 0
    finally:
        sp.stop()


# ---------------------------------------------- memoria de trabajos ya impresos

def test_reentrega_de_un_job_ya_impreso_no_imprime_y_se_confirma(db_path):
    impresos, exitos = [], []
    sp = DurablePrintSpooler(lambda t: impresos.append(t), db_path=db_path, base_delay=0.01,
                             idle_wait=0.05, on_success=lambda *a: exitos.append(a))
    try:
        ticket = {"jobId": "J1", "printerName": "p", "n": 1}
        assert sp.enqueue("J1", ticket, "p") is True
        assert _wait_until(lambda: len(exitos) == 1 and sp.pending_count() == 0)
        # el broker reentrega el mismo jobId ya impreso
        assert sp.enqueue("J1", dict(ticket), "p") is False
        time.sleep(0.3)
        assert len(impresos) == 1
        assert len(exitos) == 2 and exitos[1][0] == "J1"      # se confirma de nuevo
        assert sp.pending_count() == 0
    finally:
        sp.stop()


def test_job_id_nuevo_si_imprime(db_path):
    impresos = []
    sp = DurablePrintSpooler(lambda t: impresos.append(t["jobId"]), db_path=db_path,
                             base_delay=0.01, idle_wait=0.05)
    try:
        sp.enqueue("J1", {"jobId": "J1", "printerName": "p"}, "p")
        assert _wait_until(lambda: impresos == ["J1"])
        # una reimpresión pedida por el servidor trae un jobId nuevo
        assert sp.enqueue("J2", {"jobId": "J2", "printerName": "p"}, "p") is True
        assert _wait_until(lambda: impresos == ["J1", "J2"])
    finally:
        sp.stop()


def test_sin_job_id_explicito_se_comporta_como_antes(db_path):
    impresos = []
    sp = DurablePrintSpooler(lambda t: impresos.append(1), db_path=db_path,
                             base_delay=0.01, idle_wait=0.05)
    try:
        sp.enqueue("hash1", {"printerName": "p"}, "p")
        assert _wait_until(lambda: len(impresos) == 1 and sp.pending_count() == 0)
        assert sp.enqueue("hash1", {"printerName": "p"}, "p") is True
        assert _wait_until(lambda: len(impresos) == 2)
    finally:
        sp.stop()


def test_memoria_de_completados_se_purga_por_antiguedad_y_tope(db_path):
    sp = DurablePrintSpooler(lambda t: None, db_path=db_path, idle_wait=0.05,
                             done_retention=100.0, done_max_rows=3, done_min_rows=0)
    try:
        ahora = time.time()
        con = sqlite3.connect(db_path)
        filas = [("viejo", ahora - 500)] + [("n%d" % i, ahora - 10 + i) for i in range(5)]
        con.executemany("INSERT INTO done_jobs (job_id, done_at) VALUES (?,?)", filas)
        con.commit()
        sp._purge_done()
        quedan = {r[0] for r in con.execute("SELECT job_id FROM done_jobs")}
        con.close()
        assert quedan == {"n2", "n3", "n4"}       # sin el vencido, y solo los 3 más nuevos
        # un vencido que aún no se purgó tampoco cuenta como "ya impreso"
        con = sqlite3.connect(db_path)
        con.execute("INSERT INTO done_jobs (job_id, done_at) VALUES ('rancio', ?)", (ahora - 500,))
        con.commit()
        con.close()
        assert sp._was_done("rancio") is False
    finally:
        sp.stop()


def test_base_vieja_sin_la_tabla_se_migra(tmp_path):
    db = str(tmp_path / "vieja.db")
    con = sqlite3.connect(db)
    con.execute("""CREATE TABLE jobs (
        job_id TEXT PRIMARY KEY, printer_name TEXT, payload TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
        next_attempt_at REAL NOT NULL DEFAULT 0, last_error TEXT,
        created_at REAL NOT NULL, updated_at REAL NOT NULL)""")
    ahora = time.time()
    con.execute("INSERT INTO jobs VALUES ('pendiente','p','{\"jobId\":\"pendiente\"}',"
                "'pending',0,0,NULL,?,?)", (ahora, ahora))
    con.commit()
    con.close()
    impresos = []
    sp = DurablePrintSpooler(lambda t: impresos.append(t["jobId"]), db_path=db, idle_wait=0.05)
    try:
        assert _wait_until(lambda: impresos == ["pendiente"])    # lo viejo se conserva
        assert _wait_until(lambda: sp._was_done("pendiente"))
        assert sp.enqueue("pendiente", {"jobId": "pendiente"}, "p") is False
    finally:
        sp.stop()


# --- Política de reintentos: "velocidad ante todo" ---------------------------
# base_delay/max_delay enormes: un reintento rápido solo puede venir de que la
# impresora volvió a imprimir, no de que la espera venza. Lo que pasa con una
# impresora caída está en test_spooler_impresora_caida.py.

def _retry_spooler(db_path, fail_printers, log):
    def print_fn(ticket):
        log.append(ticket["n"])
        if ticket["p"] in fail_printers:
            raise RuntimeError("offline")
    return DurablePrintSpooler(print_fn, db_path=db_path, base_delay=1000.0,
                               max_delay=1000.0, idle_wait=0.02)


def test_exito_en_impresora_adelanta_fallido_de_la_misma(db_path):
    log, fail = [], {"X"}
    sp = _retry_spooler(db_path, fail, log)
    try:
        sp.enqueue("a", {"n": "a", "p": "X"}, "X")
        assert _wait_until(lambda: log.count("a") == 1)
        fail.clear()  # A queda esperando ~1000 s
        sp.enqueue("b", {"n": "b", "p": "X"}, "X")
        assert _wait_until(lambda: sp.pending_count() == 0, timeout=3.0)
        assert log == ["a", "b", "a"]
    finally:
        sp.stop()


def test_exito_en_x_no_adelanta_fallido_de_y(db_path):
    log, fail = [], {"Y"}
    sp = _retry_spooler(db_path, fail, log)
    try:
        sp.enqueue("a", {"n": "a", "p": "Y"}, "Y")
        assert _wait_until(lambda: log.count("a") == 1)
        sp.enqueue("b", {"n": "b", "p": "X"}, "X")
        assert _wait_until(lambda: "b" in log and sp.pending_count() == 1)
        time.sleep(0.3)
        assert log == ["a", "b"]
    finally:
        sp.stop()


def test_fallo_no_adelanta_otros_fallidos(db_path):
    log, fail = [], {"X"}
    sp = _retry_spooler(db_path, fail, log)
    try:
        sp.enqueue("a", {"n": "a", "p": "X"}, "X")
        assert _wait_until(lambda: log.count("a") == 1)
        sp.enqueue("b", {"n": "b", "p": "X"}, "X")
        assert _wait_until(lambda: log.count("b") == 1)
        time.sleep(0.3)
        assert log == ["a", "b"]  # A no se reintentó por el fallo de B
    finally:
        sp.stop()


def test_espera_maxima_es_de_dos_minutos_aunque_lleve_muchos_fallos(db_path):
    sp = DurablePrintSpooler(lambda t: None, db_path=db_path, idle_wait=0.05)
    try:
        assert all(sp._backoff_delay(n) <= 120.0 for n in range(1, 1001))
        assert sp._backoff_delay(1000) == 120.0
        assert sp._backoff_delay(1) < 120.0  # el segundo intento llega antes
    finally:
        sp.stop()


class _LockConGancho:
    """Lock que corre `gancho` una vez, al soltarlo por primera vez este hilo."""

    def __init__(self, lock, gancho):
        self._lock = lock
        self._gancho = gancho
        self._hilo = threading.current_thread()

    def __enter__(self):
        self._lock.acquire()

    def __exit__(self, *exc):
        self._lock.release()
        if threading.current_thread() is self._hilo and self._gancho:
            gancho, self._gancho = self._gancho, None
            gancho()


def test_reentrega_mientras_el_trabajo_termina_no_reimprime(db_path):
    """El worker termina justo entre las consultas de la reentrega."""
    printed = []
    imprimiendo = threading.Event()
    soltar = threading.Event()
    terminado = threading.Event()

    def print_fn(ticket):
        printed.append(ticket)
        imprimiendo.set()
        soltar.wait(timeout=5.0)

    sp = DurablePrintSpooler(print_fn, db_path=db_path, idle_wait=0.1,
                             on_success=lambda *a: terminado.set())
    try:
        ticket = {"jobId": "job-r", "printerName": "printerA"}
        sp.enqueue("job-r", ticket, "printerA")
        assert imprimiendo.wait(timeout=5.0)

        def terminar():
            soltar.set()
            assert terminado.wait(timeout=5.0)

        sp._lock = _LockConGancho(sp._lock, terminar)
        assert sp.enqueue("job-r", ticket, "printerA") is False
        assert sp.pending_count() == 0
        assert len(printed) == 1
    finally:
        soltar.set()
        sp.stop()
