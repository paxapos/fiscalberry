# coding=utf-8
"""
Tests de la lista de permisos que se piden en Android.

El caso que fijan estos tests es feo y silencioso: desde Android 11 (API 30), si
ACCESS_BACKGROUND_LOCATION viaja en el mismo pedido que otros permisos de
ubicación, el sistema IGNORA EL LOTE ENTERO — no aparece ningún diálogo y no se
otorga nada, ni siquiera los permisos no relacionados. En campo se veía como
"la app nunca me pide permisos".
"""

import pytest

from fiscalberry.android import permissions as perms

BACKGROUND_LOCATION = "android.permission.ACCESS_BACKGROUND_LOCATION"


def _permisos_para(monkeypatch, api_level):
    monkeypatch.setattr(perms, "ANDROID", True)
    monkeypatch.setattr(perms, "ANDROID_API_LEVEL", api_level)
    return perms.get_required_permissions()


@pytest.mark.parametrize("api_level", [23, 29, 30, 31, 33, 34, 35])
def test_nunca_se_pide_background_location(monkeypatch, api_level):
    assert BACKGROUND_LOCATION not in _permisos_para(monkeypatch, api_level)


def test_android_15_pide_notificaciones_y_bluetooth(monkeypatch):
    permisos = _permisos_para(monkeypatch, 35)

    assert "android.permission.POST_NOTIFICATIONS" in permisos
    assert "android.permission.BLUETOOTH_CONNECT" in permisos
    assert "android.permission.BLUETOOTH_SCAN" in permisos


@pytest.mark.parametrize("api_level", [23, 24, 28, 29, 30, 31, 33, 35, 36])
def test_no_se_pide_ubicacion_en_ninguna_version(monkeypatch, api_level):
    """Antes de Android 12 la ubicación hacía falta para DESCUBRIR equipos
    Bluetooth, y Fiscalberry solo usa impresoras ya emparejadas (ver
    test_bluetooth_sin_descubrimiento.py). En un servicio de impresión, pedirla
    asusta al usuario sin motivo."""
    permisos = _permisos_para(monkeypatch, api_level)

    assert "android.permission.ACCESS_FINE_LOCATION" not in permisos
    assert "android.permission.ACCESS_COARSE_LOCATION" not in permisos


def test_no_se_pide_schedule_exact_alarm(monkeypatch):
    """Solo se concede desde Ajustes: pedirlo no abre diálogo y ensucia la lista."""
    assert "android.permission.SCHEDULE_EXACT_ALARM" not in _permisos_para(monkeypatch, 35)


def test_notificaciones_solo_desde_api_33(monkeypatch):
    assert "android.permission.POST_NOTIFICATIONS" not in _permisos_para(monkeypatch, 31)


# ---------------------------------------------------------------------------
# Pedir los permisos
# ---------------------------------------------------------------------------

BLUETOOTH = "android.permission.BLUETOOTH_CONNECT"
NOTIFICACIONES = "android.permission.POST_NOTIFICATIONS"


@pytest.fixture
def android(monkeypatch):
    """Android 14 de mentira: `otorgados` es lo que el usuario ya aceptó y
    `responder` simula que contesta el diálogo del sistema."""
    equipo = {"otorgados": set(), "pedidos": [], "avisar": None}

    def pedir(permisos, al_responder=None):
        equipo["pedidos"].append(list(permisos))
        equipo["avisar"] = al_responder

    def responder(aceptados):
        equipo["otorgados"] |= set(aceptados)
        pedidos = equipo["pedidos"][-1]
        equipo["avisar"](pedidos, [p in equipo["otorgados"] for p in pedidos])

    monkeypatch.setattr(perms, "ANDROID", True)
    monkeypatch.setattr(perms, "ANDROID_API_LEVEL", 34)
    monkeypatch.setattr(perms, "get_declared_permissions", lambda: None)
    monkeypatch.setattr(perms, "check_permission",
                        lambda permiso: permiso in equipo["otorgados"], raising=False)
    monkeypatch.setattr(perms, "request_permissions", pedir, raising=False)
    # El aviso se entrega por el reloj de Kivy; acá, en el momento.
    monkeypatch.setattr(perms, "_en_el_hilo_de_la_pantalla", lambda funcion: funcion())
    equipo["responder"] = responder
    return equipo


