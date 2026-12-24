# coding=utf-8
"""
El control del APK / App Bundle para Google Play
(build_tools/verificar_android_play.py).

Lo corre la CI sobre lo que compila buildozer. Acá se prueba con archivos
armados a mano: un ELF mínimo con la alineación que se quiera y un zip con la
forma de un APK o de un AAB.
"""

import importlib.util
import io
import os
import struct
import tarfile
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


ARM64, ARM, X86_64 = 183, 40, 62      # e_machine


def elf(alineaciones, bits=64, maquina=None, extra=b""):
    """Un ELF mínimo con un segmento PT_LOAD por cada alineación pedida.

    Antes de los PT_LOAD va un segmento de otro tipo (PT_NOTE) alineado a 4
    bytes, como en una librería real: no tiene que contar.
    """
    if maquina is None:
        maquina = ARM64 if bits == 64 else ARM
    binario = _elf(alineaciones, bits)
    struct.pack_into("<H", binario, 0x12, maquina)
    return bytes(binario) + extra


def _elf(alineaciones, bits):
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
    return bytearray(bytes(cabecera) + cuerpo)


# El manifest como queda adentro de lo compilado: es lo que androguard devuelve
# de un APK, y lo que hay (en otro formato) en un App Bundle.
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
  <uses-permission android:name="android.permission.ACCESS_NETWORK_STATE"/>
  <uses-permission android:name="android.permission.ACCESS_WIFI_STATE"/>
  <uses-permission android:name="android.permission.BLUETOOTH_CONNECT"/>
  <uses-permission android:name="android.permission.RECEIVE_BOOT_COMPLETED"/>
  <uses-permission android:name="android.permission.POST_NOTIFICATIONS"/>
  <application android:label="Fiscalberry" android:enableOnBackInvokedCallback="false"
               android:dataExtractionRules="@7F0F0000">
    <activity android:name="org.kivy.android.PythonActivity" android:exported="true"/>
    <service android:name="com.paxapos.fiscalberry.ServiceFiscalberryservice"
             android:foregroundServiceType="0x00000010"
             android:process=":service_fiscalberryservice"/>
    <service android:name="com.paxapos.fiscalberry.Vigia"
             android:permission="android.permission.BIND_JOB_SERVICE"
             android:exported="false"/>
    <receiver android:name="com.paxapos.fiscalberry.Despertador"
              android:exported="false"/>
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

ANDROID = "http://schemas.android.com/apk/res/android"


def _varint(numero):
    salida = bytearray()
    while True:
        parte = numero & 0x7F
        numero >>= 7
        salida.append(parte | (0x80 if numero else 0))
        if not numero:
            return bytes(salida)


def _campo(numero, valor):
    """Un campo de protobuf: un número (varint) o un texto / mensaje anidado."""
    if isinstance(valor, int):
        return _varint(numero << 3) + _varint(valor)
    if isinstance(valor, str):
        valor = valor.encode("utf-8")
    return _varint(numero << 3 | 2) + _varint(len(valor)) + valor


_POSICION = _campo(3, _campo(1, 12) + _campo(2, 5))      # XmlNode.source


def _atributo_proto(nombre, texto, compilado=b""):
    """aapt.pb.XmlAttribute. `compilado` es el valor ya interpretado (Item)."""
    espacio, _, simple = nombre[1:].rpartition("}") if nombre.startswith("{") else ("", "", nombre)
    return _campo(4, (_campo(1, espacio) if espacio else b"") + _campo(2, simple)
                  + (_campo(3, texto) if texto else b"")
                  + _campo(4, _campo(1, 7))                # source
                  + (_campo(5, 0x0101021B) if espacio else b"")   # resource_id
                  + (_campo(6, compilado) if compilado else b""))


def _nodo_proto(elemento, atributos=None):
    """aapt.pb.XmlNode de un elemento, con sus hijos."""
    cuerpo = b""
    if elemento.tag == "manifest":
        cuerpo += _campo(1, _campo(1, "android") + _campo(2, ANDROID))
    cuerpo += _campo(3, elemento.tag)
    for nombre, texto in elemento.attrib.items():
        cuerpo += (atributos or _atributo_proto)(nombre, texto)
    for hijo in elemento:
        cuerpo += _campo(5, _campo(2, "\n    "))          # el espacio entre etiquetas
        cuerpo += _campo(5, _nodo_proto(hijo, atributos))
    return _campo(1, cuerpo) + _POSICION


