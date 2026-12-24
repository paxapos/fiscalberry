# Temporal. Corre adentro del emulador y escribe en el registro del kernel, que
# se lee desde afuera sin adb (adb despertaría al equipo, o no vuelve).
LOG="$1"; ARRANQUE="Comercio adoptado. Iniciando servicios"
d() { echo "<2>FB $*" > /dev/kmsg; echo "FB $*" >> /data/local/tmp/fb.txt; }
ahora() { read a b < /proc/uptime; echo ${a%.*}; }
pid() { p=$(grep -l "service_fiscalberryservic[e]" /proc/[0-9]*/cmdline 2>/dev/null | head -n 1); p=${p#/proc/}; echo ${p%/cmdline}; }
veces() { grep -cF "$ARRANQUE" "$LOG"; }
soltar() { grep -q emulator_wake_lock /sys/power/wake_lock && echo emulator_wake_lock > /sys/power/wake_unlock; }
d "INICIO autosleep=$(cat /sys/power/autosleep 2>/dev/null) candados=$(cat /sys/power/wake_lock)"
sleep 60
for muerte in 1 2; do
  # Reposo profundo: Android frena las alarmas comunes, que en la prueba
  # anterior despertaban al equipo cada minuto.
  dumpsys battery unplug
  dumpsys deviceidle enable all
  d "reposo: $(dumpsys deviceidle force-idle 2>&1 | tail -n 1)"
  d "antes: $(dumpsys deviceidle | grep -m1 mState=)"
  soltar
  antes=$(veces); viejo=$(pid); t0=$(ahora)
  d "MATAR vez=$muerte pid=$viejo arranques=$antes candados=$(cat /sys/power/wake_lock)"
  [ -z "$viejo" ] && { d "SIN SERVICIO"; break; }
  kill -9 $viejo
  pidvisto=
  while :; do
    t=$(( $(ahora) - t0 )); p=$(pid)
    [ -z "$pidvisto" ] && [ -n "$p" ] && [ "$p" != "$viejo" ] && { pidvisto=1; d "PROCESO vez=$muerte a_los=$t"; }
    [ "$(veces)" -gt "$antes" ] && { d "VOLVIO vez=$muerte a_los=$t"; break; }
    [ $t -gt 900 ] && { d "NO_VOLVIO vez=$muerte a_los=$t candados=$(cat /sys/power/wake_lock)"; break; }
    d "espera vez=$muerte t=$t candados=$(cat /sys/power/wake_lock)"
    sleep 2
  done
  d "$(dumpsys deviceidle | grep -m1 mState=)"
  # Lo que haga falta para que vuelva antes de la próxima.
  echo diagnostico > /sys/power/wake_lock
  sleep 60
  logcat -d 2>/dev/null | grep FiscalberryDespertador | tail -n 3 | while read -r l; do d "alarma: $l"; done
  echo diagnostico > /sys/power/wake_unlock
done
echo diagnostico > /sys/power/wake_lock
d "FIN"
