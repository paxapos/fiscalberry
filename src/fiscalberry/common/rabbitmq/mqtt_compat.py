# coding=utf-8
"""
Helpers de compatibilidad MQTT para Fiscalberry.

Centraliza:
  - Creación de `mqtt.Client` compatible con paho-mqtt 1.x y 2.x (Fase 9).
    En 2.x se fuerza `callback_api_version=VERSION1` para conservar las firmas de
    callbacks v1 que usa el resto del código, evitando una reescritura riesgosa.
  - Interpretación del "reason code" de conexión en ambas versiones.
  - Un solo cliente vivo por client id dentro del proceso (core#473).
  - Confirmación manual de mensajes (PUBACK), con lo que cambia entre 1.x y 2.x.
  - Opciones del socket para notar rápido un enlace muerto, y apertura y cierre
    acotados (`Apertura`, `frenar`).
  - Lectura de configuración TLS local y aplicación de `tls_set()` (Fase 5).

Todo es opt-in y retrocompatible: sin configuración TLS (ni en config.ini ni
informada por el servidor en start_rabbit), el comportamiento es el mismo de
siempre (MQTT sin TLS en 1883).
"""

import inspect
import socket
import ssl
import sys
import threading
import weakref

import paho.mqtt.client as mqtt

from fiscalberry.common.fiscalberry_logger import getLogger

logger = getLogger()

try:  # paho-mqtt >= 2.0
    from paho.mqtt.enums import CallbackAPIVersion
    _HAS_CALLBACK_API_VERSION = True
except Exception:  # paho-mqtt 1.x
    CallbackAPIVersion = None
    _HAS_CALLBACK_API_VERSION = False


def has_v2():
    """True si la versión instalada de paho expone la API de callbacks v2."""
    return _HAS_CALLBACK_API_VERSION


# Último cliente creado por client id en este proceso. Dos clientes vivos con el
# mismo id se patean mutuamente en el broker ("duplicate id"): el que entra
# desconecta al otro, y cada uno vuelve a entrar en su próximo intento (core#473).
_clientes_por_id = weakref.WeakValueDictionary()
_clientes_lock = threading.Lock()


def _esta_vivo(client):
    hilo = getattr(client, "_thread", None)
    return (hilo is not None and hilo.is_alive()) or client.socket() is not None


# Cuánto se espera a que el hilo de red de paho termine al cerrar un cliente.
ESPERA_DE_CIERRE = 3.0


def frenar(client, espera=ESPERA_DE_CIERRE):
    """Desconecta el cliente y frena su hilo de red sin esperarlo para siempre.

    `loop_stop()` de paho hace un join sin plazo: si el hilo de red quedó
    trabado, quien cierra se cuelga con él. Acá el join corre en un hilo aparte
    y se espera como mucho `espera` segundos. Devuelve True si el hilo terminó.
    """
    def _cerrar():
        try:
            client.disconnect()
        except Exception:
            pass
        try:
            client.loop_stop()
        except Exception:
            pass

    cierre = threading.Thread(target=_cerrar, name="mqtt-cierre", daemon=True)
    cierre.start()
    cierre.join(espera)
    return not cierre.is_alive()


class _Abandonada(Exception):
    """Dejaron de esperar esta apertura: no hay que mandar el CONNECT."""


class AperturaVencida(TimeoutError):
    """La conexión no abrió en el plazo y el intento quedó abandonado.

    `apertura` es ese intento: se cierra solo, y con `trabada()` se puede saber
    si el sistema ya lo soltó.
    """

    def __init__(self, plazo, apertura):
        super().__init__(f"no se pudo abrir la conexión en {plazo:g} s")
        self.apertura = apertura


