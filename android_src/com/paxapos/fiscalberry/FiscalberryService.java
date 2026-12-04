package com.paxapos.fiscalberry;

import android.util.Log;

import org.kivy.android.PythonService;

/**
 * Servicio de impresión: el PythonService de python-for-android, pero capaz de
 * arrancar SIN que antes se haya abierto la pantalla.
 *
 * El código Python viaja empaquetado dentro del APK y se desempaqueta en el
 * almacenamiento privado la primera vez que corre cada versión. p4a solo hace
 * ese desempaquetado desde la Activity. Cuando el servicio arranca solo (al
 * prender el equipo o después de una actualización, ver BootReceiver) nadie
 * abrió la pantalla: tras una actualización el servicio correría con el código
 * de la versión ANTERIOR contra las librerías nativas de la nueva.
 *
 * Por eso acá se hace el mismo desempaquetado que hace la Activity, y por el
 * mismo lugar (Desempaquetado), para que los dos procesos no lo hagan a la vez.
 */
public class FiscalberryService extends PythonService {

    private static final String TAG = "FiscalberryService";

    @Override
    public void run() {
        try {
            Desempaquetado.desempaquetar(this);
        } catch (Throwable e) {
            // Si no se pudo, se sigue igual: con el código que haya en disco el
            // servicio arranca como lo hacía antes de existir esta clase.
            Log.e(TAG, "No se pudo desempaquetar el código antes de iniciar", e);
        }
        super.run();
    }
}
