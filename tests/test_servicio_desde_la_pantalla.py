# coding=utf-8
"""
Cómo la pantalla llega al servicio de impresión.

En escritorio el servicio corre dentro del mismo proceso que la ventana. En
Android es otro proceso: la pantalla solo lee el estado que publica y, si deja
de publicarlo, lo vuelve a iniciar.

Antes, con la app a la vista todo el día (una tablet en el mostrador), un
servicio muerto se quedaba muerto: la pantalla decía "Sin conexión -
verificando..." y nadie lo volvía a levantar hasta que alguien salía de la app
y volvía a entrar.
"""

import threading
import types

import pytest

from fiscalberry.common import service_status
from fiscalberry.ui import estado_en_pantalla as pantalla
from fiscalberry.ui import servicio_de_impresion as modulo
from fiscalberry.ui.servicio_de_impresion import ServicioAndroid, ServicioLocal
from soporte_jnius_android import Jnius

ESTADO = {"ts": 1.0, "sio_connected": True, "mqtt_connected": True}


class Reloj:
    def __init__(self):
        self.ahora = 1000.0

    def __call__(self):
        return self.ahora

    def pasan(self, segundos):
        self.ahora += segundos


class Android:
    """El servicio de Android de mentira: anota cada pedido de inicio."""

    def __init__(self):
        self.reloj = Reloj()
        self.estado = None
        self.inicios = 0
        self.cortes = 0
        self.falla = None
        # Cuánto sigue publicando después de que le piden que termine; None:
        # está colgado y no termina nunca.
        self.tarda_en_terminar = 6
        self.servicio = ServicioAndroid(reloj=self.reloj, lanzar=self._lanzar,
                                        cortar=self._cortar, leer=lambda: self.estado,
                                        jitter=0, dormir=self._dormir)

    def _cortar(self):
        self.cortes += 1
        self.estado = None

    def _dormir(self, segundos):
        self.reloj.pasan(segundos)
        if self.tarda_en_terminar is not None and service_status.parada_pedida():
            self.tarda_en_terminar -= segundos
            if self.tarda_en_terminar <= 0:
                self.estado = None

    def _lanzar(self):
        self.inicios += 1
        if self.falla:
            raise self.falla

    def revisar(self, vinculado=True):
        resultado = self.servicio.revisar(self.servicio.leer_estado(), vinculado)
        _esperar_los_pedidos(self.servicio)
        return resultado

    def abrir_la_app(self):
        """Con el equipo vinculado, la app pide el servicio al abrirse."""
        self.servicio.asegurar()
        _esperar_los_pedidos(self.servicio)

    def tocar_iniciar(self):
        self.servicio.iniciar()
        _esperar_los_pedidos(self.servicio)

    def publica_durante(self, segundos):
        """El servicio publica, y la pantalla lo sondea cada 2 s."""
        self.estado = dict(ESTADO)
        for _ in range(0, segundos, 2):
            assert self.revisar() is None
            self.reloj.pasan(2)


def _esperar_los_pedidos(servicio):
    """
    El pedido a Android corre en su propio hilo: se espera a que termine. Al
    hilo del servicio, no al que se llame así en threading.enumerate(): de esa
    lista sale un instante antes de darse por terminado, y el pedido siguiente
    encontraba uno "en curso".
    """
    if servicio._hilo is not None:
        servicio._hilo.join(timeout=5)


@pytest.fixture(autouse=True)
def carpeta_del_estado(monkeypatch, tmp_path):
    monkeypatch.setattr(service_status, "_status_file_path",
                        lambda: str(tmp_path / "service_status.json"))
    return tmp_path


@pytest.fixture
def android():
    return Android()


def test_con_estado_fresco_no_hay_nada_que_hacer(android):
    android.estado = dict(ESTADO)

    assert android.revisar() is None
    assert android.inicios == 0
    assert android.servicio.corriendo() is True


