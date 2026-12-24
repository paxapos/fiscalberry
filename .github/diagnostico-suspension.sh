#!/usr/bin/env bash
# Temporal: ¿el emulador, sin Fiscalberry, vuelve de dormirse?
CASO="$1"
sh_() { timeout 15 adb shell "$@" 2>&1 | tr -d '\r'; }
vive() { [ "$(sh_ echo hola)" = "hola" ]; }
hora() { date +%T; }
adb root; sleep 5; adb wait-for-device
echo "## $CASO"; sh_ cat /proc/version
for f in /sys/power/state /sys/power/autosleep /sys/power/wake_lock /sys/power/mem_sleep /sys/class/rtc/rtc0/name; do echo "$f: $(sh_ cat $f)"; done
sh_ pm list packages | grep -i fiscalberry && exit 1
sh_ svc power stayon true
sleep 60   # que el arranque termine
vive && echo "$(hora) responde antes de apagar la pantalla"
case "$CASO" in
  candado) sh_ 'echo diagnostico > /sys/power/wake_lock'; echo "candado: $(sh_ cat /sys/power/wake_lock)" ;;
  alarma)  sh_ 'echo 0 > /sys/class/rtc/rtc0/wakealarm; echo +120 > /sys/class/rtc/rtc0/wakealarm; cat /sys/class/rtc/rtc0/wakealarm /sys/class/rtc/rtc0/since_epoch' ;;
esac
sh_ dumpsys power | grep -A12 "Wake Locks: size"
sh_ input keyevent KEYCODE_HOME; sleep 3
sh_ input keyevent KEYCODE_SLEEP
apagado=$SECONDS; echo "$(hora) pantalla apagada"
muertas=0
while [ $((SECONDS - apagado)) -lt 420 ]; do
  sleep 10
  if vive; then echo "$(hora) +$((SECONDS - apagado)) s responde"; else echo "$(hora) +$((SECONDS - apagado)) s NO responde"; muertas=$((muertas + 1)); fi
done
echo "sin responder: $muertas veces"
timeout 20 adb emu event send EV_KEY:KEY_POWER:1 EV_KEY:KEY_POWER:0; sleep 10
vive && echo "tras el botón: responde" || echo "tras el botón: NO responde"
timeout 20 adb emu avd status; adb devices
sh_ dumpsys batterystats | grep -m1 "Total run time"
sh_ dmesg | grep -iE "suspend|PM:|resume|wakeup" | tail -40
exit 0
