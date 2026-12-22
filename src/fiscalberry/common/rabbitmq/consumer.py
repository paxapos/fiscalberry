"""
Consumer MQTT de Fiscalberry: UNA conexión con el broker, de punta a punta.

Se conecta a RabbitMQ (plugin MQTT), se suscribe al topic del equipo y atiende
lo que llega hasta que la conexión se corta. No reintenta: de eso se ocupa
`process_handler.RabbitMQProcessHandler`, que crea un consumer nuevo por cada
intento.

Qué garantiza:
- Sesión persistente (clean_session=False, QoS 1, mismo client id): lo que el
  backend publica con el equipo desconectado llega al reconectar.
- Un trabajo de impresión se confirma al broker (PUBACK) recién cuando quedó
  guardado en el spooler. Si no se pudo guardar no se confirma y la conexión
  se corta, así el broker lo vuelve a entregar.
- En el hilo de red de paho no corre nada lento: guardar un trabajo es un
  INSERT; los comandos que no son de impresión van a `ComandosDeControl`.
"""

import functools
import json
import queue
import threading
import time

import paho.mqtt.client as mqtt

from fiscalberry.common.ComandosHandler import (
    ComandosHandler, TraductorException, get_print_spooler)
from fiscalberry.common.Configberry import Configberry
from fiscalberry.common.print_spooler import compute_job_id
from fiscalberry.common.fiscalberry_logger import getLogger
from fiscalberry.common.rabbitmq.error_publisher import publish_error
from fiscalberry.common.rabbitmq import mqtt_compat

logger = getLogger("MQTT.Consumer")

AMQP_PORT = 5672
AMQPS_PORT = 5671
EXCHANGE_NAME = "paxaprinter"
MAX_BINDING_RETRIES = 3
AMQP_SOCKET_TIMEOUT_SECONDS = 10


def crear_binding_amqp(host, user, password, topic, tls_cfg=None):
    """
    Crea el binding entre el exchange AMQP 'paxaprinter' y la cola MQTT del equipo.

    La cola la crea RabbitMQ sola cuando el cliente MQTT se suscribe con
    clean_session=False; sin el binding, lo que publica el backend en el
    exchange no llega a esa cola. Es durable: alcanza con crearlo una vez.

    Si MQTT va con TLS, AMQP también (puerto 5671, mismo certificado): las
    credenciales no viajan en claro por un costado.

    Devuelve True si quedó creado.
    """
    try:
        import pika
    except ImportError:
        logger.error("pika no está instalado: no se puede crear el binding AMQP.")
        return False

    cola = f"mqtt-subscription-fiscalberry-{topic}qos1"
    contexto = mqtt_compat.contexto_tls(tls_cfg)
    parametros = {
        "host": host,
        "port": AMQPS_PORT if contexto else AMQP_PORT,
        "credentials": pika.PlainCredentials(user, password),
        "socket_timeout": AMQP_SOCKET_TIMEOUT_SECONDS,
        "connection_attempts": 2,
        "retry_delay": 1,
    }
    if contexto:
        parametros["ssl_options"] = pika.SSLOptions(contexto, server_hostname=host)

    for intento in range(1, MAX_BINDING_RETRIES + 1):
        conexion = None
        try:
            conexion = pika.BlockingConnection(pika.ConnectionParameters(**parametros))
            conexion.channel().queue_bind(
                exchange=EXCHANGE_NAME, queue=cola, routing_key=topic)
            logger.info("Binding AMQP creado: %s -> %s", EXCHANGE_NAME, cola)
            return True
        except Exception as e:
            logger.warning("Error creando binding AMQP (intento %d/%d): %s",
                           intento, MAX_BINDING_RETRIES, e)
            if intento < MAX_BINDING_RETRIES:
                time.sleep(2 ** intento)
        finally:
            # Siempre: una conexión AMQP abierta y sin cerrar queda colgada en el broker.
            if conexion is not None:
                try:
                    conexion.close()
                except Exception:
                    pass

    logger.error(
        "No se pudo crear el binding AMQP después de %d intentos. Si la cola es "
        "nueva, los trabajos del backend NO van a llegar a este equipo: crear el "
        "binding en RabbitMQ o revisar permisos y el puerto %s.",
        MAX_BINDING_RETRIES, parametros["port"])
    return False


