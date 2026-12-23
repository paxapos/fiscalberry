# coding=utf-8
"""
Tests del enrutamiento de impresión en ComandosHandler (Fase 1).

Verifican que un ticket con `printerName` se encola en el spooler durable y
responde "aceptado" de inmediato, sin depender de una impresora real ni bloquear.
También cubren dedup por job_id, preservación de payload RAW y el flag legacy
`sync_print_commands`.

Requiere las deps de runtime (paho, escpos); si faltan, el módulo se salta.
Ejecutar con el venv del proyecto:
    venv.cli/bin/python -m pytest tests/test_comandos_handler.py -v
"""

import logging
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("paho")
pytest.importorskip("escpos")

import fiscalberry.common.ComandosHandler as CH  # noqa: E402


class FakeSpooler:
    """Spooler de prueba: registra enqueues, deduplica por job_id, no imprime."""

    def __init__(self):
        self.calls = []
        self._jobs = set()
        self.retry_now_calls = 0
        self.discard_all_calls = 0
        self._failed = set()
        self.cerrado = False

    def reanudar(self):
        return not self.cerrado

    def enqueue(self, job_id, ticket, printer_name=None):
        self.calls.append((job_id, ticket, printer_name))
        is_new = job_id not in self._jobs
        self._jobs.add(job_id)
        return is_new

    def pending_count(self):
        return len(self._jobs)

    def failed_count(self):
        return len(self._failed)

    def retry_now(self):
        """Simula mover 'failed' -> 'pending' (#166, 'imprimir todos'; #226)."""
        self.retry_now_calls += 1
        n = len(self._failed)
        self._jobs |= self._failed
        self._failed.clear()
        return n, 0

    def discard_all(self, hasta=None):
        """Simula vaciar 'pending' + 'failed' (issue #166, 'descartar')."""
        self.discard_all_calls += 1
        self.discard_hasta = hasta
        ids = sorted(self._jobs | self._failed)
        self._jobs.clear()
        self._failed.clear()
        return ids


@pytest.fixture
def fake_spooler(monkeypatch):
    fake = FakeSpooler()
    monkeypatch.setattr(CH, "_print_spooler", fake)
    monkeypatch.setattr(CH, "_is_sync_print_mode", lambda: False)
    return fake


def test_ticket_with_printer_is_enqueued_and_accepted(fake_spooler):
    handler = CH.ComandosHandler()
    resp = handler.send_command({"printerName": "cocina", "printTexto": {"texto": "hola"}})

    r = resp["rta"]
    assert r["accepted"] is True
    assert r["queued"] is True
    assert r["duplicate"] is False
    assert r["job_id"]
    assert r["pending_count"] == 1
    assert r["failed_count"] == 0

    # Se encoló una vez, conservando printerName en el ticket persistido.
    assert len(fake_spooler.calls) == 1
    job_id, ticket, printer_name = fake_spooler.calls[0]
    assert printer_name == "cocina"
    assert ticket.get("printerName") == "cocina"


def test_duplicate_job_id_is_marked_duplicate(fake_spooler):
    handler = CH.ComandosHandler()
    ticket = {"printerName": "cocina", "jobId": "abc-123", "printTexto": {"texto": "x"}}

    resp1 = handler.send_command(dict(ticket))
    resp2 = handler.send_command(dict(ticket))

    assert resp1["rta"]["duplicate"] is False
    assert resp2["rta"]["duplicate"] is True
    # Mismo job_id explícito en ambos.
    assert fake_spooler.calls[0][0] == "abc-123"
    assert fake_spooler.calls[1][0] == "abc-123"


def test_printraw_payload_reaches_spooler_intact(fake_spooler):
    handler = CH.ComandosHandler()
    raw = {
        "printerName": "cocina",
        "printRaw": {"data": "H4sIAAAAAAAA/wtJLS7hAgAAAP//", "encoding": "gzip+base64"},
    }
    handler.send_command(dict(raw))

    _, ticket, _ = fake_spooler.calls[0]
    assert ticket["printRaw"] == raw["printRaw"]


def test_durable_path_does_not_require_real_printer(fake_spooler):
    """Impresora inexistente: igual se acepta durablemente sin lanzar ni bloquear."""
    handler = CH.ComandosHandler()
    resp = handler.send_command({"printerName": "no_existe", "printTexto": {"texto": "z"}})
    assert resp["rta"]["accepted"] is True
    assert "err" not in resp


