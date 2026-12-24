# coding=utf-8
"""
Cómo el ServiceController mantiene vivas las conexiones.

- Reintenta Socket.IO para siempre, con la espera de `Reintentos` (crece hasta
  30 s, se puede adelantar). Antes eran 5 s fijos por fuera y la reconexión de
  la librería por dentro, sin nadie que pudiera apurarlas.
- Cuando el sistema avisa que volvió o cambió la red, no espera a ningún
  temporizador.
- Recicla Socket.IO solo cuando hace falta que el servidor mande de nuevo la
  configuración del broker, y espaciado. Antes cortaba un Socket.IO sano cada
  vez que MQTT llevaba 3 minutos caído, hasta 3 veces, y después se rendía.

Sin red: Socket.IO, MQTT, la red y la espera entre reintentos son dobles.
"""

import signal
import threading
import time

import pytest

pytest.importorskip("socketio")

from fiscalberry.common import monitor_de_red  # noqa: E402
from fiscalberry.common import service_controller as sc  # noqa: E402
from soporte_sio import ConfigFalso, SioFalso, esperar_hasta  # noqa: E402


class ReintentosFalsos:
    """Anota lo que le piden; la espera dura hasta que la suelten."""

    def __init__(self, espera_real=False):
        self.esperas = 0
        self.reinicios = 0
        self.adelantos = 0
        self.restante = None
        self.desde = []
        self._espera_real = espera_real
        self.soltar = threading.Event()

    def esperar(self, parar, desde=None):
        self.esperas += 1
        self.desde.append(desde)
        if not self._espera_real:
            return parar.is_set()
        self.restante = 12.34
        try:
            while not self.soltar.is_set():
                if parar.wait(0.01):
                    return True
            return False
        finally:
            self.restante = None
            self.soltar.clear()

    def segundos_restantes(self):
        return self.restante

    def reiniciar(self):
        self.reinicios += 1

    def adelantar(self):
        self.adelantos += 1
        self.soltar.set()


class MonitorFalso:
    def __init__(self):
        self.novedades = []
        self.red = None

    def novedad(self):
        return self.novedades.pop(0) if self.novedades else None

    def hay_red(self):
        return self.red


class RelojFalso:
    def __init__(self):
        self.ahora = 1000.0

    def __call__(self):
        return self.ahora

    def avanzar(self, segundos):
        self.ahora += segundos


@pytest.fixture
def controlador(monkeypatch):
    """ServiceController real con sus vecinos reemplazados por dobles."""
    monkeypatch.setattr(
        "fiscalberry.common.single_instance.acquire_single_instance_lock", lambda: True)
    monkeypatch.setattr(sc, "send_discover_in_thread",
                        lambda: threading.Thread(target=lambda: None))
    monkeypatch.setattr(sc, "write_status", lambda **k: None)
    monkeypatch.setattr(sc, "clear_status", lambda: None)
    for nombre in ("_start_updater", "_start_print_spooler", "_start_heartbeat",
                   "_stop_updater", "_stop_print_spooler"):
        monkeypatch.setattr(sc.ServiceController, nombre, lambda self: None)
    monkeypatch.setattr(sc.ServiceController, "PASO_SECONDS", 0.01)
    monkeypatch.setattr(sc.ServiceController, "_estado_cerrado", False)

    ctrl = object.__new__(sc.ServiceController)
    ctrl._estado_inicial()
    ctrl._update_confirmed = True
    ctrl.configberry = ConfigFalso(adoptado=True)
    ctrl.sio = SioFalso()
    ctrl._reintentos = ReintentosFalsos()
    ctrl._monitor = MonitorFalso()
    reloj = RelojFalso()
    ctrl._reloj = reloj
    ctrl._reciclado_sin_start_rabbit = sc._Dosificador(30, 300, reloj=reloj)
    ctrl._reciclado_por_credenciales = sc._Dosificador(30, 300, reloj=reloj)
    ctrl._revision_de_hilos = sc._Dosificador(10, 10, reloj=reloj)
    ctrl.reloj = reloj
    ctrl.hilos = []

    def arrancar():
        hilo = threading.Thread(target=ctrl.start, daemon=True)
        hilo.start()
        ctrl.hilos.append(hilo)
        return hilo

    ctrl.arrancar = arrancar
    yield ctrl
    ctrl._reintentos.soltar.set()
    ctrl._stop_services_only()
    for hilo in ctrl.hilos:
        hilo.join(timeout=3)