class BindingsAmqp:
    """
    El binding AMQP se intenta una vez por cola y por proceso, no en cada reconexión.

    Cada intento abre otra conexión (AMQP) contra el broker y puede tardar más
    de un minuto si ese puerto está filtrado. Una vez creado no se repite; si
    falló, se vuelve a probar en una suscripción posterior, pero no antes de
    `REINTENTAR_TRAS` segundos.
    """

    REINTENTAR_TRAS = 600.0

    def __init__(self):
        self._lock = threading.Lock()
        self._hechos = set()
        self._en_curso = set()
        self._fallo_en = {}

    def asegurar(self, clave, crear):
        """Lanza `crear()` en un hilo aparte si a `clave` le falta el binding.

        Devuelve True si lo lanzó. No espera el resultado: que el binding falle
        o tarde no frena la recepción de mensajes.
        """
        with self._lock:
            if clave in self._hechos or clave in self._en_curso:
                return False
            fallo = self._fallo_en.get(clave)
            if fallo is not None and time.monotonic() - fallo < self.REINTENTAR_TRAS:
                return False
            self._en_curso.add(clave)
        threading.Thread(
            target=self._correr, args=(clave, crear), name="amqp-binding", daemon=True).start()
        return True

    def _correr(self, clave, crear):
        hecho = False
        try:
            hecho = bool(crear())
        except Exception as e:
            logger.error("Fallo creando el binding AMQP: %s", e)
        finally:
            with self._lock:
                self._en_curso.discard(clave)
                if hecho:
                    self._hechos.add(clave)
                    self._fallo_en.pop(clave, None)
                else:
                    self._fallo_en[clave] = time.monotonic()


class ComandosDeControl:
    """
    Ejecuta, de a uno y en orden, los comandos que no son trabajos de impresión.

    Corren en un hilo propio porque el de red de paho tiene que quedar libre
    para mandar el ping: un comando lento ahí hace que el broker corte la
    conexión. La cola es acotada; si se llena, el comando se descarta (son
    órdenes del momento, no trabajos que haya que conservar).
    """

    MAXIMO_EN_ESPERA = 50

    def __init__(self):
        self._cola = queue.Queue(maxsize=self.MAXIMO_EN_ESPERA)
        self._lock = threading.Lock()
        self._hilo = None
        self._handler = None

    def encolar(self, comando, topic):
        """Deja el comando para ejecutar. Devuelve False si la cola está llena."""
        try:
            self._cola.put_nowait((comando, topic))
        except queue.Full:
            logger.error(
                "Comando MQTT descartado: hay %d comandos esperando", self.MAXIMO_EN_ESPERA)
            return False
        with self._lock:
            if self._hilo is None or not self._hilo.is_alive():
                self._hilo = threading.Thread(
                    target=self._correr, name="mqtt-comandos", daemon=True)
                self._hilo.start()
        return True

    def _correr(self):
        while True:
            comando, topic = self._cola.get()
            self.ejecutar(comando, topic)

    def ejecutar(self, comando, topic):
        inicio = time.monotonic()
        try:
            if self._handler is None:
                self._handler = ComandosHandler()
            resultado = self._handler.send_command(comando)
            if isinstance(resultado, dict) and "err" in resultado:
                logger.error("Error ejecutando comando MQTT: %s", resultado["err"])
                publish_error(
                    error_type="COMMAND_EXECUTION_ERROR",
                    error_message=resultado["err"],
                    context={"command": comando, "result": resultado, "topic": topic},
                )
        except TraductorException as e:
            logger.error("Error de traducción en comando MQTT: %s", e)
            publish_error(
                error_type="TRANSLATOR_ERROR", error_message=str(e),
                context={"topic": topic}, exception=e)
        except Exception as e:
            logger.error("Error procesando comando MQTT: %s", e)
            publish_error(
                error_type="PROCESSING_ERROR",
                error_message=f"Error procesando comando: {e}",
                context={"topic": topic}, exception=e)
        tardo = time.monotonic() - inicio
        if tardo > 1.0:
            logger.warning("Comando MQTT lento: %.2fs", tardo)


