# coding=utf-8
"""
El workflow que publica los releases (.github/workflows/build-release.yml): qué
APK sale, quién puede publicar y quién ve la clave de firma.

La firma de Windows está en test_firma_windows.py y el instalador en
test_windows_installer.py.
"""

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import zipfile

import pytest
import yaml

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAMA = "github.ref == 'refs/heads/v3.0.x'"


@pytest.fixture(scope="module")
def workflow():
    with open(os.path.join(RAIZ, ".github", "workflows", "build-release.yml"),
              encoding="utf-8") as archivo:
        return yaml.safe_load(archivo)


@pytest.fixture(scope="module")
def android(workflow):
    return workflow["jobs"]["build-android"]


def _paso(job, nombre):
    return next(paso for paso in job["steps"] if paso.get("name") == nombre)


def _orden(job):
    return [paso.get("name") for paso in job["steps"]]


def _correr(comandos, carpeta, **entorno):
    """El paso tal cual está en el workflow, como lo corre GitHub (bash -e)."""
    path = os.path.dirname(sys.executable) + os.pathsep + os.environ["PATH"]
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", comandos], cwd=str(carpeta),
        env=dict(os.environ, PATH=path, RUNNER_TEMP=str(carpeta / "temp"), **entorno),
        capture_output=True, text=True)


# ---------------------------------------------------------------------------
# Qué APK sale
# ---------------------------------------------------------------------------

BIBLIOTECAS = ("socketio", "engineio", "websocket", "paho/mqtt/client", "pika", "requests", "certifi")


def _apk(ruta, extra):
    """Un APK con el paquete de Python como lo arma python-for-android: cada
    carpeta antes de su primer archivo, y con el modo de fábrica de TarInfo
    (0644, sin permiso de entrada)."""
    archivos = {b + ".py": "" for b in BIBLIOTECAS}
    archivos.update(extra)
    paquete = io.BytesIO()
    with tarfile.open(fileobj=paquete, mode="w:gz") as tar:
        carpetas = set()
        for nombre, contenido in sorted(archivos.items(), key=lambda a: a[0].count("/")):
            nombre = "_python_bundle/site-packages/" + nombre
            partes = nombre.split("/")[:-1]
            for i in range(1, len(partes) + 1):
                carpeta = "/".join(partes[:i])
                if carpeta not in carpetas:
                    carpetas.add(carpeta)
                    miembro = tarfile.TarInfo(carpeta)
                    miembro.type = tarfile.DIRTYPE
                    tar.addfile(miembro)
            miembro = tarfile.TarInfo(nombre)
            miembro.size = len(contenido)
            tar.addfile(miembro, io.BytesIO(contenido.encode()))
    with zipfile.ZipFile(ruta, "w") as z:
        z.writestr("AndroidManifest.xml", "")
        for abi in ("arm64-v8a", "armeabi-v7a"):
            z.writestr("lib/%s/libpybundle.so" % abi, paquete.getvalue())


@pytest.mark.skipif(not shutil.which("unzip"), reason="hace falta unzip")
@pytest.mark.parametrize("extra, sirve", [
    ({}, True),
    ({"socketio.py": "import bidict", "bidict.py": "import typing_extensions"}, False),
])
def test_un_apk_que_no_puede_importar_las_conexiones_no_se_publica(android, tmp_path, extra, sirve):
    """v3.6.8, v3.6.9 y v3.7.0 compilaron bien y no podían importar socketio:
    faltaba una biblioteca y nada miraba el APK terminado."""
    (tmp_path / "temp").mkdir()
    _apk(str(tmp_path / "fiscalberry-android-gui.apk"), extra)
    paso = _paso(android, "Controlar que el APK pueda importar las conexiones")

    resultado = _correr(paso["run"], tmp_path)

    assert (resultado.returncode == 0) is sirve, resultado.stdout + resultado.stderr
    if not sirve:
        assert "typing_extensions" in resultado.stderr


