package android.app;

import android.Simulador;
import android.os.Build;

/** Doble de prueba. */
public class NotificationManager {

    public static final int IMPORTANCE_LOW = 2;
    public static final int IMPORTANCE_HIGH = 4;

    public void createNotificationChannel(NotificationChannel canal) {
        if (!Simulador.canales.containsKey(canal.id)) {
            Simulador.diario.add("canal " + canal.id + " importancia=" + canal.importancia);
        }
        Simulador.canales.put(canal.id, canal);
    }

    public void deleteNotificationChannel(String id) {
        if (Build.VERSION.SDK_INT < 26) {
            throw new NoSuchMethodError("deleteNotificationChannel() es de Android 8 (API 26)");
        }
        Simulador.diario.add("canal borrado " + id);
        Simulador.canales.remove(id);
    }

    public void notify(int id, Notification notificacion) {
        if (Build.VERSION.SDK_INT >= 26 && !Simulador.canales.containsKey(notificacion.canal)) {
            // Lo que hace Android: la descarta sin avisarle a la app.
            Simulador.diario.add("notificacion descartada: no existe el canal "
                    + notificacion.canal);
            return;
        }
        Simulador.notificaciones.put(id, notificacion);
        Simulador.diario.add("notificacion " + notificacion.descripcion(id));
    }

    public void cancel(int id) {
        if (Simulador.notificaciones.remove(id) != null) {
            Simulador.diario.add("notificacion quitada id=" + id);
        }
    }
}
