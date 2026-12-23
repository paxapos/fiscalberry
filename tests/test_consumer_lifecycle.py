# coding=utf-8
"""
Una conexión MQTT de punta a punta (`RabbitMQConsumer`). Requiere paho.

El cliente paho es falso: no hay red. Lo que se fija:
  - un corte pedido antes o durante la conexión se respeta (no se manda CONNECT);
  - "suscripto" se avisa recién con el SUBACK, no con el CONNACK;
  - `atender()` vuelve con el motivo cuando la conexión se cae o el broker la rechaza;
  - un trabajo de impresión se confirma (PUBACK) recién cuando quedó guardado, y
    si no se pudo guardar no se confirma y se corta la conexión;
  - los comandos que no son de impresión no corren en el hilo de red;
  - el binding AMQP legacy es configurable y se intenta una vez por cola.
"""

import json
import logging
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("paho")

from fiscalberry.common.rabbitmq import consumer as consumer_mod
from fiscalberry.common.rabbitmq import mqtt_compat
from fiscalberry.common.rabbitmq.consumer import BindingsAmqp, ComandosDeControl, RabbitMQConsumer


class ClienteFalso:
    """Lo que el consumer usa de paho, anotando qué le pidieron."""

    def __init__(self):
        self.conexiones = []
        self.suscripciones = []
        self.acks = []
        self.cortes = 0
        self.loop = False
        self.al_abrir_socket = None
        self.on_socket_open = None
        self._thread = None

    def username_pw_set(self, *a, **k):
        pass

    def connect(self, host, port, keepalive=60):
        if self.al_abrir_socket:
            self.al_abrir_socket()
        # paho avisa con el socket abierto y recién después manda el CONNECT.
        self.on_socket_open(self, None, SimpleNamespace(setsockopt=lambda *a: None))
        self.conexiones.append((host, port, keepalive))

    def loop_start(self):
        self.loop = True
        self._thread = threading.main_thread()

    def loop_stop(self):
        self.loop = False

    def disconnect(self):
        self.cortes += 1

    def subscribe(self, topic, qos=0):
        self.suscripciones.append((topic, qos))
        return (0, 1)

    def ack(self, mid, qos):
        self.acks.append((mid, qos))


class ComandosFalsos:
    def __init__(self):
        self.encolados = []

    def encolar(self, comando, topic):
        self.encolados.append(comando)
        return True


class BindingsFalsos:
    def __init__(self):
        self.pedidos = []

    def asegurar(self, clave, crear):
        self.pedidos.append(clave)
        return True


class SpoolerFalso:
    def __init__(self, falla=None):
        self.guardados = []
        self.falla = falla

    def enqueue(self, job_id, ticket, printer_name=None):
        if self.falla:
            raise self.falla
        self.guardados.append((job_id, printer_name))
        return True


@pytest.fixture
def cliente(monkeypatch):
    falso = ClienteFalso()
    monkeypatch.setattr(mqtt_compat, "make_client", lambda **k: falso)
    # Como paho 2.x: el PUBACK se pide a mano. Lo que cambia con 1.x se prueba
    # contra un broker en test_mqtt_contra_broker_local.py.
    monkeypatch.setattr(mqtt_compat, "tiene_ack_manual", lambda: True)
    return falso


class ConfirmadorFalso:
    """Los avisos al servidor de "este trabajo no se va a imprimir"."""

    def __init__(self):
        self.fallos = []

    def reportar_fallo(self, job_id, ticket, exc, intentos, final):
        self.fallos.append((job_id, str(exc), final))


@pytest.fixture
def spooler(monkeypatch):
    falso = SpoolerFalso()
    falso.errores = []
    falso.confirmador = ConfirmadorFalso()
    monkeypatch.setattr(consumer_mod, "get_print_spooler", lambda: falso)
    monkeypatch.setattr(consumer_mod, "publish_error",
                        lambda **k: falso.errores.append(k["error_type"]))
    monkeypatch.setattr(consumer_mod, "get_confirmador", lambda: falso.confirmador)
    monkeypatch.setattr(consumer_mod, "_sin_guardar", consumer_mod.TrabajosSinGuardar())
    return falso


