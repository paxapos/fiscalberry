# coding=utf-8
"""
El servicio de Android cuando lo levanta el sistema y no la app.

La variante de Google Play vuelve a iniciar el servicio de impresión al prender
el equipo y después de una actualización (BootReceiver.java). Si el equipo
nunca se vinculó a un comercio no hay nada que imprimir: sin este corte el
servicio quedaba para siempre "esperando la vinculación", con su notificación
fija y la CPU y el WiFi retenidos — en el teléfono de alguien que instaló la
app, la abrió una vez y no la usó.

Y aun cuando la app lo inicia sin vincular, mientras espera no tiene por qué
retener la CPU ni el WiFi: recién hacen falta cuando hay conexiones abiertas.
"""

import pytest

from fiscalberry.android.app import service


class _Config:
    """Hace de Configberry: `adoptado` es una lista de respuestas sucesivas."""

    def __init__(self, respuestas):
        self._respuestas = list(respuestas)

    def is_comercio_adoptado(self):
        if len(self._respuestas) > 1:
            return self._respuestas.pop(0)
        return self._respuestas[0]


@pytest.fixture
def servicio(monkeypatch):
    """El servicio con Android, la configuración y las conexiones de mentira."""
    pasos = []
    estado = {"adoptado": [False], "pasos": pasos}

    class Controlador:
        def __init__(self):
            pasos.append("controlador")

        def start(self):
            pasos.append("servicios")
            raise KeyboardInterrupt()   # corta el "para siempre" del servicio

        def _stop_services_only(self):
            pasos.append("detener")

        @staticmethod
        def reset_singleton():
            pass

    def dormir(segundos):
        pasos.append("espera")
        if pasos.count("espera") > 50:
            raise AssertionError("el servicio se quedó esperando para siempre")

    monkeypatch.setattr(service, "Configberry", lambda: _Config(estado["adoptado"]))
    monkeypatch.setattr(service, "ServiceController", Controlador)
    monkeypatch.setattr(service, "sleep", dormir)
    monkeypatch.setattr(service, "show_foreground_notification",
                        lambda: pasos.append("notificacion"))
    monkeypatch.setattr(service, "acquire_wakelock", lambda: pasos.append("cpu") or True)
    monkeypatch.setattr(service, "acquire_wifi_lock", lambda: pasos.append("wifi") or True)
    monkeypatch.setattr(service, "release_hardware_locks", lambda: pasos.append("soltar"))
    monkeypatch.setattr(service, "detener_servicio", lambda: pasos.append("detenido"))
    monkeypatch.delenv("PYTHON_SERVICE_ARGUMENT", raising=False)
    return estado


def _iniciado_por_el_sistema(monkeypatch):
    # Lo que BootReceiver.java le pasa al servicio (p4a lo deja en esta variable).
    monkeypatch.setenv("PYTHON_SERVICE_ARGUMENT", service.INICIADO_POR_EL_SISTEMA)


def test_al_prender_el_equipo_sin_vincular_el_servicio_no_se_queda(servicio, monkeypatch):
    _iniciado_por_el_sistema(monkeypatch)
    servicio["adoptado"] = [False]

    service.run_service_logic()

    pasos = servicio["pasos"]
    assert "espera" not in pasos, "no tiene que quedarse esperando la vinculación"
    assert "cpu" not in pasos and "wifi" not in pasos
    assert "controlador" not in pasos


def test_sin_vincular_le_avisa_a_android_que_termino(servicio, monkeypatch):
    """Si solo terminara el proceso, Android lo volvería a levantar: el servicio
    es "sticky" y python-for-android sale con exit() sin avisar."""
    _iniciado_por_el_sistema(monkeypatch)
    servicio["adoptado"] = [False]

    service.run_service_logic()

    assert "detenido" in servicio["pasos"]


@pytest.mark.parametrize("adoptado", [[True], [False, True]])
def test_cuando_hay_que_imprimir_el_servicio_no_se_detiene_solo(servicio, monkeypatch,
                                                              adoptado):
    servicio["adoptado"] = adoptado

    service.run_service_logic()

    assert "detenido" not in servicio["pasos"]
    assert "servicios" in servicio["pasos"]


def test_detener_el_servicio_es_un_stopself(monkeypatch):
    """La función real (sin el reemplazo del fixture)."""
    llamadas = []

    class Servicio:
        def stopSelf(self):
            llamadas.append("stopSelf")

    class PythonService:
        mService = Servicio()

    monkeypatch.setattr(service, "ANDROID_AVAILABLE", True)
    monkeypatch.setattr(service, "PythonService", PythonService, raising=False)

    service.detener_servicio()

    assert llamadas == ["stopSelf"]


def test_detener_el_servicio_fuera_de_android_no_rompe():
    assert service.ANDROID_AVAILABLE is False

    service.detener_servicio()


def test_al_prender_el_equipo_ya_vinculado_arranca_la_impresion(servicio, monkeypatch):
    _iniciado_por_el_sistema(monkeypatch)
    servicio["adoptado"] = [True]

    service.run_service_logic()

    pasos = servicio["pasos"]
    assert "servicios" in pasos
    assert pasos.index("cpu") < pasos.index("servicios")
    assert pasos.index("wifi") < pasos.index("servicios")


def test_iniciado_por_la_app_sin_vincular_espera_la_vinculacion(servicio):
    """Como siempre: la app lo inicia y el servicio espera a que se vincule."""
    servicio["adoptado"] = [False, False, True]

    service.run_service_logic()

    pasos = servicio["pasos"]
    assert pasos.count("espera") == 2
    assert "servicios" in pasos


def test_mientras_espera_la_vinculacion_no_retiene_la_cpu_ni_el_wifi(servicio):
    servicio["adoptado"] = [False, False, True]

    service.run_service_logic()

    pasos = servicio["pasos"]
    ultima_espera = len(pasos) - 1 - pasos[::-1].index("espera")
    assert pasos.index("cpu") > ultima_espera
    assert pasos.index("wifi") > ultima_espera


def test_al_terminar_siempre_suelta_la_cpu_y_el_wifi(servicio):
    servicio["adoptado"] = [True]

    service.run_service_logic()

    assert servicio["pasos"][-1] == "soltar"


def test_el_arranque_del_sistema_usa_la_misma_palabra_que_el_servicio():
    """Arranque.java (lo usan el receptor de arranque y el vigía) y el servicio
    tienen que usar la misma palabra."""
    import os

    raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(raiz, "android_src", "com", "paxapos", "fiscalberry",
                           "Arranque.java"), encoding="utf-8") as fuente:
        java = fuente.read()

    assert '"%s"' % service.INICIADO_POR_EL_SISTEMA in java
