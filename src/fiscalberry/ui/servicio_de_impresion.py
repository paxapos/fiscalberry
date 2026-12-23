# coding=utf-8
"""
El servicio de impresión, visto desde la pantalla.

Hay dos formas de tenerlo, y la pantalla las usa igual:

  - `ServicioLocal` (escritorio): el servicio corre en este mismo proceso, en
    otro hilo. La pantalla lo inicia, lo detiene y le pregunta el estado.
  - `ServicioAndroid`: el servicio es otro proceso (el servicio en primer plano
    de Android), dueño de Socket.IO y de MQTT. La pantalla solo lee el estado
    que publica en un archivo y, si deja de publicarlo, le pide a Android que
    lo inicie. Nunca abre conexiones propias.

Nada de lo que hace falta para correr el servicio se importa hasta que se lo
inicia en este proceso: en Android no se carga nunca.
"""

import threading
import time

from fiscalberry.common.fiscalberry_logger import getLogger
from fiscalberry.common.reintentos import Reintentos
from fiscalberry.ui.estado_en_pantalla import CAIDO, DETENIDO, INICIANDO

logger = getLogger("GUI.Servicio")


def _estado_de_impresion():
    from fiscalberry.common.ComandosHandler import print_status_snapshot

    return print_status_snapshot()


def _crear_controlador():
    from fiscalberry.common.service_controller import ServiceController

    return ServiceController()


class ServicioLocal:
    """El servicio dentro de este proceso (escritorio)."""

    se_detiene_desde_la_pantalla = True

    def __init__(self, crear_controlador=_crear_controlador):
        self._crear_controlador = crear_controlador
        self._controlador = None
        self._hilo = None
        self._lock = threading.Lock()

    def corriendo(self):
        hilo = self._hilo
        return hilo is not None and hilo.is_alive()

    def leer_estado(self):
        """El estado de las conexiones y de la impresión, o None si no hay."""
        controlador = self._controlador
        if controlador is None or not self.corriendo():
            return None
        try:
            estado = dict(controlador.estado())
            estado.update(_estado_de_impresion())
            return estado
        except Exception as e:
            logger.debug(f"No se pudo leer el estado del servicio: {e}")
            return None

    def revisar(self, estado, vinculado):
        """Por qué no hay estado, como `(motivo, reinicio_en)`; None si lo hay."""
        if estado is not None:
            return None
        return (INICIANDO if self.corriendo() else DETENIDO), None

    def preparar(self):
        """
        Arma el controlador del servicio, una sola vez. Devuelve True si quedó
        listo. La primera vez tiene que ser en el hilo principal: el
        controlador instala sus manejadores de señales, y Python solo deja
        hacerlo desde ahí.
        """
        with self._lock:
            if self._controlador is not None:
                return True
            try:
                self._controlador = self._crear_controlador()
            except Exception as e:
                logger.error(f"No se pudo preparar el servicio de impresión: {e}")
                return False
            return True

    def iniciar(self):
        """Inicia el servicio en otro hilo. Si ya corre, no hace nada."""
        if not self.preparar():
            return
        with self._lock:
            if self.corriendo():
                return
            self._hilo = threading.Thread(target=self._correr, args=(self._controlador,),
                                          daemon=True, name="servicio-de-impresion")
            self._hilo.start()

    @staticmethod
    def _correr(controlador):
        try:
            controlador.start()
        except Exception as e:
            logger.error(f"El servicio de impresión terminó con un error: {e}", exc_info=True)

    def detener(self):
        """
        Detiene el servicio y espera a que termine. Puede tardar unos segundos
        (espera al ticket que se esté imprimiendo): no llamar desde el hilo de
        la pantalla.
        """
        controlador, hilo = self._controlador, self._hilo
        if controlador is None or hilo is None or not hilo.is_alive():
            return
        try:
            controlador.stop_for_gui()
        except Exception as e:
            logger.error(f"Error al detener el servicio de impresión: {e}")
        hilo.join(timeout=10)

    def esperar_fin(self, timeout=None):
        hilo = self._hilo
        if hilo is not None:
            hilo.join(timeout)

    def reiniciar(self):
        """Detiene y vuelve a iniciar, en otro hilo. Devuelve ese hilo."""
        def reiniciar():
            self.detener()
            self.iniciar()

        hilo = threading.Thread(target=reiniciar, daemon=True, name="servicio-reinicio")
        hilo.start()
        return hilo


HILO_DEL_PEDIDO = "servicio-android-inicio"


def _preparar_el_pedido_a_android():
    """
    Devuelve la función que le pide a Android el servicio en primer plano.

    El servicio está declarado en buildozer como `fiscalberryservice`, y
    python-for-android le genera la clase `<paquete>.ServiceFiscalberryservice`.

    Solo desde el hilo principal. pyjnius busca cada clase la primera vez que
    se la nombra, y Android solo encuentra las propias de la app en un hilo
    suyo, como el principal: en uno creado por Python la búsqueda falla
    siempre. Una vez encontradas pyjnius las recuerda, así que la función que
    se devuelve se puede llamar desde cualquier hilo.
    """
    from jnius import autoclass

    PythonActivity = autoclass("org.kivy.android.PythonActivity")
    actividad = PythonActivity.mActivity
    if actividad is None:
        raise RuntimeError("todavía no hay una pantalla de Android desde la cual iniciarlo")
    Servicio = autoclass(f"{actividad.getPackageName()}.ServiceFiscalberryservice")

    def lanzar():
        actividad = PythonActivity.mActivity
        if actividad is None:
            raise RuntimeError("no hay una pantalla de Android desde la cual iniciarlo")
        # Pedirlo con el servicio ya corriendo no hace nada.
        Servicio.start(actividad, "")

    return lanzar


