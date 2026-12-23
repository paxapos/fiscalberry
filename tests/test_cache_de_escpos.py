# coding=utf-8
"""
python-escpos no vuelve a procesar su base de impresoras en cada arranque.

Al importarse, python-escpos lee su base de impresoras (capabilities.json, unos
100 KB) con un lector de YAML escrito en Python y guarda el resultado ya
procesado para no repetirlo... en una carpeta temporal NUEVA cada vez. O sea que
lo repite siempre, y cada arranque deja una carpeta temporal con el archivo
adentro. En el emulador de Android se ve en cada arranque de la pantalla y del
servicio:

    Capabilities pickle file not found:
      .../files/app/fiscalberry/android/app/tmpwh7hu64n/3.14.2.capabilities.pickle
    Loading and pickling capabilities

Como en Android no hay /tmp, esas carpetas quedaban dentro de la carpeta del
código de la app. Y el procesado, que en una PC es una décima de segundo, en una
tablet es varias veces más, dos veces por arranque (son dos procesos).

python-escpos acepta que le digan dónde guardar ese archivo
(ESCPOS_CAPABILITIES_PICKLE_DIR). `fiscalberry.common.cache_de_escpos` le da
una carpeta fija antes de que nadie lo importe, y le deja ahí la base ya
procesada: armada con el lector de JSON (el archivo es JSON, da lo mismo y
tarda cien veces menos) y escrita de una sola vez. python-escpos deja el
archivo vacío mientras lo arma, y otro proceso que arranque en ese momento lo
lee a medias y falla al importarse.
"""

import json
import os
import pickle
import platform
import subprocess
import sys

import pytest

from fiscalberry.common import cache_de_escpos

VARIABLE = "ESCPOS_CAPABILITIES_PICKLE_DIR"


def _android(tmp_path, servicio=False):
    """Las variables que python-for-android le pone a cada proceso de la app."""
    privado = tmp_path / "data" / "files"
    privado.mkdir(parents=True, exist_ok=True)
    entorno = {"ANDROID_PRIVATE": str(privado), "ANDROID_ARGUMENT": str(privado / "app")}
    if servicio:
        entorno["PYTHON_SERVICE_ARGUMENT"] = ""
    return entorno


def test_le_da_a_escpos_una_carpeta_fija_que_existe(tmp_path):
    entorno = _android(tmp_path)

    cache_de_escpos.preparar(entorno)

    assert os.path.isdir(entorno[VARIABLE])
    otra_vez = _android(tmp_path)
    cache_de_escpos.preparar(otra_vez)
    assert otra_vez[VARIABLE] == entorno[VARIABLE], "tiene que ser la misma en cada arranque"


def test_en_android_va_a_la_carpeta_de_cache_de_la_app(tmp_path):
    """No a la del código (files/app), que es donde quedaban: la de caché es la
    que Android sabe limpiar si falta espacio."""
    entorno = _android(tmp_path)

    cache_de_escpos.preparar(entorno)

    assert entorno[VARIABLE].startswith(str(tmp_path / "data" / "cache"))


def test_la_pantalla_y_el_servicio_no_comparten_el_archivo(tmp_path):
    """Son dos procesos que arrancan casi juntos: python-escpos deja el archivo
    vacío mientras lo arma, y el otro proceso lo leería a medio escribir."""
    pantalla, servicio = _android(tmp_path), _android(tmp_path, servicio=True)

    cache_de_escpos.preparar(pantalla)
    cache_de_escpos.preparar(servicio)

    assert pantalla[VARIABLE] != servicio[VARIABLE]


def test_respeta_la_carpeta_que_ya_haya_elegido_alguien(tmp_path):
    entorno = _android(tmp_path)
    entorno[VARIABLE] = "/la/que/eligio/el/usuario"

    cache_de_escpos.preparar(entorno)

    assert entorno[VARIABLE] == "/la/que/eligio/el/usuario"


def test_un_archivo_roto_se_borra_antes_de_que_escpos_lo_lea(tmp_path):
    """Si el equipo se apagó mientras se escribía, python-escpos fallaría al
    importarse en todos los arranques siguientes: la app no abriría más."""
    entorno = _android(tmp_path)
    cache_de_escpos.preparar(entorno)
    roto = os.path.join(entorno[VARIABLE], "0.0.0.capabilities.pickle")
    with open(roto, "wb") as archivo:
        archivo.write(b"")

    cache_de_escpos.preparar(_android(tmp_path))

    assert not os.path.exists(roto)


def test_un_archivo_sano_se_conserva(tmp_path):
    entorno = _android(tmp_path)
    cache_de_escpos.preparar(entorno)
    sano = os.path.join(entorno[VARIABLE], "0.0.0.capabilities.pickle")
    with open(sano, "wb") as archivo:
        pickle.dump({"profiles": {}}, archivo)

    cache_de_escpos.preparar(_android(tmp_path))

    assert os.path.exists(sano)


def test_si_no_se_puede_crear_la_carpeta_queda_todo_como_antes(tmp_path):
    """Nunca rompe el arranque: python-escpos sigue con su carpeta temporal."""
    entorno = _android(tmp_path)
    (tmp_path / "data" / "cache").write_text("no es una carpeta")

    cache_de_escpos.preparar(entorno)

    assert VARIABLE not in entorno


def test_en_android_los_temporales_van_a_la_cache_y_no_al_codigo(tmp_path):
    """Sin /tmp, Python usa la carpeta actual para sus temporales: la del código."""
    entorno = _android(tmp_path)

    cache_de_escpos.preparar(entorno)

    assert os.path.isdir(entorno["TMPDIR"])
    assert entorno["TMPDIR"].startswith(str(tmp_path / "data" / "cache"))


