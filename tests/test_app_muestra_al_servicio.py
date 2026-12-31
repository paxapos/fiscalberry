# coding=utf-8
"""
La pantalla muestra lo que hace el servicio de impresión, y nada más.

En Android el servicio es otro proceso. La pantalla armaba su propio
controlador del servicio y, para esperar la vinculación, abría una conexión
Socket.IO con el mismo identificador que la del servicio: se pisaban entre sí
y el equipo "se desconectaba" cada tanto. Además había tres relojes leyendo el
estado, y la pantalla quedaba en verde con la cola de impresión caída.

Ahora hay un solo sondeo, que lee el estado una vez y lo muestra tal cual. En
Android la pantalla nunca arma nada del servicio: si el servicio no publica,
lo dice y le pide al sistema que lo inicie.

Acá se arma la app real (sus pantallas incluidas) con un servicio de mentira.
"""

import os
import subprocess
import sys
import threading
import time

import pytest

pytest.importorskip("kivy")

SANO = {"sin_restriccion_de_bateria": True, "segundo_plano_restringido": False,
        "notificaciones": True, "arranque_rechazado": None}


def _estado(sio=True, mqtt="conectado", **extra):
    estado = {
        "ts": time.time(), "pid": 1, "fase": "conectado" if sio else "conectando",
        "sio_connected": sio, "mqtt_connected": mqtt == "conectado",
        "sio": {"conectado": sio, "ultimo_error": None, "proximo_intento_en": None},
        "mqtt": {"estado": mqtt, "ultimo_error": None, "proximo_intento_en": None},
        "red": True, "printer_problems": {}, "pending_jobs": 0,
    }
    estado.update(extra)
    return estado


class ConfigFalso:
    def __init__(self, vinculado):
        self.vinculado = vinculado
        self.refrescos = 0
        self.listeners = []

    def is_comercio_adoptado(self):
        return self.vinculado

    def get(self, seccion, clave, fallback=""):
        if seccion == "Paxaprinter":
            return {"tenant": "pizzeria", "site_name": "La Pizzería"}.get(clave, "") \
                if self.vinculado else ""
        return {"uuid": "0123456789abcdef", "sio_host": "https://beta.paxapos.com"}.get(
            clave, fallback)

    def get_actual_config(self):
        return {}

    def refrescar(self):
        self.refrescos += 1
        return False

    def add_listener(self, listener):
        self.listeners.append(listener)


class ServicioFalso:
    def __init__(self, android):
        self.corre_en_este_proceso = not android
        self.estado = None
        self.falta = ("iniciando", None)
        self.lecturas = 0
        self.asegurados = 0
        self.inicios = 0
        self.reinicios = 0
        self.detenido_en = []
        # Un Event: detener no vuelve hasta que lo sueltan (un ticket en curso).
        self.detener_espera_a = None
        self.vinculado_visto = []

    def preparar(self):
        return True

    def leer_estado(self):
        self.lecturas += 1
        return self.estado

    def revisar(self, estado, vinculado):
        self.vinculado_visto.append(vinculado)
        return None if estado is not None else self.falta

    def corriendo(self):
        return self.estado is not None

    def asegurar(self):
        self.asegurados += 1

    def iniciar(self):
        self.inicios += 1

    def detener(self):
        self.detenido_en.append(threading.current_thread())
        if self.detener_espera_a is not None:
            self.detener_espera_a.wait(5)

    def reiniciar(self):
        self.reinicios += 1


class EscuchaFalsa:
    creadas = []

    def __init__(self):
        self.inicios = 0
        self.detenciones = 0
        EscuchaFalsa.creadas.append(self)

    def iniciar(self):
        self.inicios += 1

    def detener(self):
        self.detenciones += 1


def _pasar_el_tiempo(veces=3):
    from kivy.clock import Clock

    for _ in range(veces):
        Clock.tick()


@pytest.fixture
def armar(monkeypatch):
    """Arma la app real con un servicio y un config de mentira."""
    from kivy.app import App
    from kivy.clock import Clock
    from kivy.core.window import Window
    from kivy.lang import Builder, global_idmap

    from fiscalberry.common import escucha_de_adopcion
    from fiscalberry.ui import adopt_screen, fiscalberry_app, servicio_de_impresion

    kv = os.path.join(os.path.dirname(fiscalberry_app.__file__), "kv", "main.kv")
    apps = []

    def olvidar_app_anterior():
        object.__setattr__(global_idmap["app"], "_obj", None)

    monkeypatch.setattr(App, "_running_app", None)
    monkeypatch.setattr(escucha_de_adopcion, "EscuchaDeAdopcion", EscuchaFalsa)
    monkeypatch.setattr(EscuchaFalsa, "creadas", [])
    monkeypatch.setattr(fiscalberry_app.FiscalberryApp, "_setup_signal_handlers",
                        lambda self: None)
    # Entrar a la pantalla de vinculación no sale a registrar nada por la red.
    monkeypatch.setattr(adopt_screen.AdoptScreen, "_registrar_en_segundo_plano",
                        lambda self: None)

    def armar(android=True, vinculado=True, servicio=None):
        config = ConfigFalso(vinculado)
        servicio = servicio or ServicioFalso(android)
        monkeypatch.setattr(fiscalberry_app, "is_android", lambda: android)
        monkeypatch.setattr(fiscalberry_app, "Configberry", lambda: config)
        monkeypatch.setattr(adopt_screen.configberry, "is_comercio_adoptado",
                            config.is_comercio_adoptado)
        monkeypatch.setattr(servicio_de_impresion, "crear", lambda en_android: servicio)
        Builder.unload_file(kv)
        olvidar_app_anterior()
        app = fiscalberry_app.FiscalberryApp()
        app.root = app.build()
        apps.append(app)
        return app, servicio, config

    try:
        yield armar
    finally:
        for app in apps:
            app.on_stop()
            # Si el test terminó en los logs, o saliendo de ellos, la pantalla
            # seguiría escuchando el teclado de la ventana en los tests que siguen.
            app.root.get_screen("logs").on_leave()
            Window.unbind(on_request_close=app._on_window_close,
                          on_resize=app.refresh_system_insets)
            Clock.unschedule(app._sondear)
        # Lo que estas pantallas dejaron pendiente en el reloj se resuelve
        # acá, mientras `app` todavía es la de este test.
        _pasar_el_tiempo()
        Builder.unload_file(kv)
        olvidar_app_anterior()


