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
import re
import shutil
import subprocess
import sys

import pytest

_RAIZ = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(_RAIZ, "build_tools"))

import probar_conexion_en_emulador as prueba  # noqa: E402
from fiscalberry.common.service_status import STOP_FILE_NAME  # noqa: E402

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


# --- lo que se lee con dumpsys --------------------------------------------------
#
# Los textos son los que arma AOSP (PowerManagerService, NotificationRecord y
# JobSchedulerService de Android 7.0, 11 y main), recortados.

PKG = prueba.PKG
CANDADO = "Fiscalberry:ServiceWakeLock"
_HISTORIAL_DE_CANDADOS = """
Wake Lock Log
  12-23 18:00:01.123 - 10216 - ACQ Fiscalberry:ServiceWakeLock (partial)
  12-23 18:00:09.123 - 10216 - REL Fiscalberry:ServiceWakeLock
"""
POWER = """  mWakefulness=Awake

Wake Locks: size=2
  PARTIAL_WAKE_LOCK              'AudioMix' ACQ=-1s2ms (uid=1041 pid=0 ws=WorkSource{10101})
  PARTIAL_WAKE_LOCK              'Fiscalberry:ServiceWakeLock' ACQ=-10s95ms (uid=10216 pid=4102)

Suspend Blockers: size=1
""" + _HISTORIAL_DE_CANDADOS
POWER_SIN_CANDADO = """  mWakefulness=Awake

Wake Locks: size=0

Suspend Blockers: size=1
""" + _HISTORIAL_DE_CANDADOS


def test_el_candado_de_cpu_esta_tomado_si_figura_entre_los_vigentes():
    assert prueba.candado_de_cpu_tomado(POWER, CANDADO)
    en_android_7 = ("Wake Locks: size=1\n  PARTIAL_WAKE_LOCK              "
                    "'Fiscalberry:ServiceWakeLock' (uid=10064, pid=3391, ws=null)\n\n")
    assert prueba.candado_de_cpu_tomado(en_android_7, CANDADO)


def test_un_candado_de_cpu_que_solo_esta_en_el_historial_no_esta_tomado():
    assert not prueba.candado_de_cpu_tomado(POWER_SIN_CANDADO, CANDADO)
    assert not prueba.candado_de_cpu_tomado("", CANDADO)


def test_un_candado_de_cpu_que_android_anulo_no_cuenta():
    anulado = POWER.replace("ServiceWakeLock' ACQ", "ServiceWakeLock' DISABLED ACQ")
    assert not prueba.candado_de_cpu_tomado(anulado, CANDADO)


def _notificaciones(*publicadas, archivo="", resto=""):
    lineas = "".join(
        f"    NotificationRecord(0x0a1b2c3d: pkg={paquete} user=UserHandle{{0}} id={numero} "
        f"tag=null importance=4 key=0|{paquete}|{numero}|null|10216: Notification(channel=x))\n"
        "      uid=10216 userId=0\n"
        for paquete, numero in publicadas)
    return ("Current Notification Manager state:\n  Notification List:\n" + lineas
            + "  \n  mUseAttentionLight=false\n  mArchive=Archive (1 notification)\n" + archivo
            + "\n  Ranking Config:\n    AppSettings: " + PKG + " (10216)\n"
            "      NotificationChannel{mId='fiscalberry_avisos', mName=Impresión detenida}\n"
            + resto)


def test_una_notificacion_esta_publicada_si_figura_en_la_lista_con_su_numero():
    volcado = _notificaciones(("com.android.systemui", 2), (PKG, 1))
    assert prueba.notificacion_publicada(volcado, PKG, 1)
    assert not prueba.notificacion_publicada(volcado, PKG, 2)
    # 12 no es 1, y otra app que empieza igual no es la nuestra.
    assert not prueba.notificacion_publicada(
        _notificaciones((PKG, 12), (PKG + ".otra", 1)), PKG, 1)


def test_ni_el_canal_ni_el_archivo_ni_la_cola_son_una_notificacion_publicada():
    volcado = _notificaciones(
        archivo=f"    StatusBarNotification(pkg={PKG} user=UserHandle{{0}} id=2 tag=null)\n"
                "  Enqueued Notification List:\n"
                f"    NotificationRecord(0x0a1b2c3d: pkg={PKG} user=UserHandle{{0}} id=2 tag=null)\n")
    assert "fiscalberry_avisos" in volcado
    assert not prueba.notificacion_publicada(volcado, PKG, 2)


VIGIA_PROGRAMADO = (f"Registered 1 jobs:\n  JOB #u0a216/4801: 5d2c1b {PKG}/.Vigia\n"
                    f"    u0a216 tag=*job*/{PKG}/.Vigia\n")
VIGIA_EN_EL_HISTORIAL = ("Registered 0 jobs:\n  None.\n\n  Job history:\n"
                         f"     -5m0s0ms   START: #u0a216/4801 {PKG}/.Vigia\n")


def test_el_vigia_esta_programado_si_figura_como_trabajo_y_no_en_el_historial():
    assert prueba.vigia_programado(VIGIA_PROGRAMADO + VIGIA_EN_EL_HISTORIAL)
    assert not prueba.vigia_programado(VIGIA_EN_EL_HISTORIAL)
    assert not prueba.vigia_programado(VIGIA_PROGRAMADO.replace("4801", "48010"))


