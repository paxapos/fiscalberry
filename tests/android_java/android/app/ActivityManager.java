package android.app;

import android.Simulador;
import android.content.ComponentName;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/** Doble de prueba. */
public class ActivityManager {

    public static class RunningAppProcessInfo {
        public String processName;
    }

    public static class RunningServiceInfo {
        public ComponentName service;
        public boolean foreground;
    }

    /** Android 9+: el usuario dejó la batería de la app en "Restringida". */
    public boolean isBackgroundRestricted() {
        return Simulador.bateriaRestringida;
    }

    /** Desde Android 8 solo informa los servicios de la propia app. */
    public List<RunningServiceInfo> getRunningServices(int cuantos) {
        List<RunningServiceInfo> servicios = new ArrayList<RunningServiceInfo>();
        if (!Simulador.informaLosServicios) {
            return servicios;
        }
        for (Map.Entry<String, Boolean> servicio : Simulador.servicios.entrySet()) {
            RunningServiceInfo info = new RunningServiceInfo();
            info.service = new ComponentName("com.paxapos.fiscalberry", servicio.getKey());
            info.foreground = servicio.getValue();
            servicios.add(info);
        }
        return servicios;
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
