package com.paxapos.fiscalberry;

import android.content.Context;
import android.util.Log;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.io.Writer;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.HashSet;
import java.util.Locale;
import java.util.Set;

/**
 * Lo que el Java necesita saber de la app sin arrancar Python, leído de los
 * archivos que Python deja en disco, y lo que el Java le deja anotado a Python.
 *
 * Todo vive en la carpeta de configuración de la app, que comparten la
 * pantalla y el servicio:
 *
 *  - config.ini: si el equipo está vinculado (lo mismo que responde
 *    Configberry.is_comercio_adoptado());
 *  - service_status.json: el servicio lo reescribe cada pocos segundos
 *    mientras corre (fiscalberry/common/service_status.py);
 *  - detenido_por_el_usuario: está mientras alguien haya detenido el servicio
 *    desde la pantalla (service_status.pedir_parada());
 *  - arranque_rechazado.json: lo escribe esta clase cuando Android no dejó
 *    iniciar el servicio de impresión. Ver anotarRechazo().
 */
final class EstadoEnDisco {

    private static final String TAG = "FiscalberryEstado";

    static final String ARCHIVO_DE_RECHAZO = "arranque_rechazado.json";

    /** El mismo que STOP_FILE_NAME en fiscalberry/common/service_status.py. */
    static final String ARCHIVO_DE_PARADA = "detenido_por_el_usuario";

    /**
     * El servicio escribe su estado al menos cada 5 segundos. Con un minuto de
     * margen, un estado más viejo es un servicio que no corre y no uno que
     * tardó en escribir.
     */
    private static final long ESTADO_VENCIDO_MS = 60000;

    /** Los mismos que descarta Configberry.is_comercio_adoptado(). */
    private static final Set<String> TENANTS_DE_EJEMPLO =
            new HashSet<String>(Arrays.asList("your-tenant-name", "tenant-name", "example", "test"));

    private EstadoEnDisco() {}

    /**
     * Donde Python guarda la configuración: platformdirs.user_config_dir, que
     * en Android es "shared_prefs/Fiscalberry" dentro de los datos de la app.
     */
    static File carpeta(Context contexto) {
        File datos = contexto.getFilesDir().getParentFile();
        return new File(new File(datos, "shared_prefs"), "Fiscalberry");
    }

    /** Si el config.ini tiene [Paxaprinter] con un tenant de verdad. */
    static boolean equipoVinculado(File carpeta) {
        File config = new File(carpeta, "config.ini");
        if (!config.isFile()) {
            return false;
        }
        BufferedReader lector = null;
        try {
            lector = new BufferedReader(new InputStreamReader(
                    new FileInputStream(config), StandardCharsets.UTF_8));
            String seccion = null;
            String linea;
            while ((linea = lector.readLine()) != null) {
                linea = linea.trim();
                if (linea.isEmpty() || linea.startsWith("#") || linea.startsWith(";")) {
                    continue;
                }
                if (linea.startsWith("[") && linea.endsWith("]")) {
                    seccion = linea.substring(1, linea.length() - 1);
                    continue;
                }
                if (!"Paxaprinter".equals(seccion)) {
                    continue;
                }
                int separador = primerSeparador(linea);
                if (separador < 0 || !"tenant".equals(linea.substring(0, separador).trim())) {
                    continue;
                }
                String tenant = linea.substring(separador + 1).trim();
                return !tenant.isEmpty()
                        && !TENANTS_DE_EJEMPLO.contains(tenant.toLowerCase(Locale.ROOT));
            }
        } catch (Exception e) {
            // Ante la duda, sin vincular: no se inicia ni se avisa nada.
            Log.w(TAG, "No se pudo leer " + config, e);
        } finally {
            cerrar(lector);
        }
        return false;
    }

    /** Si detuvieron el servicio desde la pantalla: no hay que volver a iniciarlo. */
    static boolean detenidoPorElUsuario(File carpeta) {
        return new File(carpeta, ARCHIVO_DE_PARADA).exists();
    }

    static void levantarParada(File carpeta) {
        new File(carpeta, ARCHIVO_DE_PARADA).delete();
    }

