package android.content;

import android.os.Bundle;

/** Doble de prueba: lo mínimo de android.content.Intent que usa la app. */
public class Intent {

    private final Bundle extras = new Bundle();

    public Intent putExtra(String clave, String valor) {
        extras.putString(clave, valor);
        return this;
    }

    public Bundle getExtras() {
        return extras;
    }
}
