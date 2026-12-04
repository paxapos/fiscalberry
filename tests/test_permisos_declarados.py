# coding=utf-8
"""
Solo se piden (y se dan por faltantes) los permisos que el APK instalado declara.

Android rechaza al instante, sin mostrar ningún diálogo, el pedido de un
permiso que no está en el manifest. La lista de permisos que arma la app es la
misma para todas las variantes del APK, y la de Google Play declara menos que
la de GitHub Releases: sin almacenamiento, sin ubicación, y con el Bluetooth
"viejo" solo hasta Android 11 (`maxSdkVersion`). Con la lista sin filtrar, en
el build de Play esos permisos quedaban "faltantes" para siempre: la app los
volvía a pedir en cada arranque y nunca llegaba a "todos los permisos
otorgados".
"""

import configparser
import os

import pytest

from fiscalberry.android import permissions as perms
from fiscalberry.common import android_context

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ALMACENAMIENTO = {"android.permission.READ_EXTERNAL_STORAGE",
                  "android.permission.WRITE_EXTERNAL_STORAGE"}
UBICACION = {"android.permission.ACCESS_COARSE_LOCATION",
             "android.permission.ACCESS_FINE_LOCATION"}
BLUETOOTH_VIEJO = {"android.permission.BLUETOOTH", "android.permission.BLUETOOTH_ADMIN"}
BLUETOOTH_NUEVO = {"android.permission.BLUETOOTH_CONNECT", "android.permission.BLUETOOTH_SCAN"}
NOTIFICACIONES = "android.permission.POST_NOTIFICATIONS"


def permisos_del_build_de_play(api_level):
    """Lo que Android informa como declarado por el APK de Play en un equipo con
    ese nivel de API: los permisos del spec, menos los que quedaron fuera por
    `maxSdkVersion` (el sistema directamente no los lista)."""
    spec = configparser.ConfigParser(interpolation=None)
    spec.read(os.path.join(RAIZ, "buildozer.play.android.spec"), encoding="utf-8")
    declarados = []
    for permiso in spec["app"]["android.permissions"].split(","):
        permiso = permiso.strip()
        tope = None
        if permiso.startswith("("):
            campos = dict(c.split("=", 1) for c in permiso[1:-1].split(";"))
            permiso = campos["name"]
            tope = campos.get("maxSdkVersion")
        if tope is not None and api_level > int(tope):
            continue
        declarados.append(permiso if "." in permiso else "android.permission." + permiso)
    return declarados


@pytest.fixture
def android(monkeypatch):
    """Como si corriera en Android. `estado` controla la versión, lo que declara
    el APK y lo que el usuario ya otorgó."""
    estado = {"declarados": None, "otorgados": set(), "pedidos": []}

    def configurar(api_level, declarados):
        monkeypatch.setattr(perms, "ANDROID_API_LEVEL", api_level)
        estado["declarados"] = declarados

    monkeypatch.setattr(perms, "ANDROID", True)
    monkeypatch.setattr(perms, "get_declared_permissions", lambda: estado["declarados"])
    monkeypatch.setattr(perms, "check_permission",
                        lambda permiso: permiso in estado["otorgados"], raising=False)
    monkeypatch.setattr(perms, "request_permissions",
                        lambda permisos: estado["pedidos"].append(list(permisos)),
                        raising=False)
    estado["configurar"] = configurar
    return estado


# ---------------------------------------------------------------------------
# Qué permisos se piden
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("api_level", [24, 26, 28, 29, 30, 31, 33, 34, 35, 36])
def test_en_el_build_de_play_no_se_pide_nada_que_el_apk_no_declare(android, api_level):
    declarados = permisos_del_build_de_play(api_level)
    android["configurar"](api_level, declarados)

    pedidos = perms.get_required_permissions()

    assert pedidos, "la lista no puede quedar vacía"
    assert set(pedidos) <= set(declarados)
    assert not set(pedidos) & (ALMACENAMIENTO | UBICACION)


def test_android_14_desde_play_pide_bluetooth_y_notificaciones(android):
    android["configurar"](34, permisos_del_build_de_play(34))

    pedidos = set(perms.get_required_permissions())

    assert BLUETOOTH_NUEVO <= pedidos
    assert NOTIFICACIONES in pedidos
    # Declarados solo hasta Android 11: acá no existen para el sistema.
    assert not pedidos & BLUETOOTH_VIEJO