@pytest.fixture
def salud_de_android(monkeypatch):
    """Lo que la pantalla le pregunta a Android sobre su salud, de mentira."""
    from fiscalberry.android import salud

    class Android:
        lectura = dict(SANO)
        lecturas_en = []
        permisos_sin_pedir = []
        consultas_de_permisos_en = []
        impresora_sin_bluetooth = ""
        dialogos_de_permisos = []
        ajustes = []
        se_abre = True
        # Un Event: abrir el ajuste no vuelve hasta que lo sueltan.
        abrir_espera_a = None

    def leer():
        Android.lecturas_en.append(threading.current_thread())
        return dict(Android.lectura)

    def abrir(problema):
        Android.ajustes.append((problema, threading.current_thread()))
        if Android.abrir_espera_a is not None:
            Android.abrir_espera_a.wait(5)
        return Android.se_abre

    monkeypatch.setattr(salud, "leer_salud", leer)
    monkeypatch.setattr(salud, "abrir_ajuste", abrir)
    return Android


@pytest.fixture
def android(salud_de_android, monkeypatch):
    """Lo mismo, y además los permisos."""
    from fiscalberry.ui import permisos_android

    Android = salud_de_android

    def sin_pedir():
        Android.consultas_de_permisos_en.append(threading.current_thread())
        return list(Android.permisos_sin_pedir)

    def pedir(al_contestar):
        Android.dialogos_de_permisos.append((al_contestar, threading.current_thread()))

    monkeypatch.setattr(permisos_android, "sin_pedir", sin_pedir)
    monkeypatch.setattr(permisos_android, "impresora_bluetooth_sin_permiso",
                        lambda: Android.impresora_sin_bluetooth)
    monkeypatch.setattr(permisos_android, "pedir", pedir)
    monkeypatch.setattr(permisos_android, "anotar",
                        lambda permisos: Android.permisos_sin_pedir.clear())
    return Android


def _esperar_el_hilo(nombre):
    for hilo in threading.enumerate():
        if hilo.name == nombre:
            hilo.join(timeout=5)


def _esperar_a_android(app):
    app._hilo_de_android.join(timeout=5)
    _pasar_el_tiempo()


def _esperar_la_escucha(app):
    """La escucha se carga en otro hilo y arranca en el de la pantalla."""
    if app._hilo_de_escucha is not None:
        app._hilo_de_escucha.join(timeout=5)
    _pasar_el_tiempo()


# ---------------------------------------------------------------------------
# El estado
# ---------------------------------------------------------------------------

def test_con_las_dos_conexiones_arriba_la_pantalla_esta_en_verde(armar):
    app, servicio, _ = armar()
    servicio.estado = _estado()

    app._sondear()

    assert app.status_level == "ok"
    assert (app.servidor_texto, app.servidor_nivel) == ("conectado", "ok")
    assert (app.impresion_texto, app.impresion_nivel) == ("conectada", "ok")


def test_con_la_cola_de_impresion_caida_no_queda_en_verde(armar):
    """Lo que pasaba: Socket.IO arriba, MQTT reintentando y un "OK" en pantalla."""
    app, servicio, _ = armar()
    servicio.estado = _estado(mqtt="esperando")
    servicio.estado["mqtt"]["proximo_intento_en"] = 40

    app._sondear()

    assert app.status_level == "warn"
    assert "impresión" in app.status_message
    assert app.impresion_texto == "reintenta en 40 s"
    assert app.impresion_nivel == "warn"
    assert app.servidor_nivel == "ok"


def test_si_el_servicio_no_publica_la_pantalla_lo_dice(armar):
    """Antes se veía el último estado conocido, o "conectando" para siempre."""
    from fiscalberry.ui import estado_en_pantalla

    app, servicio, _ = armar()
    servicio.estado = None
    servicio.falta = (estado_en_pantalla.CAIDO, 42)

    app._sondear()

    assert app.status_level == "error"
    assert "no está corriendo" in app.status_message
    assert "42 s" in app.status_detail


def test_cada_sondeo_lee_el_estado_una_sola_vez(armar):
    app, servicio, config = armar()
    servicio.estado = _estado()
    antes, refrescos = servicio.lecturas, config.refrescos

    app._sondear()

    assert servicio.lecturas == antes + 1
    assert config.refrescos == refrescos + 1, "para ver lo que escribió el servicio"


