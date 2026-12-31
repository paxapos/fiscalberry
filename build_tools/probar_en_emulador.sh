#!/usr/bin/env bash
# Prueba de humo del APK de Fiscalberry en un emulador de Android.
#
#   build_tools/probar_en_emulador.sh <app.apk> [carpeta_de_salida]
#
# La usan android-play.yml (la variante de Google Play) y probar-apk-android.yml
# (el APK de GitHub Releases, con VARIANTE=github: sin esa prueba en verde no se
# publica un release). Sirve igual con cualquier emulador conectado por adb que
# cumpla dos cosas (con ABI=armeabi-v7a o ABI=arm64-v8a se elige qué código del
# APK corre; si no, lo elige Android):
#
#   - `adb root`, o sea una imagen que no sea "Google Play";
#   - arrancado con `-dns-server 192.0.2.1`, una dirección que no contesta. Sin
#     eso la app podría registrar equipos de prueba en el servidor de PaxaPos,
#     y el script no la instala.
#
# Con VARIANTE=github prueba lo que ese APK sí hace (no trae el Java de
# android_src/): que instala, que abre la pantalla de verdad y no queda en el
# ícono, que vinculado arranca el servicio, que la pantalla vuelve a abrir con el
# servicio ya corriendo, y que se conecta e imprime.
#
# Con las dos variantes, desde Android 10: que en un equipo con la pantalla fija
# en horizontal (los de mostrador) la app abre y la ocupa entera. Lo que hace un
# Android modificado por el fabricante con una app que pide pantalla vertical no
# se puede reproducir en el emulador; se comprueba que la app no la pida.
#
# Con VARIANTE=play (lo de siempre, si no se dice nada) comprueba lo que ningún
# test de escritorio puede comprobar:
#
#   1. que la app instala y la pantalla (proceso de Kivy) arranca y no se cae;
#   2. que en un equipo SIN VINCULAR una actualización no deja el servicio de
#      impresión corriendo (alguien que instaló la app y no la usó no tiene por
#      qué cargar con una notificación fija y la CPU retenida);
#   3. que en un equipo VINCULADO el servicio arranca solo después de REINICIAR
#      el equipo (BOOT_COMPLETED → BootReceiver), sin que nadie abra la app;
#   4. que vuelve solo después de una ACTUALIZACIÓN (MY_PACKAGE_REPLACED);
#   5. que si el proceso del servicio muere con la app hace rato en segundo
#      plano, vuelve solo y a primer plano, también la segunda y la tercera vez;
#   6. que si el servicio se cuelga (el proceso vive y no avanza) se reinicia
#      solo y deja en el log dónde se colgó;
#   7. que si justo después de actualizar alguien abre la app, la pantalla y
#      el servicio no desempaquetan el código Python los dos a la vez;
#   8. que la pantalla abre con el servicio ya corriendo, y ninguno de los dos
#      procesos deja afuera al otro;
#   9. que con la app abierta varios minutos, sin red, nada se cae ni Android
#      se reinicia, y cuánta memoria, hilos y archivos abiertos usa cada proceso
#      al empezar y al terminar (lo que crece sin parar es una pérdida);
#  10. y que, ya con red, el servicio se conecta a Socket.IO y a MQTT, imprime,
#      y vuelve solo de cada falla (servidor caído, red muda, proceso muerto,
#      equipo en reposo): build_tools/probar_conexion_en_emulador.py, contra
#      los servidores de build_tools/servidores_de_prueba levantados en esta
#      máquina. Necesita python3 con python-socketio, aiohttp y paho-mqtt, y
#      mosquitto. Con SIN_CONEXION=1 esa etapa no se corre.
#
# Todo corre sin "sin restricciones de batería", como queda la app al instalarla.
#
# El emulador queda SIN red a propósito hasta la última etapa: la app no
# vinculada intentaría registrarse contra el servidor de PaxaPos en cada
# corrida. De paso se prueba que arranca sin conexión. La vinculación se simula
# escribiendo en el config.ini de la app (por eso hace falta `adb root`) un
# tenant de mentira y, como servidor, una dirección que no contesta. En la
# última etapa la red vuelve, pero el emulador sigue sin poder resolver nombres
# de Internet y la app se apunta a esta máquina por su dirección.
#
# Deja en la carpeta de salida capturas de pantalla y el logcat de cada etapa, y
# a la salida un resumen de lo que hace falta para entender una falla.

set -uo pipefail

APK="${1:?uso: probar_en_emulador.sh <app.apk> [carpeta_de_salida]}"
SALIDA="${2:-emulador}"
VARIANTE="${VARIANTE:-play}"
case "$VARIANTE" in play|github) ;; *) echo "VARIANTE tiene que ser play o github, no '$VARIANTE'"; exit 2 ;; esac
PKG="com.paxapos.fiscalberry"
PROCESO_UI="$PKG"
PROCESO_SERVICIO="$PKG:service_fiscalberryservice"

AQUI="$(cd "$(dirname "$0")" && pwd)"
PYTHON="${PYTHON:-python3}"

mkdir -p "$SALIDA"
FALLAS=0
# Una falla por línea: lo lee el control de probar-apk-android.yml.
: > "$SALIDA/fallas.txt"

# Ningún comando de adb puede colgar la corrida. Si el emulador se congela,
# `adb shell` espera para siempre y la corrida muere por tiempo sin decir nada.
# Cada comando tiene un límite; después del primero que lo pasa, los siguientes
# fallan en el acto, hasta que `responde` vuelve a probar.
ADB="$(command -v adb)"
SIN_RESPUESTA="$SALIDA/.adb-sin-respuesta"
rm -f "$SIN_RESPUESTA"
adb() {
    [ -e "$SIN_RESPUESTA" ] && return 124
    timeout "${LIMITE_ADB:-90}" "$ADB" "$@"
    local resultado=$?
    [ "$resultado" -eq 124 ] && : > "$SIN_RESPUESTA"
    return "$resultado"
}
responde() {
    rm -f "$SIN_RESPUESTA"
    LIMITE_ADB=30 adb shell true >/dev/null 2>&1
}

paso()  { echo; echo "=== $* ==="; }
bien()  { echo "  OK    $*"; }
falla() { echo "  FALLA $*"; echo "::error::$*"; echo "$*" >> "$SALIDA/fallas.txt"; FALLAS=$((FALLAS + 1)); }

# esperar <segundos> <comando...>: reintenta hasta que el comando termine bien.
esperar() {
    local hasta=$((SECONDS + $1)); shift
    until "$@"; do
        [ "$SECONDS" -ge "$hasta" ] && return 1
        # Si el emulador dejó de responder, esperar más no cambia nada.
        [ -e "$SIN_RESPUESTA" ] && return 1
        sleep 3
    done
}

# con <opciones de grep>: como `grep -q`, pero leyendo la entrada hasta el final.
# Con `pipefail`, un `grep -q` corta apenas encuentra lo que busca, el comando
# anterior de la línea muere al escribir en un caño cerrado (SIGPIPE) y la línea
# entera da "no encontrado" justo cuando SÍ lo encontró.
con() { grep "$@" >/dev/null; }