class AdbDeGuion:
    """Contesta cada comando con lo que diga el primer par (texto, respuesta)
    cuyo texto figure en el comando. Una respuesta puede ser una función."""

    def __init__(self, *guion):
        self.guion = list(guion)
        self.comandos = []

    def shell(self, comando, limite=60, entrada=None):
        self.comandos.append(comando)
        for texto, respuesta in self.guion:
            if texto in comando:
                return respuesta(comando) if callable(respuesta) else respuesta
        return ""


class BancoQuieto:
    """Un banco en el que las conexiones no cambian."""

    class _Servidor:
        nombre = "servidor"

        def eventos(self, _evento=None):
            return []

    def __init__(self, equipo):
        self.equipo = equipo
        self.broker = self.pasarela = self.impresora = self.proxy_sio = self.proxy_mqtt = \
            self._Servidor()
        self.url_del_servidor = "http://10.0.2.2:8080"
        self.reemplazos = []

    def conexiones_mqtt_del_equipo(self):
        return []

    def conexiones_sio_del_equipo(self):
        return []

    def reemplazos_mqtt_del_equipo(self):
        return list(self.reemplazos)


PS_CON_SERVICIO = PS_ANDROID_11
PS_SIN_LA_APP = "\n".join(PS_ANDROID_11.splitlines()[:-2]) + "\n"


@pytest.fixture
def armar_etapa(monkeypatch):
    """Una etapa de Android contra un adb de guion, sin las esperas."""
    reloj = [0.0]
    monkeypatch.setattr(prueba.time, "monotonic", lambda: reloj[0])
    monkeypatch.setattr(prueba.time, "sleep",
                        lambda segundos: reloj.__setitem__(0, reloj[0] + max(segundos, 0.1)))

    def armar(*guion, api=30):
        adb = AdbDeGuion(*guion, ("ro.build.version.sdk", f"{api}\n"))
        equipo = prueba.EquipoAndroid(adb, CONFIG)
        equipo.uuid, equipo.cliente_mqtt = "u", "fiscalberry-u"
        return prueba.EtapaAndroid(BancoQuieto(equipo), None, prueba.Informe(), prueba.Plazos())

    return armar


def _guion_sano():
    return {"dumpsys power": POWER,
            "dumpsys wifi": "Wi-Fi is enabled\nWifiLock{Fiscalberry:ServiceWifiLock type=3}\n",
            "dumpsys activity services": "isForeground=true foregroundId=1\n",
            "dumpsys notification": _notificaciones((PKG, 1)),
            "dumpsys jobscheduler": VIGIA_PROGRAMADO}


def test_el_servicio_con_todo_lo_suyo_pasa(armar_etapa):
    armar_etapa(*_guion_sano().items()).lo_que_mantiene_vivo_al_servicio()


@pytest.mark.parametrize("comando, volcado, falta", [
    ("dumpsys power", POWER_SIN_CANDADO, "candado de CPU"),
    ("dumpsys notification", _notificaciones(
        archivo=f"    StatusBarNotification(pkg={PKG} user=UserHandle{{0}} id=1 tag=null)\n"),
     "la notificación del servicio"),
    ("dumpsys jobscheduler", VIGIA_EN_EL_HISTORIAL, "el vigía"),
])
def test_lo_que_ya_no_esta_y_solo_quedo_en_un_historial_es_una_falla(
        armar_etapa, comando, volcado, falta):
    guion = {**_guion_sano(), comando: volcado}
    with pytest.raises(prueba.Falla, match=falta):
        armar_etapa(*guion.items()).lo_que_mantiene_vivo_al_servicio()


# --- reposo -----------------------------------------------------------------------

def _etapa_en_reposo(armar_etapa, reposo, pantalla):
    etapa = armar_etapa(("force-idle", "respuesta de force-idle"), ("deviceidle get deep", reposo),
                        ("dumpsys power", pantalla), (prueba._PS, PS_CON_SERVICIO))
    etapa.publicados = []
    etapa.imprimir = lambda trabajos: etapa.publicados.extend(trabajos) or 1.0
    etapa.una_sola_vez = lambda *_: None
    etapa.equipo.conectado = lambda: True
    return etapa


def test_en_reposo_y_con_la_pantalla_apagada_se_prueba(armar_etapa):
    etapa = _etapa_en_reposo(armar_etapa, "IDLE\n", "  mWakefulness=Dozing\n")
    etapa.en_reposo()
    assert etapa.publicados == ["reposo-1"]


@pytest.mark.parametrize("reposo, pantalla", [
    ("ACTIVE\n", "  mWakefulness=Asleep\n"),
    ("IDLE\n", "  mWakefulness=Awake\n"),
    ("", ""),
])
def test_si_el_equipo_no_entra_en_reposo_la_parte_no_pasa(armar_etapa, reposo, pantalla):
    etapa = _etapa_en_reposo(armar_etapa, reposo, pantalla)
    with pytest.raises(prueba.Falla, match="reposo.*respuesta de force-idle"):
        etapa.en_reposo()
    assert "dumpsys battery reset" in etapa.equipo.adb.comandos


