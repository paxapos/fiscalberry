"""
Punto de entrada de la pantalla en Android.

src/main.py (el archivo que Buildozer exige en la raíz) redirige acá, y de acá
se abre la misma pantalla que usa el escritorio (fiscalberry.desktop.main).

Si la pantalla no llega a abrir, el porqué queda en un archivo de la carpeta
privada de la app, y el arranque siguiente lo pasa al log: es lo que se ve en
"Ver Logs" y lo que se comparte con soporte. A logcat no llega nadie del local.
"""
import os
import runpy
import sys
import time
import traceback

ARCHIVO_DE_CAIDAS = "crash-pantalla.log"

# Si la pantalla falla en cada arranque antes de tener log, cada intento agrega
# su rastro y nadie vacía el archivo: pasado esto se empieza de nuevo.
TOPE_DEL_ARCHIVO_DE_CAIDAS = 256 * 1024

# Cuánto del archivo se copia al log (el final: lo último que pasó).
MAXIMO_DEL_RASTRO = 30000

# Lo busca build_tools/probar_en_emulador.sh en logcat.
NO_PUDO_ABRIR = "La pantalla de Fiscalberry no pudo abrir"

CAIDA_ANTERIOR = "La vez anterior la pantalla se cerró por un error y dejó este rastro"


def _ruta_de_caidas():
    """
    En la carpeta privada de la app, que python-for-android deja en esta
    variable antes de arrancar Python: saberla no depende de ningún import del
    proyecto, que es justo lo que puede estar fallando. En el almacenamiento
    compartido (/sdcard) una app no puede escribir desde Android 11.
    """
    privada = os.environ.get("ANDROID_PRIVATE")
    return os.path.join(privada, ARCHIVO_DE_CAIDAS) if privada else None


def _anotar_caida(rastro):
    ruta = _ruta_de_caidas()
    if not ruta:
        return
    try:
        crecio_demasiado = (os.path.exists(ruta)
                            and os.path.getsize(ruta) > TOPE_DEL_ARCHIVO_DE_CAIDAS)
        with open(ruta, "w" if crecio_demasiado else "a", encoding="utf-8") as archivo:
            archivo.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\n{rastro}\n")
    except OSError as e:
        print(f"No se pudo guardar el rastro del error en {ruta}: {e}", file=sys.stderr)


def _pasar_la_caida_anterior_al_log():
    ruta = _ruta_de_caidas()
    if not ruta or not os.path.exists(ruta) or not os.path.getsize(ruta):
        return
    from fiscalberry.common import fiscalberry_logger

    # El mismo rol que fija después la pantalla (ver desktop/main.py).
    fiscalberry_logger.setup_file_logging(role="app")
    if not fiscalberry_logger.hay_log_en_archivo():
        # Sin log no hay a dónde pasarlo: queda para el próximo arranque.
        return
    with open(ruta, encoding="utf-8", errors="replace") as archivo:
        rastro = archivo.read()
    fiscalberry_logger.getLogger("GUI").error(
        f"{CAIDA_ANTERIOR}:\n{rastro[-MAXIMO_DEL_RASTRO:]}")
    os.remove(ruta)


def main():
    try:
        try:
            _pasar_la_caida_anterior_al_log()
        except Exception as e:
            # El rastro sigue en su archivo; lo que importa es abrir la pantalla.
            print(f"No se pudo pasar al log el rastro del error anterior: {e}",
                  file=sys.stderr)

        # Las rutas relativas de la app se resuelven desde esta carpeta.
        os.chdir(os.path.dirname(os.path.abspath(__file__)))
        runpy.run_module('fiscalberry.desktop.main', run_name='__main__')
    except Exception:
        rastro = traceback.format_exc()
        print(f"{NO_PUDO_ABRIR}:\n{rastro}", file=sys.stderr)
        _anotar_caida(rastro)
        sys.exit(1)


if __name__ == "__main__":
    main()
