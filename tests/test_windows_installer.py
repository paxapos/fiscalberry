# coding=utf-8
from pathlib import Path

from fiscalberry.common.updater.selftest import OK_MARKER
from fiscalberry.desktop.main import consume_start_minimized


ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "installer" / "fiscalberry.iss"
PRUEBA_INSTALADOR = ROOT / "installer" / "test_installer.ps1"
RELEASE_WORKFLOW = ROOT / ".github" / "workflows" / "build-release.yml"
INSTALLER_WORKFLOW = ROOT / ".github" / "workflows" / "windows-installer.yml"


def test_consume_minimized_antes_de_cargar_kivy():
    argv = ["fiscalberry-gui.exe", "--minimized", "--otro"]

    assert consume_start_minimized(argv) is True
    assert argv == ["fiscalberry-gui.exe", "--otro"]


def test_arranque_normal_no_modifica_los_argumentos():
    argv = ["fiscalberry-gui.exe", "--otro"]

    assert consume_start_minimized(argv) is False
    assert argv == ["fiscalberry-gui.exe", "--otro"]


def test_instalador_es_por_usuario_y_empaqueta_onedir_completo():
    contenido = INSTALLER.read_text(encoding="utf-8-sig")

    assert "PrivilegesRequired=lowest" in contenido
    assert "DefaultDirName={localappdata}\\Programs\\Fiscalberry" in contenido
    assert 'Source: "..\\dist\\{#Variante}\\*"' in contenido
    assert "recursesubdirs" in contenido


def test_el_mismo_guion_arma_el_instalador_de_la_gui_y_el_de_la_consola():
    """Mismo AppId y misma carpeta: instalar una reemplaza a la otra."""
    contenido = INSTALLER.read_text(encoding="utf-8-sig")

    assert '#define NombreSetup "FiscalberrySetup-CLI"' in contenido
    assert '#define NombreSetup "FiscalberrySetup"' in contenido
    assert "OutputBaseFilename={#NombreSetup}" in contenido
    assert contenido.count("AppId=") == 1
    assert 'Name: "{app}\\{#OtraVariante}.exe"' in contenido
    for workflow in (RELEASE_WORKFLOW, INSTALLER_WORKFLOW):
        texto = workflow.read_text(encoding="utf-8")
        assert "installer/fiscalberry.iss" in texto and "/DCLI" in texto, workflow.name
        assert "fiscalberry-cli.spec" in texto, workflow.name


def test_instalador_deja_acceso_en_el_escritorio_y_en_la_carpeta_inicio():
    """Siempre, sin casilla: son por donde lo busca la gente (shell:startup)."""
    contenido = INSTALLER.read_text(encoding="utf-8-sig")
    lineas = contenido.splitlines()

    escritorio = [l for l in lineas if l.startswith('Name: "{autodesktop}\\Fiscalberry"')]
    inicio = [l for l in lineas if l.startswith('Name: "{userstartup}\\Fiscalberry"')]
    assert len(escritorio) == 1 and "Tasks:" not in escritorio[0]
    assert "[Tasks]" not in contenido
    # Arranca oculta: la GUI en la bandeja, la consola minimizada.
    assert len(inicio) == 2
    assert any('Parameters: "--minimized"' in l for l in inicio)
    assert any("runminimized" in l for l in inicio)
    # La clave Run de la 3.7.0 se quita: arrancaría dos veces.
    run = next(l for l in lineas if 'ValueName: "Fiscalberry"' in l)
    assert "ValueType: none" in run and "deletevalue" in run


def test_release_compila_y_prueba_el_instalador():
    contenido = RELEASE_WORKFLOW.read_text(encoding="utf-8")

    assert "installer/fiscalberry.iss" in contenido
    paso = _paso(contenido, "Test Windows Installer")
    assert "./installer/test_installer.ps1" in paso
    assert "-Version \"${{ needs.version.outputs.version }}\"" in paso
    # Sin esto Kivy aborta con código 2 al ver `--selftest` en argv.
    assert "KIVY_NO_ARGS: 1" in paso


def _paso(contenido, nombre):
    """Texto de un step del workflow, desde su `- name:` hasta el siguiente."""
    inicio = contenido.index(f"- name: {nombre}")
    fin = contenido.find("- name: ", inicio + 1)
    return contenido[inicio:fin if fin != -1 else None]


def test_la_prueba_del_instalador_espera_al_exe_y_exige_la_marca_real():
    """
    Lo que hacía que la prueba no pudiera pasar nunca:

    - `& exe` no espera a un ejecutable de subsistema GUI y deja $LASTEXITCODE
      sin asignar: hay que usar Start-Process -Wait.
    - Buscaba "SELFTEST OK" cuando la marca real es OK_MARKER + versión.
    """
    script = PRUEBA_INSTALADOR.read_text(encoding="utf-8")

    assert "-Wait -PassThru" in script
    assert "$LASTEXITCODE" not in script.split("param(", 1)[1]
    assert '@("--selftest", "--report"' in script
    assert f'"{OK_MARKER} $Version"' in script
    assert "SELFTEST OK" not in script