@pytest.mark.parametrize("al_volver, pasa", [("IDLE\n", True), ("ACTIVE\n", False)])
def test_matarlo_en_reposo_solo_vale_si_el_equipo_siguio_en_reposo(armar_etapa, al_volver, pasa):
    respuestas = iter(["IDLE\n"])
    etapa = _etapa_en_reposo(armar_etapa, lambda _: next(respuestas, al_volver),
                             "  mWakefulness=Asleep\n")
    muertes = []
    etapa.matan_al_servicio = lambda *datos: muertes.append(datos)
    if pasa:
        etapa.lo_matan_en_reposo()
    else:
        with pytest.raises(prueba.Falla, match="salió del reposo"):
            etapa.lo_matan_en_reposo()
    assert len(muertes) == 1
    assert "dumpsys battery reset" in etapa.equipo.adb.comandos


def test_si_el_equipo_sale_del_reposo_a_mitad_de_camino_la_parte_no_pasa(armar_etapa):
    respuestas = iter(["IDLE\n"])
    etapa = _etapa_en_reposo(armar_etapa, lambda _: next(respuestas, "ACTIVE\n"),
                             "  mWakefulness=Asleep\n")
    with pytest.raises(prueba.Falla, match="salió del reposo"):
        etapa.en_reposo()
    assert etapa.publicados == []


# --- el vigía ----------------------------------------------------------------------

RECHAZADO_COMO_ROOT = ("Exception: java.lang.SecurityException: Uid 0 not permitted to force "
                       "scheduled jobs\n")


def _pantalla(plegada):
    """La bandeja de notificaciones según `uiautomator dump`, con otra antes."""
    nodos = [("Depuración por USB", "android:id/title", "[100,0][600,40]"),
             ("", "android:id/expand_button", "[880,0][920,40]"),
             (prueba.TITULO_NO_ESTA_IMPRIMIENDO, "android:id/title", "[100,200][600,240]"),
             ("", "android:id/expand_button", "[880,190][920,230]")]
    if not plegada:
        nodos.append(("REANUDAR", "android:id/action0", "[100,400][300,440]"))
    return "<?xml version='1.0' encoding='UTF-8' standalone='yes' ?><hierarchy>" + "".join(
        f'<node text="{texto}" resource-id="{cual}" bounds="{donde}" />'
        for texto, cual, donde in nodos) + "</hierarchy>"


class EquipoConVigia:
    """Lo que contesta un equipo al que se le corre el vigía a mano."""

    def __init__(self, como_root="Running job [FORCED]\n", como_shell="Running job [FORCED]\n",
                 inicia_el_servicio=False, anota_el_rechazo=True, avisa=True,
                 reanuda=True):
        self._como_root, self._como_shell = como_root, como_shell
        self._inicia, self._anota, self._avisa = inicia_el_servicio, anota_el_rechazo, avisa
        self._reanuda = reanuda
        self.plegada = True
        self.abrieron_la_app = False
        self.ps = PS_CON_SERVICIO
        self.vistazos = []
        self.archivos = ""

    def guion(self):
        return [("am stopservice", self._detener), ("am start", self._abrir),
                ("su 2000 cmd jobscheduler run", lambda _: self._correr(self._como_shell)),
                ("cmd jobscheduler run", lambda _: self._correr(self._como_root)),
                (prueba._PS, lambda _: self.vistazos.pop() if self.vistazos else self.ps),
                ("ls '", lambda _: self.archivos),
                ("logcat -d", "I FiscalberryVigia: El servicio de impresión no da señales de vida\n"),
                ("dumpsys activity services", lambda _: "isForeground=true"
                 if self.ps == PS_CON_SERVICIO else ""),
                ("cat " + prueba.VOLCADO_DE_PANTALLA, lambda _: _pantalla(self.plegada)),
                ("input tap 900 210", self._desplegar), ("input tap 200 420", self._reanudar),
                ("dumpsys notification", lambda _: _notificaciones(
                    *([(PKG, 2)] if self._avisa else [])))]

    def _desplegar(self, _):
        self.plegada = False
        return ""

    def _reanudar(self, _):
        if self._reanuda:
            self.ps, self.archivos, self._avisa = PS_CON_SERVICIO, "", False
        return ""

    def _detener(self, _):
        self.ps = PS_SIN_LA_APP
        return "Service stopped\n"

    def _abrir(self, _):
        self.abrieron_la_app = True
        self.ps, self.archivos = PS_CON_SERVICIO, ""
        return ""

    def _correr(self, respuesta):
        if "Running job" in respuesta:
            if self._inicia:
                self.ps = PS_CON_SERVICIO
            elif self._anota:
                self.archivos = "arranque_rechazado.json\n"
            else:
                # Arranca y se muere enseguida: se lo ve una sola vez.
                self.vistazos = [PS_CON_SERVICIO]
        return respuesta


def _correr_el_vigia(armar_etapa, equipo, api=36):
    etapa = armar_etapa(*equipo.guion(), api=api)
    etapa.imprimir = lambda trabajos: 1.0
    etapa.una_sola_vez = lambda *_: None
    conexiones = iter([[]])
    etapa.banco.conexiones_mqtt_del_equipo = lambda: next(conexiones, ["otra"])
    etapa.el_vigia()
    return etapa


