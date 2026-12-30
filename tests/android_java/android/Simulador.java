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
     * Android 12+: con la app en segundo plano, ni startForegroundService() ni
     * startForeground() están permitidos, salvo excepciones.
     */
    public static boolean dejaPasarAPrimerPlano = true;

    /**
     * Android 9+: el usuario dejó la batería de la app en "Restringida". Acá
     * Android no lanza nada: descarta el pedido de inicio (devuelve null) e
     * ignora el paso a primer plano.
     */
    public static boolean bateriaRestringida = false;

    /**
     * Los servicios de la app que están corriendo (el nombre de la clase) y
     * si están en primer plano: lo que informa ActivityManager.
     */
    public static final Map<String, Boolean> servicios = new TreeMap<String, Boolean>();

    /** Si ActivityManager informa los servicios de la app (lo documentado) o una lista vacía. */
    public static boolean informaLosServicios = true;

    /** Android no deja retener la CPU. */
    public static boolean niegaElCandado = false;

    /**
     * Lo que pasa en el equipo mientras Android todavía no contestó el pedido
     * de pasar a primer plano (null: nada).
     */
    public static Runnable mientrasAndroidContesta = null;

    /**
     * Cuántas veces prendió el equipo, que es como Android distingue un
     * arranque de otro (null: este Android no lo informa).
     */
    public static Integer vecesQuePrendio = 7;

    /**
     * Un almacenamiento que acepta lo que le escriben y después no lo
     * devuelve (0: anda bien). Cuenta las veces que se lo pidió.
     */
    public static int almacenamientoQuePierdeTodo = 0;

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
        // Una copia: puede haber hilos que siguen anotando.
        for (String linea : diario.toArray(new String[0])) {
            salida.println(linea);
        }
    }

    /**
     * Android muestra una notificación. Anota también si suena, que es lo que
     * nota quien está cerca: desde Android 8 lo decide la importancia del
     * canal y antes los avisos por omisión de la propia notificación; y una
     * que ya está a la vista no vuelve a sonar si pide avisar una sola vez.
     */
    public static void mostrar(String como, int id, Notification notificacion) {
        boolean yaEstaba = notificaciones.containsKey(id);
        notificaciones.put(id, notificacion);
        diario.add(como + " " + notificacion.descripcion(id));
        if (notificacion.suena() && !(yaEstaba && notificacion.soloAvisaUnaVez())) {
            diario.add("suena id=" + id);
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
