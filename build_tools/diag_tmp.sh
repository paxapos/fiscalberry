#!/usr/bin/env bash
# TEMPORAL: ¿instalar sin streaming destraba la instalación colgada en Android 7?
adb root; sleep 3; adb wait-for-device
probar() { local s=$(date +%s) c; timeout 60 adb install -r -g "${@:2}" > /tmp/i.txt 2>&1; c=$?; echo "RESULTADO $1 codigo=$c segundos=$(( $(date +%s)-s )) $(tail -1 /tmp/i.txt)"; return $c; }
probar comun "$1" && exit 0
probar comun-otra-vez "$1"
probar sin-streaming --no-streaming "$1"
probar comun-al-final "$1"
exit 0
