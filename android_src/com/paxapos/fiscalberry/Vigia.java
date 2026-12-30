package com.paxapos.fiscalberry;

import android.app.ActivityManager;
import android.app.job.JobInfo;
import android.app.job.JobParameters;
import android.app.job.JobScheduler;
import android.app.job.JobService;
import android.content.ComponentName;
import android.content.Context;
import android.util.Log;

import java.io.File;
import java.util.List;

/**
 * Vigila, desde fuera del servicio de impresión, que el servicio siga
 * corriendo, y si no lo vuelve a iniciar.
 *
 * El servicio es "sticky" y Android lo reinicia solo cuando su proceso muere,
 * pero no siempre: no lo hace si alguien tocó "Detener" en la lista de apps
 * activas (Android 13+), tarda cada vez más si se cae varias veces seguidas, y
 * no vuelve a intentarlo después de negarle el paso a primer plano. En esos
 * casos nadie imprimía hasta que alguien abría la app.
 *
 * Es un trabajo de JobScheduler y no una alarma: no pide ningún permiso que
 * haya que justificar, Android lo sigue corriendo después de un "Detener", y
 * queda programado al reiniciar el equipo. Corre cada 15 minutos, que es el
 * mínimo de Android para un trabajo periódico; con el equipo en reposo Android
 * lo demora hasta su próxima ventana de mantenimiento.
 *
 * Lo que NO hace:
 *
 *  - Nada en un equipo sin vincular: ni iniciar el servicio ni seguir
 *    programado.
 *  - Nada si detuvieron el servicio desde la pantalla. Sigue programado, para
 *    cuando lo vuelvan a iniciar.
 *  - Detener o matar al servicio. Si está colgado pero vivo no lo toca: de
 *    eso se ocupa el propio proceso (ver Autocontrol).
 *  - Insistir. Si Android no deja iniciarlo, avisa con una notificación (ver
 *    Arranque.rechazado) y espera a la próxima pasada.
 *  - Avisar antes de tiempo al prender el equipo, cuando puede correr antes
 *    que el receptor de arranque (ver ArranqueDelEquipo).
 */
public class Vigia extends JobService {

    private static final String TAG = "FiscalberryVigia";

    /** Identifica el trabajo ante Android: no cambiarlo, o quedarían dos. */
    static final int ID_DEL_TRABAJO = 4801;

    private static final long CADA_MS = 15 * 60 * 1000L;

    /**
     * El proceso aparte en el que corre el servicio (android:process en el
     * manifest, que arma python-for-android). play_manifest_hook.py corta el
     * build si deja de llamarse así.
     */
    static final String PROCESO_DEL_SERVICIO = ":service_fiscalberryservice";

    /**
     * Deja el vigía programado si el equipo está vinculado. Se llama cada vez
     * que el servicio arranca y al prender el equipo. Nunca lanza.
     */
    static void programarSiHaceFalta(Context contexto) {
        try {
            if (!EstadoEnDisco.equipoVinculado(EstadoEnDisco.carpeta(contexto))) {
                return;
            }
            JobScheduler agenda =
                    (JobScheduler) contexto.getSystemService(Context.JOB_SCHEDULER_SERVICE);
            // Programarlo de nuevo reinicia la cuenta de los 15 minutos: con un
            // servicio que se cae y vuelve seguido, el vigía no correría nunca.
            JobInfo programado = agenda.getPendingJob(ID_DEL_TRABAJO);
            if (programado != null && programado.isPeriodic() && programado.isPersisted()
                    && programado.getIntervalMillis() == CADA_MS) {
                return;
            }
            JobInfo trabajo = new JobInfo.Builder(
                    ID_DEL_TRABAJO, new ComponentName(contexto, Vigia.class))
                    .setPeriodic(CADA_MS)
                    // Sigue programado después de reiniciar el equipo (usa el
                    // permiso RECEIVE_BOOT_COMPLETED, que la app ya tiene).
                    .setPersisted(true)
                    .build();
            if (agenda.schedule(trabajo) != JobScheduler.RESULT_SUCCESS) {
                Log.e(TAG, "Android no aceptó programar el vigía del servicio de impresión");
            }
        } catch (Throwable e) {
            Log.e(TAG, "No se pudo programar el vigía del servicio de impresión", e);
        }
    }

    @Override
    public boolean onStartJob(JobParameters parametros) {
        try {
            revisar(getApplicationContext());
        } catch (Throwable e) {
            Log.e(TAG, "El vigía no pudo revisar el servicio de impresión", e);
        }
        // false: el trabajo ya terminó, no queda nada corriendo.
        return false;
    }

    @Override
    public boolean onStopJob(JobParameters parametros) {
        return false;
    }

    private static void revisar(Context contexto) {
        File carpeta = EstadoEnDisco.carpeta(contexto);
        if (!EstadoEnDisco.equipoVinculado(carpeta)) {
            JobScheduler agenda =
                    (JobScheduler) contexto.getSystemService(Context.JOB_SCHEDULER_SERVICE);
            agenda.cancel(ID_DEL_TRABAJO);
            return;
        }
        if (EstadoEnDisco.detenidoPorElUsuario(carpeta)) {
            return;
        }
        // Caído es sin estado reciente y sin proceso. El estado solo no
        // alcanza: con el equipo en reposo Android congela también al
        // servicio, y al despertar el vigía puede correr antes de que el
        // servicio vuelva a escribir.
        if (EstadoEnDisco.servicioVivo(carpeta, System.currentTimeMillis())
                || existeElProcesoDelServicio(contexto)) {
            return;
        }
        Log.i(TAG, "El servicio de impresión no da señales de vida: se lo inicia");
        Throwable motivo = Arranque.pedirInicio(contexto, "el vigía");
        if (motivo == null) {
            return;
        }
        if (ArranqueDelEquipo.cederleElTurnoAlReceptor(contexto)) {
            Log.i(TAG, "El equipo recién prende: el servicio lo inicia el arranque del "
                    + "sistema. Si no pasa, se avisa en la próxima pasada");
            return;
        }
        Arranque.rechazado(contexto, "vigia", motivo);
    }

    /**
     * El proceso del servicio termina cuando el servicio termina
     * (python-for-android lo mata en onDestroy), así que si existe, el servicio
     * está iniciado. Android solo informa los procesos de la propia app.
     */
    private static boolean existeElProcesoDelServicio(Context contexto) {
        try {
            ActivityManager actividad =
                    (ActivityManager) contexto.getSystemService(Context.ACTIVITY_SERVICE);
            List<ActivityManager.RunningAppProcessInfo> procesos =
                    actividad.getRunningAppProcesses();
            if (procesos == null) {
                return false;
            }
            String buscado = contexto.getPackageName() + PROCESO_DEL_SERVICIO;
            for (ActivityManager.RunningAppProcessInfo proceso : procesos) {
                if (buscado.equals(proceso.processName)) {
                    return true;
                }
            }
        } catch (Throwable e) {
            Log.w(TAG, "No se pudo ver qué procesos de la app están corriendo", e);
        }
        return false;
    }
}
