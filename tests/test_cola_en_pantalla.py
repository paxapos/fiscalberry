"""
Botones «Imprimir todos» / «Descartar» de la pantalla principal (issue #166).

Usan el mismo camino que los comandos remotos imprimirPendientes /
descartarPendientes. En escritorio el spooler vive en el proceso de la
pantalla; en Android vive en el del servicio y se le pide por archivo.
"""

import json
import os
import time

import pytest

from fiscalberry.common import ComandosHandler as ch
from fiscalberry.common import service_status
from fiscalberry.common.printer_health import resumen_para_pantalla


class SpoolerFalso:
    def __init__(self, pendientes=3, fallidos=1):
        self.pendientes = pendientes
        self.fallidos = fallidos
        self.reintentos = 0
        self.descartes = []

    def printers_in_queue(self):
        return ["cocina"]

    def retry_now(self):
        self.reintentos += 1
        movidos, self.fallidos = self.fallidos, 0
        self.pendientes += movidos
        return movidos, 0

    def discard_all(self, hasta=None):
        self.descartes.append(hasta)
        total = self.pendientes + self.fallidos
        self.pendientes = self.fallidos = 0
        return ["job-%d" % i for i in range(total)]

    def pending_count(self):
        return self.pendientes

    def failed_count(self):
        return self.fallidos


@pytest.fixture
def spooler(monkeypatch):
    falso = SpoolerFalso()
    monkeypatch.setattr(ch, "_print_spooler", falso)
    return falso


@pytest.fixture
def carpeta(tmp_path, monkeypatch):
    monkeypatch.setattr(service_status, "_status_file_path",
                        lambda: str(tmp_path / "service_status.json"))
    return tmp_path


def test_el_resumen_avisa_de_trabajos_fallidos_sin_problema_de_impresora():
    titulo, mensaje, _ = resumen_para_pantalla([], 2, fallidos=2)
    assert titulo == "Hay tickets sin imprimir"
    assert "2 tickets" in mensaje


def test_el_resumen_no_avisa_por_la_cola_normal():
    assert resumen_para_pantalla([], 2) is None


def test_el_estado_separa_los_fallidos(spooler):
    snap = ch.print_status_snapshot()
    assert (snap["pending_jobs"], snap["failed_jobs"]) == (4, 1)


def test_el_servicio_atiende_el_pedido_una_sola_vez(spooler, carpeta):
    pedido = service_status.pedir_al_servicio({"imprimirPendientes": True})
    assert service_status.leer_respuesta(pedido) is None

    assert service_status.atender_pedido(ch.ejecutar_comando_de_cola) is True
    assert service_status.atender_pedido(ch.ejecutar_comando_de_cola) is False

    assert spooler.reintentos == 1
    respuesta = service_status.leer_respuesta(pedido)
    assert respuesta["rta"]["requeued_failed"] == 1
    assert service_status.leer_respuesta("otro") is None


def test_un_pedido_viejo_no_se_ejecuta(spooler, carpeta):
    (carpeta / "service_request.json").write_text(json.dumps(
        {"id": "x", "ts": time.time() - 600, "comando": {"imprimirPendientes": True}}))

    assert service_status.atender_pedido(ch.ejecutar_comando_de_cola) is False
    assert spooler.reintentos == 0
    assert not os.path.exists(carpeta / "service_request.json")


def test_un_pedido_que_falla_responde_el_error(carpeta):
    def rompe(comando):
        raise RuntimeError("base bloqueada")

    pedido = service_status.pedir_al_servicio({"imprimirPendientes": True})
    service_status.atender_pedido(rompe)
    assert "base bloqueada" in service_status.leer_respuesta(pedido)["err"]


# ── Pantalla ────────────────────────────────────────────────────────────────

pytest.importorskip("kivy")


@pytest.fixture
def modulo():
    from fiscalberry.ui import fiscalberry_app
    return fiscalberry_app


def _app(modulo, android=False):
    Real = modulo.FiscalberryApp

    class AppFalsa:
        imprimir_pendientes = Real.imprimir_pendientes
        descartar_pendientes = Real.descartar_pendientes
        confirmar_descarte = Real.confirmar_descarte
        _accion_sobre_la_cola = Real._accion_sobre_la_cola
        _esperar_respuesta_del_servicio = Real._esperar_respuesta_del_servicio
        _terminar_accion_de_cola = Real._terminar_accion_de_cola
        _check_printer_status = Real._check_printer_status
        _recompute_status = Real._recompute_status

        def __init__(self):
            self._is_android = android
            self.queue_busy = False
            self.queued_jobs = 0
            self.printer_has_problem = False
            self.printer_problem_title = ""
            self.printer_problem_message = ""
            self.printer_problem_hint = ""
            self.sioConnected = self.rabbitMqConnected = True
            self.snap = {}
            self.avisos = []

        def _service_status_snapshot(self):
            return self.snap or ch.print_status_snapshot()

        def _mostrar_aviso_de_cola(self, texto):
            self.avisos.append(texto)

    return AppFalsa()


def test_imprimir_todos_en_escritorio(modulo, spooler):
    app = _app(modulo)
    app.imprimir_pendientes()

    assert spooler.reintentos == 1
    assert app.avisos == ["Se mandaron a imprimir 4 tickets."]
    assert app.queue_busy is False


