# coding=utf-8
"""
Las conexiones del servicio, contra servidores de verdad.

Un Fiscalberry real (el CLI, en otro proceso y con su propia carpeta) se
conecta a una pasarela Socket.IO y a un broker MQTT (mosquitto) que corren en
esta máquina, e imprime en una impresora de red de mentira. Entre el equipo y
cada servidor hay un proxy que simula las fallas de red. Ver
build_tools/servidores_de_prueba/.

Lo que se da por cierto es lo que vieron los servidores: los eventos de la
pasarela, el log del broker y lo que recibió la impresora. Lo que el equipo
dice de sí mismo (su archivo de estado) es justo lo que se pone a prueba.

No corre por defecto (tarda unos minutos):

    pytest tests/integracion -m integracion
"""

import os
import time

import pytest

from servidores_de_prueba.banco import esperar, hay_broker

pytestmark = [
    pytest.mark.integracion,
    pytest.mark.skipif(
        not hay_broker(),
        reason="mosquitto no está instalado (sudo apt-get install -y mosquitto)"),
]

# Los plazos que este módulo hace cumplir, en segundos.
#
# Arrancar y quedar conectado a todo.
ARRANQUE = 30
# Un servidor que se cae cerrando la conexión se nota enseguida.
AVISO_DE_CAIDA = 10
# Desde que el servidor vuelve hasta estar conectado otra vez. La espera entre
# reintentos tiene un tope de 30 s (common/reintentos.py).
RECUPERACION = 35
# Un corte mudo (ni FIN ni RST) lo descubre el ping de cada protocolo: en
# Socket.IO vence a los 45 s (pingInterval 25 + pingTimeout 20) y en MQTT a los
# dos keepalive (60 s).
CORTE_MUDO = 66
# Lo que tarda en salir por la impresora un trabajo ya publicado.
IMPRESION = 20


def _estado(banco):
    return banco.equipo.estado() or {}


def _sio_conectado(banco):
    return _estado(banco).get("sio_connected") is True


def _mqtt_conectado(banco):
    return _estado(banco).get("mqtt_connected") is True


def _sio_caido(banco):
    return _estado(banco).get("sio_connected") is False


def _mqtt_caido(banco):
    return _estado(banco).get("mqtt_connected") is False


def _esperar(banco, que, condicion, plazo):
    """Los segundos que tardó `condicion`; falla si no se cumplió en `plazo`."""
    tardo = esperar(condicion, plazo)
    assert tardo is not None, (
        f"{que}: no pasó en {plazo} s. Estado del equipo: {banco.equipo.estado(None)}")
    return tardo


def _impresos(banco, prefijo):
    return [job for job in banco.impresos() if job.startswith(prefijo)]


def _esperar_impresos(banco, trabajos, plazo=IMPRESION):
    prefijo = trabajos[0].split("-")[0] + "-"
    return _esperar(
        banco, f"imprimir {trabajos}",
        lambda: set(trabajos) <= set(_impresos(banco, prefijo)), plazo)


@pytest.fixture(autouse=True)
def sano(banco):
    """
    Antes de cada caso todo está arriba y conectado, y no queda nada por
    imprimir: un caso que falló a mitad de camino no arrastra a los que siguen.
    """
    for proxy in (banco.proxy_mqtt, banco.proxy_sio):
        if proxy.vivo():
            proxy.normal()
    for servidor in (banco.broker, banco.proxy_mqtt, banco.pasarela, banco.proxy_sio,
                     banco.impresora):
        if not servidor.vivo():
            servidor.levantar()
    if not banco.equipo.vivo():
        banco.equipo.levantar()
    _esperar(banco, "equipo conectado antes del caso", banco.equipo.conectado, 90)
    _esperar(banco, "cola de impresión vacía antes del caso",
             lambda: _estado(banco).get("pending_jobs") == 0, 60)


