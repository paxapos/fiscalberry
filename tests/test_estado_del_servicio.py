# coding=utf-8
"""
El estado que el servicio publica para la pantalla (service_status.json).

En Android la pantalla corre en otro proceso y solo sabe del servicio por ese
archivo. Antes se escribía únicamente mientras había un intento de Socket.IO
en curso: durante el registro inicial (hasta 35 s) y en las pausas entre
reintentos no había archivo, y "está arrancando" o "está reintentando" se veían
igual que "el servicio murió". Tampoco decía en qué andaba cada conexión.
"""

import json
import threading

import pytest

pytest.importorskip("socketio")

from fiscalberry.common import service_controller as sc  # noqa: E402
from fiscalberry.common import service_status  # noqa: E402
from soporte_sio import ConfigFalso, SioFalso, esperar_hasta  # noqa: E402
from test_servicio_conexiones import MonitorFalso, ReintentosFalsos  # noqa: E402


@pytest.fixture
def servicio(monkeypatch, tmp_path):
    """ServiceController real que publica en un archivo de prueba."""
    ruta = tmp_path / "service_status.json"
    monkeypatch.setattr(service_status, "_status_file_path", lambda: str(ruta))
    monkeypatch.setattr(
        "fiscalberry.common.single_instance.acquire_single_instance_lock", lambda: True)
    for nombre in ("_start_updater", "_start_print_spooler", "_start_heartbeat",
                   "_stop_updater", "_stop_print_spooler"):
        monkeypatch.setattr(sc.ServiceController, nombre, lambda self: None)
    monkeypatch.setattr(sc.ServiceController, "PASO_SECONDS", 0.01)
    monkeypatch.setattr(sc.ServiceController, "_proveedores_de_estado", {})
    monkeypatch.setattr(sc.ServiceController, "_estado_cerrado", False)

    ctrl = object.__new__(sc.ServiceController)
    ctrl._estado_inicial()
    ctrl._update_confirmed = True
    ctrl.configberry = ConfigFalso(adoptado=True)
    ctrl.sio = SioFalso()
    ctrl._reintentos = ReintentosFalsos(espera_real=True)
    ctrl._monitor = MonitorFalso()

    ctrl.discover_terminado = threading.Event()
    ctrl.discover_terminado.set()
    monkeypatch.setattr(
        sc, "send_discover_in_thread",
        lambda: threading.Thread(target=ctrl.discover_terminado.wait, args=(5,), daemon=True))

    publicados = []
    escribir = service_status.write_status

    def anotar_y_escribir(**kwargs):
        escribir(**kwargs)
        publicados.append(json.loads(ruta.read_text()))

    monkeypatch.setattr(sc, "write_status", anotar_y_escribir)
    ctrl.publicados = publicados
    ctrl.leer = service_status.read_status
    ctrl.ruta = ruta
    ctrl.hilos = []

    def arrancar():
        hilo = threading.Thread(target=ctrl.start, daemon=True)
        hilo.start()
        ctrl.hilos.append(hilo)
        return hilo

    ctrl.arrancar = arrancar
    yield ctrl
    ctrl.discover_terminado.set()
    ctrl._reintentos.soltar.set()
    ctrl._stop_services_only()
    for hilo in ctrl.hilos:
        hilo.join(timeout=3)


def _fases(servicio):
    return [p["fase"] for p in servicio.publicados]


def test_publica_desde_que_arranca_antes_de_cualquier_conexion(servicio):
    servicio.discover_terminado.clear()
    servicio.configberry.adoptado = False
    servicio.arrancar()

    assert esperar_hasta(lambda: servicio.publicados)
    primero = servicio.publicados[0]
    assert primero["fase"] == "iniciando"
    assert primero["sio_connected"] is False
    assert primero["mqtt_connected"] is False
    assert servicio.sio.intentos == 0


def test_mientras_registra_el_equipo_sigue_publicando(servicio, monkeypatch):
    monkeypatch.setattr(sc.ServiceController, "STATUS_WRITE_INTERVAL_SECONDS", 0.05)
    servicio.discover_terminado.clear()
    servicio.configberry.adoptado = False
    servicio.arrancar()

    assert esperar_hasta(lambda: _fases(servicio).count("registrando") >= 3), \
        "el archivo se renueva durante la espera del discover"
    assert servicio.sio.intentos == 0, "sin vincular, Socket.IO espera al discover"

    servicio.discover_terminado.set()
    assert esperar_hasta(lambda: servicio.sio.intentos >= 1)


def test_un_equipo_vinculado_no_espera_al_discover_para_conectar(servicio):
    servicio.discover_terminado.clear()
    servicio.configberry.adoptado = True
    servicio.arrancar()

    assert esperar_hasta(lambda: servicio.sio.intentos >= 1, segundos=1)
    assert "registrando" not in _fases(servicio)


