#!/usr/bin/env bash
# Firma un App Bundle (.aab) ya compilado y controla que la firma haya quedado.
#
#   CLAVE_DEL_KEYSTORE=... build_tools/firmar_app_bundle.sh <entrada.aab> \
#       <salida.aab> <keystore> <alias>
#
# El App Bundle se compila siempre SIN firmar; se firma aparte, y solo después
# de que el APK del mismo build pasó las pruebas en los emuladores
# (.github/workflows/android-play.yml). Así la clave de release nunca firma
# algo que no se probó.
#
# Un App Bundle se firma como un JAR (jarsigner), igual que lo hace Gradle. La
# clave del keystore y la de la clave son la misma, y llega por el entorno para
# que no quede en la línea de comandos ni en el log.

set -euo pipefail

ENTRADA="${1:?uso: firmar_app_bundle.sh <entrada.aab> <salida.aab> <keystore> <alias>}"
SALIDA="${2:?falta el archivo de salida}"
KEYSTORE="${3:?falta el keystore}"
ALIAS="${4:?falta el alias de la clave}"
: "${CLAVE_DEL_KEYSTORE:?falta la variable CLAVE_DEL_KEYSTORE}"

if jarsigner -verify "$ENTRADA" 2>/dev/null | grep -q "^jar verified"; then
    echo "El App Bundle de entrada ya está firmado: no se firma dos veces." >&2
    exit 1
fi

# Si algo falla no queda un archivo a medio firmar con el nombre del firmado.
trap 'rm -f "$SALIDA"' ERR
cp "$ENTRADA" "$SALIDA"
# jarsigner explica por la salida estándar por qué no pudo firmar.
if ! firma="$(jarsigner -keystore "$KEYSTORE" -storepass:env CLAVE_DEL_KEYSTORE \
    -keypass:env CLAVE_DEL_KEYSTORE -sigalg SHA256withRSA -digestalg SHA-256 \
    "$SALIDA" "$ALIAS" 2>&1)"; then
    echo "$firma" >&2
    echo "No se pudo firmar el App Bundle con la clave '$ALIAS'." >&2
    false
fi

verificacion="$(jarsigner -verify -keystore "$KEYSTORE" -storepass:env CLAVE_DEL_KEYSTORE \
    "$SALIDA" "$ALIAS" 2>&1 || true)"
if ! grep -q "^jar verified" <<< "$verificacion"; then
    echo "$verificacion" >&2
    echo "La firma del App Bundle no verifica." >&2
    false
fi
trap - ERR
echo "App Bundle firmado con la clave '$ALIAS': $SALIDA"
