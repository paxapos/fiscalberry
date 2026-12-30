#!/usr/bin/env bash
# TEMPORAL
APK=$1; ABI=$2; PKG=com.paxapos.fiscalberry
adb root; sleep 3; adb wait-for-device; adb logcat -G 16M
echo "abilist: $(adb shell getprop ro.product.cpu.abilist)"
case "$(adb shell 'ping -c 1 -W 3 example.com 2>&1')" in *ping:*example.com*) ;; *) echo "resuelve nombres"; exit 1;; esac
adb install -r -g --abi "$ABI" "$APK"
probar() {
  echo "######## $1"; adb shell am force-stop $PKG; adb logcat -c; adb shell am start -n $PKG/org.kivy.android.PythonActivity
  for i in $(seq 30); do sleep 5; adb logcat -d | grep -qE "main loop|Fatal signal|Python for android ended" && break; done; sleep 8
  adb logcat -d > /tmp/l.txt
  grep -E " (python|libc) *: " /tmp/l.txt | grep -vE "avc|Checking|DEBUG" | tail -15 | cut -c1-260
  echo "--- tombstone"; grep -E " DEBUG *: " /tmp/l.txt | grep -vE "avc" | head -60 | cut -c1-200
  echo "--- crash.log"; adb shell "cat \$(find /data/data/$PKG -name crash.log)" | tail -45
  grep -q "main loop" /tmp/l.txt && echo "RESULTADO $1: ABRE" || echo "RESULTADO $1: NO ABRE"
}
probar "$(basename $APK) $ABI normal"
adb shell "setprop wrap.$PKG 'OPENSSL_armcap=0'"
probar "$(basename $APK) $ABI armcap=0"
