# Instalador de Windows (Inno Setup)

Fiscalberry para Windows se distribuye con dos instaladores, generados con
[Inno Setup 6](https://jrsoftware.org/isinfo.php) a partir del mismo
[`installer/fiscalberry.iss`](../installer/fiscalberry.iss):

- `FiscalberrySetup.exe`: la interfaz gráfica.
- `FiscalberrySetup-CLI.exe`: la consola, para las PC sin drivers de video, donde
  la interfaz gráfica no abre.

Comparten `AppId` y carpeta: instalar uno reemplaza al otro, nunca quedan los dos.

## Qué hace el instalador

- Se instala **por usuario** (`PrivilegesRequired=lowest`), sin cartel de UAC,
  en `%LOCALAPPDATA%\Programs\Fiscalberry`.
- Empaqueta la carpeta onedir completa de PyInstaller (`dist\fiscalberry-gui\` o
  `dist\fiscalberry-cli\`: el ejecutable y su `_internal\`).
- Crea siempre los accesos del menú Inicio, del escritorio y de la carpeta Inicio
  (`shell:startup`), que es la que lo abre al prender la PC: la GUI oculta en la
  bandeja y la consola minimizada. Hasta la 3.7.0 arrancaba con la clave
  `HKCU\...\Run`, que se quita para que no abra dos veces.
- La versión sale de los metadatos del ejecutable (`GetFileVersion`), que a su
  vez se generan desde `src/fiscalberry/version.py`: no hay que editarla a mano.
- `config.ini` y los logs viven fuera de la carpeta de instalación
  (`%LOCALAPPDATA%\Fiscalberry\Fiscalberry`), así que desinstalar no borra la
  vinculación del comercio.

## Versiones anteriores

Antes del instalador, Fiscalberry se bajaba suelto: un `.exe` (hasta la 3.5) o una
carpeta con `_internal\` (desde la 3.6), en cualquier lugar de la PC. Todas las
versiones usan el mismo `config.ini`, así que una vieja y una nueva abiertas a la
vez se pelean por la misma cola de impresión. Por eso el instalador, tanto a mano
como en silencio:

1. **Las busca**: los `fiscalberry*.exe` que estén abiertos, los de los accesos
   directos (Inicio, escritorio, menú y barra de tareas), los de la clave `Run`, los
   que Windows recuerda haber abierto (`MuiCache`), y los `.exe` y
   `fiscalberry-win*.zip` que haya en Escritorio, Descargas, la carpeta Inicio,
   Documentos, la carpeta del usuario y la raíz del disco.
2. **Las muestra** en «Listo para instalar», antes de tocar nada.
3. **Las cierra** antes de copiar (primero por las buenas; a los 5 segundos, forzado).
   Si una no se deja cerrar, a mano se cancela con un mensaje; en silencio sigue,
   porque cancelar dejaría a la PC sin Fiscalberry.
4. **Las borra** recién con la versión nueva instalada: el `.zip`, el `.exe` y, si es una carpeta
   de Fiscalberry (tiene `_internal\escpos`), sus librerías y el `.fb-backup` del
   updater. Cualquier otro archivo que haya ahí queda.
5. **Borra sus accesos directos** y las claves `Run`: los nuevos ya están. Los anclados
   a la barra de tareas pasan a abrir la nueva, porque un instalador no puede anclar.

No toca `%LOCALAPPDATA%\Fiscalberry`: la vinculación y las impresoras se conservan.
Lo que no puede borrar (una copia en `Archivos de programa` o abierta como
administrador, o un acceso directo de todos los usuarios) lo avisa al terminar y queda en el log. No encuentra una copia con el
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
- **Arranque con Windows**: el acceso de la carpeta Inicio lanza la app con
  `--minimized`, que arranca oculta en la bandeja.
- **La consola** usa el mismo mutex pero no tiene bandeja: cerrar su ventana la
  detiene. Si se abre otra con una ya corriendo, avisa que sigue imprimiendo y se
  cierra sola.

## Actualizaciones

El updater de Windows (variantes `windows-installer` y `windows-cli-installer` en
`src/fiscalberry/common/updater/install_kind.py`) no reemplaza carpetas: baja del
release vigente `FiscalberrySetup.exe` la GUI, y `FiscalberrySetup-CLI.exe` la
consola, verifica su SHA256 y lo lanza así:

```text
FiscalberrySetup.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS /RELAUNCH=1 /LOG=<logs>\instalador-<versión>.log
```

y enseguida cierra el proceso para liberar el mutex. El `.iss`:

- en `InitializeSetup`/`InitializeUninstall`, mientras exista el mutex, espera
  hasta 60 s si es silencioso; si es a mano, pide cerrar Fiscalberry desde la
  bandeja con opción de reintentar;
- borra `{app}\_internal` antes de copiar (`[InstallDelete]`), para no mezclar
  librerías de dos versiones;
- con `/RELAUNCH=1` vuelve a abrir la app, la GUI con `--minimized` y la consola
  minimizada (entrada de `[Run]` sin `skipifsilent`).

Como es el mismo instalador, cada actualización deja al día `unins000.exe` y la
versión que muestra "Aplicaciones".

### Reversión

Antes de aplicar, el updater baja y verifica el instalador de la misma variante y
de la versión que está corriendo (release por tag) y lo guarda en
`<datos>\fiscalberry\installer`. Si la versión nueva no llega a confirmar el
arranque (`commit_guard`, 3 intentos), se reinstala ese setup en silencio y la
versión nueva queda descartada en el equipo hasta que se publique otra.

Las versiones anteriores al instalador (3.6.x) no tienen setup en su release:
esa primera actualización no tiene reversión local, y queda en el log.

### Transición desde los zip portables

Las GUI 3.6.x y las consolas hasta la 3.7.0 se actualizan con su updater viejo,
que busca `fiscalberry-windows-gui.zip` y `fiscalberry-windows-cli.zip`. Por eso el
release los sigue publicando: así reciben el updater nuevo, que en la actualización
siguiente las migra a la versión instalada. Para que nadie los baje a mano, en la
página del release figuran con la etiqueta «No bajar…» (paso «Etiquetar las
descargas de Windows» de `build-release.yml`), que no cambia el link ni el nombre.

El de la GUI se puede retirar cuando no queden 3.6.x y esté en producción el
botón de Windows de Paxapos (Configuración › Impresión) que baja `FiscalberrySetup.exe`.
El de la consola, cuando no queden consolas de Windows en 3.7.0 o anterior.

## Compilar localmente

Requisitos: Python 3.11+, las dependencias de `requirements.kivy.txt`,
PyInstaller e Inno Setup 6.

```cmd
set PYTHONPATH=src
pyinstaller --clean -y fiscalberry-gui.spec
"%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" installer\fiscalberry.iss

pyinstaller --clean -y fiscalberry-cli.spec
"%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" /DCLI installer\fiscalberry.iss
```

Quedan en `dist\FiscalberrySetup.exe` y `dist\FiscalberrySetup-CLI.exe`.

## CI

[`installer/test_installer.ps1`](../installer/test_installer.ps1)
prueba los instaladores de punta a punta en un runner de Windows:

1. instalación silenciosa (ejecutable, `unins000.exe` y accesos directos);
2. `--selftest` del binario instalado y `--discovery-report`: las APIs de
   Windows que usa el asistente de impresoras no revientan;
3. actualización silenciosa con la app "abierta" (el script crea el mutex): el
   setup tiene que esperar, instalar, conservar `unins000.exe` y relanzar con
   `--minimized`, sin dejar dos procesos;
4. desinstalación que borra la app y sus accesos directos pero conserva
   `config.ini`;
5. instalación en una PC con versiones anteriores sueltas: las cierra, las borra
   con sus accesos directos y no toca `config.ini` ni archivos ajenos;
6. pasar de la GUI a la consola y volver: nunca quedan las dos, y la consola se
   vuelve a abrir sola después de actualizarse.

Lo corren `.github/workflows/windows-installer.yml` (en cada push que toque el
instalador, la instancia única, la bandeja o el updater) y el job de Windows de
`build-release.yml`, que además publica los dos instaladores con su entrada en
`SHA256SUMS`.
