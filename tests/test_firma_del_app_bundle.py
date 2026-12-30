# coding=utf-8
"""
La firma del App Bundle (build_tools/firmar_app_bundle.sh).

El workflow de Play compila el App Bundle sin firmar y lo firma aparte, con
este script, recién cuando el APK del mismo build pasó por los emuladores. Acá
se prueba con una clave hecha en el momento y un zip con la forma de un bundle.
"""

import os
import shutil
import subprocess
import zipfile

import pytest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUION = os.path.join(RAIZ, "build_tools", "firmar_app_bundle.sh")
CLAVE = "ensayo-de-firma"

pytestmark = pytest.mark.skipif(
    not (shutil.which("jarsigner") and shutil.which("keytool")),
    reason="hace falta un JDK (jarsigner y keytool)")


@pytest.fixture(scope="module")
def keystore(tmp_path_factory):
    ruta = str(tmp_path_factory.mktemp("firma") / "ensayo.keystore")
    subprocess.run(
        ["keytool", "-genkeypair", "-keystore", ruta, "-storepass", CLAVE, "-keypass", CLAVE,
         "-alias", "fiscalberry", "-keyalg", "RSA", "-keysize", "2048", "-validity", "2",
         "-dname", "CN=Ensayo de firma"],
        check=True, capture_output=True)
    return ruta


@pytest.fixture
def bundle(tmp_path):
    ruta = str(tmp_path / "app.aab")
    with zipfile.ZipFile(ruta, "w") as z:
        z.writestr("base/manifest/AndroidManifest.xml", b"manifest")
        z.writestr("base/dex/classes.dex", b"dex")
    return ruta


def firmar(entrada, salida, keystore, clave=CLAVE, alias="fiscalberry"):
    return subprocess.run(
        ["bash", GUION, entrada, salida, keystore, alias],
        env=dict(os.environ, CLAVE_DEL_KEYSTORE=clave), capture_output=True, text=True)


def test_firma_el_bundle_y_deja_el_original_como_estaba(bundle, keystore, tmp_path):
    salida = str(tmp_path / "firmado.aab")
    antes = open(bundle, "rb").read()

    resultado = firmar(bundle, salida, keystore)

    assert resultado.returncode == 0, resultado.stderr
    with zipfile.ZipFile(salida) as z:
        nombres = z.namelist()
        assert z.read("base/dex/classes.dex") == b"dex"
    assert any(n.startswith("META-INF/") and n.endswith(".RSA") for n in nombres)
    assert open(bundle, "rb").read() == antes
    # La clave no puede quedar en el log de la corrida.
    assert CLAVE not in resultado.stdout + resultado.stderr


@pytest.mark.parametrize("mal, dice", [
    ({"clave": "otra-clave"}, "password was incorrect"),
    ({"alias": "otro-alias"}, "otro-alias"),
    ({"cortado": True}, "keystore"),
])
def test_si_no_puede_firmar_dice_por_que_y_no_queda_ningun_archivo(
        bundle, keystore, tmp_path, mal, dice):
    """La causa la escribe jarsigner por la salida estándar: se tiraba, y la
    corrida terminaba en rojo sin ningún mensaje."""
    salida = str(tmp_path / "firmado.aab")
    if mal.pop("cortado", False):
        cortado = tmp_path / "cortado.keystore"
        cortado.write_bytes(open(keystore, "rb").read()[:500])
        keystore = str(cortado)

    resultado = firmar(bundle, salida, keystore, **mal)

    assert resultado.returncode != 0
    assert dice in resultado.stderr
    assert not os.path.exists(salida)
    assert CLAVE not in resultado.stdout + resultado.stderr


def test_un_bundle_ya_firmado_no_se_firma_otra_vez(bundle, keystore, tmp_path):
    firmado = str(tmp_path / "firmado.aab")
    assert firmar(bundle, firmado, keystore).returncode == 0

    resultado = firmar(firmado, str(tmp_path / "otra-vez.aab"), keystore)

    assert resultado.returncode != 0
    assert "ya está firmado" in resultado.stderr
    assert not os.path.exists(str(tmp_path / "otra-vez.aab"))
