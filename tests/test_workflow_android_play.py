# coding=utf-8
"""
El workflow que compila y prueba la variante de Google Play
(.github/workflows/android-play.yml): cuándo corre, qué prueba y cuándo deja
salir un App Bundle firmado.

Son reglas que nadie ve romperse: un workflow que deja de dispararse no falla,
simplemente no corre.
"""

import base64
import fnmatch
import os
import re
import shutil
import subprocess
import zipfile

import pytest
import yaml

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope="module")
def workflow():
    ruta = os.path.join(RAIZ, ".github", "workflows", "android-play.yml")
    with open(ruta, encoding="utf-8") as archivo:
        return yaml.safe_load(archivo)


@pytest.fixture(scope="module")
def disparadores(workflow):
    # PyYAML lee la clave `on:` como el booleano True.
    return workflow[True]


def _cubierto(ruta, patrones):
    return any(fnmatch.fnmatch(ruta, patron.replace("/**", "/*")) for patron in patrones)


def _comandos(job):
    return "\n".join(str(paso.get("run", "")) + "\n" + str((paso.get("with") or {}).get("script", ""))
                     for paso in job["steps"])


@pytest.mark.parametrize("ruta", [
    "src/fiscalberry/android/app/service.py",
    "src/fiscalberry/common/fiscalberry_sio.py",
    "src/fiscalberry/common/rabbitmq/consumer.py",
    "src/fiscalberry/ui/fiscalberry_app.py",
    "src/main.py",
    "requirements.txt",
    "requirements.kivy.txt",
    "buildozer.play.android.spec",
    "p4a_hooks/play_manifest_hook.py",
    "android_src/com/paxapos/fiscalberry/Vigia.java",
    "build_tools/versiones_de_conexion.txt",
    "build_tools/servidores_de_prueba/pasarela.py",
    ".github/workflows/android-play.yml",
])
def test_un_cambio_en_lo_que_va_adentro_del_apk_dispara_el_workflow(disparadores, ruta):
    """Antes solo corría si cambiaba el build: se podía romper la conexión del
    servicio en Android sin que ningún APK se compilara ni se probara."""
    assert _cubierto(ruta, disparadores["push"]["paths"]), ruta


@pytest.mark.parametrize("ruta", ["docs/android-google-play.md", "README.md",
                                  "build_tools/win_version_info.py"])
def test_lo_que_no_toca_al_apk_no_gasta_media_hora_de_build(disparadores, ruta):
    assert not _cubierto(ruta, disparadores["push"]["paths"]), ruta


def test_corre_en_los_pull_requests_a_la_rama_de_trabajo_con_las_mismas_rutas(disparadores):
    assert disparadores["pull_request"]["branches"] == ["v3.0.x"]
    assert disparadores["pull_request"]["paths"] == disparadores["push"]["paths"]


def test_el_push_y_el_pull_request_de_una_rama_no_corren_los_dos_enteros(workflow):
    grupo = workflow["concurrency"]["group"]
    assert "github.event.pull_request.head.ref" in grupo and "github.ref_name" in grupo
    assert workflow["concurrency"]["cancel-in-progress"] is True


def test_nada_cancela_una_corrida_pedida_a_mano_ni_un_fork_las_del_repositorio(workflow):
    """La firma tarda más de una hora: un merge a la rama, o un PR desde un fork
    con una rama del mismo nombre, caían en el mismo grupo y la cancelaban."""
    grupo = workflow["concurrency"]["group"]
    assert "github.event_name == 'workflow_dispatch' && github.run_id" in grupo
    assert "github.event.pull_request.head.repo.full_name || github.repository" in grupo


def test_lo_que_el_workflow_usa_tambien_lo_dispara(workflow, disparadores):
    """Los guiones y los tests que corre: si cambian, hay que volver a correrlo."""
    comandos = "\n".join(_comandos(job) for job in workflow["jobs"].values())
    usados = set(re.findall(r"\b((?:build_tools|tests)/[\w./*-]+\.(?:py|sh|txt))", comandos))
    assert {"build_tools/probar_en_emulador.sh", "build_tools/verificar_android_play.py",
            "build_tools/firmar_app_bundle.sh", "tests/test_*android*.py"} <= usados
    for ruta in usados:
        assert _cubierto(ruta, disparadores["push"]["paths"]) or ruta in disparadores["push"]["paths"], ruta
    # Y lo que esos guiones corren a su vez.
    with open(os.path.join(RAIZ, "build_tools", "probar_en_emulador.sh"), encoding="utf-8") as f:
        assert "probar_conexion_en_emulador.py" in f.read()
    assert _cubierto("build_tools/probar_conexion_en_emulador.py", disparadores["push"]["paths"])


