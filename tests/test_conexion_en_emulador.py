# coding=utf-8
"""
Las piezas de la prueba de conexión en el emulador que se pueden probar sin
emulador (build_tools/probar_conexion_en_emulador.py): cómo se apunta la app a
los servidores de prueba y cómo se lee, por adb, lo que la app dice de sí misma.

Las partes de la prueba que valen para cualquier equipo corren contra un
Fiscalberry de escritorio en tests/integracion/test_etapa_de_conexion.py.
"""

import configparser
import json
import os
import sys

import pytest

_RAIZ = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(_RAIZ, "build_tools"))

import probar_conexion_en_emulador as prueba  # noqa: E402

CONFIG = "/data/data/com.paxapos.fiscalberry/shared_prefs/Fiscalberry/config.ini"
ESTADO = "/data/data/com.paxapos.fiscalberry/shared_prefs/Fiscalberry/service_status.json"

# El config.ini como lo deja la app recién instalada, más la vinculación de
# mentira que le agrega probar_en_emulador.sh.
CONFIG_DE_LA_APP = """[SERVIDOR]
uuid = 0b1c2d3e-aaaa-bbbb-cccc-000000000001
sio_host = https://beta.paxapos.com
sio_password =
verify_ssl = true

[Paxaprinter]
tenant = emulador-ci
"""


def _leer(texto):
    config = configparser.ConfigParser()
    config.optionxform = str
    config.read_string(texto)
    return config


# ---------------------------------------------------------------------------
# config.ini
# ---------------------------------------------------------------------------

def test_la_app_queda_apuntada_a_los_servidores_de_prueba():
    nuevo = prueba.config_para_la_prueba(CONFIG_DE_LA_APP, "http://10.0.2.2:8080", "10.0.2.2", 9100)

    config = _leer(nuevo)
    assert config["SERVIDOR"]["sio_host"] == "http://10.0.2.2:8080"
    # La identidad del equipo es la que ya tenía.
    assert config["SERVIDOR"]["uuid"] == "0b1c2d3e-aaaa-bbbb-cccc-000000000001"
    assert config["SERVIDOR"]["verify_ssl"] == "true"
    assert config["Paxaprinter"]["tenant"] == "emulador-ci"
    # mosquitto no habla AMQP.
    assert config["RabbitMq"]["create_amqp_binding"] == "false"
    assert dict(config["caja"]) == {"driver": "Network", "host": "10.0.2.2", "port": "9100"}


def test_el_host_se_cambia_en_su_lugar_y_no_queda_otra_seccion_servidor():
    """Agregar una segunda [SERVIDOR] al final rompe la lectura del config."""
    nuevo = prueba.config_para_la_prueba(CONFIG_DE_LA_APP, "http://10.0.2.2:8080", "10.0.2.2", 9100)

    assert nuevo.count("[SERVIDOR]") == 1
    assert nuevo.count("sio_host") == 1
    assert nuevo.count("[Paxaprinter]") == 1
    assert "beta.paxapos.com" not in nuevo
    # El resto de la sección queda como estaba, en el mismo orden.
    assert nuevo.startswith(
        "[SERVIDOR]\nuuid = 0b1c2d3e-aaaa-bbbb-cccc-000000000001\n"
        "sio_host = http://10.0.2.2:8080\nsio_password =\nverify_ssl = true\n")


def test_apuntar_dos_veces_deja_lo_mismo():
    una = prueba.config_para_la_prueba(CONFIG_DE_LA_APP, "http://10.0.2.2:8080", "10.0.2.2", 9100)
    dos = prueba.config_para_la_prueba(una, "http://10.0.2.2:8080", "10.0.2.2", 9100)
    assert una == dos


def test_una_clave_nueva_va_al_final_de_su_seccion():
    texto = "[SERVIDOR]\nuuid = abc\n\n[Paxaprinter]\ntenant = x\n"
    nuevo = prueba.poner_en_config(texto, "SERVIDOR", {"sio_host": "http://10.0.2.2:1"})
    assert nuevo == "[SERVIDOR]\nuuid = abc\nsio_host = http://10.0.2.2:1\n\n[Paxaprinter]\ntenant = x\n"


def test_se_lee_una_clave_de_su_seccion_y_no_de_otra():
    texto = "[A]\nhost = uno\n[B]\nhost=dos\n"
    assert prueba.leer_de_config(texto, "B", "host") == "dos"
    assert prueba.leer_de_config(texto, "A", "host") == "uno"
    assert prueba.leer_de_config(texto, "A", "port") is None
    assert prueba.leer_de_config(texto, "C", "host") is None


