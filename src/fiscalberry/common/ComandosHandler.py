# coding=utf-8

import sys
import json
import socket
import threading
import time
import queue
from fiscalberry.common.FiscalberryComandos import FiscalberryComandos
from fiscalberry.common.Configberry import Configberry
from fiscalberry.common.print_spooler import PermanentJobError, TrabajoColgado, compute_job_id
from fiscalberry.common.confirmacion_impresion import errores_en_resultado
from fiscalberry.common.fiscalberry_logger import getLogger
from fiscalberry.common.EscPComandos import EscPComandos
from fiscalberry.common.rabbitmq.error_publisher import publish_error
from fiscalberry.common.printer_error_detector import PrinterErrorDetector, analyze_printer_response
from fiscalberry.common.printer_health import (
    NO_RESPONDE, ImpresionSinConfirmar, PrinterProblem, get_printer_health)
from fiscalberry.common import buscar_impresoras, probar_impresora, respuestas
from escpos import printer
from queue import Queue
import traceback

configberry = Configberry()


logger = getLogger()

if sys.platform == 'win32':
    import multiprocessing.reduction    # make sockets pickable/inheritable

INTERVALO_IMPRESORA_WARNING = 30.0


logging = getLogger()


def set_interval(func, sec):
    def func_wrapper():
        set_interval(func, sec)
        func()

    t = threading.Timer(sec, func_wrapper)
    t.start()
    return t


class DriverError(Exception):
    pass


class TraductorException(Exception):
    pass


class PrintJobError(Exception):
    """
    Falló la impresión de un trabajo del spooler.

    Existe porque runTraductor a veces DEVUELVE el error en vez de lanzarlo
    (impresora no configurada, config inválida) y el spooler solo interpreta
    excepciones: sin convertirlo, daba el ticket por impreso y lo descartaba.
    """
    pass


# Una impresora caída o sin configurar falla igual en cada reintento del
# spooler, durante horas: el mismo error se anota una vez y después, como
# mucho, cada tanto. Sin esto el log (acotado) se llena de la misma línea y se
# pierde lo demás.
INTERVALO_ERROR_REPETIDO = 300.0
_MAX_ERRORES_RECORDADOS = 200
_errores_anotados = {}
_errores_anotados_lock = threading.Lock()


def _anotar_error(impresora, clase, mensaje):
    """Anota `mensaje` como error, o en debug si ya se anotó hace poco uno de
    la misma `clase` para esa impresora."""
    clave = (str(impresora), clase)
    ahora = time.monotonic()
    with _errores_anotados_lock:
        ultimo = _errores_anotados.pop(clave, None)
        repetido = ultimo is not None and ahora - ultimo < INTERVALO_ERROR_REPETIDO
        _errores_anotados[clave] = ultimo if repetido else ahora
        while len(_errores_anotados) > _MAX_ERRORES_RECORDADOS:
            del _errores_anotados[next(iter(_errores_anotados))]
    (logger.debug if repetido else logger.error)(mensaje)


# Cola de trabajos de impresión optimizada - mayor capacidad y procesamiento más rápido  
print_queue = Queue(maxsize=500)  # Aumentar capacidad para mayor throughput

# Worker threads pool para procesamiento paralelo
worker_threads = []
MAX_WORKERS = 3  # Número de workers concurrentes
def report_queue_status():
    """Monitorea el estado de la cola y alerta sobre problemas de acumulación"""
    qsize = print_queue.qsize()
    
    # Alertar sobre cola ocupada (más de 50 comandas)
    if qsize > 50:
        logging.warning(f"Print queue busy: {qsize} jobs waiting")
        
        if qsize > 100:
            logging.error(f"Print queue overloaded: {qsize} jobs waiting")
            
            # Publicar alerta crítica de cola sobrecargada
            publish_error(
                error_type="QUEUE_OVERLOADED",
                error_message=f"Print queue has {qsize} pending jobs (capacity: 500)",
                context={
                    "queue_size": qsize,
                    "max_capacity": 500,
                    "utilization_percent": (qsize / 500) * 100,
                    "active_workers": MAX_WORKERS
                }
            )
        
        elif qsize > 200:
            # Alerta crítica - cola cerca de capacidad máxima
            logging.critical(f"Print queue CRITICAL: {qsize} jobs waiting (near capacity)")
            
            publish_error(
                error_type="QUEUE_NEAR_CAPACITY",
                error_message=f"Print queue critically overloaded with {qsize} jobs",
                context={
                    "queue_size": qsize,
                    "max_capacity": 500,
                    "utilization_percent": (qsize / 500) * 100,
                    "warning": "Queue may start rejecting new jobs soon"
                }
            )
    
    _t = threading.Timer(30.0, report_queue_status)
    _t.daemon = True  # no bloquear el cierre del proceso/tests
    _t.start()  # Reportar cada 30 segundos

def process_print_jobs(worker_id=0):
    """Worker optimizado para procesar trabajos de impresión con detección de comandas trabadas"""

    
    # Umbral de tiempo para considerar una comanda como trabada
    STUCK_JOB_THRESHOLD = 30.0  # 30 segundos
    
    while True:
        try:
            # Obtener trabajo con timeout para permitir shutdown limpio
            job_data = print_queue.get(timeout=1.0)
            if job_data is None:
                logger.info(f"Worker {worker_id} received shutdown signal")
                break
            
            jsonTicket, q = job_data
            printer_name = jsonTicket.get('printerName', 'unknown')
            
            start_time = time.time()
            try:
                result = runTraductor(jsonTicket, q)
                processing_time = time.time() - start_time
                if not errores_en_resultado(result):
                    get_printer_health().reportar_ok(printer_name)
                
                # Respuesta optimizada sin nested dicts innecesarios
                q.put({"success": True, "result": result, "processing_time": processing_time})
                
                # Detectar trabajos lentos (pueden indicar problemas)
                if processing_time > 5.0:
                    logger.warning(f"Slow print job completed in {processing_time:.2f}s by worker {worker_id} for printer '{printer_name}'")
                    
                    # Alertar si el trabajo está cerca de trabarse
                    if processing_time > 15.0:
                        publish_error(
                            error_type="SLOW_PRINT_JOB",
                            error_message=f"Print job took {processing_time:.2f}s to complete",
                            context={
                                "worker_id": worker_id,
                                "printer_name": printer_name,
                                "processing_time": processing_time,
                                "queue_size": print_queue.qsize()
                            }
                        )
                
                # Detectar comandas trabadas (timeout excedido)
                elif processing_time > STUCK_JOB_THRESHOLD:
                    logger.error(f"STUCK JOB DETECTED: Print job took {processing_time:.2f}s (threshold: {STUCK_JOB_THRESHOLD}s)")
                    
                    publish_error(
                        error_type="STUCK_PRINT_JOB",
                        error_message=f"Print job got stuck for {processing_time:.2f}s",
                        context={
                            "worker_id": worker_id,
                            "printer_name": printer_name,
                            "processing_time": processing_time,
                            "threshold": STUCK_JOB_THRESHOLD,
                            "queue_size": print_queue.qsize()
                        }
                    )
                    
            except Exception as e:
                processing_time = time.time() - start_time
                error_msg = str(e)
                logger.error(f"Worker {worker_id} print job failed in {processing_time:.2f}s: {error_msg}")
                get_printer_health().reportar_falla(printer_name, e)
                
                # Publicar error de trabajo fallido
                publish_error(
                    error_type="PRINT_JOB_FAILED",
                    error_message=f"Print job failed: {error_msg}",
                    context={
                        "worker_id": worker_id,
                        "printer_name": printer_name,
                        "processing_time": processing_time,
                        "error": error_msg
                    },
                    exception=e
                )
                
                q.put({"success": False, "error": error_msg, "processing_time": processing_time})

            print_queue.task_done()
            
        except queue.Empty:
            # Timeout normal, continuar loop
            continue
        except Exception as e:
            logger.error(f"Worker {worker_id} unexpected error: {e}")
            
            publish_error(
                error_type="WORKER_CRITICAL_ERROR",
                error_message=f"Worker {worker_id} encountered critical error",
                context={"worker_id": worker_id},
                exception=e
            )
            continue

