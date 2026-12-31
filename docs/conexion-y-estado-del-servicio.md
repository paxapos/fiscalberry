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

- Cada intento crea un cliente nuevo. El saludo tiene dos partes, cada una con
  su tope:
  - Abrir el transporte: resolver el nombre, el pedido HTTP, abrir el
    websocket y probarlo. Cada pedido tiene un tope de **10 s**
    (`ESPERA_DE_PEDIDOS`) y el conjunto, de **30 s** (`ESPERA_DEL_SALUDO`).
    Si vence queda `el servidor no respondió al saludo en 30 s`.
  - La confirmación del namespace `/paxaprinter`: hasta **15 s**
    (`ESPERA_DEL_NAMESPACE`). Si vence queda
    `el servidor no confirmó la conexión en 15 s`.
- Ninguna de esas esperas depende de que la librería devuelva el control. Su
  `connect()` no se puede interrumpir y, cuando el namespace no se confirma,
  despide al servidor sin tope de tiempo (se midieron de 20 a 47 s). Por eso
  corre en un hilo aparte (`sio-saludo`) y la confirmación del namespace la
  espera `ConexionSio`. Si piden cerrar en medio del saludo, o vence su tope,
  ese hilo queda solo: cuando la librería vuelve, cierra lo que haya abierto.
- Al conectar se deja en el log por qué transporte quedó:
  `Socket.IO conectado por websocket` o `... por polling`. *Polling* funciona,
  pero es más lento y gasta más; si un equipo queda siempre en *polling*, hay
  algo en el medio (proxy, certificados) que no deja subir a websocket.
- Cerrar una conexión nunca bloquea a quien lo pide, en ningún momento del
  intento. La despedida al servidor se intenta en un hilo aparte durante
  **3 s** como mucho (`ESPERA_DE_CIERRE`): con la red caída, la librería puede
  tardar más de 40 s en devolver el control. Si el servidor no contesta en ese
  plazo, se corta el socket del websocket por debajo y los hilos de la librería
  terminan enseguida. Por *polling* no hay un socket que cortar: esos hilos
  salen solos cuando vence su pedido (hasta 30 s), sin frenar a nadie.
- El servicio no abre un intento mientras el anterior no terminó: `start()`
  devuelve el hilo en curso. Como cerrar tarda 3 s como mucho, eso es lo más
  que puede demorar el intento siguiente.
- El websocket se abre con keepalive de TCP (primer sondeo a los 10 s sin
  tráfico, después cada 5 s, 3 sondeos) y un tope de 20 s para datos sin acuse
  (`TCP_USER_TIMEOUT`). Sirve para el enlace que muere sin avisar; ver "Cuando
  cambia la red". Las opciones que el sistema no acepta se dejan afuera.

## Reintentos

El hilo `socketio-reintentos` del `ServiceController` conecta, espera a que la
conexión termine, hace una pausa y vuelve a conectar. **No hay un máximo de
intentos**: el servicio no termina solo por fallos de conexión.

- La pausa la da `common/reintentos.py`: de 1 a 30 s, creciendo de a doble y
  con jitter. Es la misma regla que usa MQTT.
- La pausa se cuenta **desde que empezó el intento** que falló sin conectar,
  no desde que terminó de fallar. Contra una red que se traga los paquetes un
  intento tarda 10 s o más en darse por vencido (hasta 30 s el de MQTT); ese
  tiempo ya es espera. Así, entre el comienzo de un intento y el del siguiente
  nunca pasan más de 30 s, y cuando la red vuelve el equipo se reconecta en ese
  plazo. Tras el corte de una conexión que andaba, la pausa va desde el corte.
- La escala vuelve a 1 s solo después de una conexión que duró **60 s** o más
  (`CONEXION_ESTABLE_SECONDS`). Un servidor que acepta y corta enseguida sigue
  recibiendo intentos cada vez más espaciados.

## Cuando cambia la red

El bucle de `start()` da una vuelta por segundo y le pregunta al monitor de red
(`common/monitor_de_red.py`) si hubo novedades. Actúa solo cuando hay una:

