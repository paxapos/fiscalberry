# coding=utf-8
"""
Un ticket se intenta imprimir tres veces; si las tres fallan, se borra.

Hasta v3.7.2 un ticket que no salía quedaba en la cola unas 8 horas y salía
solo cuando la impresora volvía, también después de reiniciar el equipo. Para
ese entonces en el local ya lo habían resuelto de otra forma: PaxaPos ofrece
reimprimir una comanda apenas Fiscalberry le avisa que falló, y si la
reimprimían, al volver la impresora salían las dos.

Ahora:
  - se prueba al llegar, al minuto y a los 3 minutos;
  - si la tercera falla el ticket se borra y se le avisa al servidor que no
    salió y que no se va a reintentar: lo reimprime quien lo mandó;
  - el borrado no vuelve: ni al reiniciar, ni si el servidor lo reentrega.
"""

import threading
import time

import pytest

from fiscalberry.common import print_spooler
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
    return str(tmp_path / "spool_test.db")


class Avisos:
    """Lo que el spooler le cuenta a quien lo creó."""

    def __init__(self):
        self.fallos = []     # (job_id, intentos, final)
        self.exitos = []     # (job_id, intentos)

    def fallo(self, job_id, ticket, exc, intentos, final):
        self.fallos.append((job_id, intentos, final))

    def exito(self, job_id, ticket, result, intentos):
        self.exitos.append((job_id, intentos))

    def finales(self):
        return [(job_id, intentos) for job_id, intentos, final in self.fallos if final]


def _spooler(print_fn, db_path, avisos, **opciones):
    """Con la política de siempre (tres intentos) y esperas de centésimas."""
    opciones.setdefault("base_delay", 0.01)
    opciones.setdefault("max_delay", 0.02)
    opciones.setdefault("idle_wait", 0.05)
    return DurablePrintSpooler(print_fn, db_path=db_path, on_failure=avisos.fallo,
                               on_success=avisos.exito, **opciones)


def _siempre_falla(intentos):
    def print_fn(ticket):
        intentos.append(ticket["jobId"])
        raise RuntimeError("impresora apagada")
    return print_fn


def test_la_politica_es_tres_intentos_al_llegar_al_minuto_y_a_los_tres_minutos(db_path):
    sp = DurablePrintSpooler(lambda ticket: None, db_path=db_path)
    try:
        assert print_spooler.MAX_INTENTOS == 3
        assert sp._max_attempts == 3
        # Tras el primer fallo se espera un minuto; tras el segundo, dos más.
        assert sp._backoff_delay(1) == 60.0
        assert sp._backoff_delay(2) == 120.0
        # Con la impresora caída se la sigue probando cada dos minutos.
        assert sp._backoff_delay(3) == 120.0
        assert sp._backoff_delay(50) == 120.0
    finally:
        sp.stop()


def test_un_ticket_que_falla_tres_veces_se_borra_y_se_avisa(db_path):
    intentos, avisos = [], Avisos()
    sp = _spooler(_siempre_falla(intentos), db_path, avisos)
    try:
        sp.enqueue("comanda-1", {"jobId": "comanda-1"}, "cocina")

        assert _wait_until(lambda: avisos.finales())
        assert avisos.finales() == [("comanda-1", 3)]
        assert intentos == ["comanda-1"] * 3
        # Borrado: no queda esperando ni apartado como fallido.
        assert sp.pending_count() == 0
        assert sp.failed_count() == 0
        # Y no se lo sigue probando.
        time.sleep(0.2)
        assert len(intentos) == 3
    finally:
        sp.stop()


def test_si_sale_en_el_segundo_intento_no_se_borra(db_path):
    intentos, avisos = [], Avisos()

    def print_fn(ticket):
        intentos.append(ticket["jobId"])
        if len(intentos) == 1:
            raise RuntimeError("sin papel")

    sp = _spooler(print_fn, db_path, avisos)
    try:
        sp.enqueue("comanda-1", {"jobId": "comanda-1"}, "cocina")

        assert _wait_until(lambda: avisos.exitos)
        assert avisos.exitos == [("comanda-1", 2)]
        assert avisos.finales() == []
    finally:
        sp.stop()