def test_descartar_en_escritorio(modulo, spooler):
    app = _app(modulo)
    hasta = int(time.time())
    app.descartar_pendientes(hasta)

    assert spooler.descartes == [hasta]
    assert app.avisos == ["Se descartaron 4 tickets."]
    assert app.queued_jobs == 0


def test_en_android_se_le_pide_al_servicio(modulo, spooler, carpeta, monkeypatch):
    agendado = []
    monkeypatch.setattr(modulo.Clock, "schedule_once", lambda fn, t=0: agendado.append(fn))
    app = _app(modulo, android=True)

    app.imprimir_pendientes()
    assert spooler.reintentos == 0 and app.queue_busy is True
    app.imprimir_pendientes()

    service_status.atender_pedido(ch.ejecutar_comando_de_cola)
    agendado.pop()(0)

    assert spooler.reintentos == 1
    assert app.avisos == ["Se mandaron a imprimir 4 tickets."]
    assert app.queue_busy is False and agendado == []


def test_en_android_sin_respuesta_se_retira_el_pedido(modulo, carpeta, monkeypatch):
    agendado = []
    monkeypatch.setattr(modulo.Clock, "schedule_once", lambda fn, t=0: agendado.append(fn))
    app = _app(modulo, android=True)

    app.descartar_pendientes(int(time.time()))
    for _ in range(200):
        if not agendado:
            break
        agendado.pop()(0)

    assert app.avisos == ["El servicio de impresión no respondió. Probá de nuevo."]
    assert app.queue_busy is False
    assert not os.path.exists(carpeta / "service_request.json")


def test_descartar_pide_confirmacion(modulo, spooler, monkeypatch):
    from kivy.uix.button import Button
    from kivy.uix.popup import Popup

    abiertos = []
    def open(self, *a):
        abiertos.append(self)

    def dismiss(self, *a):
        pass

    monkeypatch.setattr(Popup, "open", open)
    monkeypatch.setattr(Popup, "dismiss", dismiss)
    app = _app(modulo)

    app.confirmar_descarte()
    botones = {w.text: w for w in abiertos[0].content.walk() if isinstance(w, Button)}
    botones["Cancelar"].dispatch("on_release")
    assert spooler.descartes == []

    botones["Descartar"].dispatch("on_release")
    assert len(spooler.descartes) == 1 and spooler.descartes[0] is not None


def test_la_pantalla_cuenta_los_trabajos(modulo, spooler):
    app = _app(modulo)
    app._check_printer_status(0)

    assert app.queued_jobs == 4
    assert app.printer_problem_title == "Hay tickets sin imprimir"
    assert (app.status_level, app.status_message) == ("warn", "Hay tickets sin imprimir")


def test_botones_de_la_pantalla_principal(monkeypatch):
    from kivy.app import App
    from kivy.lang import Builder
    from kivy.lang.parser import global_idmap
    from kivy.properties import BooleanProperty, NumericProperty, StringProperty

    from fiscalberry.ui import main_screen

    class AppMinima(App):
        inset_top = NumericProperty(0)
        inset_bottom = NumericProperty(0)
        siteName = StringProperty("")
        siteAlias = StringProperty("")
        uuid = StringProperty("")
        host = StringProperty("")
        tenant = StringProperty("")
        version = StringProperty("")
        logs = StringProperty("")
        logo_image = StringProperty("")
        status_level = StringProperty("ok")
        status_message = StringProperty("")
        printer_problem_title = StringProperty("")
        printer_problem_message = StringProperty("")
        printer_problem_hint = StringProperty("")
        sioConnected = BooleanProperty(True)
        rabbitMqConnected = BooleanProperty(True)
        serviceRunning = BooleanProperty(True)
        printer_wizard_available = BooleanProperty(False)
        service_toggle_available = BooleanProperty(True)
        queued_jobs = NumericProperty(0)
        queue_busy = BooleanProperty(False)

        def __init__(self, **kw):
            super().__init__(**kw)
            self.llamadas = []

        def imprimir_pendientes(self):
            self.llamadas.append("imprimir")

        def confirmar_descarte(self):
            self.llamadas.append("descartar")

    app = AppMinima()
    monkeypatch.setattr(App, "_running_app", app)
    # El `app.` del .kv recuerda la primera App que lo usó en el proceso.
    monkeypatch.setitem(global_idmap, "app", app)
    kv = os.path.join(os.path.dirname(main_screen.__file__), "kv", "main.kv")
    Builder.load_file(kv)
    try:
        pantalla = main_screen.MainScreen(name="main")
        fila = pantalla.ids.acciones_de_cola
        assert (fila.opacity, fila.disabled, fila.height) == (0, True, 0)

        app.printer_problem_title = "Hay tickets sin imprimir"
        app.queued_jobs = 2
        assert fila.opacity == 1 and not fila.disabled and fila.height > 0

        pantalla.ids.boton_imprimir_todos.dispatch("on_release")
        pantalla.ids.boton_descartar.dispatch("on_release")
        assert app.llamadas == ["imprimir", "descartar"]
    finally:
        Builder.unload_file(kv)
