#!/usr/bin/env python3
"""
p4a hook de la variante Google Play (buildozer.play.android.spec).

Hace lo mismo que manifest_hook.py (target API real del dist y
foregroundServiceType del servicio) y además deja el AndroidManifest.xml como lo
necesita una app publicada en Play con target API 36:

1. Receptor de arranque (BootReceiver): levanta el servicio de impresión al
   prender el equipo y después de cada actualización. La plantilla de p4a no
   tiene dónde declarar un <receiver>, así que se inserta acá.

   Y el vigía (Vigia.java): el trabajo periódico que vuelve a iniciar el
   servicio si dejó de correr. Es un <service> que solo Android puede usar
   (android.permission.BIND_JOB_SERVICE); no agrega ningún permiso a la app.

   Y el despertador (Despertador.java): el receptor de la alarma que despierta
   al equipo si el servicio muere con la pantalla apagada.

2. android:enableOnBackInvokedCallback="false": con target 36, Android 16 deja
   de entregarle a la app el botón/gesto "atrás" salvo que la app use la API
   nueva (OnBackInvokedCallback). SDL2 —sobre el que corre Kivy— no la usa: sin
   este atributo "atrás" cerraría la pantalla desde cualquier lado en vez de
   volver a la pantalla anterior.

3. Control final: si el manifest no quedó como se espera, o trae un permiso que
   Play no acepta para esta app, el build SE ABORTA. Un APK que compila pero no
   arranca solo, o que Play rechaza, no tiene que llegar a publicarse.

4. La pantalla desempaqueta el código Python por el mismo lugar que el servicio
   (android_src/.../Desempaquetado.java), que lo hace de a un proceso por vez.
   La pantalla es código de python-for-android (PythonActivity.java): se le
   cambia esa llamada en la copia del dist. Si p4a cambia y la llamada ya no
   está donde se espera, el build también SE ABORTA.

5. Los datos de la app no se copian a otro equipo ni a la nube
   (android:dataExtractionRules). El spec ya pone android:allowBackup="false",
   pero desde Android 12 eso solo frena la copia a la nube: al configurar una
   tablet nueva "copiando" la anterior, la vinculación viajaba igual y quedaban
   dos equipos presentándose al servidor como el mismo.

Las funciones que tocan el XML y el Java son puras (texto → texto) para poder
probarlas sin compilar nada: ver tests/test_play_manifest_hook.py y
tests/test_desempaquetado_de_a_uno.py.
"""

import importlib.util
import re
import xml.etree.ElementTree as ET
from pathlib import Path

ANDROID_NS = "http://schemas.android.com/apk/res/android"
A = "{%s}" % ANDROID_NS

BOOT_RECEIVER = "com.paxapos.fiscalberry.BootReceiver"
ACCIONES_ARRANQUE = (
    "android.intent.action.BOOT_COMPLETED",
    "android.intent.action.MY_PACKAGE_REPLACED",
)
TIPO_SERVICIO = "connectedDevice"
VIGIA = "com.paxapos.fiscalberry.Vigia"
DESPERTADOR = "com.paxapos.fiscalberry.Despertador"
# El vigía reconoce al servicio por su proceso (Vigia.java). El nombre lo arma
# p4a a partir de `services =` del spec.
PROCESO_DEL_SERVICIO = ":service_fiscalberryservice"
# Android no programa un trabajo cuyo servicio no exija este permiso.
PERMISO_DE_TRABAJOS = "android.permission.BIND_JOB_SERVICE"
# Lo que Android corre en un proceso de la app.
_COMPONENTES = ("activity", "service", "receiver", "provider")