class Apertura:
    """`client.connect()` en un hilo aparte, para poder dejar de esperarlo.

    `connect` de paho resuelve el nombre, abre el socket y negocia TLS sin
    devolver el control, y la resolución de DNS no tiene plazo ni forma de
    cortarla: con una red sin DNS, quien conecta queda trabado lo que tarde el
    sistema. Acá quien espera puede `abandonar()`. El intento abandonado sigue
    hasta que el sistema lo suelta, no manda el CONNECT (con el mismo client id
    patearía al cliente que lo reemplazó) y cierra lo que haya abierto.

    `al_terminar(error)` corre en el hilo de la apertura cuando `connect` volvió
    y nadie abandonó: `error` es None si la conexión quedó abierta (falta
    `loop_start()`) o la excepción de `connect`. Desde ahí el cliente es de
    quien pidió la apertura, que es quien lo cierra.
    """

    def __init__(self, client, host, port, keepalive, al_terminar):
        self._client = client
        self._al_terminar = al_terminar
        self._lock = threading.Lock()
        self._termino = False
        self._abandonada = False
        self._avisar_socket_abierto = client.on_socket_open
        client.on_socket_open = self._al_abrir_el_socket
        self._hilo = threading.Thread(
            target=self._abrir, args=(host, port, keepalive), name="mqtt-apertura", daemon=True)
        self._hilo.start()

    def abandonar(self):
        """Deja de esperar la apertura.

        Devuelve True si seguía en curso: el intento se cierra solo y a
        `al_terminar` no se lo llama. False si ya había terminado (y
        `al_terminar` ya corrió): el cliente es de quien llama.
        """
        with self._lock:
            if self._termino:
                return False
            self._abandonada = True
            return True

    def trabada(self):
        """True mientras un intento abandonado sigue sin que el sistema lo suelte."""
        return self._abandonada and self._hilo.is_alive()

    def _al_abrir_el_socket(self, client, userdata, sock):
        # paho llama acá con el socket ya abierto y ANTES de mandar el CONNECT.
        if self._abandonada:
            raise _Abandonada()
        if self._avisar_socket_abierto is not None:
            self._avisar_socket_abierto(client, userdata, sock)

    def _abrir(self, host, port, keepalive):
        error = None
        try:
            self._client.connect(host, port, keepalive=keepalive)
        except Exception as e:
            error = e
        with self._lock:
            self._termino = True
            abandonada = self._abandonada
            if not abandonada:
                try:
                    self._al_terminar(error)
                except Exception:
                    logger.exception("MQTT: error atendiendo el fin de la apertura")
        if abandonada:
            frenar(self._client)


def conectar_con_plazo(client, host, port, keepalive, plazo):
    """`client.connect()` que no espera más de `plazo` segundos.

    Lanza lo que lance `connect`; ahí cerrar el cliente es de quien llama. Si
    vence el plazo lanza `AperturaVencida` y el intento queda abandonado: se
    cierra solo y quien llama no tiene que tocar más ese cliente.
    """
    termino = threading.Event()
    resultado = []

    def al_terminar(error):
        resultado.append(error)
        termino.set()

    apertura = Apertura(client, host, port, keepalive, al_terminar)
    if not termino.wait(plazo) and apertura.abandonar():
        raise AperturaVencida(plazo, apertura)
    if resultado[0] is not None:
        raise resultado[0]


def loop_vivo(client):
    """True mientras el hilo de red de paho (el de `loop_start()`) sigue corriendo."""
    hilo = getattr(client, "_thread", None)
    return hilo is not None and hilo.is_alive()


_TIENE_ACK_MANUAL = "manual_ack" in inspect.signature(mqtt.Client.__init__).parameters


def tiene_ack_manual():
    """True si el paho instalado deja confirmar los mensajes a mano (2.0 en adelante)."""
    return _TIENE_ACK_MANUAL


def make_client(client_id, clean_session=True, protocol=None,
                reconnect_on_failure=False, manual_ack=False):
    """Crea un `mqtt.Client` compatible con paho 1.x y 2.x.

    En 2.x se pasa `callback_api_version=CallbackAPIVersion.VERSION1` para mantener
    las firmas de callbacks v1 (on_connect(client, userdata, flags, rc), etc.).

    `reconnect_on_failure` va apagado salvo pedido: el reintento de paho duerme
    con `time.sleep` y nadie lo puede adelantar, así que quien quiere reconectar
    apenas vuelve la red tiene que manejar los reintentos por su cuenta.

    `manual_ack` pide confirmar cada mensaje a mano (ver `confirmar`). paho 1.x
    no lo tiene: ahí se ignora y la confirmación sale sola cuando vuelve
    `on_message`.

    Si en este proceso ya hay un cliente vivo con el mismo `client_id`, lo frena
    antes de crear el nuevo: dos clientes con el mismo id nunca conviven bien.
    """
    protocol = protocol if protocol is not None else mqtt.MQTTv311
    opciones = {
        "client_id": client_id,
        "clean_session": clean_session,
        "protocol": protocol,
        "reconnect_on_failure": reconnect_on_failure,
    }
    if _HAS_CALLBACK_API_VERSION:
        opciones["callback_api_version"] = CallbackAPIVersion.VERSION1
    if manual_ack and tiene_ack_manual():
        opciones["manual_ack"] = True
    with _clientes_lock:
        previo = _clientes_por_id.get(client_id)
        if previo is not None and _esta_vivo(previo):
            logger.warning(
                "MQTT: ya había un cliente vivo con id '%s' en este proceso; se lo "
                "frena para que no se pateen en el broker (bug: no se cerró el anterior)",
                client_id)
            frenar(previo)
        client = mqtt.Client(**opciones)
        _clientes_por_id[client_id] = client
        return client


