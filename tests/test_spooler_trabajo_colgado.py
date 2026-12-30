# coding=utf-8
"""
Un envío que no vuelve nunca no puede dejar muda a su impresora.

Hay drivers sin plazo de escritura (USB y serie de escritorio) y cualquier
llamada nativa se puede colgar. El hilo que imprime no se puede cortar desde
afuera, así que el carril quedaba ocupado para siempre: esa impresora no
imprimía más hasta matar el proceso, ni reiniciando los servicios, y en
pantalla no aparecía ningún problema.

Ahora un envío que lleva demasiado se da por colgado: se avisa (pantalla y
servidor) y el carril sigue con los demás trabajos. El trabajo colgado sigue
siendo de su hilo: no se reintenta mientras el hilo viva, porque un envío
trabado suele terminar cuando la impresora reacciona y el ticket saldría dos
veces.
"""

import threading
import time

import pytest

from fiscalberry.common import ComandosHandler as ch
from fiscalberry.common import print_spooler as ps
from fiscalberry.common.print_spooler import DurablePrintSpooler, TrabajoColgado
from fiscalberry.common.printer_health import NO_RESPONDE, PrinterHealth


def _wait_until(predicate, timeout=5.0, interval=0.01):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "spool_colgado.db")


class Impresora:
    """print_fn de prueba: la primera llamada de cada trabajo de `se_cuelgan`
    (todas, con `todos`) no vuelve hasta `soltar`; al volver lanza `al_soltar`
    si es una excepción."""

    def __init__(self, se_cuelgan=("j0",), todos=False):
        self.se_cuelgan = set(se_cuelgan)
        self.todos = todos
        self.soltar = threading.Event()
        self.al_soltar = None
        self.empezados = []
        self.impresos = []
        self._lock = threading.Lock()

    def __call__(self, ticket):
        n = ticket["n"]
        with self._lock:
            primera = n not in self.empezados
            self.empezados.append(n)
        if self.todos or (n in self.se_cuelgan and primera):
            self.soltar.wait(timeout=20.0)
            if self.al_soltar is not None:
                raise self.al_soltar
        with self._lock:
            self.impresos.append(n)


def _spooler(impresora, db_path, **kw):
    kw.setdefault("en_vuelo_max", 0.2)
    kw.setdefault("base_delay", 0.02)
    kw.setdefault("max_delay", 0.02)
    return DurablePrintSpooler(impresora, db_path=db_path, **kw)


def _encolar(sp, nombres, impresora="cocina"):
    for n in nombres:
        sp.enqueue(n, {"n": n, "jobId": n}, impresora)


def _colgado(sp, impresora, cuantos=1):
    """El spooler ya dio por colgados `cuantos` envíos y liberó el carril."""
    return _wait_until(
        lambda: sp.printing_count() == 0 and len(impresora.empezados) >= cuantos, timeout=3.0)


def _cerrar(sp, impresora):
    impresora.todos = False
    impresora.soltar.set()
    assert _wait_until(lambda: sp.stop(timeout=2.0))


# ------------------------------------------------------------ el carril sigue

def test_un_envio_que_no_vuelve_no_deja_muda_a_la_impresora(db_path):
    cocina = Impresora()
    sp = _spooler(cocina, db_path)
    try:
        _encolar(sp, ["j0", "j1", "j2"])

        assert _wait_until(lambda: cocina.impresos == ["j1", "j2"], timeout=3.0)
    finally:
        _cerrar(sp, cocina)


def test_el_despachador_se_despierta_solo_cuando_vence_el_plazo(db_path):
    """No sondea: duerme hasta el momento en que el envío se da por colgado."""
    cocina = Impresora()
    sp = _spooler(cocina, db_path, en_vuelo_max=0.3)      # idle_wait de producción
    try:
        _encolar(sp, ["j0", "j1"])
        assert _wait_until(lambda: cocina.empezados == ["j0"])
        original = sp._claim_next
        vueltas = []
        sp._claim_next = lambda: vueltas.append(1) or original()

        assert _wait_until(lambda: cocina.impresos == ["j1"], timeout=3.0)
        assert len(vueltas) <= 4, vueltas
    finally:
        _cerrar(sp, cocina)


def test_el_envio_colgado_se_avisa_una_vez_como_fallo_que_no_es_final(db_path):
    cocina = Impresora()
    fallos = []
    sp = _spooler(cocina, db_path, on_failure=lambda *a: fallos.append(a))
    try:
        _encolar(sp, ["j0"])

        assert _wait_until(lambda: len(fallos) == 1, timeout=3.0)
        job_id, ticket, exc, intentos, final = fallos[0]
        assert (job_id, ticket["n"], intentos, final) == ("j0", "j0", 1, False)
        assert isinstance(exc, TrabajoColgado)
        assert sp.pending_count() == 1, "sigue en la cola: no se sabe si salió"
        time.sleep(0.5)
        assert len(fallos) == 1
    finally:
        _cerrar(sp, cocina)


