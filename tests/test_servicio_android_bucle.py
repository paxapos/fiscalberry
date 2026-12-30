# coding=utf-8
"""
El bucle del servicio de Android: mientras el equipo esté vinculado, los
servicios (Socket.IO, MQTT, spooler) se vuelven a armar cada vez que terminan.

Tres formas de terminar, tres tratos distintos:

- Pidieron reiniciarlos (el comando remoto `restart`): arrancan de nuevo
  enseguida. Antes el pedido se pagaba como un error, con su espera, y cada
  reinicio remoto la duplicaba.
- Un error: se espera lo que diga `Reintentos`, la misma regla de las
  conexiones (de 1 a 30 s). Antes la espera llegaba a 5 minutos.
- El equipo se desvinculó: el servicio suelta la CPU y el WiFi y se detiene.
  Antes seguía para siempre, con la notificación fija, sin nada que imprimir.

Mientras espera para volver a arrancarlos, el servicio sigue publicando su
estado: la pantalla corre en otro proceso y a uno que no publica lo da por
caído. Antes la espera (hasta 30 s, o para siempre si el arranque fallaba
siempre) se veía como "El servicio de impresión no está corriendo".
"""

import logging

import pytest

from fiscalberry.android.app import service


class _Config:
    def __init__(self):
        self.vinculado = True
        self.falla = None

    def is_comercio_adoptado(self):
        if self.falla:
            raise self.falla
        return self.vinculado


class _Salud:
    ultima = None

    def leer(self):
        return {}


class _Corte(BaseException):
    """Corta el "para siempre" del bucle cuando el libreto se termina."""


@pytest.fixture
def bucle(monkeypatch):
    """`libreto` dice cómo termina cada corrida de los servicios:
    'error', 'reinicio', 'solos' o 'desvinculan'."""
    equipo = type("Equipo", (), {})()
    equipo.config = _Config()
    equipo.libreto = []
    equipo.pasos = []
    equipo.proveedores = []
    equipo.avisos_de_vuelta = []
    equipo.latidos = 0
    equipo.error = RuntimeError("sio_host no configurado en config.ini")
    equipo.reloj = 1000.0
    equipo.duracion = 0          # lo que dura cada corrida de los servicios
    equipo.espera = 12.0         # lo que manda esperar `Reintentos` cada vez
    equipo.publicado = []        # (motivo, segundos que faltan) de cada espera publicada
    equipo.publicado_al_detener = []
    equipo.siestas = []
    equipo.al_correr = equipo.al_dormir = lambda: None

    class Controlador:
        STATUS_WRITE_INTERVAL_SECONDS = 5

        def __init__(self):
            if not equipo.libreto:
                raise _Corte()
            self.final = equipo.libreto.pop(0)
            equipo.pasos.append("armar")
            if self.final == "no arma":
                raise equipo.error

        @staticmethod
        def agregar_al_estado(clave, proveedor):
            equipo.proveedores.append((clave, proveedor, len(equipo.pasos)))

        @staticmethod
        def avisar_en_cada_vuelta(aviso):
            equipo.avisos_de_vuelta.append(aviso)

        @staticmethod
        def publicar_espera(motivo, segundos, desde):
            if segundos is None:
                equipo.publicado_al_detener.append(motivo)
            else:
                equipo.publicado.append((motivo, segundos))

        def start(self):
            equipo.pasos.append("servicios")
            equipo.reloj += equipo.duracion
            if self.final == "error":
                raise equipo.error
            if self.final == "desvinculan":
                equipo.config.vinculado = False
            equipo.al_correr()

        def detener_para_reiniciar(self):
            equipo.pasos.append("detener")

        def consumir_reinicio_solicitado(self):
            return self.final in ("reinicio", "desvinculan")

        @staticmethod
        def reset_singleton():
            equipo.pasos.append("limpiar")

    class Reintentos:
        def __init__(self):
            equipo.pasos.append("reintentos nuevos")

        def proxima_espera(self):
            equipo.pasos.append("espera")
            return equipo.espera

        def reiniciar(self):
            equipo.pasos.append("espera desde abajo")

    monkeypatch.setattr(service, "ServiceController", Controlador)
    monkeypatch.setattr(service, "Reintentos", Reintentos)
    monkeypatch.setattr(service, "service_controller", None)

    class Autocontrol:
        @staticmethod
        def latir():
            equipo.latidos += 1

    monkeypatch.setattr(service, "_autocontrol", Autocontrol)
    equipo.salud = _Salud()

    def dormir(segundos):
        equipo.siestas.append(segundos)
        equipo.reloj += segundos
        equipo.al_dormir()

    equipo.tiempo = {"reloj": lambda: equipo.reloj, "dormir": dormir}

    def correr():
        try:
            service.mantener_servicios(service.Vinculacion(lambda: equipo.config), equipo.salud,
                                       **equipo.tiempo)
        except _Corte:
            return "seguía"
        return "terminó"

    equipo.correr = correr
    return equipo