| Novedad | Socket.IO | MQTT |
| ------- | --------- | ---- |
| Se quedó sin red | Cierra la conexión (o el intento en curso). Los reintentos siguen con su pausa normal. | `reconectar()` |
| Volvió la red | Corta la pausa en curso y reintenta ya. | `adelantar_reintento()` |
| Cambió la red (otra wifi, de wifi a datos) | Cierra la conexión y arma una nueva: el socket de la red anterior está muerto aunque parezca abierto. | `reconectar()` |

En Android esto funciona desde la versión 6.0: la consulta que usa el monitor
(`getActiveNetwork`) no existe en Android 5.1. Ahí, igual que en escritorio, no
hay novedades y la reconexión depende solo de los keepalive y de los reintentos.

"Se quedó sin red" es que Android no informa ninguna red activa
(`hay_red()` pasa a `False`); queda una línea en el log. Sin cerrar las
conexiones, el estado decía `conectado` con `red: false` hasta que vencía el
ping del servidor (se midieron 43 s).

### Lo que el sistema no avisa

Si la red sigue asociada pero dejó de pasar tráfico, Android no informa nada y
cada conexión se entera sola. Cuánto tarda depende de cómo se cortó:

| Qué pasa | Quién lo nota | Socket.IO | MQTT |
| -------- | ------------- | --------- | ---- |
| **Los paquetes se pierden** (el router perdió la salida, un equipo intermedio los descarta) | El sistema: keepalive de TCP y tope de datos sin acuse (`TCP_USER_TIMEOUT`, 20 s) | hasta unos 25 s (medido: 11 a 19 s) | hasta unos 40 s (medido: 11 a 35 s) |
| **Un equipo intermedio contesta los acuses pero no reenvía** (un proxy colgado) | Solo los latidos de cada protocolo | hasta 45 s (`pingInterval` 25 s + `pingTimeout` 20 s, los fija el servidor) | hasta 60 s (dos keepalive de 30 s) |

Son segundos desde el corte hasta que el estado deja de decir `conectado`. Para
una alarma del lado del servidor el número que vale es el peor caso, **60 s**, con
unos segundos de margen (la prueba automática exige 66). Socket.IO por *polling*,
o cualquiera de las dos en un sistema que no acepta las opciones de socket, tarda
en el primer caso lo mismo que en el segundo.

La primera fila se midió en una PC con Linux, seis cortes en distintos momentos,
descartando con `iptables` todo el tráfico de los dos puertos; en un equipo con
Android no se midió. La segunda es la que cubre la prueba automática
(`tests/integracion`, modo `agujero` del proxy).

## Cuándo se recicla Socket.IO

La configuración del broker MQTT llega solo por `start_rabbit`, y el servidor
lo manda al conectar. Por eso hay dos casos en los que el servicio cierra un
Socket.IO que anda para volver a conectarlo:

1. **El broker rechazó las credenciales** (`necesita_credenciales()` de MQTT).
   Hacen falta unas nuevas.
2. **Pasaron 30 s con MQTT sin conectar y sin que el servidor mande
   `start_rabbit`** por esa conexión (`SEGUNDOS_SIN_START_RABBIT`). Solo en un
   equipo vinculado: a uno sin vincular el servidor no se lo manda. Los 30 s
   corren desde lo último que haya pasado: que conectó Socket.IO, que
   vincularon el equipo o que se cayó MQTT.

Con MQTT conectado no falta nada, y Socket.IO no se recicla aunque el servidor
no haya mandado `start_rabbit` por esa conexión: MQTT sigue con la
configuración que ya tenía.

Cada caso tiene su propio espaciado: 30 s entre los dos primeros reciclados,
después 60, 120, 240 y de ahí en más cada 300 s (5 minutos), sin tope de
intentos. Cuando el problema se resuelve, el espaciado vuelve a empezar, pero
nunca pasan menos de 30 s entre dos reciclados por el mismo motivo.

Que MQTT esté caído por cualquier otro motivo (broker reiniciando, sin ruta)
**no** recicla Socket.IO: MQTT reintenta solo con las credenciales que ya
tiene.

## `start_rabbit` y `adopt`

Son los dos mensajes del servidor que tocan MQTT: `start_rabbit` lo configura
y `adopt` (desvincularon el equipo) lo detiene y borra `[Paxaprinter]` del
`config.ini`.

- Los dos se aplican fuera del hilo de Socket.IO, en un mismo hilo
  (`mqtt-config`) y de a uno, en el orden en que llegaron. `start_rabbit` llama
  a `rabbit_handler.configurar(data)`.
