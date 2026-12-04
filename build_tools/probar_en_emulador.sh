#!/usr/bin/env bash
# Prueba de humo del APK de Fiscalberry en un emulador de Android.
#
#   build_tools/probar_en_emulador.sh <app.apk> [carpeta_de_salida]
#
# La usa .github/workflows/android-play.yml, pero sirve igual con cualquier
# emulador o equipo conectado por adb (necesita `adb root`, o sea una imagen
# que no sea "Google Play").
#
# Comprueba lo que ningún test de escritorio puede comprobar:
#
#   1. que la app instala y la pantalla (proceso de Kivy) arranca y no se cae;
#   2. que después de una ACTUALIZACIÓN el servicio de impresión vuelve solo,
#      sin que nadie abra la app (MY_PACKAGE_REPLACED → BootReceiver);
#   3. que después de REINICIAR el equipo el servicio arranca solo
#      (BOOT_COMPLETED → BootReceiver).
#
# El emulador queda SIN red a propósito: la app no vinculada intentaría
# registrarse contra el servidor de PaxaPos en cada corrida. De paso se prueba
# que arranca sin conexión.
#
# Deja en la carpeta de salida capturas de pantalla y el logcat de cada etapa.

set -uo pipefail

APK="${1:?uso: probar_en_emulador.sh <app.apk> [carpeta_de_salida]}"
SALIDA="${2:-emulador}"
PKG="com.paxapos.fiscalberry"
PROCESO_UI="$PKG"
PROCESO_SERVICIO="$PKG:service_fiscalberryservice"

mkdir -p "$SALIDA"
FALLAS=0

paso()  { echo; echo "=== $* ==="; }
bien()  { echo "  OK    $*"; }
falla() { echo "  FALLA $*"; echo "::error::$*"; FALLAS=$((FALLAS + 1)); }

# esperar <segundos> <comando...>: reintenta hasta que el comando termine bien.
esperar() {
    local hasta=$((SECONDS + $1)); shift
    until "$@"; do
        [ "$SECONDS" -ge "$hasta" ] && return 1
        sleep 3
    done
}

procesos() {
    # `ps -A` desde Android 8; antes `ps` a secas ya lista todo.
    adb shell 'ps -A 2>/dev/null || ps' 2>/dev/null | tr -d '\r' | awk '{print $NF}'
}
proceso_vivo() { procesos | grep -qxF -- "$1"; }
en_logcat()    { adb logcat -d 2>/dev/null | grep -qF -- "$1"; }

guardar_logcat() {
    adb logcat -d > "$SALIDA/logcat-$1.txt" 2>/dev/null || true
    # Lo de Python y lo nuestro, aparte: el logcat entero son miles de líneas.
    grep -E "python|Fiscalberry|$PKG|AndroidRuntime|ActivityManager.*(fiscalberry|ANR)" \
        "$SALIDA/logcat-$1.txt" > "$SALIDA/logcat-$1-app.txt" 2>/dev/null || true
}
captura() { adb exec-out screencap -p > "$SALIDA/$1.png" 2>/dev/null || true; }