# Arranque LAZY de los workers legacy en memoria.
# No se arrancan al importar el módulo: importar ComandosHandler no debe crear
# threads ni timers de fondo (tests, discover, herramientas). Solo se inician si
# se usa el camino síncrono legacy ([Paxaprinter] sync_print_commands=true).
_legacy_workers_started = False
_legacy_workers_lock = threading.Lock()


def _ensure_legacy_workers_started():
    """Inicia una sola vez el pool de workers en memoria y el reporte periódico."""
    global _legacy_workers_started
    if _legacy_workers_started:
        return
    with _legacy_workers_lock:
        if _legacy_workers_started:
            return
        for i in range(MAX_WORKERS):
            worker = threading.Thread(target=process_print_jobs, args=(i,), daemon=True)
            worker.start()
            worker_threads.append(worker)
        report_queue_status()
        _legacy_workers_started = True




_VERDADEROS = {"1", "true", "yes", "si", "sí", "on"}
_FALSOS = {"0", "false", "no", "off", ""}


def _como_bool(clave, valor):
    """
    Un sí/no del config.ini. Llega como texto, y bool("false") es True: un
    `dsrdtr = false` terminaba ACTIVANDO el control de flujo.
    """
    if isinstance(valor, bool):
        return valor
    texto = str(valor).strip().lower()
    if texto in _VERDADEROS:
        return True
    if texto in _FALSOS:
        return False
    raise DriverError(f"Valor inválido en la configuración: {clave}={valor!r}")


