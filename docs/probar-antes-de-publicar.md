# Probar antes de publicar una versión

Ninguna versión se publica sin haber abierto los archivos terminados. Lo hace
`build-release.yml` en la nube, sobre los mismos archivos que se publican: si algo
falla, no sale el release de ninguna plataforma.

## Qué se prueba

| Plataforma | Qué | Dónde |
| --- | --- | --- |
| Todas | La suite de tests | `tests.yml` |
| Android | En emuladores con Android 11 (32 bits) y 14 (64 bits): instala; la pantalla abre y no queda en el ícono; con la pantalla fija en horizontal, como la de un equipo de mostrador, abre, la ocupa entera y pide girar como el resto del equipo (no según el sensor); vinculado a un comercio arranca el servicio; la pantalla vuelve a abrir con el servicio ya corriendo; se conecta a Socket.IO y MQTT, imprime y vuelve cuando se cae un servidor; y en toda la corrida ningún hilo de la pantalla ni del servicio termina por un error sin atajar | `probar-apk-android.yml` → `build_tools/probar_en_emulador.sh` con `VARIANTE=github` |
| Windows | Instala, pasa el selftest, se actualiza con la app abierta y se desinstala | `installer/test_installer.ps1` |
| Linux | Los dos binarios pasan el selftest, la interfaz gráfica abre su ventana y la consola arranca | `build_tools/probar_binarios_linux.sh` |

La prueba de Android tiene su propio control: cada vez que se la modifica corre
contra el APK de v3.7.0, que no pasa del ícono, y tiene que rechazarlo por la
biblioteca que le falta.

La variante de Google Play se prueba aparte, en `android-play.yml` (ver
[android-google-play.md](android-google-play.md)).

## Ensayar una versión sin publicarla

**Actions → Build and Release Fiscalberry → Run workflow**, eligiendo la rama de
trabajo. Compila y prueba todo, y deja los archivos como artefactos de la corrida.
Solo se publica desde `v3.0.x`.

Si falló una descarga, alcanza con **Re-run failed jobs**.

## En una PC

Android, con un emulador x86_64 de Android 11 o más nuevo, imagen "Google APIs" (no
"Google Play"), `mosquitto`, y `python-socketio`, `aiohttp` y `paho-mqtt` instalados.
El `-dns-server` es obligatorio: evita que la app registre equipos de prueba en el
servidor, y sin eso la prueba no instala nada.

```sh
emulator -avd <nombre> -no-snapshot -dns-server 192.0.2.1
ABI=armeabi-v7a VARIANTE=github bash build_tools/probar_en_emulador.sh fiscalberry-android-gui.apk resultado
```

En Android 11 el código de 64 bits no corre en el emulador (`SIGILL`): va el de 32.
Desde Android 14, `ABI=arm64-v8a`.

Linux, con los dos `.tar.gz` en una carpeta:

```sh
bash build_tools/probar_binarios_linux.sh <carpeta> 3.7.1
```

## Lo que estas pruebas no cubren

- Equipos reales: tablets con Android modificado por el fabricante, procesadores ARM
  (el emulador los traduce) y sus placas de video.
- Un equipo de mostrador cuyo Android no gira la pantalla y tampoco le arma a la app
  una franja vertical cuando la app pide pantalla vertical. Ahí SDL descarta la
  pantalla y no arranca Python: la app queda en el ícono de carga, sin log (ver «Si
  en un equipo no pasa del ícono»). El emulador siempre arma la franja, así que eso
  no se pudo ver entero: lo que se prueba es que la app no pida una orientación.
- Android 5.1 a 10: el APK es solo ARM y los emuladores de esas versiones no lo corren.
- Impresoras de verdad, por USB, Bluetooth o red.

Por eso, después de publicar conviene instalarla primero en un solo local.

## Si en un equipo no pasa del ícono

La pantalla «Ver Logs» no sirve si la app no llega a abrir, y Python puede no haber
arrancado: lo que pasó está en el registro de Android. Con el equipo conectado por
USB y la depuración activada:

```sh
adb shell getprop ro.product.model; adb shell getprop ro.build.version.release
adb shell getprop ro.product.cpu.abilist; adb shell wm size
adb logcat -c
adb shell am start -n com.paxapos.fiscalberry/org.kivy.android.PythonActivity
sleep 60; adb logcat -d > logcat.txt; adb exec-out screencap -p > pantalla.png
```

Qué mirar en `logcat.txt`:

- `Skip .. Surface is not ready.` y ninguna línea de `python`: Android le dio a la app
  una pantalla que no es la que pidió y SDL no arrancó Python. Hasta v3.7.2 la app
  pedía pantalla vertical (`orientation = portrait`); desde la siguiente no pide
  ninguna.
- `La pantalla de Fiscalberry no pudo abrir`: Python arrancó y falló; abajo está el
  error (así se ve una biblioteca que falta en el APK).
- `Fatal signal`: se cayó código nativo; las líneas siguientes dicen en qué biblioteca.
