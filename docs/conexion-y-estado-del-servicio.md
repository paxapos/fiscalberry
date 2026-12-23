# Conexión con el servidor y estado del servicio

Cómo el servicio de impresión mantiene su conexión de Socket.IO, cuándo la
recicla y qué publica para que la pantalla sepa en qué anda.

MQTT (por donde llegan los trabajos de impresión) tiene su propio documento:
[rabbitmq_error_handling.md](rabbitmq_error_handling.md).

## Quién hace qué

| Pieza | Archivo | Qué hace |
| ----- | ------- | -------- |
| `ConexionSio` | `common/conexion_sio.py` | Una conexión de Socket.IO, de principio a fin. No reintenta. |
| `FiscalberrySio` | `common/fiscalberry_sio.py` | El canal del servicio: atiende `command`, `adopt` y `start_rabbit`. Cada `start()` es un intento. |
| `ServiceController` | `common/service_controller.py` | Reintenta, mira la red, decide cuándo reciclar y publica el estado. |
| `EscuchaDeAdopcion` | `common/escucha_de_adopcion.py` | La conexión de la pantalla de vinculación (y del CLI) mientras el equipo no está vinculado. |

La librería de Socket.IO se usa con su reconexión propia apagada
(`reconnection=False`). Su reconexión esperaba la confirmación del namespace un
solo segundo en cada reintento y, contra un servidor que tarda más que eso, no
volvía a conectar nunca. Ahora hay un solo lugar que reintenta, y cada intento
es igual al primero.

## Una conexión

- Cada intento crea un cliente nuevo y espera hasta **15 s** la confirmación
  del namespace `/paxaprinter` (`ESPERA_DEL_NAMESPACE`).
- Los pedidos HTTP del cliente (el handshake y el modo *polling*) tienen un
  tope de **10 s** (`ESPERA_DE_PEDIDOS`).
- Al conectar se deja en el log por qué transporte quedó:
  `Socket.IO conectado por websocket` o `... por polling`. *Polling* funciona,
  pero es más lento y gasta más; si un equipo queda siempre en *polling*, hay
  algo en el medio (proxy, certificados) que no deja subir a websocket.
- Cerrar una conexión nunca bloquea a quien lo pide. El saludo de despedida al
  servidor se intenta en un hilo aparte durante **3 s** como mucho
  (`ESPERA_DE_CIERRE`): con la red caída, la librería puede tardar más de 40 s
  en devolver el control.
- Nunca hay dos conexiones del servicio a la vez: mientras una se está
  cerrando, `start()` devuelve su hilo en lugar de abrir otra.

## Reintentos

El hilo `socketio-reintentos` del `ServiceController` conecta, espera a que la
conexión termine, hace una pausa y vuelve a conectar. **No hay un máximo de
intentos**: el servicio no termina solo por fallos de conexión.

- La pausa la da `common/reintentos.py`: de 1 a 30 s, creciendo de a doble y
  con jitter. Es la misma regla que usa MQTT.
- La escala vuelve a 1 s solo después de una conexión que duró **60 s** o más
  (`CONEXION_ESTABLE_SECONDS`). Un servidor que acepta y corta enseguida sigue
  recibiendo intentos cada vez más espaciados.

## Cuando cambia la red

El bucle de `start()` da una vuelta por segundo y le pregunta al monitor de red
(`common/monitor_de_red.py`) si hubo novedades. Actúa solo cuando hay una:

| Novedad | Socket.IO | MQTT |
| ------- | --------- | ---- |
| Volvió la red | Corta la pausa en curso y reintenta ya. | `adelantar_reintento()` |
| Cambió la red (otra wifi, de wifi a datos) | Cierra la conexión y arma una nueva: el socket de la red anterior está muerto aunque parezca abierto. | `reconectar()` |

Cuando el equipo se queda sin red, queda una línea en el log.

## Cuándo se recicla Socket.IO

La configuración del broker MQTT llega solo por `start_rabbit`, y el servidor
lo manda al conectar. Por eso hay dos casos en los que el servicio cierra un
Socket.IO que anda para volver a conectarlo:

1. **El broker rechazó las credenciales** (`necesita_credenciales()` de MQTT).
   Hacen falta unas nuevas.
2. **Pasaron 30 s conectado y el servidor no mandó `start_rabbit`** por esa
   conexión (`SEGUNDOS_SIN_START_RABBIT`). Solo en un equipo vinculado: a uno
   sin vincular el servidor no se lo manda.

Cada caso tiene su propio espaciado: 30 s entre los dos primeros reciclados,
después 60, 120, 240 y de ahí en más cada 300 s (5 minutos), sin tope de
intentos. Cuando el problema se resuelve, el espaciado vuelve a empezar, pero
nunca pasan menos de 30 s entre dos reciclados por el mismo motivo.

Que MQTT esté caído por cualquier otro motivo (broker reiniciando, sin ruta)
**no** recicla Socket.IO: MQTT reintenta solo con las credenciales que ya
tiene.

## `start_rabbit`

- Se aplica fuera del hilo de Socket.IO (hilo `mqtt-config`), llamando a
  `rabbit_handler.configurar(data, cola)`.
- De a uno. Si llegan varios mientras se aplica uno, al terminar se aplica solo
  el más nuevo.
- Se ignora si llega por una conexión que ya se cerró o después de pedir la
  detención. Al detener, primero se espera a la configuración en curso y
  después se detiene MQTT, así no vuelve a levantarse.

## Arranque

