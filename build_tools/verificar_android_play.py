#!/usr/bin/env python3
# coding=utf-8
"""
Control del APK / App Bundle de la variante Google Play.

    python build_tools/verificar_android_play.py bin/fiscalberry-*.apk
    python build_tools/verificar_android_play.py bin/fiscalberry-*.aab

Revisa, sobre el archivo ya compilado, lo que Google Play exige y lo que la
app necesita para andar. Que el build termine no alcanza: un APK con target
viejo, con librerías sin alinear a 16 KB o con un permiso de más compila
perfecto y recién falla al subirlo a Play Console (o peor, en el equipo).

  - target API, Android mínimo, paquete y versionCode
  - permisos, servicio de impresión, receptor de arranque (las mismas reglas
    que p4a_hooks/play_manifest_hook.py, leídas del manifest COMPILADO)
  - todas las arquitecturas esperadas, con Python y el código adentro
  - librerías nativas de 64 bits alineadas a 16 KB
  - las clases Java propias (BootReceiver, FiscalberryService) en el dex

Sale con código 1 si algo no cumple. Para leer el manifest de un APK hace
falta `pip install androguard`; el resto usa solo la biblioteca estándar.
"""

import argparse
import importlib.util
import os
import struct
import sys
import zipfile

TARGET_MINIMO = 36          # exigido por Play desde el 31/08/2026
PAQUETE = "com.paxapos.fiscalberry"
ARQUITECTURAS = ("arm64-v8a", "armeabi-v7a")
ARQUITECTURAS_64 = ("arm64-v8a", "x86_64")
PAGINA_16K = 16384
VERSION_CODE_MAXIMO = 2100000000   # tope de Google Play
CLASES_JAVA = (
    "Lcom/paxapos/fiscalberry/BootReceiver;",
    "Lcom/paxapos/fiscalberry/FiscalberryService;",
)

PT_LOAD = 1


# ---------------------------------------------------------------------------
# ELF
# ---------------------------------------------------------------------------

def alineacion_elf(datos):
    """Menor alineación (p_align) de los segmentos PT_LOAD de un ELF.

    Es lo que mira Android para decidir si una librería se puede cargar con
    páginas de 16 KB. Devuelve None si `datos` no es un ELF con segmentos.
    """
    if len(datos) < 0x40 or datos[:4] != b"\x7fELF":
        return None
    es_64 = datos[4] == 2
    orden = "<" if datos[5] == 1 else ">"
    if es_64:
        e_phoff, = struct.unpack_from(orden + "Q", datos, 0x20)
        e_phentsize, e_phnum = struct.unpack_from(orden + "HH", datos, 0x36)
    else:
        e_phoff, = struct.unpack_from(orden + "I", datos, 0x1C)
        e_phentsize, e_phnum = struct.unpack_from(orden + "HH", datos, 0x2A)

    alineaciones = []
    for i in range(e_phnum):
        base = e_phoff + i * e_phentsize
        if base + e_phentsize > len(datos):
            break
        p_type, = struct.unpack_from(orden + "I", datos, base)
        if p_type != PT_LOAD:
            continue
        if es_64:
            p_align, = struct.unpack_from(orden + "Q", datos, base + 0x30)
        else:
            p_align, = struct.unpack_from(orden + "I", datos, base + 0x1C)
        alineaciones.append(p_align)
    return min(alineaciones) if alineaciones else None


def librerias_nativas(archivo_zip):
    """{arquitectura: {nombre.so: alineación}} de un APK o un AAB abierto."""
    resultado = {}
    for nombre in archivo_zip.namelist():
        partes = nombre.split("/")
        # APK: lib/<abi>/x.so        AAB: base/lib/<abi>/x.so
        if not nombre.endswith(".so") or "lib" not in partes[:-2]:
            continue
        abi = partes[-2]
        resultado.setdefault(abi, {})[partes[-1]] = alineacion_elf(archivo_zip.read(nombre))
    return resultado


def problemas_de_librerias(librerias, arquitecturas=ARQUITECTURAS):
    problemas = []
    for abi in arquitecturas:
        if abi not in librerias:
            problemas.append("falta la arquitectura %s" % abi)
            continue
        nombres = librerias[abi]
        if "libpybundle.so" not in nombres:
            problemas.append("%s: falta libpybundle.so (el código Python)" % abi)
        if not any(n.startswith("libpython3") for n in nombres):
            problemas.append("%s: falta libpython3.x.so" % abi)

    for abi in ARQUITECTURAS_64:
        for nombre, alineacion in sorted(librerias.get(abi, {}).items()):
            if nombre == "libpybundle.so":
                continue   # no es un ELF: es el paquete de código Python
            if alineacion is None:
                problemas.append("%s/%s no es un ELF válido" % (abi, nombre))
            elif alineacion < PAGINA_16K:
                problemas.append("%s/%s alineada a %d bytes: Play exige 16 KB (%d)"
                                 % (abi, nombre, alineacion, PAGINA_16K))
    return problemas


# ---------------------------------------------------------------------------
# Manifest compilado (APK)
# ---------------------------------------------------------------------------

