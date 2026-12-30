# coding=utf-8
"""
Tests de mqtt_compat (Fases 5 y 9). Requiere paho instalado.
"""

import pytest

pytest.importorskip("paho")

from fiscalberry.common.rabbitmq import mqtt_compat


class FakeConfig:
    """Config mínima con .get(section, key, fallback) sobre un dict plano."""

    def __init__(self, values=None):
        self._v = values or {}

    def get(self, section, key, fallback=None):
        return self._v.get((section, key), fallback)


class FakeClient:
    def __init__(self):
        self.tls_set_calls = []
        self.tls_insecure_calls = []

    def tls_set(self, ca_certs=None, **kwargs):
        self.tls_set_calls.append(ca_certs)

    def tls_insecure_set(self, value):
        self.tls_insecure_calls.append(value)


def test_make_client_returns_client():
    c = mqtt_compat.make_client(client_id="test-client", clean_session=True)
    assert c is not None


def test_rc_is_success_int():
    assert mqtt_compat.rc_is_success(0) is True
    assert mqtt_compat.rc_is_success(1) is False


def test_rc_is_success_reasoncode_like():
    class RC:
        def __init__(self, fail):
            self.is_failure = fail
    assert mqtt_compat.rc_is_success(RC(False)) is True
    assert mqtt_compat.rc_is_success(RC(True)) is False


def test_read_tls_config_defaults_no_tls():
    cfg = FakeConfig()
    tls = mqtt_compat.read_mqtt_tls_config(cfg)
    assert tls["use_tls"] is False
    assert tls["port"] == 1883
    assert tls["ca_cert"] is None
    assert tls["tls_insecure"] is False


def test_read_tls_config_tls_defaults_8883():
    cfg = FakeConfig({("RabbitMq", "use_tls"): "true"})
    tls = mqtt_compat.read_mqtt_tls_config(cfg)
    assert tls["use_tls"] is True
    assert tls["port"] == 8883


def test_read_tls_config_explicit_port_respected():
    cfg = FakeConfig({("RabbitMq", "use_tls"): "true", ("RabbitMq", "port"): "9999"})
    tls = mqtt_compat.read_mqtt_tls_config(cfg)
    assert tls["port"] == 9999


def test_apply_tls_disabled_does_nothing():
    client = FakeClient()
    applied = mqtt_compat.apply_tls(client, {"use_tls": False})
    assert applied is False
    assert client.tls_set_calls == []


def test_apply_tls_enabled_calls_tls_set():
    client = FakeClient()
    applied = mqtt_compat.apply_tls(client, {
        "use_tls": True, "ca_cert": "/tmp/ca.pem", "tls_insecure": True})
    assert applied is True
    assert client.tls_set_calls == ["/tmp/ca.pem"]
    assert client.tls_insecure_calls == [True]


# ---------------------------------------------------------------------------
# core#473: nunca dos clientes vivos con el mismo client id en un proceso
# ---------------------------------------------------------------------------

def _puerto_cerrado():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _cliente_con_loop(client_id, port):
    """Cliente paho real con su loop corriendo (reintenta contra un puerto cerrado)."""
    c = mqtt_compat.make_client(
        client_id=client_id, clean_session=True, reconnect_on_failure=True)
    c.connect_async("127.0.0.1", port, keepalive=60)
    c.loop_start()
    return c, c._thread


def test_make_client_frena_el_cliente_previo_con_el_mismo_id():
    port = _puerto_cerrado()
    viejo, hilo_viejo = _cliente_con_loop("fiscalberry-test-dup-473", port)
    assert hilo_viejo.is_alive()

    nuevo, hilo_nuevo = _cliente_con_loop("fiscalberry-test-dup-473", port)
    try:
        hilo_viejo.join(timeout=5)
        assert not hilo_viejo.is_alive()
        assert hilo_nuevo.is_alive()
    finally:
        nuevo.loop_stop()


def test_make_client_no_toca_clientes_con_otro_id():
    port = _puerto_cerrado()
    a, hilo_a = _cliente_con_loop("fiscalberry-test-a-473", port)
    b, hilo_b = _cliente_con_loop("fiscalberry-test-b-473", port)
    try:
        assert hilo_a.is_alive() and hilo_b.is_alive()
    finally:
        a.loop_stop()
        b.loop_stop()


