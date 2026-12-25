# coding=utf-8
"""
Una conexión de Socket.IO, de principio a fin.

`ConexionSio` conecta UNA vez y se queda hasta que esa conexión termina. No
reintenta: cuándo volver a probar lo decide quien la usa (el servicio de
impresión o la pantalla de vinculación), con `Reintentos`. Cada intento es un
objeto nuevo, así que una conexión vieja que tarda en morir no puede tocar a la
que la reemplazó.

Por qué no reconecta la librería: su reconexión automática espera 1 segundo la
confirmación del namespace (no se puede cambiar), y con el internet de un local
esa confirmación llega más tarde. El equipo se caía una vez y no volvía a
conectar nunca, sin dejar una línea en el log.
"""

import os
import socket
import sys
import threading
import time

import socketio

from fiscalberry.common.Configberry import Configberry
from fiscalberry.common.fiscalberry_logger import getLogger
from fiscalberry.version import VERSION

logger = getLogger("SocketIO")

_DETALLE_DE_LA_LIBRERIA = os.getenv('ENVIRONMENT', 'production') == 'development'

# Cuánto esperar a que el servidor confirme el namespace después del saludo.
# El default de python-socketio es 1 segundo: con wifi mala o un antivirus que
# inspecciona HTTPS no alcanza. Va en TODOS los intentos.
ESPERA_DEL_NAMESPACE = 15

# Tope de cada pedido HTTP del saludo y de la apertura del websocket. El default
# (5 s) queda corto con datos móviles.
ESPERA_DE_PEDIDOS = 10

# Tope del saludo entero, hasta tener el transporte abierto: resolver el
# nombre (que no tiene tope propio), el pedido HTTP, abrir el websocket y
# probarlo. Un enlace que necesita más que esto no va a sostener la conexión.
ESPERA_DEL_SALUDO = 30

# Cuánto se espera a que el servidor reciba la despedida. Si la red está muerta
# la librería tarda hasta 48 segundos en soltar la conexión (lo que tarde en
# vencer su ping); nadie puede quedarse esperando eso para volver a conectar.
ESPERA_DE_CIERRE = 3

# Para que el sistema note solo un enlace que murió sin avisar (el router
# dejó de rutear, la wifi sigue asociada pero sin salida). Sin esto se
# descubre recién cuando vence el ping del servidor, a los 45 segundos.
SEGUNDOS_QUIETO_ANTES_DE_SONDEAR = 10
SEGUNDOS_ENTRE_SONDEOS = 5
SONDEOS_SIN_RESPUESTA = 3
SEGUNDOS_SIN_ACUSE = 20

# Linux y Android: número de la opción cuando el módulo `socket` no la trae.
_TCP_USER_TIMEOUT = getattr(
    socket, "TCP_USER_TIMEOUT",
    18 if sys.platform.startswith(("linux", "android")) else None)


def opciones_del_socket():
    """Las opciones de TCP para el websocket que este sistema acepta."""
    candidatas = [
        (socket.SOL_SOCKET, getattr(socket, "SO_KEEPALIVE", None), 1),
        (socket.IPPROTO_TCP, getattr(socket, "TCP_KEEPIDLE",
                                     getattr(socket, "TCP_KEEPALIVE", None)),
         SEGUNDOS_QUIETO_ANTES_DE_SONDEAR),
        (socket.IPPROTO_TCP, getattr(socket, "TCP_KEEPINTVL", None), SEGUNDOS_ENTRE_SONDEOS),
        (socket.IPPROTO_TCP, getattr(socket, "TCP_KEEPCNT", None), SONDEOS_SIN_RESPUESTA),
        (socket.IPPROTO_TCP, _TCP_USER_TIMEOUT, SEGUNDOS_SIN_ACUSE * 1000),
    ]
    aceptadas = []
    # Se prueban antes en un socket aparte: la librería del websocket no
    # tolera una opción que el sistema rechace, y la conexión se quedaría en
    # polling sin que nadie se entere.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as prueba:
        for nivel, opcion, valor in candidatas:
            if opcion is None:
                continue
            try:
                prueba.setsockopt(nivel, opcion, valor)
            except OSError as e:
                logger.debug(f"Socket.IO: el sistema no acepta la opción de socket {opcion}: {e}")
            else:
                aceptadas.append((nivel, opcion, valor))
    return aceptadas


