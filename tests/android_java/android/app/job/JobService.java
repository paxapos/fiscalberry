package android.app.job;

import android.app.Service;

/** Doble de prueba. */
public abstract class JobService extends Service {

    public abstract boolean onStartJob(JobParameters parametros);

    public abstract boolean onStopJob(JobParameters parametros);
}
