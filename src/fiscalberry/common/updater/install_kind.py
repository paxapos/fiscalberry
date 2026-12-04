"""
Qué tipo de instalación es ésta, y por lo tanto qué artefacto le corresponde.

Los nombres de los assets salen de `.github/workflows/build-release.yml`. Si
allá se renombra un artefacto, hay que tocar ASSET_BY_KIND o los dispositivos
dejan de encontrar su actualización (fallan en silencio: "no hay nada para mí").
"""

import os
import sys

# Variantes soportadas.
LINUX_GUI = "linux-gui"
LINUX_CLI = "linux-cli"
# La GUI de Windows ya no se actualiza con el zip: toda GUI congelada en
# Windows usa WINDOWS_INSTALLER (FiscalberrySetup.exe), que pisa la versión
# anterior completa, mantiene el desinstalador al día y migra las copias
# portables a la carpeta instalada.
#
# WINDOWS_GUI queda SOLO por la transición: el zip se sigue publicando para que
# las 3.6.x (que lo buscan con su propio código) reciban el updater nuevo, y el
# test que compara estos nombres con el workflow evita que alguien lo saque
# antes de tiempo. detect() ya no lo devuelve.
WINDOWS_GUI = "windows-gui"
WINDOWS_INSTALLER = "windows-installer"
WINDOWS_CLI = "windows-cli"
ANDROID = "android"
# Instalada o actualizada por Google Play: la actualiza la tienda, no nosotros
# (política de Play, y la variante de Play ni siquiera declara el permiso para
# instalar paquetes). A propósito NO tiene asset: no hay nada que bajar.
ANDROID_PLAY = "android-play"
SOURCE = "source"

PERMISO_INSTALAR_PAQUETES = "android.permission.REQUEST_INSTALL_PACKAGES"
TIENDA_GOOGLE_PLAY = "com.android.vending"

ASSET_BY_KIND = {
    LINUX_GUI: "fiscalberry-linux-gui.tar.gz",
    LINUX_CLI: "fiscalberry-linux-cli.tar.gz",
    WINDOWS_GUI: "fiscalberry-windows-gui.zip",
    WINDOWS_INSTALLER: "FiscalberrySetup.exe",
    WINDOWS_CLI: "fiscalberry-windows-cli.zip",
    ANDROID: "fiscalberry-android-gui.apk",
    # El código del release: pip lo instala recién después de verificarlo.
    SOURCE: "fiscalberry-source.tar.gz",
}

# Nombre del ejecutable dentro del paquete comprimido, por variante.
BINARY_IN_ARCHIVE = {
    LINUX_GUI: "fiscalberry-gui",
    LINUX_CLI: "fiscalberry-cli",
    WINDOWS_GUI: "fiscalberry-gui.exe",
    WINDOWS_INSTALLER: "fiscalberry-gui.exe",
    WINDOWS_CLI: "fiscalberry-cli.exe",
}

# Los builds son ONEDIR: el comprimido trae una CARPETA con el ejecutable y sus
# dependencias al lado (ver fiscalberry-cli.spec). Por eso el updater reemplaza
# el directorio completo y no un archivo suelto.
APP_DIR_IN_ARCHIVE = {
    LINUX_GUI: "fiscalberry-gui",
    LINUX_CLI: "fiscalberry-cli",
    WINDOWS_GUI: "fiscalberry-gui",
    WINDOWS_CLI: "fiscalberry-cli",
}


def is_android():
    """
    Android no se detecta por `sys.platform` (dice 'linux'). p4a define estas
    variables de entorno en ambos procesos, el de la UI y el del servicio.
    """
    return bool(os.environ.get("ANDROID_ARGUMENT") or os.environ.get("ANDROID_APP_PATH"))


def _android_permisos_declarados():
    """Permisos que declara el APK instalado, o None si no se pudieron leer."""
    try:
        from fiscalberry.common.android_context import get_android_context

        contexto = get_android_context()
        if contexto is None:
            return None
        GET_PERMISSIONS = 4096
        info = contexto.getPackageManager().getPackageInfo(
            contexto.getPackageName(), GET_PERMISSIONS)
        return [str(p) for p in (info.requestedPermissions or [])]
    except Exception:
        return None


