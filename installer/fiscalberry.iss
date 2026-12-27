; Instalador de Fiscalberry para Windows (Inno Setup 6).
;
; De acá salen los dos instaladores:
; - FiscalberrySetup.exe: la GUI.
; - FiscalberrySetup-CLI.exe (ISCC /DCLI): la consola, para las PC sin drivers
;   de video, donde la GUI no abre.
; Para Windows son el mismo programa (mismo AppId, misma carpeta): instalar uno
; reemplaza al otro y conserva la vinculación y las impresoras.
;
; Se instala por usuario, sin UAC, en %LOCALAPPDATA%\Programs\Fiscalberry, y
; deja a Fiscalberry en el escritorio y arrancando con la sesión (la GUI oculta
; en la bandeja, la consola minimizada).
;
; Lo usan tanto la persona que lo descarga como el auto-updater
; (src/fiscalberry/common/updater/installer.py), que lo corre en silencio con
; /RELAUNCH=1 para que, al terminar, Fiscalberry vuelva a abrirse.
;
; Este archivo tiene BOM UTF-8 a propósito: sin BOM, Inno Setup lo lee como
; ANSI y los acentos de los mensajes salen rotos.

#ifdef CLI
  #define Variante "fiscalberry-cli"
  #define OtraVariante "fiscalberry-gui"
  #define NombreSetup "FiscalberrySetup-CLI"
#else
  #define Variante "fiscalberry-gui"
  #define OtraVariante "fiscalberry-cli"
  #define NombreSetup "FiscalberrySetup"
#endif

#define AppName "Fiscalberry"
#define AppPublisher "PaxaPOS"
#define AppExeName Variante + ".exe"
#define AppVersion GetFileVersion("..\dist\" + Variante + "\" + AppExeName)

