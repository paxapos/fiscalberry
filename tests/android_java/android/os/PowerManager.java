package android.os;

import android.Simulador;

/** Doble de prueba: lo mínimo de android.os.PowerManager que usa la app. */
public class PowerManager {

    public static final int PARTIAL_WAKE_LOCK = 1;

    public WakeLock newWakeLock(int tipo, String etiqueta) {
        if (Simulador.niegaElCandado) {
            throw new SecurityException("android.permission.WAKE_LOCK");
        }
        return new WakeLock(tipo, etiqueta);
    }

    public final class WakeLock {
        private final int tipo;
        private final String etiqueta;

        private WakeLock(int tipo, String etiqueta) {
            this.tipo = tipo;
            this.etiqueta = etiqueta;
        }

        public void acquire(long milisegundos) {
            Simulador.diario.add("candado " + etiqueta + " tipo=" + tipo + " ms=" + milisegundos);
        }
    }
}