def test_las_otras_impresoras_ni_se_enteran(db_path):
    impresoras = Impresora()
    sp = _spooler(impresoras, db_path, en_vuelo_max=30.0)
    try:
        _encolar(sp, ["j0"])
        assert _wait_until(lambda: impresoras.empezados == ["j0"])
        _encolar(sp, ["b1", "b2"], impresora="barra")

        assert _wait_until(lambda: impresoras.impresos == ["b1", "b2"], timeout=2.0)
    finally:
        _cerrar(sp, impresoras)


# ------------------------------------------------ el trabajo colgado es de su hilo

def test_el_trabajo_colgado_no_se_manda_otra_vez_mientras_su_envio_siga_vivo(db_path):
    cocina = Impresora()
    sp = _spooler(cocina, db_path)
    try:
        _encolar(sp, ["j0", "j1"])
        assert _wait_until(lambda: cocina.impresos == ["j1"], timeout=3.0)

        sp.retry_now()                       # "imprimir pendientes" tampoco lo repite
        time.sleep(0.5)

        assert cocina.empezados == ["j0", "j1"]
        assert sp.pending_count() == 1
    finally:
        _cerrar(sp, cocina)


def test_si_el_envio_colgado_termina_bien_el_ticket_queda_impreso_una_sola_vez(db_path):
    cocina = Impresora()
    exitos = []
    sp = _spooler(cocina, db_path, on_success=lambda *a: exitos.append(a[0]))
    try:
        _encolar(sp, ["j0"])
        assert _colgado(sp, cocina)

        cocina.soltar.set()                 # la impresora reaccionó: el ticket salió

        assert _wait_until(lambda: sp.pending_count() == 0, timeout=2.0)
        # El aviso sale después de anotarlo como impreso.
        assert _wait_until(lambda: exitos, timeout=2.0)
        assert exitos == ["j0"]
        assert sp.enqueue("j0", {"n": "j0", "jobId": "j0"}, "cocina") is False, \
            "quedó en la memoria de impresos: una reentrega no lo repite"
        assert cocina.empezados == ["j0"]
    finally:
        _cerrar(sp, cocina)


def test_si_el_envio_colgado_termina_con_error_el_trabajo_se_reintenta(db_path):
    cocina = Impresora()
    cocina.al_soltar = OSError("se desenchufó")
    fallos = []
    sp = _spooler(cocina, db_path, on_failure=lambda *a: fallos.append(type(a[2])))
    try:
        _encolar(sp, ["j0"])
        assert _colgado(sp, cocina)

        cocina.soltar.set()

        assert _wait_until(lambda: cocina.impresos == ["j0"], timeout=2.0)
        assert fallos == [TrabajoColgado, OSError]
        assert cocina.empezados == ["j0", "j0"]
    finally:
        _cerrar(sp, cocina)


def test_cerrar_no_espera_al_envio_colgado_y_el_spooler_queda_en_pausa(db_path):
    """Con la base abierta: cuando el envío vuelva tiene que poder anotarse como
    impreso, o un reinicio de los servicios lo mandaría otra vez."""
    cocina = Impresora()
    sp = _spooler(cocina, db_path)
    try:
        _encolar(sp, ["j0"])
        assert _colgado(sp, cocina)

        t0 = time.monotonic()
        assert sp.stop(timeout=10.0) is False
        assert time.monotonic() - t0 < 1.0
        assert sp.cerrado is False

        cocina.soltar.set()
        assert _wait_until(lambda: sp.pending_count() == 0, timeout=2.0)
    finally:
        _cerrar(sp, cocina)


# ------------------------------------------------------ un driver que se cuelga siempre

def test_un_driver_que_se_cuelga_siempre_no_junta_hilos_sin_limite(db_path):
    impresoras = Impresora(todos=True)
    sp = _spooler(impresoras, db_path)
    try:
        _encolar(sp, ["j%d" % i for i in range(ps.MAX_HILOS_COLGADOS + 3)])
        assert _colgado(sp, impresoras, cuantos=ps.MAX_HILOS_COLGADOS)
        time.sleep(0.5)

        assert len(impresoras.empezados) == ps.MAX_HILOS_COLGADOS

        impresoras.todos = False
        _encolar(sp, ["b1"], impresora="barra")
        assert _wait_until(lambda: "b1" in impresoras.impresos)
    finally:
        _cerrar(sp, impresoras)


