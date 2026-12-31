# Conexión con RabbitMQ (MQTT) y manejo de errores

> ♻️ **Actualizado a MQTT + spooler durable (v3.0.x).** El transporte principal es
> **MQTT/Paho**; `pika`/AMQP quedó como binding legacy opcional
> (`[RabbitMq] create_amqp_binding`, default true). El manejo de errores y la
> resiliencia de impresión hoy se apoyan en:
>
> - **`DurablePrintSpooler`** (`common/print_spooler.py`): cola SQLite persistente
>   (WAL), dedup por `job_id` (`INSERT OR IGNORE`), reintentos con backoff y
>   recuperación al reiniciar (`_recover_on_start`). El ACK MQTT se hace al
>   **persistir**, no al imprimir → un ticket recibido no se pierde aunque el
>   proceso muera antes de imprimirlo.
> - **Tres intentos y se borra** (desde 3.7.3, `MAX_INTENTOS`). Un ticket se
>   prueba al llegar, al minuto y a los 3 minutos. Si falla las tres veces se
>   **borra** de la cola y el servidor recibe un fallo final (`final: true`): lo
>   reimprime quien lo mandó, y la pantalla dice cuántos tickets se borraron en
>   esa impresora. Un ticket borrado no vuelve: ni al reiniciar, ni si el broker
>   lo reentrega (se recuerda su `jobId`; una reimpresión trae uno nuevo). Hasta
>   3.7.2 el ticket se guardaba unas 8 horas y salía solo cuando la impresora
>   volvía: si en el local ya lo habían reimprimido, salían los dos.
> - **Impresora caída: la espera es de la impresora, no del ticket**
>   (`common/print_spooler.py`). Con una impresora que no imprime se prueba con
>   un solo ticket por espera (1 minuto y después cada 2 minutos), haya los
>   que haya en su cola, y el log lo dice una vez y después cada 5 minutos. Tras
>   el primer fallo se prueba enseguida con otro ticket, por si el problema era
>   de ese ticket y no de la impresora; las pruebas van rotando entre los
>   tickets que esperan. Cuando la impresora vuelve, sale todo sin más espera.
>   Las esperas usan el reloj monotónico: un cambio de hora del equipo no las
>   altera. Reemplaza al circuit breaker por impresora, que ya no existe.
>   Los tres intentos son de la impresora: cada fallo de una impresora caída
>   les cuenta a todos los tickets que la esperan, y se borran con ella sin
>   habérselos mandado tres veces a cada uno. Lo que tarda cada intento en
>   rendirse cuenta como espera, así que el plazo no depende del driver.
> - **Tickets que fallan por lo suyo: se apartan** (`common/print_spooler.py`,
>   `_registrar_fallo`). Un ticket que ya había fallado y vuelve a fallar justo
>   después de que la impresora imprimió otro tiene un problema propio (un
>   alias mal configurado, un error del Fiscalberry remoto en modo proxy): no
>   cuenta como impresora caída. Se lo sigue reintentando, de a uno por espera
>   entre todos los apartados y solo cuando no hay otra cosa para esa
>   impresora, y se da por perdido al mismo tiempo que cualquier otro.
>   "Imprimir pendientes" los devuelve a su lugar en la fila.
> - **Envío colgado: la impresora no queda muda** (`common/print_spooler.py`,
>   `_soltar_colgados`). Si el envío de un ticket lleva más de 5 minutos sin
>   volver (driver sin plazo de escritura, llamada nativa trabada), la pantalla
>   muestra "La impresora no responde", el servidor recibe un fallo no final y
>   la impresora sigue con los demás tickets. Ese ticket **no se manda otra
>   vez** mientras su envío siga vivo: si la impresora reacciona sale una sola
>   vez, y si el envío termina con error se reintenta como cualquier otro. Con
>   3 envíos colgados a la vez, a esa impresora no se le manda nada más hasta
>   que alguno vuelva. Reiniciar los servicios no cambia nada de esto: el
>   spooler queda en pausa y se reanuda el mismo.
> - **Impresoras de red: plazo por avance y cierre al conectar**
>   (`ComandosHandler.NetworkPorTandas`). El `timeout` de la sección (10 s si no
>   se indica) vale para conectar y para cada tanda de 4 KB del envío, no para
>   el ticket entero: un ticket largo en una impresora lenta no se corta
>   mientras siga avanzando. Recién conectada se esperan 50 ms a
>   ver si la impresora cierra (es lo que hace una ocupada): si cerró no salió
>   nada y el ticket se reintenta. Si en modo JSON el corte llega con el envío
>   ya empezado no se puede saber cuánto se imprimió: sigue siendo "impreso con
>   errores", sin reintento, y la impresora queda con problema en pantalla.
> - **Ticket sin confirmar: no se repite** (`printer_health.ImpresionSinConfirmar`).
>   El ticket se mandó entero pero la impresora de red cortó de golpe (modo RAW),
>   o el trabajo no sale de la cola de Windows sin un motivo claro. Puede haberse
>   impreso, así que no se reintenta: el servidor recibe un fallo final y la
>   pantalla pide fijarse si salió antes de reimprimirlo.
> - **ErrorPublisher no bloqueante** (`common/rabbitmq/error_publisher.py`):
>   `publish_error()` encola y retorna de inmediato; un worker de fondo publica a
>   `fiscalberry/errors/{tenant}`. Nunca bloquea impresión, **sanea** datos
>   sensibles (password/token/…) y aplica **rate-limit** por tipo de error.
> - **Confirmación de impresión** (`common/confirmacion_impresion.py`): al terminar
>   cada trabajo del spooler que trae `jobId`, avisa al servidor (impreso, o error
>   con motivo) con un POST HTTP a
>   `{sio_host}/{tenant}/printers/impresiones/confirmar.json`. No usa MQTT ni
>   `publish_error()`. Corre en un hilo propio con cola acotada, nunca demora la
>   impresión, y tras un 403/404 se suspende 30 minutos para no provocar un ban de
>   IP por ráfaga de rechazos.
> - **Compatibilidad paho 1.x/2.x** vía `common/rabbitmq/mqtt_compat.py`.
>
> ---