def test_recien_pedido_se_le_da_tiempo_para_arrancar(android):
    """Al abrir la app el servicio tarda unos segundos en publicar."""
    android.abrir_la_app()

    for _ in range(14):
        assert android.revisar() == (pantalla.INICIANDO, None)
        android.reloj.pasan(2)

    assert android.inicios == 1
    assert android.servicio.corriendo() is False


def test_pasado_el_plazo_lo_da_por_caido_y_lo_vuelve_a_pedir(android):
    android.abrir_la_app()
    android.reloj.pasan(ServicioAndroid.GRACIA_SECONDS)

    assert android.revisar() == (pantalla.CAIDO, None), "se está volviendo a iniciar"
    assert android.inicios == 2


def test_si_el_servicio_deja_de_publicar_se_lo_pide_enseguida_y_figura_caido(android):
    """Android lo cerró con la app a la vista. Antes la pantalla decía
    "Iniciando…" medio minuto sin haber pedido nada, y recién después lo
    volvía a iniciar."""
    android.abrir_la_app()
    android.publica_durante(600)

    android.estado = None

    assert android.revisar() == (pantalla.CAIDO, None)
    assert android.inicios == 2
    assert android.servicio.corriendo() is False


def test_un_servicio_que_arranca_y_se_cae_enseguida_no_queda_en_iniciando(android):
    """Arranca, publica unos segundos y se vuelve a caer, una y otra vez: la
    pantalla lo muestra caído y los pedidos se siguen espaciando."""
    android.abrir_la_app()
    momentos = []

    for _ in range(200):
        android.publica_durante(4)
        android.estado = None
        for _ in range(10):
            antes = android.inicios
            motivo, _ = android.revisar()
            assert motivo == pantalla.CAIDO
            if android.inicios != antes:
                momentos.append(android.reloj.ahora)
            android.reloj.pasan(2)

    esperas = [b - a for a, b in zip(momentos, momentos[1:])]
    assert esperas[0] >= ServicioAndroid.ESPERA_MINIMA_SECONDS
    assert max(esperas) > ServicioAndroid.ESPERA_MAXIMA_SECONDS / 2, "no vuelve al mínimo"


def test_despues_de_un_rato_publicando_la_proxima_caida_empieza_de_cero(android):
    android.abrir_la_app()
    android.reloj.pasan(ServicioAndroid.GRACIA_SECONDS)
    for _ in range(4):
        android.revisar()
        android.reloj.pasan(ServicioAndroid.ESPERA_MAXIMA_SECONDS)
    pedidos = android.inicios

    android.publica_durante(ServicioAndroid.ESTABLE_SECONDS + 10)
    android.estado = None

    android.revisar()
    assert android.inicios == pedidos + 1
    android.reloj.pasan(ServicioAndroid.ESPERA_MINIMA_SECONDS)
    android.revisar()
    assert android.inicios == pedidos + 2


def test_no_insiste_en_cada_sondeo_y_espacia_cada_vez_mas(android):
    """Si Android no lo deja arrancar, pedirlo cada 2 s no ayuda a nadie."""
    android.abrir_la_app()
    android.reloj.pasan(ServicioAndroid.GRACIA_SECONDS)

    momentos = []
    for _ in range(600):
        antes = android.inicios
        android.revisar()
        if android.inicios != antes:
            momentos.append(android.reloj.ahora)
        android.reloj.pasan(2)

    esperas = [b - a for a, b in zip(momentos, momentos[1:])]
    assert esperas[:4] == [30, 60, 120, 240]
    assert max(esperas) <= ServicioAndroid.ESPERA_MAXIMA_SECONDS + 2
    assert esperas[-1] >= ServicioAndroid.ESPERA_MAXIMA_SECONDS