def test_en_android_7_el_vigia_se_corre_como_shell(armar_etapa, capsys):
    """Android 7.0 no se lo permite a root: el permiso lo tiene shell."""
    etapa = _correr_el_vigia(armar_etapa, EquipoConVigia(
        como_root=RECHAZADO_COMO_ROOT, inicia_el_servicio=True), api=24)

    salida = capsys.readouterr().out
    assert "el vigía volvió a iniciar el servicio" in salida
    assert "no se prueba" not in salida
    assert "actúa el vigía" in etapa.informe.mediciones


def test_si_tampoco_lo_deja_correr_shell_queda_un_aviso_solo_en_android_7(armar_etapa, capsys):
    def equipo():
        return EquipoConVigia(como_root=RECHAZADO_COMO_ROOT,
                              como_shell="/system/bin/sh: su: not found\n")

    _correr_el_vigia(armar_etapa, equipo(), api=24)
    assert "no se prueba" in capsys.readouterr().out
    with pytest.raises(prueba.Falla, match="no corrió el vigía"):
        _correr_el_vigia(armar_etapa, equipo(), api=30)


def test_un_vigia_que_no_esta_programado_es_una_falla_tambien_en_android_7(armar_etapa):
    no_esta = f"Could not find job 4801 in package {PKG} / user 0\n"
    with pytest.raises(prueba.Falla, match="no corrió el vigía"):
        _correr_el_vigia(armar_etapa, EquipoConVigia(
            como_root=RECHAZADO_COMO_ROOT, como_shell=no_esta), api=24)


def test_si_android_no_deja_iniciar_el_servicio_tiene_que_quedar_el_aviso(armar_etapa, capsys):
    equipo = EquipoConVigia()
    _correr_el_vigia(armar_etapa, equipo)

    salida = capsys.readouterr().out
    assert "quedó el aviso de 'no está imprimiendo'" in salida
    assert "«Reanudar» inició el servicio sin abrir la app" in salida
    assert not equipo.abrieron_la_app


def test_un_boton_reanudar_que_no_inicia_el_servicio_es_una_falla(armar_etapa):
    with pytest.raises(prueba.Falla, match="«Reanudar» el servicio arranque"):
        _correr_el_vigia(armar_etapa, EquipoConVigia(reanuda=False))


def test_sin_el_boton_reanudar_se_dice_que_habia_a_la_vista(armar_etapa):
    etapa = armar_etapa(("cat " + prueba.VOLCADO_DE_PANTALLA, _pantalla(plegada=True)))
    with pytest.raises(prueba.Falla, match="Reanudar.*Depuración por USB"):
        etapa.equipo.tocar_en_las_notificaciones("Reanudar", prueba.TITULO_NO_ESTA_IMPRIMIENDO)


@pytest.mark.parametrize("api", [24, 36])
def test_el_canal_del_aviso_sin_el_aviso_es_una_falla(armar_etapa, api):
    with pytest.raises(prueba.Falla, match="no quedó el aviso"):
        _correr_el_vigia(armar_etapa, EquipoConVigia(avisa=False), api=api)


def test_un_servicio_que_arranca_y_se_muere_no_es_un_rechazo(armar_etapa):
    with pytest.raises(prueba.Falla, match="arrancó y se cayó"):
        _correr_el_vigia(armar_etapa, EquipoConVigia(anota_el_rechazo=False))


def test_si_el_vigia_falla_la_app_queda_abierta_para_las_partes_que_siguen(armar_etapa):
    equipo = EquipoConVigia(avisa=False)
    with pytest.raises(prueba.Falla):
        _correr_el_vigia(armar_etapa, equipo)
    assert "service_fiscalberryservice" in equipo.ps


# --- la salida a Internet ----------------------------------------------------------

@pytest.mark.parametrize("ping, resuelve", [
    ("ping: unknown host example.com\n", False),
    ("ping: example.com: No address associated with hostname\n", False),
    ("PING example.com (93.184.216.34) 56(84) bytes of data.\n", True),
    ("Ping example.com (93.184.216.34): 56(84) bytes.\n", True),
])
def test_se_sabe_si_el_equipo_resuelve_nombres_por_lo_que_dice_ping(ping, resuelve):
    equipo = prueba.EquipoAndroid(AdbDeGuion(("ping ", ping)), CONFIG)
    assert equipo.resuelve_nombres_de_internet() is resuelve


@pytest.mark.parametrize("ping", ["", "/system/bin/sh: ping: not found\n",
                                  "connect: Network is unreachable\n"])
def test_si_ping_no_dice_si_resolvio_no_se_da_por_aislado(ping):
    equipo = prueba.EquipoAndroid(AdbDeGuion(("ping ", ping)), CONFIG)
    with pytest.raises(prueba.Falla, match="no se pudo saber si el emulador resuelve"):
        equipo.resuelve_nombres_de_internet()


# --- una falla no arrastra a las demás ------------------------------------------------

def test_un_reemplazo_en_el_broker_se_informa_en_su_parte_y_no_en_las_que_siguen(armar_etapa):
    etapa = armar_etapa()

    assert not etapa.correr("la que se pisa",
                            lambda: etapa.banco.reemplazos.append({"ev": "mqtt_reemplazo"}),
                            sanear=False)
    assert etapa.correr("la que sigue", lambda: None, sanear=False)

    assert len(etapa.informe.fallas) == 1
    assert "dos conexiones MQTT del mismo equipo se pisan" in etapa.informe.fallas[0]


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