# ---------------------------------------------------------------------------
# adb
# ---------------------------------------------------------------------------

# `ps` en Android 7 (sin -A) y en Android 8 o más (con -A): el PID es la
# segunda columna y el nombre del proceso, la última.
PS_ANDROID_7 = """USER      PID   PPID  VSIZE  RSS   WCHAN              PC  NAME
root      1     0     9544   1612  SyS_epoll_ 0000000000 S /init
u0_a64    3310  1255  1570540 91288 SyS_epoll_ 0000000000 S com.paxapos.fiscalberry
u0_a64    3391  1255  1305232 60844 futex_wait 0000000000 S com.paxapos.fiscalberry:service_fiscalberryservice
"""
PS_ANDROID_11 = """USER           PID  PPID     VSZ    RSS WCHAN            ADDR S NAME
root             1     0 10782796  9692 do_epoll_wait       0 S init
u0_a153       4021   291 13604004 131492 do_epoll_wait      0 S com.paxapos.fiscalberry
u0_a153       4102   291 13290180  84620 futex_wait_queue_me 0 S com.paxapos.fiscalberry:service_fiscalberryservice
"""


@pytest.mark.parametrize("salida", [PS_ANDROID_7, PS_ANDROID_11])
def test_los_procesos_de_la_app_se_reconocen_en_la_salida_de_ps(salida):
    procesos = prueba.procesos_en(salida)
    assert procesos[prueba.PROCESO_UI] in (3310, 4021)
    assert procesos[prueba.PROCESO_SERVICIO] in (3391, 4102)
    assert "NAME" not in procesos


class AdbDeMentira:
    """Un equipo con un config.ini, un archivo de estado y procesos."""

    def __init__(self, config=CONFIG_DE_LA_APP, run_as=True):
        self.archivos = {CONFIG: config}
        self.duenos = {CONFIG: "u0_a153"}
        self.ps = PS_ANDROID_11
        self.reloj = 1000.0
        self.run_as = run_as
        self.comandos = []

    def shell(self, comando, limite=60, entrada=None):
        self.comandos.append(comando)
        if comando == "getprop ro.build.version.sdk":
            return "30\n"
        if comando.startswith("run-as "):
            if self.run_as:
                self.archivos[CONFIG] = entrada.decode()
            return "" if self.run_as else "run-as: package not debuggable"
        if comando.startswith("cat > "):
            self.archivos[CONFIG] = entrada.decode()
            return ""
        if comando.startswith("ls -l "):
            return f"-rw------- 1 {self.duenos[CONFIG]} {self.duenos[CONFIG]} 120 2026-12-23 {CONFIG}\n"
        if comando.startswith(f"cat '{CONFIG}'"):
            return self.archivos[CONFIG]
        if "service_status.json" in comando:
            return (self.archivos.get(ESTADO, "") + "\n" + prueba._MARCA + "\n"
                    + f"{int(self.reloj)}\n" + prueba._MARCA + "\n" + self.ps)
        if comando == prueba._PS:
            return self.ps
        return ""


@pytest.fixture
def adb():
    return AdbDeMentira()


def test_el_config_lo_escribe_la_propia_app(adb):
    equipo = prueba.EquipoAndroid(adb, CONFIG)

    equipo.apuntar_a("http://10.0.2.2:8080", 9100)

    assert equipo.uuid == "0b1c2d3e-aaaa-bbbb-cccc-000000000001"
    assert equipo.cliente_mqtt == "fiscalberry-0b1c2d3e-aaaa-bbbb-cccc-000000000001"
    assert _leer(adb.archivos[CONFIG])["SERVIDOR"]["sio_host"] == "http://10.0.2.2:8080"
    escrituras = [c for c in adb.comandos if "cat > " in c]
    assert len(escrituras) == 1 and escrituras[0].startswith("run-as com.paxapos.fiscalberry ")


def test_sin_run_as_se_escribe_sobre_el_mismo_archivo():
    adb = AdbDeMentira(run_as=False)
    equipo = prueba.EquipoAndroid(adb, CONFIG)

    equipo.apuntar_a("http://10.0.2.2:8080", 9100)

    assert _leer(adb.archivos[CONFIG])["caja"]["port"] == "9100"
    # Sobre el archivo que ya estaba (no uno nuevo movido encima): conserva dueño y etiqueta.
    assert adb.comandos[-3] == f"cat > '{CONFIG}'"


