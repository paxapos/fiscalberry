# coding=utf-8
"""
Si la pantalla no llega a abrir en Android, tiene que quedar el porqué.

El punto de entrada guardaba el error en /sdcard/fiscalberry_crash.log, donde
desde Android 11 una app no puede escribir, adentro de un `except:` que se
tragaba ese segundo error: no quedaba nada. Ahora el rastro va a la carpeta
privada de la app (como el del servicio) y el arranque siguiente lo pasa al
log, que es lo que se ve en "Ver Logs" y lo que se comparte con soporte.
"""

import builtins
import os

import pytest

from fiscalberry.android.app import main as entrada
from fiscalberry.common import fiscalberry_logger


@pytest.fixture
def android(tmp_path, monkeypatch):
    """La carpeta privada de la app, y una pantalla que se puede hacer fallar."""
    privada = tmp_path / "files"
    privada.mkdir()
    monkeypatch.setenv("ANDROID_PRIVATE", str(privada))
    monkeypatch.chdir(tmp_path)

    class Android:
        carpeta = privada
        caidas = privada / entrada.ARCHIVO_DE_CAIDAS
        falla = None
        aperturas = 0
        hay_log = True

    def abrir_la_pantalla(modulo, run_name=None):
        assert (modulo, run_name) == ("fiscalberry.desktop.main", "__main__")
        Android.aperturas += 1
        if Android.falla is not None:
            raise Android.falla

    monkeypatch.setattr(entrada.runpy, "run_module", abrir_la_pantalla)
    monkeypatch.setattr(fiscalberry_logger, "setup_file_logging", lambda role="app": None)
    monkeypatch.setattr(fiscalberry_logger, "hay_log_en_archivo", lambda: Android.hay_log)
    return Android


def test_si_todo_anda_abre_la_pantalla_y_no_deja_ningun_archivo(android):
    entrada.main()

    assert android.aperturas == 1
    assert not android.caidas.exists()


def test_si_la_pantalla_no_abre_el_error_queda_en_la_carpeta_privada(android, capsys):
    android.falla = ImportError("No module named 'kivy.uix.nada'")

    with pytest.raises(SystemExit) as salida:
        entrada.main()

    assert salida.value.code == 1
    rastro = android.caidas.read_text(encoding="utf-8")
    assert "No module named 'kivy.uix.nada'" in rastro
    assert "Traceback" in rastro
    assert "No module named 'kivy.uix.nada'" in capsys.readouterr().err, "y en logcat"


def test_la_prueba_en_el_emulador_busca_este_mismo_aviso():
    """El script da por rota la app cuando ve en logcat que la pantalla no
    abrió: tiene que buscar el texto que de verdad se escribe."""
    raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(raiz, "build_tools", "probar_en_emulador.sh"),
              encoding="utf-8") as fuente:
        script = fuente.read()

    assert script.count(entrada.NO_PUDO_ABRIR) == 2
    assert "FATAL ERROR in" not in script


def test_no_se_escribe_fuera_de_la_carpeta_privada(android, monkeypatch):
    escritos = []
    abrir = builtins.open

    def espiar(ruta, modo="r", *args, **kwargs):
        if set(modo) & set("wax+"):
            escritos.append(os.path.abspath(ruta))
        return abrir(ruta, modo, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", espiar)
    android.falla = RuntimeError("se rompió")

    with pytest.raises(SystemExit):
        entrada.main()

    assert escritos == [str(android.caidas)]


def test_el_arranque_siguiente_pasa_el_rastro_al_log_y_vacia_el_archivo(android, caplog):
    android.falla = RuntimeError("se rompió al abrir")
    with pytest.raises(SystemExit):
        entrada.main()
    android.falla = None

    with caplog.at_level("ERROR"):
        entrada.main()

    assert android.aperturas == 2
    assert entrada.CAIDA_ANTERIOR in caplog.text
    assert "se rompió al abrir" in caplog.text
    assert not android.caidas.exists()


def test_si_todavia_no_hay_log_el_rastro_se_guarda_para_el_proximo_arranque(android):
    android.caidas.write_text("rastro viejo\n", encoding="utf-8")
    android.hay_log = False

    entrada.main()

    assert android.aperturas == 1
    assert "rastro viejo" in android.caidas.read_text(encoding="utf-8")


def test_si_no_se_puede_leer_el_rastro_anterior_la_pantalla_abre_igual(android, monkeypatch):
    android.caidas.write_text("rastro viejo\n", encoding="utf-8")

    def roto(role="app"):
        raise RuntimeError("no hay dónde loguear")

    monkeypatch.setattr(fiscalberry_logger, "setup_file_logging", roto)

    entrada.main()

    assert android.aperturas == 1
    assert android.caidas.exists()


def test_cada_caida_se_agrega_hasta_un_tope(android, monkeypatch):
    """Si falla en cada arranque, antes de tener log, nadie vacía el archivo."""
    android.hay_log = False
    android.falla = RuntimeError("primera")
    with pytest.raises(SystemExit):
        entrada.main()
    android.falla = RuntimeError("segunda")
    with pytest.raises(SystemExit):
        entrada.main()
    rastro = android.caidas.read_text(encoding="utf-8")
    assert "primera" in rastro and "segunda" in rastro

    monkeypatch.setattr(entrada, "TOPE_DEL_ARCHIVO_DE_CAIDAS", 10)
    android.falla = RuntimeError("tercera")
    with pytest.raises(SystemExit):
        entrada.main()
    rastro = android.caidas.read_text(encoding="utf-8")
    assert "tercera" in rastro and "primera" not in rastro


def test_si_no_se_puede_guardar_el_rastro_igual_termina_con_error(android, monkeypatch, capsys):
    monkeypatch.setenv("ANDROID_PRIVATE", str(android.carpeta / "no" / "existe"))
    android.falla = RuntimeError("se rompió")

    with pytest.raises(SystemExit) as salida:
        entrada.main()

    assert salida.value.code == 1
    error = capsys.readouterr().err
    assert "se rompió" in error
    assert "No se pudo guardar" in error


def test_sin_carpeta_privada_el_error_va_solo_a_la_salida(android, monkeypatch, capsys):
    monkeypatch.delenv("ANDROID_PRIVATE")
    android.falla = RuntimeError("se rompió")

    with pytest.raises(SystemExit) as salida:
        entrada.main()

    assert salida.value.code == 1
    assert "se rompió" in capsys.readouterr().err