def manifest_de_bundle(xml, atributos=None):
    """El AndroidManifest.xml de un App Bundle: el mismo XML, en el formato
    protobuf de aapt2 (aapt.pb.XmlNode, Resources.proto)."""
    import xml.etree.ElementTree as ET

    return _nodo_proto(ET.fromstring(xml), atributos)


VERSIONES_DE_CONEXION = os.path.join(RAIZ, "build_tools", "versiones_de_conexion.txt")


def versiones_fijadas():
    """{biblioteca: versión} de build_tools/versiones_de_conexion.txt."""
    fijadas = {}
    with open(VERSIONES_DE_CONEXION, encoding="utf-8") as archivo:
        for linea in archivo:
            linea = linea.split("#")[0].strip()
            if linea:
                nombre, version = linea.split("==")
                fijadas[nombre] = version
    return fijadas


def bibliotecas_instaladas(versiones):
    """Lo que deja pip en site-packages por cada biblioteca instalada."""
    return {"_python_bundle/site-packages/%s-%s.dist-info/METADATA"
            % (nombre.replace("-", "_"), version): b"Metadata-Version: 2.4\n"
            for nombre, version in versiones.items()}


def paquete_python(modulos, versiones=None):
    """libpybundle.so: el tar.gz con el código Python y sus módulos nativos.

    `versiones`: {biblioteca: versión} instaladas; por omisión, las fijadas."""
    destino = io.BytesIO()
    with tarfile.open(fileobj=destino, mode="w:gz") as tar:
        archivos = {"_python_bundle/stdlib.zip": b"PK\x05\x06" + b"\0" * 18,
                    "_python_bundle/site-packages/kivy/__init__.pyc": b"\0" * 16}
        archivos.update(bibliotecas_instaladas(
            versiones_fijadas() if versiones is None else versiones))
        archivos.update(modulos)
        for nombre, datos in archivos.items():
            miembro = tarfile.TarInfo(nombre)
            miembro.size = len(datos)
            tar.addfile(miembro, io.BytesIO(datos))
    return destino.getvalue()


def armar_paquete(ruta, libs, prefijo="lib", clases=True, reglas_de_copia=True,
                  manifest=MANIFEST_COMPILADO):
    """Un zip con la forma de un APK (lib/...) o de un AAB (base/lib/...).

    `manifest` (XML, o los bytes tal cual; None para no ponerlo) solo va en el
    AAB: el de un APK está en un formato que acá no se escribe."""
    dex = b"dex\n035\0"
    if clases:
        dex += (b"Lcom/paxapos/fiscalberry/BootReceiver;\0"
                b"Lcom/paxapos/fiscalberry/FiscalberryService;\0"
                b"Lcom/paxapos/fiscalberry/Desempaquetado;\0"
                b"Lcom/paxapos/fiscalberry/Vigia;\0"
                b"Lcom/paxapos/fiscalberry/Despertador;\0"
                b"Lcom/paxapos/fiscalberry/Autocontrol;\0")
    raiz = "" if prefijo == "lib" else "base/"
    with zipfile.ZipFile(ruta, "w") as z:
        z.writestr("classes.dex" if prefijo == "lib" else "base/dex/classes.dex", dex)
        if raiz and manifest is not None:
            z.writestr("base/manifest/AndroidManifest.xml",
                       manifest if isinstance(manifest, bytes) else manifest_de_bundle(manifest))
        if reglas_de_copia:
            z.writestr(raiz + "res/xml/fiscalberry_sin_copia.xml", b"<data-extraction-rules/>")
        for abi, archivos in libs.items():
            for nombre, datos in archivos.items():
                z.writestr("%s/%s/%s" % (prefijo, abi, nombre), datos)
    return str(ruta)


