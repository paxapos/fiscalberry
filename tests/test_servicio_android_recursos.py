# coding=utf-8
"""
La CPU y el WiFi que retiene el servicio de Android.

- WiFi: se pedía el modo WIFI_MODE_FULL_LOW_LATENCY en Android 10 o más, que
  solo vale con la pantalla prendida y la app al frente: para un servicio en
  segundo plano con la tableta apagada no hacía nada, y el WiFi entraba en
  ahorro de energía. El modo que vale con la pantalla apagada es
  WIFI_MODE_FULL_HIGH_PERF, en todas las versiones.
- CPU: se retiene a propósito mientras el equipo esté vinculado (sin eso los
  keepalive de las conexiones no corren con la pantalla apagada), y se suelta
  cuando el servicio termina.

Ninguno de los dos lleva cuenta de referencias: un solo release() los suelta.

Android se reemplaza por dobles.
"""

import logging

import pytest

from fiscalberry.android.app import service


class _Candado:
    def __init__(self, registro, nombre, se_retiene=True):
        self._registro, self._nombre = registro, nombre
        self._se_retiene = se_retiene
        self.retenido = False
        self.con_cuenta = True

    def setReferenceCounted(self, valor):
        self.con_cuenta = valor
        self._registro.append((self._nombre, "cuenta", valor))

    def acquire(self):
        self.retenido = self._se_retiene
        self._registro.append((self._nombre, "retener"))

    def release(self):
        self.retenido = False
        self._registro.append((self._nombre, "soltar"))

    def isHeld(self):
        return self.retenido


class _Energia:
    def __init__(self, equipo):
        self._equipo = equipo

    def newWakeLock(self, tipo, etiqueta):
        self._equipo.pedidos.append(("cpu", tipo, etiqueta))
        self._equipo.cpu = _Candado(self._equipo.registro, "cpu")
        return self._equipo.cpu


class _Wifi:
    def __init__(self, equipo):
        self._equipo = equipo

    def createWifiLock(self, modo, etiqueta):
        self._equipo.pedidos.append(("wifi", modo, etiqueta))
        self._equipo.wifi = _Candado(self._equipo.registro, "wifi",
                                     se_retiene=self._equipo.el_wifi_se_retiene)
        return self._equipo.wifi


@pytest.fixture
def android(monkeypatch):
    equipo = type("Equipo", (), {})()
    equipo.pedidos, equipo.registro = [], []
    equipo.cpu = equipo.wifi = None
    equipo.el_wifi_se_retiene = True
    servicios = {"power": _Energia(equipo), "wifi": _Wifi(equipo)}

    class Servicio:
        def getSystemService(self, nombre):
            return servicios[nombre]

    monkeypatch.setattr(service, "_servicio", lambda: Servicio())
    monkeypatch.setattr(service, "_wakelock", None)
    monkeypatch.setattr(service, "_wifi_lock", None)
    return equipo


def test_el_wifi_se_retiene_en_alto_rendimiento(android):
    assert service.retener_wifi() is True

    assert android.pedidos == [("wifi", 3, "Fiscalberry:ServiceWifiLock")]  # FULL_HIGH_PERF
    assert android.wifi.retenido


@pytest.mark.parametrize("api", [24, 28, 29, 33, 34, 36])
def test_el_modo_del_wifi_es_el_mismo_en_todas_las_versiones(android, monkeypatch, api):
    """Antes, de Android 10 en adelante se pedía el modo 4 (LOW_LATENCY)."""
    monkeypatch.setattr(service, "_nivel_de_api", lambda: api)
    monkeypatch.setattr(service.salud, "nivel_de_api", lambda: api)

    service.retener_wifi()

    assert android.pedidos == [("wifi", 3, "Fiscalberry:ServiceWifiLock")]


def test_el_wifi_no_lleva_cuenta_de_referencias(android):
    service.retener_wifi()

    assert android.registro == [("wifi", "cuenta", False), ("wifi", "retener")]


def test_queda_en_el_log_si_el_wifi_quedo_retenido(android, caplog):
    with caplog.at_level(logging.INFO, logger="AndroidService"):
        service.retener_wifi()

    assert "WiFi retenido en alto rendimiento: sí" in caplog.text


def test_queda_en_el_log_si_el_wifi_no_quedo_retenido(android, caplog):
    android.el_wifi_se_retiene = False

    with caplog.at_level(logging.INFO, logger="AndroidService"):
        service.retener_wifi()

    assert "WiFi retenido en alto rendimiento: NO" in caplog.text


def test_la_cpu_se_retiene_sin_prender_la_pantalla(android):
    assert service.retener_cpu() is True

    assert android.pedidos == [("cpu", 1, "Fiscalberry:ServiceWakeLock")]  # PARTIAL_WAKE_LOCK
    assert android.registro == [("cpu", "cuenta", False), ("cpu", "retener")]


def test_al_soltar_se_sueltan_los_dos(android):
    service.retener_cpu()
    service.retener_wifi()

    service.soltar_cpu_y_wifi()

    assert not android.cpu.retenido and not android.wifi.retenido
    assert service._wakelock is None and service._wifi_lock is None


def test_soltar_dos_veces_no_rompe(android):
    service.retener_cpu()
    service.retener_wifi()

    service.soltar_cpu_y_wifi()
    service.soltar_cpu_y_wifi()

    assert android.registro.count(("cpu", "soltar")) == 1
    assert android.registro.count(("wifi", "soltar")) == 1


def test_si_soltar_la_cpu_falla_el_wifi_se_suelta_igual(android):
    service.retener_cpu()
    service.retener_wifi()

    def falla():
        raise RuntimeError("jni")

    android.cpu.release = falla

    service.soltar_cpu_y_wifi()

    assert not android.wifi.retenido


def test_si_android_no_deja_retener_el_servicio_sigue(android, monkeypatch):
    class ServicioRoto:
        def getSystemService(self, nombre):
            raise RuntimeError("SecurityException")

    monkeypatch.setattr(service, "_servicio", lambda: ServicioRoto())

    assert service.retener_cpu() is False
    assert service.retener_wifi() is False


def test_fuera_de_android_no_hay_nada_que_retener():
    assert service.retener_cpu() is False
    assert service.retener_wifi() is False
    service.soltar_cpu_y_wifi()