def test_el_ticket_borrado_no_vuelve_al_reiniciar(db_path):
    intentos, avisos = [], Avisos()
    sp = _spooler(_siempre_falla(intentos), db_path, avisos)
    try:
        sp.enqueue("comanda-1", {"jobId": "comanda-1"}, "cocina")
        assert _wait_until(lambda: avisos.finales())
    finally:
        sp.stop()

    impresos = []
    otra_vez = _spooler(impresos.append, db_path, Avisos())
    try:
        time.sleep(0.2)
        assert impresos == []
        assert otra_vez.pending_count() == 0
        assert otra_vez.failed_count() == 0
    finally:
        otra_vez.stop()


def test_la_reentrega_de_un_ticket_borrado_no_se_imprime_y_se_avisa_que_fallo(db_path):
    """MQTT entrega "al menos una vez": el mismo jobId puede volver a llegar
    cuando la impresora ya anda, después de que en el local lo reimprimieron."""
    falla = threading.Event()
    falla.set()
    impresos, avisos = [], Avisos()

    def print_fn(ticket):
        if falla.is_set():
            raise RuntimeError("impresora apagada")
        impresos.append(ticket["jobId"])

    sp = _spooler(print_fn, db_path, avisos)
    try:
        sp.enqueue("comanda-1", {"jobId": "comanda-1"}, "cocina")
        assert _wait_until(lambda: avisos.finales())
        falla.clear()   # la impresora volvió

        assert sp.enqueue("comanda-1", {"jobId": "comanda-1"}, "cocina") is False

        time.sleep(0.2)
        assert impresos == []
        assert avisos.exitos == [], "decirle al servidor que salió lo sacaría de la lista de reimpresión"
        assert avisos.finales() == [("comanda-1", 3), ("comanda-1", 3)]
        # Una reimpresión trae otro jobId y sale.
        assert sp.enqueue("comanda-1-bis", {"jobId": "comanda-1-bis"}, "cocina") is True
        assert _wait_until(lambda: impresos == ["comanda-1-bis"])
    finally:
        sp.stop()


def test_la_memoria_de_borrados_sobrevive_al_reinicio(db_path):
    intentos, avisos = [], Avisos()
    sp = _spooler(_siempre_falla(intentos), db_path, avisos)
    try:
        sp.enqueue("comanda-1", {"jobId": "comanda-1"}, "cocina")
        assert _wait_until(lambda: avisos.finales())
    finally:
        sp.stop()

    impresos, despues = [], Avisos()
    otra_vez = _spooler(impresos.append, db_path, despues)
    try:
        assert otra_vez.enqueue("comanda-1", {"jobId": "comanda-1"}, "cocina") is False
        time.sleep(0.2)
        assert impresos == []
        assert despues.finales() == [("comanda-1", 3)]
    finally:
        otra_vez.stop()


def test_un_ticket_sin_jobid_borrado_se_acepta_si_llega_otro_igual(db_path):
    """Sin `jobId` el identificador sale del contenido: dos tickets iguales son
    dos pedidos distintos, y el segundo no puede quedar tapado por el primero."""
    falla = threading.Event()
    falla.set()
    impresos, avisos = [], Avisos()

    def print_fn(ticket):
        if falla.is_set():
            raise RuntimeError("impresora apagada")
        impresos.append(ticket)

    sp = _spooler(print_fn, db_path, avisos)
    try:
        sp.enqueue("hash-del-contenido", {"texto": "hola"}, "cocina")
        assert _wait_until(lambda: avisos.finales())
        falla.clear()

        assert sp.enqueue("hash-del-contenido", {"texto": "hola"}, "cocina") is True
        assert _wait_until(lambda: impresos == [{"texto": "hola"}])
    finally:
        sp.stop()


def test_con_la_impresora_caida_los_que_esperaban_se_borran_con_ella(db_path):
    """Los tres intentos son de la impresora: a un ticket que esperó tres
    fallos seguidos no hace falta mandárselo tres veces más."""
    intentos, avisos = [], Avisos()
    sp = _spooler(_siempre_falla(intentos), db_path, avisos)
    try:
        for n in range(1, 6):
            sp.enqueue(f"comanda-{n}", {"jobId": f"comanda-{n}"}, "cocina")

        assert _wait_until(lambda: len(avisos.finales()) == 5)
        assert sorted(job_id for job_id, _ in avisos.finales()) == [
            f"comanda-{n}" for n in range(1, 6)]
        assert sp.pending_count() == 0
        # Bastante menos que tres envíos por cada uno.
        assert len(intentos) <= 8
    finally:
        sp.stop()


