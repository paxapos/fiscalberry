# coding=utf-8
"""
Escucha por Socket.IO, mientras el equipo no está vinculado, el mensaje con el
que el servidor avisa que lo vincularon.

Ese mensaje es `start_rabbit`: trae el tenant y la cola, y guardarlos en
config.ini es lo que deja al equipo vinculado. La pantalla de vinculación (y el
CLI) solo necesitan eso; la escucha no levanta MQTT ni nada del camino de
impresión. En Android eso lo hace el servicio, que corre en otro proceso: un
segundo cliente MQTT acá, con el mismo identificador, hacía que el broker los
desconectara uno al otro.

Reintenta con `Reintentos` hasta que el equipo queda vinculado o la detienen.
"""

import threading

from fiscalberry.common.conexion_sio import ConexionSio
from fiscalberry.common.Configberry import Configberry
from fiscalberry.common.fiscalberry_logger import getLogger
from fiscalberry.common.rabbitmq import config_del_servidor
from fiscalberry.common.reintentos import Reintentos

logger = getLogger("Vinculacion")

NAMESPACE = '/paxaprinter'

# Igual que en el servicio: una conexión que duró menos no reinicia la escala
# de esperas.
CONEXION_ESTABLE_SECONDS = 60


class EscuchaDeAdopcion:
    """
    `iniciar()` y `detener()` vuelven enseguida y se pueden llamar desde el
    hilo de la pantalla. Sin argumentos, el servidor y el uuid salen del
    config.ini al iniciar.
    """

    def __init__(self, servidor=None, uuid=None):
        self._servidor = servidor
        self._uuid = uuid
        self._lock = threading.Lock()
        # De cada `iniciar()`: un Event y un hilo propios, que no se reusan.
        self._parar = None
        self._hilo = None
        self._conexion = None

    def activa(self):
        with self._lock:
            return self._esta_activa()

    def _esta_activa(self):
        return (self._hilo is not None and self._hilo.is_alive()
                and not self._parar.is_set())

    def iniciar(self):
        with self._lock:
            if self._esta_activa():
                return
            config = Configberry()
            servidor = self._servidor or config.get("SERVIDOR", "sio_host", fallback="")
            uuid = self._uuid or config.get("SERVIDOR", "uuid", fallback="")
            if not servidor or not uuid:
                logger.error("No se puede escuchar la vinculación: falta sio_host o uuid "
                             "en el config.ini")
                return
            self._parar = threading.Event()
            self._hilo = threading.Thread(
                target=self._escuchar, args=(servidor, uuid, self._parar),
                daemon=True, name="escucha-de-adopcion")
            self._hilo.start()
        logger.info(f"Esperando la vinculación del equipo en {servidor}")

    def detener(self):
        with self._lock:
            parar = self._parar
            if parar is None or parar.is_set():
                return
            # Dentro del lock y antes de mirar la conexión: el hilo publica
            # cada conexión con este lock y después mira `parar`. Así, o acá se
            # ve la conexión nueva, o el hilo ve que tiene que parar.
            parar.set()
            conexion = self._conexion
        if conexion is not None:
            conexion.cerrar("se dejó de esperar la vinculación")

    def _escuchar(self, servidor, uuid, parar):
        reintentos = Reintentos()
        while not parar.is_set():
            conexion = ConexionSio(
                servidor, uuid, NAMESPACE,
                registrar=lambda cliente, conexion: self._registrar(cliente, conexion, parar))
            with self._lock:
                self._conexion = conexion
            # detener() pudo llegar antes de que la conexión quedara a la vista.
            if parar.is_set():
                break
            conexion.correr()
            if parar.is_set():
                break
            logger.warning(f"Vinculación: sin conexión con el servidor ({conexion.error}); "
                           "se reintenta")
            if conexion.duracion >= CONEXION_ESTABLE_SECONDS:
                reintentos.reiniciar()
            if reintentos.esperar(parar):
                break
        logger.debug("Escucha de la vinculación terminada")

    def _registrar(self, cliente, conexion, parar):
        @cliente.event(namespace=conexion.namespace)
        def start_rabbit(data):
            if parar.is_set() or conexion.cerrada:
                return
            try:
                config_del_servidor.persistir(data)
                vinculado = Configberry().is_comercio_adoptado()
            except Exception as e:
                logger.error(f"No se pudo guardar la vinculación: {e}", exc_info=True)
                return
            if vinculado:
                # El servicio de impresión va a conectar con este mismo uuid:
                # esta conexión ya cumplió y no tiene que convivir con la suya.
                logger.info("Equipo vinculado: se deja de escuchar")
                parar.set()
                conexion.cerrar("el equipo quedó vinculado")
