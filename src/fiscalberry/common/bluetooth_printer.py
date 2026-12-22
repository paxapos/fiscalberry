#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Driver Bluetooth para impresoras ESC/POS en Android
Compatible con impresoras SmartPOS Payway y similares
"""

import threading
import time
from contextlib import contextmanager

from escpos.escpos import Escpos
from escpos.exceptions import DeviceNotFoundError

from fiscalberry.common.android_context import get_android_context
from fiscalberry.common.fiscalberry_logger import getLogger
from fiscalberry.common.printer_health import (
    BLUETOOTH_APAGADO, SIN_PERMISO_BLUETOOTH, PrinterProblem)

logger = getLogger("BluetoothPrinter")

# Detectar si estamos en Android
ANDROID = False
try:
    from jnius import autoclass
    ANDROID = True
    logger.debug("Módulo Bluetooth Android disponible")
except ImportError:
    logger.warning("jnius no disponible - Bluetooth solo funciona en Android")

# El `timeout` de la impresora no se usaba, así que puede haber configuraciones
# con cualquier valor: menos que esto cortaría envíos normales.
PLAZO_MINIMO = 5.0

# Bytes por envío. Cada envío tiene su plazo: con el ticket entero de una vez,
# una imagen grande en una impresora lenta lo vencería estando todo bien.
TANDA = 4096

_PERMISO_CONCEDIDO = 0  # PackageManager.PERMISSION_GRANTED


class ErrorBluetooth(OSError):
    """La conexión con la impresora falló, se cortó o no avanzó a tiempo."""


class _Vigia:
    """Corta la operación de Bluetooth que pasa su plazo.

    Un BluetoothSocket no tiene tiempo límite: connect() y write() esperan lo
    que haga falta, y la única forma de abortarlos es cerrar el socket desde
    otro hilo. Ese hilo es este, uno por conexión, que duerme hasta el plazo.

    Es un Thread común y no un threading.Timer: pyjnius solo desengancha de
    Java a los hilos que corren Thread.run (Timer lo redefine), y un hilo que
    termina enganchado mata el proceso.
    """

    def __init__(self, cortar):
        self._cortar = cortar
        self._cond = threading.Condition()
        self._vence = None
        self._terminado = False
        self._hilo = None
        self.vencio = False

    @contextmanager
    def plazo(self, segundos):
        with self._cond:
            self._vence = time.monotonic() + segundos
            if self._hilo is None:
                self._hilo = threading.Thread(
                    target=self._vigilar, name="bluetooth-plazo", daemon=True)
                self._hilo.start()
            else:
                self._cond.notify()
        try:
            yield
        finally:
            with self._cond:
                self._vence = None

    def terminar(self):
        with self._cond:
            self._terminado = True
            self._cond.notify()

    def _vigilar(self):
        with self._cond:
            while not self._terminado:
                if self._vence is None:
                    self._cond.wait()
                    continue
                falta = self._vence - time.monotonic()
                if falta <= 0:
                    self.vencio = True
                    break
                self._cond.wait(falta)
            else:
                return
        self._cortar()


class BluetoothConnection:
    """
    Conexión Bluetooth a impresora ESC/POS usando Android BluetoothSocket.
    """

    def __init__(self, mac_address, timeout=10):
        """
        Args:
            mac_address (str): Dirección MAC de la impresora (ej: "00:11:22:AA:BB:CC")
            timeout (int | float): Segundos que puede tardar la conexión y
                cada envío antes de darlos por colgados
        """
        if not ANDROID:
            raise RuntimeError("Bluetooth solo está disponible en Android")

        self.mac_address = mac_address.upper().replace("-", ":")
        self.plazo = max(float(timeout), PLAZO_MINIMO)
        self.socket = None
        self.output_stream = None
        self.input_stream = None
        self._lock = threading.Lock()
        self._vigia = _Vigia(self._cortar_por_plazo)
        self.connected = False

    def _cortar_por_plazo(self):
        socket = self.socket
        if socket is None:
            return
        try:
            socket.close()
        except Exception as e:
            logger.debug(f"No se pudo cerrar el socket Bluetooth vencido: {e}")

    def _error(self, que, causa):
        if self._vigia.vencio:
            return ErrorBluetooth(
                f"{que} {self.mac_address}: no hubo respuesta en {self.plazo:g} s")
        return ErrorBluetooth(f"{que} {self.mac_address}: {causa}")

    def _verificar_permiso(self):
        """Desde Android 12 conectar exige el permiso de "dispositivos
        cercanos". El servicio no lo puede pedir (lo pide la app): acá solo se
        avisa que falta, que si no la falla parece de la impresora."""
        try:
            if autoclass('android.os.Build$VERSION').SDK_INT < 31:
                return
            contexto = get_android_context()
            concedido = (contexto is None or contexto.checkSelfPermission(
                "android.permission.BLUETOOTH_CONNECT") == _PERMISO_CONCEDIDO)
        except Exception as e:
            # Si no se puede averiguar, que lo diga el intento de conexión.
            logger.debug(f"No se pudo consultar el permiso de Bluetooth: {e}")
            return
        if not concedido:
            raise PrinterProblem(
                SIN_PERMISO_BLUETOOTH, "falta el permiso BLUETOOTH_CONNECT")

    def connect(self):
        """
        Establece conexión Bluetooth con la impresora.

        Returns:
            bool: True si la conexión fue exitosa
        """
        self._verificar_permiso()
        self._vigia.terminar()
        self._vigia = _Vigia(self._cortar_por_plazo)
        try:
            adapter = autoclass('android.bluetooth.BluetoothAdapter').getDefaultAdapter()
            if adapter is None:
                raise RuntimeError("No hay adaptador Bluetooth en este dispositivo")
            if not adapter.isEnabled():
                raise PrinterProblem(BLUETOOTH_APAGADO, "el adaptador Bluetooth está apagado")

            device = adapter.getRemoteDevice(self.mac_address)
            if device is None:
                raise RuntimeError("Android no devolvió el dispositivo")

            # UUID estándar para Serial Port Profile (SPP)
            # Este es el UUID que usan la mayoría de impresoras Bluetooth
            spp_uuid = autoclass('java.util.UUID').fromString(
                "00001101-0000-1000-8000-00805F9B34FB")

            # Intentar primero con secure socket
            try:
                self.socket = device.createRfcommSocketToServiceRecord(spp_uuid)
            except Exception as e:
                logger.debug(f"No se pudo crear socket seguro, intentando insecure: {e}")
                # Fallback a socket inseguro (algunos dispositivos lo requieren)
                self.socket = device.createInsecureRfcommSocketToServiceRecord(spp_uuid)

            # Cancelar discovery para mejorar performance. Es solo eso, una
            # mejora: desde Android 12 consultarlo exige el permiso de escaneo
            # y, si falta, no puede impedir imprimir en una impresora que ya
            # está emparejada.
            try:
                if adapter.isDiscovering():
                    adapter.cancelDiscovery()
            except Exception as e:
                logger.debug(f"No se pudo consultar/cancelar el discovery: {e}")

            with self._vigia.plazo(self.plazo):
                self.socket.connect()

            self.output_stream = self.socket.getOutputStream()
            self.input_stream = self.socket.getInputStream()
            self.connected = True
            logger.debug(f"Conectado a {self.mac_address}")
            return True

        except PrinterProblem:
            self.close()
            raise
        except Exception as e:
            # Sin traza ni error en el log: una impresora apagada falla igual
            # en cada reintento, y el spooler y la pantalla ya lo informan.
            logger.debug(f"Error conectando Bluetooth: {e}", exc_info=True)
            error = self._error("No se pudo conectar a la impresora Bluetooth", e)
            self.close()
            raise error from e

    def write(self, data):
        """
        Escribe datos a la impresora Bluetooth.

        Args:
            data (bytes | str): Datos a enviar
        """
        if not self.connected or self.output_stream is None:
            raise ErrorBluetooth("No hay conexión Bluetooth activa")

        if isinstance(data, str):
            data = data.encode('utf-8')
        # `bytes` y no una lista de números: pyjnius lo copia a Java de una
        # vez; con la lista era una llamada a Java por cada byte.
        data = bytes(data)

        with self._lock:
            try:
                for desde in range(0, len(data), TANDA):
                    tanda = data[desde:desde + TANDA]
                    with self._vigia.plazo(self.plazo):
                        self.output_stream.write(tanda, 0, len(tanda))
                with self._vigia.plazo(self.plazo):
                    self.output_stream.flush()
            except Exception as e:
                self.connected = False
                raise self._error("Se cortó el envío a la impresora Bluetooth", e) from e

    def read(self, size=1):
        """
        Lee datos de la impresora (si soporta respuestas).

        Args:
            size (int): Cantidad de bytes a leer

        Returns:
            bytes: Datos leídos
        """
        if not self.connected or self.input_stream is None:
            raise ErrorBluetooth("No hay conexión Bluetooth activa")

        try:
            available = self.input_stream.available()
            if available > 0:
                jbytes = []
                for _ in range(min(size, available)):
                    jbytes.append(self.input_stream.read())

                # Convertir signed bytes Java a unsigned Python
                return bytes([(b + 256) if b < 0 else b for b in jbytes])

            return b''

        except Exception as e:
            logger.debug(f"Error leyendo de Bluetooth: {e}")
            return b''

    def close(self):
        """Cierra la conexión Bluetooth."""
        self._vigia.terminar()
        for recurso in (self.output_stream, self.input_stream, self.socket):
            try:
                if recurso:
                    recurso.close()
            except Exception:
                pass

        self.connected = False
        self.socket = None
        self.output_stream = None
        self.input_stream = None

    def __enter__(self):
        """Context manager entry."""
        self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit."""
        self.close()