def _consumer(**extra):
    opciones = {"comandos": ComandosFalsos(), "bindings": BindingsFalsos()}
    opciones.update(extra)
    return RabbitMQConsumer(
        host="localhost", port=1883, user="u", password="p",
        queue_name="uuid-test", **opciones)


def _atender_en_hilo(consumer):
    resultado = {}
    hilo = threading.Thread(
        target=lambda: resultado.setdefault("motivo", consumer.atender()), daemon=True)
    hilo.start()
    return hilo, resultado


def _esperar(condicion, plazo=3.0):
    vence = time.monotonic() + plazo
    while time.monotonic() < vence:
        if condicion():
            return True
        time.sleep(0.01)
    return False


def _mensaje(cuerpo, mid=11, qos=1):
    if not isinstance(cuerpo, bytes):
        cuerpo = json.dumps(cuerpo).encode("utf-8")
    return SimpleNamespace(payload=cuerpo, mid=mid, qos=qos)


# ---------------------------------------------------------------------------
# Ciclo de vida
# ---------------------------------------------------------------------------

def test_cortar_hace_volver_a_atender_enseguida(cliente):
    c = _consumer()
    hilo, resultado = _atender_en_hilo(c)
    assert _esperar(lambda: cliente.loop)

    t0 = time.monotonic()
    c.cortar("cambio de red")
    hilo.join(timeout=3)

    assert not hilo.is_alive()
    assert time.monotonic() - t0 < 1.0
    assert resultado["motivo"] == "cambio de red"
    assert cliente.cortes == 1 and not cliente.loop, "la conexión tiene que quedar cerrada"


def test_un_stop_pedido_antes_de_arrancar_se_respeta(cliente):
    parar = threading.Event()
    parar.set()
    c = _consumer(parar=parar)

    assert c.atender() is None

    assert cliente.conexiones == []
    assert parar.is_set(), "el consumer no puede limpiar el stop de quien lo maneja"


def test_un_stop_que_llega_mientras_conecta_no_manda_el_connect(cliente):
    """
    El hilo puede pasar segundos en DNS o en el connect TCP. Si en ese rato lo
    frenan (ya hay otro consumer con el mismo client id), no puede presentarse
    al broker: patearía al que lo reemplazó.
    """
    parar = threading.Event()
    c = _consumer(parar=parar)
    cliente.al_abrir_socket = parar.set

    assert c.atender() is None

    assert cliente.conexiones == []
    assert not cliente.loop


def test_un_corte_pedido_antes_de_atender_no_conecta(cliente):
    c = _consumer()
    c.cortar("ya no hace falta")

    assert c.atender() == "ya no hace falta"
    assert cliente.conexiones == []


def test_avisa_suscripto_recien_con_el_suback(cliente):
    avisos = []
    c = _consumer(al_suscribirse=lambda: avisos.append("suscripto"))
    hilo, _ = _atender_en_hilo(c)
    assert _esperar(lambda: cliente.loop)

    c._on_connect(cliente, None, {}, 0)
    assert cliente.suscripciones == [("uuid-test", 1)]
    assert avisos == [], "con el CONNACK solo todavía no llegan trabajos"

    c._on_subscribe(cliente, None, 1, (1,))
    assert avisos == ["suscripto"]

    c.cortar()
    hilo.join(timeout=3)


def test_connack_con_credenciales_rechazadas_termina_y_lo_informa(cliente):
    c = _consumer()
    hilo, resultado = _atender_en_hilo(c)
    assert _esperar(lambda: cliente.loop)

    c._on_connect(cliente, None, {}, 5)
    hilo.join(timeout=3)

    assert not hilo.is_alive()
    assert "no autorizado" in resultado["motivo"]
    assert c.credenciales_rechazadas is True
    assert cliente.suscripciones == []