def libs_de_una_app(alineacion_64=16384, modulos=None, versiones=None):
    """`modulos`: {arquitectura: {ruta dentro del paquete de Python: binario}}.
    `versiones`: las bibliotecas instaladas en el paquete de Python."""
    libs = {}
    for abi, bits, maquina, alineacion in (("arm64-v8a", 64, ARM64, alineacion_64),
                                           ("armeabi-v7a", 32, ARM, 4096),
                                           ("x86_64", 64, X86_64, alineacion_64)):
        del_paquete = {"_python_bundle/site-packages/kivy/_clock.so":
                       elf([16384 if bits == 64 else 4096], bits, maquina),
                       "_python_bundle/modules/_ssl.cpython-314.so":
                       elf([16384 if bits == 64 else 4096], bits, maquina)}
        del_paquete.update((modulos or {}).get(abi, {}))
        libs[abi] = {
            "libpython3.14.so": elf([alineacion, alineacion], bits, maquina),
            "libSDL2.so": elf([alineacion], bits, maquina),
            "libpybundle.so": paquete_python(del_paquete, versiones),
        }
    return libs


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
        "falta la clase Java com.paxapos.fiscalberry.Autocontrol",
        "falta la clase Java com.paxapos.fiscalberry.BootReceiver",
        "falta la clase Java com.paxapos.fiscalberry.Desempaquetado",
        "falta la clase Java com.paxapos.fiscalberry.Despertador",
        "falta la clase Java com.paxapos.fiscalberry.FiscalberryService",
        "falta la clase Java com.paxapos.fiscalberry.Vigia",
    ]


# ---------------------------------------------------------------------------
# Los módulos nativos que van DENTRO del paquete de Python
# ---------------------------------------------------------------------------
#
# Play solo mira las librerías de lib/<arquitectura>/. Pero los módulos
# compilados de Python (los de Kivy, _ssl, pyjnius...) viajan adentro de
# libpybundle.so, que es un tar.gz, y Android los carga igual que a las demás:
# en un equipo con páginas de 16 KB, uno alineado a 4 KB cierra la app al
# importarlo. Nadie más lo controla.

@pytest.mark.parametrize("prefijo", ["lib", "base/lib"])
def test_sin_el_archivo_de_reglas_de_copia_no_pasa(verificador, tmp_path, prefijo):
    """El manifest apunta a ese recurso: si no está, los datos de la app (la
    vinculación) se copiarían al configurar otro equipo a partir de este."""
    paquete = armar_paquete(tmp_path / "app.zip", libs_de_una_app(), prefijo=prefijo,
                            reglas_de_copia=False)

    with zipfile.ZipFile(paquete) as z:
        problemas = verificador.problemas_de_recursos(z)

    assert len(problemas) == 1 and "fiscalberry_sin_copia" in problemas[0]


def test_el_control_completo_revisa_las_reglas_de_copia(verificador, tmp_path):
    aab = armar_paquete(tmp_path / "app.aab", libs_de_una_app(), prefijo="base/lib",
                        reglas_de_copia=False)

    problemas, _ = verificador.verificar(aab)

    assert len(problemas) == 1 and "fiscalberry_sin_copia" in problemas[0]


def test_en_32_bits_el_informe_no_cuenta_la_alineacion(verificador, tmp_path):
    """"0 alineadas a 16 KB" en la de 32 bits se leía como un problema, y no
    lo es: las páginas de 16 KB son solo de equipos de 64 bits."""
    aab = armar_paquete(tmp_path / "app.aab", libs_de_una_app(), prefijo="base/lib")

    _, informe = verificador.verificar(aab)

    de_32 = next(linea for linea in informe if linea.startswith("armeabi-v7a"))
    assert "alineadas" not in de_32
    assert "2 librerías nativas" in de_32 and "32 bits" in de_32


def test_un_modulo_de_python_de_64_bits_a_4_kb_no_pasa(verificador, tmp_path):
    libs = libs_de_una_app(modulos={
        "arm64-v8a": {"_python_bundle/site-packages/jnius/jnius.so": elf([4096, 16384])}})

    problemas, _ = verificador.verificar(
        armar_paquete(tmp_path / "app.aab", libs, prefijo="base/lib"))

    assert problemas == [
        "arm64-v8a: el módulo de Python site-packages/jnius/jnius.so está alineado a "
        "4096 bytes: en un equipo con páginas de 16 KB no carga"]