def test_hay_un_solo_reloj_leyendo_el_estado(armar, android):
    from kivy.clock import Clock

    from fiscalberry.ui import fiscalberry_app

    app, _, _ = armar()
    app.on_start()
    for _ in range(3):
        app.on_resume()
    _pasar_el_tiempo()

    relojes = [e for e in Clock.get_events() if e.get_callback() == app._sondear]
    assert len(relojes) == 1
    assert relojes[0].timeout == fiscalberry_app.SONDEO_SECONDS


def test_al_volver_al_frente_el_estado_se_lee_enseguida(armar, android):
    app, servicio, _ = armar()
    app.on_start()
    antes = servicio.lecturas

    app.on_resume()
    _pasar_el_tiempo(1)

    assert servicio.lecturas == antes + 1


def test_un_error_leyendo_el_estado_no_tumba_la_app(armar, caplog):
    app, servicio, _ = armar()

    def roto():
        raise OSError("disco lleno")

    servicio.leer_estado = roto

    with caplog.at_level("ERROR"):
        app._sondear()

    assert "disco lleno" in caplog.text


# ---------------------------------------------------------------------------
# En Android la pantalla no es el servicio
# ---------------------------------------------------------------------------

def test_en_android_la_pantalla_nunca_arma_nada_del_servicio(armar, android, monkeypatch):
    from fiscalberry.common import fiscalberry_sio, service_controller
    from fiscalberry.common.rabbitmq import process_handler
    from fiscalberry.ui import servicio_de_impresion

    armados = []
    for modulo, clase in ((service_controller, "ServiceController"),
                          (fiscalberry_sio, "FiscalberrySio"),
                          (process_handler, "RabbitMQProcessHandler")):
        monkeypatch.setattr(getattr(modulo, clase), "__init__",
                            lambda self, *a, _clase=clase, **kw: armados.append(_clase))
    pedidos = []
    servicio = servicio_de_impresion.ServicioAndroid(
        lanzar=lambda: pedidos.append(1), leer=lambda: None)

    app, _, config = armar(android=True, vinculado=True, servicio=servicio)
    app.on_start()
    app._sondear()
    app.on_resume()
    _pasar_el_tiempo()
    app.on_toggle_service()
    app.restart_service()
    _esperar_los_pedidos_a_android()
    app.on_stop()

    assert armados == []
    assert pedidos, "lo único que hace la pantalla es pedirle el servicio a Android"


def _esperar_los_pedidos_a_android():
    from fiscalberry.ui import servicio_de_impresion

    for hilo in threading.enumerate():
        if hilo.name == servicio_de_impresion.HILO_DEL_PEDIDO:
            hilo.join(timeout=5)


@pytest.fixture
def equipo(monkeypatch):
    """
    pyjnius buscando las clases como en un equipo real: las propias de la app
    solo aparecen en el hilo principal (ver soporte_jnius_android).
    """
    import types

    from soporte_jnius_android import Jnius

    pedidos = []

    class Actividad:
        def getPackageName(self):
            return "com.paxapos.fiscalberry"

    class ClaseDelServicio:
        def start(self, actividad, argumento):
            pedidos.append(threading.current_thread())

    jnius = Jnius({
        "org.kivy.android.PythonActivity": types.SimpleNamespace(mActivity=Actividad()),
        "com.paxapos.fiscalberry.ServiceFiscalberryservice": ClaseDelServicio(),
    }).instalar(monkeypatch)
    return types.SimpleNamespace(jnius=jnius, pedidos=pedidos)


def test_en_un_equipo_real_la_app_inicia_el_servicio(armar, android, equipo):
    """El pedido corre en otro hilo y llega a Android: al abrir la app y en
    cada vuelta al frente."""
    from fiscalberry.ui import servicio_de_impresion

    servicio = servicio_de_impresion.ServicioAndroid(leer=lambda: None)

    app, _, _ = armar(android=True, vinculado=True, servicio=servicio)
    _esperar_los_pedidos_a_android()
    assert len(equipo.pedidos) == 1, "al abrir la app"

    app.on_resume()
    _pasar_el_tiempo(1)
    _esperar_los_pedidos_a_android()
    assert len(equipo.pedidos) == 2, "al volver al frente"

    assert all(hilo is not threading.current_thread() for hilo in equipo.pedidos)
    assert equipo.jnius.buscadas_fuera_del_hilo_principal() == []


def test_en_un_equipo_real_vincular_con_la_app_tapada_inicia_el_servicio(
        armar, android, equipo):
    """El aviso llega en el hilo que escribió el config, con el de la pantalla
    detenido: el pedido tiene que estar preparado desde que arrancó la app."""
    from fiscalberry.ui import servicio_de_impresion

    servicio = servicio_de_impresion.ServicioAndroid(leer=lambda: None)
    app, _, config = armar(android=True, vinculado=False, servicio=servicio)
    assert equipo.pedidos == []

    config.vinculado = True
    hilo = threading.Thread(target=config.listeners[0], args=({},))
    hilo.start()
    hilo.join(timeout=5)
    _esperar_los_pedidos_a_android()

    assert len(equipo.pedidos) == 1
    assert equipo.jnius.buscadas_fuera_del_hilo_principal() == []


def test_en_android_cada_vuelta_al_frente_pide_el_servicio(armar, android):
    """Es el momento en que Android deja iniciarlo si lo había cerrado."""
    app, servicio, _ = armar(android=True, vinculado=True)
    antes = servicio.asegurados

    app.on_resume()
    _pasar_el_tiempo(1)

    assert servicio.asegurados == antes + 1