procesos() {
    # Las dos formas: desde Android 8 hace falta `ps -A` para ver todo; en
    # Android 7 `ps` a secas ya lista todo y `ps -A` no lista nada (toma "-A"
    # como un nombre a buscar) sin dar error.
    adb shell 'ps -A 2>/dev/null; ps 2>/dev/null' 2>/dev/null | tr -d '\r' | awk '{print $NF}'
}
proceso_vivo() { procesos | con -xF -- "$1"; }
# pid_de <proceso>: en las dos formas de `ps` el PID es la segunda columna.
pid_de() {
    adb shell 'ps -A 2>/dev/null; ps 2>/dev/null' 2>/dev/null | tr -d '\r' \
        | awk -v nombre="$1" '$NF == nombre { print $2; exit }'
}
# recursos <proceso>: "memoria(kB) hilos archivos_abiertos", o guiones si no está.
recursos() {
    local pid memoria hilos archivos
    pid="$(pid_de "$1")"
    [ -n "$pid" ] || { echo "- - -"; return; }
    memoria="$(adb shell dumpsys meminfo "$pid" 2>/dev/null | tr -d '\r' | awk '$1 == "TOTAL" { print $2; exit }')"
    hilos="$(adb shell "grep Threads: /proc/$pid/status" 2>/dev/null | tr -d '\r' | awk '{ print $2 }')"
    archivos="$(adb shell "ls /proc/$pid/fd | wc -l" 2>/dev/null | tr -d '\r ')"
    echo "${memoria:--} ${hilos:--} ${archivos:--}"
}
en_logcat()    { adb logcat -d 2>/dev/null | con -F -- "$1"; }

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
    grep -E "python|Fiscalberry|$PKG|AndroidRuntime|ANR in|ActivityManager.*(fiscalberry|ANR)" \
        "$SALIDA/logcat-$1.txt" > "$SALIDA/logcat-$1-app.txt" 2>/dev/null || true
}

# resumen_de <etapa>: lo que hace falta para entender una falla, a la salida de
# la corrida (para no depender de bajar los artefactos). Dos partes: qué pasó con
# los procesos de la app y con el sistema, y qué dijo la app, sin el ruido (las
# líneas de depuración y las miles de "Checking pattern" de python-for-android).
resumen_de() {
    local archivo="$SALIDA/logcat-$1.txt"
    [ -f "$archivo" ] || return 0
    echo "--- $1: procesos y sistema ---"
    grep -E "ActivityManager.*($PKG|ANR in)|ActivityTaskManager.*$PKG|FATAL EXCEPTION|Fatal signal|AndroidRuntime|WATCHDOG|Watchdog|Scheduling restart|ForegroundService|not allowed|system_server|lowmemorykiller|Zygote *:" \
        "$archivo" | grep -v "avc: " | tail -n 50
    echo "--- $1: la app ---"
    grep -E " (python|fiscalberryservice|FiscalberryService|FiscalberryBoot|FiscalberryUnpack|FiscalberryVigia|FiscalberryDespertador|FiscalberryAutocontrol|FiscalberryAvisos|FiscalberryEstado) *: " "$archivo" \
        | grep -v -E "DEBUG|Checking pattern|avc: " | tail -n 70
}
captura() { adb exec-out screencap -p > "$SALIDA/$1.png" 2>/dev/null || true; }

# sigue_en_el_icono: ¿la pantalla todavía es la de carga (el ícono sobre el
# violeta de `android.presplash_color`)? Kivy la saca al dibujar por primera vez.
# Es lo que ve quien abre una app que no terminó de arrancar, y desde afuera el
# proceso puede parecer vivo.
sigue_en_el_icono() {
    adb exec-out screencap 2>/dev/null | "$PYTHON" -c '
import struct, sys
datos = sys.stdin.buffer.read()
if len(datos) < 16:
    sys.exit(1)
ancho, alto = struct.unpack("<II", datos[:8])
pixeles = datos[len(datos) - ancho * alto * 4:]
violetas = total = 0
for i in range(0, len(pixeles) - 3, 4 * 97):
    r, g, b = pixeles[i:i + 3]
    total += 1
    violetas += abs(r - 128) < 12 and g < 12 and abs(b - 128) < 12
sys.exit(0 if total and violetas > total * 0.3 else 1)'
}

# la_pantalla_abre <segundos> <captura>: que la app llegue a dibujar su pantalla y
# se quede ahí. Que el proceso exista no alcanza: si Python muere al arrancar,
# Android puede volver a abrir la app, y siempre hay un proceso vivo mostrando el
# ícono (así salió v3.7.0).
la_pantalla_abre() {
    local pid ahora
    if ! esperar "$1" en_logcat "Start application main loop"; then
        captura "$2"
        falla "la pantalla no abrió: Kivy no llegó a su bucle principal en $1 s ($2)"
        return 1
    fi
    pid="$(pid_de "$PROCESO_UI")"
    # Que no se caiga apenas arranca.
    sleep 20
    captura "$2"
    ahora="$(pid_de "$PROCESO_UI")"
    if [ -z "$pid" ] || [ "$pid" != "$ahora" ]; then
        falla "la pantalla no abrió: se cerró apenas arrancó ($2, proceso ${pid:-ninguno} -> ${ahora:-ninguno})"
        return 1
    fi
    if sigue_en_el_icono; then
        falla "la pantalla no abrió: quedó en el ícono de carga ($2)"
        return 1
    fi
    bien "la pantalla abrió y sigue viva ($2)"
}

# ventana_de_la_app: "ancho alto" de la ventana que Android le dio a la app. Lo
# anota SDL en logcat cada vez que cambia ("Window size: 1280x728").
ventana_de_la_app() {
    adb logcat -d 2>/dev/null | tr -d '\r' \
        | sed -n 's/.* SDL *: Window size: \([0-9]*\)x\([0-9]*\).*/\1 \2/p' | tail -n 1
}

# Lo que anota la pantalla al abrir (ui/giro_de_pantalla.py) cuando le pidió a
# Android girar como el resto del equipo. Sin eso, el SDL del APK de GitHub sigue
# al sensor aunque el equipo tenga el giro bloqueado.
GIRA_COMO_EL_EQUIPO="La pantalla gira como el resto del equipo"

# Lo que anota SDL cuando la pantalla que le llega no es la que la app pidió
# (pidió vertical y es horizontal, o al revés). Mientras siga así no deja correr
# a Python: si pasa al abrir, la app queda en el ícono de carga para siempre.
PANTALLA_DESCARTADA="Skip .. Surface is not ready"