def _reglas_del_manifest():
    """Las reglas viven en un solo lugar: el hook que arma el manifest."""
    ruta = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "p4a_hooks", "play_manifest_hook.py")
    spec = importlib.util.spec_from_file_location("play_manifest_hook", ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def manifest_como_texto(datos_axml):
    """AndroidManifest.xml binario de un APK → XML de texto."""
    try:
        # androguard vuelca cada paso del parseo por loguru: cientos de líneas.
        from loguru import logger as registro_androguard
        registro_androguard.disable("androguard")
    except ImportError:
        pass
    from androguard.core.axml import AXMLPrinter

    xml = AXMLPrinter(datos_axml).get_xml()
    return xml.decode("utf-8") if isinstance(xml, bytes) else xml


def problemas_del_manifest_compilado(xml, minimo_esperado, release):
    import xml.etree.ElementTree as ET

    A = "{http://schemas.android.com/apk/res/android}"
    problemas = list(_reglas_del_manifest().problemas_del_manifest(xml))
    raiz = ET.fromstring(xml)

    if raiz.get("package") != PAQUETE:
        problemas.append("el paquete es %r y debe ser %r" % (raiz.get("package"), PAQUETE))

    sdk = raiz.find("uses-sdk")
    target = int(sdk.get(A + "targetSdkVersion", "0")) if sdk is not None else 0
    minimo = int(sdk.get(A + "minSdkVersion", "0")) if sdk is not None else 0
    if target < TARGET_MINIMO:
        problemas.append("target API %d: Play exige %d o más" % (target, TARGET_MINIMO))
    if minimo_esperado and minimo != minimo_esperado:
        problemas.append("Android mínimo API %d, se esperaba %d" % (minimo, minimo_esperado))

    version_code = int(raiz.get(A + "versionCode", "0"))
    if not 0 < version_code <= VERSION_CODE_MAXIMO:
        problemas.append("versionCode %d fuera del rango que acepta Play (1 a %d)"
                         % (version_code, VERSION_CODE_MAXIMO))

    app = raiz.find("application")
    if release and app is not None and app.get(A + "debuggable") == "true":
        problemas.append("es depurable (android:debuggable): no se puede publicar")

    resumen = "paquete %s · versión %s (código %d) · Android mínimo API %d · target API %d" % (
        raiz.get("package"), raiz.get(A + "versionName"), version_code, minimo, target)
    return problemas, resumen


def problemas_de_clases(archivo_zip):
    dex = b"".join(archivo_zip.read(n) for n in archivo_zip.namelist()
                   if n.rsplit("/", 1)[-1].startswith("classes") and n.endswith(".dex"))
    return ["falta la clase Java %s" % c[1:-1].replace("/", ".")
            for c in CLASES_JAVA if c.encode() not in dex]


# ---------------------------------------------------------------------------

def verificar(ruta, minimo_esperado=24, release=False, arquitecturas=ARQUITECTURAS):
    """Devuelve (problemas, líneas de informe)."""
    informe = []
    with zipfile.ZipFile(ruta) as z:
        es_bundle = any(n.startswith("base/") for n in z.namelist())
        librerias = librerias_nativas(z)
        problemas = problemas_de_librerias(librerias, arquitecturas)
        problemas += problemas_de_clases(z)

        if es_bundle:
            informe.append("App Bundle: el manifest va en formato protobuf y no se lee acá; "
                           "se controla en el APK del mismo build.")
        else:
            xml = manifest_como_texto(z.read("AndroidManifest.xml"))
            del_manifest, resumen = problemas_del_manifest_compilado(xml, minimo_esperado, release)
            problemas += del_manifest
            informe.append(resumen)

    for abi in sorted(librerias):
        elf = {n: a for n, a in librerias[abi].items() if a is not None}
        alineadas = sum(1 for a in elf.values() if a >= PAGINA_16K)
        informe.append("%-12s %2d librerías nativas, %2d alineadas a 16 KB"
                       % (abi, len(elf), alineadas))
    return problemas, informe


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("archivos", nargs="+", help="APK o AAB a controlar")
    parser.add_argument("--min-api", type=int, default=24,
                        help="Android mínimo esperado (0 = no controlar)")
    parser.add_argument("--release", action="store_true",
                        help="el archivo es para publicar: no puede ser depurable")
    parser.add_argument("--arch", action="append",
                        help="arquitectura que debe estar (se puede repetir)")
    args = parser.parse_args(argv)

    fallo = False
    for ruta in args.archivos:
        print("== %s (%.1f MB)" % (ruta, os.path.getsize(ruta) / 1e6))
        problemas, informe = verificar(ruta, args.min_api, args.release,
                                       tuple(args.arch) if args.arch else ARQUITECTURAS)
        for linea in informe:
            print("   " + linea)
        if problemas:
            fallo = True
            print("   NO CUMPLE (%d):" % len(problemas))
            for problema in problemas:
                print("     - " + problema)
        else:
            print("   OK: cumple lo que exige Google Play y lo que necesita la app.")
    return 1 if fallo else 0


if __name__ == "__main__":
    sys.exit(main())