def test_en_android_sin_vincular_no_se_pide_el_servicio(armar, android):
    app, servicio, _ = armar(android=True, vinculado=False)

    app.on_start()
    app.on_resume()
    _pasar_el_tiempo(1)

    assert servicio.inicios == servicio.asegurados == 0
    assert servicio.vinculado_visto and not any(servicio.vinculado_visto)


def test_en_android_cerrar_la_app_no_toca_el_servicio(armar):
    app, servicio, _ = armar(android=True)

    app.on_stop()

    assert servicio.detenido_en == []


def _tocar(texto):
    """Toca ese botón en el cartel que está abierto y devuelve el cartel."""
    from kivy.core.window import Window
    from kivy.uix.button import Button
    from kivy.uix.popup import Popup

    cartel = next(w for w in Window.children if isinstance(w, Popup))
    boton = next(w for w in cartel.walk() if isinstance(w, Button) and w.text == texto)
    boton.dispatch("on_release")
    return cartel


def test_en_android_detener_pide_confirmacion(armar):
    """Un toque sin querer en la tablet de la cocina deja al local sin comandas."""
    app, servicio, _ = armar(android=True)
    servicio.estado = _estado()

    app.on_toggle_service()
    _tocar("Cancelar")
    assert servicio.detenido_en == [] and app.deteniendo_servicio is False

    app.on_toggle_service()
    _tocar("Detener")
    assert "Deteniendo" in app.status_message
    _esperar_el_hilo("servicio-detener")
    assert len(servicio.detenido_en) == 1


def test_en_android_iniciar_no_pide_confirmacion(armar):
    app, servicio, _ = armar(android=True)
    servicio.falta = ("detenido", None)
    app._sondear()
    assert app.status_message == "Servicio detenido"

    app.on_toggle_service()

    assert servicio.inicios == 1


def test_en_android_abrir_la_app_o_volver_no_es_pedir_que_se_inicie(armar):
    """Si lo detuvieron, mirar la pantalla no lo tiene que volver a iniciar."""
    app, servicio, _ = armar(android=True)

    app.on_resume()
    _pasar_el_tiempo(1)

    assert servicio.asegurados == 2
    assert servicio.inicios == 0


def test_en_android_al_desvincular_no_queda_detenido_a_pedido(armar):
    """El servicio se da cuenta solo. Si quedara detenido como si lo hubieran
    pedido, tras una actualización de la app no volvería."""
    app, servicio, config = armar(android=True)
    servicio.estado = _estado()

    config.vinculado = False
    app._on_config_change({})
    _pasar_el_tiempo()

    assert app.root.current == "adopt"
    assert servicio.detenido_en == []


def test_en_escritorio_detener_no_congela_la_ventana(armar):
    """Detener espera al ticket que se esté imprimiendo: va en otro hilo."""
    app, servicio, _ = armar(android=False)
    servicio.estado = _estado()

    app.on_stop_service()

    for _ in range(50):
        if servicio.detenido_en:
            break
        time.sleep(0.01)
    assert servicio.detenido_en and servicio.detenido_en[0] is not threading.current_thread()
    assert "Deteniendo" in app.status_message


def test_mientras_se_detiene_la_pantalla_lo_sigue_diciendo_y_no_acepta_otro_pedido(armar):
    """Con un ticket en curso, detener tarda. Antes el sondeo siguiente volvía
    a pintar "Listo para imprimir" con el botón en "Detener servicio", y un
    segundo toque lanzaba otra detención a la par."""
    app, servicio, _ = armar(android=False)
    servicio.estado = _estado()
    servicio.detener_espera_a = threading.Event()

    app.on_stop_service()
    app._sondear()

    assert "Deteniendo" in app.status_message
    assert app.status_level == "warn"
    assert app.deteniendo_servicio is True

    app.on_toggle_service()
    app.on_stop_service()
    servicio.estado, servicio.falta = None, ("detenido", None)
    servicio.detener_espera_a.set()
    _esperar_el_hilo("servicio-detener")
    _pasar_el_tiempo()

    assert len(servicio.detenido_en) == 1
    assert app.deteniendo_servicio is False
    assert app.status_message == "Servicio detenido"


def test_el_boton_no_se_puede_tocar_mientras_se_detiene(armar):
    from kivy.uix.button import Button

    app, servicio, _ = armar(android=False)
    servicio.estado = _estado()
    app._sondear()
    servicio.detener_espera_a = threading.Event()
    principal = app.root.get_screen("main")

    boton = next(w for w in principal.walk() if isinstance(w, Button)
                 and w.text == "Detener servicio")
    assert boton.disabled is False

    app.on_stop_service()
    assert (boton.text, boton.disabled) == ("Deteniendo…", True)

    servicio.detener_espera_a.set()
    _esperar_el_hilo("servicio-detener")
    _pasar_el_tiempo()
    assert boton.disabled is False


def test_en_escritorio_el_boton_inicia_y_detiene(armar):
    app, servicio, _ = armar(android=False)
    antes = servicio.inicios

    app.on_toggle_service()             # detenido -> iniciar
    assert servicio.inicios == antes + 1

    servicio.estado = _estado()
    app.on_toggle_service()             # corriendo -> detener
    for _ in range(50):
        if servicio.detenido_en:
            break
        time.sleep(0.01)
    assert servicio.detenido_en


def test_el_reinicio_pedido_desde_el_servidor_reinicia_el_servicio(armar):
    app, servicio, _ = armar(android=False)

    app.restart_service()

    assert servicio.reinicios == 1


