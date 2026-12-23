# coding=utf-8
"""
El despertador: que el servicio de impresión vuelva aunque el equipo duerma.

Cuando el servicio muere, Android programa su reinicio para unos segundos
después, pero con un reloj que no avanza mientras la CPU duerme. Con la pantalla
apagada el único que la retenía era el propio servicio: el equipo se dormía
antes del reinicio y no se imprimía hasta que algo lo despertara. Se vio en el
emulador de Android 7.

Por eso el servicio, mientras vive, va corriendo para adelante una alarma
(android_src/.../Despertador.java). Si muere, nadie la corre, suena y despierta
al equipo el rato que Android necesita para reiniciarlo.

Es Java: se prueba con las clases reales contra dobles de Android
(ver soporte_java_android.py).
"""

import re

import pytest

import soporte_java_android as soporte

pytestmark = pytest.mark.skipif(not soporte.JDK, reason="hace falta un JDK (javac y java)")

ALARMA = ("alarma tipo=2 en=180000 para=com.paxapos.fiscalberry.Despertador "
          "inmutable=true reemplaza=true")


@pytest.fixture
def equipo(tmp_path):
    return soporte.Equipo(tmp_path)


@pytest.mark.parametrize("caso", ["app", "reinicio"])
@pytest.mark.parametrize("api", [24, 36])
def test_el_servicio_deja_puesta_la_alarma_antes_de_arrancar_python(equipo, caso, api):
    """Antes: si Python se cae al arrancar, también hay que poder volver."""
    equipo.vincular()

    pasos = soporte.correr("PruebaServicio", equipo.archivos, api, caso)

    assert pasos.count(ALARMA) == 1
    assert pasos.index(ALARMA) < pasos.index("python")


def test_en_un_equipo_sin_vincular_no_hay_alarma(equipo):
    pasos = soporte.correr("PruebaServicio", equipo.archivos, 36, "app")

    assert not any(paso.startswith("alarma") for paso in pasos)
    assert "python" in pasos


def test_con_el_servicio_vivo_la_alarma_no_llega_a_sonar():
    """Se pospone varias veces antes de vencer: una demora no la hace sonar."""
    fuente = soporte.fuente("Despertador.java")
    suena, pospone = (int(re.search(nombre + r" = (\d+) \* 60 \* 1000L;", fuente).group(1))
                      for nombre in ("SUENA_A_LOS_MS", "POSPONER_CADA_MS"))

    assert suena >= 3 * pospone


def test_cuando_suena_mantiene_despierto_al_equipo_mientras_android_reinicia(equipo):
    """El aviso queda sin contestar durante la espera: mientras tanto Android no
    da al proceso por ocioso, y no le anula el candado de CPU."""
    equipo.vincular()

    assert soporte.correr("PruebaDespertador", equipo.archivos) == [
        "candado Fiscalberry:Despertador tipo=1 ms=45000",
        "espera ms=45000",
        "aviso atendido",
    ]


def test_si_el_equipo_se_desvinculo_no_lo_despierta(equipo):
    assert soporte.correr("PruebaDespertador", equipo.archivos) == ["aviso atendido"]
