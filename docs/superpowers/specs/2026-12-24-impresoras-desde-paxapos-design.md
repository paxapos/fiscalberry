# Impresoras desde Paxapós

Fecha: 24-dic-2026. Este documento es la parte de FiscalBerry y el contrato entre los dos.

## Qué cambia

El alta de impresoras sale de la ventana de FiscalBerry y pasa a **Paxapós → Impresoras → Buscar impresoras**:

1. Se elige la PC (el FiscalBerry) y se toca **Buscar impresoras**.
2. Aparecen todas las que hoy encuentra FiscalBerry (red, USB, COM, colas de Windows), con las ya cargadas marcadas.
   También se puede escribir una IP a mano.
3. **Probar**: sale un papel con un código y Paxapós muestra el código que tiene que decir.
4. **Sí, salió** → se le pone un nombre y queda guardada en Paxapós. Sin papel confirmado no se guarda nada.

FiscalBerry sigue haciendo lo que solo se puede hacer desde esa PC: buscar, abrir la conexión, imprimir y leer el
estado de la impresora. Lo que se muestra, lo que se guarda y el ticket de prueba pasan a Paxapós.

No cambia nada de la impresión: las impresoras del `config.ini` y las ya cargadas en Paxapós siguen igual.

## Cómo viaja

Paxapós manda el pedido por la cola de siempre y FiscalBerry contesta por HTTP:

```
Paxapós ──RabbitMQ/MQTT──► FiscalBerry      {"<comando>": {...}, "request_id": "<uuid>", "vence": <epoch>}
Paxapós ◄──────HTTP─────── FiscalBerry      POST {sio_host}/paxaprinteres/recibir_respuesta.json
                                            {"uuid", "request_id", "respuesta": {...}}
La pantalla consulta el pedido cada 1,5 s hasta que se responde o vence (120 s).
```

`vence` es la hora del servidor + 120 s. Los FiscalBerry anteriores lo ignoran.

### Que nunca salga una prueba vieja

La sesión MQTT es persistente: un pedido mandado con la PC apagada llega cuando se prende. FiscalBerry lo descarta si
venció, comparando con la **hora del servidor** (encabezado `Date` de un `HEAD {sio_host}/favicon.ico?t=<uuid>`; el
parámetro es para que no conteste una caché con una hora vieja), nunca con el reloj de la PC: hay PCs con la hora mal. Si
no puede saber la hora del servidor no ejecuta el pedido; tampoco podría contestarlo.

### Una sola vez

- MQTT entrega "al menos una vez": FiscalBerry recuerda los últimos `request_id` y no ejecuta dos veces el mismo.
- La prueba no pasa por el spooler: no se reintenta ni queda en disco. Si falla, se informa y la persona vuelve a probar. Sí
  ocupa el carril de esa impresora (red, USB, COM, Bluetooth), para no mezclarse con una comanda que esté saliendo; si no se
  libera a tiempo no prueba y lo dice. Las colas de Windows y CUPS ya ordenan los trabajos solas.
- Una búsqueda y una prueba a la vez por PC; la segunda contesta `en_curso`. Una que lleva más de 120 s quedó colgada y ya no
  cuenta.

### Cuándo se ofrece

FiscalBerry anuncia en el discover los comandos con respuesta que entiende: `"comandos": ["buscarImpresoras",
"probarImpresora"]`. Si la PC no los anuncia, Paxapós pide actualizar FiscalBerry y no manda nada.
No se ata a un número de versión, así la función no depende de con qué número salga la próxima. Si el discover del arranque
falla, FiscalBerry lo reintenta en segundo plano: si no, Paxapós seguiría pidiendo actualizar una PC ya actualizada.

## Contrato

### `buscarImpresoras`

Argumentos: `true`.

```json
{
  "ok": true,
  "version": "3.7.0",
  "parcial": false,
  "segundos": 6.2,
  "impresoras": [
    {
      "id": "net:192.168.1.50:9100",
      "origen": "red",
      "titulo": "Epson TM-T20II",
      "subtitulo": "Conectada a la red",
      "detalles": ["Dirección IP: 192.168.1.50"],
      "nota": "",
      "conexion": {"driver": "Network", "host": "192.168.1.50", "port": "9100"},
      "configurada_como": "",
      "oculta": false,
      "motivo_oculta": ""
    }
  ],
  "avisos": ["La PC también está en otra red que no se revisó."]
}
```

- `origen`: `red`, `usb`, `com`, `windows`, `cups` (Linux), `bluetooth` (Android).
- `conexion`: lo que usa `build_driver()`, sin claves internas (`_…`), todos los valores texto. `null` si se ve pero no se
  puede usar (por ejemplo, un USB sin driver): se muestra con su `nota`, sin botón Probar.
