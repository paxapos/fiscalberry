# Fiscalberry Android - Contexto del Proyecto

> **Objetivo**: Documento de referencia para recuperar contexto del proyecto Fiscalberry Android.
> La versión de la app está en [`src/fiscalberry/version.py`](../src/fiscalberry/version.py).

Por qué está armado así, los permisos y la versión mínima de Android:
[android-arquitectura.md](android-arquitectura.md). La variante que se instala en
los equipos con Android 7.0 o más nuevo, su build y su publicación:
[android-google-play.md](android-google-play.md).

---

## 🏗️ Arquitectura General

Fiscalberry es un **servidor de impresión fiscal** que funciona como intermediario entre un sistema de punto de venta (POS) y impresoras fiscales/no fiscales. El proyecto tiene una estructura **monorepo** con soporte para múltiples plataformas.

### Variantes de Build

| Variante | Spec | Descripción | Quién la compila |
| -------- | ---- | ----------- | ---------------- |
| **Android, Google Play (la principal)** | `buildozer.play.android.spec` | Kivy, Android 7.0+. Arranca sola al prender el equipo, tiene vigía y avisa si deja de imprimir | `android-play.yml` |
| Android, APK de GitHub (variante vieja) | `buildozer.ui.android.spec` | Kivy, Android 5.1+. **Sin** receptor de arranque, vigía ni avisos: después de reiniciar el equipo no imprime hasta que alguien abre la app | `build-release.yml` |
| Android, sin pantalla | `buildozer.cli.android.spec` | Headless (sin UI) | ningún workflow, a mano |
| Escritorio con pantalla | `fiscalberry-gui.spec` | Kivy para Windows/Linux | `build-release.yml` |
| Escritorio, consola | `fiscalberry-cli.spec` | Terminal pura | `build-release.yml` |

