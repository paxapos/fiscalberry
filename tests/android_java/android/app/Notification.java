package android.app;

import android.Simulador;
import android.content.Context;
import android.graphics.drawable.Icon;
import android.os.Build;

/** Doble de prueba: lo mínimo de android.app.Notification que usa la app. */
public class Notification {

    public static final int PRIORITY_LOW = -1;
    public static final int PRIORITY_HIGH = 1;
    public static final int DEFAULT_ALL = -1;
    public static final int DEFAULT_SOUND = 1;

    String canal;
    CharSequence titulo;
    CharSequence texto;
    int icono;
    int prioridad;
    boolean fija;
    boolean seVaAlTocarla;
    boolean soloAvisaUnaVez;
    int avisos;
    PendingIntent alTocarla;
    Action accion;

    /** Solo del doble: una línea para el diario del test. */
    public String descripcion(int id) {
        return "id=" + id
                + " canal=" + canal
                + " prioridad=" + prioridad
                + " fija=" + fija
                + " seVaAlTocarla=" + seVaAlTocarla
                + " unaVez=" + soloAvisaUnaVez
                + " icono=" + (icono != 0)
                + " abre=" + (alTocarla != null ? alTocarla.pedido.abre : null)
                + " inmutable=" + (alTocarla != null
                        && (alTocarla.banderas & PendingIntent.FLAG_IMMUTABLE) != 0)
                + (accion != null ? " boton=" + accion.titulo + "(" + accion.alTocarla + ")" : "")
                + " texto=" + titulo + " / " + texto;
    }

    /** Solo del doble: FLAG_ONLY_ALERT_ONCE. */
    public boolean soloAvisaUnaVez() {
        return soloAvisaUnaVez;
    }

    /** Solo del doble: si al mostrarla Android hace sonar el equipo. */
    public boolean suena() {
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationChannel porDonde = Simulador.canales.get(canal);
            return porDonde != null && porDonde.importancia >= NotificationManager.IMPORTANCE_DEFAULT;
        }
        return (avisos & DEFAULT_SOUND) != 0;
    }

    public static class Action {

        CharSequence titulo;
        PendingIntent alTocarla;

        public static final class Builder {

            private final Action accion = new Action();

            public Builder(Icon icono, CharSequence titulo, PendingIntent alTocarla) {
                accion.titulo = titulo;
                accion.alTocarla = alTocarla;
            }

            public Action build() {
                return accion;
            }
        }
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
        public Builder setOnlyAlertOnce(boolean unaVez) { n.soloAvisaUnaVez = unaVez; return this; }
        public Builder setPriority(int prioridad) { n.prioridad = prioridad; return this; }
        public Builder setDefaults(int avisos) { n.avisos = avisos; return this; }

        public Builder addAction(Action accion) { n.accion = accion; return this; }

        public Notification build() {
            return n;
        }
    }
}