def _leer_estado_publicado():
    from fiscalberry.common.service_status import read_status

    return read_status()


class ServicioAndroid:
    """El servicio en primer plano de Android, que corre en otro proceso."""

    se_detiene_desde_la_pantalla = False

    # Cuánto se espera el primer estado antes de dar al servicio por caído.
    # Arrancar el proceso (desempaquetar, importar) lleva varios segundos en
    # un equipo lento, y recién ahí publica.
    GRACIA_SECONDS = 30
    # Entre un pedido de inicio y el siguiente, mientras siga sin publicar.
    # Si Android no lo deja arrancar, insistir seguido no cambia nada.
    ESPERA_MINIMA_SECONDS = 30
    ESPERA_MAXIMA_SECONDS = 300

    def __init__(self, reloj=time.monotonic, lanzar=None, leer=None, jitter=0.2):
        self._reloj = reloj
        # La función que le hace el pedido a Android; None hasta `preparar`.
        self._lanzar = lanzar
        self._leer = leer or _leer_estado_publicado
        self._esperas = Reintentos(minimo=self.ESPERA_MINIMA_SECONDS,
                                   maximo=self.ESPERA_MAXIMA_SECONDS, jitter=jitter)
        self._sin_estado_desde = None
        self._proximo_inicio = None
        self._lock = threading.Lock()
        self._hilo = None

    def corriendo(self):
        return self._sin_estado_desde is None

    def preparar(self):
        """
        Deja listo el pedido de inicio. Devuelve True si quedó listo.

        Solo lo prepara en el hilo principal, que es donde Android encuentra
        las clases de la app (ver `_preparar_el_pedido_a_android`). De paso
        queda resuelta la clase de la pantalla de Android, que usan los demás
        hilos de la app: los márgenes, los avisos y compartir el registro.
        """
        with self._lock:
            if self._lanzar is not None:
                return True
            if threading.current_thread() is not threading.main_thread():
                return False
            try:
                self._lanzar = _preparar_el_pedido_a_android()
            except Exception as e:
                logger.error(f"No se pudo preparar el inicio del servicio de impresión: {e}")
                return False
            return True

    def leer_estado(self):
        """Lo que publicó el servicio, o None si no hay nada reciente."""
        return self._leer()

    def revisar(self, estado, vinculado):
        """
        Lo llama el sondeo de la pantalla con el estado recién leído. Devuelve
        None si el servicio está publicando; si no, `(motivo, reinicio_en)`.

        Un servicio que no publica se da por caído pasado el plazo de gracia.
        En un equipo vinculado se le pide a Android que lo inicie, cada vez más
        espaciado. Solo se inicia, nunca se lo detiene: si el proceso sigue
        vivo, el pedido no hace nada.
        """
        ahora = self._reloj()
        if estado is not None:
            self._sin_estado_desde = None
            self._proximo_inicio = None
            self._esperas.reiniciar()
            return None

        if self._sin_estado_desde is None:
            self._sin_estado_desde = ahora
        if ahora - self._sin_estado_desde < self.GRACIA_SECONDS:
            return INICIANDO, None
        if not vinculado:
            return CAIDO, None

        if self._proximo_inicio is None or ahora >= self._proximo_inicio:
            logger.warning("El servicio de impresión no publica su estado: "
                           "se le pide a Android que lo inicie.")
            self._pedir()
            self._proximo_inicio = ahora + self._esperas.proxima_espera()
        return CAIDO, self._proximo_inicio - ahora

    def iniciar(self):
        """
        La pantalla pide el servicio: al abrir, al vincular el equipo y cada
        vez que vuelve al frente. El plazo de gracia empieza de nuevo, porque
        hay un pedido recién hecho.
        """
        self._sin_estado_desde = None
        self._proximo_inicio = None
        self._esperas.reiniciar()
        self._pedir()

    def _pedir(self):
        """Pide el inicio en otro hilo. Con un pedido en curso, no hace otro."""
        if not self.preparar():
            logger.warning("El inicio del servicio de impresión no está preparado: "
                           "se vuelve a pedir desde el hilo de la pantalla.")
            return
        with self._lock:
            if self._hilo is not None and self._hilo.is_alive():
                return
            # Con target: ver segundo_plano.en_segundo_plano.
            self._hilo = threading.Thread(target=self._pedir_inicio, daemon=True,
                                          name=HILO_DEL_PEDIDO)
            self._hilo.start()

    def _pedir_inicio(self):
        try:
            self._lanzar()
            logger.debug("Se le pidió a Android que inicie el servicio de impresión")
        except Exception as e:
            logger.warning(f"Android no inició el servicio de impresión: {e}")

    def detener(self):
        """Desde la pantalla no se detiene: el servicio maneja su propia vida."""

    def reiniciar(self):
        """El reinicio remoto lo atiende el propio servicio."""


def crear(en_android):
    return ServicioAndroid() if en_android else ServicioLocal()