def test_sync_print_mode_flag(monkeypatch):
    monkeypatch.setattr(CH.configberry, "get", lambda s, k, fallback=None: "false")
    assert CH._is_sync_print_mode() is False

    monkeypatch.setattr(CH.configberry, "get", lambda s, k, fallback=None: "true")
    assert CH._is_sync_print_mode() is True


def test_compute_job_id_stable_and_uses_jobid():
    # jobId explícito manda.
    assert CH.compute_job_id({"jobId": "fixed", "a": 1}) == "fixed"
    # Sin jobId: sha1 estable e independiente del orden de claves.
    a = CH.compute_job_id({"printerName": "p", "a": 1, "b": 2})
    b = CH.compute_job_id({"b": 2, "printerName": "p", "a": 1})
    assert a == b and len(a) == 40


def test_jobid_is_stripped_before_translating(monkeypatch):
    """El jobId (metadata de dedup del spooler) no debe llegar a EscPComandos
    como si fuera una accion: generaba 'Function not found' en la respuesta."""

    class FakeConfigberry:
        def get_config_for_printer(self, name):
            return {"driver": "Dummy"}

    monkeypatch.setattr(CH, "configberry", FakeConfigberry())

    ticket = {"printerName": "cocina", "jobId": "job-1", "printTexto": {"texto": "hola"}}
    resp = CH.runTraductor(ticket, None)

    actions = [item.get("action") for item in resp["result"]]
    assert "printTexto" in actions
    assert "jobId" not in actions
    assert not any(item.get("rta") == "Function not found" for item in resp["result"])


def test_setup_id_no_se_envia_al_constructor_del_driver(monkeypatch):
    real_dummy = CH.printer.Dummy

    def dummy_sin_metadata(**kwargs):
        assert "_setup_id" not in kwargs
        return real_dummy(**kwargs)

    class FakeConfigberry:
        def get_config_for_printer(self, name):
            return {"driver": "Dummy", "_setup_id": "windows:Cocina"}

    monkeypatch.setattr(CH, "configberry", FakeConfigberry())
    monkeypatch.setattr(CH.printer, "Dummy", dummy_sin_metadata)

    response = CH.runTraductor(
        {"printerName": "Cocina", "printTexto": {"texto": "prueba"}},
        None,
    )

    assert response["message"] == "Impresión exitosa"


def test_serial_recibe_baudrate_y_timeout_como_numeros_y_sin_metadatos(monkeypatch):
    """Lo que guarda el asistente para un USB que aparece como COM (#171)."""
    recibido = {}
    real_dummy = CH.printer.Dummy

    def serial_falso(**kwargs):
        recibido.update(kwargs)
        return real_dummy()

    class FakeConfigberry:
        def get_config_for_printer(self, name):
            return {"driver": "Serial", "devfile": "COM3", "baudrate": "9600",
                    "timeout": "2", "_setup_id": "serial:067b:2303:PL1",
                    "_otro_metadato": "x"}

    monkeypatch.setattr(CH, "configberry", FakeConfigberry())
    monkeypatch.setattr(CH.printer, "Serial", serial_falso)

    response = CH.runTraductor(
        {"printerName": "Cocina", "printTexto": {"texto": "prueba"}},
        None,
    )

    assert response["message"] == "Impresión exitosa"
    assert recibido == {"devfile": "COM3", "baudrate": 9600, "timeout": 2.0}


@pytest.mark.parametrize("texto,valor", [("false", False), ("False", False), ("0", False),
                                         ("no", False), ("true", True), ("1", True),
                                         ("sí", True)])
def test_serial_lee_los_si_no_del_config(texto, valor, monkeypatch):
    """bool("false") es True: un `dsrdtr = false` activaba el control de flujo."""
    recibido = {}
    monkeypatch.setattr(CH.printer, "Serial", lambda **kw: recibido.update(kw) or object())
    CH.build_driver({"driver": "Serial", "devfile": "COM3", "dsrdtr": texto,
                     "xonxoff": texto, "bytesize": "7", "stopbits": "1.5"})
    assert recibido["dsrdtr"] is valor and recibido["xonxoff"] is valor
    assert recibido["bytesize"] == 7 and recibido["stopbits"] == 1.5


