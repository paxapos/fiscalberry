package com.paxapos.fiscalberry;

import android.Simulador;
import android.content.Context;

import java.io.File;

/**
 * Para tests/test_autocontrol_android.py:
 *
 *   PruebaAutocontrol <carpeta files> colgado   Python no late nunca más
 *   PruebaAutocontrol <carpeta files> late      late seguido; después, se cuelga
 */
public final class PruebaAutocontrol {

    private static final int VUELTA_MS = 20;

    public static void main(String[] args) throws Exception {
        Simulador.archivos = new File(args[0]);
        Autocontrol.vigilar(new Context(), VUELTA_MS);
        Autocontrol.vigilar(new Context(), VUELTA_MS);
        if (args[1].equals("late")) {
            // El doble de lo que se le perdona a uno colgado.
            for (int i = 0; i < 40; i++) {
                Autocontrol.latir();
                Thread.sleep(VUELTA_MS);
            }
            Simulador.diario.add("-- deja de latir");
        }
        long tope = System.nanoTime() + 20000000000L;
        while (!Simulador.diario.contains("proceso terminado 4321") && System.nanoTime() < tope) {
            Thread.sleep(5);
        }
        Thread.sleep(200);
        Simulador.imprimirDiario();
    }
}
