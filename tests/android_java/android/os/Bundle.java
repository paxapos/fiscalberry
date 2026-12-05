package android.os;

import java.util.HashMap;
import java.util.Map;

/** Doble de prueba: lo mínimo de android.os.Bundle que usa la app. */
public class Bundle {

    private final Map<String, String> valores = new HashMap<String, String>();

    public String getString(String clave) {
        return valores.get(clave);
    }

    public void putString(String clave, String valor) {
        valores.put(clave, valor);
    }
}
