#!/usr/bin/env python3
"""
Script de prueba para verificar el comportamiento del manejo de errores mejorado.
"""

import sys
import os
import time

# Agregar el directorio src al path para importar los módulos
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

from fiscalberry.common.rabbitmq.process_handler import RabbitMQProcessHandler
import queue

def test_error_handling():
    """Prueba el manejo de errores contra un broker cuyo nombre no resuelve."""
    print("=== Prueba del manejo de errores de conexión MQTT ===\n")

    # Lo mismo que mandaría el servidor en start_rabbit, con un host que da
    # error de DNS. Vive solo en memoria: no se toca config.ini.
    del_servidor = {"RabbitMq": {
        "host": "rabbitmq",
        "mqtt_port": "1883",
        "user": "guest",
        "password": "guest",
    }}
    handler = RabbitMQProcessHandler()

    try:
        print("Conectando a un broker inexistente; mirar los reintentos en el log...\n")
        handler.configurar(del_servidor, queue.Queue())

        for _ in range(6):
            time.sleep(5)
            print(f"Estado: {handler.estado()}")
    except KeyboardInterrupt:
        print("\nInterrumpido por usuario.")
    finally:
        print("\nDeteniendo el handler...")
        handler.stop(timeout=2)
        print("Handler detenido.")


if __name__ == "__main__":
    test_error_handling()
