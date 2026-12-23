#!/usr/bin/env python3
"""
Impresora de red de mentira: escucha en un puerto TCP (como el 9100 de una
térmica) y anota lo que le mandan. No contesta nada.

Cada conexión es un ticket. Eventos que anota: `arranque`, `ticket_abierto`
(al aceptar la conexión) y `ticket` (cuando la conexión termina), con los
bytes recibidos en `datos` (base64), su `texto` si es legible y `cierre`:
`fin` si quien imprime cerró bien, `corte` si la conexión se cortó.

    python build_tools/servidores_de_prueba/impresora.py --host 0.0.0.0 \\
        --puerto 9100 --eventos impresora.jsonl
"""

import argparse
import base64
import os
import socket
import sys
import threading

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from servidores_de_prueba.eventos import Registro


def atender(conexion, origen, numero, registro):
    registro.anotar("ticket_abierto", n=numero, origen=f"{origen[0]}:{origen[1]}")
    recibido = bytearray()
    cierre = "fin"
    try:
        while True:
            parte = conexion.recv(65536)
            if not parte:
                break
            recibido.extend(parte)
    except OSError:
        cierre = "corte"
    finally:
        conexion.close()
    registro.anotar(
        "ticket", n=numero, bytes=len(recibido), cierre=cierre,
        datos=base64.b64encode(bytes(recibido)).decode("ascii"),
        texto=bytes(recibido).decode("utf-8", "replace"))


def leer_opciones(argv=None):
    parser = argparse.ArgumentParser(
        description="Impresora de red de mentira: anota cada ticket que recibe.")
    parser.add_argument("--host", default="127.0.0.1",
                        help="dirección en la que escucha (0.0.0.0 para un emulador)")
    parser.add_argument("--puerto", type=int, default=9100)
    parser.add_argument("--eventos", default=None,
                        help="archivo de eventos (JSON por línea); sin esto, a la salida estándar")
    return parser.parse_args(argv)


def main(argv=None):
    opciones = leer_opciones(argv)
    registro = Registro(opciones.eventos)
    servidor = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    servidor.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    servidor.bind((opciones.host, opciones.puerto))
    servidor.listen(64)
    registro.anotar("arranque", servidor="impresora", host=opciones.host,
                    puerto=servidor.getsockname()[1], pid=os.getpid())
    numero = 0
    try:
        while True:
            conexion, origen = servidor.accept()
            numero += 1
            threading.Thread(target=atender, args=(conexion, origen, numero, registro),
                             daemon=True).start()
    except KeyboardInterrupt:
        pass
    finally:
        servidor.close()


if __name__ == "__main__":
    main()