def test_connack_rechazado_por_otro_motivo_no_culpa_a_las_credenciales(cliente):
    c = _consumer()
    hilo, resultado = _atender_en_hilo(c)
    assert _esperar(lambda: cliente.loop)

    c._on_connect(cliente, None, {}, 3)
    hilo.join(timeout=3)

    assert "broker no disponible" in resultado["motivo"]
    assert c.credenciales_rechazadas is False


def test_suscripcion_rechazada_por_el_broker_termina_la_conexion(cliente):
    avisos = []
    c = _consumer(al_suscribirse=lambda: avisos.append(1))
    hilo, resultado = _atender_en_hilo(c)
    assert _esperar(lambda: cliente.loop)

    c._on_subscribe(cliente, None, 1, (0x80,))
    hilo.join(timeout=3)

    assert "suscripción" in resultado["motivo"]
    assert avisos == []


def test_una_desconexion_termina_atender_con_el_motivo(cliente):
    c = _consumer()
    hilo, resultado = _atender_en_hilo(c)
    assert _esperar(lambda: cliente.loop)

    c._on_disconnect(cliente, None, 7)
    hilo.join(timeout=3)

    assert not hilo.is_alive()
    assert "se cortó la conexión" in resultado["motivo"]


def test_un_error_al_conectar_vuelve_como_motivo(cliente):
    def sin_red():
        raise ConnectionRefusedError(111, "Connection refused")

    cliente.al_abrir_socket = sin_red

    motivo = _consumer().atender()

    assert "ConnectionRefusedError" in motivo
    assert cliente.cortes == 1, "el cliente a medio abrir se cierra igual"


def test_si_el_broker_no_confirma_la_suscripcion_a_tiempo_corta(cliente, monkeypatch):
    monkeypatch.setattr(RabbitMQConsumer, "ESPERA_DE_SUSCRIPCION", 0.2)

    motivo = _consumer().atender()

    assert "suscripción a tiempo" in motivo


def test_si_el_hilo_de_red_de_paho_muere_se_nota(cliente, monkeypatch):
    """Una conexión abierta que nadie atiende se vería "conectada" para siempre."""
    monkeypatch.setattr(RabbitMQConsumer, "REVISION_DEL_HILO_DE_RED", 0.1)
    monkeypatch.setattr(mqtt_compat, "loop_vivo", lambda client: False)
    c = _consumer()
    c._suscripto = True

    motivo = c.atender()

    assert "hilo de red" in motivo


def test_el_socket_se_afina_al_abrirlo(cliente, monkeypatch):
    afinados = []
    monkeypatch.setattr(mqtt_compat, "afinar_socket",
                        lambda sock, keepalive: afinados.append(keepalive))
    c = _consumer()
    hilo, _ = _atender_en_hilo(c)
    assert _esperar(lambda: cliente.loop)
    c.cortar()
    hilo.join(timeout=3)

    assert afinados == [RabbitMQConsumer.KEEPALIVE_SECONDS]
    assert cliente.conexiones == [("localhost", 1883, 30)]


def test_una_excepcion_en_un_callback_no_mata_el_hilo_de_red(cliente):
    def explota():
        raise RuntimeError("bug en el aviso")

    c = _consumer(al_suscribirse=explota)
    hilo, resultado = _atender_en_hilo(c)
    assert _esperar(lambda: cliente.loop)

    c._on_subscribe(cliente, None, 1, (1,))   # no tiene que lanzar
    hilo.join(timeout=3)

    assert "error interno" in resultado["motivo"]


# ---------------------------------------------------------------------------
# Mensajes: guardar y recién después confirmar
# ---------------------------------------------------------------------------