def test_si_el_config_cambia_de_dueno_la_app_no_podria_leerlo(adb):
    equipo = prueba.EquipoAndroid(adb, CONFIG)
    escribir = adb.shell

    def escribir_como_root(comando, limite=60, entrada=None):
        if comando.startswith("run-as "):
            adb.duenos[CONFIG] = "root"
        return escribir(comando, limite, entrada)

    adb.shell = escribir_como_root
    with pytest.raises(prueba.Falla, match="cambiaron sus permisos o su dueño"):
        equipo.apuntar_a("http://10.0.2.2:8080", 9100)


def test_un_config_sin_uuid_no_sirve(adb):
    adb.archivos[CONFIG] = "[Paxaprinter]\ntenant = emulador-ci\n"
    with pytest.raises(prueba.Falla, match="no tiene uuid"):
        prueba.EquipoAndroid(adb, CONFIG).apuntar_a("http://10.0.2.2:8080", 9100)


def _estado(adb, **campos):
    estado = {"ts": adb.reloj - 2, "pid": 4102, "sio_connected": True, "mqtt_connected": True}
    estado.update(campos)
    adb.archivos[ESTADO] = json.dumps(estado)


def test_el_estado_se_lee_con_el_reloj_del_equipo(adb):
    equipo = prueba.EquipoAndroid(adb, CONFIG)
    _estado(adb)

    estado = equipo.estado()

    assert estado["sio_connected"] is True and estado["edad"] == pytest.approx(2, abs=1)
    assert equipo.conectado()
    assert equipo.pid_del_servicio() == 4102


def test_un_estado_viejo_no_cuenta(adb):
    equipo = prueba.EquipoAndroid(adb, CONFIG)
    _estado(adb, ts=adb.reloj - 30)

    assert equipo.estado() is None
    assert not equipo.conectado()
    # Para el diagnóstico se puede pedir igual.
    assert equipo.estado(None)["edad"] == pytest.approx(30, abs=1)


def test_el_estado_de_un_proceso_que_ya_no_esta_no_cuenta(adb):
    """Lo escribió el servicio anterior, el que murió: no dice nada del actual."""
    equipo = prueba.EquipoAndroid(adb, CONFIG)
    _estado(adb, pid=3999)
    assert equipo.estado() is None


def test_sin_archivo_de_estado_no_hay_estado(adb):
    equipo = prueba.EquipoAndroid(adb, CONFIG)
    assert equipo.estado() is None
    assert equipo.estado(None) is None


def test_matar_al_servicio_devuelve_el_pid_que_tenia(adb):
    equipo = prueba.EquipoAndroid(adb, CONFIG)
    assert equipo.matar_el_servicio() == 4102
    assert adb.comandos[-1] == "kill -9 4102"


def test_la_sonda_de_red_no_se_queda_esperando_a_nc(adb):
    """En Android 7 `nc` entrega lo que le dan y no termina más: esperarlo
    colgaba la corrida un minuto y medio y la daba por caída."""
    equipo = prueba.EquipoAndroid(adb, CONFIG)

    equipo.mandar_por_tcp(9100, "sonda-abc")

    comando = adb.comandos[-1]
    assert comando.startswith("echo sonda-abc | nc -w 3 10.0.2.2 9100 ")
    assert " & sleep 2; kill -9 $!" in comando


# --- la corrida entera ---------------------------------------------------------

def test_si_los_servidores_de_prueba_no_levantan_es_una_falla_con_su_motivo(
        adb, tmp_path, monkeypatch, capsys):
    """Sin servidores no hay prueba: tiene que quedar como falla, diciendo por
    qué, y con la línea de mediciones que lee quien mira la corrida."""
    def no_levanta(self):
        raise RuntimeError("broker no quedó atendiendo en el puerto 1883")

    monkeypatch.setattr(prueba, "hay_broker", lambda: True)
    monkeypatch.setattr(prueba.Banco, "levantar", no_levanta)
    opciones = prueba.leer_opciones(["--config", CONFIG, "--salida", str(tmp_path / "salida")])

    informe = prueba.correr(opciones, adb=adb)

    assert len(informe.fallas) == 1
    assert "no levantaron los servidores de prueba" in informe.fallas[0]
    assert "broker no quedó atendiendo en el puerto 1883" in informe.fallas[0]
    salida = capsys.readouterr().out
    assert "MEDICIONES api=30" in salida
    # A la app no se la tocó.
    assert not [c for c in adb.comandos if c.startswith(("am ", "run-as ", "svc "))]

