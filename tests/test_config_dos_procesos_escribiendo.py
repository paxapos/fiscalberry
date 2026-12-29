# coding=utf-8
"""
Dos procesos escribiendo el config.ini a la vez.

En Android la pantalla y el servicio de impresión escriben el mismo archivo:
el servicio cuando el servidor vincula, desvincula o reconfigura el equipo; la
pantalla mientras espera la vinculación. Cuando coincidían pasaban dos cosas:

- Cada escritura dejaba un respaldo `config.ini.bak` con el mismo nombre en
  los dos procesos. Uno le borraba el respaldo al otro, y ese `set()` fallaba
  sin guardar nada (o restauraba un respaldo ajeno, deshaciendo lo último que
  había escrito el otro).
- Entre que un proceso leía el archivo y lo volvía a escribir, el otro podía
  escribir lo suyo, y se perdía.

Ahora hay un solo escritor por vez, también entre procesos, y no hay respaldo:
el archivo se reemplaza entero, así que nunca queda a medias.
"""

import configparser
import os
import subprocess
import sys
import threading
import time

import pytest

from fiscalberry.common import Configberry as modulo
from fiscalberry.common.Configberry import Configberry

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
ESCRITURAS = 150

OTRO_PROCESO = """
import sys
from fiscalberry.common.Configberry import Configberry
config = Configberry()
print("listo", flush=True)
sys.stdin.readline()
fallidas = [i for i in range({escrituras}) if not config.set("DelOtro", {{"clave%d" % i: "x"}})]
print(fallidas, flush=True)
"""