def test_un_trabajo_se_confirma_despues_de_guardarlo(cliente, spooler):
    recibidos = []
    c = _consumer(al_recibir=lambda: recibidos.append(1))

    c._on_message(cliente, None, _mensaje({"printerName": "cocina", "jobId": "j-1"}))

    assert spooler.guardados == [("j-1", "cocina")]
    assert cliente.acks == [(11, 1)]
    assert recibidos == [1]


def test_si_no_se_pudo_guardar_no_se_confirma_y_se_corta_la_conexion(cliente, spooler):
    """Disco lleno o base rota: confirmar igual sería perder el ticket en silencio."""
    spooler.falla = OSError("database or disk is full")
    c = _consumer()
    hilo, resultado = _atender_en_hilo(c)
    assert _esperar(lambda: cliente.loop)

    c._on_message(cliente, None, _mensaje({"printerName": "cocina", "jobId": "j-1"}))
    hilo.join(timeout=3)

    assert cliente.acks == []
    assert cliente.cortes >= 1
    assert not hilo.is_alive()
    assert "no se pudo guardar" in resultado["motivo"]


def test_si_no_se_puede_abrir_el_spooler_tampoco_se_confirma(cliente, monkeypatch):
    def spooler_roto():
        raise RuntimeError("database disk image is malformed")

    monkeypatch.setattr(consumer_mod, "get_print_spooler", spooler_roto)
    monkeypatch.setattr(consumer_mod, "publish_error", lambda **k: None)
    c = _consumer()

    c._on_message(cliente, None, _mensaje({"printerName": "cocina"}))

    assert cliente.acks == []
    assert cliente.cortes == 1


def test_un_comando_que_no_es_de_impresion_no_corre_en_el_hilo_de_red(cliente, spooler, monkeypatch):
    def no_deberia_correr(*a, **k):
        raise AssertionError("el comando corrió dentro del callback de paho")

    monkeypatch.setattr(consumer_mod.ComandosHandler, "send_command", no_deberia_correr)
    comandos = ComandosFalsos()
    c = _consumer(comandos=comandos)

    c._on_message(cliente, None, _mensaje({"getStatus": {}}))

    assert comandos.encolados == [{"getStatus": {}}]
    assert cliente.acks == [(11, 1)]
    assert spooler.guardados == []


def test_un_mensaje_que_no_es_json_se_confirma_y_se_descarta(cliente, spooler):
    comandos = ComandosFalsos()
    c = _consumer(comandos=comandos)

    c._on_message(cliente, None, _mensaje(b"\xff esto no es json"))

    assert cliente.acks == [(11, 1)], "reentregarlo no lo va a arreglar"
    assert comandos.encolados == [] and spooler.guardados == []


def test_un_json_con_demasiados_niveles_tambien_se_descarta(cliente, spooler):
    """No es un ValueError: sin atajarlo cortaba la conexión y el broker lo reentregaba siempre."""
    c = _consumer()

    c._on_message(cliente, None, _mensaje(b"[" * 200000))

    assert cliente.acks == [(11, 1)]
    assert cliente.cortes == 0


def test_un_ticket_con_saltos_de_linea_crudos_tambien_se_guarda(cliente, spooler):
    """El backend manda textos con \\n sin escapar; el parseo estricto lo rechazaba."""
    cuerpo = b'{"printerName": "cocina", "jobId": "j-2", "texto": "linea 1\nlinea 2"}'

    _consumer()._on_message(cliente, None, _mensaje(cuerpo))

    assert spooler.guardados == [("j-2", "cocina")]
    assert cliente.acks == [(11, 1)]