def confirmar(client, msg):
    """Manda el PUBACK de `msg`. Llamar recién cuando el mensaje quedó a salvo.

    Solo hace falta con un cliente creado con `manual_ack=True` en paho 2.x. En
    1.x no hay nada que llamar: paho confirma solo al volver de `on_message`.
    """
    if tiene_ack_manual():
        client.ack(msg.mid, msg.qos)


def dejar_sin_confirmar(client):
    """El mensaje en curso no se pudo guardar: que el broker lo vuelva a entregar.

    Llamar desde `on_message`, antes de volver. Corta la conexión, y un QoS 1
    sin confirmar se reentrega al reconectar (sesión persistente).

    En paho 1.x cortar es además la única forma de no confirmar: no hay ack
    manual y el PUBACK se encola apenas vuelve el callback. Como el DISCONNECT
    se encola antes y paho cierra el socket al mandarlo, ese PUBACK no sale
    nunca. En 2.x alcanza con no llamar a `confirmar`.

    El corte no es inmediato: antes de mandar el DISCONNECT paho puede entregar
    a `on_message` lo que ya había leído del socket. Quien llama tiene que
    dejar pasar esos mensajes sin guardarlos ni confirmarlos (en 1.x su PUBACK
    queda encolado detrás del DISCONNECT y tampoco sale).
    """
    try:
        client.disconnect()
    except Exception as e:
        logger.debug("MQTT: no se pudo cortar la conexión tras no confirmar: %s", e)


def sesion_presente(flags):
    """True si el CONNACK dice que el broker conservaba la sesión de este cliente
    (y con ella su cola y lo que quedó sin entregar).

    `flags` es lo que paho le pasa a `on_connect`: un dict con la API de
    callbacks v1, un objeto con la v2. Si no se puede saber, False.
    """
    if isinstance(flags, dict):
        return bool(flags.get("session present"))
    return bool(getattr(flags, "session_present", False))


# Códigos de CONNACK de MQTT 3.1.1.
_RECHAZOS_DE_CONNACK = {
    1: "versión de protocolo no aceptada",
    2: "identificador de cliente rechazado",
    3: "broker no disponible",
    4: "usuario o contraseña incorrectos",
    5: "no autorizado",
}
_RECHAZOS_POR_CREDENCIALES = (4, 5)


def _rc_como_entero(rc):
    try:
        return int(getattr(rc, "value", rc))
    except (TypeError, ValueError):
        return None


def es_rechazo_de_credenciales(rc):
    """True si el CONNACK dice que el problema son el usuario, la contraseña o los permisos."""
    return _rc_como_entero(rc) in _RECHAZOS_POR_CREDENCIALES


def describir_rechazo(rc):
    """Texto corto para el log y el estado de un CONNACK que no fue éxito."""
    codigo = _rc_como_entero(rc)
    return _RECHAZOS_DE_CONNACK.get(codigo, f"código {rc}")


def fijar_timeout_de_conexion(client, segundos):
    """Plazo del connect TCP (por cada dirección que resuelve el host) y del handshake TLS.

    paho 1.x no lo deja configurar: queda en sus 5 s por dirección.
    """
    if isinstance(getattr(type(client), "connect_timeout", None), property):
        client.connect_timeout = segundos


# Linux y Android: número de la opción cuando el módulo `socket` no la trae.
_TCP_USER_TIMEOUT = getattr(
    socket, "TCP_USER_TIMEOUT",
    18 if sys.platform.startswith(("linux", "android")) else None)
# Tope de datos sin acuse antes de que el sistema dé el socket por muerto.
_SEGUNDOS_SIN_ACUSE = 20


