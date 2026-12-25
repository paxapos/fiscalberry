# coding=utf-8
"""
MQTT de punta a punta con paho de verdad contra un broker mínimo en localhost.

Los tests con cliente falso fijan la lógica; estos fijan lo que solo se ve en
el cable: qué manda el equipo al conectar, cuándo sale el PUBACK y qué pasa
con la conexión cuando un trabajo no se pudo guardar o el broker corta.

El broker de acá habla lo justo de MQTT 3.1.1: CONNECT/CONNACK,
SUBSCRIBE/SUBACK, PUBLISH/PUBACK, PINGREQ y DISCONNECT.
"""

import json
import socket
import threading
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("paho")

from fiscalberry.common.rabbitmq import consumer as consumer_mod
from fiscalberry.common.rabbitmq import mqtt_compat
from fiscalberry.common.rabbitmq import process_handler as ph
from fiscalberry.common.rabbitmq.process_handler import RabbitMQProcessHandler

UUID = "uuid-del-equipo"


def _largo_variable(n):
    salida = bytearray()
    while True:
        byte, n = n % 128, n // 128
        salida.append(byte | (0x80 if n else 0))
        if not n:
            return bytes(salida)


class Conexion:
    """Lo que el broker vio de una conexión del equipo."""

    def __init__(self, sock):
        self.sock = sock
        self.client_id = None
        self.clean_session = None
        self.keepalive = None
        self.suscripciones = []
        self.pubacks = []
        self.disconnect_limpio = False
        self.suscripta = threading.Event()
        self.cerrada = threading.Event()

    def publicar(self, payload, mid, topic=UUID, dup=False):
        """PUBLISH QoS 1 hacia el equipo."""
        self.sock.sendall(self._publish(payload, mid, topic, dup))

    def publicar_juntos(self, mensajes, dup=False):
        """Varios PUBLISH en un solo envío: al equipo le llegan pegados, como
        cuando el broker reentrega lo que juntó con el equipo desconectado.
        `mensajes` es una lista de (payload, mid)."""
        self.sock.sendall(b"".join(
            self._publish(payload, mid, UUID, dup) for payload, mid in mensajes))

    @staticmethod
    def _publish(payload, mid, topic, dup):
        if not isinstance(payload, bytes):
            payload = json.dumps(payload).encode("utf-8")
        cabecera = 0x32 | (0x08 if dup else 0)
        resto = len(topic).to_bytes(2, "big") + topic.encode() + mid.to_bytes(2, "big") + payload
        return bytes([cabecera]) + _largo_variable(len(resto)) + resto

    def tirar(self):
        """Corta sin avisar, como un broker que se reinicia."""
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