def test_si_la_red_no_vuelve_queda_a_la_vista_como_estaba(adb, tmp_path, monkeypatch, capsys):
    """Repetir la corrida para saber por qué no hubo red lleva media hora."""
    contestar = adb.shell

    def shell(comando, limite=60, entrada=None):
        respuestas = {"dumpsys connectivity": "Active default network: none\n",
                      "ip -o -4 addr": "2: wlan0 inet 10.0.2.16/24\n",
                      "settings get global airplane_mode_on": "1\n"}
        for texto, respuesta in respuestas.items():
            if texto in comando:
                adb.comandos.append(comando)
                return respuesta
        return contestar(comando, limite, entrada)

    def no_hay_red(self):
        raise prueba.Falla("que una conexión TCP del emulador llegue a esta máquina: no pasó en 90 s")

    adb.shell = shell
    monkeypatch.setattr(prueba, "hay_broker", lambda: True)
    monkeypatch.setattr(prueba.Banco, "levantar", lambda self: None)
    monkeypatch.setattr(prueba.Servidor, "levantar", lambda self: None)
    monkeypatch.setattr(prueba.EtapaAndroid, "preparar", no_hay_red)
    opciones = prueba.leer_opciones(["--config", CONFIG, "--salida", str(tmp_path / "salida")])

    informe = prueba.correr(opciones, adb=adb)

    assert len(informe.fallas) == 1 and "no pasó en 90 s" in informe.fallas[0]
    salida = capsys.readouterr().out
    assert "Active default network: none" in salida
    assert "wlan0 inet 10.0.2.16/24" in salida
    assert "modo avión: 1" in salida
    assert "últimos eventos de sonda" in salida


# --- probar_en_emulador.sh: la app no llega nunca al servidor de verdad -------------

# Un equipo recién creado, con su red prendida. Al reiniciarlo deja de
# responder (124, como un `adb` que pasó su límite) y el script termina ahí.
ADB_DEL_SCRIPT = r"""
import json, os, re, socket, struct, sys
AQUI = os.path.dirname(os.path.abspath(__file__))
CONFIG = "/data/data/com.paxapos.fiscalberry/files/Fiscalberry/config.ini"
EN_DISCO = os.path.join(AQUI, "config.ini")
argumentos = sys.argv[1:]
existe = lambda nombre: os.path.exists(os.path.join(AQUI, nombre))
anotar = lambda nombre, texto="": open(os.path.join(AQUI, nombre), "a").write(texto)
anotar("comandos", " ".join(argumentos) + "\n")
if existe("reiniciado"):
    sys.exit(124)
if argumentos[0] == "reboot":
    anotar("reiniciado")
elif argumentos[0] == "install":
    print("Success")
elif argumentos[0] == "logcat":
    print("I python: Start application main loop\nI python: El servicio no queda corriendo")
    print("V SDL     : Window size: " + os.environ.get("VENTANA_DE_LA_APP", "1920x1080"))
    if "SIGUE_AL_SENSOR" not in os.environ:
        print("I python: INFO:GUI.Giro:La pantalla gira como el resto del equipo (pedía la orientación 10).")
    if "SDL_DESCARTA_LA_PANTALLA" in os.environ:
        print("V SDL     : Skip .. Surface is not ready.")
    if "SE_CAE_UN_HILO" in os.environ:
        print("I python: CRITICAL - " + os.environ["SE_CAE_UN_HILO"] + " mqtt-reconexion")
    if os.environ.get("VARIANTE") == "github":
        print("I python: Comercio adoptado. Iniciando servicios")
elif argumentos[0] == "exec-out" and argumentos[-1] == "screencap":
    # Ancho, alto, formato y espacio de color, y los píxeles.
    color = bytes(json.loads(os.environ.get("COLOR_DE_LA_PANTALLA", "[250, 250, 250, 255]")))
    sys.stdout.buffer.write(struct.pack("<IIII", 200, 300, 1, 0) + color * 200 * 300)
elif argumentos[0] == "shell":
    comando = " ".join(argumentos[1:])
    if "ro.build.version.sdk" in comando:
        print(os.environ.get("API_DEL_EQUIPO", "30"))
    elif comando == "wm size":
        # Un teléfono: vertical si nadie lo gira.
        print("Physical size: 1080x1920")
    elif comando.startswith("wm "):
        # Los comandos para fijar la pantalla cambiaron de nombre en Android 12,
        # y `wm` rechaza los que no conoce.
        nuevos = int(os.environ.get("API_DEL_EQUIPO", "30")) >= 31
        conocidos = (("user-rotation", "fixed-to-user-rotation") if nuevos
                     else ("set-user-rotation", "set-fix-to-user-rotation"))
        if comando.split()[1] not in conocidos:
            sys.exit(255)
    elif "sys.boot_completed" in comando:
        print("1")
    elif comando.startswith("ps -A"):
        print("system 500 1 0 0 x 0 S system_server\nu0 900 1 0 0 x 0 S com.paxapos.fiscalberry"
              .replace("900", str(os.getpid()) if "SE_REABRE_SOLA" in os.environ else "900"))
        if os.environ.get("VARIANTE") == "github":
            print("u0 901 1 0 0 x 0 S com.paxapos.fiscalberry:service_fiscalberryservice")
    elif comando.startswith("find "):
        print(CONFIG)
    elif comando.startswith("ping "):
        print(os.environ["LO_QUE_DICE_PING"])
    elif comando.startswith("svc wifi disable"):
        anotar("sin-red")
    elif comando.startswith("echo sonda-") and not existe("sin-red"):
        marca, puerto = re.match(r"echo (\S+) \| nc -w 3 10.0.2.2 (\d+)", comando).groups()
        with socket.create_connection(("127.0.0.1", int(puerto)), 3) as conexion:
            conexion.sendall(marca.encode())
    elif comando == f"cat '{CONFIG}'":
        print(open(EN_DISCO).read(), end="")
    elif comando == f"cat > '{CONFIG}'":
        nuevo = sys.stdin.read()
        if "NO_SE_ESCRIBE" not in os.environ:
            open(EN_DISCO, "w").write(nuevo)
    elif comando.startswith("printf ") and f">> '{CONFIG}'" in comando:
        open(EN_DISCO, "a").write("\n[Paxaprinter]\ntenant = emulador-ci\n")
"""
NO_RESUELVE = "ping: unknown host example.com"


