# coding=utf-8
"""
Comando remoto `getActualConfig`: devuelve el config.ini del equipo.

Nunca anduvo: leía la contraseña con `configberry.configberry.get(...)` y
`Configberry` no tiene ese atributo, así que cada pedido terminaba en
"'Configberry' object has no attribute 'configberry'".

Al arreglarlo no puede quedar abierto: la contraseña de fábrica es vacía, y el
config muestra el servidor, el uuid del equipo y todas las impresoras.
"""

import pytest

from fiscalberry.common import ComandosHandler as CH


class ConfigDePrueba:
    def __init__(self, sio_password):
        self._sio_password = sio_password

    def get(self, section, key, fallback=None):
        if (section, key) == ("SERVIDOR", "sio_password") and self._sio_password is not None:
            return self._sio_password
        return fallback

    def get_actual_config(self):
        return {"SERVIDOR": {"uuid": "abc"}, "cocina": {"driver": "Network"}}


def _pedir(monkeypatch, configurada, enviada):
    monkeypatch.setattr(CH, "configberry", ConfigDePrueba(configurada))
    return CH.ComandosHandler().send_command({"getActualConfig": enviada})


def test_con_la_contrasena_del_equipo_devuelve_el_config(monkeypatch):
    resp = _pedir(monkeypatch, "s3creta", "s3creta")

    assert "err" not in resp
    assert resp["rta"]["rta"] == {"SERVIDOR": {"uuid": "abc"}, "cocina": {"driver": "Network"}}


def test_con_otra_contrasena_no_muestra_nada(monkeypatch):
    resp = _pedir(monkeypatch, "s3creta", "otra")

    assert "err" not in resp
    assert resp["rta"]["rta"] == "Contraseña incorrecta"


@pytest.mark.parametrize("configurada", ["", None])
@pytest.mark.parametrize("enviada", ["", "password", None, True])
def test_sin_contrasena_configurada_no_se_muestra_el_config(monkeypatch, configurada, enviada):
    """La clave vacía de fábrica (o el viejo "password" por defecto) no abren nada."""
    resp = _pedir(monkeypatch, configurada, enviada)

    assert "err" not in resp
    assert resp["rta"]["rta"] == "Contraseña incorrecta"
