package android.content;

import android.Simulador;

/** Doble de prueba. */
public abstract class BroadcastReceiver {
    public abstract void onReceive(Context context, Intent intent);

    public final PendingResult goAsync() {
        return new PendingResult();
    }

    public static class PendingResult {
        public final void finish() {
            Simulador.diario.add("aviso atendido");
        }
    }
}