def test_un_reinicio_pedido_arranca_de_nuevo_sin_esperar(bucle):
    bucle.libreto = ["reinicio", "reinicio"]

    assert bucle.correr() == "seguía"

    assert "espera" not in bucle.pasos
    assert bucle.pasos.count("servicios") == 2


def test_un_error_espera_lo_que_digan_los_reintentos(bucle):
    bucle.libreto = ["error", "error", "error"]

    bucle.correr()

    assert bucle.pasos.count("espera") == 3
    assert bucle.pasos.count("reintentos nuevos") == 1, "la misma escala para todo el bucle"


def test_la_espera_va_despues_de_detener_y_antes_de_volver_a_armar(bucle):
    bucle.libreto = ["error", "error"]

    bucle.correr()

    assert bucle.pasos[:11] == ["reintentos nuevos",
                                "armar", "servicios", "detener", "limpiar", "espera",
                                "armar", "servicios", "detener", "limpiar", "espera"]


def test_ningun_error_lo_hace_salir(bucle):
    """Un servicio que termina deja la notificación a la vista y nada
    imprimiendo detrás."""
    bucle.libreto = ["error"] * 40

    assert bucle.correr() == "seguía"

    assert bucle.pasos.count("servicios") == 40


def test_si_el_controlador_ni_siquiera_se_puede_armar_tambien_reintenta(bucle):
    bucle.libreto = ["no arma", "no arma", "error"]

    assert bucle.correr() == "seguía"

    assert bucle.pasos.count("espera") == 3
    assert bucle.pasos[1:4] == ["armar", "limpiar", "espera"]


def test_si_los_servicios_terminan_solos_se_trata_como_un_error(bucle):
    bucle.libreto = ["solos", "solos"]

    assert bucle.correr() == "seguía"

    assert bucle.pasos.count("espera") == 2


def test_siempre_se_frenan_los_hilos_antes_de_limpiar_para_la_proxima(bucle):
    """Al revés quedan dos consumers MQTT con el mismo client id."""
    bucle.libreto = ["error", "reinicio", "solos"]

    bucle.correr()

    detenciones = [i for i, paso in enumerate(bucle.pasos) if paso == "detener"]
    assert len(detenciones) == 3
    assert all(bucle.pasos[i + 1] == "limpiar" for i in detenciones)


def test_despues_de_una_corrida_larga_la_espera_vuelve_a_empezar_de_abajo(bucle, monkeypatch):
    monkeypatch.setattr(service, "CORRIDA_ESTABLE_SEGUNDOS", 0)
    bucle.libreto = ["error"]

    bucle.correr()

    assert bucle.pasos.index("espera desde abajo") < bucle.pasos.index("espera")


def test_una_corrida_que_fallo_enseguida_no_baja_la_espera(bucle):
    bucle.libreto = ["error", "error"]

    bucle.correr()

    assert "espera desde abajo" not in bucle.pasos


def test_cuando_el_equipo_se_desvincula_el_bucle_termina(bucle):
    bucle.libreto = ["desvinculan", "error"]

    assert bucle.correr() == "terminó"

    assert bucle.pasos.count("servicios") == 1
    assert "espera" not in bucle.pasos


@pytest.fixture
def parada(monkeypatch):
    """El pedido de la pantalla para que el servicio se detenga."""
    class Parada:
        pedida = False

        def pedir(self):
            self.pedida = True

    parada = Parada()
    monkeypatch.setattr(service, "parada_pedida", lambda: parada.pedida)
    return parada