# Permisos que NO pueden estar en el build de Play, con el motivo.
PERMISOS_PROHIBIDOS = {
    "android.permission.REQUEST_INSTALL_PACKAGES":
        "una app de Play no puede instalarse actualizaciones a sí misma",
    "android.permission.USE_EXACT_ALARM":
        "reservado a apps de alarma o calendario",
    "android.permission.SCHEDULE_EXACT_ALARM":
        "no se usa y Play pide justificarlo",
    "android.permission.READ_EXTERNAL_STORAGE":
        "la app guarda todo en su almacenamiento privado",
    "android.permission.WRITE_EXTERNAL_STORAGE":
        "la app guarda todo en su almacenamiento privado",
    "android.permission.MANAGE_EXTERNAL_STORAGE":
        "la app guarda todo en su almacenamiento privado",
    "android.permission.FOREGROUND_SERVICE_DATA_SYNC":
        "el servicio es connectedDevice; dataSync se corta a las 6 h (Android 15)",
    "android.permission.ACCESS_BACKGROUND_LOCATION":
        "un servidor de impresión no necesita ubicación en segundo plano",
    "android.permission.ACCESS_FINE_LOCATION":
        "solo se usan impresoras Bluetooth ya emparejadas; la ubicación hay que "
        "justificarla en Play",
    "android.permission.ACCESS_COARSE_LOCATION":
        "solo se usan impresoras Bluetooth ya emparejadas; la ubicación hay que "
        "justificarla en Play",
    "android.permission.REQUEST_IGNORE_BATTERY_OPTIMIZATIONS":
        "Play lo acepta en muy pocos casos; el servicio vuelve solo sin él",
    "android.permission.QUERY_ALL_PACKAGES":
        "permiso restringido por política de Play",
}

# Permisos sin los cuales la app no funciona.
PERMISOS_NECESARIOS = (
    "android.permission.INTERNET",
    "android.permission.ACCESS_NETWORK_STATE",
    "android.permission.ACCESS_WIFI_STATE",
    "android.permission.FOREGROUND_SERVICE",
    "android.permission.FOREGROUND_SERVICE_CONNECTED_DEVICE",
    "android.permission.RECEIVE_BOOT_COMPLETED",
    "android.permission.POST_NOTIFICATIONS",
    "android.permission.WAKE_LOCK",
    "android.permission.BLUETOOTH_CONNECT",
    # Requisito de un servicio connectedDevice: alguno de estos dos (son
    # permisos normales, se conceden al instalar).
    "android.permission.CHANGE_NETWORK_STATE",
    "android.permission.CHANGE_WIFI_STATE",
)

# Recurso res/xml/<nombre>.xml al que apunta android:dataExtractionRules.
REGLAS_DE_COPIA = "fiscalberry_sin_copia"
# Todo lo que la app guarda. Solo estos cinco dominios: Gradle revisa el archivo
# al armar el App Bundle (lint, "FullBackupContent") y corta el build si
# encuentra uno que no conoce. Los "device_..." (lo que se puede leer antes de
# desbloquear el equipo) no hacen falta: la app no guarda nada ahí.
DOMINIOS_SIN_COPIA = ("root", "file", "database", "sharedpref", "external")
_NADA = "".join(
    '        <exclude domain="%s" path="." />\n' % dominio for dominio in DOMINIOS_SIN_COPIA)
REGLAS_DE_COPIA_XML = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    "<!-- Generado por p4a_hooks/play_manifest_hook.py: nada de la app se copia a\n"
    "     la nube ni a otro equipo. La vinculación con el comercio es de ESTE\n"
    "     equipo; copiada a otro, los dos se desconectan entre sí. -->\n"
    "<data-extraction-rules>\n"
    "    <cloud-backup>\n" + _NADA + "    </cloud-backup>\n"
    "    <device-transfer>\n" + _NADA + "    </device-transfer>\n"
    "</data-extraction-rules>\n")

RECEIVER_XML = """
        <!-- Levanta el servicio de impresión al prender el equipo y después
             de una actualización (p4a_hooks/play_manifest_hook.py). -->
        <receiver android:name="%s"
                  android:enabled="true"
                  android:exported="false">
            <intent-filter>
%s
            </intent-filter>
        </receiver>
""" % (
    BOOT_RECEIVER,
    "\n".join('                <action android:name="%s" />' % a for a in ACCIONES_ARRANQUE),
)

VIGIA_XML = """
        <!-- Vuelve a iniciar el servicio de impresión si dejó de correr
             (android_src, Vigia.java). Solo Android puede usarlo. -->
        <service android:name="%s"
                 android:permission="%s"
                 android:exported="false" />
""" % (VIGIA, PERMISO_DE_TRABAJOS)

DESPERTADOR_XML = """
        <!-- Despierta al equipo si el servicio de impresión muere con la
             pantalla apagada (android_src, Despertador.java). -->
        <receiver android:name="%s"
                  android:exported="false" />
""" % DESPERTADOR


# ---------------------------------------------------------------------------
# Texto → texto
# ---------------------------------------------------------------------------

