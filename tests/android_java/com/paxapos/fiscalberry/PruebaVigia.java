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
 * `denegado` es Android 12+ con la app en segundo plano: no deja iniciar el
 * servicio. El equipo lleva rato prendido y el
 * servicio de impresión ya corrió desde entonces. Los pasos se dan en orden:
 *
 *   vigia              Android corre el trabajo periódico
 *   boot               el equipo terminó de prender (BootReceiver)
 *   actualizacion      la app se actualizó (BootReceiver)
 *   aviso-a-mano       la app avisa que no está imprimiendo
 *   otro-aviso         un aviso que el receptor no espera
 *   servicio           la app inicia el servicio de impresión
 *   ya-programado      el vigía quedó programado de antes (sobrevive a reinicios)
 *   programado-viejo   quedó programado por una versión con otro intervalo
 *   proceso-del-servicio   el proceso del servicio de impresión existe
 *   solo-la-pantalla       de la app solo existe el proceso de la pantalla
 *   sin-lista-de-procesos  Android no informa qué procesos hay
 *   bateria-restringida    el usuario dejó la batería de la app en "Restringida"
 *   android-no-deja        desde acá Android no deja iniciar el servicio
 *   android-deja           desde acá Android sí deja
 *   reinicio-del-equipo    el equipo se apaga y vuelve a prender
 *   sin-numero-de-arranque este Android no informa cuántas veces prendió
 *   almacenamiento-roto    lo que la app anota fuera de la copia de datos se pierde
 *
 * Imprime, de a una por línea, lo que la app le pidió a Android.
 */
public final class PruebaVigia {

    public static void main(String[] args) throws Exception {
        Simulador.archivos = new File(args[0]);
        Build.VERSION.SDK_INT = Integer.parseInt(args[1]);
        Simulador.dejaPasarAPrimerPlano = args[2].equals("permitido");
        ArranqueDelEquipo.atendido(new Context());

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
            } else if (paso.equals("aviso-a-mano")) {
                Avisos.noEstaImprimiendo(new Context());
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
            } else if (paso.equals("bateria-restringida")) {
                Simulador.bateriaRestringida = true;
            } else if (paso.equals("android-no-deja")) {
                Simulador.dejaPasarAPrimerPlano = false;
            } else if (paso.equals("android-deja")) {
                Simulador.dejaPasarAPrimerPlano = true;
            } else if (paso.equals("reinicio-del-equipo")) {
                Simulador.vecesQuePrendio++;
                Simulador.notificaciones.clear();
                Simulador.servicios.clear();
            } else if (paso.equals("sin-numero-de-arranque")) {
                Simulador.vecesQuePrendio = null;
            } else if (paso.equals("almacenamiento-roto")) {
                Simulador.almacenamientoQuePierdeTodo = 1;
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
