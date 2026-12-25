package android.app;

import android.Simulador;
import android.content.Context;

/** Doble de prueba: lo mínimo de android.app.Service que usa la app. */
public class Service extends Context {

    /** Android crea el servicio: desde acá figura entre los que corren. */
    public Service() {
        Simulador.servicios.put(getClass().getName(), Boolean.FALSE);
    }

    public final void startForeground(int id, Notification notificacion) {
        if (Simulador.mientrasAndroidContesta != null) {
            Simulador.mientrasAndroidContesta.run();
        }
        Simulador.exigirPrimerPlano("Service.startForeground()");
        if (Simulador.bateriaRestringida) {
            // ActiveServices: "Service.startForeground() not allowed due to bg
            // restriction". Ni excepción ni notificación.
            Simulador.diario.add("Android ignoró Service.startForeground()");
            return;
        }
        Simulador.servicios.put(getClass().getName(), Boolean.TRUE);
        Simulador.mostrar("primer plano", id, notificacion);
    }

    public void stopSelf() {
        Simulador.diario.add("stopSelf");
    }
}