def test_los_modulos_de_python_de_32_bits_pueden_seguir_a_4_kb(verificador, tmp_path):
    libs = libs_de_una_app(modulos={
        "armeabi-v7a": {"_python_bundle/site-packages/jnius/jnius.so": elf([4096], 32)}})

    problemas, _ = verificador.verificar(
        armar_paquete(tmp_path / "app.aab", libs, prefijo="base/lib"))

    assert problemas == []


def test_el_informe_cuenta_los_modulos_de_python(verificador, tmp_path):
    _, informe = verificador.verificar(
        armar_paquete(tmp_path / "app.aab", libs_de_una_app(), prefijo="base/lib"))

    assert any("arm64-v8a" in linea and "2 módulos de Python" in linea for linea in informe)


@pytest.mark.parametrize("abi, binario_de_pc", [
    # En ARM se nota por la arquitectura del binario...
    ("arm64-v8a", elf([4096], 64, X86_64)),
    ("armeabi-v7a", elf([4096], 64, X86_64)),
    # ...y en x86_64 (emuladores, Chromebooks) porque está enlazado contra la
    # libc de Linux de escritorio, que Android no tiene.
    ("x86_64", elf([4096], 64, X86_64, extra=b"\0libc.so.6\0GLIBC_2.17\0")),
])
def test_un_binario_de_pc_en_el_paquete_se_avisa_pero_no_frena(verificador, tmp_path,
                                                             abi, binario_de_pc):
    """python-for-android instala con pip lo que no tiene receta, y pip elige el
    paquete compilado para la máquina que compila. En Android ese binario no
    carga: si el paquete tiene una alternativa en Python puro (PyYAML) no pasa
    nada; si no, falla al importarlo. Se informa para que alguien lo mire."""
    libs = libs_de_una_app(modulos={
        abi: {"_python_bundle/site-packages/yaml/_yaml.so": binario_de_pc}})

    problemas, informe = verificador.verificar(
        armar_paquete(tmp_path / "app.aab", libs, prefijo="base/lib"))

    assert problemas == []
    avisos = [linea for linea in informe if "aviso" in linea and abi in linea]
    assert len(avisos) == 1 and "site-packages/yaml/_yaml.so" in avisos[0]


def test_un_paquete_de_python_ilegible_no_pasa(verificador, tmp_path):
    libs = libs_de_una_app()
    libs["arm64-v8a"]["libpybundle.so"] = b"esto no es un tar.gz"

    problemas, _ = verificador.verificar(
        armar_paquete(tmp_path / "app.aab", libs, prefijo="base/lib"))

    assert problemas == ["arm64-v8a: libpybundle.so no se puede leer (tiene que ser un tar.gz)"]


def test_el_spec_no_trae_dependencias_compiladas_para_la_pc():
    """chardet 7 se distribuye compilado y pip instala esa variante: adentro del
    APK van 17 binarios de PC que en el teléfono hacen fallar `import chardet`.
    La 5.2.0 es la última en Python puro (y requests la acepta)."""
    import configparser

    spec = configparser.ConfigParser(interpolation=None)
    spec.read(os.path.join(RAIZ, "buildozer.play.android.spec"), encoding="utf-8")
    requisitos = [r.strip() for r in spec["app"]["requirements"].split(",")]

    assert "chardet==5.2.0" in requisitos
    assert "chardet" not in requisitos


# ---------------------------------------------------------------------------
# Manifest compilado
# ---------------------------------------------------------------------------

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


def test_sin_el_vigia_el_manifest_compilado_no_pasa(verificador):
    sin_vigia = MANIFEST_COMPILADO.replace(
        """    <service android:name="com.paxapos.fiscalberry.Vigia"
             android:permission="android.permission.BIND_JOB_SERVICE"
             android:exported="false"/>
""", "")
    assert sin_vigia != MANIFEST_COMPILADO

    problemas, _ = verificador.problemas_del_manifest_compilado(sin_vigia, 24, False)

    assert len(problemas) == 1 and "Vigia" in problemas[0]


