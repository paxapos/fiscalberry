#!/usr/bin/env bash
# Temporal: ¿vuelve el servicio con el equipo dormido de verdad?
P=com.paxapos.fiscalberry
s() { timeout 90 adb shell "$@" 2>&1 | tr -d '\r'; }
adb root; sleep 5; adb wait-for-device
s svc power stayon true; s svc wifi disable; s svc data disable
s input keyevent KEYCODE_WAKEUP; s input keyevent KEYCODE_MENU
# Sin nombres de Internet la app no puede registrar equipos en PaxaPos.
for i in 1 2 3; do s ping -c1 -W3 example.com | grep -qi "bytes from" && { echo "HAY INTERNET: no se sigue"; exit 1; }; sleep 2; done
for q in com.google.android.gms com.google.android.youtube com.google.android.apps.messaging com.google.android.googlequicksearchbox com.android.vending; do s pm disable-user --user 0 $q; done
adb install -r -g "$1"/*.apk
s am start -W -n $P/org.kivy.android.PythonActivity
for i in $(seq 60); do CONFIG="$(s "find /data/data/$P -name config.ini" | grep '/Fiscalberry/config.ini$' | head -1)"; [ -n "$CONFIG" ] && break; sleep 4; done
sleep 20
s cat "$CONFIG" > config.txt
{ sed -E 's|^[[:space:]]*sio_host[[:space:]]*[=:].*|sio_host = http://192.0.2.1|' config.txt; printf '\n[Paxaprinter]\ntenant = emulador-ci\n'; } | adb shell "cat > '$CONFIG'"
s cat "$CONFIG" | grep -E "sio_host|tenant"
LOG="$(dirname "$CONFIG")/logs/fiscalberry.log"
adb install -r -g "$1"/*.apk    # la actualización inicia el servicio
for i in $(seq 60); do [ "$(s "grep -cF 'Comercio adoptado. Iniciando servicios' '$LOG'")" -gt 0 ] 2>/dev/null && break; sleep 4; done
s "grep -F 'Comercio adoptado' '$LOG'"
sleep 20
s input keyevent KEYCODE_HOME; sleep 5; s input keyevent KEYCODE_SLEEP
adb push .github/diagnostico-equipo.sh /data/local/tmp/fb.sh
timeout 20 adb shell "nohup setsid sh /data/local/tmp/fb.sh '$LOG' >/dev/null 2>&1 </dev/null &"
date; echo "sin tocar adb desde acá"
sleep 1560
date; timeout 60 adb shell cat /data/local/tmp/fb.txt | grep -v espera
exit 0
