package com.paxapos.fiscalberry;

import android.content.Context;

import java.io.File;

import org.kivy.android.PythonUtil;

/**
 * Hace de proceso de la app (la pantalla o el servicio) para
 * tests/test_desempaquetado_de_a_uno.py:
 *
 *   PruebaDesempaquetado <carpeta files> <nombre> <demora de cada extracción, ms>
 *                        [espera máxima por el candado, ms]
 */
public final class PruebaDesempaquetado {

    public static void main(String[] args) {
        Context contexto = new Context(new File(args[0]));
        PythonUtil.proceso = args[1];
        PythonUtil.demoraMs = Long.parseLong(args[2]);
        if (args.length > 3) {
            Desempaquetado.desempaquetar(contexto, Long.parseLong(args[3]));
        } else {
            Desempaquetado.desempaquetar(contexto);
        }
    }
}
