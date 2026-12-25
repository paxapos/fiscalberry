# coding=utf-8
"""
Lo que el servidor manda en el evento `start_rabbit`.

Dos cosas distintas salen de ese mensaje:

- `persistir(data)`: lo único que toca disco. La cola y los datos del tenant
  (alias, tenant, site_name) se guardan en config.ini porque el equipo los
  necesita sin conexión: son los que dicen que el dispositivo está vinculado.
- `broker_efectivo(data)`: a qué broker conectarse y con qué credenciales. Vive
  solo en memoria: lo que no está en el archivo no lo puede leer nadie ni
  quedar viejo pisando lo que manda la nube.
"""

import os

from fiscalberry.common.Configberry import Configberry
from fiscalberry.common.fiscalberry_logger import getLogger

logger = getLogger("MQTT.Config")

_VERDADERO = ("true", "1", "yes", "on")


def _texto(valor):
    return str(valor or "").strip()


def _override_de_entorno(nombre):
    """
    Escape hatch para cuando la nube manda una config de broker equivocada.

    Va por variable de entorno y NO por config.ini a propósito: el archivo es
    persistente y silencioso (un valor puesto hace años sigue ganando y nadie
    sabe que está ahí), mientras que la variable es deliberada y efímera.
    """
    return _texto(os.environ.get(nombre, "")) or None


def persistir(data, config=None):
    """Guarda en config.ini la cola y los datos del tenant que mandó el servidor.

    A qué tenant pertenece el dispositivo lo decide el SERVIDOR, no el archivo
    local: si en la plataforma se reasigna el equipo, acá tiene que reflejarse.
    Solo se escribe lo que cambió, y un valor vacío del servidor no borra nada.

    Nunca escribe host, puerto, vhost, usuario ni contraseña del broker.
    """
    config = config or Configberry()
    rabbit_cfg = data.get("RabbitMq") or {}
    pax_cfg = data.get("Paxaprinter") or {}

    cola_nueva = _texto(rabbit_cfg.get("queue"))
    cola_actual = _texto(config.get("RabbitMq", "queue", fallback=""))
    if cola_nueva and cola_nueva != cola_actual:
        if cola_actual:
            logger.warning(
                "RabbitMq.queue actualizada desde el servidor: '%s' -> '%s'",
                cola_actual, cola_nueva)
        config.set("RabbitMq", {"queue": cola_nueva})
        logger.info("Config actualizada desde el servidor: ['queue']")

    cambios = {}
    for clave in ("alias", "tenant", "site_name"):
        nuevo = pax_cfg.get(clave)
        if not nuevo:
            continue
        actual = _texto(config.get("Paxaprinter", clave, fallback=""))
        if actual == _texto(nuevo):
            continue
        cambios[clave] = nuevo
        if actual:
            logger.warning(
                "Paxaprinter.%s actualizado desde el servidor: '%s' -> '%s'",
                clave, actual, nuevo)
    if cambios:
        config.set("Paxaprinter", cambios)
        logger.info("Datos del tenant actualizados desde el servidor: %s", list(cambios))


def broker_efectivo(data, config=None):
    """A qué broker MQTT conectarse según lo que mandó el servidor.

    Devuelve un dict con `host`, `port`, `user`, `password`, `vhost`, `use_tls`,
    `ca_data`, `topic` y `queue`. Dos resultados iguales significan la misma
    conexión: es lo que se compara para no reiniciar un MQTT que anda bien.

    La infraestructura la decide el servidor. Antes ganaba config.ini, y eso
    dejó un local sin imprimir semanas con un puerto viejo clavado en el
    archivo que nadie sabía que estaba ahí. El override sigue existiendo, pero
    por variable de entorno (`FISCALBERRY_MQTT_HOST`, `FISCALBERRY_MQTT_PORT`).
    """
    config = config or Configberry()
    rabbit_cfg = data.get("RabbitMq") or {}

    # HOST: env > servidor > config.ini (fallback legacy).
    host_archivo = _texto(config.get("RabbitMq", "host", fallback=""))
    host_entorno = _override_de_entorno("FISCALBERRY_MQTT_HOST")
    host_servidor = _texto(rabbit_cfg.get("host"))
    if host_entorno:
        host = host_entorno
        logger.warning(
            "MQTT host: override local por FISCALBERRY_MQTT_HOST=%s "
            "(el servidor mandó '%s')", host_entorno, host_servidor or "nada")
    elif host_servidor:
        host = host_servidor
        if host_archivo and host_archivo != host_servidor:
            logger.warning(
                "MQTT host: se ignora el valor de config.ini ('%s'); "
                "manda el servidor ('%s')", host_archivo, host_servidor)
    else:
        host = host_archivo
        if host_archivo:
            logger.warning(
                "MQTT host: el servidor no mandó host, se cae al de "
                "config.ini ('%s')", host_archivo)

    # TLS: lo pide config.ini o el servidor (`use_tls`, con la CA opcional en
    # `ca_cert` como texto PEM). El servidor puede prenderlo, no apagarlo.
    use_tls = any(
        _texto(v).lower() in _VERDADERO
        for v in (config.get("RabbitMq", "use_tls", fallback="false"),
                  rabbit_cfg.get("use_tls")))

    # PORT: env > servidor (`mqtt_port`) > default local según use_tls.
    #
    # OJO: `rabbit_cfg["port"]` es el puerto AMQP del backend y NO sirve para
    # MQTT: hablarle MQTT a ese puerto da `bad_header` del lado del broker. Por
    # eso el puerto viaja en la clave `mqtt_port`, y contra un servidor viejo
    # que no la manda se cae al default local.
    port_archivo = _texto(config.get("RabbitMq", "port", fallback=""))
    port_entorno = _override_de_entorno("FISCALBERRY_MQTT_PORT")
    port_servidor = _texto(rabbit_cfg.get("mqtt_port"))
    if port_entorno:
        port = port_entorno
        logger.warning(
            "MQTT port: override local por FISCALBERRY_MQTT_PORT=%s "
            "(el servidor mandó '%s')", port_entorno, port_servidor or "nada")
    elif port_servidor:
        port = port_servidor
    else:
        port = "8883" if use_tls else "1883"
        logger.debug(
            "MQTT port: el servidor no mandó 'mqtt_port', se usa el default "
            "local %s (use_tls=%s)", port, use_tls)
    if port_archivo and port_archivo != port:
        logger.warning(
            "MQTT port: config.ini trae '%s' y ya no se usa (se conecta a "
            "'%s'). Para forzarlo, exportá FISCALBERRY_MQTT_PORT.",
            port_archivo, port)

    return {
        "host": host,
        "port": port,
        "user": rabbit_cfg.get("user") or "guest",
        "password": rabbit_cfg.get("password") or "guest",
        # El vhost no se usa en MQTT; se conserva porque el servidor lo manda.
        "vhost": (_texto(rabbit_cfg.get("vhost"))
                  or _texto(config.get("RabbitMq", "vhost", fallback="")) or "/"),
        "use_tls": use_tls,
        "ca_data": _texto(rabbit_cfg.get("ca_cert")) or None,
        # El topic MQTT es el uuid del equipo.
        "topic": _texto(config.get("SERVIDOR", "uuid", fallback="")),
        "queue": (_texto(rabbit_cfg.get("queue"))
                  or _texto(config.get("RabbitMq", "queue", fallback=""))),
    }
