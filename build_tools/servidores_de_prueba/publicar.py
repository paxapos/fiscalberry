#!/usr/bin/env python3
"""
Publica un trabajo de impresión en el broker de prueba, como lo haría el
backend: un `printRaw` con QoS 1 en el topic del equipo (su uuid).

Lo que sale por la impresora es el texto `TRABAJO <jobId>` y un salto de
línea, así se reconoce cada trabajo en los eventos de `impresora.py`.

    python build_tools/servidores_de_prueba/publicar.py --puerto 1883 \\
        --uuid <uuid del equipo> --impresora caja j1 j2 j3
"""

import argparse
import base64
import json

import paho.mqtt.client as mqtt

MARCA = "TRABAJO "


def trabajo(job_id, impresora):
    """El mensaje que publica el backend para imprimir `job_id` en `impresora`."""
    texto = f"{MARCA}{job_id}\n".encode("utf-8")
    return {
        "printerName": impresora,
        "jobId": job_id,
        "printRaw": {"encoding": "base64", "data": base64.b64encode(texto).decode("ascii")},
    }


def trabajos_en(texto):
    """Los `job_id` de los trabajos que hay en lo que recibió la impresora."""
    return [linea[len(MARCA):] for linea in texto.splitlines() if linea.startswith(MARCA)]


def _cliente():
    opciones = {"client_id": "servidores-de-prueba-publicador"}
    try:
        from paho.mqtt.enums import CallbackAPIVersion
        opciones["callback_api_version"] = CallbackAPIVersion.VERSION2
    except ImportError:  # paho 1.x
        pass
    return mqtt.Client(**opciones)


def publicar(host, puerto, uuid, job_ids, impresora="caja", plazo=10):
    """Publica los trabajos en orden y vuelve cuando el broker confirmó cada uno."""
    cliente = _cliente()
    cliente.connect(host, puerto, keepalive=30)
    cliente.loop_start()
    try:
        for job_id in job_ids:
            envio = cliente.publish(uuid, json.dumps(trabajo(job_id, impresora)), qos=1)
            envio.wait_for_publish(plazo)
            if not envio.is_published():
                raise TimeoutError(f"el broker no confirmó el trabajo {job_id} en {plazo} s")
    finally:
        cliente.disconnect()
        cliente.loop_stop()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Publica trabajos de impresión en el broker de prueba.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--puerto", type=int, default=1883)
    parser.add_argument("--uuid", required=True, help="uuid del equipo (su topic MQTT)")
    parser.add_argument("--impresora", default="caja",
                        help="nombre de la impresora en el config.ini del equipo")
    parser.add_argument("job_ids", nargs="+", metavar="JOB_ID")
    opciones = parser.parse_args(argv)
    publicar(opciones.host, opciones.puerto, opciones.uuid, opciones.job_ids, opciones.impresora)


if __name__ == "__main__":
    main()