def test_en_la_pc_no_se_tocan_los_temporales(tmp_path, monkeypatch):
    monkeypatch.setattr(cache_de_escpos, "_carpeta_de_la_pc", lambda: str(tmp_path / "cache"))
    entorno = {}

    cache_de_escpos.preparar(entorno)

    assert "TMPDIR" not in entorno
    assert entorno[VARIABLE].startswith(str(tmp_path / "cache"))


def _nombre():
    """El nombre con que python-escpos busca la base procesada."""
    return "%s.capabilities.pickle" % platform.python_version()


@pytest.fixture
def base(tmp_path, monkeypatch):
    """Una base de impresoras de mentira en lugar de la de python-escpos."""
    ruta = tmp_path / "capabilities.json"
    ruta.write_text(json.dumps({"profiles": {"default": {"name": "Default"}}}))
    monkeypatch.setattr(cache_de_escpos, "_base_de_impresoras", lambda entorno: str(ruta))
    return ruta


def _procesada(entorno):
    with open(os.path.join(entorno[VARIABLE], _nombre()), "rb") as archivo:
        return pickle.load(archivo)


def test_deja_la_base_ya_procesada_donde_escpos_la_busca(tmp_path, base):
    entorno = _android(tmp_path)

    cache_de_escpos.preparar(entorno)

    assert _procesada(entorno) == {"profiles": {"default": {"name": "Default"}}}
    assert os.listdir(entorno[VARIABLE]) == [_nombre()], "no deja archivos a medio escribir"


def test_si_la_base_no_cambio_no_se_vuelve_a_procesar(tmp_path, base):
    entorno = _android(tmp_path)
    cache_de_escpos.preparar(entorno)
    ruta = os.path.join(entorno[VARIABLE], _nombre())
    os.utime(ruta, (2_000_000_000, 2_000_000_000))

    cache_de_escpos.preparar(_android(tmp_path))

    assert os.path.getmtime(ruta) == 2_000_000_000


def test_si_la_base_es_mas_nueva_se_vuelve_a_procesar(tmp_path, base):
    """Después de actualizar la app: python-escpos puede traer impresoras nuevas."""
    entorno = _android(tmp_path)
    cache_de_escpos.preparar(entorno)
    base.write_text(json.dumps({"profiles": {"nueva": {}}}))
    ruta = os.path.join(entorno[VARIABLE], _nombre())
    os.utime(ruta, (1_000_000_000, 1_000_000_000))

    cache_de_escpos.preparar(_android(tmp_path))

    assert _procesada(entorno) == {"profiles": {"nueva": {}}}


def test_lo_que_quedo_a_medio_escribir_se_limpia(tmp_path, base):
    entorno = _android(tmp_path)
    cache_de_escpos.preparar(entorno)
    resto = os.path.join(entorno[VARIABLE], _nombre() + ".1234.tmp")
    with open(resto, "wb") as archivo:
        archivo.write(b"a medias")

    cache_de_escpos.preparar(_android(tmp_path))

    assert not os.path.exists(resto)


def test_si_alguien_eligio_otra_base_la_procesa_escpos(tmp_path):
    pytest.importorskip("escpos")
    entorno = _android(tmp_path)
    entorno["ESCPOS_CAPABILITIES_FILE"] = "/otra/base.json"

    cache_de_escpos.preparar(entorno)

    assert os.listdir(entorno[VARIABLE]) == []


def test_si_no_se_puede_procesar_escpos_igual_tiene_su_carpeta(tmp_path, base):
    base.write_text("esto no es JSON")
    entorno = _android(tmp_path)

    cache_de_escpos.preparar(entorno)

    assert os.listdir(entorno[VARIABLE]) == []


PROGRAMA = """
import json, os, platform
import fiscalberry
ruta = os.path.join(os.environ["ESCPOS_CAPABILITIES_PICKLE_DIR"],
                    platform.python_version() + ".capabilities.pickle")
antes = os.stat(ruta).st_mtime_ns
import escpos.capabilities as escpos
import yaml
assert escpos.pickle_path == ruta, escpos.pickle_path
with open(escpos.capabilities_path) as archivo:
    assert yaml.safe_load(archivo) == escpos.CAPABILITIES
print(json.dumps([ruta, antes, os.stat(ruta).st_mtime_ns]))
"""


def test_con_el_escpos_instalado_no_se_procesa_nada_dos_veces(tmp_path):
    """De punta a punta, en un proceso aparte como el de la app: python-escpos
    encuentra la base ya procesada (no la vuelve a escribir), es igual a la que
    hubiera armado él, y el arranque siguiente la reutiliza."""
    pytest.importorskip("escpos")
    fuentes = os.path.dirname(os.path.dirname(os.path.dirname(cache_de_escpos.__file__)))
    entorno = dict(os.environ, HOME=str(tmp_path), XDG_CACHE_HOME=str(tmp_path / "cache"),
                   LOCALAPPDATA=str(tmp_path / "cache"), PYTHONPATH=fuentes)
    entorno.pop(VARIABLE, None)
    entorno.pop("ESCPOS_CAPABILITIES_FILE", None)

    def arrancar():
        salida = subprocess.run([sys.executable, "-c", PROGRAMA], env=entorno,
                                capture_output=True, text=True, timeout=120)
        assert salida.returncode == 0, salida.stderr
        return json.loads(salida.stdout)

    ruta, al_importar_fiscalberry, al_importar_escpos = arrancar()
    ruta_despues, _, en_el_segundo_arranque = arrancar()

    assert ruta.startswith(str(tmp_path / "cache"))
    assert al_importar_escpos == al_importar_fiscalberry, "python-escpos la volvió a escribir"
    assert ruta_despues == ruta
    assert en_el_segundo_arranque == al_importar_fiscalberry, "se volvió a procesar"