@pytest.fixture
def correr_el_script(tmp_path):
    carpeta = tmp_path / "bin"
    carpeta.mkdir()
    (carpeta / "adb.py").write_text(ADB_DEL_SCRIPT, encoding="utf-8")
    (carpeta / "config.ini").write_text(CONFIG_DE_LA_APP.split("[Paxaprinter]")[0],
                                        encoding="utf-8")
    for nombre, cuerpo in (
            ("adb", f"exec '{sys.executable}' '{carpeta}/adb.py' \"$@\""),
            ("sleep", f"exec {shutil.which('sleep')} 0.2")):
        guion = carpeta / nombre
        guion.write_text(f"#!/bin/sh\n{cuerpo}\n", encoding="utf-8")
        guion.chmod(0o755)

    def correr(ping=NO_RESUELVE, **entorno):
        resultado = subprocess.run(
            ["bash", os.path.join(_RAIZ, "build_tools", "probar_en_emulador.sh"), "app.apk",
             str(tmp_path / "salida")],
            env={**os.environ, "PATH": f"{carpeta}{os.pathsep}{os.environ['PATH']}",
                 "PYTHON": sys.executable, "LO_QUE_DICE_PING": ping, **entorno},
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120)
        comandos = (carpeta / "comandos").read_text(encoding="utf-8").splitlines()
        config = (carpeta / "config.ini").read_text(encoding="utf-8")
        return resultado, comandos, config

    return correr


@pytest.mark.parametrize("variable", ["NO_QUEDA_CORRIENDO", "ARRANQUE"])
def test_lo_que_el_script_busca_en_el_log_lo_escribe_el_servicio(variable):
    def leer(*ruta):
        with open(os.path.join(_RAIZ, *ruta), encoding="utf-8") as archivo:
            return archivo.read()

    frase = re.search(rf'^{variable}="(.+)"$', leer("build_tools", "probar_en_emulador.sh"),
                      re.M).group(1)

    assert frase in leer("src", "fiscalberry", "android", "app", "service.py")


def _instalo(comandos):
    return any(comando.startswith("install") for comando in comandos)


def test_al_vincularlo_el_equipo_deja_de_apuntar_al_servidor_de_verdad(correr_el_script):
    """Después de vincularlo se lo reinicia, y al arrancar puede volver con red."""
    resultado, comandos, config = correr_el_script()

    assert "reboot" in comandos, resultado.stdout
    assert _leer(config)["SERVIDOR"]["sio_host"] == "http://192.0.2.1"
    assert _leer(config)["Paxaprinter"]["tenant"] == "emulador-ci"
    assert "beta.paxapos.com" not in config
    assert ("el emulador quedó sin red (no resuelve nombres y sus conexiones TCP no llegan "
            "a esta máquina)") in resultado.stdout


def test_si_no_se_lo_pudo_apuntar_a_otro_lado_no_se_lo_reinicia(correr_el_script):
    resultado, comandos, _config = correr_el_script(NO_SE_ESCRIBE="1")

    assert resultado.returncode == 1
    assert "reboot" not in comandos
    assert "FALLA no se pudo escribir la vinculación de prueba" in resultado.stdout


@pytest.mark.parametrize("ping", ["PING example.com (93.184.216.34) 56(84) bytes of data.", ""])
def test_sin_saber_que_el_emulador_no_resuelve_nombres_no_se_instala_la_app(
        correr_el_script, ping):
    resultado, comandos, _config = correr_el_script(ping)

    assert resultado.returncode == 1
    assert not _instalo(comandos)
    assert "-dns-server 192.0.2.1" in resultado.stdout


def test_sin_la_sonda_no_se_afirma_nada_de_las_conexiones_tcp(correr_el_script):
    resultado, comandos, _config = correr_el_script(PYTHON=shutil.which("false"))

    assert _instalo(comandos), resultado.stdout
    assert "conexiones TCP no llegan" not in resultado.stdout
    assert "no se sabe si sus conexiones TCP salen" in resultado.stdout


# --- cerrarla del todo ---------------------------------------------------------------