class BrokerFalso:
    def __init__(self):
        self.connack_rc = 0
        # Lo que el broker dice en el CONNACK: 1 = conservaba la sesión del equipo.
        self.sesion_presente = 0
        self.conexiones = []
        self._servidor = socket.socket()
        self._servidor.bind(("127.0.0.1", 0))
        self._servidor.listen(8)
        self.port = self._servidor.getsockname()[1]
        threading.Thread(target=self._aceptar, daemon=True).start()

    def cerrar(self):
        self._servidor.close()
        for con in self.conexiones:
            con.tirar()

    def esperar_conexion(self, numero, plazo=5.0):
        """La conexión número `numero` (desde 1), ya suscripta si el broker acepta."""
        vence = time.monotonic() + plazo
        while time.monotonic() < vence:
            if len(self.conexiones) >= numero:
                con = self.conexiones[numero - 1]
                if self.connack_rc or con.suscripta.wait(max(0.0, vence - time.monotonic())):
                    return con
            time.sleep(0.01)
        raise AssertionError(
            f"el equipo no llegó a la conexión {numero} (hubo {len(self.conexiones)})")

    def _aceptar(self):
        while True:
            try:
                sock, _ = self._servidor.accept()
            except OSError:
                return
            con = Conexion(sock)
            self.conexiones.append(con)
            threading.Thread(target=self._atender, args=(con,), daemon=True).start()

    @staticmethod
    def _leer(sock, n):
        datos = b""
        while len(datos) < n:
            parte = sock.recv(n - len(datos))
            if not parte:
                return None
            datos += parte
        return datos

    def _leer_paquete(self, sock):
        cabecera = self._leer(sock, 1)
        if not cabecera:
            return None, None
        largo, factor = 0, 1
        while True:
            byte = self._leer(sock, 1)
            if not byte:
                return None, None
            largo += (byte[0] & 0x7F) * factor
            factor *= 128
            if not byte[0] & 0x80:
                break
        cuerpo = self._leer(sock, largo) if largo else b""
        return cabecera[0] >> 4, cuerpo

    def _atender(self, con):
        try:
            while True:
                tipo, cuerpo = self._leer_paquete(con.sock)
                if tipo is None:
                    break
                if tipo == 1:      # CONNECT
                    i = 2 + int.from_bytes(cuerpo[0:2], "big")
                    flags = cuerpo[i + 1]
                    con.keepalive = int.from_bytes(cuerpo[i + 2:i + 4], "big")
                    largo_id = int.from_bytes(cuerpo[i + 4:i + 6], "big")
                    con.client_id = cuerpo[i + 6:i + 6 + largo_id].decode()
                    con.clean_session = bool(flags & 0x02)
                    con.sock.sendall(bytes([0x20, 0x02, self.sesion_presente, self.connack_rc]))
                    if self.connack_rc:
                        break
                elif tipo == 8:    # SUBSCRIBE
                    largo_topic = int.from_bytes(cuerpo[2:4], "big")
                    topic = cuerpo[4:4 + largo_topic].decode()
                    qos = cuerpo[4 + largo_topic]
                    con.suscripciones.append((topic, qos))
                    con.sock.sendall(bytes([0x90, 0x03]) + cuerpo[0:2] + bytes([qos]))
                    con.suscripta.set()
                elif tipo == 4:    # PUBACK
                    con.pubacks.append(int.from_bytes(cuerpo[0:2], "big"))
                elif tipo == 12:   # PINGREQ
                    con.sock.sendall(b"\xd0\x00")
                elif tipo == 14:   # DISCONNECT
                    con.disconnect_limpio = True
                    break
        except OSError:
            pass
        finally:
            try:
                con.sock.close()
            except OSError:
                pass
            con.cerrada.set()


class ConfigFalso:
    def __init__(self, datos):
        self.datos = {s: dict(v) for s, v in datos.items()}

    def get(self, seccion, clave, fallback=None):
        return self.datos.get(seccion, {}).get(clave, fallback)

    def set(self, seccion, valores):
        self.datos.setdefault(seccion, {}).update(valores)


class SpoolerFalso:
    def __init__(self):
        self.guardados = []
        self.falla = None
        # Cuántos guardados más fallan (None = todos mientras `falla` esté puesta).
        self.fallas_restantes = None

    def enqueue(self, job_id, ticket, printer_name=None):
        if self.falla and self.fallas_restantes != 0:
            if self.fallas_restantes:
                self.fallas_restantes -= 1
            raise self.falla
        self.guardados.append(job_id)
        return True


def _esperar(condicion, plazo=5.0):
    vence = time.monotonic() + plazo
    while time.monotonic() < vence:
        if condicion():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def broker():
    b = BrokerFalso()
    yield b
    b.cerrar()


@pytest.fixture
def spooler(monkeypatch):
    falso = SpoolerFalso()
    monkeypatch.setattr(consumer_mod, "get_print_spooler", lambda: falso)
    monkeypatch.setattr(consumer_mod, "publish_error", lambda **k: None)
    monkeypatch.setattr(consumer_mod, "get_confirmador", lambda: SimpleNamespace(
        reportar_fallo=lambda *a, **k: None))
    monkeypatch.setattr(consumer_mod, "_sin_guardar", consumer_mod.TrabajosSinGuardar())
    return falso


