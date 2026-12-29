package com.paxapos.fiscalberry;

import android.Simulador;
import android.content.Intent;
import android.os.Build;

import java.io.File;

/**
 * Hace de Android para tests/test_servicio_android_reinicio.py:
 *
 *   PruebaServicio <carpeta files> <API de Android> <caso>
 *
 *   app                         lo inicia la app
 *   reinicio                    lo reinicia Android por su cuenta
 *   reinicio-denegado           ídem, y Android no lo deja pasar a primer plano
 *   reinicio-denegado-tarde     ídem, y Android tarda en contestar que no: el
 *                               hilo de Python tiene tiempo de sobra para arrancar
 *   app-restringida             lo inicia la app con la batería en "Restringida"
 *   reinicio-restringido        lo reinicia Android con la batería en "Restringida"
 *   reinicio-sin-candado        lo reinicia Android, que no deja retener la CPU
 *   app-sin-lista-de-servicios  lo inicia la app y Android no informa sus servicios
 *   app-dos-veces               ídem que app, y con el servicio corriendo se lo vuelve a pedir
 *   app-restringida-y-se-arregla  ídem que app-restringida; le sacan la restricción
 *                               y se lo vuelve a pedir
 *
 * Imprime, de a una por línea, las cosas que hizo el servicio.
 */
public final class PruebaServicio {

    public static void main(String[] args) throws Exception {
        Simulador.archivos = new File(args[0]);
        Build.VERSION.SDK_INT = Integer.parseInt(args[1]);
        String caso = args[2];
        final ServiceFiscalberryservice servicio = new ServiceFiscalberryservice();

        Intent pedido = null;                   // null: Android lo reinicia por su cuenta
        if (caso.startsWith("app")) {
            pedido = new Intent().putExtra("pythonServiceArgument", "");
        }
        Simulador.dejaPasarAPrimerPlano = !caso.startsWith("reinicio-denegado");
        if (caso.equals("reinicio-denegado-tarde")) {
            Simulador.mientrasAndroidContesta = new Runnable() {
                @Override
                public void run() {
                    servicio.dejarCorrerAPython();
                }
            };
        }
        Simulador.bateriaRestringida = caso.endsWith("-restringida")
                || caso.endsWith("-restringido") || caso.equals("app-restringida-y-se-arregla");
        Simulador.niegaElCandado = caso.equals("reinicio-sin-candado");
        Simulador.informaLosServicios = !caso.equals("app-sin-lista-de-servicios");

        servicio.onStartCommand(pedido, 0, 1);
        servicio.esperarAPython();
        if (caso.equals("app-dos-veces") || caso.equals("app-restringida-y-se-arregla")) {
            Simulador.bateriaRestringida = false;
            Simulador.diario.add("-- otra vez");
            servicio.onStartCommand(pedido, 0, 2);
        }
        Simulador.imprimirDiario();
    }
}