# --- reintentos ---------------------------------------------------------------


def test_reintenta_con_la_espera_de_reintentos_y_nunca_se_rinde(controlador):
    hilo = controlador.arrancar()

    assert esperar_hasta(lambda: controlador.sio.intentos >= 50), \
        "cincuenta fallos seguidos y tiene que seguir probando"
    assert hilo.is_alive(), "el servicio no termina solo por fallos de conexión"
    assert controlador._reintentos.esperas >= 49


def test_entre_un_intento_y_el_siguiente_hace_la_pausa(controlador):
    controlador._reintentos = ReintentosFalsos(espera_real=True)
    controlador.arrancar()

    assert esperar_hasta(lambda: controlador._reintentos.esperas == 1)
    assert controlador.sio.intentos == 1, "no reintenta hasta que termina la espera"

    controlador._reintentos.soltar.set()
    assert esperar_hasta(lambda: controlador.sio.intentos == 2)


def test_la_pausa_se_cuenta_desde_que_empezo_el_intento_que_no_conecto(controlador):
    """Un intento contra una red muda tarda en fallar: esa demora ya es espera."""
    controlador._reintentos = ReintentosFalsos(espera_real=True)
    controlador.sio.al_intentar = lambda sio: time.sleep(0.3)
    antes = time.monotonic()
    controlador.arrancar()

    assert esperar_hasta(lambda: controlador._reintentos.esperas == 1)
    despues = time.monotonic()
    desde = controlador._reintentos.desde[0]
    assert desde is not None
    assert antes <= desde <= despues - 0.25


def test_tras_una_conexion_que_anduvo_la_pausa_se_cuenta_desde_el_corte(controlador):
    controlador._reintentos = ReintentosFalsos(espera_real=True)
    controlador.sio.ultima_duracion = 12
    controlador.arrancar()

    assert esperar_hasta(lambda: controlador._reintentos.esperas == 1)
    assert controlador._reintentos.desde == [None]


def test_una_conexion_corta_no_reinicia_la_escala_de_esperas(controlador):
    controlador.sio.ultima_duracion = 59
    controlador.arrancar()

    assert esperar_hasta(lambda: controlador.sio.intentos >= 3)
    assert controlador._reintentos.reinicios == 0


def test_una_conexion_que_duro_un_minuto_reinicia_la_escala(controlador):
    controlador.sio.ultima_duracion = 60
    controlador.arrancar()

    assert esperar_hasta(lambda: controlador._reintentos.reinicios >= 1)


def test_detener_corta_la_espera_y_termina(controlador):
    controlador._reintentos = ReintentosFalsos(espera_real=True)
    hilo = controlador.arrancar()
    assert esperar_hasta(lambda: controlador._reintentos.esperas == 1)

    controlador._stop_services_only()
    hilo.join(timeout=3)

    assert not hilo.is_alive()
    assert not controlador.socketio_thread.is_alive()
    assert controlador.sio.stops == 1


def test_despues_de_detener_no_queda_un_intento_lanzado(controlador):
    controlador.sio.conectar_hasta_que_suelten()
    hilo = controlador.arrancar()
    assert esperar_hasta(lambda: controlador.sio.conectado)

    controlador._stop_services_only()
    hilo.join(timeout=3)
    intentos = controlador.sio.intentos

    assert not esperar_hasta(lambda: controlador.sio.intentos > intentos, segundos=0.2)


def test_se_puede_volver_a_arrancar_despues_de_detener(controlador):
    hilo = controlador.arrancar()
    assert esperar_hasta(lambda: controlador.sio.intentos >= 1)
    controlador._stop_services_only()
    hilo.join(timeout=3)
    intentos = controlador.sio.intentos

    controlador.arrancar()

    assert esperar_hasta(lambda: controlador.sio.intentos > intentos)