def _resumir(error):
    texto = str(error).strip() or type(error).__name__
    # Los errores de `requests` arrancan con la URL completa y dejan la causa
    # (DNS, conexión rechazada, certificado) para el final.
    _, hay_causa, causa = texto.partition("(Caused by ")
    if hay_causa:
        texto = causa.rstrip(")")
    return texto[:200]


class ConexionSio:
    """
    `registrar(cliente, conexion)` agrega los eventos de quien la usa.
    `al_conectar()` se llama cuando la conexión quedó establecida y
    `al_terminar()`, una sola vez, cuando terminó: antes de despedir al
    servidor, que con la red muerta tarda.

    Después de `correr()`: `error` dice por qué terminó (None si la cerraron a
    propósito) y `duracion` cuántos segundos estuvo conectada.

    Ninguna espera de `correr()` depende de que la librería devuelva el
    control. Su `connect()` no se puede interrumpir y, cuando el namespace no
    se confirma, despide al servidor sin tope de tiempo; por eso el saludo
    corre en un hilo aparte y lo que va pasando se anota en `_cambio`, que es
    lo único que `correr()` espera. Así `cerrar()` corta en cualquier momento.
    """

    def __init__(self, url, uuid, namespace, registrar=None, al_conectar=None,
                 al_terminar=None):
        self.url = url
        self.uuid = uuid
        self.namespace = namespace
        self._registrar = registrar
        self._al_conectar = al_conectar
        self._al_terminar = al_terminar

        self._cambio = threading.Condition()
        # Nada de esto vuelve atrás: una conexión terminada no revive.
        self._cerrada = False
        self._transporte_abierto = False
        self._fallo_del_saludo = None
        self._saludo_abandonado = False
        self._confirmada = False
        self._rechazada = False
        self._rechazo = None
        self._cortada = False
        self._motivo_del_corte = None

        self.conectada = False
        self.transporte = None
        self.error = None
        self.duracion = 0.0

    @property
    def cerrada(self):
        """Terminó o pidieron cerrarla: lo que llegue por ella ya no se atiende."""
        return self._cerrada

    def cerrar(self, motivo):
        """Pide el cierre y vuelve enseguida; `correr()` despide al servidor."""
        with self._cambio:
            if self._cerrada:
                return
            self._cerrada = True
            self.conectada = False
            self._cambio.notify_all()
        logger.debug(f"Socket.IO: se cierra la conexión ({motivo})")

    def correr(self):
        """Conecta y espera a que la conexión termine. Nunca lanza."""
        try:
            self._conectar_y_esperar()
        finally:
            self._avisar_que_termino()

    def _conectar_y_esperar(self):
        if self.cerrada:
            return
        cliente = self._crear_cliente()
        threading.Thread(target=self._saludar, args=(cliente,),
                         daemon=True, name="sio-saludo").start()

        if not self._esperar_el_transporte():
            return
        try:
            if self._esperar_el_namespace(cliente):
                self._quedar_conectada(cliente)
        finally:
            # Antes de darla por desconectada: quien pregunta por el estado no
            # puede verla caída sin el motivo.
            self._avisar_que_termino()
            self._terminar()
            self._despedir(cliente)

    # --- las etapas de correr() ------------------------------------------------

    def _esperar_el_transporte(self):
        """True si quedó un transporte abierto, que después hay que despedir."""
        with self._cambio:
            self._cambio.wait_for(
                lambda: (self._cerrada or self._transporte_abierto
                         or self._fallo_del_saludo is not None),
                ESPERA_DEL_SALUDO)
            if self._transporte_abierto:
                return True
            if self._fallo_del_saludo is not None:
                motivo = self._motivo_del_fallo(self._fallo_del_saludo)
            else:
                # La librería sigue en connect(): su hilo queda solo y, si
                # llega a conectar, cierra lo que abrió.
                self._saludo_abandonado = True
                motivo = f"el servidor no respondió al saludo en {ESPERA_DEL_SALUDO} s"
            if not self._cerrada:
                self.error = motivo
                self._cerrada = True
            return False

    def _esperar_el_namespace(self, cliente):
        # Sin namespace confirmado la librería no avisa por `disconnect` si el
        # transporte se cae: se entera el hilo que espera a que ella termine.
        threading.Thread(target=self._esperar_a_la_libreria, args=(cliente,),
                         daemon=True, name="sio-fin").start()
        with self._cambio:
            self._cambio.wait_for(
                lambda: (self._cerrada or self._confirmada or self._rechazada
                         or self._cortada),
                ESPERA_DEL_NAMESPACE)
            if self._cerrada:
                return False
            if self._rechazada:
                self.error = f"el servidor rechazó la conexión: {_resumir(self._rechazo)}"[:200]
            elif self._cortada:
                self.error = self._error_del_corte()
            elif not self._confirmada:
                self.error = f"el servidor no confirmó la conexión en {ESPERA_DEL_NAMESPACE} s"
            return self.error is None

    def _quedar_conectada(self, cliente):
        inicio = time.monotonic()
        self.transporte = self._transporte_de(cliente)
        # Se deja siempre en el log: si el websocket no se pudo abrir la
        # librería sigue por polling sin avisar, y solo acá se nota.
        logger.info(f"Socket.IO conectado por {self.transporte}")
        # El aviso va antes de darla por conectada: quien pregunta por el
        # estado no puede verla conectada con los datos de la anterior.
        self._avisar_que_conecto()
        with self._cambio:
            self.conectada = not (self._cerrada or self._cortada)
            self._cambio.wait_for(lambda: self._cerrada or self._cortada)
            self.duracion = time.monotonic() - inicio
            if not self._cerrada:
                self.error = self._error_del_corte()

    def _terminar(self):
        with self._cambio:
            self._cerrada = True
            self.conectada = False

    def _error_del_corte(self):
        detalle = f": {self._motivo_del_corte}" if self._motivo_del_corte else ""
        return f"se cortó la conexión{detalle}"

    # --- lo que anotan los otros hilos ---------------------------------------

    def _saludar(self, cliente):
        fallo = None
        try:
            # wait=False: la confirmación del namespace se espera en correr().
            cliente.connect(
                self.url,
                namespaces=self.namespace,
                headers={'x-uuid': self.uuid, 'x-version': VERSION},
                wait=False,
            )
        except Exception as e:
            fallo = e
        with self._cambio:
            if fallo is None:
                self._transporte_abierto = True
            else:
                self._fallo_del_saludo = fallo
            abandonado = self._saludo_abandonado
            self._cambio.notify_all()
        if abandonado and fallo is None:
            # Ya nadie espera esta conexión. Sin tope: este hilo no frena a nadie.
            self._desconectar(cliente)

    def _al_confirmarse(self):
        with self._cambio:
            self._confirmada = True
            self._cambio.notify_all()

    def _al_ser_rechazada(self, *detalle):
        # La librería avisa por acá también cuando falla el saludo; ahí manda
        # el fallo, que `correr()` mira primero.
        with self._cambio:
            self._rechazada = True
            self._rechazo = detalle[0] if detalle else None
            self._cambio.notify_all()

    def _al_cortarse(self, *motivo):
        with self._cambio:
            if not self._cortada:
                self._cortada = True
                self._motivo_del_corte = motivo[0] if motivo else None
            self._cambio.notify_all()

    def _esperar_a_la_libreria(self, cliente):
        # Red de seguridad: si los hilos de la librería terminan sin avisar por
        # el evento `disconnect`, igual hay que enterarse de que no hay conexión.
        try:
            cliente.wait()
        except Exception as e:
            logger.debug(f"Socket.IO: error esperando el fin de la conexión: {e}")
        self._al_cortarse()

    def _crear_cliente(self):
        # Verificación TLS configurable (backends con CA privada). socketio
        # acepta ssl_verify como bool; con ca_bundle (una ruta) el polling
        # verifica contra el sistema, así que ahí queda en True.
        verificar = Configberry().get_ssl_verify()
        verificar = verificar if isinstance(verificar, bool) else True
        if verificar is False:
            logger.warning("SocketIO: verificación TLS DESACTIVADA (verify_ssl=false)")
            try:
                import urllib3
                urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
            except Exception:
                pass

        cliente = socketio.Client(
            reconnection=False,
            logger=_DETALLE_DE_LA_LIBRERIA,
            engineio_logger=False,
            ssl_verify=verificar,
            request_timeout=ESPERA_DE_PEDIDOS,
            websocket_extra_options={'sockopt': opciones_del_socket()},
            # Las señales las maneja el servicio, no la librería.
            handle_sigint=False,
        )

        if self._registrar is not None:
            self._registrar(cliente, self)

        # Después de los de quien la usa: estos tres son los que le dicen a
        # `correr()` en qué anda la conexión, y nadie los puede pisar.
        @cliente.event(namespace=self.namespace)
        def connect():
            self._al_confirmarse()

        @cliente.event(namespace=self.namespace)
        def connect_error(*detalle):
            self._al_ser_rechazada(*detalle)

        @cliente.event(namespace=self.namespace)
        def disconnect(*motivo):
            self._al_cortarse(*motivo)

        return cliente

    def _motivo_del_fallo(self, error):
        motivo = _resumir(error)
        # Cuando el servidor contesta el saludo con un error, la excepción trae
        # solo el código HTTP: el cuerpo de la respuesta, que es donde dice por
        # qué, llega aparte por el evento connect_error.
        if self._rechazo is not None and str(self._rechazo) not in str(error):
            motivo = f"{motivo} ({_resumir(self._rechazo)})"[:200]
        return motivo

    @staticmethod
    def _transporte_de(cliente):
        try:
            return cliente.transport()
        except Exception:
            return None

    def _avisar_que_conecto(self):
        if self._al_conectar is None:
            return
        try:
            self._al_conectar()
        except Exception as e:
            logger.error(f"Socket.IO: error al avisar de la conexión: {e}", exc_info=True)

    def _avisar_que_termino(self):
        avisar, self._al_terminar = self._al_terminar, None
        if avisar is None:
            return
        try:
            avisar()
        except Exception as e:
            logger.error(f"Socket.IO: error al avisar del fin de la conexión: {e}", exc_info=True)

    @staticmethod
    def _desconectar(cliente):
        try:
            cliente.disconnect()
        except Exception as e:
            logger.debug(f"Socket.IO: error al cerrar el cliente: {e}")

    def _despedir(self, cliente):
        # En un hilo aparte y con tope: ver ESPERA_DE_CIERRE.
        hilo = threading.Thread(target=self._desconectar, args=(cliente,),
                                daemon=True, name="sio-cierre")
        hilo.start()
        hilo.join(ESPERA_DE_CIERRE)
        if hilo.is_alive():
            logger.info("Socket.IO: el servidor no respondió a la despedida; "
                        "se corta la conexión sin esperarlo")
            self._cortar_el_socket(cliente)

    @staticmethod
    def _cortar_el_socket(cliente):
        # La librería no tiene cómo soltar ya un websocket que no responde: sus
        # hilos siguen leyendo hasta que vence el ping. Con el socket cortado
        # por debajo terminan enseguida. Por polling no hay socket que cortar:
        # esos hilos salen solos cuando vence su pedido.
        try:
            cliente.eio.ws.sock.shutdown(socket.SHUT_RDWR)
        except Exception as e:
            logger.debug(f"Socket.IO: no había un websocket que cortar: {e}")