# pantalla_fija_en_horizontal: la app en un equipo de mostrador, que tiene la
# pantalla horizontal y no la gira aunque una app se lo pida. Tiene que abrir,
# usar la pantalla entera y no perderla nunca.
#
# Con `orientation = portrait` (hasta v3.7.2), Android le daba una franja
# vertical en el medio, y cada vez que otra pantalla la tapaba (un diálogo de
# permisos) SDL descartaba la suya. En un equipo con Android modificado por el
# fabricante, que no arme esa franja, SDL la descarta desde el principio y Python
# no arranca.
pantalla_fija_en_horizontal() {
    local ancho alto giro auto giro_de_antes ventana
    # Los dos comandos de `wm` cambiaron de nombre en Android 12.
    local wm_giro="set-user-rotation" wm_fija="set-fix-to-user-rotation"
    if [ "${API:-0}" -ge 31 ]; then
        wm_giro="user-rotation"
        wm_fija="fixed-to-user-rotation"
    fi
    read -r ancho alto <<< "$(adb shell wm size 2>/dev/null | tr -d '\r' \
        | sed -n 's/^Physical size: \([0-9]*\)x\([0-9]*\).*/\1 \2/p')"
    if [ -z "${ancho:-}" ] || [ -z "${alto:-}" ]; then
        falla "no se pudo leer el tamaño de la pantalla del emulador (wm size)"
        return
    fi
    # En un teléfono, horizontal es la pantalla girada; en una tablet, como viene.
    giro=0
    [ "$ancho" -lt "$alto" ] && giro=1
    auto="$(adb shell settings get system accelerometer_rotation 2>/dev/null | tr -d '\r')"
    giro_de_antes="$(adb shell settings get system user_rotation 2>/dev/null | tr -d '\r')"

    # La pantalla, como estaba: el resto de la corrida va con el equipo normal.
    soltar_la_pantalla() {
        adb shell wm "$wm_fija" default >/dev/null 2>&1 || true
        if [ "$auto" = 1 ]; then
            adb shell wm "$wm_giro" free >/dev/null 2>&1 || true
        else
            adb shell wm "$wm_giro" lock "${giro_de_antes:-0}" >/dev/null 2>&1 || true
        fi
        sleep 5
    }

    adb shell am force-stop "$PKG" >/dev/null 2>&1
    adb shell wm "$wm_giro" lock "$giro" >/dev/null 2>&1
    if ! adb shell wm "$wm_fija" enabled >/dev/null 2>&1; then
        falla "no se pudo dejar fija la pantalla del emulador (wm $wm_fija)"
        soltar_la_pantalla
        return
    fi
    sleep 5
    adb logcat -c || true
    adb shell am start -n "$PKG/org.kivy.android.PythonActivity" >/dev/null 2>&1
    if la_pantalla_abre 300 pantalla-fija; then
        ventana="$(ventana_de_la_app)"
        read -r ancho alto <<< "$ventana"
        if [ -z "${ancho:-}" ] || [ -z "${alto:-}" ]; then
            falla "con la pantalla fija en horizontal no se supo qué ventana le dio Android a la app"
        elif [ "$ancho" -gt "$alto" ]; then
            bien "con la pantalla fija en horizontal la app la ocupa entera (${ancho}x${alto})"
        else
            falla "con la pantalla fija en horizontal la app quedó en una franja vertical (${ancho}x${alto}): pide pantalla vertical"
        fi
        if en_logcat "$GIRA_COMO_EL_EQUIPO"; then
            bien "la app pidió girar como el resto del equipo"
        else
            falla "la app no pidió girar como el resto del equipo: seguiría al sensor aunque el giro esté bloqueado"
        fi
    fi
    guardar_logcat pantalla-fija
    if con -F -- "$PANTALLA_DESCARTADA" "$SALIDA/logcat-pantalla-fija.txt"; then
        falla "con la pantalla fija en horizontal SDL descartó la pantalla de la app ('$PANTALLA_DESCARTADA')"
    fi

    soltar_la_pantalla
    sistema_estable pantalla-fija
}

# Reservada para documentación: ahí no hay nadie.
DIRECCION_QUE_NO_CONTESTA="192.0.2.1"

# no_resuelve_nombres: ¿`ping` dijo que no pudo con un nombre de Internet? Sin
# nombres, la app no llega a PaxaPos. Que no diga nada no prueba que no
# resuelva. Lo que dijo queda en PING.
PING=""
no_resuelve_nombres() {
    PING="$(adb shell "ping -c 1 -W 3 example.com 2>&1" 2>/dev/null | tr -d '\r')"
    con -E '^([^ ]*/)?ping: .*example\.com' <<< "$PING"
}
# seguro_que_no_resuelve: lo mismo, con otra oportunidad si adb no contestó bien.
seguro_que_no_resuelve() {
    local intento
    for intento in 1 2 3; do
        no_resuelve_nombres && return 0
        sleep 5
    done
    return 1
}

# llega_al_anfitrion: ¿una conexión TCP abierta desde el equipo llega a esta
# máquina (10.0.2.2 para el emulador)? Lo dice quien la recibe, no el equipo:
# que no resuelva nombres no prueba que la red esté cortada. La "sonda" es una
# impresora de mentira que anota lo que le mandan. Que no llegue nada solo dice
# algo si antes, con la red prendida, llegó (SONDA_SIRVE).
SONDA_EVENTOS="$SALIDA/sonda.jsonl"
PUERTO_SONDA=""
PID_SONDA=""
SONDA_SIRVE=0
levantar_sonda() {
    PUERTO_SONDA="$("$PYTHON" -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])' 2>/dev/null)"
    [ -n "$PUERTO_SONDA" ] || return 1
    "$PYTHON" "$AQUI/servidores_de_prueba/impresora.py" --puerto "$PUERTO_SONDA" \
        --eventos "$SONDA_EVENTOS" >/dev/null 2>&1 &
    PID_SONDA=$!
    trap 'kill "$PID_SONDA" 2>/dev/null' EXIT
    sleep 1
    kill -0 "$PID_SONDA" 2>/dev/null && return 0
    PID_SONDA=""
    return 1
}
llega_al_anfitrion() {
    [ -n "$PID_SONDA" ] || return 1
    local marca="sonda-$$-$RANDOM-$SECONDS"
    # En segundo plano y con su propio límite: el nc de Android 7 no termina
    # solo, ni cuando del otro lado ya le cerraron la conexión.
    timeout 30 "$ADB" shell "echo $marca | nc -w 3 10.0.2.2 $PUERTO_SONDA >/dev/null 2>&1 & sleep 2; kill -9 \$! 2>/dev/null" >/dev/null 2>&1
    sleep 1
    grep -q -- "$marca" "$SONDA_EVENTOS" 2>/dev/null
}

# cortar_la_red: Wi-Fi y datos apagados, y modo avión. Se comprueba: en el
# emulador de Android 16 apagar el Wi-Fi y los datos no alcanzó, y la app llegó
# al servidor; y en el de Android 7 la red vuelve sola al reiniciar. Cortada
# quiere decir que no resuelve nombres y que sus conexiones TCP no llegan a
# ningún lado. El workflow además arranca el emulador con un DNS que no contesta.
cortar_la_red() {
    local intento
    for intento in 1 2 3 4; do
        adb shell svc wifi disable >/dev/null 2>&1 || true
        adb shell svc data disable >/dev/null 2>&1 || true
        adb shell cmd connectivity airplane-mode enable >/dev/null 2>&1 || true
        adb shell settings put global airplane_mode_on 1 >/dev/null 2>&1 || true
        adb shell am broadcast -a android.intent.action.AIRPLANE_MODE --ez state true >/dev/null 2>&1 || true
        sleep 5
        no_resuelve_nombres || continue
        llega_al_anfitrion || return 0
    done
    return 1
}

