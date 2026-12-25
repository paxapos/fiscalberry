package android.os;

import android.Simulador;

/** Doble de prueba: terminar el proceso solo queda anotado. */
public class Process {

    public static int myPid() {
        return 4321;
    }

    public static void sendSignal(int pid, int senal) {
        Simulador.diario.add("señal " + senal + " a " + pid);
    }

    public static void killProcess(int pid) {
        Simulador.diario.add("proceso terminado " + pid);
    }
}
