package android.provider;

import android.Simulador;
import android.content.ContentResolver;

/** Doble de prueba: los ajustes del sistema que lee la app. */
public final class Settings {

    private Settings() {}

    public static final class Global {

        private Global() {}

        /** Cuántas veces prendió el equipo (Android 7+). */
        public static final String BOOT_COUNT = "boot_count";

        public static int getInt(ContentResolver ajustes, String nombre, int porOmision) {
            if (BOOT_COUNT.equals(nombre) && Simulador.vecesQuePrendio != null) {
                return Simulador.vecesQuePrendio;
            }
            return porOmision;
        }
    }
}