def test_cuando_lo_detienen_desde_la_app_el_bucle_termina(bucle, parada):
    """El seguimiento ve el pedido y corta la corrida; no arranca otra."""
    bucle.libreto = ["reinicio", "error"]
    bucle.al_correr = parada.pedir

    assert bucle.correr() == "terminó"
    assert bucle.pasos.count("servicios") == 1


def test_detenido_desde_la_app_ni_empieza(bucle, parada):
    parada.pedir()
    bucle.libreto = ["error"]

    assert bucle.correr() == "terminó"
    assert "armar" not in bucle.pasos


def test_si_lo_detienen_mientras_espera_para_reintentar_no_espera_mas(bucle, parada):
    bucle.libreto = ["error", "error"]
    bucle.espera = 30.0
    bucle.al_dormir = parada.pedir

    assert bucle.correr() == "terminó"
    assert len(bucle.siestas) == 1


def test_si_no_se_puede_consultar_la_vinculacion_el_bucle_no_sale(bucle, caplog, monkeypatch):
    """La consulta relee el config.ini, que puede quedar ilegible (un % suelto
    en un valor, bytes inválidos). Eso no dice que el equipo no está vinculado:
    antes la excepción se escapaba del bucle y el servicio terminaba con el
    equipo vinculado."""
    import configparser

    class Controlador(service.ServiceController):
        def start(self):
            bucle.config.falla = configparser.InterpolationSyntaxError(
                "tenant", "Paxaprinter", "'%' must be followed by '%' or '('")
            super().start()

    monkeypatch.setattr(service, "ServiceController", Controlador)
    bucle.libreto = ["error"] * 5
    caplog.set_level(logging.ERROR, logger="AndroidService")

    assert bucle.correr() == "seguía"

    assert bucle.pasos.count("servicios") == 5
    de_la_consulta = [r for r in caplog.records if "vinculado" in r.getMessage()]
    assert len(de_la_consulta) == 1, "el mismo error de la consulta, una sola vez"
    assert "InterpolationSyntaxError" in de_la_consulta[0].getMessage()


def test_cuando_el_config_se_vuelve_a_leer_vale_lo_que_dice(bucle):
    bucle.config.falla = RuntimeError("disco")
    vinculacion = service.Vinculacion(lambda: bucle.config)
    assert vinculacion.consultar() is None, "nunca se supo"

    bucle.config.falla = None
    assert vinculacion.consultar() is True

    bucle.config.falla = RuntimeError("disco")
    assert vinculacion.consultar() is True, "la última respuesta conocida"

    bucle.config.falla = None
    bucle.config.vinculado = False
    assert vinculacion.consultar() is False


def test_si_la_configuracion_ni_siquiera_se_puede_abrir_tampoco_hay_respuesta():
    def abrir():
        raise OSError("sin permiso sobre la carpeta")

    assert service.Vinculacion(abrir).consultar() is None


def test_al_desvincular_el_log_no_dice_que_los_servicios_arrancan_de_nuevo(bucle, caplog):
    bucle.libreto = ["desvinculan"]
    caplog.set_level(logging.INFO, logger="AndroidService")

    assert bucle.correr() == "terminó"

    assert "arrancan de nuevo" not in caplog.text


def test_un_reinicio_pedido_queda_en_el_log(bucle, caplog):
    bucle.libreto = ["reinicio"]
    caplog.set_level(logging.INFO, logger="AndroidService")

    bucle.correr()

    assert "arrancan de nuevo" in caplog.text


def test_sin_vincular_no_arma_nada(bucle):
    bucle.config.vinculado = False
    bucle.libreto = ["error"]

    assert bucle.correr() == "terminó"

    assert "armar" not in bucle.pasos


def test_la_salud_va_en_el_estado_aunque_el_controlador_no_se_llegue_a_armar(bucle):
    """Se registra antes de armar el primero: la espera para volver a
    intentarlo también la publica."""
    bucle.libreto = ["no arma", "reinicio", "reinicio"]

    bucle.correr()

    assert bucle.proveedores == [("salud", bucle.salud.leer, bucle.pasos.index("armar"))]


