#!/usr/bin/env python3
"""
Lanza un broker MQTT de verdad (mosquitto) para las pruebas de conexión.

Arma su configuración, lo corre y pasa su log a eventos. El broker muere con
este proceso, también si a este lo matan con SIGKILL: matar al lanzador es
matar al broker.

mosquitto no habla AMQP: el equipo que se conecte tiene que tener
`[RabbitMq] create_amqp_binding = false` en su config.ini.

Eventos que anota: `arranque` y uno por cada línea del log de mosquitto, con
la línea en `linea` y, cuando se reconoce, `ev` y `cliente`:

- `mqtt_conexion`: un cliente se presentó (`keepalive`, `sesion_limpia`).
- `mqtt_desconexion`: un cliente se fue o se le cortó la conexión.
- `mqtt_vencido`: el broker lo dio por muerto porque no mandó nada a tiempo.
- `mqtt_reemplazo`: llegó otro cliente con el mismo id y el broker cerró al
  anterior (dos procesos peleando por el mismo id se ven acá).
- `mqtt_suscripcion`, `mqtt_publicado` (mensaje recibido de un cliente),
  `mqtt_entregado` (mensaje enviado a un cliente) y `mqtt_confirmado` (PUBACK
  de un cliente).
- `mqtt_log`: cualquier otra línea.

    sudo apt-get install -y mosquitto
    python build_tools/servidores_de_prueba/broker.py --host 0.0.0.0 \\
        --puerto 1883 --eventos broker.jsonl
"""

import argparse
import ctypes
import os
import pwd
import re
import shutil
import signal
import subprocess
import sys
import tempfile

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from servidores_de_prueba.eventos import Registro

_PR_SET_PDEATHSIG = 1

# (evento, expresión sobre la línea de mosquitto sin su marca de tiempo)
_LINEAS = [
    ("mqtt_conexion", re.compile(
        r"New client connected from (?P<origen>\S+) as (?P<cliente>\S+) "
        r"\(p\d+, c(?P<limpia>\d), k(?P<keepalive>\d+)")),
    ("mqtt_reemplazo", re.compile(
        r"Client (?P<cliente>\S+) already connected, closing old connection")),
    ("mqtt_vencido", re.compile(r"Client (?P<cliente>\S+) has exceeded timeout")),
    ("mqtt_desconexion", re.compile(
        r"Client (?P<cliente>\S+) (?:closed its connection|disconnected)")),
    ("mqtt_suscripcion", re.compile(r"Received SUBSCRIBE from (?P<cliente>\S+)")),
    ("mqtt_publicado", re.compile(r"Received PUBLISH from (?P<cliente>\S+)")),
    ("mqtt_entregado", re.compile(r"Sending PUBLISH to (?P<cliente>\S+)")),
    ("mqtt_confirmado", re.compile(r"Received PUBACK from (?P<cliente>\S+)")),
]


def buscar_mosquitto():
    """La ruta del ejecutable de mosquitto, o None si no está instalado."""
    return (shutil.which("mosquitto")
            or next((ruta for ruta in ("/usr/sbin/mosquitto", "/usr/local/sbin/mosquitto",
                                       "/opt/homebrew/sbin/mosquitto")
                     if os.access(ruta, os.X_OK)), None))


def interpretar(linea):
    """Pasa una línea del log de mosquitto a `(evento, datos)`."""
    texto = linea.split(": ", 1)[1] if re.match(r"^\S+: ", linea) else linea
    for evento, expresion in _LINEAS:
        encontrado = expresion.search(texto)
        if not encontrado:
            continue
        datos = {"cliente": encontrado.group("cliente"), "linea": texto}
        if evento == "mqtt_conexion":
            datos["origen"] = encontrado.group("origen")
            datos["keepalive"] = int(encontrado.group("keepalive"))
            datos["sesion_limpia"] = encontrado.group("limpia") == "1"
        return evento, datos
    return "mqtt_log", {"linea": texto}


def _configuracion(opciones, carpeta):
    lineas = [
        f"listener {opciones.puerto} {opciones.host}",
        "allow_anonymous true",
        # Sin esto mosquitto, corrido como root, cambia de usuario y no puede
        # escribir en la carpeta de trabajo.
        f"user {pwd.getpwuid(os.geteuid()).pw_name}",
        "log_dest stdout",
        "log_type all",
        "connection_messages true",
        "log_timestamp true",
        "log_timestamp_format %Y-%m-%dT%H:%M:%S",
    ]
    if opciones.persistente:
        # Las sesiones (y lo que quedó sin entregar) sobreviven a un reinicio
        # del broker, como las colas durables de RabbitMQ.
        lineas += ["persistence true", f"persistence_location {carpeta}/",
                   "autosave_interval 1", "autosave_on_changes false"]
    else:
        lineas.append("persistence false")
    ruta = os.path.join(carpeta, "mosquitto.conf")
    with open(ruta, "w", encoding="utf-8") as archivo:
        archivo.write("\n".join(lineas) + "\n")
    return ruta


def _morir_con_el_lanzador():
    try:
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(_PR_SET_PDEATHSIG, signal.SIGKILL)
    except OSError:
        pass


def leer_opciones(argv=None):
    parser = argparse.ArgumentParser(
        description="Lanza mosquitto para las pruebas de conexión y pasa su log a eventos.")
    parser.add_argument("--host", default="127.0.0.1",
                        help="dirección en la que escucha (0.0.0.0 para un emulador)")
    parser.add_argument("--puerto", type=int, default=1883)
    parser.add_argument("--carpeta", default=None,
                        help="dónde dejar la configuración y los datos (default: una temporal)")
    parser.add_argument("--persistente", action="store_true",
                        help="las sesiones sobreviven a un reinicio del broker (usar con --carpeta)")
    parser.add_argument("--eventos", default=None,
                        help="archivo de eventos (JSON por línea); sin esto, a la salida estándar")
    return parser.parse_args(argv)


def main(argv=None):
    opciones = leer_opciones(argv)
    ejecutable = buscar_mosquitto()
    if ejecutable is None:
        sys.exit("No se encontró mosquitto. Instalarlo con: sudo apt-get install -y mosquitto")

    carpeta = opciones.carpeta or tempfile.mkdtemp(prefix="broker-de-prueba-")
    os.makedirs(carpeta, exist_ok=True)
    registro = Registro(opciones.eventos)
    proceso = subprocess.Popen(
        [ejecutable, "-c", _configuracion(opciones, carpeta)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
        preexec_fn=_morir_con_el_lanzador)
    registro.anotar("arranque", servidor="broker", host=opciones.host, puerto=opciones.puerto,
                    pid=os.getpid(), pid_de_mosquitto=proceso.pid, carpeta=carpeta)

    def terminar(*_):
        proceso.terminate()

    signal.signal(signal.SIGTERM, terminar)
    signal.signal(signal.SIGINT, terminar)
    for linea in proceso.stdout:
        evento, datos = interpretar(linea.rstrip("\n"))
        registro.anotar(evento, **datos)
    sys.exit(proceso.wait())


if __name__ == "__main__":
    main()