def afinar_socket(sock, keepalive):
    """Hace que el sistema note solo un enlace que murió sin avisar.

    Sin esto, un cambio de wifi o un router que deja de rutear se descubre
    recién cuando vence el ping de MQTT: entre uno y dos `keepalive`. Con
    keepalive de TCP a mitad de ese tiempo y un tope de datos sin acuse, el
    socket da error (y se reconecta) en más o menos un `keepalive`.

    Cada opción se pone por separado: no todas existen en todos los sistemas.
    """
    quieto = max(5, int(keepalive) // 2)
    opciones = [
        (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1),
        (socket.IPPROTO_TCP, getattr(socket, "TCP_KEEPIDLE",
                                     getattr(socket, "TCP_KEEPALIVE", None)), quieto),
        (socket.IPPROTO_TCP, getattr(socket, "TCP_KEEPINTVL", None), 5),
        (socket.IPPROTO_TCP, getattr(socket, "TCP_KEEPCNT", None), 3),
        (socket.IPPROTO_TCP, _TCP_USER_TIMEOUT, _SEGUNDOS_SIN_ACUSE * 1000),
    ]
    for nivel, opcion, valor in opciones:
        if opcion is None:
            continue
        try:
            sock.setsockopt(nivel, opcion, valor)
        except (OSError, AttributeError) as e:
            logger.debug("MQTT: el socket no aceptó la opción %s: %s", opcion, e)


def rc_is_success(rc):
    """True si el reason code/rc de conexión indica éxito.

    - paho 1.x: `rc` es int (0 == éxito).
    - paho 2.x: `rc` es un ReasonCode (tiene `.is_failure`).
    """
    if hasattr(rc, "is_failure"):
        return not rc.is_failure
    try:
        return int(rc) == 0
    except (TypeError, ValueError):
        return rc == 0


def _truthy(value):
    return str(value).strip().lower() in ("true", "1", "yes", "on")


def read_mqtt_tls_config(configberry, section="RabbitMq", servidor=None):
    """Lee la configuración TLS local desde Configberry.

    Claves soportadas en la sección (por defecto [RabbitMq]):
      - use_tls      = true/false      (default false)
      - port         = 8883 / 1883     (default 8883 si TLS, 1883 si no)
      - ca_cert      = /ruta/ca.pem    (opcional)
      - tls_insecure = true/false      (default false; solo pruebas locales)

    `servidor` es lo que informó el servidor en start_rabbit (las credenciales
    activas del process_handler): su `use_tls` prende TLS aunque config.ini no
    lo pida (nunca lo apaga) y `ca_data` es la CA en PEM que mandó.

    Devuelve un dict normalizado:
    {use_tls, port(int), ca_cert(str|None), ca_data(str|None), tls_insecure}.
    """
    servidor = servidor or {}
    use_tls = (_truthy(configberry.get(section, "use_tls", fallback="false"))
               or _truthy(servidor.get("use_tls")))

    port = configberry.get(section, "port", fallback=None)
    if not port or not str(port).strip():
        port = "8883" if use_tls else "1883"

    ca = configberry.get(section, "ca_cert", fallback="") or ""
    ca = ca.strip() or None

    tls_insecure = _truthy(configberry.get(section, "tls_insecure", fallback="false"))

    return {
        "use_tls": use_tls,
        "port": int(port),
        "ca_cert": ca,
        "ca_data": servidor.get("ca_data") or None,
        "tls_insecure": tls_insecure,
    }


def apply_tls(client, tls_cfg):
    """Aplica TLS al cliente MQTT si `tls_cfg['use_tls']` es verdadero.

    `tls_cfg` es el dict devuelto por `read_mqtt_tls_config()`.
    Devuelve True si se activó TLS, False si no.
    """
    if not tls_cfg or not tls_cfg.get("use_tls"):
        return False
    ca = tls_cfg.get("ca_cert") or None
    if tls_cfg.get("ca_data"):
        # tls_set() solo acepta rutas; la CA del servidor llega como texto PEM.
        client.tls_set_context(
            ssl.create_default_context(cafile=ca, cadata=tls_cfg["ca_data"]))
    else:
        client.tls_set(ca_certs=ca)
    if tls_cfg.get("tls_insecure"):
        client.tls_insecure_set(True)
    return True


def contexto_tls(tls_cfg):
    """El mismo TLS que `apply_tls`, como `ssl.SSLContext`, para lo que no es paho.

    Devuelve None si `tls_cfg` no pide TLS.
    """
    if not tls_cfg or not tls_cfg.get("use_tls"):
        return None
    contexto = ssl.create_default_context(
        cafile=tls_cfg.get("ca_cert") or None, cadata=tls_cfg.get("ca_data") or None)
    if tls_cfg.get("tls_insecure"):
        # Como en paho: se deja de controlar el nombre del host, no la cadena
        # del certificado. Por acá también viaja la contraseña del broker.
        contexto.check_hostname = False
    return contexto