def test_arranca_se_conecta_a_todo_e_imprime(banco, medir):
    assert banco.arranque is not None and banco.arranque <= ARRANQUE
    medir("conectado a todo desde que arranca el proceso", banco.arranque)

    estado = banco.equipo.estado()
    assert estado["fase"] == "conectado"
    assert estado["sio"]["transporte"] == "websocket"
    assert estado["sio"]["ultimo_error"] is None
    assert estado["mqtt"]["estado"] == "conectado"
    assert estado["mqtt"]["ultimo_error"] is None

    # Lo que vieron los servidores: el equipo se registró, abrió una conexión
    # de Socket.IO, recibió la configuración del broker y se presentó una vez.
    assert [e["uuid"] for e in banco.pasarela.eventos("discover")] == [banco.equipo.uuid]
    assert [e["uuid"] for e in banco.pasarela.eventos("sio_conexion")] == [banco.equipo.uuid]
    assert [e["enviado"] for e in banco.pasarela.eventos("start_rabbit")] == [True]
    conexiones = banco.conexiones_mqtt_del_equipo()
    assert len(conexiones) == 1
    assert conexiones[0]["keepalive"] == 30
    assert conexiones[0]["sesion_limpia"] is False

    inicio = time.monotonic()
    banco.publicar("arranque-1", "arranque-2", "arranque-3")
    _esperar_impresos(banco, ["arranque-1", "arranque-2", "arranque-3"])
    medir("tres trabajos impresos", time.monotonic() - inicio)

    assert _impresos(banco, "arranque-") == ["arranque-1", "arranque-2", "arranque-3"]
    _esperar(banco, "confirmar los tres trabajos al servidor", lambda: sorted(
        e["job_id"] for e in banco.pasarela.eventos("confirmacion") if e["ok"]
    ) == ["arranque-1", "arranque-2", "arranque-3"], 15)
    assert banco.reemplazos_mqtt_del_equipo() == []


def test_se_cae_la_pasarela_y_vuelve(banco, medir):
    presentaciones = len(banco.conexiones_mqtt_del_equipo())
    conexiones = len(banco.pasarela.eventos("sio_conexion"))

    banco.pasarela.matar()
    medir("nota la caída de Socket.IO", _esperar(
        banco, "notar la caída de la pasarela", lambda: _sio_caido(banco), AVISO_DE_CAIDA))

    # Mientras tanto el estado dice la verdad: sin servidor, pero imprimiendo.
    estado = banco.equipo.estado()
    assert estado["fase"] in ("reintentando", "conectando")
    assert estado["sio"]["ultimo_error"]
    assert estado["mqtt_connected"] is True
    banco.publicar("pasarela-1")
    _esperar_impresos(banco, ["pasarela-1"])

    time.sleep(6)
    assert _sio_caido(banco)
    banco.pasarela.levantar()
    medir("vuelve Socket.IO", _esperar(
        banco, "reconectar con la pasarela", lambda: _sio_conectado(banco), RECUPERACION))

    estado = banco.equipo.estado()
    assert estado["fase"] == "conectado"
    assert estado["sio"]["ultimo_error"] is None
    assert estado["sio"]["reconexiones"] >= 1
    assert len(banco.pasarela.eventos("sio_conexion")) == conexiones + 1
    # MQTT andaba: que Socket.IO vuelva (y con él otro start_rabbit) no lo toca.
    _esperar(banco, "recibir start_rabbit otra vez",
             lambda: len(banco.pasarela.eventos("start_rabbit")) == conexiones + 1, 5)
    time.sleep(2)
    assert len(banco.conexiones_mqtt_del_equipo()) == presentaciones
    assert banco.equipo.estado()["mqtt"]["estado"] == "conectado"
    assert _impresos(banco, "pasarela-") == ["pasarela-1"]
    assert banco.reemplazos_mqtt_del_equipo() == []


def test_se_cae_el_broker_y_vuelve(banco, medir):
    presentaciones = len(banco.conexiones_mqtt_del_equipo())
    conexiones = len(banco.pasarela.eventos("sio_conexion"))

    # El broker de prueba guarda las sesiones una vez por segundo: si lo matan
    # antes, se olvida del equipo y de lo que le publiquen después.
    time.sleep(2.5)
    banco.broker.matar()
    medir("nota la caída de MQTT", _esperar(
        banco, "notar la caída del broker", lambda: _mqtt_caido(banco), AVISO_DE_CAIDA))

    time.sleep(6)
    estado = banco.equipo.estado()
    assert estado["mqtt"]["estado"] in ("esperando", "conectando")
    assert estado["mqtt"]["ultimo_error"]
    # Socket.IO no tiene nada que ver con que el broker esté caído.
    assert estado["sio_connected"] is True
    assert estado["fase"] == "conectado"

    banco.broker.levantar()
    # Publicado antes de que el equipo vuelva: lo guarda el broker, que
    # conserva la sesión del equipo entre reinicios.
    banco.publicar("broker-1", "broker-2")
    medir("vuelve MQTT", _esperar(
        banco, "reconectar con el broker", lambda: _mqtt_conectado(banco), RECUPERACION))

    estado = banco.equipo.estado()
    assert estado["mqtt"]["estado"] == "conectado"
    assert estado["mqtt"]["ultimo_error"] is None
    assert estado["mqtt"]["reconexiones"] >= 1
    assert len(banco.conexiones_mqtt_del_equipo()) == presentaciones + 1
    _esperar_impresos(banco, ["broker-1", "broker-2"])
    assert _impresos(banco, "broker-") == ["broker-1", "broker-2"]
    # Y el broker caído no hizo reciclar un Socket.IO que andaba.
    assert len(banco.pasarela.eventos("sio_conexion")) == conexiones
    assert banco.reemplazos_mqtt_del_equipo() == []


