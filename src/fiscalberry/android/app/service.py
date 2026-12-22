#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Servicio Android para Fiscalberry

Permite que RabbitMQ y SocketIO funcionen en segundo plano
incluso cuando la app no está en primer plano.
"""

from time import sleep, monotonic
import os
import sys

from fiscalberry.common.fiscalberry_logger import getLogger, setup_file_logging

# A archivo desde el arranque: este proceso no tiene UI y sus logs solo irían a
# logcat, invisible para el usuario. La pantalla "Ver Logs" lee este archivo.
setup_file_logging(role="service")
logger = getLogger("AndroidService")

from fiscalberry.common.service_controller import ServiceController
from fiscalberry.common.Configberry import Configberry

# Android APIs
ANDROID_API_LEVEL = 0
ANDROID_AVAILABLE = False

try:
    from jnius import autoclass, cast
    
    BuildVERSION = autoclass('android.os.Build$VERSION')
    ANDROID_API_LEVEL = BuildVERSION.SDK_INT
    
    PythonService = autoclass('org.kivy.android.PythonService')
    PythonActivity = autoclass('org.kivy.android.PythonActivity')
    Context = autoclass('android.content.Context')
    NotificationBuilder = autoclass('android.app.Notification$Builder')
    NotificationManager = autoclass('android.app.NotificationManager')
    PendingIntent = autoclass('android.app.PendingIntent')
    Intent = autoclass('android.content.Intent')
    
    if ANDROID_API_LEVEL >= 26:
        NotificationChannel = autoclass('android.app.NotificationChannel')
    else:
        NotificationChannel = None
    
    ANDROID_AVAILABLE = True
except ImportError:
    ANDROID_AVAILABLE = False


# Variables globales para hardware locks
_wakelock = None
_wifi_lock = None

# Argumento con el que BootReceiver.java inicia el servicio cuando lo levanta el
# sistema (equipo recién prendido o app recién actualizada) y no la app.
# python-for-android lo deja en la variable PYTHON_SERVICE_ARGUMENT.
INICIADO_POR_EL_SISTEMA = "arranque-del-sistema"


def _lo_inicio_el_sistema():
    return os.environ.get("PYTHON_SERVICE_ARGUMENT", "") == INICIADO_POR_EL_SISTEMA


def detener_servicio():
    """
    Le dice a Android que este servicio terminó (stopSelf).

    Volver de run_service_logic() no alcanza: python-for-android termina el
    proceso con exit() sin avisarle a Android, y como el servicio es "sticky"
    Android lo vuelve a levantar a los pocos segundos.
    """
    if not ANDROID_AVAILABLE:
        return
    try:
        servicio = PythonService.mService
        if servicio is not None:
            servicio.stopSelf()
    except Exception as e:
        logger.error(f"No se pudo detener el servicio: {e}")


def acquire_wakelock():
    """Adquiere PARTIAL_WAKE_LOCK para mantener la CPU activa."""
    global _wakelock
    
    if not ANDROID_AVAILABLE:
        return None
    
    try:
        from jnius import autoclass, cast
        PowerManager = autoclass('android.os.PowerManager')
        
        service = PythonService.mService
        if not service:
            return None
        
        pm = service.getSystemService(Context.POWER_SERVICE)
        pm = cast(PowerManager, pm)
        
        _wakelock = pm.newWakeLock(1, "Fiscalberry:ServiceWakeLock")
        _wakelock.acquire()
        return _wakelock
        
    except Exception as e:
        logger.error(f"Error WakeLock: {e}")
        return None


def acquire_wifi_lock():
    """Adquiere WiFi Lock."""
    global _wifi_lock
    
    if not ANDROID_AVAILABLE:
        return None
    
    try:
        from jnius import autoclass, cast
        WifiManager = autoclass('android.net.wifi.WifiManager')
        
        service = PythonService.mService
        if not service:
            return None
        
        wm = service.getSystemService(Context.WIFI_SERVICE)
        wm = cast(WifiManager, wm)
        
        wifi_mode = 4 if ANDROID_API_LEVEL >= 29 else 3
        _wifi_lock = wm.createWifiLock(wifi_mode, "Fiscalberry:ServiceWifiLock")
        _wifi_lock.acquire()
        return _wifi_lock
        
    except Exception as e:
        logger.error(f"Error WiFiLock: {e}")
        return None


def release_hardware_locks():
    """Libera WakeLock y WiFiLock."""
    global _wakelock, _wifi_lock
    
    try:
        if _wakelock is not None and _wakelock.isHeld():
            _wakelock.release()
            _wakelock = None
    except:
        pass
    
    try:
        if _wifi_lock is not None and _wifi_lock.isHeld():
            _wifi_lock.release()
            _wifi_lock = None
    except:
        pass


def create_notification_channel():
    """Crea un canal de notificación para Android 8.0+."""
    if not ANDROID_AVAILABLE or ANDROID_API_LEVEL < 26 or not NotificationChannel:
        return "fiscalberry_service"
    
    try:
        service = PythonService.mService
        if service:
            channel_id = "fiscalberry_service"
            channel = NotificationChannel(channel_id, "Fiscalberry Service", NotificationManager.IMPORTANCE_LOW)
            channel.setDescription("Servicio de impresión Fiscalberry")
            
            notification_service = service.getSystemService(Context.NOTIFICATION_SERVICE)
            notification_manager = cast(NotificationManager, notification_service)
            notification_manager.createNotificationChannel(channel)
            return channel_id
    except:
        pass
    
    return "fiscalberry_service"


def show_foreground_notification():
    """Muestra notificación de servicio en primer plano."""
    if not ANDROID_AVAILABLE:
        return
    
    try:
        service = PythonService.mService
        if not service:
            return
        
        channel_id = create_notification_channel()
        
        intent = Intent(service, PythonActivity)
        intent.setFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TASK)
        
        pending_flags = PendingIntent.FLAG_IMMUTABLE if ANDROID_API_LEVEL >= 23 else PendingIntent.FLAG_UPDATE_CURRENT
        pending_intent = PendingIntent.getActivity(service, 0, intent, pending_flags)
        
        if ANDROID_API_LEVEL >= 26:
            builder = NotificationBuilder(service, channel_id)
        else:
            builder = NotificationBuilder(service)
            builder.setPriority(NotificationBuilder.PRIORITY_LOW)
            
        builder.setContentTitle("Fiscalberry Activo")
        builder.setContentText("Sistema de impresión fiscal en ejecución")
        builder.setSmallIcon(service.getApplicationInfo().icon)
        builder.setContentIntent(pending_intent)
        builder.setOngoing(True)
        
        notification = builder.build()
        
        if ANDROID_API_LEVEL >= 34:
            try:
                ServiceInfo = autoclass('android.content.pm.ServiceInfo')
                # Debe coincidir con el foregroundServiceType del manifest
                # (p4a_hooks/manifest_hook.py) o startForeground lanza excepción.
                # NO agregar DATA_SYNC: en API 35 tiene límite de 6h/día y este
                # servicio es 24/7. Ver el comentario del hook.
                foreground_types = ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE
                service.startForeground(1, notification, foreground_types)
            except:
                service.startForeground(1, notification)
        else:
            service.startForeground(1, notification)
            
    except Exception as e:
        logger.error(f"Error notificación: {e}")


service_controller = None


def run_service_logic():
    """Lógica principal del servicio en segundo plano."""
    global service_controller
    
    logger.info("=== Iniciando Fiscalberry Android Service ===")
    logger.debug(f"API Level: {ANDROID_API_LEVEL}")
    
    # Mostrar notificación
    show_foreground_notification()
    
    try:
        configberry = Configberry()

        # Esperar adopción si es necesario
        if not configberry.is_comercio_adoptado():
            if _lo_inicio_el_sistema():
                # Lo levantó el sistema (equipo recién prendido o app recién
                # actualizada) en un equipo que nunca se vinculó: no hay nada
                # que imprimir. Quedarse esperando sería una notificación fija
                # y la CPU y el WiFi retenidos para siempre en el teléfono de
                # alguien que instaló la app y no la usó. Cuando el equipo se
                # vincule, la app inicia el servicio como siempre.
                logger.info("Equipo sin vincular: el servicio no queda corriendo "
                            "(se inicia al vincular el equipo desde la app).")
                detener_servicio()
                return

            logger.debug("Comercio no adoptado. Esperando adopción...")
            while True:
                sleep(30)
                if configberry.is_comercio_adoptado():
                    logger.info("Comercio adoptado exitosamente")
                    break

        # Adquirir locks. Recién acá: mientras se espera la vinculación no hay
        # ninguna conexión que mantener viva, y retener la CPU y el WiFi sin
        # motivo es batería que se va (y Google Play lo penaliza).
        if acquire_wakelock():
            logger.debug("WakeLock adquirido")
        if acquire_wifi_lock():
            logger.debug("WiFiLock adquirido")

        # Loop de vida del servicio con retry + backoff. Antes, cualquier
        # excepción (config a medias, red caída al arrancar, etc.) terminaba
        # el proceso Python y dejaba la notificación "Fiscalberry Activo"
        # zombie: ícono visible, cero MQTT/SocketIO detrás. El servicio NUNCA
        # debe morir por un error transitorio: reintenta para siempre.
        logger.info("Comercio adoptado. Iniciando servicios...")
        backoff = 5
        while True:
            started_at = monotonic()
            try:
                service_controller = ServiceController()

                logger.debug("Iniciando controlador de servicios...")
                # Bloqueante: solo retorna si su loop interno de reconexión corta.
                service_controller.start()
                logger.warning("ServiceController.start() retornó inesperadamente")
            except Exception as e:
                logger.error(f"Error en servicio: {e}", exc_info=True)
            finally:
                # SIEMPRE frenar y esperar a los hilos ANTES de reciclar, incluso
                # si start() retornó sin excepción. El orden importa: los hilos
                # viejos leen self._stop_event del singleton, así que si se
                # resetea antes de que mueran pasan a mirar el evento nuevo (en
                # limpio), nunca ven el stop y siguen vivos — dos consumers MQTT
                # con el mismo client id peleándose contra el broker.
                if service_controller:
                    try:
                        # NO usar stop(): en este proceso (sin Kivy) cae en
                        # stop_for_cli(), que hace sys.exit(0) y mata el servicio.
                        service_controller._stop_services_only()
                    except Exception as stop_err:
                        logger.error(f"Error al detener servicios: {stop_err}")

            # Recién ahora que los hilos murieron, estado limpio para la próxima.
            ServiceController.reset_singleton()
            service_controller = None

            if monotonic() - started_at > 600:
                # Corrió estable un buen rato: el problema es nuevo, resetear backoff.
                backoff = 5
            logger.warning(f"Reiniciando servicios en {backoff}s...")
            sleep(backoff)
            backoff = min(backoff * 2, 300)

    except KeyboardInterrupt:
        logger.debug("Interrupción detectada")
    except Exception as e:
        logger.error(f"Error fatal en servicio: {e}", exc_info=True)
    finally:
        if service_controller:
            try:
                # _stop_services_only y no stop(): ver comentario de arriba.
                service_controller._stop_services_only()
                logger.info("Servicios detenidos correctamente")
            except Exception as e:
                logger.error(f"Error al detener: {e}")

        release_hardware_locks()
        logger.info("=== Finalizando Fiscalberry Android Service ===")


if __name__ == "__main__":
    run_service_logic()