class BluetoothPrinter(Escpos):
    """
    Impresora Bluetooth: un driver más de python-escpos.

    Hereda de `Escpos`, igual que `Network` o `Usb`: el traductor le pide a la
    impresora `set`, `text`, `cut`, `qr`, `image`... y todo eso lo arma la
    clase base, que termina llamando a `_raw()` con los bytes ESC/POS. Antes
    esta clase solo tenía `_raw()`: cualquier ticket fallaba con "object has no
    attribute 'set'" y por Bluetooth no salía nada.
    """

    @staticmethod
    def is_usable() -> bool:
        """El Bluetooth de este driver es el de Android (pyjnius)."""
        return ANDROID

    def __init__(self, mac_address, timeout=10, *args, **kwargs):
        """
        Args:
            mac_address (str): Dirección MAC de la impresora
            timeout (int | float): Segundos que puede tardar la conexión y
                cada envío
        """
        Escpos.__init__(self, *args, **kwargs)
        self.mac_address = mac_address
        self.timeout = timeout
        self.device_name = f"BT Printer {mac_address}"
        # Convención de python-escpos: False = sin abrir, None = no se pudo
        # abrir. La propiedad `device` abre sola la primera vez que se usa.
        self._device = False

        logger.debug(f"BluetoothPrinter inicializada: {mac_address}")

    @property
    def connection(self):
        """La conexión abierta, o None (nombre anterior de `device`)."""
        return self._device or None

    def open(self, raise_not_found=True):
        """Conecta con la impresora.

        Si no se puede (apagada, fuera de alcance) lanza DeviceNotFoundError,
        el mismo error que una impresora de red caída: así el spooler reintenta
        y la pantalla lo informa igual que el resto. Lo que se arregla en el
        equipo y no en la impresora (Bluetooth apagado, permiso sin conceder)
        sale como PrinterProblem, con su propio mensaje.
        """
        if self._device:
            self.close()

        try:
            conexion = BluetoothConnection(self.mac_address, self.timeout)
            conexion.connect()
        except Exception as e:
            self._device = None
            if not raise_not_found:
                logger.error(f"Impresora Bluetooth {self.mac_address} no encontrada: {e}")
                return
            if isinstance(e, PrinterProblem):
                raise
            raise DeviceNotFoundError(
                f"Could not open Bluetooth printer {self.mac_address}:\n{e}") from e
        self._device = conexion

    def _raw(self, msg):
        """Manda bytes ESC/POS a la impresora."""
        conexion = self.device
        if conexion is None:
            # Quedó sin abrir por un intento anterior fallido: se reintenta.
            self.open()
            conexion = self._device
        conexion.write(msg)

    def _read(self):
        """Lee la respuesta de la impresora (si contesta algo)."""
        conexion = self.device
        return conexion.read(16) if conexion else b""

    def close(self):
        """Cierra la conexión. Llamarlo de más no es un error."""
        conexion, self._device = self._device, False
        if conexion:
            conexion.close()

    def __del__(self):
        """Destructor - asegura que se cierre la conexión."""
        try:
            self.close()
        except Exception:
            pass


