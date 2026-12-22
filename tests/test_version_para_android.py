# coding=utf-8
"""
El número de versión tiene que servir para Android.

Android no ordena las versiones por el texto ("3.7.0") sino por un número
entero, el versionCode, y Google Play solo acepta una actualización si ese
número es MAYOR que el de la versión publicada. python-for-android lo arma
solo a partir del texto de `fiscalberry/version.py`:

    "10" + Android mínimo + (cada parte de la versión, de a dos dígitos)
    3.7.0 con Android mínimo 24  ->  10 24 3 07 00  ->  102430700

De ahí salen tres trampas, que con estos tests se ven al cambiar la versión y
no después de media hora de build (o al subir el archivo a Play):

  - una cuarta parte ("3.7.0.1") da un número más grande que el máximo que
    acepta Android (2.100.000.000);
  - una parte de 100 o más se pisa con la de al lado: 3.100.0 daría el mismo
    número que 4.0.0, y la 3.99.0 quedaría "más nueva" que la 3.100.0;
  - cualquier cosa que no sea un número ("3.8.0-beta") corta el build.
"""

import configparser
import os

import pytest

from fiscalberry.version import VERSION

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# El máximo que acepta Google Play para versionCode.
VERSION_CODE_MAXIMO = 2100000000


def _android_minimo(spec):
    config = configparser.ConfigParser(interpolation=None)
    config.read(os.path.join(RAIZ, spec), encoding="utf-8")
    return config.get("app", "android.minapi")


def version_code(version, android_minimo):
    """La misma cuenta que hace python-for-android (bootstraps/common/build/build.py)."""
    codigo = 0
    for parte in version.split("."):
        codigo = codigo * 100 + int(parte)
    return int("10%s%d" % (android_minimo, codigo))


def test_la_cuenta_es_la_de_python_for_android():
    assert version_code("3.7.0", "24") == 102430700


def test_la_version_son_tres_numeros():
    partes = VERSION.split(".")

    assert len(partes) == 3, "con una cuarta parte el versionCode supera el máximo de Android"
    assert all(parte.isdigit() for parte in partes), \
        "python-for-android convierte cada parte a número: un sufijo corta el build"


def test_ninguna_parte_de_la_version_llega_a_100():
    assert all(int(parte) < 100 for parte in VERSION.split(".")), \
        "cada parte ocupa dos dígitos del versionCode: de 100 en adelante se pisa con la de al lado"


@pytest.mark.parametrize("spec", ["buildozer.play.android.spec", "buildozer.spec"])
def test_el_version_code_entra_en_lo_que_acepta_google_play(spec):
    assert 0 < version_code(VERSION, _android_minimo(spec)) <= VERSION_CODE_MAXIMO


def test_la_variante_de_play_siempre_le_gana_al_apk_de_fuera_de_play():
    """Quien instaló el APK descargado tiene que poder pasarse a la versión de
    Play sin desinstalar: para la misma versión, la de Play tiene que tener un
    versionCode mayor o igual."""
    assert (version_code(VERSION, _android_minimo("buildozer.play.android.spec"))
            >= version_code(VERSION, _android_minimo("buildozer.spec")))
