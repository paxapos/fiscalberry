package com.paxapos.fiscalberry;

import android.Simulador;
import android.content.Intent;
import android.os.Build;

import java.io.File;

/**
 * Hace de Android para tests/test_servicio_android_reinicio.py:
 *
 *   PruebaServicio <carpeta files> <API de Android> <app | reinicio | reinicio-denegado>
 *
 * Imprime, de a una por línea, las cosas que hizo el servicio.
 */
public final class PruebaServicio {

    public static void main(String[] args) throws Exception {
        Simulador.archivos = new File(args[0]);
        Build.VERSION.SDK_INT = Integer.parseInt(args[1]);
        String caso = args[2];
        ServiceFiscalberryservice servicio = new ServiceFiscalberryservice();

        Intent pedido = null;                   // null: Android lo reinicia por su cuenta
        if (caso.equals("app")) {
            pedido = new Intent().putExtra("pythonServiceArgument", "");
        }
        Simulador.dejaPasarAPrimerPlano = !caso.equals("reinicio-denegado");

        servicio.onStartCommand(pedido, 0, 1);
        servicio.esperarAPython();
        Simulador.imprimirDiario();
    }
}
