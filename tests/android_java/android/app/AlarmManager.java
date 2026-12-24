package android.app;

import android.Simulador;
import android.os.SystemClock;

/** Doble de prueba: lo mínimo de android.app.AlarmManager que usa la app. */
public class AlarmManager {

    public static final int ELAPSED_REALTIME_WAKEUP = 2;

    public void setAndAllowWhileIdle(int tipo, long cuando, PendingIntent pedido) {
        Simulador.diario.add("alarma tipo=" + tipo + " en=" + (cuando - SystemClock.elapsedRealtime())
                + " para=" + pedido.pedido.clase
                + " vez=" + pedido.pedido.getIntExtra("vez", -1)
                + " inmutable=" + ((pedido.banderas & PendingIntent.FLAG_IMMUTABLE) != 0)
                + " reemplaza=" + ((pedido.banderas & PendingIntent.FLAG_UPDATE_CURRENT) != 0));
    }
}
