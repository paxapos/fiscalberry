# Android: variante para Google Play

Fiscalberry para Android se compila de dos maneras desde el mismo código:

|                      | APK de GitHub Releases            | Variante de Google Play                  |
| -------------------- | --------------------------------- | ---------------------------------------- |
| Spec                 | `buildozer.spec`                  | `buildozer.play.android.spec`            |
| Workflow             | `build-release.yml`               | `android-play.yml`                       |
| Android mínimo       | 5.1 (API 22)                      | 7.0 (API 24)                             |
| Target               | el del spec de siempre            | API 36 (lo que exige Play)               |
| Formato              | APK                               | App Bundle (`.aab`) + APK de prueba      |
| Arquitecturas        | las del spec de siempre           | arm64-v8a, armeabi-v7a, x86_64           |
| Se actualiza         | sola, bajando el APK del release  | la actualiza Google Play                 |
| python-for-android   | v2024.01.21                       | v2026.05.09 (NDK r28c, páginas de 16 KB) |

El paquete es el mismo (`com.paxapos.fiscalberry`) y la clave de firma también:
quien tiene instalado el APK de GitHub puede pasarse a la versión de Play sin
desinstalar ni volver a vincular el comercio.

Los equipos con Android 5.1 o 6 no ven la app en Play (el mínimo es 7.0): para
esos sigue estando el APK de GitHub Releases.

## Qué cambia en la variante de Play

- **Permisos**: no pide ubicación ni almacenamiento, y no declara el permiso
  para instalar paquetes. Las impresoras Bluetooth se usan ya emparejadas desde
  los ajustes de Android.
- **Actualizaciones**: la app detecta que la instaló Play y no busca ni baja
  actualizaciones por su cuenta (`common/updater/install_kind.py`).
- **Arranque solo**: si el equipo está vinculado a un comercio, el servicio de
  impresión arranca al prender el equipo y después de cada actualización, sin
  abrir la app (`android_src/.../BootReceiver.java`). Si no está vinculado, no
  queda nada corriendo.
- **Copia de seguridad de Google**: desactivada, y también la copia directa de
  un equipo a otro al estrenar una tablet ("copiar apps y datos"), para que la
  vinculación de un equipo no aparezca en otro.
- **Si Android reinicia el servicio**: vuelve solo, como al prender el equipo.
  Desde Android 12, si el usuario no dio el permiso de "sin restricciones de
  batería" y la app no está a la vista, Android no deja que el servicio vuelva:
  queda detenido, sin error, hasta que se abra la app
  (`android_src/.../FiscalberryService.java`).
- **Código Python**: la pantalla y el servicio son dos procesos y los dos
  desempaquetan el código tras una actualización; lo hacen de a uno
  (`android_src/.../Desempaquetado.java`).

Todo esto lo aplica `p4a_hooks/play_manifest_hook.py` al compilar. Si el
manifest no queda como tiene que quedar, o si python-for-android cambió y ya no
se lo puede adaptar, **el build se corta**: no sale un APK a medias.

## Qué controla el workflow

`android-play.yml` corre solo cuando cambia algo del build de Android (el spec,
los hooks, `android_src/`, los scripts de control o el propio workflow) y
también a mano desde la pestaña Actions.

1. **Compila** el APK de prueba y el App Bundle. Desde cero tarda más de media
   hora; lo compilado queda en caché para las corridas siguientes mientras no
   cambien el spec, los hooks ni `android_src/`.
2. **Controla los archivos compilados** (`build_tools/verificar_android_play.py`):
   target y Android mínimo, versionCode, permisos, servicio y receptor de
   arranque, que no se copien los datos a otro equipo, las tres arquitecturas,
   librerías alineadas a 16 KB (también los módulos que van dentro del paquete
   de Python) y las clases Java propias.
3. **Prueba el APK en emuladores** con Android 7, 11 y 16
   (`build_tools/probar_en_emulador.sh`): que instala y abre, que sin vincular
   no queda el servicio corriendo, que vinculado el servicio vuelve solo al
   reiniciar y al actualizar, que si el servicio muere con la app en segundo
   plano y sin el permiso de batería la app no se cierra con error, que abrir
   la app justo después de actualizar no rompe nada, que la pantalla abre con
   el servicio ya corriendo sin que un proceso deje afuera al otro, y que con
   la app abierta cinco minutos sin red nada se cae (informa la memoria, los
   hilos y los archivos abiertos de cada proceso al empezar y al terminar).
   Deja capturas de pantalla y los logs como artefactos, y un resumen en el
   log de la corrida.

