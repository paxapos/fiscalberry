# coding=utf-8
"""
Bluetooth: ningún envío puede quedar colgado para siempre, y el motivo de una
falla tiene que servirle al que está frente al equipo.

- El `timeout` de la impresora se guardaba y no se usaba. Android no le pone
  tiempo límite a un BluetoothSocket: una impresora sin papel que frena la
  transmisión dejaba el envío esperando para siempre, sin error. Ese carril
  del spooler no volvía a imprimir hasta reiniciar, y en pantalla no aparecía
  ningún problema.
- Con el Bluetooth apagado, o sin el permiso que Android 12 exige, el cajero
  leía "La computadora no encuentra la impresora. Llamá a soporte".
- Cada reintento contra una impresora apagada dejaba una traza entera en el log.

No hay Bluetooth en la máquina de tests: se reemplaza el de Android.
"""

import logging
import threading
import time

import pytest
from escpos.exceptions import DeviceNotFoundError

from fiscalberry.common import bluetooth_printer as bt
from fiscalberry.common import printer_health as ph

MAC = "00:11:22:AA:BB:CC"


class ErrorDeJava(Exception):
    """Lo que pyjnius levanta cuando Java tira una excepción."""


class Salida:
    def __init__(self, socket):
        self._socket = socket
        self.envios = []

    def write(self, datos, desde, cantidad):
        self._socket.esperar_si_esta_colgado("write")
        if self._socket.falla_al_enviar:
            raise ErrorDeJava("java.io.IOException: Broken pipe")
        self.envios.append((datos, desde, cantidad))

    def flush(self):
        pass

    def close(self):
        pass


class Socket:
    """BluetoothSocket: una operación colgada se aborta cerrándolo desde otro
    hilo, igual que en Android."""

    def __init__(self):
        self.colgado_en = None
        self.falla_al_conectar = False
        self.falla_al_enviar = False
        self.cerrado = threading.Event()
        self.cerrado_por = None
        self.salida = Salida(self)

    def esperar_si_esta_colgado(self, operacion):
        if self.colgado_en == operacion:
            self.cerrado.wait(timeout=5.0)
            raise ErrorDeJava("java.io.IOException: bt socket closed")

    def connect(self):
        self.esperar_si_esta_colgado("connect")
        if self.falla_al_conectar:
            raise ErrorDeJava("java.io.IOException: read failed, socket might closed or timeout")

    def getOutputStream(self):
        return self.salida

    def getInputStream(self):
        return object()

    def close(self):
        if not self.cerrado.is_set():
            self.cerrado_por = threading.current_thread()
        self.cerrado.set()


class Android:
    def __init__(self):
        self.socket = Socket()
        self.prendido = True
        self.api = 34
        self.permiso = 0  # PackageManager.PERMISSION_GRANTED
        self.permisos_consultados = []
        self.sockets_pedidos = 0

    # BluetoothAdapter
    def isEnabled(self):
        return self.prendido

    def isDiscovering(self):
        return False

    def getRemoteDevice(self, mac):
        return self

    # BluetoothDevice
    def getName(self):
        return "POS-80"

    def createRfcommSocketToServiceRecord(self, uuid):
        self.sockets_pedidos += 1
        return self.socket

    # Context
    def checkSelfPermission(self, permiso):
        self.permisos_consultados.append(permiso)
        return self.permiso


@pytest.fixture
def android(monkeypatch):
    equipo = Android()

    class BluetoothAdapter:
        @staticmethod
        def getDefaultAdapter():
            return equipo

    class UUID:
        @staticmethod
        def fromString(texto):
            return texto

    class Version:
        pass

    def autoclass(nombre):
        Version.SDK_INT = equipo.api
        return {"android.bluetooth.BluetoothAdapter": BluetoothAdapter,
                "java.util.UUID": UUID,
                "android.os.Build$VERSION": Version}[nombre]

    monkeypatch.setattr(bt, "ANDROID", True)
    monkeypatch.setattr(bt, "autoclass", autoclass, raising=False)
    monkeypatch.setattr(bt, "get_android_context", lambda: equipo)
    monkeypatch.setattr(bt, "PLAZO_MINIMO", 0.0)
    return equipo


def _hilos_del_plazo():
    return [h for h in threading.enumerate() if h.name == "bluetooth-plazo"]


def _sin_hilos_del_plazo():
    limite = time.monotonic() + 2.0
    while _hilos_del_plazo() and time.monotonic() < limite:
        time.sleep(0.01)
    return not _hilos_del_plazo()


# ----------------------------------------------------------------- el plazo

def test_un_envio_que_la_impresora_no_recibe_se_corta_al_vencer_el_plazo(android):
    conexion = bt.BluetoothConnection(MAC, timeout=0.2)
    conexion.connect()
    android.socket.colgado_en = "write"

    empezo = time.monotonic()
    with pytest.raises(bt.ErrorBluetooth) as error:
        conexion.write(b"\x1b@ticket")
    tardo = time.monotonic() - empezo

    assert 0.15 < tardo < 2.0
    assert "0.2 s" in str(error.value)
    assert not conexion.connected
    conexion.close()


def test_una_conexion_que_no_termina_se_corta_al_vencer_el_plazo(android):
    android.socket.colgado_en = "connect"
    impresora = bt.BluetoothPrinter(MAC, timeout=0.2)

    empezo = time.monotonic()
    with pytest.raises(DeviceNotFoundError) as error:
        impresora.open()

    assert time.monotonic() - empezo < 2.0
    assert "0.2 s" in str(error.value)
    assert _sin_hilos_del_plazo()


