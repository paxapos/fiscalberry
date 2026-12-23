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
| Se actualiza         | a mano, instalando el APK nuevo   | la actualiza Google Play                 |
| python-for-android   | v2024.01.21                       | v2026.05.09 (NDK r28c, páginas de 16 KB) |

El paquete es el mismo (`com.paxapos.fiscalberry`) y la clave de firma también:
quien tiene instalado el APK de GitHub puede pasarse a la versión de Play sin
desinstalar ni volver a vincular el comercio.

Los equipos con Android 5.1 o 6 no ven la app en Play (el mínimo es 7.0): para
esos sigue estando el APK de GitHub Releases.

El APK de GitHub Releases no se actualiza solo. Para instalar una versión
nueva, Android le avisa a la app que falta la confirmación del usuario y la app
tiene que abrir esa pantalla; ese APK no trae quién reciba el aviso (un
`BroadcastReceiver` de `com.paxapos.fiscalberry.APK_INSTALL_RESULT`), así que
la instalación no podría terminar. El actualizador lo comprueba antes de
consultar nada (`android_puede_completar_la_instalacion` en
`common/updater/appliers.py`) y no baja el APK; el comando remoto `upgrade`
contesta que ese equipo se actualiza a mano.

Para que ese APK se actualice solo no alcanza con agregar el receptor: hacen
falta también su entrada en el manifest, una notificación para que el usuario
abra la confirmación, y guardar en disco qué versión ya se le ofreció. Sin eso
último el APK (~44 MB) se volvería a bajar en cada chequeo y tras cada
reinicio del servicio, hasta que el usuario acepte.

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
  (`android_src/.../FiscalberryService.java`). Ya no en silencio: avisa con una
  notificación y lo deja anotado (ver "El vigía del servicio de impresión").
- **Vigía**: un trabajo periódico de Android revisa cada 15 minutos que el
  servicio siga corriendo y, si no, lo vuelve a iniciar
  (`android_src/.../Vigia.java`).
- **Notificación del servicio**: es la de Fiscalberry desde el primer momento
  y tocarla abre la app. Antes aparecía primero una de relleno de
  python-for-android (vacía cuando el servicio lo reiniciaba Android).
- **Código Python**: la pantalla y el servicio son dos procesos y los dos
  desempaquetan el código tras una actualización; lo hacen de a uno
  (`android_src/.../Desempaquetado.java`).

Todo esto lo aplica `p4a_hooks/play_manifest_hook.py` al compilar. Si el
manifest no queda como tiene que quedar, o si python-for-android cambió y ya no
se lo puede adaptar, **el build se corta**: no sale un APK a medias.

## El vigía del servicio de impresión

El servicio de impresión es "sticky": si su proceso muere, Android lo reinicia.
Pero no siempre. No lo hace si alguien tocó **Detener** en la lista de apps
activas (Android 13+), tarda cada vez más si el servicio se cae varias veces
seguidas, y no vuelve a intentarlo después de negarle el reinicio. En esos
casos nadie imprimía hasta que alguien abría la app.

El vigía (`Vigia.java`) es un trabajo de `JobScheduler`, la agenda de trabajos
de Android. No usa alarmas exactas ni ninguna biblioteca.

- **Cuándo queda programado**: cada vez que arranca el servicio y al prender el
  equipo o actualizar la app, siempre que el equipo esté vinculado. Es
  persistente: sigue programado después de reiniciar el equipo.
- **Cada cuánto corre**: cada 15 minutos, que es el mínimo de Android. Es un
  piso, no una garantía: con el equipo quieto, sin cargador y con la pantalla
  apagada (reposo de Android), los trabajos esperan a la próxima ventana de
  mantenimiento, y a una app sin "sin restricciones de batería" que nadie abre
  Android se los va espaciando. Una tablet enchufada no entra en reposo.
- **Qué mira**: que el equipo esté vinculado (`config.ini`, lo mismo que
  `Configberry.is_comercio_adoptado()`) y si el servicio corre. Lo da por caído
  cuando pasan las dos cosas: no escribió su estado en el último minuto
  (`service_status.json`, que reescribe cada pocos segundos) y su proceso
  (`com.paxapos.fiscalberry:service_fiscalberryservice`) no existe. No arranca
  Python para averiguarlo.
