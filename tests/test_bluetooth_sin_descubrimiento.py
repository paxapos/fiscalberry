# coding=utf-8
"""
Listar impresoras Bluetooth no "descubre" nada.

`scan_bluetooth_printers` listaba las impresoras emparejadas y después
arrancaba un descubrimiento de equipos nuevos, dormía `timeout` segundos y lo
cancelaba... sin leer nunca el resultado (no hay ningún receptor de
ACTION_FOUND). O sea: 5 segundos de espera en cada detección de impresoras
para nada. Y de yapa era lo único que obligaba a pedir el permiso de UBICACIÓN
en Android 7 a 11: el descubrimiento la exige, usar equipos ya emparejados no.

No hay Bluetooth en la máquina de tests: se reemplaza el adaptador de Android.
"""

import time

import pytest

from fiscalberry.common import bluetooth_printer as bt

MAC = "00:11:22:AA:BB:CC"


class Equipo:
    def __init__(self, nombre, mac, clase=0x0680):
        self._nombre, self._mac, self._clase = nombre, mac, clase
        self.socket = Socket()

    def getName(self):
        return self._nombre

    def getAddress(self):
        return self._mac

    def getBluetoothClass(self):
        equipo = self

        class Clase:
            def getDeviceClass(self):
                return equipo._clase

        return Clase()

    def createRfcommSocketToServiceRecord(self, uuid):
        return self.socket


class Socket:
    def __init__(self):
        self.conectado = False

    def connect(self):
        self.conectado = True

    def getOutputStream(self):
        return object()

    def getInputStream(self):
        return object()

    def close(self):
        self.conectado = False


class Emparejados:
    def __init__(self, equipos):
        self._equipos = equipos

    def toArray(self):
        return list(self._equipos)

    def __bool__(self):
        return bool(self._equipos)


class Adaptador:
    def __init__(self):
        self.equipos = [Equipo("POS-80 Printer", MAC),
                        Equipo("Auriculares", "11:22:33:44:55:66", clase=0x0404)]
        self.descubrimientos = 0
        self.sin_permiso_de_escaneo = False

    def isEnabled(self):
        return True

    def getBondedDevices(self):
        return Emparejados(self.equipos)

    def getRemoteDevice(self, mac):
        return next(e for e in self.equipos if e.getAddress() == mac)

    def startDiscovery(self):
        self.descubrimientos += 1
        return True

    def cancelDiscovery(self):
        return True

    def isDiscovering(self):
        if self.sin_permiso_de_escaneo:
            raise Exception("java.lang.SecurityException: Need android.permission."
                            "BLUETOOTH_SCAN permission")
        return False


@pytest.fixture
def android(monkeypatch):
    """Como si hubiera Bluetooth de Android: devuelve el adaptador falso."""
    adaptador = Adaptador()
    esperas = []

    class BluetoothAdapter:
        @staticmethod
        def getDefaultAdapter():
            return adaptador

    class UUID:
        @staticmethod
        def fromString(texto):
            return texto

    def autoclass(nombre):
        return {"android.bluetooth.BluetoothAdapter": BluetoothAdapter,
                "java.util.UUID": UUID}.get(nombre, object)

    monkeypatch.setattr(bt, "ANDROID", True)
    monkeypatch.setattr(bt, "autoclass", autoclass, raising=False)
    monkeypatch.setattr(time, "sleep", esperas.append)
    adaptador.esperas = esperas
    return adaptador


def test_listar_impresoras_devuelve_las_emparejadas(android):
    impresoras = bt.scan_bluetooth_printers(timeout=5)

    assert [(i["name"], i["mac_address"], i["bonded"]) for i in impresoras] == [
        ("POS-80 Printer", MAC, True)]


def test_listar_impresoras_no_arranca_un_descubrimiento(android):
    """Nadie lee lo que encuentra; solo servía para exigir el permiso de ubicación."""
    bt.scan_bluetooth_printers(timeout=5)

    assert android.descubrimientos == 0


def test_listar_impresoras_no_se_queda_esperando(android):
    """Eran `timeout` segundos (5 en la detección de impresoras) sin hacer nada."""
    bt.scan_bluetooth_printers(timeout=5)

    assert android.esperas == []


def test_las_emparejadas_son_las_mismas_que_las_listadas(android):
    assert bt.get_paired_printers() == bt.scan_bluetooth_printers()


def test_se_conecta_aunque_no_se_pueda_consultar_el_descubrimiento(android):
    """Desde Android 12, preguntar si hay un descubrimiento en curso exige el
    permiso de escaneo. Cancelarlo es solo una mejora de velocidad: que falte no
    puede impedir imprimir en una impresora ya emparejada."""
    android.sin_permiso_de_escaneo = True
    conexion = bt.BluetoothConnection(MAC)

    assert conexion.connect() is True
    assert android.equipos[0].socket.conectado


def test_en_un_equipo_sin_bluetooth_listar_no_es_un_error(monkeypatch):
    """Visto en el emulador de Android 7, que no tiene Bluetooth (como algunos
    POS y TV box): cada búsqueda de impresoras dejaba en el log un error con la
    traza entera, y se busca en cada reintento de conexión con el servidor."""
    class BluetoothAdapter:
        @staticmethod
        def getDefaultAdapter():
            return None

    errores = []
    monkeypatch.setattr(bt, "ANDROID", True)
    monkeypatch.setattr(bt, "autoclass", lambda nombre: BluetoothAdapter, raising=False)
    monkeypatch.setattr(bt.logger, "error", lambda *args, **kwargs: errores.append(args))

    assert bt.scan_bluetooth_printers() == []
    assert errores == []


def test_sin_el_permiso_se_puede_saber_que_no_se_reviso(android, monkeypatch):
    """Sin esto, "Buscar impresoras" decía que no había ninguna emparejada."""
    from fiscalberry.common import printer_detector

    def sin_permiso():
        raise Exception("java.lang.SecurityException: Need android.permission.BLUETOOTH_CONNECT")
    android.getBondedDevices = sin_permiso
    monkeypatch.setattr(printer_detector, "ANDROID", True)
    monkeypatch.setattr(printer_detector, "get_android_usb_printers", lambda: [])

    assert printer_detector.listar_impresoras() == []       # al vincular la PC, como siempre
    fallas = []
    assert printer_detector.listar_impresoras(fallas) == []
    falla, = fallas
    assert "Dispositivos cercanos" in falla and "buscá de nuevo" in falla
