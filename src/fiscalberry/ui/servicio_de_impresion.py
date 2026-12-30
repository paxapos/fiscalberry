# coding=utf-8
"""
El servicio de impresión, visto desde la pantalla.

Hay dos formas de tenerlo, y la pantalla las usa igual:

  - `ServicioLocal` (escritorio): el servicio corre en este mismo proceso, en
    otro hilo. La pantalla lo inicia, lo detiene y le pregunta el estado.
  - `ServicioAndroid`: el servicio es otro proceso (el servicio en primer plano
    de Android), dueño de Socket.IO y de MQTT. La pantalla solo lee el estado
    que publica en un archivo y, si deja de publicarlo, le pide a Android que
    lo inicie. Nunca abre conexiones propias. Si lo detienen desde la pantalla
    queda detenido, también al cerrar la app y volver a abrirla.

Nada de lo que hace falta para correr el servicio se importa hasta que se lo
inicia en este proceso: en Android no se carga nunca.
"""

import threading
import time

from fiscalberry.common import service_status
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

    # Termina con la app: al cerrarla hay que detenerlo.
    corre_en_este_proceso = True

    def __init__(self, crear_controlador=_crear_controlador):
        self._crear_controlador = crear_controlador
        self._controlador = None
        self._hilo = None
        self._lock = threading.Lock()
        self._detencion = threading.Lock()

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

    def asegurar(self):
        """Al abrir la app: que esté corriendo."""
        self.iniciar()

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
        la pantalla. Si ya lo están deteniendo, espera a que termine.
        """
        with self._detencion:
            controlador, hilo = self._controlador, self._hilo
            if controlador is None or hilo is None or not hilo.is_alive():
                return
            try:
                controlador.stop_for_gui()
            except Exception as e:
                logger.error(f"Error al detener el servicio de impresión: {e}")
            hilo.join(timeout=10)

    def reiniciar(self):
        """Detiene y vuelve a iniciar, en otro hilo. Devuelve ese hilo."""
        def reiniciar():
            self.detener()
            self.iniciar()

        hilo = threading.Thread(target=reiniciar, daemon=True, name="servicio-reinicio")
        hilo.start()
        return hilo


HILO_DEL_PEDIDO = "servicio-android-inicio"


def _preparar_los_pedidos_a_android():
    """
    Devuelve dos funciones: la que le pide a Android el servicio en primer
    plano y la que le pide que lo termine.

    El servicio está declarado en buildozer como `fiscalberryservice`, y
    python-for-android le genera la clase `<paquete>.ServiceFiscalberryservice`.

    Solo desde el hilo principal. pyjnius busca cada clase la primera vez que
    se la nombra, y Android solo encuentra las propias de la app en un hilo
    suyo, como el principal: en uno creado por Python la búsqueda falla
    siempre. Una vez encontradas pyjnius las recuerda, así que las funciones
    que se devuelven se pueden llamar desde cualquier hilo.
    """
    from jnius import autoclass

    PythonActivity = autoclass("org.kivy.android.PythonActivity")
    actividad = PythonActivity.mActivity
    if actividad is None:
        raise RuntimeError("todavía no hay una pantalla de Android desde la cual pedirlo")
    Servicio = autoclass(f"{actividad.getPackageName()}.ServiceFiscalberryservice")

    def pantalla():
        actividad = PythonActivity.mActivity
        if actividad is None:
            raise RuntimeError("no hay una pantalla de Android desde la cual pedirlo")
        return actividad

    def lanzar():
        # Pedirlo con el servicio ya corriendo no hace nada.
        Servicio.start(pantalla(), "")

    def cortar():
        # Con el servicio ya terminado solo anula el reinicio que Android
        # tuviera pendiente.
        Servicio.stop(pantalla())

    return lanzar, cortar


class ServicioAndroid:
    """El servicio en primer plano de Android, que corre en otro proceso."""

    # Sigue imprimiendo con la app cerrada.
    corre_en_este_proceso = False

    # Cuánto se le da a un pedido de inicio para que el servicio publique su
    # primer estado. Arrancar el proceso (desempaquetar, importar) lleva
    # varios segundos en un equipo lento.
    GRACIA_SECONDS = 30
    # Entre un pedido de inicio y el siguiente, mientras siga sin publicar.
    # Si Android no lo deja arrancar, insistir seguido no cambia nada.
    ESPERA_MINIMA_SECONDS = 30
    ESPERA_MAXIMA_SECONDS = 300
    # Cuánto tiene que publicar sin cortes para que la próxima caída vuelva a
    # la espera mínima. Uno que arranca y se cae enseguida no la reinicia.
    ESTABLE_SECONDS = 60
    # Cuánto se espera a que el servicio termine solo (ve el pedido en segundos
    # y espera al ticket que se esté imprimiendo) antes de que lo corte Android.
    PLAZO_PARA_TERMINAR_SECONDS = 30

    def __init__(self, reloj=time.monotonic, lanzar=None, cortar=None,
                 leer=None, jitter=0.2, dormir=time.sleep):
        self._reloj = reloj
        self._dormir = dormir
        # Las funciones que le hacen los pedidos a Android; None hasta `preparar`.
        self._lanzar = lanzar
        self._cortar = cortar
        self._leer = leer or service_status.read_status
        self._esperas = Reintentos(minimo=self.ESPERA_MINIMA_SECONDS,
                                   maximo=self.ESPERA_MAXIMA_SECONDS, jitter=jitter)
        # Desde cuándo publica sin cortes; None si no está publicando.
        self._publica_desde = None
        # El último pedido de inicio que sigue sin respuesta, y si lo hizo la
        # pantalla (al abrir, al vincular, al volver al frente) o el sondeo.
        self._pedido_en = None
        self._pedido_por_la_pantalla = False
        self._proximo_inicio = None
        # Reentrante: `revisar` e `iniciar` terminan en `preparar`.
        self._lock = threading.RLock()
        self._hilo = None

    def corriendo(self):
        return self._publica_desde is not None

    def preparar(self):
        """
        Deja listos los pedidos a Android. Devuelve True si quedaron listos.

        Solo los prepara en el hilo principal, que es donde Android encuentra
        las clases de la app (ver `_preparar_los_pedidos_a_android`). De paso
        queda resuelta la clase de la pantalla de Android, que usan los demás
        hilos de la app: los márgenes, los avisos y compartir el registro.
        """
        with self._lock:
            if self._lanzar is not None:
                return True
            if threading.current_thread() is not threading.main_thread():
                return False
            try:
                self._lanzar, self._cortar = _preparar_los_pedidos_a_android()
            except Exception as e:
                logger.error(f"No se pudieron preparar los pedidos a Android para el servicio: {e}")
                return False
            return True

    def leer_estado(self):
        """Lo que publicó el servicio, o None si no hay nada reciente."""
        return self._leer()

    def revisar(self, estado, vinculado):
        """
        Lo llama el sondeo de la pantalla con el estado recién leído. Devuelve
        None si el servicio está publicando; si no, `(motivo, reinicio_en)`.
        Uno que detuvieron desde la pantalla queda como está.

        Un servicio que no publica está caído, salvo que la pantalla lo acabe
        de pedir: ahí se le da el plazo de gracia. En un equipo vinculado se
        le pide a Android que lo inicie, enseguida la primera vez y después
        cada vez más espaciado; `reinicio_en` son los segundos hasta el
        próximo pedido, o None mientras el último todavía puede estar
        arrancando. Solo se inicia, nunca se lo detiene: si el proceso sigue
        vivo, el pedido no hace nada.
        """
        with self._lock:
            ahora = self._reloj()
            if estado is not None:
                if self._publica_desde is None:
                    self._publica_desde = ahora
                elif ahora - self._publica_desde >= self.ESTABLE_SECONDS:
                    self._esperas.reiniciar()
                self._pedido_en = None
                return None

            self._publica_desde = None
            if service_status.parada_pedida():
                return DETENIDO, None
            arrancando = (self._pedido_en is not None
                          and ahora - self._pedido_en < self.GRACIA_SECONDS)
            if arrancando and self._pedido_por_la_pantalla:
                return INICIANDO, None
            if not vinculado:
                return CAIDO, None

            if self._proximo_inicio is None or ahora >= self._proximo_inicio:
                logger.warning("El servicio de impresión no publica su estado: "
                               "se le pide a Android que lo inicie.")
                arrancando = self._pedir(ahora, por_la_pantalla=False)
                self._proximo_inicio = ahora + self._esperas.proxima_espera()
            return CAIDO, (None if arrancando else self._proximo_inicio - ahora)

    def asegurar(self):
        """
        Al abrir la app y cada vez que vuelve al frente, que es cuando Android
        deja iniciar el servicio: que esté corriendo, salvo que lo hayan
        detenido.
        """
        if not service_status.parada_pedida():
            self.iniciar()

    def iniciar(self):
        """
        Lo piden: tocaron «Iniciar servicio» o vincularon el equipo. Si no
        publica dentro del plazo de gracia, los pedidos del sondeo arrancan
        de nuevo desde la espera mínima.
        """
        with self._lock:
            service_status.levantar_parada()
            self._proximo_inicio = None
            self._esperas.reiniciar()
            self._pedir(self._reloj(), por_la_pantalla=True)

    def _pedir(self, ahora, por_la_pantalla):
        """
        Pide el inicio en otro hilo y devuelve True si el pedido salió (o ya
        había uno en curso).
        """
        if not self.preparar():
            logger.warning("El inicio del servicio de impresión no está preparado: "
                           "se vuelve a pedir desde el hilo de la pantalla.")
            return False
        self._pedido_en = ahora
        self._pedido_por_la_pantalla = por_la_pantalla
        if self._hilo is None or not self._hilo.is_alive():
            # Con target: ver segundo_plano.en_segundo_plano.
            self._hilo = threading.Thread(target=self._pedir_inicio, daemon=True,
                                          name=HILO_DEL_PEDIDO)
            self._hilo.start()
        return True

    def _pedir_inicio(self):
        try:
            self._lanzar()
            logger.debug("Se le pidió a Android que inicie el servicio de impresión")
        except Exception as e:
            logger.warning(f"Android no inició el servicio de impresión: {e}")

    def detener(self):
        """
        Detiene el servicio y espera a que termine: no llamar desde el hilo de
        la pantalla. Termina él, así no corta un ticket por la mitad. Si no lo
        hace a tiempo (está colgado) lo termina Android.
        """
        try:
            service_status.pedir_parada()
        except OSError as e:
            logger.error(f"No se pudo dejar anotado que detuvieron el servicio: {e}")
        vence = self._reloj() + self.PLAZO_PARA_TERMINAR_SECONDS
        while self._leer() is not None:
            if self._reloj() >= vence:
                logger.warning("El servicio de impresión no terminó a tiempo: lo termina Android.")
                break
            self._dormir(0.5)
        try:
            if self.preparar():
                self._cortar()
        except Exception as e:
            logger.error(f"Android no terminó el servicio de impresión: {e}")
        service_status.clear_status()

    def reiniciar(self):
        """El reinicio remoto lo atiende el propio servicio."""


def crear(en_android):
    return ServicioAndroid() if en_android else ServicioLocal()