def test_serial_con_un_si_no_invalido_es_un_error_claro(monkeypatch):
    monkeypatch.setattr(CH.printer, "Serial", lambda **kw: object())
    with pytest.raises(CH.DriverError, match="dsrdtr"):
        CH.build_driver({"driver": "Serial", "devfile": "COM3", "dsrdtr": "quizas"})
    assert CH.build_driver({"driver": "Serial", "devfile": "COM3", "stopbits": "2"})


def test_network_recibe_el_timeout_del_config_como_numero(monkeypatch):
    """
    Del config.ini todo llega como texto. python-escpos le pasa `timeout` a
    socket.settimeout(), que con "10" lanza TypeError y la impresión falla.
    """
    recibido = {}
    real_dummy = CH.printer.Dummy

    def network_falso(**kwargs):
        import socket
        socket.socket().settimeout(kwargs["timeout"])  # lo que hace escpos
        recibido.update(kwargs)
        return real_dummy()

    class FakeConfigberry:
        def get_config_for_printer(self, name):
            return {"driver": "Network", "host": "192.168.1.80",
                    "port": "9100", "timeout": "10"}

    monkeypatch.setattr(CH, "configberry", FakeConfigberry())
    monkeypatch.setattr(CH, "NetworkPorTandas", network_falso)

    response = CH.runTraductor(
        {"printerName": "Barra", "printTexto": {"texto": "prueba"}},
        None,
    )

    assert response["message"] == "Impresión exitosa"
    assert recibido["timeout"] == 10.0
    assert recibido["port"] == 9100


# ---------------------------------------------------------------------------
# Issue #166: comandos remotos "imprimir todos" / "descartar" sobre la cola.
# ---------------------------------------------------------------------------

def test_imprimir_pendientes_command_requeues_failed(fake_spooler):
    fake_spooler._failed.add("job-failed-1")

    handler = CH.ComandosHandler()
    resp = handler.send_command({"imprimirPendientes": True})

    assert fake_spooler.retry_now_calls == 1
    # Mismo formato que el resto de los comandos genéricos (getStatus, etc.):
    # {"rta": {"action": ..., "rta": {...datos...}}}
    action_response = resp["rta"]
    assert action_response["action"] == "imprimirPendientes"
    r = action_response["rta"]
    assert r["requeued_failed"] == 1
    assert r["retried_now"] == 0
    assert r["pending_count"] == 1
    assert r["failed_count"] == 0


def test_descartar_pendientes_command_discards_everything(fake_spooler):
    fake_spooler.enqueue("job-1", {"a": 1}, "cocina")
    fake_spooler._failed.add("job-failed-1")

    handler = CH.ComandosHandler()
    resp = handler.send_command({"descartarPendientes": True})

    assert fake_spooler.discard_all_calls == 1
    action_response = resp["rta"]
    assert action_response["action"] == "descartarPendientes"
    r = action_response["rta"]
    assert r["discarded"] == 2
    assert r["job_ids"] == ["job-1", "job-failed-1"]
    assert r["pending_count"] == 0
    assert r["failed_count"] == 0


# ---------------------------------------------------------------------------
# #225: "descartar" trae `hasta` (cuándo se apretó el botón) y vence.
# ---------------------------------------------------------------------------

