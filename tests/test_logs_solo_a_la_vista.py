# coding=utf-8
"""
La pantalla de logs solo trabaja mientras se la está mirando.

Antes releía el log cada medio segundo aunque estuviera oculta, y lo ponía
entero en un solo cuadro de texto. Una pantalla oculta mide casi nada de ancho:
cada línea nueva del log hacía recalcular miles de renglones en el hilo de la
pantalla, justo cuando había movimiento (una reconexión, una tanda de
comandas), y la pantalla principal se quedaba dura.

Ahora el log se relee solo con la pantalla a la vista y va a una lista que
dibuja nada más que los renglones que se ven.
"""

import pytest

from test_boton_servicio_android import _acomodar, pantalla_principal  # noqa: F401


@pytest.fixture
def log():
    """El log de mentira: una lista de líneas que el test puede ir cambiando."""
    return ["2026-12-04 22:00:%02d INFO línea %d" % (i, i) for i in range(5)]


@pytest.fixture
def pantallas(pantalla_principal, monkeypatch, log):  # noqa: F811
    from kivy.clock import Clock
    from kivy.core.window import Window
    from kivy.uix.screenmanager import NoTransition, Screen, ScreenManager

    from fiscalberry.ui import log_screen

    lecturas = []

    def leer(path=None):
        lecturas.append(path)
        return "\n".join(log)

    monkeypatch.setattr(log_screen, "getLogFilePath", lambda: "/data/fiscalberry.log")
    monkeypatch.setattr(log_screen, "readLogTail", leer)

    administrador = ScreenManager(transition=NoTransition())
    administrador.add_widget(Screen(name="main"))
    logs = log_screen.LogScreen(name="logs")
    administrador.add_widget(logs)
    administrador.current = "main"
    try:
        yield administrador, logs, lecturas
    finally:
        Window.unbind(on_keyboard=logs._tecla)
        Clock.unschedule(logs.update_logs)


def _mostrar(administrador, nombre):
    from kivy.clock import Clock

    administrador.current = nombre
    for _ in range(3):      # el cambio de pantalla termina en el reloj de Kivy
        Clock.tick()


def _relojes_del_log(logs):
    from kivy.clock import Clock

    return [e for e in Clock.get_events() if e.get_callback() == logs.update_logs]


def test_con_la_pantalla_oculta_no_se_lee_el_log(pantallas):
    _, logs, lecturas = pantallas

    assert _relojes_del_log(logs) == []
    assert lecturas == []
    assert logs.ids.lista.data == []


def test_al_entrar_se_ve_el_log_enseguida_y_se_sigue_leyendo(pantallas, log):
    administrador, logs, lecturas = pantallas

    administrador.current = "logs"

    assert len(lecturas) == 1, "sin esperar al primer segundo del reloj"
    assert [fila["text"] for fila in logs.ids.lista.data] == log
    assert len(_relojes_del_log(logs)) == 1


def test_al_salir_se_deja_de_leer_y_se_suelta_lo_que_se_mostraba(pantallas):
    administrador, logs, lecturas = pantallas
    _mostrar(administrador, "logs")

    _mostrar(administrador, "main")

    assert _relojes_del_log(logs) == []
    assert logs.ids.lista.data == []
    assert logs.logs == ""


def test_entrar_dos_veces_no_deja_dos_relojes(pantallas):
    administrador, logs, _ = pantallas

    for _ in range(2):
        _mostrar(administrador, "logs")
        _mostrar(administrador, "main")
    _mostrar(administrador, "logs")

    assert len(_relojes_del_log(logs)) == 1


def test_si_el_log_no_cambio_no_se_vuelve_a_armar_la_lista(pantallas):
    administrador, logs, _ = pantallas
    _mostrar(administrador, "logs")
    logs.ids.lista.data = [{"text": "una marca"}]

    logs.update_logs(0)

    assert logs.ids.lista.data == [{"text": "una marca"}], "nadie la volvió a armar"


def test_una_linea_nueva_aparece_en_la_lista(pantallas, log):
    administrador, logs, _ = pantallas
    _mostrar(administrador, "logs")

    log.append("2026-12-04 22:01:00 ERROR Sin papel")
    logs.update_logs(0)

    assert logs.ids.lista.data[-1] == {"text": "2026-12-04 22:01:00 ERROR Sin papel"}
    assert logs.logs.endswith("Sin papel"), "lo que se comparte es lo que se ve"


def test_la_lista_tiene_un_tope_y_se_queda_con_lo_ultimo(pantallas, log):
    from fiscalberry.ui import log_screen

    administrador, logs, _ = pantallas
    log[:] = ["línea %d" % i for i in range(log_screen.MAX_LINEAS + 50)]

    _mostrar(administrador, "logs")

    filas = logs.ids.lista.data
    assert len(filas) == log_screen.MAX_LINEAS
    assert filas[-1]["text"] == "línea %d" % (log_screen.MAX_LINEAS + 49)


def test_solo_se_dibujan_los_renglones_que_entran_en_pantalla(pantallas, log):
    """De 300 líneas en un teléfono se ven unas veinte: el resto no existe."""
    from kivy.uix.label import Label

    administrador, logs, _ = pantallas
    log[:] = ["2026-12-04 22:00:00 INFO una línea de log bastante larga, número %d" % i
              for i in range(300)]
    _mostrar(administrador, "logs")

    _acomodar(administrador, 360, 640)

    renglones = [w for w in logs.ids.lista.walk(restrict=True) if isinstance(w, Label)]
    assert 5 < len(renglones) < 60
    assert all(r.height >= r.texture_size[1] for r in renglones), "ninguno cortado"


def test_quien_subio_a_leer_no_es_arrastrado_al_final(pantallas, log):
    administrador, logs, _ = pantallas
    log[:] = ["línea %d" % i for i in range(200)]
    _mostrar(administrador, "logs")
    _acomodar(administrador, 360, 640)
    logs.ids.lista.scroll_y = 0.6

    log.append("una más")
    logs.update_logs(0)

    assert logs.ids.lista.scroll_y == pytest.approx(0.6)


def test_un_error_al_leer_se_muestra_y_no_tumba_la_app(pantallas, monkeypatch):
    from fiscalberry.ui import log_screen

    administrador, logs, _ = pantallas

    def roto(path=None):
        raise OSError("disco lleno")

    monkeypatch.setattr(log_screen, "readLogTail", roto)

    _mostrar(administrador, "logs")

    assert "disco lleno" in logs.ids.lista.data[0]["text"]
