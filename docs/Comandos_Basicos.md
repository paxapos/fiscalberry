# Compilar APK

source venv.buildozer/bin/activate

# Limpiar build anterior

buildozer android clean

# Recompilar con el código corregido

buildozer android debug

# Instalar en dispositivo

adb install -r bin/fiscalberry-\*.apk

# Verificar logs

adb logcat -c && adb logcat -s python:\*

# Actualizar dependencias

pip install --upgrade -r requirements.txt  
pip freeze > requirements.txt
buildozer android clean

# Ejecutar aplicación en emulador

buildozer android deploy run

# Empaquetar para distribución

buildozer android release

# Reiniciar servidor ADB

adb kill-server
adb start-server

---

# Activar entorno virtual

source venv.cli/bin/activate

# Ejecutar main.py

python -m fiscalberry.cli.main

---

# Compilar versión CLI (Línea de Comandos)

# Desde el directorio principal (donde están los archivos .spec)

# 1. Activar el entorno virtual correspondiente

source venv.cli/bin/activate

# 2. Compilar con PyInstaller

pyinstaller fiscalberry-cli.spec

---

# Compilar versión GUI (Interfaz Gráfica)

# Desde el directorio principal (donde están los archivos .spec)

# 1. Activar el entorno virtual correspondiente

source venv.gui/bin/activate

# 2. Compilar con PyInstaller

pyinstaller fiscalberry-gui.spec

---

# Comandos remotos de control

Mensajes que manda Paxapos **sin `printerName`**; los ejecuta `ComandosHandler`
como comandos (no se imprimen). Todos devuelven `{"rta": ...}`, o `{"err": ...}`
si no se pudo cumplir.

Los comandos `reboot`, `restart` y `upgrade` solo se ejecutan si el valor es
exactamente `true`; cualquier otro (`false`, `"true"`, `1`, `null`) se ignora, se
loguea y responde un `err`.

## `reboot` — reiniciar la máquina

```json
{"reboot": true}
```

**Deshabilitado por defecto.** Se habilita solo desde el `config.ini` del propio
equipo:

```ini
[Paxaprinter]
remote_power_commands = true
```

Con la opción apagada (o ausente) responde un `err` claro y no hace nada.
Habilitado, ejecuta `reboot` del sistema operativo (requiere permisos de root). En
equipos donde no existe (Windows, Android) devuelve un `err` explícito.

## `restart` — reiniciar solo el servicio Fiscalberry

```json
{"restart": true}
```

Mismo requisito que `reboot`: `[Paxaprinter] remote_power_commands = true` en el
`config.ini` local; con la opción apagada responde un `err` y no hace nada.

- Con la GUI abierta (escritorio) reinicia los servicios dentro del mismo proceso.
- Sin GUI, cierra el proceso en forma ordenada a los 3 segundos (para que la
  respuesta alcance a salir) y lo vuelve a levantar systemd (`Restart=always`).
- Antes de cortar deja de tomar trabajos nuevos y espera hasta 30 s a que termine
  el que se está imprimiendo, para que no salga dos veces; lo demás queda en la
  cola y se imprime al volver. Lo mismo pasa al cerrar por `upgrade` o por el
  apagado del sistema (`reboot`).
- Si el equipo no corre bajo systemd ni con GUI, no hay quién lo vuelva a
  levantar: devuelve un `err` y no hace nada. Es el caso de Android: el servicio
  corre en un proceso aparte, sin la App de Kivy, y no hay systemd, así que
  `restart` responde ese `err`.

## `upgrade` — buscar la última versión y aplicarla ya

```json
{"upgrade": true}
```

Hace en el momento el mismo chequeo que el updater hace cada 6 horas, contra el
último release publicado (`releases/latest`). No se puede elegir versión: el
equipo va a la que esté publicada como última.

La respuesta es inmediata (el chequeo corre en segundo plano y puede tardar
minutos si hay que descargar):

```json
{"rta": {"action": "upgrade",
         "rta": {"accepted": true, "current": "3.6.9"}}}
```

- `accepted: false` trae un `reason`; el caso típico es `"ya hay un chequeo en
  curso"` (el periódico o un pedido anterior). Reintentar más tarde.
- Mantiene las garantías de siempre: checksum `SHA256SUMS`, selftest del binario
  nuevo, no se aplica con impresiones pendientes (queda en `ocupado` y el
  periódico reintenta) y reversión automática si no arranca.
- Funciona aunque la auto-actualización esté desactivada
  (`[Updater] enabled = false`): el pedido remoto es explícito.
- El resultado final del chequeo queda en el log del updater.

## `buscarImpresoras` y `probarImpresora` — alta de impresoras desde Paxapós

```json
{"buscarImpresoras": true, "request_id": "<uuid>", "vence": 1798761600}
```

```json
{"probarImpresora": {
   "conexion": {"driver": "Network", "host": "192.168.1.50", "port": "9100"},
   "ticket": {"data": "<ESC/POS en gzip+base64>", "encoding": "gzip+base64"}},
 "request_id": "<uuid>", "vence": 1798761600}
```

El comando vuelve enseguida (como `upgrade`, con `accepted: true`) y el trabajo corre
en otro hilo: durante una búsqueda se sigue imprimiendo. El resultado va por HTTP a
`POST {sio_host}/paxaprinteres/recibir_respuesta.json`, con `{uuid, request_id, respuesta}`. El
formato de `respuesta` está en el
[diseño](superpowers/specs/2026-12-24-impresoras-desde-paxapos-design.md).

- `request_id` (uuid) y `vence` (epoch en segundos) son obligatorios: sin ellos responde un `err`.
- `vence` se compara con la hora del servidor, nunca con el reloj de la PC. Un pedido vencido
  (la PC estaba apagada), o que llega sin que se pueda saber esa hora, no se ejecuta ni se
  contesta: queda anotado en el log.
- El mismo `request_id` no se ejecuta dos veces.
- Se hace una búsqueda y una prueba a la vez; si ya hay otra, contesta `en_curso`.
- La prueba no se cruza con las comandas de esa impresora: espera a la que está saliendo y las
  demás salen después, en orden. Si en 10 segundos no terminó, una de red contesta `en_curso` (o
  por qué no se llega a ella, si no está) y las demás `problema: "timeout"`. Si la prueba se
  cuelga, al minuto las comandas salen igual.
- La búsqueda se corta a los 25 segundos con lo que encontró. `parcial: true` quiere decir que no se pudo revisar
  todo: se cortó, o falló la red, el USB, el Bluetooth o la lista de impresoras de Windows. En Linux, CUPS caído no
  se distingue de CUPS sin impresoras.
- La prueba no se reintenta, no queda en la cola de impresión y no toca el `config.ini`. Si en
  una cola de Windows no sale, se borra para que no salga sola más tarde.
- Se pueden probar los drivers que devuelve la búsqueda: `Network`, `Win32Raw`, `UsbPrint`,
  `Serial`, `Cups` y `Bluetooth`. Cualquier otro contesta `invalido`.

Fiscalberry anuncia los dos en el discover (`"comandos": ["buscarImpresoras", "probarImpresora"]`):
Paxapós los manda solo a los equipos que los anuncian.

Para imprimir en una conexión con `&` o `=` en algún valor, `printerName` puede ser la conexión en
JSON:

```json
{"printerName": "{\"driver\": \"Win32Raw\", \"printer_name\": \"Caja & Barra\"}", "printRaw": {"data": "..."}}
```