def test_la_prueba_cubre_actualizacion_relanzado_y_desinstalacion():
    """Los criterios de aceptación de #187 para el instalador."""
    script = PRUEBA_INSTALADOR.read_text(encoding="utf-8")

    # Actualización silenciosa con la app abierta: el setup espera al mutex.
    assert '"Local\\FiscalberrySingleInstance"' in script
    assert "New-Object System.Threading.Mutex" in script
    assert "/RELAUNCH=1" in script and "/CLOSEAPPLICATIONS" in script
    # La actualización conserva el desinstalador.
    assert "La actualización borró unins000.exe" in script
    # Relanzado y desinstalación que conserva la vinculación.
    assert "=== Iniciando Fiscalberry GUI ===" in script
    assert "config.ini" in script


def test_instalador_espera_al_mutex_y_relanza_en_silencio():
    from fiscalberry.common.single_instance import WINDOWS_MUTEX_NAME

    contenido = INSTALLER.read_text(encoding="utf-8-sig")

    assert f"'{WINDOWS_MUTEX_NAME}'" in contenido
    assert "function InitializeSetup(): Boolean;" in contenido
    assert "function InitializeUninstall(): Boolean;" in contenido
    assert "CheckForMutexes(MutexFiscalberry)" in contenido
    # Relanzado del auto-updater: sin skipifsilent y solo con /RELAUNCH=1.
    consola, gui = [l for l in contenido.splitlines() if "Check: DebeRelanzar" in l]
    assert "runminimized" in consola
    assert 'Parameters: "--minimized"' in gui
    assert "skipifsilent" not in consola + gui
    assert "{param:RELAUNCH|0}" in contenido


def test_instalador_borra_restos_de_la_version_anterior_y_habla_espanol():
    contenido = INSTALLER.read_text(encoding="utf-8-sig")

    assert '[InstallDelete]\nType: filesandordirs; Name: "{app}\\_internal"' in contenido
    assert 'MessagesFile: "compiler:Languages\\Spanish.isl"' in contenido


def test_la_consola_se_prueba_sin_simular_la_placa_de_video():
    """El runner no tiene OpenGL 2: es la PC donde la GUI muestra el cartel y no abre."""
    paso_8 = PRUEBA_INSTALADOR.read_text(encoding="utf-8").split('Paso "8.')[1]

    sin_placa = paso_8.index("$env:KIVY_GL_BACKEND = $null")
    con_placa = paso_8.index("$env:KIVY_GL_BACKEND = $glSimulado")
    assert sin_placa < paso_8.index("Selftest $exeConsola") < paso_8.index("/RELAUNCH=1") < con_placa


def test_compilar_en_ci_no_se_cuelga_por_falta_de_placa_de_video():
    for workflow in (RELEASE_WORKFLOW, INSTALLER_WORKFLOW):
        contenido = workflow.read_text(encoding="utf-8")
        for paso in ("Build Windows GUI", "Build Windows CLI"):
            assert "KIVY_GL_BACKEND: mock" in _paso(contenido, paso), (workflow.name, paso)


def test_instalador_tiene_bom_para_que_inno_lea_los_acentos():
    assert INSTALLER.read_bytes().startswith(b"\xef\xbb\xbf")


def test_release_publica_el_instalador():
    contenido = RELEASE_WORKFLOW.read_text(encoding="utf-8")

    assert "name: fiscalberry-windows-installer" in contenido
    assert "./artifacts/FiscalberrySetup.exe" in contenido
    assert "./artifacts/FiscalberrySetup-CLI.exe" in contenido


def test_el_release_marca_los_zip_de_windows_para_que_nadie_los_baje():
    """
    No se pueden sacar todavía: los bajan solas las versiones viejas para
    actualizarse. La etiqueta reemplaza al nombre en la página del release y no
    cambia el link ni el nombre que busca el updater.
    """
    paso = _paso(RELEASE_WORKFLOW.read_text(encoding="utf-8"), "Etiquetar las descargas de Windows")

    assert "continue-on-error: true" in paso
    for archivo in ("FiscalberrySetup.exe", "FiscalberrySetup-CLI.exe",
                    "fiscalberry-windows-gui.zip", "fiscalberry-windows-cli.zip"):
        assert archivo in paso
    assert paso.count("No bajar") == 2


def test_instalador_quita_las_versiones_anteriores_y_la_ci_lo_prueba():
    contenido = INSTALLER.read_text(encoding="utf-8-sig")
    script = PRUEBA_INSTALADOR.read_text(encoding="utf-8")

    # Se cierran antes de copiar y se borran recién con la nueva instalada.
    assert "function PrepareToInstall(" in contenido
    assert "CurStep = ssPostInstall" in contenido
    # La vinculación, las impresoras y los setups del updater viven ahí.
    assert "{localappdata}\\Fiscalberry" in contenido
    assert "No se borró: " in script
    assert "Se borraron archivos ajenos" in script
    assert "se perdería la vinculación" in script
