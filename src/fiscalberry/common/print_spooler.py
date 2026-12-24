# coding=utf-8
"""
Cola de impresión PERSISTENTE (durable) para entornos con conectividad mala.

Por qué existe:
  El camino anterior recibía un mensaje MQTT, lo encolaba en memoria (queue.Queue)
  y hacía ACK al broker ANTES de imprimir. Si la impresora estaba caída, sin papel,
  o el equipo se reiniciaba, el trabajo se perdía en silencio (el broker ya no lo
  reenvía porque cree que se entregó).

Qué hace este spooler:
  1. enqueue(): persiste el trabajo en SQLite. Recién entonces el llamador puede
     hacer ACK al broker -> el trabajo NUNCA se pierde aunque el proceso muera.
  2. Un despachador drena la cola persistente e imprime con reintentos (backoff). Si la
     impresora está caída, el job queda 'pending' y se reintenta; sobrevive reinicios.
     Cada impresora tiene su CARRIL: por impresora se imprime de a un trabajo y en
     orden de llegada, pero las impresoras no se esperan entre sí. Una que no
     responde (un connect puede tardar un minuto en rendirse) ya no demora los
     tickets de las demás.
  3. Dedup por job_id: MQTT QoS1 es "al menos una vez" y puede reentregar el mismo
     mensaje -> INSERT OR IGNORE evita imprimir dos veces el mismo ticket. Mientras
     el trabajo está en la cola protege la fila; una vez impreso (y borrado) lo
     protege una memoria acotada de job_id completados (tabla done_jobs, retenida
     un tiempo limitado), solo para tickets que traen un `jobId` explícito.

El spooler NO sabe de formatos ni de escpos: recibe un dict (ticket) y una función
print_fn(ticket) que imprime y lanza excepción si falla. Así es testeable sin escpos.

Tampoco sabe de la red: si quien lo crea quiere enterarse de cómo terminó cada
trabajo (por ejemplo para confirmárselo al servidor) pasa los callbacks opcionales
on_success / on_failure. Son best-effort: si uno lanza, solo se loguea.
"""

import os
import time
import hashlib
import json
import sqlite3
import threading
from contextlib import contextmanager

try:
    from fiscalberry.common.fiscalberry_logger import getLogger
    logger = getLogger()
except Exception:  # pragma: no cover - fallback para tests aislados
    import logging
    logger = logging.getLogger("fiscalberry.print_spooler")

APP_NAME = "fiscalberry"

# Memoria de trabajos ya impresos (ver DurablePrintSpooler._mark_done).
DONE_RETENTION = 24 * 3600.0
DONE_MAX_ROWS = 5000
_DONE_PURGE_INTERVAL = 600.0


class PermanentJobError(Exception):
    """Error de un trabajo que no tiene sentido reintentar (p. ej. payload invalido).

    El spooler lo trata como fallo final: no reintenta, lo saca de la cola (no
    vuelve tras un reinicio) y lo informa con on_failure(final=True).
    """


# Tope de la espera entre reintentos de un trabajo fallido (segundos).
MAX_RETRY_DELAY = 30.0


def default_db_path():
    """Ruta del .db en el data dir del usuario (import diferido para testeo aislado)."""
    import platformdirs
    d = platformdirs.user_data_dir(APP_NAME)
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "print_spool.db")


