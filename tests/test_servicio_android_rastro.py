# coding=utf-8
"""
El rastro que deja el servicio de Android para saber por qué se cayó.

Cuando el servicio de impresión moría, en la app no quedaba nada: la traza de
un import roto después de una actualización, de una excepción en un hilo o de
un error nativo iba solo a logcat, que en el local nadie puede leer. Y cuando
lo mataba Android (falta de memoria, el usuario, un limpiador del fabricante)
el arranque siguiente no tenía idea de qué había pasado.

Ahora:

- las excepciones sin atajar van al log con su traza (o a un archivo aparte si
  el proceso todavía no tiene log);
- un error nativo deja la pila de cada hilo en ese archivo, y el arranque
  siguiente lo copia al log apenas tiene log, empezando por la señal y el
  hilo que se cayó;
- al arrancar queda en el log por qué Android dice que terminó la vez anterior
  (Android 11+);
- la salud del equipo (batería, segundo plano, notificaciones) queda en el log
  al arrancar y cada vez que cambia.

El archivo de caídas va en la carpeta privada de la app (ANDROID_PRIVATE),
que no depende de nada de lo que puede fallar al arrancar; nunca en /sdcard.
"""

import logging
import os
import signal
import subprocess
import sys
import threading

import pytest

from fiscalberry.android import salud
from fiscalberry.android.app import service


# ---------------------------------------------------------------------------
# Excepciones sin atajar y errores nativos
# ---------------------------------------------------------------------------