# ---------------------------------------------------------------------------
# Quién avisa que el servicio avanza (ver test_autocontrol_android.py)
# ---------------------------------------------------------------------------

def test_el_controlador_late_en_cada_vuelta(bucle):
    bucle.libreto = ["error"]

    bucle.correr()

    assert bucle.avisos_de_vuelta == [service.latir]


def test_mientras_espera_para_volver_a_arrancar_tambien_late(bucle):
    bucle.libreto = ["error"]

    bucle.correr()

    # Uno por cada vuelta del bucle (la segunda corta el test) y uno por siesta.
    assert bucle.latidos == 2 + len(bucle.siestas)


def test_deteniendo_los_servicios_no_late(bucle, monkeypatch):
    """Todo lo que se detiene tiene plazo: si no termina nunca, es un cuelgue."""
    latidos = []

    def detener(self):
        latidos.append(bucle.latidos)

    monkeypatch.setattr(service.ServiceController, "detener_para_reiniciar", detener)
    monkeypatch.setattr(service.ServiceController, "reset_singleton",
                        staticmethod(lambda: latidos.append(bucle.latidos)))
    bucle.libreto = ["reinicio"]

    bucle.correr()

    # Lo tercero es la corrida que corta el test.
    assert latidos[:2] == [1, 1]


def test_sin_poder_leer_la_configuracion_al_arrancar_late(bucle):
    respuestas = [None, None, True]

    class Vinculacion:
        def consultar(self):
            return respuestas.pop(0)

    class Reintentos:
        def esperar(self, parar):
            pass

    service.Reintentos = Reintentos     # el fixture lo repone
    service.esperar_a_saber_si_esta_vinculado(Vinculacion(), lambda: None)

    assert bucle.latidos == 3


def test_sin_autocontrol_latir_no_hace_nada(monkeypatch):
    """El APK de GitHub, o si no se lo pudo iniciar."""
    monkeypatch.setattr(service, "_autocontrol", None)

    service.latir()


def test_si_el_autocontrol_no_se_puede_iniciar_el_servicio_sigue(monkeypatch, caplog):
    def no_esta(nombre):
        raise RuntimeError("java.lang.ClassNotFoundException: " + nombre)

    monkeypatch.setattr(service, "_autocontrol", None)
    monkeypatch.setattr(service, "_servicio", object)
    monkeypatch.setattr(service, "autoclass", no_esta)

    service.iniciar_autocontrol()

    assert service._autocontrol is None
    assert "ClassNotFoundException" in caplog.text


def test_el_autocontrol_vigila_a_este_servicio(monkeypatch):
    vigilados = []

    class Autocontrol:
        vigilar = vigilados.append

    del_proceso = object()
    monkeypatch.setattr(service, "_autocontrol", None)
    monkeypatch.setattr(service, "_servicio", lambda: del_proceso)
    monkeypatch.setattr(service, "autoclass", lambda nombre: {
        "com.paxapos.fiscalberry.Autocontrol": Autocontrol}[nombre])

    service.iniciar_autocontrol()

    assert vigilados == [del_proceso]
    assert service._autocontrol is Autocontrol


# ---------------------------------------------------------------------------
# Lo que se publica mientras espera para volver a arrancar
# ---------------------------------------------------------------------------

def test_mientras_espera_para_volver_a_arrancar_publica_cuanto_falta(bucle):
    bucle.libreto = ["error"]

    bucle.correr()

    assert [segundos for _, segundos in bucle.publicado] == [12.0, 7.0, 2.0], \
        "enseguida, y después cada 5 s como el resto del estado"
    assert bucle.siestas == [5, 5, 2.0]
    assert all("sio_host no configurado" in motivo for motivo, _ in bucle.publicado)


def test_una_espera_corta_tambien_se_publica(bucle):
    bucle.espera = 1.0
    bucle.libreto = ["solos"]

    bucle.correr()

    assert bucle.publicado == [("los servicios se detuvieron: terminaron sin que nadie "
                                "lo pidiera", 1.0)]
    assert bucle.siestas == [1.0]


