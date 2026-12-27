package com.paxapos.fiscalberry;

import android.Simulador;
import android.content.Context;

import java.io.File;

/**
 * Para tests/test_vigia_android.py: anota un arranque rechazado por Android.
 *
 *   PruebaRechazo <carpeta files> <origen> <mensaje del error>
 */
public final class PruebaRechazo {

    public static void main(String[] args) {
        Simulador.archivos = new File(args[0]);
        EstadoEnDisco.anotarRechazo(
                EstadoEnDisco.carpeta(new Context()), args[1], new IllegalStateException(args[2]));
    }
}
