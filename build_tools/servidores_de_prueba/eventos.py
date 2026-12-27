"""
El registro de eventos de los servidores de prueba: un archivo de texto con un
objeto JSON por línea, `{"t": <epoch>, "ev": <nombre>, ...}`.

Es lo que miran los tests (y quien corra los servidores a mano junto a un
emulador) para saber qué pasó de verdad del lado del servidor.
"""

import json
import sys
import threading
import time


class Registro:
    """Anota eventos en `ruta`; sin ruta, en la salida estándar."""

    def __init__(self, ruta=None):
        self._ruta = ruta
        self._lock = threading.Lock()

    def anotar(self, evento, **datos):
        linea = json.dumps(dict(datos, t=round(time.time(), 3), ev=evento),
                           ensure_ascii=False, sort_keys=True)
        with self._lock:
            if self._ruta is None:
                sys.stdout.write(linea + "\n")
                sys.stdout.flush()
                return
            # Abrir y cerrar en cada evento: quien lee el archivo ve cada línea
            # entera apenas se anota, también si a este proceso lo matan.
            with open(self._ruta, "a", encoding="utf-8") as archivo:
                archivo.write(linea + "\n")


def leer(ruta, evento=None):
    """Los eventos anotados en `ruta`, en orden. Con `evento`, solo los de ese nombre."""
    eventos = []
    try:
        with open(ruta, encoding="utf-8") as archivo:
            for linea in archivo:
                # La última línea puede estar a medio escribir.
                if not linea.endswith("\n"):
                    break
                try:
                    dato = json.loads(linea)
                except ValueError:
                    continue
                if evento is None or dato.get("ev") == evento:
                    eventos.append(dato)
    except FileNotFoundError:
        pass
    return eventos