# --- los hilos ------------------------------------------------------------------


def test_revisa_cada_diez_segundos_que_sigan_los_hilos_de_mqtt_y_de_impresion(
        controlador, monkeypatch):
    impresion = []
    monkeypatch.setattr("fiscalberry.common.ComandosHandler.revivir_print_spooler",
                        lambda: impresion.append(True))
    mqtt = controlador.sio.rabbit_handler

    for _ in range(31):
        controlador._dar_una_vuelta()
        controlador.reloj.avanzar(1)

    assert mqtt.revisiones == len(impresion) == 4


@pytest.fixture
def vueltas(monkeypatch):
    avisos = []
    monkeypatch.setattr(sc.ServiceController, "_aviso_de_vuelta", None)
    sc.ServiceController.avisar_en_cada_vuelta(lambda: avisos.append(True))
    return avisos


def test_avisa_en_cada_vuelta_que_sigue_avanzando(controlador, vueltas):
    controlador.arrancar()

    assert esperar_hasta(lambda: len(vueltas) >= 5)


def test_sin_conexion_tambien_avanza(controlador, vueltas):
    """Reiniciar el proceso porque no hay red no arregla nada."""
    controlador.sio.rabbit_handler.conectado = False

    controlador._dar_una_vuelta()

    assert len(vueltas) == 1


# --- la red ---------------------------------------------------------------------


def test_cuando_vuelve_la_red_adelanta_los_dos_reintentos(controlador):
    controlador._monitor.novedades = [monitor_de_red.VOLVIO_LA_RED]

    controlador._atender_la_red()

    assert controlador._reintentos.adelantos == 1
    assert controlador.sio.rabbit_handler.adelantos == [monitor_de_red.VOLVIO_LA_RED]
    assert controlador.sio.reconectados == []
    assert controlador.sio.rabbit_handler.reconexiones == []


def test_cuando_cambia_la_red_recicla_las_dos_conexiones(controlador):
    controlador._monitor.novedades = [monitor_de_red.CAMBIO_DE_RED]

    controlador._atender_la_red()

    assert controlador.sio.reconectados == [monitor_de_red.CAMBIO_DE_RED]
    assert controlador.sio.rabbit_handler.reconexiones == [monitor_de_red.CAMBIO_DE_RED]
    assert controlador._reintentos.adelantos == 1


def test_cuando_se_queda_sin_red_cierra_las_dos_conexiones(controlador):
    """Los sockets de la red que se fue no sirven más. Si se los deja, el
    estado dice "conectado" sin red hasta que vence el ping, 45 s después."""
    controlador._monitor.red = True
    controlador._atender_la_red()
    assert controlador.sio.reconectados == []

    controlador._monitor.red = False
    for _ in range(5):
        controlador._atender_la_red()

    assert len(controlador.sio.reconectados) == 1, "una vez por corte, no una por vuelta"
    assert "sin red" in controlador.sio.reconectados[0]
    assert len(controlador.sio.rabbit_handler.reconexiones) == 1
    assert controlador._reintentos.adelantos == 0, "sin red no tiene sentido apurar el reintento"


def test_cada_vez_que_se_va_la_red_vuelve_a_cerrar(controlador):
    for red in (True, False, True, False):
        controlador._monitor.red = red
        controlador._atender_la_red()

    assert len(controlador.sio.reconectados) == 2


def test_si_el_sistema_no_informa_de_la_red_no_cierra_nada(controlador):
    controlador._monitor.red = None
    for _ in range(5):
        controlador._atender_la_red()

    assert controlador.sio.reconectados == []
    assert controlador.sio.rabbit_handler.reconexiones == []


def test_sin_novedad_de_red_no_toca_nada(controlador):
    for _ in range(5):
        controlador._atender_la_red()

    assert controlador._reintentos.adelantos == 0
    assert controlador.sio.reconectados == []
    assert controlador.sio.rabbit_handler.adelantos == []
    assert controlador.sio.rabbit_handler.reconexiones == []