def test_el_apk_se_controla_antes_de_dejarlo_para_publicar(android):
    orden = _orden(android)
    assert (orden.index("Find and rename APK")
            < orden.index("Controlar que el APK pueda importar las conexiones")
            < orden.index("Upload Android Artifact"))


def test_el_apk_lleva_las_versiones_de_conexion_fijadas(android, tmp_path):
    """Ruta absoluta, porque p4a corre pip desde su carpeta de build; y solo si
    el archivo está, porque completar_tag compila tags que no lo traen."""
    comandos = _paso(android, "Build Android APK")["run"]
    lineas = [linea for linea in comandos.splitlines() if "PIP_CONSTRAINT" in linea]
    assert len(lineas) == 1 and comandos.index("PIP_CONSTRAINT") < comandos.index("buildozer -v android")
    bloque = re.search(r"^( *)VERSIONES=.*?^\1fi$", comandos, re.S | re.M).group(0)
    mostrar = bloque + '\necho "PIP_CONSTRAINT=${PIP_CONSTRAINT:-}"'

    sin_archivo = _correr(mostrar, tmp_path, GITHUB_WORKSPACE=str(tmp_path))
    con_archivo = _correr(mostrar, tmp_path, GITHUB_WORKSPACE=RAIZ)

    assert sin_archivo.stdout.strip().splitlines()[-1] == "PIP_CONSTRAINT="
    fijadas = con_archivo.stdout.strip().splitlines()[-1].partition("=")[2]
    assert os.path.isabs(fijadas) and os.path.samefile(
        fijadas, os.path.join(RAIZ, "build_tools", "versiones_de_conexion.txt"))


# ---------------------------------------------------------------------------
# Nada se publica sin haberlo abierto
# ---------------------------------------------------------------------------

def test_sin_todas_las_pruebas_en_verde_no_se_publica_nada(workflow):
    """v3.7.0 se publicó y no pasaba del ícono. `always()`, `!cancelled()` o
    `continue-on-error` dejarían salir un release con algo roto."""
    jobs = workflow["jobs"]
    assert {"tests", "build-linux", "build-windows", "build-android",
            "probar-android"} <= set(jobs["create-release"]["needs"])
    assert "probar-android" in jobs["completar-release"]["needs"]
    for job in ("create-release", "completar-release", "probar-android"):
        assert not re.search(r"always\(|cancelled\(|failure\(", jobs[job].get("if", "")), job
    for job in ("build-linux", "build-windows", "build-android", "probar-android"):
        assert "continue-on-error" not in yaml.safe_dump(jobs[job]), job


def test_se_prueba_el_mismo_apk_que_se_publica(workflow):
    probar = workflow["jobs"]["probar-android"]
    subido = _paso(workflow["jobs"]["build-android"], "Upload Android Artifact")["with"]["name"]
    publicado = _paso(workflow["jobs"]["create-release"], "Download Android Artifact")["with"]["name"]
    assert probar["with"]["artefacto"] == subido == publicado

    with open(os.path.join(RAIZ, probar["uses"]), encoding="utf-8") as archivo:
        prueba = yaml.safe_load(archivo)["jobs"]["emulador"]
    # Android 11 es el de las tablets de los locales.
    equipos = re.search(r"&& '(\[.*?\])'", prueba["strategy"]["matrix"]["equipo"]).group(1)
    assert json.loads(equipos) == [{"api": 30, "abi": "armeabi-v7a"}, {"api": 34, "abi": "arm64-v8a"}]
    emulador = _paso(prueba, "Probar en el emulador")
    assert re.search(r"@[0-9a-f]{40}$", emulador["uses"])
    assert "VARIANTE=github" in emulador["with"]["script"]
    # La app no puede llegar al PaxaPos de verdad.
    assert "-dns-server 192.0.2.1" in emulador["with"]["emulator-options"]


FALTA = "ModuleNotFoundError: No module named 'typing_extensions'\n"