class CupsPrinterAbierto(printer.CupsPrinter):
    """CupsPrinter de python-escpos, corregido para Fiscalberry (#220).

    - Abre la conexión al crearse: su _raw no la abre (el de Network, LP y
      Win32Raw sí) y sin conexión close() no manda nada.
    - Si close() no pudo mandar el trabajo, lo descarta: el spooler lo reintenta
      con un driver nuevo, y si quedara pendiente Escpos.__del__ lo reenviaría
      (trabajo duplicado).
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.open()

    def close(self):
        try:
            super().close()
        except Exception:
            self._clear()
            raise


class LPVerificado(printer.LP):
    """LP de python-escpos, corregido para Fiscalberry (#220): su close() no mira
    cómo terminó `lp`, y un trabajo que `lp` no encoló (p. ej. una cola que no
    acepta trabajos) se daba por impreso.

    shortcut: con auto_flush cada _raw es un `lp` aparte y esos códigos no se
    miran; si alguien lo usa, revisar el código en flush().
    """

    def close(self):
        lp = self._device
        super().close()
        if lp and lp.returncode:
            raise OSError(f"lp terminó con código {lp.returncode}: el trabajo no se encoló")


# Plazo (segundos) de una impresora de red sin `timeout` propio: para conectar
# y para cada tanda del envío (ver NetworkPorTandas).
TIMEOUT_NETWORK = 10.0
TANDA_NETWORK = 4096

# Cuánto se espera, recién conectada, a ver si la impresora cierra la conexión
# (ver NetworkPorTandas.comprobar_recien_conectada). Es lo que tarda en llegar
# su cierre por la red local; una impresora sana solo demora esto.
ESPERA_CIERRE_AL_CONECTAR = 0.05


class NetworkPorTandas(printer.Network):
    """Impresora de red cuyo `timeout` es el plazo SIN AVANZAR, no el del ticket.

    socket.sendall() cuenta el timeout desde que empieza hasta que entregó
    todo: con un ticket largo en una impresora lenta (un logo, un comprobante
    de varias hojas) se vencía con parte ya impresa, y el reintento volvía a
    imprimir el comienzo. Por tandas, cada una tiene su plazo: solo se corta
    una impresora que dejó de recibir.
    """

    def _raw(self, msg):
        for desde in range(0, len(msg), TANDA_NETWORK):
            self.device.sendall(msg[desde:desde + TANDA_NETWORK])

    def comprobar_recien_conectada(self):
        """Lanza OSError si la impresora aceptó la conexión y ya la cerró.

        Es lo que hace una impresora ocupada. Hay que mirarlo ANTES de mandar
        el primer byte: el envío a una conexión que el otro lado cerró entra
        igual al buffer del sistema, sin error, y la falla aparece recién en
        el siguiente, cuando ya no se distingue de un ticket cortado a medias.
        """
        sock = self.device
        sock.settimeout(ESPERA_CIERRE_AL_CONECTAR)
        try:
            cerro = sock.recv(1, socket.MSG_PEEK) == b""
        except socket.timeout:
            cerro = False
        finally:
            sock.settimeout(self.timeout)
        if cerro:
            raise ConnectionResetError(
                "la impresora aceptó la conexión y la cerró sin recibir nada")


def build_driver(driver_config):
    """
    Crea el driver de impresión para una configuración, sin leer ni escribir
    config.ini.

    Es el mismo camino para las impresoras guardadas (runTraductor) y para el
    ticket de prueba del asistente, que prueba un candidato ANTES de guardarlo
    (#172): lo que pasa la prueba es exactamente lo que después imprime.

    Returns:
        (driver, nombre_del_driver, opciones_usadas, columns)

    Raises:
        DriverError si el driver no existe o no se puede crear.
    """
    if str(driver_config.get("driver", "")).lower() == "fiscalberry":
        raise DriverError("El driver Fiscalberry no imprime directo en una impresora")

    # Copia: la configuración del llamador (una sección de config.ini o un
    # candidato del asistente) no se toca.
    driverOps = dict(driver_config)
    driverName = str(driverOps.pop("driver", "Dummy")).lower()
    # Drivers propios (no de python-escpos): cada rama asigna su clase.
    driver_class = None

    # Metadatos de Fiscalberry, no parámetros del driver (ej. `_setup_id`, la
    # identidad con que el asistente guarda cada impresora).
    for clave in [k for k in driverOps if k.startswith("_")]:
        driverOps.pop(clave)

    if driverName == "Win32Raw".lower():
        driverName = "Win32Raw"
        driver = printer.Win32Raw

        if not driver.is_usable():
            raise DriverError(f"Driver {driverName} no disponible")


    elif driverName == "Usb".lower():
        driverName = "Usb"

        # convertir de string eJ: 0x82 a int
        if 'out_ep' in driverOps:
            driverOps['out_ep'] = int(driverOps['out_ep'], 16)

        if 'in_ep' in driverOps:
            driverOps['in_ep'] = int(driverOps['in_ep'], 16)

        driverOps['idProduct'] = int(driverOps['idProduct'], 16)
        driverOps['idVendor'] = int(driverOps['idVendor'], 16)

        # En Android el USB se le pide al sistema: el `Usb` de python-escpos
        # usa libusb, que el APK no trae y que ahí no puede abrir nada.
        from fiscalberry.common.usb_android_printer import UsbAndroidPrinter
        if UsbAndroidPrinter.is_usable():
            if 'timeout' in driverOps:
                driverOps['timeout'] = float(driverOps['timeout'])
            driver_class = UsbAndroidPrinter


    elif driverName == "Network".lower():
        # printer.Network(host='', port=9100, timeout=60, *args, **kwargs)[source]
        if 'port' in driverOps:
            driverOps['port'] = int(driverOps['port'])
        # Del config.ini todo llega como texto, y python-escpos se lo pasa tal
        # cual a socket.settimeout(), que exige un número: un `timeout = 10`
        # en la sección de la impresora rompía cada impresión.
        # Sin timeout en la sección vale el del asistente, no los 60 s de
        # python-escpos: una impresora que no contesta tenía a su carril un
        # minuto entero por intento.
        driverOps['timeout'] = float(driverOps.get('timeout', TIMEOUT_NETWORK))
        driver_class = NetworkPorTandas
        driverName = "Network"

    elif driverName == "Serial".lower():
        # printer.Serial(devfile='', baudrate=9600, bytesize=8, timeout=1, parity=None, stopbits=None, xonxoff=False, dsrdtr=True, *args, **kwargs)
        # Igual que en Network: del config.ini llega texto, y pyserial rechaza
        # un timeout, bytesize o stopbits que no sea número.
        for clave in ('baudrate', 'bytesize'):
            if clave in driverOps:
                driverOps[clave] = int(driverOps[clave])
        if 'timeout' in driverOps:
            driverOps['timeout'] = float(driverOps['timeout'])
        if 'stopbits' in driverOps:
            bits = float(driverOps['stopbits'])        # 1, 1.5 o 2
            driverOps['stopbits'] = int(bits) if bits.is_integer() else bits
        for clave in ('xonxoff', 'dsrdtr'):
            if clave in driverOps:
                driverOps[clave] = _como_bool(clave, driverOps[clave])
        driverName = "Serial"

    elif driverName == "UsbPrint".lower():
        # USB directo por usbprint.sys (#183): solo existe en Windows. En otra
        # plataforma, un error que diga eso y no "driver inválido".
        if sys.platform != "win32":
            raise DriverError("El driver UsbPrint solo está disponible en Windows")
        from fiscalberry.common.usbprint_driver import UsbPrint
        for clave in ('idVendor', 'idProduct'):
            if clave in driverOps:
                try:
                    driverOps[clave] = int(str(driverOps[clave]), 16)
                except ValueError:
                    raise DriverError(
                        f"Valor inválido en la configuración: {clave}={driverOps[clave]!r}")
        if 'timeout' in driverOps:
            driverOps['timeout'] = float(driverOps['timeout'])
        driver_class = UsbPrint
        driverName = "UsbPrint"

    elif driverName == "Bluetooth".lower():
        # Bluetooth printer for Android
        # BluetoothPrinter(mac_address='XX:XX:XX:XX:XX:XX', timeout=10)

        
        # Validar MAC address
        if 'mac_address' not in driverOps and 'macAddress' not in driverOps:
            raise DriverError("MAC address requerida para Bluetooth: use 'mac_address' en config")
        
        # Normalizar nombre de parámetro
        if 'macAddress' in driverOps:
            driverOps['mac_address'] = driverOps.pop('macAddress')
        # Igual que en Network: del config.ini todo llega como texto.
        if 'timeout' in driverOps:
            driverOps['timeout'] = float(driverOps['timeout'])

        # Importar driver Bluetooth custom
        from fiscalberry.common.bluetooth_printer import BluetoothPrinter
        driver_class = BluetoothPrinter
        driverName = "Bluetooth"

    elif driverName == "File".lower():
        # (devfile='', auto_flush=True
        # printer.File(devfile='', auto_flush=True, *args, **kwargs)[source]
        driverName = "File"

    elif driverName == "Dummy".lower():
        # printer.Dummy(*args, **kwargs)[source]
        driverName = "Dummy"


    elif driverName == "Cups".lower():
        # printer.CupsPrinter(printer_name='', *args, **kwargs)[source]
        driver_class = CupsPrinterAbierto
        driverName = "CupsPrinter"


    elif driverName == "LP".lower():
        # printer.LP(printer_name='', *args, **kwargs)[source]
        driver_class = LPVerificado
        driverName = "LP"


    else:
        raise DriverError(f"Invalid driver: {driverName}")
    
    # Los drivers propios (Network, Bluetooth, UsbPrint, Cups, LP) ya tienen driver_class.
    if driver_class is None:
        try:
            driver_class = getattr(printer, driverName)
            if not callable(driver_class):
                raise DriverError(f"Driver {driverName} is not callable")
        except AttributeError:
            raise DriverError(f"Driver {driverName} not found in printer module")
        except Exception as e:
            raise DriverError(f"Error loading driver {driverName}: {e}")

    # Extraer columns antes de crear el driver (no es un parámetro del driver)
    columns = driverOps.pop('columns', None)
    
    try:
        driver = driver_class(**driverOps)
    except Exception as e:
        raise DriverError(f"Error creando driver {driverName}: {e}")

    return driver, driverName, driverOps, columns


RAW_ENCODINGS = ("gzip+base64", "gzip", "base64")

# Topes de un printRaw. Un ticket ESC/POS pesa unos pocos KB (un logo raster
# puede llegar a cientos de KB); estos limites dejan mucho margen y evitan
# reservar memoria sin cota al decodificar.
MAX_RAW_ENCODED_BYTES = 3 * 1024 * 1024   # `data` tal como llega (base64)
MAX_RAW_DECODED_BYTES = 2 * 1024 * 1024   # bytes ESC/POS ya descomprimidos


class InvalidPayloadError(PermanentJobError, ValueError):
    """El payload de un comando no se puede decodificar.

    Es un error permanente: reintentar el mismo payload da siempre el mismo
    resultado, y no es un fallo de la impresora.
    """


def decode_raw_payload(raw_cmd):
    """Bytes ESC/POS de un comando printRaw.

    `data` viaja siempre en base64; salvo con encoding "base64", ademas
    comprimido con gzip ("gzip+base64", el default, y "gzip" por compatibilidad).
    Lanza InvalidPayloadError (subclase de ValueError) si falta `data`, el
    encoding no se conoce, el base64 o el gzip son invalidos, o se superan
    MAX_RAW_ENCODED_BYTES / MAX_RAW_DECODED_BYTES.
    """
    import base64
    import binascii
    import zlib

    if not isinstance(raw_cmd, dict) or not raw_cmd.get("data"):
        raise InvalidPayloadError("printRaw sin 'data'")
    encoding = str(raw_cmd.get("encoding") or "gzip+base64").lower()
    if encoding not in RAW_ENCODINGS:
        raise InvalidPayloadError(f"printRaw con encoding desconocido: {encoding}")
    encoded = raw_cmd["data"]
    if not isinstance(encoded, (str, bytes)):
        raise InvalidPayloadError("printRaw con 'data' de tipo invalido")
    if len(encoded) > MAX_RAW_ENCODED_BYTES:
        raise InvalidPayloadError(
            f"printRaw: 'data' supera el maximo de {MAX_RAW_ENCODED_BYTES} bytes")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as e:
        raise InvalidPayloadError(f"printRaw: base64 invalido: {e}")
    if encoding == "base64":
        if len(data) > MAX_RAW_DECODED_BYTES:
            raise InvalidPayloadError(
                f"printRaw: supera el maximo de {MAX_RAW_DECODED_BYTES} bytes")
        return data
    try:
        # wbits=31: formato gzip. max_length acota la salida; si queda entrada
        # sin consumir (unconsumed_tail) es que el limite se alcanzo.
        descompresor = zlib.decompressobj(wbits=31)
        out = descompresor.decompress(data, MAX_RAW_DECODED_BYTES + 1)
        if len(out) > MAX_RAW_DECODED_BYTES or descompresor.unconsumed_tail:
            raise InvalidPayloadError(
                f"printRaw: descomprimido supera el maximo de {MAX_RAW_DECODED_BYTES} bytes")
        if not descompresor.eof:
            raise InvalidPayloadError("printRaw: gzip truncado")
    except zlib.error as e:
        raise InvalidPayloadError(f"printRaw: gzip invalido: {e}")
    return out


def _publicar_error_de_impresion(error, context):
    try:
        PrinterErrorDetector.detect_and_publish_error(
            error_message=f"Print error: {error}", exception=error, context=context)
    except Exception as publish_err:
        logger.error(f"No se pudo publicar el error de impresión: {publish_err}")


# Cuánto se espera, después de mandar un printRaw por red, a ver si la
# impresora cortó la conexión. Una impresora sana que no contesta solo demora esto.
ESPERA_CORTE_NETWORK = 0.5
# Tras un FIN, cuánto se espera el RST que lo sigue si la impresora cerró con
# datos sin leer: los manda juntos, así que llega enseguida.
ESPERA_RST_TRAS_FIN = 0.05


def _verificar_conexion_network(driver):
    """Lanza ImpresionSinConfirmar si la impresora de red cortó de golpe.

    sendall() vuelve apenas los bytes entran al buffer del socket: un corte a
    mitad del ticket no se ve al escribir. Si la impresora cierra con datos sin
    leer, el sistema manda un RST (a veces precedido por un FIN, si antes hizo
    shutdown()) y recv() o SO_ERROR lo informan. Timeout, datos (estado) o un
    FIN sin RST (leyó todo y cerró) = OK. No se cierra la escritura antes de
    leer: cómo contesta una impresora a ese cierre depende de su firmware (puede
    ser un RST aunque haya leído todo), y sería un falso error.

    El RST no distingue un ticket cortado a medias de uno que salió entero: hay
    impresoras que cierran así siempre. Por eso no se reintenta.
    """
    sock = driver._device if isinstance(driver, printer.Network) else None
    if not sock:
        return
    sock.settimeout(ESPERA_CORTE_NETWORK)
    try:
        if sock.recv(1) != b"":
            return
    except socket.timeout:
        return
    except OSError as e:
        raise ImpresionSinConfirmar(f"la impresora cortó la conexión: {e}") from e
    # Después del FIN, recv() devuelve b"" aunque llegue el RST: queda en SO_ERROR.
    time.sleep(ESPERA_RST_TRAS_FIN)
    error = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
    if error:
        raise ImpresionSinConfirmar(f"la impresora cortó la conexión (error {error})")


def _print_raw(driver, raw_cmd, printerName, driverName):
    """Escribe los bytes de un printRaw en la impresora y cierra el driver.

    El close() va dentro del manejo de errores porque en CupsPrinter, LP y
    Win32Raw es el close() el que manda el trabajo al sistema: un error ahi es un
    ticket que no salio. Si falla la escritura se cierra el driver (best-effort);
    si falla el close() NO se vuelve a cerrar, porque en python-escpos un segundo
    close() reenvia el trabajo pendiente. En ambos casos se publica y se
    relanza, para que el spooler lo reintente (salvo ImpresionSinConfirmar, que
    podria duplicarlo). Un payload invalido no es un fallo de la impresora: se
    relanza sin publicarlo como tal ni tocar el driver.
    """
    try:
        data = decode_raw_payload(raw_cmd)
    except InvalidPayloadError as e:
        logger.error(f"printRaw descartado en '{printerName}': {e}")
        raise
    try:
        if isinstance(driver, NetworkPorTandas):
            driver.comprobar_recien_conectada()
        driver._raw(data)
        _verificar_conexion_network(driver)
    except Exception as e:
        try:
            driver.close()
        except Exception:
            pass
        _anotar_error(printerName, type(e).__name__,
                      f"Impresión RAW falló en '{printerName}': {e}")
        _publicar_error_de_impresion(e, {
            "command": "printRaw", "printer_name": printerName, "driver": driverName})
        raise
    try:
        driver.close()
    except Exception as e:
        _anotar_error(printerName, type(e).__name__,
                      f"Impresión RAW falló al cerrar en '{printerName}': {e}")
        _publicar_error_de_impresion(e, {
            "command": "printRaw", "printer_name": printerName, "driver": driverName})
        raise
    logger.info(f"Impresión RAW OK en '{printerName}' ({len(data)} bytes)")
    return {"message": "Impresion RAW exitosa", "result": "ok", "bytes": len(data)}


def _contexto_de_comando(jsonTicket, job_id=None):
    """Valor de `context.command` para los reportes de error.

    Un printRaw lleva el comprobante entero en base64: se informan solo
    metadatos (tipo, jobId, tamaño del payload), nunca los bytes. El resto de los
    comandos se publican como siempre.
    """
    raw_cmd = jsonTicket.get("printRaw")
    if not raw_cmd and jsonTicket.get("type") == "raw":
        raw_cmd = jsonTicket
    if not raw_cmd:
        return jsonTicket
    data = raw_cmd.get("data") if isinstance(raw_cmd, dict) else raw_cmd
    return {
        "command": "printRaw",
        "jobId": job_id,
        "payload_size": len(data) if isinstance(data, (str, bytes)) else None,
    }


def _resumen_del_ticket(jsonTicket):
    """Qué trae un ticket, para el log: sus acciones y su jobId, nunca el contenido.

    Un printRaw son hasta 3 MB de base64 en una sola línea: con el ticket
    entero en el log, uno solo borraba todo el historial (el log es acotado).
    """
    acciones = [str(k) for k in jsonTicket if k not in ("printerName", "jobId")]
    resumen = "acciones=%s jobId=%s" % (",".join(acciones) or "-", jsonTicket.get("jobId"))
    contexto = _contexto_de_comando(jsonTicket)
    if contexto is not jsonTicket:
        resumen += " bytes=%s" % contexto["payload_size"]
    return resumen


def runTraductor(jsonTicket, queue):
    printerName = jsonTicket.pop('printerName')
    job_id = jsonTicket.get('jobId')
    # jobId es metadata de dedup del spooler, no un comando: si quedara en el
    # ticket, EscPComandos.run() lo tomaria como accion inexistente.
    jsonTicket.pop('jobId', None)

    try:
        dictSectionConf = configberry.get_config_for_printer(printerName)
    except KeyError as e:
        error_msg = f"Printer not found in configuration: '{printerName}'"
        _anotar_error(printerName, "sin-configurar", error_msg)
        
        # Publicar error a RabbitMQ
        publish_error(
            error_type="PRINTER_NOT_FOUND",
            error_message=error_msg,
            context={
                "printer_name": printerName,
                "command": _contexto_de_comando(jsonTicket, job_id)
            },
            exception=e
        )
        
        return {"error": f"Impresora no encontrada: {printerName}"}
    except Exception as e:
        error_msg = f"Error reading printer configuration: '{printerName}' - {str(e)}"
        _anotar_error(printerName, "config", error_msg)
        
        # Publicar error a RabbitMQ
        publish_error(
            error_type="PRINTER_CONFIG_ERROR",
            error_message=error_msg,
            context={
                "printer_name": printerName,
                "command": _contexto_de_comando(jsonTicket, job_id)
            },
            exception=e
        )
        
        return {"error": f"Error de configuración: {str(e)}"}


    driverName = str(dictSectionConf.get("driver", "Dummy")).lower()

    if driverName == "Fiscalberry".lower():
        # Proxy a otro Fiscalberry: se reenvía el ticket tal cual (printRaw
        # incluido) y un error del remoto se propaga, para que el spooler lo
        # reintente en vez de darlo por impreso.
        driverOps = {k: v for k, v in dictSectionConf.items()
                     if k != "driver" and not k.startswith("_")}
        host = driverOps.get('host', 'localhost')
        printerName = driverOps.get('printerName', printerName)
        jsonTicket['printerName'] = printerName
        try:
            result = FiscalberryComandos().run(host, jsonTicket)
        except Exception as e:
            _anotar_error(printerName, type(e).__name__, f"Error FiscalberryComandos: {e}")
            _publicar_error_de_impresion(e, {"printer_name": printerName, "driver": "Fiscalberry", "host": host})
            raise
        return {"message": "Reenviado a otro Fiscalberry", "result": result}

    driver, driverName, driverOps, columns = build_driver(dictSectionConf)
    if driverName == "Win32Raw" and _verificar_impresion_windows():
        # Confirma que el trabajo salga de la cola de Windows y la corrige si
        # Windows le cambió el puerto USB. Fuera de build_driver: el ticket de
        # prueba del asistente sigue él mismo su trabajo en la cola.
        from fiscalberry.common.win32_printer import crear_driver_verificado
        driver = crear_driver_verificado(**driverOps)

    # ---- Modo RAW: el backend manda bytes ESC/POS ya renderizados ----
    # Permite cambiar cualquier formato (arqueo, comanda, etc.) deployando solo el
    # backend, sin actualizar los Fiscalberry de la calle. El cliente solo escupe
    # los bytes a la impresora vía _raw(); no interpreta el contenido.
    raw_cmd = jsonTicket.get("printRaw")
    if not raw_cmd and jsonTicket.get("type") == "raw":
        raw_cmd = jsonTicket  # variante: envelope plano {type:raw,data,encoding}
    if raw_cmd:
        return _print_raw(driver, raw_cmd, printerName, driverName)

    try:
        comando = EscPComandos(driver, columns=columns)
        result = comando.run(jsonTicket)
        
        analyze_printer_response(result, printerName)
        if comando.falla_de_conexion is not None:
            # El ticket salió a medias y no se reintenta (saldría dos veces),
            # pero la impresora no está bien: que se vea en pantalla.
            get_printer_health().reportar_falla(printerName, comando.falla_de_conexion)

        return {"message": "Impresión exitosa", "result": result}
    except Exception as e:
        error_msg = f"Print error: {str(e)}"
        _anotar_error(printerName, type(e).__name__, error_msg)
        
        # Detectar tipo específico de error y publicar
        error_type, description = PrinterErrorDetector.detect_and_publish_error(
            error_message=error_msg,
            exception=e,
            context={
                "printer_name": printerName,
                "driver": driverName,
                "driver_ops": driverOps,
                "command": _contexto_de_comando(jsonTicket, job_id)
            }
        )
        
        raise e


# ---------------------------------------------------------------------------
# Spooler durable (cola persistente en disco) para el camino MQTT.
# Desacopla "recibi de la nube" de "imprimi": el ACK se hace al PERSISTIR, y la
# impresion se reintenta hasta lograrse (tolerante a impresora caida / reinicios
# / mala conectividad). Deduplica reentregas QoS1 por job_id.
# ---------------------------------------------------------------------------
_print_spooler = None
_print_spooler_lock = threading.Lock()


def _spooler_print_fn(ticket):
    """Imprime un ticket ya persistido. Lanza excepcion si falla (-> reintento).

    No decide cuándo volver a probar una impresora que falla: eso es del
    spooler, que hace esperar al carril entero. Acá solo se deja asentado cómo
    está la impresora, para la pantalla.
    """
    printer_name = ticket.get("printerName")
    health = get_printer_health()

    try:
        # Se le pasa una COPIA: runTraductor le saca printerName y jobId, y el
        # spooler necesita el jobId del original para confirmar la impresión.
        result = runTraductor(dict(ticket), Queue())

        # runTraductor no siempre lanza: ante "impresora no encontrada" o un
        # error de configuración DEVUELVE {"error": ...}. El spooler solo
        # entiende excepciones, así que sin esto daba el trabajo por "impreso
        # OK" y lo descartaba: el ticket se perdía en silencio y jamás se
        # reintentaba, ni siquiera después de configurar la impresora.
        if isinstance(result, dict) and result.get("error"):
            raise PrintJobError(str(result["error"]))
    except ImpresionSinConfirmar as e:
        health.reportar_falla(printer_name, e)
        raise
    except PermanentJobError:
        # El trabajo es invalido, no la impresora.
        raise
    except Exception as e:
        health.reportar_falla(printer_name, e)
        raise

    # Un ticket que salió con acciones fallidas no prueba que la impresora
    # ande: no borra el problema que tuviera anotado.
    if not errores_en_resultado(result):
        health.reportar_ok(printer_name)
    return result


def _carril_de_impresora(printer_name):
    """A qué aparato físico va una impresora configurada (carril del spooler).

    El spooler imprime en paralelo impresoras distintas y de a un trabajo por
    carril. El nombre solo no alcanza: `cocina` y `comandas` pueden ser el mismo
    aparato (misma IP, mismo puerto USB), y dos conexiones a la vez a una
    impresora mezclan los tickets o hacen que rechace una. Por eso el carril es
    el destino físico, y el nombre queda como respaldo cuando no se lo puede
    saber (impresora sin configurar, config ilegible): nunca lanza.
    """
    try:
        conf = configberry.get_config_for_printer(printer_name)
        opciones = {str(k).lower(): str(v).strip().lower() for k, v in dict(conf).items()}
    except Exception:
        return printer_name

    driver = opciones.get("driver", "")
    if driver == "network":
        destino = (opciones.get("host", ""), opciones.get("port") or "9100")
    elif driver in ("usb", "usbprint"):
        driver = "usb"
        destino = (opciones.get("idvendor", ""), opciones.get("idproduct", ""))
    elif driver == "bluetooth":
        destino = (opciones.get("mac_address") or opciones.get("macaddress", ""),)
    elif driver in ("serial", "file", "lp"):
        destino = (opciones.get("devfile") or opciones.get("printer_name", ""),)
    elif driver in ("win32raw", "cups"):
        destino = (opciones.get("printer_name", ""),)
    elif driver == "fiscalberry":
        destino = (opciones.get("host", ""), opciones.get("printername", ""))
    else:
        return printer_name

    if not all(destino):
        return printer_name
    return (driver,) + destino


def _avisar_fallo(confirmador):
    """Callback `on_failure` del spooler: le avisa al servidor y, si el envío
    quedó colgado, también a la pantalla.

    Las demás fallas ya las anota _spooler_print_fn al salir con la excepción;
    de un envío colgado no sale nada, y sin esto la impresora se vería sana.

    El ticket que agotó sus intentos y se borró se le cuenta a su impresora,
    para que la pantalla diga cuántos hay que reimprimir. Un error permanente
    (ticket inválido, resultado dudoso) no es un intento fallido de la
    impresora y no se cuenta.
    """
    def avisar(job_id, ticket, exc, intentos, final):
        if isinstance(ticket, dict):
            if isinstance(exc, TrabajoColgado):
                get_printer_health().reportar_falla(
                    ticket.get("printerName"), PrinterProblem(NO_RESPONDE, str(exc)))
            elif final and not isinstance(exc, PermanentJobError):
                get_printer_health().reportar_borrado(ticket.get("printerName"))
        confirmador.reportar_fallo(job_id, ticket, exc, intentos, final)
    return avisar


def print_status_snapshot():
    """
    Estado de impresión para la pantalla: problemas activos por impresora (con
    el mensaje para el cajero) y cuántos tickets esperan salir. No crea el
    spooler si todavía no existe. Nunca lanza.
    """
    snap = {"printer_problems": [], "pending_jobs": 0, "failed_jobs": 0}
    try:
        snap["printer_problems"] = get_printer_health().problemas()
    except Exception as e:
        logger.debug("No se pudo leer el estado de las impresoras: %s", e)
    sp = _print_spooler
    if sp is not None:
        try:
            snap["failed_jobs"] = sp.failed_count()
            snap["pending_jobs"] = sp.pending_count() + snap["failed_jobs"]
        except Exception as e:
            logger.debug("No se pudo leer la cola del spooler: %s", e)
    return snap


def revivir_print_spooler():
    """Vuelve a levantar el despachador si murió. No crea el spooler si todavía
    no existe ni reanuda uno detenido."""
    sp = _print_spooler
    if sp is not None:
        sp.revivir_despachador()


def get_print_spooler():
    """Spooler durable del proceso (uno solo, se crea al primer uso).

    Si un cierre lo dejó en pausa porque había un trabajo imprimiéndose, se
    reanuda ese mismo: uno nuevo sobre la misma base no sabría que el trabajo
    ya está en la impresora y lo mandaría otra vez.
    """
    global _print_spooler
    with _print_spooler_lock:
        sp = _print_spooler
        if sp is not None and not sp.cerrado:
            sp.reanudar()
            return sp
        from fiscalberry.common.print_spooler import DurablePrintSpooler
        from fiscalberry.common.confirmacion_impresion import get_confirmador
        # Cada trabajo con `jobId` se le confirma al servidor al terminar
        # (impreso o con error). Los callbacks solo encolan: no demoran la
        # impresión (ver confirmacion_impresion.py).
        confirmador = get_confirmador()
        _print_spooler = DurablePrintSpooler(
            _spooler_print_fn,
            on_success=confirmador.reportar_exito,
            on_failure=_avisar_fallo(confirmador),
            on_discard=confirmador.reportar_descartado,
            lane_fn=_carril_de_impresora)
        return _print_spooler


# Tope (segundos) para esperar al trabajo en vuelo al cerrar el servicio (#224).
ESPERA_TRABAJO_EN_VUELO = 30.0


def shutdown_print_spooler():
    """Cierra el spooler durable de forma ordenada, si llegó a crearse.

    NO lo instancia si nunca se usó (evita crear un .db solo para cerrarlo).
    Pensado para invocarse al detener el servicio (SIGTERM/stop): antes el
    proceso terminaba con `os._exit()` sin tocar el spooler en absoluto (ver
    issue fiscalberry#165, propuesta 3). Con PRAGMA synchronous=FULL los jobs
    ya son durables sin este cierre ordenado, pero cerrar bien evita dejar el
    WAL creciendo entre reinicios frecuentes (ej. auto-actualización).

    Espera hasta ESPERA_TRABAJO_EN_VUELO al trabajo que se está imprimiendo
    (#224). Mientras tanto el spooler sigue siendo el del proceso: lo que llega
    se persiste en él y no en uno nuevo que se pondría a imprimir. Si el
    trabajo no termina a tiempo el spooler queda en pausa y sigue siendo el del
    proceso (ver get_print_spooler); solo se suelta cuando cerró del todo.
    """
    global _print_spooler
    sp = _print_spooler
    if sp is None:
        return
    try:
        cerrado = sp.stop(timeout=ESPERA_TRABAJO_EN_VUELO)
    except Exception as e:
        logger.debug("Error deteniendo el spooler durable: %s", e)
        cerrado = sp.cerrado
    if cerrado:
        with _print_spooler_lock:
            if _print_spooler is sp:
                _print_spooler = None


_REMOTE_POWER_DISABLED_MSG = (
    "reboot/restart remotos deshabilitados en este equipo "
    "([Paxaprinter] remote_power_commands = false)")


# Demora entre aceptar un `restart` remoto y cortar el servicio (segundos).
DEMORA_REINICIO_SEG = 3.0


def _remote_power_commands_enabled():
    """Los comandos remotos `reboot` y `restart` solo corren si el config.ini
    local lo habilita (apagado por defecto):
        [Paxaprinter] remote_power_commands = true
    """
    try:
        val = configberry.get("Paxaprinter", "remote_power_commands", fallback="false")
    except Exception:
        val = "false"
    return str(val).strip().lower() in ("true", "1", "yes", "on")


def _verificar_impresion_windows():
    """
    Win32Raw verificado: confirma con Windows que cada ticket salió de la cola
    y repone la cola si Windows le cambió el puerto USB. Activo por defecto; se
    puede apagar si una impresora puntual se comporta raro con la verificación:
        [Paxaprinter] verificar_impresion_windows = false
    """
    try:
        val = configberry.get("Paxaprinter", "verificar_impresion_windows", fallback="true")
    except Exception:
        val = "true"
    return str(val).strip().lower() not in ("false", "0", "no", "off")


def _is_sync_print_mode():
    """Modo legacy: responder de forma sincrona con el resultado real de impresion.

    Por defecto False -> se usa el spooler durable (persiste y responde "aceptado",
    imprime con reintentos, tolera impresora caida/reinicios). Activar solo si hay
    clientes Socket.IO que dependan del resultado inmediato de impresion:
        [Paxaprinter] sync_print_commands = true
    """
    try:
        val = configberry.get("Paxaprinter", "sync_print_commands", fallback="false")
    except Exception:
        val = "false"
    return str(val).strip().lower() in ("true", "1", "yes", "on")


# `descartarPendientes` con `hasta` (#225): un comando más viejo que esto se
# ignora (pudo quedar horas en la cola del broker con el equipo apagado).
DESCARTAR_VENCIMIENTO_MIN = 15
# Cuánto puede estar `hasta` en el futuro por diferencia de relojes con el servidor.
DESCARTAR_TOLERANCIA_FUTURO_SEG = 60


def _descartar_vencimiento_seg():
    """[Paxaprinter] descartar_vencimiento_min (minutos), en segundos."""
    try:
        return int(configberry.get("Paxaprinter", "descartar_vencimiento_min",
                                   fallback=str(DESCARTAR_VENCIMIENTO_MIN))) * 60
    except Exception:
        return DESCARTAR_VENCIMIENTO_MIN * 60


def _motivo_para_ignorar_hasta(hasta):
    """Por qué no se puede usar el `hasta` de descartarPendientes, o None si vale."""
    if not isinstance(hasta, int) or isinstance(hasta, bool):
        return "'hasta' tiene que ser un epoch entero en segundos (vino %r)" % (hasta,)
    atraso = time.time() - hasta
    if atraso > _descartar_vencimiento_seg():
        return "vencido: se pidió hace %d min" % (atraso // 60)
    if atraso < -DESCARTAR_TOLERANCIA_FUTURO_SEG:
        return "'hasta' está %d s en el futuro (reloj desfasado)" % -atraso
    return None


class ComandosHandler:
    """Convierte un JSON a Comando Fiscal Para Cualquier tipo de Impresora fiscal"""

    traductores = {}

    def send_command(self, comando):
        response = {}
        jsonMes = None

        try:
            if isinstance(comando, str):
                jsonMes = json.loads(comando, strict=False)
            elif isinstance(comando, dict):
                jsonMes = comando
            elif isinstance(comando, bytes):
                jsonMes = json.loads(comando.decode("utf-8"), strict=False)
            else:
                raise TypeError(f"Tipo no soportado: {type(comando).__name__}")
            
            response = self.__json_to_comando(jsonMes)
            
        except TypeError as e:
            errtxt = "Invalid command data type: %s" % e
            logger.exception(errtxt)
            response["err"] = errtxt
            
            # Publicar error a RabbitMQ
            publish_error(
                error_type="INVALID_COMMAND_ERROR",
                error_message=errtxt,
                context={"comando": str(comando)[:500]},
                exception=e
            )
            
        except TraductorException as e:
            errtxt = "Command translation error: %s" % str(e)
            logger.exception(errtxt)
            response["err"] = errtxt
            
            # Publicar error a RabbitMQ
            publish_error(
                error_type="TRANSLATOR_ERROR",
                error_message=errtxt,
                context={"comando": str(comando)[:500]},
                exception=e
            )
            
        except KeyError as e:
            errtxt = "Invalid command for printer type: %s" % e
            logger.exception(errtxt)
            response["err"] = errtxt
            
            # Publicar error a RabbitMQ
            publish_error(
                error_type="INVALID_COMMAND_ERROR",
                error_message=errtxt,
                context={"comando": str(comando)[:500]},
                exception=e
            )
            
        except Exception as e:
            errtxt = "Unknown error: " + repr(e) + " - " + str(e)
            logger.exception(errtxt)
            response["err"] = errtxt
            
            # Publicar error a RabbitMQ
            publish_error(
                error_type="UNKNOWN_ERROR",
                error_message=errtxt,
                context={"comando": str(comando)[:500]},
                exception=e
            )

        if "err" in response:
            logger.error(f"Error: {response.get('err')}")
        # Los trabajos de impresión no son comandos: no se contestan (#205).
        # Los comandos diferidos contestan ellos, cuando terminan.
        diferida = response.pop("diferida", False)
        if not diferida and isinstance(jsonMes, dict) and "printerName" not in jsonMes:
            respuestas.responder(jsonMes, response)
        return response

    def __json_to_comando(self, jsonTicket):
        """Leer y procesar una factura en formato JSON 
        ``jsonTicket`` factura a procesar
        """
        traductor = None

        rta = {"rta": ""}
        try:

            # si no se pasa el nombre de la impresora, se toma la primera# seleccionar impresora
            # esto se debe ejecutar antes que cualquier otro comando
            if 'printerName' in jsonTicket:
                printer_name = jsonTicket.get('printerName')
                logger.info("Imprimiendo: '%s' %s", printer_name, _resumen_del_ticket(jsonTicket))

                # Camino DURABLE por defecto: persistir en el spooler y responder
                # "aceptado" de inmediato. La impresion real se hace con reintentos
                # (tolera impresora caida / reinicios). Deduplica por job_id.
                if not _is_sync_print_mode():
                    job_id = compute_job_id(jsonTicket)
                    spooler = get_print_spooler()
                    is_new = spooler.enqueue(job_id, jsonTicket, printer_name)
                    rta["rta"] = {
                        "accepted": True,
                        "queued": True,
                        "duplicate": not is_new,
                        "job_id": job_id,
                        "pending_count": spooler.pending_count(),
                        "failed_count": spooler.failed_count(),
                    }
                    logger.info(
                        "Encolado durable: '%s' job=%s (nuevo=%s, pending=%s, failed=%s)",
                        printer_name, job_id, is_new,
                        rta["rta"]["pending_count"], rta["rta"]["failed_count"])
                    return rta

                # Camino LEGACY sincrono ([Paxaprinter] sync_print_commands=true):
                # workers en memoria + respuesta con el resultado real de impresion.
                _ensure_legacy_workers_started()

                # Procesamiento optimizado con cola de alta velocidad
                q = Queue()
                
                # Verificar capacidad de cola antes de agregar
                current_queue_size = print_queue.qsize()
                if current_queue_size > 400:  # 80% de capacidad
                    logger.warning(f"Print queue near capacity: {current_queue_size}/500")
                
                try:
                    # Agregar trabajo sin bloqueo
                    print_queue.put_nowait((jsonTicket, q))
                    
                    # Timeout de 30 segundos para detectar comandas trabadas
                    result = q.get(timeout=30)
                    
                    if isinstance(result, dict):
                        if not result.get("success", True):
                            error_msg = result.get("error", "Error desconocido en la impresión")
                            logger.error(f"Print job failed: {error_msg}")
                            
                            # Publicar error de impresión fallida
                            publish_error(
                                error_type="PRINT_JOB_ERROR",
                                error_message=error_msg,
                                context={
                                    "printer_name": printer_name,
                                    "processing_time": result.get("processing_time", 0)
                                }
                            )
                            
                            rta["err"] = error_msg
                        else:
                            processing_time = result.get("processing_time", 0)
                            if processing_time > 0:
                                logger.info(f"Print OK: '{printer_name}' ({processing_time:.2f}s)")
                            else:
                                logger.info(f"Print OK: '{printer_name}'")
                            rta["rta"] = result.get("result", result)
                    else:
                        logger.info(f"Print OK: '{printer_name}'")
                        rta["rta"] = result
                        
                except queue.Full:
                    error_msg = f"Print queue full ({current_queue_size}/500). Cannot queue job for '{printer_name}'"
                    logger.error(error_msg)
                    
                    # Publicar alerta de cola llena
                    publish_error(
                        error_type="QUEUE_FULL",
                        error_message=error_msg,
                        context={
                            "printer_name": printer_name,
                            "queue_size": current_queue_size,
                            "max_capacity": 500
                        }
                    )
                    
                    rta["err"] = error_msg
                    
                except queue.Empty:
                    error_msg = f"Print TIMEOUT for '{printer_name}' (30s) - Job may be stuck"
                    logger.error(error_msg)
                    
                    # Publicar alerta de timeout (comanda trabada)
                    publish_error(
                        error_type="PRINT_TIMEOUT",
                        error_message=error_msg,
                        context={
                            "printer_name": printer_name,
                            "timeout_seconds": 30,
                            "queue_size": print_queue.qsize()
                        }
                    )
                    
                    rta["err"] = error_msg
                    
                except Exception as e:
                    error_msg = f"Print queue error: {e}"
                    logger.error(error_msg, exc_info=True)
                    
                    # Publicar error de cola
                    publish_error(
                        error_type="QUEUE_ERROR",
                        error_message=error_msg,
                        context={"printer_name": printer_name},
                        exception=e
                    )
                    
                    rta["err"] = error_msg

            

            # Acciones de comando genericos de Status y Control
            elif 'getStatus' in jsonTicket:
                rta["rta"] = self._getStatus()

            elif 'reboot' in jsonTicket:
                if jsonTicket['reboot'] is not True:
                    rta["err"] = "reboot requiere el valor true: ignorado"
                    logger.warning("Comando reboot ignorado: valor distinto de true")
                elif not _remote_power_commands_enabled():
                    rta["err"] = _REMOTE_POWER_DISABLED_MSG
                    logger.warning("Comando reboot rechazado: deshabilitado por configuración")
                else:
                    rta["rta"] = self._rebootFiscalberry()
                    if "err" in rta["rta"]:
                        rta["err"] = rta["rta"]["err"]

            elif 'restart' in jsonTicket:
                if jsonTicket['restart'] is not True:
                    rta["err"] = "restart requiere el valor true: ignorado"
                    logger.warning("Comando restart ignorado: valor distinto de true")
                elif not _remote_power_commands_enabled():
                    rta["err"] = _REMOTE_POWER_DISABLED_MSG
                    logger.warning("Comando restart rechazado: deshabilitado por configuración")
                else:
                    rta["rta"] = self._restartService()
                    if "err" in rta["rta"]:
                        rta["err"] = rta["rta"]["err"]

            elif 'upgrade' in jsonTicket:
                if jsonTicket['upgrade'] is not True:
                    rta["err"] = "upgrade requiere el valor true: ignorado"
                    logger.warning("Comando upgrade ignorado: valor distinto de true")
                else:
                    rta["rta"] = self._upgrade()

            elif 'getPrinterInfo' in jsonTicket:
                rta["rta"] = self._getPrinterInfo(jsonTicket["getPrinterInfo"])

            elif 'getAvailablePrinters' in jsonTicket:
                rta["rta"] = self._getAvailablePrinters()

            elif 'getActualConfig' in jsonTicket:  # pasarle la contraseña porque muestra datos del servidor y la mostraría
                rta["rta"] = self._getActualConfig(
                    jsonTicket['getActualConfig'])

            elif 'configure' in jsonTicket:
                rta["rta"] = self._configure(**jsonTicket["configure"])

            elif 'removerImpresora' in jsonTicket:
                rta["rta"] = self._removerImpresora(
                    jsonTicket["removerImpresora"])

            # Acciones sobre la cola del spooler durable (issue #166): el
            # equipo puede correr headless (CLI, sin GUI), así que el aviso
            # visual no alcanza para toda la flota. Estos dos comandos son el
            # "endpoint para drenar o descartar" operable de forma remota
            # (server -> SIO/MQTT -> acá), guiado por los contadores que ya
            # viajan por heartbeat/getStatus.
            elif 'imprimirPendientes' in jsonTicket:
                rta["rta"] = self._imprimirPendientes()

            elif 'descartarPendientes' in jsonTicket:
                rta["rta"] = self._descartarPendientes(jsonTicket)
                if "err" in rta["rta"]:
                    rta["err"] = rta["rta"]["err"]
            elif jsonTicket.get("action") == probar_impresora.ACCION:
                probar_impresora.lanzar(jsonTicket)
                rta["diferida"] = True
            elif jsonTicket.get("action") == buscar_impresoras.ACCION:
                inmediata = buscar_impresoras.lanzar(jsonTicket)
                if inmediata:
                    rta.update(inmediata)
                else:
                    rta["diferida"] = True
            else:
                raise TraductorException("No se pasó un comando válido")

            # cerrar el driver
            if traductor and traductor.comando:
                traductor.comando.close()

        except Exception as e:
            # cerrar el driver
            if traductor and traductor.comando:
                traductor.comando.close()
            logging.error(format(e))
            
            raise TraductorException(
                "Error en el comando %s" % e)

        return rta

    def _upgrade(self):
        """
        Comando remoto `upgrade`: buscar la última versión publicada y aplicarla
        ya. Devuelve enseguida: el chequeo corre en un hilo y su resultado
        queda en el log del updater.
        """
        from fiscalberry.common.updater import service

        return {"action": "upgrade",
                "rta": service.request_remote_update(config=configberry)}

    def _restartService(self):
        """
        Comando remoto `restart`: reinicia el servicio Fiscalberry (no la máquina).

        En Android se reinician los servicios dentro del mismo proceso: el
        comando llega al proceso del servicio, que no tiene GUI ni supervisor,
        y su bucle vuelve a levantar todo apenas se lo piden.

        En escritorio, con la GUI abierta también es dentro del mismo proceso.
        Sin GUI se cierra el proceso y lo levanta quien lo supervisa, que hoy
        es systemd (`Restart=always`); donde no hay supervisor, salir dejaría
        al local sin imprimir, así que se rechaza.
        """
        from fiscalberry.common.updater.install_kind import is_android
        if is_android():
            # En otro hilo: el comando llega por el hilo de la conexión que el
            # reinicio va a cortar. Con Thread(target=...) y no con Timer:
            # pyjnius solo desengancha de la máquina de Java a los hilos que
            # corren Thread.run, y uno que termina enganchado tira abajo el
            # proceso.
            threading.Thread(target=self._reiniciar_servicios_android,
                             name="reinicio-remoto", daemon=True).start()
            return {"action": "restart",
                    "rta": "Reiniciando servicios en %d segundos" % DEMORA_REINICIO_SEG}

        app = self._app_gui_en_ejecucion()
        if app is not None:
            app.restart_service()
            return {"action": "restart", "rta": "Reiniciando servicios (GUI)"}

        from fiscalberry.common.updater.appliers import _bajo_systemd
        if not _bajo_systemd():
            return {"action": "restart",
                    "err": "este equipo no corre bajo systemd ni con la GUI: no hay "
                           "quién vuelva a levantar Fiscalberry, hay que reiniciarlo a mano"}

        # Con demora para que la respuesta del comando alcance a salir antes
        # de cerrar el proceso.
        timer = threading.Timer(DEMORA_REINICIO_SEG, self._cerrar_para_reinicio)
        timer.daemon = True
        timer.start()
        return {"action": "restart", "rta": "Reiniciando el servicio en 3 segundos"}

    @staticmethod
    def _reiniciar_servicios_android():
        # La misma demora que en escritorio: que la respuesta del comando
        # alcance a salir antes de cortar las conexiones.
        time.sleep(DEMORA_REINICIO_SEG)
        try:
            from fiscalberry.common.service_controller import ServiceController
            ServiceController().solicitar_reinicio("comando remoto restart")
        except Exception as e:
            logger.error("No se pudieron reiniciar los servicios: %s", e, exc_info=True)

    @staticmethod
    def _cerrar_para_reinicio():
        from fiscalberry.common.service_controller import ServiceController
        ServiceController()._shutdown_for_restart()

    @staticmethod
    def _app_gui_en_ejecucion():
        try:
            from kivy.app import App
            app = App.get_running_app()
            return app if hasattr(app, "restart_service") else None
        except Exception:
            return None

    def _getPrinterInfo(self, printerName):
        rta = {
            "printerName": printerName,
            "action": "getPrinterInfo",
            "rta": configberry.get_config_for_printer(printerName)
        }
        return rta

    def _rebootFiscalberry(self):
        "Comando remoto `reboot`: reinicia la MÁQUINA (para el servicio es `restart`)"
        from subprocess import call

        try:
            codigo = call(["reboot"])
        except OSError as e:
            # Windows, Android o un equipo sin el binario `reboot`.
            return {"action": "rebootFiscalberry",
                    "err": f"no se pudo reiniciar la máquina en este equipo: {e}"}

        return {
            "action": "rebootFiscalberry",
            "rta": codigo
        }

    def _configure(self, **kwargs):
        "Configura generando o modificando el archivo configure.ini"
        printerName = kwargs["printerName"]
        propiedadesImpresora = kwargs
        if "nombre_anterior" in kwargs:
            self._removerImpresora(kwargs["nombre_anterior"])
            del propiedadesImpresora["nombre_anterior"]
        del propiedadesImpresora["printerName"]
        configberry.set(printerName, propiedadesImpresora)

        return {
            "action": "configure",
            "rta": "La seccion " + printerName + " ha sido guardada"
        }

    def _removerImpresora(self, printerName):
        "elimina la sección del configberry.ini"

        configberry.delete_section(printerName)

        return {
            "action": "removerImpresora",
            "rta": "La impresora " + printerName + " fue removida con exito"
        }

    def _getAvailablePrinters(self):

        # la primer seccion corresponde a SERVER, el resto son las impresoras
        rta = {
            "action": "getAvailablePrinters",
            "rta": configberry.sections()[1:]
        }

        return rta

    def _getStatus(self, *args):

        rta = {"action": "getStatus", "rta": {}}
        for tradu in self.traductores:
            if self.traductores[tradu]:
                rta["rta"][tradu] = "ONLINE"
            else:
                rta["rta"][tradu] = "OFFLINE"
        return rta

    def _imprimirPendientes(self):
        """Comando remoto 'imprimir todos' (issue #166): reintenta YA la cola.

        Re-encola los 'failed' (dead-letter) y anula la espera de las impresoras
        que venían fallando (#226).
        """
        spooler = get_print_spooler()
        requeued, retried = spooler.retry_now()
        logger.info("imprimirPendientes: %d 'failed' re-encolados, %d 'pending' reintentados ya",
                    requeued, retried)
        return {
            "action": "imprimirPendientes",
            "rta": {
                "requeued_failed": requeued,
                "retried_now": retried,
                "pending_count": spooler.pending_count(),
                "failed_count": spooler.failed_count(),
            },
        }

    def _descartarPendientes(self, jsonTicket):
        """Comando remoto 'descartar' (issue #166): vacía la cola sin imprimir.

        Destructivo a propósito: se tiran comprobantes fiscales y comandas
        sin imprimir. `discard_all()` deja constancia en el log (WARNING).

        `hasta` (#225, epoch en segundos de cuando el operador apretó el botón)
        limita el descarte a lo que ya estaba en la cola en ese momento. Un
        `hasta` vencido o inválido no descarta nada; sin `hasta` (servidor
        anterior a #225) se descarta todo, como antes.
        """
        if "hasta" in jsonTicket:
            hasta = jsonTicket["hasta"]
            motivo = _motivo_para_ignorar_hasta(hasta)
            if motivo:
                logger.warning("Comando descartarPendientes ignorado: %s", motivo)
                return {"action": "descartarPendientes",
                        "err": "descartarPendientes ignorado: " + motivo}
        else:
            hasta = None
            logger.warning("Comando descartarPendientes sin 'hasta' (servidor sin corte "
                           "temporal): se descarta toda la cola")
        spooler = get_print_spooler()
        ids = spooler.discard_all(hasta=hasta)
        return {
            "action": "descartarPendientes",
            "rta": {
                "discarded": len(ids),
                "job_ids": ids,
                "pending_count": spooler.pending_count(),
                "failed_count": spooler.failed_count(),
            },
        }

    def _handleSocketError(self, err, jsonTicket, traductor):
        logging.error(format(err))
        traductor.comando.conector.driver.reconnect()
        # volver a intententar el mismo comando
        try:
            rta = {"action": "getStatus", "rta": {}}
            rta["rta"] = traductor.run(jsonTicket)
            return rta
        except Exception:
            # ok, no quiere conectar, continuar sin hacer nada
            logging.warning("No hay caso, probe de reconectar pero no se pudo")

    def _getActualConfig(self, password):
        """Devuelve el config.ini completo, solo con la contraseña del equipo
        ([SERVIDOR] sio_password).

        Sin contraseña configurada no se muestra nada: la clave vacía (el valor
        de fábrica) dejaría el servidor, el uuid y las impresoras a la vista de
        cualquiera que pueda mandarle un comando al equipo.
        """
        import hmac

        rta = {"action": "getActualConfig", "rta": "Contraseña incorrecta"}
        configurada = str(configberry.get("SERVIDOR", "sio_password", fallback="") or "")
        if configurada and isinstance(password, str) and hmac.compare_digest(
                password.encode("utf-8"), configurada.encode("utf-8")):
            rta['rta'] = configberry.get_actual_config()
        return rta


def ejecutar_comando_de_cola(comando):
    """imprimirPendientes / descartarPendientes pedidos desde la pantalla."""
    handler = ComandosHandler()
    if "imprimirPendientes" in comando:
        return handler._imprimirPendientes()
    return handler._descartarPendientes(comando)
