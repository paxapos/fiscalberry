package android.os;

import android.Simulador;

/** Doble de prueba: un reloj quieto, y dormir no tarda. */
public final class SystemClock {

    private SystemClock() {}

    public static long elapsedRealtime() {
        return 1000000L;
    }

    public static void sleep(long milisegundos) {
        Simulador.diario.add("espera ms=" + milisegundos);
    }
}
