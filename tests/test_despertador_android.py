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

def _alarma(vez):
    return ("alarma tipo=2 en=180000 para=com.paxapos.fiscalberry.Despertador "
            "vez=%d inmutable=true reemplaza=true" % vez)


ALARMA = _alarma(1)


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


def test_el_servicio_vivo_la_va_posponiendo(equipo):
    """Con un solo inicio: si se pusiera una sola vez, sonaría a los tres
    minutos y después ya no quedaría ninguna."""
    equipo.vincular()

    pasos = soporte.correr("PruebaDespertador", equipo.archivos, "cuida")

    assert set(pasos) == {ALARMA}
    # Cada 20 ms durante medio segundo. Que Android vuelva a iniciar un servicio
    # que ya corre no suma otro que la posponga.
    assert 3 <= len(pasos) <= 27


def test_el_que_la_pospone_no_depende_de_la_hora_del_equipo():
    """java.util.Timer usa la hora de pared: si alguien corrige una hora
    adelantada, deja de correr hasta que el reloj vuelva a donde estaba."""
    assert "import java.util.Timer" not in soporte.fuente("Despertador.java")


def test_cuando_suena_mantiene_despierto_al_equipo_mientras_android_reinicia(equipo):
    """El aviso queda sin contestar durante la espera: mientras tanto Android no
    da al proceso por ocioso, y no le anula el candado de CPU. Y antes deja
    puesta la próxima: con varias muertes seguidas o poca memoria Android demora
    el reinicio más que lo que dura esta."""
    equipo.vincular()

    assert soporte.correr("PruebaDespertador", equipo.archivos, "suena", 1) == [
        _alarma(2),
        "candado Fiscalberry:Despertador tipo=1 ms=45000",
        "espera ms=45000",
        "aviso atendido",
    ]


def test_no_despierta_al_equipo_para_siempre(equipo):
    """Un servicio detenido a propósito no va a volver."""
    equipo.vincular()

    pasos = soporte.correr("PruebaDespertador", equipo.archivos, "suena", 5)

    assert not any(paso.startswith("alarma") for paso in pasos)
    assert "espera ms=45000" in pasos


def test_si_el_equipo_se_desvinculo_no_lo_despierta(equipo):
    assert soporte.correr("PruebaDespertador", equipo.archivos, "suena", 1) == ["aviso atendido"]


def test_si_lo_detuvieron_desde_la_app_no_lo_despierta(equipo):
    equipo.vincular()
    equipo.lo_detuvieron()

    assert soporte.correr("PruebaDespertador", equipo.archivos, "suena", 1) == ["aviso atendido"]