# =============================================================================
# FUNCIONES DE UTILIDAD PARA ESCANEO Y EMPAREJAMIENTO
# =============================================================================

def scan_bluetooth_printers(timeout=10):
    """
    Lista las impresoras Bluetooth ya emparejadas con el equipo.
    
    Args:
        timeout (int): Sin efecto; queda por compatibilidad con quien lo pasa.
        
    Returns:
        list: Lista de diccionarios con información de impresoras encontradas
    """
    if not ANDROID:
        logger.error("Escaneo Bluetooth solo disponible en Android")
        return []
    
    try:
        logger.debug("Iniciando escaneo de impresoras Bluetooth...")
        
        BluetoothAdapter = autoclass('android.bluetooth.BluetoothAdapter')
        adapter = BluetoothAdapter.getDefaultAdapter()
        
        if adapter is None:
            # Un equipo sin Bluetooth (algunos POS y TV box, el emulador) no es
            # un error, y esto corre en cada búsqueda de impresoras.
            logger.debug("Este equipo no tiene Bluetooth")
            return []
        
        if not adapter.isEnabled():
            logger.warning("Bluetooth desactivado")
            return []
        
        printers = []
        
        # 1. Obtener dispositivos ya emparejados
        logger.debug("Buscando dispositivos emparejados...")
        bonded_devices = adapter.getBondedDevices()
        
        if bonded_devices:
            for device in bonded_devices.toArray():
                device_name = device.getName() or "Sin nombre"
                mac_address = device.getAddress()
                
                # Filtrar solo impresoras (por nombre común o clase de dispositivo)
                is_printer = False
                
                # Detectar por nombre
                printer_keywords = ['printer', 'print', 'pos', 'receipt', 'ticket', 
                                   'epson', 'star', 'bixolon', 'custom', 'payway']
                if any(keyword in device_name.lower() for keyword in printer_keywords):
                    is_printer = True
                
                # Detectar por clase de dispositivo (0x0680 = Impresora)
                try:
                    device_class = device.getBluetoothClass().getDeviceClass()
                    if device_class == 0x0680:  # Clase: Impresora
                        is_printer = True
                except:
                    pass
                
                if is_printer:
                    printer_info = {
                        'name': device_name,
                        'mac_address': mac_address,
                        'bonded': True,
                        'type': 'Bluetooth',
                        'connection': 'Bluetooth'
                    }
                    printers.append(printer_info)
                    logger.debug(f"Impresora encontrada: {device_name} ({mac_address})")
        
        # No se descubren equipos nuevos: nadie leía el resultado (no hay
        # receptor de ACTION_FOUND), así que eran `timeout` segundos de espera
        # para nada, y es lo único que exigía el permiso de ubicación en
        # Android 7 a 11. La impresora se empareja desde los ajustes de
        # Bluetooth del equipo y acá aparece como emparejada.

        logger.debug(f"Escaneo completo: {len(printers)} impresoras encontradas")
        return printers
        
    except Exception as e:
        logger.error(f"Error escaneando Bluetooth: {e}", exc_info=True)
        return []


