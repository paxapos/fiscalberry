# coding=utf-8
"""
Tests del publicador de errores no bloqueante (Fase 6). Requiere paho.
"""

import time

import pytest

pytest.importorskip("paho")

from fiscalberry.common.rabbitmq import error_publisher as ep


def _wait_until(predicate, timeout=3.0, interval=0.02):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def test_publish_error_is_non_blocking_and_never_raises(monkeypatch):
    # No debe lanzar aunque no haya broker; retorna de inmediato.
    entregados = []

    class FakePublisher:
        def publish_error(self, error_type, error_message, context=None, exception=None):
            entregados.append(error_type)

    monkeypatch.setattr(ep, "get_error_publisher", lambda: FakePublisher())

    t0 = time.time()
    ep.publish_error("TEST_TYPE", "mensaje", context={"password": "x"})
    assert (time.time() - t0) < 0.5

    # Esperar a que el worker lo procese. Si queda encolado, lo publica después
    # con el publisher REAL (conexión MQTT incluida) en medio de otro test.
    assert _wait_until(lambda: entregados == ["TEST_TYPE"])


def test_sanitize_masks_sensitive_keys():
    s = ep._sanitize_context({"password": "p", "ok": 1, "n": {"token": "t"}})
    assert s["password"] == "***"
    assert s["ok"] == 1
    assert s["n"]["token"] == "***"


def test_dispatcher_delivers_and_rate_limits(monkeypatch):
    delivered = []

    class FakePublisher:
        def publish_error(self, error_type, error_message, context=None, exception=None):
            delivered.append((error_type, error_message, context))

    monkeypatch.setattr(ep, "get_error_publisher", lambda: FakePublisher())

    d = ep._ErrorDispatcher()
    d.MIN_INTERVAL = 60.0  # ventana amplia para probar rate-limit

    # Dos del mismo tipo seguidos: solo uno pasa (rate-limit).
    d.submit({"error_type": "A", "error_message": "1", "context": None})
    d.submit({"error_type": "A", "error_message": "2", "context": None})
    # Uno de otro tipo: pasa.
    d.submit({"error_type": "B", "error_message": "3", "context": None})

    assert _wait_until(lambda: len(delivered) == 2)
    types = sorted(t for t, _, _ in delivered)
    assert types == ["A", "B"]


def test_dispatcher_drops_when_full_without_blocking(monkeypatch):
    # Nunca debe bloquear aunque el worker no drene (cola llena -> descarta viejo).
    monkeypatch.setattr(ep, "get_error_publisher", lambda: None)  # worker fallará suave
    d = ep._ErrorDispatcher()
    d.MIN_INTERVAL = 0.0  # sin rate-limit para este test
    t0 = time.time()
    for i in range(500):
        d.submit({"error_type": f"T{i}", "error_message": str(i), "context": None})
    assert (time.time() - t0) < 2.0  # no se colgó

    # Que el worker termine de drenar ANTES de que se deshaga el monkeypatch:
    # lo que quede en la cola se publicaría con el publisher real, y ese
    # connect() en paralelo pisaba el resultado del test del client id.
    assert _wait_until(lambda: d._q.empty(), timeout=10.0)
    time.sleep(0.05)


def test_client_id_incluye_tenant_y_uuid(monkeypatch):
    # El client id MQTT debe llevar tenant Y uuid del dispositivo: solo el
    # tenant colisiona cuando un comercio tiene mas de un fiscalberry y el
    # broker entra en un loop de desconexiones mutuas por duplicate id.
    # Lista, no "el último valor": el worker de fondo del singleton puede crear
    # su propio cliente en paralelo (con el tenant/uuid que tenga) y pisarlo.
    creados = []

    class FakeClient:
        on_socket_open = None

        def username_pw_set(self, *a, **k):
            pass

        def connect(self, *a, **k):
            raise ConnectionRefusedError("sin broker en el test")

        def loop_start(self):
            pass

    def fake_make_client(client_id, clean_session=True, protocol=None, **opciones):
        creados.append(client_id)
        return FakeClient()

    monkeypatch.setattr(ep.mqtt_compat, "make_client", fake_make_client)

    pub = ep.ErrorPublisher()
    pub.tenant = "comercio_demo"
    pub.uuid = "11111111-2222-4333-8444-555555555555"
    pub.error_topic = "fiscalberry/errors/comercio_demo/11111111-2222-4333-8444-555555555555"
    pub.connect()

    assert "fiscalberry-errors-comercio_demo-11111111-2222-4333-8444-555555555555" in creados


