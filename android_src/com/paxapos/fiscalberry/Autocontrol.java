package com.paxapos.fiscalberry;

import android.content.Context;
import android.os.Process;
import android.util.Log;

import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStreamWriter;
import java.io.Writer;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * Reinicia el servicio de impresión si se cuelga: el proceso sigue vivo, pero
 * Python dejó de avanzar.
 *
 * Android reinicia un servicio cuando su proceso muere, no cuando se cuelga, y
 * el vigía lo da por bueno mientras el proceso exista. Acá, desde un hilo que
 * no depende de Python, se cuenta cuánto hace que no da señales
 * (service.py: latir) y, pasado el límite, se termina el proceso.
 *
 * Terminar el proceso y no detener el servicio: así Android lo reinicia por su
 * cuenta, que es lo único que permite con la app en segundo plano (Android
 * 12+). Lo que estaba por imprimirse está guardado y sale al volver.
 *
 * Lo pone en marcha Python cuando ya arrancó (service.py: iniciar_autocontrol):
 * un arranque lento no es un cuelgue.
 */
public final class Autocontrol {

    private static final String TAG = "FiscalberryAutocontrol";

    private static final long VUELTA_MS = 15 * 1000L;

    /**
     * Cinco minutos. Son vueltas y no una hora de vencimiento: mientras el
     * equipo duerme o Android congela el proceso no corre ninguno de los dos
     * hilos, y al despertar no hay que confundir ese rato con un cuelgue.
     */
    private static final int VUELTAS_SIN_LATIDO = 20;

    /** SIGUSR2: Python deja en el archivo de caídas en qué estaba cada hilo. */
    private static final int SENAL_DEL_RASTRO = 12;
    private static final long ESPERA_DEL_RASTRO_MS = 2 * 1000L;

    /** El mismo que ARCHIVO_DE_CAIDAS en android/app/service.py, que lo pasa al log. */
    private static final String ARCHIVO_DE_CAIDAS = "crash-servicio.log";

    private static final AtomicInteger vueltasQueQuedan = new AtomicInteger();

    private static Thread hilo;

    private Autocontrol() {}

    /** Python avanza. La llama en cada vuelta de su bucle: tiene que ser barata. */
    public static void latir() {
        vueltasQueQuedan.set(VUELTAS_SIN_LATIDO);
    }

    /** Empieza a controlar este proceso. Llamarla de nuevo no hace nada. */
    public static void vigilar(Context contexto) {
        vigilar(contexto, VUELTA_MS);
    }

    static synchronized void vigilar(final Context contexto, final long vueltaMs) {
        if (hilo != null) {
            return;
        }
        latir();
        hilo = new Thread("autocontrol") {
            @Override
            public void run() {
                try {
                    do {
                        Thread.sleep(vueltaMs);
                    } while (vueltasQueQuedan.decrementAndGet() > 0);
                } catch (InterruptedException e) {
                    return;
                }
                reiniciar(contexto);
            }
        };
        hilo.setDaemon(true);
        hilo.start();
    }

    private static void reiniciar(Context contexto) {
        Log.e(TAG, "El servicio de impresión está colgado: se termina su proceso para que "
                + "Android lo reinicie");
        try {
            anotar(contexto);
            Process.sendSignal(Process.myPid(), SENAL_DEL_RASTRO);
            Thread.sleep(ESPERA_DEL_RASTRO_MS);
        } catch (Throwable e) {
            Log.w(TAG, "No se pudo dejar el rastro del cuelgue", e);
        } finally {
            Process.killProcess(Process.myPid());
        }
    }

    private static void anotar(Context contexto) throws Exception {
        Writer salida = new OutputStreamWriter(
                new FileOutputStream(new File(contexto.getFilesDir(), ARCHIVO_DE_CAIDAS), true),
                StandardCharsets.UTF_8);
        try {
            salida.write(new SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US).format(new Date())
                    + " El servicio estaba colgado y se lo reinició. En qué estaba cada hilo:\n");
        } finally {
            salida.close();
        }
    }
}