- `configurada_como`: nombre de la sección del `config.ini` si ya estaba cargada en la PC.
- `oculta`: no parece una ticketera (PDF, fax, COM de la placa…); Paxapós la muestra aparte.
- Se corta a los 25 s con lo encontrado y `parcial: true`. La respuesta no pasa de 50 KB: si no entra, se sacan primero las
  ocultas y queda `parcial: true`.

### `probarImpresora`

Argumentos: `{"conexion": {...}, "ticket": {"data": "...", "encoding": "gzip+base64"}}`. `ticket` son los bytes ESC/POS que
arma Paxapós (RAW), con los mismos límites que `printRaw`. `driver` tiene que ser uno de los que devuelve la búsqueda
(`Network`, `Win32Raw`, `UsbPrint`, `Serial`, `Cups`, `Bluetooth`); `File` y el resto se rechazan.

```json
{"ok": true, "version": "3.7.0", "impresa": true, "problema": "", "detalle": "",
 "avisos": ["papel_por_acabarse"], "conexion": {"driver": "Serial", "devfile": "COM3", "baudrate": "19200"},
 "diagnostico": null, "segundos": 1.4}
```

- `ok`: el comando se ejecutó. `impresa`: la impresora aceptó el ticket y no informó problemas. Que el papel salió lo dice
  la persona.
- `problema` (códigos, el texto lo pone Paxapós): `fuera_de_linea`, `sin_papel`, `tapa_abierta`, `error_impresora`,
  `no_responde`, `rechazada`, `timeout`, `acceso_denegado`, `no_encontrada`, `en_cola`, `otra_red`, `error`.
- `conexion`: la definitiva; en un COM puede cambiar la velocidad detectada. Es la que se guarda.
- `diagnostico` (solo red): `{"tipo", "host", "port", "red_pc", "marcas", "es_router"}`, con los tipos de
  `diagnose_address()`. Si la dirección no contesta no se intenta imprimir.
- Una cola de Windows que no imprime se cancela sola a los 20 s (`en_cola`): no queda nada pendiente. Por eso no hace falta
  un comando para descartar.

### Errores de los dos

`{"ok": false, "error": "en_curso" | "invalido" | "error", "detalle": "..."}`. Un pedido vencido no se contesta: el servidor
ya lo dio por vencido.

## FiscalBerry

- `common/respuesta_comando.py`: manda la respuesta (hilo propio, reintenta 2, 4 y 8 s ante red o 5xx; 4xx no se reintenta) y da
  la hora del servidor.
- `common/impresoras_remotas.py`: los dos comandos. `ComandosHandler` solo despacha: cada pedido corre en su hilo y nunca
  frena el de MQTT, o sea que durante una búsqueda se sigue imprimiendo.
- Reusa sin tocar su lógica `PrinterSearch`, `diagnose_address`, `detectar_velocidad`, `leer_estado`, `TrabajoWindows`.
  `ticket_prueba.probar()` acepta el contenido RAW en lugar del ticket armado ahí.
- `Configberry.get_config_for_printer()` acepta además una conexión en JSON (`{"driver": "Win32Raw", "printer_name":
  "Caja & Barra"}`): el formato `driver=…&k=v` no puede llevar `&` ni `=` en los valores.
- La botonera, la bandeja y el arranque dejan de ofrecer el asistente. Queda detrás de `FISCALBERRY_PRINTER_WIZARD=1`, para
  soporte sin internet. En la pantalla principal dice "Las impresoras se configuran en Paxapós".
- `version.py` no se toca: subirla publica una versión.

## Orden de salida

Primero Paxapós y después FiscalBerry: al revés, una PC nueva quedaría sin el botón y sin la pantalla de Paxapós. Al
actualizarse, la búsqueda se habilita sola en cada PC.

Si una PC vuelve a la 3.7.0, las impresoras con la conexión en JSON (USB sin número de serie cargadas desde Paxapós, y
nombres con `&` o `=`) fallan con error hasta actualizarla de nuevo. El resto imprime igual.

## Qué se prueba

- Unitarias en los dos repos y suites completas comparadas contra `main`.
- De punta a punta con RabbitMQ real, FiscalBerry real, Paxapós real y una impresora de red simulada que contesta estado:
  camino feliz; sin papel; tapa abierta; apagada; otra red; PC apagada y pedido viejo; mensaje duplicado; dos búsquedas a la
  vez; PC con versión vieja; nombres con `&`; tickets normales durante una búsqueda; impresoras del `config.ini`.
- Sin cubrir acá: impresoras USB y colas de Windows con hardware real. Se prueban con dobles; hay que verlo en una PC con
  Windows antes de publicar.
