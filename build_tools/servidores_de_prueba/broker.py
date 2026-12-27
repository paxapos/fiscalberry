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
    ("mqtt_entrada", re.compile(r"New connection from (?P<origen>\S+) on port (?P<puerto>\d+)")),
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
        if evento == "mqtt_entrada":
            # Todavía no se sabe quién es: lo dice el `mqtt_conexion` del mismo origen.
            return evento, {"origen": encontrado.group("origen"),
                            "puerto": int(encontrado.group("puerto")), "linea": texto}
        datos = {"cliente": encontrado.group("cliente"), "linea": texto}
        if evento == "mqtt_conexion":
            datos["origen"] = encontrado.group("origen")
            datos["keepalive"] = int(encontrado.group("keepalive"))
            datos["sesion_limpia"] = encontrado.group("limpia") == "1"
        return evento, datos
    return "mqtt_log", {"linea": texto}


def buscar_openssl():
    """La ruta del ejecutable de openssl, o None si no está instalado."""
    return shutil.which("openssl")


def _openssl(carpeta, *argumentos):
    resultado = subprocess.run(
        [buscar_openssl(), *argumentos], cwd=carpeta, capture_output=True, text=True)
    if resultado.returncode != 0:
        sys.exit(f"openssl {argumentos[0]} falló:\n{resultado.stderr}")


def hacer_certificados(carpeta, direcciones):
    """
    Deja en `carpeta` una autoridad certificante propia (`ca.pem`) y el
    certificado del broker firmado por ella (`servidor.pem`, `servidor.key`),
    válido para las `direcciones` por las que lo ven los equipos.

    Como un broker de producción con una CA que no es pública: el equipo solo
    lo acepta si el servidor le manda esa CA. Queda además `otra-ca.pem`, una
    autoridad que no firmó nada, para comprobar que con ella no lo acepta.
    """
    with open(os.path.join(carpeta, "ca.cnf"), "w", encoding="utf-8") as archivo:
        archivo.write(
            "[req]\ndistinguished_name = nombre\nx509_extensions = de_ca\nprompt = no\n"
            "[nombre]\nCN = CA de prueba de Fiscalberry\n"
            "[de_ca]\nbasicConstraints = critical,CA:TRUE\n"
            "keyUsage = critical,keyCertSign,cRLSign\nsubjectKeyIdentifier = hash\n")
    with open(os.path.join(carpeta, "servidor.cnf"), "w", encoding="utf-8") as archivo:
        archivo.write(
            "basicConstraints = CA:FALSE\nkeyUsage = critical,digitalSignature,keyEncipherment\n"
            "extendedKeyUsage = serverAuth\nsubjectKeyIdentifier = hash\n"
            "authorityKeyIdentifier = keyid\n"
            "subjectAltName = " + ",".join(f"IP:{direccion}" for direccion in direcciones) + "\n")
    for autoridad in ("ca", "otra-ca"):
        _openssl(carpeta, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                 "-config", "ca.cnf", "-keyout", f"{autoridad}.key", "-out", f"{autoridad}.pem")
    _openssl(carpeta, "req", "-new", "-newkey", "rsa:2048", "-nodes",
             "-subj", "/CN=Broker de prueba de Fiscalberry",
             "-keyout", "servidor.key", "-out", "servidor.csr")
    _openssl(carpeta, "x509", "-req", "-in", "servidor.csr", "-CA", "ca.pem", "-CAkey", "ca.key",
             "-CAcreateserial", "-days", "2", "-extfile", "servidor.cnf", "-out", "servidor.pem")
    return os.path.join(carpeta, "ca.pem")


def _configuracion(opciones, carpeta):
    lineas = [
        f"listener {opciones.puerto} {opciones.host}",
        "allow_anonymous true",
        # Sin esto mosquitto, corrido como root, cambia de usuario y no puede
        # escribir en la carpeta de trabajo.
        f"user {pwd.getpwuid(os.geteuid()).pw_name}",
        # Por la salida de errores, que no se acumula: por la estándar, hacia
        # otro programa, las versiones viejas de mosquitto entregan el log tarde.
        "log_dest stderr",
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
    if opciones.tls_puerto:
        # Al final: el certificado es de la puerta que se declara justo antes.
        lineas += [f"listener {opciones.tls_puerto} {opciones.host}",
                   f"certfile {carpeta}/servidor.pem", f"keyfile {carpeta}/servidor.key"]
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
    parser.add_argument("--tls-puerto", type=int, default=None,
                        help="escuchar además por TLS en este puerto, con una CA propia "
                             "que queda en <carpeta>/ca.pem")
    parser.add_argument("--tls-direccion", action="append", default=None,
                        help="dirección por la que los equipos ven al broker, para el "
                             "certificado (se puede repetir; default: 127.0.0.1)")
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
    if opciones.tls_puerto:
        if buscar_openssl() is None:
            sys.exit("No se encontró openssl, que hace falta para --tls-puerto.")
        hacer_certificados(carpeta, opciones.tls_direccion or ["127.0.0.1"])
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