def pair_bluetooth_device(mac_address):
    """
    Empareja un dispositivo Bluetooth.
    
    Args:
        mac_address (str): Dirección MAC del dispositivo
        
    Returns:
        bool: True si se emparejó correctamente
    """
    if not ANDROID:
        logger.error("Emparejamiento Bluetooth solo disponible en Android")
        return False
    
    try:
        logger.debug(f"Intentando emparejar dispositivo: {mac_address}")
        
        BluetoothAdapter = autoclass('android.bluetooth.BluetoothAdapter')
        adapter = BluetoothAdapter.getDefaultAdapter()
        
        if adapter is None or not adapter.isEnabled():
            raise RuntimeError("Bluetooth no disponible")
        
        device = adapter.getRemoteDevice(mac_address)
        
        # Crear bond (emparejar)
        result = device.createBond()
        
        if result:
            logger.debug(f"✓ Emparejamiento iniciado para {mac_address}")
            return True
        else:
            logger.warning(f"No se pudo iniciar emparejamiento para {mac_address}")
            return False
            
    except Exception as e:
        logger.error(f"Error emparejando dispositivo: {e}", exc_info=True)
        return False


def get_paired_printers():
    """
    Obtiene lista de impresoras Bluetooth ya emparejadas.
    
    Returns:
        list: Lista de impresoras emparejadas
    """
    return [p for p in scan_bluetooth_printers(timeout=0) if p.get('bonded', False)]


# Exportar clases principales
__all__ = [
    'BluetoothPrinter',
    'BluetoothConnection',
    'ErrorBluetooth',
    'scan_bluetooth_printers',
    'pair_bluetooth_device',
    'get_paired_printers'
]