def test_socketio_se_corta_y_vuelve_sin_tocar_a_mqtt(banco, medir):
    presentaciones = len(banco.conexiones_mqtt_del_equipo())
    conexiones = len(banco.pasarela.eventos("sio_conexion"))
    reconexiones = banco.equipo.estado()["sio"]["reconexiones"]
    reconexiones_de_mqtt = banco.equipo.estado()["mqtt"]["reconexiones"]

    banco.proxy_sio.cortar()
    # El corte y la vuelta pueden entrar entre dos publicaciones del estado:
    # cuándo volvió lo dice la pasarela.
    medir("vuelve Socket.IO tras el corte", _esperar(
        banco, "volver a conectar Socket.IO",
        lambda: len(banco.pasarela.eventos("sio_conexion")) == conexiones + 1, RECUPERACION))
    _esperar(banco, "recibir start_rabbit por la conexión nueva",
             lambda: len(banco.pasarela.eventos("start_rabbit")) == conexiones + 1, 5)
    # El estado se publica al menos cada 5 s aunque no cambie de fase.
    _esperar(banco, "publicar la reconexión en el estado",
             lambda: _estado(banco).get("sio", {}).get("reconexiones", 0) == reconexiones + 1
             and _sio_conectado(banco), 8)
    banco.publicar("corte-1")
    _esperar_impresos(banco, ["corte-1"])
    # El broker no vio un segundo CONNECT: la conexión MQTT es la misma.
    assert len(banco.conexiones_mqtt_del_equipo()) == presentaciones
    assert banco.equipo.estado()["mqtt"]["reconexiones"] == reconexiones_de_mqtt
    assert _impresos(banco, "corte-") == ["corte-1"]
    assert banco.reemplazos_mqtt_del_equipo() == []


def test_la_red_queda_muda_sin_cerrar_nada(banco, medir):
    """El peor corte: los paquetes dejan de pasar y nadie avisa."""
    presentaciones = len(banco.conexiones_mqtt_del_equipo())
    # Recién usado, el keepalive de MQTT empieza a contar desde acá: es el
    # caso más lento de detectar.
    banco.publicar("mudo-1")
    _esperar_impresos(banco, ["mudo-1"])

    inicio = time.monotonic()
    banco.proxy_sio.agujero_negro()
    banco.proxy_mqtt.agujero_negro()
    # El broker todavía cree que el equipo está: se lo manda y no llega.
    banco.publicar("mudo-2")

    notado = {}

    def los_dos_notados():
        estado = _estado(banco)
        for clave in ("sio_connected", "mqtt_connected"):
            if clave not in notado and estado.get(clave) is False:
                notado[clave] = time.monotonic() - inicio
        return len(notado) == 2

    _esperar(banco, "notar el corte mudo en las dos conexiones", los_dos_notados, CORTE_MUDO)
    medir("nota el corte mudo de Socket.IO", notado["sio_connected"])
    medir("nota el corte mudo de MQTT", notado["mqtt_connected"])

    estado = banco.equipo.estado()
    assert estado["fase"] in ("reintentando", "conectando")
    assert estado["sio"]["ultimo_error"]
    assert estado["mqtt"]["estado"] in ("esperando", "conectando")
    assert estado["mqtt"]["ultimo_error"]

    # Y este llega cuando el broker ya lo dio por desconectado. Los dos tienen
    # que salir cuando vuelva, en orden.
    banco.publicar("mudo-3")
    time.sleep(2)
    assert _impresos(banco, "mudo-") == ["mudo-1"]

    vuelta = time.monotonic()
    banco.proxy_sio.normal()
    banco.proxy_mqtt.normal()
    vuelto = {}

    def los_dos_de_vuelta():
        estado = _estado(banco)
        for clave in ("sio_connected", "mqtt_connected"):
            if clave not in vuelto and estado.get(clave) is True:
                vuelto[clave] = time.monotonic() - vuelta
        return len(vuelto) == 2

    _esperar(banco, "reconectar cuando vuelve la red", los_dos_de_vuelta, RECUPERACION)
    medir("vuelve Socket.IO tras el corte mudo", vuelto["sio_connected"])
    medir("vuelve MQTT tras el corte mudo", vuelto["mqtt_connected"])

    _esperar_impresos(banco, ["mudo-2", "mudo-3"])
    time.sleep(1.5)
    assert _impresos(banco, "mudo-") == ["mudo-1", "mudo-2", "mudo-3"]
    assert len(banco.conexiones_mqtt_del_equipo()) == presentaciones + 1
    # El broker ya había dado por muerta la conexión vieja: la nueva no
    # reemplazó a nadie.
    assert banco.reemplazos_mqtt_del_equipo() == []