def test_el_log_no_muestra_el_contenido_del_ticket_ni_la_password(cliente, spooler, caplog):
    c = RabbitMQConsumer(
        host="localhost", port=1883, user="usuario", password="CLAVE-DEL-BROKER",
        queue_name="uuid-test", comandos=ComandosFalsos(), bindings=BindingsFalsos())
    with caplog.at_level(logging.DEBUG):
        hilo, _ = _atender_en_hilo(c)
        assert _esperar(lambda: cliente.loop)
        c._on_connect(cliente, None, {}, 0)
        c._on_subscribe(cliente, None, 1, (1,))
        c._on_message(cliente, None, _mensaje(
            {"printerName": "cocina", "jobId": "j-3", "texto": "DATO-DEL-CLIENTE"}))
        c.cortar()
        hilo.join(timeout=3)

    texto = "\n".join(r.getMessage() for r in caplog.records)
    assert "Mensaje MQTT recibido" in texto
    assert "DATO-DEL-CLIENTE" not in texto
    assert "CLAVE-DEL-BROKER" not in texto


# ---------------------------------------------------------------------------
# Un trabajo que no se puede guardar no frena a los que vienen detrás
# ---------------------------------------------------------------------------

def test_tras_fallar_un_guardado_lo_que_llega_detras_no_se_guarda_ni_se_confirma(cliente, spooler):
    """
    El corte tarda en salir y paho alcanza a entregar un mensaje más. Guardarlo
    lo adelantaría al que falló, y sin confirmar se imprimiría de nuevo en cada
    reconexión: el broker reentrega los dos, en orden.
    """
    spooler.falla = OSError("database is locked")
    c = _consumer()
    c._on_message(cliente, None, _mensaje({"printerName": "cocina", "jobId": "A"}, mid=1))
    spooler.falla = None

    c._on_message(cliente, None, _mensaje({"printerName": "cocina", "jobId": "B"}, mid=2))
    c._on_message(cliente, None, _mensaje({"getStatus": {}}, mid=3))

    assert spooler.guardados == []
    assert cliente.acks == []
    assert c._comandos.encolados == []


def test_un_trabajo_con_medio_emoji_se_guarda_con_el_caracter_reemplazado(cliente, spooler):
    """
    Un texto cortado por la mitad de un emoji no se puede escribir en la base.
    Antes fallaba siempre, el broker lo reentregaba primero en cada reconexión
    y el equipo no imprimía nada más.
    """
    cuerpo = b'{"printerName": "cocina", "jobId": "j-9", "obs": "sin cebolla \\ud83d"}'
    guardado = {}
    spooler.enqueue = lambda job_id, ticket, printer_name=None: guardado.update(ticket)

    _consumer()._on_message(cliente, None, _mensaje(cuerpo))

    assert guardado["obs"] == "sin cebolla ?"
    json.dumps(guardado, ensure_ascii=False).encode("utf-8")
    assert cliente.acks == [(11, 1)]


def test_un_trabajo_sin_job_id_y_con_medio_emoji_tambien_se_guarda(cliente, spooler):
    cuerpo = b'{"printerName": "cocina", "obs": "sin cebolla \\ud83d"}'

    _consumer()._on_message(cliente, None, _mensaje(cuerpo))

    assert len(spooler.guardados) == 1
    assert cliente.acks == [(11, 1)]


@pytest.mark.parametrize("impresora", [["cocina"], {"n": "cocina"}, 7, True])
def test_un_trabajo_con_una_impresora_que_no_es_texto_se_descarta_y_se_confirma(
        cliente, spooler, impresora):
    """Reentregarlo no lo arregla: se avisa, se confirma y se sigue con el resto."""
    c = _consumer()
    hilo, _ = _atender_en_hilo(c)
    assert _esperar(lambda: cliente.loop)

    c._on_message(cliente, None, _mensaje({"printerName": impresora, "jobId": "j-malo"}, mid=1))
    c._on_message(cliente, None, _mensaje({"printerName": "cocina", "jobId": "j-bueno"}, mid=2))

    assert spooler.guardados == [("j-bueno", "cocina")]
    assert cliente.acks == [(1, 1), (2, 1)]
    assert spooler.errores == ["INVALID_PRINT_JOB"]
    assert [(f[0], f[2]) for f in spooler.confirmador.fallos] == [("j-malo", True)], \
        "el servidor tiene que saber que ese trabajo no se va a imprimir"
    assert cliente.cortes == 0, "la conexión no se recicla por un trabajo mal armado"
    c.cortar()
    hilo.join(timeout=3)


