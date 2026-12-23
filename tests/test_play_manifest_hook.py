# coding=utf-8
"""
El manifest del build para Google Play (p4a_hooks/play_manifest_hook.py).

El hook corre en medio de un build de Android de 40 minutos que acá no se puede
ejecutar. Lo que sí se puede probar es lo que le hace al AndroidManifest.xml:
son funciones de texto a texto.

El manifest de ejemplo es el que genera la plantilla de python-for-android
v2026.05.09 con los datos de buildozer.play.android.spec.
"""

import importlib.util
import os
import xml.etree.ElementTree as ET

import pytest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
A = "{http://schemas.android.com/apk/res/android}"

MANIFEST_P4A = """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
      android:versionCode="1023700"
      android:versionName="3.7.0"
      android:installLocation="auto">

    <uses-sdk android:minSdkVersion="24" android:targetSdkVersion="36" />
    <uses-feature android:glEsVersion="0x00020000" />

        <uses-permission android:name="android.permission.INTERNET" />
        <uses-permission android:name="android.permission.FOREGROUND_SERVICE" />
        <uses-permission android:name="android.permission.FOREGROUND_SERVICE_CONNECTED_DEVICE" />
        <uses-permission android:name="android.permission.ACCESS_NETWORK_STATE" />
        <uses-permission android:name="android.permission.CHANGE_WIFI_STATE" />
        <uses-permission android:name="android.permission.CHANGE_NETWORK_STATE" />
        <uses-permission android:name="android.permission.WAKE_LOCK" />
        <uses-permission android:name="android.permission.ACCESS_WIFI_STATE" />
        <uses-permission android:name="android.permission.REQUEST_IGNORE_BATTERY_OPTIMIZATIONS" />
        <uses-permission android:name="android.permission.BLUETOOTH_CONNECT" />
        <uses-permission android:name="android.permission.BLUETOOTH_SCAN" android:usesPermissionFlags="neverForLocation" />
        <uses-permission android:name="android.permission.RECEIVE_BOOT_COMPLETED" />
        <uses-permission android:name="android.permission.POST_NOTIFICATIONS" />
        <uses-permission android:name="android.permission.BLUETOOTH" android:maxSdkVersion="30" />

    <!-- Create a Java class extending SDLActivity and place it in a
         directory under src matching the package -->
    <application android:label="@string/app_name"
                 android:icon="@mipmap/icon"
                 android:allowBackup="true"
                 android:theme="@android:style/Theme.NoTitleBar"
                 android:hardwareAccelerated="true"
                 android:extractNativeLibs="true" >

        <meta-data android:name="wakelock" android:value="0"/>

        <activity android:name="org.kivy.android.PythonActivity"
                  android:label="@string/app_name"
                  android:screenOrientation="portrait"
                  android:exported="true"
                  >
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter></activity>

        <service android:name="com.paxapos.fiscalberry.ServiceFiscalberryservice"
                 android:foregroundServiceType="connectedDevice"
                 android:process=":service_fiscalberryservice" />
    </application>

</manifest>
"""