- Si llegan varios `start_rabbit` mientras se aplica uno, al terminar se aplica
  solo el más nuevo.
- Un `adopt` espera a la configuración que esté en curso y descarta la que
  estuviera esperando: si no, esa configuración dejaba MQTT conectado al tenant
  del que acababan de desvincular el equipo. Un `start_rabbit` que llega
  después del `adopt` se aplica después de desvincular.
- Se ignoran si llegan por una conexión que ya se cerró o después de pedir la
  detención. Al detener, primero se espera a lo que esté en curso y después se
  detiene MQTT, así no vuelve a levantarse. Un `adopt` que ya estaba esperando
  se aplica igual: que el equipo está desvinculado es un dato del servidor que
  no se puede perder.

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

Un reinicio pedido no borra el archivo de estado: el proceso sigue a cargo de
imprimir. Mientras los servicios se detienen, el bucle publica que no hay
conexión (`publicar_espera` con `segundos=None`, cada 5 s), y la corrida
siguiente lo reescribe apenas empieza.

### Entre una corrida y la siguiente

Quien corre `start()` en un bucle detiene con `detener_para_reiniciar()`, que
hace lo mismo que cualquier otra detención salvo borrar el archivo de estado.
Si antes de volver a arrancar tiene que esperar (la corrida terminó por un
error), publica él mismo con `ServiceController.publicar_espera(motivo,
segundos, desde)`, al empezar la espera y cada 5 s: no hace falta un
controlador armado, porque la corrida pudo terminar justamente por no poder
armarlo. Lo que queda en el archivo tiene la forma de siempre:

- `fase`: `reintentando`.
- `sio`: sin conexión, con el motivo en `ultimo_error` y los segundos que
  faltan en `proximo_intento_en` (`null` mientras los servicios se están
  deteniendo: todavía no se sabe cuánto falta).
- `mqtt`: `estado: detenido`.
- `red`: `null` (sin controlador no hay monitor de red).
- El estado de impresión y lo registrado con `agregar_al_estado`.

Sin esto la pantalla de Android, que solo sabe del servicio por el archivo,
mostraba "El servicio de impresión no está corriendo" durante la espera (hasta
30 s, o para siempre si el arranque fallaba siempre) y le pedía a Android un
servicio que seguía vivo.

## El archivo de estado

`service_status.json`, en la carpeta del `config.ini`. Lo escribe el servicio y
lo lee la pantalla, que en Android corre en otro proceso.