# ---------------------------------------------------------------------------
# Reconexión: la decide quien usa el cliente, no paho
# ---------------------------------------------------------------------------

def test_por_defecto_paho_no_reconecta_solo():
    """
    El reintento de paho no se puede adelantar (duerme con time.sleep): si el
    que reconecta es paho, un aviso de "volvió la red" no acorta nada.
    """
    c = mqtt_compat.make_client(client_id="fiscalberry-test-sin-reconexion")
    assert c._reconnect_on_failure is False


def test_se_puede_pedir_que_paho_reconecte_solo():
    c = mqtt_compat.make_client(
        client_id="fiscalberry-test-con-reconexion", reconnect_on_failure=True)
    assert c._reconnect_on_failure is True


# ---------------------------------------------------------------------------
# Confirmación manual (PUBACK recién cuando el trabajo quedó guardado)
# ---------------------------------------------------------------------------

class ClienteQueAnota:
    def __init__(self):
        self.acks = []
        self.cortes = 0

    def ack(self, mid, qos):
        self.acks.append((mid, qos))

    def disconnect(self):
        self.cortes += 1


class Mensaje:
    mid = 7
    qos = 1


def test_make_client_pide_ack_manual_si_paho_lo_tiene():
    c = mqtt_compat.make_client(client_id="fiscalberry-test-ack", manual_ack=True)
    assert getattr(c, "_manual_ack", False) is mqtt_compat.tiene_ack_manual()


def test_confirmar_manda_el_puback_del_mensaje(monkeypatch):
    monkeypatch.setattr(mqtt_compat, "tiene_ack_manual", lambda: True)
    cliente = ClienteQueAnota()

    mqtt_compat.confirmar(cliente, Mensaje())

    assert cliente.acks == [(7, 1)]


def test_confirmar_con_paho_viejo_no_hace_nada(monkeypatch):
    """paho 1.x confirma solo cuando vuelve el callback: no hay nada que llamar."""
    monkeypatch.setattr(mqtt_compat, "tiene_ack_manual", lambda: False)
    cliente = ClienteQueAnota()

    mqtt_compat.confirmar(cliente, Mensaje())

    assert cliente.acks == []


def test_dejar_sin_confirmar_corta_la_conexion():
    """
    Con paho 1.x es la única forma de que el PUBACK no salga; con 2.x frena
    las entregas que vienen atrás del trabajo que no se pudo guardar.
    """
    cliente = ClienteQueAnota()

    mqtt_compat.dejar_sin_confirmar(cliente)

    assert cliente.cortes == 1
    assert cliente.acks == []


# ---------------------------------------------------------------------------
# CONNACK rechazado
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("rc, esperado", [(0, False), (3, False), (4, True), (5, True)])
def test_es_rechazo_de_credenciales(rc, esperado):
    assert mqtt_compat.es_rechazo_de_credenciales(rc) is esperado


def test_describir_rechazo_no_devuelve_un_numero_pelado():
    assert "contraseña" in mqtt_compat.describir_rechazo(4)
    assert "autorizado" in mqtt_compat.describir_rechazo(5)
    assert "99" in mqtt_compat.describir_rechazo(99)


@pytest.mark.parametrize("flags, esperado", [
    ({"session present": 1}, True),
    ({"session present": 0}, False),
    # Si no se puede saber, se toma como sesión nueva.
    ({}, False),
    (None, False),
])
def test_sesion_presente_lee_los_flags_del_connack(flags, esperado):
    assert mqtt_compat.sesion_presente(flags) is esperado


def test_sesion_presente_entiende_los_flags_de_la_api_nueva_de_paho():
    class ConnectFlags:
        session_present = True

    assert mqtt_compat.sesion_presente(ConnectFlags()) is True


# ---------------------------------------------------------------------------
# Opciones del socket: un enlace muerto en silencio tiene que notarse rápido
# ---------------------------------------------------------------------------

