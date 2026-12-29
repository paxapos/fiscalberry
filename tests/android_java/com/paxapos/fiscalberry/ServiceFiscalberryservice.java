package com.paxapos.fiscalberry;

import android.content.Context;
import android.content.Intent;

/**
 * Doble de prueba de la clase que python-for-android genera a partir de
 * `services =` del spec (plantilla Service.tmpl.java, v2026.05.09).
 */
public class ServiceFiscalberryservice extends FiscalberryService {

    public static Intent getDefaultIntent(Context ctx, String smallIconName,
                                          String contentTitle, String contentText,
                                          String pythonServiceArgument) {
        return new Intent().putExtra("pythonServiceArgument", pythonServiceArgument);
    }

    @Override
    protected Intent getThisDefaultIntent(Context ctx, String pythonServiceArgument) {
        return getDefaultIntent(ctx, "", "", "", pythonServiceArgument);
    }
}
