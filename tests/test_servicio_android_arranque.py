# coding=utf-8
"""
El servicio de Android en un equipo sin vincular, y lo que hace al arrancar.

La variante de Google Play vuelve a iniciar el servicio de impresión al prender
el equipo y después de una actualización (BootReceiver.java). Si el equipo
nunca se vinculó no hay nada que imprimir: sin este corte el servicio quedaba
para siempre "esperando la vinculación", con su notificación fija y la CPU y el
WiFi retenidos, en el teléfono de alguien que instaló la app, la abrió una vez
y no la usó.

Lo mismo vale lo inicie quien lo inicie: sin vincular, el servicio se detiene.
La pantalla lo inicia cuando el equipo queda vinculado.
"""

import pytest

from fiscalberry.android.app import service


class _Config:
    """Hace de Configberry: `adoptado` es una lista de respuestas sucesivas."""

    def __init__(self, respuestas):
        self._respuestas = list(respuestas)

    def is_comercio_adoptado(self):
        respuesta = self._respuestas[0]
        if len(self._respuestas) > 1:
            self._respuestas.pop(0)
        if isinstance(respuesta, Exception):
            raise respuesta
        return respuesta


class _Notificacion:
    def __init__(self, pasos):
        self._pasos = pasos

    def mostrar(self, titulo, texto):
        self._pasos.append(("notificación", titulo, texto))

    def quitar(self):
        self._pasos.append("quitar la notificación")


class _Seguimiento:
    def __init__(self, pasos):
        self._pasos = pasos

    def iniciar(self):
        self._pasos.append("seguimiento")

    def detener(self):
        self._pasos.append("fin del seguimiento")

    def los_servicios_terminaron(self):
        pass


@pytest.fixture
def servicio(monkeypatch):
    """El servicio con Android, la configuración y las conexiones de mentira."""
    pasos = []
    estado = {"adoptado": [False], "pasos": pasos}

    class Controlador:
        STATUS_WRITE_INTERVAL_SECONDS = 5

        def __init__(self):
            pasos.append("controlador")

        @staticmethod
        def agregar_al_estado(clave, proveedor):
            pasos.append("estado:" + clave)

        @staticmethod
        def avisar_en_cada_vuelta(aviso):
            pass

        @staticmethod
        def publicar_espera(motivo, segundos, desde):
            pass

        def start(self):
            pasos.append("servicios")
            raise KeyboardInterrupt()   # corta el "para siempre" del servicio

        def detener_para_reiniciar(self):
            pasos.append("detener")

        def consumir_reinicio_solicitado(self):
            return False

        @staticmethod
        def reset_singleton():
            pass

    def configberry():
        # Configberry es uno solo para todo el proceso.
        if "config" not in estado:
            estado["config"] = _Config(estado["adoptado"])
        return estado["config"]

    monkeypatch.setattr(service, "Configberry", configberry)
    monkeypatch.setattr(service, "ServiceController", Controlador)
    monkeypatch.setattr(service, "Seguimiento", lambda *a, **k: _Seguimiento(pasos))
    monkeypatch.setattr(service, "crear_notificacion", lambda api: _Notificacion(pasos))
    monkeypatch.setattr(service.salud, "leer_salud", lambda: {
        "sin_restriccion_de_bateria": None, "segundo_plano_restringido": None,
        "notificaciones": None, "arranque_rechazado": None})
    monkeypatch.setattr(service, "retener_cpu", lambda: pasos.append("cpu") or True)
    monkeypatch.setattr(service, "retener_wifi", lambda: pasos.append("wifi") or True)
    monkeypatch.setattr(service, "soltar_cpu_y_wifi", lambda: pasos.append("soltar"))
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


def test_cuando_hay_que_imprimir_el_servicio_no_se_detiene_solo(servicio):
    servicio["adoptado"] = [True]

    service.run_service_logic()

    assert "detenido" not in servicio["pasos"]
    assert "servicios" in servicio["pasos"]


def test_detener_el_servicio_es_un_stopself(monkeypatch):
    """La función real (sin el reemplazo del fixture)."""
    llamadas = []

    class Servicio:
        def stopSelf(self):
            llamadas.append("stopSelf")

    monkeypatch.setattr(service, "_servicio", lambda: Servicio())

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


def test_iniciado_por_la_app_sin_vincular_tampoco_se_queda(servicio):
    """Antes esperaba la vinculación para siempre, con la notificación fija.
    La pantalla solo lo inicia con el equipo vinculado, y lo inicia de nuevo
    apenas se vincula."""
    servicio["adoptado"] = [False]

    service.run_service_logic()

    pasos = servicio["pasos"]
    assert "controlador" not in pasos
    assert "cpu" not in pasos and "wifi" not in pasos
    assert pasos[-1] == "detenido"


def test_detenido_desde_la_app_termina_sin_conectarse(servicio, monkeypatch):
    """Si estaba colgado, su propio control lo mata y Android lo reinicia: tiene
    que ver que lo habían detenido y no volver a imprimir."""
    servicio["adoptado"] = [True]
    monkeypatch.setattr(service, "parada_pedida", lambda: True)

    service.run_service_logic()

    pasos = servicio["pasos"]
    assert "servicios" not in pasos and "cpu" not in pasos
    assert pasos[-1] == "detenido"


