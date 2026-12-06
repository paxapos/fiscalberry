# coding=utf-8
"""
El servicio de Android cuando Android lo vuelve a levantar por su cuenta.

El servicio de impresión es "sticky": si su proceso muere (falta de memoria, un
error), Android lo reinicia solo, sin que nadie abra la app. Ese reinicio tenía
dos problemas en FiscalberryService.java:

1. python-for-android lo arranca igual que cuando lo inicia la app. En un
   equipo sin vincular el servicio quedaba entonces "esperando la vinculación"
   para siempre, con su notificación fija: justo lo que se evita al prender el
   equipo (ver test_servicio_android_arranque.py). Ahora un reinicio de Android
   se marca como iniciado por el sistema.

2. Desde Android 12 una app en segundo plano no puede pasar un servicio a
   primer plano, salvo que el usuario le haya dado "sin restricciones de
   batería". Sin ese permiso, el reinicio terminaba en una excepción sin
   atender: la app se cerraba con error, Android reintentaba y se volvía a
   cerrar. Ahora el servicio se detiene sin error y no arranca Python: vuelve a
   imprimir cuando alguien abre la app.

Es Java: se prueba compilando la clase real contra dobles de Android y de
python-for-android (tests/android_java). Sin JDK estos tests se saltean.
"""

import os
import re
import shutil
import subprocess

import pytest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FUENTES_ANDROID = os.path.join(RAIZ, "android_src", "com", "paxapos", "fiscalberry")
DOBLES = os.path.join(RAIZ, "tests", "android_java")
SERVICIO_PY = os.path.join(RAIZ, "src", "fiscalberry", "android", "app", "service.py")


def _iniciado_por_el_sistema():
    """La palabra con que Python reconoce un arranque del sistema, leída del
    fuente: importar el módulo del servicio arrastra todas las dependencias de
    la app, y estos tests también corren en el workflow que compila el APK,
    que instala lo mínimo."""
    with open(SERVICIO_PY, encoding="utf-8") as fuente:
        return re.search(r'^INICIADO_POR_EL_SISTEMA = "([^"]+)"$', fuente.read(), re.M).group(1)


JDK = shutil.which("javac") and shutil.which("java")
pytestmark = pytest.mark.skipif(not JDK, reason="hace falta un JDK (javac y java)")


@pytest.fixture(scope="module")
def clases(tmp_path_factory):
    """Compila el servicio real (y el candado que usa) contra los dobles."""
    salida = tmp_path_factory.mktemp("clases")
    fuentes = [os.path.join(FUENTES_ANDROID, "FiscalberryService.java"),
               os.path.join(FUENTES_ANDROID, "Desempaquetado.java")]
    for carpeta, _, archivos in os.walk(DOBLES):
        fuentes += [os.path.join(carpeta, a) for a in archivos if a.endswith(".java")]
    resultado = subprocess.run(["javac", "-nowarn", "-d", str(salida)] + fuentes,
                               capture_output=True, text=True)
    assert resultado.returncode == 0, resultado.stderr
    return str(salida)


def _servicio(clases, carpeta, caso):
    """Lo que hizo el servicio, en orden (la lista que imprime PruebaServicio)."""
    resultado = subprocess.run(
        ["java", "-cp", clases, "com.paxapos.fiscalberry.PruebaServicio", str(carpeta), caso],
        capture_output=True, text=True, timeout=120)
    assert resultado.returncode == 0, resultado.stderr
    return resultado.stdout.split()


def test_iniciado_por_la_app_arranca_como_siempre(clases, tmp_path):
    pasos = _servicio(clases, tmp_path, "app")

    assert "argumento=" in pasos
    assert "primer" in pasos and "python" in pasos      # "primer plano"
    assert "stopSelf" not in pasos


def test_un_reinicio_de_android_cuenta_como_iniciado_por_el_sistema(clases, tmp_path):
    pasos = _servicio(clases, tmp_path, "reinicio")

    assert "argumento=" + _iniciado_por_el_sistema() in pasos
    assert "python" in pasos


def test_si_android_no_lo_deja_pasar_a_primer_plano_se_detiene_sin_error(clases, tmp_path):
    """El proceso de prueba termina bien (código 0): la excepción no se escapa."""
    pasos = _servicio(clases, tmp_path, "reinicio-denegado")

    assert "stopSelf" in pasos
    assert "primer" not in pasos


def test_el_servicio_y_el_receptor_usan_la_misma_palabra_que_python():
    for archivo in ("FiscalberryService.java", "BootReceiver.java"):
        with open(os.path.join(FUENTES_ANDROID, archivo), encoding="utf-8") as fuente:
            assert '"%s"' % _iniciado_por_el_sistema() in fuente.read(), archivo
