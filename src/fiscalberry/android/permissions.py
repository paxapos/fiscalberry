# coding=utf-8
"""
Permisos de Android que Fiscalberry le pide al usuario desde la pantalla.

Tres funciones: qué permisos le corresponden a este equipo
(`get_required_permissions`), cuáles faltan (`check_all_permissions`) y pedir
los que faltan (`request_all_permissions`). El permiso de batería y el de
notificaciones como ajuste del sistema no pasan por acá: ver
`fiscalberry/android/salud.py`.
"""

from fiscalberry.common.android_context import get_declared_permissions
from fiscalberry.common.fiscalberry_logger import getLogger

logger = getLogger("AndroidPermissions")

ANDROID = False
ANDROID_API_LEVEL = 0
try:
    from android.permissions import request_permissions, check_permission
    from jnius import autoclass

    ANDROID_API_LEVEL = autoclass('android.os.Build$VERSION').SDK_INT
    ANDROID = True
except ImportError:
    pass


# Lo que usa Fiscalberry en cualquier versión.
FISCALBERRY_PERMISSIONS_BASE = [
    'android.permission.INTERNET',
    'android.permission.ACCESS_NETWORK_STATE',
    'android.permission.ACCESS_WIFI_STATE',
    'android.permission.WAKE_LOCK',
    'android.permission.BLUETOOTH',
    'android.permission.BLUETOOTH_ADMIN',
]

# Ubicación: NO se pide en ninguna versión. Antes de Android 12 hacía falta
# para DESCUBRIR equipos Bluetooth nuevos, y Fiscalberry no descubre nada: solo
# usa impresoras ya emparejadas desde los ajustes del equipo (ver
# bluetooth_printer.scan_bluetooth_printers). Pedirla en un servicio de
# impresión asusta al usuario sin motivo y obliga a justificarla en Google Play.
#
# ACCESS_BACKGROUND_LOCATION menos todavía: desde Android 11 el sistema IGNORA
# EL PEDIDO COMPLETO si viene mezclado con otros permisos. No aparece ningún
# diálogo y no se otorga nada, ni siquiera lo que no tiene que ver.
#
# SCHEDULE_EXACT_ALARM tampoco va: solo se concede desde Ajustes, pedirlo no
# abre ningún diálogo y quedaría para siempre entre los faltantes.

FISCALBERRY_PERMISSIONS_API_28_PLUS = [
    'android.permission.FOREGROUND_SERVICE',
]

FISCALBERRY_PERMISSIONS_API_31_PLUS = [
    'android.permission.BLUETOOTH_CONNECT',
    'android.permission.BLUETOOTH_SCAN',
]

FISCALBERRY_PERMISSIONS_API_33_PLUS = [
    'android.permission.POST_NOTIFICATIONS',
]

# Solo hasta Android 12: desde Android 13 no existen.
FISCALBERRY_PERMISSIONS_STORAGE_LEGACY = [
    'android.permission.READ_EXTERNAL_STORAGE',
    'android.permission.WRITE_EXTERNAL_STORAGE',
]


def get_required_permissions():
    """Los permisos que le corresponden a este equipo: por versión de Android
    y solo los que el APK instalado declara."""
    if not ANDROID:
        return []

    permissions = FISCALBERRY_PERMISSIONS_BASE.copy()
    if ANDROID_API_LEVEL < 33:
        permissions.extend(FISCALBERRY_PERMISSIONS_STORAGE_LEGACY)
    if ANDROID_API_LEVEL >= 28:
        permissions.extend(FISCALBERRY_PERMISSIONS_API_28_PLUS)
    if ANDROID_API_LEVEL >= 31:
        permissions.extend(FISCALBERRY_PERMISSIONS_API_31_PLUS)
    if ANDROID_API_LEVEL >= 33:
        permissions.extend(FISCALBERRY_PERMISSIONS_API_33_PLUS)

    # Solo lo que ESTE APK declara. La lista de arriba es la misma para todas
    # las variantes y la de Google Play declara menos (sin almacenamiento, y el
    # Bluetooth viejo solo hasta Android 11). Pedir un permiso no declarado no
    # abre ningún diálogo: Android lo rechaza al instante y quedaría "faltante"
    # para siempre, re-pidiéndose en cada arranque. Si no se pudo leer el
    # paquete (None) no se filtra nada.
    declarados = get_declared_permissions()
    if declarados is not None:
        permissions = [p for p in permissions if p in declarados]
    return permissions


def _faltantes():
    faltantes = []
    for permiso in get_required_permissions():
        try:
            otorgado = check_permission(permiso)
        except Exception as e:
            logger.debug(f"No se pudo consultar el permiso {permiso}: {e}")
            otorgado = False
        if not otorgado:
            faltantes.append(permiso)
    return faltantes


def check_all_permissions():
    """`{'all_granted': bool, 'missing': [permisos que faltan]}`."""
    if not ANDROID:
        return {'all_granted': True, 'missing': []}
    faltantes = _faltantes()
    return {'all_granted': not faltantes, 'missing': faltantes}


def _en_el_hilo_de_la_pantalla(funcion):
    # Android contesta el pedido en su propio hilo, y quien recibe el aviso
    # casi seguro toca la pantalla.
    from kivy.clock import Clock

    Clock.schedule_once(lambda dt: funcion(), 0)


def request_all_permissions(callback_on_complete=None):
    """
    Pide, en un solo diálogo del sistema, los permisos que faltan. Solo desde
    la pantalla: hace falta la Activity.

    `callback_on_complete(todos_otorgados)` se llama cuando el usuario terminó
    de contestar (enseguida si no había nada que pedir), en el hilo de la
    pantalla. Sirve para encadenar lo que sigue sin encimar dos diálogos.

    Devuelve False si no se pudo hacer el pedido.
    """
    def avisar(todos_otorgados):
        if callback_on_complete:
            callback_on_complete(todos_otorgados)

    if not ANDROID:
        avisar(True)
        return True

    try:
        faltantes = _faltantes()
        if not faltantes:
            avisar(True)
            return True

        logger.info(f"Se piden {len(faltantes)} permisos: {faltantes}")
        if callback_on_complete is None:
            request_permissions(faltantes)
            return True

        def al_responder(_permisos, _respuestas):
            # Se vuelve a consultar en vez de mirar la respuesta: un diálogo
            # interrumpido contesta con listas vacías.
            _en_el_hilo_de_la_pantalla(
                lambda: avisar(check_all_permissions()['all_granted']))

        request_permissions(faltantes, al_responder)
        return True
    except Exception as e:
        logger.error(f"No se pudieron pedir los permisos: {e}", exc_info=True)
        avisar(False)
        return False
