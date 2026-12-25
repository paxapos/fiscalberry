"""
El último paso: instalar lo que ya se bajó y se verificó.

Es lo único que cambia por plataforma, y cada una tiene su propia limitación:

- Linux/Raspberry: se puede reemplazar el archivo de un binario EN USO (el
  kernel mantiene vivo el inodo viejo mientras haya un fd abierto), así que el
  swap es un `os.replace` atómico.
- Windows: NO se puede. Hace falta que otro proceso haga el cambio cuando éste
  ya murió. Se usa el propio binario nuevo como ayudante, para no tener que
  distribuir un ejecutable extra.
- Android: el reemplazo lo hace el sistema y SIEMPRE requiere que el usuario
  acepte. No hay instalación silenciosa fuera de Play Store, y tampoco hay
  reversión automática.
- Source (Raspberry desde código): se reinstala el paquete con pip.
"""

import os
import shutil
import subprocess
import sys

from fiscalberry.common.fiscalberry_logger import getLogger
from fiscalberry.common.updater import commit_guard, install_kind
from fiscalberry.common.updater.selftest import make_executable

logger = getLogger("Updater")

BACKUP_SUFFIX = ".fb-backup"
INCOMING_SUFFIX = ".fb-new"
# Donde el ayudante aparta la instalación rota durante una reversión, cuando el
# lugar de BACKUP_SUFFIX lo ocupa justo lo que se está restaurando.
DISCARD_SUFFIX = ".fb-descartada"

# Archivos que Windows/macOS crean solos dentro de cualquier carpeta. No indican
# que la carpeta tenga contenido del usuario, así que no bloquean el reemplazo.
_ARCHIVOS_DEL_SISTEMA = {"desktop.ini", "thumbs.db", ".ds_store"}

# Cuánto espera el binario nuevo a que se libere el candado de instancia única
# tras relanzarse. El proceso viejo puede tardar en morir del todo.
RELAUNCH_LOCK_WAIT = "30"


class ApplyError(Exception):
    pass


def _es_windows():
    return os.name == "nt"


def _carpeta_neutral():
    """
    Una carpeta de trabajo que no esté dentro de ninguna instalación.

    En Windows, la carpeta actual (cwd) de un proceso vivo NO se puede renombrar
    ni borrar: el sistema la mantiene abierta sin permiso de borrado para otros.
    Un ayudante que heredara como cwd la carpeta que tiene que reemplazar se
    estaría bloqueando a sí mismo.
    """
    import tempfile
    return tempfile.gettempdir()


