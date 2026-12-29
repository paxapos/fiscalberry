package com.paxapos.fiscalberry;

import android.Simulador;
import android.content.Context;
import android.content.Intent;

import java.io.File;

/**
 * Para tests/test_despertador_android.py:
 *
 *   PruebaDespertador <carpeta files> suena <vez>   suena la alarma
 *   PruebaDespertador <carpeta files> cuida         el servicio vive un rato (y
 *                                                   Android lo inicia dos veces)
 */
public final class PruebaDespertador {

    public static void main(String[] args) throws Exception {
        Simulador.archivos = new File(args[0]);
        if (args[1].equals("cuida")) {
            Despertador.cuidar(new Context(), 20);
            Despertador.cuidar(new Context(), 20);
            Thread.sleep(500);
            Simulador.imprimirDiario();
            return;
        }
        new Despertador().onReceive(
                new Context(), new Intent().putExtra("vez", Integer.parseInt(args[2])));
        long tope = System.nanoTime() + 10000000000L;
        while (!Simulador.diario.contains("aviso atendido") && System.nanoTime() < tope) {
            Thread.sleep(5);
        }
        Simulador.imprimirDiario();
    }
}