def test_tras_un_pedido_dice_que_esta_iniciando_y_despues_cuanto_falta(android):
    """Mientras el pedido puede estar andando no hay cuenta regresiva; pasado
    ese plazo, los segundos hasta el próximo."""
    android.abrir_la_app()
    android.reloj.pasan(ServicioAndroid.GRACIA_SECONDS)
    android.revisar()                                       # pide; el próximo, en 30 s
    android.reloj.pasan(ServicioAndroid.ESPERA_MINIMA_SECONDS)
    assert android.revisar() == (pantalla.CAIDO, None)      # pide; el próximo, en 60 s
    assert android.inicios == 3

    android.reloj.pasan(ServicioAndroid.GRACIA_SECONDS - 1)
    assert android.revisar() == (pantalla.CAIDO, None)

    android.reloj.pasan(11)
    motivo, reinicio_en = android.revisar()
    assert motivo == pantalla.CAIDO
    assert reinicio_en == pytest.approx(20)
    assert android.inicios == 3


def test_en_un_equipo_sin_vincular_no_inicia_nada(android):
    assert android.revisar(vinculado=False) == (pantalla.CAIDO, None)
    android.reloj.pasan(ServicioAndroid.GRACIA_SECONDS + 500)

    assert android.revisar(vinculado=False) == (pantalla.CAIDO, None)
    assert android.inicios == 0


def test_cuando_la_pantalla_pide_el_servicio_hay_un_plazo_nuevo(android):
    """Recién vinculado, o al volver al frente: hay un pedido recién hecho y
    todavía no es un servicio caído."""
    assert android.revisar(vinculado=False) == (pantalla.CAIDO, None)

    android.servicio.iniciar()
    _esperar_los_pedidos(android.servicio)

    assert android.inicios == 1
    assert android.revisar() == (pantalla.INICIANDO, None)
    android.reloj.pasan(ServicioAndroid.GRACIA_SECONDS - 1)
    assert android.revisar() == (pantalla.INICIANDO, None)
    assert android.inicios == 1


def test_al_volver_al_frente_los_pedidos_arrancan_de_nuevo_seguidos(android):
    """Es cuando Android deja iniciarlo: no se espera lo que faltaba."""
    android.abrir_la_app()
    android.reloj.pasan(ServicioAndroid.GRACIA_SECONDS)
    for _ in range(5):
        android.revisar()
        android.reloj.pasan(ServicioAndroid.ESPERA_MAXIMA_SECONDS)
    pedidos = android.inicios

    android.servicio.iniciar()
    _esperar_los_pedidos(android.servicio)
    android.reloj.pasan(ServicioAndroid.GRACIA_SECONDS)
    android.revisar()
    android.reloj.pasan(ServicioAndroid.ESPERA_MINIMA_SECONDS)
    android.revisar()

    assert android.inicios == pedidos + 3


def test_el_pedido_a_android_no_corre_en_el_hilo_que_lo_hace():
    """Hablarle a Android puede tardar: el hilo de la pantalla no espera."""
    hilos = []
    soltar = threading.Event()

    def lanzar():
        hilos.append(threading.current_thread())
        soltar.wait(5)

    servicio = ServicioAndroid(lanzar=lanzar, leer=lambda: None)
    servicio.iniciar()
    servicio.iniciar()          # con uno en curso, no lanza otro
    soltar.set()
    _esperar_los_pedidos(servicio)

    assert len(hilos) == 1
    assert hilos[0] is not threading.current_thread()


def test_si_android_no_deja_iniciarlo_queda_en_el_log_y_se_sigue(android, caplog):
    android.falla = RuntimeError("ForegroundServiceStartNotAllowedException")

    with caplog.at_level("WARNING"):
        android.abrir_la_app()
        android.reloj.pasan(ServicioAndroid.GRACIA_SECONDS)
        motivo, _ = android.revisar()

    assert motivo == pantalla.CAIDO
    assert "ForegroundServiceStartNotAllowedException" in caplog.text
    android.reloj.pasan(ServicioAndroid.ESPERA_MINIMA_SECONDS)
    android.revisar()
    assert android.inicios == 3


def test_en_android_el_estado_sale_del_archivo_que_publica_el_servicio(monkeypatch):
    from fiscalberry.common import service_status

    monkeypatch.setattr(service_status, "read_status", lambda: dict(ESTADO))

    assert ServicioAndroid(lanzar=lambda: None).leer_estado() == ESTADO