def test_con_el_spooler_de_verdad_ningun_contenido_deja_el_trabajo_sin_confirmar(
        cliente, monkeypatch, tmp_path):
    """Los tres contenidos que hacían fallar el guardado para siempre."""
    from fiscalberry.common.print_spooler import DurablePrintSpooler

    real = DurablePrintSpooler(lambda ticket: None, db_path=str(tmp_path / "spool.db"))
    monkeypatch.setattr(consumer_mod, "get_print_spooler", lambda: real)
    monkeypatch.setattr(consumer_mod, "publish_error", lambda **k: None)
    monkeypatch.setattr(consumer_mod, "get_confirmador", lambda: ConfirmadorFalso())
    c = _consumer()
    cuerpos = [
        b'{"printerName":"cocina","jobId":"S","obs":"sin cebolla \\ud83d"}',
        b'{"printerName":"cocina","obs":"sin cebolla \\ud83d"}',
        b'{"printerName":{"n":"cocina"},"jobId":"X"}',
        b'{"printerName":"cocina","jobId":{"a":1}}',
    ]
    try:
        for mid, cuerpo in enumerate(cuerpos, start=1):
            c._on_message(cliente, None, _mensaje(cuerpo, mid=mid))
    finally:
        real.stop()

    assert cliente.acks == [(1, 1), (2, 1), (3, 1), (4, 1)]
    assert cliente.cortes == 0


def test_una_falla_de_disco_nunca_descarta_el_trabajo(cliente, spooler):
    """Disco lleno por horas: el ticket sigue en el broker, no se pierde."""
    spooler.falla = sqlite3.OperationalError("database or disk is full")

    for _ in range(consumer_mod.TrabajosSinGuardar.MAXIMO * 3):
        _consumer()._on_message(cliente, None, _mensaje({"printerName": "cocina", "jobId": "j-1"}))

    assert cliente.acks == []
    assert spooler.confirmador.fallos == []


def test_si_no_se_puede_abrir_el_spooler_nunca_se_descarta_el_trabajo(cliente, spooler, monkeypatch):
    def spooler_roto():
        raise RuntimeError("no se pudo abrir la base")

    monkeypatch.setattr(consumer_mod, "get_print_spooler", spooler_roto)

    for _ in range(consumer_mod.TrabajosSinGuardar.MAXIMO * 3):
        _consumer()._on_message(cliente, None, _mensaje({"printerName": "cocina", "jobId": "j-1"}))

    assert cliente.acks == []


def test_el_mismo_trabajo_que_falla_siempre_por_algo_que_no_es_el_disco_se_aparta(cliente, spooler):
    """
    Red de seguridad: un contenido que rompe el guardado de una forma no
    prevista volvería primero en cada reconexión y frenaría toda la impresión.
    """
    spooler.falla = TypeError("contenido que el spooler no sabe guardar")
    maximo = consumer_mod.TrabajosSinGuardar.MAXIMO

    for _ in range(maximo - 1):
        _consumer()._on_message(cliente, None, _mensaje({"printerName": "cocina", "jobId": "j-1"}))
    assert cliente.acks == [], "los primeros fallos dejan que el broker lo reentregue"

    _consumer()._on_message(cliente, None, _mensaje({"printerName": "cocina", "jobId": "j-1"}))

    assert cliente.acks == [(11, 1)]
    assert spooler.errores[-1] == "PRINT_JOB_DISCARDED"
    assert [(f[0], f[2]) for f in spooler.confirmador.fallos] == [("j-1", True)]


