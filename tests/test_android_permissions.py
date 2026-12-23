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