def test_android_10_desde_play_usa_el_bluetooth_viejo_sin_ubicacion(android):
    """Imprimir en una impresora emparejada no necesita ubicación."""
    android["configurar"](29, permisos_del_build_de_play(29))

    pedidos = set(perms.get_required_permissions())

    assert BLUETOOTH_VIEJO <= pedidos
    assert not pedidos & (UBICACION | BLUETOOTH_NUEVO)


def test_si_no_se_puede_leer_el_apk_se_pide_la_lista_de_siempre(android):
    """Ante la duda no se filtra: un error de lectura no puede dejar a la app
    sin pedir Bluetooth ni notificaciones."""
    android["configurar"](34, None)

    pedidos = set(perms.get_required_permissions())

    assert BLUETOOTH_NUEVO | BLUETOOTH_VIEJO | {NOTIFICACIONES} <= pedidos


def test_el_apk_de_github_no_cambia(android):
    """Ese APK declara todo lo que la app pide: el filtro no le saca nada."""
    android["configurar"](30, None)
    de_siempre = perms.get_required_permissions()

    android["configurar"](30, de_siempre + ["android.permission.REQUEST_INSTALL_PACKAGES"])

    assert perms.get_required_permissions() == de_siempre


# ---------------------------------------------------------------------------
# El arranque de la app
# ---------------------------------------------------------------------------

def test_en_play_con_todo_otorgado_no_queda_nada_faltante(android):
    declarados = permisos_del_build_de_play(34)
    android["configurar"](34, declarados)
    android["otorgados"] = set(declarados)

    estado = perms.check_all_permissions()

    assert estado["missing"] == []
    assert estado["all_granted"] is True


def test_en_play_con_todo_otorgado_no_se_vuelve_a_pedir_nada(android):
    declarados = permisos_del_build_de_play(34)
    android["configurar"](34, declarados)
    android["otorgados"] = set(declarados)

    perms.request_all_permissions()

    assert android["pedidos"] == []


def test_lo_que_falta_y_esta_declarado_se_sigue_pidiendo(android):
    declarados = permisos_del_build_de_play(34)
    android["configurar"](34, declarados)
    android["otorgados"] = set(declarados) - BLUETOOTH_NUEVO - {NOTIFICACIONES}

    perms.request_all_permissions()

    assert len(android["pedidos"]) == 1
    assert set(android["pedidos"][0]) == BLUETOOTH_NUEVO | {NOTIFICACIONES}


# ---------------------------------------------------------------------------
# Leer lo que declara el APK
# ---------------------------------------------------------------------------

class _Contexto:
    """Hace de Activity/Service de Android."""

    def __init__(self, permisos=None, error=None):
        self._permisos, self._error = permisos, error
        self.consultas = []

    def getPackageName(self):
        return "com.paxapos.fiscalberry"

    def getPackageManager(self):
        contexto = self

        class PackageManager:
            def getPackageInfo(self, paquete, flags):
                contexto.consultas.append((paquete, flags))
                if contexto._error:
                    raise contexto._error

                class PackageInfo:
                    requestedPermissions = contexto._permisos

                return PackageInfo()

        return PackageManager()


def test_se_leen_los_permisos_del_paquete_instalado(monkeypatch):
    contexto = _Contexto(["android.permission.INTERNET", "android.permission.WAKE_LOCK"])
    monkeypatch.setattr(android_context, "get_android_context", lambda: contexto)

    assert android_context.get_declared_permissions() == [
        "android.permission.INTERNET", "android.permission.WAKE_LOCK"]
    # PackageManager.GET_PERMISSIONS: sin ese flag Android no devuelve la lista.
    assert contexto.consultas == [("com.paxapos.fiscalberry", 4096)]


def test_un_apk_sin_permisos_es_una_lista_vacia(monkeypatch):
    monkeypatch.setattr(android_context, "get_android_context", lambda: _Contexto(None))

    assert android_context.get_declared_permissions() == []


def test_si_android_falla_no_se_sabe(monkeypatch):
    contexto = _Contexto(error=RuntimeError("NameNotFoundException"))
    monkeypatch.setattr(android_context, "get_android_context", lambda: contexto)

    assert android_context.get_declared_permissions() is None


def test_fuera_de_android_no_se_sabe():
    """Sin pyjnius no hay contexto: None, no una excepción."""
    assert android_context.get_declared_permissions() is None


def test_el_actualizador_lee_los_permisos_del_mismo_lugar(monkeypatch):
    from fiscalberry.common.updater import install_kind

    monkeypatch.setattr(android_context, "get_android_context",
                        lambda: _Contexto(["android.permission.INTERNET"]))

    assert install_kind._android_permisos_declarados() == ["android.permission.INTERNET"]
