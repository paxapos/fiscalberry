package com.paxapos.fiscalberry;

import android.Simulador;
import android.app.job.JobInfo;
import android.app.job.JobParameters;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.os.Build;

import java.io.File;
import java.util.ArrayList;
import java.util.Collections;

/**
 * Hace de Android para tests/test_vigia_android.py:
 *
 *   PruebaVigia <carpeta files> <API de Android> <permitido | denegado> <paso>...
 *
 * `denegado` es Android 12+ con la app en segundo plano y sin el permiso de
 * batería: no deja iniciar el servicio. Los pasos se dan en orden:
 *
 *   vigia              Android corre el trabajo periódico
 *   boot               el equipo terminó de prender (BootReceiver)
 *   actualizacion      la app se actualizó (BootReceiver)
 *   otro-aviso         un aviso que el receptor no espera
 *   servicio           la app inicia el servicio de impresión
 *   ya-programado      el vigía quedó programado de antes (sobrevive a reinicios)
 *   programado-viejo   quedó programado por una versión con otro intervalo
 *   proceso-del-servicio   el proceso del servicio de impresión existe
 *   solo-la-pantalla       de la app solo existe el proceso de la pantalla
 *   sin-lista-de-procesos  Android no informa qué procesos hay
 *
 * Imprime, de a una por línea, lo que la app le pidió a Android.
 */
public final class PruebaVigia {

    public static void main(String[] args) throws Exception {
        Simulador.archivos = new File(args[0]);
        Build.VERSION.SDK_INT = Integer.parseInt(args[1]);
        Simulador.dejaPasarAPrimerPlano = args[2].equals("permitido");

        for (int i = 3; i < args.length; i++) {
            String paso = args[i];
            Simulador.diario.add("-- " + paso);
            if (paso.equals("vigia")) {
                Vigia vigia = new Vigia();
                boolean sigueTrabajando = vigia.onStartJob(new JobParameters());
                Simulador.diario.add("el trabajo " + (sigueTrabajando ? "sigue" : "terminó"));
            } else if (paso.equals("boot")) {
                new BootReceiver().onReceive(new Context(), new Intent(Intent.ACTION_BOOT_COMPLETED));
            } else if (paso.equals("actualizacion")) {
                new BootReceiver().onReceive(
                        new Context(), new Intent(Intent.ACTION_MY_PACKAGE_REPLACED));
            } else if (paso.equals("otro-aviso")) {
                new BootReceiver().onReceive(
                        new Context(), new Intent("android.intent.action.TIME_SET"));
            } else if (paso.equals("servicio")) {
                ServiceFiscalberryservice servicio = new ServiceFiscalberryservice();
                // Con la pantalla a la vista Android siempre deja.
                boolean antes = Simulador.dejaPasarAPrimerPlano;
                Simulador.dejaPasarAPrimerPlano = true;
                servicio.onStartCommand(new Intent().putExtra("pythonServiceArgument", ""), 0, 1);
                servicio.esperarAPython();
                Simulador.dejaPasarAPrimerPlano = antes;
            } else if (paso.equals("proceso-del-servicio")) {
                Simulador.procesos.add("com.paxapos.fiscalberry:service_fiscalberryservice");
            } else if (paso.equals("solo-la-pantalla")) {
                Simulador.procesos = new ArrayList<String>(
                        Collections.singletonList("com.paxapos.fiscalberry"));
            } else if (paso.equals("sin-lista-de-procesos")) {
                Simulador.procesos = null;
            } else if (paso.equals("ya-programado")) {
                programado(15 * 60 * 1000L);
            } else if (paso.equals("programado-viejo")) {
                programado(60 * 60 * 1000L);
            } else {
                throw new IllegalArgumentException(paso);
            }
        }
        Simulador.imprimirDiario();
    }

    private static void programado(long cadaMs) {
        Simulador.trabajos.put(Vigia.ID_DEL_TRABAJO, new JobInfo.Builder(
                Vigia.ID_DEL_TRABAJO, new ComponentName(new Context(), Vigia.class))
                .setPeriodic(cadaMs).setPersisted(true).build());
    }
}