@pytest.fixture
def handler(monkeypatch, broker, spooler):
    config = ConfigFalso({
        # Sin binding AMQP: acá no hay ningún broker AMQP escuchando.
        "RabbitMq": {"create_amqp_binding": "false"},
        "SERVIDOR": {"uuid": UUID},
    })
    monkeypatch.setattr(consumer_mod, "Configberry", lambda: config)
    monkeypatch.setattr(ph, "MINIMO_ENTRE_INTENTOS", 0.05)
    monkeypatch.setattr(ph, "MAXIMO_ENTRE_INTENTOS", 0.2)
    for var in ("FISCALBERRY_MQTT_HOST", "FISCALBERRY_MQTT_PORT"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(RabbitMQProcessHandler, "_instance", None)
    h = RabbitMQProcessHandler()
    h.config = config
    yield h
    h.stop(timeout=3)


def _start_rabbit(handler, broker, **extra):
    datos = {"host": "127.0.0.1", "mqtt_port": str(broker.port),
             "user": "fiscalberry", "password": "secreto"}
    datos.update(extra)
    handler.configurar({"RabbitMq": datos})


def test_conecta_con_sesion_persistente_y_se_suscribe_al_topic_del_equipo(handler, broker):
    _start_rabbit(handler, broker)
    con = broker.esperar_conexion(1)

    assert con.client_id == f"fiscalberry-{UUID}"
    assert con.clean_session is False, "con sesión limpia se pierde lo publicado sin conexión"
    assert con.keepalive == 30
    assert con.suscripciones == [(UUID, 1)]
    assert _esperar(handler.esta_conectado)
    assert handler.estado()["reconexiones"] == 0


def test_el_puback_sale_despues_de_guardar_el_trabajo(handler, broker, spooler):
    _start_rabbit(handler, broker)
    con = broker.esperar_conexion(1)

    con.publicar({"printerName": "cocina", "jobId": "j-1"}, mid=41)

    assert _esperar(lambda: con.pubacks == [41])
    assert spooler.guardados == ["j-1"]
    assert handler.estado()["ultimo_mensaje"] == pytest.approx(time.time(), abs=5)


def test_si_no_se_pudo_guardar_no_hay_puback_y_el_broker_puede_reentregar(
        handler, broker, spooler, monkeypatch):
    """
    Disco lleno o base rota al llegar un ticket. Confirmarlo sería perderlo:
    no sale PUBACK, la conexión se corta y al reconectar el broker lo reentrega.
    """
    monkeypatch.setattr(ph, "MINIMO_ENTRE_INTENTOS", 0.6)
    monkeypatch.setattr(ph, "MAXIMO_ENTRE_INTENTOS", 0.6)
    _start_rabbit(handler, broker)
    primera = broker.esperar_conexion(1)
    spooler.falla = OSError("database or disk is full")

    primera.publicar({"printerName": "cocina", "jobId": "j-1"}, mid=41)

    assert primera.cerrada.wait(5), "la conexión se tiene que reciclar"
    assert primera.pubacks == []
    assert _esperar(lambda: handler.estado()["estado"] == "esperando", plazo=1)
    assert "no se pudo guardar" in handler.estado()["ultimo_error"]

    spooler.falla = None
    segunda = broker.esperar_conexion(2)
    segunda.publicar({"printerName": "cocina", "jobId": "j-1"}, mid=41, dup=True)

    assert _esperar(lambda: segunda.pubacks == [41])
    assert spooler.guardados == ["j-1"]


def test_lo_que_llega_pegado_al_trabajo_que_fallo_vuelve_despues_y_en_orden(
        handler, broker, spooler):
    """
    Guardar A falla una vez y B y C ya venían en el mismo envío. Si B se
    guardara igual saldría antes que A, y como su PUBACK no llega a salir, el
    broker lo reentrega: sin `jobId` se imprimiría dos veces.
    """
    _start_rabbit(handler, broker)
    primera = broker.esperar_conexion(1)
    spooler.falla, spooler.fallas_restantes = OSError("database is locked"), 1
    tanda = [({"printerName": "cocina", "jobId": letra}, mid)
             for mid, letra in enumerate("ABC", start=1)]

    primera.publicar_juntos(tanda)

    assert primera.cerrada.wait(5), "la conexión se tiene que reciclar"
    assert primera.pubacks == []
    assert spooler.guardados == [], "nada de lo que venía detrás se guarda salteando al que falló"

    segunda = broker.esperar_conexion(2)
    segunda.publicar_juntos(tanda, dup=True)

    assert _esperar(lambda: segunda.pubacks == [1, 2, 3])
    assert spooler.guardados == ["A", "B", "C"]


def test_un_trabajo_mal_armado_no_frena_a_los_que_vienen_detras(handler, broker, spooler):
    """Antes el broker lo reentregaba primero en cada reconexión y nada más se imprimía."""
    _start_rabbit(handler, broker)
    con = broker.esperar_conexion(1)

    con.publicar_juntos([
        ({"printerName": {"nombre": "cocina"}, "jobId": "malo"}, 1),
        ({"printerName": "cocina", "jobId": "B"}, 2),
        ({"printerName": "cocina", "jobId": "C"}, 3),
    ])

    assert _esperar(lambda: con.pubacks == [1, 2, 3])
    assert spooler.guardados == ["B", "C"]
    assert len(broker.conexiones) == 1 and not con.cerrada.is_set()
    assert handler.esta_conectado()


def test_un_comando_de_control_se_confirma_y_corre_fuera_del_hilo_de_paho(
        handler, broker, monkeypatch):
    hilos = []
    monkeypatch.setattr(consumer_mod.ComandosHandler, "__init__", lambda self: None)
    monkeypatch.setattr(
        consumer_mod.ComandosHandler, "send_command",
        lambda self, comando: hilos.append(threading.current_thread().name) or {"rta": "ok"})
    monkeypatch.setattr(consumer_mod, "_comandos", consumer_mod.ComandosDeControl())
    _start_rabbit(handler, broker)
    con = broker.esperar_conexion(1)

    con.publicar({"getStatus": {}}, mid=7)

    assert _esperar(lambda: con.pubacks == [7] and hilos)
    assert hilos == ["mqtt-comandos"]


def test_si_el_broker_corta_reconecta_solo_y_lo_cuenta(handler, broker):
    _start_rabbit(handler, broker)
    primera = broker.esperar_conexion(1)
    assert _esperar(handler.esta_conectado)

    primera.tirar()

    segunda = broker.esperar_conexion(2)
    assert segunda.clean_session is False
    assert _esperar(lambda: handler.estado()["reconexiones"] == 1)
    assert handler.esta_conectado()


def test_el_mismo_start_rabbit_no_toca_la_conexion(handler, broker):
    _start_rabbit(handler, broker)
    con = broker.esperar_conexion(1)
    assert _esperar(handler.esta_conectado)

    for _ in range(3):
        _start_rabbit(handler, broker)
    time.sleep(0.3)

    assert len(broker.conexiones) == 1
    assert not con.cerrada.is_set()


def test_credenciales_rechazadas_no_martillan_al_broker(handler, broker, monkeypatch):
    monkeypatch.setattr(ph, "MAXIMO_ENTRE_INTENTOS", 30)
    broker.connack_rc = 5

    _start_rabbit(handler, broker)

    assert _esperar(handler.necesita_credenciales)
    time.sleep(0.5)
    assert len(broker.conexiones) == 1
    estado = handler.estado()
    assert estado["estado"] == "esperando"
    assert "no autorizado" in estado["ultimo_error"]
    assert handler.esta_conectado() is False

    broker.connack_rc = 0
    _start_rabbit(handler, broker, password="la-nueva")

    broker.esperar_conexion(2)
    assert _esperar(handler.esta_conectado)
    assert handler.necesita_credenciales() is False


def test_con_el_broker_caido_no_figura_conectado_y_vuelve_cuando_levanta(handler, monkeypatch):
    """El puerto está cerrado al arrancar; después aparece el broker."""
    reservado = socket.socket()
    reservado.bind(("127.0.0.1", 0))
    puerto = reservado.getsockname()[1]
    reservado.close()

    handler.configurar({"RabbitMq": {
        "host": "127.0.0.1", "mqtt_port": str(puerto), "user": "u", "password": "p"}})

    assert _esperar(lambda: handler.estado()["estado"] == "esperando")
    assert handler.esta_conectado() is False
    assert handler.estado()["ultimo_error"]

    tardio = BrokerFalso.__new__(BrokerFalso)
    tardio.connack_rc = 0
    tardio.sesion_presente = 0
    tardio.conexiones = []
    tardio._servidor = socket.socket()
    tardio._servidor.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    tardio._servidor.bind(("127.0.0.1", puerto))
    tardio._servidor.listen(8)
    threading.Thread(target=tardio._aceptar, daemon=True).start()
    try:
        tardio.esperar_conexion(1)
        assert _esperar(handler.esta_conectado)
    finally:
        handler.stop(timeout=3)
        tardio.cerrar()


def test_reconectar_abre_otra_conexion_sin_esperar(handler, broker, monkeypatch):
    monkeypatch.setattr(ph, "MINIMO_ENTRE_INTENTOS", 30)
    monkeypatch.setattr(ph, "MAXIMO_ENTRE_INTENTOS", 30)
    _start_rabbit(handler, broker)
    primera = broker.esperar_conexion(1)
    assert _esperar(handler.esta_conectado)

    handler.reconectar("cambió la red")

    broker.esperar_conexion(2, plazo=3)
    assert primera.cerrada.wait(3)


def test_stop_cierra_con_disconnect_y_vuelve_rapido(handler, broker):
    _start_rabbit(handler, broker)
    con = broker.esperar_conexion(1)

    t0 = time.monotonic()
    handler.stop(timeout=5)

    assert time.monotonic() - t0 < 2
    assert con.cerrada.wait(3)
    assert con.disconnect_limpio
    time.sleep(0.3)
    assert len(broker.conexiones) == 1, "detenido no reconecta"


def test_el_socket_de_mqtt_queda_con_keepalive_de_tcp(handler, broker, monkeypatch):
    opciones = []
    original = mqtt_compat.afinar_socket

    def afinar_y_mirar(sock, keepalive):
        original(sock, keepalive)
        opciones.append(sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE))

    monkeypatch.setattr(mqtt_compat, "afinar_socket", afinar_y_mirar)

    _start_rabbit(handler, broker)
    broker.esperar_conexion(1)

    assert opciones == [1]