def test_una_impresora_caida_no_le_gasta_intentos_a_otra(db_path):
    avisos = Avisos()
    impresos = []

    def print_fn(ticket):
        if ticket["printerName"] == "cocina":
            raise RuntimeError("impresora apagada")
        impresos.append(ticket["jobId"])

    sp = _spooler(print_fn, db_path, avisos)
    try:
        sp.enqueue("comanda-1", {"jobId": "comanda-1", "printerName": "cocina"}, "cocina")
        sp.enqueue("ticket-1", {"jobId": "ticket-1", "printerName": "barra"}, "barra")

        assert _wait_until(lambda: avisos.finales() and impresos)
        assert avisos.finales() == [("comanda-1", 3)]
        assert impresos == ["ticket-1"]
        assert avisos.exitos == [("ticket-1", 1)]
    finally:
        sp.stop()


# --- lo que ve el cajero ------------------------------------------------------------

def _problema(health, impresora="Cocina"):
    from fiscalberry.common import printer_health as ph

    health.reportar_falla(impresora, ph.PrinterProblem(ph.SIN_PAPEL, "x"))
    return ph


def test_el_aviso_ya_no_promete_que_los_tickets_salen_solos():
    from fiscalberry.common import printer_health as ph

    health = ph.PrinterHealth(publicar=lambda **_: None)
    _problema(health)

    _titulo, _mensaje, aviso = ph.resumen_para_pantalla(health.problemas(), pendientes=2)

    assert "salen solos" not in aviso and "no se pierden" not in aviso
    assert "3 veces" in aviso
    assert "reimprim" in aviso
    assert "2 tickets esperando" in aviso


@pytest.mark.parametrize("borrados, frase", [
    (1, "No salió 1 ticket y se borró: reimprimilo desde Paxapos."),
    (4, "No salieron 4 tickets y se borraron: reimprimilos desde Paxapos."),
])
def test_la_pantalla_dice_cuantos_tickets_se_borraron_y_de_que_impresora(borrados, frase):
    from fiscalberry.common import printer_health as ph

    health = ph.PrinterHealth(publicar=lambda **_: None)
    _problema(health)
    for _ in range(borrados):
        health.reportar_borrado("Cocina")

    titulo, _mensaje, aviso = ph.resumen_para_pantalla(health.problemas())

    assert "Cocina" in titulo
    assert aviso.startswith(frase)


def test_los_borrados_se_siguen_contando_aunque_cambie_el_problema_y_se_olvidan_al_imprimir():
    from fiscalberry.common import printer_health as ph

    health = ph.PrinterHealth(publicar=lambda **_: None)
    _problema(health)
    health.reportar_borrado("Cocina")
    health.reportar_falla("Cocina", ph.PrinterProblem(ph.NO_RESPONDE, "x"))
    health.reportar_borrado("Cocina")

    assert [p["borrados"] for p in health.problemas()] == [2]

    health.reportar_ok("Cocina")
    assert health.problemas() == []
    # Sin un problema anotado no hay dónde contarlo, y no lanza.
    health.reportar_borrado("Cocina")
    health.reportar_borrado(None)
    assert health.problemas() == []


def test_el_ticket_que_agota_sus_intentos_se_le_cuenta_a_su_impresora(monkeypatch):
    from fiscalberry.common import ComandosHandler as ch
    from fiscalberry.common import printer_health as ph
    from fiscalberry.common.print_spooler import PermanentJobError

    health = ph.PrinterHealth(publicar=lambda **_: None)
    _problema(health)
    monkeypatch.setattr(ch, "get_printer_health", lambda: health)

    class Confirmador:
        def __init__(self):
            self.fallos = []

        def reportar_fallo(self, *a):
            self.fallos.append(a)

    confirmador = Confirmador()
    avisar = ch._avisar_fallo(confirmador)
    ticket = {"printerName": "Cocina", "jobId": "comanda-1"}

    avisar("comanda-1", ticket, OSError("apagada"), 1, False)   # se va a reintentar
    assert health.problemas()[0].get("borrados", 0) == 0
    avisar("comanda-1", ticket, OSError("apagada"), 3, True)    # agotó sus intentos
    assert health.problemas()[0]["borrados"] == 1
    # Un ticket inválido no es un intento fallido de la impresora.
    avisar("comanda-2", ticket, PermanentJobError("payload inválido"), 1, True)
    assert health.problemas()[0]["borrados"] == 1
    # Al servidor se le avisa todo, como siempre.
    assert [(f[0], f[3], f[4]) for f in confirmador.fallos] == [
        ("comanda-1", 1, False), ("comanda-1", 3, True), ("comanda-2", 1, True)]
