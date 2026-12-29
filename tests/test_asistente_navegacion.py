# coding=utf-8
"""
Navegación del asistente de impresoras (#173).

Las impresoras se configuran en Paxapós: el asistente solo existe si se lo pide
con FISCALBERRY_PRINTER_WIZARD=1 (soporte sin internet).

Sin la variable (lo normal, también en Windows):

- No hay botón, ni ítem en la bandeja, ni pantalla del asistente.
- Recién vinculado, o con la marca "pendiente" de una versión anterior, se va
  derecho a la pantalla principal.

Con la variable:

- Un equipo recién vinculado ve el asistente y el servicio (MQTT) queda activo.
- "Configurar después" lleva a la pantalla principal y el asistente se puede
  volver a abrir.
- Una instalación existente arranca como hasta ahora.
- El estado se deriva de las impresoras configuradas, no solo de una marca.
- Un cambio del config.ini (guardar una impresora) no saca a la persona de
  la pantalla en la que está.
"""

import os
import sys
from types import SimpleNamespace

import pytest

from fiscalberry.common import onboarding
from fiscalberry.common.onboarding import OnboardingStore, should_show_wizard, wizard_supported


class ConfigFalso:
    def __init__(self, adoptado=True, impresoras=None):
        self.adoptado = adoptado
        self.data = {"SERVIDOR": {"uuid": "x"}}
        self.data.update(impresoras or {})

    def is_comercio_adoptado(self):
        return self.adoptado

    def get_actual_config(self):
        return {s: dict(v) for s, v in self.data.items()}


@pytest.fixture
def store(tmp_path, monkeypatch):
    ruta = tmp_path / "onboarding.json"
    monkeypatch.setattr(onboarding, "_default_path", lambda: str(ruta))
    monkeypatch.delenv(onboarding.ENV_FORCE, raising=False)
    monkeypatch.delenv("ANDROID_ARGUMENT", raising=False)
    monkeypatch.delenv("ANDROID_APP_PATH", raising=False)
    return OnboardingStore()


PEDIDO = {onboarding.ENV_FORCE: "1"}


@pytest.fixture
def con_la_variable(monkeypatch, store):
    monkeypatch.setenv(onboarding.ENV_FORCE, "1")


COCINA = {"Cocina": {"driver": "Network", "host": "192.168.1.80"}}


@pytest.mark.parametrize("valores,valida", [
    ({"driver": "Network", "host": "192.168.1.80"}, True),
    ({"driver": "Win32Raw", "printer_name": "EPSON"}, True),
    ({"driver": "UsbPrint", "idVendor": "0x04b8", "idProduct": "0x0e15"}, True),
    ({"driver": "Serial", "devfile": "COM3"}, True),
    ({"driver": "Dummy"}, True),                    # la configuró alguien a mano
    ({"driver": "Network"}, False),                 # sin host no imprime
    ({"driver": "Win32Raw", "printer_name": " "}, False),
    ({"host": "192.168.1.80"}, False),              # sin driver
])
def test_que_cuenta_como_impresora_configurada(valores, valida):
    from fiscalberry.common.printer_setup import es_impresora_valida
    assert es_impresora_valida(valores) is valida


def test_una_seccion_rota_no_cuenta_y_el_asistente_se_muestra(store):
    store.mark_pending()
    rota = {"Cocina": {"driver": "Network"}}
    assert should_show_wizard(ConfigFalso(impresoras=rota), store,
                              environ=PEDIDO) is True


# ---------------------------------------------------------------------------
# Dónde existe el asistente
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("platform", ["win32", "linux", "darwin"])
@pytest.mark.parametrize("entorno,esperado", [
    ({}, False),
    ({onboarding.ENV_FORCE: "0"}, False),
    ({onboarding.ENV_FORCE: "1"}, True),
    # En Android nunca, ni pidiéndolo.
    ({onboarding.ENV_FORCE: "1", "ANDROID_ARGUMENT": "/data/app"}, False),
    ({onboarding.ENV_FORCE: "1", "ANDROID_APP_PATH": "/x"}, False),
])
def test_el_asistente_solo_existe_si_se_lo_pide(monkeypatch, platform, entorno, esperado):
    monkeypatch.setattr(sys, "platform", platform)
    assert wizard_supported(environ=entorno) is esperado


# ---------------------------------------------------------------------------
# Cuándo se muestra solo
# ---------------------------------------------------------------------------

