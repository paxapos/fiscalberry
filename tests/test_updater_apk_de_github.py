# coding=utf-8
"""
El APK instalado a mano (el de GitHub Releases) y sus actualizaciones.

Para instalar una versión nueva, Android le avisa a la app que falta la
confirmación del usuario, y la app tiene que abrir esa pantalla. Si el APK no
trae quién reciba ese aviso, la instalación no puede terminar nunca: cada 6
horas el servicio bajaba los ~44 MB del APK, se los daba a un instalador que
no le mostraba nada a nadie y anotaba "Instalador de Android abierto". La
versión no cambiaba, así que a las 6 horas bajaba todo otra vez.
"""

import sys
import threading
import types

import pytest

from fiscalberry.common.updater import (
    appliers,
    install_kind,
    release_source,
    service,
    staging,
)
from fiscalberry.version import VERSION

APK = "fiscalberry-android-gui.apk"
PAQUETE = "com.paxapos.fiscalberry"


class Equipo:
    def __init__(self):
        self.puede_instalar = True
        self.descargas = []
        self.consultas = 0
        self.entregados = []
        self.borrados = []


@pytest.fixture
def equipo(monkeypatch, tmp_path):
    """Un Android con el APK de GitHub, la cola vacía y un release publicado."""
    e = Equipo()
    monkeypatch.setattr(install_kind, "detect", lambda: install_kind.ANDROID)
    monkeypatch.setattr(appliers, "android_puede_completar_la_instalacion",
                        lambda: e.puede_instalar)
    monkeypatch.setattr(service, "spooler_idle", lambda: True)
    monkeypatch.setattr(staging, "cleanup_stale", lambda: None)
    monkeypatch.setattr(staging, "new_staging", lambda **kw: str(tmp_path / "st"))
    monkeypatch.setattr(staging, "cleanup", e.borrados.append)
    monkeypatch.setattr(staging, "download",
                        lambda url, dest, sha, **kw: e.descargas.append(url) or dest)
    monkeypatch.setattr(appliers, "apply_android",
                        lambda apk, version, previa: e.entregados.append((apk, version)))
    e.publicar = lambda version: _publicar(monkeypatch, e, version)
    e.publicar("99.0.0")
    return e


def _publicar(monkeypatch, equipo, version):
    release = release_source.Release(
        tag=f"v{version}", version=version,
        assets={APK: {"url": f"https://x/{version}/{APK}", "size": 10}})

    def fetch_latest(repo=None, session=None):
        equipo.consultas += 1
        return release

    monkeypatch.setattr(release_source, "fetch_latest", fetch_latest)
    monkeypatch.setattr(release_source, "fetch_checksums",
                        lambda release, session=None: {APK: "0" * 64})


def _esperar_chequeo_remoto():
    for hilo in threading.enumerate():
        if hilo.name == "fiscalberry-updater-remoto":
            hilo.join(timeout=5.0)


# ------------------------------------------- un APK que no puede instalar nada

def test_si_la_instalacion_no_puede_terminar_no_se_consulta_ni_se_baja_nada(equipo):
    equipo.puede_instalar = False

    estado, detalle = service.UpdaterService().check_once()

    assert estado == "manual"
    assert "a mano" in detalle
    assert equipo.consultas == 0
    assert equipo.descargas == [] and equipo.entregados == []


def test_el_hilo_del_actualizador_no_queda_dando_vueltas(equipo, monkeypatch):
    """Lo que trae el APK no cambia mientras corre: no hay nada que volver a mirar."""
    equipo.puede_instalar = False
    monkeypatch.setattr(service, "FIRST_CHECK_DELAY_SECONDS", 0)
    updater = service.UpdaterService()

    hilo = updater.start()
    hilo.join(timeout=5)

    assert not hilo.is_alive()
    assert updater.last_result[0] == "manual"


def test_el_pedido_remoto_de_actualizar_explica_por_que_no(equipo):
    equipo.puede_instalar = False

    respuesta = service.UpdaterService().request_check()

    assert respuesta["accepted"] is False
    assert respuesta["current"] == VERSION
    assert "a mano" in respuesta["reason"]


# ----------------------------------------------- un APK que sí puede instalar

def test_la_version_nueva_se_le_entrega_al_instalador_y_la_descarga_se_borra(equipo, tmp_path):
    """El instalador de Android ya tiene su copia: la nuestra son 44 MB de más."""
    estado, detalle = service.UpdaterService().check_once()

    assert (estado, detalle) == ("aplicado", "99.0.0")
    assert [version for _, version in equipo.entregados] == ["99.0.0"]
    assert equipo.borrados == [str(tmp_path / "st")]


def test_la_version_que_el_usuario_todavia_no_acepto_no_se_baja_otra_vez(equipo):
    updater = service.UpdaterService()
    updater.check_once()

    estado, detalle = updater.check_once()

    assert (estado, detalle) == ("ofrecida", "99.0.0")
    assert len(equipo.descargas) == 1
    assert len(equipo.entregados) == 1


def test_si_sale_otra_version_si_se_baja(equipo):
    updater = service.UpdaterService()
    updater.check_once()
    equipo.publicar("99.1.0")

    estado, detalle = updater.check_once()

    assert (estado, detalle) == ("aplicado", "99.1.0")
    assert len(equipo.descargas) == 2