def test_la_cuenta_de_fallos_es_del_mismo_trabajo_y_seguidos(cliente, spooler):
    spooler.falla = TypeError("boom")
    maximo = consumer_mod.TrabajosSinGuardar.MAXIMO

    for n in range(maximo * 2):
        # Alternan dos trabajos: ninguno llega a fallar `maximo` veces seguidas.
        _consumer()._on_message(
            cliente, None, _mensaje({"printerName": "cocina", "jobId": f"j-{n % 2}"}))

    assert cliente.acks == []


# ---------------------------------------------------------------------------
# Comandos de control
# ---------------------------------------------------------------------------

def test_los_comandos_se_ejecutan_en_orden_en_su_propio_hilo(monkeypatch):
    ejecutados = []
    hilos = set()

    def send_command(self, comando):
        ejecutados.append(comando["n"])
        hilos.add(threading.current_thread().name)
        return {"rta": "ok"}

    monkeypatch.setattr(consumer_mod.ComandosHandler, "__init__", lambda self: None)
    monkeypatch.setattr(consumer_mod.ComandosHandler, "send_command", send_command)
    comandos = ComandosDeControl()

    for n in range(5):
        assert comandos.encolar({"n": n}, "uuid-test")

    assert _esperar(lambda: len(ejecutados) == 5)
    assert ejecutados == [0, 1, 2, 3, 4]
    assert hilos == {"mqtt-comandos"}


def test_con_la_cola_de_comandos_llena_se_descarta_sin_bloquear(monkeypatch):
    soltar = threading.Event()
    ejecutados = []

    def send_command(self, comando):
        soltar.wait(5)
        ejecutados.append(comando["n"])
        return {}

    monkeypatch.setattr(consumer_mod.ComandosHandler, "__init__", lambda self: None)
    monkeypatch.setattr(consumer_mod.ComandosHandler, "send_command", send_command)
    monkeypatch.setattr(ComandosDeControl, "MAXIMO_EN_ESPERA", 2)
    comandos = ComandosDeControl()
    try:
        aceptados = [comandos.encolar({"n": n}, "t") for n in range(6)]
    finally:
        soltar.set()

    assert aceptados[0] is True
    assert aceptados[-1] is False
    # Los aceptados se ejecutan todos, y el hilo no sigue trabajando después del test.
    assert _esperar(lambda: len(ejecutados) == aceptados.count(True))


def test_un_comando_que_falla_no_frena_a_los_siguientes(monkeypatch):
    ejecutados = []
    errores = []

    def send_command(self, comando):
        if comando["n"] == 0:
            raise RuntimeError("boom")
        ejecutados.append(comando["n"])
        return {"err": "no se pudo"} if comando["n"] == 1 else {"rta": "ok"}

    monkeypatch.setattr(consumer_mod.ComandosHandler, "__init__", lambda self: None)
    monkeypatch.setattr(consumer_mod.ComandosHandler, "send_command", send_command)
    monkeypatch.setattr(consumer_mod, "publish_error",
                        lambda **k: errores.append(k["error_type"]))
    comandos = ComandosDeControl()

    for n in range(3):
        comandos.ejecutar({"n": n}, "uuid-test")

    assert ejecutados == [1, 2]
    assert errores == ["PROCESSING_ERROR", "COMMAND_EXECUTION_ERROR"]


# ---------------------------------------------------------------------------
# Binding AMQP legacy
# ---------------------------------------------------------------------------

def test_amqp_binding_enabled_reads_config(monkeypatch):
    c = _consumer()
    monkeypatch.setattr(c._configberry, "get", lambda s, k, fallback=None: "false")
    assert c._amqp_binding_enabled() is False
    monkeypatch.setattr(c._configberry, "get", lambda s, k, fallback=None: "true")
    assert c._amqp_binding_enabled() is True


def test_on_subscribe_no_pide_binding_si_esta_deshabilitado(monkeypatch):
    bindings = BindingsFalsos()
    c = _consumer(bindings=bindings)
    monkeypatch.setattr(c, "_amqp_binding_enabled", lambda: False)

    c._on_subscribe(None, None, 1, (1,))

    assert bindings.pedidos == []