# ---------------------------------------------------------------------------
# En Android también se detiene desde la pantalla
#
# Google Play exige que quien usa la app pueda detener su servicio en primer
# plano. Y detenido es detenido: no lo vuelve a iniciar el sondeo, ni volver a
# la app, ni abrirla de nuevo.
# ---------------------------------------------------------------------------

def test_en_android_detener_le_pide_que_termine_y_lo_espera(android):
    """Termina él, no Android: si se está imprimiendo un ticket, sale entero."""
    android.abrir_la_app()
    android.publica_durante(10)

    android.servicio.detener()

    assert android.estado is None
    assert android.tarda_en_terminar <= 0, "no esperó a que terminara solo"
    assert android.revisar() == (pantalla.DETENIDO, None)
    assert android.servicio.corriendo() is False


def test_detenido_nada_de_la_pantalla_lo_vuelve_a_iniciar(android):
    android.abrir_la_app()
    android.publica_durante(10)
    android.servicio.detener()
    inicios = android.inicios

    android.abrir_la_app()
    for _ in range(200):
        assert android.revisar() == (pantalla.DETENIDO, None)
        android.reloj.pasan(2)

    assert android.inicios == inicios


def test_sigue_detenido_al_cerrar_la_app_y_volver_a_abrirla(android):
    android.abrir_la_app()
    android.publica_durante(10)
    android.servicio.detener()

    otra_vez = Android()
    otra_vez.abrir_la_app()

    assert otra_vez.revisar() == (pantalla.DETENIDO, None)
    assert otra_vez.inicios == 0


def test_iniciar_lo_vuelve_a_levantar(android):
    android.abrir_la_app()
    android.publica_durante(10)
    android.servicio.detener()
    inicios = android.inicios

    android.tocar_iniciar()

    assert android.inicios == inicios + 1
    assert android.revisar() == (pantalla.INICIANDO, None)


def test_si_no_termina_solo_lo_corta_android(android, caplog):
    """Un servicio colgado no lee el pedido, y detenerlo tiene que andar igual."""
    android.tarda_en_terminar = None
    android.abrir_la_app()
    android.publica_durante(10)
    antes = android.reloj()

    with caplog.at_level("WARNING"):
        android.servicio.detener()

    assert android.reloj() - antes == pytest.approx(ServicioAndroid.PLAZO_PARA_TERMINAR_SECONDS,
                                                    abs=1)
    assert android.cortes == 1
    assert "no terminó" in caplog.text
    assert android.revisar() == (pantalla.DETENIDO, None)


def test_detener_uno_que_se_cayo_le_avisa_igual_a_android(android):
    """Android puede tenerlo programado para reiniciarlo en unos segundos."""
    android.abrir_la_app()
    android.estado = None

    android.servicio.detener()

    assert android.cortes == 1


def test_si_no_se_puede_dejar_anotado_igual_lo_detiene(android, monkeypatch, caplog):
    def sin_espacio():
        raise OSError("No space left on device")

    monkeypatch.setattr(service_status, "pedir_parada", sin_espacio)
    android.tarda_en_terminar = None
    android.abrir_la_app()
    android.publica_durante(10)

    with caplog.at_level("ERROR"):
        android.servicio.detener()

    assert android.cortes == 1
    assert "No space left" in caplog.text


# ---------------------------------------------------------------------------
# En un equipo real: en qué hilo se busca cada clase de Java
#
# El pedido se hace en otro hilo, y ahí Android no encuentra las clases propias
# de la app (ver soporte_jnius_android). Cuando la clase del servicio se
# buscaba recién en ese hilo, la app no podía iniciar el servicio nunca: ni al
# vincular el equipo, ni al volver al frente, ni cuando se caía.
# ---------------------------------------------------------------------------

PAQUETE = "com.paxapos.fiscalberry"


class _Actividad:
    def getPackageName(self):
        return PAQUETE