# ---------------------------------------------------------------------------
# El manifest de un App Bundle
# ---------------------------------------------------------------------------
#
# Lo que se sube a Play es el App Bundle, y su manifest no está en el formato de
# un APK sino en protobuf. Antes no se leía ("se controla en el APK del mismo
# build"): pero el APK es el de prueba (debug) y el bundle es de otro build
# (release). Justo lo que solo vale para lo que se publica, que no sea
# depurable, no se controlaba nunca.

def test_el_manifest_de_un_app_bundle_se_lee(verificador):
    xml = verificador.manifest_de_bundle_como_texto(manifest_de_bundle(MANIFEST_COMPILADO))

    problemas, resumen = verificador.problemas_del_manifest_compilado(xml, 24, release=True)

    assert problemas == []
    assert resumen == ("paquete com.paxapos.fiscalberry · versión 3.7.0 (código 102430700) · "
                       "Android mínimo API 24 · target API 36")


def test_el_control_de_un_app_bundle_informa_su_manifest(verificador, tmp_path):
    aab = armar_paquete(tmp_path / "app.aab", libs_de_una_app(), prefijo="base/lib")

    problemas, informe = verificador.verificar(aab, release=True)

    assert problemas == []
    assert any("target API 36" in linea and "Android mínimo API 24" in linea for linea in informe)


def _bundle(tmp_path, manifest):
    return armar_paquete(tmp_path / "app.aab", libs_de_una_app(), prefijo="base/lib",
                         manifest=manifest)


def test_un_app_bundle_depurable_no_se_puede_publicar(verificador, tmp_path):
    aab = _bundle(tmp_path, MANIFEST_COMPILADO.replace(
        "<application ", '<application android:debuggable="true" '))

    para_publicar, _ = verificador.verificar(aab, release=True)
    para_probar, _ = verificador.verificar(aab, release=False)

    assert len(para_publicar) == 1 and "depurable" in para_publicar[0]
    assert para_probar == []


@pytest.mark.parametrize("cambio, problema", [
    (('targetSdkVersion="36"', 'targetSdkVersion="35"'), "target API 35"),
    (('minSdkVersion="24"', 'minSdkVersion="21"'), "Android mínimo API 21"),
    (('package="com.paxapos.fiscalberry"', 'package="com.paxapos.otra"'), "paquete"),
    (('versionCode="102430700"', 'versionCode="10243070001"'), "versionCode"),
    (('android:foregroundServiceType="0x00000010"', 'android:foregroundServiceType="dataSync"'),
     "connectedDevice"),
    (("fiscalberry.BootReceiver", "fiscalberry.OtroReceptor"), "BootReceiver"),
    (("fiscalberry.Vigia", "fiscalberry.OtroVigia"), "Vigia"),
    (("android.permission.POST_NOTIFICATIONS", "android.permission.REQUEST_INSTALL_PACKAGES"),
     "REQUEST_INSTALL_PACKAGES"),
    ((' android:dataExtractionRules="@7F0F0000"', ""), "dataExtractionRules"),
    (('android:enabled="true" android:exported="false">',
      'android:enabled="false" android:exported="false">'), "android:enabled"),
])
def test_lo_que_se_controla_en_el_apk_se_controla_tambien_en_el_app_bundle(
        verificador, tmp_path, cambio, problema):
    assert cambio[0] in MANIFEST_COMPILADO
    aab = _bundle(tmp_path, MANIFEST_COMPILADO.replace(*cambio))

    problemas, _ = verificador.verificar(aab, release=True)

    assert any(problema in p for p in problemas), problemas


def test_un_app_bundle_sin_manifest_no_pasa(verificador, tmp_path):
    problemas, _ = verificador.verificar(_bundle(tmp_path, None), release=True)

    assert len(problemas) == 1 and "manifest" in problemas[0]


@pytest.mark.parametrize("basura", [
    b"",
    b"esto no es un manifest",
    b"<manifest/>",                 # el XML de texto del proyecto, no el compilado
    manifest_de_bundle("<application/>"),
])
def test_un_manifest_de_app_bundle_ilegible_no_pasa(verificador, tmp_path, basura):
    """Si no se puede leer no se puede dar por bueno."""
    problemas, _ = verificador.verificar(_bundle(tmp_path, basura), release=True)

    assert len(problemas) == 1 and "manifest" in problemas[0]


