package com.paxapos.fiscalberry;

import android.content.ComponentName;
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
 * plano, salvo al prender el equipo, tras una actualización o si alguien toca
 * «Reanudar» en el aviso (ver Avisos). Android 15 lo permite al prender el
 * equipo para servicios de tipo connectedDevice (no para dataSync).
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
        Throwable motivo = pedirInicio(contexto, quien);
        if (motivo != null) {
            rechazado(contexto, origen, motivo);
        }
    }

    /**
     * El mismo intent que arma ServiceFiscalberryservice.start(), que es lo que
     * usa la app al abrirse, más el aviso de quién lo inicia.
     */
    static Intent pedido(Context contexto) {
        return ServiceFiscalberryservice.getDefaultIntent(
                contexto, "", "Fiscalberry", "Fiscalberryservice", INICIADO_POR_EL_SISTEMA);
    }

    /**
     * Le pide a Android que inicie el servicio. Devuelve null si Android
     * aceptó el pedido y, si no, por qué no. Nunca lanza.
     */
    static Throwable pedirInicio(Context contexto, String quien) {
        try {
            Intent servicio = pedido(contexto);
            ComponentName aceptado = Build.VERSION.SDK_INT >= 26
                    ? contexto.startForegroundService(servicio)
                    : contexto.startService(servicio);
            if (aceptado == null) {
                // Android no siempre contesta que no con un error: con la
                // batería de la app en "Restringida" descarta el pedido y listo.
                throw new IllegalStateException("Android descartó el pedido sin dar un "
                        + "motivo (pasa con la batería de la app en \"Restringida\")");
            }
            Log.i(TAG, "Servicio de impresión iniciado por " + quien);
            return null;
        } catch (Throwable e) {
            Log.e(TAG, "No se pudo iniciar el servicio de impresión (" + quien + ")", e);
            return e;
        }
    }

    /**
     * Android no dejó iniciar el servicio (o pasarlo a primer plano). Si el
     * equipo debería estar imprimiendo, queda anotado y se le avisa a quien
     * esté cerca; en uno sin vincular nadie espera que imprima. Nunca lanza.
     */
    static void rechazado(Context contexto, String origen, Throwable error) {
        try {
            if (anotarRechazo(contexto, origen, error)) {
                Avisos.noEstaImprimiendo(contexto);
            }
        } catch (Throwable e) {
            Log.e(TAG, "No se pudo avisar que el servicio de impresión no arrancó", e);
        }
    }

    /**
     * Lo mismo sin la notificación, para cuando la app está a la vista y lo
     * explica la pantalla. Devuelve si el equipo está vinculado, que es cuando
     * queda anotado. Nunca lanza.
     */
    static boolean anotarRechazo(Context contexto, String origen, Throwable error) {
        try {
            File carpeta = EstadoEnDisco.carpeta(contexto);
            if (!EstadoEnDisco.equipoVinculado(carpeta)) {
                return false;
            }
            EstadoEnDisco.anotarRechazo(carpeta, origen, error);
            return true;
        } catch (Throwable e) {
            Log.e(TAG, "No se pudo anotar que el servicio de impresión no arrancó", e);
            return false;
        }
    }
}
