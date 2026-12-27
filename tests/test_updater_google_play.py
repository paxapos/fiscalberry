# coding=utf-8
"""
La app instalada desde Google Play no se actualiza a sí misma.

Fuera de Play, Fiscalberry en Android baja el APK del release de GitHub y abre
el instalador del sistema. En una app publicada en Play eso está prohibido por
política (las actualizaciones las hace Play) y además no funcionaría: la
variante de Play no declara el permiso REQUEST_INSTALL_PACKAGES.

Sin este corte, cada chequeo bajaría ~45 MB para un instalador que nunca abre.
"""

import pytest

from fiscalberry.common.updater import install_kind, release_source, service, staging
from fiscalberry.version import VERSION

PERMISOS_DEL_APK_DE_GITHUB = [
    "android.permission.INTERNET",
    "android.permission.REQUEST_INSTALL_PACKAGES",
]
PERMISOS_DEL_BUILD_DE_PLAY = [
    "android.permission.INTERNET",
    "android.permission.RECEIVE_BOOT_COMPLETED",
]


@pytest.fixture
def android(monkeypatch):
    """Como si corriera en Android: p4a define ANDROID_ARGUMENT en los dos procesos."""
    monkeypatch.setenv("ANDROID_ARGUMENT", "/data/user/0/com.paxapos.fiscalberry/files/app")
    estado = {"permisos": PERMISOS_DEL_APK_DE_GITHUB, "instalador": None}
    monkeypatch.setattr(install_kind, "_android_permisos_declarados",
                        lambda: estado["permisos"])
    monkeypatch.setattr(install_kind, "_android_instalador",
                        lambda: estado["instalador"])
    return estado


# ---------------------------------------------------------------------------
# Qué tipo de instalación es
# ---------------------------------------------------------------------------

def test_el_apk_de_github_se_sigue_actualizando_solo(android):
    assert install_kind.detect() == install_kind.ANDROID
    assert install_kind.asset_name(install_kind.detect()) == "fiscalberry-android-gui.apk"


def test_el_build_de_play_no_puede_instalarse_solo(android):
    """No declara el permiso: aunque bajara el APK, Android no lo dejaría instalar."""
    android["permisos"] = PERMISOS_DEL_BUILD_DE_PLAY

    assert install_kind.detect() == install_kind.ANDROID_PLAY
    assert install_kind.asset_name(install_kind.ANDROID_PLAY) is None


def test_lo_que_instalo_play_lo_actualiza_play(android):
    """Vale para cualquier APK que haya instalado la tienda."""
    android["instalador"] = "com.android.vending"

    assert install_kind.detect() == install_kind.ANDROID_PLAY


@pytest.mark.parametrize("instalador", [None, "com.google.android.packageinstaller",
                                        "com.android.shell"])
def test_instalado_a_mano_con_el_permiso_es_el_apk_de_siempre(android, instalador):
    android["instalador"] = instalador

    assert install_kind.detect() == install_kind.ANDROID


def test_si_no_se_puede_leer_el_paquete_no_cambia_nada(android):
    """Ante la duda, el comportamiento de siempre: los equipos con el APK de
    GitHub no pueden quedarse sin actualizaciones por un error de lectura."""
    android["permisos"] = None

    assert install_kind.detect() == install_kind.ANDROID


def test_en_el_escritorio_no_se_consulta_nada_de_android(monkeypatch):
    monkeypatch.delenv("ANDROID_ARGUMENT", raising=False)
    monkeypatch.delenv("ANDROID_APP_PATH", raising=False)

    def no_llamar():
        raise AssertionError("no es Android")

    monkeypatch.setattr(install_kind, "_android_permisos_declarados", no_llamar)
    monkeypatch.setattr(install_kind, "_android_instalador", no_llamar)

    assert install_kind.detect() != install_kind.ANDROID_PLAY


def test_sin_pyjnius_la_lectura_del_paquete_no_rompe(monkeypatch):
    """Las funciones reales (sin reemplazar) fuera de Android: no hay jnius."""
    monkeypatch.setenv("ANDROID_ARGUMENT", "/data/app")

    assert install_kind._android_permisos_declarados() is None
    assert install_kind._android_instalador() is None
    assert install_kind.detect() == install_kind.ANDROID


# ---------------------------------------------------------------------------
# El actualizador
# ---------------------------------------------------------------------------

@pytest.fixture
def desde_play(android, monkeypatch):
    android["permisos"] = PERMISOS_DEL_BUILD_DE_PLAY

    def nada_de_red(*args, **kwargs):
        raise AssertionError("la variante de Play no tiene que consultar ni bajar releases")

    monkeypatch.setattr(release_source, "fetch_latest", nada_de_red)
    monkeypatch.setattr(release_source, "fetch_checksums", nada_de_red)
    monkeypatch.setattr(staging, "download", nada_de_red)
    monkeypatch.setattr(staging, "new_staging", nada_de_red)
    return android


def test_el_chequeo_no_baja_nada(desde_play):
    estado, detalle = service.UpdaterService().check_once()

    assert estado == "tienda"
    assert "Google Play" in detalle


def test_el_pedido_remoto_de_actualizar_explica_por_que_no(desde_play):
    """El comando `upgrade` del panel: que diga por qué, no que quede 'en curso'."""
    respuesta = service.UpdaterService().request_check()

    assert respuesta["accepted"] is False
    assert respuesta["current"] == VERSION
    assert "Google Play" in respuesta["reason"]


def test_el_hilo_del_actualizador_no_queda_dando_vueltas(desde_play, monkeypatch):
    """Sin nada que chequear no tiene sentido despertarse cada pocas horas."""
    monkeypatch.setattr(service, "FIRST_CHECK_DELAY_SECONDS", 0)
    updater = service.UpdaterService()

    hilo = updater.start()
    hilo.join(timeout=5)

    assert not hilo.is_alive()
    assert updater.last_result[0] == "tienda"


def test_el_apk_de_github_sigue_consultando_releases(android, monkeypatch):
    """El corte es solo para Play (y para el APK que no puede instalar nada:
    ver test_updater_apk_de_github.py)."""
    consultas = []
    monkeypatch.setattr(service.appliers, "android_puede_completar_la_instalacion",
                        lambda: True)

    def fetch_latest(repo=None, session=None):
        consultas.append(repo)
        raise release_source.ReleaseUnavailable("sin red")

    monkeypatch.setattr(release_source, "fetch_latest", fetch_latest)
    monkeypatch.setattr(staging, "cleanup_stale", lambda: None)

    estado, _ = service.UpdaterService().check_once()

    assert estado == "error" and len(consultas) == 1