@pytest.fixture(scope="module")
def hook():
    ruta = os.path.join(RAIZ, "p4a_hooks", "play_manifest_hook.py")
    spec = importlib.util.spec_from_file_location("play_manifest_hook", ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def _application(xml):
    return ET.fromstring(xml).find("application")


def test_el_manifest_de_p4a_queda_listo_para_play(hook):
    resultado = hook.parchear_manifest_play(MANIFEST_P4A)

    assert hook.problemas_del_manifest(resultado) == []


def test_se_agrega_el_receptor_de_arranque(hook):
    """Sin él, tras reiniciar la tablet nadie imprime hasta que abran la app."""
    app = _application(hook.parchear_manifest_play(MANIFEST_P4A))

    receptor, = [r for r in app.findall("receiver")
                 if r.get(A + "name") == "com.paxapos.fiscalberry.BootReceiver"]
    # Solo el sistema puede dispararlo: otra app no puede arrancarnos el servicio.
    assert receptor.get(A + "exported") == "false"
    acciones = {a.get(A + "name") for a in receptor.iter("action")}
    assert acciones == {
        "android.intent.action.BOOT_COMPLETED",
        # Google Play actualiza de madrugada y Android no reinicia la app.
        "android.intent.action.MY_PACKAGE_REPLACED",
    }


def _vigia(xml):
    return [s for s in _application(xml).findall("service")
            if s.get(A + "name") == "com.paxapos.fiscalberry.Vigia"]


DESPERTADOR_ABRE = '<receiver android:name="com.paxapos.fiscalberry.Despertador"'


def test_se_declara_el_despertador(hook):
    """Sin la declaración la alarma suena y Android no tiene a quién avisarle."""
    app = _application(hook.parchear_manifest_play(MANIFEST_P4A))

    despertador, = [r for r in app.findall("receiver")
                    if r.get(A + "name") == "com.paxapos.fiscalberry.Despertador"]
    assert despertador.get(A + "exported") == "false"


@pytest.mark.parametrize("romper", [
    lambda m: m.replace("fiscalberry.Despertador", "fiscalberry.Otro"),
    lambda m: m.replace(DESPERTADOR_ABRE, DESPERTADOR_ABRE + ' android:enabled="false"'),
])
def test_sin_el_despertador_no_pasa_el_control(hook, romper):
    listo = hook.parchear_manifest_play(MANIFEST_P4A)
    mal = romper(listo)
    assert mal != listo

    problemas = hook.problemas_del_manifest(mal)

    assert len(problemas) == 1 and "Despertador" in problemas[0]



def test_se_declara_el_vigia_del_servicio(hook):
    """Sin declararlo Android no deja programar el trabajo que vuelve a iniciar
    el servicio de impresión cuando deja de correr (android_src/.../Vigia.java)."""
    vigia, = _vigia(hook.parchear_manifest_play(MANIFEST_P4A))

    # Android exige este permiso en el servicio de un trabajo programado...
    assert vigia.get(A + "permission") == "android.permission.BIND_JOB_SERVICE"
    # ...y solo Android tiene que poder usarlo.
    assert vigia.get(A + "exported") == "false"
    # En el proceso principal: no arrastra a Python ni al servicio de impresión.
    assert vigia.get(A + "process") is None


def test_el_vigia_no_agrega_ningun_permiso(hook):
    """BIND_JOB_SERVICE lo tiene Android, no la app: no va en <uses-permission>.
    Que el trabajo siga programado al reiniciar usa RECEIVE_BOOT_COMPLETED, que
    ya estaba."""
    def permisos(xml):
        return sorted(p.get(A + "name") for p in ET.fromstring(xml).findall("uses-permission"))

    assert permisos(hook.parchear_manifest_play(MANIFEST_P4A)) == permisos(MANIFEST_P4A)


def test_un_vigia_sin_el_permiso_de_trabajos_frena_el_build(hook):
    """Android lo rechaza recién al programarlo, en el equipo: schedule() falla
    y el servicio queda sin vigía sin que nadie se entere."""
    listo = hook.parchear_manifest_play(MANIFEST_P4A)
    sin_permiso = listo.replace(
        ' android:permission="android.permission.BIND_JOB_SERVICE"', "")
    assert sin_permiso != listo

    problemas = hook.problemas_del_manifest(sin_permiso)

    assert len(problemas) == 1 and "BIND_JOB_SERVICE" in problemas[0]


def test_un_vigia_exportado_frena_el_build(hook):
    listo = hook.parchear_manifest_play(MANIFEST_P4A)
    declaracion = hook.VIGIA_XML.lstrip("\n")
    exportado = listo.replace(declaracion, declaracion.replace(
        'android:exported="false"', 'android:exported="true"'))
    assert exportado != listo

    problemas = hook.problemas_del_manifest(exportado)

    assert len(problemas) == 1 and "exportado" in problemas[0]


def test_el_servicio_tiene_que_correr_en_el_proceso_que_busca_el_vigia(hook):
    """El vigía reconoce al servicio por el nombre de su proceso. El nombre lo
    pone python-for-android: si lo cambia, hay que enterarse al compilar."""
    listo = hook.parchear_manifest_play(MANIFEST_P4A)
    assert hook.problemas_del_manifest(listo) == []
    en_otro_proceso = listo.replace('android:process=":service_fiscalberryservice"',
                                    'android:process=":pythonservice"')
    assert en_otro_proceso != listo

    problemas = hook.problemas_del_manifest(en_otro_proceso)

    assert len(problemas) == 1 and ":service_fiscalberryservice" in problemas[0]


def test_sin_el_vigia_no_pasa_el_control(hook):
    listo = hook.parchear_manifest_play(MANIFEST_P4A)
    sin_vigia = listo.replace(hook.VIGIA_XML.lstrip("\n"), "")
    assert sin_vigia != listo

    problemas = hook.problemas_del_manifest(sin_vigia)

    assert len(problemas) == 1 and "Vigia" in problemas[0]


VIGIA_ABRE = '<service android:name="com.paxapos.fiscalberry.Vigia"'
RECEPTOR_ABRE = '<receiver android:name="com.paxapos.fiscalberry.BootReceiver"'
SERVICIO_ABRE = '<service android:name="com.paxapos.fiscalberry.ServiceFiscalberryservice"'
PANTALLA_ABRE = '<activity android:name="org.kivy.android.PythonActivity"'


@pytest.mark.parametrize("apagado, nombre", [
    (lambda m: m.replace(VIGIA_ABRE, VIGIA_ABRE + ' android:enabled="false"'), "Vigia"),
    (lambda m: m.replace(RECEPTOR_ABRE + '\n                  android:enabled="true"',
                         RECEPTOR_ABRE + '\n                  android:enabled="false"'),
     "BootReceiver"),
    (lambda m: m.replace(SERVICIO_ABRE, SERVICIO_ABRE + ' android:enabled="false"'),
     "ServiceFiscalberryservice"),
    (lambda m: m.replace("<application ", '<application android:enabled="false" ', 1),
     "<application>"),
    # Un valor que recién se conoce en el equipo no se puede dar por bueno.
    (lambda m: m.replace(VIGIA_ABRE, VIGIA_ABRE + ' android:enabled="@bool/vigilar"'), "Vigia"),
    (lambda m: m.replace(VIGIA_ABRE, VIGIA_ABRE + ' android:enabled="@7F050001"'), "Vigia"),
])
def test_una_declaracion_apagada_frena_el_build(hook, apagado, nombre):
    """Con android:enabled="false" la declaración está pero Android no la usa:
    el servicio no arranca, el receptor no recibe o el vigía no se programa."""
    listo = hook.parchear_manifest_play(MANIFEST_P4A)
    mal = apagado(listo)
    assert mal != listo

    problemas = hook.problemas_del_manifest(mal)

    assert len(problemas) == 1
    assert nombre in problemas[0] and "android:enabled" in problemas[0]


def test_encendido_a_proposito_pasa_el_control(hook):
    listo = hook.parchear_manifest_play(MANIFEST_P4A)
    encendido = listo.replace(VIGIA_ABRE, VIGIA_ABRE + ' android:enabled="true"')
    assert encendido != listo

    assert hook.problemas_del_manifest(encendido) == []


@pytest.mark.parametrize("abre, nombre", [
    (VIGIA_ABRE, "Vigia"),
    (RECEPTOR_ABRE, "BootReceiver"),
    (PANTALLA_ABRE, "PythonActivity"),
])
def test_en_el_proceso_del_servicio_no_puede_correr_nada_mas(hook, abre, nombre):
    """El vigía da al servicio por vivo si existe su proceso. Si ahí corriera
    otra cosa (el propio vigía, por ejemplo: Android crea el proceso para
    correrlo), el proceso existiría siempre y el servicio caído no se volvería
    a iniciar nunca."""
    listo = hook.parchear_manifest_play(MANIFEST_P4A)
    mal = listo.replace(abre, abre + ' android:process=":service_fiscalberryservice"')
    assert mal != listo

    problemas = hook.problemas_del_manifest(mal)

    assert len(problemas) == 1
    assert nombre in problemas[0] and ":service_fiscalberryservice" in problemas[0]


def test_la_app_entera_no_puede_correr_en_el_proceso_del_servicio(hook):
    listo = hook.parchear_manifest_play(MANIFEST_P4A)
    mal = listo.replace(
        "<application ", '<application android:process=":service_fiscalberryservice" ', 1)
    assert mal != listo

    problemas = hook.problemas_del_manifest(mal)

    assert problemas and all(":service_fiscalberryservice" in p for p in problemas)


def test_el_boton_atras_le_sigue_llegando_a_la_app(hook):
    """Con target 36, sin este atributo Android 16 no le avisa "atrás" a SDL/Kivy."""
    app = _application(hook.parchear_manifest_play(MANIFEST_P4A))

    assert app.get(A + "enableOnBackInvokedCallback") == "false"


def test_no_se_toca_nada_de_lo_que_ya_estaba(hook):
    antes = ET.fromstring(MANIFEST_P4A)
    despues = ET.fromstring(hook.parchear_manifest_play(MANIFEST_P4A))

    def resumen(raiz):
        app = raiz.find("application")
        return (
            sorted(p.get(A + "name") for p in raiz.findall("uses-permission")),
            [(e.tag, e.get(A + "name")) for e in app
             if e.tag != "receiver" and not e.get(A + "name").endswith(".Vigia")],
            {k: v for k, v in app.attrib.items()
             if not k.endswith(("enableOnBackInvokedCallback", "dataExtractionRules"))},
            raiz.find("uses-sdk").attrib,
        )

    assert resumen(despues) == resumen(antes)


def test_aplicarlo_dos_veces_no_duplica_nada(hook):
    """p4a llama al hook en after_apk_build y otra vez en before_apk_assemble."""
    una = hook.parchear_manifest_play(MANIFEST_P4A)
    dos = hook.parchear_manifest_play(una)

    assert dos == una


def test_el_manifest_sin_adaptar_no_pasa_el_control(hook):
    problemas = hook.problemas_del_manifest(MANIFEST_P4A)

    assert any("BootReceiver" in p for p in problemas)
    assert any("Vigia" in p for p in problemas)
    assert any("enableOnBackInvokedCallback" in p for p in problemas)


@pytest.mark.parametrize("permiso", [
    "REQUEST_INSTALL_PACKAGES",        # auto-instalarse: prohibido en Play
    "USE_EXACT_ALARM",
    "SCHEDULE_EXACT_ALARM",
    "WRITE_EXTERNAL_STORAGE",
    "READ_EXTERNAL_STORAGE",
    "FOREGROUND_SERVICE_DATA_SYNC",    # dataSync se corta a las 6 h en Android 15
    "ACCESS_BACKGROUND_LOCATION",
    "ACCESS_FINE_LOCATION",            # no se descubren equipos Bluetooth
    "ACCESS_COARSE_LOCATION",
])
def test_un_permiso_que_play_no_acepta_frena_el_build(hook, permiso):
    con_permiso = MANIFEST_P4A.replace(
        "<uses-feature",
        '<uses-permission android:name="android.permission.%s" />\n    <uses-feature' % permiso)

    problemas = hook.problemas_del_manifest(hook.parchear_manifest_play(con_permiso))

    assert len(problemas) == 1 and permiso in problemas[0]


@pytest.mark.parametrize("marca, sirve", [
    (' android:usesPermissionFlags="neverForLocation"', True),
    (' android:usesPermissionFlags="0x10000"', True),    # como queda en el APK compilado
    (' android:usesPermissionFlags="65536"', True),
    ("", False),
])
def test_buscar_bluetooth_tiene_que_declarar_que_no_es_para_ubicar(hook, marca, sirve):
    manifest = MANIFEST_P4A.replace(' android:usesPermissionFlags="neverForLocation"', marca)

    problemas = hook.problemas_del_manifest(hook.parchear_manifest_play(manifest))

    assert [p for p in problemas if "BLUETOOTH_SCAN" in p] == problemas
    assert (not problemas) is sirve


@pytest.mark.parametrize("permiso", [
    "FOREGROUND_SERVICE_CONNECTED_DEVICE",  # sin él startForeground() revienta (API 34+)
    "RECEIVE_BOOT_COMPLETED",               # sin él el receptor nunca recibe nada
    "POST_NOTIFICATIONS",
    "INTERNET",
    "ACCESS_NETWORK_STATE",                 # sin él no se entera de que volvió la red
    "REQUEST_IGNORE_BATTERY_OPTIMIZATIONS",
    "BLUETOOTH_CONNECT",
])
def test_si_falta_un_permiso_necesario_se_frena_el_build(hook, permiso):
    linea = '        <uses-permission android:name="android.permission.%s" />\n' % permiso
    assert linea in MANIFEST_P4A
    sin_permiso = MANIFEST_P4A.replace(linea, "")

    problemas = hook.problemas_del_manifest(hook.parchear_manifest_play(sin_permiso))

    assert problemas == ["falta el permiso %s" % permiso]


def test_un_servicio_datasync_frena_el_build(hook):
    """dataSync tiene tope de 6 horas por día en Android 15: el servicio moriría solo."""
    mal = MANIFEST_P4A.replace('foregroundServiceType="connectedDevice"',
                               'foregroundServiceType="dataSync"')

    problemas = hook.problemas_del_manifest(hook.parchear_manifest_play(mal))

    assert len(problemas) == 1 and "connectedDevice" in problemas[0]


@pytest.mark.parametrize("compilado, sirve", [
    ("0x00000010", True),    # connectedDevice
    ("16", True),
    ("0x00000001", False),   # dataSync
    ("0x00000011", False),   # dataSync|connectedDevice: también tiene el tope de 6 h
])
def test_el_tipo_de_servicio_tambien_se_entiende_compilado(hook, compilado, sirve):
    """En el manifest de adentro del APK el tipo es un número, no un nombre."""
    manifest = hook.parchear_manifest_play(MANIFEST_P4A).replace(
        'foregroundServiceType="connectedDevice"', 'foregroundServiceType="%s"' % compilado)

    problemas = hook.problemas_del_manifest(manifest)

    assert (problemas == []) is sirve


def test_un_servicio_sin_tipo_frena_el_build(hook):
    mal = MANIFEST_P4A.replace('android:foregroundServiceType="connectedDevice"\n', "")

    problemas = hook.problemas_del_manifest(hook.parchear_manifest_play(mal))

    assert len(problemas) == 1 and "foregroundServiceType" in problemas[0]


# ---------------------------------------------------------------------------
# El hook entero, sobre un dist de mentira
# ---------------------------------------------------------------------------

class _Ctx:
    android_api = 36


class _Toolchain:
    ctx = _Ctx()


# La parte de PythonActivity.java (p4a v2026.05.09) que desempaqueta el código.
PYTHON_ACTIVITY_P4A = """\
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
"""


@pytest.fixture
def dist(tmp_path, monkeypatch):
    """Un dist de p4a mínimo: durante el hook, p4a hace chdir a esta carpeta."""
    (tmp_path / "src" / "main").mkdir(parents=True)
    manifest = tmp_path / "src" / "main" / "AndroidManifest.xml"
    manifest.write_text(MANIFEST_P4A, encoding="utf-8")
    pantalla = tmp_path / "src" / "main" / "java" / "org" / "kivy" / "android" / "PythonActivity.java"
    pantalla.parent.mkdir(parents=True)
    pantalla.write_text(PYTHON_ACTIVITY_P4A, encoding="utf-8")
    (tmp_path / "project.properties").write_text("target=android-35\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return tmp_path, manifest


def test_el_hook_deja_el_manifest_del_dist_listo(hook, dist):
    carpeta, manifest = dist

    hook.before_apk_build(_Toolchain())
    hook.after_apk_build(_Toolchain())
    hook.before_apk_assemble(_Toolchain())   # segunda pasada: no rompe ni duplica

    assert hook.problemas_del_manifest(manifest.read_text(encoding="utf-8")) == []
    assert manifest.read_text(encoding="utf-8").count("BootReceiver") == 1
    assert manifest.read_text(encoding="utf-8").count("fiscalberry.Vigia") == 1
    # Lo que ya hacía manifest_hook.py: el target real del dist.
    assert (carpeta / "project.properties").read_text(encoding="utf-8").strip() == "target=android-36"


def test_el_hook_hace_que_la_pantalla_desempaquete_con_el_candado(hook, dist):
    """Ver tests/test_desempaquetado_de_a_uno.py."""
    carpeta, _ = dist
    pantalla = carpeta / "src" / "main" / "java" / "org" / "kivy" / "android" / "PythonActivity.java"

    hook.after_apk_build(_Toolchain())
    hook.before_apk_assemble(_Toolchain())

    java = pantalla.read_text(encoding="utf-8")
    assert java.count("Desempaquetado.desempaquetar(mActivity);") == 1
    assert "PythonUtil.unpack" not in java


def test_el_hook_aborta_si_la_pantalla_no_es_la_que_espera(hook, dist):
    """Otra versión de python-for-android: que no se publique sin revisarla."""
    carpeta, _ = dist
    pantalla = carpeta / "src" / "main" / "java" / "org" / "kivy" / "android" / "PythonActivity.java"
    pantalla.write_text("public class PythonActivity { /* otra cosa */ }", encoding="utf-8")

    with pytest.raises(RuntimeError) as error:
        hook.after_apk_build(_Toolchain())

    assert "PythonActivity.java" in str(error.value)


def test_el_hook_aborta_si_no_encuentra_la_pantalla(hook, dist):
    carpeta, _ = dist
    (carpeta / "src" / "main" / "java" / "org" / "kivy" / "android" / "PythonActivity.java").unlink()

    with pytest.raises(RuntimeError) as error:
        hook.after_apk_build(_Toolchain())

    assert "PythonActivity.java" in str(error.value)


def test_el_hook_aborta_si_el_manifest_no_sirve_para_play(hook, dist):
    _, manifest = dist
    manifest.write_text(
        MANIFEST_P4A.replace(
            "<uses-feature",
            '<uses-permission android:name="android.permission.REQUEST_INSTALL_PACKAGES" />\n'
            "    <uses-feature"),
        encoding="utf-8")

    with pytest.raises(RuntimeError) as error:
        hook.after_apk_build(_Toolchain())

    assert "REQUEST_INSTALL_PACKAGES" in str(error.value)


# ---------------------------------------------------------------------------
# El spec y el código Java que el hook da por sentados
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Los datos de la app no se copian a otro equipo
# ---------------------------------------------------------------------------

def test_la_app_declara_que_sus_datos_no_se_copian_a_otro_equipo(hook):
    """android:allowBackup="false" no alcanza: desde Android 12 la copia de un
    equipo a otro (configurar la tablet nueva "copiando" la anterior) lo
    ignora. Con la vinculación copiada hay dos equipos que se presentan al
    servidor como el mismo, y se desconectan uno al otro."""
    app = _application(hook.parchear_manifest_play(MANIFEST_P4A))

    assert app.get(A + "dataExtractionRules") == "@xml/" + hook.REGLAS_DE_COPIA


@pytest.mark.parametrize("seccion", ["cloud-backup", "device-transfer"])
def test_las_reglas_dejan_todo_afuera_de_la_copia(hook, seccion):
    raiz = ET.fromstring(hook.REGLAS_DE_COPIA_XML)

    assert raiz.tag == "data-extraction-rules"
    excluidos = [e.get("domain") for e in raiz.find(seccion).findall("exclude")]
    # Ni uno más: Gradle revisa este archivo al armar el App Bundle y corta el
    # build si hay un dominio que no conoce.
    assert sorted(excluidos) == ["database", "external", "file", "root", "sharedpref"]
    assert all(e.get("path") == "." for e in raiz.find(seccion).findall("exclude"))
    assert raiz.find(seccion).findall("include") == []
    assert [hijo.tag for hijo in raiz] == ["cloud-backup", "device-transfer"]


def test_sin_las_reglas_de_copia_el_manifest_no_pasa_el_control(hook):
    listo = hook.parchear_manifest_play(MANIFEST_P4A)
    sin_reglas = listo.replace(
        ' android:dataExtractionRules="@xml/%s"' % hook.REGLAS_DE_COPIA, "")
    assert sin_reglas != listo

    assert any("dataExtractionRules" in p for p in hook.problemas_del_manifest(sin_reglas))


def test_las_reglas_de_copia_tambien_se_reconocen_compiladas(hook):
    """En el APK el valor no es el nombre sino el número del recurso."""
    listo = hook.parchear_manifest_play(MANIFEST_P4A)
    compilado = listo.replace("@xml/" + hook.REGLAS_DE_COPIA, "@7F0F0000")

    assert hook.problemas_del_manifest(compilado) == []


def test_el_hook_deja_el_archivo_de_reglas_entre_los_recursos(hook, dist):
    carpeta, _ = dist

    hook.after_apk_build(_Toolchain())

    reglas = carpeta / "src" / "main" / "res" / "xml" / (hook.REGLAS_DE_COPIA + ".xml")
    assert reglas.read_text(encoding="utf-8") == hook.REGLAS_DE_COPIA_XML


def _spec_play():
    import configparser

    spec = configparser.ConfigParser(interpolation=None)
    spec.read(os.path.join(RAIZ, "buildozer.play.android.spec"), encoding="utf-8")
    return spec["app"]


def test_el_spec_de_play_usa_este_hook_y_las_clases_java(hook):
    app = _spec_play()

    assert app["p4a.hook"] == "p4a_hooks/play_manifest_hook.py"
    carpeta_java = os.path.join(RAIZ, app["android.add_src"])
    paquete = hook.BOOT_RECEIVER.rsplit(".", 1)[0].replace(".", os.sep)
    assert os.path.isfile(os.path.join(carpeta_java, paquete, "BootReceiver.java"))
    assert os.path.isfile(os.path.join(carpeta_java, hook.VIGIA.replace(".", os.sep) + ".java"))

    clase_servicio = app["android.service_class_name"]
    assert os.path.isfile(os.path.join(carpeta_java, clase_servicio.replace(".", os.sep) + ".java"))
    # El receptor y el vigía arrancan el servicio (Arranque.java) con la clase
    # que p4a genera a partir de `services =`: Service + nombre capitalizado.
    nombre_servicio = app["services"].split(":")[0]
    fuente = open(os.path.join(carpeta_java, paquete, "Arranque.java"), encoding="utf-8").read()
    assert "Service" + nombre_servicio.capitalize() + ".getDefaultIntent(" in fuente


def test_el_spec_de_play_declara_el_tipo_de_servicio_que_exige_el_hook(hook):
    opciones = _spec_play()["services"].split(":")

    assert "foreground" in opciones and "sticky" in opciones
    assert "foregroundServiceType=" + hook.TIPO_SERVICIO in opciones


def test_los_permisos_del_spec_de_play_pasan_el_control_del_hook(hook):
    """Que el build no aborte a los 40 minutos por algo que se ve en el spec."""
    declarados = set()
    for permiso in _spec_play()["android.permissions"].split(","):
        permiso = permiso.strip()
        if permiso.startswith("("):
            campos = dict(c.split("=", 1) for c in permiso[1:-1].split(";"))
            permiso = campos["name"]
        declarados.add(permiso if "." in permiso else "android.permission." + permiso)

    assert not declarados & set(hook.PERMISOS_PROHIBIDOS)
    assert set(hook.PERMISOS_NECESARIOS) <= declarados


def test_el_spec_de_play_cumple_los_requisitos_de_google_play():
    app = _spec_play()

    assert int(app["android.api"]) >= 36, "Play exige target API 36 desde el 31/08/2026"
    assert app["android.release_artifact"] == "aab", "Play solo acepta App Bundles"
    assert {"arm64-v8a", "armeabi-v7a"} <= {a.strip() for a in app["android.archs"].split(",")}
    assert app["android.minapi"] == app["android.ndk_api"]
    # La identidad de la app no puede cambiar: es la misma app que ya está instalada.
    assert (app["package.domain"], app["package.name"]) == ("com.paxapos", "fiscalberry")
    # config.ini lleva el uuid del equipo: restaurado en otro, habría dos iguales.
    assert app["android.allow_backup"] == "False"


def test_la_ci_puede_fijar_las_versiones_del_sdk():
    """buildozer baja "las build-tools más nuevas" y se rompe cuando la más nueva
    es una release candidate. La CI instala versiones fijas y lo desactiva con
    una variable de entorno, que solo pisa opciones que YA están en el spec."""
    import yaml

    app = _spec_play()
    with open(os.path.join(RAIZ, ".github", "workflows", "android-play.yml"),
              encoding="utf-8") as archivo:
        build = yaml.safe_load(archivo)["jobs"]["build"]

    assert "android.skip_update" in app
    assert build["env"]["APP_ANDROID_SKIP_UPDATE"] == "True"
    # La plataforma que se instala es la del target del spec.
    assert build["env"]["PLATAFORMA"] == "android-" + app["android.api"]
    assert build["env"]["BUILD_TOOLS"].split(".")[0] >= app["android.api"]
    pasos = [paso.get("name") for paso in build["steps"]]
    assert pasos.index("Preparar el SDK de Android") < pasos.index("Build APK de prueba (debug)")


def test_el_build_no_actualiza_el_pip_del_entorno_de_p4a():
    """python-for-android arma un entorno virtual, le actualiza pip y lo vuelve a
    crear encima para cada arquitectura. Su Python trae un ensurepip modificado
    que, al recrearlo, copia el pip original SOBRE el actualizado sin
    desinstalarlo: quedan archivos de las dos versiones mezclados. Con pip 26.3
    eso dejó de andar (ImportError: capture_logging) y el build se cortaba en la
    segunda arquitectura, después de media hora de compilar.

    Con pip fijo en la versión que trae ese Python no hay actualización ni mezcla.
    """
    import yaml

    with open(os.path.join(RAIZ, ".github", "workflows", "android-play.yml"),
              encoding="utf-8") as archivo:
        workflow = yaml.safe_load(archivo)
    restricciones = os.path.join(RAIZ, "build_tools", "p4a_pip_constraints.txt")
    with open(restricciones, encoding="utf-8") as archivo:
        lineas = [linea.strip() for linea in archivo
                  if linea.strip() and not linea.startswith("#")]

    # Una versión exacta: con un rango, pip se actualizaría igual dentro del rango.
    de_pip = [linea for linea in lineas if linea.split("=")[0].split("<")[0].split(">")[0] == "pip"]
    assert len(de_pip) == 1 and de_pip[0].startswith("pip==")

    compilan = [paso for paso in workflow["jobs"]["build"]["steps"]
                if "buildozer -v android" in paso.get("run", "")]
    assert len(compilan) == 2, "el APK de prueba y el App Bundle"
    for paso in compilan:
        assert ('PIP_CONSTRAINT="$GITHUB_WORKSPACE/build_tools/p4a_pip_constraints.txt"'
                in paso["run"]), paso["name"]
    # Cambiar la versión fijada tiene que volver a probar el build.
    # (PyYAML lee la clave `on:` del workflow como el booleano True.)
    assert "build_tools/p4a_pip_constraints.txt" in workflow[True]["push"]["paths"]