def test_un_valor_que_solo_viene_compilado_tambien_se_entiende(verificador):
    """aapt2 guarda cada atributo como texto y, además, interpretado. Si el
    texto no viniera, vale lo interpretado: un "depurable" que no se ve es un
    App Bundle depurable que pasa el control."""
    verdadero = _campo(7, _campo(8, 1))             # Item.prim.boolean_value
    hexadecimal = _campo(7, _campo(7, 0x10))        # Item.prim.int_hexadecimal_value
    decimal = _campo(7, _campo(6, 36))              # Item.prim.int_decimal_value
    referencia = _campo(1, _campo(2, 0x7F0F0000))   # Item.ref.id

    def atributos(nombre, texto):
        compilado = {"{%s}debuggable" % ANDROID: verdadero,
                     "{%s}foregroundServiceType" % ANDROID: hexadecimal,
                     "{%s}targetSdkVersion" % ANDROID: decimal,
                     "{%s}dataExtractionRules" % ANDROID: referencia}.get(nombre)
        return _atributo_proto(nombre, "" if compilado else texto, compilado or b"")

    depurable = MANIFEST_COMPILADO.replace(
        "<application ", '<application android:debuggable="true" ')

    xml = verificador.manifest_de_bundle_como_texto(manifest_de_bundle(depurable, atributos))
    problemas, resumen = verificador.problemas_del_manifest_compilado(xml, 24, release=True)

    assert len(problemas) == 1 and "depurable" in problemas[0]
    assert "target API 36" in resumen


def test_un_apagado_que_solo_viene_compilado_tambien_se_ve(verificador):
    """El "false" de un android:enabled es, compilado, un booleano en cero: que
    no se lea como "no dice nada"."""
    falso = _campo(7, _campo(8, 0))                 # Item.prim.boolean_value

    def atributos(nombre, texto):
        compilado = falso if nombre == "{%s}enabled" % ANDROID else b""
        return _atributo_proto(nombre, "" if compilado else texto, compilado)

    xml = verificador.manifest_de_bundle_como_texto(
        manifest_de_bundle(MANIFEST_COMPILADO, atributos))
    problemas, _ = verificador.problemas_del_manifest_compilado(xml, 24, release=True)

    assert len(problemas) == 1
    assert "BootReceiver" in problemas[0] and "android:enabled" in problemas[0]


# ---------------------------------------------------------------------------
# Las bibliotecas de conexión: una sola versión para los tests, la PC y el APK
# ---------------------------------------------------------------------------

DE_CONEXION = ("python-socketio", "python-engineio", "websocket-client",
               "simple-websocket", "paho-mqtt", "pika")


def test_las_bibliotecas_de_conexion_tienen_la_version_fijada():
    fijadas = versiones_fijadas()
    assert sorted(fijadas) == sorted(DE_CONEXION)
    # Los certificados raíz tienen que poder actualizarse solos.
    assert "certifi" not in fijadas


@pytest.mark.parametrize("requisitos", [
    "requirements.txt", "requirements.cli.txt", "requirements.kivy.txt"])
def test_lo_que_se_instala_en_la_pc_usa_las_versiones_fijadas(requisitos):
    with open(os.path.join(RAIZ, requisitos), encoding="utf-8") as archivo:
        lineas = [linea.strip() for linea in archivo]
    assert "-c build_tools/versiones_de_conexion.txt" in lineas


def test_el_build_de_android_usa_las_versiones_fijadas():
    ruta = os.path.join(RAIZ, "build_tools", "p4a_pip_constraints.txt")
    with open(ruta, encoding="utf-8") as archivo:
        lineas = [linea.strip() for linea in archivo]
    # Relativo al propio archivo: así lo resuelve pip.
    assert "-c versiones_de_conexion.txt" in lineas