- **Qué hace**: si el servicio está caído, lo inicia igual que al prender el
  equipo.
- **Qué no hace**:
  - Nada en un equipo sin vincular. Si el equipo se desvincula, el vigía deja
    de estar programado.
  - Detener o matar al servicio. A uno colgado pero vivo (el proceso existe y
    no escribe su estado) no lo toca: conserva el permiso para estar en primer
    plano, y matarlo sin "sin restricciones de batería" lo dejaría detenido.
  - Insistir: un intento por pasada.
  - Avisar antes de tiempo al prender el equipo. Su trabajo quedó vencido
    mientras el equipo estaba apagado, así que Android lo corre apenas prende, a
    veces antes de avisarle a la app que el equipo arrancó. Si en ese arranque
    todavía no pasó el receptor ni se inició el servicio, el primer "no" de
    Android no se avisa: lo inicia el receptor, al que Android sí deja. Si el
    receptor no llega (hay equipos que no entregan ese aviso), avisa la pasada
    siguiente. Los arranques se distinguen por la cuenta que lleva Android
    (`Settings.Global.BOOT_COUNT`), no por la hora.

### Cuando Android no deja iniciar el servicio

Desde Android 12 una app en segundo plano solo puede iniciar un servicio en
primer plano si el usuario le dio **"sin restricciones de batería"** (o si está
arrancando el equipo o se acaba de actualizar la app). Sin ese permiso el vigía
no puede levantar el servicio. Lo mismo le pasa a Android cuando reinicia el
servicio por su cuenta. Y con la batería de la app en **"Restringida"** Android
ni siquiera contesta que no: descarta el pedido sin dar un error. En todos esos
casos:

1. Aparece la notificación **"Fiscalberry no está imprimiendo. Tocá para
   abrir."** Con la app a la vista Android sí deja iniciar el servicio, y la
   notificación se va sola cuando arranca.
2. Queda anotado en `arranque_rechazado.json`, al lado de `service_status.json`
   (en Android, `shared_prefs/Fiscalberry/` dentro de los datos de la app):

   ```json
   {"ts": 1766440000.123, "origen": "vigia", "motivo": "ForegroundServiceStartNotAllowedException: ..."}
   ```

   - `ts`: cuándo fue, en segundos (como el `ts` de `service_status.json`).
   - `origen`: quién intentó iniciar el servicio. `servicio` (el servicio
     arrancó y Android no lo dejó pasar a primer plano, o ignoró el pedido),
     `vigia` o `arranque` (al prender el equipo o tras una actualización).
   - `motivo`: el error que devolvió Android o, si no devolvió ninguno, que
     descartó el pedido.

   Cada rechazo pisa al anterior. El Java no lo borra nunca: lo borra el
   servicio de Python cuando Android ya lo tiene corriendo en primer plano.
   En un equipo sin vincular no se escribe ni se avisa nada.

Por eso el permiso de batería es la pieza de la que depende todo lo demás: con
él, el servicio vuelve solo en la próxima pasada del vigía; sin él, lo más que
se puede hacer es avisar.

Con la batería en "Restringida" pasa algo más cuando alguien abre la app: el
servicio arranca, pero Android ignora su paso a primer plano, también sin dar
un error. El servicio se entera preguntándole a Android si quedó en primer
plano. No se detiene, porque mientras la app esté a la vista imprime, pero
queda anotado (`origen: servicio`), no se quita el aviso si estaba, y la
pantalla lo muestra como problema de salud. Android lo cierra cuando la app
deja de verse.

Python arranca recién cuando se sabe si Android dejó pasar el servicio a primer
plano. Si dijo que no, no arranca.

### Lo que ningún código de la app resuelve

- **"Forzar detención"** (y los limpiadores de batería de Xiaomi, Huawei, Oppo,
  Vivo y algunos Samsung, que hacen lo mismo al cerrar la app desde recientes):
  Android no le entrega nada a la app, tampoco el vigía ni el arranque del
  equipo, hasta que alguien la abre. En esos equipos hay que permitir el inicio
  automático y dejar la app sin restricciones en los ajustes de batería del
  fabricante.
