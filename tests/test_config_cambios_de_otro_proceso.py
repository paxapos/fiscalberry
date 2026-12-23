# coding=utf-8
"""
El config.ini lo escriben dos procesos, y cada uno tiene que ver lo que hizo el
otro.

En Android la pantalla y el servicio de impresión son procesos distintos que
comparten el config.ini. Cuando desde Paxapos se desvincula el equipo (o se lo
pasa a otro local), el mensaje le llega al servicio, que borra la sección
[Paxaprinter]. La pantalla no se enteraba: releía el archivo sumándolo a lo que
ya tenía en memoria, así que una sección borrada seguía ahí. Quedaba mostrando
el local anterior como si nada, hasta que alguien cerraba la app. Y peor: en su
próxima escritura volvía a guardar la sección borrada.
"""

import configparser
import os

import pytest

from fiscalberry.common.Configberry import Configberry

VINCULADO = {
    "SERVIDOR": {"uuid": "00000000-0000-4000-8000-000000000001",
                 "sio_host": "https://beta.paxapos.com",
                 "sio_password": "", "verify_ssl": "true"},
    "Paxaprinter": {"tenant": "pizzeria", "site_name": "Pizzería", "alias": "caja"},
}


def _escribir_como_otro_proceso(ruta, secciones):
    """Otro proceso: su propio parser y un reemplazo atómico del archivo."""
    parser = configparser.ConfigParser()
    parser.optionxform = str
    parser.read_dict(secciones)
    tmp = ruta + ".otro"
    with open(tmp, "w") as fh:
        parser.write(fh)
    os.replace(tmp, ruta)


@pytest.fixture
def config(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    Configberry._instance = None
    c = Configberry()
    _escribir_como_otro_proceso(c.getConfigFIle(), VINCULADO)
    c.refrescar()
    assert c.is_comercio_adoptado()
    yield c
    Configberry._instance = None


def _sin_vincular():
    return {"SERVIDOR": dict(VINCULADO["SERVIDOR"])}


def test_si_el_otro_proceso_desvincula_el_equipo_deja_de_figurar_vinculado(config):
    _escribir_como_otro_proceso(config.getConfigFIle(), _sin_vincular())

    assert config.is_comercio_adoptado() is False
    assert config.get("Paxaprinter", "tenant", fallback="") == ""
    assert "Paxaprinter" not in config.get_actual_config()


def test_una_clave_que_el_otro_proceso_saco_no_sigue_en_memoria(config):
    assert config.get("Paxaprinter", "alias") == "caja"
    sin_alias = {**VINCULADO, "Paxaprinter": {"tenant": "pizzeria"}}

    _escribir_como_otro_proceso(config.getConfigFIle(), sin_alias)

    assert config.get("Paxaprinter", "alias", fallback=None) is None


def test_escribir_despues_no_revive_lo_que_borro_el_otro_proceso(config):
    ruta = config.getConfigFIle()
    _escribir_como_otro_proceso(ruta, _sin_vincular())

    config.set("SERVIDOR", {"sio_host": "https://otro.example.com"})

    en_disco = configparser.ConfigParser()
    en_disco.read(ruta)
    assert not en_disco.has_section("Paxaprinter")
    assert en_disco.get("SERVIDOR", "sio_host") == "https://otro.example.com"


def test_refrescar_avisa_cuando_el_otro_proceso_cambio_el_archivo(config):
    avisos = []
    config.add_listener(avisos.append)

    _escribir_como_otro_proceso(config.getConfigFIle(), _sin_vincular())

    assert config.refrescar() is True
    assert len(avisos) == 1
    assert "Paxaprinter" not in avisos[0]


def test_refrescar_sin_cambios_no_avisa(config):
    avisos = []
    config.add_listener(avisos.append)

    assert config.refrescar() is False
    assert config.refrescar() is False
    assert avisos == []


def test_refrescar_avisa_aunque_una_lectura_haya_visto_el_cambio_antes(config):
    """Cualquier get() relee el archivo: el aviso no se puede perder por eso."""
    avisos = []
    config.add_listener(avisos.append)
    _escribir_como_otro_proceso(config.getConfigFIle(), _sin_vincular())

    assert config.is_comercio_adoptado() is False
    assert avisos == []

    assert config.refrescar() is True
    assert len(avisos) == 1
    assert config.refrescar() is False


def test_lo_que_escribe_este_proceso_se_avisa_una_sola_vez(config):
    avisos = []
    config.add_listener(avisos.append)

    config.set("Paxaprinter", {"alias": "cocina"})

    assert len(avisos) == 1
    assert config.refrescar() is False
    assert len(avisos) == 1


def test_si_el_archivo_se_reescribe_igual_no_avisa(config):
    avisos = []
    config.add_listener(avisos.append)

    _escribir_como_otro_proceso(config.getConfigFIle(), VINCULADO)

    assert config.refrescar() is False
    assert avisos == []


def test_un_archivo_ilegible_no_rompe_ni_borra_lo_que_habia(config):
    ruta = config.getConfigFIle()
    avisos = []
    config.add_listener(avisos.append)
    with open(ruta, "w") as fh:
        fh.write("esto no es un ini\n")

    assert config.refrescar() is False
    assert config.get("Paxaprinter", "tenant") == "pizzeria"
    assert config.is_comercio_adoptado() is True
    assert avisos == []


def test_borrar_una_seccion_no_deja_el_archivo_a_medias(config, monkeypatch):
    """Si el reemplazo falla, queda el archivo anterior entero."""
    ruta = config.getConfigFIle()
    original = open(ruta).read()
    real_replace = os.replace

    def replace_que_falla(src, dst):
        if str(dst) == str(ruta):
            raise OSError("disco lleno")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", replace_que_falla)

    assert config.delete_section("Paxaprinter") is False

    assert open(ruta).read() == original
    temporales = [n for n in os.listdir(os.path.dirname(ruta)) if n.endswith(".tmp")]
    assert temporales == []


def test_borrar_una_seccion_nunca_trunca_el_archivo(config, monkeypatch):
    """`open(ruta, 'w')` lo deja vacío mientras escribe, y el otro proceso lee."""
    ruta = config.getConfigFIle()
    import builtins
    real_open = builtins.open
    truncados = []

    def open_espiado(archivo, modo="r", *args, **kwargs):
        if str(archivo) == str(ruta) and "w" in modo:
            truncados.append(modo)
        return real_open(archivo, modo, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", open_espiado)

    assert config.delete_section("Paxaprinter") is True

    assert truncados == []
    assert config.is_comercio_adoptado() is False


def test_borrar_una_seccion_avisa_y_se_ve_en_el_archivo(config):
    avisos = []
    config.add_listener(avisos.append)

    assert config.delete_section("Paxaprinter") is True

    en_disco = configparser.ConfigParser()
    en_disco.read(config.getConfigFIle())
    assert not en_disco.has_section("Paxaprinter")
    assert len(avisos) == 1
    assert config.delete_section("Paxaprinter") is False