def test_antes_de_compilar_corren_los_tests_de_android(workflow):
    pasos = workflow["jobs"]["build"]["steps"]
    nombres = [paso.get("name") for paso in pasos]
    tests = pasos[nombres.index("Tests de lo que es de Android")]["run"]
    assert nombres.index("Tests de lo que es de Android") < nombres.index("Build APK de prueba (debug)")
    for archivo in ("tests/test_*android*.py", "tests/test_play_manifest_hook.py",
                    "tests/test_desempaquetado_de_a_uno.py"):
        assert archivo in tests
    # El comodín tiene que alcanzar a los que hoy existen.
    de_android = fnmatch.filter(os.listdir(os.path.join(RAIZ, "tests")), "test_*android*.py")
    for esperado in ("test_vigia_android.py", "test_servicio_android_bucle.py",
                     "test_verificar_android_play.py", "test_salud_android.py"):
        assert esperado in de_android


def test_cambiar_una_version_fijada_vuelve_a_armar_el_paquete_de_python(workflow):
    """El caché del proyecto trae las bibliotecas ya instaladas: con la clave
    de antes, una versión nueva no llegaba nunca al APK."""
    caches = [paso for paso in workflow["jobs"]["build"]["steps"]
              if paso.get("name") == "Cache Buildozer project directory"]
    clave = caches[0]["with"]["key"]
    for archivo in ("buildozer.play.android.spec", "build_tools/p4a_pip_constraints.txt",
                    "build_tools/versiones_de_conexion.txt"):
        assert archivo in clave


def test_cada_emulador_levanta_los_servidores_de_prueba_con_las_versiones_del_apk(workflow):
    emulador = workflow["jobs"]["emulador"]
    assert emulador["strategy"]["matrix"]["api"] == [24, 30, 36]
    comandos = _comandos(emulador)
    assert "mosquitto" in comandos
    assert "-c build_tools/versiones_de_conexion.txt" in comandos
    assert "build_tools/probar_en_emulador.sh" in comandos
    # La app no puede llegar al PaxaPos de verdad: el emulador no resuelve nombres.
    opciones = [paso["with"]["emulator-options"] for paso in emulador["steps"]
                if "emulator-options" in (paso.get("with") or {})]
    assert "-dns-server 192.0.2.1" in opciones[0]


def test_la_clave_de_release_solo_la_ven_los_jobs_que_firman(workflow):
    """Ninguno de los dos instala nada de internet ni corre en un push o un PR."""
    con_secretos = {nombre for nombre, job in workflow["jobs"].items()
                    if "secrets." in yaml.safe_dump(job)}
    assert con_secretos == {"comprobar-firma", "firmar"}
    for nombre in con_secretos:
        job = workflow["jobs"][nombre]
        assert "github.event_name == 'workflow_dispatch' && inputs.firmar" in job["if"]
        assert "pip install" not in _comandos(job)
        for paso in job["steps"]:
            assert str(paso.get("uses", "actions/")).startswith("actions/")


def _paso(job, nombre):
    return next(paso for paso in job["steps"] if paso.get("name") == nombre)


def _correr(comandos, carpeta, **entorno):
    (carpeta / "temp").mkdir(exist_ok=True)
    if not (carpeta / "build_tools").exists():
        (carpeta / "build_tools").symlink_to(os.path.join(RAIZ, "build_tools"))
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-c", comandos], cwd=str(carpeta),
        env=dict(os.environ, RUNNER_TEMP=str(carpeta / "temp"), **entorno),
        capture_output=True, text=True)