def test_si_el_controlador_no_se_puede_armar_la_espera_se_publica_igual(bucle):
    """Con el arranque fallando siempre antes de publicar nada, la pantalla
    quedaba para siempre en "no está corriendo"."""
    bucle.libreto = ["no arma", "no arma"]

    bucle.correr()

    assert len(bucle.publicado) == 6


def test_un_reinicio_pedido_no_publica_ninguna_espera(bucle):
    """No espera: la corrida siguiente publica apenas empieza."""
    bucle.libreto = ["reinicio", "reinicio"]

    bucle.correr()

    assert bucle.publicado == [] and bucle.siestas == []


@pytest.mark.parametrize("final", ["reinicio", "error", "solos", "desvinculan"])
def test_al_detener_los_servicios_publica_que_no_hay_conexion(bucle, final):
    """Lo último que publicó la corrida puede ser "conectado", y nadie lo
    corrige hasta la siguiente."""
    bucle.libreto = [final]

    bucle.correr()

    assert len(bucle.publicado_al_detener) == 1


def test_si_no_se_llego_a_armar_no_hay_nada_que_detener_ni_que_publicar(bucle):
    bucle.libreto = ["no arma"]

    bucle.correr()

    assert bucle.publicado_al_detener == []


def test_mientras_tarda_en_detener_sigue_publicando(bucle, monkeypatch):
    """Cerrar contra una red muerta, o esperar un ticket, puede llevar más de
    lo que la pantalla espera (20 s) antes de dar al servicio por caído."""
    import threading

    siguio = threading.Event()

    class Controlador(service.ServiceController):
        STATUS_WRITE_INTERVAL_SECONDS = 0.01

        def detener_para_reiniciar(self):
            assert siguio.wait(timeout=3)

        @staticmethod
        def publicar_espera(motivo, segundos, desde):
            bucle.publicado_al_detener.append(motivo)
            if len(bucle.publicado_al_detener) >= 3:
                siguio.set()

    monkeypatch.setattr(service, "ServiceController", Controlador)
    bucle.libreto = ["reinicio"]

    bucle.correr()

    assert len(bucle.publicado_al_detener) >= 3


def test_si_detener_falla_el_bucle_sigue(bucle, monkeypatch, caplog):
    def explota(self):
        raise RuntimeError("no se pudo cerrar")

    monkeypatch.setattr(service.ServiceController, "detener_para_reiniciar", explota)
    bucle.libreto = ["reinicio", "reinicio"]

    assert bucle.correr() == "seguía"

    assert bucle.pasos.count("servicios") == 2
    assert "no se pudo cerrar" in caplog.text


def test_en_un_reinicio_pedido_la_pantalla_no_dice_que_esta_conectado(monkeypatch, tmp_path):
    """Con el controlador y el archivo de estado de verdad: entre que se
    cierran las conexiones y la corrida siguiente, lo que se lee es que no hay
    conexión, y no el "Listo para imprimir" que había quedado."""
    import threading

    from fiscalberry.common import service_controller as sc
    from fiscalberry.common import service_status
    from soporte_sio import ConfigFalso, SioFalso, esperar_hasta

    monkeypatch.setattr(service_status, "_status_file_path",
                        lambda: str(tmp_path / "service_status.json"))
    monkeypatch.setattr(
        "fiscalberry.common.single_instance.acquire_single_instance_lock", lambda: True)
    monkeypatch.setattr(sc, "send_discover_in_thread",
                        lambda: threading.Thread(target=lambda: None))
    for nombre in ("_start_updater", "_start_heartbeat", "_start_print_spooler",
                   "_stop_print_spooler"):
        monkeypatch.setattr(sc.ServiceController, nombre, lambda self: None)
    monkeypatch.setattr(sc.ServiceController, "PASO_SECONDS", 0.01)
    monkeypatch.setattr(sc.ServiceController, "_instance", None)
    monkeypatch.setattr(sc.ServiceController, "_proveedores_de_estado", {})
    monkeypatch.setattr(service, "service_controller", None)
    cerrando, seguir = threading.Event(), threading.Event()
    corridas = []

    class Sio(SioFalso):
        def stop(self):
            super().stop()
            self.rabbit_handler.conectado = False
            cerrando.set()
            seguir.wait(timeout=5)

    def armar(self):
        if corridas:
            raise _Corte()
        corridas.append(self)
        self._estado_inicial()
        self._update_confirmed = True
        self.configberry = ConfigFalso(adoptado=True)
        self.sio = Sio()
        self.sio.conectar_hasta_que_suelten()
        self.sio.rabbit_handler.conectado = True

    monkeypatch.setattr(sc.ServiceController, "__init__", armar)

    def correr():
        try:
            service.mantener_servicios(service.Vinculacion(lambda: _Config()), _Salud())
        except _Corte:
            pass

    bucle = threading.Thread(target=correr, daemon=True)
    bucle.start()

    def conectado():
        estado = service_status.read_status()
        return estado is not None and (estado["sio_connected"] or estado["mqtt_connected"])

    assert esperar_hasta(conectado)
    pide = threading.Thread(target=corridas[0].solicitar_reinicio, args=("restart",),
                            daemon=True)
    pide.start()
    assert cerrando.wait(timeout=3)
    try:
        assert esperar_hasta(lambda: not conectado(), segundos=1)
        estado = service_status.read_status()
        assert estado is not None, "el proceso sigue vivo: el archivo no se borra"
        assert estado["fase"] == "reintentando"
    finally:
        seguir.set()
        pide.join(timeout=5)
        bucle.join(timeout=5)
    assert not bucle.is_alive()