# ---------------------------------------------------------------------------
# Binding AMQP: lo decide lo que el broker dice de la sesión
# ---------------------------------------------------------------------------

@pytest.fixture
def binding(handler, monkeypatch):
    """Prende el binding AMQP con un `crear_binding_amqp` que el test maneja."""
    falso = SimpleNamespace(intentos=[], fallas=0)

    def crear(host, user, password, topic, tls_cfg=None):
        falso.intentos.append((host, topic))
        if falso.fallas:
            falso.fallas -= 1
            raise OSError("puerto 5672 filtrado")

    handler.config.set("RabbitMq", {"create_amqp_binding": "true"})
    monkeypatch.setattr(consumer_mod, "crear_binding_amqp", crear)
    monkeypatch.setattr(consumer_mod.BindingsAmqp, "ESPERA_MINIMA", 0.1)
    monkeypatch.setattr(consumer_mod.BindingsAmqp, "ESPERA_MAXIMA", 0.2)
    monkeypatch.setattr(consumer_mod, "_bindings", consumer_mod.BindingsAmqp())
    return falso


def test_si_el_broker_perdio_la_sesion_el_binding_se_crea_de_nuevo(handler, broker, binding):
    """
    El equipo pasa más de un día sin conexión con el proceso vivo y el broker
    vence la sesión: borra la cola y su binding. Al volver, la suscripción crea
    la cola sin binding. Antes el equipo quedaba "conectado" sin recibir nada
    hasta reiniciarlo.
    """
    _start_rabbit(handler, broker)
    primera = broker.esperar_conexion(1)
    assert _esperar(lambda: len(binding.intentos) == 1)

    broker.sesion_presente = 1
    primera.tirar()
    segunda = broker.esperar_conexion(2)
    assert _esperar(handler.esta_conectado)
    time.sleep(0.3)
    assert len(binding.intentos) == 1, "con la sesión conservada el binding sigue ahí"

    broker.sesion_presente = 0
    segunda.tirar()
    broker.esperar_conexion(3)

    assert _esperar(lambda: len(binding.intentos) == 2)
    assert binding.intentos[-1] == ("127.0.0.1", UUID)


