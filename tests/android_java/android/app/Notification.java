package android.app;

import android.content.Context;
import android.os.Build;

/** Doble de prueba: lo mínimo de android.app.Notification que usa la app. */
public class Notification {

    public static final int PRIORITY_LOW = -1;
    public static final int PRIORITY_HIGH = 1;
    public static final int DEFAULT_ALL = -1;

    String canal;
    CharSequence titulo;
    CharSequence texto;
    int icono;
    int prioridad;
    boolean fija;
    boolean seVaAlTocarla;
    PendingIntent alTocarla;

    /** Solo del doble: una línea para el diario del test. */
    public String descripcion(int id) {
        return "id=" + id
                + " canal=" + canal
                + " prioridad=" + prioridad
                + " fija=" + fija
                + " icono=" + (icono != 0)
                + " abre=" + (alTocarla != null ? alTocarla.pedido.abre : null)
                + " inmutable=" + (alTocarla != null
                        && (alTocarla.banderas & PendingIntent.FLAG_IMMUTABLE) != 0)
                + " texto=" + titulo + " / " + texto;
    }

    public static class Builder {

        private final Notification n = new Notification();

        public Builder(Context contexto) {}

        public Builder(Context contexto, String canal) {
            if (Build.VERSION.SDK_INT < 26) {
                throw new NoSuchMethodError("Notification.Builder(Context, String) es de API 26");
            }
            n.canal = canal;
        }

        public Builder setContentTitle(CharSequence titulo) { n.titulo = titulo; return this; }
        public Builder setContentText(CharSequence texto) { n.texto = texto; return this; }
        public Builder setSmallIcon(int icono) { n.icono = icono; return this; }
        public Builder setContentIntent(PendingIntent alTocarla) { n.alTocarla = alTocarla; return this; }
        public Builder setOngoing(boolean fija) { n.fija = fija; return this; }
        public Builder setAutoCancel(boolean seVa) { n.seVaAlTocarla = seVa; return this; }
        public Builder setOnlyAlertOnce(boolean unaVez) { return this; }
        public Builder setPriority(int prioridad) { n.prioridad = prioridad; return this; }
        public Builder setDefaults(int avisos) { return this; }

        public Notification build() {
            return n;
        }
    }
}