[Setup]
AppId={{55BB025A-ED36-4DB6-A2A3-706DD36AB936}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={localappdata}\Programs\Fiscalberry
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename={#NombreSetup}
SetupIconFile=..\src\fiscalberry\ui\assets\fiscalberry.ico
UninstallDisplayIcon={app}\{#AppExeName}
UninstallDisplayName={#AppName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "es"; MessagesFile: "compiler:Languages\Spanish.isl"

; Las dependencias de PyInstaller (_internal) de la versión anterior se borran
; antes de copiar las nuevas: una DLL o un módulo que la versión nueva ya no
; trae, si queda ahí, puede cargarse en su lugar y romper el arranque.
[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"
Type: files; Name: "{app}\{#OtraVariante}.exe"

[Files]
Source: "..\dist\{#Variante}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Fiscalberry"; Filename: "{app}\{#AppExeName}"
Name: "{autodesktop}\Fiscalberry"; Filename: "{app}\{#AppExeName}"
; La carpeta Inicio (shell:startup), que es donde se busca lo que abre solo.
#ifdef CLI
Name: "{userstartup}\Fiscalberry"; Filename: "{app}\{#AppExeName}"; Flags: runminimized
#else
Name: "{userstartup}\Fiscalberry"; Filename: "{app}\{#AppExeName}"; Parameters: "--minimized"
#endif

; Hasta la 3.7.0 el arranque con la sesión era esta clave. Se quita: con el
; acceso de la carpeta Inicio, Fiscalberry se abriría dos veces.
[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "Fiscalberry"; Flags: deletevalue uninsdeletevalue

; La desinstalación NO borra el config.ini ni los logs (viven en
; %LOCALAPPDATA%\Fiscalberry, fuera de {app}): al reinstalar se reutiliza la
; vinculación con el comercio.

[Run]
; Actualización silenciosa del auto-updater (/RELAUNCH=1): volver a abrir
; Fiscalberry sin mostrarlo. Sin skipifsilent: es justamente el caso silencioso
; el que tiene que relanzar.
#ifdef CLI
Filename: "{app}\{#AppExeName}"; Flags: nowait runminimized; Check: DebeRelanzar
#else
Filename: "{app}\{#AppExeName}"; Parameters: "--minimized"; Flags: nowait; Check: DebeRelanzar
#endif
; Instalación hecha por una persona: ofrecer abrirlo al terminar.
Filename: "{app}\{#AppExeName}"; Description: "Abrir Fiscalberry"; Flags: nowait postinstall skipifsilent

[Code]
const
  { El mismo nombre que src/fiscalberry/common/single_instance.py: existe   }
  { mientras Fiscalberry esté abierto, y lo libera Windows al cerrarse.     }
  MutexFiscalberry = 'Local\FiscalberrySingleInstance';
  SegundosDeEspera = 60;
  ClaveDeArranque = 'Software\Microsoft\Windows\CurrentVersion\Run';
  ClaveMuiCache = 'Software\Classes\Local Settings\Software\Microsoft\Windows\Shell\MuiCache';
  ClaveCarpetas = 'Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders';
  CarpetaDescargas = '{374DE290-123F-4565-9164-39C4925E467B}';
  { Las carpetas de CarpetaDeAccesos. }
  UltimaCarpetaDeAccesos = 5;
  BarraDeTareas = 5;

var
  { Versiones anteriores encontradas en esta PC (.exe y .zip), con su ruta. }
  Copias: TStringList;

function GetCurrentProcessId(): Cardinal;
  external 'GetCurrentProcessId@kernel32.dll stdcall';

function FiscalberryAbierto(): Boolean;
begin
  Result := CheckForMutexes(MutexFiscalberry);
end;

function EsperarQueSeCierre(): Boolean;
var
  Vueltas: Integer;
begin
  Vueltas := 0;
  while FiscalberryAbierto() and (Vueltas < SegundosDeEspera * 2) do
  begin
    Sleep(500);
    Vueltas := Vueltas + 1;
  end;
  Result := not FiscalberryAbierto();
end;

{ Con Fiscalberry abierto no se pueden reemplazar sus archivos.             }
{ - En silencio (el auto-updater): Fiscalberry se está cerrando solo para   }
{   dejar instalar; se espera hasta SegundosDeEspera.                       }
{ - Con una persona delante: se le explica cómo cerrarlo, con Reintentar.   }
function PedirQueSeCierre(Silencioso: Boolean; Accion: String): Boolean;
begin
  Result := True;
  if not FiscalberryAbierto() then
    Exit;

  if Silencioso then
  begin
    Log('Fiscalberry sigue abierto: se espera hasta ' + IntToStr(SegundosDeEspera) + ' segundos a que se cierre.');
    Result := EsperarQueSeCierre();
    if Result then
      Log('Fiscalberry se cerró: se continúa con la ' + Accion + '.')
    else
      Log('Fiscalberry no se cerró a tiempo: se cancela la ' + Accion + '.');
    Exit;
  end;

  while FiscalberryAbierto() do
  begin
    if MsgBox('Fiscalberry está abierto y hay que cerrarlo para continuar con la ' + Accion + '.' + #13#10#13#10 +
              'Hacé clic derecho en el ícono de Fiscalberry, junto al reloj de Windows, elegí "Salir (deja de imprimir)" y después tocá Reintentar.' + #13#10#13#10 +
              'Si lo que tenés abierto es un cartel de error o la ventana negra de Fiscalberry, cerralo.',
              mbError, MB_RETRYCANCEL) = IDCANCEL then
    begin
      Result := False;
      Exit;
    end;
  end;
end;

{ ------------------------------------------------------------------------ }
{ Versiones anteriores                                                      }
{                                                                           }
{ Antes de este instalador Fiscalberry se bajaba suelto: un .exe (hasta la  }
{ 3.5) o una carpeta con _internal (desde la 3.6), en cualquier lugar de la }
{ PC. Todas las versiones usan el mismo config.ini, así que una vieja y una }
{ nueva abiertas a la vez se pelean por la misma cola de impresión.         }
{                                                                           }
{ Se buscan al empezar, se muestran antes de instalar, se cierran antes de  }
{ copiar y se borran recién con la versión nueva instalada.                 }
{ ------------------------------------------------------------------------ }

function EmpiezaCon(Texto, Prefijo: String): Boolean;
begin
  Result := CompareText(Copy(Texto, 1, Length(Prefijo)), Prefijo) = 0;
end;

{ fiscalberry-win.exe, fiscalberry-gui.exe, "fiscalberry-gui (1).exe"...    }
{ Nunca un FiscalberrySetup.exe, ni lo que el updater guarda en la carpeta  }
{ de datos, donde también están la vinculación y las impresoras.            }
function EsEjecutableDeFiscalberry(Ruta: String): Boolean;
var
  Nombre: String;
begin
  Nombre := Lowercase(ExtractFileName(Ruta));
  Result := EmpiezaCon(Nombre, 'fiscalberry') and (ExtractFileExt(Nombre) = '.exe') and
            (Pos('setup', Nombre) = 0) and
            not EmpiezaCon(Ruta, ExpandConstant('{localappdata}\Fiscalberry\'));
end;

{ Los comprimidos que se bajaban: fiscalberry-windows-gui.zip y -cli.zip.   }
function EsZipDeFiscalberry(Ruta: String): Boolean;
var
  Nombre: String;
begin
  Nombre := Lowercase(ExtractFileName(Ruta));
  Result := EmpiezaCon(Nombre, 'fiscalberry-win') and (ExtractFileExt(Nombre) = '.zip');
end;

{ El desinstalador al lado solo lo tiene la instalada: así no se la confunde }
{ con una vieja aunque la ruta venga escrita de otra forma (JUANPE~1).       }
function EsDeEstaInstalacion(Ruta: String): Boolean;
begin
  Result := EmpiezaCon(Ruta, AddBackslash(ExpandConstant('{app}'))) or
            FileExists(AddBackslash(ExtractFileDir(Ruta)) + 'unins000.exe');
end;

procedure AnotarCopia(Ruta: String);
begin
  if (EsEjecutableDeFiscalberry(Ruta) or EsZipDeFiscalberry(Ruta)) and FileExists(Ruta) and
     (Copias.IndexOf(Ruta) < 0) then
    Copias.Add(Ruta);
end;

{ De '"C:\x\fiscalberry-gui.exe" --minimized' o 'C:\x\fiscalberry-gui.exe.FriendlyAppName', la ruta del .exe. }
function RutaDelExe(Texto: String): String;
begin
  Result := Trim(Texto);
  StringChangeEx(Result, '"', '', True);
  Result := Copy(Result, 1, Pos('.exe', Lowercase(Result)) + 3);
end;

{ Los Fiscalberry abiertos por esta persona: una línea "pid=ruta" cada uno.  }
{ La ruta viene vacía si se abrió como administrador.                       }
procedure ProcesosAbiertos(Lista: TStringList);
var
  Localizador, Wmi, Procesos, Proceso: Variant;
  I, Sesion, Pid: Integer;
  Ruta: String;
begin
  Lista.Clear;
  try
    Localizador := CreateOleObject('WbemScripting.SWbemLocator');
    Wmi := Localizador.ConnectServer('.', 'root\CIMV2');
    Procesos := Wmi.ExecQuery('SELECT SessionId FROM Win32_Process WHERE ProcessId = ' + IntToStr(GetCurrentProcessId()));
    Proceso := Procesos.ItemIndex(0);
    Sesion := Proceso.SessionId;
    Procesos := Wmi.ExecQuery('SELECT ProcessId, ExecutablePath FROM Win32_Process WHERE Name LIKE ''fiscalberry%.exe'' AND SessionId = ' + IntToStr(Sesion));
    for I := 0 to Procesos.Count - 1 do
    begin
      Proceso := Procesos.ItemIndex(I);
      Ruta := '';
      if not VarIsNull(Proceso.ExecutablePath) then
        Ruta := Proceso.ExecutablePath;
      Pid := Proceso.ProcessId;
      if (Ruta = '') or EsEjecutableDeFiscalberry(Ruta) then
        Lista.Add(IntToStr(Pid) + '=' + Ruta);
    end;
  except
    Log('No se pudieron leer los programas abiertos: ' + GetExceptionMessage);
  end;
end;

procedure BuscarEnProcesos();
var
  Lista: TStringList;
  I: Integer;
begin
  Lista := TStringList.Create;
  try
    ProcesosAbiertos(Lista);
    for I := 0 to Lista.Count - 1 do
      AnotarCopia(Copy(Lista[I], Pos('=', Lista[I]) + 1, Length(Lista[I])));
  finally
    Lista.Free;
  end;
end;

function DestinoDelAcceso(Lnk: String): String;
var
  Shell, Acceso: Variant;
begin
  Result := '';
  try
    Shell := CreateOleObject('WScript.Shell');
    Acceso := Shell.CreateShortcut(Lnk);
    Result := Acceso.TargetPath;
  except
    Log('No se pudo leer el acceso directo ' + Lnk + ': ' + GetExceptionMessage);
  end;
end;

{ Los accesos directos de Carpeta que abren un Fiscalberry.                  }
procedure AccesosDeFiscalberry(Carpeta: String; Lista: TStringList);
var
  Archivo: TFindRec;
begin
  Lista.Clear;
  if FindFirst(AddBackslash(Carpeta) + '*.lnk', Archivo) then
  try
    repeat
      if EsEjecutableDeFiscalberry(DestinoDelAcceso(AddBackslash(Carpeta) + Archivo.Name)) then
        Lista.Add(AddBackslash(Carpeta) + Archivo.Name);
    until not FindNext(Archivo);
  finally
    FindClose(Archivo);
  end;
end;

{ Las carpetas con accesos directos: Inicio y escritorio, los propios y los  }
{ de todos los usuarios, el menú y lo anclado a la barra de tareas.         }
function CarpetaDeAccesos(Indice: Integer): String;
begin
  case Indice of
    0: Result := ExpandConstant('{userstartup}');
    1: Result := ExpandConstant('{userdesktop}');
    2: Result := ExpandConstant('{commonstartup}');
    3: Result := ExpandConstant('{commondesktop}');
    4: Result := ExpandConstant('{userprograms}');
    5: Result := ExpandConstant('{userappdata}\Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar');
  else
    Result := '';
  end;
end;

procedure BuscarEnAccesos();
var
  Lista: TStringList;
  Carpeta, I: Integer;
begin
  Lista := TStringList.Create;
  try
    for Carpeta := 0 to UltimaCarpetaDeAccesos do
    begin
      AccesosDeFiscalberry(CarpetaDeAccesos(Carpeta), Lista);
      for I := 0 to Lista.Count - 1 do
        AnotarCopia(DestinoDelAcceso(Lista[I]));
    end;
  finally
    Lista.Free;
  end;
end;

{ Lo que arranca con la sesión y lo que alguna vez se abrió desde Windows.  }
procedure BuscarEnRegistro();
var
  Nombres: TArrayOfString;
  Valor: String;
  I: Integer;
begin
  if RegGetValueNames(HKCU, ClaveDeArranque, Nombres) then
    for I := 0 to GetArrayLength(Nombres) - 1 do
      if RegQueryStringValue(HKCU, ClaveDeArranque, Nombres[I], Valor) then
        AnotarCopia(RutaDelExe(Valor));
  if RegGetValueNames(HKCU, ClaveMuiCache, Nombres) then
    for I := 0 to GetArrayLength(Nombres) - 1 do
      AnotarCopia(RutaDelExe(Nombres[I]));
end;

{ Los .exe y .zip de Carpeta y de sus subcarpetas fiscalberry*.              }
procedure BuscarEnCarpeta(Carpeta: String; Niveles: Integer);
var
  Archivo: TFindRec;
begin
  if (Carpeta <> '') and FindFirst(AddBackslash(Carpeta) + 'fiscalberry*', Archivo) then
  try
    repeat
      if Archivo.Attributes and FILE_ATTRIBUTE_DIRECTORY = 0 then
        AnotarCopia(AddBackslash(Carpeta) + Archivo.Name)
      else if Niveles > 0 then
        BuscarEnCarpeta(AddBackslash(Carpeta) + Archivo.Name, Niveles - 1);
    until not FindNext(Archivo);
  finally
    FindClose(Archivo);
  end;
end;

procedure BuscarCopias();
var
  Descargas: String;
begin
  if not RegQueryStringValue(HKCU, ClaveCarpetas, CarpetaDescargas, Descargas) then
    Descargas := ExpandConstant('{%USERPROFILE}\Downloads');
  BuscarEnProcesos();
  BuscarEnAccesos();
  BuscarEnRegistro();
  BuscarEnCarpeta(Descargas, 2);
  BuscarEnCarpeta(ExpandConstant('{userdesktop}'), 2);
  BuscarEnCarpeta(ExpandConstant('{userstartup}'), 2);
  BuscarEnCarpeta(ExpandConstant('{commonstartup}'), 2);
  BuscarEnCarpeta(ExpandConstant('{userdocs}'), 2);
  BuscarEnCarpeta(ExpandConstant('{%USERPROFILE}'), 2);
  BuscarEnCarpeta(ExpandConstant('{sd}\'), 2);
end;

{ Las que hay que quitar: todas menos la de la carpeta donde se instala.     }
function CopiasAQuitar(Separador: String): String;
var
  I: Integer;
begin
  Result := '';
  for I := 0 to Copias.Count - 1 do
    if not EsDeEstaInstalacion(Copias[I]) then
      Result := Result + Separador + Copias[I];
end;

{ Cuántas versiones anteriores siguen abiertas; con Cerrar, las cierra.      }
{ Forzar solo si no se cerraron por las buenas: la cola de impresión está   }
{ en disco desde la 3.1, pero antes un ticket a medio salir se perdía.      }
function AnterioresAbiertas(Cerrar, Forzar: Boolean): Integer;
var
  Lista: TStringList;
  I, Codigo: Integer;
  Ruta, Parametros: String;
begin
  Result := 0;
  Lista := TStringList.Create;
  try
    ProcesosAbiertos(Lista);
    for I := 0 to Lista.Count - 1 do
    begin
      Ruta := Copy(Lista[I], Pos('=', Lista[I]) + 1, Length(Lista[I]));
      if EsDeEstaInstalacion(Ruta) then
        Continue;
      Result := Result + 1;
      if not Cerrar then
        Continue;
      Parametros := '/T /PID ' + Copy(Lista[I], 1, Pos('=', Lista[I]) - 1);
      if Forzar then
        Parametros := '/F ' + Parametros;
      Log('Se cierra la versión anterior: ' + Ruta + ' (taskkill ' + Parametros + ')');
      Exec(ExpandConstant('{sys}\taskkill.exe'), Parametros, '', SW_HIDE, ewWaitUntilTerminated, Codigo);
    end;
  finally
    Lista.Free;
  end;
end;

function CerrarAnteriores(): Boolean;
var
  Vueltas: Integer;
begin
  Result := AnterioresAbiertas(True, False) = 0;
  Vueltas := 0;
  while not Result and (Vueltas < 20) do
  begin
    Sleep(500);
    Vueltas := Vueltas + 1;
    Result := AnterioresAbiertas(Vueltas >= 10, True) = 0;
  end;
end;

{ Borra los accesos directos de versiones anteriores: los nuevos ya están en }
{ Inicio, el escritorio y el menú. Los anclados a la barra de tareas, que un }
{ instalador no puede crear, pasan a abrir la nueva. Devuelve los que no se  }
{ pudieron borrar (los de todos los usuarios piden permiso de administrador).}
function QuitarAccesos(): String;
var
  Lista: TStringList;
  Shell, Acceso: Variant;
  Nuevo: String;
  Carpeta, I: Integer;
begin
  Result := '';
  Nuevo := ExpandConstant('{app}\{#AppExeName}');
  Lista := TStringList.Create;
  try
    for Carpeta := 0 to UltimaCarpetaDeAccesos do
    begin
      AccesosDeFiscalberry(CarpetaDeAccesos(Carpeta), Lista);
      for I := 0 to Lista.Count - 1 do
      begin
        if (CompareText(DestinoDelAcceso(Lista[I]), Nuevo) = 0) or
           (CompareText(Lista[I], ExpandConstant('{userstartup}\Fiscalberry.lnk')) = 0) or
           (CompareText(Lista[I], ExpandConstant('{autodesktop}\Fiscalberry.lnk')) = 0) then
          Continue;
        Log('Acceso directo de una versión anterior: ' + Lista[I]);
        if Carpeta <> BarraDeTareas then
        begin
          if not DeleteFile(Lista[I]) then
          begin
            Log('No se pudo borrar.');
            Result := Result + #13#10 + Lista[I];
          end;
        end
        else
        try
          Shell := CreateOleObject('WScript.Shell');
          Acceso := Shell.CreateShortcut(Lista[I]);
          Acceso.TargetPath := Nuevo;
          Acceso.WorkingDirectory := ExpandConstant('{app}');
          Acceso.IconLocation := Nuevo + ',0';
          Acceso.Arguments := '';
          Acceso.Save();
        except
          Log('No se pudo actualizar: ' + GetExceptionMessage);
        end;
      end;
    end;
  finally
    Lista.Free;
  end;
end;

procedure QuitarArranques();
var
  Nombres: TArrayOfString;
  Valor: String;
  I: Integer;
begin
  if RegGetValueNames(HKCU, ClaveDeArranque, Nombres) then
    for I := 0 to GetArrayLength(Nombres) - 1 do
      if RegQueryStringValue(HKCU, ClaveDeArranque, Nombres[I], Valor) then
        if EsEjecutableDeFiscalberry(RutaDelExe(Valor)) and not EsDeEstaInstalacion(RutaDelExe(Valor)) then
        begin
          Log('Arranque con la sesión de una versión anterior: ' + Nombres[I]);
          RegDeleteValue(HKCU, ClaveDeArranque, Nombres[I]);
        end;
end;

{ Borra el .zip, o el .exe y, si es una carpeta de Fiscalberry (_internal\escpos solo   }
{ está en las nuestras), sus librerías y el respaldo del updater. Cualquier }
{ otro archivo que haya en la carpeta queda.                                }
function BorrarCopia(Ruta: String): Boolean;
var
  Carpeta: String;
  Intentos: Integer;
begin
  Carpeta := ExtractFileDir(Ruta);
  Result := DeleteFile(Ruta);
  Intentos := 0;
  while not Result and FileExists(Ruta) and (Intentos < 10) do
  begin
    { Recién cerrado, Windows o el antivirus pueden retenerlo un momento.    }
    Sleep(500);
    Intentos := Intentos + 1;
    Result := DeleteFile(Ruta);
  end;
  Result := not FileExists(Ruta);
  if not Result then
    Exit;

  if EsEjecutableDeFiscalberry(Ruta) and DirExists(Carpeta + '\_internal\escpos') then
  begin
    DelTree(Carpeta + '\_internal', True, True, True);
    if DirExists(Carpeta + '.fb-backup\_internal\escpos') then
      DelTree(Carpeta + '.fb-backup', True, True, True);
  end;
  { RemoveDir solo borra carpetas vacías.                                    }
  while EmpiezaCon(ExtractFileName(Carpeta), 'fiscalberry') and RemoveDir(Carpeta) do
    Carpeta := ExtractFileDir(Carpeta);
end;

procedure QuitarAnteriores();
var
  I: Integer;
  Quedaron: String;
begin
  Quedaron := QuitarAccesos();
  QuitarArranques();
  for I := 0 to Copias.Count - 1 do
  begin
    if EsDeEstaInstalacion(Copias[I]) or not FileExists(Copias[I]) then
      Continue;
    if BorrarCopia(Copias[I]) then
      Log('Versión anterior borrada: ' + Copias[I])
    else
    begin
      Log('Versión anterior que no se pudo borrar: ' + Copias[I]);
      Quedaron := Quedaron + #13#10 + Copias[I];
    end;
  end;
  if (Quedaron <> '') and not WizardSilent() then
    MsgBox('Fiscalberry quedó instalado, pero esta versión anterior no se pudo borrar. No la vuelvas a abrir; borrala a mano:' + #13#10 + Quedaron,
           mbInformation, MB_OK);
end;

function InitializeSetup(): Boolean;
begin
  Copias := TStringList.Create;
  { Antes de esperar: el updater de una copia suelta se está cerrando, y con }
  { el programa abierto se sabe dónde está.                                 }
  try
    BuscarCopias();
  except
    Log('No se pudieron buscar todas las versiones anteriores: ' + GetExceptionMessage);
  end;
  if Copias.Count > 0 then
    Log('Fiscalberry que ya hay en esta PC (versión anterior o esta misma): ' + Copias.CommaText);
  Result := PedirQueSeCierre(WizardSilent(), 'instalación');
end;

function UpdateReadyMemo(Space, NewLine, MemoUserInfoInfo, MemoDirInfo, MemoTypeInfo, MemoComponentsInfo, MemoGroupInfo, MemoTasksInfo: String): String;
begin
  Result := MemoDirInfo;
  if MemoTasksInfo <> '' then
    Result := Result + NewLine + NewLine + MemoTasksInfo;
  if CopiasAQuitar('') <> '' then
    Result := Result + NewLine + NewLine + 'Versiones anteriores que se van a quitar:' + CopiasAQuitar(NewLine + Space) +
              NewLine + NewLine + 'La vinculación y las impresoras configuradas se conservan.';
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if CerrarAnteriores() then
    Exit;
  Log('No se pudo cerrar la versión anterior.');
  { En silencio lo pidió el updater, que ya se cerró: cancelar dejaría a la   }
  { PC sin Fiscalberry.                                                     }
  if not WizardSilent() then
    Result := 'La versión anterior de Fiscalberry sigue abierta y no se pudo cerrar. Cerrala y volvé a intentar; si no encontrás cómo, reiniciá la PC y abrí de nuevo este instalador.';
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  try
    QuitarAnteriores();
  except
    Log('No se pudieron quitar todas las versiones anteriores: ' + GetExceptionMessage);
  end;
end;

function InitializeUninstall(): Boolean;
begin
  Result := PedirQueSeCierre(UninstallSilent(), 'desinstalación');
end;

function DebeRelanzar(): Boolean;
begin
  Result := ExpandConstant('{param:RELAUNCH|0}') = '1';
end;