def test_un_binding_que_falla_se_reintenta_con_mqtt_conectado_y_se_ve_en_el_estado(
        handler, broker, binding):
    binding.fallas = 2

    _start_rabbit(handler, broker)
    broker.esperar_conexion(1)

    assert _esperar(lambda: "binding AMQP" in (handler.estado()["ultimo_error"] or ""))
    assert handler.estado()["estado"] == "conectado"
    assert _esperar(lambda: len(binding.intentos) == 3)
    assert _esperar(lambda: handler.estado()["ultimo_error"] is None)
    assert len(broker.conexiones) == 1, "el reintento no depende de que MQTT se caiga"


# ---------------------------------------------------------------------------
# Una red sin DNS no deja al equipo atado a lo que tarde el sistema
# ---------------------------------------------------------------------------

HOST_LENTO = "broker.lento.ejemplo"


@pytest.fixture
def dns(monkeypatch):
    """
    Resolución de nombres que el test puede trabar, como en un wifi con portal
    cautivo. `colgar` dice cuántas resoluciones de `HOST_LENTO` quedan
    esperando hasta `soltar.set()`; las demás contestan enseguida 127.0.0.1.
    """
    original = socket.getaddrinfo
    control = SimpleNamespace(colgar=0, trabada=threading.Event(), soltar=threading.Event(),
                              pedidas=0, lock=threading.Lock())

    def resolver(host, *args, **kwargs):
        if host != HOST_LENTO:
            return original(host, *args, **kwargs)
        with control.lock:
            control.pedidas += 1
            colgar = control.colgar > 0
            if colgar:
                control.colgar -= 1
        if colgar:
            control.trabada.set()
            control.soltar.wait(10)
        return original("127.0.0.1", *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolver)
    monkeypatch.setattr(consumer_mod, "_trabados", consumer_mod._IntentosTrabados())
    yield control
    control.soltar.set()


