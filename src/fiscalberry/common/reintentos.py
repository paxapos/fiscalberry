# coding=utf-8
"""
Espera entre reintentos de conexión, la misma regla para Socket.IO y MQTT.

- Crece de `minimo` a `maximo` multiplicando por `factor`. El tope es bajo a
  propósito: un equipo que imprime comandas no puede pasar minutos sin probar.
- Lleva jitter: después de un corte del servidor, todos los equipos de todos
  los locales no reintentan en el mismo segundo.
- Se puede adelantar: cuando el sistema avisa que volvió la red, la espera en
  curso se corta y la escala vuelve al mínimo.
- Se cuenta desde que empezó el intento que falló, no desde que terminó de
  fallar: contra una red que se traga los paquetes un intento tarda decenas de
  segundos en darse por vencido, y sumarle la espera entera dejaba al equipo
  casi un minuto sin probar aunque la red ya hubiera vuelto.

Quien la usa llama a `reiniciar()` cuando la conexión quedó estable, no apenas
conecta: un servidor que acepta y corta enseguida tiene que seguir subiendo la
espera en vez de recibir un intento por segundo.
"""

import random
import threading
import time

# Cada cuánto la espera mira si la adelantaron o si hay que parar.
_PASO = 0.2


class Reintentos:

    def __init__(self, minimo=1.0, maximo=30.0, factor=2.0, jitter=0.2, rng=random.random):
        self._minimo = minimo
        self._maximo = maximo
        self._factor = factor
        self._jitter = jitter
        self._rng = rng
        self._lock = threading.Lock()
        self._base = minimo
        self._vence = None
        self._adelantada = False

    def proxima_espera(self):
        """Segundos a esperar antes del próximo intento. Avanza la escala."""
        with self._lock:
            base = self._base
            self._base = min(self._base * self._factor, self._maximo)
        desvio = 1 + self._jitter * (2 * self._rng() - 1)
        return min(base * desvio, self._maximo)

    def reiniciar(self):
        """La conexión quedó estable: el próximo corte arranca de la espera mínima."""
        with self._lock:
            self._base = self._minimo

    def adelantar(self):
        """Corta la espera en curso (si la hay) y vuelve la escala al mínimo."""
        with self._lock:
            self._base = self._minimo
            if self._vence is not None:
                self._adelantada = True

    def segundos_restantes(self):
        """Cuánto falta para el próximo intento, o None si no se está esperando."""
        with self._lock:
            if self._vence is None:
                return None
            return max(0.0, self._vence - time.monotonic())

    def al_esperar(self, segundos):
        """Para quien quiera dejar en el log cuánto falta para el próximo intento."""

    def esperar(self, parar, desde=None):
        """
        Espera hasta el próximo intento. Devuelve True si `parar` (un
        threading.Event) se activó y no hay que reintentar, False si toca
        reintentar, sea porque pasó el tiempo o porque adelantaron la espera.

        `desde` es el instante (time.monotonic()) en que empezó el intento que
        acaba de fallar sin llegar a conectar; sin él la espera corre desde
        ahora, que es lo que corresponde cuando se cortó una conexión que andaba.
        """
        espera = self.proxima_espera()
        with self._lock:
            ahora = time.monotonic()
            self._vence = (ahora if desde is None else desde) + espera
            self._adelantada = False
            falta = max(0.0, self._vence - ahora)
        self.al_esperar(falta)
        try:
            while True:
                with self._lock:
                    restante = self._vence - time.monotonic()
                    if self._adelantada or restante <= 0:
                        return parar.is_set()
                if parar.wait(min(_PASO, restante)):
                    return True
        finally:
            with self._lock:
                self._vence = None
                self._adelantada = False
