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
#   2. que en un equipo SIN VINCULAR una actualización no deja el servicio de
#      impresión corriendo (alguien que instaló la app y no la usó no tiene por
#      qué cargar con una notificación fija y la CPU retenida);
#   3. que en un equipo VINCULADO el servicio arranca solo después de REINICIAR
#      el equipo (BOOT_COMPLETED → BootReceiver), sin que nadie abra la app;
#   4. que vuelve solo después de una ACTUALIZACIÓN (MY_PACKAGE_REPLACED);
#   5. y que si justo después de actualizar alguien abre la app, la pantalla y
#      el servicio no desempaquetan el código Python los dos a la vez.
#
# El emulador queda SIN red a propósito: la app no vinculada intentaría
# registrarse contra el servidor de PaxaPos en cada corrida. De paso se prueba
# que arranca sin conexión. La vinculación se simula escribiendo un comercio de
# mentira en el config.ini de la app (por eso hace falta `adb root`).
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
    # Las dos formas: desde Android 8 hace falta `ps -A` para ver todo; en
    # Android 7 `ps` a secas ya lista todo y `ps -A` no lista nada (toma "-A"
    # como un nombre a buscar) sin dar error.
    adb shell 'ps -A 2>/dev/null; ps 2>/dev/null' 2>/dev/null | tr -d '\r' | awk '{print $NF}'
}
proceso_vivo() { procesos | grep -qxF -- "$1"; }
en_logcat()    { adb logcat -d 2>/dev/null | grep -qF -- "$1"; }

# El archivo de log de la app (el de la pantalla "Ver Logs"). Lo que el servicio
# escribe mientras el equipo arranca puede perderse en logcat entre miles de
# líneas del sistema; en el archivo queda. Se completa al conocer el config.ini.
LOG_DE_LA_APP=""
# veces <texto>: cuántas veces aparece en el archivo de log de la app.
veces() {
    [ -n "$LOG_DE_LA_APP" ] || { echo 0; return; }
    adb shell "cat '$LOG_DE_LA_APP' 2>/dev/null" | grep -cF -- "$1"
}
# aparece <texto> <veces_antes>: está en logcat, o en el archivo más veces que antes.
aparece() {
    en_logcat "$1" && return 0
    local ahora; ahora="$(veces "$1")"
    [ "${ahora:-0}" -gt "${2:-0}" ]
}
# Un buffer de logcat más grande, para que no se pierda el arranque de Python.
agrandar_logcat() { adb logcat -G 16M >/dev/null 2>&1 || true; }

guardar_logcat() {
    adb logcat -d > "$SALIDA/logcat-$1.txt" 2>/dev/null || true
    # Lo de Python y lo nuestro, aparte: el logcat entero son miles de líneas.
    grep -E "python|Fiscalberry|$PKG|AndroidRuntime|ActivityManager.*(fiscalberry|ANR)" \
        "$SALIDA/logcat-$1.txt" > "$SALIDA/logcat-$1-app.txt" 2>/dev/null || true
}
captura() { adb exec-out screencap -p > "$SALIDA/$1.png" 2>/dev/null || true; }

