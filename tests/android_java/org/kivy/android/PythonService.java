package org.kivy.android;

import android.Simulador;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.os.Bundle;

/**
 * Doble de prueba del servicio de python-for-android (v2026.05.09): los mismos
 * pasos que da el de verdad en onStartCommand(), sin Android. En vez de
 * arrancar Python, anota lo que pasa en el diario del Simulador.
 */
public class PythonService extends Service implements Runnable {

    protected Thread pythonThread;

    public int onStartCommand(Intent intent, int flags, int startId) {
        if (pythonThread != null) {
            return 1;       // "service exists, do not start again"
        }
        // intent is null if OS restarts a STICKY service
        if (intent == null) {
            intent = getThisDefaultIntent(getApplicationContext(), "");
        }
        Bundle extras = intent.getExtras();
        Simulador.diario.add("argumento=" + extras.getString("pythonServiceArgument"));
        pythonThread = new Thread(this);
        pythonThread.start();
        doStartForeground(extras);
        return 1;
    }

    protected Intent getThisDefaultIntent(Context ctx, String pythonServiceArgument) {
        return null;
    }

    /** La notificación de relleno de python-for-android (canal "org.kivy.p4a1"). */
    protected void doStartForeground(Bundle extras) {
        Simulador.exigirPrimerPlano("Service.startForeground()");
        Simulador.diario.add("primer plano con la notificación de python-for-android");
    }

    /**
     * Solo del doble: le da al hilo de Python todo el tiempo que quiera, hasta
     * que termine o se quede esperando a alguien.
     */
    public void dejarCorrerAPython() {
        long tope = System.nanoTime() + 10000000000L;
        while (pythonThread.getState() != Thread.State.TERMINATED
                && pythonThread.getState() != Thread.State.WAITING
                && System.nanoTime() < tope) {
            Thread.yield();
        }
    }

    public void esperarAPython() throws InterruptedException {
        if (pythonThread != null) {
            pythonThread.join();
        }
    }

    @Override
    public void run() {
        Simulador.diario.add("python");
    }
}
