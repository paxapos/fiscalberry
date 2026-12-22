package android.app;

import android.Simulador;

import java.util.ArrayList;
import java.util.List;

/** Doble de prueba. */
public class ActivityManager {

    public static class RunningAppProcessInfo {
        public String processName;
    }

    public List<RunningAppProcessInfo> getRunningAppProcesses() {
        if (Simulador.procesos == null) {
            return null;
        }
        List<RunningAppProcessInfo> procesos = new ArrayList<RunningAppProcessInfo>();
        for (String nombre : Simulador.procesos) {
            RunningAppProcessInfo proceso = new RunningAppProcessInfo();
            proceso.processName = nombre;
            procesos.add(proceso);
        }
        return procesos;
    }
}
