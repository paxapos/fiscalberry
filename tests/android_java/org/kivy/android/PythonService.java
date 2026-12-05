package org.kivy.android;

import android.content.Context;
import android.content.Intent;
import android.os.Bundle;

import java.io.File;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

/**
 * Doble de prueba del servicio de python-for-android (v2026.05.09): los mismos
 * pasos que da el de verdad en onStartCommand(), sin Android. En vez de
 * arrancar Python o mostrar la notificación, anota lo que pasa en `diario`.
 */
public class PythonService extends Context implements Runnable {

    public static File carpeta = new File(".");
    public static final List<String> diario =
            Collections.synchronizedList(new ArrayList<String>());
    /** Android 12+: una app en segundo plano no puede pasar a primer plano. */
    public static boolean androidNoDejaPasarAPrimerPlano = false;

    protected Thread pythonThread;

    public PythonService() {
        super(carpeta);
    }

    public Context getApplicationContext() {
        return this;
    }

    public int onStartCommand(Intent intent, int flags, int startId) {
        // intent is null if OS restarts a STICKY service
        if (intent == null) {
            intent = getThisDefaultIntent(getApplicationContext(), "");
        }
        Bundle extras = intent.getExtras();
        diario.add("argumento=" + extras.getString("pythonServiceArgument"));
        pythonThread = new Thread(this);
        pythonThread.start();
        doStartForeground(extras);
        return 1;
    }

    protected Intent getThisDefaultIntent(Context ctx, String pythonServiceArgument) {
        return null;
    }

    protected void doStartForeground(Bundle extras) {
        if (androidNoDejaPasarAPrimerPlano) {
            // android.app.ForegroundServiceStartNotAllowedException es una
            // IllegalStateException.
            throw new IllegalStateException(
                    "Service.startForeground() not allowed due to mAllowStartForeground false");
        }
        diario.add("primer plano");
    }

    public void stopSelf() {
        diario.add("stopSelf");
    }

    public void esperarAPython() throws InterruptedException {
        if (pythonThread != null) {
            pythonThread.join();
        }
    }

    @Override
    public void run() {
        diario.add("python");
    }
}
