# coding=utf-8
"""
El código Python del APK se desempaqueta de a un proceso por vez.

En Android la app son dos procesos: la pantalla y el servicio de impresión. El
código Python viaja empaquetado adentro del APK y se desempaqueta al almacenamiento
privado la primera vez que corre cada versión (borrar la carpeta `files/app`
entera y volver a extraer todo: varios segundos). En la variante de Google Play
lo hacen los dos procesos, porque después de una actualización el servicio
arranca solo, sin la pantalla.

El problema: alguien actualiza la app desde Play y toca "Abrir" apenas termina.
El servicio ya está desempaquetando y la pantalla empieza a hacer lo mismo sobre
la misma carpeta: una borra lo que la otra acaba de extraer, y el que termina
primero arranca Python sobre archivos que el otro todavía está reescribiendo
(un .so truncado mientras está en uso es un cierre inesperado de la app).

Por eso los dos pasan por `Desempaquetado.desempaquetar()`, que toma un candado
entre procesos: el segundo espera a que termine el primero y después no tiene
nada que hacer. La pantalla de python-for-android se modifica al compilar
(p4a_hooks/play_manifest_hook.py) para que también pase por ahí.

El candado es Java: se prueba con dos procesos Java de verdad (hace falta un
JDK; sin JDK esos tests se saltean) y dobles de las clases de Android
(tests/android_java).
"""

import importlib.util
import os
import shutil
import subprocess

import pytest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FUENTES_ANDROID = os.path.join(RAIZ, "android_src", "com", "paxapos", "fiscalberry")
DOBLES = os.path.join(RAIZ, "tests", "android_java")

# Lo que hace la pantalla de python-for-android v2026.05.09 (PythonActivity.java).
PYTHON_ACTIVITY_P4A = """\
    private class UnpackFilesTask extends AsyncTask<String, Void, String> {
        @Override
        protected String doInBackground(String... params) {
            File app_root_file = new File(params[0]);
            Log.v(TAG, "Ready to unpack");
            PythonUtil.unpackAsset(mActivity, "private", app_root_file, true);
            PythonUtil.unpackPyBundle(
                    mActivity,
                    getApplicationInfo().nativeLibraryDir + "/" + "libpybundle",
                    app_root_file,
                    false);
            return null;
        }

        @Override
        protected void onPostExecute(String result) {
            mActivity.finishLoad();
            mActivity.showLoadingScreen(getLoadingScreen());
        }
    }
"""


