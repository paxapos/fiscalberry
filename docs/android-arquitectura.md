# Fiscalberry en Android: arquitectura, permisos y versión mínima

Este documento explica **por qué** Fiscalberry en Android está armado como está,
qué permisos pide y para qué, y desde qué versión de Android funciona completo.
El detalle de cada parte está en:

- [`conexion-y-estado-del-servicio.md`](conexion-y-estado-del-servicio.md): cómo
  se conectan y reconectan Socket.IO y MQTT y qué publica el archivo de estado.
- [`FISCALBERRY_ANDROID_CONTEXT.md`](FISCALBERRY_ANDROID_CONTEXT.md): el servicio,
  la pantalla, la notificación, los logs y el rastro de caídas.
- [`android-google-play.md`](android-google-play.md): la variante para Google
  Play, el vigía, el build y qué declarar en Play Console.

## Qué tiene que garantizar

Un equipo vinculado tiene que recibir e imprimir comandas todo el día sin que
nadie lo mire. Para eso necesita dos conexiones permanentes:

- **Socket.IO** con el servidor de PaxaPos: canal de control. Por ahí llegan la
  vinculación, los comandos remotos y, en cada conexión, los datos del broker.
- **MQTT** con RabbitMQ: por ahí llegan los tickets, con sesión persistente y
  QoS 1 (lo que se publica mientras el equipo está caído llega cuando vuelve).

En Android el problema no es conectarse: es **seguir conectado** con la pantalla
apagada, la app en segundo plano, el wifi que va y viene y un sistema que mata
procesos para ahorrar batería.

## La arquitectura

```
┌────────────────────────── App com.paxapos.fiscalberry ──────────────────────────┐
│                                                                                 │
│  Proceso de la pantalla (Kivy)            Proceso del servicio (Python)         │
│  ───────────────────────────────          ─────────────────────────────────     │
│  • Muestra el estado y los avisos         • Servicio en primer plano            │
│  • Pide permisos                            (tipo connectedDevice)              │
│  • Vinculación (QR)                       • Socket.IO + MQTT + reintentos       │
│  • NO abre MQTT ni imprime                • Spooler durable (sqlite) e impresión│
│          ▲                                • Monitor de red, CPU y wifi retenidos│
│          │ lee                                      │ escribe cada ≤5 s         │
│          └──────── service_status.json ◄────────────┘                           │
│                    config.ini (compartido, con candado entre procesos)          │
│                                                                                 │
│  Java (android_src/): BootReceiver · FiscalberryService · Vigia ·               │
│                        Despertador · Autocontrol                                │
│  • arranca el servicio al prender el equipo y tras una actualización            │
│  • si el servicio se cuelga, termina su proceso para que Android lo reinicie    │
│  • cada 15 min revisa que el servicio siga vivo y lo levanta si murió           │
│  • si Android no deja iniciarlo, avisa y ofrece «Reanudar»                      │
└─────────────────────────────────────────────────────────────────────────────────┘
```

Tres reglas ordenan todo:

1. **Un solo dueño de las conexiones.** Solo el proceso del servicio abre MQTT
   e imprime, y con el equipo vinculado también es el único que abre Socket.IO.
   La pantalla es una vista: lee el archivo de estado. Hay una excepción:
   mientras el equipo no está vinculado y el servicio no corre, la pantalla
   mantiene una conexión de Socket.IO solo para recibir la vinculación, y la
   cierra al vincularse (ver «La pantalla de vinculación» en
   [`conexion-y-estado-del-servicio.md`](conexion-y-estado-del-servicio.md#la-pantalla-de-vinculación)).
   Antes abría también MQTT y podía quedar peleando con el servicio por el
   mismo client id.
2. **Una sola regla de reconexión.** Socket.IO y MQTT reintentan igual: de 1 a
   30 s con jitter, la espera se corta cuando Android avisa que volvió la red y
   las dos conexiones se reciclan si el equipo cambió de red. Ninguna librería
   reconecta por su cuenta y el servicio no se rinde nunca. Un Socket.IO que
   reconecta no toca un MQTT sano.
3. **El estado no miente.** La pantalla, la notificación y el diagnóstico de
   soporte salen del mismo archivo de estado, pero no contestan lo mismo:

   - **Pantalla en verde** («Listo para imprimir»): Socket.IO conectado y MQTT
     suscripto y sin `ultimo_error` (con la cola enlazada).
   - **Notificación «Listo para imprimir»**: solo MQTT suscripto y sin
     `ultimo_error`, porque por ahí llegan los tickets. Con Socket.IO caído, o
     sin red mientras MQTT todavía no lo notó, la pantalla dice «Reconectando
     con el servidor…» o «Sin internet» y la notificación sigue diciendo que
     está listo.
   - **En el archivo**, `fase: conectado` habla solo de Socket.IO, y
     `mqtt_connected: true` no dice si la cola está enlazada: eso lo dice
     `mqtt.ultimo_error`.

## Las alternativas que se evaluaron

| Alternativa | Por qué no |
|---|---|
| **Reescribir la capa de conexión en Kotlin/Java** (cliente MQTT nativo en el servicio) | Los cortes que se encontraron estaban en nuestra lógica de reconexión y en cómo se usaba Android, no en el lenguaje. Un cliente nativo necesita el mismo servicio en primer plano y el mismo vigía. Duplicaría el protocolo (escritorio en Python, Android en Kotlin) y el cliente Paho de Android está sin mantenimiento. |
| **Despertar al equipo por push (FCM)** en vez de tener una conexión | Los mensajes de alta prioridad que no muestran una notificación al usuario se despriorizan, y un ticket es exactamente eso. Además muchos equipos de punto de venta no traen los servicios de Google. |
| **WorkManager / tareas periódicas** en vez de servicio permanente | El mínimo es 15 minutos: sirve como vigía (así se usa), no para imprimir una comanda al instante. |
| **Reescribir la app entera nativa** | Meses de trabajo para volver al mismo diseño (servicio en primer plano + conexión persistente), que es el que usan todas las apps que necesitan entrega instantánea sin FCM. |
| **Mantener el diseño y endurecerlo** (lo que se hizo) | Ataca las causas reales, se prueba con la misma suite en escritorio y Android, y deja el camino abierto para simplificar después (ver «Lo que sigue»). |

## Qué mantiene vivo al servicio, capa por capa

| Capa | Qué resuelve |
|---|---|
| Servicio en primer plano `connectedDevice`, `sticky` | Android no lo trata como proceso en segundo plano y, si el proceso muere, lo reinicia él mismo en segundos. Ese reinicio está permitido aunque la app esté en segundo plano, sin que el usuario haya tocado ningún ajuste (probado en Android 7, 11 y 16). `connectedDevice` puede arrancar al prender el equipo y no tiene el tope de 6 h de `dataSync` (Android 15). |
| Autocontrol (`Autocontrol.java`) | Android reinicia un servicio que muere, no uno que se cuelga. Python avisa en cada vuelta que sigue avanzando; si pasa cinco minutos sin hacerlo, un hilo de Java termina el proceso y Android lo reinicia. Dónde estaba cada hilo queda en el log. |
| Hilos vigilados | El bucle del servicio relanza el hilo de Socket.IO, el de MQTT o el de impresión si alguno muere. |
| CPU retenida (wake lock parcial) y wifi en alto rendimiento | Con la pantalla apagada el equipo no se duerme con la conexión abierta. Se sueltan al desvincular. |
| Monitor de red (una consulta por segundo, desde Android 6.0) | Volvió la red → se reintenta ya. Cambió la red → se reciclan los sockets, que quedaron muertos. |
| Keepalive de TCP y de MQTT, ping de Socket.IO | Una red que deja de responder sin avisar se nota en alrededor de un minuto como mucho ([cuánto tarda en cada caso](conexion-y-estado-del-servicio.md#lo-que-el-sistema-no-avisa)). |
| `BootReceiver` | Arranca al prender el equipo y después de actualizar la app. |
| Despertador (alarma inexacta, sin permisos) | Si el servicio muere con la pantalla apagada, el equipo se duerme antes de que Android lo reinicie (cuenta la demora con un reloj que se frena con la CPU). El servicio vivo va posponiendo la alarma; si muere, suena a los 3 a 5 min y mantiene despierto al equipo 45 s, hasta cinco veces. |
| Vigía (`JobService` cada 15 min, persistente) | Si el servicio murió y Android no lo reinició (gestores de batería de fabricante), lo levanta. Desde Android 12, con la app en segundo plano no puede: notifica. |
| Botón «Reanudar» en ese aviso | Vuelve a iniciar el servicio con un toque, sin abrir la app: tocar una notificación es de los pocos casos en que Android 12+ lo permite. Con la batería «Restringida» no sale: ahí hay que cambiar el ajuste. |
| Botón «Detener servicio» | Lo contrario de todo lo anterior, y Google Play lo exige: detenido desde la app, ninguna de estas capas lo vuelve a iniciar hasta que toquen «Iniciar servicio» o se reinicie el equipo ([cómo funciona](conexion-y-estado-del-servicio.md#detenerlo-en-android)). |
| Notificación con estado y cartel en la pantalla | Si algo impide imprimir (falta un permiso, batería «Restringida», sin internet), alguien del local se entera sin abrir un log. |
| Spooler durable + confirmación al broker después de guardar | Un ticket no se pierde por un corte ni por un reinicio; lo que llega mientras el equipo está caído se imprime al volver. |

### La batería y el reposo

La app **no pide** el permiso «sin restricciones de batería»
(`REQUEST_IGNORE_BATTERY_OPTIMIZATIONS`): Google Play lo acepta en muy pocos
casos, dependía de que alguien tocara «Permitir», y no hace falta.

- **Durante el reposo (Doze)** un servicio en primer plano conserva la red y la
  CPU que tenga retenida. La documentación de Android solo lo garantiza con ese
  permiso, y algunos fabricantes son más estrictos.
- **Si el proceso muere** con la app en segundo plano, el reinicio lo hace
  Android y no cuenta como un inicio en segundo plano, que es lo que Android 12
  prohíbe. Lo prohibido es iniciarlo de cero: por eso el vigía, desde Android
  12, solo puede avisar y ofrecer «Reanudar».

La prueba en emulador de la CI corre entera sin ese permiso: mata el servicio
varias veces en segundo plano, lo cuelga, y lo deja en reposo profundo.

Ante un «de noche deja de imprimir», lo primero que hay que mirar es si el
proceso murió y no volvió: la causa queda en el log (ver
[«Por qué se cayó»](FISCALBERRY_ANDROID_CONTEXT.md#por-qué-se-cayó)).

## Permisos

Variante de Google Play (`buildozer.play.android.spec`). Ninguno es de ubicación,
almacenamiento, cámara ni contactos.

| Permiso | Para qué | ¿Lo ve el usuario? |
|---|---|---|
| `INTERNET` | Socket.IO, MQTT, impresoras de red | No |
| `ACCESS_NETWORK_STATE` | Saber si hay red y cuándo cambia, para reconectar al instante | No |
| `ACCESS_WIFI_STATE`, `CHANGE_WIFI_STATE` | Retener el wifi despierto con la pantalla apagada | No |
| `CHANGE_NETWORK_STATE` | Requisito de Android 14+ para un servicio `connectedDevice` | No |
| `WAKE_LOCK` | Que el equipo no se duerma con las conexiones abiertas | No |
| `FOREGROUND_SERVICE`, `FOREGROUND_SERVICE_CONNECTED_DEVICE` | El servicio de impresión permanente (Android 9+ / 14+) | Notificación fija |
| `POST_NOTIFICATIONS` | La notificación del servicio y el aviso «no está imprimiendo» (Android 13+) | Diálogo |
| `RECEIVE_BOOT_COMPLETED` | Arrancar al prender el equipo; lo necesita también el vigía | No |
| `BLUETOOTH_CONNECT`, `BLUETOOTH_SCAN` (`neverForLocation`) | Impresoras Bluetooth (Android 12+) | Diálogo «dispositivos cercanos» |
| `BLUETOOTH`, `BLUETOOTH_ADMIN` (`maxSdkVersion=30`) | Lo mismo en Android 11 o anterior | No |
| `BIND_JOB_SERVICE` (en el `<service>` del vigía) | Que solo el sistema pueda ejecutar el vigía | No |

Lo que **no** se pide a propósito: `SYSTEM_ALERT_WINDOW`, `SCHEDULE_EXACT_ALARM`,
`REQUEST_IGNORE_BATTERY_OPTIMIZATIONS` (ver «La batería y el reposo»),
`REQUEST_INSTALL_PACKAGES` (Play lo prohíbe: la app se actualiza por la tienda) y
`ACCESS_LOCAL_NETWORK` (recién hace falta al apuntar a Android 17 / API 37; ver
«Lo que sigue»).

Para Play Console hay que declarar el servicio en primer plano
(`connectedDevice`: mantiene la conexión con impresoras de red y Bluetooth). El paso a paso está en `android-google-play.md`.

### Impresoras USB

Una impresora enchufada por USB al equipo se usa con la API de Android
(`common/usb_android_printer.py`), no con libusb: el APK no lo trae y Android no
deja abrir un dispositivo USB sin pasar por el sistema.

- **En el servidor** se carga con el driver «USB» y sus `idVendor` e
  `idProduct`, igual que en Linux (`out_ep` es opcional). Los números quedan en
  el log al abrir la app: `Impresora USB conectada: idVendor 0fe6, idProduct
  811e (permiso de Android: falta)`. Los dispositivos que no se anuncian como
  impresora figuran como `Otro dispositivo USB conectado`, con sus números, y
  se pueden cargar igual: el ticket va por la primera salida de datos que tenga.
- **El permiso** no es de los del manifiesto: lo da el usuario en un cartel de
  Android, por dispositivo. La app lo pide al abrir, y también el intento de
  impresión que se encuentra sin él (el ticket falla con «no tiene permiso para
  usar la impresora USB» y sale en el intento siguiente si lo aceptaron).
- **Android olvida el permiso** cuando se desenchufa la impresora o se reinicia
  el equipo: hay que volver a aceptar el cartel. Que quede dado para siempre
  necesita declarar el dispositivo en el manifiesto; no está hecho.
- **No se pudo probar sin el aparato:** los emuladores no tienen impresoras USB.
  Los tests (`tests/test_usb_android.py`) usan un USB de mentira con los mismos
  métodos que el de Android.

## Versión mínima de Android

**Android 7.0 (API 24).** Es el piso real, no una elección conservadora:

- El Python 3.14 con el que se compila la variante de Play no soporta menos.
- La red por defecto y su estado validado (`getActiveNetwork`,
  `NetworkCapabilities`), el programador de trabajos que usa el vigía y el resto
  de las APIs que se usan existen desde API 23/24; lo posterior (canales de notificación
  en 26, restricción de segundo plano en 28, motivo de salida del proceso en 30,
  permisos de Bluetooth en 31, de notificaciones en 33) va detrás de una guarda
  por versión. El tipo del servicio en primer plano (obligatorio desde Android
  14) no tiene guarda en el código: se declara en el manifest, las versiones
  que no lo conocen lo ignoran y el build se corta si falta
  (`p4a_hooks/play_manifest_hook.py`).
- CI compila y prueba en emuladores de Android 7.0 (API 24), 11 (API 30) y
  16 (API 36).

Subir el piso a Android 8 (API 26) no agrega ninguna capacidad de conexión; solo
ahorraría algunas guardas. No se justifica mientras haya equipos con 7.x.

**«Funcionar al 100%» significa:** Android 7.0 o superior, notificaciones
permitidas y el equipo enchufado. Con el equipo
enchufado Android no entra en reposo; a batería y con la pantalla apagada, desde
Android 14 ningún modo de retención del wifi evita que el sistema baje su
consumo, y una comanda puede demorar unos segundos más.

### La variante vieja (APK de GitHub Releases)

`buildozer.ui.android.spec` (Android 5.1+, python-for-android de 2024, Python
3.11) **no llega al 100% y no puede llegar**: no tiene el código Java de
arranque, vigía ni avisos.

- **Después de reiniciar el equipo** no imprime hasta que alguien abre la app,
  en cualquier versión de Android.
- **Si Android mata el servicio**, casi siempre lo reinicia él mismo. Las veces
  que no, no vuelve hasta que alguien abre la app.
- **Si el servicio se cuelga**, nadie lo reinicia.
- **En ningún caso avisa** que dejó de imprimir.

Recibe las mejoras de conexión, que son Python compartido, pero no las de ciclo
de vida. En Android 5.1 tampoco reacciona a los cambios de red: el monitor usa
una consulta que existe desde Android 6.0, así que ahí la reconexión depende
solo de los keepalive y de los reintentos (y el estado publica `red: null`).

Lo recomendado es congelarla (solo arreglos de seguridad) y llevar la flota a la
variante de Play. Qué hacer con los equipos en Android 5.1 y 6 es una decisión
de negocio: no hay forma de darles el mismo nivel de servicio.

## Lo que ningún código resuelve

- **Gestores de batería de fabricantes** (Xiaomi, Huawei, Samsung, etc.) que
  matan apps por debajo de la API pública. El reinicio de Android y el vigía
  cubren la mayoría de los casos; el resto se resuelve en los ajustes del equipo
  («inicio automático», «sin restricciones»).
- **«Forzar detención»** desde los ajustes: Android no vuelve a iniciar nada
  hasta que alguien abra la app.
- **Batería en «Restringida»**: Android descarta el arranque del servicio sin
  dar error. La pantalla lo muestra como problema con un botón a los ajustes.
- **Cortes mudos**: una red que deja de responder sin cerrar la conexión tarda
  en notarse, hasta alrededor de un minuto en el peor caso. Los tiempos están
  en una sola tabla, en
  [«Lo que el sistema no avisa»](conexion-y-estado-del-servicio.md#lo-que-el-sistema-no-avisa).
  Durante ese lapso el estado todavía dice «conectado»; los tickets no se
  pierden, llegan al reconectar.

## Lo que sigue (no es deuda de este trabajo, son decisiones)

- **Un solo transporte.** Hoy MQTT no puede arrancar sin que Socket.IO traiga
  las credenciales del broker, que por regla no se guardan en disco. Si el
  servidor entregara esas credenciales por HTTPS al vincular (o si se acepta
  guardarlas cifradas con el Keystore de Android), MQTT podría reconectar solo
  y Socket.IO dejaría de ser un punto único de falla.
- **Enlace de la cola del lado del servidor**, para sacar del equipo el paso
  AMQP (puerto 5672) que hoy hace al suscribirse.
- **Presencia real**: que «en línea» en el panel salga de MQTT (último deseo) y
  no solo de Socket.IO, y que el servidor reciba la salud del equipo (batería
  restringida, motivo de la última caída) que hoy solo queda en el log.
- **API 37**: al apuntar a Android 17 hará falta declarar `ACCESS_LOCAL_NETWORK`
  para hablar con impresoras de la red local.