def test_un_motivo_larguisimo_no_va_entero_al_estado(bucle):
    """El archivo se reescribe cada 5 s y lo lee la pantalla cada 2."""
    bucle.error = RuntimeError("x" * 5000)
    bucle.libreto = ["error"]

    bucle.correr()

    assert len(bucle.publicado[0][0]) <= 300


def test_si_no_se_puede_publicar_la_espera_el_bucle_no_sale(bucle, monkeypatch):
    def explota(motivo, segundos, desde):
        raise OSError("disco lleno")

    monkeypatch.setattr(service.ServiceController, "publicar_espera", staticmethod(explota))
    bucle.libreto = ["error", "error"]

    assert bucle.correr() == "seguía"

    assert bucle.pasos.count("servicios") == 2
    assert bucle.siestas == [5, 5, 2.0] * 2, "y espera lo mismo"


def test_la_pantalla_ve_que_el_servicio_vive_mientras_espera_para_volver_a_arrancar(
        monkeypatch, tmp_path):
    """Con el controlador y el archivo de estado de verdad, y la pantalla
    leyéndolo como lo hace en Android."""
    from fiscalberry.common import service_controller as sc
    from fiscalberry.common import service_status
    from fiscalberry.ui.servicio_de_impresion import ServicioAndroid

    def no_arma(self):
        raise RuntimeError("sio_host no configurado en config.ini")

    monkeypatch.setattr(service_status, "_status_file_path",
                        lambda: str(tmp_path / "service_status.json"))
    monkeypatch.setattr(sc.ServiceController, "__init__", no_arma)
    monkeypatch.setattr(sc.ServiceController, "_instance", None)
    monkeypatch.setattr(sc.ServiceController, "_proveedores_de_estado", {})
    monkeypatch.setattr(service, "service_controller", None)
    pedidos = []
    pantalla = ServicioAndroid(lanzar=lambda: pedidos.append(1))
    visto = []

    def dormir(segundos):
        estado = pantalla.leer_estado()
        visto.append((estado, pantalla.revisar(estado, vinculado=True)))
        raise _Corte()

    with pytest.raises(_Corte):
        service.mantener_servicios(service.Vinculacion(lambda: _Config()), _Salud(),
                                   dormir=dormir)

    (estado, falta), = visto
    assert falta is None, "no es un servicio caído"
    assert pedidos == [], "ni hay que pedirle a Android que lo inicie"
    assert estado["fase"] == "reintentando"
    assert "sio_host no configurado" in estado["sio"]["ultimo_error"]
    assert estado["salud"] == {}


