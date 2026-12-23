package android.app;

import android.content.Context;
import android.content.Intent;

/** Doble de prueba. */
public final class PendingIntent {

    public static final int FLAG_UPDATE_CURRENT = 0x08000000;
    public static final int FLAG_IMMUTABLE = 0x04000000;

    final Intent pedido;
    final int banderas;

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
}