def _todos(_android):
    return set(perms.get_required_permissions())


def test_se_pide_solo_lo_que_falta_en_un_solo_dialogo(android):
    android["otorgados"] = _todos(android) - {BLUETOOTH, NOTIFICACIONES}

    assert perms.request_all_permissions() is True

    assert len(android["pedidos"]) == 1
    assert set(android["pedidos"][0]) == {BLUETOOTH, NOTIFICACIONES}


def test_con_todo_otorgado_no_aparece_ningun_dialogo_y_avisa_enseguida(android):
    android["otorgados"] = _todos(android)
    avisos = []

    assert perms.request_all_permissions(avisos.append) is True

    assert android["pedidos"] == []
    assert avisos == [True]


def test_avisa_recien_cuando_el_usuario_contesta(android):
    """Quien llama encadena lo que sigue (pedir el permiso de batería) cuando
    el diálogo ya se cerró, no encima."""
    android["otorgados"] = _todos(android) - {BLUETOOTH}
    avisos = []

    perms.request_all_permissions(avisos.append)
    assert avisos == []

    android["responder"]({BLUETOOTH})
    assert avisos == [True]


def test_si_el_usuario_niega_algo_avisa_que_no_estan_todos(android):
    android["otorgados"] = _todos(android) - {BLUETOOTH, NOTIFICACIONES}
    avisos = []

    perms.request_all_permissions(avisos.append)
    android["responder"]({NOTIFICACIONES})

    assert avisos == [False]


def test_un_dialogo_interrumpido_no_se_toma_como_aceptado(android):
    """Si el pedido se interrumpe (se rota la pantalla, se sale de la app),
    Android contesta con listas vacías."""
    android["otorgados"] = _todos(android) - {BLUETOOTH}
    avisos = []

    perms.request_all_permissions(avisos.append)
    android["avisar"]([], [])

    assert avisos == [False]


def test_si_android_no_deja_pedir_avisa_que_no_y_no_rompe(android, monkeypatch):
    def pedir(permisos, al_responder=None):
        raise RuntimeError("sin Activity")

    monkeypatch.setattr(perms, "request_permissions", pedir)
    avisos = []

    assert perms.request_all_permissions(avisos.append) is False

    assert avisos == [False]


def test_lo_que_falta_se_informa_por_nombre(android):
    android["otorgados"] = _todos(android) - {BLUETOOTH}

    assert perms.check_all_permissions() == {"all_granted": False, "missing": [BLUETOOTH]}


def test_un_permiso_que_no_se_puede_consultar_cuenta_como_faltante(android, monkeypatch):
    def consultar(permiso):
        if permiso == BLUETOOTH:
            raise RuntimeError("jni")
        return True

    monkeypatch.setattr(perms, "check_permission", consultar)

    assert perms.check_all_permissions()["missing"] == [BLUETOOTH]


def test_fuera_de_android_no_hay_nada_que_pedir(monkeypatch):
    monkeypatch.setattr(perms, "ANDROID", False)
    avisos = []

    assert perms.get_required_permissions() == []
    assert perms.check_all_permissions() == {"all_granted": True, "missing": []}
    assert perms.request_all_permissions(avisos.append) is True
    assert avisos == [True]


def test_no_quedan_las_funciones_que_nadie_llamaba():
    """Pedían permisos por separado (una todavía pedía ubicación) y nadie las
    usaba; una pantalla de permisos que tampoco existe las podía revivir."""
    for nombre in ("request_storage_permissions", "request_network_permissions",
                   "request_bluetooth_permissions", "get_permissions_status_summary",
                   "add_permission_granted_callback", "is_permission_supported",
                   "FISCALBERRY_PERMISSIONS"):
        assert not hasattr(perms, nombre), nombre