# etapa <nombre>: el título, y si el emulador ya no responde se informa lo que
# haya y se termina: seguir sería esperar el límite de cada comando.
etapa() {
    paso "$@"
    responde && return 0
    falla "el emulador dejó de responder antes de: $*"
    terminar
}

# El proceso de Android (system_server). Si cambia sin que nadie haya reiniciado
# el equipo, Android se reinició solo: algo lo tiró o lo dejó colgado.
SISTEMA=""
anotar_sistema() { SISTEMA="$(pid_de system_server)"; }
# bloqueo_de_android <logcat>: si a Android lo reinició un error propio de
# Android 11. Al abrir una app justo cuando se actualiza, dos hilos de
# system_server piden los mismos dos candados en distinto orden
# (LoadedApk.updateApplicationInfo y LoadedApk.createOrUpdateClassLoaderLocked)
# y su Watchdog lo termina. Le puede pasar a cualquier app.
bloqueo_de_android() {
    con "WATCHDOG KILLING SYSTEM PROCESS" "$1" \
        && con "Watchdog:.*LoadedApk.updateApplicationInfo" "$1" \
        && con "Watchdog:.*LoadedApk.createOrUpdateClassLoaderLocked" "$1"
}
# sistema_estable <etapa del logcat>
sistema_estable() {
    local ahora; ahora="$(pid_de system_server)"
    [ -n "$ahora" ] && [ -n "$SISTEMA" ] || return 0
    [ "$ahora" = "$SISTEMA" ] && return 0
    if bloqueo_de_android "$SALIDA/logcat-$1.txt"; then
        echo "  aviso: Android se reinició solo durante la etapa '$1' por un error suyo (ver bloqueo_de_android)"
    else
        falla "Android se reinició solo durante la etapa '$1' (system_server $SISTEMA -> $ahora)"
        resumen_de "$1"
    fi
    SISTEMA="$ahora"
}

# no_dormirse: que la CPU del emulador no se suspenda aunque ninguna app la
# retenga. En la imagen de Android 7, después de suspenderse y despertar, adb no
# contesta más (también sin Fiscalberry instalado) y la corrida no puede seguir.
# Las imágenes más nuevas ya vienen con este mismo candado del kernel puesto.
no_dormirse() { adb shell 'echo emulator_wake_lock > /sys/power/wake_lock' >/dev/null 2>&1 || true; }