@pytest.mark.parametrize("artefacto, codigo, fallas, logcat, pasa", [
    ("fiscalberry-android-gui", "0", "", "", True),
    ("fiscalberry-android-gui", "1", "la pantalla no abrió: quedó en el ícono\n", FALTA, False),
    # El control con v3.7.0: tiene que fallar, y por eso y no por otra cosa.
    ("", "1", "la pantalla no abrió: quedó en el ícono\n", FALTA, True),
    ("", "1", "la pantalla no abrió: quedó en el ícono\n", "Fatal signal 4 (SIGILL)\n", False),
    ("", "1", "el APK no instala en Android API 30\n", "", False),
    ("", "0", "", "", False),
])
def test_el_resultado_del_emulador_decide(tmp_path, artefacto, codigo, fallas, logcat, pasa):
    with open(os.path.join(RAIZ, ".github", "workflows", "probar-apk-android.yml"),
              encoding="utf-8") as archivo:
        paso = _paso(yaml.safe_load(archivo)["jobs"]["emulador"], "Resultado")
    (tmp_path / "codigo.txt").write_text(codigo + "\n")
    (tmp_path / "resultado-emulador").mkdir()
    (tmp_path / "resultado-emulador" / "fallas.txt").write_text(fallas, encoding="utf-8")
    (tmp_path / "resultado-emulador" / "logcat-pantalla.txt").write_text(logcat, encoding="utf-8")

    resultado = _correr(paso["run"], tmp_path, ARTEFACTO=artefacto)

    assert (resultado.returncode == 0) is pasa, resultado.stdout + resultado.stderr


def test_los_binarios_de_linux_se_abren_antes_de_dejarlos_para_publicar(workflow):
    orden = _orden(workflow["jobs"]["build-linux"])
    assert (orden.index("Package Linux Binaries")
            < orden.index("Probar que los binarios de Linux arrancan")
            < orden.index("Upload Linux GUI Artifact"))


# ---------------------------------------------------------------------------
# La suite que tiene que pasar antes (tests.yml)
# ---------------------------------------------------------------------------

def test_la_suite_corre_una_vez_por_commit_y_no_se_corta_la_de_un_release():
    """Con un PR abierto corría dos veces enteras por commit, y la del commit
    viejo seguía ocupando runners. El release llama a este workflow: su corrida,
    y las de v3.0.x, no las puede cancelar otra."""
    with open(os.path.join(RAIZ, ".github", "workflows", "tests.yml"), encoding="utf-8") as archivo:
        tests = yaml.safe_load(archivo)
    grupo = tests["concurrency"]["group"]
    assert tests["concurrency"]["cancel-in-progress"] is True
    assert ("(github.event_name == 'workflow_dispatch' || github.ref == 'refs/heads/v3.0.x') "
            "&& github.run_id ||") in grupo
    assert "github.event.pull_request.head.ref || github.ref_name" in grupo
    assert "github.event.pull_request.head.repo.full_name || github.repository" in grupo
    assert tests["permissions"] == {"contents": "read"}


# ---------------------------------------------------------------------------
# Quién puede publicar
# ---------------------------------------------------------------------------

def test_solo_se_publica_desde_la_rama_de_release(workflow):
    """"Run workflow" se puede tocar sobre cualquier rama: desde una de trabajo
    con una versión sin tag salía un release público con código sin mergear, y
    los equipos de escritorio se actualizan solos."""
    assert workflow[True]["push"]["branches"] == ["v3.0.x"]
    for job in ("create-release", "completar-release"):
        condicion = workflow["jobs"][job]["if"]
        assert RAMA in condicion and "||" not in condicion, job


