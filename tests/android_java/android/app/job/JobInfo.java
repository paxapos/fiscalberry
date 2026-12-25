package android.app.job;

import android.content.ComponentName;

/** Doble de prueba: lo mínimo de android.app.job.JobInfo que usa la app. */
public class JobInfo {

    int id;
    ComponentName servicio;
    long cadaMs;
    boolean periodico;
    boolean persistente;

    public int getId() { return id; }
    public boolean isPeriodic() { return periodico; }
    public boolean isPersisted() { return persistente; }
    public long getIntervalMillis() { return cadaMs; }

    public static final class Builder {

        private final JobInfo trabajo = new JobInfo();

        public Builder(int id, ComponentName servicio) {
            trabajo.id = id;
            trabajo.servicio = servicio;
        }

        public Builder setPeriodic(long cadaMs) {
            trabajo.periodico = true;
            trabajo.cadaMs = cadaMs;
            return this;
        }

        public Builder setPersisted(boolean persistente) {
            trabajo.persistente = persistente;
            return this;
        }

        public JobInfo build() {
            return trabajo;
        }
    }
}