def test_recien_vinculado_sin_impresoras_se_muestra(store):
    store.mark_pending()
    assert should_show_wizard(ConfigFalso(), store, environ=PEDIDO) is True


def test_omitido_no_vuelve_a_aparecer_solo(store):
    store.mark_pending()
    store.mark_skipped()
    assert should_show_wizard(ConfigFalso(), store, environ=PEDIDO) is False


def test_con_impresoras_configuradas_no_se_muestra_aunque_la_marca_diga_pendiente(store):
    """El estado se deriva de la configuración, no solo de la marca."""
    store.mark_pending()
    assert should_show_wizard(ConfigFalso(impresoras=COCINA), store,
                              environ=PEDIDO) is False


def test_una_instalacion_existente_sin_marca_arranca_como_siempre(store):
    """Muchas imprimen con impresoras que manda el backend: no se las fuerza."""
    assert should_show_wizard(ConfigFalso(), store, environ=PEDIDO) is False


def test_sin_vincular_no_se_muestra(store):
    store.mark_pending()
    assert should_show_wizard(ConfigFalso(adoptado=False), store,
                              environ=PEDIDO) is False


@pytest.mark.parametrize("entorno", [{}, dict(PEDIDO, ANDROID_ARGUMENT="/data/app")])
def test_sin_pedirlo_o_en_android_no_se_muestra_aunque_haya_quedado_pendiente(store, entorno):
    store.mark_pending()
    assert should_show_wizard(ConfigFalso(), store, environ=entorno) is False


def test_la_marca_sobrevive_entre_arranques_y_tolera_basura(store):
    store.mark_pending()
    assert OnboardingStore(store.path).pending is True

    with open(store.path, "w") as fh:
        fh.write("{no es json")
    assert OnboardingStore(store.path).pending is False


# ---------------------------------------------------------------------------
# La App: después de vincular, el asistente o la pantalla principal
# ---------------------------------------------------------------------------

class PantallaAsistenteFalsa:
    def __init__(self):
        self.abierta = 0

    def open_fresh(self):
        self.abierta += 1


class ScreenManagerFalso:
    def __init__(self, actual="adopt", con_asistente=True):
        self.current = actual
        self.asistente = PantallaAsistenteFalsa()
        self._pantallas = {"adopt", "main", "logs"} | ({"printer_setup"} if con_asistente else set())

    def has_screen(self, nombre):
        return nombre in self._pantallas

    def get_screen(self, nombre):
        assert nombre == "printer_setup"
        return self.asistente


@pytest.fixture
def app_cls():
    pytest.importorskip("kivy")
    from fiscalberry.ui.fiscalberry_app import FiscalberryApp
    return FiscalberryApp


class AppFalsa:
    """Lo mínimo de FiscalberryApp para correr sus métodos sin levantar Kivy."""

    def __init__(self, app_cls, config, con_asistente=True, android=False, actual="adopt"):
        self._cls = app_cls
        self._configberry = config
        self.printer_wizard_available = con_asistente
        self._is_android = android
        self.root = ScreenManagerFalso(actual, con_asistente)
        self.servicios = 0
        self.tenant = "pizzeria"
        self._servicio = SimpleNamespace(corre_en_este_proceso=not android)

    def updatePropertiesWithConfig(self):
        pass

    def on_start_service(self):
        self.servicios += 1

    def on_stop_service(self):
        self.servicios = 0

    def _pantalla_tras_adopcion(self):
        return self._cls._pantalla_tras_adopcion(self)

    def after_adoption(self):
        return self._cls.after_adoption(self)


def test_recien_vinculado_ve_el_asistente_y_el_servicio_queda_activo(app_cls, store, con_la_variable):
    app = AppFalsa(app_cls, ConfigFalso())

    app.after_adoption()

    assert app.root.current == "printer_setup"
    assert app.root.asistente.abierta == 1
    assert app.servicios == 1            # MQTT arriba aunque esté en el asistente
    assert store.pending is True         # si reinicia la PC, sigue pendiente


def test_vincular_dos_veces_no_duplica_nada(app_cls, store, con_la_variable):
    """La pantalla de vinculación y el cambio de config disparan lo mismo."""
    app = AppFalsa(app_cls, ConfigFalso())

    app.after_adoption()
    app.after_adoption()

    assert app.servicios == 1
    assert app.root.asistente.abierta == 1