def test_avisa_cada_vez_que_los_servicios_terminan(bucle):
    """Quien mantiene la notificación tiene que saber que ya hubo un intento,
    aunque no haya llegado a publicar nada."""
    bucle.libreto = ["no arma", "error", "reinicio"]
    avisos = []

    try:
        service.mantener_servicios(service.Vinculacion(lambda: bucle.config), bucle.salud,
                                   al_terminar=lambda: avisos.append(len(bucle.pasos)),
                                   **bucle.tiempo)
    except _Corte:
        pass

    assert len(avisos) == 3
    assert avisos[0] == bucle.pasos.index("espera"), "antes de la espera, no después"


def test_el_servicio_le_avisa_al_seguimiento_cuando_los_servicios_terminan(monkeypatch):
    recibido = {}
    monkeypatch.setattr(service, "Configberry", lambda: _Config())
    monkeypatch.setattr(service, "crear_notificacion", lambda api: None)
    monkeypatch.setattr(service.salud, "leer_salud", lambda: {})
    monkeypatch.setattr(service, "retener_cpu", lambda: None)
    monkeypatch.setattr(service, "retener_wifi", lambda: None)
    monkeypatch.setattr(service, "detener_servicio", lambda: None)
    monkeypatch.setattr(service, "service_controller", None)
    monkeypatch.setattr(service, "mantener_servicios",
                        lambda vinculacion, salud, al_terminar: recibido.update(
                            aviso=al_terminar))

    service.run_service_logic()

    assert recibido["aviso"].__func__ is service.Seguimiento.los_servicios_terminaron


def test_el_mismo_error_repetido_no_llena_el_log(bucle, caplog):
    bucle.libreto = ["error"] * 25
    caplog.set_level(logging.ERROR, logger="AndroidService")

    bucle.correr()

    errores = [r for r in caplog.records if r.name == "AndroidService"]
    con_traza = [r for r in errores if r.exc_info]
    assert len(con_traza) == 1, "la traza completa, una sola vez"
    assert len(errores) == 3, "y después una línea cada 10 intentos"
    assert "25" not in errores[-1].getMessage() and "20 intentos" in errores[-1].getMessage()


def test_despues_de_andar_un_rato_cada_caida_queda_en_el_log(bucle, caplog):
    """Los servicios se caen cada 3 horas por lo mismo: la primera caída
    dejaba su traza y de las siguientes no quedaba ni una línea, durante
    semanas. Cuando el log rotaba, "se corta cada tanto" quedaba sin causa."""
    bucle.duracion = 3 * 3600
    bucle.libreto = ["error"] * 8
    caplog.set_level(logging.ERROR, logger="AndroidService")

    bucle.correr()

    errores = [r for r in caplog.records if r.name == "AndroidService"]
    assert len(errores) == 8
    assert all(r.exc_info for r in errores), "con su traza: pasó más de una hora de la anterior"
    assert all("después de 3 h 0 min" in r.getMessage() for r in errores)


def test_la_traza_del_mismo_error_se_repite_como_mucho_una_vez_por_hora(bucle, caplog):
    bucle.duracion = 20 * 60
    bucle.libreto = ["error"] * 7
    caplog.set_level(logging.ERROR, logger="AndroidService")

    bucle.correr()

    errores = [r for r in caplog.records if r.name == "AndroidService"]
    assert len(errores) == 7, "una línea por caída"
    assert [bool(r.exc_info) for r in errores] == [True, False, False, True, False, False, True]
    assert "después de 20 min" in errores[1].getMessage()
    assert "sio_host no configurado" in errores[1].getMessage()


def test_las_caidas_seguidas_dicen_cuanto_duro_la_corrida(bucle, caplog):
    bucle.duracion = 7
    bucle.libreto = ["error"]
    caplog.set_level(logging.ERROR, logger="AndroidService")

    bucle.correr()

    (error,) = [r for r in caplog.records if r.name == "AndroidService"]
    assert error.getMessage().startswith("Los servicios se detuvieron después de 7 s")


def test_la_prueba_en_el_emulador_cuenta_las_caidas_por_esta_misma_linea():
    """El script avisa cuántas veces el servicio tuvo que reiniciar sus tareas
    buscando el comienzo de esta línea en logcat: buscaba un texto que el
    servicio ya no escribe y el aviso no podía salir nunca."""
    import os

    raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(raiz, "build_tools", "probar_en_emulador.sh"),
              encoding="utf-8") as fuente:
        script = fuente.read()

    assert script.count('"%s"' % service.SERVICIOS_DETENIDOS) == 2