Se escribe desde que empieza `start()` hasta que termina, incluidas la espera
del discover y las pausas entre reintentos: como mucho cada 5 s, y en la vuelta
siguiente (1 s) cuando cambia la fase o el estado de alguna conexión. Lo
escribe el mismo hilo que da las vueltas, así que un `ts` que deja de avanzar
significa que el servicio está colgado o muerto. Al detener el servicio el
archivo se borra. En Android, donde `start()` corre en un bucle, se sigue
escribiendo entre una corrida y la siguiente (ver "Entre una corrida y la
siguiente") y se borra cuando termina el servicio.

| Clave | Qué trae |
| ----- | -------- |
| `ts` | Cuándo se escribió (epoch, segundos). |
| `pid` | El proceso que lo escribió. |
| `fase` | Ver abajo. |
| `sio_connected` | Socket.IO conectado. |
| `mqtt_connected` | MQTT conectado y suscripto (`esta_conectado()`). No dice si la cola está enlazada: si falta, está en `mqtt.ultimo_error`. |
| `sio` | `conectado`, `desde`, `transporte`, `reconexiones`, `ultimo_error`, `proximo_intento_en`. |
| `mqtt` | El `estado()` de MQTT: `estado`, `desde`, `ultimo_error`, `proximo_intento_en`, `reconexiones`, `ultimo_mensaje`. `null` si no se pudo leer. |
| `red` | `true`, `false` o `null` si el sistema no informa (siempre `null` en escritorio y en Android 5.1). |
| `printer_problems`, `pending_jobs`, `failed_jobs` | Estado de impresión: impresoras con problemas (cada una con `borrados`, los tickets que agotaron sus tres intentos y se borraron desde que no anda), tickets en la cola y, de esos, los `failed` que haya dejado una versión hasta la 3.7.2 (desde la 3.7.3 no queda ninguno: se borran). |
| otras | Lo que se registre con `agregar_al_estado(clave, proveedor)`. |

`fase`:

| Valor | Cuándo |
| ----- | ------ |
| `iniciando` | Arrancando: todavía no intentó conectar. |
| `registrando` | Equipo sin vincular, esperando al discover. |
| `conectando` | Hay un intento de Socket.IO en curso. |
| `conectado` | Socket.IO conectado. No dice nada de MQTT. |
| `reintentando` | En la pausa entre dos intentos de conexión, o con los servicios detenidos esperando para volver a arrancar; `sio.proximo_intento_en` dice cuántos segundos faltan. |

En `sio`:

- `desde`: cuándo conectó o se cayó por última vez (epoch). `null` si nunca
  conectó.
- `transporte`: `websocket` o `polling`; `null` sin conexión.
- `reconexiones`: conexiones logradas en este proceso después de la primera.
- `ultimo_error`: por qué falló o se cayó la última vez; `null` una vez que
  vuelve a conectar.

`agregar_al_estado(clave, proveedor)` (de la clase: no hace falta un
controlador armado): `proveedor()` se llama en cada escritura, desde el hilo
de `start()`, y tiene que devolver algo que se pueda escribir como JSON. Si falla o devuelve otra cosa, ese dato no se publica (y
queda una línea de depuración en el log); el resto sí. Un proveedor no puede
pisar las claves de la tabla. El registro es del proceso: sigue valiendo
cuando el servicio de Android rearma el controlador (lo hace en cada reinicio
de los servicios), y registrar otra vez la misma clave la reemplaza.

### Lectura

`read_status()` devuelve `None` (y la pantalla lo muestra como servicio caído)
si el archivo no existe, si su `ts` tiene más de 20 s, o si su `ts` está más de
2 s en el futuro. Lo último pasa cuando se corrige la hora del equipo hacia
atrás: sin ese control, un archivo viejo se vería como recién escrito durante
todo el tiempo que se haya atrasado el reloj.

## La pantalla

En escritorio el servicio corre dentro del proceso de la pantalla; en Android
es otro proceso. Esa diferencia está en `ui/servicio_de_impresion.py` y el
resto de la pantalla no la conoce:

| | `ServicioLocal` (escritorio) | `ServicioAndroid` |
| --- | --- | --- |
| Estado | `ServiceController.estado()` más el de impresión | `service_status.read_status()` |
| Iniciar | `start()` en un hilo de este proceso | le pide a Android el servicio en primer plano, en otro hilo |
| Detener | `stop_for_gui()`; espera al ticket en vuelo | le deja el pedido en un archivo y espera a que termine (ver "Detenerlo en Android") |
| Reiniciar | detener e iniciar | no hace nada: el reinicio remoto lo atiende el propio servicio |

En Android la pantalla nunca arma un `ServiceController`, un `FiscalberrySio`
ni un cliente MQTT: del camino de impresión no carga nada. Lo único que abre es
la conexión de Socket.IO de la vinculación, mientras el equipo no está vinculado
(ver "La pantalla de vinculación"); esa librería se carga recién ahí, en otro
hilo.

### El sondeo

`FiscalberryApp._sondear` es el único lugar que lee el estado. Corre cada 2 s
(`SONDEO_SECONDS`), al arrancar y cada vez que la app vuelve al frente:

1. `Configberry().refrescar()`: si el otro proceso cambió el `config.ini`
   (desvincular el equipo, pasarlo a otro local), se recarga y se avisa a
   quienes escuchan cambios. Es lo que lleva la pantalla a "vincular" cuando
   el que desvinculó fue el servicio.
2. Lee el estado una vez y lo pasa a palabras con
   `ui/estado_en_pantalla.resumir`.
3. Si no hay estado, `sin_servicio` dice por qué (ver abajo).
4. En la pantalla de vinculación, decide si hay que escuchar (ver "La pantalla
   de vinculación").

### Qué se ve

Vale la primera fila que se cumple, de arriba hacia abajo:

| Situación | Color | Mensaje |
| --------- | ----- | ------- |
| Una impresora con problemas | rojo | No está imprimiendo, con cuál y qué hacer. |
| Socket.IO conectado, `mqtt.estado == "conectado"` y sin `mqtt.ultimo_error` | verde | Listo para imprimir |
| `mqtt.estado == "conectado"` con `mqtt.ultimo_error` (la cola sin enlazar) | ámbar | Conectando la impresión… Todavía no llegan comandas. Se sigue intentando solo. |
| `red` es `false` | rojo | Sin internet |
| Socket.IO conectado, MQTT no | ámbar | Conectando la impresión… (y "Nuevo intento en N s." si MQTT está esperando) |
| MQTT conectado, Socket.IO no | ámbar | Reconectando con el servidor… Las comandas se siguen imprimiendo. |
| Nada conectado y ya falló un intento | rojo | Sin conexión con el servidor (y en cuánto reintenta) |
| Nada conectado, todavía no falló ningún intento | ámbar | Iniciando… / Registrando el equipo… / Conectando… |

La tercera fila, cuando no se va sola, suele ser el puerto AMQP (5672, o 5671
con TLS) bloqueado en la red del local: ver
[Binding AMQP legacy](rabbitmq_error_handling.md#binding-amqp-legacy).

La notificación fija de Android sigue otra regla: dice "Listo para imprimir"
con solo MQTT recibiendo, aunque Socket.IO esté caído (ver
[La notificación fija](FISCALBERRY_ANDROID_CONTEXT.md#la-notificación-fija)).

Debajo van las dos conexiones por separado ("Servidor" y "Cola de impresión"),
cada una con su estado o con los segundos que faltan para el próximo intento.
A `proximo_intento_en` se le resta lo que pasó desde el `ts` del estado.

### Lo que la pantalla le pide al servicio

«Imprimir todos» y «Descartar» actúan sobre la cola, que en Android es del
proceso del servicio. La pantalla deja el pedido en `service_request.json`, al
lado del estado; el bucle del servicio lo toma en la vuelta siguiente (cada
segundo), lo ejecuta una sola vez, contesta en `service_response.json` y publica
el estado enseguida. Un pedido de más de 30 s no se ejecuta, y si el servicio no
contesta en 20 s la pantalla lo retira y lo dice. En escritorio no hay archivos:
la cola es del mismo proceso.

### Cuando el servicio no publica

Estado ausente o viejo quiere decir que el servicio no está corriendo.

- **Android**: un servicio que publicaba y deja de hacerlo se muestra enseguida
  como "El servicio de impresión no está corriendo" y, si el equipo está
  vinculado, en ese mismo sondeo se le pide a Android que lo inicie. Mientras
  siga sin publicar se lo vuelve a pedir cada vez más espaciado (30 s, 60 s,
  120 s… hasta 5 min): los primeros 30 s después de cada pedido dice "Se está
  volviendo a iniciar…" y después cuánto falta para el próximo. Solo inicia,
  nunca detiene: si el proceso sigue vivo, el pedido no hace nada.
  - El espaciado vuelve al mínimo recién cuando el servicio publicó 60 s
    seguidos (`ServicioAndroid.ESTABLE_SECONDS`): uno que arranca y se cae
    enseguida se ve caído y recibe pedidos cada vez más espaciados.
  - "Iniciando el servicio de impresión…" (ámbar) solo se muestra cuando lo
    pidió la pantalla (al abrir, al vincular, al volver al frente), durante
    los 30 s siguientes (`GRACIA_SECONDS`): arrancar el proceso lleva varios
    segundos. Si no publica en ese plazo pasa a caído y los pedidos empiezan
    de nuevo desde el espaciado mínimo: volver al frente es el momento en que
    Android deja iniciarlo.
  - En un equipo sin vincular no se pide nada.
- **Detenido desde la pantalla** (en los dos): "Servicio detenido", con el botón
  "Iniciar servicio". No se inicia solo: lo detuvo quien está frente a la
  pantalla. Mientras se detiene (espera al ticket que se esté imprimiendo, hasta
  10 s en escritorio y 30 s en Android) dice "Deteniendo el
  servicio…" aunque las conexiones sigan arriba, y el botón queda sin efecto
  hasta que termina: dos pedidos de detener nunca corren a la par.

### Detenerlo en Android

Google Play exige que quien usa la app pueda detener su servicio en primer
plano. El botón "Detener servicio" pide confirmación y deja el archivo
`detenido_por_el_usuario` al lado del `config.ini` (`service_status.pedir_parada()`).

- **El servicio** lo ve en su próxima vuelta de seguimiento (5 s), termina el
  ticket en curso y se detiene. Si en 30 s no terminó
  (`ServicioAndroid.PLAZO_PARA_TERMINAR_SECONDS`), lo termina Android.
- **Mientras el archivo esté**, no lo inicia nada: ni el sondeo, ni abrir la app
  o volver a ella, ni el vigía, ni una actualización de la app.
- **Lo borran** el botón "Iniciar servicio", vincular el equipo y prender el
  equipo. Esto último es a propósito: si no, quien lo detuvo una noche se
  encontraría a la mañana con una cocina que no recibe comandas. Desde Android
  15 el aviso de que el equipo prendió también llega al abrir la app después de
  forzar su detención: eso no lo borra (`ArranqueDelEquipo.yaAtendido()`).

### La pantalla de logs

Relee el log (`readLogTail`) una vez por segundo solo mientras está a la
vista, y solo vuelve a armar la lista si el texto cambió. Cada línea es un
renglón de una lista que dibuja nada más que los que se ven (hasta 300). Al
salir de la pantalla se corta el reloj y se suelta el texto.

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

La pantalla la inicia cuando el servidor ya registró el equipo (después del
discover) y el servicio no está publicando estado. Si el servicio publica (un
equipo que desvincularon con el servicio todavía corriendo), el que recibe la
vinculación es el servicio, y la pantalla se entera por el `config.ini`: dos
conexiones con el mismo uuid no conviven. Al vincularse, la pantalla detiene la
escucha y pide el servicio. En Android ese pedido se hace también desde el hilo
que guardó la vinculación, sin esperar al de la pantalla, que está detenido si
la persona se fue al navegador a vincular.

El QR de la pantalla se genera en otro hilo y queda guardado en la carpeta del
`config.ini` (`adopt_qr_<hash del link>.png`): mientras el link no cambie no se
vuelve a generar.

## El config.ini entre dos procesos

En Android la pantalla y el servicio comparten el `config.ini`. `Configberry`
compara la firma del archivo (fecha, tamaño e inodo) en cada lectura y, si
cambió, lo carga en un parser nuevo: lo que el otro proceso borró también
desaparece acá. `refrescar()` hace esa comparación a pedido y, si el contenido
cambió, llama a los listeners; la pantalla lo llama en cada sondeo. Todas las
escrituras, incluida `delete_section`, van a un temporal que después reemplaza
al archivo, así el otro proceso nunca lee uno a medio escribir.

Escribir es leer el archivo, cambiarlo y volver a guardarlo, y eso lo hace uno
solo por vez: entre hilos con un lock y entre procesos con un candado del
sistema (`flock`) sobre `config.ini.lock`, que se suelta solo si el proceso
muere. Así lo que escribe un proceso mientras el otro está guardando no se
pierde. El turno se espera hasta 3 s (`PLAZO_DEL_TURNO_SECONDS`); si el otro
proceso no lo suelta se escribe igual y queda un aviso en el log. Esperar el
turno no frena a los que leen, y a los listeners se los llama después de
soltarlo. No hay archivo de respaldo (`config.ini.bak`): si una escritura
falla, queda el archivo anterior entero.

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

Hay una sola rutina de detención, `detener_para_reiniciar()`, y todas las
formas de detener pasan por ella. El orden es: actualizador, heartbeat, spooler
(espera al trabajo en vuelo), y recién después se corta el bucle y se cierran
las conexiones. Mientras el spooler espera, el bucle sigue publicando el
estado. Cada paso tiene un tope de tiempo.

Las detenciones van de a una: si llega otra mientras hay una en curso, espera a
que termine. Al ticket en vuelo se lo espera una sola vez (30 s): si no terminó,
el spooler queda en pausa y la detención siguiente no lo vuelve a esperar.
Cuando el proceso va a terminar (señal, actualización, `restart` en la CLI),
después de borrar el archivo de estado nadie más lo escribe.

Las que detienen sin que nada vuelva a arrancar los servicios en ese proceso
pasan por `_stop_services_only()`, que además borra el archivo de estado:
`stop()`, `stop_for_gui()`, el cierre por actualización o por `restart` remoto
y las señales `SIGINT`/`SIGTERM`. `solicitar_reinicio()` y el bucle del
servicio de Android no lo borran (ver "Entre una corrida y la siguiente").

`stop()` además termina el proceso (`sys.exit(0)`) cuando no corre dentro de
la GUI. Con una señal, la detención corre en un hilo aparte y el proceso
termina cuando acaba.

## Cómo se prueba contra servidores de verdad

`tests/integracion/test_conexion_real.py` levanta un Fiscalberry real (el CLI,
en otro proceso y con su propia carpeta de configuración) contra servidores que
corren en la misma máquina, y le provoca las fallas una por una. Los servidores
están en `build_tools/servidores_de_prueba/` y también se usan sueltos, por
ejemplo al lado de un emulador de Android (que los ve en `10.0.2.2`):

| Servidor | Qué es |
|---|---|
| `pasarela.py` | Lo que el equipo ve de PaxaPos: Socket.IO en `/paxaprinter` (manda `start_rabbit` en cada conexión), `discover.json` y `confirmar.json`. |
| `broker.py` | Lanza un mosquitto de verdad y pasa su log a eventos (quién se presentó, a quién dio por muerto, quién pisó a quién). |
| `impresora.py` | Una impresora de red que guarda cada ticket que recibe. |
| `proxy.py` | Va entre el equipo y un servidor, y simula la red: `agujero` (deja de pasar tráfico sin cerrar nada), `cortar` (RST) y `normal`. |
| `publicar.py` | Publica trabajos de impresión numerados en el broker. |
| `banco.py` | Arma todo lo anterior para una prueba. |

Cada servidor anota lo que ve en un archivo de eventos (un JSON por línea,
`--eventos`), y eso es lo que las pruebas dan por cierto: lo que el equipo dice
de sí mismo en su archivo de estado es justo lo que se compara contra eso.

    sudo apt-get install -y mosquitto
    python -m pytest tests/integracion -m integracion

No corren con `pytest tests` (tardan unos tres minutos, porque hay que esperar
a que venzan los keepalive); en CI son un paso aparte de `tests.yml`. Con
`FISCALBERRY_CARPETA_DE_INTEGRACION=/una/carpeta` los logs y los eventos de
cada proceso quedan ahí. Al final de la corrida se imprimen los segundos que
llevó cada cosa.

Qué se le hace al equipo y qué tiene que cumplir:

| Falla | Tiene que cumplir |
|---|---|
| Se cae la pasarela (o el broker) y vuelve | Lo nota en menos de 10 s, el estado lo dice (`fase`, `sio`, `mqtt.estado`, `ultimo_error`), la otra conexión no se toca y vuelve en menos de 35 s desde que el servidor está otra vez. |
| Se corta Socket.IO y vuelve | El broker no ve un segundo CONNECT: la conexión MQTT es la misma. |
| La red queda muda (ni FIN ni RST) | Lo nota en menos de 66 s; al volver la red reconecta en menos de 35 s e imprime lo que se publicó mientras tanto, en orden. |
| Matan al proceso (SIGKILL) imprimiendo | Al volver no se pierde ningún trabajo y salen en orden. |
| Se lo apaga en orden (SIGTERM) imprimiendo y le siguen llegando trabajos | No queda un archivo de estado; al arrancar salen todos, una sola vez y en orden. |

En todos los casos, además, el broker no tiene que haber visto a un cliente
pisando a otro con el mismo id.

Dos límites que estas pruebas dejan a la vista y que no son fallas:

- **Un corte mudo tarda hasta un minuto en notarse.** Mientras tanto el estado
  dice "conectado". El modo `agujero` del proxy deja abierto el socket del
  equipo y el sistema sigue contestando los acuses, así que esta prueba cubre
  el peor de los dos casos de "Lo que el sistema no avisa", no el de los
  paquetes que se pierden. En Android el aviso del sistema de que cambió o se
  cayó la red llega antes; este es el caso en que el sistema no avisa nada.
- **El trabajo que estaba en la impresora cuando mataron al proceso puede salir
  dos veces.** Los bytes ya habían salido, pero no quedó anotado que terminó:
  al volver se lo reimprime, porque entre un ticket repetido y uno perdido se
  elige el repetido. Es el único caso; un apagado en orden (`SIGTERM`) espera
  al trabajo en vuelo y no repite nada.
