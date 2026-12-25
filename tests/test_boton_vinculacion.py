# coding=utf-8
"""
El botón "Abrir vinculación" tiene que abrir el link, igual que el QR (#191).

Caso real: en las versiones GUI el botón mostraba "No se pudo registrar el
dispositivo en el servidor" y no abría nada; escaneando el QR —mismo link— la
adopción funcionaba. El botón reenviaba el discover en el hilo de Kivy (UI
congelada hasta 30 s) porque nunca se enteraba del discover del arranque, y si
ese segundo intento fallaba se negaba a abrir el link, aunque el dispositivo ya
estuviera registrado.
"""

import sys
import threading
import types

import pytest

pytest.importorskip("requests")


def _instalar_kivy_de_mentira():
    """Lo mínimo de Kivy que usa adopt_screen, para correr sin Kivy instalado."""

    class Screen:
        manager = None

        def __init__(self, **kwargs):
            self.name = kwargs.get("name", "")

    def propiedad(valor=None, *a, **kw):
        return valor

    modulos = {
        "kivy": types.ModuleType("kivy"),
        "kivy.uix": types.ModuleType("kivy.uix"),
        "kivy.uix.screenmanager": types.ModuleType("kivy.uix.screenmanager"),
        "kivy.app": types.ModuleType("kivy.app"),
        "kivy.clock": types.ModuleType("kivy.clock"),
        "kivy.properties": types.ModuleType("kivy.properties"),
    }
    modulos["kivy.uix.screenmanager"].Screen = Screen
    modulos["kivy.app"].App = type("App", (), {"get_running_app": staticmethod(lambda: None)})
    modulos["kivy.clock"].Clock = types.SimpleNamespace(schedule_once=lambda fn, t=0: fn(0))
    modulos["kivy.properties"].StringProperty = propiedad
    modulos["kivy.properties"].BooleanProperty = propiedad
    sys.modules.update(modulos)


try:
    import kivy  # noqa: F401
except ImportError:
    _instalar_kivy_de_mentira()

from fiscalberry.common import discover  # noqa: E402
from fiscalberry.ui import adopt_screen, enlaces  # noqa: E402

URL = "https://beta.paxapos.com/adopt/00000000-0000-4000-8000-000000000001"


class Navegador:
    def __init__(self, abre=True):
        self.abre = abre
        self.abiertos = []

    def open(self, url):
        self.abiertos.append(url)
        return self.abre


@pytest.fixture
def navegador(monkeypatch):
    import webbrowser

    nav = Navegador()
    monkeypatch.setattr(webbrowser, "open", nav.open)
    return nav


@pytest.fixture
def pantalla(monkeypatch):
    # El resultado del hilo vuelve a la UI por Clock: en los tests, en el acto.
    monkeypatch.setattr(adopt_screen, "Clock",
                        types.SimpleNamespace(schedule_once=lambda fn, t=0: fn(0)))
    monkeypatch.setattr(enlaces, "is_android", lambda: False)
    p = adopt_screen.AdoptScreen(name="adopt")
    p.adoptarLink = URL
    return p


def _discover(monkeypatch, resultado, llamadas):
    def falso():
        llamadas.append(threading.current_thread())
        if isinstance(resultado, Exception):
            raise resultado
        return resultado

    monkeypatch.setattr(discover, "send_discover", falso)


def _click(pantalla):
    pantalla.open_adoption_link()
    if pantalla._registro_thread is not None:
        pantalla._registro_thread.join(timeout=5)


def test_registrado_al_arrancar_abre_sin_repetir_el_discover(pantalla, navegador, monkeypatch):
    llamadas = []
    _discover(monkeypatch, True, llamadas)

    pantalla.marcar_registrado(True)
    _click(pantalla)

    assert navegador.abiertos == [URL]
    assert llamadas == []


@pytest.mark.parametrize("fallo", [False, RuntimeError("timeout")])
def test_si_el_discover_falla_el_link_se_abre_igual(pantalla, navegador, monkeypatch, fallo):
    """El bug de #191: un discover fallido no puede bloquear la adopción."""
    _discover(monkeypatch, fallo, [])

    _click(pantalla)

    assert navegador.abiertos == [URL]
    assert pantalla.linkError  # queda el aviso a la vista
    assert pantalla.registrando is False


def test_el_discover_no_corre_en_el_hilo_de_la_ui(pantalla, navegador, monkeypatch):
    """Con timeout de 30 s, correrlo en el hilo de Kivy congela la ventana."""
    llamadas = []
    _discover(monkeypatch, True, llamadas)

    _click(pantalla)

    assert len(llamadas) == 1
    assert llamadas[0] is not threading.current_thread()
    assert navegador.abiertos == [URL]
    assert pantalla.linkError == ""


def test_con_registro_exitoso_el_segundo_click_no_repite_el_discover(pantalla, navegador, monkeypatch):
    llamadas = []
    _discover(monkeypatch, True, llamadas)

    _click(pantalla)
    _click(pantalla)

    assert len(llamadas) == 1
    assert navegador.abiertos == [URL, URL]


