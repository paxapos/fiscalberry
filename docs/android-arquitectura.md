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
│  Java (android_src/): BootReceiver · FiscalberryService · Vigia (JobService)    │
│  • arranca el servicio al prender el equipo y tras una actualización            │
│  • cada 15 min revisa que el servicio siga vivo y lo levanta si murió           │
│  • si Android no deja iniciarlo, avisa «Fiscalberry no está imprimiendo»        │
└─────────────────────────────────────────────────────────────────────────────────┘
```

Tres reglas ordenan todo:

1. **Un solo dueño de las conexiones.** Solo el proceso del servicio abre
   Socket.IO y MQTT e imprime. La pantalla es una vista: lee el archivo de
   estado. Antes, durante la vinculación, la pantalla abría sus propias
   conexiones y podía quedar peleando con el servicio por el mismo client id.
2. **Una sola regla de reconexión.** Socket.IO y MQTT reintentan igual: de 1 a
   30 s con jitter, la espera se corta cuando Android avisa que volvió la red y
   las dos conexiones se reciclan si el equipo cambió de red. Ninguna librería
   reconecta por su cuenta y el servicio no se rinde nunca. Un Socket.IO que
   reconecta no toca un MQTT sano.
3. **El estado no miente.** «Conectado» es Socket.IO arriba y MQTT con la
   suscripción confirmada y la cola enlazada. La pantalla, la notificación y el
   diagnóstico de soporte salen del mismo archivo de estado.

## Las alternativas que se evaluaron

| Alternativa | Por qué no |
|---|---|
| **Reescribir la capa de conexión en Kotlin/Java** (cliente MQTT nativo en el servicio) | Los cortes que se encontraron estaban en nuestra lógica de reconexión y en cómo se usaba Android, no en el lenguaje. Un cliente nativo necesita el mismo servicio en primer plano, la misma exención de batería y el mismo vigía. Duplicaría el protocolo (escritorio en Python, Android en Kotlin) y el cliente Paho de Android está sin mantenimiento. |
| **Despertar al equipo por push (FCM)** en vez de tener una conexión | Los mensajes de alta prioridad que no muestran una notificación al usuario se despriorizan, y un ticket es exactamente eso. Además muchos equipos de punto de venta no traen los servicios de Google. |
| **WorkManager / tareas periódicas** en vez de servicio permanente | El mínimo es 15 minutos: sirve como vigía (así se usa), no para imprimir una comanda al instante. |
| **Reescribir la app entera nativa** | Meses de trabajo para volver al mismo diseño (servicio en primer plano + conexión persistente + exención de batería), que es el que usan todas las apps que necesitan entrega instantánea sin FCM. |
| **Mantener el diseño y endurecerlo** (lo que se hizo) | Ataca las causas reales, se prueba con la misma suite en escritorio y Android, y deja el camino abierto para simplificar después (ver «Lo que sigue»). |

## Qué mantiene vivo al servicio, capa por capa

| Capa | Qué resuelve |
|---|---|
| Servicio en primer plano `connectedDevice`, `sticky` | Android no lo trata como proceso en segundo plano y lo reinicia si lo mata. `connectedDevice` puede arrancar al prender el equipo y no tiene el tope de 6 h de `dataSync` (Android 15). |
| Exención de optimización de batería | Sin ella, en reposo (Doze) Android corta la red y, desde Android 12, **no deja volver a iniciar el servicio desde segundo plano**. Es la pieza de la que depende todo lo demás. La pantalla la pide después de vincular, explicando para qué, y avisa con un cartel mientras falte. |
| CPU retenida (wake lock parcial) y wifi en alto rendimiento | Con la pantalla apagada el equipo no se duerme con la conexión abierta. Se sueltan al desvincular. |
| Monitor de red (una consulta por segundo) | Volvió la red → se reintenta ya. Cambió la red → se reciclan los sockets, que quedaron muertos. |
| Keepalive de TCP y de MQTT, ping de Socket.IO | Una red que deja de responder sin avisar se nota en alrededor de un minuto como mucho. |
| `BootReceiver` | Arranca al prender el equipo y después de actualizar la app. |
| Vigía (`JobService` cada 15 min, persistente) | Si el servicio murió y Android no lo reinició (gestores de batería de fabricante), lo levanta; si no puede, notifica. |
| Notificación con estado y cartel en la pantalla | Si algo impide imprimir (falta un permiso, batería «Restringida», sin internet), alguien del local se entera sin abrir un log. |
| Spooler durable + confirmación al broker después de guardar | Un ticket no se pierde por un corte ni por un reinicio; lo que llega mientras el equipo está caído se imprime al volver. |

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
| `REQUEST_IGNORE_BATTERY_OPTIMIZATIONS` | Pedir la exención de batería | Diálogo del sistema, tras explicar |
| `BLUETOOTH_CONNECT`, `BLUETOOTH_SCAN` (`neverForLocation`) | Impresoras Bluetooth (Android 12+) | Diálogo «dispositivos cercanos» |
| `BLUETOOTH`, `BLUETOOTH_ADMIN` (`maxSdkVersion=30`) | Lo mismo en Android 11 o anterior | No |
| `BIND_JOB_SERVICE` (en el `<service>` del vigía) | Que solo el sistema pueda ejecutar el vigía | No |

Lo que **no** se pide a propósito: `SYSTEM_ALERT_WINDOW`, `SCHEDULE_EXACT_ALARM`,
`REQUEST_INSTALL_PACKAGES` (Play lo prohíbe: la app se actualiza por la tienda) y
`ACCESS_LOCAL_NETWORK` (recién hace falta al apuntar a Android 17 / API 37; ver
«Lo que sigue»).

Para Play Console hay que declarar el servicio en primer plano
(`connectedDevice`: mantiene la conexión con impresoras de red y Bluetooth) y
justificar la exención de batería (la función principal de la app —imprimir al
instante— se rompe sin ella). El paso a paso está en `android-google-play.md`.

## Versión mínima de Android

**Android 7.0 (API 24).** Es el piso real, no una elección conservadora:

- El Python 3.14 con el que se compila la variante de Play no soporta menos.
- La red por defecto y su estado validado (`getActiveNetwork`,
  `NetworkCapabilities`), el programador de trabajos que usa el vigía y el resto
  de las APIs que se usan existen desde API 23/24; lo posterior (canales de notificación
  en 26, restricción de segundo plano en 28, motivo de salida del proceso en 30,
  permisos de Bluetooth en 31, de notificaciones en 33, tipo de servicio en 34)
  va detrás de una guarda por versión.
- CI compila y prueba en emuladores de Android 7.0 (API 24), 11 (API 30) y
  16 (API 36).

Subir el piso a Android 8 (API 26) no agrega ninguna capacidad de conexión; solo
ahorraría algunas guardas. No se justifica mientras haya equipos con 7.x.

**«Funcionar al 100%» significa:** Android 7.0 o superior, exención de batería
concedida, notificaciones permitidas y el equipo enchufado. Con el equipo
enchufado Android no entra en reposo; a batería y con la pantalla apagada, desde
Android 14 ningún modo de retención del wifi evita que el sistema baje su
consumo, y una comanda puede demorar unos segundos más.

### La variante vieja (APK de GitHub Releases)

`buildozer.ui.android.spec` (Android 5.1+, python-for-android de 2024, Python
3.11) **no llega al 100% y no puede llegar**: no tiene el código Java de
arranque, vigía ni avisos, así que después de reiniciar el equipo o de que
Android mate el servicio no vuelve hasta que alguien abre la app. Recibe las
mejoras de conexión, que son Python compartido, pero no las de ciclo de vida.
Lo recomendado es congelarla (solo arreglos de seguridad) y llevar la flota a la
variante de Play. Qué hacer con los equipos en Android 5.1 y 6 es una decisión
de negocio: no hay forma de darles el mismo nivel de servicio.

## Lo que ningún código resuelve

- **Gestores de batería de fabricantes** (Xiaomi, Huawei, Samsung, etc.) que
  matan apps por debajo de la API pública. La exención y el vigía cubren la
  mayoría de los casos; el resto se resuelve en los ajustes del equipo
  («inicio automático», «sin restricciones»).
- **«Forzar detención»** desde los ajustes: Android no vuelve a iniciar nada
  hasta que alguien abra la app.
- **Batería en «Restringida»**: Android descarta el arranque del servicio sin
  dar error. La pantalla lo muestra como problema con un botón a los ajustes.
- **Cortes mudos**: una red que deja de responder sin cerrar la conexión se
  detecta en 35 a 60 s (medido en escritorio contra servidores de prueba).
  Durante ese lapso el estado todavía dice
  «conectado»; los tickets no se pierden, llegan al reconectar.

## Lo que sigue (no es deuda de este trabajo, son decisiones)

- **Un solo transporte.** Hoy MQTT no puede arrancar sin que Socket.IO traiga
  las credenciales del broker, que por regla no se guardan en disco. Si el
  servidor entregara esas credenciales por HTTPS al vincular (o si se acepta
  guardarlas cifradas con el Keystore de Android), MQTT podría reconectar solo
  y Socket.IO dejaría de ser un punto único de falla.
- **Enlace de la cola del lado del servidor**, para sacar del equipo el paso
  AMQP (puerto 5672) que hoy hace al suscribirse.
- **Presencia real**: que «en línea» en el panel salga de MQTT (último deseo) y
  no solo de Socket.IO, y que el servidor reciba la salud del equipo (exención
  de batería, motivo de la última caída) que hoy solo queda en el log.
- **API 37**: al apuntar a Android 17 hará falta declarar `ACCESS_LOCAL_NETWORK`
  para hablar con impresoras de la red local.
