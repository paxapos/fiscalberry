# coding=utf-8
"""
La base de impresoras de python-escpos, ya procesada y en una carpeta fija.

Al importarse, python-escpos lee su base de impresoras (capabilities.json, unos
100 KB) con un lector de YAML escrito en Python, y guarda el resultado (un
pickle) para no repetirlo... en una carpeta temporal NUEVA cada vez (`mkdtemp()`).
O sea que lo repite en todos los arranques y cada uno deja una carpeta temporal
con el archivo adentro. En Android, donde no hay /tmp, esas carpetas quedaban
dentro de la carpeta del código de la app; y el procesado, que en una PC es una
décima de segundo, se paga dos veces por arranque (la pantalla y el servicio son
dos procesos).

python-escpos acepta que le digan dónde guardar ese archivo, con la variable de
entorno ESCPOS_CAPABILITIES_PICKLE_DIR. `preparar()`:

1. Le da una carpeta fija.
2. Deja ahí la base ya procesada, armada con el lector de JSON (el archivo es
   JSON: da lo mismo y tarda cien veces menos) y escrita de una sola vez.
   python-escpos, en cambio, deja el archivo vacío mientras lo arma: otro
   proceso que arranque en ese momento lo lee a medias y falla al importarse.

Tiene que correr antes de que nadie importe `escpos`: por eso se llama desde
`fiscalberry/__init__.py`. Nunca rompe el arranque: si algo falla, python-escpos
sigue como siempre.
"""

import os
import pickle

VARIABLE = "ESCPOS_CAPABILITIES_PICKLE_DIR"
OTRA_BASE = "ESCPOS_CAPABILITIES_FILE"


def _carpeta_de_la_pc():
    import platformdirs

    return platformdirs.user_cache_dir("Fiscalberry")


def _carpeta_de_cache(entorno):
    """(carpeta, es Android). En Android, la de caché de la app: la que el
    sistema sabe limpiar si falta espacio. python-for-android deja en
    ANDROID_PRIVATE la carpeta `files` de la app; `cache` está al lado."""
    privado = entorno.get("ANDROID_PRIVATE")
    if privado:
        return os.path.join(os.path.dirname(privado.rstrip("/")), "cache", "fiscalberry"), True
    return _carpeta_de_la_pc(), False


def _borrar_los_rotos(carpeta):
    """python-escpos lee el archivo sin más: uno a medio escribir (se cortó la
    luz) lo haría fallar al importarse en todos los arranques siguientes."""
    for nombre in os.listdir(carpeta):
        ruta = os.path.join(carpeta, nombre)
        if nombre.endswith(".tmp"):
            os.remove(ruta)
        elif nombre.endswith(".pickle"):
            try:
                with open(ruta, "rb") as archivo:
                    pickle.load(archivo)
            except Exception:
                os.remove(ruta)


def _base_de_impresoras(entorno):
    """El capabilities.json de python-escpos, sin importar python-escpos."""
    if entorno.get(OTRA_BASE):
        return None  # alguien eligió otra base: que la procese python-escpos
    import importlib.util

    paquete = importlib.util.find_spec("escpos")
    if paquete is None or not paquete.origin:
        return None
    ruta = os.path.join(os.path.dirname(paquete.origin), "capabilities.json")
    return ruta if os.path.isfile(ruta) else None


def _procesar(base, carpeta):
    """Deja la base procesada con el nombre con que python-escpos la busca. Si
    una versión futura la busca con otro nombre, la arma él como siempre."""
    import json
    import platform

    destino = os.path.join(carpeta, "%s.capabilities.pickle" % platform.python_version())
    if os.path.exists(destino) and os.path.getmtime(destino) >= os.path.getmtime(base):
        return
    with open(base, encoding="utf-8") as archivo:
        datos = json.load(archivo)
    provisorio = "%s.%d.tmp" % (destino, os.getpid())
    with open(provisorio, "wb") as archivo:
        pickle.dump(datos, archivo, protocol=2)
    os.replace(provisorio, destino)


def preparar(entorno=None):
    entorno = os.environ if entorno is None else entorno
    try:
        base, en_android = _carpeta_de_cache(entorno)

        if en_android and not entorno.get("TMPDIR"):
            # Sin /tmp, Python usa la carpeta actual para sus temporales, que
            # en Android es la del código de la app.
            temporales = os.path.join(base, "tmp")
            os.makedirs(temporales, exist_ok=True)
            entorno["TMPDIR"] = temporales

        if entorno.get(VARIABLE):
            return
        # La pantalla y el servicio de Android son dos procesos que arrancan
        # casi juntos: cada uno con su carpeta.
        es_servicio = "PYTHON_SERVICE_ARGUMENT" in entorno
        carpeta = os.path.join(base, "escpos-servicio" if es_servicio else "escpos")
        os.makedirs(carpeta, exist_ok=True)
        _borrar_los_rotos(carpeta)
        entorno[VARIABLE] = carpeta

        impresoras = _base_de_impresoras(entorno)
        if impresoras:
            _procesar(impresoras, carpeta)
    except Exception:
        # Sin carpeta fija python-escpos usa una temporal, y sin la base ya
        # procesada la procesa él: como siempre.
        pass