arranque_completo() { [ "$(adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = "1" ]; }

# ---------------------------------------------------------------------------
paso "Equipo"
adb wait-for-device
esperar 180 arranque_completo || falla "el emulador no terminó de arrancar"
API="$(adb shell getprop ro.build.version.sdk | tr -d '\r')"
echo "  Android $(adb shell getprop ro.build.version.release | tr -d '\r') (API $API), $(adb shell getprop ro.product.cpu.abi | tr -d '\r')"
adb root >/dev/null 2>&1 || true
sleep 3
adb wait-for-device

# Sin red: ver el comentario de arriba.
adb shell svc wifi disable >/dev/null 2>&1 || true
adb shell svc data disable >/dev/null 2>&1 || true

# ---------------------------------------------------------------------------
paso "Instalación"
# -g: concede los permisos que piden diálogo, para que ninguno tape la pantalla.
if adb install -g "$APK" 2>&1 | tee "$SALIDA/instalacion.txt" | grep -q "^Success"; then
    bien "el APK instala en Android API $API"
else
    cat "$SALIDA/instalacion.txt"
    falla "el APK no instala en Android API $API"
    exit 1
fi
# Como si el usuario ya hubiera aceptado "sin restricciones de batería": si no,
# el diálogo del sistema tapa la app en la captura.
adb shell dumpsys deviceidle whitelist "+$PKG" >/dev/null 2>&1 || true

# ---------------------------------------------------------------------------
paso "La pantalla arranca"
adb logcat -c || true
adb shell am start -W -n "$PKG/org.kivy.android.PythonActivity" 2>&1 | sed 's/^/  /'

# La primera vez desempaqueta el código Python: en un emulador sin aceleración
# gráfica puede tardar más de un minuto.
if esperar 240 en_logcat "Start application main loop"; then
    bien "Kivy llegó a su bucle principal"
else
    # No es falla por sí solo (depende de que el log de Kivy llegue a logcat):
    # lo que decide es que el proceso siga vivo y no haya errores fatales.
    echo "  aviso: no apareció 'Start application main loop' en logcat"
fi
# Que no se caiga apenas arranca.
sleep 20
captura pantalla
guardar_logcat pantalla
if proceso_vivo "$PROCESO_UI"; then
    bien "la pantalla sigue viva"
else
    falla "el proceso de la pantalla se cayó (ver logcat-pantalla-app.txt)"
fi

# ---------------------------------------------------------------------------
paso "Después de una actualización el servicio vuelve solo"
adb logcat -c || true
# Reinstalar encima es, para Android, una actualización: mata la app y avisa
# MY_PACKAGE_REPLACED. No se vuelve a abrir la pantalla.
adb install -r -g "$APK" >/dev/null 2>&1 || falla "no se pudo reinstalar el APK"
if esperar 180 proceso_vivo "$PROCESO_SERVICIO" \
        && esperar 180 en_logcat "Iniciando Fiscalberry Android Service"; then
    bien "el servicio de impresión arrancó solo tras la actualización"
else
    falla "tras la actualización el servicio de impresión no arrancó solo"
fi
sleep 15
guardar_logcat actualizacion
proceso_vivo "$PROCESO_SERVICIO" || falla "el servicio se cayó después de arrancar (actualización)"

# ---------------------------------------------------------------------------
paso "Después de reiniciar el equipo el servicio arranca solo"
adb reboot
sleep 15
adb wait-for-device
if ! esperar 300 arranque_completo; then
    falla "el emulador no volvió del reinicio"
else
    adb root >/dev/null 2>&1 || true
    sleep 3
    adb wait-for-device
    if esperar 240 proceso_vivo "$PROCESO_SERVICIO" \
            && esperar 180 en_logcat "Iniciando Fiscalberry Android Service"; then
        bien "el servicio de impresión arrancó solo tras el reinicio"
    else
        falla "tras el reinicio el servicio de impresión no arrancó solo"
    fi
    sleep 15
    proceso_vivo "$PROCESO_SERVICIO" || falla "el servicio se cayó después de arrancar (reinicio)"
fi
captura reinicio
guardar_logcat reinicio

# ---------------------------------------------------------------------------
paso "Errores en el registro"
for etapa in pantalla actualizacion reinicio; do
    archivo="$SALIDA/logcat-$etapa.txt"
    [ -f "$archivo" ] || continue
    if grep -A3 "FATAL EXCEPTION" "$archivo" | grep -q "$PKG"; then
        grep -A25 "FATAL EXCEPTION" "$archivo" | head -60
        falla "excepción fatal de Android en la etapa '$etapa'"
    fi
    if grep -qE "FATAL ERROR in|Python for android ended" "$archivo"; then
        grep -B30 -E "FATAL ERROR in|Python for android ended" "$archivo" | grep python | tail -45
        falla "Python terminó con error en la etapa '$etapa'"
    fi
    trazas="$(grep -c "Traceback (most recent call last)" "$archivo" || true)"
    if [ "${trazas:-0}" -gt 0 ]; then
        echo "  aviso: $trazas traza/s de Python en '$etapa' (ver $archivo):"
        grep -A12 "Traceback (most recent call last)" "$archivo" | head -40 | sed 's/^/    /'
    fi
done
[ "$FALLAS" -eq 0 ] && bien "sin excepciones fatales"

echo
if [ "$FALLAS" -eq 0 ]; then
    echo "RESULTADO: todo bien en Android API $API"
else
    echo "RESULTADO: $FALLAS falla/s en Android API $API"
    echo "--- últimas líneas de la app en logcat ---"
    tail -n 60 "$SALIDA"/logcat-*-app.txt 2>/dev/null || true
fi
exit "$([ "$FALLAS" -eq 0 ] && echo 0 || echo 1)"