def test_setup_py_no_toma_las_opciones_de_pip_por_dependencias():
    """setup.py arma install_requires con las líneas de requirements.txt: una
    opción de pip ("-c ...") ahí adentro hace fallar la instalación."""
    import ast

    with open(os.path.join(RAIZ, "setup.py"), encoding="utf-8") as archivo:
        arbol = ast.parse(archivo.read())
    funcion = next(nodo for nodo in arbol.body
                   if isinstance(nodo, ast.FunctionDef) and nodo.name == "load_requirements")
    espacio = {}
    exec(compile(ast.Module(body=[funcion], type_ignores=[]), "setup.py", "exec"), espacio)
    requisitos = espacio["load_requirements"](os.path.join(RAIZ, "requirements.txt"))
    assert requisitos
    assert not [linea for linea in requisitos if linea.startswith("-")]


def test_el_informe_dice_las_versiones_de_conexion_que_van_en_el_paquete(verificador, tmp_path):
    ruta = armar_paquete(tmp_path / "app.aab", libs_de_una_app(), prefijo="base/lib")
    problemas, informe = verificador.verificar(
        ruta, arquitecturas=("arm64-v8a", "armeabi-v7a", "x86_64"))
    assert problemas == []
    fijadas = versiones_fijadas()
    linea = next(linea for linea in informe if "python-socketio" in linea)
    for nombre in DE_CONEXION:
        assert "%s %s" % (nombre, fijadas[nombre]) in linea


def test_el_informe_dice_que_certificados_raiz_van_en_el_paquete(verificador, tmp_path):
    """certifi no se fija: lo único que queda para saber si está al día es verlo."""
    libs = libs_de_una_app(versiones=dict(versiones_fijadas(), certifi="2026.11.20"))
    ruta = armar_paquete(tmp_path / "app.aab", libs, prefijo="base/lib")
    problemas, informe = verificador.verificar(
        ruta, arquitecturas=("arm64-v8a", "armeabi-v7a", "x86_64"))
    assert problemas == []
    assert any("certifi 2026.11.20" in linea for linea in informe)


def test_una_biblioteca_de_conexion_en_otra_version_no_pasa(verificador, tmp_path):
    """El caché del build puede traer un paquete de Python armado antes de
    cambiar la versión fijada: lo que vale es lo que quedó adentro del APK."""
    versiones = dict(versiones_fijadas(), **{"paho-mqtt": "1.6.1"})
    ruta = armar_paquete(tmp_path / "app.apk",
                         libs_de_una_app(versiones=versiones), prefijo="base/lib")
    problemas, _ = verificador.verificar(
        ruta, arquitecturas=("arm64-v8a", "armeabi-v7a", "x86_64"))
    assert len(problemas) == 3      # una por arquitectura
    for problema in problemas:
        assert "paho-mqtt" in problema and "1.6.1" in problema
        assert versiones_fijadas()["paho-mqtt"] in problema


def test_si_falta_una_biblioteca_de_conexion_no_pasa(verificador, tmp_path):
    versiones = versiones_fijadas()
    del versiones["websocket-client"]
    ruta = armar_paquete(tmp_path / "app.aab",
                         libs_de_una_app(versiones=versiones), prefijo="base/lib")
    problemas, _ = verificador.verificar(
        ruta, arquitecturas=("arm64-v8a", "armeabi-v7a", "x86_64"))
    assert len(problemas) == 3
    assert all("websocket-client" in problema and "no está" in problema
               for problema in problemas)


def test_el_nombre_de_la_biblioteca_se_compara_como_lo_hace_pip(verificador):
    """pip escribe la carpeta con guiones bajos y a veces con mayúsculas."""
    paquete = paquete_python({}, versiones={})
    assert verificador.versiones_del_paquete_python(paquete) == {}
    paquete = paquete_python({
        "_python_bundle/site-packages/Paho_MQTT-2.2.0.dist-info/METADATA": b"",
        "_python_bundle/site-packages/setuptools/_vendor/tomli-2.4.0.dist-info/METADATA": b"",
    }, versiones={})
    # Lo que otra biblioteca trae adentro para sí misma no es lo instalado.
    assert verificador.versiones_del_paquete_python(paquete) == {"paho-mqtt": "2.2.0"}

