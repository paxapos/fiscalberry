package com.paxapos.fiscalberry;

import android.Simulador;
import android.content.Context;
import android.content.Intent;

import java.io.File;

/**
 * Para tests/test_despertador_android.py: suena la alarma.
 *
 *   PruebaDespertador <carpeta files>
 */
public final class PruebaDespertador {

    public static void main(String[] args) throws Exception {
        Simulador.archivos = new File(args[0]);
        new Despertador().onReceive(new Context(), new Intent());
        long tope = System.nanoTime() + 10000000000L;
        while (!Simulador.diario.contains("aviso atendido") && System.nanoTime() < tope) {
            Thread.sleep(5);
        }
        Simulador.imprimirDiario();
    }
}