def parchear_manifest_play(contenido):
    """Devuelve el manifest con el receptor de arranque, el vigía, el despertador, el opt-out
    de "atrás" y las reglas de copia de datos.

    Idempotente: aplicarlo dos veces da lo mismo que aplicarlo una.
    """
    for atributo in ('android:enableOnBackInvokedCallback="false"',
                     'android:dataExtractionRules="@xml/%s"' % REGLAS_DE_COPIA):
        if atributo.split("=")[0] in contenido:
            continue
        contenido, n = re.subn(
            r"<application\b", "<application " + atributo, contenido, count=1)
        if not n:
            raise ValueError("el manifest no tiene <application>")

    for clase, declaracion in ((BOOT_RECEIVER, RECEIVER_XML), (VIGIA, VIGIA_XML),
                               (DESPERTADOR, DESPERTADOR_XML)):
        if clase in contenido:
            continue
        pos = contenido.rfind("</application>")
        if pos < 0:
            raise ValueError("el manifest no tiene </application>")
        contenido = contenido[:pos] + declaracion.lstrip("\n") + "    " + contenido[pos:]

    return contenido


PYTHON_ACTIVITY = "src/main/java/org/kivy/android/PythonActivity.java"
DESEMPAQUETAR = "com.paxapos.fiscalberry.Desempaquetado.desempaquetar(mActivity);"
# Las dos llamadas con las que la pantalla de p4a desempaqueta el código.
_DESEMPAQUETADO_DE_P4A = re.compile(
    r"PythonUtil\.unpackAsset\(\s*mActivity\b.*?\);\s*"
    r"PythonUtil\.unpackPyBundle\(\s*mActivity\b.*?\);",
    re.DOTALL,
)


def parchear_python_activity(contenido):
    """Devuelve PythonActivity.java desempaquetando por Desempaquetado.java.

    Idempotente. ValueError si el fuente no desempaqueta como el de la versión
    de p4a que fija el spec: hay que revisarlo a mano antes de publicar.
    """
    if DESEMPAQUETAR in contenido:
        return contenido
    contenido, n = _DESEMPAQUETADO_DE_P4A.subn(lambda _: DESEMPAQUETAR, contenido)
    if n != 1 or "PythonUtil.unpack" in contenido:
        raise ValueError(
            "PythonActivity.java no desempaqueta el código como se esperaba "
            "(¿cambió la versión de python-for-android?)")
    return contenido


# En el manifest ya compilado (el de adentro del APK) el tipo no es texto sino
# la suma de estos valores (android.content.pm.ServiceInfo).
_TIPOS_DE_SERVICIO = {
    0x1: "dataSync", 0x2: "mediaPlayback", 0x4: "phoneCall", 0x8: "location",
    0x10: "connectedDevice", 0x20: "mediaProjection", 0x40: "camera",
    0x80: "microphone", 0x100: "health", 0x200: "remoteMessaging",
    0x400: "systemExempted", 0x800: "shortService", 0x2000: "mediaProcessing",
    0x40000000: "specialUse",
}


def _tipo_de_servicio(valor):
    """'connectedDevice' tanto si viene como texto como si viene compilado ('0x10')."""
    if not valor:
        return valor
    try:
        numero = int(valor, 0)
    except ValueError:
        return valor
    nombres = [nombre for bit, nombre in sorted(_TIPOS_DE_SERVICIO.items()) if numero & bit]
    return "|".join(nombres) or valor


def _sin_ubicacion(valor):
    """¿El permiso lleva neverForLocation? Como texto o compilado ('0x10000')."""
    try:
        return bool(int(valor or "0", 0) & 0x10000)
    except ValueError:
        return "neverForLocation" in valor.split("|")