    /** Un config.ini separa clave y valor con "=" o con ":". */
    private static int primerSeparador(String linea) {
        int igual = linea.indexOf('=');
        int dosPuntos = linea.indexOf(':');
        if (igual < 0) {
            return dosPuntos;
        }
        return dosPuntos < 0 ? igual : Math.min(igual, dosPuntos);
    }

    /**
     * Si el servicio escribió su estado hace poco. Se mira la fecha del
     * archivo: el servicio lo reemplaza entero en cada escritura, así que es
     * la hora de su última señal de vida. Una fecha futura (el reloj del
     * equipo se atrasó) tampoco dice que esté corriendo ahora.
     */
    static boolean servicioVivo(File carpeta, long ahoraMs) {
        long escrito = new File(carpeta, "service_status.json").lastModified();
        return escrito > 0 && Math.abs(ahoraMs - escrito) < ESTADO_VENCIDO_MS;
    }

    /**
     * Deja anotado que Android no permitió iniciar el servicio de impresión,
     * para que Python y la pantalla puedan explicarlo. Es un JSON de una línea:
     *
     *   {"ts": 1766440000.123, "origen": "vigia", "motivo": "..."}
     *
     *  - ts: cuándo, en segundos (como el "ts" de service_status.json);
     *  - origen: quién lo intentó. "servicio" (el servicio arrancó y Android
     *    no lo dejó pasar a primer plano, o ignoró el pedido), "vigia" (ver
     *    Vigia) o "arranque" (al prender el equipo o tras una actualización);
     *  - motivo: el error que devolvió Android o, si no devolvió ninguno, que
     *    descartó el pedido.
     *
     * Cada rechazo pisa al anterior. El Java nunca lo borra. Lo muestra la
     * pantalla y lo borra el servicio de Python cuando ya está corriendo en
     * primer plano (SaludDelServicio, en android/app/service.py); si arrancó
     * sin primer plano lo deja, para que la pantalla lo siga mostrando.
     */
    static void anotarRechazo(File carpeta, String origen, Throwable error) {
        String motivo = error.getClass().getSimpleName()
                + (error.getMessage() != null ? ": " + error.getMessage() : "");
        if (motivo.length() > 300) {
            motivo = motivo.substring(0, 300);
        }
        String json = "{\"ts\": "
                + String.format(Locale.US, "%.3f", System.currentTimeMillis() / 1000.0)
                + ", \"origen\": " + entreComillas(origen)
                + ", \"motivo\": " + entreComillas(motivo) + "}";

        // A un archivo aparte y renombrado encima: quien lo lee nunca lo
        // encuentra a medio escribir.
        File temporal = new File(carpeta, "." + ARCHIVO_DE_RECHAZO + ".tmp");
        Writer salida = null;
        try {
            carpeta.mkdirs();
            salida = new OutputStreamWriter(new FileOutputStream(temporal), StandardCharsets.UTF_8);
            salida.write(json);
            salida.close();
            salida = null;
            if (!temporal.renameTo(new File(carpeta, ARCHIVO_DE_RECHAZO))) {
                Log.w(TAG, "No se pudo dejar " + ARCHIVO_DE_RECHAZO);
                temporal.delete();
            }
        } catch (Exception e) {
            Log.w(TAG, "No se pudo anotar el arranque rechazado", e);
            cerrar(salida);
            temporal.delete();
        }
    }

    private static String entreComillas(String texto) {
        StringBuilder json = new StringBuilder("\"");
        for (int i = 0; i < texto.length(); i++) {
            char c = texto.charAt(i);
            if (c == '"' || c == '\\') {
                json.append('\\').append(c);
            } else if (c < 0x20) {
                json.append(String.format(Locale.US, "\\u%04x", (int) c));
            } else {
                json.append(c);
            }
        }
        return json.append('"').toString();
    }

    private static void cerrar(java.io.Closeable archivo) {
        if (archivo != null) {
            try {
                archivo.close();
            } catch (Exception e) {
                // Nada que hacer.
            }
        }
    }
}
