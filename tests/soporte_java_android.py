# coding=utf-8
"""
El Java de la app de Android (android_src), compilado y corrido en la PC.

La app de Android tiene una parte en Java: lo que tiene que andar sin Python
(arrancar el servicio al prender el equipo, vigilar que siga corriendo, la
notificación del servicio). Acá no hay Android ni se puede compilar el APK,
pero sí probar esa lógica: se compilan las clases reales contra dobles de
Android y de python-for-android (tests/android_java) y se corren con `java`.

Los dobles anotan en un diario lo que la app le pide a Android (iniciar el
servicio, mostrar una notificación, programar un trabajo); cada programa
"Prueba..." lo imprime y el test lo lee.

Sin JDK estos tests se saltean (`JDK`).
"""

import atexit
import configparser
import functools
import json
import os
import shutil
import subprocess
import tempfile
import time

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FUENTES_ANDROID = os.path.join(RAIZ, "android_src", "com", "paxapos", "fiscalberry")
DOBLES = os.path.join(RAIZ, "tests", "android_java")
PAQUETE = "com.paxapos.fiscalberry"

JDK = bool(shutil.which("javac") and shutil.which("java"))


def fuente(nombre):
    """El texto de una clase de android_src."""
    with open(os.path.join(FUENTES_ANDROID, nombre), encoding="utf-8") as archivo:
        return archivo.read()


def _fuentes_java(carpeta):
    return sorted(os.path.join(donde, archivo)
                  for donde, _, archivos in os.walk(carpeta)
                  for archivo in archivos if archivo.endswith(".java"))


@functools.lru_cache(maxsize=None)
def clases():
    """Carpeta con todo android_src compilado contra los dobles. Se compila una
    sola vez por corrida, la usen los tests que la usen."""
    salida = tempfile.mkdtemp(prefix="fiscalberry-java-")
    atexit.register(shutil.rmtree, salida, ignore_errors=True)
    # Java 8, como el build de Android (python-for-android compila con
    # sourceCompatibility 1.8): que no se cuele sintaxis más nueva.
    resultado = subprocess.run(
        ["javac", "-nowarn", "-Xlint:-options", "--release", "8", "-encoding", "UTF-8",
         "-d", salida] + _fuentes_java(FUENTES_ANDROID) + _fuentes_java(DOBLES),
        capture_output=True, text=True)
    assert resultado.returncode == 0, resultado.stderr
    return salida


def correr_con_registro(prueba, *argumentos):
    """Corre com.paxapos.fiscalberry.<prueba> y devuelve las líneas que imprimió
    (el diario) y lo que la app escribió en el registro de Android (logcat).
    El proceso tiene que terminar bien: una excepción que se escapa es, en el
    equipo, la app cerrándose con error."""
    resultado = subprocess.run(
        ["java", "-cp", clases(), PAQUETE + "." + prueba] + [str(a) for a in argumentos],
        capture_output=True, encoding="utf-8", errors="replace", timeout=120)
    assert resultado.returncode == 0, resultado.stderr
    return resultado.stdout.splitlines(), resultado.stderr.splitlines()


def correr(prueba, *argumentos):
    """Como correr_con_registro(), solo el diario."""
    return correr_con_registro(prueba, *argumentos)[0]


class Equipo:
    """El almacenamiento privado de la app en un equipo de mentira: `files`
    (lo que devuelve Context.getFilesDir()) y, al lado, la carpeta donde Python
    guarda config.ini y el estado del servicio."""

    def __init__(self, raiz):
        self.archivos = raiz / "files"
        self.datos = raiz / "shared_prefs" / "Fiscalberry"
        self.archivos.mkdir(parents=True)
        self.datos.mkdir(parents=True)

    def escribir_config(self, texto):
        (self.datos / "config.ini").write_text(texto, encoding="utf-8")

    def vincular(self, tenant="la-parrilla"):
        """Deja el config.ini como lo escribe la app al vincular el equipo."""
        config = configparser.ConfigParser()
        config.optionxform = str
        config["SERVIDOR"] = {"uuid": "0f8fad5b-d9cb-469f-a165-70867728950e",
                              "sio_host": "https://www.paxapos.com"}
        config["Paxaprinter"] = {"alias": "paxaprinter", "tenant": tenant}
        with open(self.datos / "config.ini", "w", encoding="utf-8") as archivo:
            config.write(archivo)

    def el_servicio_escribio_su_estado_hace(self, segundos):
        """El servicio reescribe service_status.json cada pocos segundos."""
        estado = self.datos / "service_status.json"
        cuando = time.time() - segundos
        estado.write_text(json.dumps({"ts": cuando, "pid": 4321}), encoding="utf-8")
        os.utime(estado, (cuando, cuando))

    def lo_detuvieron(self):
        """Lo que deja la app cuando alguien toca «Detener servicio»."""
        (self.datos / "detenido_por_el_usuario").write_text("", encoding="utf-8")

    def sigue_detenido(self):
        return (self.datos / "detenido_por_el_usuario").exists()

    def rechazo(self):
        """Lo que quedó anotado del último arranque que Android no permitió."""
        marca = self.datos / "arranque_rechazado.json"
        return json.loads(marca.read_text(encoding="utf-8")) if marca.exists() else None
