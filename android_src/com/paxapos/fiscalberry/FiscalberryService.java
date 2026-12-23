package com.paxapos.fiscalberry;

import android.app.ActivityManager;
import android.content.Context;
import android.content.Intent;
import android.os.Bundle;
import android.os.PowerManager;
import android.util.Log;

import java.util.List;
import java.util.concurrent.CountDownLatch;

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
 *
 * Y de la notificación con la que pasa a primer plano: es la de Fiscalberry
 * desde el primer momento (ver Avisos), no la de relleno de python-for-android.
 * El servicio Python después solo le cambia el texto.
 */
public class FiscalberryService extends PythonService {

    private static final String TAG = "FiscalberryService";

    /** Más que lo que tarda en arrancar un equipo lento que recién se actualizó. */
    private static final long ARRANQUE_MAXIMO_MS = 3 * 60 * 1000L;

    /** En un campo: Android suelta el candado si el objeto se pierde. */
    private PowerManager.WakeLock candadoDeArranque;

    /** Android no dejó pasar el servicio a primer plano: no hay que arrancar Python. */
    private volatile boolean sinPrimerPlano = false;

    /**
     * python-for-android lanza el hilo de Python y después pide el primer
     * plano. El hilo espera acá a que eso se resuelva: si Android dice que no,
     * Python no tiene que llegar a arrancar.
     */
    private final CountDownLatch primerPlanoResuelto = new CountDownLatch(1);

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        try {
            return iniciar(intent, flags, startId);
        } finally {
            // Pase lo que pase: el hilo de Python no se puede quedar esperando.
            primerPlanoResuelto.countDown();
        }
    }

    private int iniciar(Intent intent, int flags, int startId) {
        retenerCpuMientrasArranca();
        Vigia.programarSiHaceFalta(this);
        ArranqueDelEquipo.atendido(this);
        if (intent == null) {
            // Reinicio de Android. python-for-android armaría el mismo pedido
            // que hace la app al abrirse; acá se avisa que lo inició el
            // sistema, igual que al prender el equipo: en un equipo sin
            // vincular el servicio termina en vez de quedarse esperando.
            Intent delSistema = getThisDefaultIntent(
                    getApplicationContext(), Arranque.INICIADO_POR_EL_SISTEMA);
            if (delSistema != null) {
                intent = delSistema;
            }
        }
        return super.onStartCommand(intent, flags, startId);
    }

    /**
     * Con la pantalla apagada, si nadie retiene la CPU el equipo se duerme. En
     * un equipo vinculado la retiene Python (retener_cpu en service.py), pero
     * recién cuando terminó de arrancar: cuando Android revive el servicio, el
     * equipo se dormía a mitad de camino y tardaba minutos en volver a imprimir.
     * Se suelta solo al vencer.
     */
    private void retenerCpuMientrasArranca() {
        try {
            candadoDeArranque = ((PowerManager) getSystemService(Context.POWER_SERVICE))
                    .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "Fiscalberry:Arranque");
            candadoDeArranque.acquire(ARRANQUE_MAXIMO_MS);
        } catch (RuntimeException e) {
            Log.w(TAG, "No se pudo retener la CPU mientras arranca el servicio", e);
        }
    }

    @Override
    protected void doStartForeground(Bundle extras) {
        try {
            startForeground(Avisos.ID_DEL_SERVICIO, Avisos.delServicio(this));
        } catch (RuntimeException e) {
            // Desde Android 12 una app en segundo plano no puede pasar un
            // servicio a primer plano (ForegroundServiceStartNotAllowedException)
            // salvo excepciones como "sin restricciones de batería". Pasa cuando
            // Android reinicia el servicio y el usuario no dio ese permiso. Sin
            // atajarla, la app se cierra con error, Android reintenta y se
            // vuelve a cerrar. Un servicio de impresión que no está en primer
            // plano no dura: mejor detenerlo ahora, sin error. Pero no en
            // silencio: queda anotado y se avisa que hay que abrir la app.
            sinPrimerPlano = true;
            Log.e(TAG, "Android no dejó pasar el servicio de impresión a primer plano: "
                    + "queda detenido hasta que se abra la app", e);
            Arranque.rechazado(this, "servicio", e);
            stopSelf();
            return;
        }
        if (androidIgnoroElPrimerPlano()) {
            // Android no siempre contesta que no con un error: con la batería
            // de la app en "Restringida" (Android 9+) ignora el pedido y el
            // servicio queda como uno común, que cierra apenas la app deja de
            // estar a la vista. No se lo detiene: mientras la app se vea,
            // imprime. Pero tampoco se lo da por bueno: queda anotado, y el
            // aviso de que no se está imprimiendo, si estaba, sigue.
            Log.e(TAG, "Android ignoró el paso a primer plano del servicio de impresión: "
                    + "lo va a cerrar cuando la app deje de estar a la vista");
            Arranque.anotarRechazo(this, "servicio", new IllegalStateException(
                    "Android ignoró el paso a primer plano (pasa con la batería de la "
                    + "app en \"Restringida\")"));
            return;
        }
        try {
            Avisos.quitarNoEstaImprimiendo(this);
        } catch (RuntimeException e) {
            Log.w(TAG, "No se pudo quitar el aviso de que no se estaba imprimiendo", e);
        }
    }

    /**
     * Si Android dice que este servicio no quedó en primer plano. Se le
     * pregunta a Android en vez de deducirlo: es la única respuesta que vale
     * en todas las versiones. Si no contesta, no se da nada por ignorado.
     */
    private boolean androidIgnoroElPrimerPlano() {
        try {
            ActivityManager actividad =
                    (ActivityManager) getSystemService(Context.ACTIVITY_SERVICE);
            // Desde Android 8 solo informa los servicios de la propia app, que
            // son los que hacen falta.
            List<ActivityManager.RunningServiceInfo> servicios =
                    actividad.getRunningServices(Integer.MAX_VALUE);
            if (servicios == null) {
                return false;
            }
            String este = getClass().getName();
            for (ActivityManager.RunningServiceInfo servicio : servicios) {
                if (servicio.service != null && este.equals(servicio.service.getClassName())) {
                    return !servicio.foreground;
                }
            }
        } catch (Throwable e) {
            Log.w(TAG, "No se pudo ver si el servicio quedó en primer plano", e);
        }
        return false;
    }

    @Override
    public void run() {
        try {
            Desempaquetado.desempaquetar(this);
        } catch (Throwable e) {
            // Si no se pudo, se sigue igual: con el código que haya en disco el
            // servicio arranca como lo hacía antes de existir esta clase.
            Log.e(TAG, "No se pudo desempaquetar el código antes de iniciar", e);
        }
        try {
            primerPlanoResuelto.await();
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return;
        }
        if (sinPrimerPlano) {
            return;
        }
        super.run();
    }
}
