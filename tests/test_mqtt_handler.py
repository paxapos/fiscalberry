# coding=utf-8
"""
El dueño de la conexión MQTT (`RabbitMQProcessHandler`): estados y reintentos.

El consumer es falso (sin red ni paho): acá se prueba quién decide cuándo
conectar, cuándo esperar y qué se le informa al resto del servicio.

Lo que se fija:
  - `configurar` con la misma config no reinicia un MQTT que anda; solo adelanta
    el reintento si estaba esperando;
  - "conectado" es solo con la suscripción confirmada: un broker inalcanzable
    nunca se informa como conectado;
  - cada corrida tiene su propia señal de stop: un hilo viejo y lento no revive
    ni pelea con el que lo reemplazó, y `stop()` y `configurar()` no se cuelgan;
  - los reintentos se pueden adelantar (volvió la red) y saltear (cambió la red);
  - credenciales rechazadas: se avisa y no se martilla al broker con las mismas.
"""

import logging
import threading
import time

import pytest

pytest.importorskip("paho")

from fiscalberry.common.rabbitmq import process_handler as ph
from fiscalberry.common.rabbitmq.process_handler import RabbitMQProcessHandler


class ConfigFalso:
    def __init__(self, datos):
        self.datos = {s: dict(v) for s, v in datos.items()}

    def get(self, seccion, clave, fallback=None):
        return self.datos.get(seccion, {}).get(clave, fallback)

    def set(self, seccion, valores):
        self.datos.setdefault(seccion, {}).update(valores)


class ConsumerFalso:
    """Una conexión que el test maneja a mano: suscribir, tirar, colgar."""

    creados = []
    # Qué hace atender() apenas arranca: None = queda conectando hasta que el
    # test diga; un callable(consumer) -> motivo simula un intento que falla.
    al_atender = None

    def __init__(self, host, port, user, password, queue_name, tls=None, parar=None,
                 al_suscribirse=None, al_recibir=None):
        self.host, self.port, self.user, self.password = host, port, user, password
        self.topic = queue_name
        self.tls = tls
        self.parar = parar
        self.al_suscribirse = al_suscribirse
        self.al_recibir = al_recibir
        self.credenciales_rechazadas = False
        self.motivo = None
        self.le_falta = None
        self.atendiendo = threading.Event()
        self.termino = threading.Event()
        self._fin = threading.Event()
        ConsumerFalso.creados.append(self)

    def atender(self):
        try:
            if self.parar.is_set():
                return None
            self.atendiendo.set()
            if ConsumerFalso.al_atender is not None:
                return ConsumerFalso.al_atender(self)
            self._fin.wait(10)
            return None if self.parar.is_set() else self.motivo
        finally:
            self.termino.set()

    def cortar(self, motivo=None):
        self.motivo = self.motivo or motivo or "corte pedido"
        self._fin.set()

    def falta_para_recibir(self):
        return self.le_falta

    # -- lo que haría el broker ----------------------------------------------
    def caer(self, motivo="se cortó la conexión con el broker (código 7)", rechazo=False):
        self.credenciales_rechazadas = rechazo
        self.motivo = motivo
        self._fin.set()


def _del_servidor(**rabbit):
    cfg = {"host": "broker.ejemplo.com", "mqtt_port": "1883",
           "user": "fiscalberry", "password": "secreto", "queue": "cola"}
    cfg.update(rabbit)
    return {"RabbitMq": cfg}


def _esperar(condicion, plazo=3.0):
    vence = time.monotonic() + plazo
    while time.monotonic() < vence:
        if condicion():
            return True
        time.sleep(0.01)
    return False


def _hilos_del_consumer():
    return [t for t in threading.enumerate() if t.name == "mqtt-consumer" and t.is_alive()]


