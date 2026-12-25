# coding=utf-8
"""
La conexión de Socket.IO del servicio de impresión.

Lo que se fija acá:

- Cada intento es una conexión nueva y única: cuando se cae, el hilo termina y
  el que reintenta es el ServiceController. Antes reintentaba la librería, con
  1 segundo de margen para el namespace, y en un local con internet lento el
  equipo no volvía a conectar nunca.
- `start_rabbit` configura MQTT fuera del hilo del evento, de a uno, y deja de
  atenderse en cuanto se pidió detener: si no, un evento que venía en camino
  levantaba un consumer MQTT después del stop.
- `estado()` dice la verdad sobre la conexión, para la pantalla y para soporte.

Sin red: socketio.Client y el manejador de MQTT son dobles.
"""

import threading
import time

import pytest

pytest.importorskip("socketio")

from fiscalberry.common import conexion_sio  # noqa: E402
from fiscalberry.common import fiscalberry_sio as sio_module  # noqa: E402
from fiscalberry.common.fiscalberry_sio import FiscalberrySio  # noqa: E402
from soporte_sio import ClienteFalso, esperar_hasta  # noqa: E402


class ManejadorMqttFalso:
    """El contrato de RabbitMQProcessHandler que usa FiscalberrySio."""

    def __init__(self):
        self.configuraciones = []
        self.hilos = []
        self.stops = 0
        self.a_la_vez = 0
        self.maximo_a_la_vez = 0
        self.demora = 0.0
        self.entro = threading.Event()
        self.seguir = None
        self.eventos = []

    def configurar(self, data):
        self.a_la_vez += 1
        self.maximo_a_la_vez = max(self.maximo_a_la_vez, self.a_la_vez)
        self.hilos.append(threading.current_thread())
        self.entro.set()
        if self.seguir is not None:
            self.seguir.wait(timeout=3)
        time.sleep(self.demora)
        self.configuraciones.append(data)
        self.eventos.append("configurar")
        self.a_la_vez -= 1

    def stop(self, timeout=5):
        self.stops += 1
        self.eventos.append("stop")

    @classmethod
    def reset_singleton(cls):
        pass


@pytest.fixture
def sio(monkeypatch):
    ClienteFalso.reiniciar()
    monkeypatch.setattr(conexion_sio.socketio, "Client", ClienteFalso)
    monkeypatch.setattr(sio_module, "RabbitMQProcessHandler", ManejadorMqttFalso)
    FiscalberrySio.reset_singleton()
    monkeypatch.setattr(FiscalberrySio, "_hilo", None)
    monkeypatch.setattr(FiscalberrySio, "_conexiones_logradas", 0)
    instancia = FiscalberrySio("http://servidor", "uuid-de-prueba")
    yield instancia
    colgada = ClienteFalso.desconexion_colgada
    if colgada is not None:
        colgada.set()
    seguir = instancia.rabbit_handler.seguir
    if seguir is not None:
        seguir.set()
    instancia.stop()
    FiscalberrySio.reset_singleton()


def _conectar(sio):
    antes = len(ClienteFalso.creados)
    hilo = sio.start()
    assert esperar_hasta(lambda: sio.estado()["conectado"])
    assert len(ClienteFalso.creados) == antes + 1
    return hilo, ClienteFalso.creados[-1]


# --- una conexión por intento -----------------------------------------------


def test_tras_una_caida_el_hilo_termina_y_no_reintenta_solo(sio):
    hilo, cliente = _conectar(sio)

    cliente.cortar()
    hilo.join(timeout=3)

    assert not hilo.is_alive()
    assert len(ClienteFalso.creados) == 1
    assert sio.estado()["conectado"] is False


def test_cada_intento_usa_un_cliente_nuevo(sio):
    hilo, primero = _conectar(sio)
    primero.cortar()
    hilo.join(timeout=3)

    hilo, segundo = _conectar(sio)

    assert segundo is not primero
    assert segundo.connected


def test_el_intento_que_sigue_a_una_caida_da_el_mismo_margen_al_namespace(sio):
    """La reconexión de la librería usaba 1 segundo; ahora todos los intentos
    son iguales al primero, y el margen lo pone ConexionSio."""
    ClienteFalso.confirma_el_namespace = False
    for _ in range(2):
        antes = len(ClienteFalso.creados)
        hilo = sio.start()
        assert esperar_hasta(lambda: len(ClienteFalso.creados) > antes
                             and ClienteFalso.creados[-1].connected)
        cliente = ClienteFalso.creados[-1]
        assert cliente.opciones["reconnection"] is False
        assert cliente.connect_kwargs["wait"] is False

        # Más que el segundo de la librería, y sigue esperando.
        assert not esperar_hasta(lambda: not hilo.is_alive(), segundos=1.2)
        cliente.confirmar_namespace()
        assert esperar_hasta(lambda: sio.estado()["conectado"])

        cliente.cortar()
        hilo.join(timeout=3)
        assert not hilo.is_alive()