# ---------------------------------------------------------------------------
# Vinculación
# ---------------------------------------------------------------------------

def test_sin_vincular_se_escucha_cuando_el_servidor_ya_conoce_el_equipo(armar):
    app, _, _ = armar(vinculado=False)
    vinculacion = app.root.get_screen("adopt")

    app._sondear()
    assert EscuchaFalsa.creadas == [], "antes del registro no se abre ninguna conexión"

    vinculacion.marcar_registrado(True)
    vinculacion.al_registrar()
    _esperar_la_escucha(app)

    assert len(EscuchaFalsa.creadas) == 1
    assert EscuchaFalsa.creadas[0].inicios == 1


def test_la_escucha_que_se_cayo_se_vuelve_a_pedir_en_cada_sondeo(armar):
    """`iniciar` no hace nada si ya escucha; si terminó, arranca de nuevo."""
    app, _, _ = armar(vinculado=False)
    app.root.get_screen("adopt").marcar_registrado(True)

    app._sondear()
    app._sondear()
    _esperar_la_escucha(app)
    app._sondear()

    assert len(EscuchaFalsa.creadas) == 1, "una sola escucha, no una por sondeo"
    assert EscuchaFalsa.creadas[0].inicios == 2


def test_si_se_vinculo_mientras_se_cargaba_la_escucha_no_se_abre_la_conexion(armar):
    app, _, config = armar(vinculado=False)
    app.root.get_screen("adopt").marcar_registrado(True)

    app._sondear()
    config.vinculado = True
    _esperar_la_escucha(app)

    assert [escucha.inicios for escucha in EscuchaFalsa.creadas] == [0]


def test_con_el_servicio_publicando_la_pantalla_no_abre_otra_conexion(armar):
    """Equipo desvinculado con el servicio vivo: el que escucha es el servicio.
    Dos conexiones con el mismo identificador se desconectan una a la otra."""
    app, servicio, _ = armar(android=True, vinculado=False)
    app.root.get_screen("adopt").marcar_registrado(True)
    servicio.estado = _estado(sio=True, mqtt="detenido")

    app._sondear()
    _esperar_la_escucha(app)

    assert EscuchaFalsa.creadas == []


def test_al_vincularse_se_pasa_a_la_principal_y_se_inicia_el_servicio(armar):
    app, servicio, config = armar(vinculado=False)
    app.root.get_screen("adopt").marcar_registrado(True)
    app._sondear()
    _esperar_la_escucha(app)
    assert app.root.current == "adopt"

    config.vinculado = True
    app._sondear()

    assert app.root.current == "main"
    assert servicio.inicios == 1
    assert EscuchaFalsa.creadas[0].detenciones >= 1, "el servicio conecta con el mismo uuid"
    assert app.siteName == "La Pizzería"


def test_vincularse_avisado_tres_veces_inicia_el_servicio_una_vez(armar):
    """Avisan la pantalla de vinculación, el cambio del config y el sondeo."""
    app, servicio, config = armar(vinculado=False)
    config.vinculado = True

    app.root.get_screen("adopt").manual_check_adoption()
    app._on_config_change({})
    app._sondear()
    _pasar_el_tiempo()

    assert servicio.inicios == 1
    assert app.root.current == "main"


def test_en_android_al_vincularse_con_la_app_tapada_se_pide_el_servicio_igual(armar):
    """La persona está en el navegador: el hilo de la pantalla está detenido."""
    app, servicio, config = armar(android=True, vinculado=False)
    config.vinculado = True

    hilo = threading.Thread(target=config.listeners[0], args=({},))
    hilo.start()
    hilo.join(timeout=5)

    assert servicio.inicios == 1, "sin esperar al reloj de Kivy"
    assert app.root.current == "adopt", "la pantalla cambia cuando vuelve a correr"
    _pasar_el_tiempo()
    assert app.root.current == "main"


def test_si_lo_vinculan_mientras_se_mira_el_registro_el_servicio_arranca_igual(armar):
    """Desde la pantalla de vinculación se entra al registro y la vinculación
    se completa en el navegador. Antes el equipo quedaba vinculado y sin
    imprimir hasta que alguien volvía atrás."""
    app, servicio, config = armar(android=False, vinculado=False)
    app.root.get_screen("logs").volver_a = "adopt"
    app.root.current = "logs"

    config.vinculado = True
    config.listeners[0]({})
    _pasar_el_tiempo()
    app._sondear()

    assert servicio.inicios == 1
    assert app.root.current == "logs", "nadie lo saca de lo que está mirando"

    app.root.get_screen("logs").volver()
    app._sondear()

    assert app.root.current == "main"


def test_un_cambio_del_config_con_el_equipo_ya_vinculado_no_vuelve_a_iniciar_nada(armar):
    """Guardar una impresora, o un cambio que manda el servidor: si alguien
    detuvo el servicio desde la pantalla, sigue detenido."""
    app, servicio, config = armar(android=False, vinculado=True)
    antes = servicio.inicios

    config.listeners[0]({})
    config.listeners[0]({})
    _pasar_el_tiempo()

    assert servicio.inicios == antes


def test_en_escritorio_al_desvincular_se_vuelve_a_vincular_y_se_detiene(armar):
    app, servicio, config = armar(android=False, vinculado=True)
    servicio.estado = _estado()
    assert app.root.current == "main"

    config.vinculado = False
    config.listeners[0]({})
    _pasar_el_tiempo()

    assert app.root.current == "adopt"
    for _ in range(50):
        if servicio.detenido_en:
            break
        time.sleep(0.01)
    assert servicio.detenido_en


