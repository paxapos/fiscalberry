"""
El hilo que decide cuándo y qué actualizar.

Regla central: **tener instalado exactamente lo que dice el último release**,
no "actualizar si hay algo más nuevo". La diferencia importa: si un release sale
malo y se borra, GitHub vuelve a apuntar al anterior y la flota baja sola. Con
la regla "solo hacia adelante", un release malo sería irreversible a distancia.

Regla de seguridad: esto es un servidor de impresión. Actualizar con un ticket
en la cola es perder el ticket, así que nunca se aplica nada si el spooler tiene
trabajo pendiente.
"""

import os
import threading
import time

from fiscalberry.common.fiscalberry_logger import getLogger
from fiscalberry.common.updater import (
    appliers,
    commit_guard,
    install_kind,
    release_source,
    selftest,
    staging,
)
from fiscalberry.version import VERSION

logger = getLogger("Updater")

# Primer chequeo al arrancar: se espera un rato para no competir con la conexión
# inicial ni con la ráfaga de impresiones de la apertura del local.
FIRST_CHECK_DELAY_SECONDS = 300
DEFAULT_INTERVAL_HOURS = 6
# Si la cola de impresión está ocupada, se reintenta pronto en vez de esperar
# el intervalo completo.
BUSY_RETRY_SECONDS = 600

# Un solo chequeo a la vez en todo el proceso: el periódico y el pedido por
# comando remoto (ver `request_check`) bajan y aplican cosas, y dos de esos en
# paralelo se pisarían el staging y el reemplazo. Es de módulo y no de instancia
# porque `request_remote_update` puede armar un servicio al vuelo.
_CHECK_LOCK = threading.Lock()

# El servicio que arrancó `start()`, para que el comando remoto use ese y no
# arme otro.
_active = None


def spooler_idle():
    """
    True si NO hay trabajo de impresión pendiente.

    Se mira el spooler solo si ya existe: preguntarle a `get_print_spooler()`
    lo crearía (y arrancaría su hilo) en un proceso que quizá nunca imprime.
    """
    try:
        from fiscalberry.common import ComandosHandler
        spooler = getattr(ComandosHandler, "_print_spooler", None)
        if spooler is None:
            return True
        return spooler.pending_count() == 0
    except Exception as e:
        logger.debug(f"No se pudo consultar la cola de impresión: {e}")
        # Ante la duda, NO actualizar.
        return False


MOTIVO_TIENDA = "a esta instalación la actualiza Google Play"
MOTIVO_A_MANO = ("este APK no puede completar una instalación en Android: "
                 "las versiones nuevas se instalan a mano")


def _por_que_no_se_actualiza(kind):
    """(estado, motivo) si esta instalación no se actualiza sola; None si sí."""
    if not install_kind.updates_itself(kind):
        return ("tienda", MOTIVO_TIENDA)
    if (kind == install_kind.ANDROID
            and not appliers.android_puede_completar_la_instalacion()):
        return ("manual", MOTIVO_A_MANO)
    return None