def problemas_del_manifest(contenido):
    """Lista de problemas (texto) del manifest para Play. Vacía si está bien."""
    try:
        raiz = ET.fromstring(contenido)
    except ET.ParseError as e:
        return ["el manifest no es XML válido: %s" % e]

    problemas = []
    app = raiz.find("application")
    if app is None:
        return ["el manifest no tiene <application>"]

    # --- permisos ---------------------------------------------------------
    permisos = {p.get(A + "name") for p in raiz.findall("uses-permission")}
    for permiso, motivo in PERMISOS_PROHIBIDOS.items():
        if permiso in permisos:
            problemas.append("declara %s (%s)" % (permiso.split(".")[-1], motivo))
    for permiso in PERMISOS_NECESARIOS:
        if permiso not in permisos:
            problemas.append("falta el permiso %s" % permiso.split(".")[-1])
    for permiso in raiz.findall("uses-permission"):
        if (permiso.get(A + "name") == "android.permission.BLUETOOTH_SCAN"
                and not _sin_ubicacion(permiso.get(A + "usesPermissionFlags"))):
            problemas.append("BLUETOOTH_SCAN sin neverForLocation (Android exigiría "
                             "el permiso de ubicación)")

    # --- "atrás" ------------------------------------------------------------
    if app.get(A + "enableOnBackInvokedCallback") != "false":
        problemas.append('<application> sin android:enableOnBackInvokedCallback="false"')

    # --- copia de datos -------------------------------------------------------
    # En el manifest del dist es "@xml/<nombre>"; en el APK compilado, "@<número>".
    if not (app.get(A + "dataExtractionRules") or "").startswith("@"):
        problemas.append("<application> sin android:dataExtractionRules (los datos se "
                         "copiarían a otro equipo)")

    # --- servicio -----------------------------------------------------------
    servicios = [s for s in app.findall("service")
                 if "servicefiscalberry" in (s.get(A + "name") or "").lower()]
    if not servicios:
        problemas.append("no está el <service> de Fiscalberry")
    for servicio in servicios:
        tipo = _tipo_de_servicio(servicio.get(A + "foregroundServiceType"))
        if tipo != TIPO_SERVICIO:
            problemas.append(
                "el servicio %s tiene foregroundServiceType=%r y debe ser %r"
                % (servicio.get(A + "name"), tipo, TIPO_SERVICIO))
        proceso = servicio.get(A + "process")
        if proceso != PROCESO_DEL_SERVICIO:
            problemas.append(
                "el servicio %s corre en el proceso %r y el vigía lo busca en %r"
                % (servicio.get(A + "name"), proceso, PROCESO_DEL_SERVICIO))

    # El vigía da al servicio por vivo mientras exista su proceso: ahí no puede
    # correr nada más, o existiría siempre.
    for componente in app:
        if componente.tag not in _COMPONENTES or componente in servicios:
            continue
        proceso = componente.get(A + "process") or app.get(A + "process") or ""
        if proceso.endswith(PROCESO_DEL_SERVICIO):
            problemas.append(
                "<%s> %s corre en el proceso %r, que tiene que ser solo del servicio de "
                "impresión: el vigía lo daría siempre por vivo"
                % (componente.tag, componente.get(A + "name"), proceso))

    # --- receptor de arranque ------------------------------------------------
    receptores = [r for r in app.findall("receiver") if r.get(A + "name") == BOOT_RECEIVER]
    if len(receptores) != 1:
        problemas.append("tiene que haber exactamente un <receiver> %s (hay %d)"
                         % (BOOT_RECEIVER, len(receptores)))
    for receptor in receptores:
        if receptor.get(A + "exported") not in ("true", "false"):
            problemas.append("el <receiver> necesita android:exported explícito (API 31+)")
        acciones = {a.get(A + "name") for a in receptor.iter("action")}
        for accion in ACCIONES_ARRANQUE:
            if accion not in acciones:
                problemas.append("el <receiver> no escucha %s" % accion.split(".")[-1])

    # --- vigía del servicio --------------------------------------------------
    vigias = [v for v in app.findall("service") if v.get(A + "name") == VIGIA]
    if len(vigias) != 1:
        problemas.append("tiene que haber exactamente un <service> %s (hay %d)"
                         % (VIGIA, len(vigias)))
    for vigia in vigias:
        if vigia.get(A + "permission") != PERMISO_DE_TRABAJOS:
            problemas.append("el <service> del vigía necesita android:permission=\"%s\": "
                             "sin él Android no lo programa" % PERMISO_DE_TRABAJOS)
        if vigia.get(A + "exported") != "false":
            problemas.append("el <service> del vigía no puede estar exportado "
                             '(android:exported="false")')

    # --- despertador ------------------------------------------------------------
    despertadores = [r for r in app.findall("receiver") if r.get(A + "name") == DESPERTADOR]
    if len(despertadores) != 1:
        problemas.append("tiene que haber exactamente un <receiver> %s (hay %d)"
                         % (DESPERTADOR, len(despertadores)))
    for despertador in despertadores:
        if despertador.get(A + "exported") != "false":
            problemas.append("el <receiver> del despertador no puede estar exportado "
                             '(android:exported="false")')

    # --- nada apagado ----------------------------------------------------------
    # Una declaración con android:enabled="false" está, pero Android no la usa.
    # Tampoco sirve un valor que recién se resuelve en el equipo (@bool/...).
    for elemento in [app] + servicios + receptores + vigias + despertadores:
        encendido = elemento.get(A + "enabled")
        if encendido not in (None, "true"):
            problemas.append(
                "%s tiene android:enabled=%r: Android no lo usaría (tiene que ser "
                '"true" o no estar)'
                % (elemento.get(A + "name") or "<%s>" % elemento.tag, encendido))

    return problemas


