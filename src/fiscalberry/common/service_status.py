# coding=utf-8
"""
Estado del servicio compartido entre procesos, vía archivo.

En Android la UI (Activity) y el servicio de impresión corren en procesos
Android DISTINTOS: la UI no puede ver los objetos del servicio, así que no tiene
forma de saber si SocketIO/MQTT están realmente conectados. Antes la UI miraba
su propio ServiceController — que en Android nunca conecta nada — y mostraba
cualquier cosa.

El servicio escribe acá su estado cada pocos segundos y la UI lo lee. Se usa el
directorio de config, que ambos procesos comparten (misma app, mismo UID).

El estado se considera VENCIDO si nadie lo actualizó hace más de
STATUS_MAX_AGE_SECONDS: un archivo viejo significa servicio caído, no conectado.

Qué trae el archivo está en docs/conexion-y-estado-del-servicio.md.
"""

import json
import os
import tempfile
import time
import uuid

from fiscalberry.common.fiscalberry_logger import getLogger

logger = getLogger("ServiceStatus")

STATUS_FILE_NAME = "service_status.json"
# Ventana de gracia: el servicio escribe cada ~5s, así que 20s tolera un par de
# ciclos perdidos (GC, Doze) sin reportar "caído" en falso.
STATUS_MAX_AGE_SECONDS = 20
# Cuánto puede estar "en el futuro" la marca de tiempo sin darla por inválida:
# alcanza para un ajuste fino del reloj entre que se escribe y se lee.
STATUS_FUTURE_TOLERANCE_SECONDS = 2

# Pedidos de la UI al servicio (cola de impresión). Uno más viejo que esto no se
# ejecuta: nadie está esperando la respuesta.
REQUEST_FILE_NAME = "service_request.json"
RESPONSE_FILE_NAME = "service_response.json"
REQUEST_MAX_AGE_SECONDS = 30

# Está mientras alguien haya detenido el servicio desde la pantalla de Android.
# También lo mira el Java (EstadoEnDisco.detenidoPorElUsuario).
STOP_FILE_NAME = "detenido_por_el_usuario"


def _status_file_path():
    from fiscalberry.common.Configberry import Configberry

    config_dir = os.path.dirname(Configberry().getConfigFIle())
    return os.path.join(config_dir, STATUS_FILE_NAME)


def write_status(sio_connected, mqtt_connected, extra=None):
    """
    Publica el estado actual. Nunca lanza: es telemetría, no puede tumbar el
    servicio de impresión.
    """
    # Lo básico va al final: nada de lo que se agregue puede pisarlo.
    payload = dict(extra or {})
    payload.update({
        "ts": time.time(),
        "pid": os.getpid(),
        "sio_connected": bool(sio_connected),
        "mqtt_connected": bool(mqtt_connected),
    })

    try:
        _escribir_json(_status_file_path(), payload)
    except Exception as e:
        logger.debug(f"No se pudo escribir el estado del servicio: {e}")


def _escribir_json(path, payload):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # Escritura atómica: el otro proceso lee en paralelo y no debe ver JSON a medias.
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".status-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def read_status(max_age_seconds=STATUS_MAX_AGE_SECONDS):
    """
    Devuelve el estado publicado por el servicio, o None si no hay o venció.
    None significa "no sé / servicio caído", nunca se asume conectado.
    """
    try:
        with open(_status_file_path(), "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except (FileNotFoundError, ValueError):
        return None
    except Exception as e:
        logger.debug(f"No se pudo leer el estado del servicio: {e}")
        return None

    ts = payload.get("ts")
    if not isinstance(ts, (int, float)):
        return None
    if max_age_seconds is None:
        return payload
    edad = time.time() - ts
    if edad > max_age_seconds:
        return None
    # Una marca del futuro significa que el reloj se atrasó después de
    # escribirla: no se puede saber qué tan vieja es. Con el servicio vivo se
    # corrige sola en la próxima escritura; con el servicio muerto, darla por
    # buena mostraría "conectado" hasta que el reloj la alcance.
    if edad < -STATUS_FUTURE_TOLERANCE_SECONDS:
        return None
    return payload


def clear_status():
    """Borra el estado (al detener el servicio: no dejar un estado mentiroso)."""
    try:
        os.unlink(_status_file_path())
    except FileNotFoundError:
        pass
    except Exception as e:
        logger.debug(f"No se pudo borrar el estado del servicio: {e}")


def _ruta_junto_al_estado(nombre):
    return os.path.join(os.path.dirname(_status_file_path()), nombre)


def pedir_parada():
    """
    Deja dicho que el servicio de Android tiene que terminar y no volver a
    iniciarse. Vale hasta que alguien toque «Iniciar servicio» o se reinicie el
    equipo.
    """
    path = _ruta_junto_al_estado(STOP_FILE_NAME)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8"):
        pass


def parada_pedida():
    return os.path.exists(_ruta_junto_al_estado(STOP_FILE_NAME))


def levantar_parada():
    try:
        os.unlink(_ruta_junto_al_estado(STOP_FILE_NAME))
    except FileNotFoundError:
        pass
    except Exception as e:
        logger.error(f"No se pudo borrar que el servicio estaba detenido: {e}")


def pedir_al_servicio(comando):
    """Deja un pedido para el proceso del servicio y devuelve su id."""
    pedido_id = uuid.uuid4().hex
    _escribir_json(_ruta_junto_al_estado(REQUEST_FILE_NAME),
                   {"id": pedido_id, "ts": time.time(), "comando": comando})
    return pedido_id


def cancelar_pedido():
    """Retira el pedido que el servicio todavía no tomó."""
    try:
        os.unlink(_ruta_junto_al_estado(REQUEST_FILE_NAME))
    except FileNotFoundError:
        pass
    except Exception as e:
        logger.debug(f"No se pudo retirar el pedido al servicio: {e}")


def atender_pedido(ejecutar):
    """
    Lado servicio: ejecuta una sola vez el pedido pendiente y publica la
    respuesta. Devuelve True si ejecutó algo. Nunca lanza.
    """
    try:
        path = _ruta_junto_al_estado(REQUEST_FILE_NAME)
        if not os.path.exists(path):
            return False
        try:
            with open(path, "r", encoding="utf-8") as fh:
                pedido = json.load(fh)
        finally:
            # Antes de ejecutar: un pedido no se repite aunque el proceso muera.
            os.unlink(path)
        if time.time() - pedido["ts"] > REQUEST_MAX_AGE_SECONDS:
            logger.warning("Pedido de la pantalla vencido, no se ejecuta: %s", pedido["comando"])
            return False
        try:
            respuesta = ejecutar(pedido["comando"])
        except Exception as e:
            logger.error(f"Error ejecutando el pedido de la pantalla: {e}", exc_info=True)
            respuesta = {"err": str(e)}
        _escribir_json(_ruta_junto_al_estado(RESPONSE_FILE_NAME),
                       {"id": pedido["id"], "respuesta": respuesta})
        return True
    except Exception as e:
        logger.warning(f"No se pudo atender el pedido de la pantalla: {e}")
        return False


def leer_respuesta(pedido_id):
    """La respuesta del servicio a ese pedido, o None si todavía no está."""
    try:
        with open(_ruta_junto_al_estado(RESPONSE_FILE_NAME), "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, ValueError):
        return None
    return payload.get("respuesta") if payload.get("id") == pedido_id else None