class UpdaterService:
    def __init__(self, config=None, shutdown_cb=None, repo=None):
        self._config = config
        self._shutdown_cb = shutdown_cb
        self._repo = repo or release_source.DEFAULT_REPO
        self._stop = threading.Event()
        self._thread = None
        self.last_result = None
        # Android: la versión que ya se le entregó al instalador del sistema y
        # espera que el usuario la acepte.
        self._ofrecida = None

    # -- configuración ----------------------------------------------------

    def _cfg(self, clave, defecto):
        if self._config is None:
            return defecto
        try:
            valor = self._config.get("Updater", clave, fallback=defecto)
            return valor if valor not in ("", None) else defecto
        except Exception:
            return defecto

    def enabled(self):
        valor = str(self._cfg("enabled", "true")).strip().lower()
        return valor not in ("false", "0", "no", "off")

    def interval_seconds(self):
        try:
            horas = float(self._cfg("check_interval_hours", DEFAULT_INTERVAL_HOURS))
        except (TypeError, ValueError):
            horas = DEFAULT_INTERVAL_HOURS
        return max(600.0, horas * 3600.0)

    # -- ciclo de vida ----------------------------------------------------

    def start(self):
        global _active
        if not self.enabled():
            logger.info("Auto-actualización desactivada por configuración.")
            return None
        if self._thread and self._thread.is_alive():
            return self._thread
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="fiscalberry-updater")
        self._thread.start()
        _active = self
        return self._thread

    def stop(self):
        global _active
        self._stop.set()
        if _active is self:
            _active = None

    def _loop(self):
        # Espera inicial interrumpible.
        if self._stop.wait(FIRST_CHECK_DELAY_SECONDS):
            return
        while not self._stop.is_set():
            try:
                resultado = self.check_once()
            except Exception as e:
                logger.error("Error inesperado en el chequeo de actualización: %s", e)
                resultado = ("error", str(e))
            self.last_result = resultado

            if resultado and resultado[0] in ("tienda", "manual"):
                # A esta instalación la actualiza Google Play, o se actualiza
                # a mano: no hay nada que volver a chequear, el hilo termina acá.
                return

            espera = (BUSY_RETRY_SECONDS if resultado and resultado[0] == "ocupado"
                      else self.interval_seconds())
            if self._stop.wait(espera):
                return

    # -- el chequeo -------------------------------------------------------

    def request_check(self):
        """
        Pedido remoto de "actualizá ahora" (comando `upgrade`): el mismo chequeo
        que el periódico, contra `releases/latest`, con las mismas garantías.

        No bloquea: el comando llega por el callback de MQTT y la descarga puede
        tardar minutos, así que el chequeo corre en un hilo propio. Devuelve
        `{"accepted", "current"}` (y "reason" si no se aceptó); el resultado
        del chequeo queda en `last_result` y en el log.
        """
        impedimento = _por_que_no_se_actualiza(install_kind.detect())
        if impedimento:
            return {"accepted": False, "current": VERSION, "reason": impedimento[1]}

        # Quien lo pide tiene a alguien frente al equipo: la versión que quedó
        # esperando la confirmación del usuario se le vuelve a ofrecer.
        self._ofrecida = None

        # El lock se toma acá y lo suelta el hilo al terminar: así "aceptado"
        # significa que el chequeo realmente va a correr.
        if not _CHECK_LOCK.acquire(blocking=False):
            return {"accepted": False, "current": VERSION,
                    "reason": "ya hay un chequeo en curso"}
        try:
            hilo = threading.Thread(target=self._chequeo_remoto, daemon=True,
                                    name="fiscalberry-updater-remoto")
            hilo.start()
        except Exception:
            _CHECK_LOCK.release()
            raise
        return {"accepted": True, "current": VERSION}

    def _chequeo_remoto(self):
        try:
            self.last_result = self._check_once_sin_lock()
            logger.info("Chequeo remoto de actualización: %s", self.last_result)
        except Exception as e:
            logger.error("Error inesperado en el chequeo remoto: %s", e)
            self.last_result = ("error", str(e))
        finally:
            _CHECK_LOCK.release()

    def check_once(self):
        """
        Un ciclo completo. Devuelve (estado, detalle) para logs y tests.

        Estados: al-dia, revertida, sin-artefacto, sin-checksums, ocupado,
                 descartado, aplicado, error, tienda (la actualiza Google Play),
                 manual (este APK no puede instalar: se actualiza a mano),
                 ofrecida (Android: el usuario todavía no aceptó esa versión).
        """
        if not _CHECK_LOCK.acquire(blocking=False):
            # "ocupado" hace que el bucle periódico reintente pronto.
            return ("ocupado", "ya hay un chequeo en curso")
        try:
            return self._check_once_sin_lock()
        finally:
            _CHECK_LOCK.release()

    def _check_once_sin_lock(self):
        kind = install_kind.detect()

        impedimento = _por_que_no_se_actualiza(kind)
        if impedimento:
            # Antes de tocar la red: ni consultar el release ni bajar el APK.
            logger.info("Actualizaciones automáticas propias desactivadas: %s.",
                        impedimento[1])
            return impedimento

        # Restos de un ciclo que no llegó a terminar (el proceso murió con la
        # descarga a medias).
        try:
            staging.cleanup_stale()
        except Exception as e:
            logger.debug(f"No se pudo limpiar el staging viejo: {e}")

        try:
            release = release_source.fetch_latest(self._repo)
        except release_source.ReleaseUnavailable as e:
            logger.info("No se pudo consultar el release vigente (%s). "
                        "Se reintenta más tarde.", e)
            return ("error", str(e))

        if not release.version:
            return ("error", "el release no tiene tag")

        if release.version == VERSION:
            logger.debug("Ya corriendo la versión vigente (%s).", VERSION)
            return ("al-dia", VERSION)

        if release.version == commit_guard.reverted_version():
            # Ya se instaló una vez en este equipo, no arrancó y se revirtió.
            # Reinstalarla es repetir el ciclo: el local deja de imprimir en
            # cada vuelta. Se espera a que salga otra versión (o a que se borre
            # este release, y latest vuelva a la que está corriendo).
            logger.warning("La versión %s se revirtió en este equipo porque no "
                           "arrancaba: no se vuelve a instalar.", release.version)
            return ("revertida", release.version)

        if release.version == self._ofrecida:
            # En Android instala el usuario, cuando acepta: hasta entonces la
            # versión no cambia, y sin esto se bajaría el APK en cada chequeo.
            logger.debug("La versión %s ya está esperando que el usuario la "
                         "acepte.", release.version)
            return ("ofrecida", release.version)

        direccion = release_source.compare(release.version, VERSION)
        verbo = "Actualizando" if direccion > 0 else "Volviendo atrás"
        logger.info("%s: instalada %s, vigente %s.", verbo, VERSION, release.version)

        nombre_asset = install_kind.asset_name(kind)
        asset = release.asset(nombre_asset) if nombre_asset else None
        if not asset:
            # Pasa de verdad: el build de Android es best-effort y la CI publica
            # el release igual si falla. No es un error, es "no hay nada para mí".
            # Desde código sí lo es: sin el tarball no hay nada verificable.
            log = logger.error if kind == install_kind.SOURCE else logger.info
            log("El release %s no trae %s: nada que hacer en esta plataforma.",
                release.tag, nombre_asset)
            return ("sin-artefacto", nombre_asset)

        sums = release_source.fetch_checksums(release)
        esperado = sums.get(nombre_asset)
        if not esperado:
            logger.error("Sin checksum publicado para %s: no se actualiza "
                         "(preferimos quedarnos como estamos antes que "
                         "instalar algo sin verificar).", nombre_asset)
            return ("sin-checksums", nombre_asset)

        dir_staging = staging.new_staging()
        try:
            descarga = os.path.join(dir_staging, nombre_asset)
            staging.download(asset["url"], descarga, esperado,
                             expected_size=asset.get("size"))

            if kind == install_kind.ANDROID:
                return self._aplicar_android(descarga, release, dir_staging)

            if kind == install_kind.SOURCE:
                return self._aplicar_source(descarga, release, dir_staging)

            if install_kind.uses_installer(kind):
                return self._aplicar_instalador(kind, descarga, release,
                                                dir_staging)

            return self._aplicar_binario(kind, descarga, release, dir_staging)
        except staging.StagingError as e:
            logger.error("Actualización descartada: %s", e)
            staging.cleanup(dir_staging)
            return ("descartado", str(e))
        except appliers.ApplyError as e:
            logger.error("No se pudo aplicar la actualización: %s", e)
            staging.cleanup(dir_staging)
            return ("error", str(e))

    def _aplicar_binario(self, kind, descarga, release, dir_staging):
        # Onedir: se reemplaza la CARPETA de instalación, no un archivo suelto.
        # El ejecutable necesita su `_internal` de la misma versión al lado.
        destino = install_kind.current_app_dir(kind)
        if not destino:
            staging.cleanup(dir_staging)
            return ("error", "no se pudo determinar la instalación a reemplazar")

        nombre_binario = install_kind.binary_name(kind)
        extraido = staging.extract(descarga, os.path.join(dir_staging, "x"))
        nuevo_dir = staging.find_app_dir(
            extraido, install_kind.app_dir_name(kind), nombre_binario)
        binario = os.path.join(nuevo_dir, nombre_binario)

        # LA prueba que importa: que el binario nuevo arranque de verdad.
        ok, detalle = selftest.run(binario, expected_version=release.version)
        if not ok:
            logger.error("El binario %s NO pasó el selftest: %s. "
                         "Se descarta y seguimos en %s.",
                         release.version, detalle, VERSION)
            staging.cleanup(dir_staging)
            return ("descartado", detalle)
        logger.info("El binario %s pasó el selftest.", release.version)

        if not spooler_idle():
            logger.info("Hay impresiones pendientes: se pospone la actualización.")
            staging.cleanup(dir_staging)
            return ("ocupado", "cola de impresión no vacía")

        appliers.apply_for_kind(kind, nuevo_dir=nuevo_dir, destino_dir=destino,
                                binario=nombre_binario,
                                version=release.version, version_previa=VERSION)
        staging.cleanup(dir_staging)
        self._pedir_reinicio()
        return ("aplicado", release.version)

    def _aplicar_instalador(self, kind, setup, release, dir_staging):
        """
        GUI de Windows: corre FiscalberrySetup.exe, que pisa la versión
        anterior completa. Ver updater/installer.py.
        """
        from fiscalberry.common.updater import installer

        destino = install_kind.current_app_dir(kind)
        if not destino:
            staging.cleanup(dir_staging)
            return ("error", "no se pudo determinar la instalación a reemplazar")

        # El respaldo se baja ANTES de mirar la cola: puede tardar, y la cola
        # tiene que estar vacía justo antes de cerrar, no un rato antes.
        respaldo = installer.preparar_respaldo(VERSION, self._repo)

        if not spooler_idle():
            logger.info("Hay impresiones pendientes: se pospone la actualización.")
            staging.cleanup(dir_staging)
            return ("ocupado", "cola de impresión no vacía")

        installer.aplicar(setup, destino, release.version, VERSION, respaldo)
        staging.cleanup(dir_staging)
        self._pedir_reinicio()
        return ("aplicado", release.version)

    def _aplicar_android(self, apk, release, dir_staging):
        if not spooler_idle():
            logger.info("Hay impresiones pendientes: se pospone la actualización.")
            staging.cleanup(dir_staging)
            return ("ocupado", "cola de impresión no vacía")
        appliers.apply_android(apk, release.version, VERSION)
        staging.cleanup(dir_staging)
        self._ofrecida = release.version
        return ("aplicado", release.version)

    def _aplicar_source(self, tarball, release, dir_staging):
        # El respaldo se baja ANTES de mirar la cola, como en _aplicar_instalador.
        previo = self._tarball_previo(dir_staging)
        if not spooler_idle():
            staging.cleanup(dir_staging)
            return ("ocupado", "cola de impresión no vacía")
        appliers.apply_source(tarball, release.version, VERSION, previo)
        staging.cleanup(dir_staging)
        self._pedir_reinicio()
        return ("aplicado", release.version)

    def _tarball_previo(self, dir_staging):
        """
        El tarball verificado de la versión que corre, para revertir si la nueva
        no pasa el selftest. None si no se pudo: se actualiza igual, sin reversión.
        """
        nombre = install_kind.asset_name(install_kind.SOURCE)
        release = release_source.release_for_tag(
            f"v{VERSION}", [nombre, release_source.CHECKSUMS_ASSET], self._repo)
        try:
            return staging.download(
                release.asset(nombre)["url"],
                os.path.join(dir_staging, f"previo-{nombre}"),
                release_source.fetch_checksums(release).get(nombre))
        except staging.StagingError as e:
            logger.warning("Sin tarball verificado de %s para revertir (%s): si "
                           "la versión nueva no arranca, hay que reinstalar a mano.",
                           VERSION, e)
            return None

    def _pedir_reinicio(self):
        """
        Termina este proceso para que arranque el binario nuevo.

        Quién lo vuelve a levantar depende del entorno: systemd en Raspberry y
        Linux, y el propio applier (que ya dejó lanzado el reemplazo) en los
        demás casos.
        """
        logger.info("Cerrando para que tome efecto la versión nueva.")
        if self._shutdown_cb:
            try:
                self._shutdown_cb()
                return
            except Exception as e:
                logger.error("El cierre ordenado falló (%s); se sale igual.", e)
        os._exit(0)


