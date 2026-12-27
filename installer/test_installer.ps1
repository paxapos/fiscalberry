# Prueba de punta a punta de FiscalberrySetup.exe y FiscalberrySetup-CLI.exe, en
# el runner de Windows.
#
# La corre build-release.yml después de compilar el instalador. Cubre lo que
# un usuario y el auto-updater hacen con él:
#
#   1. Instalación limpia en silencio: deja el programa, el desinstalador y los
#      accesos directos del escritorio y de la carpeta Inicio (--minimized).
#   2. El binario INSTALADO pasa el selftest.
#   3. El asistente de impresoras puede leer esta PC (--discovery-report):
#      las APIs de Windows que llama por ctypes no revientan. Un struct mal
#      declarado solo se ve en un Windows de verdad.
#   4. Actualización silenciosa con Fiscalberry abierto: el setup espera a que
#      se libere el mutex de instancia única antes de tocar archivos, no borra
#      el desinstalador y quita la clave Run con la que arrancaba la 3.7.0.
#   5. Con /RELAUNCH=1 el setup vuelve a abrir Fiscalberry.
#   6. La desinstalación borra el programa y sus accesos directos, pero
#      conserva el config.ini (la vinculación con el comercio).
#   7. Instalar en una PC con versiones anteriores sueltas (un .exe, la carpeta
#      del zip o el zip) las cierra y las borra con sus accesos directos, y no
#      toca la vinculación ni archivos ajenos.
#   8. El instalador de la consola reemplaza a la GUI (y al revés), queda en los
#      mismos accesos directos y se vuelve a abrir después de actualizarse. Se
#      prueba sin KIVY_GL_BACKEND=mock: el runner no tiene drivers de video, así
#      que es la PC donde la GUI no abre y la consola tiene que andar igual.
#
# Detalles que no son obvios y que ya hicieron fallar esta prueba antes:
#
# - fiscalberry-gui.exe es de subsistema GUI (console=False). PowerShell NO
#   espera a ese tipo de ejecutable si se lo invoca con `&`, y tampoco asigna
#   $LASTEXITCODE. Siempre Start-Process -Wait -PassThru.
# - Kivy parsea sys.argv al importarse y, sin KIVY_NO_ARGS, aborta con código 2
#   al ver `--selftest`. El workflow define KIVY_NO_ARGS en el entorno.
# - La marca de éxito del selftest es la de updater/selftest.py (OK_MARKER más
#   la versión), no un texto parecido.
# - Con Start-Process -PassThru SIN -Wait, ExitCode queda vacío si no se tocó
#   .Handle antes de que el proceso termine.

param(
    [Parameter(Mandatory = $true)][string]$Version,
    [string]$Setup = "dist\FiscalberrySetup.exe",
    [string]$SetupConsola = "dist\FiscalberrySetup-CLI.exe"
)

$ErrorActionPreference = "Stop"

$setupPath = (Resolve-Path $Setup).Path
$setupConsola = (Resolve-Path $SetupConsola).Path
$installDir = Join-Path $env:LOCALAPPDATA "Programs\Fiscalberry"
$exe = Join-Path $installDir "fiscalberry-gui.exe"
$exeConsola = Join-Path $installDir "fiscalberry-cli.exe"
$uninstaller = Join-Path $installDir "unins000.exe"
$mutexName = "Local\FiscalberrySingleInstance"
$runKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
$silencioso = @("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART")
$escritorio = [Environment]::GetFolderPath("Desktop")
$inicio = [Environment]::GetFolderPath("Startup")
$lnkEscritorio = Join-Path $escritorio "Fiscalberry.lnk"
$lnkInicio = Join-Path $inicio "Fiscalberry.lnk"
$shell = New-Object -ComObject WScript.Shell
$tmp = if ($env:RUNNER_TEMP) { $env:RUNNER_TEMP } else { [System.IO.Path]::GetTempPath() }

function Paso([string]$texto) {
    Write-Host ""
    Write-Host "=== $texto ==="
}

function Esperar([scriptblock]$Condicion, [int]$Segundos, [string]$Mensaje) {
    $limite = (Get-Date).AddSeconds($Segundos)
    while (-not (& $Condicion)) {
        if ((Get-Date) -gt $limite) { throw $Mensaje }
        Start-Sleep -Milliseconds 500
    }
}