Este documento describe la variante de Google Play. Donde algo no vale para el
APK de GitHub, lo dice; la lista completa está en
["Lo que el APK de GitHub Releases no hace"](android-google-play.md#lo-que-el-apk-de-github-releases-no-hace).
Para esa variante lo recomendado es hacerle solo arreglos de seguridad.

---

## 📂 Estructura de Directorios Relevante

```
fiscalberry/
├── buildozer.play.android.spec    # Android, Google Play (la principal)
├── buildozer.ui.android.spec      # Android, APK de GitHub (variante vieja)
├── buildozer.cli.android.spec     # Android sin pantalla (headless)
├── buildozer.spec                 # Lo pisan los builds: no se edita
├── android_src/                   # Java propio, solo de la variante de Play:
│                                  #   arranque, servicio, vigía y avisos
├── p4a_hooks/                     # Ajustan y controlan el manifest al compilar
├── build_tools/                   # Control del APK, firma, pruebas en emulador,
│                                  #   servidores de prueba y versiones fijadas
├── my_recipes/                    # Recipes de p4a para la variante vieja
│   ├── jpeg/                      # Fix para libjpeg
│   ├── kivy/                      # Fix compilación Kivy
│   └── pyjnius/                   # Fix pyjnius
├── src/
│   ├── main.py                    # Entry point Android UI
│   ├── main_headless.py           # Entry point Android CLI
│   └── fiscalberry/
│       ├── version.py             # La versión, para todas las plataformas
│       ├── android/               # ← CÓDIGO ESPECÍFICO ANDROID
│       │   ├── permissions.py     # Permisos que se piden al usuario
│       │   ├── salud.py           # Batería, segundo plano y notificaciones
│       │   ├── app/               # Android UI (Kivy)
│       │   │   ├── main.py        # Entry real UI
│       │   │   └── service.py     # Servicio de impresión (otro proceso)
│       │   └── headless/          # Android CLI
│       │       ├── main.py        # Entry CLI
│       │       ├── service.py     # Foreground service CLI
│       │       └── crash_reporter.py
│       ├── ui/                    # UI Kivy (compartida Desktop/Android)
│       │   ├── fiscalberry_app.py # FiscalberryApp
│       │   ├── adopt_screen.py
│       │   ├── main_screen.py
│       │   ├── log_screen.py
│       │   ├── kv/                # Archivos .kv
│       │   └── assets/
│       ├── common/                # ← CÓDIGO COMPARTIDO (CORE)
│       │   ├── Configberry.py     # Manejo de config.ini
│       │   ├── ComandosHandler.py # Router de comandos JSON
│       │   ├── EscPComandos.py    # Comandos ESC/POS
│       │   ├── service_controller.py  # Control RabbitMQ + SIO
│       │   ├── fiscalberry_sio.py # Cliente SocketIO
│       │   ├── bluetooth_printer.py   # Impresoras Bluetooth
│       │   ├── printer_detector.py
│       │   ├── fiscalberry_logger.py
│       │   └── rabbitmq/          # Cliente RabbitMQ
│       ├── cli/                   # CLI Desktop
│       └── desktop/               # Desktop GUI entry
└── docs/                          # Documentación adicional
```

---

## 🔧 Configuración de Buildozer

La fuente es cada spec: permisos, dependencias y niveles de API se leen ahí, no
se copian acá.

| | [buildozer.play.android.spec](../buildozer.play.android.spec) | [buildozer.ui.android.spec](../buildozer.ui.android.spec) (vieja) |
| --- | --- | --- |
| Paquete | `com.paxapos.fiscalberry` | el mismo |
| Target (`android.api`) | 36 (Android 16) | 35 (Android 15) |
| Mínimo (`android.minapi`) | 24 (Android 7.0) | 22 (Android 5.1) |
| Arquitecturas | arm64-v8a, armeabi-v7a, x86_64 | arm64-v8a, armeabi-v7a |
| Código Java propio | `android_src/` | no lleva |
| Hook | `p4a_hooks/play_manifest_hook.py` | `p4a_hooks/manifest_hook.py` |
| Bootstrap | `sdl2` (lo necesita Kivy) | `sdl2` |

- **Permisos**: qué pide la variante de Play y para qué está en
  [android-arquitectura.md](android-arquitectura.md#permisos). La vieja declara
  además ubicación, almacenamiento, alarmas exactas y
  `REQUEST_INSTALL_PACKAGES`, que Google Play no acepta: no sirve de punto de
  partida para un spec de la tienda.
- **Dependencias** (`requirements`): dos que no pueden faltar son `paho-mqtt`
  (sin ella no hay MQTT y no llega ningún ticket) y `websocket-client` (sin ella
  Socket.IO queda siempre en *polling*).
- **Servicio en primer plano**: el tipo (`connectedDevice`) y la clase Java
  (`FiscalberryService`) los pone el spec de Play. La vieja usa el servicio de
  python-for-android tal cual.

---

## 🔑 Componentes Clave Android

### 1. Entry Points

#### [src/main.py](../src/main.py) - Android UI

```python
# Redirige a fiscalberry.android.app.main
runpy.run_module('fiscalberry.android.app.main', run_name='__main__')
```

#### [src/main_headless.py](../src/main_headless.py) - Android CLI

```python
# Redirige a fiscalberry.android.headless.main
runpy.run_module('fiscalberry.android.headless.main', run_name='__main__')
```

### 2. Permisos que se piden al usuario

#### [permissions.py](../src/fiscalberry/android/permissions.py)

Qué permisos hacen falta depende de la versión de Android, y solo se piden los
que el APK instalado declara (la variante de Play no declara almacenamiento,
y el Bluetooth viejo solo hasta Android 11). La ubicación no se pide en
ninguna versión: Fiscalberry usa impresoras Bluetooth ya emparejadas, no busca
equipos nuevos.

| Android          | Permisos                                |
| ---------------- | --------------------------------------- |
| todos            | `BLUETOOTH`, `BLUETOOTH_ADMIN` y los de red, que no abren diálogo |
| hasta 12 (< 33)  | `READ/WRITE_EXTERNAL_STORAGE`           |
| 12+ (31)         | `BLUETOOTH_CONNECT`, `BLUETOOTH_SCAN`   |
| 13+ (33)         | `POST_NOTIFICATIONS`                    |

- `get_required_permissions()`: la lista para este equipo.
- `check_all_permissions()`: `{'all_granted': bool, 'missing': [...]}`.
- `request_all_permissions(callback_on_complete=None)`: abre un solo diálogo
  con los que faltan. Devuelve `True` si lo abrió. El callback recibe `True` o
  `False` cuando el usuario contestó, en el hilo de la pantalla.

Los permisos solo se pueden pedir desde la pantalla. El servicio no puede:
cuando le falta uno lo informa (ver "Salud" más abajo y, para Bluetooth, el
problema 3).

### 3. Servicio de impresión

#### [android/app/service.py](../src/fiscalberry/android/app/service.py)

Corre en otro proceso (`com.paxapos.fiscalberry:service_fiscalberryservice`),
como servicio en primer plano, y es el dueño de Socket.IO y de MQTT. La
pantalla no abre conexiones: lee el estado que el servicio publica en
`service_status.json` (ver
[conexion-y-estado-del-servicio.md](conexion-y-estado-del-servicio.md)). La
excepción es la vinculación: con el equipo sin vincular y el servicio detenido,
la pantalla abre un Socket.IO solo para recibirla.

Cómo se mantiene vivo está en "El servicio en segundo plano", más abajo.

#### [android/headless/service.py](../src/fiscalberry/android/headless/service.py) - CLI

Similar pero más simple, delega a `headless/main.py`.

### 4. FiscalberryApp (UI Kivy)

#### [fiscalberry_app.py](../src/fiscalberry/ui/fiscalberry_app.py)

En Android la pantalla solo muestra: no arma el servicio ni abre conexiones del
camino de impresión, y no carga esas librerías. Qué muestra y cómo lo decide
está en [conexion-y-estado-del-servicio.md](conexion-y-estado-del-servicio.md),
sección "La pantalla".

| Pieza | Qué hace |
| ----- | -------- |
| `ui/servicio_de_impresion.py` | `ServicioAndroid`: lee `service_status.json`, le pide a Android el servicio y lo detiene. `ServicioLocal`: el servicio dentro del proceso (escritorio). |
| `ui/estado_en_pantalla.py` | Pasa el estado a color, frase, detalle y el estado de cada conexión. |
| `ui/salud_en_pantalla.py` | La frase y el botón del aviso para cada problema de salud. |
| `ui/permisos_android.py` | Los permisos se piden una única vez: qué falta, abrir el diálogo y anotar lo contestado. |
| `ui/segundo_plano.py` | Corre un trabajo en otro hilo y devuelve el resultado al de Kivy. |

**Métodos de `FiscalberryApp`**:
| Método | Descripción |
|--------|-------------|
| `build()` | Arma las pantallas; con el equipo vinculado pide el servicio |
| `on_start()` | Arranca el sondeo; en Android pide permisos y lee la salud |
| `_sondear()` | Cada 2 s: relee el config y el estado del servicio y lo muestra |
| `on_pause()` | Devuelve `True`: la app no se cierra al pasar a segundo plano |
| `on_resume()` | Vuelve a pedir el servicio (salvo que lo hayan detenido), relee la salud y limpia las cachés de OpenGL |
| `resolver_problema_de_salud()` | El botón del aviso: abre el ajuste de Android que corresponde |

**Nada que tarde corre en el hilo de Kivy**: hablarle a Android (permisos,
salud, márgenes del sistema, pedir el servicio), generar el QR, registrar el
equipo y cargar la librería de Socket.IO van en otro hilo
(`en_segundo_plano`). En Android la pantalla dibuja a 30 cuadros por segundo
como mucho (`FPS_EN_ANDROID`): casi no cambia y queda abierta todo el día.

**Qué sí tiene que pasar en el hilo principal**: pyjnius busca cada clase de
Java la primera vez que se la nombra, y Android solo encuentra las clases
propias de la app (`PythonActivity`, `ServiceFiscalberryservice`, las de
pyjnius) en un hilo suyo, como el principal. En un hilo creado por Python la
búsqueda falla con `ClassNotFoundException`, y lo único que se ve es que "no
pasa nada". Las clases de Android (`android.*`, `java.*`) se encuentran desde
cualquier hilo, y una clase ya encontrada queda recordada para todos. Por eso:

- `ServicioAndroid.preparar()` resuelve `PythonActivity` y la clase del
  servicio al crear la app, en el hilo principal. El pedido de inicio corre
  después en otro hilo, con esas referencias.
- El diálogo de permisos se pide desde el hilo de Kivy: para recibir la
  respuesta, python-for-android arma un objeto de Java (un proxy) con clases
  de la app. Averiguar qué falta y anotar lo contestado van en otro hilo.
- Código nuevo que le hable a Android desde un hilo solo puede nombrar
  clases de Android o clases de la app que ya estén resueltas. Los tests de
  la pantalla usan `tests/soporte_jnius_android.py`, un pyjnius de mentira que
  aplica esta regla.

**Permisos y avisos al abrir la app**:

1. Los permisos que faltan se piden en un solo diálogo, **una única vez**: en
   `permisos_pedidos.json` (carpeta del `config.ini`) queda cuáles ya se
   pidieron, y solo se vuelve a preguntar si falta uno que nunca se pidió. Se
   anotan cuando la persona contestó el diálogo, no al abrirlo: si la app se
   cerró con el diálogo abierto, se vuelve a preguntar en el arranque
   siguiente. Al contestar se relee la salud, así el aviso de notificaciones
   se va enseguida.
2. El permiso "sin restricciones de batería" **no se pide**: la app no lo
   necesita (ver «La batería y el reposo» en
   [android-arquitectura.md](android-arquitectura.md#la-batería-y-el-reposo)).
3. Si hay un problema, la pantalla principal (a la que se llega con el equipo
   vinculado) muestra arriba un aviso con un botón. Sale de `salud.leer_salud()`, que se lee al abrir y en cada vuelta
   al frente, y de la salud que publica el servicio en su estado. Muestra un
   problema por vez, el más grave: batería "Restringido", una impresora
   Bluetooth sin permiso (este lo agrega la pantalla), Android rechazó un
   arranque, notificaciones apagadas. El botón
   llama a `salud.abrir_ajuste(problema)`; mientras ese pedido está en curso,
   otro toque no hace nada.

**`on_resume()` y OpenGL**: Android destruye el contexto gráfico cuando la app
pasa a segundo plano; al volver se vacían las cachés de texturas de Kivy y se
pide redibujar. La pantalla no usa imágenes propias, solo colores.

---

## 🔄 Flujo de Ejecución

```mermaid
flowchart TD
    A[Buildozer compila APK] --> B[main.py entry point]
    B --> C[android.app.main.py]
    C --> D[desktop.main → FiscalberryApp]

    D --> G[MainScreen]

    D --> H[Equipo vinculado: inicia el servicio]
    H --> I[service.py]
    I --> J[ServiceController]

    J --> K[RabbitMQ Consumer]
    J --> L[SocketIO Client]

    K --> M[ComandosHandler]
    L --> M
    M --> N[EscPComandos / Impresora]
```

---

## 📱 APIs Android Usadas (jnius)

```python
from jnius import autoclass, cast

# Clases frecuentes
PythonService = autoclass('org.kivy.android.PythonService')
PythonActivity = autoclass('org.kivy.android.PythonActivity')
Context = autoclass('android.content.Context')
Build = autoclass('android.os.Build')  # API_LEVEL = Build.VERSION.SDK_INT
Intent = autoclass('android.content.Intent')
Uri = autoclass('android.net.Uri')

# Notificaciones
NotificationBuilder = autoclass('android.app.Notification$Builder')
NotificationManager = autoclass('android.app.NotificationManager')
NotificationChannel = autoclass('android.app.NotificationChannel')  # API 26+

# Los servicios del sistema se piden por nombre; el objeto ya viene con su tipo
energia = PythonService.mService.getSystemService("power")

# Bluetooth
BluetoothAdapter = autoclass('android.bluetooth.BluetoothAdapter')
BluetoothSocket = autoclass('android.bluetooth.BluetoothSocket')
```

---

## 🛠️ Comandos de Build

Buildozer lee siempre `buildozer.spec`: no tiene una opción para elegir otro
archivo. Como hacen los workflows, primero se copia encima el spec de la variante.
`buildozer.spec` está versionado: esa copia no se commitea.

### Variante de Google Play (la principal)

```bash
cp buildozer.play.android.spec buildozer.spec
export PIP_CONSTRAINT="$PWD/build_tools/p4a_pip_constraints.txt"
buildozer -v android debug
```

El App Bundle firmado para subir a Play sale del workflow: ver
[android-google-play.md](android-google-play.md#cómo-sacar-el-app-bundle-para-subir-a-play).

### Variante vieja (APK de GitHub) y sin pantalla

```bash
cp buildozer.ui.android.spec buildozer.spec    # o buildozer.cli.android.spec
buildozer -v android debug
```

### Limpiar cache

```bash
buildozer android clean
rm -rf .buildozer/android/platform/build-*
```

### Ver logs del dispositivo

```bash
adb logcat | grep -E "(python|fiscalberry|kivy)"
```

Los logs de la app están en su carpeta privada
(`shared_prefs/Fiscalberry/logs/`); se ven desde la pantalla "Ver Logs". Ver
"Logs" más abajo.

---

## 🐛 Problemas Conocidos y Soluciones

### 1. Crash en `on_resume()` con imágenes

- **Causa**: Android destruye contexto OpenGL al pasar a background
- **Solución**: Removidas todas las imágenes, UI usa colores sólidos
- **Archivos afectados**: `fiscalberry_app.py`, archivos `.kv`

### 2. El servicio deja de imprimir con la pantalla apagada

- **Causa**: casi nunca es el reposo (Doze). En Android sin modificar, un
  servicio en primer plano conserva la red y la CPU que tenga retenida durante
  el reposo (algunos fabricantes son más estrictos). Lo que suele pasar es que
  el proceso muere (falta de memoria, un limpiador del fabricante, un error) y
  Android no lo reinicia; o que la CPU o el WiFi se duermen y las conexiones se
  caen
- **Solución**: ver "El servicio en segundo plano"

### 3. Bluetooth no funciona en Android 12+

- **Causa**: Nuevos permisos `BLUETOOTH_CONNECT`, `BLUETOOTH_SCAN`
- **Solución**: `permissions.py` detecta API level y solicita dinámicamente
- **Diagnóstico**: el servicio no puede pedir el permiso. Si falta, o si el
  Bluetooth está apagado, `bluetooth_printer.py` lo informa como problema de
  esa impresora con su propio mensaje en pantalla
  (`printer_health.SIN_PERMISO_BLUETOOTH`, `BLUETOOTH_APAGADO`).
- **Si dijeron que no al permiso**: el diálogo no vuelve a aparecer solo. Con
  una impresora Bluetooth configurada y el permiso sin dar, la pantalla
  principal muestra un aviso con el nombre de la impresora y un botón que abre
  los datos de la app, donde se permite "Dispositivos cercanos"
  (`permisos_android.impresora_bluetooth_sin_permiso`). Se revisa al abrir la
  app y en cada vuelta al frente.

### 3b. Impresora Bluetooth que deja de recibir

- **Causa**: Android no le pone tiempo límite a un `BluetoothSocket`; una
  impresora sin papel puede frenar el envío para siempre, sin error
- **Solución**: la conexión y cada tanda de 4 KB tienen un plazo (el `timeout`
  de la impresora en el `config.ini`, 10 s si no se indica y nunca menos de
  5 s). Si se vence se corta la conexión y el spooler reintenta el ticket

### 4. Kivy crash con Python 3.12

- **Dónde**: solo en la variante vieja (python-for-android v2024.01.21)
- **Solución**: Recipes customizados en `my_recipes/`

---

## El servicio en segundo plano

Todo lo que sigue es de `android/app/service.py`, salvo donde dice otra cosa.

### Cuándo corre y cuándo se detiene

- **Sin vincular no corre.** Lo inicie quien lo inicie (la app, el arranque
  del equipo, una actualización, el vigía), si el equipo no está vinculado el
  servicio se detiene (`stopSelf`) y no queda ninguna notificación. La
  pantalla lo inicia cuando el equipo queda vinculado.
- **Vinculado no sale nunca.** Arma el `ServiceController` y lo vuelve a armar
  cada vez que termina:
  - si pidieron reiniciarlo (el comando remoto `restart`), enseguida;
  - si terminó por un error, después de la espera de `Reintentos` (de 1 a
    30 s, la misma regla que usan las conexiones). La espera vuelve a empezar
    de abajo cuando los servicios anduvieron más de un minuto.

  Entre una corrida y la siguiente `service_status.json` no se borra, y
  durante la espera lo escribe el propio bucle (`_esperar_publicando`, cada
  5 s): la pantalla ve "Sin conexión con el servidor / Nuevo intento en N s."
  y no un servicio caído. Pasa también cuando el controlador no se llega a
  armar (falta la dirección del servidor). El archivo se borra recién cuando
  el servicio termina.
- **Si lo desvinculan**, lo nota en alrededor de medio minuto, corta las
  conexiones, suelta la CPU y el WiFi, saca su notificación y se detiene.
- **Si el config.ini no se puede abrir o leer** no se sabe si el equipo sigue
  vinculado: queda en el log y vale la última respuesta que hubo (clase
  `Vinculacion`). Al arrancar, cuando todavía no hay ninguna, el servicio
  insiste hasta poder leerlo, y mientras tanto la notificación dice "No está
  imprimiendo / No se puede leer la configuración". En ningún caso termina
  por eso.

Qué queda en el log cuando los servicios terminan por un error ("Los servicios
se detuvieron después de 2 h 10 min (…); se vuelven a iniciar."):

| Caso                                              | Qué queda                         |
| ------------------------------------------------- | --------------------------------- |
| la corrida duró un minuto o más                   | siempre una línea                 |
| error distinto del anterior, o pasó una hora desde su última traza | la línea con la traza completa |
| el mismo error en caídas seguidas (menos de un minuto cada una) | una línea cada 10 intentos |

`build_tools/probar_en_emulador.sh` cuenta esas líneas por cómo empiezan
(`SERVICIOS_DETENIDOS`); un test cuida que coincidan.

### CPU y WiFi retenidos

| Qué  | Cómo                                           | Cuándo                          |
| ---- | ---------------------------------------------- | ------------------------------- |
| CPU  | `PARTIAL_WAKE_LOCK`, sin cuenta de referencias | mientras el equipo esté vinculado |
| WiFi | `WIFI_MODE_FULL_HIGH_PERF`, sin cuenta         | lo mismo                        |

Los dos quedan en el log al tomarlos ("CPU retenida: sí").

**Por qué se retiene la CPU.** Los keepalive de MQTT y de Socket.IO son
temporizadores del proceso. Con la pantalla apagada Android suspende la CPU,
los temporizadores no corren, el servidor da la conexión por muerta y los
tickets no llegan hasta que alguien prende la pantalla. Estar en primer plano
no lo evita.

**El costo.** Google Play mide cuánto tiempo cada app retiene la CPU (Android
vitals, "excessive partial wake locks": más de 2 horas por día en más del 5 %
de las sesiones) y desde marzo de 2026 puede bajar la visibilidad de la app en
la tienda. Un servidor de impresión que recibe tickets a toda hora lo supera
siempre. Se decidió que la conexión va primero. Si Play lo marca, la
alternativa es soltar la CPU y aceptar que con la pantalla apagada los tickets
lleguen tarde; no hay forma de tener las dos cosas sin mensajes push (FCM), que
se descartaron.

**El modo del WiFi.** `WIFI_MODE_FULL_HIGH_PERF` es el único que vale con la
pantalla apagada o la app en segundo plano. `WIFI_MODE_FULL_LOW_LATENCY`
(Android 10+) solo vale con la pantalla prendida y la app al frente. Desde
Android 14 el sistema trata al primero como si fuera el segundo: ahí ningún
modo evita el ahorro de energía del WiFi con la pantalla apagada, y la
conexión depende de los keepalive y de reconectar rápido cuando vuelve la red
(`monitor_de_red.py`). En un local conviene dejar la tablet enchufada y con la
pantalla prendida.

### La notificación fija

El servicio pasa a primer plano en el Java (`FiscalberryService`, canal
`fiscalberry_service`, número 1) con el texto "Iniciando el servicio de
impresión…". Python no vuelve a pedir el primer plano: cuando cambia el estado
publica otra notificación con el mismo número.

| Título                        | Cuándo                                                   |
| ----------------------------- | -------------------------------------------------------- |
| Listo para imprimir           | MQTT conectado y sin que le falte nada para recibir (por ahí llegan los tickets) |
| Conectando…                   | todavía no falló nada, y hace menos de un minuto que el equipo no está recibiendo |
| Sin conexión, reintentando…   | todo lo demás: hubo un error de conexión, no hay red, se está esperando el próximo intento, MQTT está suscripto pero le falta el binding de la cola, pasó el minuto de "Conectando…", o los servicios están esperando para volver a arrancar |
| No está imprimiendo           | una impresora con problemas; abajo va cuál (lo mismo que la pantalla principal) |

El minuto de "Conectando…" (`PLAZO_PARA_CONECTAR_SEGUNDOS`) se cuenta desde que
arrancó el servicio o desde la última vez que estuvo recibiendo. Existe porque
hay casos sin ningún error que mostrar: el servidor conectado que no manda los
datos del broker, por ejemplo, donde el servicio recicla Socket.IO cada tanto
y cada reconexión limpia el error anterior.

El "Iniciando…" del Java queda hasta que los servicios publican su primer
estado o terminan sin haberlo publicado (falta la dirección del servidor, hay
otro Fiscalberry corriendo): ahí pasa a "Sin conexión, reintentando…", que es
lo que dice el estado que se publica durante la espera.

Si hay un problema de salud (ver abajo), el segundo renglón dice "Falta un
permiso: tocá para abrir". Tocarla abre la app como lo hace su ícono.

El estado sale de `service_status.json`, que un hilo relee cada 5 segundos;
solo se publica cuando el texto cambia. En Android 7 (sin canales) la
notificación se arma sin canal y con prioridad baja. En el APK de GitHub, que
no trae `FiscalberryService.java`, el canal lo crea Python si no existe.

**Sin primer plano no se publica.** Con la batería de la app en "Restringido"
Android ignora el paso a primer plano sin dar error, y si el usuario la
restringe con el servicio corriendo le saca el primer plano y la notificación.
Publicar con el número 1 en ese estado crea una notificación común, que queda
en la bandeja cuando Android cierra el servicio. Por eso antes y después de
publicar el servicio le pregunta a Android si está en primer plano
(`en_primer_plano()`: `ActivityManager.getRunningServices`, como hace el
Java); si no lo está, no publica y saca la que haya quedado. Al terminar, por
lo que sea, pide sacar su notificación antes del `stopSelf`: con el servicio
en primer plano Android no hace caso a ese pedido y la notificación se va sola
con el servicio.

### Salud: lo que le deja a Android cortar el servicio

[salud.py](../src/fiscalberry/android/salud.py) lee del sistema:

| Clave                        | Qué es                                              | Android |
| ---------------------------- | --------------------------------------------------- | ------- |
| `sin_restriccion_de_bateria` | el usuario dejó a la app "sin restricciones"        | todos   |
| `segundo_plano_restringido`  | batería "Restringida" en los ajustes de la app      | 9+      |
| `notificaciones`             | la app puede mostrar notificaciones                 | todos   |
| `arranque_rechazado`         | Android se negó a iniciar el servicio (lo anota el Java) | -  |

Cada valor es `True`, `False` o `None` (no se pudo saber; nunca cuenta como
problema). `problemas(salud)` devuelve los códigos de lo que está mal, del más
grave al menos: `segundo_plano`, `arranque_rechazado`, `notificaciones`.
`sin_restriccion_de_bateria` en `False` no es un problema: es como queda la app
al instalarla, y así funciona; se publica solo como dato para soporte. `abrir_ajuste(problema)` abre la pantalla de Android donde
se arregla (solo desde la pantalla de la app).

- El servicio la publica en `service_status.json` (clave `salud`) y deja una
  línea en el log al arrancar y cada vez que cambia: "Salud en Android: …
  Android puede cortar el servicio: …".
- La pantalla la lee al abrirse y al volver al frente, y muestra el aviso.
- Cuando el servicio ya corre borra `arranque_rechazado.json`: el rechazo
  queda en el log y deja de mostrarse como pendiente. Salvo que Android no lo
  tenga en primer plano: ese arranque no fue bueno (el Java dejó la marca a
  propósito), la marca queda y la pantalla la sigue mostrando.

### Logs

Cada proceso escribe su archivo, en `shared_prefs/Fiscalberry/logs/`:

| Archivo               | Quién                                          |
| --------------------- | ---------------------------------------------- |
| `fiscalberry.log`     | el servicio de impresión                       |
| `fiscalberry-ui.log`  | la pantalla                                    |

Antes los dos procesos escribían el mismo archivo y, cuando uno lo rotaba, lo
del otro se perdía. "Ver Logs", "Compartir" y el diagnóstico para soporte leen
los dos y los muestran juntos, ordenados por hora
(`fiscalberry_logger.readLogTail`). Un registro empieza donde está el formato
entero (fecha, `[rol:pid]` y nivel); cualquier otra línea, aunque empiece con
una fecha, es continuación del anterior y va pegada a él. En el escritorio
sigue habiendo un solo `fiscalberry.log`.

Aparte, en la carpeta privada de la app (`files/`, la que python-for-android
deja en `ANDROID_PRIVATE`):

| Archivo                       | Qué                                              |
| ----------------------------- | ------------------------------------------------ |
| `crash-servicio.log`          | lo que el servicio no pudo dejar en su log: errores nativos, y excepciones de antes de tener log |
| `crash-servicio.anterior.log` | la copia entera del último rastro que se pasó al log |
| `crash-pantalla.log`          | el error con el que la pantalla no llegó a abrir (`android/app/main.py`); el arranque siguiente lo pasa a `fiscalberry-ui.log` ("La vez anterior la pantalla se cerró por un error") y borra el archivo |

Van ahí y no con los logs porque esa carpeta se conoce sin importar nada del
proyecto, que es justo lo que puede estar fallando.

### Por qué se cayó

- **Excepciones sin atajar** del servicio (en el hilo principal o en
  cualquier otro, incluido un import que falla después de una actualización):
  van a `fiscalberry.log` con su traza.
- **Errores nativos** (una librería que revienta): `faulthandler` deja la pila
  de cada hilo en `crash-servicio.log`, empezando por la señal y el hilo que
  se cayó. El arranque siguiente la copia al log ("El proceso anterior del
  servicio se cayó y dejó este rastro"), guarda la copia entera y vacía el
  archivo. Lo hace apenas tiene log, antes del resto de los imports: si el que
  revienta es uno de esos, igual llega. Al log van hasta 30 mil caracteres; de
  un rastro más largo se conserva el principio y el final.
- **Excepciones de antes de tener log** (falla el import del que depende hasta
  la carpeta de los logs): van al mismo archivo y llegan al log igual, en el
  primer arranque que logre abrirlo.
- **Cuando se cuelga**: antes de terminar el proceso, `Autocontrol.java` le pide
  a `faulthandler` la pila de cada hilo. Llega al log igual que un error nativo,
  después de la línea "El servicio estaba colgado y se lo reinició".
- **Cuando lo mata Android** (Android 11+): al arrancar, el servicio le
  pregunta al sistema por qué terminó la vez anterior
  (`ActivityManager.getHistoricalProcessExitReasons`) y lo deja en el log: "La
  vez anterior el servicio terminó el …: Android lo cerró por falta de
  memoria". En Android 7 a 10 ese dato no existe.

Con eso, para un "dejó de imprimir a la noche" hay que buscar en "Ver Logs":
la línea de la vez anterior, la de salud, las de "Los servicios se
detuvieron", y si la CPU y el WiFi quedaron retenidos.

El **diagnóstico para soporte** (`common/support_report.py`) trae lo mismo sin
tener que leer el log, también cuando el servicio ya no corre: qué le deja a
Android cortarlo (si el servicio no publicó su salud, la lee del equipo), el
último arranque que Android rechazó, la línea de la vez anterior y el comienzo
del rastro de la última caída. No se manda nada de esto al servidor: llega a
soporte solo si alguien copia el diagnóstico o comparte el log.

### Lo que el código no puede resolver

"Forzar detención", los limpiadores de batería de cada fabricante (Xiaomi,
Huawei, Oppo, Vivo, algunos Samsung), la batería "Restringida" y el bloqueo
con PIN después de un corte de luz están explicados en
[android-google-play.md](android-google-play.md) ("Lo que ningún código de la
app resuelve"). La app solo puede avisar: la salud detecta la batería
restringida; los ajustes propios de cada
fabricante (inicio automático, apps protegidas) no se pueden leer ni abrir de
una forma que sirva en todos los equipos, y hay que configurarlos a mano al
instalar.

---

## 📚 Documentación Adicional

| Documento | Descripción |
| --------- | ----------- |
| [android-arquitectura.md](android-arquitectura.md) | Por qué está armado así, permisos y versión mínima |
| [android-google-play.md](android-google-play.md) | La variante de Google Play: vigía, build, pruebas y publicación |
| [conexion-y-estado-del-servicio.md](conexion-y-estado-del-servicio.md) | Socket.IO, el archivo de estado y qué muestra la pantalla |
| [rabbitmq_error_handling.md](rabbitmq_error_handling.md) | MQTT y el spooler |
| [Comandos_Basicos.md](Comandos_Basicos.md) | Comandos rápidos |

---

## 🔗 Archivos Críticos para Modificar

Al trabajar en Fiscalberry Android, estos son los archivos más importantes:

### Entry Points

- [src/main.py](../src/main.py)
- [src/main_headless.py](../src/main_headless.py)

### Android Específico

- [android/app/service.py](../src/fiscalberry/android/app/service.py)
- [android/headless/service.py](../src/fiscalberry/android/headless/service.py)
- [android/permissions.py](../src/fiscalberry/android/permissions.py)
- [android/salud.py](../src/fiscalberry/android/salud.py)

### UI (Kivy)

- [ui/fiscalberry_app.py](../src/fiscalberry/ui/fiscalberry_app.py)
- [ui/kv/](../src/fiscalberry/ui/kv)

### Core (compartido)

- [common/service_controller.py](../src/fiscalberry/common/service_controller.py)
- [common/Configberry.py](../src/fiscalberry/common/Configberry.py)
- [common/bluetooth_printer.py](../src/fiscalberry/common/bluetooth_printer.py)

### Configuración Build

- [buildozer.play.android.spec](../buildozer.play.android.spec)
- [p4a_hooks/play_manifest_hook.py](../p4a_hooks/play_manifest_hook.py)
- [android_src/](../android_src)
- [buildozer.ui.android.spec](../buildozer.ui.android.spec) (variante vieja)
- [buildozer.cli.android.spec](../buildozer.cli.android.spec)
