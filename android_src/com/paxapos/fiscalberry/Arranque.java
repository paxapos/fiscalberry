package com.paxapos.fiscalberry;

import android.content.Context;
import android.content.Intent;
import android.os.Build;
import android.util.Log;

import java.io.File;

/**
 * Inicia el servicio de impresión sin que nadie abra la app (al prender el
 * equipo, tras una actualización, o porque el vigía lo encontró caído), y se
 * ocupa de lo que pasa cuando Android no lo permite.
 *
 * Desde Android 8 un servicio no se puede iniciar en segundo plano con
 * startService(): hay que usar startForegroundService(), y el servicio debe
 * mostrar su notificación enseguida (FiscalberryService lo hace en
 * onStartCommand). Desde Android 12 tampoco eso está permitido en segundo
 * plano, salvo al prender el equipo, tras una actualización o si el usuario le
 * dio a la app "sin restricciones de batería". Android 15 lo permite al
 * prender el equipo para servicios de tipo connectedDevice (no para dataSync).
 */
final class Arranque {

    private static final String TAG = "FiscalberryBoot";

    /**
     * El mismo texto que INICIADO_POR_EL_SISTEMA en android/app/service.py: le
     * avisa al servicio que no lo inició la app. En un equipo sin vincular el
     * servicio se detiene solo apenas lo comprueba.
     */
    static final String INICIADO_POR_EL_SISTEMA = "arranque-del-sistema";

    private Arranque() {}

    /**
     * Nunca lanza. `origen` es lo que queda anotado si Android no lo permite
     * (ver EstadoEnDisco.anotarRechazo); `quien`, lo que se lee en el registro.
     *
     * Si el servicio ya está corriendo no pasa nada: python-for-android ignora
     * el segundo pedido.
     */
    static void iniciarServicio(Context contexto, String origen, String quien) {
        try {
            // El mismo intent que arma ServiceFiscalberryservice.start(), que es
            // lo que usa la app al abrirse, más el aviso de quién lo inicia.
            Intent servicio = ServiceFiscalberryservice.getDefaultIntent(
                    contexto, "", "Fiscalberry", "Fiscalberryservice",
                    INICIADO_POR_EL_SISTEMA);
            if (Build.VERSION.SDK_INT >= 26) {
                contexto.startForegroundService(servicio);
            } else {
                contexto.startService(servicio);
            }
            Log.i(TAG, "Servicio de impresión iniciado por " + quien);
        } catch (Throwable e) {
            Log.e(TAG, "No se pudo iniciar el servicio de impresión (" + quien + ")", e);
            rechazado(contexto, origen, e);
        }
    }

    /**
     * Android no dejó iniciar el servicio (o pasarlo a primer plano). Si el
     * equipo debería estar imprimiendo, queda anotado y se le avisa a quien
     * esté cerca; en uno sin vincular nadie espera que imprima. Nunca lanza.
     */
    static void rechazado(Context contexto, String origen, Throwable error) {
        try {
            File carpeta = EstadoEnDisco.carpeta(contexto);
            if (!EstadoEnDisco.equipoVinculado(carpeta)) {
                return;
            }
            EstadoEnDisco.anotarRechazo(carpeta, origen, error);
            Avisos.noEstaImprimiendo(contexto);
        } catch (Throwable e) {
            Log.e(TAG, "No se pudo avisar que el servicio de impresión no arrancó", e);
        }
    }
}
