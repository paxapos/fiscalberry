package org.kivy.android;

import android.content.Context;

import java.io.File;
import java.io.FileWriter;
import java.nio.file.Files;

/**
 * Doble de prueba del PythonUtil de python-for-android: mismo criterio (compara
 * la versión empaquetada con la que hay en disco y extrae solo si difieren),
 * pero "extraer" es esperar un rato. Cada extracción anota su comienzo y su fin
 * en files/diario.txt, que es lo que mira el test.
 */
public final class PythonUtil {

    public static String proceso = "?";
    public static long demoraMs = 0;
    public static final String VERSION_EMPAQUETADA = "nueva";

    private PythonUtil() {}

    public static void unpackAsset(Context ctx, String recurso, File destino, boolean limpiar) {
        extraer(ctx, "codigo", new File(destino, recurso + ".version"), destino);
    }

    public static void unpackPyBundle(Context ctx, String recurso, File destino, boolean limpiar) {
        extraer(ctx, "librerias", new File(destino, "libpybundle.version"), destino);
    }

    private static void extraer(Context ctx, String que, File version, File destino) {
        try {
            String enDisco = version.exists() ? new String(Files.readAllBytes(version.toPath())) : "";
            if (VERSION_EMPAQUETADA.equals(enDisco)) {
                return;
            }
            anotar(ctx, "empieza " + que + " " + proceso);
            destino.mkdirs();
            Thread.sleep(demoraMs);
            Files.write(version.toPath(), VERSION_EMPAQUETADA.getBytes());
            anotar(ctx, "termina " + que + " " + proceso);
        } catch (Exception e) {
            throw new RuntimeException(e);
        }
    }

    private static void anotar(Context ctx, String linea) throws Exception {
        // Una línea por escritura, en modo "agregar": no se mezclan entre procesos.
        try (FileWriter diario = new FileWriter(new File(ctx.getFilesDir(), "diario.txt"), true)) {
            diario.write(linea + "\n");
        }
    }
}