@pytest.fixture
def handler(monkeypatch):
    ConsumerFalso.creados = []
    ConsumerFalso.al_atender = None
    monkeypatch.setattr(ph, "RabbitMQConsumer", ConsumerFalso)
    monkeypatch.setattr(ph, "MINIMO_ENTRE_INTENTOS", 0.05)
    monkeypatch.setattr(ph, "MAXIMO_ENTRE_INTENTOS", 0.2)
    for var in ("FISCALBERRY_MQTT_HOST", "FISCALBERRY_MQTT_PORT"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(RabbitMQProcessHandler, "_instance", None)
    h = RabbitMQProcessHandler()
    h.config = ConfigFalso({
        "RabbitMq": {"queue": "cola"},
        "SERVIDOR": {"uuid": "uuid-del-equipo"},
    })
    yield h
    h.stop(timeout=2)
    for c in ConsumerFalso.creados:
        c._fin.set()


def _conectado(handler, datos=None):
    """Deja el handler conectado y devuelve la conexión en uso."""
    antes = len(ConsumerFalso.creados)
    handler.configurar(datos or _del_servidor())
    assert _esperar(lambda: len(ConsumerFalso.creados) > antes
                    and ConsumerFalso.creados[-1].atendiendo.is_set())
    consumer = ConsumerFalso.creados[-1]
    consumer.al_suscribirse()
    assert handler.esta_conectado()
    return consumer


# ---------------------------------------------------------------------------
# El hilo de conexión que muere
# ---------------------------------------------------------------------------

def test_si_el_hilo_de_conexion_muere_se_lo_vuelve_a_levantar(handler, monkeypatch, caplog):
    """No conectaba más hasta que el servidor repitiera la configuración."""
    class Muerte(BaseException):
        pass

    def morir(consumer):
        raise Muerte()

    monkeypatch.setattr(threading, "excepthook", lambda args: None)
    ConsumerFalso.al_atender = morir
    handler.configurar(_del_servidor(host="otro.ejemplo.com"))
    assert _esperar(lambda: ConsumerFalso.creados and not _hilos_del_consumer())
    ConsumerFalso.al_atender = None

    handler.revivir()

    assert _esperar(lambda: len(ConsumerFalso.creados) == 2)
    assert ConsumerFalso.creados[1].host == "otro.ejemplo.com"
    assert "no estaba corriendo" in caplog.text


def test_revivir_no_toca_una_conexion_que_anda_ni_una_detenida(handler):
    handler.revivir()
    consumer = _conectado(handler)
    handler.revivir()
    assert handler.esta_conectado() and ConsumerFalso.creados == [consumer]

    handler.stop(timeout=2)
    handler.revivir()

    assert _hilos_del_consumer() == [] and ConsumerFalso.creados == [consumer]


# ---------------------------------------------------------------------------
# Estado
# ---------------------------------------------------------------------------

def test_sin_configurar_esta_detenido(handler):
    estado = handler.estado()

    assert set(estado) == {"estado", "desde", "ultimo_error", "proximo_intento_en",
                           "reconexiones", "ultimo_mensaje"}
    assert estado["estado"] == "detenido"
    assert estado["proximo_intento_en"] is None
    assert estado["reconexiones"] == 0
    assert estado["ultimo_mensaje"] is None
    assert handler.esta_conectado() is False
    assert handler.necesita_credenciales() is False


def test_conectado_es_solo_con_la_suscripcion_confirmada(handler):
    handler.configurar(_del_servidor())
    assert _esperar(lambda: ConsumerFalso.creados and ConsumerFalso.creados[0].atendiendo.is_set())

    assert handler.estado()["estado"] == "conectando"
    assert handler.esta_conectado() is False

    antes = time.time()
    ConsumerFalso.creados[0].al_suscribirse()

    estado = handler.estado()
    assert estado["estado"] == "conectado"
    assert estado["desde"] >= antes - 1
    assert estado["ultimo_error"] is None
    assert handler.esta_conectado() is True


def test_un_broker_inalcanzable_nunca_se_informa_como_conectado(handler, monkeypatch):
    """Antes: hilo vivo sin consumer todavía = "conectado", y la pantalla en verde."""
    monkeypatch.setattr(ph, "MINIMO_ENTRE_INTENTOS", 5)
    monkeypatch.setattr(ph, "MAXIMO_ENTRE_INTENTOS", 5)
    ConsumerFalso.al_atender = lambda c: "ConnectionRefusedError: [Errno 111] Connection refused"

    handler.configurar(_del_servidor())

    assert _esperar(lambda: handler.estado()["estado"] == "esperando")
    estado = handler.estado()
    assert handler.esta_conectado() is False
    assert "Connection refused" in estado["ultimo_error"]
    assert 0 < estado["proximo_intento_en"] <= 5


def test_conectado_pero_sin_binding_lo_dice_en_el_ultimo_error(handler):
    """
    Suscripto pero sin el binding AMQP, a una cola nueva no le llega nada. El
    estado sigue siendo 'conectado' (MQTT lo está), pero no se informa sin error.
    """
    consumer = _conectado(handler)
    assert handler.estado()["ultimo_error"] is None

    consumer.le_falta = "falta el binding AMQP: TimeoutError: timed out"

    estado = handler.estado()
    assert estado["estado"] == "conectado"
    assert estado["ultimo_error"] == "falta el binding AMQP: TimeoutError: timed out"

    consumer.le_falta = None
    assert handler.estado()["ultimo_error"] is None


def test_el_estado_es_serializable_a_json(handler):
    import json

    _conectado(handler)

    json.dumps(handler.estado())


def test_cuenta_reconexiones_y_el_ultimo_mensaje(handler):
    primero = _conectado(handler)
    assert handler.estado()["reconexiones"] == 0

    primero.al_recibir()
    assert handler.estado()["ultimo_mensaje"] == pytest.approx(time.time(), abs=2)

    primero.caer()
    assert _esperar(lambda: len(ConsumerFalso.creados) == 2
                    and ConsumerFalso.creados[1].atendiendo.is_set())
    assert handler.esta_conectado() is False
    ConsumerFalso.creados[1].al_suscribirse()

    assert handler.estado()["reconexiones"] == 1


def test_stop_deja_el_estado_en_detenido(handler):
    consumer = _conectado(handler)

    handler.stop(timeout=2)

    assert handler.estado()["estado"] == "detenido"
    assert handler.esta_conectado() is False
    assert consumer.termino.is_set()
    assert _hilos_del_consumer() == []


# ---------------------------------------------------------------------------
# configurar: idempotente
# ---------------------------------------------------------------------------

def test_configurar_con_la_misma_config_no_reinicia_una_conexion_sana(handler):
    """El servidor repite start_rabbit en cada reconexión de Socket.IO."""
    consumer = _conectado(handler)

    for _ in range(3):
        handler.configurar(_del_servidor())
    time.sleep(0.2)

    assert ConsumerFalso.creados == [consumer]
    assert not consumer.termino.is_set()
    assert handler.esta_conectado()


def test_configurar_con_la_misma_config_adelanta_el_reintento(handler, monkeypatch):
    """Si estaba esperando para reintentar, el start_rabbit corta la espera."""
    monkeypatch.setattr(ph, "MINIMO_ENTRE_INTENTOS", 30)
    monkeypatch.setattr(ph, "MAXIMO_ENTRE_INTENTOS", 30)
    ConsumerFalso.al_atender = lambda c: "TimeoutError: timed out"
    handler.configurar(_del_servidor())
    assert _esperar(lambda: handler.estado()["estado"] == "esperando")
    assert len(ConsumerFalso.creados) == 1

    handler.configurar(_del_servidor())

    assert _esperar(lambda: len(ConsumerFalso.creados) == 2, plazo=2)


def test_configurar_con_otra_config_reemplaza_la_conexion(handler):
    viejo = _conectado(handler)

    handler.configurar(_del_servidor(password="otra"))

    assert _esperar(lambda: len(ConsumerFalso.creados) == 2
                    and ConsumerFalso.creados[1].atendiendo.is_set())
    nuevo = ConsumerFalso.creados[1]
    assert viejo.termino.is_set(), "la conexión vieja se cierra antes de abrir la nueva"
    assert nuevo.password == "otra"
    assert handler.esta_conectado() is False
    assert len(_hilos_del_consumer()) == 1


@pytest.mark.parametrize("cambio", [
    {"host": "otro.broker"}, {"mqtt_port": "8883"}, {"user": "otro"},
    {"use_tls": True}, {"ca_cert": "-----BEGIN CERTIFICATE-----"},
    {"vhost": "/otro"}, {"queue": "otra-cola"},
])
def test_cualquier_cambio_de_la_config_del_broker_reemplaza_la_conexion(handler, cambio):
    _conectado(handler)

    handler.configurar(_del_servidor(**cambio))

    assert _esperar(lambda: len(ConsumerFalso.creados) == 2)


def test_configurar_despues_de_stop_vuelve_a_conectar(handler):
    _conectado(handler)
    handler.stop(timeout=2)

    handler.configurar(_del_servidor())

    assert _esperar(lambda: len(ConsumerFalso.creados) == 2
                    and ConsumerFalso.creados[1].atendiendo.is_set())


def test_el_consumer_recibe_host_puerto_y_topic_de_memoria(handler):
    consumer = _conectado(handler, _del_servidor(use_tls=True, mqtt_port="8883"))

    assert (consumer.host, consumer.port) == ("broker.ejemplo.com", "8883")
    assert (consumer.user, consumer.password) == ("fiscalberry", "secreto")
    assert consumer.topic == "uuid-del-equipo"
    assert consumer.tls["use_tls"] is True


def test_las_credenciales_activas_son_las_del_ultimo_configurar(handler):
    assert handler.get_active_rabbitmq_credentials() is None

    _conectado(handler)

    activas = handler.get_active_rabbitmq_credentials()
    assert activas["host"] == "broker.ejemplo.com"
    assert activas["password"] == "secreto"


def test_reset_singleton_frena_y_olvida_las_credenciales(handler, monkeypatch):
    consumer = _conectado(handler)
    monkeypatch.setattr(RabbitMQProcessHandler, "_instance", handler)

    RabbitMQProcessHandler.reset_singleton()

    assert consumer.termino.is_set()
    assert handler.estado()["estado"] == "detenido"
    assert handler.get_active_rabbitmq_credentials() is None


# ---------------------------------------------------------------------------
# Un hilo viejo y lento no revive ni pelea
# ---------------------------------------------------------------------------

def _colgar_atender(monkeypatch):
    """atender() que ignora cortar(): como un getaddrinfo o un connect trabado."""
    soltar = threading.Event()

    def colgado(consumer):
        soltar.wait(10)
        return None if consumer.parar.is_set() else "TimeoutError: timed out"

    ConsumerFalso.al_atender = colgado
    return soltar


def test_stop_vuelve_a_tiempo_aunque_el_hilo_este_trabado(handler, monkeypatch):
    soltar = _colgar_atender(monkeypatch)
    try:
        handler.configurar(_del_servidor())
        assert _esperar(lambda: ConsumerFalso.creados and ConsumerFalso.creados[0].atendiendo.is_set())

        t0 = time.monotonic()
        handler.stop(timeout=0.3)

        assert time.monotonic() - t0 < 1.5
        assert handler.estado()["estado"] == "detenido"
    finally:
        soltar.set()

    # Cuando se destraba, el hilo viejo se va: su stop sigue pedido.
    assert _esperar(lambda: _hilos_del_consumer() == [])
    assert len(ConsumerFalso.creados) == 1
    assert handler.estado()["estado"] == "detenido"


def test_un_hilo_viejo_trabado_no_pelea_con_el_que_lo_reemplaza(handler, monkeypatch):
    """
    La carrera de campo: llega otro start_rabbit con el hilo trabado conectando.
    Antes quedaban dos loops vivos matándose el cliente (cientos de conexiones
    por segundo contra el broker con el mismo client id).
    """
    monkeypatch.setattr(ph, "ESPERA_DEL_HILO_ANTERIOR", 0.2)
    soltar = _colgar_atender(monkeypatch)
    try:
        handler.configurar(_del_servidor())
        assert _esperar(lambda: ConsumerFalso.creados and ConsumerFalso.creados[0].atendiendo.is_set())

        ConsumerFalso.al_atender = None
        t0 = time.monotonic()
        handler.configurar(_del_servidor(password="otra"))
        assert time.monotonic() - t0 < 1.0, "configurar no espera al hilo trabado"

        assert _esperar(lambda: len(ConsumerFalso.creados) == 2
                        and ConsumerFalso.creados[1].atendiendo.is_set())
        nuevo = ConsumerFalso.creados[1]
        nuevo.al_suscribirse()
    finally:
        soltar.set()

    assert _esperar(lambda: len(_hilos_del_consumer()) == 1)
    time.sleep(0.3)
    assert len(ConsumerFalso.creados) == 2, "el hilo viejo no puede crear más conexiones"
    assert not nuevo.termino.is_set(), "ni cerrar la del que lo reemplazó"
    assert handler.esta_conectado()


def test_un_stop_inmediato_no_deja_ninguna_conexion_atendiendo(handler):
    for _ in range(20):
        handler.configurar(_del_servidor())
        handler.stop(timeout=2)

    assert _hilos_del_consumer() == []
    assert handler.estado()["estado"] == "detenido"
    assert all(c.termino.is_set() for c in ConsumerFalso.creados if c.atendiendo.is_set())


def test_avisos_de_una_conexion_vieja_no_pisan_el_estado(handler):
    viejo = _conectado(handler)
    handler.configurar(_del_servidor(password="otra"))
    assert _esperar(lambda: len(ConsumerFalso.creados) == 2)

    viejo.al_suscribirse()

    assert handler.esta_conectado() is False


def test_muchos_configurar_seguidos_dejan_un_solo_hilo(handler):
    for n in range(15):
        handler.configurar(_del_servidor(password=f"clave-{n}"))

    # Un solo hilo vivo no alcanza para dejar de esperar: es el de la última
    # corrida desde antes de que arme su conexión, y hasta ahí la última
    # conexión creada es una de las que reemplazó.
    def quedo_la_ultima():
        ultima = ConsumerFalso.creados[-1] if ConsumerFalso.creados else None
        return (len(_hilos_del_consumer()) == 1 and ultima is not None
                and ultima.password == "clave-14" and ultima.atendiendo.is_set())

    assert _esperar(quedo_la_ultima, plazo=5)
    assert [c for c in ConsumerFalso.creados
            if c.atendiendo.is_set() and not c.termino.is_set()] == [ConsumerFalso.creados[-1]]


# ---------------------------------------------------------------------------
# Reintentos
# ---------------------------------------------------------------------------

def test_tras_un_corte_reconecta_solo(handler):
    primero = _conectado(handler)

    primero.caer()

    assert _esperar(lambda: len(ConsumerFalso.creados) == 2
                    and ConsumerFalso.creados[1].atendiendo.is_set())
    assert handler.estado()["ultimo_error"].startswith("se cortó la conexión")


def test_adelantar_reintento_corta_la_espera(handler, monkeypatch):
    monkeypatch.setattr(ph, "MINIMO_ENTRE_INTENTOS", 30)
    monkeypatch.setattr(ph, "MAXIMO_ENTRE_INTENTOS", 30)
    primero = _conectado(handler)
    primero.caer()
    assert _esperar(lambda: handler.estado()["estado"] == "esperando")
    assert handler.estado()["proximo_intento_en"] > 10

    handler.adelantar_reintento("volvió la red")

    assert _esperar(lambda: len(ConsumerFalso.creados) == 2, plazo=2)


def test_reconectar_tira_el_socket_y_conecta_ya_sin_esperar(handler, monkeypatch):
    monkeypatch.setattr(ph, "MINIMO_ENTRE_INTENTOS", 30)
    monkeypatch.setattr(ph, "MAXIMO_ENTRE_INTENTOS", 30)
    primero = _conectado(handler)

    handler.reconectar("cambió la red")

    assert _esperar(lambda: len(ConsumerFalso.creados) == 2, plazo=2)
    assert primero.termino.is_set()
    assert primero.motivo == "cambió la red"


def test_reconectar_estando_detenido_no_hace_nada(handler):
    handler.reconectar("cambió la red")
    handler.adelantar_reintento("volvió la red")
    time.sleep(0.1)

    assert ConsumerFalso.creados == []
    assert handler.estado()["estado"] == "detenido"


def test_la_escala_de_espera_no_se_reinicia_con_una_conexion_que_duro_poco(handler, monkeypatch):
    """Un broker que acepta y corta enseguida no puede recibir un intento por segundo."""
    reinicios = []
    monkeypatch.setattr(ph._Espera, "reiniciar", lambda self: reinicios.append(1))

    _conectado(handler).caer()
    assert _esperar(lambda: len(ConsumerFalso.creados) == 2)
    assert reinicios == []

    monkeypatch.setattr(ph, "CONEXION_ESTABLE", 0)
    ConsumerFalso.creados[1].atendiendo.wait(2)
    ConsumerFalso.creados[1].al_suscribirse()
    ConsumerFalso.creados[1].caer()
    assert _esperar(lambda: len(ConsumerFalso.creados) == 3)
    assert reinicios == [1]


# ---------------------------------------------------------------------------
# Credenciales rechazadas
# ---------------------------------------------------------------------------

def _rechazar(handler, monkeypatch, maximo=30):
    monkeypatch.setattr(ph, "MAXIMO_ENTRE_INTENTOS", maximo)
    handler.configurar(_del_servidor())
    assert _esperar(lambda: ConsumerFalso.creados and ConsumerFalso.creados[0].atendiendo.is_set())
    ConsumerFalso.creados[0].caer(
        "el broker rechazó la conexión: usuario o contraseña incorrectos", rechazo=True)
    assert _esperar(lambda: handler.necesita_credenciales())


def test_credenciales_rechazadas_se_avisan_y_el_reintento_es_lento(handler, monkeypatch):
    _rechazar(handler, monkeypatch)

    estado = handler.estado()
    assert estado["estado"] == "esperando"
    assert "contraseña" in estado["ultimo_error"]
    assert estado["proximo_intento_en"] > 20, "con las mismas credenciales no se martilla"


def test_el_mismo_start_rabbit_no_adelanta_un_reintento_con_credenciales_rechazadas(handler, monkeypatch):
    _rechazar(handler, monkeypatch)

    handler.configurar(_del_servidor())
    handler.adelantar_reintento("volvió la red")
    time.sleep(0.3)

    assert len(ConsumerFalso.creados) == 1
    assert handler.necesita_credenciales() is True


def test_credenciales_nuevas_reconectan_enseguida(handler, monkeypatch):
    _rechazar(handler, monkeypatch)

    handler.configurar(_del_servidor(password="nueva"))

    assert _esperar(lambda: len(ConsumerFalso.creados) == 2, plazo=2)
    assert ConsumerFalso.creados[1].password == "nueva"
    assert handler.necesita_credenciales() is False


def test_con_credenciales_rechazadas_sigue_probando_despacio(handler, monkeypatch):
    """Por si el rechazo fue del broker y no de las credenciales."""
    _rechazar(handler, monkeypatch, maximo=0.2)

    assert _esperar(lambda: len(ConsumerFalso.creados) >= 2, plazo=2)
    ConsumerFalso.creados[-1].atendiendo.wait(2)
    ConsumerFalso.creados[-1].al_suscribirse()

    assert handler.necesita_credenciales() is False
    assert handler.esta_conectado()


def test_stop_limpia_el_pedido_de_credenciales(handler, monkeypatch):
    _rechazar(handler, monkeypatch)

    handler.stop(timeout=2)

    assert handler.necesita_credenciales() is False


# ---------------------------------------------------------------------------
# Log
# ---------------------------------------------------------------------------

def test_el_log_cuenta_conexion_corte_y_proximo_intento_sin_credenciales(handler, caplog):
    with caplog.at_level(logging.INFO):
        primero = _conectado(handler, _del_servidor(password="CLAVE-DEL-BROKER"))
        primero.caer()
        assert _esperar(lambda: len(ConsumerFalso.creados) == 2
                        and ConsumerFalso.creados[1].atendiendo.is_set())
        ConsumerFalso.creados[1].al_suscribirse()

    lineas = [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO]
    texto = "\n".join(lineas)
    assert any("suscripto" in l and "uuid-del-equipo" in l for l in lineas), texto
    assert any("desconectado" in l and "reintenta en" in l for l in lineas), texto
    assert any("sin conexión" in l for l in lineas), texto
    assert "CLAVE-DEL-BROKER" not in texto


def test_un_broker_caido_por_horas_no_llena_el_log(handler, caplog):
    ConsumerFalso.al_atender = lambda c: "ConnectionRefusedError: [Errno 111] Connection refused"

    with caplog.at_level(logging.INFO):
        handler.configurar(_del_servidor())
        assert _esperar(lambda: len(ConsumerFalso.creados) >= 12, plazo=8)

    avisos = [r for r in caplog.records
              if r.levelno >= logging.WARNING and "no conecta" in r.getMessage()]
    assert 1 <= len(avisos) <= 5


def test_configurar_recibe_solo_lo_que_mando_el_servidor():
    # Lo único que decide la conexión es el mensaje `start_rabbit`: un segundo
    # argumento que nadie lee invita a pensar que hay una cola en el medio.
    import inspect
    parametros = list(inspect.signature(RabbitMQProcessHandler.configurar).parameters)
    assert parametros == ["self", "data"]


# ---------------------------------------------------------------------------
# La espera se cuenta desde que empezó el intento
# ---------------------------------------------------------------------------

def test_un_intento_que_tarda_en_fallar_no_suma_su_demora_a_la_espera(
        handler, monkeypatch, caplog):
    """Contra una red muda cada intento tarda en darse por vencido. Si además
    se esperaba la pausa entera, el equipo pasaba casi un minuto sin probar."""
    monkeypatch.setattr(ph, "MINIMO_ENTRE_INTENTOS", 1.0)
    monkeypatch.setattr(ph, "MAXIMO_ENTRE_INTENTOS", 1.0)
    empezaron = []

    def colgado(consumer):
        empezaron.append(time.monotonic())
        time.sleep(0.8)
        return "el broker no confirmó la suscripción a tiempo"

    ConsumerFalso.al_atender = colgado

    with caplog.at_level(logging.WARNING, logger=ph.logger.name):
        handler.configurar(_del_servidor())
        assert _esperar(lambda: len(empezaron) >= 2)

    # Un segundo (más o menos el jitter) entre un intento y el otro, no 1,8.
    assert empezaron[1] - empezaron[0] < 1.4
    # Y el log dice lo que falta de verdad, no la pausa entera.
    aviso = next(r.getMessage() for r in caplog.records if "reintenta en" in r.getMessage())
    segundos = float(aviso.split("reintenta en ")[1].split(" s")[0])
    assert segundos <= 0.5, aviso


def test_tras_el_corte_de_una_conexion_que_andaba_espera_la_pausa_entera(handler, monkeypatch):
    monkeypatch.setattr(ph, "MINIMO_ENTRE_INTENTOS", 0.5)
    monkeypatch.setattr(ph, "MAXIMO_ENTRE_INTENTOS", 0.5)
    consumer = _conectado(handler)
    time.sleep(0.6)

    corte = time.monotonic()
    consumer.caer()

    assert _esperar(lambda: len(ConsumerFalso.creados) == 2)
    assert time.monotonic() - corte >= 0.35