def test_sin_el_asistente_despues_de_vincular_va_a_la_principal(app_cls, store):
    app = AppFalsa(app_cls, ConfigFalso(), con_asistente=False)

    app.after_adoption()

    assert app.root.current == "main"
    assert app.servicios == 1
    assert store.read() == {}  # ni siquiera se deja la marca


def test_en_android_despues_de_vincular_tambien_se_inicia_el_servicio(app_cls, store):
    app = AppFalsa(app_cls, ConfigFalso(), con_asistente=False, android=True)

    app.after_adoption()

    assert app.root.current == "main"
    assert app.servicios == 1


def test_si_ya_hay_impresoras_despues_de_vincular_va_a_la_principal(app_cls, store, con_la_variable):
    """Revincular un equipo que ya imprimía no lo manda al asistente."""
    app = AppFalsa(app_cls, ConfigFalso(impresoras=COCINA))

    app.after_adoption()

    assert app.root.current == "main"


def test_una_instalacion_existente_arranca_en_la_principal(app_cls, store, con_la_variable):
    app = AppFalsa(app_cls, ConfigFalso(), actual="main")
    assert app._pantalla_tras_adopcion() == "main"


def test_si_el_comercio_quedo_pendiente_se_retoma_al_arrancar(app_cls, store, con_la_variable):
    """Se cerró la app o se reinició la PC en medio del asistente."""
    store.mark_pending()
    app = AppFalsa(app_cls, ConfigFalso(), actual="main")
    assert app._pantalla_tras_adopcion() == "printer_setup"


# ---------------------------------------------------------------------------
# Salir y volver a entrar
# ---------------------------------------------------------------------------

def test_configurar_despues_lleva_a_la_principal_y_se_puede_reabrir(app_cls, store, con_la_variable):
    from fiscalberry.common.printer_wizard import EXIT_SKIPPED

    app = AppFalsa(app_cls, ConfigFalso())
    app.after_adoption()

    app_cls.leave_printer_setup(app, EXIT_SKIPPED)

    assert app.root.current == "main"
    assert store.skipped is True
    assert app.servicios == 1                     # el servicio sigue
    assert app._pantalla_tras_adopcion() == "main"  # no se impone de nuevo

    app_cls.open_printer_setup(app)               # botón "Impresoras"
    assert app.root.current == "printer_setup"
    assert app.root.asistente.abierta == 2        # empieza de cero


def test_terminar_deja_el_asistente_hecho(app_cls, store, con_la_variable):
    from fiscalberry.common.printer_wizard import EXIT_FINISHED

    app = AppFalsa(app_cls, ConfigFalso())
    app.after_adoption()
    app_cls.leave_printer_setup(app, EXIT_FINISHED)

    assert app.root.current == "main"
    assert store.read().get("done") is True


def test_sin_vincular_el_boton_impresoras_lleva_a_vincular(app_cls, store, con_la_variable):
    app = AppFalsa(app_cls, ConfigFalso(adoptado=False), actual="main")
    app_cls.open_printer_setup(app)
    assert app.root.current == "adopt"


def test_sin_asistente_el_boton_no_hace_nada(app_cls, store):
    app = AppFalsa(app_cls, ConfigFalso(), con_asistente=False, actual="main")
    app_cls.open_printer_setup(app)
    assert app.root.current == "main"


# ---------------------------------------------------------------------------
# Cambios de configuración mientras se usa la app
# ---------------------------------------------------------------------------

def _cambio_de_config(app_cls, app):
    # _on_config_change está decorado con @mainthread: se llama la función
    # original para no depender del Clock de Kivy.
    original = app_cls._on_config_change
    funcion = getattr(original, "__wrapped__", original)
    funcion(app, {})


@pytest.mark.parametrize("pantalla", ["printer_setup", "logs", "main"])
def test_guardar_una_impresora_no_saca_a_la_persona_de_donde_esta(app_cls, store, con_la_variable,
                                                                  pantalla):
    """Antes, cualquier cambio del config.ini mandaba a la pantalla principal."""
    app = AppFalsa(app_cls, ConfigFalso(), actual=pantalla)
    _cambio_de_config(app_cls, app)
    assert app.root.current == pantalla


