package android.content.pm;

import android.content.Intent;

/** Doble de prueba. */
public class PackageManager {

    public Intent getLaunchIntentForPackage(String paquete) {
        Intent pantalla = new Intent("android.intent.action.MAIN");
        pantalla.abre = paquete;
        return pantalla;
    }
}