def _mismo_camino(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def verificar_destino(destino_dir, nuevo_dir, binario=None):
    """
    Se niega a reemplazar una carpeta que no sea SOLO la instalación.

    El reemplazo mueve la carpeta entera a un respaldo que después se borra. Si
    alguien sacó el .exe y `_internal` de su carpeta y los dejó sueltos en
    Descargas o en el Escritorio, la "carpeta de instalación" pasa a ser esa, y
    actualizar terminaría borrando todo lo que el usuario tiene ahí. Se exige
    que cada cosa que haya en el destino exista también en el paquete nuevo.
    """
    if not os.path.isdir(destino_dir):
        raise ApplyError(f"la instalación {destino_dir} no es una carpeta")
    if binario and not os.path.isfile(os.path.join(destino_dir, binario)):
        raise ApplyError(f"{destino_dir} no contiene {binario}")

    del_paquete = {n.lower() for n in os.listdir(nuevo_dir)}
    ajenos = sorted(
        n for n in os.listdir(destino_dir)
        if n.lower() not in del_paquete and n.lower() not in _ARCHIVOS_DEL_SISTEMA
    )
    if ajenos:
        muestra = ", ".join(ajenos[:5]) + ("..." if len(ajenos) > 5 else "")
        raise ApplyError(
            f"la carpeta {destino_dir} tiene archivos que no son de Fiscalberry "
            f"({muestra}); no se reemplaza para no borrarlos. Hay que dejar "
            f"Fiscalberry en una carpeta propia.")


def _bajo_systemd():
    """systemd define INVOCATION_ID para cada unidad que lanza."""
    return bool(os.environ.get("INVOCATION_ID"))


def _relanzar(binario):
    """
    Arranca el binario nuevo como proceso independiente y devuelve el control.

    Solo se usa cuando NADIE nos va a reiniciar. Bajo systemd no se llama: ahí
    alcanza con salir, y lanzar un hijo además provocaría dos instancias
    peleando por el mismo client id de MQTT.
    """
    entorno = dict(os.environ)
    entorno["FISCALBERRY_LOCK_WAIT"] = RELAUNCH_LOCK_WAIT
    # La misma carpeta de trabajo que tiene al abrirlo con doble clic o desde
    # un acceso directo: no heredar la del ayudante (un temporal).
    kwargs = {"env": entorno, "close_fds": True,
              "cwd": os.path.dirname(os.path.abspath(binario))}
    if os.name == "posix":
        kwargs["start_new_session"] = True
    else:
        # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        kwargs["creationflags"] = 0x00000008 | 0x00000200
    subprocess.Popen([binario], **kwargs)


def _limpiar(ruta):
    """Borra un archivo o directorio sobrante. Nunca lanza."""
    try:
        if os.path.isdir(ruta) and not os.path.islink(ruta):
            shutil.rmtree(ruta, ignore_errors=True)
        elif os.path.exists(ruta):
            os.remove(ruta)
    except OSError:
        pass


# --------------------------------------------------------------------------
# Linux / POSIX empaquetado
# --------------------------------------------------------------------------

def apply_posix(nuevo_dir, destino_dir, version, version_previa, binario=None):
    """
    Reemplaza la CARPETA de instalación completa y pide reinicio.

    Los builds son onedir: el ejecutable convive con `_internal/`, que trae el
    intérprete y todas las librerías. Cambiar solo el ejecutable dejaría un
    `_internal` de la versión vieja al lado de un binario nuevo, combinación
    que puede directamente no arrancar. Por eso se mueve el directorio entero.

    En POSIX renombrar un directorio que contiene el ejecutable en uso es
    seguro: el kernel resuelve por inodo, y el proceso actual sigue vivo con
    los archivos que ya tenía abiertos. Igual se sale enseguida.
    """
    verificar_destino(destino_dir, nuevo_dir, binario)

    backup_dir = destino_dir + BACKUP_SUFFIX
    entrante = destino_dir + INCOMING_SUFFIX

    _limpiar(backup_dir)
    _limpiar(entrante)

    try:
        # Se copia al lado del destino (mismo filesystem) para que el rename
        # final sea atómico y no un copiado largo a medio camino.
        shutil.copytree(nuevo_dir, entrante)
        if binario:
            make_executable(os.path.join(entrante, binario))
    except Exception as e:
        _limpiar(entrante)
        raise ApplyError(f"no se pudo preparar la versión nueva: {e}")

    # La marca va ANTES de tocar la instalación viva: si el proceso muere entre
    # medio, lo peor que pasa es revertir a un respaldo idéntico a lo actual.
    commit_guard.arm(version, version_previa, destino_dir, backup_dir)

    try:
        os.rename(destino_dir, backup_dir)
    except Exception as e:
        commit_guard.clear()
        _limpiar(entrante)
        raise ApplyError(f"no se pudo respaldar la instalación actual: {e}")

    try:
        os.rename(entrante, destino_dir)
    except Exception as e:
        # Ventana crítica: el destino no existe. Se devuelve el respaldo YA.
        try:
            os.rename(backup_dir, destino_dir)
            commit_guard.clear()
            logger.error("Falló el reemplazo; se restauró la instalación previa.")
        except Exception as e2:
            logger.critical(
                "Falló el reemplazo (%s) y tampoco se pudo restaurar (%s). "
                "La instalación quedó en %s.", e, e2, backup_dir)
        _limpiar(entrante)
        raise ApplyError(f"no se pudo instalar la versión nueva: {e}")

    logger.info("Instalación reemplazada por la versión %s. Reiniciando...", version)
    if not _bajo_systemd():
        try:
            _relanzar(os.path.join(destino_dir, binario) if binario else destino_dir)
        except Exception as e:
            logger.error("No se pudo relanzar automáticamente: %s. "
                         "Hay que abrir Fiscalberry de nuevo a mano.", e)
    return True


# --------------------------------------------------------------------------
# Windows
# --------------------------------------------------------------------------

def apply_windows(nuevo_dir, destino_dir, version, version_previa, binario=None):
    """
    Windows no deja tocar un .exe en uso, así que el cambio lo hace un ayudante
    una vez que este proceso murió.

    El ayudante es una COPIA COMPLETA de la carpeta nueva, en un temporal: al
    ser onedir, el ejecutable necesita su `_internal` al lado para arrancar, y
    copiar solo el .exe daría un ayudante que no corre. Se usa la versión nueva
    (y no la vieja) para que el código que hace el reemplazo sea el más
    reciente.
    """
    import tempfile

    if not binario:
        raise ApplyError("falta el nombre del ejecutable para el ayudante")

    # Antes de cerrar nada: si la carpeta no se puede reemplazar, el programa
    # sigue abierto y solo queda el error en el log.
    verificar_destino(destino_dir, nuevo_dir, binario)

    base_tmp = tempfile.mkdtemp(prefix="fb-apply-")
    ayudante_dir = os.path.join(base_tmp, "nuevo")
    try:
        shutil.copytree(nuevo_dir, ayudante_dir)
    except Exception as e:
        _limpiar(base_tmp)
        raise ApplyError(f"no se pudo preparar el ayudante de actualización: {e}")

    ayudante_exe = os.path.join(ayudante_dir, binario)
    if not os.path.isfile(ayudante_exe):
        _limpiar(base_tmp)
        raise ApplyError(f"el ayudante no contiene {binario}")

    commit_guard.arm(version, version_previa, destino_dir,
                     destino_dir + BACKUP_SUFFIX)

    entorno = dict(os.environ)
    entorno["FISCALBERRY_LOCK_WAIT"] = RELAUNCH_LOCK_WAIT
    try:
        subprocess.Popen(
            [ayudante_exe, "--apply-update",
             "--pid", str(os.getpid()),
             "--src", ayudante_dir,
             "--dst", destino_dir,
             "--exe", binario],
            env=entorno,
            close_fds=True,
            # Sin esto el ayudante hereda nuestra cwd, que al abrir desde un
            # acceso directo o con doble clic ES `destino_dir`, y Windows no
            # le deja renombrarla. Ver _carpeta_neutral().
            cwd=base_tmp,
            creationflags=0x00000008 | 0x00000200,
        )
    except Exception as e:
        commit_guard.clear()
        _limpiar(base_tmp)
        raise ApplyError(f"no se pudo lanzar el ayudante de actualización: {e}")

    logger.info("Ayudante lanzado; al cerrarse este proceso queda la versión %s.",
                version)
    return True


def run_apply_helper(pid, src, dst, exe=None, timeout=120):
    """
    Modo ayudante (`--apply-update`): esperar a que muera el proceso viejo,
    poner la carpeta nueva en lugar de la instalada y relanzar.

    Corre en un proceso aparte, desde un temporal; su salida no la ve nadie,
    así que todo lo importante va al log de archivo.

    Si no puede completar el reemplazo, vuelve a abrir la versión que estaba:
    el proceso viejo ya se cerró para dejarlo trabajar, y un ayudante que
    falla en silencio deja al local sin Fiscalberry hasta que alguien lo abra
    a mano.
    """
    import time

    # Lo primero: salir de la carpeta a reemplazar. Quien lanzó a este ayudante
    # puede ser una versión anterior que no le fija la cwd (todas hasta 3.6.6),
    # y entonces la heredamos: es la carpeta de instalación, y mientras sea
    # nuestra cwd Windows no deja renombrarla. Hacerlo acá, del lado del binario
    # NUEVO, es lo que permite que esos equipos se destraben solos.
    try:
        os.chdir(_carpeta_neutral())
    except OSError as e:
        logger.warning("El ayudante no pudo cambiar de carpeta de trabajo: %s", e)

    exe_instalado = os.path.join(dst, exe) if exe else None

    def reabrir_la_anterior():
        if exe_instalado and os.path.isfile(exe_instalado):
            try:
                _relanzar(exe_instalado)
                logger.warning("Se volvió a abrir la versión instalada (%s).",
                               exe_instalado)
            except Exception as e:
                logger.error("Tampoco se pudo volver a abrir %s: %s",
                             exe_instalado, e)

    logger.info("Ayudante de actualización: esperando a que termine el pid %s", pid)
    limite = time.monotonic() + timeout
    while time.monotonic() < limite:
        if not _proceso_vivo(pid):
            break
        time.sleep(0.5)
    else:
        # El proceso viejo sigue vivo: no hay nada que reabrir.
        logger.error("El proceso %s no terminó en %ss; se cancela el reemplazo.",
                     pid, timeout)
        commit_guard.clear()
        return 1

    # Margen para que Windows libere del todo los archivos del proceso muerto.
    time.sleep(2.0)

    try:
        verificar_destino(dst, src, exe)
    except ApplyError as e:
        logger.error("No se reemplaza la instalación: %s", e)
        commit_guard.clear()
        reabrir_la_anterior()
        return 1

    backup = dst + BACKUP_SUFFIX
    if _mismo_camino(src, backup):
        # Reversión lanzada desde el propio respaldo (así lo hacía rollback()
        # hasta 3.6.6): `backup` es de donde estamos corriendo y lo que hay que
        # restaurar. Borrarlo sería destruir la versión buena; la instalación
        # rota se aparta con otro nombre.
        apartado = dst + DISCARD_SUFFIX
    else:
        apartado = backup
    _limpiar(apartado)

    # Windows puede tener el directorio tomado unos instantes más; se reintenta.
    for intento in range(1, 6):
        try:
            if os.path.isdir(dst):
                os.rename(dst, apartado)
            break
        except Exception as e:
            logger.warning("Intento %d de apartar %s falló: %s", intento, dst, e)
            time.sleep(2.0)
    else:
        logger.error("No se pudo apartar %s. Se cancela la actualización.", dst)
        commit_guard.clear()
        reabrir_la_anterior()
        return 1

    try:
        shutil.copytree(src, dst)
    except Exception as e:
        logger.error("Falló la instalación en %s (%s). Restaurando la anterior.",
                     dst, e)
        _limpiar(dst)
        try:
            os.rename(apartado, dst)
            commit_guard.clear()
        except Exception as e2:
            logger.critical("Tampoco se pudo restaurar: %s. Quedó en %s", e2, apartado)
            return 1
        reabrir_la_anterior()
        return 1

    destino_exe = exe_instalado or dst
    logger.info("Instalación reemplazada. Relanzando %s", destino_exe)
    try:
        _relanzar(destino_exe)
    except Exception as e:
        logger.error("No se pudo relanzar tras actualizar: %s", e)
        return 1
    return 0


def _proceso_vivo(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if os.name == "nt":
        try:
            salida = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15)
            return str(pid) in (salida.stdout or b"").decode("latin-1", "replace")
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


# --------------------------------------------------------------------------
# Android
# --------------------------------------------------------------------------

def _intent_del_resultado(contexto):
    """
    El aviso con el que Android informa cómo va la instalación (entre otras
    cosas, que falta la confirmación del usuario).

    Va dirigido a la propia app: Android 14 rechaza, para las apps que apuntan
    a esa versión, un PendingIntent modificable cuyo Intent no dice a quién va.
    """
    from jnius import autoclass

    paquete = contexto.getPackageName()
    intent = autoclass("android.content.Intent")(paquete + ".APK_INSTALL_RESULT")
    intent.setPackage(paquete)
    return intent


def android_puede_completar_la_instalacion():
    """
    True si este APK trae quién reciba el aviso de `_intent_del_resultado`.

    Sin ese receptor la pantalla de confirmación no se abre nunca y la
    instalación no puede terminar: bajar el APK es gastar datos y disco para
    nada. Si no se puede averiguar se devuelve False por lo mismo.
    """
    try:
        from fiscalberry.common.android_context import get_android_context

        contexto = get_android_context()
        if contexto is None:
            return False
        receptores = contexto.getPackageManager().queryBroadcastReceivers(
            _intent_del_resultado(contexto), 0)
        return receptores is not None and not receptores.isEmpty()
    except Exception as e:
        logger.debug("No se pudo consultar quién recibe el resultado de instalar: %s", e)
        return False


def apply_android(apk_path, version, version_previa):
    """
    Le entrega al instalador del sistema el APK ya descargado y verificado.
    El instalador se queda con su copia: el archivo se puede borrar al volver.

    Limitaciones que NO son nuestras y conviene tener presentes:
    - El usuario tiene que aceptar. No existe instalación silenciosa sideload.
    - La firma del APK debe coincidir con la instalada, o Android rechaza.
    - No hay reversión automática: si la versión nueva no abre, hay que ir al
      local. Por eso acá no se arma la marca de commit_guard: no habría quién
      la resuelva.
    """
    try:
        from fiscalberry.common.android_context import get_android_context
    except Exception as e:
        raise ApplyError(f"no se pudo acceder a las APIs de Android: {e}")

    contexto = get_android_context()
    if contexto is None:
        raise ApplyError("no hay contexto de Android disponible")

    if not _apk_es_compatible(contexto, apk_path, version):
        raise ApplyError("el APK descargado no pasó la verificación local")

    try:
        _instalar_con_package_installer(contexto, apk_path)
    except Exception as e:
        raise ApplyError(f"no se pudo abrir el instalador de Android: {e}")

    logger.info("Versión %s entregada al instalador de Android. "
                "Falta que el usuario acepte.", version)
    return True


def _instalar_con_package_installer(contexto, apk_path):
    """
    Instala vía PackageInstaller en vez de un Intent con FileProvider.

    Se elige esta API a propósito: la alternativa (ACTION_VIEW con content://)
    obliga a declarar un FileProvider en el manifest y un recurso de rutas, y
    tocar el manifest de p4a es justo lo que más veces rompió el build de
    Android. PackageInstaller no necesita nada de eso, solo el permiso
    REQUEST_INSTALL_PACKAGES que ya está en el .spec.

    El usuario igual tiene que aceptar: sin ser device owner no existe la
    instalación silenciosa, y no es algo que podamos sortear.
    """
    from jnius import autoclass

    PendingIntent = autoclass("android.app.PendingIntent")
    SessionParams = autoclass("android.content.pm.PackageInstaller$SessionParams")
    BuildVersion = autoclass("android.os.Build$VERSION")

    installer = contexto.getPackageManager().getPackageInstaller()
    params = SessionParams(SessionParams.MODE_FULL_INSTALL)
    session_id = installer.createSession(params)
    session = installer.openSession(session_id)

    try:
        salida = session.openWrite("fiscalberry.apk", 0, -1)
        try:
            with open(apk_path, "rb") as fh:
                while True:
                    trozo = fh.read(256 * 1024)
                    if not trozo:
                        break
                    salida.write(bytearray(trozo), 0, len(trozo))
            session.fsync(salida)
        finally:
            salida.close()

        # El PendingIntent que recibe el resultado debe ser MUTABLE: el sistema
        # le agrega extras al confirmar. Con FLAG_IMMUTABLE, commit() falla.
        FLAG_MUTABLE = 0x02000000
        flags = FLAG_MUTABLE if BuildVersion.SDK_INT >= 31 else 0
        pending = PendingIntent.getBroadcast(
            contexto, session_id, _intent_del_resultado(contexto), flags)
        session.commit(pending.getIntentSender())
    except Exception:
        try:
            session.abandon()
        except Exception:
            pass
        raise


def _apk_es_compatible(contexto, apk_path, version_esperada):
    """
    Antes de molestar al usuario, comprobar que el APK sirve.

    Se mira la versión y la firma. Si la firma no coincide con la de la app
    instalada, Android va a rechazar la actualización igual: mejor detectarlo
    acá y dejarlo en el log que mostrar un error críptico del sistema.
    """
    try:
        from jnius import autoclass

        PackageManager = autoclass("android.content.pm.PackageManager")
        pm = contexto.getPackageManager()
        GET_SIGNATURES = 64

        info = pm.getPackageArchiveInfo(apk_path, GET_SIGNATURES)
        if info is None:
            logger.error("El APK descargado no se pudo leer.")
            return False

        nombre_version = info.versionName
        if version_esperada and nombre_version and nombre_version != version_esperada:
            logger.error("El APK dice ser %s pero se esperaba %s.",
                         nombre_version, version_esperada)
            return False

        instalado = pm.getPackageInfo(contexto.getPackageName(), GET_SIGNATURES)
        firmas_apk = {s.toCharsString() for s in (info.signatures or [])}
        firmas_inst = {s.toCharsString() for s in (instalado.signatures or [])}
        if firmas_apk and firmas_inst and not (firmas_apk & firmas_inst):
            logger.error(
                "La firma del APK no coincide con la de la app instalada: "
                "Android rechazaría la actualización. Se descarta.")
            return False
        return True
    except Exception as e:
        # No poder verificar no debería bloquear para siempre; se avisa fuerte.
        logger.warning("No se pudo verificar el APK localmente (%s). Se continúa.", e)
        return True


# --------------------------------------------------------------------------
# Instalación desde código (Raspberry)
# --------------------------------------------------------------------------

def apply_source(tarball, version, version_previa, previo=None):
    """
    Reinstala el paquete con pip desde el tarball LOCAL del release, ya
    verificado contra su SHA256SUMS.

    Acá no hay binario que respaldar, así que la reversión es reinstalar
    `previo`: el tarball de la versión anterior, también verificado (None si no
    se pudo bajar). La prueba se hace DESPUÉS de instalar (no hay forma de
    probar el paquete sin instalarlo) y si falla se revierte en el acto.
    """
    if not _pip_install(tarball):
        raise ApplyError("pip no pudo instalar la versión nueva")

    ok, detalle = _selftest_modulo(version)
    if not ok:
        logger.error("La versión %s no pasa el selftest tras instalarse (%s). "
                     "Volviendo a %s.", version, detalle, version_previa)
        if not previo or not _pip_install(previo):
            logger.critical(
                "No se pudo revertir a %s. El servicio puede quedar inestable; "
                "hace falta intervención manual.", version_previa)
        raise ApplyError("la versión nueva no pasó el selftest; se revirtió")

    logger.info("Paquete actualizado a %s. Reiniciando...", version)
    return True


def _pip_install(origen):
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--upgrade", origen],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=900)
    except Exception as e:
        logger.error("pip falló: %s", e)
        return False
    if proc.returncode != 0:
        logger.error("pip devolvió %s: %s", proc.returncode,
                     (proc.stdout or b"")[-800:].decode("utf-8", "replace"))
        return False
    return True


def _selftest_modulo(version_esperada):
    from fiscalberry.common.updater.selftest import OK_MARKER
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "fiscalberry.cli.main", "--selftest"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180)
    except Exception as e:
        return False, str(e)
    salida = (proc.stdout or b"").decode("utf-8", "replace")
    if proc.returncode != 0:
        return False, f"código {proc.returncode}: {salida[-300:]}"
    if f"{OK_MARKER} {version_esperada}" not in salida:
        return False, f"marca ausente: {salida[-300:]}"
    return True, "ok"