# ---------------------------------------------------------------------------
# Android: permisos y avisos
# ---------------------------------------------------------------------------

def test_al_abrir_la_app_se_avisa_lo_que_puede_frenar_la_impresion(armar, android):
    android.lectura = {**SANO, "segundo_plano_restringido": True, "notificaciones": False}
    app, _, _ = armar(android=True)

    app.on_start()
    _esperar_a_android(app)

    assert "Batería" in app.salud_mensaje
    assert app.salud_boton == "Abrir ajustes"
    assert android.lecturas_en and android.lecturas_en[0] is not threading.current_thread()


def test_el_aviso_se_ve_en_la_pantalla_principal(armar, android):
    from kivy.uix.label import Label

    android.lectura = {**SANO, "segundo_plano_restringido": True}
    app, _, _ = armar(android=True)

    app.on_start()
    _esperar_a_android(app)

    principal = app.root.get_screen("main")
    textos = [w.text for w in principal.walk() if isinstance(w, Label)]
    assert app.salud_mensaje in textos
    assert principal.ids.aviso_de_salud.opacity == 1


def test_los_permisos_se_piden_al_abrir_y_no_en_cada_vuelta_al_frente(armar, android):
    android.permisos_sin_pedir = ["android.permission.BLUETOOTH_CONNECT"]
    app, _, _ = armar(android=True)

    app.on_start()
    _esperar_a_android(app)
    app.on_resume()
    _pasar_el_tiempo(1)
    _esperar_a_android(app)

    assert len(android.dialogos_de_permisos) == 1
    assert len(android.consultas_de_permisos_en) == 1
    assert len(android.lecturas_en) == 2, "la salud sí se relee en cada vuelta"


def test_los_permisos_que_faltan_se_averiguan_en_otro_hilo_y_el_dialogo_sale_del_de_la_pantalla(
        armar, android):
    """Averiguarlo son varias consultas a Android. El pedido, en cambio, tiene
    que salir del hilo de la pantalla: es el único desde el que Android lo
    atiende (ver el test con el equipo real, más abajo)."""
    android.permisos_sin_pedir = ["android.permission.BLUETOOTH_CONNECT"]
    app, _, _ = armar(android=True)

    app.on_start()
    _esperar_a_android(app)

    assert android.consultas_de_permisos_en[0] is not threading.current_thread()
    assert android.dialogos_de_permisos[0][1] is threading.current_thread()


def test_sin_permisos_por_pedir_no_se_abre_ningun_dialogo(armar, android):
    app, _, _ = armar(android=True)

    app.on_start()
    _esperar_a_android(app)

    assert android.dialogos_de_permisos == []


def test_cuando_contestan_el_dialogo_queda_anotado_y_se_relee_la_salud(armar, android):
    """Con las notificaciones recién permitidas, el aviso se va sin esperar a
    que la app salga y vuelva al frente."""
    android.permisos_sin_pedir = ["android.permission.POST_NOTIFICATIONS"]
    android.lectura = {**SANO, "notificaciones": False}
    app, _, _ = armar(android=True)
    app.on_start()
    _esperar_a_android(app)
    assert "notificaciones" in app.salud_mensaje.lower()
    assert android.permisos_sin_pedir, "todavía no contestaron"

    android.lectura = dict(SANO)
    al_contestar, _ = android.dialogos_de_permisos[0]
    al_contestar()
    _esperar_el_hilo("permisos-anotados")
    _esperar_a_android(app)

    assert android.permisos_sin_pedir == []
    assert app.salud_mensaje == ""


def test_una_impresora_bluetooth_sin_permiso_se_avisa_y_el_boton_lleva_a_los_ajustes(
        armar, android):
    android.impresora_sin_bluetooth = "Cocina"
    app, servicio, _ = armar(android=True)

    app.on_start()
    _esperar_a_android(app)

    assert "Bluetooth" in app.salud_mensaje and "«Cocina»" in app.salud_mensaje
    assert app.salud_boton == "Abrir ajustes"

    # La salud que publica el servicio no sabe de permisos: no saca el aviso.
    servicio.estado = _estado(salud=dict(SANO), ts=time.time() + 1)
    app._sondear()
    assert "Bluetooth" in app.salud_mensaje

    app.resolver_problema_de_salud()
    _esperar_el_hilo("salud-ajuste")
    assert [problema for problema, _ in android.ajustes] == ["segundo_plano"], \
        "los datos de la app, donde están sus permisos"

    android.impresora_sin_bluetooth = ""
    app.on_resume()
    _pasar_el_tiempo(1)
    _esperar_a_android(app)
    assert app.salud_mensaje == ""


def test_mientras_el_dialogo_de_permisos_esta_por_abrirse_no_se_avisa_del_bluetooth(
        armar, android):
    """Todavía no dijeron que no: el aviso aparece si lo rechazan."""
    android.impresora_sin_bluetooth = "Cocina"
    android.permisos_sin_pedir = ["android.permission.BLUETOOTH_CONNECT"]
    app, _, _ = armar(android=True)

    app.on_start()
    _esperar_a_android(app)
    assert app.salud_mensaje == ""

    al_contestar, _ = android.dialogos_de_permisos[0]
    al_contestar()
    _esperar_el_hilo("permisos-anotados")
    _esperar_a_android(app)
    assert "Bluetooth" in app.salud_mensaje


