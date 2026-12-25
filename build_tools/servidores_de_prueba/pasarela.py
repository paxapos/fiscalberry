#!/usr/bin/env python3
"""
Pasarela de PaxaPos de mentira: lo que Fiscalberry necesita del servidor para
arrancar, conectarse y confirmar lo que imprime.

- `POST /discover.json`: registra el equipo (responde 200).
- Socket.IO, namespace `/paxaprinter`: en cada conexión manda `start_rabbit`
  con los datos del broker MQTT, como hace la pasarela real.
- `POST /<tenant>/printers/impresiones/confirmar.json`: recibe la confirmación
  de cada trabajo impreso.

Eventos que anota: `arranque`, `discover`, `sio_conexion`, `start_rabbit`,
`sio_desconexion` y `confirmacion`.

Ejemplo, para un emulador de Android (que ve a esta máquina como 10.0.2.2):

    python build_tools/servidores_de_prueba/pasarela.py --host 0.0.0.0 \\
        --puerto 8080 --mqtt-host 10.0.2.2 --mqtt-puerto 1883 \\
        --eventos pasarela.jsonl
"""

import argparse
import asyncio
import os
import sys

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aiohttp import web
import socketio

from servidores_de_prueba.eventos import Registro

NAMESPACE = "/paxaprinter"


def config_del_broker(opciones, uuid, cifrado, con_otra_ca=False):
    """Lo que viaja en `start_rabbit`. Con `cifrado`, el broker por TLS y la
    autoridad que firmó su certificado, como texto; `con_otra_ca`, una que no
    lo firmó: el equipo tiene que rechazar al broker."""
    broker = {
        "host": opciones.mqtt_host,
        "mqtt_port": str(opciones.mqtt_puerto),
        "user": opciones.usuario,
        "password": opciones.clave,
        "vhost": "/",
        "queue": uuid,
    }
    if cifrado:
        ca = opciones.mqtt_otra_ca if con_otra_ca else opciones.mqtt_ca
        with open(ca, encoding="utf-8") as archivo:
            broker.update(mqtt_port=str(opciones.mqtt_tls_puerto), use_tls=True,
                          ca_cert=archivo.read())
    return {
        "RabbitMq": broker,
        "Paxaprinter": {
            "tenant": opciones.tenant,
            "alias": "prueba",
            "site_name": "Servidores de prueba",
        },
    }


def crear_app(opciones, registro):
    sio = socketio.AsyncServer(
        async_mode="aiohttp",
        ping_interval=opciones.ping_interval,
        ping_timeout=opciones.ping_timeout,
        cors_allowed_origins="*",
    )
    app = web.Application()
    sio.attach(app)

    cifrado = {"activo": False, "con_otra_ca": False}
    equipos = {}

    async def mandar_start_rabbit(sid, uuid):
        # Después de confirmar la conexión, como la pasarela real: lo que se
        # emite antes el cliente lo descarta.
        await asyncio.sleep(opciones.demora_start_rabbit)
        try:
            config = config_del_broker(opciones, uuid, cifrado["activo"], cifrado["con_otra_ca"])
            await sio.emit("start_rabbit", config, to=sid, namespace=NAMESPACE)
        except Exception as e:
            registro.anotar("start_rabbit", sid=sid, uuid=uuid, enviado=False, error=str(e))
            return
        registro.anotar("start_rabbit", sid=sid, uuid=uuid, enviado=True, cifrado=cifrado["activo"])

    @sio.event(namespace=NAMESPACE)
    async def connect(sid, environ, auth=None):
        uuid = environ.get("HTTP_X_UUID")
        registro.anotar("sio_conexion", sid=sid, uuid=uuid,
                        version=environ.get("HTTP_X_VERSION"),
                        origen=environ.get("REMOTE_ADDR"))
        equipos[sid] = uuid
        sio.start_background_task(mandar_start_rabbit, sid, uuid)

    @sio.event(namespace=NAMESPACE)
    async def disconnect(sid, *motivo):
        equipos.pop(sid, None)
        registro.anotar("sio_desconexion", sid=sid,
                        motivo=str(motivo[0]) if motivo else None)

    async def discover(pedido):
        cuerpo = await _json(pedido)
        registro.anotar("discover", uuid=cuerpo.get("uuid"), version=cuerpo.get("version"))
        return web.json_response({"ok": True})

    async def confirmar(pedido):
        cuerpo = await _json(pedido)
        registro.anotar("confirmacion", tenant=pedido.match_info["tenant"],
                        job_id=cuerpo.get("jobId"), ok=cuerpo.get("ok"), cuerpo=cuerpo)
        return web.json_response({"ok": True})

    async def mqtt_cifrado(pedido):
        """Para la prueba, no es de PaxaPos: desde ahora el broker que se informa
        es el cifrado (o deja de serlo), y se les avisa a los equipos conectados.
        Con `con_otra_ca` se manda una autoridad que no firmó su certificado."""
        cuerpo = await _json(pedido)
        cifrado["activo"] = bool(cuerpo.get("activo")) and opciones.mqtt_tls_puerto is not None
        cifrado["con_otra_ca"] = bool(cuerpo.get("con_otra_ca"))
        registro.anotar("mqtt_cifrado", equipos=len(equipos), **cifrado)
        for sid, uuid in list(equipos.items()):
            sio.start_background_task(mandar_start_rabbit, sid, uuid)
        return web.json_response({"ok": True, "activo": cifrado["activo"]})

    app.router.add_post("/prueba/mqtt-cifrado", mqtt_cifrado)
    app.router.add_post("/discover.json", discover)
    app.router.add_post("/{tenant}/printers/impresiones/confirmar.json", confirmar)
    return app