def _android_instalador():
    """Paquete que instaló la app ("com.android.vending" es Google Play), o None."""
    try:
        from fiscalberry.common.android_context import get_android_context

        contexto = get_android_context()
        if contexto is None:
            return None
        pm = contexto.getPackageManager()
        paquete = contexto.getPackageName()
        try:
            # Android 11+ (getInstallerPackageName está deprecado desde ahí).
            instalador = pm.getInstallSourceInfo(paquete).getInstallingPackageName()
        except Exception:
            instalador = pm.getInstallerPackageName(paquete)
        return str(instalador) if instalador else None
    except Exception:
        return None


def android_la_actualiza_la_tienda():
    """
    True si esta instalación de Android NO debe actualizarse a sí misma.

    Dos señales, cualquiera alcanza: la instaló Google Play, o el APK no declara
    el permiso para instalar paquetes (la variante de Play). Si no se pudo leer
    ninguna de las dos se devuelve False —el comportamiento de siempre— para no
    dejar sin actualizaciones a los equipos con el APK de GitHub Releases.
    """
    if _android_instalador() == TIENDA_GOOGLE_PLAY:
        return True
    permisos = _android_permisos_declarados()
    return permisos is not None and PERMISO_INSTALAR_PAQUETES not in permisos


def is_frozen():
    """True si corre como binario de PyInstaller (no desde el código fuente)."""
    return getattr(sys, "frozen", False)


def is_gui():
    """
    Si el binario que se está ejecutando es el de la GUI.

    Se mira el NOMBRE del ejecutable, no si Kivy está importado: el binario GUI
    puede estar arrancando y todavía no haber creado la App, y el CLI puede
    tener kivy instalado en el entorno sin usarlo.
    """
    nombre = os.path.basename(sys.executable or "").lower()
    return "gui" in nombre


def detect():
    """Devuelve la variante de instalación de este proceso."""
    if is_android():
        return ANDROID_PLAY if android_la_actualiza_la_tienda() else ANDROID
    if not is_frozen():
        # Instalado desde código: Raspberry, o un dev corriendo `pip install -e .`
        return SOURCE
    if sys.platform.startswith("win"):
        return WINDOWS_INSTALLER if is_gui() else WINDOWS_CLI
    return LINUX_GUI if is_gui() else LINUX_CLI


def updates_itself(kind):
    """False si a esta variante la actualiza otro (hoy: Google Play)."""
    return kind != ANDROID_PLAY


def asset_name(kind):
    """Nombre del asset del release para esta variante, o None si no aplica."""
    return ASSET_BY_KIND.get(kind)


def binary_name(kind):
    """Nombre del ejecutable dentro del comprimido, o None si no aplica."""
    return BINARY_IN_ARCHIVE.get(kind)


def app_dir_name(kind):
    """Nombre de la carpeta de la app dentro del comprimido, o None."""
    return APP_DIR_IN_ARCHIVE.get(kind)


def is_packaged(kind):
    """True si esta variante corre como binario empaquetado (no desde código)."""
    return kind in (LINUX_GUI, LINUX_CLI, WINDOWS_GUI, WINDOWS_INSTALLER, WINDOWS_CLI)


def uses_installer(kind):
    """True si esta variante se actualiza corriendo FiscalberrySetup.exe."""
    return kind == WINDOWS_INSTALLER


def current_executable(kind):
    """
    Ruta del ejecutable en ejecución.

    Solo tiene sentido para las variantes empaquetadas: en SOURCE no hay un
    ejecutable propio, y en ANDROID lo maneja el sistema.
    """
    if is_packaged(kind):
        return os.path.realpath(sys.executable)
    return None


def current_app_dir(kind):
    """
    Carpeta de instalación que hay que reemplazar al actualizar.

    En onedir el ejecutable vive dentro de su carpeta, junto a `_internal/`
    con todas las dependencias:

        fiscalberry-cli/
            fiscalberry-cli      <- sys.executable
            _internal/...

    Reemplazar solo el ejecutable dejaría un `_internal` de la versión vieja
    al lado del binario nuevo — combinación que puede no arrancar. Por eso se
    cambia el directorio entero, de una.
    """
    ejecutable = current_executable(kind)
    if not ejecutable:
        return None
    return os.path.dirname(ejecutable)
