package android.content;

import android.content.pm.ApplicationInfo;

import java.io.File;

/** Doble de prueba: lo mínimo de android.content.Context que usa la app. */
public class Context {

    private final File archivos;

    public Context(File archivos) {
        this.archivos = archivos;
    }

    public File getFilesDir() {
        return archivos;
    }

    public ApplicationInfo getApplicationInfo() {
        ApplicationInfo info = new ApplicationInfo();
        info.nativeLibraryDir = new File(archivos, "lib").getAbsolutePath();
        return info;
    }
}
