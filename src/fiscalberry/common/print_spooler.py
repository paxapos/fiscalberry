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
  2. Un despachador drena la cola persistente e imprime con reintentos. Si la
     impresora está caída, el job queda 'pending' y se reintenta; sobrevive reinicios.
     Son tres intentos (al llegar, al minuto y a los 3 minutos): el que falla los
     tres se borra y se avisa que no salió (ver MAX_INTENTOS).
     Cada impresora tiene su CARRIL: por impresora se imprime de a un trabajo y en
     orden de llegada, pero las impresoras no se esperan entre sí. Una que no
     responde (un connect puede tardar un minuto en rendirse) ya no demora los
     tickets de las demás.
     La espera entre reintentos es del carril, no del trabajo: con la impresora
     caída se prueba con UN trabajo por espera, haya los que haya en la cola
     (ver _elegir y _registrar_fallo). Se mide con el reloj monotónico y vive
     en memoria: un cambio de hora del equipo no adelanta ni atrasa nada.
     Un envío que no vuelve nunca tampoco deja muda a su impresora: pasado un
     plazo el carril sigue con los demás trabajos (ver _soltar_colgados). Y los
     trabajos que fallan por lo suyo con la impresora andando se apartan, para
     no frenar a los demás (ver _registrar_fallo).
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

try:
    from fiscalberry.common.fiscalberry_logger import getLogger
    logger = getLogger()
except Exception:  # pragma: no cover - fallback para tests aislados
    import logging
    logger = logging.getLogger("fiscalberry.print_spooler")

APP_NAME = "fiscalberry"

# Memoria de trabajos ya impresos (ver DurablePrintSpooler._was_done).
DONE_RETENTION = 24 * 3600.0
DONE_MAX_ROWS = 5000
# Los últimos impresos se recuerdan siempre, diga lo que diga el reloj: un
# equipo sin pila arranca con una fecha vieja y, cuando toma la hora de la red,
# lo que acaba de imprimir parece tener años.
DONE_MIN_ROWS = 200
_DONE_PURGE_INTERVAL = 600.0


class PermanentJobError(Exception):
    """Error de un trabajo que no tiene sentido reintentar (p. ej. payload invalido).

    El spooler lo trata como fallo final: no reintenta, lo saca de la cola (no
    vuelve tras un reinicio) y lo informa con on_failure(final=True).
    """


class ResultadoDudoso(PermanentJobError):
    """El ticket se mandó entero y no se sabe si salió.

    No se reintenta porque podría imprimirse dos veces, y su `jobId` se recuerda
    como el de uno impreso para que una reentrega tampoco lo repita.
    """


# Cuántas veces se le puede fallar a un trabajo antes de borrarlo: se prueba al
# llegar, al minuto y a los 3 minutos (ver ESPERA_BASE y MAX_RETRY_DELAY). El
# que falla las tres no se guarda para más tarde: se borra y se avisa que no
# salió (on_failure con final=True), para que lo reimprima quien lo mandó.
#
# Hasta v3.7.2 eran 1000 intentos, unas 8 horas: el ticket salía solo cuando la
# impresora volvía. Para ese entonces en el local ya lo habían resuelto de otra
# forma, y si lo habían reimprimido salían los dos.
MAX_INTENTOS = 3

# Espera antes del segundo intento: ESPERA_BASE * 2 = un minuto. Antes del
# tercero se duplica: dos minutos más, que es también el tope.
ESPERA_BASE = 30.0

# Tope de la espera entre reintentos en una impresora que falla (segundos).
MAX_RETRY_DELAY = 120.0

# Cada cuánto se vuelve a mirar una cola que no se pudo leer (la base): cada vez
# más espaciado, hasta este tope. Más seguido que a una impresora: mientras no
# se la pueda leer no sale ningún ticket de ninguna.
_ESPERA_BASE_SIN_COLA = 5.0
_MAX_ESPERA_SIN_COLA = 30.0

# Con la cola quieta el despachador duerme: un trabajo nuevo, un carril que se
# libera o un "imprimir pendientes" lo despiertan. Esto es solo cada cuánto se
# asoma igual, para repetir el aviso de cola estancada.
IDLE_WAIT = 60.0

# Cada cuánto se repite en el log que una impresora sigue sin imprimir o que la
# base sigue fallando. En el medio, cada reintento se anota en debug.
_INTERVALO_AVISOS = 300.0


# Un envío que lleva más que esto en la impresora se da por colgado (ver
# DurablePrintSpooler._soltar_colgados). Supera con margen al envío legítimo
# más lento: un ticket de 2 MB por Bluetooth, o los 90 s que se le dan a la
# cola de Windows.
EN_VUELO_MAX = 300.0

# Envíos colgados que se toleran a la vez en un carril. El hilo de un envío
# colgado no se puede cortar, y cada trabajo que se le manda a un driver que se
# cuelga siempre deja uno más: con este tope el carril deja de mandarle.
MAX_HILOS_COLGADOS = 3

# Tope de trabajos apartados por carril (ver DurablePrintSpooler._registrar_fallo):
# cada uno es un parámetro en las consultas de la cola.
MAX_APARTADOS = 100


class TrabajoColgado(Exception):
    """El envío de un trabajo lleva más de EN_VUELO_MAX sin volver."""


class TrabajoBorrado(PermanentJobError):
    """El servidor reentregó un trabajo que ya se había borrado sin imprimir."""


class _AvisoEspaciado:
    """Deja pasar un aviso y calla los siguientes durante `intervalo` segundos."""

    def __init__(self, intervalo=_INTERVALO_AVISOS):
        self._intervalo = intervalo
        self._ultimo = None

    def toca(self):
        ahora = time.monotonic()
        if self._ultimo is not None and ahora - self._ultimo < self._intervalo:
            return False
        self._ultimo = ahora
        return True