def test_el_bucle_consulta_la_red_y_actua_una_vez_por_novedad(controlador):
    controlador.sio.conectar_hasta_que_suelten()
    controlador.arrancar()
    assert esperar_hasta(lambda: controlador.sio.conectado)

    controlador._monitor.novedades.append(monitor_de_red.CAMBIO_DE_RED)

    assert esperar_hasta(lambda: controlador.sio.reconectados)
    assert not esperar_hasta(lambda: len(controlador.sio.reconectados) > 1, segundos=0.2)


# --- pedirle de nuevo al servidor la configuración del broker -------------------


def test_credenciales_rechazadas_recicla_socketio_para_pedir_nuevas(controlador):
    controlador.sio.conectado = True
    controlador.sio.rabbit_handler.necesita = True

    controlador._vigilar_la_config_del_broker()

    assert len(controlador.sio.reconectados) == 1
    assert "credenciales" in controlador.sio.reconectados[0]


def test_el_reciclado_por_credenciales_se_espacia_y_no_se_rinde(controlador):
    controlador.sio.conectado = True
    controlador.sio.rabbit_handler.necesita = True
    momentos = []

    for segundo in range(3600):
        antes = len(controlador.sio.reconectados)
        controlador._vigilar_la_config_del_broker()
        if len(controlador.sio.reconectados) > antes:
            momentos.append(segundo)
        controlador.reloj.avanzar(1)

    separaciones = [b - a for a, b in zip(momentos, momentos[1:])]
    assert separaciones[:4] == [30, 60, 120, 240]
    assert set(separaciones[4:]) == {300}, "con tope: nunca deja de pedirlas"
    assert momentos[-1] > 3300


def test_credenciales_rechazadas_sin_socketio_no_recicla_nada(controlador):
    controlador.sio.conectado = False
    controlador.sio.rabbit_handler.necesita = True

    controlador._vigilar_la_config_del_broker()

    assert controlador.sio.reconectados == []


def test_cuando_mqtt_conecta_el_espaciado_vuelve_a_empezar(controlador):
    controlador.sio.conectado = True
    mqtt = controlador.sio.rabbit_handler
    mqtt.necesita = True
    for _ in range(200):
        controlador._vigilar_la_config_del_broker()
        controlador.reloj.avanzar(1)
    assert len(controlador.sio.reconectados) == 3   # a los 0, 30 y 90 s

    mqtt.necesita, mqtt.conectado = False, True
    controlador._vigilar_la_config_del_broker()
    controlador.reloj.avanzar(100)
    mqtt.necesita, mqtt.conectado = True, False
    controlador._vigilar_la_config_del_broker()
    controlador.reloj.avanzar(30)
    controlador._vigilar_la_config_del_broker()

    assert len(controlador.sio.reconectados) == 5, "30 s entre los dos, no 240"


def test_conectado_sin_start_rabbit_recicla_a_los_30_segundos(controlador):
    controlador.sio.conectado = True

    controlador.sio.esperando_start_rabbit = 29
    controlador._vigilar_la_config_del_broker()
    assert controlador.sio.reconectados == []

    controlador.sio.esperando_start_rabbit = 30
    controlador._vigilar_la_config_del_broker()
    assert len(controlador.sio.reconectados) == 1


def test_con_mqtt_conectado_no_recicla_aunque_no_llegue_start_rabbit(controlador):
    """El servidor no mandó la configuración por esta conexión, pero MQTT anda
    con la que ya tenía: no falta nada, y reciclar cortaría el canal de
    comandos cada pocos minutos para siempre."""
    controlador.sio.conectado = True
    controlador.sio.rabbit_handler.conectado = True
    controlador.sio.esperando_start_rabbit = 31

    for _ in range(3600):
        controlador._vigilar_la_config_del_broker()
        controlador.sio.esperando_start_rabbit += 1
        controlador.reloj.avanzar(1)

    assert controlador.sio.reconectados == []