def test_si_el_discover_cuelga_conecta_igual_al_vencer_el_plazo(servicio, monkeypatch):
    monkeypatch.setattr(sc.ServiceController, "DISCOVER_WAIT_TIMEOUT", 0.1)
    servicio.discover_terminado.clear()
    servicio.configberry.adoptado = False
    servicio.arrancar()

    assert esperar_hasta(lambda: servicio.sio.intentos >= 1, segundos=2)


def test_detener_durante_el_registro_no_espera_al_discover(servicio):
    servicio.discover_terminado.clear()
    servicio.configberry.adoptado = False
    hilo = servicio.arrancar()
    assert esperar_hasta(lambda: "registrando" in _fases(servicio))

    servicio._stop_event.set()
    hilo.join(timeout=1)

    assert not hilo.is_alive()
    assert servicio.sio.intentos == 0


def test_fases_conectando_conectado_y_reintentando(servicio):
    conectar, soltar = threading.Event(), threading.Event()

    def intento(sio):
        conectar.wait(timeout=5)
        sio.conectado, sio.transporte = True, "websocket"
        soltar.wait(timeout=5)
        sio.conectado, sio.transporte = False, None
        sio.ultimo_error = "se cortó la conexión: transport error"

    servicio.sio.al_intentar = intento
    servicio.arrancar()

    assert esperar_hasta(lambda: "conectando" in _fases(servicio))
    conectar.set()
    assert esperar_hasta(lambda: "conectado" in _fases(servicio))
    conectado = [p for p in servicio.publicados if p["fase"] == "conectado"][-1]
    assert conectado["sio_connected"] is True
    assert conectado["sio"]["transporte"] == "websocket"
    assert conectado["sio"]["proximo_intento_en"] is None

    soltar.set()
    assert esperar_hasta(lambda: "reintentando" in _fases(servicio))
    reintentando = [p for p in servicio.publicados if p["fase"] == "reintentando"][-1]
    assert reintentando["sio_connected"] is False
    assert reintentando["sio"]["proximo_intento_en"] == 12.3
    assert "transport error" in reintentando["sio"]["ultimo_error"]


def test_un_cambio_se_publica_sin_esperar_al_intervalo(servicio):
    servicio.sio.conectar_hasta_que_suelten()
    servicio.arrancar()

    assert esperar_hasta(lambda: "conectado" in _fases(servicio), segundos=1), \
        "el intervalo es de 5 s: la conexión se tiene que ver enseguida"
    servicio.sio.rabbit_handler.conectado = True
    assert esperar_hasta(lambda: servicio.publicados[-1]["mqtt_connected"] is True, segundos=1)


def test_durante_la_pausa_entre_reintentos_el_archivo_sigue_fresco(servicio, monkeypatch):
    monkeypatch.setattr(sc.ServiceController, "STATUS_WRITE_INTERVAL_SECONDS", 0.05)
    servicio.arrancar()

    assert esperar_hasta(lambda: _fases(servicio).count("reintentando") >= 3)
    assert servicio.sio.intentos == 1, "todo eso pasó sin ningún intento en curso"
    assert servicio.leer() is not None


def test_el_archivo_trae_todo_lo_que_necesita_la_pantalla(servicio):
    servicio.sio.conectar_hasta_que_suelten()
    servicio.sio.rabbit_handler.conectado = True
    servicio._monitor.red = True
    servicio.arrancar()
    assert esperar_hasta(lambda: "conectado" in _fases(servicio))

    estado = servicio.leer()

    assert estado["fase"] == "conectado"
    assert estado["sio_connected"] is True
    assert estado["mqtt_connected"] is True
    assert estado["sio"] == {
        "conectado": True,
        "desde": 1700000000.0,
        "transporte": "websocket",
        "reconexiones": 0,
        "ultimo_error": None,
        "proximo_intento_en": None,
    }
    assert estado["mqtt"] == servicio.sio.rabbit_handler.estado()
    assert estado["red"] is True
    assert isinstance(estado["ts"], float) and isinstance(estado["pid"], int)
    # Lo que ya traía, sigue estando.
    assert estado["printer_problems"] == []
    assert estado["pending_jobs"] == 0


def test_mqtt_conectado_es_lo_que_dice_el_manejador_de_mqtt(servicio):
    servicio.sio.rabbit_handler.conectado = False
    assert servicio.estado()["mqtt_connected"] is False

    servicio.sio.rabbit_handler.conectado = True
    assert servicio.estado()["mqtt_connected"] is True