class _Espera:
    """Un grupo de trabajos de un carril que viene fallando. Se borra al primer éxito."""

    __slots__ = ("fallos", "libre_en", "rowid_fallido", "aviso", "deuda")

    def __init__(self):
        self.fallos = 0            # seguidos, de cualquier trabajo del grupo
        self.libre_en = 0.0        # time.monotonic() desde el que se vuelve a probar
        self.rowid_fallido = 0     # el último trabajo que falló
        self.aviso = _AvisoEspaciado()
        self.deuda = 0.0           # segundos de intentos fallidos todavía sin contar


class _Carril:
    """Lo que se recuerda de un carril mientras tenga trabajos. Vive en memoria.

    Sus trabajos están en dos grupos: los comunes y los apartados (los que
    fallan por lo suyo). Cada grupo que viene fallando tiene su espera.
    """

    __slots__ = ("en_vuelo", "colgados", "esperas", "apartados", "recien_impreso")

    def __init__(self):
        self.en_vuelo = None       # el _EnVuelo que lo ocupa: sale de a un trabajo
        self.colgados = []         # envíos colgados: el carril siguió sin ellos, pero
                                   # cada trabajo es de su hilo hasta que vuelva
        self.esperas = {}          # ¿apartados? (bool) -> _Espera del grupo
        self.apartados = set()     # job_id de los trabajos apartados
        self.recien_impreso = False    # lo último que hizo fue imprimir un trabajo común


class _EnVuelo:
    """Un trabajo que se está imprimiendo, con el hilo que lo imprime."""

    __slots__ = ("rowid", "job_id", "payload", "attempts", "printer_name", "carril",
                 "hilo", "desde")

    def __init__(self, rowid, job_id, payload, attempts, printer_name, carril):
        self.rowid = rowid
        self.job_id = job_id
        self.payload = payload
        self.attempts = attempts
        self.printer_name = printer_name
        self.carril = carril
        self.hilo = None           # None: reservado, el hilo todavía no arrancó
        self.desde = time.monotonic()


