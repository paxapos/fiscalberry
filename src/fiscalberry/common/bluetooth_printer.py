#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Driver Bluetooth para impresoras ESC/POS en Android
Compatible con impresoras SmartPOS Payway y similares
"""

import os
from threading import Lock

from escpos.escpos import Escpos
from escpos.exceptions import DeviceNotFoundError

from fiscalberry.common.fiscalberry_logger import getLogger

logger = getLogger("BluetoothPrinter")

# Detectar si estamos en Android
ANDROID = False
try:
    from jnius import autoclass, cast
    ANDROID = True
    logger.debug("Módulo Bluetooth Android disponible")
except ImportError:
    logger.warning("jnius no disponible - Bluetooth solo funciona en Android")


class BluetoothConnection:
    """
    Conexión Bluetooth a impresora ESC/POS usando Android BluetoothSocket.
    """
    
    def __init__(self, mac_address, timeout=10):
        """
        Inicializa conexión Bluetooth.
        
        Args:
            mac_address (str): Dirección MAC de la impresora (ej: "00:11:22:AA:BB:CC")
            timeout (int): Timeout de conexión en segundos
        """
        if not ANDROID:
            raise RuntimeError("Bluetooth solo está disponible en Android")
        
        self.mac_address = mac_address.upper().replace("-", ":")
        self.timeout = timeout
        self.socket = None
        self.output_stream = None
        self.input_stream = None
        self._lock = Lock()
        self.connected = False
        
        logger.debug(f"BluetoothConnection inicializada para MAC: {self.mac_address}")
    
    def connect(self):
        """
        Establece conexión Bluetooth con la impresora.
        
        Returns:
            bool: True si la conexión fue exitosa
        """
        try:
            logger.debug(f"Conectando a impresora Bluetooth: {self.mac_address}")
            
            # Obtener adaptador Bluetooth
            BluetoothAdapter = autoclass('android.bluetooth.BluetoothAdapter')
            BluetoothDevice = autoclass('android.bluetooth.BluetoothDevice')
            BluetoothSocket = autoclass('android.bluetooth.BluetoothSocket')
            UUID = autoclass('java.util.UUID')
            
            adapter = BluetoothAdapter.getDefaultAdapter()
            
            if adapter is None:
                raise RuntimeError("No hay adaptador Bluetooth en este dispositivo")
            
            if not adapter.isEnabled():
                logger.error("Bluetooth está desactivado")
                raise RuntimeError("Por favor activa el Bluetooth")
            
            # Obtener dispositivo por MAC
            device = adapter.getRemoteDevice(self.mac_address)
            
            if device is None:
                raise RuntimeError(f"No se pudo obtener dispositivo Bluetooth: {self.mac_address}")
            
            logger.debug(f"Dispositivo encontrado: {device.getName() or 'Sin nombre'}")
            
            # UUID estándar para Serial Port Profile (SPP)
            # Este es el UUID que usan la mayoría de impresoras Bluetooth
            spp_uuid = UUID.fromString("00001101-0000-1000-8000-00805F9B34FB")
            
            # Crear socket Bluetooth
            logger.debug("Creando BluetoothSocket...")
            
            # Intentar primero con secure socket
            try:
                self.socket = device.createRfcommSocketToServiceRecord(spp_uuid)
            except Exception as e:
                logger.warning(f"No se pudo crear socket seguro, intentando insecure: {e}")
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
            
            # Conectar socket
            logger.debug("Conectando socket Bluetooth...")
            self.socket.connect()
            
            # Obtener streams de entrada/salida
            self.output_stream = self.socket.getOutputStream()
            self.input_stream = self.socket.getInputStream()
            
            self.connected = True
            logger.debug(f"✓ Conectado exitosamente a {self.mac_address}")
            
            return True
            
        except Exception as e:
            logger.error(f"Error conectando Bluetooth: {e}", exc_info=True)
            self.close()
            raise RuntimeError(f"No se pudo conectar a la impresora Bluetooth: {e}")
    
    def write(self, data):
        """
        Escribe datos a la impresora Bluetooth.
        
        Args:
            data (bytes): Datos a enviar
        """
        if not self.connected or self.output_stream is None:
            raise RuntimeError("No hay conexión Bluetooth activa")
        
        with self._lock:
            try:
                if isinstance(data, str):
                    data = data.encode('utf-8')
                
                # Convertir bytes Python a array Java
                jbytes = []
                for byte in data:
                    # Convertir a signed byte para Java (-128 a 127)
                    jbytes.append(byte if byte < 128 else byte - 256)
                
                # Escribir al stream
                self.output_stream.write(jbytes)
                self.output_stream.flush()
                
                logger.debug(f"Enviados {len(data)} bytes vía Bluetooth")
                
            except Exception as e:
                logger.error(f"Error escribiendo a Bluetooth: {e}", exc_info=True)
                self.connected = False
                raise RuntimeError(f"Error enviando datos: {e}")
    
    def read(self, size=1):
        """
        Lee datos de la impresora (si soporta respuestas).
        
        Args:
            size (int): Cantidad de bytes a leer
            
        Returns:
            bytes: Datos leídos
        """
        if not self.connected or self.input_stream is None:
            raise RuntimeError("No hay conexión Bluetooth activa")
        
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
            logger.error(f"Error leyendo de Bluetooth: {e}")
            return b''
    
    def close(self):
        """Cierra la conexión Bluetooth."""
        logger.debug(f"Cerrando conexión Bluetooth: {self.mac_address}")
        
        try:
            if self.output_stream:
                self.output_stream.close()
        except:
            pass
        
        try:
            if self.input_stream:
                self.input_stream.close()
        except:
            pass
        
        try:
            if self.socket:
                self.socket.close()
        except:
            pass
        
        self.connected = False
        self.socket = None
        self.output_stream = None
        self.input_stream = None
        
        logger.debug("Conexión Bluetooth cerrada")
    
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
            timeout (int | float): Timeout de conexión, en segundos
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

        Si no se puede (apagada, fuera de alcance, Bluetooth desactivado) lanza
        DeviceNotFoundError, el mismo error que una impresora de red caída: así
        el spooler reintenta y la pantalla lo informa igual que el resto.
        """
        if self._device:
            self.close()

        try:
            conexion = BluetoothConnection(self.mac_address, self.timeout)
            conexion.connect()
        except Exception as e:
            self._device = None
            if raise_not_found:
                raise DeviceNotFoundError(
                    f"Could not open Bluetooth printer {self.mac_address}:\n{e}")
            logger.error(f"Impresora Bluetooth {self.mac_address} no encontrada: {e}")
            return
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

def scan_bluetooth_printers(timeout=10, lanzar=False):
    """
    Lista las impresoras Bluetooth ya emparejadas con el equipo.
    
    Args:
        timeout (int): Sin efecto; queda por compatibilidad con quien lo pasa.
        lanzar (bool): Si no se pudieron leer, lanza en vez de devolver [].
        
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
        if lanzar:
            raise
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
    'scan_bluetooth_printers',
    'pair_bluetooth_device',
    'get_paired_printers'
]