1. Candado de instancia única.
2. Primera publicación del estado (`fase: iniciando`).
3. Discover, actualizador, spooler y heartbeat.
4. **Solo si el equipo no está vinculado**: espera a que termine el discover
   (hasta 35 s) antes de conectar Socket.IO, publicando `fase: registrando`.
   Los dos crean el registro del equipo en el servidor si no existe, y
   lanzados a la vez lo duplicaban. Un equipo vinculado ya tiene su registro y
   conecta sin esperar.
5. Reintentos de Socket.IO y bucle de una vuelta por segundo, hasta que pidan
   detener.

### Reinicio pedido

`ServiceController.solicitar_reinicio(motivo)` detiene los servicios y deja
anotado que fue a pedido. Quien corre `start()` en un bucle (el servicio de
Android) pregunta con `consumir_reinicio_solicitado()`: si devuelve verdadero,
vuelve a arrancar enseguida, sin la espera que aplica cuando `start()` termina
por un error. El pedido se consume una sola vez.

## El archivo de estado

`service_status.json`, en la carpeta del `config.ini`. Lo escribe el servicio y
lo lee la pantalla, que en Android corre en otro proceso.

Se escribe desde que empieza `start()` hasta que termina, incluidas la espera
del discover y las pausas entre reintentos: como mucho cada 5 s, y en la vuelta
siguiente (1 s) cuando cambia la fase o el estado de alguna conexión. Lo
escribe el mismo hilo que da las vueltas, así que un `ts` que deja de avanzar
significa que el servicio está colgado o muerto. Al detener el servicio el
archivo se borra.

| Clave | Qué trae |
| ----- | -------- |
| `ts` | Cuándo se escribió (epoch, segundos). |
| `pid` | El proceso que lo escribió. |
| `fase` | Ver abajo. |
| `sio_connected` | Socket.IO conectado. |
| `mqtt_connected` | MQTT conectado y suscripto (`esta_conectado()`). |
| `sio` | `conectado`, `desde`, `transporte`, `reconexiones`, `ultimo_error`, `proximo_intento_en`. |
| `mqtt` | El `estado()` de MQTT: `estado`, `desde`, `ultimo_error`, `proximo_intento_en`, `reconexiones`, `ultimo_mensaje`. `null` si no se pudo leer. |
| `red` | `true`, `false` o `null` si el sistema no informa. |
| `printer_problems`, `pending_jobs` | Estado de impresión. |
| otras | Lo que se registre con `agregar_al_estado(clave, proveedor)`. |

`fase`:

| Valor | Cuándo |
| ----- | ------ |
| `iniciando` | Arrancando: todavía no intentó conectar. |
| `registrando` | Equipo sin vincular, esperando al discover. |
| `conectando` | Hay un intento de Socket.IO en curso. |
| `conectado` | Socket.IO conectado. |
| `reintentando` | En la pausa entre dos intentos; `sio.proximo_intento_en` dice cuántos segundos faltan. |

En `sio`:

- `desde`: cuándo conectó o se cayó por última vez (epoch). `null` si nunca
  conectó.
- `transporte`: `websocket` o `polling`; `null` sin conexión.
- `reconexiones`: conexiones logradas en este proceso después de la primera.
- `ultimo_error`: por qué falló o se cayó la última vez; `null` una vez que
  vuelve a conectar.

`agregar_al_estado(clave, proveedor)`: `proveedor()` se llama en cada
escritura, desde el hilo de `start()`, y tiene que devolver algo que se pueda
escribir como JSON. Si falla o devuelve otra cosa, ese dato no se publica (y
queda una línea de depuración en el log); el resto sí. Un proveedor no puede
pisar las claves de la tabla.

### Lectura

`read_status()` devuelve `None` (y la pantalla lo muestra como servicio caído)
si el archivo no existe, si su `ts` tiene más de 20 s, o si su `ts` está más de
2 s en el futuro. Lo último pasa cuando se corrige la hora del equipo hacia
atrás: sin ese control, un archivo viejo se vería como recién escrito durante
todo el tiempo que se haya atrasado el reloj.

## La pantalla de vinculación

Mientras el equipo no está vinculado, `EscuchaDeAdopcion` mantiene una conexión
de Socket.IO para recibir `start_rabbit`, que trae a qué tenant quedó asignado
el equipo.

- `iniciar()` y `detener()` vuelven enseguida.
- Reintenta con la misma regla de pausas, hasta que la detienen o el equipo
  queda vinculado.
- Al recibir el mensaje solo guarda los datos
  (`config_del_servidor.persistir`). No crea un cliente MQTT ni un spooler: en
  Android eso es del servicio, que corre en otro proceso, y dos clientes MQTT
  con el mismo identificador se desconectan uno al otro.
- Cuando el equipo queda vinculado, se cierra sola: el servicio va a conectar
  con el mismo uuid.

## Certificados

En Android, Python no trae los certificados raíz del sistema: no existen ni el
archivo ni la carpeta que OpenSSL busca por defecto. Sin ellos falla la
verificación TLS de todo lo que no trae su propia lista; en Socket.IO eso se
veía como una conexión que nunca subía de *polling* a websocket.

`common/certificados.preparar()` se llama al importar el paquete, antes de
cualquier import de red. En Android, si `SSL_CERT_FILE` no está definida y
OpenSSL no encuentra certificados, la apunta a la lista de `certifi`. En
escritorio no cambia nada.

Al arrancar el servicio deja en el log qué certificados usa:
`Certificados raíz para TLS: ...`.

## Detención

`stop()`, `_stop_services_only()` y las señales `SIGINT`/`SIGTERM` siguen el
mismo orden: actualizador, heartbeat, spooler (espera al trabajo en vuelo), y
recién después se cierran las conexiones y se borra el archivo de estado.
Cada paso tiene un tope de tiempo. Con una señal, la detención corre en un hilo
aparte y el proceso termina cuando acaba.
