package android.content;

import android.Simulador;
import android.app.ActivityManager;
import android.app.AlarmManager;
import android.app.NotificationManager;
import android.app.job.JobScheduler;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.PowerManager;

import java.io.File;

/** Doble de prueba: lo mínimo de android.content.Context que usa la app. */
public class Context {

    public static final String ACTIVITY_SERVICE = "activity";
    public static final String NOTIFICATION_SERVICE = "notification";
    public static final String JOB_SCHEDULER_SERVICE = "jobscheduler";
    public static final String ALARM_SERVICE = "alarm";
    public static final String POWER_SERVICE = "power";

    private final File archivos;

    /** Como los crea Android (servicios, receptores): sin argumentos. */
    public Context() {
        this(Simulador.archivos);
    }

    public Context(File archivos) {
        this.archivos = archivos;
    }

    public File getFilesDir() {
        return archivos;
    }

    /** Como en Android: al lado de files, y la carpeta existe. */
    public File getNoBackupFilesDir() {
        String nombre = "no_backup";
        if (Simulador.almacenamientoQuePierdeTodo > 0) {
            nombre += "_" + Simulador.almacenamientoQuePierdeTodo++;
        }
        File sinCopia = new File(archivos.getAbsoluteFile().getParentFile(), nombre);
        sinCopia.mkdirs();
        return sinCopia;
    }

    public ContentResolver getContentResolver() {
        return new ContentResolver();
    }

    public Context getApplicationContext() {
        return this;
    }

    public String getPackageName() {
        return "com.paxapos.fiscalberry";
    }

    public PackageManager getPackageManager() {
        return new PackageManager();
    }

    public ApplicationInfo getApplicationInfo() {
        ApplicationInfo info = new ApplicationInfo();
        info.nativeLibraryDir = new File(archivos, "lib").getAbsolutePath();
        info.icon = 0x7f0e0000;
        return info;
    }

    public Object getSystemService(String nombre) {
        if (ACTIVITY_SERVICE.equals(nombre)) {
            return new ActivityManager();
        }
        if (NOTIFICATION_SERVICE.equals(nombre)) {
            return new NotificationManager();
        }
        if (JOB_SCHEDULER_SERVICE.equals(nombre)) {
            return new JobScheduler();
        }
        if (ALARM_SERVICE.equals(nombre)) {
            return new AlarmManager();
        }
        if (POWER_SERVICE.equals(nombre)) {
            return new PowerManager();
        }
        return null;
    }

    public ComponentName startService(Intent pedido) {
        return iniciar("startService", pedido);
    }

    public ComponentName startForegroundService(Intent pedido) {
        if (Build.VERSION.SDK_INT < 26) {
            throw new NoSuchMethodError("startForegroundService() es de Android 8 (API 26)");
        }
        Simulador.exigirPrimerPlano("startForegroundService()");
        return iniciar("startForegroundService", pedido);
    }

    /** Como Android: el servicio que quedó iniciándose, o null si descartó el pedido. */
    private ComponentName iniciar(String llamada, Intent pedido) {
        if (Simulador.bateriaRestringida) {
            // ActiveServices: "Silently dropping foreground service launch due to FAS".
            Simulador.diario.add("Android descartó " + llamada);
            return null;
        }
        Simulador.diario.add(llamada + " argumento="
                + pedido.getExtras().getString("pythonServiceArgument"));
        return new ComponentName(getPackageName(),
                "com.paxapos.fiscalberry.ServiceFiscalberryservice");
    }
}