def test_en_un_equipo_real_el_dialogo_de_permisos_se_abre(
        armar, salud_de_android, equipo, monkeypatch, tmp_path):
    """
    Para recibir la respuesta, python-for-android arma un objeto de Java con
    clases propias de la app, y Android solo las encuentra en el hilo
    principal. Cuando el pedido salía de otro hilo fallaba en silencio en cada
    arranque: nunca se pedían las notificaciones ni el Bluetooth.
    """
    import json
    import sys

    from fiscalberry.android import permissions
    from fiscalberry.ui import permisos_android, servicio_de_impresion

    bluetooth = "android.permission.BLUETOOTH_CONNECT"
    avisos = "android.permission.POST_NOTIFICATIONS"
    otorgados = set()
    dialogos = []
    equipo.jnius.clases.update({
        "java.lang.reflect.Proxy": object(),
        "org.jnius.NativeInvocationHandler": object(),
        "org.kivy.android.PythonActivity$PermissionsCallback": object(),
    })

    class AvisoDeRespuesta(sys.modules["jnius"].PythonJavaClass):
        __javainterfaces__ = ["org/kivy/android/PythonActivity$PermissionsCallback"]

    def request_permissions(permisos, al_responder=None):
        """Como el de python-for-android: registra quién recibe la respuesta
        y le pasa el pedido a la pantalla de Android."""
        AvisoDeRespuesta()
        dialogos.append((list(permisos), al_responder, threading.current_thread()))

    monkeypatch.setattr(permissions, "ANDROID", True)
    monkeypatch.setattr(permissions, "ANDROID_API_LEVEL", 34)
    monkeypatch.setattr(permissions, "get_declared_permissions", lambda: [bluetooth, avisos])
    monkeypatch.setattr(permissions, "check_permission", lambda p: p in otorgados,
                        raising=False)
    monkeypatch.setattr(permissions, "request_permissions", request_permissions,
                        raising=False)
    marca = tmp_path / "permisos_pedidos.json"
    monkeypatch.setattr(permisos_android, "_ruta_de_la_marca", lambda: str(marca))

    servicio = servicio_de_impresion.ServicioAndroid(leer=lambda: None)
    app, _, _ = armar(android=True, servicio=servicio)
    app.on_start()
    _esperar_a_android(app)

    assert [(permisos, hilo) for permisos, _, hilo in dialogos] == [
        ([bluetooth, avisos], threading.current_thread())]
    assert equipo.jnius.buscadas_fuera_del_hilo_principal() == []
    assert not marca.exists(), "todavía no contestaron"

    # Android contesta en su propio hilo.
    otorgados.update([bluetooth, avisos])
    permisos, al_responder, _ = dialogos[0]
    hilo = threading.Thread(target=al_responder, args=(permisos, [True, True]))
    hilo.start()
    hilo.join(timeout=5)
    _pasar_el_tiempo()
    _esperar_el_hilo("permisos-anotados")

    assert json.loads(marca.read_text()) == sorted([bluetooth, avisos])


def test_los_ajustes_solo_se_abren_cuando_tocan_el_boton(armar, android):
    """Nada de pantallas del sistema encimadas al abrir la app."""
    android.lectura = {**SANO, "segundo_plano_restringido": True}
    app, _, _ = armar(android=True)

    app.on_start()
    _esperar_a_android(app)
    assert android.ajustes == []

    app.resolver_problema_de_salud()
    _esperar_a_android(app)

    assert [problema for problema, _ in android.ajustes] == ["segundo_plano"]
    assert android.ajustes[0][1] is not threading.current_thread()


def test_dos_toques_seguidos_en_el_aviso_abren_un_solo_ajuste(armar, android):
    """Con dos pedidos quedaban dos pantallas de ajustes una encima de la otra."""
    android.lectura = {**SANO, "segundo_plano_restringido": True}
    android.abrir_espera_a = threading.Event()
    app, _, _ = armar(android=True)
    app.on_start()
    _esperar_a_android(app)

    app.resolver_problema_de_salud()
    app.resolver_problema_de_salud()
    app.resolver_problema_de_salud()
    android.abrir_espera_a.set()
    _esperar_el_hilo("salud-ajuste")
    _pasar_el_tiempo()

    assert len(android.ajustes) == 1

    app.resolver_problema_de_salud()
    _esperar_el_hilo("salud-ajuste")
    assert len(android.ajustes) == 2, "terminado el primero, se puede volver a tocar"


def test_si_abrir_el_ajuste_falla_el_boton_no_queda_trabado(armar, android, monkeypatch):
    from fiscalberry.android import salud

    android.lectura = {**SANO, "notificaciones": False}
    app, _, _ = armar(android=True)
    app.on_start()
    _esperar_a_android(app)
    intentos = []

    def roto(problema):
        intentos.append(problema)
        raise RuntimeError("ActivityNotFoundException")

    monkeypatch.setattr(salud, "abrir_ajuste", roto)

    for _ in range(2):
        app.resolver_problema_de_salud()
        _esperar_el_hilo("salud-ajuste")
        _pasar_el_tiempo()

    assert len(intentos) == 2
    assert app.salud_mensaje.startswith("No se pudo abrir el ajuste")


def test_al_volver_de_los_ajustes_con_el_problema_resuelto_el_aviso_se_va(armar, android):
    android.lectura = {**SANO, "segundo_plano_restringido": True}
    app, _, _ = armar(android=True)
    app.on_start()
    _esperar_a_android(app)
    assert app.salud_mensaje

    android.lectura = dict(SANO)
    app.on_resume()
    _pasar_el_tiempo(1)
    _esperar_a_android(app)

    assert app.salud_mensaje == "" and app.salud_boton == ""