def test_start_no_abre_dos_conexiones_a_la_vez(sio):
    hilo, cliente = _conectar(sio)

    assert sio.start() is hilo
    assert len(ClienteFalso.creados) == 1


def test_si_no_puede_conectar_el_hilo_termina_y_queda_el_error(sio):
    def sin_servidor(cliente):
        raise RuntimeError("Connection refused")

    ClienteFalso.al_conectar = sin_servidor

    hilo = sio.start()
    hilo.join(timeout=3)

    assert not hilo.is_alive()
    assert sio.estado()["conectado"] is False
    assert "Connection refused" in sio.estado()["ultimo_error"]


# --- estado -------------------------------------------------------------------


def test_estado_antes_de_conectar(sio):
    assert sio.estado() == {
        "conectado": False,
        "desde": None,
        "transporte": None,
        "reconexiones": 0,
        "ultimo_error": None,
    }


def test_estado_conectado_dice_desde_cuando_y_por_que_transporte(sio):
    antes = time.time()
    ClienteFalso.transporte = "polling"

    _conectar(sio)

    estado = sio.estado()
    assert estado["conectado"] is True
    assert estado["transporte"] == "polling"
    assert antes <= estado["desde"] <= time.time()
    assert estado["reconexiones"] == 0
    assert estado["ultimo_error"] is None


def test_estado_tras_la_caida_guarda_el_motivo_y_el_momento(sio):
    hilo, cliente = _conectar(sio)
    conectado_desde = sio.estado()["desde"]
    time.sleep(0.05)

    cliente.cortar("transport error")
    hilo.join(timeout=3)

    estado = sio.estado()
    assert estado["conectado"] is False
    assert estado["transporte"] is None
    assert "transport error" in estado["ultimo_error"]
    assert estado["desde"] > conectado_desde


def test_la_caida_se_ve_con_su_motivo_aunque_la_despedida_tarde(sio):
    """Con la red muerta, despedir al servidor tarda. Mientras tanto la pantalla
    ya muestra al equipo sin conexión, y tiene que poder decir por qué."""
    _, cliente = _conectar(sio)
    conectado_desde = sio.estado()["desde"]
    ClienteFalso.desconexion_colgada = threading.Event()

    cliente.cortar()
    assert esperar_hasta(lambda: not sio.estado()["conectado"])

    estado = sio.estado()
    assert "transport error" in (estado["ultimo_error"] or "")
    assert estado["desde"] > conectado_desde


def test_estado_cuenta_las_reconexiones_y_limpia_el_error_al_volver(sio):
    hilo, cliente = _conectar(sio)
    cliente.cortar()
    hilo.join(timeout=3)

    _conectar(sio)

    estado = sio.estado()
    assert estado["reconexiones"] == 1
    assert estado["ultimo_error"] is None


def test_las_reconexiones_son_del_proceso_y_sobreviven_al_reinicio_del_servicio(sio):
    hilo, cliente = _conectar(sio)
    sio.stop()
    FiscalberrySio.reset_singleton()

    otra = FiscalberrySio("http://servidor", "uuid-de-prueba")
    assert otra is not sio
    _conectar(otra)

    assert otra.estado()["reconexiones"] == 1
    otra.stop()


def test_duracion_de_la_ultima_conexion(sio):
    assert sio.duracion_de_la_ultima_conexion() == 0

    hilo, cliente = _conectar(sio)
    time.sleep(0.1)
    cliente.cortar()
    hilo.join(timeout=3)

    assert sio.duracion_de_la_ultima_conexion() >= 0.1


# --- reconectar ---------------------------------------------------------------


def test_reconectar_cierra_la_conexion_para_que_se_arme_otra(sio):
    hilo, cliente = _conectar(sio)

    sio.reconectar("cambió la red")
    hilo.join(timeout=3)

    assert not hilo.is_alive()
    assert cliente.connected is False
    assert sio.estado()["conectado"] is False


def test_reconectar_no_espera_a_una_red_muerta(sio, monkeypatch):
    monkeypatch.setattr(conexion_sio, "ESPERA_DE_CIERRE", 0.2)
    ClienteFalso.desconexion_colgada = threading.Event()
    hilo, cliente = _conectar(sio)

    inicio = time.monotonic()
    sio.reconectar("cambió la red")
    assert time.monotonic() - inicio < 0.1
    hilo.join(timeout=2)

    assert not hilo.is_alive()


def test_reconectar_sin_conexion_no_hace_nada(sio):
    sio.reconectar("cambió la red")

    assert ClienteFalso.creados == []