def test_si_mqtt_se_cae_los_30_segundos_se_cuentan_desde_la_caida(controlador):
    """Un corte de MQTT de un par de segundos no puede costar además el canal
    de comandos: MQTT vuelve solo con la configuración que ya tiene."""
    controlador.sio.conectado = True
    controlador.sio.rabbit_handler.conectado = True
    controlador.sio.esperando_start_rabbit = 500
    controlador._vigilar_la_config_del_broker()

    controlador.sio.rabbit_handler.conectado = False
    controlador.reloj.avanzar(1)
    controlador._vigilar_la_config_del_broker()
    controlador.reloj.avanzar(28)
    controlador._vigilar_la_config_del_broker()
    assert controlador.sio.reconectados == []

    controlador.reloj.avanzar(1)
    controlador._vigilar_la_config_del_broker()
    assert len(controlador.sio.reconectados) == 1


def test_el_reciclado_sin_start_rabbit_tambien_se_espacia(controlador):
    controlador.sio.conectado = True
    controlador.sio.esperando_start_rabbit = 45

    for _ in range(100):
        controlador._vigilar_la_config_del_broker()
        controlador.reloj.avanzar(1)

    assert len(controlador.sio.reconectados) == 3   # a los 0, 30 y 90 s


def test_con_start_rabbit_recibido_no_recicla(controlador):
    controlador.sio.conectado = True
    controlador.sio.esperando_start_rabbit = None

    for _ in range(100):
        controlador._vigilar_la_config_del_broker()
        controlador.reloj.avanzar(1)

    assert controlador.sio.reconectados == []


def test_un_equipo_sin_vincular_no_espera_start_rabbit(controlador):
    controlador.configberry.adoptado = False
    controlador.sio.conectado = True
    controlador.sio.esperando_start_rabbit = 500

    for _ in range(100):
        controlador._vigilar_la_config_del_broker()
        controlador.reloj.avanzar(1)

    assert controlador.sio.reconectados == []


@pytest.mark.parametrize("minutos_sin_vincular", [0, 2, 20])
def test_al_vincularlo_los_30_segundos_se_cuentan_desde_ahi(controlador, minutos_sin_vincular):
    """El tiempo que pasó conectado sin vincular no cuenta: ni para reciclar
    en el mismo segundo en que lo vinculan (el `start_rabbit` está viniendo),
    ni para estirar la espera a minutos."""
    controlador.configberry.adoptado = False
    controlador.sio.conectado = True
    controlador.sio.esperando_start_rabbit = 0
    for _ in range(minutos_sin_vincular * 60 + 1):
        controlador._vigilar_la_config_del_broker()
        controlador.sio.esperando_start_rabbit += 1
        controlador.reloj.avanzar(1)

    controlador.configberry.adoptado = True
    reciclo_a_los = None
    for segundo in range(400):
        controlador._vigilar_la_config_del_broker()
        if controlador.sio.reconectados:
            reciclo_a_los = segundo
            break
        controlador.sio.esperando_start_rabbit += 1
        controlador.reloj.avanzar(1)

    assert reciclo_a_los is not None
    assert 29 <= reciclo_a_los <= 31


def test_mqtt_caido_con_credenciales_buenas_no_toca_socketio(controlador):
    """El broker reiniciando o inalcanzable no se arregla reciclando Socket.IO:
    MQTT reintenta solo con las credenciales que ya tiene."""
    controlador.sio.conectado = True
    controlador.sio.rabbit_handler.conectado = False

    for _ in range(3600):
        controlador._vigilar_la_config_del_broker()
        controlador.reloj.avanzar(1)

    assert controlador.sio.reconectados == []


# --- dosificador ------------------------------------------------------------------


def test_dosificador_nunca_deja_pasar_dos_seguidas():
    reloj = RelojFalso()
    d = sc._Dosificador(30, 300, reloj=reloj)

    assert d.permite() is True
    d.reiniciar()
    assert d.permite() is False, "reiniciar no habilita una ráfaga"
    reloj.avanzar(29)
    assert d.permite() is False
    reloj.avanzar(1)
    assert d.permite() is True


# --- reinicio pedido ----------------------------------------------------------------