class _ClaseDelServicio:
    """La que genera python-for-android: `ServiceFiscalberryservice`."""

    def __init__(self):
        self.pedidos = []

        self.cortes = []

    def start(self, actividad, argumento):
        self.pedidos.append((actividad, argumento, threading.current_thread()))

    def stop(self, actividad):
        self.cortes.append((actividad, threading.current_thread()))


@pytest.fixture
def equipo(monkeypatch):
    """Un equipo con la app instalada, como lo ve pyjnius."""
    actividad = _Actividad()
    clase = _ClaseDelServicio()
    jnius = Jnius({
        "org.kivy.android.PythonActivity": types.SimpleNamespace(mActivity=actividad),
        PAQUETE + ".ServiceFiscalberryservice": clase,
    }).instalar(monkeypatch)
    return types.SimpleNamespace(jnius=jnius, actividad=actividad, clase=clase)


def _en_otro_hilo(funcion):
    hilo = threading.Thread(target=funcion)
    hilo.start()
    hilo.join(timeout=5)


def test_en_un_equipo_real_el_pedido_de_la_pantalla_llega_a_android(equipo):
    servicio = ServicioAndroid(leer=lambda: None)

    assert servicio.preparar() is True
    servicio.iniciar()
    _esperar_los_pedidos(servicio)

    assert [(a, arg) for a, arg, _ in equipo.clase.pedidos] == [(equipo.actividad, "")]
    assert equipo.clase.pedidos[0][2] is not threading.current_thread()
    assert equipo.jnius.buscadas_fuera_del_hilo_principal() == []


def test_el_pedido_llega_aunque_lo_haga_otro_hilo(equipo):
    """Al vincular con la app tapada, el aviso llega en el hilo que escribió
    el config, no en el de la pantalla."""
    servicio = ServicioAndroid(leer=lambda: None)
    servicio.preparar()

    _en_otro_hilo(servicio.iniciar)
    _esperar_los_pedidos(servicio)

    assert len(equipo.clase.pedidos) == 1
    assert equipo.jnius.buscadas_fuera_del_hilo_principal() == []


def test_en_un_equipo_real_detenerlo_desde_otro_hilo_llega_a_android(equipo):
    servicio = ServicioAndroid(leer=lambda: None)
    servicio.preparar()

    _en_otro_hilo(servicio.detener)

    assert [actividad for actividad, _ in equipo.clase.cortes] == [equipo.actividad]
    assert equipo.jnius.buscadas_fuera_del_hilo_principal() == []


def test_al_preparar_queda_resuelta_la_pantalla_de_android_para_los_demas_hilos(equipo):
    """Los márgenes, los avisos y compartir el registro la usan desde hilos."""
    from fiscalberry.common.android_context import get_android_context

    ServicioAndroid(leer=lambda: None).preparar()
    contextos = []

    _en_otro_hilo(lambda: contextos.append(get_android_context()))

    assert contextos == [equipo.actividad]
    assert equipo.jnius.buscadas_fuera_del_hilo_principal() == []


def test_sin_preparar_un_pedido_hecho_en_otro_hilo_no_busca_clases_ahi(equipo, caplog):
    """No llega a Android, queda en el log y el siguiente pedido desde la
    pantalla (el sondeo lo repite) sí llega."""
    servicio = ServicioAndroid(leer=lambda: None)

    with caplog.at_level("WARNING"):
        _en_otro_hilo(servicio.iniciar)
        _esperar_los_pedidos(servicio)

    assert equipo.clase.pedidos == []
    assert equipo.jnius.busquedas == []
    assert "hilo de la pantalla" in caplog.text

    servicio.iniciar()
    _esperar_los_pedidos(servicio)

    assert len(equipo.clase.pedidos) == 1
    assert equipo.jnius.buscadas_fuera_del_hilo_principal() == []