def _par_de_sockets():
    import socket
    servidor = socket.socket()
    servidor.bind(("127.0.0.1", 0))
    servidor.listen(1)
    cliente = socket.create_connection(servidor.getsockname())
    aceptado, _ = servidor.accept()
    servidor.close()
    return cliente, aceptado


def test_afinar_socket_prende_keepalive_de_tcp():
    import socket
    cliente, aceptado = _par_de_sockets()
    try:
        mqtt_compat.afinar_socket(cliente, keepalive=30)

        assert cliente.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE) == 1
        if hasattr(socket, "TCP_KEEPIDLE"):
            assert cliente.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE) == 15
        if hasattr(socket, "TCP_USER_TIMEOUT"):
            # En milisegundos: datos sin acuse por más de esto cierran el socket.
            assert cliente.getsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT) == 20000
    finally:
        cliente.close()
        aceptado.close()


def test_afinar_socket_no_rompe_si_el_socket_no_acepta_opciones():
    class SocketRaro:
        def setsockopt(self, *a):
            raise OSError("no soportado")

    mqtt_compat.afinar_socket(SocketRaro(), keepalive=30)


# ---------------------------------------------------------------------------
# Cierre acotado
# ---------------------------------------------------------------------------

def test_frenar_no_espera_para_siempre_a_un_loop_colgado():
    import threading
    import time

    soltar = threading.Event()

    class ClienteColgado:
        def disconnect(self):
            pass

        def loop_stop(self):
            soltar.wait(10)

    t0 = time.monotonic()
    try:
        termino = mqtt_compat.frenar(ClienteColgado(), espera=0.3)
    finally:
        soltar.set()

    assert termino is False
    assert time.monotonic() - t0 < 2


def test_frenar_avisa_cuando_el_loop_termino():
    class ClienteSano:
        def disconnect(self):
            pass

        def loop_stop(self):
            pass

    assert mqtt_compat.frenar(ClienteSano(), espera=1) is True


# ---------------------------------------------------------------------------
# Abrir la conexión sin quedar atado a lo que tarde el DNS
# ---------------------------------------------------------------------------

class ClienteQueAbre:
    """Lo que `Apertura` usa de paho. `demora` traba el connect, como un DNS que no contesta."""

    def __init__(self, error=None):
        import threading

        self.error = error
        self.trabado = threading.Event()
        self.soltar = None
        self.connects = []
        self.cierres = 0
        self.on_socket_open = None

    def connect(self, host, port, keepalive=60):
        if self.soltar is not None:
            self.trabado.set()
            self.soltar.wait(10)
        if self.error:
            raise self.error
        # paho avisa con el socket abierto y recién después manda el CONNECT.
        if self.on_socket_open:
            self.on_socket_open(self, None, object())
        self.connects.append((host, port, keepalive))

    def disconnect(self):
        self.cierres += 1

    def loop_stop(self):
        pass


def _esperar(condicion, plazo=3.0):
    import time

    vence = time.monotonic() + plazo
    while time.monotonic() < vence:
        if condicion():
            return True
        time.sleep(0.01)
    return False


def test_la_apertura_corre_en_su_hilo_y_avisa_cuando_abrio():
    import threading

    avisos = []
    cliente = ClienteQueAbre()

    mqtt_compat.Apertura(cliente, "broker", 1883, 30,
                         lambda error: avisos.append((error, threading.current_thread().name)))

    assert _esperar(lambda: avisos)
    assert avisos == [(None, "mqtt-apertura")]
    assert cliente.connects == [("broker", 1883, 30)]


def test_la_apertura_avisa_el_error_de_connect():
    avisos = []
    error = ConnectionRefusedError(111, "Connection refused")

    apertura = mqtt_compat.Apertura(ClienteQueAbre(error), "broker", 1883, 30, avisos.append)

    assert _esperar(lambda: avisos)
    assert avisos == [error]
    assert apertura.abandonar() is False, "ya terminó: el cliente es de quien la pidió"


