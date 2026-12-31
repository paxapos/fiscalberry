[app]

# === FISCALBERRY ANDROID — VARIANTE GOOGLE PLAY ===
#
# Misma app y mismo paquete (com.paxapos.fiscalberry) que
# buildozer.ui.android.spec, compilada como la exige Google Play:
#
#   - target API 36 (obligatorio en Play desde el 31/08/2026)
#   - librerías nativas alineadas a 16 KB (NDK 28): sin eso Play no acepta
#     actualizaciones de apps con target 35+ en equipos de 64 bits
#   - App Bundle (.aab) para publicar; APK de debug para probar
#   - sin los permisos que Play rechaza o pide justificar sin necesidad
#   - sin auto-instalación de APK: en Play las actualizaciones las hace Play
#
# El toolchain cambia entero respecto del APK de siempre (p4a v2026.05.09,
# Python 3.14, NDK 28c, Gradle 8) y por eso vive en un spec aparte: el APK que
# se publica en GitHub Releases (buildozer.ui.android.spec, Android 5.1+) no
# se toca.
#
# Android mínimo: 7.0 (API 24). Es el piso de Python 3.14 en Android. Los
# equipos con Android 5.1/6 siguen con el APK de GitHub Releases.
#
# Se compila y se verifica en .github/workflows/android-play.yml.

title = Fiscalberry
package.name = fiscalberry
package.domain = com.paxapos