def test_si_el_apk_no_trae_la_clase_del_servicio_queda_en_el_log_y_la_pantalla_sigue(
        equipo, caplog):
    del equipo.jnius.clases[PAQUETE + ".ServiceFiscalberryservice"]
    servicio = ServicioAndroid(leer=lambda: None)

    with caplog.at_level("ERROR"):
        assert servicio.preparar() is False
        servicio.iniciar()
        _esperar_los_pedidos(servicio)

    assert "ServiceFiscalberryservice" in caplog.text
    assert equipo.clase.pedidos == []


def test_si_android_todavia_no_armo_la_pantalla_se_prepara_en_el_pedido_siguiente(
        equipo, caplog):
    clase_de_la_pantalla = equipo.jnius.clases["org.kivy.android.PythonActivity"]
    clase_de_la_pantalla.mActivity = None
    servicio = ServicioAndroid(leer=lambda: None)

    with caplog.at_level("ERROR"):
        assert servicio.preparar() is False

    clase_de_la_pantalla.mActivity = equipo.actividad
    servicio.iniciar()
    _esperar_los_pedidos(servicio)

    assert len(equipo.clase.pedidos) == 1


# ---------------------------------------------------------------------------
# Escritorio
# ---------------------------------------------------------------------------

class ControladorFalso:
    """Lo que la pantalla usa de ServiceController."""

    def __init__(self):
        self.llamadas = []
        self._parar = threading.Event()
        self.arrancado = threading.Event()

    def start(self):
        self.llamadas.append("start")
        self._parar = threading.Event()
        self.arrancado.set()
        self._parar.wait(10)

    def stop_for_gui(self):
        self.llamadas.append("stop")
        self._parar.set()
        return True

    def estado(self):
        return {"sio_connected": True, "mqtt_connected": False, "fase": "conectado",
                "sio": {"conectado": True}, "mqtt": {"estado": "conectando"}, "red": True}


@pytest.fixture
def local(monkeypatch):
    controlador = ControladorFalso()
    monkeypatch.setattr(modulo, "_estado_de_impresion",
                        lambda: {"printer_problems": [], "pending_jobs": 3})
    servicio = ServicioLocal(crear_controlador=lambda: controlador)
    yield servicio, controlador
    servicio.detener()


def test_en_escritorio_sin_iniciar_no_hay_estado_y_figura_detenido(local):
    servicio, _ = local

    assert servicio.leer_estado() is None
    assert servicio.corriendo() is False
    assert servicio.revisar(None, True) == (pantalla.DETENIDO, None)


def test_en_escritorio_iniciar_corre_el_servicio_en_otro_hilo(local):
    servicio, controlador = local

    servicio.iniciar()
    assert controlador.arrancado.wait(5)

    assert servicio.corriendo() is True
    estado = servicio.leer_estado()
    assert estado["mqtt"] == {"estado": "conectando"}
    assert estado["pending_jobs"] == 3
    assert servicio.revisar(estado, True) is None


def test_en_escritorio_el_controlador_se_arma_una_vez_y_en_el_hilo_que_lo_pide():
    """Instala manejadores de señales: Python solo lo permite en el hilo principal."""
    hilos = []

    def crear():
        hilos.append(threading.current_thread())
        return ControladorFalso()

    servicio = ServicioLocal(crear_controlador=crear)

    assert servicio.preparar() is True
    servicio.iniciar()
    servicio.reiniciar().join(timeout=5)
    servicio.detener()

    assert hilos == [threading.current_thread()]


def test_en_escritorio_iniciar_dos_veces_no_lanza_dos_servicios(local):
    servicio, controlador = local

    servicio.iniciar()
    assert controlador.arrancado.wait(5)
    servicio.iniciar()

    assert controlador.llamadas == ["start"]


def test_en_escritorio_detener_deja_el_servicio_parado(local):
    servicio, controlador = local
    servicio.iniciar()
    assert controlador.arrancado.wait(5)

    servicio.detener()

    assert controlador.llamadas == ["start", "stop"]
    assert servicio.corriendo() is False
    assert servicio.leer_estado() is None