@pytest.fixture
def config(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    Configberry._instance = None
    yield Configberry()
    Configberry._instance = None


def _en_disco(config):
    parser = configparser.ConfigParser()
    parser.optionxform = str
    parser.read(config.getConfigFIle())
    return parser


def _tomar_el_candado(config):
    """Como lo tiene tomado otro proceso mientras escribe."""
    import fcntl

    archivo = open(config.getConfigFIle() + ".lock", "a+")
    fcntl.flock(archivo, fcntl.LOCK_EX)
    return archivo


@pytest.mark.skipif(sys.platform == "win32", reason="en Windows hay un solo proceso")
def test_dos_procesos_escribiendo_a_la_vez_no_pierden_nada(config):
    otro = subprocess.Popen(
        [sys.executable, "-c", OTRO_PROCESO.format(escrituras=ESCRITURAS)],
        env=dict(os.environ, PYTHONPATH=SRC), text=True,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        while otro.stdout.readline().strip() != "listo":
            assert otro.poll() is None, otro.stderr.read()
        otro.stdin.write("ya\n")
        otro.stdin.flush()

        fallidas = [i for i in range(ESCRITURAS)
                    if not config.set("DeEste", {"clave%d" % i: "x"})]

        salida, errores = otro.communicate(timeout=60)
    finally:
        otro.kill()

    assert fallidas == []
    assert salida.strip().splitlines()[-1] == "[]", errores[-2000:]
    en_disco = _en_disco(config)
    assert len(en_disco.options("DeEste")) == ESCRITURAS
    assert len(en_disco.options("DelOtro")) == ESCRITURAS
    assert len(config.get_actual_config()["DelOtro"]) == ESCRITURAS


def test_guardar_no_deja_ni_usa_un_respaldo(config):
    respaldo = config.getConfigFIle() + ".bak"
    with open(respaldo, "w") as ajeno:
        ajeno.write("[SERVIDOR]\nuuid = el-de-otro\n")

    assert config.set("Cocina", {"driver": "Network"}) is True
    config.delete_section("Cocina")
    config.storeConfig()

    with open(respaldo) as ajeno:
        assert "el-de-otro" in ajeno.read(), "no es de este proceso: no se toca"
    assert _en_disco(config).get("SERVIDOR", "uuid") != "el-de-otro"


def test_si_no_se_pudo_escribir_el_archivo_queda_como_estaba(config, monkeypatch):
    antes = open(config.getConfigFIle()).read()

    def disco_lleno(*_a, **_kw):
        raise OSError("No space left on device")

    monkeypatch.setattr(modulo.os, "replace", disco_lleno)

    assert config.set("Cocina", {"driver": "Network"}) is False

    assert open(config.getConfigFIle()).read() == antes
    assert "Cocina" not in config.get_actual_config()
    assert [n for n in os.listdir(os.path.dirname(config.getConfigFIle()))
            if n.endswith((".tmp", ".bak"))] == []


@pytest.mark.skipif(sys.platform == "win32", reason="usa fcntl")
def test_mientras_el_otro_proceso_escribe_este_espera_su_turno(config):
    candado = _tomar_el_candado(config)
    guardado = []
    hilo = threading.Thread(
        target=lambda: guardado.append(config.set("Cocina", {"driver": "Network"})))

    hilo.start()
    hilo.join(timeout=0.3)
    assert guardado == [], "todavía es el turno del otro"

    candado.close()
    hilo.join(timeout=5)

    assert guardado == [True]
    assert _en_disco(config).get("Cocina", "driver") == "Network"


@pytest.mark.skipif(sys.platform == "win32", reason="usa fcntl")
def test_esperar_el_turno_no_frena_a_quien_lee(config):
    """La pantalla lee el config cada 2 s desde su hilo: no puede quedar
    esperando a que el otro proceso termine de escribir."""
    candado = _tomar_el_candado(config)
    hilo = threading.Thread(target=lambda: config.set("Cocina", {"driver": "Network"}))
    hilo.start()
    try:
        time.sleep(0.05)
        inicio = time.monotonic()
        uuid = config.get("SERVIDOR", "uuid")
        config.refrescar()
        vinculado = config.is_comercio_adoptado()
        demora = time.monotonic() - inicio
    finally:
        candado.close()
        hilo.join(timeout=5)

    assert uuid and vinculado is False
    assert demora < 0.2


@pytest.mark.skipif(sys.platform == "win32", reason="usa fcntl")
def test_si_el_otro_proceso_no_suelta_el_turno_se_escribe_igual_pasado_el_plazo(
        config, monkeypatch, caplog):
    """Un proceso congelado con el turno tomado no puede dejar a este sin
    guardar para siempre: el archivo igual se reemplaza entero."""
    monkeypatch.setattr(modulo, "PLAZO_DEL_TURNO_SECONDS", 0.2)
    candado = _tomar_el_candado(config)
    try:
        inicio = time.monotonic()
        with caplog.at_level("WARNING"):
            guardado = config.set("Cocina", {"driver": "Network"})
        demora = time.monotonic() - inicio
    finally:
        candado.close()

    assert guardado is True
    assert 0.2 <= demora < 2
    assert "Otro proceso tiene tomado el config" in caplog.text
    assert _en_disco(config).get("Cocina", "driver") == "Network"


def test_quien_escucha_los_cambios_puede_escribir_sin_trabarse(config):
    """Un aviso de cambio que guarda algo más: no se espera a sí mismo."""
    def completar(datos):
        if "Cocina" in datos and "Barra" not in datos:
            config.set("Barra", {"driver": "Network"})

    config.add_listener(completar)
    hilo = threading.Thread(target=lambda: config.set("Cocina", {"driver": "Network"}))
    hilo.start()
    hilo.join(timeout=5)

    assert not hilo.is_alive()
    assert {"Cocina", "Barra"} <= set(_en_disco(config).sections())


@pytest.mark.skipif(sys.platform == "win32", reason="usa fcntl")
def test_los_avisos_de_cambio_llegan_sin_el_turno_tomado(config):
    """Lo que hagan los que escuchan no demora al otro proceso."""
    import fcntl

    libre = []

    def probar(_datos):
        with open(config.getConfigFIle() + ".lock", "a+") as archivo:
            try:
                fcntl.flock(archivo, fcntl.LOCK_EX | fcntl.LOCK_NB)
                libre.append(True)
            except OSError:
                libre.append(False)

    config.add_listener(probar)
    config.set("Cocina", {"driver": "Network"})
    config.delete_section("Cocina")

    assert libre == [True, True]
