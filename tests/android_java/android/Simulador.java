package android;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.job.JobInfo;

import java.io.File;
import java.io.FileDescriptor;
import java.io.FileOutputStream;
import java.io.PrintStream;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;

/**
 * No existe en Android: es el equipo de mentira que comparten los dobles de
 * prueba. Lo que la app le pide a Android queda anotado en `diario`, y el test
 * decide de antemano cómo responde Android.
 */
public final class Simulador {

    private Simulador() {}

    /** La carpeta files de la app (Context.getFilesDir()). */
    public static File archivos = new File(".");

    public static final List<String> diario =
            Collections.synchronizedList(new ArrayList<String>());

    /**
     * Android 12+: con la app en segundo plano y sin "sin restricciones de
     * batería", ni startForegroundService() ni startForeground() están
     * permitidos.
     */
    public static boolean dejaPasarAPrimerPlano = true;

    public static final Map<Integer, JobInfo> trabajos = new TreeMap<Integer, JobInfo>();
    public static final Map<Integer, Notification> notificaciones =
            new TreeMap<Integer, Notification>();
    public static final Map<String, NotificationChannel> canales =
            new TreeMap<String, NotificationChannel>();

    /**
     * Los procesos de la app que Android informa (null: no informa nada). El
     * de la pantalla está siempre: es donde corren el receptor y el vigía.
     */
    public static List<String> procesos =
            new ArrayList<String>(Collections.singletonList("com.paxapos.fiscalberry"));

    /** Lo que lee el test: el diario, una cosa por línea, siempre en UTF-8. */
    public static void imprimirDiario() throws Exception {
        PrintStream salida = new PrintStream(new FileOutputStream(FileDescriptor.out), true, "UTF-8");
        for (String linea : diario) {
            salida.println(linea);
        }
    }

    /** android.app.ForegroundServiceStartNotAllowedException es una IllegalStateException. */
    public static void exigirPrimerPlano(String llamada) {
        if (!dejaPasarAPrimerPlano) {
            throw new IllegalStateException(
                    llamada + " not allowed due to mAllowStartForeground false");
        }
    }
}