def test_en_escritorio_dos_pedidos_de_detener_no_corren_a_la_par():
    """El segundo espera a que termine el primero, y ya no tiene nada que hacer."""
    class Lento(ControladorFalso):
        def __init__(self):
            super().__init__()
            self.deteniendo = threading.Event()
            self.soltar = threading.Event()
            self.a_la_par = 0
            self.maximo_a_la_par = 0

        def stop_for_gui(self):
            self.a_la_par += 1
            self.maximo_a_la_par = max(self.maximo_a_la_par, self.a_la_par)
            self.deteniendo.set()
            self.soltar.wait(5)
            self.a_la_par -= 1
            return super().stop_for_gui()

    controlador = Lento()
    servicio = ServicioLocal(crear_controlador=lambda: controlador)
    servicio.iniciar()
    assert controlador.arrancado.wait(5)

    hilos = [threading.Thread(target=servicio.detener) for _ in range(2)]
    hilos[0].start()
    assert controlador.deteniendo.wait(5)
    hilos[1].start()
    hilos[1].join(timeout=0.2)
    assert hilos[1].is_alive(), "espera al que ya está deteniendo"

    controlador.soltar.set()
    for hilo in hilos:
        hilo.join(timeout=5)

    assert controlador.llamadas == ["start", "stop"]
    assert controlador.maximo_a_la_par == 1
    assert servicio.corriendo() is False


def test_en_escritorio_detener_sin_haber_iniciado_no_hace_nada(local):
    servicio, controlador = local

    servicio.detener()

    assert controlador.llamadas == []


def test_en_escritorio_reiniciar_lo_detiene_y_lo_vuelve_a_levantar(local):
    servicio, controlador = local
    servicio.iniciar()
    assert controlador.arrancado.wait(5)
    controlador.arrancado.clear()

    servicio.reiniciar().join(timeout=5)

    assert controlador.arrancado.wait(5)
    assert controlador.llamadas == ["start", "stop", "start"]
    assert servicio.corriendo() is True


def test_si_el_servicio_no_se_puede_crear_la_pantalla_sigue_y_figura_detenido(caplog):
    def sin_config():
        raise RuntimeError("sio_host no configurado en config.ini")

    servicio = ServicioLocal(crear_controlador=sin_config)

    with caplog.at_level("ERROR"):
        servicio.iniciar()

    assert "sio_host" in caplog.text
    assert servicio.corriendo() is False
    assert servicio.revisar(None, True) == (pantalla.DETENIDO, None)


def test_si_el_servicio_termina_con_un_error_queda_en_el_log_y_figura_detenido(caplog):
    class Roto(ControladorFalso):
        def start(self):
            raise RuntimeError("Ya hay otro Fiscalberry corriendo en esta maquina")

    servicio = ServicioLocal(crear_controlador=Roto)

    with caplog.at_level("ERROR"):
        servicio.iniciar()
        for hilo in threading.enumerate():
            if hilo.name == "servicio-de-impresion":
                hilo.join(timeout=5)

    assert "Ya hay otro Fiscalberry" in caplog.text
    assert servicio.corriendo() is False


def test_el_modulo_no_carga_el_servicio_hasta_que_se_lo_inicia():
    """En Android la pantalla no usa nada de esto: importarlo demora el arranque."""
    import subprocess
    import sys

    codigo = (
        "import sys\n"
        "import fiscalberry.ui.servicio_de_impresion\n"
        "import fiscalberry.ui.estado_en_pantalla\n"
        "cargados = [m for m in ('fiscalberry.common.service_controller', 'socketio',\n"
        "                        'paho', 'fiscalberry.common.fiscalberry_sio',\n"
        "                        'fiscalberry.common.ComandosHandler') if m in sys.modules]\n"
        "print(cargados)\n")
    import os

    src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
    salida = subprocess.run([sys.executable, "-c", codigo], capture_output=True, text=True,
                            timeout=60, env=dict(os.environ, PYTHONPATH=src))

    assert salida.returncode == 0, salida.stderr
    assert salida.stdout.strip().splitlines()[-1] == "[]"