@pytest.fixture
def caidas(tmp_path, monkeypatch):
    """registrar_caidas() sin tocar al proceso de los tests."""
    activado = {}
    monkeypatch.setattr(service.faulthandler, "enable",
                        lambda file, all_threads: activado.update(
                            archivo=file, todos_los_hilos=all_threads))
    monkeypatch.setattr(service.faulthandler, "register", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(sys, "excepthook", lambda *a: activado.setdefault("previo", a))
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    monkeypatch.setattr(service, "_archivo_de_caidas", None)
    service.registrar_caidas(str(tmp_path))
    yield type("Caidas", (), {"carpeta": tmp_path, "activado": activado,
                              "archivo": tmp_path / service.ARCHIVO_DE_CAIDAS})
    if service._archivo_de_caidas is not None:
        service._archivo_de_caidas.close()


def _excepcion(mensaje="falta la librería nativa"):
    try:
        raise ImportError(mensaje)
    except ImportError:
        return sys.exc_info()


def test_los_errores_nativos_van_al_archivo_de_caidas(caidas):
    assert caidas.archivo.exists()
    assert caidas.activado["archivo"].name == str(caidas.archivo)
    assert caidas.activado["todos_los_hilos"] is True


def test_el_archivo_de_caidas_va_en_la_carpeta_privada_de_la_app(monkeypatch, tmp_path):
    """La que python-for-android deja en ANDROID_PRIVATE: no hay que importar
    nada del proyecto para saber cuál es. Con la carpeta de los logs, si lo
    que fallaba era justo ese import el rastro iba a parar a otro lado y el
    arranque siguiente no lo encontraba."""
    monkeypatch.setenv("ANDROID_PRIVATE", str(tmp_path))
    assert service._carpeta_de_caidas() == str(tmp_path)

    monkeypatch.delenv("ANDROID_PRIVATE")
    assert service._carpeta_de_caidas() is None


@pytest.mark.skipif(not hasattr(signal, "SIGUSR2"), reason="no hay señales como las de Android")
def test_a_un_servicio_colgado_se_le_puede_pedir_en_que_estaba(tmp_path):
    """Lo hace Autocontrol.java antes de reiniciarlo, con Python sin avanzar:
    acá, con el hilo principal adentro de una espera que no termina."""
    programa = (
        "import os, signal, sys, threading\n"
        "from fiscalberry.android.app import service\n"
        "service.registrar_caidas(sys.argv[1])\n"
        "def colgado_guardando():\n"
        "    threading.Timer(0.3, os.kill, (os.getpid(), signal.SIGUSR2)).start()\n"
        "    threading.Timer(1.0, os._exit, (0,)).start()\n"
        "    threading.Lock().acquire() and threading.Event().wait()\n"
        "colgado_guardando()\n")

    subprocess.run([sys.executable, "-c", programa, str(tmp_path)], check=True, timeout=60,
                   env=_entorno_con_src())

    assert "colgado_guardando" in (tmp_path / service.ARCHIVO_DE_CAIDAS).read_text()


def test_un_archivo_de_caidas_que_crecio_demasiado_se_empieza_de_nuevo(tmp_path, monkeypatch):
    """Si el servicio falla en cada arranque antes de tener log, cada intento
    agrega su traza y nadie lo vacía."""
    monkeypatch.setattr(service.faulthandler, "enable", lambda **k: None)
    monkeypatch.setattr(service.faulthandler, "register", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    monkeypatch.setattr(service, "_archivo_de_caidas", None)
    archivo = tmp_path / service.ARCHIVO_DE_CAIDAS
    archivo.write_bytes(b"x" * (service.TOPE_DEL_ARCHIVO_DE_CAIDAS + 1))

    service.registrar_caidas(str(tmp_path))
    service._archivo_de_caidas.close()

    assert archivo.stat().st_size == 0


def test_una_excepcion_sin_atajar_queda_en_el_log_con_su_traza(caidas, caplog, monkeypatch):
    from fiscalberry.common import fiscalberry_logger

    monkeypatch.setattr(fiscalberry_logger, "hay_log_en_archivo", lambda: True)

    with caplog.at_level(logging.CRITICAL, logger="AndroidService"):
        sys.excepthook(*_excepcion())

    (registro,) = caplog.records
    assert "terminó por un error" in registro.getMessage()
    assert registro.exc_info[0] is ImportError
    assert caidas.archivo.read_text(encoding="utf-8") == "", "no se anota dos veces"


def test_sin_log_todavia_la_excepcion_va_al_archivo_de_caidas(caidas, monkeypatch):
    """Si lo que falló es anterior al log (o el propio log), igual queda."""
    from fiscalberry.common import fiscalberry_logger

    monkeypatch.setattr(fiscalberry_logger, "hay_log_en_archivo", lambda: False)

    sys.excepthook(*_excepcion("falta la librería nativa"))

    rastro = caidas.archivo.read_text(encoding="utf-8")
    assert "terminó por un error" in rastro
    assert "ImportError: falta la librería nativa" in rastro
    assert "Traceback" in rastro


def test_la_excepcion_sigue_saliendo_por_donde_salia(caidas):
    """A logcat, que es donde la busca quien conecta el equipo por USB."""
    excepcion = _excepcion()

    sys.excepthook(*excepcion)

    assert caidas.activado["previo"] == excepcion


def test_una_excepcion_en_un_hilo_queda_en_el_log_con_el_nombre_del_hilo(caidas, caplog,
                                                                      monkeypatch):
    from fiscalberry.common import fiscalberry_logger

    monkeypatch.setattr(fiscalberry_logger, "hay_log_en_archivo", lambda: True)

    def romper():
        raise ValueError("ticket inválido")

    with caplog.at_level(logging.CRITICAL, logger="AndroidService"):
        hilo = threading.Thread(target=romper, name="mqtt-consumer")
        hilo.start()
        hilo.join()

    (registro,) = caplog.records
    assert "mqtt-consumer" in registro.getMessage()
    assert registro.exc_info[0] is ValueError


def test_un_hilo_que_termina_con_sys_exit_no_es_una_caida(caidas, caplog):
    with caplog.at_level(logging.CRITICAL, logger="AndroidService"):
        hilo = threading.Thread(target=lambda: sys.exit(0))
        hilo.start()
        hilo.join()

    assert caplog.records == []


def test_si_no_se_puede_abrir_el_archivo_los_ganchos_se_instalan_igual(tmp_path, monkeypatch):
    activado = []
    monkeypatch.setattr(service.faulthandler, "enable", lambda **k: activado.append(k))
    monkeypatch.setattr(service.faulthandler, "register", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    monkeypatch.setattr(service, "_archivo_de_caidas", None)
    ocupado = tmp_path / "no-es-carpeta"
    ocupado.write_text("x")
    previo = sys.excepthook

    service.registrar_caidas(str(ocupado))

    assert activado == []
    assert sys.excepthook is not previo


def test_importar_el_servicio_no_toca_los_ganchos_del_proceso():
    """Solo cuando corre como servicio (python-for-android lo ejecuta como
    programa principal)."""
    codigo = (
        "import sys, threading, faulthandler\n"
        "antes = (sys.excepthook, threading.excepthook)\n"
        "from fiscalberry.android.app import service\n"
        "assert (sys.excepthook, threading.excepthook) == antes\n"
        "assert not faulthandler.is_enabled()\n"
        "print('intacto')\n")
    salida = subprocess.run([sys.executable, "-c", codigo], capture_output=True, text=True,
                            env=_entorno_con_src(), timeout=60)

    assert salida.stdout.strip().endswith("intacto"), salida.stderr


def _entorno_con_src():
    entorno = dict(os.environ)
    src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
    entorno["PYTHONPATH"] = src + os.pathsep + entorno.get("PYTHONPATH", "")
    return entorno


def _correr_como_servicio(tmp_path, modulo_roto):
    """Corre service.py como lo corre python-for-android, con un import roto."""
    codigo = (
        "import runpy, sys\n"
        "sys.modules[%r] = None\n"
        "runpy.run_path(%r, run_name='__main__')\n" % (modulo_roto, service.__file__))
    entorno = _entorno_con_src()
    for variable in ("HOME", "USERPROFILE", "XDG_CONFIG_HOME", "APPDATA", "LOCALAPPDATA"):
        entorno[variable] = str(tmp_path / "config")
    entorno["ANDROID_PRIVATE"] = str(tmp_path / "privada")
    return subprocess.run([sys.executable, "-c", codigo], capture_output=True, text=True,
                          env=entorno, timeout=60)


def test_como_servicio_registra_las_caidas_antes_de_importar_lo_demas(tmp_path):
    """Lo que hay que atrapar es justamente un import que falla: se simula
    rompiendo el del controlador de servicios."""
    salida = _correr_como_servicio(tmp_path, "fiscalberry.common.service_controller")

    assert salida.returncode != 0
    assert (tmp_path / "privada" / service.ARCHIVO_DE_CAIDAS).exists()
    (registro,) = (tmp_path / "config").rglob("fiscalberry.log")
    registro = registro.read_text(encoding="utf-8")
    assert "terminó por un error sin atajar" in registro
    assert "service_controller" in registro


def test_lo_que_fallo_antes_de_tener_log_llega_al_log_del_arranque_siguiente(tmp_path):
    """Después de una actualización falla un import del que depende hasta la
    carpeta de los logs: el rastro queda en el archivo de caídas. Cuando una
    versión posterior lo arregla, lo primero que tiene que quedar en el log es
    por qué el servicio estuvo caído. Y antes del resto de los imports: si el
    que revienta es uno de esos, ningún rastro llegaría nunca al log."""
    caidas = tmp_path / "privada" / service.ARCHIVO_DE_CAIDAS

    assert _correr_como_servicio(tmp_path, "platformdirs").returncode != 0
    assert "platformdirs" in caidas.read_text(encoding="utf-8")
    assert not list((tmp_path / "config").rglob("fiscalberry.log")), "no llegó a tener log"

    _correr_como_servicio(tmp_path, "fiscalberry.common.service_controller")

    (registro,) = (tmp_path / "config").rglob("fiscalberry.log")
    registro = registro.read_text(encoding="utf-8")
    assert registro.index("dejó este rastro") < registro.index("platformdirs") \
        < registro.index("service_controller")
    assert caidas.read_text(encoding="utf-8") == ""


# ---------------------------------------------------------------------------
# Lo que dejó el proceso anterior
# ---------------------------------------------------------------------------

def test_el_rastro_de_la_caida_anterior_pasa_al_log_y_el_archivo_se_vacia(tmp_path, caplog):
    archivo = tmp_path / service.ARCHIVO_DE_CAIDAS
    archivo.write_text("Fatal Python error: Segmentation fault\n\n"
                       "Thread 0x00007f (most recent call first):\n"
                       '  File "bluetooth_printer.py", line 80 in write\n', encoding="utf-8")

    with caplog.at_level(logging.ERROR, logger="AndroidService"):
        service.informar_caida_anterior(str(tmp_path))

    assert "Segmentation fault" in caplog.text
    assert "bluetooth_printer.py" in caplog.text
    assert archivo.read_text(encoding="utf-8") == ""


def test_del_rastro_queda_una_copia_entera(tmp_path, caplog):
    """Al log va recortado si es enorme, y el archivo se vacía para no
    informarlo dos veces: la copia es lo que queda para mirarlo completo."""
    rastro = "Fatal Python error: Segmentation fault\n" + "relleno\n" * 10000
    (tmp_path / service.ARCHIVO_DE_CAIDAS).write_text(rastro, encoding="utf-8")
    (tmp_path / service.ARCHIVO_DE_CAIDAS_ANTERIOR).write_text("el de otra vez", encoding="utf-8")

    with caplog.at_level(logging.ERROR, logger="AndroidService"):
        service.informar_caida_anterior(str(tmp_path))

    assert (tmp_path / service.ARCHIVO_DE_CAIDAS_ANTERIOR).read_text(encoding="utf-8") == rastro
    assert service.ARCHIVO_DE_CAIDAS_ANTERIOR in caplog.text, "el log dice dónde está entero"


def test_si_no_se_puede_guardar_la_copia_el_rastro_se_informa_igual(tmp_path, caplog):
    (tmp_path / service.ARCHIVO_DE_CAIDAS).write_text("Fatal Python error\n", encoding="utf-8")
    (tmp_path / service.ARCHIVO_DE_CAIDAS_ANTERIOR).mkdir()

    with caplog.at_level(logging.ERROR, logger="AndroidService"):
        service.informar_caida_anterior(str(tmp_path))

    assert "Fatal Python error" in caplog.text
    assert (tmp_path / service.ARCHIVO_DE_CAIDAS).read_text(encoding="utf-8") == ""


def test_de_un_error_nativo_llega_al_log_la_senal_y_el_hilo_que_se_cayo(tmp_path, caplog):
    """Con un error nativo de verdad, en un proceso con los hilos que tiene el
    servicio. faulthandler escribe primero la señal y la pila del hilo que se
    cayó y después la de todos los demás: al log iba solo el final."""
    hijo = (
        "import faulthandler, threading\n"
        "from fiscalberry.android.app import service\n"
        "service.registrar_caidas(%r)\n"
        "def ocioso(n=8):\n"
        "    if n: return ocioso(n - 1)\n"
        "    threading.Event().wait(30)\n"
        "for i in range(12):\n"
        "    threading.Thread(target=ocioso, name='hilo-%%d' %% i, daemon=True).start()\n"
        "def imprimir_por_bluetooth():\n"
        "    faulthandler._sigsegv()\n"
        "hilo = threading.Thread(target=imprimir_por_bluetooth, name='impresion')\n"
        "hilo.start(); hilo.join()\n" % str(tmp_path))
    salida = subprocess.run([sys.executable, "-c", hijo], capture_output=True, text=True,
                            env=_entorno_con_src(), timeout=60)
    assert salida.returncode < 0, "tiene que haber muerto por la señal"

    with caplog.at_level(logging.ERROR, logger="AndroidService"):
        service.informar_caida_anterior(str(tmp_path))

    (registro,) = caplog.records
    informado = registro.getMessage()
    assert "Segmentation fault" in informado
    assert "Current thread" in informado
    assert "imprimir_por_bluetooth" in informado


def test_el_rastro_se_informa_una_sola_vez(tmp_path, caplog):
    (tmp_path / service.ARCHIVO_DE_CAIDAS).write_text("Fatal Python error\n", encoding="utf-8")

    with caplog.at_level(logging.ERROR, logger="AndroidService"):
        service.informar_caida_anterior(str(tmp_path))
        service.informar_caida_anterior(str(tmp_path))

    assert caplog.text.count("Fatal Python error") == 1


def test_de_un_rastro_enorme_pasan_el_principio_y_el_final(tmp_path, caplog):
    """El principio es lo que importa (la señal y el hilo que se cayó); el
    final es lo último que se anotó. Se recorta el medio."""
    (tmp_path / service.ARCHIVO_DE_CAIDAS).write_text(
        "Fatal Python error: Segmentation fault\nCurrent thread 0x7f (most recent call first):\n"
        + "del medio\n" * 20000 + "lo último\n", encoding="utf-8")

    with caplog.at_level(logging.ERROR, logger="AndroidService"):
        service.informar_caida_anterior(str(tmp_path))

    (registro,) = caplog.records
    informado = registro.getMessage()
    assert "Segmentation fault" in informado and "Current thread" in informado
    assert informado.rstrip().endswith("lo último")
    assert "recortado" in informado
    assert len(informado) < service.MAXIMO_DEL_RASTRO + 500


def test_sin_rastro_no_dice_nada(tmp_path, caplog):
    (tmp_path / service.ARCHIVO_DE_CAIDAS).write_text("", encoding="utf-8")

    with caplog.at_level(logging.DEBUG, logger="AndroidService"):
        service.informar_caida_anterior(str(tmp_path))
        service.informar_caida_anterior(str(tmp_path / "no-existe"))

    assert caplog.records == []


def test_el_archivo_sigue_sirviendo_despues_de_vaciarlo(tmp_path, monkeypatch):
    """faulthandler lo tiene abierto desde antes: lo que escriba después de
    vaciado tiene que quedar al principio, no detrás de un hueco."""
    ruta = tmp_path / service.ARCHIVO_DE_CAIDAS
    ruta.write_text("caída anterior\n" * 100, encoding="utf-8")
    abierto = open(ruta, "a", encoding="utf-8")
    try:
        service.informar_caida_anterior(str(tmp_path))
        abierto.write("caída nueva\n")
        abierto.flush()
    finally:
        abierto.close()

    assert ruta.read_bytes() == b"ca\xc3\xadda nueva\n"


# ---------------------------------------------------------------------------
# Por qué terminó la vez anterior, según Android
# ---------------------------------------------------------------------------

PROCESO = "com.paxapos.fiscalberry:service_fiscalberryservice"


class _Salida:
    def __init__(self, proceso, motivo, cuando_ms, descripcion=None, estado=0):
        self._datos = (proceso, motivo, cuando_ms, descripcion, estado)

    def getProcessName(self):
        return self._datos[0]

    def getReason(self):
        return self._datos[1]

    def getTimestamp(self):
        return self._datos[2]

    def getDescription(self):
        return self._datos[3]

    def getStatus(self):
        return self._datos[4]


class _Lista:
    def __init__(self, elementos):
        self._elementos = list(elementos)

    def size(self):
        return len(self._elementos)

    def get(self, i):
        return self._elementos[i]


@pytest.fixture
def salidas(monkeypatch):
    equipo = type("Equipo", (), {})()
    equipo.salidas = []
    equipo.consultas = []

    class Actividad:
        def getHistoricalProcessExitReasons(self, paquete, pid, cuantas):
            equipo.consultas.append((paquete, pid, cuantas))
            return _Lista(equipo.salidas)

    class Servicio:
        def getSystemService(self, nombre):
            assert nombre == "activity"
            return Actividad()

        def getPackageName(self):
            return "com.paxapos.fiscalberry"

    monkeypatch.setattr(service, "_servicio", lambda: Servicio())
    monkeypatch.setattr(service, "_nombre_del_proceso", lambda: PROCESO)
    return equipo


def test_deja_en_el_log_por_que_termino_el_servicio_la_vez_anterior(salidas, caplog):
    salidas.salidas = [_Salida(PROCESO, 3, 1797984000000, "low memory kill", 0)]

    with caplog.at_level(logging.INFO, logger="AndroidService"):
        service.informar_salida_anterior(api=34)

    assert "falta de memoria" in caplog.text
    assert "low memory kill" in caplog.text
    assert salidas.consultas == [("com.paxapos.fiscalberry", 0, 10)]


def test_solo_cuenta_la_ultima_salida_del_proceso_del_servicio(salidas, caplog):
    """Android devuelve las de toda la app, la más nueva primero: la pantalla
    también es un proceso de esta app."""
    salidas.salidas = [
        _Salida("com.paxapos.fiscalberry", 10, 1797984300000),
        _Salida(PROCESO, 5, 1797984200000, "SIGSEGV", 11),
        _Salida(PROCESO, 3, 1797984100000),
    ]

    with caplog.at_level(logging.INFO, logger="AndroidService"):
        service.informar_salida_anterior(api=30)

    (registro,) = caplog.records
    assert "error nativo" in registro.getMessage()
    assert "estado 11" in registro.getMessage()


def test_un_motivo_que_android_agregue_despues_no_rompe(salidas, caplog):
    salidas.salidas = [_Salida(PROCESO, 99, 1797984000000)]

    with caplog.at_level(logging.INFO, logger="AndroidService"):
        service.informar_salida_anterior(api=36)

    assert "motivo 99" in caplog.text


@pytest.mark.parametrize("api", [24, 26, 29])
def test_antes_de_android_11_no_se_pregunta(salidas, caplog, api):
    """getHistoricalProcessExitReasons es de API 30."""
    salidas.salidas = [_Salida(PROCESO, 3, 1797984000000)]

    with caplog.at_level(logging.DEBUG, logger="AndroidService"):
        service.informar_salida_anterior(api=api)

    assert salidas.consultas == []
    assert caplog.records == []


def test_la_primera_vez_no_hay_salida_anterior(salidas, caplog):
    with caplog.at_level(logging.INFO, logger="AndroidService"):
        service.informar_salida_anterior(api=34)

    assert caplog.records == []


def test_si_android_falla_al_contestar_el_servicio_arranca_igual(salidas, caplog, monkeypatch):
    def roto():
        raise RuntimeError("jni")

    monkeypatch.setattr(service, "_servicio", roto)

    with caplog.at_level(logging.WARNING, logger="AndroidService"):
        service.informar_salida_anterior(api=34)

    assert "No se pudo leer por qué terminó" in caplog.text


# ---------------------------------------------------------------------------
# La salud, en el log
# ---------------------------------------------------------------------------

BIEN = {"sin_restriccion_de_bateria": True, "segundo_plano_restringido": False,
        "notificaciones": True, "arranque_rechazado": None}


@pytest.fixture
def lecturas(monkeypatch):
    equipo = type("Equipo", (), {})()
    equipo.actual = dict(BIEN)
    equipo.borrados = []
    monkeypatch.setattr(service.salud, "leer_salud", lambda: dict(equipo.actual))
    monkeypatch.setattr(service.salud, "borrar_arranque_rechazado",
                        lambda: equipo.borrados.append(True))
    equipo.primer_plano = True
    monkeypatch.setattr(service, "en_primer_plano", lambda: equipo.primer_plano)
    return equipo


def _de_salud(caplog):
    return [r.getMessage() for r in caplog.records if "Salud en Android" in r.getMessage()]


def test_al_arrancar_la_salud_queda_en_el_log(lecturas, caplog):
    with caplog.at_level(logging.INFO, logger="AndroidService"):
        service.SaludDelServicio().leer()

    (linea,) = _de_salud(caplog)
    assert "sin restricción de batería: sí" in linea
    assert "Sin problemas" in linea


def test_un_problema_queda_explicado_en_el_log(lecturas, caplog):
    lecturas.actual["segundo_plano_restringido"] = True

    with caplog.at_level(logging.INFO, logger="AndroidService"):
        service.SaludDelServicio().leer()

    (linea,) = _de_salud(caplog)
    assert "Android puede cortar el servicio" in linea
    assert salud.EXPLICACIONES[salud.SEGUNDO_PLANO] in linea


def test_mientras_no_cambia_no_se_repite(lecturas, caplog):
    """Se lee en cada publicación del estado, cada 5 segundos."""
    del_servicio = service.SaludDelServicio()

    with caplog.at_level(logging.INFO, logger="AndroidService"):
        del_servicio.leer()
        for _ in range(20):
            assert del_servicio.leer() == BIEN

    assert len(_de_salud(caplog)) == 1


def test_cuando_cambia_vuelve_a_quedar_en_el_log(lecturas, caplog):
    del_servicio = service.SaludDelServicio()

    with caplog.at_level(logging.INFO, logger="AndroidService"):
        del_servicio.leer()
        lecturas.actual["segundo_plano_restringido"] = True
        del_servicio.leer()
        del_servicio.leer()
        lecturas.actual["segundo_plano_restringido"] = False
        del_servicio.leer()

    lineas = _de_salud(caplog)
    assert len(lineas) == 3
    assert "Restringido" in lineas[1]
    assert "Sin problemas" in lineas[2]


def test_lo_que_devuelve_es_lo_que_se_publica(lecturas):
    lecturas.actual["notificaciones"] = False
    del_servicio = service.SaludDelServicio()

    assert del_servicio.leer() == lecturas.actual
    assert del_servicio.ultima == lecturas.actual


RECHAZO = {"ts": 1797984000.0, "origen": "vigia",
           "motivo": "ForegroundServiceStartNotAllowedException: no permitido"}


def test_un_arranque_rechazado_queda_en_el_log_y_se_borra_la_marca(lecturas, caplog):
    """El Java la escribe y no la borra nunca: con el servicio ya corriendo
    dejó de ser un problema."""
    lecturas.actual["arranque_rechazado"] = dict(RECHAZO)
    del_servicio = service.SaludDelServicio()

    with caplog.at_level(logging.INFO, logger="AndroidService"):
        publicado = del_servicio.leer()

    assert "ForegroundServiceStartNotAllowedException" in _de_salud(caplog)[0]
    assert lecturas.borrados == [True]
    assert publicado["arranque_rechazado"] is None, "la pantalla no lo muestra como pendiente"


def test_borrar_la_marca_no_cuenta_como_un_cambio_de_salud(lecturas, caplog):
    lecturas.actual["arranque_rechazado"] = dict(RECHAZO)
    del_servicio = service.SaludDelServicio()

    with caplog.at_level(logging.INFO, logger="AndroidService"):
        del_servicio.leer()
        lecturas.actual["arranque_rechazado"] = None     # ya la borró
        del_servicio.leer()

    assert len(_de_salud(caplog)) == 1


def test_un_rechazo_que_aparece_con_el_servicio_corriendo_tambien_se_borra(lecturas, caplog):
    """La pantalla pidió iniciar el servicio desde segundo plano y Android se
    negó, pero el servicio ya estaba andando."""
    del_servicio = service.SaludDelServicio()

    with caplog.at_level(logging.INFO, logger="AndroidService"):
        del_servicio.leer()
        lecturas.actual["arranque_rechazado"] = dict(RECHAZO)
        del_servicio.leer()

    assert len(_de_salud(caplog)) == 2
    assert lecturas.borrados == [True]


def test_un_arranque_que_android_no_dejo_en_primer_plano_no_se_da_por_bueno(lecturas):
    """Con la batería en "Restringido" Android ignora el paso a primer plano:
    el Java deja arrancar el servicio (imprime mientras la app se vea) y anota
    el rechazo a propósito. Que el servicio corra no lo vuelve historia."""
    lecturas.primer_plano = False
    lecturas.actual["arranque_rechazado"] = dict(RECHAZO, origen="servicio")
    del_servicio = service.SaludDelServicio()

    publicado = del_servicio.leer()

    assert lecturas.borrados == []
    assert publicado["arranque_rechazado"] == lecturas.actual["arranque_rechazado"]
    assert service.salud.ARRANQUE_RECHAZADO in service.salud.problemas(del_servicio.ultima)


def test_si_no_se_sabe_si_esta_en_primer_plano_la_marca_se_borra(lecturas):
    lecturas.primer_plano = None
    lecturas.actual["arranque_rechazado"] = dict(RECHAZO)

    service.SaludDelServicio().leer()

    assert lecturas.borrados == [True]


def test_sin_rechazo_no_hay_nada_que_borrar(lecturas):
    service.SaludDelServicio().leer()

    assert lecturas.borrados == []
