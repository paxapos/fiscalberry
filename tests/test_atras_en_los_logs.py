# coding=utf-8
"""
"Atrás" en la pantalla de logs vuelve a la pantalla anterior.

En Android el botón o el gesto de "Atrás" le llega a Kivy como la tecla 27
(Escape), y lo que Kivy hace por su cuenta con esa tecla es mandar la app a
segundo plano. Desde la pantalla principal está bien, pero desde los logs
alguien que toca "Atrás" espera volver a donde estaba y se encontraba con la
app cerrada: había que abrirla de nuevo.

La pantalla de logs ahora atiende esa tecla mientras está a la vista, y solo
mientras está a la vista.
"""

import pytest

from test_boton_servicio_android import pantalla_principal  # noqa: F401

ATRAS = 27


@pytest.fixture
def pantallas(pantalla_principal):  # noqa: F811
    """Un administrador de pantallas con la de logs real y dos de mentira."""
    from kivy.core.window import Window
    from kivy.uix.screenmanager import NoTransition, Screen, ScreenManager

    from fiscalberry.ui import log_screen

    administrador = ScreenManager(transition=NoTransition())
    administrador.add_widget(Screen(name="main"))
    administrador.add_widget(Screen(name="adopt"))
    logs = log_screen.LogScreen(name="logs")
    administrador.add_widget(logs)
    administrador.current = "main"
    try:
        yield administrador, logs
    finally:
        Window.unbind(on_keyboard=logs._tecla)


def _atendida(logs):
    """La tecla, tal como se la entrega Kivy a la pantalla de logs."""
    return logs._tecla(None, ATRAS, 0, None, [])


def test_atras_desde_los_logs_vuelve_a_la_principal(pantallas):
    administrador, logs = pantallas
    logs.volver_a = "main"
    administrador.current = "logs"

    assert _atendida(logs) is True, "si no la atiende, Kivy manda la app a segundo plano"
    assert administrador.current == "main"


def test_atras_vuelve_a_la_pantalla_desde_la_que_se_entro(pantallas):
    """A los logs también se entra desde la pantalla de vinculación."""
    administrador, logs = pantallas
    logs.volver_a = "adopt"
    administrador.current = "logs"

    _atendida(logs)

    assert administrador.current == "adopt"


def test_las_otras_teclas_no_se_tocan(pantallas):
    administrador, logs = pantallas
    administrador.current = "logs"

    assert logs._tecla(None, 13, 0, None, []) is False
    assert administrador.current == "logs"


def test_solo_escucha_el_teclado_mientras_esta_a_la_vista(pantallas):
    """Fuera de los logs, "Atrás" sigue haciendo lo de siempre."""
    from kivy.clock import Clock
    from kivy.core.window import Window

    administrador, logs = pantallas

    def mostrar(nombre):
        administrador.current = nombre
        for _ in range(3):      # el cambio de pantalla termina en el reloj de Kivy
            Clock.tick()

    def escuchando():
        return [o for o in Window.get_property_observers("on_keyboard")
                if getattr(o, "method_name", None) == "_tecla"]

    assert not escuchando()
    mostrar("logs")
    assert len(escuchando()) == 1
    mostrar("main")
    assert not escuchando()
    mostrar("logs")
    mostrar("logs")
    assert len(escuchando()) == 1, "atendería la tecla dos veces"
