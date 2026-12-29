# coding=utf-8
"""
El autocontrol: que un servicio de impresión colgado se reinicie solo.

Android reinicia un servicio cuando su proceso muere, no cuando se cuelga. Python
avisa en cada vuelta que sigue avanzando (`latir`, en android/app/service.py) y
un hilo de Java, que no depende de Python, termina el proceso si deja de hacerlo
(android_src/.../Autocontrol.java). Android lo reinicia enseguida.

La parte de Java se prueba con la clase real contra dobles de Android (ver
soporte_java_android.py). Quién late y quién no, en test_servicio_android_bucle.py.
"""

import os
import re

import pytest

import soporte_java_android as soporte

SERVICIO_PY = os.path.join(soporte.RAIZ, "src", "fiscalberry", "android", "app", "service.py")
CAIDAS = "crash-servicio.log"

con_jdk = pytest.mark.skipif(not soporte.JDK, reason="hace falta un JDK (javac y java)")


@pytest.fixture
def equipo(tmp_path):
    return soporte.Equipo(tmp_path)


@con_jdk
def test_si_python_deja_de_avanzar_se_termina_el_proceso_una_sola_vez(equipo):
    """Antes le pide a Python el rastro de sus hilos. Y no detiene el servicio:
    a uno detenido Android no lo reinicia."""
    pasos = soporte.correr("PruebaAutocontrol", equipo.archivos, "colgado")

    assert pasos == ["señal 12 a 4321", "proceso terminado 4321"]
    assert "colgado" in (equipo.archivos / CAIDAS).read_text(encoding="utf-8")


@con_jdk
def test_mientras_avanza_no_lo_toca(equipo):
    pasos = soporte.correr("PruebaAutocontrol", equipo.archivos, "late")

    assert pasos == ["-- deja de latir", "señal 12 a 4321", "proceso terminado 4321"]


@con_jdk
def test_sin_poder_dejar_el_rastro_se_reinicia_igual(equipo):
    """Con el almacenamiento lleno, por ejemplo."""
    (equipo.archivos / CAIDAS).mkdir()

    pasos = soporte.correr("PruebaAutocontrol", equipo.archivos, "colgado")

    assert pasos[-1] == "proceso terminado 4321"


def test_espera_mas_que_cualquier_demora_normal():
    """Cinco minutos, contados en vueltas: con el equipo dormido o el proceso
    congelado no corre, y al despertar no parece un cuelgue."""
    fuente = soporte.fuente("Autocontrol.java")
    vuelta = int(re.search(r"VUELTA_MS = (\d+) \* 1000L;", fuente).group(1))
    vueltas = int(re.search(r"VUELTAS_SIN_LATIDO = (\d+);", fuente).group(1))

    assert vuelta * vueltas == 300
    assert "currentTimeMillis" not in fuente


def test_nunca_detiene_el_servicio():
    fuente = soporte.fuente("Autocontrol.java")

    for detener in ("stopSelf", "stopService", "stopForeground"):
        assert detener not in fuente


def test_el_archivo_de_caidas_es_el_que_python_pasa_al_log():
    with open(SERVICIO_PY, encoding="utf-8") as fuente:
        assert 'ARCHIVO_DE_CAIDAS = "%s"' % CAIDAS in fuente.read()
    assert 'ARCHIVO_DE_CAIDAS = "%s"' % CAIDAS in soporte.fuente("Autocontrol.java")