def _avisos(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


def test_descartar_pendientes_con_hasta_descarta_solo_hasta_el_corte(fake_spooler, caplog):
    fake_spooler.enqueue("job-1", {"a": 1}, "cocina")
    hasta = int(time.time()) - 60

    with caplog.at_level(logging.WARNING):
        resp = CH.ComandosHandler().send_command({"descartarPendientes": True, "hasta": hasta})

    assert "err" not in resp
    assert fake_spooler.discard_all_calls == 1
    assert fake_spooler.discard_hasta == hasta
    assert resp["rta"]["rta"]["job_ids"] == ["job-1"]


def test_descartar_pendientes_vencido_no_descarta_nada(fake_spooler, caplog):
    fake_spooler.enqueue("job-1", {"a": 1}, "cocina")
    hasta = int(time.time()) - 16 * 60      # vencimiento por defecto: 15 min

    with caplog.at_level(logging.WARNING):
        resp = CH.ComandosHandler().send_command({"descartarPendientes": True, "hasta": hasta})

    assert fake_spooler.discard_all_calls == 0
    assert fake_spooler.pending_count() == 1
    assert "vencido" in resp["err"]
    assert any("vencido" in m for m in _avisos(caplog))


@pytest.mark.parametrize("hasta", [
    "1795470000",               # string
    1795470000.5,               # no entero
    True,                       # bool no es un epoch
    None,
    -1,
    "futuro",                   # se reemplaza por ahora + 1 h (ver el test)
])
def test_descartar_pendientes_con_hasta_invalido_no_descarta_nada(fake_spooler, caplog, hasta):
    if hasta == "futuro":
        hasta = int(time.time()) + 3600
    fake_spooler.enqueue("job-1", {"a": 1}, "cocina")

    with caplog.at_level(logging.WARNING):
        resp = CH.ComandosHandler().send_command({"descartarPendientes": True, "hasta": hasta})

    assert fake_spooler.discard_all_calls == 0
    assert fake_spooler.pending_count() == 1
    assert "ignorado" in resp["err"]
    assert _avisos(caplog)


def test_descartar_pendientes_sin_hasta_descarta_todo_con_warning(fake_spooler, caplog):
    """Paxapos viejo (sin `hasta`): se mantiene el comportamiento anterior, con aviso."""
    fake_spooler.enqueue("job-1", {"a": 1}, "cocina")

    with caplog.at_level(logging.WARNING):
        resp = CH.ComandosHandler().send_command({"descartarPendientes": True})

    assert "err" not in resp
    assert fake_spooler.discard_all_calls == 1
    assert fake_spooler.discard_hasta is None
    assert any("sin 'hasta'" in m for m in _avisos(caplog))


def test_descartar_vencimiento_se_lee_del_config(fake_spooler, monkeypatch):
    monkeypatch.setattr(
        CH.configberry, "get",
        lambda sec, key, fallback=None: "30" if key == "descartar_vencimiento_min" else fallback)
    hasta = int(time.time()) - 20 * 60

    resp = CH.ComandosHandler().send_command({"descartarPendientes": True, "hasta": hasta})

    assert "err" not in resp
    assert fake_spooler.discard_hasta == hasta


def test_imprimir_pendientes_with_nothing_pending_is_a_noop(fake_spooler, caplog):
    handler = CH.ComandosHandler()
    with caplog.at_level(logging.INFO):
        resp = handler.send_command({"imprimirPendientes": True})

    r = resp["rta"]["rta"]
    assert r["requeued_failed"] == 0
    assert r["retried_now"] == 0
    assert r["pending_count"] == 0
    assert r["failed_count"] == 0
    # #226: el resultado se loguea siempre, también cuando no había nada.
    assert any("imprimirPendientes" in r.getMessage() for r in caplog.records)


def test_imprimir_pendientes_reintenta_ya_un_pending_en_backoff(monkeypatch, tmp_path):
    """#226: con el spooler real, un 'pending' que espera su backoff se
    reintenta enseguida, no recién cuando vence la espera."""
    from fiscalberry.common.print_spooler import DurablePrintSpooler
    intentos = []

    def print_fn(ticket):
        intentos.append(ticket)
        if len(intentos) == 1:
            raise RuntimeError("impresora offline")

    sp = DurablePrintSpooler(print_fn, db_path=str(tmp_path / "s.db"), base_delay=60.0,
                             max_delay=60.0, idle_wait=5.0)
    monkeypatch.setattr(CH, "_print_spooler", sp)

    def esperar(condicion, timeout=2.0):
        limite = time.time() + timeout
        while time.time() < limite and not condicion():
            time.sleep(0.02)
        return condicion()

    def en_backoff():
        with sp._lock:
            return sp._conn.execute("SELECT 1 FROM jobs WHERE attempts=1").fetchone()

    try:
        sp.enqueue("job-1", {"x": 1}, "cocina")
        assert esperar(en_backoff)

        r = CH.ComandosHandler().send_command({"imprimirPendientes": True})["rta"]["rta"]

        assert esperar(lambda: sp.pending_count() == 0)
        assert len(intentos) == 2
        assert r["retried_now"] == 1 and r["requeued_failed"] == 0
    finally:
        sp.stop()


def test_shutdown_print_spooler_stops_and_clears_singleton_if_created(fake_spooler):
    """shutdown_print_spooler() (cierre ordenado, issue #165 propuesta 3) debe
    llamar a stop() sobre el spooler existente y dejar el singleton en None,
    sin crear uno nuevo si nunca se usó."""
    topes = []
    fake_spooler.stop = lambda timeout: topes.append(timeout) or True

    CH.shutdown_print_spooler()

    # #224: espera hasta 30 s a que termine el trabajo que se está imprimiendo.
    assert topes == [30.0]
    assert CH._print_spooler is None


def test_si_el_spooler_no_llego_a_cerrar_sigue_siendo_el_del_proceso(fake_spooler):
    """Con un trabajo todavía imprimiéndose, stop() deja el spooler en pausa.
    Soltarlo haría que el próximo get_print_spooler() arme otro sobre la misma
    base, que mandaría ese trabajo a la impresora por segunda vez."""
    reanudado = []
    fake_spooler.stop = lambda timeout: False
    fake_spooler.reanudar = lambda: reanudado.append(True) or True

    CH.shutdown_print_spooler()

    assert CH._print_spooler is fake_spooler
    assert CH.get_print_spooler() is fake_spooler
    assert reanudado == [True]


def test_un_spooler_cerrado_no_se_vuelve_a_entregar(fake_spooler, monkeypatch, tmp_path):
    monkeypatch.setattr("fiscalberry.common.print_spooler.default_db_path",
                        lambda: str(tmp_path / "spool.db"))
    fake_spooler.cerrado = True

    nuevo = CH.get_print_spooler()
    try:
        assert nuevo is not fake_spooler
        assert CH.get_print_spooler() is nuevo
    finally:
        nuevo.stop()


def test_reiniciar_los_servicios_con_un_trabajo_en_vuelo_no_lo_reimprime(monkeypatch, tmp_path):
    """Lo que hace el bucle del servicio de Android al reciclar: cerrar todo y
    volver a arrancar en el mismo proceso, con un ticket lento a medio salir."""
    import threading

    monkeypatch.setattr("fiscalberry.common.print_spooler.default_db_path",
                        lambda: str(tmp_path / "spool.db"))
    monkeypatch.setattr(CH, "_print_spooler", None)
    monkeypatch.setattr(CH, "ESPERA_TRABAJO_EN_VUELO", 0.1)
    soltar = threading.Event()
    empezados = []

    def imprimir(ticket):
        empezados.append(ticket["jobId"])
        soltar.wait(timeout=5.0)

    monkeypatch.setattr(CH, "_spooler_print_fn", imprimir)
    sp = CH.get_print_spooler()
    try:
        sp.enqueue("lento", {"jobId": "lento", "printerName": "cocina"}, "cocina")
        limite = time.time() + 2.0
        while not empezados and time.time() < limite:
            time.sleep(0.01)

        CH.shutdown_print_spooler()
        assert CH.get_print_spooler() is sp
        time.sleep(0.2)
        soltar.set()
        limite = time.time() + 2.0
        while sp.pending_count() and time.time() < limite:
            time.sleep(0.01)

        assert empezados == ["lento"]
        assert sp.pending_count() == 0
    finally:
        soltar.set()
        sp.stop()


def test_shutdown_print_spooler_is_noop_when_never_created(monkeypatch):
    """Si nunca se llamó a get_print_spooler(), shutdown_print_spooler() no
    debe instanciar uno (evita crear un .db real solo para cerrarlo)."""
    monkeypatch.setattr(CH, "_print_spooler", None)
    created = []
    monkeypatch.setattr(
        CH, "get_print_spooler",
        lambda: created.append(True) or None)

    CH.shutdown_print_spooler()

    assert created == []
    assert CH._print_spooler is None


# ---------------------------------------------------------------------------
# Impresora de red sin `timeout` en su sección
# ---------------------------------------------------------------------------

def test_network_sin_timeout_no_usa_el_minuto_de_python_escpos():
    """Una impresora que no contesta ocupaba a su carril 60 s por intento."""
    driver, _, opciones, _ = CH.build_driver({"driver": "Network", "host": "192.168.1.80"})

    assert opciones["timeout"] == CH.TIMEOUT_NETWORK == 10.0
    assert driver.timeout == 10.0


def test_network_respeta_el_timeout_de_su_seccion():
    driver, _, _, _ = CH.build_driver(
        {"driver": "Network", "host": "192.168.1.80", "timeout": "25"})

    assert driver.timeout == 25.0


# ---------------------------------------------------------------------------
# Lo que va al log
# ---------------------------------------------------------------------------

def test_el_log_dice_que_trae_el_ticket_pero_no_su_contenido(fake_spooler, caplog):
    """Un printRaw son hasta 3 MB de base64: en una línea de log borraba todo
    el historial, que es de tamaño fijo."""
    datos = "QUJD" * 5000
    with caplog.at_level(logging.DEBUG):
        CH.ComandosHandler().send_command({
            "printerName": "cocina", "jobId": "comanda-9",
            "printRaw": {"data": datos, "encoding": "base64"}})

    texto = "\n".join(r.getMessage() for r in caplog.records)
    assert datos[:40] not in texto
    assert "acciones=printRaw" in texto and "jobId=comanda-9" in texto
    assert "bytes=%d" % len(datos) in texto


def test_el_log_de_un_ticket_json_lista_sus_acciones(fake_spooler, caplog):
    with caplog.at_level(logging.INFO):
        CH.ComandosHandler().send_command({
            "printerName": "cocina",
            "printComanda": {"comanda": {"observacion": "sin sal, alérgico"}},
            "openDrawer": True})

    texto = "\n".join(r.getMessage() for r in caplog.records)
    assert "acciones=printComanda,openDrawer" in texto
    assert "alérgico" not in texto


def test_el_mismo_error_de_una_impresora_se_anota_una_vez_y_despues_cada_tanto(monkeypatch,
                                                                              caplog):
    """El spooler reintenta una impresora sin configurar cada 30 s, por horas."""
    monkeypatch.setattr(CH, "_errores_anotados", {})
    monkeypatch.setattr(CH, "publish_error", lambda **kw: None)
    reloj = {"ahora": 1000.0}
    monkeypatch.setattr(CH, "time", SimpleNamespace(monotonic=lambda: reloj["ahora"]))

    def intentar(impresora="no-existe"):
        return CH.runTraductor({"printerName": impresora, "printComanda": {}}, None)

    with caplog.at_level(logging.ERROR):
        for _ in range(5):
            assert "error" in intentar()
        assert len([r for r in caplog.records if "no-existe" in r.getMessage()]) == 1

        intentar("otra-que-tampoco")
        assert len([r for r in caplog.records if "otra-que-tampoco" in r.getMessage()]) == 1

        reloj["ahora"] += CH.INTERVALO_ERROR_REPETIDO + 1
        intentar()
        assert len([r for r in caplog.records if "no-existe" in r.getMessage()]) == 2


def test_una_impresora_caida_no_deja_una_linea_de_log_por_intento(monkeypatch, caplog):
    """Con la impresora apagada el spooler prueba cada 30 s, por horas: después
    del primer intento no puede quedar nada de INFO para arriba."""
    import fiscalberry.common.printer_error_detector as detector
    from fiscalberry.common.printer_health import PrinterHealth

    salud = PrinterHealth(publicar=lambda **kw: None)
    monkeypatch.setattr(CH, "get_printer_health", lambda: salud)
    monkeypatch.setattr(CH, "_errores_anotados", {})
    monkeypatch.setattr(detector, "publish_error", lambda **kw: None)
    monkeypatch.setattr(CH.configberry, "get_config_for_printer",
                        lambda nombre: {"driver": "Network", "host": "127.0.0.1", "port": "1"})

    def intentar():
        with pytest.raises(Exception):
            CH._spooler_print_fn({"printerName": "cocina", "jobId": "j1", "printTexto": "hola"})

    with caplog.at_level(logging.INFO):
        intentar()
        assert [r for r in caplog.records if r.levelno >= logging.ERROR], "la primera vez se dice"
        caplog.clear()
        for _ in range(3):
            intentar()

    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO] == []


def test_el_log_del_cajon_no_lleva_el_contenido_del_ticket(caplog):
    """Una venta en efectivo abre el cajón: su ticket entero (ítems, importes,
    datos del cliente) quedaba en el log."""
    from fiscalberry.common.EscPComandos import EscPComandos

    comandos = EscPComandos(CH.printer.Dummy())
    with caplog.at_level(logging.DEBUG):
        comandos.run({"printTexto": "Cliente: Juan Perez, DNI 30111222", "openDrawer": True})

    texto = "\n".join(r.getMessage() for r in caplog.records)
    assert "[CAJON]" in texto and "printTexto" in texto
    assert "Juan Perez" not in texto