source.dir = src
source.main_py = main.py
source.include_exts = py,png,jpg,kv,atlas,json,svg,pem,crt,ico
source.include_patterns = assets/*

version.regex = VERSION = ['"](.*)['"]
version.filename = %(source.dir)s/fiscalberry/version.py

# Las mismas dependencias que buildozer.ui.android.spec (ver ahí el porqué de
# cada una). kivy, pyjnius, pillow, pyusb y setuptools tienen receta propia en
# p4a; el resto es Python puro y se instala con pip.
#
# chardet va fijo en 5.2.0, la última versión en Python puro. p4a instala con
# el pip de la PC que compila, y pip elige el paquete compilado para ESA PC:
# chardet 7 se distribuye así, y adentro del APK quedaban 17 binarios de PC
# que en el teléfono hacen fallar `import chardet` (requests seguía andando,
# pero sin detectar la codificación de las respuestas). build_tools/
# verificar_android_play.py avisa si vuelve a pasar con otra dependencia.
requirements = hostpython3,python3,kivy,python-escpos,python-barcode,appdirs,argcomplete,importlib-resources,pyyaml,setuptools,six,qrcode,pillow,pyserial,pyusb,python-socketio[client],python-engineio,websocket-client,bidict,simple-websocket,wsproto,h11,requests,urllib3,certifi,idna,chardet==5.2.0,platformdirs,pyjnius,pika,filetype,paho-mqtt

presplash.filename = %(source.dir)s/fiscalberry/ui/assets/fiscalberry.png
icon.filename = %(source.dir)s/fiscalberry/ui/assets/fiscalberry.png

# Las cuatro: el manifiesto no pide ninguna y la app usa la pantalla como esté.
# Con una sola (`portrait`), en un equipo de mostrador con la pantalla fija en
# horizontal la app queda en una franja vertical o, si el fabricante modificó
# Android, clavada en el ícono de carga sin arrancar Python: SDL descarta la
# pantalla que no coincide con la pedida. Ver tests/test_orientacion_del_apk.py.
orientation = portrait, landscape, portrait-reverse, landscape-reverse

fullscreen = 0
android.presplash_color = purple

# Servicio de impresión, en primer plano y sticky. El tipo va acá (p4a nuevo lo
# soporta nativo); play_manifest_hook.py verifica que haya quedado en el manifest.
# SOLO connectedDevice: dataSync tiene un tope de 6 h por día en Android 15.
services = fiscalberryservice:fiscalberry/android/app/service.py:foreground:sticky:foregroundServiceType=connectedDevice

# Clase base del servicio: desempaqueta el código Python si hace falta, para
# poder arrancar sin que se haya abierto la pantalla (arranque del equipo,
# actualización). Ver android_src/.
android.service_class_name = com.paxapos.fiscalberry.FiscalberryService

# Java propio: el servicio (FiscalberryService), el arranque al prender el
# equipo (BootReceiver) y el vigía que lo vuelve a iniciar si deja de correr
# (Vigia). Los dos últimos los declara play_manifest_hook.py en el manifest.
android.add_src = android_src

# Permisos. A propósito NO están:
#   REQUEST_INSTALL_PACKAGES            (auto-instalación: prohibida en Play)
#   USE_EXACT_ALARM, SCHEDULE_EXACT_ALARM   (no se usan)
#   READ/WRITE_EXTERNAL_STORAGE         (todo va al almacenamiento privado)
#   FOREGROUND_SERVICE_DATA_SYNC        (el servicio es connectedDevice)
#   ACCESS_COARSE/FINE_LOCATION         (solo se usan impresoras Bluetooth ya
#                                        emparejadas: no se descubre nada)
#   REQUEST_IGNORE_BATTERY_OPTIMIZATIONS    (Play lo acepta en muy pocos casos)
# Bluetooth clásico solo hasta Android 11 (maxSdkVersion=30): desde Android 12
# se usan BLUETOOTH_CONNECT/SCAN.
# play_manifest_hook.py aborta el build si reaparece alguno de los prohibidos.
android.permissions = INTERNET,ACCESS_NETWORK_STATE,ACCESS_WIFI_STATE,CHANGE_WIFI_STATE,CHANGE_NETWORK_STATE,WAKE_LOCK,FOREGROUND_SERVICE,FOREGROUND_SERVICE_CONNECTED_DEVICE,POST_NOTIFICATIONS,RECEIVE_BOOT_COMPLETED,BLUETOOTH_CONNECT,(name=android.permission.BLUETOOTH_SCAN;usesPermissionFlags=neverForLocation),(name=android.permission.BLUETOOTH;maxSdkVersion=30),(name=android.permission.BLUETOOTH_ADMIN;maxSdkVersion=30)

android.api = 36
android.minapi = 24
android.ndk_api = 24
android.ndk = 28c
android.accept_sdk_license = True
# buildozer actualiza el SDK y baja "las build-tools más nuevas" en cada build.
# La CI instala versiones fijas y lo desactiva con APP_ANDROID_SKIP_UPDATE=True
# (ver .github/workflows/android-play.yml); una variable de entorno solo pisa
# opciones que ya están en el spec, por eso esta línea tiene que existir.
android.skip_update = False

# x86_64 además de ARM: Chromebooks y tablets Intel, y el emulador con el que
# la CI prueba que la app arranca. En un App Bundle cada equipo baja solo su
# arquitectura, así que no agranda la descarga.
android.archs = arm64-v8a, armeabi-v7a, x86_64

# Sin copia de seguridad de Google: config.ini guarda la identidad del equipo
# (uuid) y las credenciales del comercio. Restaurada en OTRO equipo (tablet
# nueva configurada "copiando" la anterior, misma cuenta de Google) dejaría dos
# Fiscalberry con el mismo uuid peleándose por los mismos trabajos de impresión.
# Un equipo nuevo se vincula escaneando el QR, como siempre.
android.allow_backup = False
android.private_storage = True

# Publicación: App Bundle. Pruebas: APK.
android.release_artifact = aab
android.debug_artifact = apk

# python-for-android: release con NDK 28 (16 KB) y soporte de target 36.
# Sin recetas locales: las de my_recipes/ son parches para el p4a viejo.
p4a.branch = v2026.05.09
p4a.bootstrap = sdl2
p4a.hook = p4a_hooks/play_manifest_hook.py

[buildozer]
log_level = 2
warn_on_root = 1