def test_si_el_ajuste_no_se_pudo_abrir_la_pantalla_dice_donde_buscarlo(armar, android):
    from fiscalberry.ui import salud_en_pantalla

    android.lectura = {**SANO, "notificaciones": False}
    android.se_abre = False
    app, _, _ = armar(android=True)
    app.on_start()
    _esperar_a_android(app)

    app.resolver_problema_de_salud()
    _esperar_a_android(app)

    assert app.salud_mensaje == salud_en_pantalla.NO_SE_PUDO_ABRIR
    assert app.salud_boton, "se puede volver a intentar"


def test_cuando_el_servicio_logra_arrancar_el_aviso_de_rechazo_se_va(armar, android):
    """El servicio borra el rechazo al arrancar y publica su salud: la
    pantalla no espera a la próxima vuelta al frente para sacar el aviso."""
    android.lectura = {**SANO, "arranque_rechazado": {"ts": 1.0, "origen": "vigia",
                                                    "motivo": "no permitido"}}
    app, servicio, _ = armar(android=True)
    app.on_start()
    _esperar_a_android(app)
    assert "frenó la impresión" in app.salud_mensaje

    servicio.estado = _estado(salud=dict(SANO), ts=time.time() - 60)
    app._sondear()
    assert app.salud_mensaje, "una salud publicada antes de la lectura no la pisa"

    servicio.estado = _estado(salud=dict(SANO), ts=time.time() + 1)
    app._sondear()
    assert app.salud_mensaje == ""


def test_en_escritorio_no_hay_avisos_de_android(armar, android):
    app, servicio, _ = armar(android=False)
    servicio.estado = _estado(salud={**SANO, "segundo_plano_restringido": True})

    app.refresh_system_insets()
    app._sondear()

    assert app.salud_mensaje == ""
    assert android.lecturas_en == []


# ---------------------------------------------------------------------------
# Lo que carga la pantalla en Android
# ---------------------------------------------------------------------------

def test_en_android_la_pantalla_no_carga_el_servicio_y_dibuja_a_30_cuadros(tmp_path):
    """Un proceso aparte, como el de la pantalla en un teléfono."""
    programa = (
        "import sys\n"
        "import fiscalberry.desktop.main\n"
        "assert 'kivy.clock' not in sys.modules, 'el tope de cuadros llegaría tarde'\n"
        "from fiscalberry.ui import fiscalberry_app\n"
        "from kivy.clock import Clock\n"
        "pesados = sorted(m for m in sys.modules if m.split('.')[0] in "
        "('socketio', 'engineio', 'paho', 'escpos') or m in ("
        "'fiscalberry.common.service_controller', 'fiscalberry.common.fiscalberry_sio', "
        "'fiscalberry.common.ComandosHandler', 'fiscalberry.common.escucha_de_adopcion'))\n"
        "print(Clock._max_fps, fiscalberry_app.FPS_EN_ANDROID, pesados)\n"
    )
    entorno = dict(os.environ, ANDROID_ARGUMENT=str(tmp_path), ANDROID_APP_PATH=str(tmp_path),
                   HOME=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path / "config"),
                   PYTHONPATH=os.path.join(os.path.dirname(__file__), "..", "src"),
                   KIVY_NO_ARGS="1", KIVY_NO_CONSOLELOG="1")

    salida = subprocess.run([sys.executable, "-c", programa], env=entorno,
                            capture_output=True, text=True, timeout=60)

    assert salida.returncode == 0, salida.stderr[-2000:]
    assert salida.stdout.strip().splitlines()[-1] == "30.0 30 []"


# --- el permiso de la impresora USB (Android) -----------------------------------------

@pytest.fixture
def permisos_usb(monkeypatch):
    """Los pedidos de permiso USB que hace la pantalla: el hilo de cada uno."""
    from fiscalberry.common import usb_android_printer

    pedidos = []
    monkeypatch.setattr(usb_android_printer, "pedir_permisos_pendientes",
                        lambda: pedidos.append(threading.current_thread()) or 0)
    return pedidos


def test_al_abrir_se_pide_el_permiso_de_la_impresora_usb_fuera_del_hilo_de_la_pantalla(
        armar, android, permisos_usb):
    app, _, _ = armar(android=True)

    app.on_start()
    _esperar_a_android(app)

    assert len(permisos_usb) == 1
    assert permisos_usb[0] is not threading.current_thread(), "son varias consultas a Android"


def test_el_permiso_usb_espera_a_que_contesten_los_permisos_de_la_app(
        armar, android, permisos_usb):
    """Dos carteles de Android a la vez quedan uno encima del otro."""
    android.permisos_sin_pedir = ["android.permission.POST_NOTIFICATIONS"]
    app, _, _ = armar(android=True)

    app.on_start()
    _esperar_a_android(app)
    assert permisos_usb == []

    al_contestar, _ = android.dialogos_de_permisos[0]
    al_contestar()
    _esperar_el_hilo("permisos-anotados")
    _esperar_a_android(app)
    assert len(permisos_usb) == 1


def test_en_escritorio_no_se_pide_ningun_permiso_usb(armar, permisos_usb):
    app, _, _ = armar(android=False)

    app.on_start()
    _pasar_el_tiempo()

    assert permisos_usb == []
