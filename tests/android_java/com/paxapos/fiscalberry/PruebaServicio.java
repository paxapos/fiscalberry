package com.paxapos.fiscalberry;

import android.content.Context;
import android.content.Intent;

import java.io.File;

import org.kivy.android.PythonService;

/**
 * Hace de Android para tests/test_servicio_android_reinicio.py:
 *
 *   PruebaServicio <carpeta files> <app | reinicio | reinicio-denegado>
 *
 * Imprime, de a una por línea, las cosas que hizo el servicio.
 */
public final class PruebaServicio {

    /** Hace de ServiceFiscalberryservice, la clase que genera python-for-android. */
    static class Servicio extends FiscalberryService {
        @Override
        protected Intent getThisDefaultIntent(Context ctx, String pythonServiceArgument) {
            return new Intent().putExtra("pythonServiceArgument", pythonServiceArgument);
        }
    }

    public static void main(String[] args) throws Exception {
        PythonService.carpeta = new File(args[0]);
        String caso = args[1];
        Servicio servicio = new Servicio();

        Intent pedido = null;                   // null: Android lo reinicia por su cuenta
        if (caso.equals("app")) {
            pedido = new Intent().putExtra("pythonServiceArgument", "");
        }
        PythonService.androidNoDejaPasarAPrimerPlano = caso.equals("reinicio-denegado");

        servicio.onStartCommand(pedido, 0, 1);
        servicio.esperarAPython();
        for (String linea : PythonService.diario) {
            System.out.println(linea);
        }
    }
}