def test_cuando_un_envio_colgado_vuelve_el_carril_tiene_otra_oportunidad(db_path):
    cocina = Impresora(todos=True)
    sp = _spooler(cocina, db_path)
    try:
        trabajos = ["j%d" % i for i in range(ps.MAX_HILOS_COLGADOS + 2)]
        _encolar(sp, trabajos)
        assert _colgado(sp, cocina, cuantos=ps.MAX_HILOS_COLGADOS)

        cocina.todos = False
        cocina.soltar.set()

        assert _wait_until(lambda: sp.pending_count() == 0, timeout=3.0)
        assert sorted(cocina.impresos) == trabajos, "todos, y ninguno dos veces"
    finally:
        _cerrar(sp, cocina)


# ---------------------------------------------- el despachador no imprime él mismo

def test_si_no_se_puede_abrir_el_hilo_de_un_carril_el_trabajo_espera_y_sale_despues(
        db_path, monkeypatch):
    """Antes, sin hilos disponibles, imprimía el despachador: un envío colgado
    ahí dejaba sin imprimir a todas las impresoras."""
    rechazos = [1, 1]
    hilos_que_imprimieron = []

    class Hilo(threading.Thread):
        def start(self):
            if self.name == "print-spooler-carril" and rechazos:
                rechazos.pop()
                raise RuntimeError("can't start new thread")
            super().start()

    monkeypatch.setattr(threading, "Thread", Hilo)
    sp = DurablePrintSpooler(
        lambda t: hilos_que_imprimieron.append(threading.current_thread().name),
        db_path=db_path, base_delay=0.02, max_delay=0.02)
    try:
        _encolar(sp, ["j0"])

        assert _wait_until(lambda: sp.pending_count() == 0, timeout=3.0)
        assert hilos_que_imprimieron == ["print-spooler-carril"]
        assert rechazos == []
    finally:
        sp.stop()


# ------------------------------------------------------------- se ve en pantalla

@pytest.fixture
def servicio(monkeypatch, tmp_path):
    """El spooler del proceso, como lo arma el servicio, con una impresora de mentira."""
    cocina = Impresora()
    salud = PrinterHealth(publicar=lambda **kw: None)
    monkeypatch.setattr(ch, "get_printer_health", lambda: salud)
    monkeypatch.setattr(ch, "_spooler_print_fn", cocina)
    monkeypatch.setattr(ch, "_print_spooler", None)
    monkeypatch.setattr(ch, "ESPERA_TRABAJO_EN_VUELO", 0.1)
    monkeypatch.setattr(ps, "default_db_path", lambda: str(tmp_path / "spool.db"))
    monkeypatch.setattr(ch, "_carril_de_impresora", lambda nombre: nombre)

    class Confirmador:
        def __init__(self):
            self.fallos = []

        def reportar_exito(self, *a):
            pass

        reportar_descartado = reportar_exito

        def reportar_fallo(self, job_id, ticket, exc, intentos, final):
            self.fallos.append((job_id, type(exc), final))

    cocina.confirmador = Confirmador()
    import fiscalberry.common.confirmacion_impresion as confirmacion
    monkeypatch.setattr(confirmacion, "get_confirmador", lambda: cocina.confirmador)
    yield cocina
    cocina.soltar.set()
    sp = ch._print_spooler
    if sp is not None:
        _wait_until(lambda: sp.stop(timeout=2.0))


def test_la_impresora_colgada_aparece_en_pantalla_y_reiniciar_los_servicios_no_la_deja_muda(
        servicio):
    sp = ch.get_print_spooler()
    sp._en_vuelo_max = 0.3
    sp.enqueue("j0", {"n": "j0", "jobId": "j0", "printerName": "cocina"}, "cocina")
    assert _wait_until(lambda: servicio.empezados == ["j0"])

    ch.shutdown_print_spooler()             # "reiniciar servicios" con el envío colgado
    assert ch.get_print_spooler() is sp, "uno nuevo reimprimiría lo que está en la impresora"
    sp.enqueue("j1", {"n": "j1", "jobId": "j1", "printerName": "cocina"}, "cocina")

    assert _wait_until(lambda: "j1" in servicio.impresos, timeout=3.0)
    problemas = ch.print_status_snapshot()["printer_problems"]
    assert [(p["impresora"], p["tipo"]) for p in problemas] == [("cocina", NO_RESPONDE)]
    assert servicio.confirmador.fallos == [("j0", TrabajoColgado, False)], \
        "el servidor también se entera"