# ---------------------------------------------------------------------------
# core#473: un cliente MQTT por proceso, nunca dos vivos con el mismo client id
# ---------------------------------------------------------------------------
# Dos clientes vivos con el mismo client id se patean en el broker para
# siempre. El publicador tiene uno solo, que no reconecta por su cuenta: si se
# cayó, el próximo error frena ese y abre otro con la configuración vigente.

BROKER = {"host": "broker.test", "port": 1883, "user": "u", "password": "p"}


class LoopClient:
    """Cliente paho falso que registra si su loop de red está corriendo."""

    def __init__(self, client_id, opciones, conecta=True):
        self.client_id = client_id
        self.opciones = opciones
        self.conecta = conecta
        self.loop_corriendo = False
        self.desconectado = False
        self.credenciales = None
        self.conexiones = []
        self.publicados = []
        self.on_connect = self.on_disconnect = self.on_publish = None
        self.on_socket_open = None
        # Si no es None, el connect queda trabado hasta que se active.
        self.soltar = None

    def username_pw_set(self, user, password):
        self.credenciales = (user, password)

    def connect(self, host, port, keepalive=60):
        if self.soltar is not None:
            self.soltar.wait(10)
        if self.on_socket_open:
            self.on_socket_open(self, None, object())
        self.conexiones.append((host, port))

    def loop_start(self):
        self.loop_corriendo = True
        if self.conecta:
            self.on_connect(self, None, {}, 0)

    def loop_stop(self):
        self.loop_corriendo = False

    def disconnect(self):
        self.desconectado = True

    def publish(self, topic, payload, qos=0):
        self.publicados.append(topic)

        class R:
            mid = 1
        return R()


def _publisher(monkeypatch, conecta=True):
    creados = []

    def fake_make_client(client_id, clean_session=True, protocol=None, **opciones):
        c = LoopClient(client_id, opciones, conecta=conecta)
        creados.append(c)
        return c

    monkeypatch.setattr(ep.mqtt_compat, "make_client", fake_make_client)
    pub = ep.ErrorPublisher()
    pub.tenant = "comercio_demo"
    pub.uuid = "11111111-2222-4333-8444-555555555555"
    pub.error_topic = "fiscalberry/errors/comercio_demo/11111111-2222-4333-8444-555555555555"
    pub._get_mqtt_config = lambda: dict(BROKER)
    return pub, creados


def _vivos(creados):
    return [c for c in creados if c.loop_corriendo]


def test_el_cliente_de_errores_no_reconecta_por_su_cuenta(monkeypatch):
    """
    Con el reintento de paho, un cliente al que el broker le rechazó las
    credenciales seguía insistiendo con las mismas, cada vez más espaciado,
    sin que nadie pudiera frenarlo ni darle las nuevas.
    """
    pub, creados = _publisher(monkeypatch)

    assert pub.connect() is True

    assert not creados[0].opciones.get("reconnect_on_failure")
    assert not hasattr(creados[0], "reconnect_delay_set")


def test_conectado_y_sin_cambios_no_se_crea_otro_cliente(monkeypatch):
    pub, creados = _publisher(monkeypatch)
    pub.connect()

    for _ in range(3):
        pub.publish_error("PRINTER_ERROR", "impresora offline")

    assert len(creados) == 1
    assert len(creados[0].publicados) == 3


def test_tras_una_desconexion_el_proximo_error_abre_otro_con_las_credenciales_vigentes(
        monkeypatch):
    pub, creados = _publisher(monkeypatch)
    assert pub.connect() is True

    # El broker corta (credenciales revocadas, corte de red, duplicate id).
    pub._on_disconnect(creados[0], None, 7)
    assert pub._connected is False
    # Mientras tanto el servidor mandó credenciales nuevas.
    pub._get_mqtt_config = lambda: dict(BROKER, password="la-nueva")

    pub.publish_error("PRINTER_ERROR", "impresora offline")

    assert len(creados) == 2
    assert creados[0].loop_corriendo is False and creados[0].desconectado is True
    assert creados[1].credenciales == ("u", "la-nueva")
    assert _vivos(creados) == [creados[1]]
    assert len(creados[1].publicados) == 1


def test_si_cambian_las_credenciales_el_proximo_error_ya_sale_con_las_nuevas(monkeypatch):
    """Aunque la conexión vieja siga abierta: el broker la va a cortar en cualquier momento."""
    pub, creados = _publisher(monkeypatch)
    pub.connect()
    pub._get_mqtt_config = lambda: dict(BROKER, password="la-nueva")

    pub.publish_error("PRINTER_ERROR", "impresora offline")

    assert len(creados) == 2
    assert creados[0].desconectado and creados[0].publicados == []
    assert creados[1].credenciales == ("u", "la-nueva")
    assert len(creados[1].publicados) == 1


