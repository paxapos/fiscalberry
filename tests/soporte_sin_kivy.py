# coding=utf-8
"""
Plugin de pytest para correr la suite en un Python sin Kivy.

    PYTHONPATH=tests python -m pytest tests -p soporte_sin_kivy

El APK de Google Play lleva Python 3.14, y para esa versión todavía no hay un
Kivy que se instale con pip. La CI corre igual en 3.14 todo lo que no es
pantalla (conexiones, servicio, impresión, que es lo que comparte el APK): con
este plugin, un test que no puede ni empezar porque falta Kivy se saltea en
vez de contar como error. Cualquier otra falla sigue siendo una falla.

No se carga solo: con Kivy instalado, que falte uno de sus módulos es un error
de verdad.
"""

import pytest

MOTIVO = "necesita Kivy, que no está instalado en este Python"


def _falta_kivy(error):
    return (isinstance(error, ModuleNotFoundError)
            and (error.name or "").split(".")[0] == "kivy")


@pytest.hookimpl(wrapper=True)
def pytest_make_collect_report(collector):
    informe = yield
    # El módulo de tests que importa Kivy (o algo de la pantalla) al cargarse.
    if informe.failed and "ModuleNotFoundError: No module named 'kivy" in str(informe.longrepr):
        informe.outcome = "skipped"
        informe.longrepr = (str(collector.path), 0, "Skipped: " + MOTIVO)
    return informe


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    informe = yield
    # El test, o uno de sus fixtures, que lo importa recién al correr.
    if call.excinfo is not None and _falta_kivy(call.excinfo.value):
        informe.outcome = "skipped"
        informe.longrepr = (str(item.path), item.location[1] or 0, "Skipped: " + MOTIVO)
    return informe