def test_el_cambio_de_config_de_la_vinculacion_sigue_llevando_adelante(app_cls, store, con_la_variable):
    app = AppFalsa(app_cls, ConfigFalso(), actual="adopt")
    _cambio_de_config(app_cls, app)
    assert app.root.current == "printer_setup"
    assert app.servicios == 1


def test_desvincular_sigue_volviendo_a_la_vinculacion(app_cls, store, con_la_variable):
    app = AppFalsa(app_cls, ConfigFalso(), actual="printer_setup")
    app.tenant = ""
    _cambio_de_config(app_cls, app)
    assert app.root.current == "adopt"


# ---------------------------------------------------------------------------
# La app armada de verdad (build), como en una PC con Windows
# ---------------------------------------------------------------------------

class ConfigVinculada(ConfigFalso):
    """Un comercio vinculado que no tiene ninguna impresora en el config.ini."""

    def get(self, seccion, clave, fallback=""):
        return self.data.get(seccion, {}).get(clave, fallback)

    def add_listener(self, callback):
        pass


@pytest.fixture
def abrir_app(app_cls, store, monkeypatch):
    """
    Arma la app real en "Windows". De mentira: el servicio, la bandeja y la
    entrada a la vinculación, que registra el equipo en el servidor.
    """
    from kivy.app import App
    from kivy.core.window import Window  # noqa: F401  (antes de fingir Windows)
    from kivy.lang import Builder
    from kivy.lang.parser import global_idmap
    from test_bandeja import _pystray_falso

    from fiscalberry.ui.adopt_screen import AdoptScreen
    import fiscalberry.ui.fiscalberry_app as modulo

    pystray = _pystray_falso()
    monkeypatch.setitem(sys.modules, "pystray", pystray)
    monkeypatch.setattr(modulo, "Configberry", ConfigVinculada)
    monkeypatch.setattr(modulo.servicio_de_impresion, "crear",
                        lambda es_android: SimpleNamespace(preparar=lambda: None, asegurar=lambda: None))
    monkeypatch.setattr(AdoptScreen, "on_enter", lambda self: None)
    monkeypatch.setattr(app_cls, "_setup_signal_handlers", lambda self: None)
    monkeypatch.setattr(app_cls, "on_start_service", lambda self: None)
    monkeypatch.delenv("ANDROID_STORAGE", raising=False)
    monkeypatch.setattr(sys, "platform", "win32")

    carpeta_kv = os.path.join(os.path.dirname(modulo.__file__), "kv")
    abiertas = []

    def abrir():
        app = app_cls()
        monkeypatch.setattr(App, "_running_app", app)
        # El `app.` del .kv recuerda la primera App que lo usó en el proceso.
        monkeypatch.setitem(global_idmap, "app", app)
        app.root = app.build()
        app._iniciar_bandeja()
        abiertas.append(app)
        return app, [i.texto for i in pystray.iconos[0].menu.items]

    yield abrir
    for app in abiertas:
        app._bandeja.detener()
    for archivo in ("main.kv", "printer_setup.kv"):
        Builder.unload_file(os.path.join(carpeta_kv, archivo))


def _boton_impresoras(app):
    from kivy.uix.button import Button
    return next(w for w in app.root.get_screen("main").walk()
                if isinstance(w, Button) and w.text == "Impresoras")


def test_en_windows_no_queda_rastro_del_asistente(abrir_app, store):
    """Ni con la marca "pendiente" que pudo dejar una versión anterior."""
    store.mark_pending()

    app, menu = abrir_app()

    assert app.root.current == "main"
    assert not app.root.has_screen("printer_setup")
    boton = _boton_impresoras(app)
    assert (boton.width, boton.opacity, boton.disabled) == (0, 0, True)
    assert menu == ["Abrir Fiscalberry", "Salir (deja de imprimir)"]


def test_en_windows_recien_vinculado_va_a_la_principal(abrir_app, store):
    app, _ = abrir_app()
    app.root.current = "adopt"

    app.after_adoption()

    assert app.root.current == "main"
    assert store.read() == {}  # ni siquiera se deja la marca


def test_en_windows_con_la_variable_esta_todo_como_antes(abrir_app, store, con_la_variable):
    store.mark_pending()

    app, menu = abrir_app()

    assert app.root.current == "printer_setup"
    boton = _boton_impresoras(app)
    assert boton.opacity == 1 and not boton.disabled
    assert menu == ["Abrir Fiscalberry", "Configurar impresoras", "Salir (deja de imprimir)"]