def test_solicitar_reinicio_detiene_y_deja_el_pedido_para_quien_corre_el_servicio(controlador):
    hilo = controlador.arrancar()
    assert esperar_hasta(lambda: controlador.sio.intentos >= 1)
    assert controlador.consumir_reinicio_solicitado() is False

    controlador.solicitar_reinicio("comando remoto")
    hilo.join(timeout=3)

    assert not hilo.is_alive(), "start() retorna para que lo vuelvan a llamar"
    assert controlador.sio.stops == 1
    assert controlador.consumir_reinicio_solicitado() is True
    assert controlador.consumir_reinicio_solicitado() is False, "se consume una sola vez"


def test_el_pedido_de_reinicio_sobrevive_al_rearmado_del_controlador(controlador):
    controlador.solicitar_reinicio("comando remoto")

    otro = object.__new__(sc.ServiceController)

    assert otro.consumir_reinicio_solicitado() is True


# --- detener -----------------------------------------------------------------------------


@pytest.mark.parametrize("detener", ["stop", "stop_for_gui", "_stop_services_only"])
def test_todas_las_formas_de_detener_frenan_el_spooler_antes_de_cortar_el_bucle(
        controlador, monkeypatch, detener):
    """Con el bucle cortado se deja de publicar el estado (y, en la CLI, el
    proceso termina) mientras el spooler todavía espera al trabajo en vuelo."""
    orden = []
    monkeypatch.setattr(sc.ServiceController, "_stop_print_spooler",
                        lambda self: orden.append(("spooler", self._stop_event.is_set())))
    monkeypatch.setattr(sc.ServiceController, "_is_gui_mode", lambda self: detener != "stop")

    if detener == "stop":
        with pytest.raises(SystemExit) as salida:
            controlador.stop()
        assert salida.value.code == 0
    else:
        assert getattr(controlador, detener)() is True

    assert orden == [("spooler", False)]
    assert controlador._stop_event.is_set()
    assert controlador.sio.stops == 1


def test_en_la_gui_stop_no_termina_el_proceso(controlador, monkeypatch):
    monkeypatch.setattr(sc.ServiceController, "_is_gui_mode", lambda self: True)

    assert controlador.stop() is True

    assert controlador.sio.stops == 1


# --- confirmación de la actualización ------------------------------------------------


def test_la_actualizacion_se_confirma_recien_con_socketio_conectado(controlador, monkeypatch):
    confirmaciones = []
    monkeypatch.setattr("fiscalberry.common.updater.service.on_services_ready",
                        lambda: confirmaciones.append(1))
    controlador._update_confirmed = False

    controlador._dar_una_vuelta()
    assert confirmaciones == []

    controlador.sio.conectado = True
    controlador._dar_una_vuelta()
    controlador._dar_una_vuelta()
    assert confirmaciones == [1]


# --- nada tumba el bucle ---------------------------------------------------------------


def test_un_fallo_en_una_vuelta_no_frena_las_demas(controlador, monkeypatch):
    def explota():
        raise RuntimeError("monitor roto")

    monkeypatch.setattr(controlador._monitor, "novedad", explota)
    controlador.sio.conectado = True
    controlador.sio.rabbit_handler.necesita = True

    controlador._dar_una_vuelta()

    assert len(controlador.sio.reconectados) == 1, "el resto de la vuelta se hizo igual"


# --- señales ---------------------------------------------------------------------------


def test_una_senal_detiene_desde_otro_hilo_y_termina_el_proceso(controlador, monkeypatch):
    """La señal interrumpe al hilo principal en cualquier punto, también con
    el lock del estado tomado: detener desde ahí mismo colgaría el proceso."""
    salidas = []
    monkeypatch.setattr(sc.os, "_exit", salidas.append)
    controlador.arrancar()
    assert esperar_hasta(lambda: controlador.sio.intentos >= 1)

    with controlador._estado_lock:
        controlador._signal_handler(signal.SIGTERM, None)
        controlador._signal_handler(signal.SIGTERM, None)

    assert esperar_hasta(lambda: salidas == [0])
    assert controlador.sio.stops == 1, "una segunda señal no repite la detención"
