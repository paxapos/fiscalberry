package android.app;

import android.os.Build;

/** Doble de prueba: los canales de notificación existen desde Android 8 (API 26). */
public final class NotificationChannel {

    final String id;
    final CharSequence nombre;
    final int importancia;

    public NotificationChannel(String id, CharSequence nombre, int importancia) {
        if (Build.VERSION.SDK_INT < 26) {
            throw new NoClassDefFoundError("android.app.NotificationChannel es de Android 8");
        }
        this.id = id;
        this.nombre = nombre;
        this.importancia = importancia;
    }

    public void setDescription(String descripcion) {}
}
