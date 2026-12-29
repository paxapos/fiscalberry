package android.util;

/** Doble de prueba: el registro de Android, a la salida de error. */
public final class Log {

    private Log() {}

    public static int v(String tag, String msg) { return escribir(tag, msg, null); }
    public static int i(String tag, String msg) { return escribir(tag, msg, null); }
    public static int w(String tag, String msg) { return escribir(tag, msg, null); }
    public static int w(String tag, String msg, Throwable e) { return escribir(tag, msg, e); }
    public static int e(String tag, String msg) { return escribir(tag, msg, null); }
    public static int e(String tag, String msg, Throwable e) { return escribir(tag, msg, e); }

    private static int escribir(String tag, String msg, Throwable e) {
        System.err.println(tag + ": " + msg + (e != null ? " (" + e + ")" : ""));
        return 0;
    }
}
