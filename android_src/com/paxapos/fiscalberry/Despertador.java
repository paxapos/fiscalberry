package com.paxapos.fiscalberry;

import android.app.AlarmManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.PowerManager;
import android.os.SystemClock;
import android.util.Log;

import java.util.Timer;
import java.util.TimerTask;

/**
 * Despierta al equipo si el servicio de impresión muere con la pantalla apagada.
 *
 * Android reinicia el servicio a los pocos segundos, pero los cuenta con un
 * reloj que no avanza mientras la CPU duerme. El que retenía la CPU era el
 * propio servicio: al morir, el equipo se dormía antes del reinicio y no se
 * imprimía hasta que algo lo despertara.
 *
 * El servicio, mientras vive, va posponiendo una alarma. Si muere, nadie la
 * pospone, suena y mantiene despierto al equipo el rato que Android necesita.
 * Con el servicio vivo no suena nunca, así que no gasta batería.
 *
 * No inicia el servicio: desde Android 12 una alarma no puede, y el reinicio de
 * Android sí. Si Android tampoco lo reinicia, queda el vigía (ver Vigia). La
 * alarma es inexacta a propósito: las exactas piden un permiso que Google Play
 * reserva a relojes y calendarios.
 */
public class Despertador extends BroadcastReceiver {

    private static final String TAG = "FiscalberryDespertador";

    private static final long SUENA_A_LOS_MS = 3 * 60 * 1000L;
    private static final long POSPONER_CADA_MS = 1 * 60 * 1000L;

    /** Android da un minuto para atender un aviso; los primeros reinicios tardan 1, 4 y 16 s. */
    private static final long DESPIERTO_MS = 45 * 1000L;

    private static Timer cuidador;

    private static PowerManager.WakeLock candado;

    /** Desde el proceso del servicio: deja la alarma puesta y la pospone mientras viva. */
    static synchronized void cuidar(Context contexto) {
        if (cuidador != null) {
            return;
        }
        final Context app = contexto.getApplicationContext();
        posponer(app);
        cuidador = new Timer("despertador", true);
        cuidador.schedule(new TimerTask() {
            @Override
            public void run() {
                posponer(app);
            }
        }, POSPONER_CADA_MS, POSPONER_CADA_MS);
    }

    private static void posponer(Context contexto) {
        try {
            if (!EstadoEnDisco.equipoVinculado(EstadoEnDisco.carpeta(contexto))) {
                return;
            }
            PendingIntent aviso = PendingIntent.getBroadcast(
                    contexto, 0, new Intent(contexto, Despertador.class),
                    PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
            ((AlarmManager) contexto.getSystemService(Context.ALARM_SERVICE)).setAndAllowWhileIdle(
                    AlarmManager.ELAPSED_REALTIME_WAKEUP,
                    SystemClock.elapsedRealtime() + SUENA_A_LOS_MS, aviso);
        } catch (Throwable e) {
            Log.e(TAG, "No se pudo dejar puesta la alarma que cuida al servicio", e);
        }
    }

    @Override
    public void onReceive(final Context contexto, Intent intent) {
        // Mientras el aviso no se da por atendido Android considera activo al
        // proceso; si no, le anularía el candado.
        final PendingResult aviso = goAsync();
        new Thread("despertador") {
            @Override
            public void run() {
                try {
                    if (EstadoEnDisco.equipoVinculado(EstadoEnDisco.carpeta(contexto))) {
                        Log.i(TAG, "El servicio de impresión dejó de correr: equipo despierto "
                                + "mientras Android lo reinicia");
                        candado = retenerCpu(contexto, "Fiscalberry:Despertador", DESPIERTO_MS);
                        SystemClock.sleep(DESPIERTO_MS);
                    }
                } catch (Throwable e) {
                    Log.e(TAG, "No se pudo mantener despierto al equipo", e);
                } finally {
                    aviso.finish();
                }
            }
        }.start();
    }

    /**
     * Retiene la CPU hasta que venza. Hay que guardar lo que devuelve: Android
     * suelta el candado si el objeto se pierde. null si no se pudo.
     */
    static PowerManager.WakeLock retenerCpu(Context contexto, String etiqueta, long milisegundos) {
        try {
            PowerManager.WakeLock candado =
                    ((PowerManager) contexto.getSystemService(Context.POWER_SERVICE))
                            .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, etiqueta);
            candado.acquire(milisegundos);
            return candado;
        } catch (RuntimeException e) {
            Log.w(TAG, "No se pudo retener la CPU (" + etiqueta + ")", e);
            return null;
        }
    }
}