# --------------------------------------------------------------------------
# Reversión (la decide commit_guard, la ejecuta la plataforma)
# --------------------------------------------------------------------------

def rollback(pendiente, binario=None):
    """Restaura la instalación respaldada. Devuelve True si quedó restaurada."""
    if getattr(pendiente, "method", None) == commit_guard.METODO_INSTALADOR:
        # Se instaló con FiscalberrySetup.exe: se revierte reinstalando el
        # setup de la versión anterior, no moviendo carpetas.
        from fiscalberry.common.updater import installer
        return installer.revertir(pendiente)

    if not pendiente.backup_exists():
        logger.error("No hay respaldo en %s: no se puede revertir.", pendiente.backup)
        commit_guard.clear()
        return False

    destino = pendiente.target

    if _es_windows():
        # Mismo problema que al instalar: los archivos están en uso, así que el
        # cambio lo hace un ayudante cuando este proceso muera.
        #
        # El ayudante corre desde una COPIA del respaldo, no desde el respaldo
        # mismo: el ayudante aparta la instalación a `<destino>.fb-backup`, que
        # es justamente la carpeta del respaldo, y las versiones hasta 3.6.6 la
        # borraban primero, destruyendo la versión buena desde la que corrían.
        exe = binario or _adivinar_exe(pendiente.backup)
        if not exe:
            logger.critical("No se encontró el ejecutable dentro de %s: "
                            "no se puede revertir.", pendiente.backup)
            return False

        import tempfile
        base_tmp = tempfile.mkdtemp(prefix="fb-rollback-")
        copia = os.path.join(base_tmp, "anterior")
        try:
            shutil.copytree(pendiente.backup, copia)
        except Exception as e:
            _limpiar(base_tmp)
            logger.critical("No se pudo preparar la reversión: %s", e)
            return False

        entorno = dict(os.environ)
        entorno["FISCALBERRY_LOCK_WAIT"] = RELAUNCH_LOCK_WAIT
        try:
            subprocess.Popen(
                [os.path.join(copia, exe), "--apply-update",
                 "--pid", str(os.getpid()),
                 "--src", copia,
                 "--dst", destino,
                 "--exe", exe],
                env=entorno, close_fds=True,
                cwd=base_tmp,
                creationflags=0x00000008 | 0x00000200)
        except Exception as e:
            _limpiar(base_tmp)
            logger.critical("No se pudo lanzar la reversión: %s", e)
            return False
        # La marca se borra acá y no la deja para el ayudante: el ayudante es el
        # binario VIEJO y, si es anterior a este arreglo, no la borra al
        # terminar. La versión restaurada vería la marca con los arranques
        # agotados y "revertiría" a lo que quedó en el respaldo: la versión rota.
        # No hay carrera: el ayudante no toca nada hasta que este proceso muera.
        commit_guard.mark_reverted(pendiente.version)
        commit_guard.clear()
        logger.warning("Reversión a %s lanzada; este proceso debe cerrarse.",
                       pendiente.previous_version)
        return True

    entrante = destino + INCOMING_SUFFIX
    _limpiar(entrante)
    try:
        # Se aparta lo que no sirve y se devuelve el respaldo a su lugar. Como
        # ambos están en el mismo filesystem, los renames son instantáneos.
        if os.path.isdir(destino):
            os.rename(destino, entrante)
        os.rename(pendiente.backup, destino)
    except Exception as e:
        logger.critical("Falló la reversión a %s: %s", pendiente.previous_version, e)
        return False
    finally:
        _limpiar(entrante)

    commit_guard.mark_reverted(pendiente.version)
    commit_guard.clear()
    logger.warning("Revertido a la versión %s.", pendiente.previous_version)
    return True


def _adivinar_exe(directorio):
    """Nombre del .exe dentro de una carpeta de instalación de Fiscalberry."""
    try:
        for nombre in os.listdir(directorio):
            if nombre.lower().startswith("fiscalberry-") and nombre.lower().endswith(".exe"):
                return nombre
    except OSError:
        pass
    return None


def apply_for_kind(kind, **kwargs):
    """Despacha al applier que corresponde a esta instalación."""
    if kind == install_kind.ANDROID:
        return apply_android(kwargs["apk_path"], kwargs["version"],
                             kwargs["version_previa"])
    if kind == install_kind.SOURCE:
        return apply_source(kwargs["tarball"], kwargs["version"],
                            kwargs["version_previa"], kwargs.get("previo"))
    if kind in (install_kind.WINDOWS_GUI, install_kind.WINDOWS_CLI):
        return apply_windows(kwargs["nuevo_dir"], kwargs["destino_dir"],
                             kwargs["version"], kwargs["version_previa"],
                             binario=kwargs.get("binario"))
    return apply_posix(kwargs["nuevo_dir"], kwargs["destino_dir"],
                       kwargs["version"], kwargs["version_previa"],
                       binario=kwargs.get("binario"))
