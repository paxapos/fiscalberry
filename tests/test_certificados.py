# coding=utf-8
"""
Certificados raíz en Android.

python-for-android compila OpenSSL sin un almacén de certificados: las rutas
por defecto apuntan a carpetas que en el teléfono no existen. `requests` no lo
nota (trae los suyos, los de certifi), pero el websocket de Socket.IO y MQTT
sobre TLS usan los del sistema: con el almacén vacío, el websocket falla la
verificación y la librería sigue por polling sin avisar a nadie.

`certificados.preparar()` le indica a OpenSSL los de certifi, solo en Android y
solo si no hay otra cosa configurada. En una PC no cambia nada.
"""

import importlib
import ssl

import certifi

from fiscalberry.common import certificados

ANDROID = {"ANDROID_ARGUMENT": "/data/user/0/com.paxapos.fiscalberry/files/app"}


def _rutas(cafile=None, capath=None):
    return ssl.DefaultVerifyPaths(
        cafile, capath, "SSL_CERT_FILE", "/usr/local/ssl/cert.pem",
        "SSL_CERT_DIR", "/usr/local/ssl/certs")


def _sin_almacen(monkeypatch):
    monkeypatch.setattr(certificados.ssl, "get_default_verify_paths", lambda: _rutas())


def test_en_android_sin_almacen_usa_los_de_certifi(monkeypatch):
    _sin_almacen(monkeypatch)
    entorno = dict(ANDROID)

    certificados.preparar(entorno)

    assert entorno["SSL_CERT_FILE"] == certifi.where()


def test_el_proceso_del_servicio_tambien_cuenta_como_android(monkeypatch):
    _sin_almacen(monkeypatch)
    entorno = {"ANDROID_APP_PATH": "/data/user/0/com.paxapos.fiscalberry/files/app"}

    certificados.preparar(entorno)

    assert entorno["SSL_CERT_FILE"] == certifi.where()


def test_no_pisa_un_ssl_cert_file_ya_puesto(monkeypatch):
    _sin_almacen(monkeypatch)
    entorno = dict(ANDROID, SSL_CERT_FILE="/sdcard/mi-ca.pem")

    certificados.preparar(entorno)

    assert entorno["SSL_CERT_FILE"] == "/sdcard/mi-ca.pem"


def test_si_openssl_ya_tiene_almacen_no_toca_nada(monkeypatch):
    monkeypatch.setattr(certificados.ssl, "get_default_verify_paths",
                        lambda: _rutas(cafile="/etc/ssl/cert.pem"))
    entorno = dict(ANDROID)

    certificados.preparar(entorno)

    assert "SSL_CERT_FILE" not in entorno


def test_con_una_carpeta_de_certificados_tampoco(monkeypatch):
    monkeypatch.setattr(certificados.ssl, "get_default_verify_paths",
                        lambda: _rutas(capath="/etc/ssl/certs"))
    entorno = dict(ANDROID)

    certificados.preparar(entorno)

    assert "SSL_CERT_FILE" not in entorno


def test_en_una_pc_no_cambia_nada_aunque_openssl_no_tenga_almacen(monkeypatch):
    """Windows y macOS: ahí Python usa el almacén del sistema operativo."""
    _sin_almacen(monkeypatch)
    entorno = {"HOME": "/home/alguien"}

    certificados.preparar(entorno)

    assert entorno == {"HOME": "/home/alguien"}


def test_nunca_rompe_el_arranque(monkeypatch):
    def explota():
        raise OSError("ssl roto")

    monkeypatch.setattr(certificados.ssl, "get_default_verify_paths", explota)
    entorno = dict(ANDROID)

    certificados.preparar(entorno)

    assert "SSL_CERT_FILE" not in entorno


def test_en_uso_dice_de_donde_salen(monkeypatch):
    assert certificados.en_uso({}) == "los del sistema"
    assert certificados.en_uso({"SSL_CERT_FILE": "/x/cacert.pem"}) == "/x/cacert.pem"


def test_el_paquete_los_prepara_al_importarse(monkeypatch):
    llamadas = []
    monkeypatch.setattr(certificados, "preparar", lambda *a, **k: llamadas.append(1))
    import fiscalberry

    importlib.reload(fiscalberry)

    assert llamadas == [1]