def test_tras_una_desconexion_no_queda_un_segundo_cliente_vivo(monkeypatch):
    pub, creados = _publisher(monkeypatch)
    assert pub.connect() is True

    pub._on_disconnect(creados[0], None, 7)
    pub.publish_error("PRINTER_ERROR", "impresora offline")

    assert len(_vivos(creados)) == 1


def test_un_cliente_que_no_llego_a_conectar_se_cierra(monkeypatch):
    """No reconecta solo: dejarlo abierto no sirve y el próximo error abre otro."""
    monkeypatch.setattr(ep.ErrorPublisher, "CONNECT_TIMEOUT", 0.1)
    pub, creados = _publisher(monkeypatch, conecta=False)

    assert pub.connect() is False  # el broker no contestó a tiempo
    assert _vivos(creados) == []

    pub.connect()  # el próximo error vuelve a intentar

    assert len(creados) == 2
    assert _vivos(creados) == []


def test_si_cambia_el_broker_frena_el_cliente_viejo_antes_de_crear_otro(monkeypatch):
    pub, creados = _publisher(monkeypatch)
    pub.connect()

    # Llegaron credenciales nuevas (rediscover / cambio de broker).
    pub._get_mqtt_config = lambda: dict(BROKER, password="otra")
    assert pub.connect() is True

    assert len(creados) == 2
    assert creados[0].loop_corriendo is False and creados[0].desconectado is True
    assert _vivos(creados) == [creados[1]]


def test_eventos_de_un_cliente_viejo_no_pisan_el_estado_del_actual(monkeypatch):
    pub, creados = _publisher(monkeypatch)
    pub.connect()
    pub._get_mqtt_config = lambda: dict(BROKER, password="otra")
    pub._on_disconnect(creados[0], None, 7)
    pub.connect()
    assert pub._connected is True

    # Un callback tardío del cliente anterior no debe marcar desconectado al nuevo.
    pub._on_disconnect(creados[0], None, 7)
    assert pub._connected is True


def test_cerrar_el_cliente_no_espera_para_siempre_a_su_hilo_de_red(monkeypatch):
    """`loop_stop()` de paho no tiene plazo: se cierra con el cierre acotado."""
    pub, creados = _publisher(monkeypatch)
    pub.connect()
    frenados = []
    monkeypatch.setattr(ep.mqtt_compat, "frenar", lambda client: frenados.append(client) or True)

    pub.disconnect()

    assert frenados == [creados[0]]
    assert pub.client is None and pub._connected is False


def test_un_dns_colgado_no_traba_al_publicador_ni_junta_intentos(monkeypatch):
    import threading

    monkeypatch.setattr(ep.ErrorPublisher, "PLAZO_PARA_ABRIR", 0.2)
    pub, creados = _publisher(monkeypatch)
    soltar = threading.Event()
    original = ep.mqtt_compat.make_client

    def cliente_trabado(**opciones):
        c = original(**opciones)
        c.soltar = soltar
        return c

    monkeypatch.setattr(ep.mqtt_compat, "make_client", cliente_trabado)
    try:
        t0 = time.time()
        assert pub.connect() is False
        assert time.time() - t0 < 1.5

        # Mientras ese intento siga trabado no se abre otro.
        assert pub.connect() is False
        assert len(creados) == 1
    finally:
        soltar.set()

    assert _wait_until(lambda: creados[0].desconectado), "el intento abandonado se cierra solo"
    assert creados[0].conexiones == [], "y no se presenta al broker"
    assert _wait_until(lambda: pub.connect() is True)
    assert len(creados) == 2


def test_con_credenciales_rechazadas_no_insiste_solo_contra_el_broker(monkeypatch):
    """De punta a punta con paho: un CONNECT por error publicado, no uno por segundo."""
    from test_mqtt_contra_broker_local import BrokerFalso

    broker = BrokerFalso()
    broker.connack_rc = 5
    try:
        pub = ep.ErrorPublisher()
        pub.tenant = "comercio_demo"
        pub.uuid = "uuid-rechazado"
        pub.error_topic = "fiscalberry/errors/comercio_demo/uuid-rechazado"
        pub._get_mqtt_config = lambda: {
            "host": "127.0.0.1", "port": broker.port, "user": "u", "password": "revocada"}
        monkeypatch.setattr(ep.ErrorPublisher, "CONNECT_TIMEOUT", 0.3)

        assert pub.connect() is False
        # El reintento de paho arrancaba al segundo.
        time.sleep(1.3)

        assert len(broker.conexiones) == 1
    finally:
        pub.disconnect()
        broker.cerrar()
