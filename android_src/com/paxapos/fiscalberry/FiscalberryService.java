package com.paxapos.fiscalberry;

import android.content.Intent;
import android.os.Bundle;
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
 *
 * También se ocupa del otro arranque sin pantalla: el servicio es "sticky", y
 * si su proceso muere Android lo vuelve a levantar por su cuenta
 * (onStartCommand con intent null).
 */
public class FiscalberryService extends PythonService {

    private static final String TAG = "FiscalberryService";

    /** El mismo texto que en BootReceiver y en android/app/service.py. */
    private static final String INICIADO_POR_EL_SISTEMA = "arranque-del-sistema";

    /** Android no dejó pasar el servicio a primer plano: no hay que arrancar Python. */
    private volatile boolean sinPrimerPlano = false;

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent == null) {
            // Reinicio de Android. python-for-android armaría el mismo pedido
            // que hace la app al abrirse; acá se avisa que lo inició el
            // sistema, igual que al prender el equipo: en un equipo sin
            // vincular el servicio termina en vez de quedarse esperando.
            Intent delSistema = getThisDefaultIntent(
                    getApplicationContext(), INICIADO_POR_EL_SISTEMA);
            if (delSistema != null) {
                intent = delSistema;
            }
        }
        return super.onStartCommand(intent, flags, startId);
    }

    @Override
    protected void doStartForeground(Bundle extras) {
        try {
            super.doStartForeground(extras);
        } catch (RuntimeException e) {
            // Desde Android 12 una app en segundo plano no puede pasar un
            // servicio a primer plano (ForegroundServiceStartNotAllowedException)
            // salvo excepciones como "sin restricciones de batería". Pasa cuando
            // Android reinicia el servicio y el usuario no dio ese permiso. Sin
            // atajarla, la app se cierra con error, Android reintenta y se
            // vuelve a cerrar. Un servicio de impresión que no está en primer
            // plano no dura: mejor detenerlo ahora, sin error, y que vuelva
            // cuando alguien abra la app.
            sinPrimerPlano = true;
            Log.e(TAG, "Android no dejó pasar el servicio de impresión a primer plano: "
                    + "queda detenido hasta que se abra la app", e);
            stopSelf();
        }
    }

    @Override
    public void run() {
        if (sinPrimerPlano) {
            return;
        }
        try {
            Desempaquetado.desempaquetar(this);
        } catch (Throwable e) {
            // Si no se pudo, se sigue igual: con el código que haya en disco el
            // servicio arranca como lo hacía antes de existir esta clase.
            Log.e(TAG, "No se pudo desempaquetar el código antes de iniciar", e);
        }
        if (sinPrimerPlano) {
            return;
        }
        super.run();
    }
}
