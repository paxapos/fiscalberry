package com.paxapos.fiscalberry;

import android.content.Context;
import android.util.Log;

import java.io.File;
import java.io.RandomAccessFile;
import java.nio.channels.FileChannel;
import java.nio.channels.FileLock;

import org.kivy.android.PythonUtil;

/**
 * Desempaqueta el código Python del APK, de a un proceso por vez.
 *
 * El código viaja empaquetado dentro del APK y se desempaqueta en el
 * almacenamiento privado la primera vez que corre cada versión: se borra
 * files/app entera y se extrae todo de nuevo (varios segundos). Lo hacen los
 * dos procesos de la app: la pantalla al abrirse y el servicio cuando arranca
 * solo (FiscalberryService).
 *
 * Sin coordinarse se pisan: alguien actualiza desde Google Play y toca "Abrir"
 * mientras el servicio todavía está desempaquetando. Uno borra lo que el otro
 * acaba de extraer, y el que termina primero arranca Python sobre archivos que
 * el otro sigue reescribiendo.
 *
 * Con el candado, el segundo espera a que termine el primero; cuando le toca,
 * las versiones ya coinciden y no tiene nada que hacer. Es un candado de
 * archivo del sistema operativo: si el proceso que lo tiene muere, se suelta
 * solo.
 *
 * La pantalla (PythonActivity, de python-for-android) llama a este método
 * porque p4a_hooks/play_manifest_hook.py la modifica al compilar.
 */
public final class Desempaquetado {

    private static final String TAG = "FiscalberryUnpack";

    /** Fuera de files/app, que se borra entera en cada actualización. */
    private static final String ARCHIVO_CANDADO = "desempaquetado.lock";

    /**
     * Tope de espera por el otro proceso. Desempaquetar lleva segundos; si en
     * este tiempo no terminó, algo anda mal y es mejor seguir sin candado (lo
     * que se hacía antes de que existiera) que dejar la app colgada.
     */
    private static final long ESPERA_MAXIMA_MS = 120000;

    private Desempaquetado() {}

    public static void desempaquetar(Context contexto) {
        desempaquetar(contexto, ESPERA_MAXIMA_MS);
    }

    // synchronized: dentro de un mismo proceso el candado de archivo no sirve
    // (pedirlo dos veces es un error, no una espera).
    static synchronized void desempaquetar(Context contexto, long esperaMaximaMs) {
        File privado = contexto.getFilesDir();
        RandomAccessFile archivo = null;
        FileLock candado = null;
        try {
            archivo = new RandomAccessFile(new File(privado, ARCHIVO_CANDADO), "rw");
            candado = esperarCandado(archivo.getChannel(), esperaMaximaMs);
        } catch (Throwable e) {
            Log.w(TAG, "No se pudo tomar el candado: se desempaqueta sin él", e);
        }

        try {
            File raiz = new File(privado.getAbsolutePath() + "/app");
            // Mismo orden y mismos argumentos que usa python-for-android. Las
            // dos llamadas no hacen nada si lo que hay en disco es de esta
            // versión: en un arranque normal cuestan dos lecturas de archivo.
            PythonUtil.unpackAsset(contexto, "private", raiz, true);
            PythonUtil.unpackPyBundle(
                    contexto,
                    contexto.getApplicationInfo().nativeLibraryDir + "/" + "libpybundle",
                    raiz,
                    false);
        } finally {
            if (candado != null) {
                try {
                    candado.release();
                } catch (Throwable e) {
                    // Al cerrar el archivo se suelta igual.
                }
            }
            if (archivo != null) {
                try {
                    archivo.close();
                } catch (Throwable e) {
                    // Nada que hacer.
                }
            }
        }
    }

    /** El candado, o null si pasó el tope de espera sin conseguirlo. */
    private static FileLock esperarCandado(final FileChannel canal, long esperaMaximaMs)
            throws Exception {
        // Lo de siempre: nadie más está desempaquetando.
        FileLock libre = canal.tryLock();
        if (libre != null) {
            return libre;
        }
        Log.i(TAG, "Otro proceso de la app está desempaquetando el código: "
                + "se espera a que termine");

        // La espera es la del sistema operativo (lock(), no ir probando cada
        // tanto) a propósito: Android congela los procesos que quedan en
        // segundo plano, y a uno congelado con un candado tomado solo lo
        // despierta si ve a otro proceso bloqueado esperándolo. Va en un hilo
        // aparte para poder ponerle un tope.
        final FileLock[] obtenido = new FileLock[1];
        Thread espera = new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    obtenido[0] = canal.lock();
                } catch (Throwable e) {
                    // Interrumpido por el tope, o sin candado: se sigue sin él.
                }
            }
        }, "fiscalberry-candado");
        espera.start();
        espera.join(Math.max(1, esperaMaximaMs));
        if (espera.isAlive()) {
            espera.interrupt();     // corta el lock() y cierra el canal
            espera.join(2000);
        }
        if (obtenido[0] == null) {
            Log.w(TAG, "El otro proceso no terminó de desempaquetar en "
                    + esperaMaximaMs + " ms: se sigue sin esperarlo");
        }
        return obtenido[0];
    }
}
