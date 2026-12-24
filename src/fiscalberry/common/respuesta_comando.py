# coding=utf-8
"""
Contestarle a Paxapós un comando que espera respuesta, y saber qué hora es
según el servidor.

La respuesta va por HTTP y no por MQTT, igual que la confirmación de impresión
(ver confirmacion_impresion.py): el broker no deja publicar en otros topics.
Acá no hace falta una cola: cada pedido ya corre en su propio hilo, que puede
esperar entre un reintento y otro.
"""

import json
import time
import uuid
from email.utils import mktime_tz, parsedate_tz

import requests

from fiscalberry.common.Configberry import Configberry
from fiscalberry.common.confirmacion_impresion import (ESPERAS_REINTENTO, TIMEOUT_ENVIO,
                                                       motivo_de_excepcion)
from fiscalberry.common.fiscalberry_logger import getLogger

logger = getLogger("RespuestaComando")

RUTA_RESPUESTA = "paxaprinteres/recibir_respuesta.json"
RUTA_HORA = "favicon.ico"
TIMEOUT_HORA = 5
INTENTOS_HORA = 2

_dormir = time.sleep


def _destino(cfg, ruta):
    """(url, verify), leídos del config en cada envío: el servidor puede cambiar."""
    verify = cfg.get_ssl_verify()
    if verify is False:
        # Mismo criterio que el discover: se desactivó a propósito (desarrollo).
        import urllib3
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    host = (cfg.get("SERVIDOR", "sio_host", fallback="") or "").strip().rstrip("/")
    return f"{host}/{ruta}", verify


def hora_del_servidor():
    """
    Epoch según el servidor, o None si no se pudo saber.

    El reloj de la PC no sirve: hay PCs con la hora mal. Tampoco se guarda la
    diferencia para la próxima: una PC que estuvo suspendida daría una hora
    vieja. El status no importa mientras traiga la hora.

    El parámetro, distinto en cada pedido, es para que no conteste una caché:
    su Date puede ser vieja. Age no se mira: hay CDN que mandan Date con la
    hora actual y además Age, y sumarlo la adelanta.
    """
    url, verify = _destino(Configberry(), RUTA_HORA)
    for _ in range(INTENTOS_HORA):
        try:
            headers = requests.head(f"{url}?t={uuid.uuid4()}", timeout=TIMEOUT_HORA,
                                    allow_redirects=False, verify=verify).headers
            return mktime_tz(parsedate_tz(headers["Date"]))
        except Exception as e:
            logger.warning("No se pudo saber la hora del servidor: %s", motivo_de_excepcion(e))
    return None


def responder(request_id, respuesta):
    """
    Manda la respuesta de un pedido. True si el servidor la tomó.

    Solo se reintenta ante un problema de red o del servidor (5xx): si contesta
    4xx, el pedido ya venció o no es de esta PC, e insistir no lo cambia.
    """
    cfg = Configberry()
    url, verify = _destino(cfg, RUTA_RESPUESTA)
    cuerpo = json.dumps({"uuid": cfg.get("SERVIDOR", "uuid", fallback=""),
                         "request_id": request_id, "respuesta": respuesta})
    headers = {"Content-Type": "application/json", "Accept": "application/json"}

    for espera in ESPERAS_REINTENTO + (None,):
        try:
            status = requests.post(url, headers=headers, data=cuerpo, timeout=TIMEOUT_ENVIO,
                                   verify=verify).status_code
            if 200 <= status < 300:
                return True
            if status < 500:
                logger.warning("El servidor no tomó la respuesta del pedido %s (contestó %s)",
                               request_id, status)
                return False
            motivo = f"el servidor contestó {status}"
        except requests.RequestException as e:
            motivo = motivo_de_excepcion(e)
        if espera is not None:
            logger.info("Respuesta del pedido %s sin enviar (%s): se reintenta en %s s",
                        request_id, motivo, espera)
            _dormir(espera)
    logger.warning("No se pudo contestar el pedido %s: %s", request_id, motivo)
    return False