def test_el_pedido_remoto_de_actualizar_la_vuelve_a_ofrecer(equipo):
    """Soporte manda `upgrade` con alguien frente al equipo para aceptar."""
    updater = service.UpdaterService()
    updater.check_once()

    assert updater.request_check()["accepted"] is True
    _esperar_chequeo_remoto()

    assert updater.last_result == ("aplicado", "99.0.0")
    assert len(equipo.entregados) == 2


def test_si_no_se_pudo_entregar_no_queda_como_ofrecida(equipo, monkeypatch):
    def falla(apk, version, previa):
        raise appliers.ApplyError("el APK descargado no pasó la verificación local")

    monkeypatch.setattr(appliers, "apply_android", falla)
    updater = service.UpdaterService()

    assert updater.check_once()[0] == "error"
    assert updater.check_once()[0] == "error"
    assert len(equipo.descargas) == 2


def test_con_impresiones_pendientes_no_se_ofrece_nada(equipo, monkeypatch):
    monkeypatch.setattr(service, "spooler_idle", lambda: False)
    updater = service.UpdaterService()

    assert updater.check_once()[0] == "ocupado"
    assert equipo.entregados == []


# ----------------------------------------------------- lo que se le pide a Android

class Intent:
    def __init__(self, accion):
        self.accion = accion
        self.paquete = None

    def setPackage(self, paquete):
        self.paquete = paquete
        return self


class Receptores:
    def __init__(self, cantidad):
        self.cantidad = cantidad

    def isEmpty(self):
        return self.cantidad == 0


class Sesion:
    def __init__(self):
        self.escrito = b""
        self.confirmada_con = None
        self.abandonada = False

    def openWrite(self, nombre, desde, largo):
        sesion = self

        class Salida:
            def write(self, datos, desde, largo):
                sesion.escrito += bytes(datos[desde:desde + largo])

            def close(self):
                pass

        return Salida()

    def fsync(self, salida):
        pass

    def commit(self, destino):
        self.confirmada_con = destino

    def abandon(self):
        self.abandonada = True


class Contexto:
    """Context + PackageManager + PackageInstaller de Android, lo justo."""

    def __init__(self, receptores=1):
        self.receptores = receptores
        self.consultado = None
        self.sesion = Sesion()

    def getPackageName(self):
        return PAQUETE

    def getPackageManager(self):
        return self

    def queryBroadcastReceivers(self, intent, flags):
        self.consultado = intent
        return Receptores(self.receptores)

    def getPackageInstaller(self):
        return self

    def createSession(self, params):
        return 7

    def openSession(self, session_id):
        return self.sesion


@pytest.fixture
def android(monkeypatch):
    """pyjnius de mentira y un contexto de Android para `appliers`."""
    pedidos = []

    class PendingIntent:
        @staticmethod
        def getBroadcast(contexto, codigo, intent, flags):
            pedidos.append((intent, flags))
            return types.SimpleNamespace(getIntentSender=lambda: intent)

    class SessionParams:
        MODE_FULL_INSTALL = 1

        def __init__(self, modo):
            pass

    clases = {"android.content.Intent": Intent,
              "android.app.PendingIntent": PendingIntent,
              "android.content.pm.PackageInstaller$SessionParams": SessionParams,
              "android.os.Build$VERSION": types.SimpleNamespace(SDK_INT=34)}
    monkeypatch.setitem(sys.modules, "jnius",
                        types.SimpleNamespace(autoclass=clases.__getitem__))
    contexto = Contexto()
    from fiscalberry.common import android_context
    monkeypatch.setattr(android_context, "get_android_context", lambda: contexto)
    contexto.pedidos = pedidos
    return contexto


def test_sabe_si_el_apk_trae_quien_reciba_el_resultado_de_instalar(android):
    assert appliers.android_puede_completar_la_instalacion() is True
    assert android.consultado.accion == PAQUETE + ".APK_INSTALL_RESULT"
    assert android.consultado.paquete == PAQUETE

    android.receptores = 0
    assert appliers.android_puede_completar_la_instalacion() is False


def test_si_no_se_puede_averiguar_no_se_baja_nada():
    """Sin Android a mano (o si la consulta falla) no hay que gastar 44 MB en
    una instalación que hasta hoy ningún APK pudo terminar."""
    assert appliers.android_puede_completar_la_instalacion() is False


def test_el_aviso_del_resultado_va_dirigido_a_la_propia_app(android, tmp_path):
    """Android 14 rechaza, para las apps nuevas, un aviso modificable que no
    diga a qué app va: se bajaba el APK entero para terminar en error."""
    apk = tmp_path / "fiscalberry.apk"
    apk.write_bytes(b"PK" + b"x" * 1000)

    appliers._instalar_con_package_installer(android, str(apk))

    (intent, flags), = android.pedidos
    assert intent.accion == PAQUETE + ".APK_INSTALL_RESULT"
    assert intent.paquete == PAQUETE
    assert flags == 0x02000000
    assert android.sesion.escrito == apk.read_bytes()
    assert android.sesion.confirmada_con is intent
