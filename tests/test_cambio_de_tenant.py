# coding=utf-8
"""
Reasignar el dispositivo a otra organización desde la plataforma.

El servidor manda los datos del tenant en cada (re)conexión de SocketIO
(evento start_rabbit). Antes solo se escribían en config.ini si estaban VACÍOS,
así que el primer tenant quedaba grabado para siempre: cambiarlo en la
plataforma no tenía ningún efecto en el dispositivo, que seguía publicando sus
errores con el tenant viejo y mostrando el nombre equivocado en pantalla.

Lo que estos tests fijan (`config_del_servidor.persistir`, que es lo único del
start_rabbit que toca disco):
  - tenant/alias/site_name y queue se ACTUALIZAN cuando el servidor manda otro valor;
  - host/port/vhost NO se escriben en config.ini: son del servidor y viven en
    memoria (la precedencia está en test_config_del_broker_desde_el_servidor.py);
  - user y password no se escriben nunca.
"""

import pytest

from fiscalberry.common.rabbitmq import config_del_servidor


class ConfigFalso:
    """Config en memoria con la misma interfaz que usa el módulo."""

    def __init__(self, datos):
        self.datos = {s: dict(v) for s, v in datos.items()}
        self.escrituras = []

    def get(self, seccion, clave, fallback=None):
        return self.datos.get(seccion, {}).get(clave, fallback)

    def set(self, seccion, valores):
        self.escrituras.append((seccion, dict(valores)))
        self.datos.setdefault(seccion, {}).update(valores)


@pytest.fixture
def config():
    return ConfigFalso({
        "RabbitMq": {"host": "broker.viejo", "port": "1883", "vhost": "/", "queue": "cola-vieja"},
        "Paxaprinter": {"tenant": "comercio_demo", "alias": "Equipo de prueba", "site_name": "Sucursal Centro"},
        "SERVIDOR": {"uuid": "uuid-del-equipo"},
    })


def _config_del_servidor(tenant="otro_comercio", queue="cola-nueva"):
    return {
        "RabbitMq": {"host": "broker.nuevo", "user": "u", "password": "p", "queue": queue},
        "Paxaprinter": {"tenant": tenant, "alias": "Equipo de prueba", "site_name": "Sucursal Norte"},
    }


def test_el_tenant_se_actualiza_desde_el_servidor(config):
    config_del_servidor.persistir(_config_del_servidor(), config)

    assert config.get("Paxaprinter", "tenant") == "otro_comercio"
    assert config.get("Paxaprinter", "site_name") == "Sucursal Norte"


def test_la_cola_se_actualiza_desde_el_servidor(config):
    config_del_servidor.persistir(_config_del_servidor(), config)

    assert config.get("RabbitMq", "queue") == "cola-nueva"


def test_el_host_y_el_puerto_no_se_escriben_en_el_archivo(config):
    """
    La infraestructura del broker no toca disco: la manda el servidor en cada
    start_rabbit y vive en memoria. Lo que quede en config.ini es de una
    instalación vieja y ya no se usa para conectar.
    """
    config_del_servidor.persistir(_config_del_servidor(), config)

    assert config.get("RabbitMq", "host") == "broker.viejo"
    assert config.get("RabbitMq", "port") == "1883"


def test_las_credenciales_no_se_escriben_en_el_archivo(config):
    config_del_servidor.persistir(_config_del_servidor(), config)

    for _seccion, valores in config.escrituras:
        assert "password" not in valores
        assert "user" not in valores


def test_sin_cambios_no_toca_nada(config):
    """Si el servidor manda lo mismo, no hay reescritura."""
    mismo = {
        "RabbitMq": {"queue": "cola-vieja", "user": "u", "password": "p"},
        "Paxaprinter": {"tenant": "comercio_demo", "alias": "Equipo de prueba", "site_name": "Sucursal Centro"},
    }
    config_del_servidor.persistir(mismo, config)

    assert config.escrituras == []


def test_valores_vacios_del_servidor_no_borran_lo_que_hay(config):
    vacio = {"RabbitMq": {"user": "u", "password": "p"}, "Paxaprinter": {}}
    config_del_servidor.persistir(vacio, config)

    assert config.get("Paxaprinter", "tenant") == "comercio_demo"
    assert config.get("RabbitMq", "queue") == "cola-vieja"


def test_un_start_rabbit_sin_secciones_no_rompe(config):
    config_del_servidor.persistir({}, config)

    assert config.escrituras == []