def test_doble_click_mientras_registra_no_lanza_otro_discover(pantalla, navegador, monkeypatch):
    llamadas = []
    liberar = threading.Event()

    def lento():
        llamadas.append(1)
        liberar.wait(5)
        return True

    monkeypatch.setattr(discover, "send_discover", lento)

    pantalla.open_adoption_link()
    hilo = pantalla._registro_thread
    assert pantalla.registrando is True
    pantalla.open_adoption_link()  # segundo click, con el primero en curso
    liberar.set()
    hilo.join(timeout=5)

    assert len(llamadas) == 1
    assert navegador.abiertos == [URL]


def test_si_no_se_puede_abrir_el_navegador_lo_dice_en_pantalla(pantalla, navegador, monkeypatch):
    navegador.abre = False
    pantalla.marcar_registrado(True)

    _click(pantalla)

    assert URL in pantalla.linkError
    assert "QR" in pantalla.linkError


def test_link_sin_uuid_no_se_abre(pantalla, navegador, monkeypatch):
    llamadas = []
    _discover(monkeypatch, True, llamadas)
    pantalla.adoptarLink = "https://beta.paxapos.com/adopt/"

    _click(pantalla)

    assert navegador.abiertos == []
    assert llamadas == []
    assert pantalla.linkError


def test_el_qr_aparece_recien_cuando_el_servidor_registro_el_dispositivo(pantalla, navegador, monkeypatch):
    """Si el primer discover falla, el QR lleva a "Paxaprinter no encontrada"."""
    avisado = threading.Event()
    confirmar = threading.Event()

    def registro_falso(stop_event=None, on_intento_fallido=None, **kw):
        on_intento_fallido(1, 2)
        avisado.set()
        return confirmar.wait(5)

    monkeypatch.setattr(discover, "send_discover", lambda: False)
    monkeypatch.setattr(discover, "send_discover_hasta_registrar", registro_falso, raising=False)
    monkeypatch.setattr(adopt_screen.configberry, "is_comercio_adoptado", lambda: False)
    monkeypatch.setattr(adopt_screen, "generar_qr", lambda texto: "qr.png")
    socketio = []
    pantalla.al_registrar = lambda: socketio.append(1)

    pantalla.on_enter()

    assert pantalla.qrCodeLink == ""
    assert avisado.wait(5)
    assert pantalla.registrando is True  # "Abrir vinculación" queda deshabilitado
    assert "intento 1" in pantalla.linkError
    assert socketio == []

    confirmar.set()
    pantalla._registro_thread.join(timeout=5)
    pantalla._qr_thread.join(timeout=5)

    assert pantalla.qrCodeLink == "qr.png"
    assert pantalla.registrando is False
    assert pantalla.linkError == ""
    assert socketio == [1]  # SocketIO conecta recién después del discover
    pantalla.open_adoption_link()
    assert navegador.abiertos == [pantalla.adoptarLink]


# ---------------------------------------------------------------------------
# El QR
# ---------------------------------------------------------------------------

def test_el_qr_no_se_genera_en_el_hilo_de_la_ui(pantalla, monkeypatch):
    """Cargar la librería y dibujar el código tarda: la pantalla no se congela."""
    hilos = []
    seguir = threading.Event()

    def generar(texto):
        hilos.append(threading.current_thread())
        seguir.wait(5)
        return "qr.png"

    monkeypatch.setattr(adopt_screen, "generar_qr", generar)
    pantalla.marcar_registrado(True)

    pantalla._update_links()

    assert pantalla.qrCodeLink == "", "todavía se está generando"
    seguir.set()
    pantalla._qr_thread.join(timeout=5)
    assert hilos and hilos[0] is not threading.current_thread()
    assert pantalla.qrCodeLink == "qr.png"


def test_un_qr_que_llega_tarde_para_otro_link_no_se_muestra(pantalla, monkeypatch):
    """Mientras se generaba cambió el uuid: ese código ya no sirve."""
    seguir = threading.Event()

    def generar(texto):
        seguir.wait(5)
        return "viejo.png"

    monkeypatch.setattr(adopt_screen, "generar_qr", generar)
    pantalla.marcar_registrado(True)
    pantalla._preparar_qr(URL)

    pantalla.adoptarLink = URL + "-otro"
    seguir.set()
    pantalla._qr_thread.join(timeout=5)

    assert pantalla.qrCodeLink == ""


def test_el_qr_de_un_link_se_genera_una_sola_vez(tmp_path, monkeypatch):
    """Cada vez que se vuelve a la pantalla se usa el archivo que ya está."""
    pytest.importorskip("qrcode")
    monkeypatch.setattr(adopt_screen.configberry, "getConfigFIle",
                        lambda: str(tmp_path / "config.ini"))

    primero = adopt_screen.generar_qr(URL)
    with open(primero, "rb") as archivo:
        assert archivo.read(4) == b"\x89PNG"
    monkeypatch.setitem(sys.modules, "qrcode", None)   # volver a generarlo fallaría

    assert adopt_screen.generar_qr(URL) == primero
    assert adopt_screen.generar_qr(URL + "-otro").startswith(adopt_screen.QRGENLINK)
    assert [p.name for p in tmp_path.iterdir()] == [primero.split("/")[-1]]


def test_verificar_sin_haber_vinculado_lo_dice_en_pantalla(pantalla, monkeypatch):
    monkeypatch.setattr(adopt_screen.configberry, "is_comercio_adoptado", lambda: False)

    pantalla.manual_check_adoption()

    assert "Todavía no" in pantalla.linkError