- **Batería "Restringida"** (ajustes de la app en Android): Android no corre
  trabajos (tampoco el vigía) ni deja iniciar servicios en primer plano, y
  desde Android 13 tampoco le avisa a la app que el equipo prendió. Cuando el
  receptor llega a correr (al prender en Android 9 a 12, tras una
  actualización en los más nuevos) queda el aviso y lo anotado, pero el
  servicio solo corre con la app a la vista.
- **Pantalla de bloqueo con PIN o patrón**: después de prender el equipo,
  Android recién avisa que arrancó cuando alguien lo desbloquea por primera
  vez. Una tablet dedicada a imprimir conviene que no tenga bloqueo seguro, o
  tras un corte de luz no imprime hasta que la desbloqueen.

### Notificaciones

| Notificación                      | Canal                 | Número | Importancia          |
| --------------------------------- | --------------------- | ------ | -------------------- |
| Servicio de impresión (fija)      | `fiscalberry_service` | 1      | baja (no suena)      |
| "Fiscalberry no está imprimiendo" | `fiscalberry_avisos`  | 2      | alta (suena y asoma) |

La fija la crea el Java al arrancar el servicio (`Avisos.java`); el servicio
Python le cambia el texto publicando otra con el mismo canal y el mismo número.
El canal de relleno de python-for-android ("Background Service1") se borra.

En Android 13+ las notificaciones solo se ven si el usuario dio el permiso
(`POST_NOTIFICATIONS`). Sin él el servicio corre igual, pero el aviso de que no
se está imprimiendo no aparece: queda solo lo anotado.

### Permisos

El vigía no agrega ninguno. `android.permission.BIND_JOB_SERVICE` va en la
declaración del `<service>` (es lo que hace que solo Android pueda usarlo), no
en la lista de permisos de la app. Que el trabajo siga programado tras un
reinicio usa `RECEIVE_BOOT_COMPLETED`, que ya estaba por el arranque solo.

### Probarlo en un equipo

```sh
# Correr el vigía ahora, sin esperar los 15 minutos:
adb shell cmd jobscheduler run -f com.paxapos.fiscalberry 4801
# Lo que hizo (y BootReceiver, y el servicio):
adb logcat -s FiscalberryVigia FiscalberryBoot FiscalberryService
# Que esté programado:
adb shell dumpsys jobscheduler | grep -A3 fiscalberry.Vigia
```

## Qué controla el workflow

`android-play.yml` corre solo cuando cambia algo del build de Android (el spec,
los hooks, `android_src/`, los scripts de control o el propio workflow) y
también a mano desde la pestaña Actions.

1. **Compila** el APK de prueba y el App Bundle. Desde cero tarda más de media
   hora; lo compilado queda en caché para las corridas siguientes mientras no
   cambien el spec, los hooks ni `android_src/`.
2. **Controla los archivos compilados** (`build_tools/verificar_android_play.py`):
   target y Android mínimo, versionCode, permisos, servicio, receptor de
   arranque y vigía (declarados, encendidos y sin nada más corriendo en el
   proceso del servicio), que no se copien los datos a otro equipo, las tres
   arquitecturas, librerías alineadas a 16 KB (también los módulos que van
   dentro del paquete de Python) y las clases Java propias. El manifest se lee
   del APK de prueba y también del App Bundle, que es lo que se publica; en el
   App Bundle además se controla que no sea depurable.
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
  imprimiendo con la pantalla apagada). Conviene contar ahí que el servicio
  muestra una notificación fija mientras corre y que la app avisa con otra si
  deja de imprimir.
- **Excepción de optimización de batería**
  (`REQUEST_IGNORE_BATTERY_OPTIMIZATIONS`): Play puede pedir que se justifique.
  El motivo es que un servidor de impresión tiene que recibir comandas con la
  pantalla apagada, y que sin esa excepción Android 12+ no deja volver a
  iniciar el servicio si se detiene con la app en segundo plano.
- **El vigía no suma nada que declarar**: es un trabajo de `JobScheduler`, sin
  permisos nuevos ni alarmas exactas.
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
