# A qué broker se conecta el equipo: servidor, entorno y config.ini

El broker MQTT (host, puerto, usuario, contraseña, TLS) lo decide **el
servidor**, que lo manda en el evento `start_rabbit` de Socket.IO. La regla
está en un solo lugar, `common/rabbitmq/config_del_servidor.py`:

- `broker_efectivo(data)` arma, en memoria, la configuración con la que se
  conecta. Dos resultados iguales son la misma conexión: es lo que compara
  `RabbitMQProcessHandler.configurar(data)` para no reiniciar un MQTT que anda.
- `persistir(data)` es lo único que escribe en `config.ini`: la cola y los
  datos del tenant (`alias`, `tenant`, `site_name`). Nunca host, puerto,
  usuario ni contraseña.

## De dónde sale cada dato

| Dato | Orden de prioridad |
| --- | --- |
| `host` | `FISCALBERRY_MQTT_HOST` (entorno) → `RabbitMq.host` de `start_rabbit` → `[RabbitMq] host` de `config.ini`, solo si el servidor no mandó ninguno |
| `port` | `FISCALBERRY_MQTT_PORT` (entorno) → `RabbitMq.mqtt_port` de `start_rabbit` → `8883` con TLS, `1883` sin TLS |
| `user`, `password` | `start_rabbit` (si falta, `guest`). Solo en memoria |
| `use_tls` | lo prende `[RabbitMq] use_tls` de `config.ini` **o** el servidor; el servidor no puede apagarlo |
| CA | `ca_cert` de `start_rabbit` (texto PEM) y `[RabbitMq] ca_cert` de `config.ini` (una ruta) |
| `vhost` | `start_rabbit` → `config.ini` → `/` (MQTT no lo usa) |
| `queue` | `start_rabbit` → `config.ini` |
| topic | siempre el `uuid` del equipo (`[SERVIDOR] uuid`) |

`RabbitMq.port` de `start_rabbit` es el puerto AMQP del backend y no sirve para
MQTT: por eso el puerto viaja en `mqtt_port`.

## Por qué config.ini ya no gana

Antes cada valor de `[RabbitMq]` en `config.ini` pisaba al del servidor. Un
puerto viejo que alguien había dejado en el archivo tuvo a un local semanas sin
imprimir, y nadie sabía que estaba ahí. Hoy:

- Un `host` en `config.ini` distinto del que manda el servidor se ignora, con
  un aviso en el log.
- Un `port` en `config.ini` no se usa para conectar; si difiere del que se
  usa, queda un aviso en el log.
- Las credenciales no se leen del archivo ni se escriben en él.

## Forzar otro broker en un equipo

Para una prueba o una emergencia, con variables de entorno (deliberadas y que
no quedan olvidadas en un archivo):

```bash
FISCALBERRY_MQTT_HOST=10.0.0.5 FISCALBERRY_MQTT_PORT=1883 fiscalberry_cli
```

Cada override deja un aviso en el log con lo que había mandado el servidor.

Cómo se mantiene y se reintenta esa conexión está en
`docs/rabbitmq_error_handling.md` y `docs/conexion-y-estado-del-servicio.md`.
