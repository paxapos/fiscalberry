# coding=utf-8
"""
En Android cada proceso escribe su propio archivo de registro.

La pantalla y el servicio de impresión son dos procesos. Compartían
`fiscalberry.log` con un RotatingFileHandler cada uno, que no está hecho para
eso: cuando uno rotaba, el otro seguía escribiendo en el archivo ya renombrado
y al rato rotaba el nuevo. Resultado: las líneas del servicio (los cortes de
conexión, el latido de "sigo vivo") terminaban en un `.1` que "Ver Logs" no
mostraba, justo las que soporte necesita.

El servicio se queda con `fiscalberry.log`, que es el que ya leen los scripts y
soporte; la pantalla escribe `fiscalberry-ui.log`. En escritorio no cambia nada.
"""

import logging
import os

import pytest

from fiscalberry.common import fiscalberry_logger as registro


@pytest.fixture
def carpeta(tmp_path, monkeypatch):
    """El módulo como recién importado, escribiendo en una carpeta propia."""
    raiz = logging.getLogger()
    nivel = raiz.level
    monkeypatch.setattr(registro, "_file_handler", None)
    monkeypatch.setattr(registro, "_motivo_sin_archivo", None)
    monkeypatch.setattr(registro, "_log_dir", lambda: str(tmp_path))
    monkeypatch.delenv("ANDROID_ARGUMENT", raising=False)
    monkeypatch.delenv("ANDROID_APP_PATH", raising=False)
    antes = list(raiz.handlers)
    yield tmp_path
    for handler in list(raiz.handlers):
        if handler not in antes:
            raiz.removeHandler(handler)
            handler.close()
    raiz.setLevel(nivel)


def _en_android(monkeypatch):
    monkeypatch.setenv("ANDROID_ARGUMENT", "/data/user/0/com.paxapos.fiscalberry/files/app")


def _archivos(carpeta):
    return sorted(os.listdir(carpeta))


def test_en_android_el_servicio_escribe_fiscalberry_log(carpeta, monkeypatch):
    _en_android(monkeypatch)

    registro.setup_file_logging(role="service")

    assert _archivos(carpeta) == ["fiscalberry.log"]


def test_en_android_la_pantalla_escribe_su_propio_archivo(carpeta, monkeypatch):
    _en_android(monkeypatch)

    registro.setup_file_logging(role="app")
    logging.getLogger("GUI").warning("desde la pantalla")

    assert _archivos(carpeta) == ["fiscalberry-ui.log"]
    assert "desde la pantalla" in (carpeta / "fiscalberry-ui.log").read_text(encoding="utf-8")


@pytest.mark.parametrize("rol", ["app", "cli", "service", "actualizador"])
def test_en_escritorio_todos_escriben_fiscalberry_log(carpeta, rol):
    registro.setup_file_logging(role=rol)

    assert _archivos(carpeta) == ["fiscalberry.log"]


def test_la_ruta_del_log_del_servicio_no_depende_de_quien_pregunta(carpeta, monkeypatch):
    """Scripts, soporte y el archivo de caídas se ubican por esta ruta."""
    _en_android(monkeypatch)
    registro.setup_file_logging(role="app")

    assert registro.getServiceLogFilePath() == str(carpeta / "fiscalberry.log")


def test_la_pantalla_muestra_primero_el_log_del_servicio(carpeta):
    (carpeta / "fiscalberry.log").write_text("servicio\n", encoding="utf-8")
    (carpeta / "fiscalberry-ui.log").write_text("pantalla\n", encoding="utf-8")

    assert registro.getLogFilePath() == str(carpeta / "fiscalberry.log")


def test_sin_log_del_servicio_la_pantalla_muestra_el_suyo(carpeta):
    """Equipo recién instalado: el servicio todavía no corrió nunca."""
    (carpeta / "fiscalberry-ui.log").write_text("pantalla\n", encoding="utf-8")

    assert registro.getLogFilePath() == str(carpeta / "fiscalberry-ui.log")


def test_el_registro_sin_ruta_junta_los_dos_procesos(carpeta):
    (carpeta / "fiscalberry.log").write_text(
        "2026-12-04 22:00:02 [service:7] INFO A: servicio\n", encoding="utf-8")
    (carpeta / "fiscalberry-ui.log").write_text(
        "2026-12-04 22:00:01 [app:9] INFO B: pantalla\n", encoding="utf-8")

    assert registro.readLogTail().splitlines() == [
        "2026-12-04 22:00:01 [app:9] INFO B: pantalla",
        "2026-12-04 22:00:02 [service:7] INFO A: servicio",
    ]


def test_hay_log_en_archivo_recien_cuando_se_pudo_abrir(carpeta):
    assert registro.hay_log_en_archivo() is False

    registro.setup_file_logging(role="service")

    assert registro.hay_log_en_archivo() is True
