# coding=utf-8
"""
El control del APK / App Bundle para Google Play
(build_tools/verificar_android_play.py).

Lo corre la CI sobre lo que compila buildozer. Acá se prueba con archivos
armados a mano: un ELF mínimo con la alineación que se quiera y un zip con la
forma de un APK o de un AAB.
"""

import importlib.util
import os
import struct
import zipfile

import pytest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope="module")
def verificador():
    ruta = os.path.join(RAIZ, "build_tools", "verificar_android_play.py")
    spec = importlib.util.spec_from_file_location("verificar_android_play", ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def elf(alineaciones, bits=64):
    """Un ELF mínimo con un segmento PT_LOAD por cada alineación pedida.

    Antes de los PT_LOAD va un segmento de otro tipo (PT_NOTE) alineado a 4
    bytes, como en una librería real: no tiene que contar.
    """
    segmentos = [(4, 4)] + [(1, a) for a in alineaciones]   # (p_type, p_align)
    if bits == 64:
        cabecera = bytearray(0x40)
        cabecera[:6] = b"\x7fELF\x02\x01"
        struct.pack_into("<Q", cabecera, 0x20, 0x40)                 # e_phoff
        struct.pack_into("<HH", cabecera, 0x36, 0x38, len(segmentos))  # e_phentsize, e_phnum
        cuerpo = b""
        for p_type, p_align in segmentos:
            ph = bytearray(0x38)
            struct.pack_into("<I", ph, 0, p_type)
            struct.pack_into("<Q", ph, 0x30, p_align)
            cuerpo += bytes(ph)
    else:
        cabecera = bytearray(0x34)
        cabecera[:6] = b"\x7fELF\x01\x01"
        struct.pack_into("<I", cabecera, 0x1C, 0x34)
        struct.pack_into("<HH", cabecera, 0x2A, 0x20, len(segmentos))
        cuerpo = b""
        for p_type, p_align in segmentos:
            ph = bytearray(0x20)
            struct.pack_into("<I", ph, 0, p_type)
            struct.pack_into("<I", ph, 0x1C, p_align)
            cuerpo += bytes(ph)
        cuerpo += b"\0" * 0x20   # un ELF de 32 bits real nunca es tan corto
    return bytes(cabecera) + cuerpo


def armar_paquete(ruta, libs, prefijo="lib", clases=True):
    """Un zip con la forma de un APK (lib/...) o de un AAB (base/lib/...)."""
    dex = b"dex\n035\0"
    if clases:
        dex += (b"Lcom/paxapos/fiscalberry/BootReceiver;\0"
                b"Lcom/paxapos/fiscalberry/FiscalberryService;\0")
    with zipfile.ZipFile(ruta, "w") as z:
        z.writestr("classes.dex" if prefijo == "lib" else "base/dex/classes.dex", dex)
        for abi, archivos in libs.items():
            for nombre, datos in archivos.items():
                z.writestr("%s/%s/%s" % (prefijo, abi, nombre), datos)
    return str(ruta)


def libs_de_una_app(alineacion_64=16384):
    return {
        abi: {
            "libpython3.14.so": elf([alineacion, alineacion], bits),
            "libSDL2.so": elf([alineacion], bits),
            "libpybundle.so": b"\x1f\x8b\x08 esto es un tar.gz, no un ELF",
        }
        for abi, bits, alineacion in (("arm64-v8a", 64, alineacion_64),
                                      ("armeabi-v7a", 32, 4096),
                                      ("x86_64", 64, alineacion_64))
    }


# ---------------------------------------------------------------------------
# Alineación de un ELF
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bits", [64, 32])
def test_la_alineacion_es_la_del_segmento_cargable_mas_chico(verificador, bits):
    assert verificador.alineacion_elf(elf([65536, 16384, 65536], bits)) == 16384
    assert verificador.alineacion_elf(elf([4096, 16384], bits)) == 4096


def test_lo_que_no_es_un_elf_no_tiene_alineacion(verificador):
    assert verificador.alineacion_elf(b"") is None
    assert verificador.alineacion_elf(b"PK\x03\x04" + b"\0" * 100) is None
    assert verificador.alineacion_elf(b"\x7fELF") is None   # truncado


# ---------------------------------------------------------------------------
# Librerías de un APK / AAB
# ---------------------------------------------------------------------------

def test_un_app_bundle_bien_armado_no_tiene_problemas(verificador, tmp_path):
    aab = armar_paquete(tmp_path / "app.aab", libs_de_una_app(), prefijo="base/lib")

    problemas, informe = verificador.verificar(aab)

    assert problemas == []
    assert any("arm64-v8a" in linea and "2 alineadas a 16 KB" in linea for linea in informe)


def test_una_libreria_de_64_bits_a_4_kb_no_pasa(verificador, tmp_path):
    """Es lo que tiene hoy el APK de GitHub Releases, y por lo que Play lo rechaza."""
    aab = armar_paquete(tmp_path / "app.aab", libs_de_una_app(alineacion_64=4096),
                        prefijo="base/lib")

    problemas, _ = verificador.verificar(aab)

    assert sorted(problemas) == [
        "arm64-v8a/libSDL2.so alineada a 4096 bytes: Play exige 16 KB (16384)",
        "arm64-v8a/libpython3.14.so alineada a 4096 bytes: Play exige 16 KB (16384)",
        "x86_64/libSDL2.so alineada a 4096 bytes: Play exige 16 KB (16384)",
        "x86_64/libpython3.14.so alineada a 4096 bytes: Play exige 16 KB (16384)",
    ]


def test_las_de_32_bits_pueden_seguir_a_4_kb(verificador, tmp_path):
    """El requisito de 16 KB es solo para equipos de 64 bits."""
    libs = libs_de_una_app()
    assert verificador.alineacion_elf(libs["armeabi-v7a"]["libSDL2.so"]) == 4096

    problemas, _ = verificador.verificar(
        armar_paquete(tmp_path / "app.aab", libs, prefijo="base/lib"))

    assert problemas == []


def test_falta_una_arquitectura(verificador, tmp_path):
    libs = libs_de_una_app()
    del libs["armeabi-v7a"]

    problemas, _ = verificador.verificar(
        armar_paquete(tmp_path / "app.aab", libs, prefijo="base/lib"))

    assert problemas == ["falta la arquitectura armeabi-v7a"]


def test_una_arquitectura_sin_el_codigo_python_no_pasa(verificador, tmp_path):
    libs = libs_de_una_app()
    del libs["arm64-v8a"]["libpybundle.so"]
    del libs["arm64-v8a"]["libpython3.14.so"]

    problemas, _ = verificador.verificar(
        armar_paquete(tmp_path / "app.aab", libs, prefijo="base/lib"))

    assert sorted(problemas) == [
        "arm64-v8a: falta libpybundle.so (el código Python)",
        "arm64-v8a: falta libpython3.x.so",
    ]


def test_sin_las_clases_java_el_servicio_no_arrancaria_solo(verificador, tmp_path):
    aab = armar_paquete(tmp_path / "app.aab", libs_de_una_app(), prefijo="base/lib",
                        clases=False)

    problemas, _ = verificador.verificar(aab)

    assert sorted(problemas) == [
        "falta la clase Java com.paxapos.fiscalberry.BootReceiver",
        "falta la clase Java com.paxapos.fiscalberry.FiscalberryService",
    ]


# ---------------------------------------------------------------------------
# Manifest compilado (lo que androguard devuelve de un APK)
# ---------------------------------------------------------------------------

MANIFEST_COMPILADO = """<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    android:versionCode="102430700" android:versionName="3.7.0"
    package="com.paxapos.fiscalberry">
  <uses-sdk android:minSdkVersion="24" android:targetSdkVersion="36"/>
  <uses-permission android:name="android.permission.INTERNET"/>
  <uses-permission android:name="android.permission.FOREGROUND_SERVICE"/>
  <uses-permission android:name="android.permission.FOREGROUND_SERVICE_CONNECTED_DEVICE"/>
  <uses-permission android:name="android.permission.CHANGE_WIFI_STATE"/>
  <uses-permission android:name="android.permission.CHANGE_NETWORK_STATE"/>
  <uses-permission android:name="android.permission.WAKE_LOCK"/>
  <uses-permission android:name="android.permission.RECEIVE_BOOT_COMPLETED"/>
  <uses-permission android:name="android.permission.POST_NOTIFICATIONS"/>
  <application android:label="Fiscalberry" android:enableOnBackInvokedCallback="false">
    <activity android:name="org.kivy.android.PythonActivity" android:exported="true"/>
    <service android:name="com.paxapos.fiscalberry.ServiceFiscalberryservice"
             android:foregroundServiceType="0x00000010"
             android:process=":service_fiscalberryservice"/>
    <receiver android:name="com.paxapos.fiscalberry.BootReceiver"
              android:enabled="true" android:exported="false">
      <intent-filter>
        <action android:name="android.intent.action.BOOT_COMPLETED"/>
        <action android:name="android.intent.action.MY_PACKAGE_REPLACED"/>
      </intent-filter>
    </receiver>
  </application>
</manifest>
"""


def test_un_manifest_compilado_correcto_pasa(verificador):
    problemas, resumen = verificador.problemas_del_manifest_compilado(
        MANIFEST_COMPILADO, minimo_esperado=24, release=True)

    assert problemas == []
    assert "target API 36" in resumen and "3.7.0" in resumen


def test_target_viejo_no_pasa(verificador):
    viejo = MANIFEST_COMPILADO.replace('targetSdkVersion="36"', 'targetSdkVersion="35"')

    problemas, _ = verificador.problemas_del_manifest_compilado(viejo, 24, False)

    assert problemas == ["target API 35: Play exige 36 o más"]


def test_otro_paquete_no_pasa(verificador):
    """Con otro nombre de paquete sería otra app: no actualizaría la instalada."""
    otro = MANIFEST_COMPILADO.replace('package="com.paxapos.fiscalberry"',
                                      'package="com.paxapos.fiscalberry.play"')

    problemas, _ = verificador.problemas_del_manifest_compilado(otro, 24, False)

    assert len(problemas) == 1 and "paquete" in problemas[0]


def test_un_version_code_mayor_al_tope_de_play_no_pasa(verificador):
    """Una versión de cuatro partes (3.7.0.1) genera un código de 11 dígitos."""
    grande = MANIFEST_COMPILADO.replace('versionCode="102430700"', 'versionCode="10243070001"')

    problemas, _ = verificador.problemas_del_manifest_compilado(grande, 24, False)

    assert len(problemas) == 1 and "versionCode" in problemas[0]


def test_un_build_depurable_no_se_puede_publicar(verificador):
    depurable = MANIFEST_COMPILADO.replace(
        '<application ', '<application android:debuggable="true" ')

    para_probar, _ = verificador.problemas_del_manifest_compilado(depurable, 24, release=False)
    para_publicar, _ = verificador.problemas_del_manifest_compilado(depurable, 24, release=True)

    assert para_probar == []
    assert len(para_publicar) == 1 and "depurable" in para_publicar[0]


def test_las_reglas_del_manifest_son_las_del_hook(verificador):
    """Un permiso prohibido se detecta también en el APK ya compilado."""
    con_permiso = MANIFEST_COMPILADO.replace(
        "<application ",
        '<uses-permission android:name="android.permission.REQUEST_INSTALL_PACKAGES"/>\n'
        "  <application ")

    problemas, _ = verificador.problemas_del_manifest_compilado(con_permiso, 24, False)

    assert len(problemas) == 1 and "REQUEST_INSTALL_PACKAGES" in problemas[0]