@pytest.mark.parametrize("rama, tag, sigue", [
    ("refs/heads/v3.0.x", "v3.6.7", True),
    ("refs/heads/otra", "v3.6.7", False),
    ("refs/heads/otra", "", True),
])
def test_completar_desde_otra_rama_corta_antes_de_compilar(workflow, tmp_path, rama, tag, sigue):
    paso = _paso(workflow["jobs"]["version"], "Controlar la rama")
    assert _orden(workflow["jobs"]["version"]).index("Controlar la rama") == 0

    resultado = _correr(paso["run"], tmp_path, GITHUB_REF=rama, COMPLETAR_TAG=tag)

    assert (resultado.returncode == 0) is sigue, resultado.stdout


def test_solo_los_jobs_que_publican_pueden_escribir_en_el_repositorio(workflow):
    assert workflow["permissions"] == {"contents": "read"}
    escriben = {nombre for nombre, job in workflow["jobs"].items()
                if (job.get("permissions") or {}).get("contents") == "write"}
    assert escriben == {"create-release", "completar-release"}


def test_las_acciones_de_terceros_van_fijas_a_un_commit(workflow):
    """Una etiqueta o una rama las puede mover su dueño, y estas reciben las
    credenciales de firma o el permiso para publicar."""
    usadas = [paso["uses"] for job in workflow["jobs"].values()
              for paso in job.get("steps", []) if "uses" in paso]
    de_terceros = [accion for accion in usadas if not accion.startswith("actions/")]
    assert de_terceros
    for accion in de_terceros:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", accion), accion


# ---------------------------------------------------------------------------
# La firma del APK
# ---------------------------------------------------------------------------

def test_la_clave_de_android_solo_la_ve_el_paso_que_firma(android):
    """El build instala y corre paquetes de internet: compila sin firmar."""
    con_secretos = [paso.get("name") for paso in android["steps"]
                    if re.search(r"\$\{\{ *secrets\.", yaml.safe_dump(paso, width=10000))]
    assert con_secretos == ["Firmar el APK"]
    assert "P4A_RELEASE" not in yaml.safe_dump(android)
    orden = _orden(android)
    assert (orden.index("Build Android APK") < orden.index("Firmar el APK")
            < orden.index("Verificar firma del APK") < orden.index("Upload Android Artifact"))


@pytest.fixture
def sdk(tmp_path):
    """zipalign y apksigner de mentira: copian el APK y anotan cómo los llaman."""
    carpeta = tmp_path / "sdk" / "build-tools" / "35.0.0"
    carpeta.mkdir(parents=True)
    (carpeta / "zipalign").write_text('#!/bin/bash\ncp "${@: -2:1}" "${@: -1}"\n')
    (carpeta / "apksigner").write_text(
        '#!/bin/bash\n'
        '[ "$CLAVE_DEL_KEYSTORE" = buena ] || { echo "keystore password was incorrect" >&2; exit 2; }\n'
        'while [ $# -gt 1 ]; do\n'
        '  case "$1" in --ks) test -s "$2" ;; --out) SALIDA="$2" ;; esac; shift\n'
        'done\n'
        '{ cat "$1"; echo firmado; } > "$SALIDA"\n')
    for herramienta in carpeta.iterdir():
        herramienta.chmod(0o755)
    (tmp_path / "temp").mkdir()
    (tmp_path / "fiscalberry-android-gui.apk").write_text("apk\n")
    return tmp_path


@pytest.mark.parametrize("clave, firma", [("buena", True), ("mala", False), ("", False)])
def test_el_keystore_no_queda_en_disco(android, sdk, clave, firma):
    resultado = _correr(_paso(android, "Firmar el APK")["run"], sdk, ANDROID_HOME=str(sdk / "sdk"),
                        KEYSTORE_BASE64="a2V5c3RvcmU=", CLAVE_DEL_KEYSTORE=clave)

    assert (resultado.returncode == 0) is firma, resultado.stdout + resultado.stderr
    assert ("firmado" in (sdk / "fiscalberry-android-gui.apk").read_text()) is firma
    assert not list((sdk / "temp").glob("*.keystore"))
    if not firma:
        assert resultado.stdout + resultado.stderr, "tiene que decir por qué no firmó"
