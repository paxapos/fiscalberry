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
# inspecciona HTTPS no alcanza, y connect() aborta con "One or more namespaces
# failed to connect". Va en TODOS los intentos.
ESPERA_DEL_NAMESPACE = 15

# Tope de cada pedido HTTP del saludo y de la apertura del websocket. El default
# (5 s) queda corto con datos móviles.
ESPERA_DE_PEDIDOS = 10

# Cuánto se espera a que el servidor reciba la despedida. Si la red está muerta
# la librería tarda hasta 48 segundos en soltar la conexión (lo que tarde en
# vencer su ping); nadie puede quedarse esperando eso para volver a conectar.
ESPERA_DE_CIERRE = 3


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
    `al_conectar()` se llama cuando la conexión quedó establecida.

    Después de `correr()`: `error` dice por qué terminó (None si la cerraron a
    propósito) y `duracion` cuántos segundos estuvo conectada.
    """

    def __init__(self, url, uuid, namespace, registrar=None, al_conectar=None):
        self.url = url
        self.uuid = uuid
        self.namespace = namespace
        self._registrar = registrar
        self._al_conectar = al_conectar
        # Nunca se limpian: una conexión cerrada no revive.
        self._cierre = threading.Event()
        self._fin = threading.Event()
        self._rechazo = None
        self.conectada = False
        self.transporte = None
        self.error = None
        self.duracion = 0.0

    @property
    def cerrada(self):
        """Pidieron cerrarla: lo que llegue por ella ya no se atiende."""
        return self._cierre.is_set()

    def cerrar(self, motivo):
        """Pide el cierre y vuelve enseguida; `correr()` despide al servidor."""
        if self._cierre.is_set():
            return
        logger.debug(f"Socket.IO: se cierra la conexión ({motivo})")
        self._cierre.set()
        self._fin.set()

    def correr(self):
        """Conecta y espera a que la conexión termine. Nunca lanza."""
        if self.cerrada:
            return
        cliente = self._crear_cliente()
        try:
            cliente.connect(
                self.url,
                namespaces=self.namespace,
                headers={'x-uuid': self.uuid, 'x-version': VERSION},
                wait_timeout=ESPERA_DEL_NAMESPACE,
            )
        except Exception as e:
            if not self.cerrada:
                self.error = self._motivo_del_fallo(e)
            self._despedir(cliente)
            return

        if self.cerrada:
            self._despedir(cliente)
            return

        inicio = time.monotonic()
        self.transporte = self._transporte_de(cliente)
        # Se deja siempre en el log: si el websocket no se pudo abrir la
        # librería sigue por polling sin avisar, y solo acá se nota.
        logger.info(f"Socket.IO conectado por {self.transporte}")
        # El aviso va antes de darla por conectada: quien pregunta por el
        # estado no puede verla conectada con los datos de la anterior.
        self._avisar_que_conecto()
        self.conectada = True

        threading.Thread(target=self._esperar_a_la_libreria, args=(cliente,),
                         daemon=True, name="sio-fin").start()
        self._fin.wait()

        self.conectada = False
        self.duracion = time.monotonic() - inicio
        if not self.cerrada and self.error is None:
            self.error = "se cortó la conexión"
        self._despedir(cliente)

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
            # Las señales las maneja el servicio, no la librería.
            handle_sigint=False,
        )

        @cliente.event(namespace=self.namespace)
        def connect_error(*detalle):
            self._rechazo = detalle[0] if detalle else None

        @cliente.event(namespace=self.namespace)
        def disconnect(*motivo):
            self._al_cortarse(*motivo)

        if self._registrar is not None:
            self._registrar(cliente, self)
        return cliente

    def _motivo_del_fallo(self, error):
        motivo = _resumir(error)
        # Cuando el servidor rechaza el namespace, la excepción no trae por
        # qué: eso llega aparte, por el evento connect_error.
        if self._rechazo is not None and str(self._rechazo) not in str(error):
            motivo = f"{motivo} ({_resumir(self._rechazo)})"[:200]
        return motivo

    def _al_cortarse(self, *motivo):
        if not self.cerrada and self.error is None:
            detalle = f": {motivo[0]}" if motivo else ""
            self.error = f"se cortó la conexión{detalle}"
        self._fin.set()

    def _esperar_a_la_libreria(self, cliente):
        # Red de seguridad: si los hilos de la librería terminan sin avisar por
        # el evento `disconnect`, igual hay que enterarse de que no hay conexión.
        try:
            cliente.wait()
        except Exception as e:
            logger.debug(f"Socket.IO: error esperando el fin de la conexión: {e}")
        self._fin.set()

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
                        "la conexión vieja se suelta sola")