def test_on_subscribe_pide_el_binding_de_la_cola_del_equipo(monkeypatch):
    bindings = BindingsFalsos()
    c = _consumer(bindings=bindings)
    monkeypatch.setattr(c, "_amqp_binding_enabled", lambda: True)

    c._on_subscribe(None, None, 1, (1,))

    assert bindings.pedidos == [("localhost", "uuid-test")]


def test_el_binding_se_crea_una_sola_vez_por_cola_aunque_se_resuscriba():
    creados = []
    listo = threading.Event()

    def crear():
        creados.append(threading.current_thread().name)
        listo.set()
        return True

    bindings = BindingsAmqp()
    assert bindings.asegurar(("broker", "uuid-1"), crear) is True
    assert listo.wait(3)
    assert _esperar(lambda: ("broker", "uuid-1") in bindings._hechos)

    for _ in range(5):
        assert bindings.asegurar(("broker", "uuid-1"), crear) is False

    assert creados == ["amqp-binding"], "tiene que correr una vez y fuera del hilo de red"


def test_otra_cola_tiene_su_propio_binding():
    creados = []
    bindings = BindingsAmqp()

    bindings.asegurar(("broker", "uuid-1"), lambda: creados.append(1) or True)
    bindings.asegurar(("broker", "uuid-2"), lambda: creados.append(2) or True)

    assert _esperar(lambda: sorted(creados) == [1, 2])


def test_un_binding_que_fallo_no_se_reintenta_en_cada_resuscripcion(monkeypatch):
    intentos = []

    def crear():
        intentos.append(1)
        raise OSError("puerto 5672 filtrado")

    bindings = BindingsAmqp()
    bindings.asegurar(("broker", "uuid-1"), crear)
    assert _esperar(lambda: ("broker", "uuid-1") in bindings._fallo_en)

    assert bindings.asegurar(("broker", "uuid-1"), crear) is False
    assert len(intentos) == 1

    # Pasado el plazo sí: una cola nueva sin binding no recibe nada.
    monkeypatch.setattr(BindingsAmqp, "REINTENTAR_TRAS", 0)
    assert bindings.asegurar(("broker", "uuid-1"), crear) is True
    assert _esperar(lambda: len(intentos) == 2)


def test_mientras_el_binding_esta_en_curso_no_se_lanza_otro():
    soltar = threading.Event()
    intentos = []

    def crear():
        intentos.append(1)
        soltar.wait(5)
        return True

    bindings = BindingsAmqp()
    try:
        assert bindings.asegurar(("broker", "uuid-1"), crear) is True
        assert _esperar(lambda: intentos)
        assert bindings.asegurar(("broker", "uuid-1"), crear) is False
    finally:
        soltar.set()
    assert len(intentos) == 1


def test_el_binding_va_por_tls_cuando_mqtt_va_por_tls(monkeypatch):
    """Con MQTT en TLS, mandar usuario y contraseña en claro por AMQP lo anula."""
    pika = pytest.importorskip("pika")
    pedidos = []

    class ConexionFalsa:
        def __init__(self, parametros):
            pedidos.append(parametros)

        def channel(self):
            return SimpleNamespace(queue_bind=lambda **k: None)

        def close(self):
            pass

    monkeypatch.setattr(pika, "BlockingConnection", ConexionFalsa)

    assert consumer_mod.crear_binding_amqp("broker.ejemplo.com", "u", "p", "uuid-1", None)
    assert consumer_mod.crear_binding_amqp(
        "broker.ejemplo.com", "u", "p", "uuid-1", {"use_tls": True})

    sin_tls, con_tls = pedidos
    assert sin_tls.port == 5672 and sin_tls.ssl_options is None
    assert con_tls.port == 5671 and con_tls.ssl_options is not None