arranque_completo() { [ "$(adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = "1" ]; }

# instalar: instala el APK, también encima del que está, que para Android es una
# actualización (mata la app y avisa MY_PACKAGE_REPLACED). Recién arrancado, el
# emulador de Android 7 puede tardar minutos en atender una instalación, o no
# atenderla nunca: más margen que a los demás comandos, y un segundo intento. Si
# Android rechaza el APK no se insiste: se muestra el motivo.
# --no-streaming: manda el APK entero y después lo instala. Sin eso, en uno de
# cada tantos emuladores de Android 7 la instalación se cuelga siempre, con
# cualquier APK.
# -g: concede los permisos que piden diálogo, para que ninguno tape la pantalla.
instalar() {
    local intento respuesta="$SALIDA/instalacion.txt"
    for intento in 1 2; do
        LIMITE_ADB=240 adb install --no-streaming -r -g ${ABI:+--abi "$ABI"} "$APK" > "$respuesta" 2>&1
        con "^Success" "$respuesta" && return 0
        sed 's/^/    /' "$respuesta"
        con "Failure" "$respuesta" && return 1
        echo "  aviso: la instalación no terminó (intento $intento de 2)"
        responde || return 1
        sleep 10
    done
    return 1
}

# Pantalla prendida y sin el bloqueo: detrás del bloqueo la app no llega a
# dibujar nada y las capturas no dicen nada.
desbloquear() {
    adb shell input keyevent KEYCODE_WAKEUP >/dev/null 2>&1 || true
    adb shell wm dismiss-keyguard >/dev/null 2>&1 || true
    adb shell input keyevent KEYCODE_MENU >/dev/null 2>&1 || true
}

# Lo que anotan la pantalla (desktop/main.py) y el servicio
# (android/app/service.py) cuando uno de sus hilos termina por un error que nadie
# atajó. El proceso sigue vivo y desde afuera no se nota, pero dejó de hacerse lo
# que hacía ese hilo: conectarse, imprimir, avisar.
HILO_CAIDO_EN_LA_PANTALLA="Excepción no manejada en el hilo"
HILO_CAIDO_EN_EL_SERVICIO="Excepción sin atajar en el hilo"
hilos_caidos() { grep -e "$HILO_CAIDO_EN_LA_PANTALLA" -e "$HILO_CAIDO_EN_EL_SERVICIO" "$1" 2>/dev/null; }

# El final de la corrida: los errores de cada etapa y el resultado. Es una
# función porque también se llega acá si el emulador deja de responder.
terminar() {
    # El log de la app, entero: es lo primero que hay que mirar si algo falló.
    [ -n "$LOG_DE_LA_APP" ] && adb shell "cat '$LOG_DE_LA_APP' 2>/dev/null" > "$SALIDA/fiscalberry.log" 2>/dev/null

    paso "Errores en el registro"
    local etapas="pantalla pantalla-fija vinculado con-servicio sin-vincular reinicio actualizacion segundo-plano colgado abrir-al-actualizar abierta conexion"
    local nombre archivo terminado trazas reinicios hilos=0
    for nombre in $etapas; do
        archivo="$SALIDA/logcat-$nombre.txt"
        [ -f "$archivo" ] || continue
        if grep -A3 "FATAL EXCEPTION" "$archivo" | con "$PKG"; then
            grep -A25 "FATAL EXCEPTION" "$archivo" | head -60
            falla "excepción fatal de Android en la etapa '$nombre'"
        fi
        # La pantalla o el servicio que dejan de contestarle a Android ("la
        # aplicación no responde"): es la pantalla trabada que ve el usuario.
        if grep -E "ANR in $PKG|Input dispatching timed out.*$PKG" "$archivo" > "$SALIDA/.anr" 2>/dev/null; then
            head -n 5 "$SALIDA/.anr" | cut -c1-300 | sed 's/^/    /'
            falla "la app dejó de responder (ANR) en la etapa '$nombre'"
        fi
        if hilos_caidos "$archivo" > "$SALIDA/.hilos"; then
            head -n 5 "$SALIDA/.hilos" | cut -c1-300 | sed 's/^/    /'
            falla "un hilo de la app terminó por un error sin atajar en la etapa '$nombre'"
            hilos=$((hilos + 1))
        fi
        # Que Python termine es un error, salvo donde termina a propósito: sin
        # vincular; y donde la prueba mata o detiene el servicio.
        terminado="La pantalla de Fiscalberry no pudo abrir|Python for android ended"
        case "$nombre" in sin-vincular|segundo-plano|colgado|conexion) terminado="La pantalla de Fiscalberry no pudo abrir" ;; esac
        if grep -qE "$terminado" "$archivo"; then
            grep -B30 -E "$terminado" "$archivo" | grep python | tail -45
            falla "Python terminó con error en la etapa '$nombre'"
        fi
        # La pantalla y el servicio son dos procesos de la misma app. Ninguno
        # puede dejar afuera al otro con el candado de "una sola instancia" de
        # la PC: el servicio no imprimiría con la app abierta, o la app no
        # abriría con el servicio corriendo.
        if con -F "Ya hay otro Fiscalberry corriendo" < "$archivo"; then
            grep -F "Ya hay otro Fiscalberry corriendo" "$archivo" | head -n 3 | cut -c1-240 | sed 's/^/    /'
            falla "en la etapa '$nombre' un proceso de la app dejó afuera al otro (candado de instancia única)"
        fi
        # El servicio reintenta solo cuando sus tareas se caen; que haya pasado
        # no es una falla, pero conviene verlo.
        reinicios="$(grep -c "Los servicios se detuvieron" "$archivo" || true)"
        if [ "${reinicios:-0}" -gt 0 ]; then
            echo "  aviso: en '$nombre' el servicio reinició sus tareas $reinicios vez/veces:"
            grep "Los servicios se detuvieron" "$archivo" | tail -n 3 | cut -c1-240 | sed 's/^/    /'
        fi
        trazas="$(grep -c "Traceback (most recent call last)" "$archivo" || true)"
        if [ "${trazas:-0}" -gt 0 ]; then
            echo "  aviso: $trazas traza/s de Python en '$nombre' (ver $archivo):"
            grep -A12 "Traceback (most recent call last)" "$archivo" | head -40 | sed 's/^/    /'
        fi
    done
    # Lo que logcat haya perdido (al reiniciar el equipo se pierde el arranque
    # del servicio) queda en el log de la app.
    if [ "$hilos" -eq 0 ] && hilos_caidos "$SALIDA/fiscalberry.log" > "$SALIDA/.hilos"; then
        head -n 5 "$SALIDA/.hilos" | cut -c1-300 | sed 's/^/    /'
        falla "un hilo de la app terminó por un error sin atajar (está en el log de la app)"
    fi
    [ "$FALLAS" -eq 0 ] && bien "sin excepciones fatales ni hilos caídos"

    echo
    if [ "$FALLAS" -eq 0 ]; then
        echo "RESULTADO: todo bien en Android API ${API:-?}"
        exit 0
    fi
    echo "RESULTADO: $FALLAS falla/s en Android API ${API:-?}"
    echo "--- últimas líneas del log de la app ---"
    tail -n 80 "$SALIDA/fiscalberry.log" 2>/dev/null || true
    for nombre in $etapas; do
        resumen_de "$nombre"
    done
    exit 1
}

# probar_las_conexiones [opciones de probar_conexion_en_emulador.py]
probar_las_conexiones() {
    etapa "Conexiones: Socket.IO, MQTT e impresión contra servidores de prueba"
    # Lo único que le importa al local: que el servicio esté conectado e imprima,
    # y que vuelva solo de cada falla. Acá la red del emulador vuelve; la app se
    # apunta a servidores de prueba levantados en esta máquina.
    if [ "${SIN_CONEXION:-0}" = "1" ]; then
        echo "  aviso: SIN_CONEXION=1, no se prueban las conexiones"
    elif [ -z "$CONFIG" ]; then
        falla "sin config.ini no se puede apuntar la app a los servidores de prueba"
    else
        adb logcat -c || true
        if "$PYTHON" "$AQUI/probar_conexion_en_emulador.py" --config "$CONFIG" --salida "$SALIDA/conexion" "$@"; then
            bien "las conexiones de la app pasaron todas las pruebas"
        else
            falla "la prueba de las conexiones no pasó (el detalle está arriba)"
        fi
        responde || falla "el emulador dejó de responder durante la prueba de las conexiones"
        desbloquear
        captura conexion
        guardar_logcat conexion
        sistema_estable conexion
    fi
}

# ---------------------------------------------------------------------------
paso "Equipo"
LIMITE_ADB=300 adb wait-for-device
esperar 180 arranque_completo || falla "el emulador no terminó de arrancar"
API="$(adb shell getprop ro.build.version.sdk | tr -d '\r')"
echo "  Android $(adb shell getprop ro.build.version.release | tr -d '\r') (API $API), $(adb shell getprop ro.product.cpu.abi | tr -d '\r')"
adb root >/dev/null 2>&1 || true
sleep 3
LIMITE_ADB=300 adb wait-for-device
agrandar_logcat
# La pantalla no se apaga sola: apagada, la app queda en pausa y las capturas
# salen negras.
adb shell svc power stayon true >/dev/null 2>&1 || true
desbloquear
anotar_sistema

# Sin red: ver el comentario de arriba. Si no se puede cortar, no se instala la
# app: registraría equipos de prueba en el servidor. Y cortarla no alcanza,
# porque puede volver sola al reiniciar el equipo: tampoco se instala si, con la
# red todavía prendida, el emulador resuelve nombres de Internet.
if levantar_sonda; then
    if esperar 60 llega_al_anfitrion; then
        SONDA_SIRVE=1
    else
        echo "  aviso: con la red prendida, las conexiones TCP del emulador no llegan a esta máquina"
    fi
else
    echo "  aviso: no se pudo levantar la sonda de red (¿falta $PYTHON?)"
fi
if ! seguro_que_no_resuelve; then
    echo "  \`ping example.com\` dijo: ${PING:-(nada)}"
    falla "no es seguro que el emulador no llegue a Internet: no se instala la app. Hay que arrancarlo con -dns-server $DIRECCION_QUE_NO_CONTESTA"
    echo
    echo "RESULTADO: $FALLAS falla/s en Android API $API"
    exit 1
fi
if cortar_la_red; then
    if [ "$SONDA_SIRVE" -eq 1 ]; then
        bien "el emulador quedó sin red (no resuelve nombres y sus conexiones TCP no llegan a esta máquina)"
    else
        bien "el emulador no resuelve nombres de Internet"
        echo "  aviso: sin una sonda que ande, no se sabe si sus conexiones TCP salen"
    fi
else
    adb shell 'dumpsys connectivity 2>/dev/null | grep -m1 -i "Active default network"; ip -o -4 addr show 2>/dev/null | grep -v " lo "' 2>/dev/null | sed 's/^/    /'
    falla "no se pudo dejar el emulador sin red: no se instala la app"
    echo
    echo "RESULTADO: $FALLAS falla/s en Android API $API"
    exit 1
fi

# ---------------------------------------------------------------------------
etapa "Instalación"
if instalar; then
    bien "el APK instala en Android API $API"
else
    falla "el APK no instala en Android API $API"
    exit 1
fi
# Toda la corrida va sin "sin restricciones de batería": la app tiene que andar
# sin que nadie toque un ajuste. Desde Android 12 es además la situación en la que
# menos se le permite a una app en segundo plano.
adb shell dumpsys deviceidle whitelist "-$PKG" >/dev/null 2>&1 || true
if adb shell dumpsys deviceidle whitelist 2>/dev/null | con -F ",$PKG,"; then
    falla "la app quedó con \"sin restricciones de batería\": la corrida no probaría lo que tiene que probar"
fi

# ---------------------------------------------------------------------------
etapa "La pantalla arranca"
adb logcat -c || true
adb shell am start -W -n "$PKG/org.kivy.android.PythonActivity" 2>&1 | sed 's/^/  /'

# La primera vez desempaqueta el código Python: en un emulador sin aceleración
# gráfica puede tardar más de un minuto, y más si traduce de ARM.
PANTALLA_ABRIO=0
la_pantalla_abre 400 pantalla && PANTALLA_ABRIO=1
guardar_logcat pantalla
sistema_estable pantalla

# El config.ini lo crea la pantalla al arrancar; al lado está el log de la app.
# Hay más de un config.ini: Kivy guarda el suyo en files/app/.kivy. El de
# Fiscalberry es el de la carpeta "Fiscalberry".
CONFIG="$(adb shell "find /data/data/$PKG -name config.ini 2>/dev/null" | tr -d '\r' | grep '/Fiscalberry/config.ini$' | sort | sed -n 1p)"
if [ -n "$CONFIG" ]; then
    LOG_DE_LA_APP="$(dirname "$CONFIG")/logs/fiscalberry.log"
    bien "configuración de la app en $CONFIG"
else
    falla "la app no creó su config.ini (¿la pantalla llegó a arrancar?)"
fi

# ---------------------------------------------------------------------------
etapa "Con la pantalla fija en horizontal, la app la ocupa entera"
if [ "$PANTALLA_ABRIO" -ne 1 ]; then
    # Ya está anotada la falla de arriba: repetirla acá no agrega nada.
    echo "  aviso: la pantalla no abrió en la etapa anterior: no se prueba"
elif [ "${API:-0}" -lt 29 ]; then
    echo "  aviso: Android API $API no deja fijar la pantalla desde adb: no se prueba"
else
    pantalla_fija_en_horizontal
fi

# ---------------------------------------------------------------------------
if [ "$VARIANTE" = play ]; then
etapa "Sin vincular, una actualización no deja el servicio corriendo"
adb logcat -c || true
NO_QUEDA_CORRIENDO="El servicio no queda corriendo"
antes="$(veces "$NO_QUEDA_CORRIENDO")"
# Reinstalar encima es, para Android, una actualización: mata la app y avisa
# MY_PACKAGE_REPLACED. No se vuelve a abrir la pantalla.
instalar || falla "no se pudo reinstalar el APK"
if esperar 300 aparece "$NO_QUEDA_CORRIENDO" "$antes"; then
    bien "el sistema inició el servicio y el servicio vio que el equipo no está vinculado"
else
    en_logcat "iniciado por android.intent.action.MY_PACKAGE_REPLACED" \
        || echo "  aviso: BootReceiver no registró el aviso de actualización"
    falla "tras la actualización el servicio no arrancó (o no informó '$NO_QUEDA_CORRIENDO')"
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
sistema_estable sin-vincular
fi

# ---------------------------------------------------------------------------
etapa "Vinculación simulada"
# Un tenant de mentira: alcanza para que la app se considere vinculada. Y otro
# servidor: vinculada, la app se registra apenas arranca, y con el reinicio que
# viene la red puede volver. El servicio queda reintentando. Se escribe sobre el
# mismo archivo, que así conserva dueño, permisos y etiqueta.
SERVIDOR_DE_MENTIRA="http://$DIRECCION_QUE_NO_CONTESTA"
leer_config() { adb shell "cat '$CONFIG'" 2>/dev/null | tr -d '\r'; }
if [ -z "$CONFIG" ]; then
    falla "sin config.ini no se puede simular la vinculación"
    terminar
fi
# La app cerrada: abierta podría volver a escribir su config.ini encima.
[ "$VARIANTE" = github ] && adb shell am force-stop "$PKG" >/dev/null 2>&1
original="$(leer_config)"
if con -F "[Paxaprinter]" <<< "$original"; then
    falla "el equipo recién instalado ya tiene una sección [Paxaprinter] en $CONFIG"
fi
{
    sed -E "s|^[[:space:]]*sio_host[[:space:]]*[=:].*|sio_host = $SERVIDOR_DE_MENTIRA|" <<< "$original"
    printf '\n[Paxaprinter]\ntenant = emulador-ci\n'
} | adb shell "cat > '$CONFIG'"
escrito="$(leer_config)"
if con -xF "tenant = emulador-ci" <<< "$escrito" && con -xF "sio_host = $SERVIDOR_DE_MENTIRA" <<< "$escrito"; then
    bien "equipo vinculado a un tenant de prueba y apuntado a una dirección que no contesta"
else
    falla "no se pudo escribir la vinculación de prueba en $CONFIG"
    terminar
fi

ARRANQUE="Comercio adoptado. Iniciando servicios"
servicio_arranco_vinculado() {
    proceso_vivo "$PROCESO_SERVICIO" && aparece "$ARRANQUE" "$antes"
}

# ---------------------------------------------------------------------------
if [ "$VARIANTE" = github ]; then
    etapa "Vinculado: al abrir la app arrancan la pantalla y el servicio"
    antes="$(veces "$ARRANQUE")"
    adb logcat -c || true
    adb shell am start -n "$PKG/org.kivy.android.PythonActivity" >/dev/null 2>&1
    la_pantalla_abre 300 vinculado
    if esperar 180 servicio_arranco_vinculado; then
        bien "el servicio de impresión arrancó"
    else
        falla "con el equipo vinculado el servicio de impresión no arrancó"
    fi
    guardar_logcat vinculado
    sistema_estable vinculado

    etapa "Vinculado: la pantalla vuelve a abrir con el servicio ya corriendo"
    # Lo de todos los días: el servicio sigue y alguien vuelve a abrir la app.
    PID_PANTALLA="$(pid_de "$PROCESO_UI")"
    [ -n "$PID_PANTALLA" ] && adb shell kill -9 "$PID_PANTALLA" >/dev/null 2>&1
    sleep 5
    adb logcat -c || true
    proceso_vivo "$PROCESO_SERVICIO" || falla "al cerrarse la pantalla el servicio dejó de correr"
    adb shell am start -n "$PKG/org.kivy.android.PythonActivity" >/dev/null 2>&1
    la_pantalla_abre 300 con-servicio
    proceso_vivo "$PROCESO_SERVICIO" || falla "el servicio se cayó al volver a abrir la pantalla"
    guardar_logcat con-servicio
    sistema_estable con-servicio

    probar_las_conexiones --solo-lo-basico
    terminar
fi

# ---------------------------------------------------------------------------
etapa "Vinculado: después de reiniciar el equipo el servicio arranca solo"
antes="$(veces "$ARRANQUE")"
adb reboot
sleep 15
LIMITE_ADB=300 adb wait-for-device
if ! esperar 300 arranque_completo; then
    falla "el emulador no volvió del reinicio"
else
    adb root >/dev/null 2>&1 || true
    sleep 3
    LIMITE_ADB=300 adb wait-for-device
    agrandar_logcat
    desbloquear
    anotar_sistema
    if ! seguro_que_no_resuelve; then
        falla "después del reinicio no es seguro que el emulador no llegue a Internet (\`ping example.com\` dijo: ${PING:-nada}): no se sigue"
        terminar
    fi
    if llega_al_anfitrion; then
        echo "  aviso: con el reinicio el emulador volvió a tener red (sus conexiones TCP salen): se la corta de nuevo"
        # No es una falla: sin nombres la app no llega a ningún servidor, que es
        # lo que estas etapas necesitan. En el emulador de Android 7 no hay caso.
        cortar_la_red || echo "  aviso: no se pudo; el emulador sigue sin resolver nombres y la prueba sigue"
    fi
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
sistema_estable reinicio

# ---------------------------------------------------------------------------
etapa "Vinculado: después de una actualización el servicio vuelve solo"
adb logcat -c || true
antes="$(veces "$ARRANQUE")"
instalar || falla "no se pudo reinstalar el APK"
if esperar 300 servicio_arranco_vinculado; then
    bien "el servicio de impresión volvió solo tras la actualización"
else
    falla "tras la actualización el servicio de impresión no volvió solo"
fi
sleep 20
proceso_vivo "$PROCESO_SERVICIO" || falla "el servicio se cayó después de arrancar (actualización)"
guardar_logcat actualizacion
sistema_estable actualizacion

# ---------------------------------------------------------------------------
etapa "Vinculado: el servicio muere con la app hace rato en segundo plano"
# El servicio es "sticky": si su proceso muere, Android lo vuelve a levantar por
# su cuenta, y desde Android 12 ese reinicio no cuenta como un arranque en
# segundo plano. Lo inició la actualización, no una pantalla. Se espera más de un
# minuto porque recién salida de la pantalla la app tiene unos segundos de gracia,
# y se lo mata más de una vez porque lo que se mata después es ya un reinicio.
adb shell input keyevent KEYCODE_HOME >/dev/null 2>&1 || true
sleep 5
adb shell input keyevent KEYCODE_SLEEP >/dev/null 2>&1 || true
sleep 70
no_dormirse
adb logcat -c || true
en_primer_plano() {
    adb shell dumpsys activity services "$PKG" 2>/dev/null | con "isForeground=true"
}
SONO_LA_ALARMA="FiscalberryDespertador: El servicio de impresión dejó de correr"
veces_que_sono() { adb logcat -d 2>/dev/null | sed 's/FiscalberryDespertador *:/FiscalberryDespertador:/' | grep -cF -- "$SONO_LA_ALARMA"; }
# Python arrancó de nuevo: se mira el archivo, que cuenta. En logcat la línea de
# la muerte anterior sigue estando.
volvio() {
    proceso_vivo "$PROCESO_SERVICIO" && [ "$(veces "$ARRANQUE")" -gt "$antes" ]
}
for muerte in 1 2 3; do
    antes="$(veces "$ARRANQUE")"
    sonaron="$(veces_que_sono)"
    PID_SERVICIO="$(pid_de "$PROCESO_SERVICIO")"
    if [ -z "$PID_SERVICIO" ]; then
        falla "el servicio no estaba corriendo antes de matarlo (vez $muerte)"
        break
    fi
    desde=$SECONDS
    adb shell kill -9 "$PID_SERVICIO" >/dev/null 2>&1 || true
    if esperar 120 volvio && esperar 20 en_primer_plano; then
        tardo=$((SECONDS - desde))
        como="sin la alarma"
        [ "$(veces_que_sono)" -gt "$sonaron" ] && como="con la alarma"
        bien "Android volvió a levantar el servicio en primer plano (vez $muerte, $tardo s, $como)"
    else
        falla "el servicio murió en segundo plano y no volvió a primer plano (vez $muerte)"
        break
    fi
    sleep 10
done
proceso_vivo "$PROCESO_SERVICIO" || falla "el servicio se cayó después de la última vez que volvió"

# Con el emulador siempre despierto el servicio vuelve sin ayuda de la alarma. Se
# la prueba aparte: con el proceso detenido (no muerto) nadie la pospone y tiene
# que sonar.
PID_SERVICIO="$(pid_de "$PROCESO_SERVICIO")"
sonaron="$(veces_que_sono)"
sono_otra_vez() { [ "$(veces_que_sono)" -gt "$sonaron" ]; }
if [ -n "$PID_SERVICIO" ] && adb shell kill -STOP "$PID_SERVICIO" >/dev/null 2>&1; then
    desde=$SECONDS
    if esperar 400 sono_otra_vez; then
        bien "si nadie la pospone, la alarma que cuida al servicio suena ($((SECONDS - desde)) s)"
    else
        falla "nadie pospuso la alarma que cuida al servicio y no sonó"
    fi
    adb shell kill -CONT "$PID_SERVICIO" >/dev/null 2>&1 || true
else
    falla "no se pudo detener el proceso del servicio para probar la alarma que lo cuida"
fi
guardar_logcat segundo-plano
if grep -A3 "FATAL EXCEPTION" "$SALIDA/logcat-segundo-plano.txt" | con "$PKG"; then
    falla "al reiniciarse en segundo plano el servicio se cerró con error"
else
    bien "la app no se cerró con error al reiniciarse el servicio en segundo plano"
fi
resumen_de segundo-plano
sistema_estable segundo-plano

# ---------------------------------------------------------------------------
etapa "Vinculado: el servicio se cuelga y se reinicia solo"
# Colgado, no muerto: el proceso sigue y Android no se entera. Se lo cuelga de
# verdad: donde el bucle del servicio busca un pedido de la pantalla encuentra un
# caño que nadie escribe, y abrirlo no termina nunca. A los cinco minutos sin
# avanzar, Autocontrol.java termina el proceso y Android lo levanta de nuevo.
adb logcat -c || true
PEDIDO="$(dirname "$CONFIG")/service_request.json"
antes="$(veces "$ARRANQUE")"
PID_SERVICIO="$(pid_de "$PROCESO_SERVICIO")"
# Que siga estando system_server dice que adb contestó: sin eso, un comando que
# falla parecería el proceso muerto.
es_otro_proceso() { [ "$(pid_de "$PROCESO_SERVICIO")" != "$PID_SERVICIO" ] && proceso_vivo system_server; }
if [ -z "$PID_SERVICIO" ]; then
    falla "el servicio no estaba corriendo antes de colgarlo"
elif ! colgar="$(adb shell "rm -f '$PEDIDO'; mknod '$PEDIDO' p && chmod 666 '$PEDIDO'" 2>&1)" || [ -n "$colgar" ]; then
    falla "no se pudo colgar el servicio: $colgar"
else
    desde=$SECONDS
    if esperar 420 es_otro_proceso; then
        tardo=$((SECONDS - desde))
        adb shell "rm -f '$PEDIDO'" >/dev/null 2>&1 || true
        if [ "$tardo" -lt 240 ]; then
            falla "el proceso del servicio terminó a los $tardo s de colgarse: no fue el autocontrol"
        elif esperar 120 volvio && esperar 20 en_primer_plano; then
            bien "el servicio colgado se terminó a los $tardo s y Android lo levantó en primer plano"
        else
            falla "el servicio colgado se terminó y no volvió a primer plano"
        fi
        # En qué estaba cada hilo tiene que llegar al log, que es lo que ve soporte.
        if [ "$(veces "estaba colgado")" -gt 0 ] && [ "$(veces "in atender_pedido")" -gt 0 ]; then
            bien "en el log de la app quedó dónde se colgó"
        else
            falla "en el log de la app no quedó dónde se colgó"
        fi
    else
        falla "el servicio quedó colgado y nadie lo reinició"
    fi
fi
adb shell "rm -f '$PEDIDO'" >/dev/null 2>&1 || true
guardar_logcat colgado
resumen_de colgado
sistema_estable colgado
desbloquear

# ---------------------------------------------------------------------------
etapa "Actualización con código nuevo, abriendo la app enseguida"
# Reinstalar el mismo APK no cambia la versión del código empaquetado: hasta acá
# nadie volvió a desempaquetarlo. Sin la marca de versión, la app cree que lo que
# hay en disco es de una versión anterior y hace lo que hace en una actualización
# de verdad: borrar todo el código y extraerlo de nuevo. Y se abre la pantalla
# sin esperar, como quien toca "Abrir" en Google Play: la pantalla y el servicio
# quieren desempaquetar al mismo tiempo (android_src/.../Desempaquetado.java).
MARCA="/data/data/$PKG/files/app/private.version"
if adb shell "[ -f '$MARCA' ] && rm -f '$MARCA' && echo borrada" 2>/dev/null | con borrada; then
    adb logcat -c || true
    # Solo lo del desempaquetado, directo a un archivo: python-for-android
    # registra una línea por cada archivo extraído y son miles.
    "$ADB" logcat -s pythonutil:V FiscalberryUnpack:V > "$SALIDA/desempaquetado.txt" 2>/dev/null &
    SEGUIDOR=$!
    antes="$(veces "$ARRANQUE")"
    instalar || falla "no se pudo reinstalar el APK"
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
    sistema_estable abrir-al-actualizar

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

# ---------------------------------------------------------------------------
MINUTOS_ABIERTA=5
etapa "$MINUTOS_ABIERTA minutos con la app abierta y sin red"
# Una tablet de comandas tiene la app abierta todo el día. Acá, sin red: la
# pantalla y el servicio se pasan los minutos reintentando la conexión, que es
# donde se pierden hilos y archivos abiertos si algo no se cierra.
#
# Antes, lo de todos los días: el servicio ya está corriendo (arranca solo al
# prender el equipo) y alguien abre la app. Se cierra la pantalla (solo su
# proceso) y se vuelve a abrir: tiene que abrir con el servicio andando.
PID_PANTALLA="$(pid_de "$PROCESO_UI")"
[ -n "$PID_PANTALLA" ] && adb shell kill -9 "$PID_PANTALLA" >/dev/null 2>&1
sleep 5
adb logcat -c || true
if proceso_vivo "$PROCESO_SERVICIO"; then
    adb shell am start -n "$PKG/org.kivy.android.PythonActivity" >/dev/null 2>&1
    if esperar 240 en_logcat "Start application main loop" && sleep 10 && proceso_vivo "$PROCESO_UI"; then
        bien "la pantalla abre con el servicio ya corriendo"
    else
        falla "con el servicio ya corriendo, la pantalla no abrió"
    fi
else
    falla "el servicio no estaba corriendo al empezar la etapa"
    adb shell am start -n "$PKG/org.kivy.android.PythonActivity" >/dev/null 2>&1
fi
sleep 30
medir() { echo "  $1: pantalla $(recursos "$PROCESO_UI") | servicio $(recursos "$PROCESO_SERVICIO")   (memoria kB, hilos, archivos abiertos)"; }
medir "al empezar"
al_empezar_ui="$(recursos "$PROCESO_UI")"
al_empezar_servicio="$(recursos "$PROCESO_SERVICIO")"
sigue=1
for minuto in $(seq 1 "$MINUTOS_ABIERTA"); do
    sleep 60
    responde || { falla "el emulador dejó de responder con la app abierta (minuto $minuto)"; sigue=0; break; }
    proceso_vivo "$PROCESO_UI" || { falla "la pantalla se cayó con la app abierta (minuto $minuto)"; sigue=0; break; }
    proceso_vivo "$PROCESO_SERVICIO" || { falla "el servicio se cayó con la app abierta (minuto $minuto)"; sigue=0; break; }
    medir "minuto $minuto"
done
if [ "$sigue" -eq 1 ]; then
    bien "la pantalla y el servicio siguen vivos después de $MINUTOS_ABIERTA minutos"
    # crecio <antes> <después> <campo> <margen>: ¿creció más que el margen?
    crecio() {
        local antes despues
        antes="$(echo "$1" | awk -v c="$3" '{ print $c }')"
        despues="$(echo "$2" | awk -v c="$3" '{ print $c }')"
        case "$antes$despues" in *-*|"") return 1 ;; esac
        [ "$((despues - antes))" -gt "$4" ]
    }
    al_terminar_ui="$(recursos "$PROCESO_UI")"
    al_terminar_servicio="$(recursos "$PROCESO_SERVICIO")"
    for par in "pantalla|$al_empezar_ui|$al_terminar_ui" "servicio|$al_empezar_servicio|$al_terminar_servicio"; do
        IFS='|' read -r cual antes despues <<< "$par"
        if crecio "$antes" "$despues" 2 15 || crecio "$antes" "$despues" 3 40; then
            echo "  aviso: en $cual crecieron los hilos o los archivos abiertos ($antes -> $despues)"
        else
            bien "en $cual no crecen los hilos ni los archivos abiertos ($antes -> $despues)"
        fi
    done
fi
captura abierta
guardar_logcat abierta
if grep -F FiscalberryDespertador "$SALIDA/logcat-abierta.txt" | con -F "dejó de correr"; then
    falla "la alarma que cuida al servicio sonó con el servicio vivo"
else
    bien "con el servicio vivo la alarma que lo cuida no suena"
fi
sistema_estable abierta

probar_las_conexiones

terminar