def compute_job_id(ticket):
    """job_id para dedup, el mismo para cualquier transporte (MQTT, Socket.IO).

    El `jobId` del ticket si viene; si no, un sha1 del JSON normalizado.
    """
    jid = ticket.get("jobId")
    if jid:
        return str(jid)
    payload = json.dumps(ticket, ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


class DurablePrintSpooler:
    def __init__(self, print_fn, db_path=None, max_attempts=1000,
                 base_delay=5.0, max_delay=MAX_RETRY_DELAY, idle_wait=5.0,
                 on_success=None, on_failure=None, on_discard=None,
                 done_retention=DONE_RETENTION, done_max_rows=DONE_MAX_ROWS,
                 lane_fn=None):
        """
        print_fn: callable(ticket_dict) -> imprime; lanza excepción si falla.
            Se llama desde el hilo del carril de la impresora: puede correr a la
            vez para impresoras DISTINTAS, nunca para la misma.
        lane_fn: callable(printer_name) -> carril, opcional. Dos nombres que
            devuelven el mismo carril son el mismo aparato y nunca imprimen a la
            vez (dos conexiones simultáneas a una impresora mezclan los tickets).
            Sin lane_fn, o si lanza, el carril es el nombre de la impresora.
        on_success: callable(job_id, ticket, result, intentos) opcional. Se llama
            cuando el trabajo se imprimió y ya se borró de la cola; `result` es lo que
            devolvió print_fn e `intentos` el número del intento que anduvo (1 = el
            primero).
        on_failure: callable(job_id, ticket, exc, intentos, final) opcional. Se llama
            tras cada intento fallido, con la cola ya actualizada; `final` es True si
            el trabajo pasó a dead-letter ('failed') o falló con un PermanentJobError
            (se quita de la cola, sin reintento) y False si se va a reintentar.
            `ticket` es None si ni siquiera se pudo leer el payload guardado.
        on_discard: callable(job_id, ticket, intentos) opcional. Se llama por cada
            trabajo que discard_all() sacó de la cola sin imprimir.
        done_retention / done_max_rows: cuánto (segundos) y cuántos job_id ya impresos
            se recuerdan para descartar reentregas del mismo `jobId`.
        Un callback que lanza NUNCA afecta al spooler: se loguea y se sigue.
        max_delay: tope (segundos) de la espera entre reintentos de un mismo trabajo.
            Política "velocidad ante todo": un trabajo que falla no frena a los
            siguientes de su impresora, y tras cada impresión EXITOSA en una impresora
            sus trabajos fallidos pendientes se reintentan enseguida (ver
            _advance_failed). Sin trabajos nuevos, se reintenta solo cada <= max_delay.
        max_attempts: tras N intentos el job pasa a 'failed' (dead-letter). Default alto
            (1000) a propósito: con backoff tope 30s son ~8 horas de reintentos, así una
            impresora caída un turno entero NO pierde el ticket. Además, los 'failed' se
            re-encolan al reiniciar el proceso (ver _recover_on_start), así que un
            "apagar y prender" siempre recupera todo lo pendiente.
        """
        self._print_fn = print_fn
        self._on_success = on_success
        self._on_failure = on_failure
        self._on_discard = on_discard
        self._db_path = db_path or default_db_path()
        self._max_attempts = max_attempts
        self._base_delay = base_delay
        self._max_delay = max_delay
        self._done_retention = done_retention
        self._done_max_rows = done_max_rows
        self._last_done_purge = 0.0
        self._idle_wait = idle_wait
        self._lane_fn = lane_fn
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        # carril -> hilo que está imprimiendo en él (None: reservado, el hilo
        # todavía no arrancó). Se lee y se escribe con self._lock tomado.
        self._en_vuelo = {}
        # carril -> hasta cuándo lo tiene quien lo pidió con ocupar().
        self._ocupados = {}
        # carril -> cuándo terminó de mandarle el último trabajo.
        self._ultimo_impreso = {}
        self._libre = threading.Condition(self._lock)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        try:
            self._conn.execute("PRAGMA journal_mode=WAL")
            # journal_mode=WAL por si solo deja synchronous en NORMAL (default de
            # SQLite en WAL). Con NORMAL el commit NO hace fsync del WAL -> ante un
            # corte de energia o un OS crash se puede perder TODO lo escrito desde
            # el ultimo checkpoint, no solo la ultima transaccion (issue #165: la
            # tabla quedaba vacia tras un power-cycle). FULL fuerza fsync del
            # WAL en cada commit: la garantia de "nunca perder impresiones" no
            # puede depender de un cierre ordenado del proceso.
            self._conn.execute("PRAGMA synchronous=FULL")
        except Exception:
            pass
        self._init_db()
        self._purge_done()
        self._recover_on_start()
        # Debe existir ANTES de arrancar el worker: _run() lo lee desde su
        # primer ciclo si la cola arranca vacía (race si se setea después).
        self._last_pending_log = time.time()
        self._worker = threading.Thread(target=self._run, name="print-spooler", daemon=True)
        self._worker.start()
        pending, failed = self.pending_count(), self.failed_count()
        logger.info("Spooler durable iniciado (db=%s)", self._db_path)
        # Visibilidad al arrancar (issue #166): antes una perdida o una cola
        # acumulada eran invisibles hasta que alguien notaba que faltaban
        # comprobantes. Este log es el "aviso" minimo que cubre tambien el
        # camino headless (CLI/Raspberry, sin GUI).
        if pending or failed:
            logger.warning(
                "Spooler: hay trabajos sin imprimir de una sesion anterior "
                "(pending=%d, failed=%d)", pending, failed)

    def _recover_on_start(self):
        """
        Recuperación al arrancar: garantía de "nunca perder impresiones".

        - Re-encola los dead-letter ('failed' -> 'pending') con presupuesto de
          reintentos fresco: reiniciar el proceso siempre reintenta TODO.
        - Adelanta a "ya" el next_attempt_at de los 'pending' que quedaron esperando
          un backoff previo al cierre, para no demorar la recuperación tras un reinicio.
        """
        with self._lock:
            recovered = self._conn.execute(
                "UPDATE jobs SET status='pending', attempts=0, next_attempt_at=0 "
                "WHERE status='failed'").rowcount
            self._conn.execute(
                "UPDATE jobs SET next_attempt_at=0 WHERE status='pending'")
            self._conn.commit()
        if recovered:
            logger.warning(
                "Spooler: %d job(s) en dead-letter re-encolados tras reinicio", recovered)

    def retry_now(self):
        """Reintenta YA toda la cola ("imprimir pendientes", #166 y #226).

        Re-encola los 'failed' (dead-letter) con presupuesto de reintentos fresco
        y anula la espera de los 'pending' que están en backoff. Devuelve
        (requeued_failed, retried_now).
        """
        with self._lock:
            retried = self._conn.execute(
                "UPDATE jobs SET next_attempt_at=0 WHERE status='pending' AND next_attempt_at>?",
                (time.time(),)).rowcount
            requeued = self._conn.execute(
                "UPDATE jobs SET status='pending', attempts=0, next_attempt_at=0 "
                "WHERE status='failed'").rowcount
            self._conn.commit()
        self._wake.set()
        return requeued, retried

    def printers_in_queue(self):
        """Impresoras con trabajos en la cola ('pending' o 'failed')."""
        with self._lock:
            return [p for (p,) in self._conn.execute(
                "SELECT DISTINCT printer_name FROM jobs WHERE status IN ('pending','failed') "
                "AND printer_name IS NOT NULL ORDER BY printer_name")]

    def discard_all(self, hasta=None):
        """Descarta la cola ('pending' + 'failed'). Devuelve los job_id descartados.

        Acción "descartar" de la issue #166: el operador decide explícitamente
        no imprimir lo acumulado (ej. impresora fue reemplazada, comandas ya
        vencidas). No toca la dedup: si más tarde llega un job con el mismo
        job_id ya descartado, se vuelve a aceptar (se descartó a propósito).

        hasta: epoch en segundos. Si viene, solo se descartan los trabajos con
        created_at <= hasta (#225): lo que llegó después de que el operador
        apretó el botón no lo vio nadie y se imprime.
        """
        filtro, params = "status IN ('pending','failed')", ()
        if hasta is not None:
            filtro, params = filtro + " AND created_at<=?", (hasta,)
        with self._lock:
            filas = self._conn.execute(
                "SELECT job_id, payload, attempts FROM jobs WHERE " + filtro, params).fetchall()
            self._conn.execute("DELETE FROM jobs WHERE " + filtro, params)
            self._conn.commit()
        ids = [job_id for job_id, _, _ in filas]
        if ids:
            # WARNING a propósito: se están descartando comprobantes fiscales
            # y comandas, no una notificación cualquiera. Tiene que quedar
            # rastro en el log de quien lo pidió y cuándo.
            logger.warning("Spooler: %d job(s) DESCARTADOS manualmente (no se imprimirán): %s",
                           len(ids), ", ".join(ids))
        for job_id, payload, attempts in filas:
            try:
                ticket = json.loads(payload)
            except ValueError:
                ticket = None
            self._notify(self._on_discard, "on_discard", job_id, ticket, attempts)
        return ids

    def _init_db(self):
        with self._lock:
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id          TEXT PRIMARY KEY,
                    printer_name    TEXT,
                    payload         TEXT NOT NULL,
                    status          TEXT NOT NULL DEFAULT 'pending',
                    attempts        INTEGER NOT NULL DEFAULT 0,
                    next_attempt_at REAL NOT NULL DEFAULT 0,
                    last_error      TEXT,
                    created_at      REAL NOT NULL,
                    updated_at      REAL NOT NULL
                )
            """)
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_jobs_pending "
                "ON jobs(status, next_attempt_at, created_at)")
            # Tabla agregada en 3.7.0: IF NOT EXISTS la crea en bases de equipos
            # ya instalados sin tocar la tabla jobs.
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS done_jobs ("
                "job_id TEXT PRIMARY KEY, done_at REAL NOT NULL)")
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_done_jobs_done_at ON done_jobs(done_at)")
            self._conn.commit()

    @staticmethod
    def _explicit_job_id(ticket):
        """El `jobId` del ticket si es un string no vacío; si no, None.

        Un job_id calculado por hash del contenido no entra en la memoria de
        completados: dos tickets idénticos pero distintos son legítimos.
        """
        jid = ticket.get("jobId") if isinstance(ticket, dict) else None
        return jid if isinstance(jid, str) and jid.strip() else None

    def _purge_done(self):
        """Borra los completados vencidos y recorta al tope de filas (más viejos primero)."""
        now = time.time()
        with self._lock:
            self._last_done_purge = now
            self._conn.execute(
                "DELETE FROM done_jobs WHERE done_at<?", (now - self._done_retention,))
            self._conn.execute(
                "DELETE FROM done_jobs WHERE job_id IN (SELECT job_id FROM done_jobs "
                "ORDER BY done_at DESC LIMIT -1 OFFSET ?)", (self._done_max_rows,))
            self._conn.commit()

    def _was_done(self, job_id):
        return self._conn.execute(
            "SELECT 1 FROM done_jobs WHERE job_id=? AND done_at>=?",
            (job_id, time.time() - self._done_retention)).fetchone() is not None

    def enqueue(self, job_id, ticket, printer_name=None):
        """Persiste el trabajo. Devuelve True si es nuevo, False si era duplicado."""
        now = time.time()
        payload = json.dumps(ticket, ensure_ascii=False)
        with self._lock:
            done = bool(self._explicit_job_id(ticket)) and self._was_done(job_id)
            if not done:
                cur = self._conn.execute(
                    "INSERT OR IGNORE INTO jobs "
                    "(job_id, printer_name, payload, status, attempts, next_attempt_at, created_at, updated_at) "
                    "VALUES (?,?,?,'pending',0,0,?,?)",
                    (job_id, printer_name, payload, now, now))
                self._conn.commit()
        if done:
            # Reentrega (QoS1, reconexión) de un trabajo que ya salió: no se
            # reimprime. Se vuelve a confirmar al servidor por si no recibió la
            # primera confirmación (intentos=1: el número real no se conserva).
            logger.info("Spooler: job %s ya impreso antes, descartado (dedup)", job_id)
            self._notify(self._on_success, "on_success", job_id, ticket, None, 1)
            return False
        is_new = cur.rowcount > 0
        if is_new:
            self._wake.set()
            logger.info("Spooler: job %s encolado (impresora=%s)", job_id, printer_name)
        else:
            logger.info("Spooler: job %s DUPLICADO, ignorado (dedup)", job_id)
        return is_new

    def _backoff_delay(self, attempts):
        """Espera antes del próximo reintento: exponencial, con tope max_delay."""
        return min(self._base_delay * (2 ** min(attempts, 8)), self._max_delay)

    def _advance_failed(self, printer_name):
        """Tras un éxito en `printer_name`, deja listos (espera anulada) los
        trabajos fallidos pendientes de ESA impresora. _claim_next los toma por
        created_at, o sea del más viejo al más nuevo. Solo un éxito llama a esto:
        un fallo nunca anula esperas (sin tormenta de reintentos), y el circuit
        breaker sigue mandando: si está abierto, el reintento adelantado vuelve a
        fallar sin tocar la impresora. Los trabajos sin impresora (NULL) forman
        su propio grupo (`IS` compara NULL con NULL)."""
        with self._lock:
            self._conn.execute(
                "UPDATE jobs SET next_attempt_at=0 "
                "WHERE status='pending' AND attempts>0 AND next_attempt_at>0 "
                "AND printer_name IS ?", (printer_name,))
            self._conn.commit()

    def _carril(self, printer_name):
        """Carril de una impresora: los trabajos de un mismo carril salen de a uno."""
        if self._lane_fn is not None:
            try:
                carril = self._lane_fn(printer_name)
                hash(carril)  # es clave de diccionario
                return carril
            except Exception as e:
                logger.debug("Spooler: no se pudo calcular el carril de %r (%s); "
                             "se usa el nombre", printer_name, e)
        return printer_name

    def _ocupado(self, carril):
        return self._ocupados.get(carril, 0) > time.monotonic()

    @contextmanager
    def ocupar(self, printer_name, espera, tope):
        """Usa una impresora por fuera de la cola, sin cruzarse con sus trabajos.

        Da True cuando la impresora queda libre: hasta soltarla sus trabajos
        esperan en la cola, y después salen en orden. Si en `espera` segundos no
        terminó el que se está imprimiendo da False, y no hay que usarla.

        tope: a los tantos segundos de pedirla la cola la vuelve a usar aunque
        no se haya soltado, porque quien la pidió se puede colgar en ella.
        """
        carril = self._carril(printer_name)
        vence = time.monotonic() + tope
        try:
            with self._libre:
                libre = not self._ocupado(carril)
                if libre:
                    # Antes de esperar: el próximo turno es este, no el de otro
                    # trabajo que ya estaba en la cola.
                    self._ocupados[carril] = vence
                    libre = self._libre.wait_for(lambda: carril not in self._en_vuelo, espera)
            yield libre
        finally:
            with self._lock:
                # Si se pasó del tope, puede ser de otro.
                if self._ocupados.get(carril) == vence:
                    del self._ocupados[carril]
            self._wake.set()

    def desde_el_ultimo_impreso(self, printer_name):
        """Segundos desde que se le terminó de mandar un trabajo a esa impresora.

        Se da por impreso cuando sale de la PC: una impresora lenta lo puede
        estar leyendo todavía.
        """
        with self._lock:
            cuando = self._ultimo_impreso.get(self._carril(printer_name))
        return float("inf") if cuando is None else time.monotonic() - cuando

    def _claim_next(self):
        """Toma el trabajo listo más viejo de un carril LIBRE y ocupa ese carril.

        Devuelve (job_id, payload, attempts, printer_name, carril), o None si no
        hay nada para imprimir ahora: la cola está vacía, todo lo pendiente espera
        su backoff, o las impresoras con trabajos listos están ocupadas.
        """
        now = time.time()
        with self._lock:
            # Impresoras con algo listo, primero la que espera hace más tiempo.
            # Son pocas (las del local), así que el recorrido es corto aunque
            # una impresora caída acumule cientos de trabajos.
            impresoras = self._conn.execute(
                "SELECT printer_name FROM jobs "
                "WHERE status='pending' AND next_attempt_at<=? "
                "GROUP BY printer_name ORDER BY MIN(created_at)", (now,)).fetchall()
            for (printer_name,) in impresoras:
                carril = self._carril(printer_name)
                if carril in self._en_vuelo or self._ocupado(carril):
                    continue
                row = self._conn.execute(
                    "SELECT job_id, payload, attempts, printer_name FROM jobs "
                    "WHERE status='pending' AND next_attempt_at<=? AND printer_name IS ? "
                    "ORDER BY created_at LIMIT 1", (now, printer_name)).fetchone()
                if row is not None:
                    self._en_vuelo[carril] = None
                    return tuple(row) + (carril,)
        return None

    def _run(self):
        """Despachador: reparte cada trabajo listo al carril de su impresora.

        No imprime: si imprimiera él, una impresora que no responde frenaría a
        todas las demás mientras dura el intento.
        """
        while not self._stop.is_set():
            # Se limpia ANTES de mirar la cola: un aviso que llegue mientras se
            # la mira (trabajo nuevo, carril que se libera) queda para la espera
            # de abajo y no se pierde.
            self._wake.clear()
            if self._stop.is_set():
                break
            tomado = self._claim_next()
            if tomado is None:
                self._maybe_log_pending()
                self._wake.wait(timeout=self._idle_wait)
                continue
            self._despachar(*tomado)

    def _despachar(self, job_id, payload, attempts, printer_name, carril):
        hilo = threading.Thread(
            target=self._atender, args=(job_id, payload, attempts, printer_name, carril),
            name="print-spooler-carril", daemon=True)
        with self._lock:
            self._en_vuelo[carril] = hilo
        try:
            hilo.start()
        except Exception as e:
            # Sin hilos disponibles: se imprime acá mismo. Más lento (vuelve el
            # de a uno), pero el ticket sale.
            logger.warning("Spooler: no se pudo abrir el carril (%s); se imprime "
                           "en el despachador", e)
            self._atender(job_id, payload, attempts, printer_name, carril)

    def _atender(self, job_id, payload, attempts, printer_name, carril):
        """Hilo del carril: imprime UN trabajo y libera el carril."""
        try:
            self._imprimir_trabajo(job_id, payload, attempts, printer_name)
        except Exception as e:
            # _imprimir_trabajo ataja los errores de impresión; acá solo llega
            # una falla de la propia cola (la base). El trabajo sigue pendiente:
            # se espera antes de liberar el carril para no reintentarlo en bucle.
            logger.error("Spooler: error inesperado atendiendo el job %s: %s", job_id, e)
            self._stop.wait(self._base_delay)
        finally:
            with self._lock:
                self._en_vuelo.pop(carril, None)
                self._libre.notify_all()
            self._wake.set()

    def _imprimir_trabajo(self, job_id, payload, attempts, printer_name):
        """Imprime un trabajo ya tomado y deja la cola al día (impreso, reintento o fallo)."""
        ticket = None
        try:
            try:
                ticket = json.loads(payload)
            except ValueError as e:
                # Un JSON ilegible no se arregla reintentando.
                raise PermanentJobError(f"payload guardado ilegible: {e}") from e
            result = self._print_fn(ticket)
            with self._lock:
                self._conn.execute("DELETE FROM jobs WHERE job_id=?", (job_id,))
                if self._explicit_job_id(ticket):
                    self._conn.execute(
                        "INSERT OR REPLACE INTO done_jobs (job_id, done_at) VALUES (?,?)",
                        (job_id, time.time()))
                self._conn.commit()
                # Checkpoint PASSIVE (no bloquea lectores/escritores, aporta lo
                # que puede): con synchronous=FULL cada commit ya es durable,
                # esto es solo para no dejar el WAL creciendo indefinidamente
                # con el volumen bajo de este spooler (issue #165, propuesta 2).
                try:
                    self._conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
                except Exception:
                    pass
                self._ultimo_impreso[self._carril(printer_name)] = time.monotonic()
            logger.info("Spooler: job %s impreso OK", job_id)
            try:  # el trabajo ya salió: esto no puede reintentarlo
                self._advance_failed(printer_name)
            except Exception as adv_err:
                logger.warning("Spooler: no se pudieron adelantar los reintentos: %s", adv_err)
            if time.time() - self._last_done_purge >= _DONE_PURGE_INTERVAL:
                try:  # el trabajo ya salió: una falla de la purga no lo reintenta
                    self._purge_done()
                except Exception as purge_err:
                    logger.warning("Spooler: no se pudo purgar la memoria de completados: %s",
                                   purge_err)
            self._notify(self._on_success, "on_success", job_id, ticket, result, attempts + 1)
        except PermanentJobError as e:
            attempts += 1
            with self._lock:
                self._conn.execute("DELETE FROM jobs WHERE job_id=?", (job_id,))
                self._conn.commit()
            logger.error("Spooler: job %s FALLÓ sin reintento (error permanente): %s",
                         job_id, e)
            self._notify(self._on_failure, "on_failure", job_id, ticket, e, attempts, True)
        except Exception as e:
            attempts += 1
            delay = self._backoff_delay(attempts)
            status = 'pending' if attempts < self._max_attempts else 'failed'
            with self._lock:
                self._conn.execute(
                    "UPDATE jobs SET attempts=?, next_attempt_at=?, last_error=?, "
                    "status=?, updated_at=? WHERE job_id=?",
                    (attempts, time.time() + delay, str(e)[:500],
                     status, time.time(), job_id))
                self._conn.commit()
            if status == 'failed':
                logger.error("Spooler: job %s FALLÓ tras %d intentos (dead-letter): %s",
                             job_id, attempts, e)
            else:
                logger.warning("Spooler: job %s error (intento %d), reintenta en %.0fs: %s",
                               job_id, attempts, delay, e)
            self._notify(self._on_failure, "on_failure", job_id, ticket, e, attempts,
                         status == 'failed')

    @staticmethod
    def _notify(callback, nombre, *args):
        """Llama a un callback opcional sin que pueda afectar al spooler.

        Corre en el hilo del carril de la impresora, así que un callback lento
        demoraría sus impresiones: los que se pasan acá tienen que encolar y
        volver. Puede llamarse a la vez desde carriles de impresoras distintas.
        """
        if callback is None:
            return
        try:
            callback(*args)
        except Exception as cb_err:
            logger.warning("Spooler: el callback %s falló (se ignora): %s", nombre, cb_err)

    # Cada cuánto se repite el aviso de cola estancada mientras el worker está
    # ocioso (issue #166: "loguear el pendiente ... cuando supere un umbral").
    # El umbral es simplemente >0: cualquier trabajo sin imprimir es visible.
    _PENDING_LOG_INTERVAL = 300.0

    def _maybe_log_pending(self):
        """Avisa periódicamente si hay trabajos estancados (worker ocioso).

        Se llama solo cuando `_claim_next()` no encontró nada para imprimir
        AHORA: la cola está vacía, todo lo pendiente está esperando su backoff,
        o sus impresoras ya están imprimiendo. En el segundo caso, sin este log,
        una impresora caída mucho tiempo es tan invisible como la pérdida
        original de la #165.
        """
        now = time.time()
        if now - self._last_pending_log < self._PENDING_LOG_INTERVAL:
            return
        self._last_pending_log = now
        pending, failed = self.pending_count(), self.failed_count()
        if pending or failed:
            logger.warning(
                "Spooler: cola sin drenar (pending=%d, failed=%d)", pending, failed)

    def pending_count(self):
        with self._lock:
            return self._conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE status='pending'").fetchone()[0]

    def failed_count(self):
        with self._lock:
            return self._conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE status='failed'").fetchone()[0]

    def printing_count(self):
        """Cuántas impresoras están imprimiendo un trabajo en este momento."""
        with self._lock:
            return len(self._en_vuelo)

    def stop(self, timeout=5.0):
        """Cierre ordenado: para el despachador, hace checkpoint y cierra la conexión.

        Antes stop() solo señalizaba (el `os._exit()` del proceso servicio
        mataba todo sin tocar el spooler). Con PRAGMA synchronous=FULL el
        contrato de durabilidad ya no depende de esto, pero cerrar bien evita
        dejar el WAL creciendo y conexiones sqlite a medio commit (issue #165,
        propuesta 3).

        No toma trabajos nuevos y espera hasta `timeout` segundos (en total) a
        los que se están imprimiendo, uno por impresora como mucho (#224). Si
        alguno no termina, avisa y deja la conexión abierta: si el trabajo
        termina después, todavía puede quedar registrado como impreso.
        """
        limite = time.monotonic() + timeout
        self._stop.set()
        self._wake.set()
        if self._worker.is_alive():
            self._worker.join(timeout=timeout)
        with self._lock:
            en_vuelo = [h for h in self._en_vuelo.values() if h is not None]
        for hilo in en_vuelo:
            if hilo is not threading.current_thread():
                hilo.join(timeout=max(0.0, limite - time.monotonic()))
        sin_terminar = sum(1 for h in en_vuelo if h.is_alive())
        if self._worker.is_alive() or sin_terminar:
            logger.warning("Spooler: lo que se estaba imprimiendo (%d trabajo/s) no terminó en "
                           "%.0f s; se cierra igual (si no llega a terminar, se reintenta "
                           "al volver)", max(sin_terminar, 1), timeout)
            return
        with self._lock:
            try:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:
                pass
            try:
                self._conn.close()
            except Exception:
                pass
