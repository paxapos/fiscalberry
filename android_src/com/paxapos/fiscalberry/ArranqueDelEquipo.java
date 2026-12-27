package com.paxapos.fiscalberry;

import android.content.Context;
import android.provider.Settings;
import android.util.Log;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;

/**
 * Si desde que prendió el equipo ya le tocó a alguien iniciar el servicio de
 * impresión.
 *
 * Al prender el equipo hay dos que quieren iniciarlo: el receptor
 * (BootReceiver), al que Android se lo permite, y el vigía, cuyo trabajo quedó
 * vencido mientras el equipo estaba apagado y al que, desde Android 12, se lo
 * niega. Android no dice cuál corre primero. Si es el vigía, que le digan que no
 * todavía no significa nada: falta el receptor. Avisar ahí que no se está
 * imprimiendo es una falsa alarma en cada encendido.
 *
 * Por eso el vigía deja pasar, una sola vez, el "no" que recibe en un arranque
 * del equipo en el que todavía no le tocó a nadie más. Si el receptor no llega
 * nunca (hay equipos que no le entregan a la app el aviso de arranque), la
 * pasada siguiente del vigía avisa.
 *
 * Un arranque se distingue de otro por la cuenta que lleva Android
 * (Settings.Global.BOOT_COUNT, Android 7+) y no por la hora: el reloj de una
 * tablet recién prendida puede estar mal hasta que se sincroniza.
 */
final class ArranqueDelEquipo {

    private static final String TAG = "FiscalberryBoot";

    /** El último arranque del equipo en el que ya le tocó a alguien. */
    private static final String ARCHIVO = "arranque_del_equipo";

    private static final int SIN_DATO = -1;

    private ArranqueDelEquipo() {}

    /**
     * En este arranque del equipo el servicio ya se inició, o ya lo pidió el
     * receptor. Nunca lanza.
     */
    static void atendido(Context contexto) {
        try {
            int actual = actual(contexto);
            if (actual != SIN_DATO && anotado(contexto) != actual) {
                anotar(contexto, actual);
            }
        } catch (Throwable e) {
            Log.w(TAG, "No se pudo anotar que el servicio ya se inició en este arranque", e);
        }
    }

    /**
     * Si en este arranque del equipo el servicio ya corrió o ya lo pidió el
     * receptor. Desde Android 15 el aviso de que el equipo prendió también
     * llega cuando la app sale de una detención forzada, sin que nadie haya
     * reiniciado nada. Ante la duda, false. Nunca lanza.
     */
    static boolean yaAtendido(Context contexto) {
        try {
            int actual = actual(contexto);
            return actual != SIN_DATO && anotado(contexto) == actual;
        } catch (Throwable e) {
            Log.w(TAG, "No se pudo saber si el equipo recién prende", e);
            return false;
        }
    }

    /**
     * Para el vigía, cuando Android no lo dejó iniciar el servicio: true si en
     * este arranque del equipo todavía no le tocó a nadie más, y entonces no
     * hay nada que avisar todavía. Lo contesta una sola vez por arranque; ante
     * la duda, false. Nunca lanza.
     */
    static boolean cederleElTurnoAlReceptor(Context contexto) {
        try {
            int actual = actual(contexto);
            if (actual == SIN_DATO || anotado(contexto) == actual) {
                return false;
            }
            anotar(contexto, actual);
            // Si no quedó anotado, la próxima vez contestaría lo mismo y el
            // vigía no avisaría nunca.
            return anotado(contexto) == actual;
        } catch (Throwable e) {
            Log.w(TAG, "No se pudo saber si el equipo recién prende", e);
            return false;
        }
    }

    private static int actual(Context contexto) {
        return Settings.Global.getInt(
                contexto.getContentResolver(), Settings.Global.BOOT_COUNT, SIN_DATO);
    }

    /**
     * Fuera de lo que se copia a otro equipo (aunque la app no deja copiar
     * nada): la cuenta de arranques es de este equipo.
     */
    private static File archivo(Context contexto) {
        return new File(contexto.getNoBackupFilesDir(), ARCHIVO);
    }

    private static int anotado(Context contexto) {
        File archivo = archivo(contexto);
        if (!archivo.isFile()) {
            return SIN_DATO;
        }
        FileInputStream entrada = null;
        try {
            entrada = new FileInputStream(archivo);
            byte[] texto = new byte[16];
            int leidos = entrada.read(texto);
            return leidos <= 0 ? SIN_DATO
                    : Integer.parseInt(new String(texto, 0, leidos, StandardCharsets.US_ASCII).trim());
        } catch (Exception e) {
            return SIN_DATO;
        } finally {
            if (entrada != null) {
                try {
                    entrada.close();
                } catch (Exception e) {
                    // Nada que hacer.
                }
            }
        }
    }

    private static void anotar(Context contexto, int arranque) throws Exception {
        FileOutputStream salida = new FileOutputStream(archivo(contexto));
        try {
            salida.write(String.valueOf(arranque).getBytes(StandardCharsets.US_ASCII));
        } finally {
            salida.close();
        }
    }
}