def _shutdown_del_servicio():
    """El cierre ordenado del ServiceController, si ya existe uno en este proceso."""
    try:
        from fiscalberry.common.service_controller import ServiceController
        instancia = ServiceController._instance
        return getattr(instancia, "_shutdown_for_update", None)
    except Exception as e:
        logger.debug("No se pudo obtener el cierre ordenado del servicio: %s", e)
        return None


def request_remote_update(config=None):
    """
    Punto de entrada del comando remoto `upgrade`. Ver `UpdaterService.request_check`.

    Usa el servicio que arrancó `start()`. Si la auto-actualización está
    desactivada (o aún no arrancó) arma uno al vuelo: el pedido remoto es
    explícito y vale aunque el chequeo periódico esté apagado.
    """
    servicio = _active
    if servicio is None:
        servicio = UpdaterService(config=config, shutdown_cb=_shutdown_del_servicio())
    return servicio.request_check()


# --------------------------------------------------------------------------
# Arranque: reversión y confirmación
# --------------------------------------------------------------------------

def on_process_start():
    """
    Se llama apenas arranca el proceso, antes de levantar nada.

    Si venimos de una actualización que no llegó a confirmarse varias veces
    seguidas, revierte al binario anterior.
    """
    try:
        pendiente, revertir = commit_guard.register_boot()
    except Exception as e:
        logger.warning(f"No se pudo evaluar la marca de actualización: {e}")
        return False

    if pendiente and revertir:
        if appliers.rollback(pendiente):
            logger.warning("Se revirtió a %s. Reiniciando.",
                           pendiente.previous_version)
            os._exit(0)
    return bool(pendiente)


def on_services_ready():
    """
    Se llama cuando los servicios ya levantaron. Confirma la actualización.

    Es el punto exacto donde se distingue "el binario ejecuta" de "el servicio
    funciona": el selftest ya probó lo primero; esto prueba lo segundo.
    """
    try:
        return commit_guard.confirm()
    except Exception as e:
        logger.warning(f"No se pudo confirmar la actualización: {e}")
        return False