# --- start_rabbit ---------------------------------------------------------------


def test_start_rabbit_configura_mqtt_fuera_del_hilo_del_evento(sio):
    hilo, cliente = _conectar(sio)
    mqtt = sio.rabbit_handler
    mqtt.seguir = threading.Event()

    inicio = time.monotonic()
    cliente.recibir("start_rabbit", {"RabbitMq": {"host": "broker"}})
    assert time.monotonic() - inicio < 0.5, "el evento no espera a MQTT"

    mqtt.seguir.set()
    assert esperar_hasta(lambda: mqtt.configuraciones)
    assert mqtt.configuraciones == [{"RabbitMq": {"host": "broker"}}]
    assert mqtt.hilos[0] is not threading.current_thread()


def test_start_rabbit_seguidos_se_aplican_de_a_uno_y_gana_el_ultimo(sio):
    hilo, cliente = _conectar(sio)
    mqtt = sio.rabbit_handler
    mqtt.seguir = threading.Event()
    cliente.recibir("start_rabbit", {"n": 0})
    assert mqtt.entro.wait(timeout=3)

    # Llegan cuatro más mientras la primera todavía se está aplicando.
    for n in range(1, 5):
        cliente.recibir("start_rabbit", {"n": n})
    mqtt.seguir.set()

    assert esperar_hasta(lambda: len(mqtt.configuraciones) == 2)
    time.sleep(0.1)
    assert mqtt.configuraciones == [{"n": 0}, {"n": 4}]
    assert mqtt.maximo_a_la_vez == 1


def test_start_rabbit_despues_de_stop_se_ignora(sio):
    hilo, cliente = _conectar(sio)
    mqtt = sio.rabbit_handler

    sio.stop()
    cliente.recibir("start_rabbit", {"RabbitMq": {}})
    time.sleep(0.2)

    assert mqtt.configuraciones == []


def test_start_rabbit_de_una_conexion_vieja_se_ignora(sio):
    """Un evento que venía en camino por la conexión que se recicló no
    reconfigura nada: lo que vale es lo que mande la conexión nueva."""
    hilo, viejo = _conectar(sio)
    sio.reconectar("cambió la red")
    hilo.join(timeout=3)
    _conectar(sio)

    viejo.recibir("start_rabbit", {"de": "la vieja"})
    time.sleep(0.2)

    assert sio.rabbit_handler.configuraciones == []


def test_segundos_esperando_start_rabbit(sio):
    assert sio.segundos_esperando_start_rabbit() is None, "sin conexión no se espera nada"

    hilo, cliente = _conectar(sio)
    time.sleep(0.1)
    assert sio.segundos_esperando_start_rabbit() >= 0.1

    cliente.recibir("start_rabbit", {"RabbitMq": {}})
    assert sio.segundos_esperando_start_rabbit() is None


def test_start_rabbit_que_llega_antes_de_terminar_de_conectar_cuenta(sio):
    """El servidor lo manda antes de confirmar el namespace."""
    ClienteFalso.al_conectar = lambda cliente: cliente.recibir("start_rabbit", {"RabbitMq": {}})

    _conectar(sio)

    assert sio.segundos_esperando_start_rabbit() is None
    assert esperar_hasta(lambda: sio.rabbit_handler.configuraciones)


# --- stop -----------------------------------------------------------------------


def test_stop_cierra_la_conexion_y_detiene_mqtt(sio):
    hilo, cliente = _conectar(sio)

    sio.stop()

    assert not hilo.is_alive()
    assert cliente.connected is False
    assert sio.rabbit_handler.stops == 1


def test_stop_no_se_cuelga_con_la_red_muerta(sio, monkeypatch):
    monkeypatch.setattr(conexion_sio, "ESPERA_DE_CIERRE", 0.2)
    ClienteFalso.desconexion_colgada = threading.Event()
    hilo, cliente = _conectar(sio)

    inicio = time.monotonic()
    sio.stop()

    assert time.monotonic() - inicio < 2
    assert sio.rabbit_handler.stops == 1


def test_stop_detiene_mqtt_despues_de_la_configuracion_que_estaba_en_curso(sio):
    """Si no, la configuración en vuelo dejaba un consumer MQTT levantado con
    el servicio ya detenido."""
    hilo, cliente = _conectar(sio)
    mqtt = sio.rabbit_handler
    mqtt.seguir = threading.Event()
    cliente.recibir("start_rabbit", {"RabbitMq": {}})
    assert mqtt.entro.wait(timeout=3)

    threading.Timer(0.2, mqtt.seguir.set).start()
    sio.stop()

    assert mqtt.eventos == ["configurar", "stop"]