# ---------------------------------------------------------------------------
# Hooks de p4a
# ---------------------------------------------------------------------------

def _hook_base():
    """manifest_hook.py (mismo directorio): target API y foregroundServiceType."""
    ruta = Path(__file__).resolve().with_name("manifest_hook.py")
    spec = importlib.util.spec_from_file_location("fiscalberry_manifest_hook", ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def before_apk_build(toolchain):
    _hook_base().before_apk_build(toolchain)


def after_apk_build(toolchain):
    base = _hook_base()
    base.after_apk_build(toolchain)

    manifests = base._candidate_manifests(toolchain)
    if not manifests:
        raise RuntimeError("[play_hook] No se encontró ningún AndroidManifest.xml "
                           "(cwd=%s)" % Path.cwd())

    for manifest in manifests:
        original = manifest.read_text(encoding="utf-8")
        nuevo = parchear_manifest_play(original)
        if nuevo != original:
            manifest.write_text(nuevo, encoding="utf-8")
            print("[play_hook] ✓ manifest adaptado para Play: %s" % manifest)
        else:
            print("[play_hook] manifest ya adaptado: %s" % manifest)

        problemas = problemas_del_manifest(nuevo)
        if problemas:
            raise RuntimeError(
                "[play_hook] El manifest no sirve para publicar en Play (%s):\n  - %s"
                % (manifest, "\n  - ".join(problemas)))

    _escribir_reglas_de_copia(manifests)
    _parchear_pantalla()


def _escribir_reglas_de_copia(manifests):
    """El recurso al que apunta android:dataExtractionRules, junto a los demás
    recursos del dist (src/main/res)."""
    escritos = 0
    for manifest in manifests:
        if manifest.parent.name != "main":
            continue    # la copia del manifest en la raíz del dist no lleva recursos
        carpeta = manifest.parent / "res" / "xml"
        carpeta.mkdir(parents=True, exist_ok=True)
        (carpeta / (REGLAS_DE_COPIA + ".xml")).write_text(REGLAS_DE_COPIA_XML, encoding="utf-8")
        print("[play_hook] ✓ reglas de copia de datos: %s" % carpeta)
        escritos += 1
    if not escritos:
        raise RuntimeError("[play_hook] No se encontró src/main/AndroidManifest.xml para "
                           "dejar las reglas de copia de datos (cwd=%s)" % Path.cwd())


def _parchear_pantalla():
    """La pantalla de p4a desempaqueta con el candado (durante el hook el cwd
    es el dist_dir, igual que para los manifests)."""
    fuentes = [f for f in (Path.cwd() / PYTHON_ACTIVITY, *Path.cwd().glob("*/" + PYTHON_ACTIVITY))
               if f.is_file()]
    if not fuentes:
        raise RuntimeError("[play_hook] No se encontró %s (cwd=%s)"
                           % (PYTHON_ACTIVITY, Path.cwd()))
    for fuente in fuentes:
        original = fuente.read_text(encoding="utf-8")
        try:
            nuevo = parchear_python_activity(original)
        except ValueError as e:
            raise RuntimeError("[play_hook] %s: %s" % (fuente, e))
        if nuevo != original:
            fuente.write_text(nuevo, encoding="utf-8")
            print("[play_hook] ✓ la pantalla desempaqueta con el candado: %s" % fuente)
        else:
            print("[play_hook] la pantalla ya desempaqueta con el candado: %s" % fuente)


def before_apk_assemble(toolchain):
    """Segunda pasada, idempotente (igual que manifest_hook.py)."""
    after_apk_build(toolchain)