def _con_client_id(broker):
    """Las conexiones en las que el equipo llegó a presentarse (mandó el CONNECT)."""
    return [con for con in broker.conexiones if con.client_id]


def test_con_el_dns_colgado_el_intento_se_abandona_y_stop_no_lo_espera(
        handler, broker, dns, monkeypatch):
    monkeypatch.setattr(consumer_mod.RabbitMQConsumer, "PLAZO_PARA_ABRIR", 0.3)
    # Una pausa más larga que el intento, para verlo esperando.
    monkeypatch.setattr(ph, "MINIMO_ENTRE_INTENTOS", 5)
    monkeypatch.setattr(ph, "MAXIMO_ENTRE_INTENTOS", 5)
    dns.colgar = 100

    _start_rabbit(handler, broker, host=HOST_LENTO)

    assert dns.trabada.wait(3)
    assert handler.estado()["estado"] == "conectando"
    assert _esperar(lambda: handler.estado()["estado"] == "esperando", plazo=2)
    assert "no se pudo abrir la conexión" in handler.estado()["ultimo_error"]

    t0 = time.monotonic()
    handler.stop(timeout=5)
    assert time.monotonic() - t0 < 1.0

    dns.soltar.set()
    time.sleep(0.3)
    assert _con_client_id(broker) == [], "un intento abandonado no se presenta al broker"


def test_reconectar_con_el_dns_colgado_conecta_ya_por_la_red_nueva(
        handler, broker, dns, monkeypatch):
    """
    El equipo estaba en un wifi sin DNS y cambia de red. La resolución que
    quedó trabada en la red vieja no se espera: se abre otro intento ya, y
    cuando el viejo se destraba no se presenta ni patea al nuevo.
    """
    monkeypatch.setattr(ph, "MINIMO_ENTRE_INTENTOS", 30)
    monkeypatch.setattr(ph, "MAXIMO_ENTRE_INTENTOS", 30)
    dns.colgar = 1
    _start_rabbit(handler, broker, host=HOST_LENTO)
    assert dns.trabada.wait(3)

    handler.reconectar("cambió la red")

    assert _esperar(handler.esta_conectado, plazo=2)
    assert dns.pedidas == 2

    dns.soltar.set()
    time.sleep(0.4)
    assert len(_con_client_id(broker)) == 1
    assert handler.esta_conectado()
    assert handler.estado()["reconexiones"] == 0


def test_configurar_otra_cosa_con_el_dns_colgado_no_espera_al_intento_viejo(
        handler, broker, dns):
    dns.colgar = 1
    _start_rabbit(handler, broker, host=HOST_LENTO)
    assert dns.trabada.wait(3)

    t0 = time.monotonic()
    _start_rabbit(handler, broker)

    broker.esperar_conexion(1, plazo=2)
    assert _esperar(handler.esta_conectado, plazo=2)
    assert time.monotonic() - t0 < 2.0
