# coding=utf-8
"""
Certificados raíz para las conexiones TLS, en Android.

python-for-android compila OpenSSL sin almacén de certificados: sus rutas por
defecto apuntan a carpetas que en el teléfono no existen. `requests` no se
entera porque usa los de certifi, pero todo lo demás usa "los del sistema":

- El websocket de Socket.IO (websocket-client) falla la verificación del
  servidor y la librería sigue por polling, sin dejar nada en el log.
- MQTT sobre TLS con un certificado de una CA pública directamente no conecta.

`preparar()` le indica a OpenSSL el archivo de certifi por la variable
SSL_CERT_FILE, que OpenSSL lee cada vez que alguien le pide los certificados
por defecto. Se llama desde `fiscalberry/__init__.py`, antes de que se abra
ninguna conexión, y vale para los dos procesos (la pantalla y el servicio).

En una PC no hace nada: ahí Python ya usa el almacén del sistema operativo.
"""

import os
import ssl

VARIABLE = "SSL_CERT_FILE"


def _es_android(entorno):
    return bool(entorno.get("ANDROID_ARGUMENT") or entorno.get("ANDROID_APP_PATH"))


def preparar(entorno=None):
    """Nunca rompe el arranque: si algo falla, todo sigue como estaba."""
    entorno = os.environ if entorno is None else entorno
    if not _es_android(entorno) or entorno.get(VARIABLE):
        return
    try:
        rutas = ssl.get_default_verify_paths()
        # cafile y capath vienen en None cuando la ruta no existe.
        if rutas.cafile or rutas.capath:
            return
        import certifi

        entorno[VARIABLE] = certifi.where()
    except Exception:
        pass


def en_uso(entorno=None):
    """De dónde salen los certificados raíz, para dejarlo en el log."""
    entorno = os.environ if entorno is None else entorno
    return entorno.get(VARIABLE) or "los del sistema"
