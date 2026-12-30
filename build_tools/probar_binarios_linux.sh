#!/usr/bin/env bash
# Prueba de arranque de los binarios de Linux que se van a publicar.
#
#   build_tools/probar_binarios_linux.sh <carpeta con los .tar.gz> <versión>
#
# La corre build-release.yml antes de publicar. Se prueban los .tar.gz, que es lo
# que se baja la gente, y no la carpeta de la que salieron:
#
#   1. los dos pasan --selftest (importan todo lo que usan y dicen la versión);
#   2. la interfaz gráfica abre su ventana y sigue viva;
#   3. la consola arranca sin errores de Python.
#
# Todo corre en un espacio de red vacío (`unshare -rn`): sin eso Fiscalberry
# registraría equipos de prueba en el servidor de PaxaPos.
set -uo pipefail

CARPETA="$(cd "${1:?uso: probar_binarios_linux.sh <carpeta> <versión>}" && pwd)"
VERSION="${2:?falta la versión}"
SEGUNDOS=40
FALLAS=0

TRABAJO="$(mktemp -d)"
trap 'rm -rf "$TRABAJO"' EXIT
# Las variables con las que se compila callan a Kivy, y acá se lee lo que dice.
unset KIVY_NO_CONSOLELOG
export KIVY_NO_ARGS=1

bien()  { echo "  OK    $*"; }
falla() { echo "  FALLA $*"; echo "::error::$*"; FALLAS=$((FALLAS + 1)); }

sin_red() { unshare -rn "$@"; }
CON_PANTALLA=(xvfb-run -a -s "-screen 0 1280x800x24")

sin_red true || { echo "::error::No se puede correr sin red (unshare -rn): no se prueba nada"; exit 1; }

for cual in gui cli; do
    tar -xzf "$CARPETA/fiscalberry-linux-$cual.tar.gz" -C "$TRABAJO" || exit 1
    binario="$TRABAJO/fiscalberry-$cual/fiscalberry-$cual"
    export HOME="$TRABAJO/home-$cual"
    mkdir -p "$HOME"

    echo "=== $cual: selftest ==="
    reporte="$TRABAJO/selftest-$cual.txt"
    sin_red "${CON_PANTALLA[@]}" timeout -k 5 120 \
        "$binario" --selftest --report "$reporte" > "$TRABAJO/salida.txt" 2>&1
    if grep -qxF "FISCALBERRY_SELFTEST_OK $VERSION" "$reporte" 2>/dev/null; then
        bien "$cual pasa el selftest y dice ser $VERSION"
    else
        tail -n 40 "$TRABAJO/salida.txt"; cat "$reporte" 2>/dev/null
        falla "$cual no pasa el selftest (se esperaba la versión $VERSION)"
    fi

    echo "=== $cual: arranca ==="
    # SIGKILL a propósito: 137 quiere decir que seguía vivo cuando se lo cortó.
    if [ "$cual" = gui ]; then
        sin_red "${CON_PANTALLA[@]}" timeout -s KILL "$SEGUNDOS" \
            "$binario" > "$TRABAJO/salida.txt" 2>&1
        codigo=$?
        if [ "$codigo" -eq 137 ] && grep -q "Start application main loop" "$TRABAJO/salida.txt"; then
            bien "la ventana abrió y seguía viva a los $SEGUNDOS s"
        else
            tail -n 60 "$TRABAJO/salida.txt"
            falla "la interfaz gráfica no abrió su ventana, o se cerró sola (código $codigo)"
        fi
    else
        # Sin vincular y sin red, la consola termina sola: no puede registrarse.
        sin_red timeout -s KILL "$SEGUNDOS" "$binario" > "$TRABAJO/salida.txt" 2>&1
        if grep -q "Iniciando Fiscalberry Server" "$TRABAJO/salida.txt" \
                && ! grep -q "Traceback (most recent call last)" "$TRABAJO/salida.txt"; then
            bien "la consola arranca"
        else
            tail -n 60 "$TRABAJO/salida.txt"
            falla "la consola no arranca"
        fi
    fi
done

[ "$FALLAS" -eq 0 ] || { echo "RESULTADO: $FALLAS falla/s en los binarios de Linux"; exit 1; }
echo "RESULTADO: los binarios de Linux arrancan"
