#!/usr/bin/env bash
# TEMPORAL: por qué se cuelga la instalación en Android 7
APK=$1; adb root; sleep 3; adb wait-for-device; adb logcat -G 16M
[ "$2" = calmo ] && sleep 90
echo "carga: $(adb shell cat /proc/loadavg)"; adb shell df /data | tail -1
S0=$(date +%s); timeout 200 adb install -r -g "$APK" > /tmp/i.txt 2>&1 & P=$!
for i in $(seq 40); do sleep 5; kill -0 $P 2>/dev/null || break; done
wait $P; C=$?; tail -2 /tmp/i.txt; echo "RESULTADO codigo=$C segundos=$(( $(date +%s)-S0 ))"
[ $C = 0 ] && exit 0
echo "carga: $(adb shell cat /proc/loadavg)"; adb shell "ps -t" | grep -E ' D |installd|dex2oat|PackageManager|pm$' | head -30
echo "--- top"; timeout 20 adb shell top -n 1 -m 12 | head -20
echo "--- logcat"; adb logcat -d | grep -iE 'PackageManager|PackageInstaller|installd|dex2oat|Watchdog|ANR|StorageManager|vold|DefContainer|am_|system_server|Slow|Fatal' | tail -70 | cut -c1-220
echo "--- system_server"; SP=$(adb shell pidof system_server | tr -d '\r'); adb shell kill -3 $SP; sleep 6
adb shell cat /data/anr/traces.txt | grep -A14 -E '"(PackageManager|main|PackageInstaller|android.fg|Binder.*)" ' | cut -c1-170 | head -130
exit 1
