package com.paxapos.fiscalberry;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.Build;
import android.util.Log;

/**
 * Vuelve a levantar el servicio de impresión sin que nadie abra la app:
 *
 *  - al prender el equipo (BOOT_COMPLETED): la tablet de la cocina se reinicia
 *    o se queda sin batería y las comandas tienen que seguir saliendo;
 *  - después de una actualización (MY_PACKAGE_REPLACED): Android mata la app
 *    para actualizarla y no la vuelve a iniciar. Con las actualizaciones
 *    automáticas de Google Play eso pasa de madrugada y sin aviso.
 *
 * Android no entrega estos avisos a una app que nunca se abrió o que el usuario
 * forzó a detener, así que esto no arranca nada que el usuario no haya usado.
 * Si el equipo todavía no está vinculado a un comercio, el servicio se detiene
 * solo apenas lo comprueba (ver fiscalberry/android/app/service.py): para eso
 * se le avisa, con INICIADO_POR_EL_SISTEMA, que no lo inició la app.
 *
 * Desde Android 8 un servicio no se puede iniciar en segundo plano con
 * startService(): hay que usar startForegroundService(), y el servicio debe
 * mostrar su notificación enseguida (PythonService lo hace en onStartCommand).
 * Android 12+ permite ese arranque desde estos dos avisos, y Android 15 lo
 * permite para servicios de tipo connectedDevice (no para dataSync).
 */
public class BootReceiver extends BroadcastReceiver {

    private static final String TAG = "FiscalberryBoot";

    /** El mismo texto que INICIADO_POR_EL_SISTEMA en android/app/service.py. */
    private static final String INICIADO_POR_EL_SISTEMA = "arranque-del-sistema";

    @Override
    public void onReceive(Context context, Intent intent) {
        String action = intent != null ? intent.getAction() : null;
        if (!Intent.ACTION_BOOT_COMPLETED.equals(action)
                && !Intent.ACTION_MY_PACKAGE_REPLACED.equals(action)) {
            return;
        }

        try {
            // El mismo intent que arma ServiceFiscalberryservice.start(), que es
            // lo que usa la app al abrirse, más el aviso de quién lo inicia.
            Intent servicio = ServiceFiscalberryservice.getDefaultIntent(
                    context, "", "Fiscalberry", "Fiscalberryservice",
                    INICIADO_POR_EL_SISTEMA);
            if (Build.VERSION.SDK_INT >= 26) {
                context.startForegroundService(servicio);
            } else {
                context.startService(servicio);
            }
            Log.i(TAG, "Servicio de impresión iniciado por " + action);
        } catch (Throwable e) {
            // Nunca romper el receiver: si Android no deja arrancar el servicio
            // ahora, arranca cuando el usuario abra la app, como siempre.
            Log.e(TAG, "No se pudo iniciar el servicio de impresión (" + action + ")", e);
        }
    }
}