def test_si_mqtt_no_puede_informar_su_estado_el_resto_se_publica(servicio):
    def explota():
        raise RuntimeError("roto")

    servicio.sio.rabbit_handler.estado = explota

    estado = servicio.estado()

    assert estado["mqtt"] is None
    assert estado["mqtt_connected"] is False
    assert estado["fase"] == "iniciando"


def test_lo_que_se_agrega_al_estado_viaja_en_cada_publicacion(servicio):
    salud = {"sin_restriccion_de_bateria": True, "notificaciones": None}
    servicio.agregar_al_estado("salud", lambda: salud)
    servicio.arrancar()

    assert esperar_hasta(lambda: servicio.publicados)
    assert all(p["salud"] == salud for p in servicio.publicados)


def test_lo_que_se_agrega_al_estado_sobrevive_al_rearmado_del_controlador(servicio):
    """El servicio de Android rearma el controlador en cada reinicio de los
    servicios: quien registró su dato una vez no tiene que volver a hacerlo."""
    servicio.agregar_al_estado("salud", lambda: {"notificaciones": True})

    rearmado = object.__new__(sc.ServiceController)
    rearmado._estado_inicial()

    assert rearmado._datos_agregados()["salud"] == {"notificaciones": True}


def test_un_proveedor_que_falla_no_deja_a_la_pantalla_sin_estado(servicio):
    def explota():
        raise RuntimeError("sin permiso")

    servicio.agregar_al_estado("roto", explota)
    servicio.agregar_al_estado("no_es_json", lambda: object())
    servicio.agregar_al_estado("anda", lambda: 7)
    servicio.arrancar()

    assert esperar_hasta(lambda: servicio.publicados)
    publicado = servicio.publicados[0]
    assert publicado["anda"] == 7
    assert "roto" not in publicado and "no_es_json" not in publicado
    assert publicado["fase"] == "iniciando"


def test_un_proveedor_no_puede_pisar_el_estado_de_las_conexiones(servicio):
    servicio.agregar_al_estado("fase", lambda: "inventada")
    servicio.agregar_al_estado("sio", lambda: None)

    servicio._publicar_estado()

    assert servicio.publicados[-1]["fase"] == "iniciando"
    assert servicio.publicados[-1]["sio"]["conectado"] is False


def test_al_detener_lo_ultimo_que_queda_es_el_archivo_borrado(servicio, monkeypatch):
    monkeypatch.setattr(sc.ServiceController, "STATUS_WRITE_INTERVAL_SECONDS", 0)
    hilo = servicio.arrancar()
    assert esperar_hasta(lambda: len(servicio.publicados) > 5)

    servicio._stop_services_only()
    hilo.join(timeout=3)

    assert not servicio.ruta.exists()
    cuantos = len(servicio.publicados)
    assert not esperar_hasta(lambda: len(servicio.publicados) > cuantos, segundos=0.2)


# --- entre una corrida de los servicios y la siguiente ---------------------------------
#
# El servicio de Android corre start() en un bucle. Cuando start() terminaba
# (un error, un reinicio pedido) el archivo se borraba y nadie publicaba hasta
# la corrida siguiente, que puede tardar 30 s o no llegar nunca: la pantalla
# decía "El servicio de impresión no está corriendo" y le pedía a Android un
# servicio que seguía vivo.


def test_detener_para_reiniciar_deja_el_archivo_de_estado(servicio, monkeypatch):
    monkeypatch.setattr(sc.ServiceController, "STATUS_WRITE_INTERVAL_SECONDS", 0)
    hilo = servicio.arrancar()
    assert esperar_hasta(lambda: len(servicio.publicados) > 2)

    servicio.detener_para_reiniciar()
    hilo.join(timeout=3)

    assert not hilo.is_alive(), "start() retorna igual"
    assert servicio.sio.stops == 1
    assert servicio.leer() is not None, "la pantalla no tiene que ver un servicio caído"
    cuantos = len(servicio.publicados)
    assert not esperar_hasta(lambda: len(servicio.publicados) > cuantos, segundos=0.2), \
        "la corrida que terminó no publica más"


def test_un_reinicio_pedido_no_borra_el_archivo_de_estado(servicio):
    hilo = servicio.arrancar()
    assert esperar_hasta(lambda: servicio.publicados)

    servicio.solicitar_reinicio("comando remoto restart")
    hilo.join(timeout=3)

    assert servicio.ruta.exists()
    assert servicio.consumir_reinicio_solicitado() is True


