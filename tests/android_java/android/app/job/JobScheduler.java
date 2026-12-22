package android.app.job;

import android.Simulador;

/** Doble de prueba. */
public class JobScheduler {

    public static final int RESULT_FAILURE = 0;
    public static final int RESULT_SUCCESS = 1;

    public int schedule(JobInfo trabajo) {
        Simulador.trabajos.put(trabajo.id, trabajo);
        Simulador.diario.add("trabajo programado id=" + trabajo.id
                + " servicio=" + trabajo.servicio.getClassName()
                + " cada=" + trabajo.cadaMs
                + " persistente=" + trabajo.persistente);
        return RESULT_SUCCESS;
    }

    public void cancel(int id) {
        if (Simulador.trabajos.remove(id) != null) {
            Simulador.diario.add("trabajo cancelado id=" + id);
        }
    }

    public JobInfo getPendingJob(int id) {
        return Simulador.trabajos.get(id);
    }
}