function Ejecutar([string]$Archivo, [string[]]$Argumentos) {
    $proceso = Start-Process $Archivo -ArgumentList $Argumentos -Wait -PassThru
    return $proceso.ExitCode
}

function CarpetasDeDatos {
    @((Join-Path $env:LOCALAPPDATA "Fiscalberry"), (Join-Path $env:APPDATA "Fiscalberry")) |
        Where-Object { Test-Path $_ }
}

function ArranquesRegistrados {
    $logs = CarpetasDeDatos | ForEach-Object {
        Get-ChildItem $_ -Recurse -Filter "fiscalberry.log" -ErrorAction SilentlyContinue
    }
    if (-not $logs) { return 0 }
    return @($logs | Select-String -SimpleMatch "=== Iniciando Fiscalberry GUI ===").Count
}

function MutexAbierto {
    $existente = $null
    $abierto = [System.Threading.Mutex]::TryOpenExisting($mutexName, [ref]$existente)
    if ($existente) { $existente.Dispose() }
    return $abierto
}

function ValorDeArranque {
    $valor = Get-ItemProperty $runKey -Name "Fiscalberry" -ErrorAction SilentlyContinue
    if ($valor) { return $valor.Fiscalberry }
    return $null
}

# Los dos accesos directos abren $Destino, y con la sesión arranca sin mostrarse.
function RevisarAccesos([string]$Destino, [string]$Argumentos, [int]$Ventana) {
    foreach ($lnk in @($lnkEscritorio, $lnkInicio)) {
        if (-not (Test-Path $lnk)) { throw "Falta el acceso directo $lnk" }
        $abre = $shell.CreateShortcut($lnk).TargetPath
        if ($abre -ne $Destino) { throw "$lnk abre '$abre' y no '$Destino'" }
    }
    $acceso = $shell.CreateShortcut($lnkInicio)
    if ($acceso.Arguments -ne $Argumentos -or $acceso.WindowStyle -ne $Ventana) {
        throw "El arranque con la sesión no queda oculto (argumentos '$($acceso.Arguments)', ventana $($acceso.WindowStyle))"
    }
    if (ValorDeArranque) { throw "Quedó la clave Run además del acceso de Inicio: arrancaría dos veces" }
    Write-Host "Escritorio e Inicio abren $Destino"
}

