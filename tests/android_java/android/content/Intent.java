package android.content;

import android.os.Bundle;

/** Doble de prueba: lo mínimo de android.content.Intent que usa la app. */
public class Intent {

    public static final String ACTION_BOOT_COMPLETED = "android.intent.action.BOOT_COMPLETED";
    public static final String ACTION_MY_PACKAGE_REPLACED =
            "android.intent.action.MY_PACKAGE_REPLACED";

    private final Bundle extras = new Bundle();
    private final String accion;
    /** Solo del doble: el paquete cuya pantalla abre (getLaunchIntentForPackage). */
    public String abre;

    public Intent() {
        this(null);
    }

    public Intent(String accion) {
        this.accion = accion;
    }

    public String getAction() {
        return accion;
    }

    public Intent putExtra(String clave, String valor) {
        extras.putString(clave, valor);
        return this;
    }

    public Bundle getExtras() {
        return extras;
    }
}
