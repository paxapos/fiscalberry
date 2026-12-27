package android.app;

import android.content.Context;
import android.content.Intent;
import android.os.Build;

/** Doble de prueba. */
public final class PendingIntent {

    public static final int FLAG_UPDATE_CURRENT = 0x08000000;
    public static final int FLAG_IMMUTABLE = 0x04000000;

    final Intent pedido;
    final int banderas;
    private String queHace = "";

    private PendingIntent(Intent pedido, int banderas) {
        this.pedido = pedido;
        this.banderas = banderas;
    }

    public static PendingIntent getActivity(Context contexto, int codigo, Intent pedido,
                                            int banderas) {
        if (pedido == null) {
            throw new NullPointerException("intent");
        }
        return new PendingIntent(pedido, banderas);
    }

    public static PendingIntent getBroadcast(Context contexto, int codigo, Intent pedido,
                                             int banderas) {
        return new PendingIntent(pedido, banderas);
    }

    public static PendingIntent getService(Context contexto, int codigo, Intent pedido,
                                           int banderas) {
        return deServicio("startService", pedido, banderas);
    }

    public static PendingIntent getForegroundService(Context contexto, int codigo, Intent pedido,
                                                     int banderas) {
        if (Build.VERSION.SDK_INT < 26) {
            throw new NoSuchMethodError("getForegroundService() es de Android 8 (API 26)");
        }
        return deServicio("startForegroundService", pedido, banderas);
    }

    private static PendingIntent deServicio(String queHace, Intent pedido, int banderas) {
        PendingIntent aviso = new PendingIntent(pedido, banderas);
        aviso.queHace = queHace + " argumento="
                + pedido.getExtras().getString("pythonServiceArgument")
                + " inmutable=" + ((banderas & FLAG_IMMUTABLE) != 0);
        return aviso;
    }

    /** Solo del doble. */
    @Override
    public String toString() {
        return queHace;
    }
}