@pytest.mark.parametrize("veces_que_vuelve, pasa", [(2, True), (1000, False)])
def test_si_android_la_vuelve_a_levantar_se_insiste_en_detenerla(
        armar_etapa, veces_que_vuelve, pasa):
    """Justo le tocaba correr al vigía: Android mata la app y enseguida
    levanta el proceso para ese trabajo."""
    detenciones = []
    etapa = armar_etapa(
        ("am force-stop", lambda comando: detenciones.append(comando) or ""),
        (prueba._PS, lambda _: PS_CON_SERVICIO if len(detenciones) <= veces_que_vuelve
         else PS_SIN_LA_APP))
    if pasa:
        etapa.equipo.detener_la_app()
        assert len(detenciones) == veces_que_vuelve + 1
    else:
        with pytest.raises(prueba.Falla, match="no terminó"):
            etapa.equipo.detener_la_app()


# --- lo detienen desde la app --------------------------------------------------------

def _lo_detienen(armar_etapa, obedece=True, vuelve_solo=False, avisa=False):
    equipo = {"ps": PS_CON_SERVICIO, "detenido": False}

    def detener(_):
        equipo["detenido"] = True
        if obedece:
            equipo["ps"] = PS_SIN_LA_APP
        return ""

    def levantar(_):
        equipo["detenido"] = False
        return ""

    def abrir(_):
        if vuelve_solo or not equipo["detenido"]:
            equipo["ps"] = PS_CON_SERVICIO
        return ""

    etapa = armar_etapa((f"{STOP_FILE_NAME}' || touch", detener), ("rm -f '", levantar), ("am start", abrir),
                        ("cmd jobscheduler run", "Running job [FORCED]\n"),
                        (prueba._PS, lambda _: equipo["ps"]),
                        ("dumpsys notification", _notificaciones(*([(PKG, 2)] if avisa else []))))
    conexiones = iter([[]])
    etapa.banco.conexiones_mqtt_del_equipo = lambda: next(conexiones, ["otra"])
    etapa.banco.publicar = lambda *_: None
    etapa._impresos = lambda _: ["detenido-1"]
    try:
        etapa.lo_detienen()
    finally:
        assert not equipo["detenido"], "la prueba lo dejó detenido"
    return etapa


def test_detenido_desde_la_app_tiene_que_seguir_detenido(armar_etapa, capsys):
    _lo_detienen(armar_etapa)

    assert "no lo iniciaron el vigía ni abrir la app" in capsys.readouterr().out


@pytest.mark.parametrize("como, falla", [
    ({"obedece": False}, "termine al detenerlo"),
    ({"vuelve_solo": True}, "volvió a arrancar"),
    ({"avisa": True}, "avisó que no está imprimiendo"),
])
def test_un_servicio_que_no_queda_detenido_es_una_falla(armar_etapa, como, falla):
    with pytest.raises(prueba.Falla, match=falla):
        _lo_detienen(armar_etapa, **como)


# --- probar_en_emulador.sh con VARIANTE=github: el APK de GitHub Releases ----------

def test_el_apk_de_github_se_abre_se_vincula_y_se_vuelve_a_abrir(correr_el_script):
    resultado, comandos, config = correr_el_script(VARIANTE="github", SIN_CONEXION="1")

    assert resultado.returncode == 0, resultado.stdout
    for etapa in ("(pantalla)", "(vinculado)", "(con-servicio)"):
        assert f"OK    la pantalla abrió y sigue viva {etapa}" in resultado.stdout
    # Ese APK no trae el Java que arranca el servicio solo: no se le exige.
    assert "reboot" not in comandos
    assert _leer(config)["SERVIDOR"]["sio_host"] == "http://192.0.2.1"


@pytest.mark.parametrize("entorno, motivo", [
    # Lo que se ve de v3.7.0: el ícono sobre el violeta de carga.
    ({"COLOR_DE_LA_PANTALLA": "[128, 0, 128, 255]"}, "quedó en el ícono de carga"),
    # El proceso muere y Android lo vuelve a abrir: siempre hay uno vivo.
    ({"SE_REABRE_SOLA": "1"}, "se cerró apenas arrancó"),
])
def test_una_app_que_no_pasa_del_icono_no_pasa_la_prueba(correr_el_script, tmp_path, entorno,
                                                         motivo):
    resultado, _comandos, _config = correr_el_script(VARIANTE="github", SIN_CONEXION="1", **entorno)

    assert resultado.returncode == 1
    fallas = (tmp_path / "salida" / "fallas.txt").read_text(encoding="utf-8")
    # Es lo que busca el control de probar-apk-android.yml.
    assert fallas.startswith("la pantalla no abrió") and motivo in fallas


def test_el_violeta_que_se_busca_es_el_de_la_pantalla_de_carga():
    for spec in ("buildozer.ui.android.spec", "buildozer.play.android.spec"):
        with open(os.path.join(_RAIZ, spec), encoding="utf-8") as archivo:
            assert re.search(r"^android\.presplash_color = purple$", archivo.read(), re.M), spec


# --- probar_en_emulador.sh: un equipo con la pantalla fija en horizontal -----------

FIJAR_LA_PANTALLA = "shell wm set-fix-to-user-rotation enabled"
SOLTAR_LA_PANTALLA = "shell wm set-fix-to-user-rotation default"