## Conexión MQTT: quién reconecta y cuándo

Un solo lugar decide los reintentos: `RabbitMQProcessHandler`
(`common/rabbitmq/process_handler.py`). paho no reconecta por su cuenta; cada
intento es un `RabbitMQConsumer` nuevo (`common/rabbitmq/consumer.py`).

### Estados

| Estado       | Qué significa                                                          |
| ------------ | ---------------------------------------------------------------------- |
| `detenido`   | No hay configuración del broker o se pidió `stop()`.                    |
| `conectando` | Resolviendo DNS, abriendo el socket o esperando CONNACK y SUBACK. Tiene plazo: 30 s para abrir y 20 s para suscribirse. |
| `conectado`  | El broker confirmó la suscripción (SUBACK). Recién acá llegan trabajos. |
| `esperando`  | El intento falló o la conexión se cortó; falta para el próximo intento. |

`handler.estado()` devuelve `estado`, `desde`, `ultimo_error`,
`proximo_intento_en`, `reconexiones` y `ultimo_mensaje`, y el servicio lo
publica en su archivo de estado. `esta_conectado()` es verdadero solo en
`conectado`: un broker inalcanzable nunca se informa como conectado.
`ultimo_error` es por qué falló el último intento; estando `conectado` es nulo,
salvo que falte el binding AMQP (ver más abajo).

### Reintentos

- Espera entre intentos: de 1 a 30 segundos, creciendo de a doble y con jitter
  (`common/reintentos.py`, la misma regla que Socket.IO). Una conexión que se
  corta no baja la escala salvo que haya durado al menos 60 s. La espera se
  cuenta desde que empezó el intento que falló sin conectar: lo que tardó en
  darse por vencido (hasta 30 s para abrir, 20 s para suscribirse) ya es
  espera, y el log dice lo que falta de verdad.