arranque_completo() { [ "$(adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = "1" ]; }

# Pantalla prendida y sin el bloqueo: detrás del bloqueo la app no llega a
# dibujar nada y las capturas no dicen nada.
desbloquear() {
    adb shell input keyevent KEYCODE_WAKEUP >/dev/null 2>&1 || true
    adb shell wm dismiss-keyguard >/dev/null 2>&1 || true
    adb shell input keyevent KEYCODE_MENU >/dev/null 2>&1 || true
}

# ---------------------------------------------------------------------------
paso "Equipo"
adb wait-for-device
esperar 180 arranque_completo || falla "el emulador no terminó de arrancar"
API="$(adb shell getprop ro.build.version.sdk | tr -d '\r')"
echo "  Android $(adb shell getprop ro.build.version.release | tr -d '\r') (API $API), $(adb shell getprop ro.product.cpu.abi | tr -d '\r')"
adb root >/dev/null 2>&1 || true
sleep 3
adb wait-for-device
agrandar_logcat
desbloquear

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

# El config.ini lo crea la pantalla al arrancar; al lado está el log de la app.
CONFIG="$(adb shell "find /data/data/$PKG /data/user/0/$PKG -name config.ini 2>/dev/null" | tr -d '\r' | head -n 1)"
if [ -n "$CONFIG" ]; then
    LOG_DE_LA_APP="$(dirname "$CONFIG")/logs/fiscalberry.log"
    bien "configuración de la app en $CONFIG"
else
    falla "la app no creó su config.ini (¿la pantalla llegó a arrancar?)"
fi

# ---------------------------------------------------------------------------
paso "Sin vincular, una actualización no deja el servicio corriendo"
adb logcat -c || true
antes="$(veces "Equipo sin vincular")"
# Reinstalar encima es, para Android, una actualización: mata la app y avisa
# MY_PACKAGE_REPLACED. No se vuelve a abrir la pantalla.
adb install -r -g "$APK" >/dev/null 2>&1 || falla "no se pudo reinstalar el APK"
if esperar 300 aparece "Equipo sin vincular" "$antes"; then
    bien "el sistema inició el servicio y el servicio vio que el equipo no está vinculado"
else
    en_logcat "iniciado por android.intent.action.MY_PACKAGE_REPLACED" \
        || echo "  aviso: BootReceiver no registró el aviso de actualización"
    falla "tras la actualización el servicio no arrancó (o no informó 'Equipo sin vincular')"
fi
servicio_detenido() { ! proceso_vivo "$PROCESO_SERVICIO"; }
if esperar 90 servicio_detenido; then
    # El servicio es "sticky": si solo hubiera terminado el proceso, Android lo
    # volvería a levantar a los pocos segundos.
    sleep 30
    if servicio_detenido; then
        bien "el servicio no quedó corriendo ni volvió a levantarse"
    else
        falla "Android volvió a levantar el servicio en un equipo sin vincular"
    fi
else
    falla "el servicio quedó corriendo en un equipo sin vincular"
fi
guardar_logcat sin-vincular

# ---------------------------------------------------------------------------
paso "Vinculación simulada"
if [ -n "$CONFIG" ]; then
    # Un comercio de mentira: alcanza para que la app se considere vinculada.
    # Sin red no llega a ningún servidor; el servicio queda reintentando.
    adb shell "printf '\n[Paxaprinter]\ntenant = emulador-ci\n' >> '$CONFIG'"
    if adb shell "cat '$CONFIG'" | grep -q "emulador-ci"; then
        bien "equipo vinculado a un comercio de prueba"
    else
        falla "no se pudo escribir la vinculación de prueba en $CONFIG"
    fi
else
    falla "sin config.ini no se puede simular la vinculación"
fi

ARRANQUE="Comercio adoptado. Iniciando servicios"
servicio_arranco_vinculado() {
    proceso_vivo "$PROCESO_SERVICIO" && aparece "$ARRANQUE" "$antes"
}

# ---------------------------------------------------------------------------
paso "Vinculado: después de reiniciar el equipo el servicio arranca solo"
antes="$(veces "$ARRANQUE")"
adb reboot
sleep 15
adb wait-for-device
if ! esperar 300 arranque_completo; then
    falla "el emulador no volvió del reinicio"
else
    adb root >/dev/null 2>&1 || true
    sleep 3
    adb wait-for-device
    agrandar_logcat
    desbloquear
    if esperar 300 servicio_arranco_vinculado; then
        bien "el servicio de impresión arrancó solo tras el reinicio"
    else
        falla "tras el reinicio el servicio de impresión no arrancó solo"
    fi
    sleep 20
    proceso_vivo "$PROCESO_SERVICIO" || falla "el servicio se cayó después de arrancar (reinicio)"
fi
captura reinicio
guardar_logcat reinicio

# ---------------------------------------------------------------------------
paso "Vinculado: después de una actualización el servicio vuelve solo"
adb logcat -c || true
antes="$(veces "$ARRANQUE")"
adb install -r -g "$APK" >/dev/null 2>&1 || falla "no se pudo reinstalar el APK"
if esperar 300 servicio_arranco_vinculado; then
    bien "el servicio de impresión volvió solo tras la actualización"
else
    falla "tras la actualización el servicio de impresión no volvió solo"
fi
sleep 20
proceso_vivo "$PROCESO_SERVICIO" || falla "el servicio se cayó después de arrancar (actualización)"
guardar_logcat actualizacion

# ---------------------------------------------------------------------------
paso "Actualización con código nuevo, abriendo la app enseguida"
# Reinstalar el mismo APK no cambia la versión del código empaquetado: hasta acá
# nadie volvió a desempaquetarlo. Sin la marca de versión, la app cree que lo que
# hay en disco es de una versión anterior y hace lo que hace en una actualización
# de verdad: borrar todo el código y extraerlo de nuevo. Y se abre la pantalla
# sin esperar, como quien toca "Abrir" en Google Play: la pantalla y el servicio
# quieren desempaquetar al mismo tiempo (android_src/.../Desempaquetado.java).
MARCA="/data/data/$PKG/files/app/private.version"
if adb shell "[ -f '$MARCA' ] && rm -f '$MARCA' && echo borrada" 2>/dev/null | grep -q borrada; then
    adb logcat -c || true
    # Solo lo del desempaquetado, directo a un archivo: python-for-android
    # registra una línea por cada archivo extraído y son miles.
    adb logcat -s pythonutil:V FiscalberryUnpack:V > "$SALIDA/desempaquetado.txt" 2>/dev/null &
    SEGUIDOR=$!
    antes="$(veces "$ARRANQUE")"
    adb install -r -g "$APK" >/dev/null 2>&1 || falla "no se pudo reinstalar el APK"
    adb shell am start -n "$PKG/org.kivy.android.PythonActivity" >/dev/null 2>&1

    if esperar 400 servicio_arranco_vinculado; then
        bien "el servicio arrancó con el código recién desempaquetado"
    else
        falla "con el código recién desempaquetado el servicio no arrancó"
    fi
    esperar 240 en_logcat "Start application main loop" \
        || echo "  aviso: no apareció 'Start application main loop' en logcat"
    sleep 20
    proceso_vivo "$PROCESO_SERVICIO" || falla "el servicio se cayó (abrir al actualizar)"
    proceso_vivo "$PROCESO_UI" || falla "la pantalla se cayó (abrir al actualizar)"
    captura abrir-al-actualizar
    guardar_logcat abrir-al-actualizar

    kill "$SEGUIDOR" 2>/dev/null || true
    extracciones="$(grep -c "Extracting private assets" "$SALIDA/desempaquetado.txt" || true)"
    if [ "${extracciones:-0}" -eq 1 ]; then
        bien "el código se desempaquetó una sola vez"
    else
        cat "$SALIDA/desempaquetado.txt" | head -n 40
        falla "el código se desempaquetó ${extracciones:-0} veces (tenía que ser una: pantalla y servicio de a uno)"
    fi
else
    falla "no está la marca de versión del código desempaquetado ($MARCA)"
fi

# El log de la app, entero: es lo primero que hay que mirar si algo falló.
[ -n "$LOG_DE_LA_APP" ] && adb shell "cat '$LOG_DE_LA_APP' 2>/dev/null" > "$SALIDA/fiscalberry.log" 2>/dev/null

# ---------------------------------------------------------------------------
paso "Errores en el registro"
for etapa in pantalla sin-vincular reinicio actualizacion abrir-al-actualizar; do
    archivo="$SALIDA/logcat-$etapa.txt"
    [ -f "$archivo" ] || continue
    if grep -A3 "FATAL EXCEPTION" "$archivo" | grep -q "$PKG"; then
        grep -A25 "FATAL EXCEPTION" "$archivo" | head -60
        falla "excepción fatal de Android en la etapa '$etapa'"
    fi
    # Que Python termine es un error en todas las etapas menos en una: sin
    # vincular, el servicio termina a propósito.
    terminado="FATAL ERROR in|Python for android ended"
    [ "$etapa" = "sin-vincular" ] && terminado="FATAL ERROR in"
    if grep -qE "$terminado" "$archivo"; then
        grep -B30 -E "$terminado" "$archivo" | grep python | tail -45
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
    echo "--- últimas líneas del log de la app ---"
    tail -n 80 "$SALIDA/fiscalberry.log" 2>/dev/null || true
    echo "--- últimas líneas de la app en logcat ---"
    tail -n 60 "$SALIDA"/logcat-*-app.txt 2>/dev/null || true
fi
exit "$([ "$FALLAS" -eq 0 ] && echo 0 || echo 1)"
