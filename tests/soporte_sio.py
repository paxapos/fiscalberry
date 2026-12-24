# coding=utf-8
"""
Doble de `socketio.Client` para probar las conexiones de Socket.IO sin red.

Copia lo que hace la librería de verdad cuando se crea con `reconnection=False`
y se conecta con `wait=False`, que es como la usa Fiscalberry:

- `connect()` puede fallar o tardar, y nadie lo puede interrumpir. Vuelve
  cuando el transporte quedó abierto; la confirmación del namespace llega
  aparte, por el evento `connect`, y el rechazo por `connect_error`.
- Mientras tanto ya pueden llegar eventos (el servidor manda `start_rabbit`
  antes de confirmar el namespace).
- Cuando la conexión se corta, avisa por el evento `disconnect` y `wait()`
  retorna. No reconecta por su cuenta.
- `disconnect()` puede quedarse colgado: contra una red muerta la librería tarda
  hasta 48 segundos en volver (medido con un servidor congelado).
"""

import threading
import time


def esperar_hasta(condicion, segundos=3.0):
    """Espera a que `condicion()` sea verdadera. Devuelve si lo fue."""
    limite = time.monotonic() + segundos
    while time.monotonic() < limite:
        if condicion():
            return True
        time.sleep(0.01)
    return bool(condicion())


class ClienteFalso:
    creados = []
    # Se llama dentro de connect() con el cliente: puede lanzar, demorar o
    # entregar eventos, como haría el servidor durante el saludo.
    al_conectar = None
    transporte = "websocket"
    # En False el servidor no confirma el namespace hasta que el test llame a
    # `confirmar_namespace()`.
    confirma_el_namespace = True
    # Si es un Event, disconnect() no vuelve hasta que se active (red muerta).
    desconexion_colgada = None

    @classmethod
    def reiniciar(cls):
        cls.creados = []
        cls.al_conectar = None
        cls.transporte = "websocket"
        cls.confirma_el_namespace = True
        cls.desconexion_colgada = None

    def __init__(self, **opciones):
        self.opciones = opciones
        self.connected = False
        self.handlers = {}
        self.connect_url = None
        self.connect_kwargs = None
        self.disconnect_calls = 0
        self._termino = threading.Event()
        ClienteFalso.creados.append(self)

    def event(self, namespace=None):
        def decorador(fn):
            self.handlers[fn.__name__] = fn
            return fn

        return decorador

    def connect(self, url, **kwargs):
        self.connect_url = url
        self.connect_kwargs = kwargs
        gancho = ClienteFalso.al_conectar
        if gancho is not None:
            gancho(self)
        self.connected = True
        if ClienteFalso.confirma_el_namespace:
            self.confirmar_namespace()

    def transport(self):
        return ClienteFalso.transporte

    def wait(self):
        self._termino.wait()

    def disconnect(self):
        self.disconnect_calls += 1
        estaba_conectado, self.connected = self.connected, False
        if estaba_conectado:
            self._avisar("disconnect", "client disconnect")
        colgada = ClienteFalso.desconexion_colgada
        if colgada is not None:
            colgada.wait()
        self._termino.set()

    # --- lo que hace el otro extremo ---------------------------------------

    def confirmar_namespace(self):
        self._avisar("connect")

    def rechazar_namespace(self, motivo):
        self._avisar("connect_error", motivo)

    def cortar(self, motivo="transport error"):
        """La conexión se cayó: el servidor cerró o la red dejó de responder."""
        self.connected = False
        self._avisar("disconnect", motivo)
        self._termino.set()

    def morir_en_silencio(self):
        """Los hilos de la librería terminaron sin avisar por `disconnect`."""
        self._termino.set()

    def recibir(self, evento, *args):
        return self.handlers[evento](*args)

    def _avisar(self, evento, *args):
        handler = self.handlers.get(evento)
        if handler is not None:
            handler(*args)


class MqttFalso:
    """El contrato de RabbitMQProcessHandler que usa el ServiceController."""

    def __init__(self):
        self.conectado = False
        self.necesita = False
        self.adelantos = []
        self.reconexiones = []
        self.stops = 0
        self.revisiones = 0

    def revivir(self):
        self.revisiones += 1

    def estado(self):
        return {
            "estado": "conectado" if self.conectado else "esperando",
            "desde": 1700000000.0,
            "ultimo_error": None,
            "proximo_intento_en": None if self.conectado else 4.2,
            "reconexiones": 0,
            "ultimo_mensaje": None,
        }

    def esta_conectado(self):
        return self.conectado

    def necesita_credenciales(self):
        return self.necesita

    def adelantar_reintento(self, motivo):
        self.adelantos.append(motivo)

    def reconectar(self, motivo):
        self.reconexiones.append(motivo)

    def stop(self, timeout=5):
        self.stops += 1


class SioFalso:
    """
    Lo que el ServiceController usa de FiscalberrySio. Cada start() es un
    intento: corre `al_intentar(sio)` en un hilo, y por defecto falla enseguida.
    """

    def __init__(self):
        self.rabbit_handler = MqttFalso()
        self.intentos = 0
        self.reconectados = []
        self.stops = 0
        self.conectado = False
        self.transporte = None
        self.ultimo_error = None
        self.ultima_duracion = 0.0
        self.esperando_start_rabbit = None
        self.al_intentar = None
        self.soltar = threading.Event()

    def start(self):
        self.intentos += 1
        hilo = threading.Thread(target=self._intento, daemon=True)
        hilo.start()
        return hilo

    def _intento(self):
        if self.al_intentar is not None:
            self.al_intentar(self)

    def conectar_hasta_que_suelten(self):
        """Un `al_intentar` que deja la conexión establecida hasta `soltar`."""
        def intento(sio):
            sio.conectado, sio.transporte = True, "websocket"
            sio.soltar.wait(timeout=5)
            sio.conectado, sio.transporte = False, None

        self.al_intentar = intento

    def estado(self):
        return {
            "conectado": self.conectado,
            "desde": 1700000000.0 if self.conectado else None,
            "transporte": self.transporte,
            "reconexiones": 0,
            "ultimo_error": self.ultimo_error,
        }

    def duracion_de_la_ultima_conexion(self):
        return self.ultima_duracion

    def segundos_esperando_start_rabbit(self):
        return self.esperando_start_rabbit

    def reconectar(self, motivo):
        self.reconectados.append(motivo)

    def stop(self):
        self.stops += 1
        self.soltar.set()


class ConfigFalso:
    def __init__(self, adoptado=True, valores=None):
        self.adoptado = adoptado
        self._valores = valores or {}

    def get(self, seccion, clave, fallback=None):
        return self._valores.get((seccion, clave), fallback)

    def is_comercio_adoptado(self):
        return self.adoptado
