package com.paxapos.fiscalberry;

import android.app.ActivityManager;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.graphics.drawable.Icon;
import android.os.Build;
import android.util.Log;

/**
 * Las notificaciones de la app: la fija del servicio de impresión y el aviso
 * de que no se está imprimiendo.
 */
final class Avisos {

    private static final String TAG = "FiscalberryAvisos";

    /**
     * La notificación fija del servicio. El servicio Python le cambia el texto
     * publicando otra con este mismo canal y este mismo número
     * (fiscalberry/android/app/service.py): tienen que coincidir.
     */
    static final String CANAL_DEL_SERVICIO = "fiscalberry_service";
    static final int ID_DEL_SERVICIO = 1;

    /** El aviso "Fiscalberry no está imprimiendo". */
    static final String CANAL_DE_AVISOS = "fiscalberry_avisos";
    static final int ID_NO_ESTA_IMPRIMIENDO = 2;

    /** El canal de la notificación de relleno de python-for-android. */
    private static final String CANAL_DE_RELLENO = "org.kivy.p4a" + ID_DEL_SERVICIO;

    private Avisos() {}

    /**
     * La notificación con la que el servicio pasa a primer plano. Silenciosa:
     * está siempre a la vista, no tiene que sonar ni asomarse.
     */
    static Notification delServicio(Context contexto) {
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationManager gestor = administrador(contexto);
            NotificationChannel canal = new NotificationChannel(
                    CANAL_DEL_SERVICIO, "Servicio de impresión",
                    NotificationManager.IMPORTANCE_LOW);
            canal.setDescription("Muestra que Fiscalberry está recibiendo e imprimiendo.");
            gestor.createNotificationChannel(canal);
            try {
                // Las versiones que arrancaban con la notificación de
                // python-for-android dejaron su canal ("Background Service1")
                // en los ajustes de la app.
                gestor.deleteNotificationChannel(CANAL_DE_RELLENO);
            } catch (RuntimeException e) {
                Log.w(TAG, "No se pudo borrar el canal " + CANAL_DE_RELLENO, e);
            }
        }
        return armar(contexto, CANAL_DEL_SERVICIO, Notification.PRIORITY_LOW)
                .setContentTitle("Fiscalberry")
                .setContentText("Iniciando el servicio de impresión…")
                .setOngoing(true)
                .build();
    }

    /**
     * Avisa que el equipo debería estar imprimiendo y no lo está. «Reanudar»
     * inicia el servicio sin abrir la app: que alguien toque el botón de una
     * notificación es de los pocos casos en que Android 12+ lo deja iniciar en
     * segundo plano. Con la batería de la app en "Restringida" no alcanza:
     * Android cerraría el servicio al rato, y lo que hay que hacer lo explica la
     * pantalla. El aviso se va recién cuando el servicio arrancó. Tiene que
     * notarse (suena y se asoma), y se puede descartar.
     */
    static void noEstaImprimiendo(Context contexto) {
        NotificationManager gestor = administrador(contexto);
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationChannel canal = new NotificationChannel(
                    CANAL_DE_AVISOS, "Impresión detenida",
                    NotificationManager.IMPORTANCE_HIGH);
            canal.setDescription("Avisa cuando Fiscalberry dejó de imprimir.");
            gestor.createNotificationChannel(canal);
        }
        // setDefaults: el sonido en Android 7; desde Android 8 lo decide el canal.
        Notification.Builder aviso = armar(contexto, CANAL_DE_AVISOS, Notification.PRIORITY_HIGH)
                .setContentTitle("Fiscalberry no está imprimiendo")
                .setDefaults(Notification.DEFAULT_ALL)
                .setAutoCancel(true);
        PendingIntent reanudar =
                bateriaRestringida(contexto) ? null : iniciarElServicio(contexto);
        if (reanudar != null) {
            aviso.setContentText("Tocá «Reanudar» para volver a imprimir.")
                    .addAction(new Notification.Action.Builder(
                            Icon.createWithResource(contexto, contexto.getApplicationInfo().icon),
                            "Reanudar", reanudar).build());
        } else {
            aviso.setContentText("Tocá para abrir.");
        }
        gestor.notify(ID_NO_ESTA_IMPRIMIENDO, aviso.build());
    }

    static void quitarNoEstaImprimiendo(Context contexto) {
        administrador(contexto).cancel(ID_NO_ESTA_IMPRIMIENDO);
    }

    private static boolean bateriaRestringida(Context contexto) {
        return Build.VERSION.SDK_INT >= 28
                && ((ActivityManager) contexto.getSystemService(Context.ACTIVITY_SERVICE))
                        .isBackgroundRestricted();
    }

    private static NotificationManager administrador(Context contexto) {
        return (NotificationManager) contexto.getSystemService(Context.NOTIFICATION_SERVICE);
    }

    /** Lo común a las dos: ícono, canal (o prioridad, antes de Android 8) y abrir la app al tocarla. */
    private static Notification.Builder armar(Context contexto, String canal, int prioridad) {
        Notification.Builder notificacion;
        if (Build.VERSION.SDK_INT >= 26) {
            notificacion = new Notification.Builder(contexto, canal);
        } else {
            notificacion = new Notification.Builder(contexto).setPriority(prioridad);
        }
        notificacion.setSmallIcon(contexto.getApplicationInfo().icon).setOnlyAlertOnce(true);
        PendingIntent abrir = abrirLaApp(contexto);
        if (abrir != null) {
            notificacion.setContentIntent(abrir);
        }
        return notificacion;
    }

    private static PendingIntent iniciarElServicio(Context contexto) {
        try {
            Intent servicio = Arranque.pedido(contexto);
            int banderas = PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT;
            return Build.VERSION.SDK_INT >= 26
                    ? PendingIntent.getForegroundService(contexto, 0, servicio, banderas)
                    : PendingIntent.getService(contexto, 0, servicio, banderas);
        } catch (RuntimeException e) {
            // Sin el botón, el aviso sigue sirviendo: tocarlo abre la app.
            Log.w(TAG, "No se pudo armar el botón «Reanudar»", e);
            return null;
        }
    }

    /**
     * El mismo pedido que hace el ícono de la app: si ya está abierta la trae
     * al frente en vez de arrancarla de nuevo.
     */
    private static PendingIntent abrirLaApp(Context contexto) {
        try {
            Intent pantalla = contexto.getPackageManager()
                    .getLaunchIntentForPackage(contexto.getPackageName());
            if (pantalla == null) {
                return null;
            }
            return PendingIntent.getActivity(contexto, 0, pantalla,
                    PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        } catch (RuntimeException e) {
            // Sin esto la notificación sale igual; solo no hace nada al tocarla.
            Log.w(TAG, "No se pudo armar el pedido para abrir la app", e);
            return null;
        }
    }
}