# Los Android de la prueba del APK (11 y 14): entre uno y otro, `wm` les cambió
# el nombre a los dos comandos.
@pytest.mark.parametrize("api, girar, fijar", [
    ("30", "set-user-rotation", "set-fix-to-user-rotation"),
    ("34", "user-rotation", "fixed-to-user-rotation"),
])
def test_con_la_pantalla_fija_en_horizontal_la_app_tiene_que_ocuparla_entera(
        correr_el_script, api, girar, fijar):
    resultado, comandos, _config = correr_el_script(VARIANTE="github", SIN_CONEXION="1",
                                                    API_DEL_EQUIPO=api)

    assert resultado.returncode == 0, resultado.stdout
    assert ("OK    con la pantalla fija en horizontal la app la ocupa entera (1920x1080)"
            in resultado.stdout)
    fijada = comandos.index(f"shell wm {fijar} enabled")
    # El teléfono de la prueba es vertical: horizontal es girado.
    assert f"shell wm {girar} lock 1" in comandos[:fijada]
    # Se abre de nuevo, ya con la pantalla fija, y después queda como estaba.
    abrir = "shell am start -n com.paxapos.fiscalberry/org.kivy.android.PythonActivity"
    suelta = comandos.index(f"shell wm {fijar} default")
    assert abrir in comandos[fijada:suelta]
    assert f"shell wm {girar} lock 0" in comandos[suelta:]


@pytest.mark.parametrize("entorno, motivo", [
    # Lo que se ve de v3.7.2, que pide pantalla vertical: Android le da una franja.
    ({"VENTANA_DE_LA_APP": "500x728"}, "quedó en una franja vertical (500x728)"),
    ({"SDL_DESCARTA_LA_PANTALLA": "1"}, "SDL descartó la pantalla de la app"),
    # El SDL del APK de GitHub, si la app no le pide otra cosa a Android.
    ({"SIGUE_AL_SENSOR": "1"}, "la app no pidió girar como el resto del equipo"),
])
def test_una_app_que_exige_pantalla_vertical_no_pasa_la_prueba(correr_el_script, tmp_path,
                                                               entorno, motivo):
    resultado, comandos, _config = correr_el_script(VARIANTE="github", SIN_CONEXION="1", **entorno)

    assert resultado.returncode == 1
    assert motivo in (tmp_path / "salida" / "fallas.txt").read_text(encoding="utf-8")
    assert SOLTAR_LA_PANTALLA in comandos


def test_si_la_pantalla_no_abrio_no_se_la_prueba_fija(correr_el_script, tmp_path):
    """El control contra v3.7.0 tiene que fallar por lo suyo y una sola vez."""
    resultado, comandos, _config = correr_el_script(
        VARIANTE="github", SIN_CONEXION="1", COLOR_DE_LA_PANTALLA="[128, 0, 128, 255]")

    assert resultado.returncode == 1
    assert FIJAR_LA_PANTALLA not in comandos
    assert "con la pantalla fija" not in (tmp_path / "salida" / "fallas.txt").read_text(
        encoding="utf-8")


def test_antes_de_android_10_la_pantalla_no_se_puede_fijar_y_se_avisa(correr_el_script):
    resultado, comandos, _config = correr_el_script(VARIANTE="github", SIN_CONEXION="1",
                                                    API_DEL_EQUIPO="28")

    assert resultado.returncode == 0, resultado.stdout
    assert FIJAR_LA_PANTALLA not in comandos
    assert "aviso: Android API 28 no deja fijar la pantalla" in resultado.stdout


# --- probar_en_emulador.sh: los hilos de la app ------------------------------------

HILO_CAIDO = {
    "HILO_CAIDO_EN_LA_PANTALLA": ("src", "fiscalberry", "desktop", "main.py"),
    "HILO_CAIDO_EN_EL_SERVICIO": ("src", "fiscalberry", "android", "app", "service.py"),
}


def _frase_del_script(variable):
    with open(os.path.join(_RAIZ, "build_tools", "probar_en_emulador.sh"),
              encoding="utf-8") as archivo:
        return re.search(rf'^{variable}="(.+)"$', archivo.read(), re.M).group(1)


@pytest.mark.parametrize("variable", sorted(HILO_CAIDO))
def test_la_frase_de_un_hilo_caido_es_la_que_anota_la_app(variable):
    with open(os.path.join(_RAIZ, *HILO_CAIDO[variable]), encoding="utf-8") as archivo:
        assert _frase_del_script(variable) in archivo.read()


@pytest.mark.parametrize("variable", sorted(HILO_CAIDO))
def test_si_un_hilo_de_la_app_se_cae_no_pasa_la_prueba(correr_el_script, tmp_path, variable):
    """La pantalla abre y el proceso sigue vivo: solo lo dice el log."""
    resultado, _comandos, _config = correr_el_script(
        VARIANTE="github", SIN_CONEXION="1", SE_CAE_UN_HILO=_frase_del_script(variable))

    assert resultado.returncode == 1
    assert "OK    la pantalla abrió y sigue viva (pantalla)" in resultado.stdout
    assert "un hilo de la app terminó por un error sin atajar" in (
        tmp_path / "salida" / "fallas.txt").read_text(encoding="utf-8")


def test_la_frase_del_giro_es_la_que_anota_la_pantalla():
    from fiscalberry.ui import giro_de_pantalla

    assert _frase_del_script("GIRA_COMO_EL_EQUIPO") == giro_de_pantalla.GIRA_COMO_EL_EQUIPO