def test_un_corte_de_bluetooth_es_un_error_de_conexion(android):
    """OSError, como el de una impresora de red: así un ticket que no llegó a
    salir se reintenta y uno a medias deja a la impresora con problemas."""
    conexion = bt.BluetoothConnection(MAC)
    conexion.connect()
    android.socket.falla_al_enviar = True

    with pytest.raises(OSError) as error:
        conexion.write(b"hola")

    assert "Broken pipe" in str(error.value)
    conexion.close()


def test_el_que_corta_es_un_hilo_comun_y_termina_con_la_conexion(android):
    conexion = bt.BluetoothConnection(MAC, timeout=0.2)
    conexion.connect()
    android.socket.colgado_en = "write"
    with pytest.raises(bt.ErrorBluetooth):
        conexion.write(b"x")

    # pyjnius solo desengancha de Java a los hilos que corren Thread.run; un
    # threading.Timer lo redefine, y un hilo que termina enganchado mata el
    # proceso entero.
    assert type(android.socket.cerrado_por) is threading.Thread
    assert android.socket.cerrado_por is not threading.current_thread()
    conexion.close()
    assert _sin_hilos_del_plazo()


def test_imprimir_normalmente_no_corta_nada_ni_deja_hilos(android):
    conexion = bt.BluetoothConnection(MAC, timeout=0.3)
    conexion.connect()
    for _ in range(20):
        conexion.write(b"linea\n")
    assert len(_hilos_del_plazo()) == 1, "un solo hilo por conexión, no uno por envío"
    time.sleep(0.4)  # ya pasó el plazo del último envío, que terminó bien

    assert not android.socket.cerrado.is_set()
    conexion.write(b"otra\n")
    conexion.close()
    assert _sin_hilos_del_plazo()


def test_un_timeout_muy_chico_del_config_no_corta_envios_normales(android, monkeypatch):
    """El timeout no se usaba: puede haber configuraciones con cualquier valor."""
    monkeypatch.setattr(bt, "PLAZO_MINIMO", 5.0)

    assert bt.BluetoothConnection(MAC, timeout=0.01).plazo == 5.0
    assert bt.BluetoothConnection(MAC, timeout=30).plazo == 30.0


# ----------------------------------------------------------------- el envío

def test_los_bytes_van_tal_cual_y_en_tandas(android):
    """Una lista de números le costaba a pyjnius una llamada a Java por byte;
    `bytes` se copia de una vez."""
    conexion = bt.BluetoothConnection(MAC)
    conexion.connect()
    imagen = bytes(range(256)) * 40  # 10240 bytes

    conexion.write(imagen)
    conexion.write(bytearray(b"fin"))
    conexion.close()

    envios = android.socket.salida.envios
    assert all(type(datos) is bytes for datos, _, _ in envios)
    assert [(desde, cantidad) for _, desde, cantidad in envios] == [
        (0, 4096), (0, 4096), (0, 2048), (0, 3)]
    assert b"".join(datos for datos, _, _ in envios) == imagen + b"fin"


# ------------------------------------------------------------ el diagnóstico

def test_con_el_bluetooth_apagado_se_avisa_eso_y_no_que_falta_la_impresora(android):
    android.prendido = False

    with pytest.raises(ph.PrinterProblem) as error:
        bt.BluetoothPrinter(MAC).open()

    assert error.value.tipo == ph.BLUETOOTH_APAGADO
    assert "Bluetooth" in error.value.mensaje and "soporte" not in error.value.mensaje
    assert android.sockets_pedidos == 0


def test_sin_el_permiso_de_android_12_se_avisa_que_falta_el_permiso(android):
    android.permiso = -1  # PackageManager.PERMISSION_DENIED

    with pytest.raises(ph.PrinterProblem) as error:
        bt.BluetoothPrinter(MAC).open()

    assert error.value.tipo == ph.SIN_PERMISO_BLUETOOTH
    assert "permiso" in error.value.mensaje
    assert android.permisos_consultados == ["android.permission.BLUETOOTH_CONNECT"]
    assert android.sockets_pedidos == 0


def test_antes_de_android_12_ese_permiso_no_existe_y_no_se_consulta(android):
    android.api = 30
    android.permiso = -1

    impresora = bt.BluetoothPrinter(MAC)
    impresora.open()
    impresora.close()

    assert android.permisos_consultados == []
    assert android.sockets_pedidos == 1


def test_el_problema_llega_a_la_pantalla_con_su_mensaje(android):
    android.prendido = False
    salud = ph.PrinterHealth(publicar=lambda **k: None)

    try:
        bt.BluetoothPrinter(MAC).text("hola\n")
    except Exception as e:
        salud.reportar_falla("cocina", e)

    assert [p["tipo"] for p in salud.problemas()] == [ph.BLUETOOTH_APAGADO]


def test_una_impresora_apagada_sigue_siendo_impresora_no_encontrada(android):
    android.socket.falla_al_conectar = True

    with pytest.raises(DeviceNotFoundError) as error:
        bt.BluetoothPrinter(MAC).open()

    assert MAC in str(error.value)


def test_una_impresora_apagada_no_deja_una_traza_en_cada_reintento(android, caplog):
    """El spooler y la pantalla ya cuentan la falla, una vez."""
    android.socket.falla_al_conectar = True

    with caplog.at_level(logging.DEBUG):
        for _ in range(3):
            with pytest.raises(DeviceNotFoundError):
                bt.BluetoothPrinter(MAC).open()

    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []


def test_volver_a_conectar_la_misma_conexion_tambien_tiene_plazo(android):
    conexion = bt.BluetoothConnection(MAC, timeout=0.2)
    conexion.connect()
    conexion.close()
    conexion.connect()
    android.socket.colgado_en = "write"

    with pytest.raises(bt.ErrorBluetooth):
        conexion.write(b"x")

    conexion.close()
    assert _sin_hilos_del_plazo()