function Selftest([string]$Binario) {
    $reporte = Join-Path $tmp "fiscalberry-installed-selftest.txt"
    if (Test-Path $reporte) { Remove-Item $reporte }
    $codigo = Ejecutar $Binario @("--selftest", "--report", "`"$reporte`"")
    if ($codigo -ne 0) { throw "El selftest del binario instalado salió con código $codigo" }
    if (-not (Test-Path $reporte)) { throw "El selftest no escribió el reporte en $reporte" }
    $contenido = Get-Content $reporte -Raw
    Write-Host $contenido
    $esperado = "FISCALBERRY_SELFTEST_OK $Version"
    if (-not $contenido.Contains($esperado)) {
        throw "El binario instalado no superó el selftest: se esperaba '$esperado'"
    }
}

# ---------------------------------------------------------------------------
Paso "1. Instalación limpia y silenciosa"
$codigo = Ejecutar $setupPath ($silencioso + @("/LOG=`"$(Join-Path $tmp 'fiscalberry-install.log')`""))
if ($codigo -ne 0) { throw "El instalador terminó con código $codigo" }
foreach ($archivo in @($exe, $uninstaller)) {
    if (-not (Test-Path $archivo)) { throw "Falta $archivo después de instalar" }
}
RevisarAccesos $exe "--minimized" 1

# ---------------------------------------------------------------------------
Paso "2. Selftest del binario instalado"
Selftest $exe

# ---------------------------------------------------------------------------
Paso "3. Lo que ve el asistente de impresoras"
$informe = Join-Path $tmp "fiscalberry-discovery.json"
# Sin -Wait: si una API de Windows se colgara, la prueba tiene que fallar, no
# quedarse esperando hasta que GitHub corte el job.
$proceso = Start-Process $exe -ArgumentList @("--discovery-report", "--report", "`"$informe`"") -PassThru
$null = $proceso.Handle
if (-not $proceso.WaitForExit(120000)) {
    Stop-Process -Id $proceso.Id -Force -ErrorAction SilentlyContinue
    throw "--discovery-report no terminó en 120 s"
}
$codigo = $proceso.ExitCode
if (-not (Test-Path $informe)) { throw "--discovery-report no escribió el informe en $informe (código $codigo)" }
$texto = Get-Content $informe -Raw -Encoding UTF8
Write-Host $texto
$datos = $texto | ConvertFrom-Json
if ($codigo -ne 0 -or @($datos.fallas).Count -gt 0) {
    throw "El informe del asistente tuvo fallas (código $codigo): $($datos.fallas -join ', ')"
}
# El runner tiene red: si no aparece ningún adaptador, GetAdaptersAddresses se
# está leyendo mal.
$fisicos = @($datos.adaptadores | Where-Object { $_.kind -eq "fisico" -and $_.up -and $_.prefix -gt 0 })
if ($fisicos.Count -eq 0) { throw "El informe no encontró ningún adaptador de red físico con IPv4" }
foreach ($a in $fisicos) {
    if (-not ($a.address -as [ipaddress])) { throw "Dirección inválida en el adaptador '$($a.name)': $($a.address)" }
}
# El runner es una VM sin USB ni impresoras: que esas listas den cero no prueba
# nada. El control enumera con el mismo código los discos y todos los
# dispositivos, que en cualquier PC son más de cero: si dan cero, o las rutas
# no se leen, los structs de SetupDi están mal declarados.
if ($null -eq $datos.dispositivos_usb.total) { throw "El informe no trae la lista de dispositivos USB" }
$control = $datos.control_setupdi
Write-Host "Control SetupDi: $($control.interfaces_de_disco) discos ($($control.rutas_legibles) rutas legibles), $($control.dispositivos) dispositivos ($($control.con_hardware_id) con Id. de hardware)"
if ($control.interfaces_de_disco -lt 1 -or $control.rutas_legibles -lt $control.interfaces_de_disco) {
    throw "SetupDi no enumeró bien las interfaces de disco: el código de usbprint no es confiable"
}
if ($control.dispositivos -lt 1 -or $control.con_hardware_id -lt 1) {
    throw "SetupDi no enumeró bien los dispositivos: la detección de USB incompatibles no es confiable"
}
Write-Host "USB: $($datos.dispositivos_usb.total) dispositivos, usbprint: $(@($datos.usbprint).Count), COM: $(@($datos.puertos_com).Count)"

# ---------------------------------------------------------------------------
Paso "4. Actualización silenciosa con Fiscalberry abierto"
$arranquesAntes = ArranquesRegistrados
$logActualizacion = Join-Path $tmp "fiscalberry-update.log"
# Así deja el arranque la 3.7.0.
if (-not (Test-Path $runKey)) { New-Item $runKey | Out-Null }
Set-ItemProperty $runKey -Name "Fiscalberry" -Value "`"$exe`" --minimized"
# Este mutex es el que tendría tomado un Fiscalberry abierto.
$abierto = New-Object System.Threading.Mutex($false, $mutexName)
try {
    $actualizacion = Start-Process $setupPath -PassThru -ArgumentList ($silencioso + @(
            "/CLOSEAPPLICATIONS", "/RELAUNCH=1", "/LOG=`"$logActualizacion`""))
    $null = $actualizacion.Handle
    Start-Sleep -Seconds 8
    if ($actualizacion.HasExited) {
        throw "El setup no esperó a que se cerrara Fiscalberry: terminó con código $($actualizacion.ExitCode)"
    }
    Write-Host "El setup está esperando que Fiscalberry se cierre (correcto)."
}
finally {
    # Fiscalberry se cierra: el mutex desaparece.
    $abierto.Dispose()
}
if (-not $actualizacion.WaitForExit(180000)) {
    throw "El setup no terminó en 3 minutos después de cerrarse Fiscalberry"
}
if ($actualizacion.ExitCode -ne 0) {
    Get-Content $logActualizacion -Tail 40 -ErrorAction SilentlyContinue
    throw "La actualización terminó con código $($actualizacion.ExitCode)"
}
if (-not (Test-Path $uninstaller)) { throw "La actualización borró unins000.exe" }
if (-not (Test-Path $exe)) { throw "La actualización dejó la instalación sin $exe" }
RevisarAccesos $exe "--minimized" 1

# ---------------------------------------------------------------------------
Paso "5. El setup volvió a abrir Fiscalberry"
Esperar { (ArranquesRegistrados) -gt $arranquesAntes } 90 `
    "El setup no volvió a abrir Fiscalberry después de actualizar (/RELAUNCH=1)"
Select-String -Path $logActualizacion -SimpleMatch "--minimized" -ErrorAction SilentlyContinue |
    ForEach-Object { Write-Host "log del setup: $($_.Line.Trim())" }
# Se lo cierra para poder desinstalar (el desinstalador también espera al mutex).
Get-Process -Name "fiscalberry-gui" -ErrorAction SilentlyContinue | Stop-Process -Force
Esperar { -not (MutexAbierto) } 30 "Fiscalberry no liberó el mutex después de cerrarlo"

# ---------------------------------------------------------------------------
Paso "6. Desinstalación"
$configs = @(CarpetasDeDatos | ForEach-Object {
        Get-ChildItem $_ -Recurse -Filter "config.ini" -ErrorAction SilentlyContinue
    })
if ($configs.Count -eq 0) { throw "No se encontró el config.ini que crea Fiscalberry al arrancar" }

$codigo = Ejecutar $uninstaller $silencioso
if ($codigo -ne 0) { throw "El desinstalador terminó con código $codigo" }
# El desinstalador de Inno corre en dos fases (se copia a %TEMP% y relanza la
# copia): se le da margen a la segunda para terminar.
Esperar { -not (Test-Path $exe) } 60 "La desinstalación no borró $exe"
Esperar { -not (Test-Path $lnkInicio) -and -not (Test-Path $lnkEscritorio) } 30 "La desinstalación dejó accesos directos"
foreach ($config in $configs) {
    if (-not (Test-Path $config.FullName)) {
        throw "La desinstalación borró $($config.FullName): se perdería la vinculación"
    }
}

# ---------------------------------------------------------------------------
Paso "7. Instalación en una PC con versiones anteriores sueltas"
$descargas = (Get-ItemProperty "HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders")."{374DE290-123F-4565-9164-39C4925E467B}"
if (-not $descargas) { $descargas = Join-Path $env:USERPROFILE "Downloads" }
$local = Join-Path $env:SystemDrive "\Local"
$muiCache = "HKCU:\Software\Classes\Local Settings\Software\Microsoft\Windows\Shell\MuiCache"
$barraDeTareas = Join-Path $env:APPDATA "Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar"

# Un programa que solo espera hace de versión anterior: las de verdad se
# registrarían contra paxapos.com.
$fuente = Join-Path $tmp "falso.cs"
$falso = Join-Path $tmp "falso.exe"
Set-Content $fuente "class P { static void Main() { System.Threading.Thread.Sleep(600000); } }"
$csc = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
& $csc /nologo /target:winexe "/out:$falso" $fuente | Out-Host
if (-not (Test-Path $falso)) { throw "No se pudo compilar el programa de prueba" }

function CrearArchivo([string]$Ruta) {
    New-Item -ItemType Directory -Force (Split-Path $Ruta) | Out-Null
    Set-Content $Ruta "x"
}
function CrearCopia([string]$Ruta, [switch]$Carpeta, [switch]$Abrir) {
    New-Item -ItemType Directory -Force (Split-Path $Ruta) | Out-Null
    Copy-Item $falso $Ruta
    if ($Carpeta) { CrearArchivo (Join-Path (Split-Path $Ruta) "_internal\escpos\capabilities.json") }
    if ($Abrir) { Start-Process $Ruta }
}
function CrearAcceso([string]$Lnk, [string]$Destino) {
    $acceso = $shell.CreateShortcut($Lnk)
    $acceso.TargetPath = $Destino
    $acceso.WorkingDirectory = Split-Path $Destino
    $acceso.Save()
}

$zip = Join-Path $descargas "fiscalberry-windows-gui"
$enEscritorio = Join-Path $escritorio "fiscalberry-win.exe"
$enDescargas = Join-Path $zip "fiscalberry-gui\fiscalberry-gui.exe"
$delInicio = Join-Path $local "impresion\fiscalberry-gui.exe"
$delRegistro = Join-Path $local "otra\fiscalberry-cli.exe"
$delAcceso = Join-Path $local "copia\fiscalberry-gui (1).exe"
$delRun = Join-Path $local "run\fiscalberry-gui.exe"
$enInicio = Join-Path $inicio "fiscalberry-cli.exe"
$zips = @((Join-Path $descargas "fiscalberry-windows-gui.zip"), (Join-Path $descargas "fiscalberry-windows-cli (1).zip"),
    (Join-Path $escritorio "fiscalberry-windows-gui.zip"))
$zips | ForEach-Object { CrearArchivo $_ }
CrearCopia $enEscritorio -Abrir
CrearCopia $enDescargas -Carpeta -Abrir
CrearCopia (Join-Path $zip "fiscalberry-gui.fb-backup\fiscalberry-gui.exe") -Carpeta
CrearCopia $delInicio -Abrir
CrearCopia $delRegistro -Carpeta
CrearCopia $delAcceso
CrearCopia $delRun
CrearCopia $enInicio
$lnkViejoInicio = Join-Path $inicio "Impresora.lnk"
$lnkViejoEscritorio = Join-Path $escritorio "Tickets.lnk"
$lnkAnclado = Join-Path $barraDeTareas "Comandas.lnk"
$lnkAjeno = Join-Path $inicio "Bloc de notas.lnk"
New-Item -ItemType Directory -Force $barraDeTareas | Out-Null
CrearAcceso $lnkViejoInicio $delInicio
CrearAcceso $lnkViejoEscritorio $delAcceso
CrearAcceso $lnkAnclado $delAcceso
CrearAcceso $lnkAjeno (Join-Path $env:WINDIR "notepad.exe")
if (-not (Test-Path $muiCache)) { New-Item $muiCache -Force | Out-Null }
Set-ItemProperty $muiCache -Name "$delRegistro.FriendlyAppName" -Value "fiscalberry-cli.exe"
Set-ItemProperty $runKey -Name "Impresion" -Value "`"$delRun`" --algo"

$ajenos = @(
    (Join-Path $zip "fiscalberry-gui\notas.txt"),
    (Join-Path $descargas "FiscalberrySetup.exe"),
    (Join-Path $descargas "fiscalberry-manual.zip"),
    (Join-Path $descargas "otra-app\_internal\escpos\otra.dll"),
    (Join-Path $local "impresion\_internal\ajeno.dll"),
    (Join-Path $local "impresion\factura.pdf")
)
$ajenos | ForEach-Object { CrearArchivo $_ }
$ajenos += $lnkAjeno
$hashes = @{}
$configs | ForEach-Object { $hashes[$_.FullName] = (Get-FileHash $_.FullName).Hash }

$logLimpieza = Join-Path $tmp "fiscalberry-limpieza.log"
$codigo = Ejecutar $setupPath ($silencioso + @("/LOG=`"$logLimpieza`""))
Get-Content $logLimpieza -Encoding UTF8 | Select-String -SimpleMatch "ersión anterior" | ForEach-Object { Write-Host "log del setup: $($_.Line.Trim())" }
if ($codigo -ne 0) { throw "El instalador terminó con código $codigo" }
if (-not (Test-Path $exe)) { throw "Falta $exe después de instalar" }

$abiertos = @(Get-Process -Name "fiscalberry*" -ErrorAction SilentlyContinue)
if ($abiertos.Count -gt 0) { throw "Quedó abierta una versión anterior: $($abiertos.Path -join ', ')" }
$viejas = @($enEscritorio, $enDescargas, (Join-Path $zip "fiscalberry-gui\_internal"), (Join-Path $zip "fiscalberry-gui.fb-backup"),
    $delInicio, $delRegistro, (Join-Path $local "otra\_internal"), $delAcceso, $delRun, $enInicio,
    $lnkViejoInicio, $lnkViejoEscritorio) + $zips
$quedaron = @($viejas | Where-Object { Test-Path $_ })
if ($quedaron.Count -gt 0) { throw "No se borró: $($quedaron -join ', ')" }
$perdidos = @($ajenos | Where-Object { -not (Test-Path $_) })
if ($perdidos.Count -gt 0) { throw "Se borraron archivos ajenos: $($perdidos -join ', ')" }

RevisarAccesos $exe "--minimized" 1
if ($shell.CreateShortcut($lnkAnclado).TargetPath -ne $exe) { throw "El ícono anclado a la barra de tareas no abre la versión nueva" }
if ((Get-ItemProperty $runKey).PSObject.Properties.Name -contains "Impresion") { throw "Quedó el arranque de la versión anterior" }
foreach ($ruta in $hashes.Keys) {
    if ((Get-FileHash $ruta).Hash -ne $hashes[$ruta]) { throw "Se modificó ${ruta}: se perdería la vinculación" }
}

# ---------------------------------------------------------------------------
Paso "8. De la GUI a la consola, y de vuelta"
# La consola sin vincular se registra en el servidor al abrirse: que no llegue.
foreach ($ruta in $hashes.Keys) {
    $texto = [IO.File]::ReadAllText($ruta)
    if ($texto -notmatch "(?m)^sio_host\s*=") { throw "$ruta no tiene sio_host: la consola se registraría en el servidor real" }
    [IO.File]::WriteAllText($ruta, ($texto -replace "(?m)^sio_host\s*=.*$", "sio_host = http://127.0.0.1:9"))
}
$glSimulado = $env:KIVY_GL_BACKEND
$env:KIVY_GL_BACKEND = $null
function ArranquesDeConsola {
    $logs = CarpetasDeDatos | ForEach-Object { Get-ChildItem $_ -Recurse -Filter "*.log" -ErrorAction SilentlyContinue }
    if (-not $logs) { return 0 }
    return @($logs | Select-String -SimpleMatch "(rol=cli)").Count
}

$codigo = Ejecutar $setupConsola $silencioso
if ($codigo -ne 0) { throw "El instalador de la consola terminó con código $codigo" }
if (-not (Test-Path $exeConsola)) { throw "Falta $exeConsola después de instalar la consola" }
if (Test-Path $exe) { throw "Quedaron la GUI y la consola instaladas a la vez" }
if (@(Get-ChildItem $installDir -Filter "unins*.exe").Count -ne 1) { throw "Quedó más de un desinstalador" }
RevisarAccesos $exeConsola "" 7
if ($shell.CreateShortcut($lnkAnclado).TargetPath -ne $exeConsola) { throw "El ícono anclado sigue abriendo la GUI, que ya no está" }
Selftest $exeConsola

# Lo mismo que corre el updater de la consola.
$antes = ArranquesDeConsola
$actualizacion = Start-Process $setupConsola -PassThru -ArgumentList ($silencioso + @("/CLOSEAPPLICATIONS", "/RELAUNCH=1"))
$null = $actualizacion.Handle
if (-not $actualizacion.WaitForExit(180000)) { throw "La actualización de la consola no terminó en 3 minutos" }
if ($actualizacion.ExitCode -ne 0) { throw "La actualización de la consola terminó con código $($actualizacion.ExitCode)" }
Esperar { (ArranquesDeConsola) -gt $antes } 60 "El setup no volvió a abrir la consola después de actualizar (/RELAUNCH=1)"
Write-Host "La consola se volvió a abrir sola."
Get-Process -Name "fiscalberry-cli" -ErrorAction SilentlyContinue | Stop-Process -Force
Esperar { -not (MutexAbierto) } 30 "La consola no liberó el mutex después de cerrarla"
$env:KIVY_GL_BACKEND = $glSimulado

$codigo = Ejecutar $setupPath $silencioso
if ($codigo -ne 0) { throw "Volver a la GUI terminó con código $codigo" }
if (-not (Test-Path $exe) -or (Test-Path $exeConsola)) { throw "Volver a la GUI no reemplazó a la consola" }
RevisarAccesos $exe "--minimized" 1

Write-Host ""
Write-Host "INSTALADOR OK"