Los emuladores no reemplazan a un equipo de verdad: no hay impresoras, ni
Bluetooth, ni las restricciones de batería de cada fabricante.

## Cómo sacar el App Bundle para subir a Play

1. Actions → **Android (variante Google Play)** → *Run workflow*, con
   **"Firmar el App Bundle"** tildado.
2. Cuando termina, bajar el artefacto `fiscalberry-play-aab-firmado`.
3. Subir el `.aab` en Play Console (primero a prueba interna o cerrada).

Para firmar hacen falta los secrets `ANDROID_KEYSTORE_BASE64` y
`ANDROID_KEYSTORE_PASSWORD` (los mismos del APK de GitHub Releases; el alias
de la clave es `fiscalberry`). Sin tildar la firma el workflow igual compila y
controla todo, pero el `.aab` que deja no se puede subir.

## El número de versión

Sale de `src/fiscalberry/version.py`, como en todas las plataformas. Android
ordena las versiones por un número entero (versionCode) que
python-for-android arma solo: `"10"` + Android mínimo + cada parte de la
versión de a dos dígitos (3.7.0 → `102430700`). Por eso la versión tiene que
ser **tres números menores que 100** (`tests/test_version_para_android.py` lo
controla). Play no acepta subir dos veces el mismo versionCode: cada subida
necesita una versión nueva.

Como el Android mínimo entra en el número, para una misma versión el de Play
(`1024…`) siempre es mayor que el del APK de GitHub (`1022…`), y Android nunca
instala un número menor encima de uno mayor. En la práctica:

- De GitHub a Play se pasa sin problemas, con la misma versión o una más nueva.
- Un equipo que ya tiene la versión de Play no puede instalar encima un APK de
  GitHub, por más nuevo que sea, sin desinstalar antes (y volver a vincular).
- Conviene que Play tenga siempre publicada una versión igual o más nueva que
  la de GitHub Releases, para que quien se pasa no vuelva atrás de versión.

## Lo que se hace a mano en Play Console

El workflow deja el archivo listo; esto otro no se puede automatizar desde el
repositorio:

- **Firma de apps de Play**: al crear la app, elegir usar la clave propia (la
  del keystore actual) en vez de dejar que Google genere una nueva. Si Google
  firma con otra clave, los equipos que ya tienen el APK de GitHub no pueden
  actualizar a la versión de Play sin desinstalar.
- **Política de privacidad**: una URL pública. Es obligatoria para publicar.
- **Seguridad de los datos**: declarar lo que la app envía al servidor de
  PaxaPos (identificador del equipo, datos del comercio vinculado, registros de
  errores de impresión). No usa ubicación, contactos ni archivos del usuario.
- **Servicio en primer plano** (`connectedDevice`): Play pide describir para
  qué se usa y un video corto mostrándolo (la app recibiendo una comanda e
  imprimiendo con la pantalla apagada).
- **Excepción de optimización de batería**
  (`REQUEST_IGNORE_BATTERY_OPTIMIZATIONS`): Play puede pedir que se justifique.
  El motivo es que un servidor de impresión tiene que recibir comandas con la
  pantalla apagada.
- Clasificación de contenido, público al que apunta, capturas de pantalla y
  descripción de la ficha.
- Las cuentas de desarrollador **personales** creadas desde noviembre de 2023
  tienen que hacer una prueba cerrada con 12 personas durante 14 días antes de
  poder publicar en producción. Las cuentas de organización no.

## Al cambiar la versión de python-for-android

`p4a.branch` del spec fija la versión. Al subirla hay que revisar:

- `build_tools/p4a_pip_constraints.txt`: la versión de pip tiene que ser la que
  trae el Python de esa versión de p4a (el archivo explica por qué).
- El hook modifica `PythonActivity.java` de p4a. Si el código cambió, el build
  se corta con un mensaje que lo dice: hay que adaptar
  `parchear_python_activity()` y sus tests.
- Las dependencias que se instalan con pip no se compilan para Android: tienen
  que ser Python puro. Si una empieza a publicar binarios (pasó con `chardet`,
  por eso está fija en 5.2.0), el control del APK lo avisa.