async def _json(pedido):
    try:
        cuerpo = await pedido.json()
    except Exception:
        return {}
    return cuerpo if isinstance(cuerpo, dict) else {}


def leer_opciones(argv=None):
    parser = argparse.ArgumentParser(
        description="Pasarela de PaxaPos de mentira (Socket.IO + discover + confirmaciones).")
    parser.add_argument("--host", default="127.0.0.1",
                        help="dirección en la que escucha (0.0.0.0 para un emulador)")
    parser.add_argument("--puerto", type=int, default=8080)
    parser.add_argument("--mqtt-host", default="127.0.0.1",
                        help="host del broker que se le informa al equipo en start_rabbit")
    parser.add_argument("--mqtt-puerto", type=int, default=1883,
                        help="puerto MQTT que se le informa al equipo")
    parser.add_argument("--mqtt-tls-puerto", type=int, default=None,
                        help="puerto TLS del broker, para cuando se pide el broker cifrado")
    parser.add_argument("--mqtt-ca", default=None,
                        help="archivo con la autoridad que firmó el certificado del broker")
    parser.add_argument("--mqtt-otra-ca", default=None,
                        help="archivo con una autoridad que no lo firmó, para probar que el "
                             "equipo rechaza al broker")
    parser.add_argument("--usuario", default="fiscalberry")
    parser.add_argument("--clave", default="fiscalberry")
    parser.add_argument("--tenant", default="emulador-ci")
    parser.add_argument("--ping-interval", type=float, default=25,
                        help="pingInterval de Engine.IO en segundos (25, el default de producción)")
    parser.add_argument("--ping-timeout", type=float, default=20,
                        help="pingTimeout de Engine.IO en segundos (20, el default de producción)")
    parser.add_argument("--demora-start-rabbit", type=float, default=0.1,
                        help="segundos entre aceptar la conexión y mandar start_rabbit")
    parser.add_argument("--eventos", default=None,
                        help="archivo de eventos (JSON por línea); sin esto, a la salida estándar")
    return parser.parse_args(argv)


def main(argv=None):
    opciones = leer_opciones(argv)
    registro = Registro(opciones.eventos)
    app = crear_app(opciones, registro)

    async def al_arrancar(_app):
        registro.anotar("arranque", servidor="pasarela", host=opciones.host,
                        puerto=opciones.puerto, pid=os.getpid())

    app.on_startup.append(al_arrancar)
    web.run_app(app, host=opciones.host, port=opciones.puerto, print=None)


if __name__ == "__main__":
    main()