- `adelantar_reintento(motivo)`: corta la espera en curso y vuelve la escala a
  1 s (hay un motivo para pensar que ahora sí conecta). Lo llama el servicio
  cuando vuelve la red, y `configurar()` cuando el servidor repite la misma
  configuración. `reconectar()` también la vuelve a 1 s.
- `reconectar(motivo)`: tira el socket y conecta ya. Lo llama el servicio cuando
  el equipo cambió de red. Un intento que todavía estaba resolviendo el nombre o
  abriendo el socket también se abandona (salió por la red anterior) y se abre
  otro en el momento.
- `configurar(data)` (evento `start_rabbit`) es idempotente: con la misma
  configuración del broker no toca una conexión que anda. Solo la reemplaza si
  cambió host, puerto, usuario, contraseña, TLS, CA, vhost o cola.
- Credenciales rechazadas (CONNACK 4 o 5): `necesita_credenciales()` pasa a
  verdadero, se reintenta cada 30 s y el servicio recicla Socket.IO para que el
  servidor mande credenciales nuevas.

### Cortes y plazos

- Keepalive MQTT de 30 s. Al socket se le prende keepalive de TCP (15 s quieto,
  sondas cada 5 s) y `TCP_USER_TIMEOUT` de 20 s donde existe, así un enlace que
  murió sin avisar se nota antes de que venzan los dos keepalive. Cuánto tarda
  en cada caso está en
  [«Lo que el sistema no avisa»](conexion-y-estado-del-servicio.md#lo-que-el-sistema-no-avisa).
- Abrir la conexión (resolver el nombre, conectar y negociar TLS): 30 s en
  total. La resolución de DNS no tiene plazo propio ni forma de cortarla, así
  que la apertura corre en un hilo aparte (`mqtt-apertura`) y quien la espera
  deja de esperar cuando vence el plazo o cuando le piden cortar (`stop()`,
  `reconectar()`, otra configuración). El intento abandonado sale solo cuando el
  sistema lo suelta: no manda el CONNECT y cierra lo que haya abierto. Con 3
  intentos abandonados todavía trabados no se abre otro hasta que se liberen.
- Connect TCP: 10 s por dirección (5 s con paho 1.x). CONNACK + SUBACK: 20 s
  desde que la conexión abrió.
- `stop()` espera como mucho su `timeout` (5 s) y no depende de la red: un
  intento que estaba abriendo se abandona.

### Mensajes

- Trabajo de impresión (`printerName`): se guarda en el spooler y recién
  entonces se manda el PUBACK. Si no se pudo guardar (disco lleno, base rota) no
  se confirma y se corta la conexión; el broker lo reentrega al reconectar. Lo
  que llega detrás mientras sale el corte no se guarda ni se confirma: vuelve
  todo, en el mismo orden. Con paho 1.x, que no tiene confirmación manual, el
  corte se hace dentro del callback para que el PUBACK automático no llegue a
  salir.
- Trabajo que no se puede guardar nunca por lo que trae (`printerName` que no es
  texto, contenido que no se puede serializar): se descarta, se confirma al
  broker y se avisa (`INVALID_PRINT_JOB` por el canal de errores y, si trae
  `jobId`, un fallo final al servidor). No frena a los que vienen detrás. Un
  texto con un carácter cortado por la mitad (medio emoji) no se descarta: se
  guarda con un `?` en ese lugar.
- Red de seguridad: si el mismo trabajo falla 5 veces seguidas al guardarse por
  algo que no es el almacenamiento, se lo aparta igual (`PRINT_JOB_DISCARDED`).
  Una falla de disco o de la base nunca descarta un trabajo.
- Mensaje que no es JSON válido: se confirma y se descarta con un aviso
  (`JSON_PARSE_WARNING`).
- Cualquier otro comando: se confirma y se ejecuta en un hilo aparte
  (`mqtt-comandos`), en orden, con una cola de hasta 50.

### Binding AMQP legacy

Con `[RabbitMq] create_amqp_binding = true` (default) se crea por AMQP (`pika`)
el binding del exchange `paxaprinter` a la cola MQTT del equipo, en un hilo
aparte (`amqp-binding`). Va al puerto 5672, o al 5671 con TLS cuando MQTT usa
TLS.

- **Cuándo se crea.** Una vez por cola y por proceso, y de nuevo cada vez que el
  broker avisa en el CONNACK que no tenía la sesión del equipo
  (`session present = 0`): eso significa que la cola es nueva y no tiene
  binding. Pasa la primera vez y cuando el broker venció la sesión (un equipo
  más de un día sin conexión). Con la sesión conservada no se repite: una
  reconexión común no abre ninguna conexión AMQP.
- **Si falla.** No frena la recepción por MQTT. Se reintenta solo, con espera
  creciente de 2 s a 10 minutos, mientras la conexión MQTT siga abierta. La
  espera es de la cola: un MQTT que va y viene no adelanta el reintento. Al
  tercer fallo seguido queda un ERROR en el log.
- **Cómo se ve.** Mientras falte, `estado()` sigue en `conectado` (MQTT lo
  está) pero con `ultimo_error = "falta el binding AMQP: ..."`. Si la cola es
  nueva, en ese estado no llegan trabajos del backend.

### Qué queda en el log

```
INFO  MQTT: conectando a broker.ejemplo.com:1883 (topic '<uuid>', TLS no)
INFO  MQTT: broker.ejemplo.com:1883 aceptó la conexión; suscribiendo a '<uuid>'
INFO  MQTT conectado y suscripto a '<uuid>' en broker.ejemplo.com:1883; estuvo 0.4 s sin conexión
WARN  MQTT desconectado tras 5321 s conectado: se cortó la conexión con el broker (código 7); reintenta en 1.1 s
WARN  MQTT no conecta a broker.ejemplo.com:1883 (ConnectionRefusedError: ...); reintenta en 2.3 s, lleva 3 s sin conexión (intento 1)
```

Con el broker caído se avisan los tres primeros intentos y después uno de cada
diez. Nunca se escriben credenciales ni el contenido de los tickets.

## Herramienta de diagnóstico

Prueba el nombre, el puerto y el usuario **MQTT** (1883, u 8883 con TLS; el 5672
es AMQP y con esta herramienta siempre falla). Los datos se pasan a mano: el
servidor los manda por `start_rabbit` y el equipo no los guarda en `config.ini`.

```bash
# Sin TLS
python -m fiscalberry.diagnostics.rabbitmq_check --host broker.ejemplo.com --port 1883 --user usuario --password clave

# Con TLS (puerto 8883; --ca-cert solo si la CA es propia)
python -m fiscalberry.diagnostics.rabbitmq_check --host broker.ejemplo.com --tls --ca-cert /ruta/ca.pem --user usuario --password clave
```

`--from-config` no sirve para un equipo que recibe el broker del servidor (todos
los actuales): busca host, usuario y contraseña en `config.ini`, no los
encuentra y prueba contra nada. Que falle así no dice nada del broker. A qué
broker se conectó el equipo de verdad está en su log (ver "Qué queda en el log").

## Soluciones comunes

### Error DNS (Name or service not known)

1. **Configurar /etc/hosts**:
   ```
   127.0.0.1 rabbitmq
   ```

2. **Forzar otro host** (el del servidor manda sobre `config.ini`; el override
   es por variable de entorno):
   ```bash
   export FISCALBERRY_MQTT_HOST=127.0.0.1
   ```

3. **Verificar que RabbitMQ esté ejecutándose en Docker**:
   ```bash
   docker ps | grep rabbitmq
   ```

### Error de conexión (Connection refused)

1. Verificar que RabbitMQ esté ejecutándose
2. Verificar firewall
3. Verificar puerto correcto (MQTT: 1883, o 8883 con TLS; el 5672 es AMQP)

### Error de autenticación

1. Verificar usuario y contraseña
2. Verificar permisos en el vhost
3. Crear usuario si no existe:
   ```bash
   rabbitmqctl add_user myuser mypassword
   rabbitmqctl set_permissions -p / myuser ".*" ".*" ".*"
   ```