def test_despues_de_stop_se_puede_volver_a_arrancar(sio):
    hilo, cliente = _conectar(sio)
    sio.stop()

    hilo, nuevo = _conectar(sio)
    nuevo.recibir("start_rabbit", {"RabbitMq": {}})

    assert esperar_hasta(lambda: sio.rabbit_handler.configuraciones)


# --- otros eventos ----------------------------------------------------------------


class ConfigAnotador:
    def __init__(self, eventos):
        self._eventos = eventos

    def delete_section(self, seccion):
        self._eventos.append(f"borra [{seccion}]")


def test_adopt_detiene_mqtt_y_borra_la_vinculacion(sio):
    mqtt = sio.rabbit_handler
    sio.config = ConfigAnotador(mqtt.eventos)
    hilo, cliente = _conectar(sio)

    inicio = time.monotonic()
    cliente.recibir("adopt", {})
    assert time.monotonic() - inicio < 0.5, "el evento no espera a MQTT"

    assert esperar_hasta(lambda: len(mqtt.eventos) == 2)
    assert mqtt.eventos == ["stop", "borra [Paxaprinter]"]


def test_adopt_espera_a_la_configuracion_en_curso_y_descarta_la_que_estaba_pendiente(sio):
    """Si no, la configuración que venía en camino dejaba MQTT conectado al
    tenant del que acaban de desvincular el equipo."""
    mqtt = sio.rabbit_handler
    sio.config = ConfigAnotador(mqtt.eventos)
    hilo, cliente = _conectar(sio)
    mqtt.seguir = threading.Event()
    cliente.recibir("start_rabbit", {"n": 0})
    assert mqtt.entro.wait(timeout=3)
    cliente.recibir("start_rabbit", {"n": 1})

    cliente.recibir("adopt", {})
    assert mqtt.eventos == [], "no detiene MQTT por debajo de una configuración en curso"
    mqtt.seguir.set()

    assert esperar_hasta(lambda: len(mqtt.eventos) == 3)
    time.sleep(0.1)
    assert mqtt.eventos == ["configurar", "stop", "borra [Paxaprinter]"]
    assert mqtt.configuraciones == [{"n": 0}]


def test_un_start_rabbit_posterior_al_adopt_se_aplica_despues_de_desvincular(sio):
    mqtt = sio.rabbit_handler
    sio.config = ConfigAnotador(mqtt.eventos)
    hilo, cliente = _conectar(sio)
    mqtt.seguir = threading.Event()
    cliente.recibir("start_rabbit", {"n": 0})
    assert mqtt.entro.wait(timeout=3)

    cliente.recibir("adopt", {})
    cliente.recibir("start_rabbit", {"n": 1})
    mqtt.seguir.set()

    assert esperar_hasta(lambda: len(mqtt.eventos) == 4)
    assert mqtt.eventos == ["configurar", "stop", "borra [Paxaprinter]", "configurar"]
    assert mqtt.configuraciones == [{"n": 0}, {"n": 1}]


def test_adopt_de_una_conexion_vieja_se_ignora(sio):
    mqtt = sio.rabbit_handler
    sio.config = ConfigAnotador(mqtt.eventos)
    hilo, viejo = _conectar(sio)
    sio.reconectar("cambió la red")
    hilo.join(timeout=3)
    _conectar(sio)

    viejo.recibir("adopt", {})
    time.sleep(0.2)

    assert mqtt.eventos == []


# --- singleton ----------------------------------------------------------------------


def test_reset_singleton_da_una_instancia_nueva(sio):
    assert FiscalberrySio("http://servidor", "uuid-de-prueba") is sio

    FiscalberrySio.reset_singleton()

    assert FiscalberrySio("http://servidor", "uuid-de-prueba") is not sio


def test_service_controller_reset_singleton_permite_reinit(monkeypatch, tmp_path):
    """
    Regresión: __init__ chequeaba hasattr(self, 'initialized') pero
    reset_singleton() seteaba initialized=False (el atributo seguía
    existiendo), así que el re-init jamás corría.
    """
    from fiscalberry.common.service_controller import ServiceController

    ServiceController._instance = None
    controller = ServiceController.__new__(ServiceController)
    controller.initialized = True

    ServiceController._instance = controller
    ServiceController.reset_singleton()

    assert controller.initialized is False
    # Con el guard viejo (hasattr) esto retornaba temprano sin inicializar nada.
    # Con getattr, __init__ debe intentar el init completo de nuevo: lo
    # verificamos observando que ya no corta en el guard (configberry se setea
    # o lanza RuntimeError por config incompleta, ambas prueban que avanzó).
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    try:
        controller.__init__()
        avanzo = hasattr(controller, "configberry")
    except RuntimeError:
        avanzo = True
    assert avanzo, "tras reset_singleton, __init__ debe reintentar el init completo"
    ServiceController._instance = None
    FiscalberrySio.reset_singleton()
