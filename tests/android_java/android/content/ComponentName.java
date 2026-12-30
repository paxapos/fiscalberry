package android.content;

/** Doble de prueba. */
public final class ComponentName {

    private final String clase;

    public ComponentName(Context paquete, Class<?> clase) {
        this.clase = clase.getName();
    }

    public ComponentName(String paquete, String clase) {
        this.clase = clase;
    }

    public String getClassName() {
        return clase;
    }
}
