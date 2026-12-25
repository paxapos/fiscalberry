# coding=utf-8
"""
Canal de respuesta de comandos (#205).

Un comando que trae `request_id` termina en un POST con su resultado a
`{sio_host}/paxaprinteres/recibir_respuesta.json`:

    {"uuid": "...", "request_id": "...", "action": "...",
     "ok": true, "rta": {...}, "error": null}

Sin `request_id` no se manda nada. El envío va en su propio hilo, reintenta un
par de veces y, si no se puede entregar, queda solo en el log: nunca lanza.
La respuesta no lleva credenciales ni la configuración del equipo.
"""

import json
import threading
import time

import requests

from fiscalberry.common.Configberry import Configberry
from fiscalberry.common.fiscalberry_logger import getLogger

logger = getLogger("Respuestas")

RUTA = "/paxaprinteres/recibir_respuesta.json"
NOMBRE_DEL_HILO = "fiscalberry-respuesta"
TIMEOUT = 10
ESPERAS = (1, 3)  # segundos antes de cada reintento

# Los comandos que se identifican por su clave, en el orden en que se despachan.
COMANDOS = ("getStatus", "reboot", "restart", "upgrade", "getPrinterInfo",
            "getAvailablePrinters", "getActualConfig", "configure", "removerImpresora",
            "imprimirPendientes", "descartarPendientes")

_PARTES_SECRETAS = ("password", "passwd", "secret", "token")
_CLAVES_SECRETAS = ("user", "username", "usuario")


def request_id_de(comando):
    """El `request_id` del comando, o None si no pide respuesta."""
    if not isinstance(comando, dict):
        return None
    request_id = comando.get("request_id")
    if isinstance(request_id, str) and request_id.strip():
        return request_id
    return None


def accion_de(comando):
    if isinstance(comando.get("action"), str):
        return comando["action"]
    return next((c for c in COMANDOS if c in comando), "")


def _sin_secretos(valor):
    if isinstance(valor, dict):
        return {k: _sin_secretos(v) for k, v in valor.items()
                if str(k).lower() not in _CLAVES_SECRETAS
                and not any(p in str(k).lower() for p in _PARTES_SECRETAS)}
    if isinstance(valor, (list, tuple)):
        return [_sin_secretos(v) for v in valor]
    return valor


def armar(comando, respuesta, uuid):
    """El cuerpo del POST, a partir de lo que devolvió `send_command`."""
    accion = accion_de(comando)
    rta = respuesta.get("rta")
    error = respuesta.get("err")
    # Varios comandos devuelven {"action": ..., "rta"|"err": ...} dentro de rta.
    if isinstance(rta, dict) and "action" in rta and ("rta" in rta or "err" in rta):
        error = error or rta.get("err")
        rta = rta.get("rta")
    if accion == "getActualConfig":
        rta = None
        error = error or "getActualConfig no se responde por este canal"
    return {
        "uuid": uuid,
        "request_id": request_id_de(comando),
        "action": accion,
        "ok": not error,
        "rta": {} if rta in (None, "") else _sin_secretos(rta),
        "error": str(error) if error else None,
    }


def enviar(comando, respuesta, sleep=time.sleep):
    """Hace el POST, con reintentos. Devuelve si se entregó. No lanza."""
    try:
        config = Configberry()
        uuid = config.get("SERVIDOR", "uuid", fallback="")
        host = config.get("SERVIDOR", "sio_host", fallback="")
        if not uuid or not host:
            logger.error("No se puede responder el comando: falta uuid o sio_host")
            return False
        url = host.rstrip("/") + RUTA
        cuerpo = json.dumps(armar(comando, respuesta, uuid), default=str)
        verify = config.get_ssl_verify()
    except Exception as e:
        logger.error(f"No se pudo armar la respuesta del comando: {e}")
        return False

    request_id = request_id_de(comando)
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    for espera in (0,) + ESPERAS:
        if espera:
            sleep(espera)
        try:
            codigo = requests.post(url, data=cuerpo, headers=headers, timeout=TIMEOUT,
                                   verify=verify).status_code
        except Exception as e:
            logger.warning(f"Falló el envío de la respuesta {request_id}: {e}")
            continue
        if 200 <= codigo < 300:
            return True
        logger.warning(f"El servidor contestó {codigo} a la respuesta {request_id}")
        if codigo < 500:
            break  # la rechazó (request_id vencido o ajeno): insistir no cambia nada
    logger.error(f"No se pudo entregar la respuesta del comando {request_id}")
    return False


def responder(comando, respuesta):
    """Manda la respuesta en otro hilo, si el comando la pide. No lanza."""
    if request_id_de(comando) is None:
        return None
    try:
        hilo = threading.Thread(target=enviar, args=(comando, dict(respuesta)),
                                daemon=True, name=NOMBRE_DEL_HILO)
        hilo.start()
        return hilo
    except Exception as e:
        logger.error(f"No se pudo lanzar la respuesta del comando: {e}")
        return None