def test_matan_al_proceso_con_trabajos_en_vuelo(banco, medir):
    trabajos = [f"sigkill-{n:02d}" for n in range(1, 11)]
    banco.publicar(*trabajos)
    _esperar(banco, "que empiece a imprimir", lambda: len(_impresos(banco, "sigkill-")) >= 3, IMPRESION)

    banco.equipo.matar()
    time.sleep(0.5)
    antes_de_morir = _impresos(banco, "sigkill-")
    assert len(antes_de_morir) < len(trabajos), "el proceso murió sin nada en vuelo"
    # Con el equipo muerto siguen llegando trabajos al broker.
    tardios = ["sigkill-11", "sigkill-12"]
    banco.publicar(*tardios)

    inicio = time.monotonic()
    banco.equipo.levantar()
    medir("conectado tras reiniciar el proceso", _esperar(
        banco, "conectar después del reinicio", banco.equipo.conectado, ARRANQUE))
    _esperar_impresos(banco, trabajos + tardios, plazo=40)
    medir("todo impreso tras reiniciar el proceso", time.monotonic() - inicio)
    time.sleep(1.5)

    impresos = _impresos(banco, "sigkill-")
    sin_repetir = list(dict.fromkeys(impresos))
    # No se perdió ninguno y salieron en el orden en que se publicaron.
    assert sin_repetir == trabajos + tardios
    # El único que puede salir dos veces es el que estaba en la impresora
    # cuando mataron al proceso: no hay forma de saber si llegó a salir.
    repetidos = sorted({job for job in impresos if impresos.count(job) > 1})
    assert repetidos in ([], [antes_de_morir[-1]]), (
        f"salieron repetidos {repetidos}; al morir se estaba imprimiendo {antes_de_morir[-1]}")
    assert all(impresos.count(job) <= 2 for job in repetidos)
    assert banco.reemplazos_mqtt_del_equipo() == []


def test_se_apaga_en_orden_imprimiendo_y_le_siguen_llegando_trabajos(banco, medir):
    primeros = [f"apagado-{n}" for n in range(1, 6)]
    banco.publicar(*primeros)
    _esperar(banco, "que empiece a imprimir", lambda: len(_impresos(banco, "apagado-")) >= 2, IMPRESION)

    inicio = time.monotonic()
    banco.equipo.terminar()
    medir("apagado en orden (SIGTERM) a mitad de una impresión", time.monotonic() - inicio)
    # Un apagado en orden no deja un estado que diga "conectado".
    assert not os.path.exists(banco.equipo.ruta_del_estado)
    antes_de_apagarse = _impresos(banco, "apagado-")
    assert len(antes_de_apagarse) < len(primeros), "se apagó sin nada pendiente"

    # Con el equipo apagado siguen llegando trabajos al broker.
    tardios = ["apagado-6", "apagado-7", "apagado-8"]
    banco.publicar(*tardios)
    time.sleep(1)
    assert _impresos(banco, "apagado-") == antes_de_apagarse

    inicio = time.monotonic()
    banco.equipo.levantar()
    _esperar_impresos(banco, primeros + tardios, plazo=ARRANQUE + IMPRESION)
    medir("impreso lo que esperaba, desde el arranque", time.monotonic() - inicio)
    time.sleep(1.5)

    # A diferencia de un SIGKILL, acá no se repite ninguno: el apagado esperó
    # al que estaba en la impresora.
    assert _impresos(banco, "apagado-") == primeros + tardios
    assert banco.reemplazos_mqtt_del_equipo() == []
