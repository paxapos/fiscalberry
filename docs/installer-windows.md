# Instalador de Windows (Inno Setup)

La GUI de Windows se distribuye como `FiscalberrySetup.exe`, generado con
[Inno Setup 6](https://jrsoftware.org/isinfo.php) a partir de
[`installer/fiscalberry.iss`](../installer/fiscalberry.iss).

## Qué hace el instalador

- Se instala **por usuario** (`PrivilegesRequired=lowest`), sin cartel de UAC,
  en `%LOCALAPPDATA%\Programs\Fiscalberry`.
- Empaqueta la carpeta onedir completa de PyInstaller (`dist\fiscalberry-gui\`:
  el ejecutable y su `_internal\`).
- Crea el acceso en el menú Inicio y, opcionalmente, en el escritorio.
- Registra el arranque con Windows en `HKCU\...\Run` con `--minimized`.
- La versión sale de los metadatos del ejecutable (`GetFileVersion`), que a su
  vez se generan desde `src/fiscalberry/version.py`: no hay que editarla a mano.
- `config.ini` y los logs viven fuera de la carpeta de instalación
  (`%LOCALAPPDATA%\Fiscalberry\Fiscalberry`), así que desinstalar no borra la
  vinculación del comercio.

El CLI de Windows se sigue publicando como `fiscalberry-windows-cli.zip`.

## Versiones anteriores

Antes del instalador, Fiscalberry se bajaba suelto: un `.exe` (hasta la 3.5) o una
carpeta con `_internal\` (desde la 3.6), en cualquier lugar de la PC. Todas las
versiones usan el mismo `config.ini`, así que una vieja y una nueva abiertas a la
vez se pelean por la misma cola de impresión. Por eso el instalador, tanto a mano
como en silencio:

1. **Las busca**: los `fiscalberry*.exe` que estén abiertos, los de los accesos
   directos (Inicio, escritorio, menú y barra de tareas), los de la clave `Run`, los
   que Windows recuerda haber abierto (`MuiCache`) y los que haya en Descargas,
   Escritorio, Documentos, la carpeta del usuario y la raíz del disco.
2. **Las muestra** en «Listo para instalar», antes de tocar nada.
3. **Las cierra** antes de copiar (primero por las buenas; a los 5 segundos, forzado).
   Si una no se deja cerrar, a mano se cancela con un mensaje; en silencio sigue,
   porque cancelar dejaría a la PC sin Fiscalberry.
4. **Las borra** recién con la versión nueva instalada: el `.exe` y, si es una carpeta
   de Fiscalberry (tiene `_internal\escpos`), sus librerías y el `.fb-backup` del
   updater. Cualquier otro archivo que haya ahí queda.
5. **Apunta a la nueva** los accesos directos que abrían la vieja, y quita los de Inicio
   y las claves `Run`, porque de arrancar con la sesión ya se ocupa la nueva.

No toca `%LOCALAPPDATA%\Fiscalberry`: la vinculación y las impresoras se conservan.
Lo que no puede borrar (una copia en `Archivos de programa` o abierta como
administrador) lo avisa al terminar y queda en el log. No encuentra una copia con el
ejecutable renombrado a algo que no empiece con `fiscalberry`.

En Linux, Raspberry y Android no hay instalador: esto vale solo para Windows.

## Una sola instancia y la bandeja

El servicio de impresión vive en el mismo proceso que la ventana, así que dos
cosas no pueden pasar nunca: que haya dos Fiscalberry (usan el mismo client id
MQTT y se expulsan mutuamente del broker) y que cerrar la ventana corte la
impresión.

- **Instancia única**: la app crea el mutex `Local\FiscalberrySingleInstance`
  apenas arranca (`src/fiscalberry/common/single_instance.py`). Si ya existe,
  le pide a la instancia viva que muestre su ventana (evento
  `Local\FiscalberryShowWindow`) y termina con código 0.
- **Bandeja**: la "X" oculta la ventana; MQTT, websocket y spooler siguen. El
  ícono junto al reloj tiene "Abrir Fiscalberry" (también con clic) y "Salir
  (deja de imprimir)", que pide confirmación.
- **Arranque con Windows**: `HKCU\...\Run` lanza la app con `--minimized`,
  que arranca oculta en la bandeja.

## Actualizaciones

El updater de la GUI (variante `windows-installer` en
`src/fiscalberry/common/updater/install_kind.py`) no reemplaza carpetas: baja
`FiscalberrySetup.exe` del release vigente, verifica su SHA256 y lo lanza así:

```text
FiscalberrySetup.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS /RELAUNCH=1 /LOG=<logs>\instalador-<versión>.log
```

y enseguida cierra el proceso para liberar el mutex. El `.iss`:

- en `InitializeSetup`/`InitializeUninstall`, mientras exista el mutex, espera
  hasta 60 s si es silencioso; si es a mano, pide cerrar Fiscalberry desde la
  bandeja con opción de reintentar;
- borra `{app}\_internal` antes de copiar (`[InstallDelete]`), para no mezclar
  librerías de dos versiones;
- con `/RELAUNCH=1` vuelve a abrir la app con `--minimized` (entrada de `[Run]`
  sin `skipifsilent`).

Como es el mismo instalador, cada actualización deja al día `unins000.exe` y la
versión que muestra "Aplicaciones".

### Reversión

Antes de aplicar, el updater baja y verifica el `FiscalberrySetup.exe` de la
versión que está corriendo (release por tag) y lo guarda en
`<datos>\fiscalberry\installer`. Si la versión nueva no llega a confirmar el
arranque (`commit_guard`, 3 intentos), se reinstala ese setup en silencio y la
versión nueva queda descartada en el equipo hasta que se publique otra.

Las versiones anteriores al instalador (3.6.x) no tienen setup en su release:
esa primera actualización no tiene reversión local, y queda en el log.

### Transición desde el zip portable

Las 3.6.x se actualizan con su updater viejo, que busca
`fiscalberry-windows-gui.zip`. Por eso el release sigue publicando el zip al
menos una versión más: así reciben el updater nuevo, que en la actualización
siguiente las migra a la instalación con `FiscalberrySetup.exe`. Después el zip
se retira del release y del readme.

## Compilar localmente

Requisitos: Python 3.11+, las dependencias de `requirements.kivy.txt`,
PyInstaller e Inno Setup 6.

```cmd
set PYTHONPATH=src
pyinstaller --clean -y fiscalberry-gui.spec
"%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" installer\fiscalberry.iss
```

El resultado queda en `dist\FiscalberrySetup.exe`.

## CI

[`installer/test_installer.ps1`](../installer/test_installer.ps1)
prueba el instalador de punta a punta en un runner de Windows:

1. instalación silenciosa (ejecutable, `unins000.exe` y arranque con Windows);
2. `--selftest` del binario instalado y `--discovery-report`: las APIs de
   Windows que usa el asistente de impresoras no revientan;
3. actualización silenciosa con la app "abierta" (el script crea el mutex): el
   setup tiene que esperar, instalar, conservar `unins000.exe` y relanzar con
   `--minimized`, sin dejar dos procesos;
4. desinstalación que borra la app y el arranque con Windows pero conserva
   `config.ini`;
5. instalación en una PC con versiones anteriores sueltas: las cierra, las borra,
   corrige sus accesos directos y no toca `config.ini` ni archivos ajenos.

Lo corren `.github/workflows/windows-installer.yml` (en cada push que toque el
instalador, la instancia única, la bandeja o el updater) y el job de Windows de
`build-release.yml`, que además publica `FiscalberrySetup.exe` con su entrada
en `SHA256SUMS`.