def test_una_apertura_abandonada_no_manda_el_connect_y_cierra_lo_que_abrio():
    """
    La resolución de DNS no tiene plazo ni forma de cortarla. Quien espera deja
    de esperar; el intento sigue hasta que el sistema lo suelta y ahí no puede
    presentarse al broker: patearía al cliente que lo reemplazó.
    """
    import threading

    avisos = []
    cliente = ClienteQueAbre()
    cliente.soltar = threading.Event()
    apertura = mqtt_compat.Apertura(cliente, "broker", 1883, 30, avisos.append)
    assert cliente.trabado.wait(3)

    assert apertura.abandonar() is True
    assert apertura.trabada() is True
    cliente.soltar.set()

    assert _esperar(lambda: cliente.cierres == 1)
    assert _esperar(lambda: not apertura.trabada())
    assert cliente.connects == [], "no llegó a mandar el CONNECT"
    assert avisos == [], "a quien la abandonó no se le avisa nada"


def test_la_apertura_respeta_el_aviso_de_socket_abierto_que_ya_tenia_el_cliente():
    vistos = []
    cliente = ClienteQueAbre()
    cliente.on_socket_open = lambda client, userdata, sock: vistos.append(sock)
    avisos = []

    mqtt_compat.Apertura(cliente, "broker", 1883, 30, avisos.append)

    assert _esperar(lambda: avisos)
    assert len(vistos) == 1


def test_conectar_con_plazo_no_espera_mas_que_el_plazo():
    import threading
    import time

    cliente = ClienteQueAbre()
    cliente.soltar = threading.Event()
    t0 = time.monotonic()
    try:
        with pytest.raises(mqtt_compat.AperturaVencida):
            mqtt_compat.conectar_con_plazo(cliente, "broker", 1883, 60, plazo=0.2)
        assert time.monotonic() - t0 < 1.0
    finally:
        cliente.soltar.set()

    assert _esperar(lambda: cliente.cierres == 1), "el intento abandonado se cierra solo"
    assert cliente.connects == []


def test_conectar_con_plazo_devuelve_el_error_de_connect():
    cliente = ClienteQueAbre(ConnectionRefusedError(111, "Connection refused"))

    with pytest.raises(ConnectionRefusedError):
        mqtt_compat.conectar_con_plazo(cliente, "broker", 1883, 60, plazo=2)

    assert cliente.cierres == 0, "si connect falló, cerrar es de quien llamó"


def test_un_timeout_del_propio_connect_no_se_confunde_con_el_plazo_vencido():
    """El connect TCP que vence también lanza TimeoutError, y ahí el cliente
    sigue siendo de quien llamó: tiene que poder distinguirlo para cerrarlo."""
    cliente = ClienteQueAbre(TimeoutError("timed out"))

    with pytest.raises(TimeoutError) as error:
        mqtt_compat.conectar_con_plazo(cliente, "broker", 1883, 60, plazo=2)

    assert not isinstance(error.value, mqtt_compat.AperturaVencida)


def test_conectar_con_plazo_vuelve_cuando_abrio():
    cliente = ClienteQueAbre()

    mqtt_compat.conectar_con_plazo(cliente, "broker", 1883, 60, plazo=2)

    assert cliente.connects == [("broker", 1883, 60)]


# ---------------------------------------------------------------------------
# TLS para lo que no es paho (el binding AMQP): mismas garantías que MQTT
# ---------------------------------------------------------------------------

def test_contexto_tls_inseguro_sigue_verificando_el_certificado():
    # tls_insecure en paho apaga solo el control del nombre del host. Si acá
    # apagara toda la verificación, la contraseña del broker iría por AMQPS a
    # cualquier servidor que atienda el puerto.
    import ssl
    contexto = mqtt_compat.contexto_tls({"use_tls": True, "tls_insecure": True})
    assert contexto.check_hostname is False
    assert contexto.verify_mode == ssl.CERT_REQUIRED


def test_contexto_tls_normal_verifica_certificado_y_nombre():
    import ssl
    contexto = mqtt_compat.contexto_tls({"use_tls": True, "tls_insecure": False})
    assert contexto.check_hostname is True
    assert contexto.verify_mode == ssl.CERT_REQUIRED


def test_contexto_tls_sin_tls_no_arma_nada():
    assert mqtt_compat.contexto_tls({"use_tls": False}) is None