@pytest.mark.parametrize("rama, sigue", [("refs/heads/v3.0.x", True), ("refs/heads/main", False)])
def test_solo_se_firma_lo_que_esta_en_la_rama_de_release(workflow, tmp_path, rama, sigue):
    comprobar = workflow["jobs"]["comprobar-firma"]
    resultado = _correr(_paso(comprobar, "Controlar la rama")["run"], tmp_path, GITHUB_REF=rama)

    assert (resultado.returncode == 0) is sigue
    assert sigue or "v3.0.x" in resultado.stdout
    assert "github.ref == 'refs/heads/v3.0.x'" in workflow["jobs"]["firmar"]["if"]
    # Si algo de esto está mal, no se compila; si no se pidió firmar, no estorba.
    assert workflow["jobs"]["build"]["needs"] == "comprobar-firma"
    assert "!failure()" in workflow["jobs"]["build"]["if"]


@pytest.mark.skipif(not (shutil.which("jarsigner") and shutil.which("keytool")),
                    reason="hace falta un JDK (jarsigner y keytool)")
@pytest.mark.parametrize("job, paso", [
    ("comprobar-firma", "Probar la clave de release"),
    ("firmar", "Firmar con la clave de release"),
])
def test_el_keystore_no_queda_en_disco_y_una_clave_mala_se_explica(workflow, tmp_path, job, paso):
    comandos = _paso(workflow["jobs"][job], paso)["run"]
    keystore = tmp_path / "ensayo.keystore"
    subprocess.run(["keytool", "-genkeypair", "-keystore", str(keystore), "-storepass", "buena1",
                    "-keypass", "buena1", "-alias", "fiscalberry", "-keyalg", "RSA", "-keysize", "2048",
                    "-validity", "2", "-dname", "CN=Ensayo"], check=True, capture_output=True)
    (tmp_path / "sin-firmar").mkdir()
    with zipfile.ZipFile(str(tmp_path / "sin-firmar" / "app.aab"), "w") as z:
        z.writestr("base/dex/classes.dex", b"dex")
    entorno = {"KEYSTORE_BASE64": base64.encodebytes(keystore.read_bytes()).decode()}

    mala = _correr(comandos, tmp_path, CLAVE_DEL_KEYSTORE="mala11", **entorno)
    assert mala.returncode != 0 and "password was incorrect" in mala.stderr
    assert not list((tmp_path / "temp").glob("*.keystore"))

    buena = _correr(comandos, tmp_path, CLAVE_DEL_KEYSTORE="buena1", **entorno)
    assert buena.returncode == 0, buena.stdout + buena.stderr
    assert not list((tmp_path / "temp").glob("*.keystore"))


def test_lo_que_se_firma_no_sale_del_cache_del_proyecto(workflow):
    """El caché trae las bibliotecas ya instaladas: certifi (los certificados
    raíz) quedaba en la versión del día en que se guardó."""
    build = workflow["jobs"]["build"]
    restaurar = _paso(build, "Cache Buildozer project directory")
    assert restaurar["if"] == "${{ !inputs.firmar }}"
    # Sin restaurar no hay clave con la que guardar.
    assert "steps.cache-proyecto.outcome == 'success'" in _paso(build, "Guardar caché del proyecto")["if"]


def test_el_app_bundle_firmado_no_sale_si_un_emulador_fallo(workflow):
    """Antes el App Bundle firmado se subía desde el job que compila, antes de
    probar nada: quedaba para bajar aunque los tres emuladores fallaran."""
    firmar = workflow["jobs"]["firmar"]
    assert sorted(firmar["needs"]) == ["build", "emulador"]
    condicion = firmar["if"]
    for exigido in ("github.event_name == 'workflow_dispatch'", "inputs.firmar",
                    "needs.build.result == 'success'", "needs.emulador.result == 'success'"):
        assert exigido in condicion
    assert "||" not in condicion

    def artefactos(job):
        return [paso["with"]["name"] for paso in job["steps"]
                if str(paso.get("uses", "")).startswith("actions/upload-artifact")]

    assert "fiscalberry-play-aab-firmado" in artefactos(firmar)
    for nombre, job in workflow["jobs"].items():
        if nombre != "firmar":
            assert not [a for a in artefactos(job) if "firmado" in a.replace("sin-firmar", "")], nombre
    # Lo que se firma es lo que el build compiló y controló, no otra compilación.
    assert "buildozer" not in _comandos(firmar)
    assert "build_tools/firmar_app_bundle.sh" in _comandos(firmar)
    assert "--release" in _comandos(firmar)


def test_la_firma_se_ensaya_en_cada_corrida(workflow):
    build = _comandos(workflow["jobs"]["build"])
    assert "keytool -genkeypair" in build and "build_tools/firmar_app_bundle.sh" in build
