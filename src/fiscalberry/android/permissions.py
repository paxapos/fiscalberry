#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Helper para gestionar permisos de Android en runtime
Sistema mejorado con callbacks para manejar respuestas del usuario
"""

from fiscalberry.common.android_context import get_declared_permissions
from fiscalberry.common.fiscalberry_logger import getLogger
import time
from typing import Callable, Optional, List, Dict

logger = getLogger("AndroidPermissions")

# Callbacks globales para notificar cambios en permisos
_permission_granted_callbacks = []
_permission_denied_callbacks = []

# Detectar si estamos en Android y obtener información de la versión
ANDROID = False
ANDROID_API_LEVEL = 0
try:
    from android.permissions import request_permissions, check_permission, Permission
    from jnius import autoclass
    ANDROID = True
    
    # Obtener el nivel de API actual
    try:
        BuildVersion = autoclass('android.os.Build$VERSION')
        ANDROID_API_LEVEL = BuildVersion.SDK_INT
        logger.debug(f"Módulo de permisos Android disponible - API Level: {ANDROID_API_LEVEL}")
    except Exception as e:
        logger.warning(f"No se pudo obtener API Level: {e}")
        ANDROID_API_LEVEL = 23  # Asumir API 23 (Android 6.0) como mínimo
        logger.debug(f"Usando API Level por defecto: {ANDROID_API_LEVEL}")
except ImportError:
    logger.debug("android.permissions no disponible - no es Android")


# Mapeo de permisos necesarios para Fiscalberry por versión de API
FISCALBERRY_PERMISSIONS_BASE = [
    'android.permission.INTERNET',
    'android.permission.ACCESS_NETWORK_STATE',
    'android.permission.ACCESS_WIFI_STATE',
    'android.permission.WAKE_LOCK',
    'android.permission.BLUETOOTH',
    'android.permission.BLUETOOTH_ADMIN',
]

# Permisos adicionales según versión de API
# Ubicación: NO se pide en ninguna versión. Antes de Android 12 hacía falta
# para DESCUBRIR equipos Bluetooth nuevos, y Fiscalberry no descubre nada: solo
# usa impresoras ya emparejadas desde los ajustes del equipo (ver
# bluetooth_printer.scan_bluetooth_printers). Pedirla en un servicio de
# impresión asusta al usuario sin motivo y obliga a justificarla en Google Play.

FISCALBERRY_PERMISSIONS_API_28_PLUS = [
    'android.permission.FOREGROUND_SERVICE',  # Requerido desde API 28
]

# ⚠️ ACCESS_BACKGROUND_LOCATION: NO pedirlo nunca junto con los demás. Desde
# Android 11 (API 30) el sistema IGNORA EL PEDIDO COMPLETO si viene mezclado con
# permisos de ubicación en primer plano: no aparece ningún diálogo y no se
# otorga nada — ni siquiera los permisos no relacionados del mismo lote. Era la
# causa de que la app no pidiera NINGÚN permiso. Un servicio de impresión no
# necesita ubicación en segundo plano; si alguna vez hiciera falta, va en un
# pedido separado y posterior al de ubicación en primer plano.

FISCALBERRY_PERMISSIONS_API_31_PLUS = [
    'android.permission.BLUETOOTH_CONNECT',  # Nuevos permisos de Bluetooth desde API 31
    'android.permission.BLUETOOTH_SCAN',
]

# SCHEDULE_EXACT_ALARM tampoco va acá: es un permiso especial que solo se
# concede desde Ajustes, requestPermissions() no abre ningún diálogo para él y
# queda para siempre en la lista de "faltantes", re-pidiendo en cada arranque.

# API 33+: Permiso explícito para notificaciones (incluyendo foreground service)
FISCALBERRY_PERMISSIONS_API_33_PLUS = [
    'android.permission.POST_NOTIFICATIONS',
]

# Permisos de almacenamiento (deprecados en Android 13+)
# Solo necesarios en Android 12 y anteriores para guardar config.ini y logs
FISCALBERRY_PERMISSIONS_STORAGE_LEGACY = [
    'android.permission.READ_EXTERNAL_STORAGE',
    'android.permission.WRITE_EXTERNAL_STORAGE',
]


def get_required_permissions():
    """
    Obtiene la lista de permisos requeridos según la versión de Android.
    
    Returns:
        list: Lista de permisos requeridos para la versión actual
    """
    if not ANDROID:
        return []
    
    permissions = FISCALBERRY_PERMISSIONS_BASE.copy()

    # Permisos de almacenamiento solo para Android 12 y anteriores
    # En Android 13+ (API 33+) estos permisos están deprecados
    if ANDROID_API_LEVEL < 33:  # Solo Android 12 y anteriores
        permissions.extend(FISCALBERRY_PERMISSIONS_STORAGE_LEGACY)
        logger.debug(f"Android {ANDROID_API_LEVEL} < 33: agregando permisos de almacenamiento legacy")
    else:
        logger.debug(f"Android {ANDROID_API_LEVEL} >= 33: permisos de almacenamiento no necesarios")

    if ANDROID_API_LEVEL >= 28:  # Android 9.0+
        permissions.extend(FISCALBERRY_PERMISSIONS_API_28_PLUS)

    if ANDROID_API_LEVEL >= 31:  # Android 12.0+
        permissions.extend(FISCALBERRY_PERMISSIONS_API_31_PLUS)

    if ANDROID_API_LEVEL >= 33:  # Android 13.0+
        permissions.extend(FISCALBERRY_PERMISSIONS_API_33_PLUS)
        logger.debug(f"Android {ANDROID_API_LEVEL} >= 33: agregando POST_NOTIFICATIONS")
    
    # Solo lo que ESTE APK declara. La lista de arriba es la misma para todas
    # las variantes y la de Google Play declara menos (sin almacenamiento, y el
    # Bluetooth viejo solo hasta Android 11). Pedir un permiso no declarado no
    # abre ningún diálogo: Android lo rechaza al instante y quedaría "faltante"
    # para siempre, re-pidiéndose en cada arranque. Si no se pudo leer el
    # paquete (None) no se filtra nada.
    declarados = get_declared_permissions()
    if declarados is not None:
        no_declarados = [p for p in permissions if p not in declarados]
        if no_declarados:
            logger.debug(f"No se piden (este APK no los declara): {no_declarados}")
        permissions = [p for p in permissions if p in declarados]

    logger.debug(f"Permisos requeridos para API {ANDROID_API_LEVEL}: {permissions}")
    return permissions


# Mantener compatibilidad con código existente
FISCALBERRY_PERMISSIONS = get_required_permissions()


def is_permission_supported(permission):
    """
    Verifica si un permiso es soportado en la versión actual de Android.
    
    Args:
        permission (str): Nombre del permiso
        
    Returns:
        bool: True si el permiso es soportado
    """
    if not ANDROID:
        return True  # En desarrollo, asumimos que sí
    
    # Permisos que requieren API específica
    api_requirements = {
        'android.permission.FOREGROUND_SERVICE': 28,
        'android.permission.BLUETOOTH_CONNECT': 31,
        'android.permission.BLUETOOTH_SCAN': 31,
    }
    
    required_api = api_requirements.get(permission, 1)  # API 1 por defecto
    supported = ANDROID_API_LEVEL >= required_api
    
    if not supported:
        logger.debug(f"Permiso {permission} requiere API {required_api}, actual: {ANDROID_API_LEVEL}")
    
    return supported


def add_permission_granted_callback(callback: Callable):
    """Registra callback para cuando se otorga un permiso"""
    if callback not in _permission_granted_callbacks:
        _permission_granted_callbacks.append(callback)
        logger.debug(f"Callback registrado: {callback.__name__}")


def add_permission_denied_callback(callback: Callable):
    """Registra callback para cuando se deniega un permiso"""
    if callback not in _permission_denied_callbacks:
        _permission_denied_callbacks.append(callback)
        logger.debug(f"Callback registrado: {callback.__name__}")


def remove_permission_callback(callback: Callable):
    """Elimina un callback registrado"""
    if callback in _permission_granted_callbacks:
        _permission_granted_callbacks.remove(callback)
    if callback in _permission_denied_callbacks:
        _permission_denied_callbacks.remove(callback)


def check_all_permissions():
    """
    Verifica si todos los permisos necesarios están otorgados.
    
    Returns:
        dict: Diccionario con el estado de cada permiso
    """
    if not ANDROID:
        return {'all_granted': True, 'details': {}, 'missing': []}
    
    try:
        required_permissions = get_required_permissions()
        results = {}
        missing = []
        all_granted = True
        
        for permission in required_permissions:
            try:
                # Convertir string de permiso a objeto Permission si es posible
                granted = check_permission(permission)
                results[permission] = granted
                
                if not granted:
                    all_granted = False
                    missing.append(permission)
                    logger.warning(f"Permiso no otorgado: {permission}")
                else:
                    logger.debug(f"Permiso otorgado: {permission}")
                    
            except Exception as e:
                logger.error(f"Error verificando permiso {permission}: {e}")
                results[permission] = False
                missing.append(permission)
                all_granted = False
        
        return {
            'all_granted': all_granted,
            'details': results,
            'missing': missing,
            'missing_count': len(missing),
            'api_level': ANDROID_API_LEVEL,
            'total_permissions': len(required_permissions)
        }
        
    except Exception as e:
        logger.error(f"Error verificando permisos: {e}", exc_info=True)
        return {'all_granted': False, 'details': {}, 'missing': []}


def request_all_permissions(callback_on_complete: Optional[Callable] = None):
    """
    Solicita todos los permisos necesarios de una vez.
    
    Args:
        callback_on_complete: Función a llamar cuando se complete la solicitud
    
    Returns:
        bool: True si se solicitaron los permisos correctamente
    """
    if not ANDROID:
        logger.debug("No es Android - permisos no necesarios")
        if callback_on_complete:
            callback_on_complete(True)
        return True
    
    try:
        logger.debug(f"Solicitando permisos de Android para API {ANDROID_API_LEVEL}...")
        required_permissions = get_required_permissions()
        
        # Filtrar solo los permisos que no están otorgados
        missing_permissions = []
        for permission in required_permissions:
            try:
                if not check_permission(permission):
                    missing_permissions.append(permission)
                    logger.debug(f"Permiso faltante: {permission}")
            except:
                missing_permissions.append(permission)
        
        # Red de seguridad: ACCESS_BACKGROUND_LOCATION jamás puede ir en un lote
        # con otros permisos (Android ignora el pedido entero y no muestra nada).
        descartados = [p for p in missing_permissions if p.endswith("ACCESS_BACKGROUND_LOCATION")]
        if descartados:
            logger.warning(
                "Se descarta ACCESS_BACKGROUND_LOCATION del pedido: mezclarlo hace "
                "que Android ignore TODOS los permisos del lote."
            )
            missing_permissions = [p for p in missing_permissions if p not in descartados]

        if missing_permissions:
            logger.info(f"Solicitando {len(missing_permissions)} permisos faltantes...")
            logger.info("⚠️ El usuario verá diálogos de permisos del sistema")
            
            # Método 1: Usar request_permissions de python-for-android
            try:
                logger.debug("Intentando solicitar permisos con request_permissions()...")
                request_permissions(missing_permissions)
                logger.debug("✓ request_permissions() ejecutado")
            except Exception as e1:
                logger.warning(f"request_permissions() falló: {e1}")
                
                # Método 2: Usar ActivityCompat directamente
                try:
                    logger.debug("Intentando con ActivityCompat...")
                    _request_permissions_via_activity_compat(missing_permissions)
                except Exception as e2:
                    logger.error(f"ActivityCompat también falló: {e2}")
            
            # Esperar un poco para que el usuario responda
            if callback_on_complete:
                # Programar verificación después de 2 segundos
                from kivy.clock import Clock
                Clock.schedule_once(lambda dt: _verify_and_callback(callback_on_complete), 2)
            
            return True
        else:
            logger.debug("Todos los permisos ya están otorgados")
            if callback_on_complete:
                callback_on_complete(True)
            return True
            
    except Exception as e:
        logger.error(f"Error solicitando permisos: {e}", exc_info=True)
        if callback_on_complete:
            callback_on_complete(False)
        return False


def _verify_and_callback(callback: Callable):
    """Verifica permisos y ejecuta callback"""
    try:
        status = check_all_permissions()
        success = status['all_granted']
        
        if success:
            logger.info("✅ Todos los permisos otorgados")
            for cb in _permission_granted_callbacks:
                try:
                    cb()
                except Exception as e:
                    logger.error(f"Error en callback granted: {e}")
        else:
            logger.warning(f"⚠️ {status['missing_count']} permisos faltantes")
            for cb in _permission_denied_callbacks:
                try:
                    cb(status['missing'])
                except Exception as e:
                    logger.error(f"Error en callback denied: {e}")
        
        callback(success)
    except Exception as e:
        logger.error(f"Error en verificación: {e}")
        callback(False)


def _request_permissions_via_activity_compat(permissions):
    """
    Solicita permisos usando ActivityCompat directamente (método alternativo).
    Esto es necesario en Android 12+ para Bluetooth.
    """
    try:
        from jnius import autoclass
        
        # Obtener la actividad actual
        PythonActivity = autoclass('org.kivy.android.PythonActivity')
        activity = PythonActivity.mActivity
        
        if not activity:
            logger.error("No se pudo obtener PythonActivity")
            return
        
        logger.debug(f"Activity obtenida: {activity}")
        
        # Usar ActivityCompat para solicitar permisos
        ActivityCompat = autoclass('androidx.core.app.ActivityCompat')
        
        # Convertir lista Python a array Java
        String = autoclass('java.lang.String')
        permissions_array = [String(p) for p in permissions]
        
        logger.debug(f"Solicitando {len(permissions_array)} permisos vía ActivityCompat...")
        
        # Request code arbitrario
        REQUEST_CODE = 1001
        
        # Solicitar permisos
        ActivityCompat.requestPermissions(
            activity,
            permissions_array,
            REQUEST_CODE
        )
        
        logger.debug("✓ ActivityCompat.requestPermissions() ejecutado")
        logger.info("⚠️ El usuario debe aprobar los permisos en el diálogo que apareció")
        
    except Exception as e:
        logger.error(f"Error en _request_permissions_via_activity_compat: {e}", exc_info=True)


def request_storage_permissions():
    """Solicita permisos de almacenamiento (para guardar config.ini y logs)"""
    if not ANDROID:
        return True
    
    try:
        permissions = [
            'android.permission.READ_EXTERNAL_STORAGE',
            'android.permission.WRITE_EXTERNAL_STORAGE',
        ]
        
        missing = [p for p in permissions if not check_permission(p)]
        if missing:
            logger.debug("Solicitando permisos de almacenamiento...")
            request_permissions(missing)
        return True
    except Exception as e:
        logger.error(f"Error solicitando permisos de almacenamiento: {e}")
        return False


def request_network_permissions():
    """Solicita permisos de red (para RabbitMQ y SocketIO)"""
    if not ANDROID:
        return True
    
    try:
        permissions = [
            'android.permission.INTERNET',
            'android.permission.ACCESS_NETWORK_STATE',
            'android.permission.ACCESS_WIFI_STATE',
        ]
        
        missing = [p for p in permissions if not check_permission(p)]
        if missing:
            logger.debug("Solicitando permisos de red...")
            request_permissions(missing)
        return True
    except Exception as e:
        logger.error(f"Error solicitando permisos de red: {e}")
        return False


def request_bluetooth_permissions():
    """
    Solicita permisos de Bluetooth (para impresoras BT).
    CRÍTICO: Android 12+ requiere BLUETOOTH_CONNECT y BLUETOOTH_SCAN.
    """
    if not ANDROID:
        return True
    
    try:
        permissions = [
            'android.permission.BLUETOOTH',
            'android.permission.BLUETOOTH_ADMIN',
            'android.permission.BLUETOOTH_CONNECT',
            'android.permission.BLUETOOTH_SCAN',
            'android.permission.ACCESS_COARSE_LOCATION',
            'android.permission.ACCESS_FINE_LOCATION',
        ]
        
        missing = [p for p in permissions if not check_permission(p)]
        if missing:
            logger.debug(f"⚠️ Solicitando {len(missing)} permisos de Bluetooth...")
            logger.debug("Lista de permisos faltantes:")
            for p in missing:
                logger.debug(f"  - {p}")
            
            # Intentar ambos métodos
            try:
                request_permissions(missing)
                logger.debug("✓ request_permissions() ejecutado para Bluetooth")
            except Exception as e:
                logger.warning(f"request_permissions() falló: {e}")
                try:
                    _request_permissions_via_activity_compat(missing)
                except Exception as e2:
                    logger.error(f"ActivityCompat también falló: {e2}")
        else:
            logger.debug("✓ Todos los permisos de Bluetooth ya otorgados")
            
        return True
    except Exception as e:
        logger.error(f"Error solicitando permisos de Bluetooth: {e}", exc_info=True)
        return False


def get_permissions_status_summary():
    """
    Obtiene un resumen legible del estado de los permisos.
    
    Returns:
        str: Resumen en texto del estado de permisos
    """
    if not ANDROID:
        return "Plataforma: No Android\nPermisos: No requeridos"
    
    status = check_all_permissions()
    
    summary = "Estado de Permisos Android:\n"
    summary += "="*50 + "\n"
    
    if status['all_granted']:
        summary += "✅ Todos los permisos otorgados\n"
    else:
        summary += "⚠️ Algunos permisos faltantes\n\n"
        
        for permission, granted in status['details'].items():
            status_icon = "✅" if granted else "❌"
            perm_name = permission.split('.')[-1]
            summary += f"  {status_icon} {perm_name}\n"
    
    return summary


if __name__ == "__main__":
    # Test del módulo
    print(get_permissions_status_summary())
    
    if ANDROID:
        print("\nSolicitando permisos faltantes...")
        request_all_permissions()
