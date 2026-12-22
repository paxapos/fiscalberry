package android.app;

import android.Simulador;
import android.content.Context;

/** Doble de prueba: lo mínimo de android.app.Service que usa la app. */
public class Service extends Context {

    public final void startForeground(int id, Notification notificacion) {
        Simulador.exigirPrimerPlano("Service.startForeground()");
        Simulador.notificaciones.put(id, notificacion);
        Simulador.diario.add("primer plano " + notificacion.descripcion(id));
    }

    public void stopSelf() {
        Simulador.diario.add("stopSelf");
    }
}
