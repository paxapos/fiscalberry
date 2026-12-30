# coding=utf-8
"""
La botonera de la pantalla principal: "Iniciar/Detener servicio", "Ver Logs" y,
si se pidió el asistente, "Impresoras".

En Android el botón de detener estuvo oculto, porque no detenía nada. Google
Play exige que quien usa la app pueda detener su servicio en primer plano: ahora
detiene de verdad (test_servicio_desde_la_pantalla.py) y se ve en todos lados.
"""

import os

import pytest


# ---------------------------------------------------------------------------
# La pantalla principal
# ---------------------------------------------------------------------------

@pytest.fixture
def pantalla_principal(monkeypatch):
    """Arma la pantalla principal real (main.kv) con una app mínima."""
    pytest.importorskip("kivy")
    from kivy.app import App
    from kivy.lang import Builder
    from kivy.properties import BooleanProperty, NumericProperty, StringProperty

    # Registran en Kivy las clases que usa main.kv.
    from fiscalberry.ui import adopt_screen, log_screen  # noqa: F401
    from fiscalberry.ui import main_screen

    class AppMinima(App):
        queued_jobs = NumericProperty(0)
        queue_busy = BooleanProperty(False)
        inset_top = NumericProperty(0)
        inset_bottom = NumericProperty(0)
        siteName = StringProperty("Pizzeria")
        siteAlias = StringProperty("pizzeria")
        version = StringProperty("3.7.0")
        uuid = StringProperty("0123456789abcdef")
        host = StringProperty("")
        status_level = StringProperty("ok")
        status_message = StringProperty("Listo para imprimir")
        status_detail = StringProperty("")
        servidor_texto = StringProperty("conectado")
        servidor_nivel = StringProperty("ok")
        impresion_texto = StringProperty("conectada")
        impresion_nivel = StringProperty("ok")
        salud_mensaje = StringProperty("")
        salud_boton = StringProperty("")
        printer_problem_title = StringProperty("")
        printer_problem_message = StringProperty("")
        printer_problem_hint = StringProperty("")
        serviceRunning = BooleanProperty(True)
        deteniendo_servicio = BooleanProperty(False)
        printer_wizard_available = BooleanProperty(False)

        def open_printer_setup(self):
            pass

    app = AppMinima()
    monkeypatch.setattr(App, "_running_app", app)

    def olvidar_app_anterior():
        # En kv, `app` recuerda la primera app que vio: sin esto la pantalla
        # quedaría mirando la app de otro test.
        from kivy.lang import global_idmap
        object.__setattr__(global_idmap["app"], "_obj", None)

    kv = os.path.join(os.path.dirname(main_screen.__file__), "kv", "main.kv")
    Builder.unload_file(kv)
    olvidar_app_anterior()
    Builder.load_file(kv)
    try:
        yield app, main_screen.MainScreen(name="main")
    finally:
        Builder.unload_file(kv)
        olvidar_app_anterior()


def _botones(pantalla):
    from kivy.uix.button import Button
    return {w.text: w for w in pantalla.walk() if isinstance(w, Button)}


def _acomodar(pantalla, ancho=360, alto=640):
    """Hace el layout como si la pantalla midiera `ancho` x `alto`."""
    from kivy.base import EventLoop
    from kivy.clock import Clock
    from kivy.uix.recyclelayout import RecycleLayout

    def pasar_el_tiempo():
        for _ in range(5):
            Clock.tick()
            EventLoop.idle() if EventLoop.window else None

    pantalla.size = (ancho, alto)
    pasar_el_tiempo()
    pantalla.do_layout()
    listas = False
    for hijo in pantalla.walk():
        if isinstance(hijo, RecycleLayout):
            # A los renglones de una lista los acomoda la lista, con el reloj.
            listas = True
        elif hasattr(hijo, "do_layout"):
            hijo.do_layout()
    if listas:
        pasar_el_tiempo()


def test_el_boton_de_detener_se_ve_y_se_puede_tocar(pantalla_principal):
    app, pantalla = pantalla_principal

    _acomodar(pantalla)

    botones = _botones(pantalla)
    boton = botones["Detener servicio"]
    assert not boton.disabled
    assert boton.opacity == 1
    assert boton.width == pytest.approx(botones["Ver Logs"].width, abs=1)


def test_en_escritorio_los_dos_botones_llegan_a_los_bordes(pantalla_principal):
    """Donde estaba el botón "Impresoras" no queda un hueco ni nada que tocar."""
    app, pantalla = pantalla_principal

    app.printer_wizard_available = False
    _acomodar(pantalla)

    botones = _botones(pantalla)
    detener, logs = botones["Detener servicio"], botones["Ver Logs"]
    botonera = logs.parent
    assert detener.x == pytest.approx(botonera.x, abs=0.5)
    assert logs.right == pytest.approx(botonera.right, abs=0.5)
    assert logs.x - detener.right == pytest.approx(14, abs=1)
    impresoras = botones["Impresoras"]
    assert (impresoras.width, impresoras.opacity, impresoras.disabled) == (0, 0, True)


def test_con_el_asistente_pedido_los_tres_botones_se_reparten_la_fila(pantalla_principal):
    app, pantalla = pantalla_principal

    app.printer_wizard_available = True
    _acomodar(pantalla)

    botones = _botones(pantalla)
    detener, logs, impresoras = (botones["Detener servicio"], botones["Ver Logs"],
                                 botones["Impresoras"])
    botonera = logs.parent
    assert detener.x == pytest.approx(botonera.x, abs=0.5)
    assert impresoras.right == pytest.approx(botonera.right, abs=0.5)
    assert detener.width == pytest.approx(logs.width, abs=1)
    assert logs.width == pytest.approx(impresoras.width, abs=1)
    assert logs.x - detener.right == pytest.approx(14, abs=1)
    assert impresoras.x - logs.right == pytest.approx(14, abs=1)