_bindings = BindingsAmqp()
_comandos = ComandosDeControl()


class _Frenado(Exception):
    """Pidieron cortar mientras se abría el socket: no hay que mandar el CONNECT."""


def _sin_matar_el_hilo_de_red(callback):
    """Una excepción que escapa de un callback mata el hilo de red de paho y la
    conexión queda abierta sin que nadie la atienda. Se la convierte en un corte."""
    @functools.wraps(callback)
    def envuelto(self, *args, **kwargs):
        try:
            return callback(self, *args, **kwargs)
        except _Frenado:
            raise
        except Exception as e:
            logger.exception("Error interno atendiendo MQTT (%s)", callback.__name__)
            self._terminar(f"error interno: {e}")
    return envuelto


class RabbitMQConsumer:
    """Una conexión MQTT: `atender()` la abre y vuelve cuando se cortó."""

    MQTT_PORT_DEFAULT = 1883
    # Cada cuánto paho manda un ping si no hay tráfico. Un enlace muerto se
    # nota en más o menos este tiempo (ver mqtt_compat.afinar_socket).
    KEEPALIVE_SECONDS = 30
    # Plazo del connect TCP por dirección y del handshake TLS.
    CONNECT_TIMEOUT_SECONDS = 10
    # Con el socket abierto, plazo para que lleguen el CONNACK y el SUBACK.
    ESPERA_DE_SUSCRIPCION = 20
    # Cada cuánto se revisa que el hilo de red de paho siga vivo.
    REVISION_DEL_HILO_DE_RED = 5

    def __init__(self, host, port, user, password, queue_name, tls=None, parar=None,
                 al_suscribirse=None, al_recibir=None, comandos=None, bindings=None):
        """
        `parar` es el Event de quien maneja los reintentos: una vez activado
        este consumer no conecta ni vuelve a conectar nunca. No se limpia acá.

        `al_suscribirse()` se llama cuando el broker confirmó la suscripción
        (recién ahí llegan trabajos) y `al_recibir()` con cada mensaje. Las dos
        corren en el hilo de red de paho: tienen que ser cortas.
        """
        # El topic es el uuid del equipo.
        self.topic = queue_name
        self.host = host
        self.port = int(port) if port else self.MQTT_PORT_DEFAULT
        self.user = user
        self.password = password
        self.credenciales_rechazadas = False

        self._parar = parar if parar is not None else threading.Event()
        self._al_suscribirse = al_suscribirse or (lambda: None)
        self._al_recibir = al_recibir or (lambda: None)
        self._comandos = comandos if comandos is not None else _comandos
        self._bindings = bindings if bindings is not None else _bindings

        self._configberry = Configberry()
        # TLS informado por el servidor (config efectiva del process_handler).
        self._tls_servidor = tls

        self._lock = threading.Lock()
        self._fin = threading.Event()
        self._motivo = None
        self._suscripto = False

    # -- ciclo de vida -------------------------------------------------------
    def atender(self):
        """Conecta, se suscribe y atiende hasta que la conexión se corta.

        Devuelve el motivo del corte (texto corto), o None si el corte fue
        porque activaron `parar`. No lanza excepciones.
        """
        if self._frenado():
            return self._resultado()
        try:
            client = self._crear_cliente()
        except Exception as e:
            return f"no se pudo preparar el cliente MQTT: {e}"

        try:
            try:
                client.connect(self.host, self.port, keepalive=self.KEEPALIVE_SECONDS)
            except _Frenado:
                return self._resultado()
            except Exception as e:
                return f"{type(e).__name__}: {e}"
            if self._frenado():
                return self._resultado()

            client.loop_start()
            vence = time.monotonic() + self.ESPERA_DE_SUSCRIPCION
            while True:
                espera = self.REVISION_DEL_HILO_DE_RED
                if not self._suscripto:
                    espera = min(espera, max(0.0, vence - time.monotonic()))
                if self._fin.wait(espera) or self._parar.is_set():
                    break
                if not self._suscripto and time.monotonic() >= vence:
                    self._terminar("el broker no confirmó la suscripción a tiempo")
                elif not mqtt_compat.loop_vivo(client):
                    self._terminar("el hilo de red de MQTT terminó solo")
            return self._resultado()
        finally:
            if not mqtt_compat.frenar(client):
                logger.warning("MQTT: el hilo de red no terminó a tiempo al cerrar la conexión")

    def cortar(self, motivo=None):
        """Corta esta conexión desde cualquier hilo. `atender()` vuelve enseguida."""
        self._terminar(motivo or "corte pedido")

    def _terminar(self, motivo):
        with self._lock:
            if self._motivo is None:
                self._motivo = motivo
        self._fin.set()

    def _frenado(self):
        return self._parar.is_set() or self._fin.is_set()

    def _resultado(self):
        if self._parar.is_set():
            return None
        return self._motivo or "conexión cortada"

    def _crear_cliente(self):
        client = mqtt_compat.make_client(
            client_id=f"fiscalberry-{self.topic}",
            clean_session=False,
            protocol=mqtt.MQTTv311,
            manual_ack=True,
        )
        client.username_pw_set(self.user, self.password)
        try:
            tls_cfg = mqtt_compat.read_mqtt_tls_config(
                self._configberry, servidor=self._tls_servidor)
            if mqtt_compat.apply_tls(client, tls_cfg):
                logger.info(
                    "MQTT TLS habilitado (ca_cert=%s, ca del servidor=%s, insecure=%s)",
                    tls_cfg["ca_cert"], bool(tls_cfg["ca_data"]), tls_cfg["tls_insecure"])
        except Exception as e:
            # Nunca caer a texto plano: si no se puede aplicar TLS, no se conecta.
            logger.error("No se pudo aplicar TLS; no se conecta sin TLS: %s", e)
            raise
        mqtt_compat.fijar_timeout_de_conexion(client, self.CONNECT_TIMEOUT_SECONDS)
        client.on_socket_open = self._on_socket_open
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_subscribe = self._on_subscribe
        client.on_message = self._on_message
        return client

    # -- callbacks de paho ---------------------------------------------------
    def _on_socket_open(self, client, userdata, sock):
        # paho llama acá con el socket ya abierto y ANTES de mandar el CONNECT.
        # Un consumer al que frenaron mientras resolvía DNS o conectaba no debe
        # presentarse al broker: con el mismo client id patearía al que lo reemplazó.
        if self._frenado():
            raise _Frenado()
        mqtt_compat.afinar_socket(sock, self.KEEPALIVE_SECONDS)

    @_sin_matar_el_hilo_de_red
    def _on_connect(self, client, userdata, flags, rc):
        if not mqtt_compat.rc_is_success(rc):
            self.credenciales_rechazadas = mqtt_compat.es_rechazo_de_credenciales(rc)
            self._terminar(
                f"el broker rechazó la conexión: {mqtt_compat.describir_rechazo(rc)}")
            return
        logger.info("MQTT: %s:%s aceptó la conexión; suscribiendo a '%s'",
                    self.host, self.port, self.topic)
        resultado = client.subscribe(self.topic, qos=1)
        codigo = resultado[0] if isinstance(resultado, tuple) else resultado
        if codigo:
            self._terminar(f"no se pudo pedir la suscripción (código {codigo})")

    @_sin_matar_el_hilo_de_red
    def _on_disconnect(self, client, userdata, rc):
        self._terminar(f"se cortó la conexión con el broker (código {rc})")

    @_sin_matar_el_hilo_de_red
    def _on_subscribe(self, client, userdata, mid, granted_qos):
        # 0x80 en adelante: el broker rechazó la suscripción.
        if any(int(getattr(q, "value", q)) >= 0x80 for q in granted_qos):
            self._terminar("el broker rechazó la suscripción al topic del equipo")
            return
        self._suscripto = True
        self._al_suscribirse()
        if self._amqp_binding_enabled():
            self._bindings.asegurar((self.host, self.topic), self._create_queue_binding)
        else:
            logger.debug(
                "Binding AMQP legacy OMITIDO por config ([RabbitMq] create_amqp_binding=false)")

    @_sin_matar_el_hilo_de_red
    def _on_message(self, client, userdata, msg):
        self._al_recibir()
        cuerpo = msg.payload
        # Dejar constancia de TODO lo que llega (sin el contenido). Sin esta
        # línea, un log sin actividad no distingue "el trabajo nunca llegó al
        # dispositivo" de "llegó y algo falló".
        logger.info("Mensaje MQTT recibido (%s bytes) en topic %s",
                    len(cuerpo) if cuerpo else 0, self.topic)
        try:
            if isinstance(cuerpo, bytes):
                cuerpo = cuerpo.decode("utf-8")
            # strict=False como ComandosHandler.send_command: acepta saltos de
            # línea crudos dentro de los textos del ticket.
            datos = json.loads(cuerpo, strict=False)
        except ValueError as e:
            logger.warning("Mensaje MQTT descartado, no es JSON válido: %s", e)
            publish_error(
                error_type="JSON_PARSE_WARNING",
                error_message=f"Mensaje no es JSON válido: {e}",
                context={"raw_body": str(cuerpo)[:200], "topic": self.topic},
            )
            mqtt_compat.confirmar(client, msg)
            return

        if isinstance(datos, dict) and "printerName" in datos:
            self._guardar_trabajo(client, msg, datos)
            return

        self._comandos.encolar(datos, self.topic)
        mqtt_compat.confirmar(client, msg)

    def _guardar_trabajo(self, client, msg, trabajo):
        """Trabajo de impresión: a la cola durable, y recién después el PUBACK."""
        try:
            job_id = compute_job_id(trabajo)
            get_print_spooler().enqueue(job_id, trabajo, trabajo.get("printerName"))
        except Exception as e:
            logger.error(
                "No se pudo guardar el trabajo de impresión (%s: %s). No se confirma: "
                "el broker lo vuelve a entregar al reconectar.", type(e).__name__, e)
            publish_error(
                error_type="SPOOLER_PERSIST_ERROR",
                error_message=f"No se pudo guardar el trabajo de impresión: {e}",
                context={"topic": self.topic}, exception=e)
            mqtt_compat.dejar_sin_confirmar(client)
            self._terminar(f"no se pudo guardar un trabajo de impresión: {e}")
            return
        mqtt_compat.confirmar(client, msg)

    # -- binding AMQP legacy -------------------------------------------------
    def _amqp_binding_enabled(self):
        """[RabbitMq] create_amqp_binding = true/false (default true)."""
        try:
            val = self._configberry.get("RabbitMq", "create_amqp_binding", fallback="true")
        except Exception:
            val = "true"
        return str(val).strip().lower() in ("true", "1", "yes", "on")

    def _create_queue_binding(self):
        tls_cfg = mqtt_compat.read_mqtt_tls_config(
            self._configberry, servidor=self._tls_servidor)
        return crear_binding_amqp(self.host, self.user, self.password, self.topic, tls_cfg)