def test_avisarle_a_android_es_lo_ultimo_que_hace(servicio):
    """python-for-android mata el proceso apenas Android destruye el servicio:
    lo que quede por hacer después del stopSelf puede no llegar a hacerse."""
    servicio["adoptado"] = [False]

    service.run_service_logic()

    pasos = servicio["pasos"]
    assert pasos.index("soltar") < pasos.index("detenido")
    assert pasos[-1] == "detenido"


def test_al_desvincularse_no_deja_ninguna_notificacion(servicio):
    """Si Android no tenía al servicio en primer plano, la que haya publicado
    Python es una notificación común: stopSelf no se la lleva."""
    servicio["adoptado"] = [True, False]

    service.run_service_logic()

    pasos = servicio["pasos"]
    assert pasos.index("fin del seguimiento") < pasos.index("quitar la notificación"), \
        "primero se frena a quien la publica"
    assert pasos.index("quitar la notificación") < pasos.index("detenido")


def test_si_termina_por_un_error_tampoco_la_deja(servicio):
    servicio["adoptado"] = [True]

    service.run_service_logic()

    assert "quitar la notificación" in servicio["pasos"]
    assert "detenido" not in servicio["pasos"]


def test_un_error_al_arrancar_no_es_una_desvinculacion(servicio, monkeypatch):
    """Si el proceso termina por un error Android lo vuelve a levantar (es
    "sticky"); con un stopSelf quedaría detenido hasta que alguien abra la app."""
    def rota():
        raise RuntimeError("error de programación")

    servicio["adoptado"] = [True]
    monkeypatch.setattr(service, "SaludDelServicio", rota)

    service.run_service_logic()

    assert "detenido" not in servicio["pasos"]
    assert "soltar" in servicio["pasos"]


def test_si_al_arrancar_no_se_puede_saber_si_esta_vinculado_insiste(servicio, monkeypatch):
    """Con el config.ini ilegible no hay respuesta, ni una anterior a la que
    volver. Terminar el proceso lo dejaba a merced de que Android quiera
    reiniciar el servicio, y con la app cerrada y sin el permiso de batería no
    quiere."""
    esperas = []

    class Reintentos:
        def esperar(self, parar):
            esperas.append(parar.is_set())
            return False

    monkeypatch.setattr(service, "Reintentos", Reintentos)
    servicio["adoptado"] = [RuntimeError("config.ini ilegible")] * 3 + [False]

    service.run_service_logic()

    assert esperas == [False] * 3
    assert servicio["pasos"][-1] == "detenido", "recién cuando contestó que no"


def test_si_la_configuracion_no_se_puede_abrir_tambien_insiste(servicio, monkeypatch):
    intentos = []

    def configberry():
        intentos.append(1)
        if len(intentos) < 3:
            raise OSError("sin permiso sobre la carpeta")
        return _Config([False])

    class Reintentos:
        def esperar(self, parar):
            return False

    monkeypatch.setattr(service, "Reintentos", Reintentos)
    monkeypatch.setattr(service, "Configberry", configberry)

    service.run_service_logic()

    assert len(intentos) == 3
    assert servicio["pasos"][-1] == "detenido"


def test_mientras_no_se_puede_leer_la_configuracion_la_notificacion_lo_dice(servicio,
                                                                           monkeypatch):
    """Sin esto quedaba el "Iniciando…" del arranque todo el tiempo que durara."""
    class Reintentos:
        def esperar(self, parar):
            return False

    monkeypatch.setattr(service, "Reintentos", Reintentos)
    servicio["adoptado"] = [RuntimeError("config.ini ilegible")] * 3 + [False]

    service.run_service_logic()

    pasos = servicio["pasos"]
    avisos = [paso for paso in pasos if isinstance(paso, tuple)]
    assert avisos == [("notificación", "No está imprimiendo",
                       "No se puede leer la configuración")], "una vez, no en cada intento"
    assert pasos.index("quitar la notificación") < pasos.index("detenido")


def test_si_la_configuracion_se_lee_de_entrada_no_hay_nada_que_avisar(servicio):
    servicio["adoptado"] = [False]

    service.run_service_logic()

    assert "quitar la notificación" not in servicio["pasos"], "ni se llegó a armar"


def test_la_salud_de_android_se_publica_en_el_estado_del_servicio(servicio):
    servicio["adoptado"] = [True]

    service.run_service_logic()

    assert "estado:salud" in servicio["pasos"]


def test_el_seguimiento_acompana_a_los_servicios_y_termina_con_ellos(servicio):
    servicio["adoptado"] = [True]

    service.run_service_logic()

    pasos = servicio["pasos"]
    assert pasos.index("seguimiento") < pasos.index("servicios")
    assert pasos.index("servicios") < pasos.index("fin del seguimiento")


def test_al_terminar_siempre_suelta_la_cpu_y_el_wifi(servicio):
    servicio["adoptado"] = [True]

    service.run_service_logic()

    assert "soltar" in servicio["pasos"]
    assert servicio["pasos"].index("soltar") > servicio["pasos"].index("detener")


def test_el_arranque_del_sistema_usa_la_misma_palabra_que_el_servicio():
    """Arranque.java (lo usan el receptor de arranque y el vigía) y el servicio
    tienen que usar la misma palabra."""
    import os

    raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(raiz, "android_src", "com", "paxapos", "fiscalberry",
                           "Arranque.java"), encoding="utf-8") as fuente:
        java = fuente.read()

    assert '"%s"' % service.INICIADO_POR_EL_SISTEMA in java