def test_la_espera_para_volver_a_arrancar_se_publica_como_un_reintento(servicio):
    sc.ServiceController.publicar_espera(
        "los servicios se detuvieron: RuntimeError('sio_host no configurado')", 17.26,
        desde=1700000000.0)

    estado = servicio.leer()
    assert estado["fase"] == "reintentando"
    assert estado["sio_connected"] is False and estado["mqtt_connected"] is False
    assert estado["sio"] == {
        "conectado": False,
        "desde": 1700000000.0,
        "transporte": None,
        "reconexiones": 0,
        "ultimo_error": "los servicios se detuvieron: RuntimeError('sio_host no configurado')",
        "proximo_intento_en": 17.3,
    }
    assert estado["mqtt"] == {
        "estado": "detenido",
        "desde": 1700000000.0,
        "ultimo_error": None,
        "proximo_intento_en": None,
        "reconexiones": 0,
        "ultimo_mensaje": None,
    }
    assert estado["red"] is None
    assert isinstance(estado["ts"], float) and isinstance(estado["pid"], int)
    assert estado["printer_problems"] == [] and estado["pending_jobs"] == 0


def test_una_espera_sin_plazo_conocido_dice_que_reintenta_sin_segundos(servicio):
    """Mientras los servicios se están deteniendo no se sabe cuánto falta."""
    from fiscalberry.ui import estado_en_pantalla

    sc.ServiceController.publicar_espera("reinicio de los servicios", None, desde=1.0)

    estado = servicio.leer()
    assert estado["fase"] == "reintentando"
    assert estado["sio"]["proximo_intento_en"] is None
    assert estado_en_pantalla.resumir(estado).detalle == "Reintentando…"


def test_con_el_proceso_terminando_nadie_vuelve_a_escribir_el_estado(servicio, monkeypatch):
    """El bucle del servicio ve terminar a start() antes de que el proceso
    muera: lo que escribiera ahí quedaba diciendo que el servicio vive."""
    salidas = []
    monkeypatch.setattr(sc.os, "_exit", salidas.append)
    servicio.arrancar()
    assert esperar_hasta(lambda: servicio.ruta.exists() and servicio.sio.intentos == 1)

    servicio._cerrar_por_senal()
    sc.ServiceController.publicar_espera("los servicios se detuvieron", 12, desde=1.0)
    otro = servicio.arrancar()          # y si el bucle llegara a rearmarlos, tampoco
    assert esperar_hasta(lambda: servicio.sio.intentos >= 2)

    assert salidas == [0]
    assert not servicio.ruta.exists()
    assert otro.is_alive()


def test_despues_de_detener_sin_terminar_el_proceso_se_vuelve_a_publicar(servicio):
    servicio.arrancar()
    assert esperar_hasta(lambda: servicio.ruta.exists())
    servicio.stop_for_gui()
    assert not servicio.ruta.exists()

    servicio.arrancar()

    assert esperar_hasta(lambda: servicio.ruta.exists())


def test_la_espera_publicada_lleva_lo_que_se_agrego_al_estado(servicio):
    servicio.agregar_al_estado("salud", lambda: {"notificaciones": False})

    sc.ServiceController.publicar_espera("los servicios se detuvieron", 3, desde=1.0)

    assert servicio.leer()["salud"] == {"notificaciones": False}


def test_lo_que_se_agrega_al_estado_no_necesita_un_controlador_armado(servicio):
    """Con el config.ini sin `sio_host` el controlador no se llega a armar, y
    la espera para volver a intentarlo se publica igual."""
    sc.ServiceController.agregar_al_estado("salud", lambda: {"notificaciones": True})

    sc.ServiceController.publicar_espera("los servicios se detuvieron", 3, desde=1.0)

    assert servicio.leer()["salud"] == {"notificaciones": True}


def test_con_la_espera_publicada_la_pantalla_dice_que_reintenta_y_no_que_no_hay_servicio(
        servicio):
    from fiscalberry.ui import estado_en_pantalla
    from fiscalberry.ui.servicio_de_impresion import ServicioAndroid

    pedidos = []
    pantalla = ServicioAndroid(lanzar=lambda: pedidos.append(1), leer=servicio.leer)

    sc.ServiceController.publicar_espera("los servicios se detuvieron", 12, desde=1.0)
    estado = pantalla.leer_estado()

    assert pantalla.revisar(estado, vinculado=True) is None, "el proceso del servicio vive"
    assert pedidos == [], "no hay nada que pedirle a Android"
    resumen = estado_en_pantalla.resumir(estado, ahora=estado["ts"])
    assert resumen.mensaje == "Sin conexión con el servidor"
    assert resumen.detalle == "Nuevo intento en 12 s."


def test_con_la_espera_publicada_la_notificacion_dice_lo_mismo_que_la_pantalla(servicio):
    from fiscalberry.android.app import service

    sc.ServiceController.publicar_espera("los servicios se detuvieron", 12, desde=1.0)

    assert service.aviso_para(servicio.leer(), [], 0) == ("Sin conexión, reintentando…", "")