def _filtro_impresoras(nombres):
    """Condición SQL "es de alguna de estas impresoras" (`IS` iguala NULL con NULL)."""
    return "(" + " OR ".join(["printer_name IS ?"] * len(nombres)) + ")", tuple(nombres)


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
    def __init__(self, print_fn, db_path=None, max_attempts=MAX_INTENTOS,
                 base_delay=ESPERA_BASE, max_delay=MAX_RETRY_DELAY, idle_wait=IDLE_WAIT,
                 on_success=None, on_failure=None, on_discard=None,
                 done_retention=DONE_RETENTION, done_max_rows=DONE_MAX_ROWS,
                 done_min_rows=DONE_MIN_ROWS, lane_fn=None, en_vuelo_max=EN_VUELO_MAX):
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
            devolvió print_fn e `intentos` los fallos que llevaba contados más uno
            (1 = salió a la primera).
        on_failure: callable(job_id, ticket, exc, intentos, final) opcional. Se llama
            con la cola ya actualizada: por el trabajo que falló, en cada intento;
            y una vez por cada trabajo que queda esperando a una impresora caída
            (con la excepción del que se probó), para que quien lo mandó se entere
            aunque no le haya tocado la prueba. `final` es True si el trabajo
            agotó sus intentos o falló con un PermanentJobError (en los dos casos
            se borra de la cola, sin reintento) y False si se va a reintentar.
            También se llama, con final=True, si el servidor reentrega un trabajo
            que ya se había borrado por agotar sus intentos. `ticket` es None si
            ni siquiera se pudo leer el payload guardado.
        on_discard: callable(job_id, ticket, intentos) opcional. Se llama por cada
            trabajo que discard_all() sacó de la cola sin imprimir.
        done_retention / done_max_rows / done_min_rows: cuánto (segundos) y cuántos
            job_id ya impresos se recuerdan para descartar reentregas del mismo
            `jobId`; los últimos `done_min_rows` se recuerdan aunque por fecha
            parezcan vencidos.
        Un callback que lanza NUNCA afecta al spooler: se loguea y se sigue.
        base_delay / max_delay: espera (segundos) antes de volver a probar una
            impresora que falló: base_delay * 2^fallos seguidos, con tope max_delay.
            Política "velocidad ante todo": el primer fallo no frena a los demás
            trabajos de esa impresora (se prueba enseguida con otro, por si el
            problema era del trabajo), y tras una impresión EXITOSA la espera se
            anula y sale todo lo que había quedado.
        max_attempts: fallos tras los que un trabajo se borra (ver MAX_INTENTOS).
            Cuentan los propios y, con la impresora caída, los de cualquier trabajo
            de su carril mientras él esperaba: los tres intentos son de la
            impresora, y los que esperaban se borran con ella. Lo que tarda cada
            intento en rendirse cuenta como espera (ver _registrar_fallo): con
            una impresora que tarda mucho en contestar que no, el trabajo se
            borra más o menos al mismo tiempo, con menos envíos. Un trabajo
            borrado no vuelve: ni al reiniciar, ni si el servidor lo reentrega
            (ver _recordar_borrado).
        idle_wait: cada cuánto se asoma el despachador sin que nadie lo despierte.
        en_vuelo_max: segundos tras los que un envío que no vuelve se da por
            colgado (ver _soltar_colgados).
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
        self._done_min_rows = min(done_min_rows, done_max_rows)
        self._last_done_purge = 0.0
        self._idle_wait = idle_wait
        self._lane_fn = lane_fn
        self._en_vuelo_max = en_vuelo_max
        self._lock = threading.Lock()
        self._wake = threading.Event()
        # clave del carril -> _Carril, de los que tienen algo pendiente o en la
        # impresora. Se lee y se escribe con self._lock tomado.
        self._carriles = {}
        # time.monotonic() en que el despachador tiene algo que hacer aunque
        # nadie lo despierte: un carril termina su espera o un envío pasa a
        # estar colgado (None: nada). Lo deja _claim_next.
        self._proximo_despertar = None
        self._aviso_despachador = _AvisoEspaciado()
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
        self._last_pending_log = time.monotonic()
        # 'activo' | 'deteniendo' | 'pausado' | 'cerrado' (ver stop y reanudar).
        self._estado = "activo"
        self._parar = None
        self._worker = None
        self._arrancar_despachador()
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
        Recuperación al arrancar.

        Los 'pending' salen enseguida sin tocar nada: la espera entre reintentos
        no se guarda en la base, y cada uno conserva los intentos que le quedan.

        Desde 3.7.3 un trabajo que agota sus intentos se borra, así que no queda
        ninguno 'failed'. Los que haya dejado una versión anterior (hasta 3.7.2
        se guardaban) se re-encolan una vez, con sus tres intentos.
        """
        with self._lock:
            recovered = self._conn.execute(
                "UPDATE jobs SET status='pending', attempts=0 WHERE status='failed'").rowcount
            self._conn.commit()
        if recovered:
            logger.warning(
                "Spooler: %d job(s) en dead-letter re-encolados tras reinicio", recovered)

    def retry_now(self):
        """Reintenta YA toda la cola ("imprimir pendientes", #166 y #226).

        Re-encola los 'failed' (dead-letter) con presupuesto de reintentos fresco,
        anula la espera de las impresoras que venían fallando y devuelve a su
        lugar a los trabajos apartados. Devuelve (requeued_failed, retried_now):
        los re-encolados y los 'pending' que estaban esperando a una de esas
        impresoras.
        """
        with self._lock:
            esperando = [nombre
                         for clave, nombres in self._nombres_por_carril().items()
                         if clave in self._carriles and self._carriles[clave].esperas
                         for nombre in nombres]
            retried = 0
            if esperando:
                filtro, params = _filtro_impresoras(esperando)
                retried = self._conn.execute(
                    "SELECT COUNT(*) FROM jobs WHERE status='pending' AND " + filtro,
                    params).fetchone()[0]
            for carril in self._carriles.values():
                carril.esperas.clear()
                carril.apartados.clear()
            requeued = self._conn.execute(
                "UPDATE jobs SET status='pending', attempts=0 WHERE status='failed'").rowcount
            self._conn.commit()
        self._wake.set()
        return requeued, retried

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
            # El mismo job_id puede volver a entrar: no hereda el apartado.
            for carril in self._carriles.values():
                carril.apartados.difference_update(ids)
        if ids:
            # WARNING a propósito: se están descartando comprobantes fiscales
            # y comandas, no una notificación cualquiera. Tiene que quedar
            # rastro en el log de quien lo pidió y cuándo.
            logger.warning("Spooler: %d job(s) DESCARTADOS manualmente (no se imprimirán): %s",
                           len(ids), ", ".join(ids))
        for job_id, payload, attempts in filas:
            self._notify(self._on_discard, "on_discard", job_id, self._leer_ticket(payload),
                         attempts)
        return ids

    def _init_db(self):
        with self._lock:
            # next_attempt_at ya no se usa (la espera entre reintentos vive en
            # memoria). Se conserva porque el actualizador puede volver a una
            # versión anterior, que la lee y la escribe.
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
            # El orden de la cola es el de llegada (rowid), no created_at: la
            # hora del equipo puede ir para atrás. Todo índice trae el rowid.
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_jobs_cola ON jobs(status, printer_name)")
            # Tabla agregada en 3.7.0: IF NOT EXISTS la crea en bases de equipos
            # ya instalados sin tocar la tabla jobs.
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS done_jobs ("
                "job_id TEXT PRIMARY KEY, done_at REAL NOT NULL)")
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_done_jobs_done_at ON done_jobs(done_at)")
            # Tabla agregada en 3.7.3: los trabajos que se borraron por agotar
            # sus intentos (ver _recordar_borrado). Una versión anterior no la
            # mira, así que volver atrás con el actualizador no rompe nada.
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS dropped_jobs ("
                "job_id TEXT PRIMARY KEY, dropped_at REAL NOT NULL, attempts INTEGER NOT NULL)")
            self._conn.commit()

    @staticmethod
    def _explicit_job_id(ticket):
        """El `jobId` del ticket si es un string no vacío; si no, None.

        Un job_id calculado por hash del contenido no entra en la memoria de
        completados: dos tickets idénticos pero distintos son legítimos.
        """
        jid = ticket.get("jobId") if isinstance(ticket, dict) else None
        return jid if isinstance(jid, str) and jid.strip() else None

    @staticmethod
    def _leer_ticket(payload):
        """El ticket guardado, o None si no se puede leer."""
        try:
            return json.loads(payload)
        except ValueError:
            return None

    # Los más nuevos por orden de llegada (rowid), no por fecha: done_at sale
    # del reloj del equipo, que puede haber estado mal cuando se imprimieron.
    _ULTIMOS_COMPLETADOS = "(SELECT job_id FROM done_jobs ORDER BY rowid DESC LIMIT ?)"

    def _purge_done(self):
        """Borra los completados vencidos y recorta al tope de filas (más viejos primero)."""
        with self._lock:
            self._last_done_purge = time.monotonic()
            self._conn.execute(
                "DELETE FROM done_jobs WHERE done_at<? AND job_id NOT IN "
                + self._ULTIMOS_COMPLETADOS,
                (time.time() - self._done_retention, self._done_min_rows))
            self._conn.execute(
                "DELETE FROM done_jobs WHERE job_id IN (SELECT job_id FROM done_jobs "
                "ORDER BY rowid DESC LIMIT -1 OFFSET ?)", (self._done_max_rows,))
            # Los borrados se recuerdan lo mismo que los impresos.
            self._conn.execute(
                "DELETE FROM dropped_jobs WHERE dropped_at<? AND job_id NOT IN "
                "(SELECT job_id FROM dropped_jobs ORDER BY rowid DESC LIMIT ?)",
                (time.time() - self._done_retention, self._done_min_rows))
            self._conn.execute(
                "DELETE FROM dropped_jobs WHERE job_id IN (SELECT job_id FROM dropped_jobs "
                "ORDER BY rowid DESC LIMIT -1 OFFSET ?)", (self._done_max_rows,))
            self._conn.commit()

    def _was_done(self, job_id):
        return self._conn.execute(
            "SELECT 1 FROM done_jobs WHERE job_id=? AND (done_at>=? OR job_id IN "
            + self._ULTIMOS_COMPLETADOS + ")",
            (job_id, time.time() - self._done_retention, self._done_min_rows)
        ).fetchone() is not None

    def enqueue(self, job_id, ticket, printer_name=None):
        """Persiste el trabajo. Devuelve True si es nuevo, False si era duplicado."""
        now = time.time()
        payload = json.dumps(ticket, ensure_ascii=False)
        with self._lock:
            explicito = bool(self._explicit_job_id(ticket))
            borrado = self._borrado_con(job_id) if explicito else None
            done = explicito and borrado is None and self._was_done(job_id)
            if not done and borrado is None:
                cur = self._conn.execute(
                    "INSERT OR IGNORE INTO jobs "
                    "(job_id, printer_name, payload, status, attempts, created_at, updated_at) "
                    "VALUES (?,?,?,'pending',0,?,?)",
                    (job_id, printer_name, payload, now, now))
                self._conn.commit()
        if done:
            # Reentrega (QoS1, reconexión) de un trabajo que ya salió: no se
            # reimprime. Se vuelve a confirmar al servidor por si no recibió la
            # primera confirmación (intentos=1: el número real no se conserva).
            logger.info("Spooler: job %s ya impreso antes, descartado (dedup)", job_id)
            self._notify(self._on_success, "on_success", job_id, ticket, None, 1)
            return False
        if borrado is not None:
            # Reentrega de un trabajo que ya se borró sin imprimir. Si saliera
            # ahora, saldría tarde y quizás repetido: en el local ya saben que
            # no salió y pueden haberlo reimprimido (con otro jobId). Se vuelve
            # a avisar que falló, por si el servidor no recibió el primer aviso.
            logger.warning("Spooler: job %s ya se había borrado tras %d intentos sin "
                           "imprimir; la reentrega no se imprime", job_id, borrado)
            self._notify(self._on_failure, "on_failure", job_id, ticket,
                         TrabajoBorrado("se borró tras %d intentos sin imprimir" % borrado),
                         borrado, True)
            return False
        is_new = cur.rowcount > 0
        if is_new:
            self.revivir_despachador()
            self._wake.set()
            logger.info("Spooler: job %s encolado (impresora=%s)", job_id, printer_name)
        else:
            logger.info("Spooler: job %s DUPLICADO, ignorado (dedup)", job_id)
        return is_new

    def _borrado_con(self, job_id):
        """Los intentos con los que se borró el trabajo, o None si no se borró.
        Llamar con self._lock tomado."""
        fila = self._conn.execute(
            "SELECT attempts FROM dropped_jobs WHERE job_id=?", (job_id,)).fetchone()
        return fila[0] if fila else None

    def _recordar_borrado(self, job_id, ticket, intentos):
        """Deja anotado que el trabajo se borró por agotar sus intentos, para no
        imprimir una reentrega. Llamar con self._lock tomado.

        Solo con `jobId` explícito, como la memoria de impresos: un id que sale
        del contenido es el mismo para dos tickets iguales, y el segundo es otro
        pedido. Una reimpresión del servidor trae siempre un `jobId` nuevo.
        """
        if self._explicit_job_id(ticket):
            self._conn.execute(
                "INSERT OR REPLACE INTO dropped_jobs (job_id, dropped_at, attempts) "
                "VALUES (?,?,?)", (job_id, time.time(), intentos))

    def _backoff_delay(self, fallos):
        """Espera antes de volver a probar: exponencial, con tope max_delay."""
        return min(self._base_delay * (2 ** min(fallos, 8)), self._max_delay)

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

    def _nombres_por_carril(self):
        """carril -> impresoras con algo pendiente, primero el carril que espera
        hace más tiempo. Llamar con self._lock tomado.

        Son pocas (las del local), así que el recorrido es corto aunque una
        impresora caída acumule cientos de trabajos.
        """
        carriles = {}
        for (printer_name,) in self._conn.execute(
                "SELECT printer_name FROM jobs WHERE status='pending' "
                "GROUP BY printer_name ORDER BY MIN(rowid)"):
            carriles.setdefault(self._carril(printer_name), []).append(printer_name)
        return carriles

    def _elegir(self, nombres, carril, aparte, ahora):
        """El trabajo que le toca a un grupo (los apartados o los comunes) de un
        carril libre, o None si no tiene o está esperando para volver a probar.
        Llamar con self._lock tomado.

        Los trabajos de los envíos colgados no cuentan: son de su hilo.

        Grupo sano: el más viejo. Grupo que viene fallando: se prueba con el
        que sigue al último que falló (dando la vuelta), así un trabajo que
        falla siempre no acapara las pruebas ni frena a los demás. Tras el
        PRIMER fallo esa prueba con otro trabajo es inmediata: todavía no se
        sabe si el problema es del trabajo o de la impresora. Desde el segundo
        fallo seguido es de la impresora, y se respeta la espera.
        """
        if aparte and not carril.apartados:
            return None
        filtro, params = _filtro_impresoras(nombres)
        if carril.colgados:
            filtro += " AND rowid NOT IN (%s)" % ",".join("?" * len(carril.colgados))
            params += tuple(vuelo.rowid for vuelo in carril.colgados)
        if carril.apartados:
            filtro += " AND job_id %s (%s)" % (
                "IN" if aparte else "NOT IN", ",".join("?" * len(carril.apartados)))
            params += tuple(carril.apartados)
        consulta = ("SELECT rowid, job_id, payload, attempts, printer_name FROM jobs "
                    "WHERE status='pending' AND " + filtro)
        espera = carril.esperas.get(aparte)
        if espera is None:
            return self._conn.execute(consulta + " ORDER BY rowid LIMIT 1", params).fetchone()
        otro = (
            self._conn.execute(consulta + " AND rowid>? ORDER BY rowid LIMIT 1",
                               params + (espera.rowid_fallido,)).fetchone()
            or self._conn.execute(consulta + " AND rowid<? ORDER BY rowid LIMIT 1",
                                  params + (espera.rowid_fallido,)).fetchone())
        if otro is not None and espera.fallos == 1:
            return otro
        if espera.libre_en > ahora:
            return None
        return otro or self._conn.execute(
            consulta + " ORDER BY rowid LIMIT 1", params).fetchone()

    def _claim_next(self):
        """Toma el trabajo que sigue de un carril LIBRE y ocupa ese carril.

        Devuelve el _EnVuelo del trabajo tomado, o None si no hay nada para
        imprimir ahora: la cola está vacía, las impresoras con trabajos ya
        están imprimiendo, o vienen fallando y esperan.
        """
        ahora = time.monotonic()
        with self._lock:
            pendientes = self._nombres_por_carril()
            for clave in [c for c, carril in self._carriles.items()
                          if c not in pendientes and carril.en_vuelo is None
                          and not carril.colgados]:
                del self._carriles[clave]       # ya no le queda nada: se olvida
            # Cuándo vence el plazo del envío más viejo de los que están en vuelo.
            proximo = min((carril.en_vuelo.desde + self._en_vuelo_max
                           for carril in self._carriles.values()
                           if carril.en_vuelo is not None), default=None)
            for clave, nombres in pendientes.items():
                carril = self._carriles.setdefault(clave, _Carril())
                if carril.en_vuelo is not None or len(carril.colgados) >= MAX_HILOS_COLGADOS:
                    continue
                # Primero los comunes. A los apartados les toca cuando no queda
                # ninguno de los otros para probar; con la impresora esperando
                # tampoco, que sería una segunda prueba por espera.
                for aparte in (False, True):
                    fila = self._elegir(nombres, carril, aparte, ahora)
                    if fila is not None:
                        vuelo = carril.en_vuelo = _EnVuelo(*fila, clave)
                        return vuelo
                    espera = carril.esperas.get(aparte)
                    if espera is not None and espera.libre_en > ahora:
                        proximo = espera.libre_en if proximo is None else min(
                            proximo, espera.libre_en)
                        break
            self._proximo_despertar = proximo
        return None

    def _soltar_colgados(self):
        """Da por colgados los envíos que llevan más de en_vuelo_max sin volver.

        Hay drivers sin plazo de escritura, y cualquier llamada nativa se puede
        colgar. El hilo no se puede cortar desde afuera, pero su impresora no
        puede quedar muda por eso: el carril sigue con los demás trabajos.

        El trabajo colgado NO se reintenta mientras su hilo siga vivo: un envío
        trabado (sin papel, cable flojo) suele terminar cuando la impresora
        reacciona, y un reintento sería el ticket dos veces. Si el hilo vuelve,
        su resultado vale como el de cualquier otro (impreso o fallo).

        Se avisa con on_failure, no final: es lo que hace que el problema se
        vea, porque del hilo colgado no va a salir ninguna excepción.
        """
        limite = time.monotonic() - self._en_vuelo_max
        colgados = []
        with self._lock:
            for carril in self._carriles.values():
                vuelo = carril.en_vuelo
                if vuelo is not None and vuelo.hilo is not None and vuelo.desde <= limite:
                    carril.en_vuelo = None
                    carril.colgados.append(vuelo)
                    colgados.append((vuelo, len(carril.colgados)))
        for vuelo, cuantos in colgados:
            logger.error(
                "Spooler: el job %s lleva más de %.0f s en la impresora '%s' y no vuelve "
                "(%d envío/s colgado/s); %s", vuelo.job_id, self._en_vuelo_max,
                vuelo.printer_name, cuantos,
                "se sigue con los demás trabajos" if cuantos < MAX_HILOS_COLGADOS
                else "no se le manda nada más hasta que alguno vuelva")
            exc = TrabajoColgado("el envío lleva más de %.0f s sin volver" % self._en_vuelo_max)
            self._notify(self._on_failure, "on_failure", vuelo.job_id,
                         self._leer_ticket(vuelo.payload), exc, vuelo.attempts + 1, False)

    def _espera_ociosa(self):
        """Cuánto duerme el despachador si nadie lo despierta antes."""
        proximo = self._proximo_despertar
        if proximo is None:
            return self._idle_wait
        return min(self._idle_wait, max(0.0, proximo - time.monotonic()))

    def _arrancar_despachador(self):
        # Un Event por despachador, que nadie limpia: si uno viejo quedara vivo
        # después de un stop(), sigue viendo su orden de parar.
        self._parar = threading.Event()
        self._worker = threading.Thread(target=self._run, args=(self._parar,),
                                        name="print-spooler", daemon=True)
        self._worker.start()

    def revivir_despachador(self):
        """Vuelve a levantar el despachador si murió sin que nadie lo parara.

        _run ataja cualquier Exception, así que no debería pasar; pero sin
        despachador el servicio sigue aceptando tickets que nunca salen, y eso
        no se nota hasta que alguien reclama la comida.
        """
        with self._lock:
            if self._estado != "activo" or self._worker.is_alive():
                return
            logger.error("Spooler: el despachador no estaba corriendo; se lo vuelve a levantar")
            self._arrancar_despachador()

    def _run(self, parar):
        """Despachador: reparte cada trabajo listo al carril de su impresora.

        No imprime: si imprimiera él, una impresora que no responde frenaría a
        todas las demás mientras dura el intento. Y no puede morir: sin él no
        sale ningún ticket de ninguna impresora.
        """
        errores = 0
        while not parar.is_set():
            # Se limpia ANTES de mirar la cola: un aviso que llegue mientras se
            # la mira (trabajo nuevo, carril que se libera) queda para la espera
            # de abajo y no se pierde.
            self._wake.clear()
            if parar.is_set():
                break
            try:
                self._soltar_colgados()
                tomado = self._claim_next()
                if tomado is None:
                    self._maybe_log_pending()
                    espera = self._espera_ociosa()
                errores = 0
            except Exception as e:
                # Típicamente la base (disco lleno, error de E/S): se espera
                # cada vez más, hasta max_delay, y se vuelve a mirar.
                errores += 1
                espera = min(
                    min(self._base_delay, _ESPERA_BASE_SIN_COLA) * (2 ** min(errores, 8)),
                    self._max_delay, _MAX_ESPERA_SIN_COLA)
                log = logger.error if self._aviso_despachador.toca() else logger.debug
                log("Spooler: no se pudo leer la cola (%s: %s); se reintenta en %.0fs",
                    type(e).__name__, e, espera)
                parar.wait(espera)
                continue
            if tomado is None:
                self._wake.wait(timeout=espera)
                continue
            self._despachar(tomado)

    def _despachar(self, vuelo):
        hilo = threading.Thread(target=self._atender, args=(vuelo,),
                                name="print-spooler-carril", daemon=True)
        try:
            hilo.start()
        except Exception as e:
            # Sin hilos disponibles. No se imprime acá: un envío que se cuelga
            # dejaría sin despachador a todas las impresoras. El trabajo sigue
            # pendiente y el carril espera antes de volver a probar.
            with self._lock:
                carril = self._carriles[vuelo.carril]
                carril.en_vuelo = None
                espera, segundos = self._frenar(carril, vuelo)
            log = logger.error if espera.aviso.toca() else logger.debug
            log("Spooler: no se pudo abrir el carril de '%s' (%s); se vuelve a probar "
                "en %.0fs", vuelo.printer_name, e, segundos)
            return
        with self._lock:
            vuelo.hilo = hilo

    def _atender(self, vuelo):
        """Hilo del carril: imprime UN trabajo y libera el carril."""
        try:
            self._imprimir_trabajo(vuelo)
        except Exception as e:
            # _imprimir_trabajo ataja los errores de impresión; acá solo llega
            # una falla de la propia cola (la base). El trabajo sigue pendiente:
            # el carril espera antes de volver a probar, para no girar en bucle.
            with self._lock:
                espera, segundos = self._frenar(self._carriles[vuelo.carril], vuelo)
            log = logger.error if espera.aviso.toca() else logger.debug
            log("Spooler: error inesperado atendiendo el job %s (%s: %s); el carril "
                "espera %.0fs", vuelo.job_id, type(e).__name__, e, segundos)
        finally:
            with self._lock:
                # Un carril con algo en la impresora no se olvida: está.
                carril = self._carriles[vuelo.carril]
                if carril.en_vuelo is vuelo:
                    carril.en_vuelo = None
                else:   # lo habían dado por colgado y el carril siguió sin él
                    carril.colgados.remove(vuelo)
            self._wake.set()

    def _frenar(self, carril, vuelo):
        """Anota un fallo más del grupo del trabajo y lo hace esperar. Devuelve
        (la espera del grupo, los segundos). Con self._lock tomado."""
        espera = carril.esperas.setdefault(vuelo.job_id in carril.apartados, _Espera())
        espera.fallos += 1
        espera.rowid_fallido = vuelo.rowid
        segundos = self._backoff_delay(espera.fallos)
        espera.libre_en = time.monotonic() + segundos
        return espera, segundos

    def _imprimir_trabajo(self, vuelo):
        """Imprime un trabajo ya tomado y deja la cola al día (impreso, reintento o fallo)."""
        job_id = vuelo.job_id
        ticket = None
        try:
            ticket = self._leer_ticket(vuelo.payload)
            if ticket is None:
                # Un JSON ilegible no se arregla reintentando.
                raise PermanentJobError("payload guardado ilegible")
            result = self._print_fn(ticket)
            with self._lock:
                self._conn.execute("DELETE FROM jobs WHERE job_id=?", (job_id,))
                self._recordar_completado(job_id, ticket)
                self._conn.commit()
                # Checkpoint PASSIVE (no bloquea lectores/escritores, aporta lo
                # que puede): con synchronous=FULL cada commit ya es durable,
                # esto es solo para no dejar el WAL creciendo indefinidamente
                # con el volumen bajo de este spooler (issue #165, propuesta 2).
                try:
                    self._conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
                except Exception:
                    pass
                carril = self._carriles[vuelo.carril]
                aparte = job_id in carril.apartados
                carril.apartados.discard(job_id)
                # Su grupo anda: lo que esperaba sale ya, sin más espera.
                venia_fallando = carril.esperas.pop(aparte, None)
                if not aparte:
                    carril.recien_impreso = True
            logger.info("Spooler: job %s impreso OK", job_id)
            if not aparte and venia_fallando is not None and venia_fallando.fallos > 1:
                logger.info("Spooler: la impresora '%s' volvió a imprimir (%d fallos seguidos)",
                            vuelo.printer_name, venia_fallando.fallos)
            if time.monotonic() - self._last_done_purge >= _DONE_PURGE_INTERVAL:
                try:  # el trabajo ya salió: una falla de la purga no lo reintenta
                    self._purge_done()
                except Exception as purge_err:
                    logger.warning("Spooler: no se pudo purgar la memoria de completados: %s",
                                   purge_err)
            self._notify(self._on_success, "on_success", job_id, ticket, result,
                         vuelo.attempts + 1)
        except PermanentJobError as e:
            # El problema es del trabajo, no de la impresora: el carril no espera.
            with self._lock:
                self._conn.execute("DELETE FROM jobs WHERE job_id=?", (job_id,))
                if isinstance(e, ResultadoDudoso):
                    self._recordar_completado(job_id, ticket)
                self._conn.commit()
                self._carriles[vuelo.carril].apartados.discard(job_id)
            logger.error("Spooler: job %s FALLÓ sin reintento (error permanente): %s",
                         job_id, e)
            self._notify(self._on_failure, "on_failure", job_id, ticket, e,
                         vuelo.attempts + 1, True)
        except Exception as e:
            self._registrar_fallo(vuelo, ticket, e)

    def _recordar_completado(self, job_id, ticket):
        """Descarta futuras reentregas del `jobId`. Llamar con self._lock tomado."""
        if self._explicit_job_id(ticket):
            self._conn.execute(
                "INSERT OR REPLACE INTO done_jobs (job_id, done_at) VALUES (?,?)",
                (job_id, time.time()))

    def _registrar_fallo(self, vuelo, ticket, exc):
        """Deja asentado un intento fallido: espera del grupo, cola y avisos.

        Un fallo suelto se le cuenta solo al trabajo que falló. Desde el segundo
        seguido la que no anda es la impresora, y cada fallo se les cuenta a
        TODOS los trabajos de su carril: hubieran fallado igual, y así cada uno
        se da por perdido tras el mismo tiempo de impresora caída que cuando
        reintentaba por su cuenta, sin haber tocado la impresora.

        El trabajo que llega a max_attempts se BORRA y se avisa con
        on_failure(final=True): lo reimprime quien lo mandó.

        Para que ese tiempo no dependa del driver, lo que tardó el intento en
        rendirse (el timeout de una impresora apagada) cuenta como espera: cada
        max_delay acumulado vale por un intento más.

        Un trabajo que ya había fallado y vuelve a fallar justo después de que
        la impresora imprimió otro queda APARTADO: el problema es suyo. Sin eso,
        dos trabajos así hacían pasar por caída a una impresora sana tras cada
        ticket que imprimía. Los apartados se siguen probando, de a uno por
        espera y contándoles cada fallo a todos ellos (se dan por perdidos al
        mismo tiempo que los demás), pero solo cuando no hay otra cosa para esa
        impresora. Un fallo aparta a un solo trabajo por impresión: si en
        realidad la impresora se volvió a caer, los siguientes fallan como
        comunes y el carril espera.
        """
        rowid, job_id = vuelo.rowid, vuelo.job_id
        error = str(exc)[:500]
        with self._lock:
            carril = self._carriles[vuelo.carril]
            aparte = job_id in carril.apartados
            recien_apartado = False
            if not aparte:
                recien_apartado = aparte = (
                    carril.recien_impreso and vuelo.attempts > 0
                    and len(carril.apartados) < MAX_APARTADOS)
                if aparte:
                    carril.apartados.add(job_id)
                carril.recien_impreso = False
            espera, segundos = self._frenar(carril, vuelo)
            caida = espera.fallos > 1
            cuenta = 1
            # De un envío colgado no: mientras tanto el carril siguió con otros.
            if vuelo not in carril.colgados and self._max_delay > 0:
                espera.deuda += time.monotonic() - vuelo.desde
                de_mas = int(espera.deuda // self._max_delay)
                espera.deuda -= de_mas * self._max_delay
                cuenta += de_mas
            alcance, params = "rowid=?", (rowid,)
            if caida and aparte:
                alcance = "job_id IN (%s)" % ",".join("?" * len(carril.apartados))
                params = tuple(carril.apartados)
            elif caida:
                nombres = self._nombres_por_carril().get(vuelo.carril, [vuelo.printer_name])
                filtro, params = _filtro_impresoras(nombres)
                alcance, params = "(rowid=? OR " + filtro + ")", (rowid,) + params
            alcance = "status='pending' AND " + alcance
            # Los que se enteran recién ahora de que su impresora no anda.
            nuevos = self._conn.execute(
                "SELECT job_id, payload FROM jobs WHERE attempts=0 AND rowid<>? AND " + alcance,
                (rowid,) + params).fetchall()
            self._conn.execute(
                "UPDATE jobs SET attempts=attempts+?, last_error=?, updated_at=? WHERE " + alcance,
                (cuenta, error, time.time()) + params)
            # Antes de borrar: si no está, lo descartaron mientras se imprimía.
            fila = self._conn.execute(
                "SELECT attempts FROM jobs WHERE rowid=?", (rowid,)).fetchone()
            # Los que agotaron sus intentos se borran: no quedan para más tarde.
            vencidos = self._conn.execute(
                "SELECT rowid, job_id, payload, attempts FROM jobs WHERE attempts>=? AND "
                + alcance, (self._max_attempts,) + params).fetchall()
            for _, otro_id, payload, otros_intentos in vencidos:
                self._recordar_borrado(otro_id, self._leer_ticket(payload), otros_intentos)
            self._conn.execute(
                "DELETE FROM jobs WHERE attempts>=? AND " + alcance,
                (self._max_attempts,) + params)
            self._conn.commit()
            esperan = self._conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE " + alcance, params).fetchone()[0]
            perdidos = {jid for _, jid, _, _ in vencidos}
            carril.apartados.difference_update(perdidos)
            avisar = espera.fallos <= 2 or espera.aviso.toca()

        intentos = fila[0] if fila else 0
        if job_id in perdidos:
            logger.error("Spooler: job %s BORRADO tras %d intentos sin imprimir: %s",
                         job_id, intentos, exc)
        elif recien_apartado:
            logger.warning("Spooler: el job %s volvió a fallar (intento %d) aunque la impresora "
                           "'%s' imprime los demás; se lo sigue reintentando aparte, sin "
                           "frenar al resto: %s", job_id, intentos, vuelo.printer_name, exc)
        elif not caida:
            logger.warning("Spooler: job %s error (intento %d), reintenta en %.0fs: %s",
                           job_id, intentos, segundos, exc)
        elif aparte:
            log = logger.warning if avisar else logger.debug
            log("Spooler: %d trabajo/s de '%s' siguen sin salir aunque la impresora imprime "
                "los demás; se vuelve a probar en %.0fs: %s",
                esperan, vuelo.printer_name, segundos, exc)
        else:
            log = logger.warning if avisar else logger.debug
            log("Spooler: la impresora '%s' no imprime (%d fallos seguidos, %d trabajo/s "
                "esperando); se vuelve a probar en %.0fs: %s",
                vuelo.printer_name, espera.fallos, esperan, segundos, exc)
        if fila:    # si no está, lo descartaron mientras se imprimía
            self._notify(self._on_failure, "on_failure", job_id, ticket, exc, intentos,
                         job_id in perdidos)
        for otro_id, payload in nuevos:
            if otro_id not in perdidos:
                self._notify(self._on_failure, "on_failure", otro_id,
                             self._leer_ticket(payload), exc, cuenta, False)
        for otro_rowid, otro_id, payload, otros_intentos in vencidos:
            if otro_rowid != rowid:
                logger.error("Spooler: job %s BORRADO tras %d intentos sin imprimir: %s",
                             otro_id, otros_intentos, exc)
                self._notify(self._on_failure, "on_failure", otro_id,
                             self._leer_ticket(payload), exc, otros_intentos, True)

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
        AHORA: la cola está vacía, sus impresoras ya están imprimiendo, o
        vienen fallando y esperan. En el último caso, sin este log, una
        impresora caída mucho tiempo es tan invisible como la pérdida original
        de la #165.
        """
        now = time.monotonic()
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
        """Cuántas impresoras están imprimiendo un trabajo en este momento.

        No cuenta los envíos colgados: su carril ya siguió con otra cosa.
        """
        with self._lock:
            return sum(1 for carril in self._carriles.values() if carril.en_vuelo is not None)

    @property
    def cerrado(self):
        """True si stop() llegó a cerrar la base: este spooler ya no sirve."""
        return self._estado == "cerrado"

    def stop(self, timeout=5.0):
        """Cierre ordenado: para el despachador, hace checkpoint y cierra la conexión.

        Antes stop() solo señalizaba (el `os._exit()` del proceso servicio
        mataba todo sin tocar el spooler). Con PRAGMA synchronous=FULL el
        contrato de durabilidad ya no depende de esto, pero cerrar bien evita
        dejar el WAL creciendo y conexiones sqlite a medio commit (issue #165,
        propuesta 3).

        No toma trabajos nuevos y espera hasta `timeout` segundos (en total) a
        los que se están imprimiendo, uno por impresora como mucho (#224). A un
        envío colgado no lo espera: ya se le dio mucho más que eso.

        Devuelve True si quedó cerrado. Si algo no terminó de imprimirse avisa,
        devuelve False y el spooler queda EN PAUSA, con la base abierta: lo que
        llega se sigue guardando y el trabajo en vuelo, cuando termine, queda
        registrado como impreso. Quien quiera seguir imprimiendo en este proceso
        tiene que usar este mismo spooler (reanudar()): uno nuevo no sabría que
        ese trabajo ya está en la impresora y lo mandaría otra vez.

        Si ya estaba en pausa, a ese trabajo ya se lo esperó: no se lo espera
        de nuevo, solo se cierra si mientras tanto terminó.
        """
        with self._lock:
            if self._estado in ("deteniendo", "cerrado"):
                return self._estado == "cerrado"
            ya_se_espero = self._estado == "pausado"
            self._estado = "deteniendo"
            parar, worker = self._parar, self._worker
        if ya_se_espero:
            timeout = 0.0
        limite = time.monotonic() + timeout
        parar.set()
        self._wake.set()
        if worker.is_alive():
            worker.join(timeout=timeout)
        with self._lock:
            carriles = list(self._carriles.values())
            en_vuelo = [c.en_vuelo.hilo for c in carriles
                        if c.en_vuelo is not None and c.en_vuelo.hilo is not None]
            colgados = [vuelo.hilo for c in carriles for vuelo in c.colgados]
        for hilo in en_vuelo:
            if hilo is not threading.current_thread():
                hilo.join(timeout=max(0.0, limite - time.monotonic()))
        sin_terminar = sum(1 for h in en_vuelo + colgados if h.is_alive())
        if worker.is_alive() or sin_terminar:
            if not ya_se_espero:
                logger.warning("Spooler: lo que se estaba imprimiendo (%d trabajo/s) no terminó "
                               "en %.0f s; queda en pausa, sin cerrar la base",
                               max(sin_terminar, 1), timeout)
            with self._lock:
                self._estado = "pausado"
            return False
        with self._lock:
            try:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:
                pass
            try:
                self._conn.close()
            except Exception:
                pass
            self._estado = "cerrado"
        return True

    def reanudar(self):
        """Vuelve a despachar tras un stop() que lo dejó en pausa.

        Devuelve True si el spooler queda despachando. False si está cerrado o
        si hay un stop() en curso: mientras se espera al trabajo en vuelo no se
        arranca nada nuevo.
        """
        with self._lock:
            if self._estado == "pausado":
                self._estado = "activo"
                self._arrancar_despachador()
            activo = self._estado == "activo"
        if activo:
            self._wake.set()
        return activo