@pytest.fixture(scope="module")
def hook():
    ruta = os.path.join(RAIZ, "p4a_hooks", "play_manifest_hook.py")
    spec = importlib.util.spec_from_file_location("play_manifest_hook", ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def _fuente(nombre):
    with open(os.path.join(FUENTES_ANDROID, nombre), encoding="utf-8") as archivo:
        return archivo.read()


# ---------------------------------------------------------------------------
# La pantalla (python-for-android) pasa por el mismo lugar que el servicio
# ---------------------------------------------------------------------------

def test_la_pantalla_desempaqueta_con_el_candado(hook):
    java = hook.parchear_python_activity(PYTHON_ACTIVITY_P4A)

    assert "com.paxapos.fiscalberry.Desempaquetado.desempaquetar(mActivity);" in java
    assert "PythonUtil.unpack" not in java, "no puede quedar un desempaquetado sin candado"


def test_el_resto_de_la_pantalla_no_se_toca(hook):
    java = hook.parchear_python_activity(PYTHON_ACTIVITY_P4A)

    esperado = PYTHON_ACTIVITY_P4A.replace(
        """PythonUtil.unpackAsset(mActivity, "private", app_root_file, true);
            PythonUtil.unpackPyBundle(
                    mActivity,
                    getApplicationInfo().nativeLibraryDir + "/" + "libpybundle",
                    app_root_file,
                    false);""",
        "com.paxapos.fiscalberry.Desempaquetado.desempaquetar(mActivity);")
    assert esperado != PYTHON_ACTIVITY_P4A
    assert java == esperado


def test_modificar_la_pantalla_dos_veces_da_lo_mismo(hook):
    """El build de prueba y el de release usan el mismo dist: el hook corre dos veces."""
    una_vez = hook.parchear_python_activity(PYTHON_ACTIVITY_P4A)

    assert hook.parchear_python_activity(una_vez) == una_vez


def test_si_python_for_android_cambia_el_build_se_entera(hook):
    """Un APK donde la pantalla quedó sin el candado no tiene que publicarse:
    mejor que el build falle y alguien revise la versión nueva de p4a."""
    otra_version = PYTHON_ACTIVITY_P4A.replace("PythonUtil.unpackAsset", "Unpacker.unpack")

    with pytest.raises(ValueError):
        hook.parchear_python_activity(otra_version)


def test_el_servicio_desempaqueta_con_el_mismo_candado():
    java = _fuente("FiscalberryService.java")

    assert "Desempaquetado.desempaquetar(this)" in java
    assert "PythonUtil.unpack" not in java, "el servicio no puede desempaquetar por su cuenta"


# ---------------------------------------------------------------------------
# El candado, con dos procesos de verdad
# ---------------------------------------------------------------------------

JDK = shutil.which("javac") and shutil.which("java")
con_jdk = pytest.mark.skipif(not JDK, reason="hace falta un JDK (javac y java)")


@pytest.fixture(scope="module")
def clases(tmp_path_factory):
    """Compila Desempaquetado.java (el real) contra los dobles de Android.

    El servicio va también porque uno de los dobles lo usa
    (ver test_servicio_android_reinicio.py)."""
    salida = tmp_path_factory.mktemp("clases")
    fuentes = [os.path.join(FUENTES_ANDROID, "Desempaquetado.java"),
               os.path.join(FUENTES_ANDROID, "FiscalberryService.java")]
    for carpeta, _, archivos in os.walk(DOBLES):
        fuentes += [os.path.join(carpeta, a) for a in archivos if a.endswith(".java")]
    resultado = subprocess.run(["javac", "-nowarn", "-d", str(salida)] + fuentes,
                               capture_output=True, text=True)
    assert resultado.returncode == 0, resultado.stderr
    return str(salida)


def _proceso(clases, archivos, nombre, demora_ms, espera_maxima_ms=None):
    orden = ["java", "-cp", clases, "com.paxapos.fiscalberry.PruebaDesempaquetado",
             str(archivos), nombre, str(demora_ms)]
    if espera_maxima_ms is not None:
        orden.append(str(espera_maxima_ms))
    return subprocess.Popen(orden, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def _terminar(*procesos):
    for proceso in procesos:
        _, errores = proceso.communicate(timeout=120)
        assert proceso.returncode == 0, errores


def _diario(archivos):
    ruta = archivos / "diario.txt"
    return ruta.read_text().split("\n")[:-1] if ruta.exists() else []


def _empezo_a_extraer(archivos):
    return any(linea.startswith("empieza") for linea in _diario(archivos))


def _esperar(condicion, segundos=60):
    import time

    hasta = time.monotonic() + segundos
    while not condicion():
        assert time.monotonic() < hasta, "no pasó a tiempo"
        time.sleep(0.02)


@con_jdk
def test_un_proceso_solo_desempaqueta_el_codigo_y_las_librerias(clases, tmp_path):
    _terminar(_proceso(clases, tmp_path, "servicio", 10))

    assert _diario(tmp_path) == ["empieza codigo servicio", "termina codigo servicio",
                                 "empieza librerias servicio", "termina librerias servicio"]


@con_jdk
def test_con_todo_al_dia_no_se_extrae_nada(clases, tmp_path):
    _terminar(_proceso(clases, tmp_path, "servicio", 10))
    _terminar(_proceso(clases, tmp_path, "pantalla", 10))

    assert not [linea for linea in _diario(tmp_path) if "pantalla" in linea]


@con_jdk
def test_la_pantalla_espera_al_servicio_y_no_vuelve_a_extraer(clases, tmp_path):
    """Actualizar y tocar "Abrir": el servicio ya está desempaquetando."""
    servicio = _proceso(clases, tmp_path, "servicio", 1500)
    _esperar(lambda: _empezo_a_extraer(tmp_path))

    pantalla = _proceso(clases, tmp_path, "pantalla", 1500)
    _terminar(servicio, pantalla)

    assert _diario(tmp_path) == ["empieza codigo servicio", "termina codigo servicio",
                                 "empieza librerias servicio", "termina librerias servicio"]


@con_jdk
def test_el_servicio_espera_a_la_pantalla_igual(clases, tmp_path):
    """Al revés: el aviso de actualización llega con la pantalla ya abierta."""
    pantalla = _proceso(clases, tmp_path, "pantalla", 1500)
    _esperar(lambda: _empezo_a_extraer(tmp_path))

    servicio = _proceso(clases, tmp_path, "servicio", 1500)
    _terminar(pantalla, servicio)

    assert [linea for linea in _diario(tmp_path) if "servicio" in linea] == []


@con_jdk
def test_si_el_que_desempaquetaba_muere_el_otro_sigue(clases, tmp_path):
    """Android puede matar un proceso en cualquier momento: el candado se suelta
    solo y el que esperaba hace el trabajo completo."""
    servicio = _proceso(clases, tmp_path, "servicio", 60000)
    _esperar(lambda: _empezo_a_extraer(tmp_path))
    pantalla = _proceso(clases, tmp_path, "pantalla", 10)

    servicio.kill()
    servicio.communicate()
    _terminar(pantalla)

    assert "termina librerias pantalla" in _diario(tmp_path)


@con_jdk
def test_la_espera_tiene_un_tope(clases, tmp_path):
    """Si el otro proceso no termina nunca, no se puede dejar al usuario mirando
    la pantalla de carga para siempre: pasado el tope se sigue sin candado, que
    es lo que hacía la app antes de tenerlo."""
    servicio = _proceso(clases, tmp_path, "servicio", 60000)
    _esperar(lambda: _empezo_a_extraer(tmp_path))

    pantalla = _proceso(clases, tmp_path, "pantalla", 10, espera_maxima_ms=300)
    try:
        _terminar(pantalla)
    finally:
        servicio.kill()
        servicio.communicate()

    assert "termina librerias pantalla" in _diario(tmp_path)


def test_el_candado_no_esta_en_la_carpeta_que_se_borra():
    """python-for-android borra `files/app` entera antes de extraer: un candado
    ahí adentro desaparecería en manos de quien lo tiene."""
    java = _fuente("Desempaquetado.java")

    assert 'new File(privado, ARCHIVO_CANDADO)' in java
    assert 'File privado = contexto.getFilesDir();' in java
