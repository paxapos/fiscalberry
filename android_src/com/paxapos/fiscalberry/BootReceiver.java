package com.paxapos.fiscalberry;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

import java.io.File;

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
 * Si el equipo todavía no está vinculado, el servicio se detiene solo apenas lo
 * comprueba (ver fiscalberry/android/app/service.py).
 *
 * Si detuvieron el servicio desde la pantalla, una actualización no lo inicia;
 * prender el equipo sí. Si no, quien lo detuvo una noche se encontraría a la
 * mañana con una cocina que no recibe comandas.
 *
 * También deja programado el vigía (ver Vigia), por si este arranque falla o
 * el servicio se cae más adelante.
 */
public class BootReceiver extends BroadcastReceiver {

    @Override
    public void onReceive(Context context, Intent intent) {
        String action = intent != null ? intent.getAction() : null;
        if (!Intent.ACTION_BOOT_COMPLETED.equals(action)
                && !Intent.ACTION_MY_PACKAGE_REPLACED.equals(action)) {
            return;
        }
        Vigia.programarSiHaceFalta(context);
        File carpeta = EstadoEnDisco.carpeta(context);
        if (Intent.ACTION_BOOT_COMPLETED.equals(action)
                && !ArranqueDelEquipo.yaAtendido(context)) {
            EstadoEnDisco.levantarParada(carpeta);
        } else if (EstadoEnDisco.detenidoPorElUsuario(carpeta)) {
            return;
        }
        ArranqueDelEquipo.atendido(context);
        Arranque.iniciarServicio(context, "arranque", action);
    }
}