def test_un_error_distinto_vuelve_a_dejar_su_traza(bucle, caplog):
    bucle.libreto = ["error", "error", "solos"]
    caplog.set_level(logging.ERROR, logger="AndroidService")

    bucle.correr()

    mensajes = [r.getMessage() for r in caplog.records if r.name == "AndroidService"]
    assert len(mensajes) == 2
    assert "sio_host no configurado" in mensajes[0]
    assert "sin que nadie lo pidiera" in mensajes[1]


# ---------------------------------------------------------------------------
# La desvinculación, vista desde el hilo de seguimiento
# ---------------------------------------------------------------------------

def test_al_desvincularse_se_cortan_los_servicios_que_estan_corriendo(monkeypatch):
    pedidos = []

    class Controlador:
        def solicitar_reinicio(self, motivo):
            pedidos.append(motivo)

    monkeypatch.setattr(service, "service_controller", Controlador())

    service._terminar_los_servicios()

    assert pedidos == ["el equipo no está vinculado"]


def test_al_desvincularse_sin_servicios_corriendo_no_hay_nada_que_cortar(monkeypatch):
    """Entre un intento y el siguiente: el bucle lo ve solo al volver a empezar."""
    monkeypatch.setattr(service, "service_controller", None)

    service._terminar_los_servicios()


def test_de_punta_a_punta_al_desvincularse_el_servicio_suelta_todo_y_se_detiene(monkeypatch):
    """Con el hilo de seguimiento de verdad: los servicios están corriendo,
    llega la desvinculación, y el servicio termina solo."""
    import threading

    pasos = []
    config = _Config()

    class Controlador:
        STATUS_WRITE_INTERVAL_SECONDS = 5
        _cortar = threading.Event()
        _reinicio = False

        @staticmethod
        def publicar_espera(motivo, segundos, desde):
            pass

        @staticmethod
        def agregar_al_estado(clave, proveedor):
            pass

        @staticmethod
        def avisar_en_cada_vuelta(aviso):
            pass

        def start(self):
            pasos.append("servicios")
            config.vinculado = False            # el servidor desvincula el equipo
            assert self._cortar.wait(timeout=5), "nadie cortó los servicios"

        def solicitar_reinicio(self, motivo):
            pasos.append("corte: " + motivo)
            Controlador._reinicio = True
            self._cortar.set()

        def detener_para_reiniciar(self):
            pasos.append("detener")

        def consumir_reinicio_solicitado(self):
            pedido, Controlador._reinicio = Controlador._reinicio, False
            return pedido

        @staticmethod
        def reset_singleton():
            pass

    monkeypatch.setattr(service, "Configberry", lambda: config)
    monkeypatch.setattr(service, "ServiceController", Controlador)
    monkeypatch.setattr(service.Seguimiento, "CADA_SEGUNDOS", 0.01)
    monkeypatch.setattr(service.Seguimiento, "VINCULACION_CADA_SEGUNDOS", 0)
    monkeypatch.setattr(service, "crear_notificacion", lambda api: None)
    monkeypatch.setattr(service.salud, "leer_salud", lambda: {})
    monkeypatch.setattr(service, "retener_cpu", lambda: pasos.append("cpu"))
    monkeypatch.setattr(service, "retener_wifi", lambda: pasos.append("wifi"))
    monkeypatch.setattr(service, "soltar_cpu_y_wifi", lambda: pasos.append("soltar"))
    monkeypatch.setattr(service, "detener_servicio", lambda: pasos.append("stopSelf"))
    monkeypatch.setattr(service, "clear_status", lambda: pasos.append("borrar el estado"))
    monkeypatch.setattr(service, "service_controller", None)

    service.run_service_logic()

    assert pasos == ["cpu", "wifi", "servicios", "corte: el equipo no está vinculado",
                     "detener", "borrar el estado", "soltar", "stopSelf"]
    assert not [h for h in threading.enumerate() if h.name == "seguimiento-del-servicio"]
