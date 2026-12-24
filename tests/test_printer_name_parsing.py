# coding=utf-8
"""
Interpretación del printerName que manda Paxapos.

Paxapos NO manda un nombre lógico: manda el alias de la impresora, que la propia
plataforma autogenera como una querystring con la config
(`driver=Network&host=192.168.1.50&port=9100`). Así que esta función es la que
decide con qué driver se imprime.

El caso que fija este archivo: una impresora Bluetooth lleva la MAC en la
config, y la MAC tiene ":". Como el chequeo de "IP:puerto" iba ANTES que el de
"clave=valor", ese string caía en la rama equivocada y explotaba con
"too many values to unpack" — dejando a las impresoras Bluetooth sin forma de
configurarse, que son justo las únicas cuyo parámetro obligatorio contiene ":".
"""

import json

import pytest

from fiscalberry.common.Configberry import Configberry


@pytest.fixture
def config(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    Configberry._instance = None
    yield Configberry()
    Configberry._instance = None


def test_bluetooth_con_mac_no_se_confunde_con_ip(config):
    resultado = config.get_config_for_printer(
        "driver=Bluetooth&mac_address=00:11:22:AA:BB:CC")

    assert resultado == {"driver": "Bluetooth", "mac_address": "00:11:22:AA:BB:CC"}


def test_ip_con_puerto_sigue_funcionando(config):
    resultado = config.get_config_for_printer("192.168.0.25:9100")

    assert resultado["driver"] == "Network"
    assert resultado["host"] == "192.168.0.25"
    assert resultado["port"] == "9100"


def test_querystring_de_red_como_la_arma_paxapos(config):
    """Formato exacto que autogenera Paxapos en el alias de la impresora."""
    resultado = config.get_config_for_printer(
        "driver=Network&host=192.168.1.50&port=9100")

    assert resultado == {"driver": "Network", "host": "192.168.1.50", "port": "9100"}


def test_impresora_de_prueba(config):
    assert config.get_config_for_printer("driver=Dummy") == {"driver": "Dummy"}


def test_solo_ip_sin_puerto(config):
    resultado = config.get_config_for_printer("192.168.0.25")

    assert resultado["driver"] == "Network"
    assert resultado["host"] == "192.168.0.25"


# -- Conexión en JSON ---------------------------------------------------------

@pytest.mark.parametrize("nombre", ["Caja & Barra", "Tickets=80mm", "\\\\caja\\Cocina: 1"])
def test_conexion_en_json_con_signos_que_el_otro_formato_no_admite(config, nombre):
    resultado = config.get_config_for_printer(
        json.dumps({"driver": "Win32Raw", "printer_name": nombre}))

    assert resultado == {"driver": "Win32Raw", "printer_name": nombre}


def test_los_valores_del_json_quedan_como_texto(config):
    """Igual que en los otros formatos: build_driver convierte lo que necesita."""
    resultado = config.get_config_for_printer(
        '{"driver": "Network", "host": "192.168.1.50", "port": 9100}')

    assert resultado == {"driver": "Network", "host": "192.168.1.50", "port": "9100"}


@pytest.mark.parametrize("nombre", ['{"driver": "Network"', "{cocina}", "{}",
                                    '{"host": "192.168.1.50"}'])
def test_un_json_que_no_es_una_conexion_es_una_impresora_inexistente(config, nombre):
    """Sin `driver` se imprimiría en la impresora Dummy: el ticket se perdería."""
    with pytest.raises(KeyError):
        config.get_config_for_printer("no-existe")
    with pytest.raises(KeyError):
        config.get_config_for_printer(nombre)


def test_el_carril_de_una_conexion_en_json_es_el_del_aparato(config, monkeypatch):
    """La misma impresora en los dos formatos no puede imprimir dos tickets a la vez."""
    from fiscalberry.common import ComandosHandler as ch
    monkeypatch.setattr(ch, "configberry", config)

    en_json = '{"driver": "Network", "host": "192.168.1.50", "port": "9100"}'
    assert ch._carril_de_impresora(en_json) == ch._carril_de_impresora("192.168.1.50:9100")
    assert ch._carril_de_impresora(en_json) == ("network", "192.168.1.50", "9100")
    assert ch._carril_de_impresora("{roto") == "{roto"
