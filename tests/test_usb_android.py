# coding=utf-8
"""
Impresión por USB en Android (common/usb_android_printer.py).

Hasta la 3.7.3 una impresora enchufada por USB a una tablet se detectaba y se
le informaba al servidor, pero no había cómo imprimirle: el driver `Usb` de
python-escpos necesita libusb, que el APK no trae, y Android no deja abrir un
dispositivo USB sin pedirle permiso al usuario.

No hay USB en la máquina de tests: el USB de Android (`_sistema_usb`) se
reemplaza por uno de mentira cuyos dispositivos, interfaces y conexiones tienen
los mismos métodos que los de Android.
"""

import logging

import pytest
from escpos.escpos import Escpos

from fiscalberry.common import ComandosHandler as CH
from fiscalberry.common import printer_health as ph
from fiscalberry.common import usb_android_printer as ua

# android.hardware.usb.UsbConstants
CLASE_HID, CLASE_IMPRESORA, CLASE_DEL_FABRICANTE = 3, 7, 255
BULK, INTERRUPCION = 2, 3
SALIDA, ENTRADA = 0, 0x80

VENDEDOR, PRODUCTO = 0x0FE6, 0x811E


class Extremo:
    def __init__(self, direccion, tipo=BULK):
        self.direccion = direccion
        self.tipo = tipo

    def getAddress(self):
        return self.direccion

    def getType(self):
        return self.tipo

    def getDirection(self):
        return self.direccion & 0x80


class Interfaz:
    def __init__(self, clase, extremos):
        self.clase = clase
        self.extremos = extremos

    def getInterfaceClass(self):
        return self.clase

    def getEndpointCount(self):
        return len(self.extremos)

    def getEndpoint(self, i):
        return self.extremos[i]


class Dispositivo:
    def __init__(self, vendedor=VENDEDOR, producto=PRODUCTO, interfaces=None,
                 nombre="/dev/bus/usb/001/002"):
        self.vendedor = vendedor
        self.producto = producto
        self.nombre = nombre
        self.interfaces = interfaces if interfaces is not None else [
            Interfaz(CLASE_IMPRESORA, [Extremo(0x82), Extremo(0x01)])]

    def getVendorId(self):
        return self.vendedor

    def getProductId(self):
        return self.producto

    def getDeviceName(self):
        return self.nombre

    def getInterfaceCount(self):
        return len(self.interfaces)

    def getInterface(self, i):
        return self.interfaces[i]


class Conexion:
    """Hace de UsbDeviceConnection: anota lo que se le manda."""

    def __init__(self, reclama=True, por_envio=None):
        self.reclama = reclama
        # Cuántos bytes acepta cada bulkTransfer (None: todos).
        self.por_envio = por_envio
        self.reclamada = None
        self.envios = []        # (extremo, bytes aceptados, plazo en ms)
        self.soltada = False
        self.cerrada = False

    def claimInterface(self, interfaz, forzar):
        self.reclamada = (interfaz, forzar)
        return self.reclama

    def bulkTransfer(self, extremo, datos, largo, plazo_ms):
        assert isinstance(datos, bytes) and largo == len(datos)
        if self.por_envio is not None and self.por_envio < 0:
            return self.por_envio
        aceptados = largo if self.por_envio is None else min(largo, self.por_envio)
        self.envios.append((extremo, datos[:aceptados], plazo_ms))
        return aceptados

    def releaseInterface(self, interfaz):
        self.soltada = True
        return True

    def close(self):
        self.cerrada = True

    @property
    def enviado(self):
        return b"".join(datos for _, datos, _ in self.envios)


class UsbFalso:
    """Hace del USB de Android."""

    def __init__(self, dispositivos=None, con_permiso=True, conexion=None):
        self.lista = dispositivos if dispositivos is not None else [Dispositivo()]
        self.con_permiso = con_permiso
        self.conexion = conexion if conexion is not None else Conexion()
        self.pedidos = []
        self.abiertos = []

    def dispositivos(self):
        return list(self.lista)

    def tiene_permiso(self, dispositivo):
        return self.con_permiso

    def pedir_permiso(self, dispositivo):
        self.pedidos.append(dispositivo)

    def abrir(self, dispositivo):
        self.abiertos.append(dispositivo)
        return self.conexion


@pytest.fixture
def usb(monkeypatch):
    falso = UsbFalso()
    monkeypatch.setattr(ua, "_sistema_usb", lambda: falso)
    monkeypatch.setattr(ua, "_ya_pedidos", set())
    monkeypatch.setattr(ua, "_ultimo_informe", [None])
    return falso


def _impresora(**opciones):
    return ua.UsbAndroidPrinter(idVendor=VENDEDOR, idProduct=PRODUCTO, **opciones)


# --- mandar el ticket -----------------------------------------------------------------

def test_es_un_driver_mas_de_python_escpos():
    assert issubclass(ua.UsbAndroidPrinter, Escpos)


def test_el_ticket_sale_por_la_salida_de_la_interfaz_de_impresora(usb):
    lector, impresora_out = Extremo(0x81, INTERRUPCION), Extremo(0x01)
    de_impresora = Interfaz(CLASE_IMPRESORA, [Extremo(0x82), impresora_out])
    usb.lista = [
        Dispositivo(0x046D, 0xC077, [Interfaz(CLASE_HID, [lector])]),     # un mouse
        Dispositivo(interfaces=[Interfaz(CLASE_HID, [lector]), de_impresora]),
    ]
    p = _impresora()

    p._raw(b"\x1b@HOLA\n")

    assert usb.abiertos == [usb.lista[1]]
    assert usb.conexion.reclamada == (de_impresora, True)
    assert [extremo for extremo, _, _ in usb.conexion.envios] == [impresora_out]
    assert usb.conexion.enviado == b"\x1b@HOLA\n"


def test_una_impresora_que_no_dice_ser_impresora_igual_sirve_si_tiene_salida(usb):
    """Hay térmicas que se anuncian con la clase del fabricante."""
    salida = Extremo(0x02)
    usb.lista = [Dispositivo(interfaces=[Interfaz(CLASE_DEL_FABRICANTE, [Extremo(0x81), salida])])]

    _impresora()._raw(b"HOLA")

    assert [extremo for extremo, _, _ in usb.conexion.envios] == [salida]


def test_con_out_ep_se_usa_esa_salida(usb):
    primera, pedida = Extremo(0x01), Extremo(0x03)
    usb.lista = [Dispositivo(interfaces=[Interfaz(CLASE_IMPRESORA, [primera, pedida])])]

    _impresora(out_ep=0x03)._raw(b"HOLA")

    assert [extremo for extremo, _, _ in usb.conexion.envios] == [pedida]


def test_un_ticket_largo_va_por_tandas_y_llega_entero(usb):
    ticket = bytes(range(256)) * 60     # 15 360 bytes

    _impresora(timeout=7)._raw(ticket)

    assert usb.conexion.enviado == ticket
    assert all(len(datos) <= ua.TANDA for _, datos, _ in usb.conexion.envios)
    assert len(usb.conexion.envios) > 1
    # Cada tanda tiene su plazo, en milisegundos.
    assert {plazo for _, _, plazo in usb.conexion.envios} == {7000}


def test_si_la_impresora_acepta_de_a_poco_se_le_manda_el_resto(usb):
    usb.conexion.por_envio = 3

    _impresora()._raw(b"0123456789")

    assert usb.conexion.enviado == b"0123456789"


def test_la_conexion_se_reusa_dentro_del_ticket_y_se_cierra_al_final(usb):
    p = _impresora()

    p._raw(b"UNO")
    p._raw(b"DOS")
    assert len(usb.abiertos) == 1

    p.close()
    assert usb.conexion.soltada and usb.conexion.cerrada
    p.close()   # cerrarla de más no es un error


# --- lo que puede fallar ----------------------------------------------------------------

def test_si_la_impresora_no_recibe_el_envio_falla_como_un_error_de_impresora(usb):
    usb.conexion.por_envio = -1

    with pytest.raises(ua.ErrorUsb) as error:
        _impresora(timeout=7)._raw(b"HOLA")

    assert isinstance(error.value, OSError)     # el spooler lo reintenta
    assert "7 s" in str(error.value)
    assert usb.conexion.cerrada, "una conexión rota no se reusa"


def test_una_impresora_que_no_avanza_no_deja_el_envio_girando(usb):
    usb.conexion.por_envio = 0

    with pytest.raises(ua.ErrorUsb):
        _impresora()._raw(b"HOLA")


def test_sin_la_impresora_enchufada_el_aviso_es_que_no_responde(usb):
    usb.lista = [Dispositivo(0x046D, 0xC077, [Interfaz(CLASE_HID, [Extremo(0x81, INTERRUPCION)])])]

    with pytest.raises(ph.PrinterProblem) as error:
        _impresora()._raw(b"HOLA")

    assert error.value.tipo == ph.NO_RESPONDE
    assert "0fe6:811e" in str(error.value)
    assert usb.abiertos == []


def test_sin_permiso_se_lo_pide_a_android_y_avisa_que_falta(usb):
    usb.con_permiso = False

    with pytest.raises(ph.PrinterProblem) as error:
        _impresora()._raw(b"HOLA")

    assert error.value.tipo == ph.SIN_PERMISO_USB
    assert usb.pedidos == usb.lista, "sin el cartel de Android nadie lo puede aceptar"
    assert usb.abiertos == []


def test_el_aviso_de_permiso_dice_que_hacer():
    _origen, mensaje = ph.MENSAJES[ph.SIN_PERMISO_USB]

    assert "permiso" in mensaje and "USB" in mensaje
    assert "Aceptar" in mensaje or "aceptá" in mensaje


@pytest.mark.parametrize("como", ["no_abre", "no_reclama", "sin_salida"])
def test_si_no_se_puede_usar_el_dispositivo_falla_sin_mandar_nada(usb, como):
    if como == "no_abre":
        usb.abrir = lambda dispositivo: None
    elif como == "no_reclama":
        usb.conexion.reclama = False
    else:
        usb.lista = [Dispositivo(interfaces=[Interfaz(CLASE_IMPRESORA, [Extremo(0x82)])])]

    with pytest.raises(ua.ErrorUsb):
        _impresora()._raw(b"HOLA")

    assert usb.conexion.envios == []


# --- pedir el permiso al abrir la app ---------------------------------------------------

def test_al_abrir_la_app_se_pide_el_permiso_de_las_impresoras_que_no_lo_tienen(usb):
    mouse = Dispositivo(0x046D, 0xC077, [Interfaz(CLASE_HID, [Extremo(0x81, INTERRUPCION)])])
    impresora = Dispositivo()
    usb.lista = [mouse, impresora]
    usb.con_permiso = False

    assert ua.pedir_permisos_pendientes() == 1

    assert usb.pedidos == [impresora], "solo impresoras: no es asunto de la app el mouse"


def test_el_permiso_no_se_pide_dos_veces_al_mismo_dispositivo_ni_al_que_ya_lo_tiene(usb):
    usb.con_permiso = False
    assert ua.pedir_permisos_pendientes() == 1
    assert ua.pedir_permisos_pendientes() == 0      # ya se pidió: no se insiste
    usb.con_permiso = True
    usb.lista.append(Dispositivo(nombre="/dev/bus/usb/001/003"))
    assert ua.pedir_permisos_pendientes() == 0

    assert len(usb.pedidos) == 1


def test_pedir_los_permisos_nunca_lanza(monkeypatch):
    def roto():
        raise RuntimeError("jnius roto")

    monkeypatch.setattr(ua, "_sistema_usb", roto)

    assert ua.pedir_permisos_pendientes() == 0


def test_las_impresoras_conectadas_se_listan_con_los_numeros_que_pide_el_servidor(usb, caplog):
    usb.con_permiso = False

    with caplog.at_level(logging.INFO):
        assert ua.impresoras_conectadas() == [
            {"idVendor": "0fe6", "idProduct": "811e", "permiso": False,
             "dispositivo": "/dev/bus/usb/001/002"}]

    # En "Ver Logs", que es donde se mira qué cargar en el servidor.
    assert "idVendor 0fe6" in caplog.text and "idProduct 811e" in caplog.text


# --- el driver "USB" del servidor -------------------------------------------------------

def test_en_android_el_driver_usb_es_el_de_android(usb, monkeypatch):
    monkeypatch.setattr(ua.UsbAndroidPrinter, "is_usable", staticmethod(lambda: True))

    driver, nombre, _opciones, _columnas = CH.build_driver(
        {"driver": "USB", "idVendor": "0fe6", "idProduct": "811e"})

    assert isinstance(driver, ua.UsbAndroidPrinter)
    assert nombre == "Usb"
    driver._raw(b"HOLA")
    assert usb.conexion.enviado == b"HOLA"


def test_fuera_de_android_el_driver_usb_sigue_siendo_el_de_python_escpos(monkeypatch):
    from escpos import printer

    creados = []

    class UsbDePrueba:
        def __init__(self, **opciones):
            creados.append(opciones)

    monkeypatch.setattr(printer, "Usb", UsbDePrueba)

    driver, nombre, _opciones, _columnas = CH.build_driver(
        {"driver": "USB", "idVendor": "0fe6", "idProduct": "811e"})

    assert isinstance(driver, UsbDePrueba) and nombre == "Usb"
    assert creados == [{"idVendor": 0x0FE6, "idProduct": 0x811E}]


def test_las_impresoras_conectadas_no_se_repiten_en_el_log_si_nada_cambio(usb, caplog):
    """La pantalla las revisa cada vez que vuelve al frente."""
    with caplog.at_level(logging.INFO):
        ua.impresoras_conectadas()
        ua.impresoras_conectadas()
        usb.con_permiso = False     # cambió: se vuelve a decir
        ua.impresoras_conectadas()

    lineas = [r.getMessage() for r in caplog.records if "Impresora USB conectada" in r.getMessage()]
    assert len(lineas) == 2
    assert "falta" in lineas[1]


def test_los_otros_dispositivos_usb_tambien_quedan_en_el_log_con_sus_numeros(usb, caplog):
    """Una térmica que no se anuncia como impresora se carga igual en el
    servidor, por sus números: hay que poder verlos."""
    usb.lista = [Dispositivo(0x1A86, 0x7523, [Interfaz(CLASE_DEL_FABRICANTE, [Extremo(0x02)])])]

    with caplog.at_level(logging.INFO):
        assert ua.impresoras_conectadas() == []

    assert "Otro dispositivo USB conectado: idVendor 1a86, idProduct 7523" in caplog.text
    assert "255" in caplog.text     # la clase de su interfaz


def test_sin_nada_enchufado_el_log_lo_dice(usb, caplog):
    usb.lista = []

    with caplog.at_level(logging.INFO):
        assert ua.impresoras_conectadas() == []

    assert "No hay dispositivos USB conectados" in caplog.text


# --- el registro, que es con lo que se diagnostica en un equipo de verdad ----------------

def _lineas(caplog):
    return "\n".join(r.getMessage() for r in caplog.records if r.levelno >= logging.INFO)


def test_cada_paso_de_una_impresion_queda_en_el_log(usb, caplog):
    """Sin el aparato a mano, lo único que se tiene de una prueba es el log:
    en el archivo entra de INFO para arriba."""
    with caplog.at_level(logging.INFO):
        p = _impresora(timeout=7)
        p._raw(b"HOLA MUNDO")
        p.close()

    log = _lineas(caplog)
    assert "USB 0fe6:811e" in log
    assert "/dev/bus/usb/001/002" in log                # dónde la encontró
    assert "permiso de Android: sí" in log
    assert "salida 0x01" in log and "clase 7" in log     # por dónde manda
    assert "interfaz reclamada" in log
    assert "10 bytes" in log and "1 envío" in log         # qué mandó
    assert "cerrada" in log


def test_el_envio_que_falla_deja_en_el_log_lo_que_contesto_android(usb, caplog):
    usb.conexion.por_envio = -1

    with caplog.at_level(logging.INFO), pytest.raises(ua.ErrorUsb):
        _impresora()._raw(b"HOLA")

    log = _lineas(caplog)
    assert "bulkTransfer devolvió -1" in log
    assert "0 de 4 bytes" in log


def test_si_no_encuentra_la_impresora_el_log_dice_que_habia_conectado(usb, caplog):
    usb.lista = [Dispositivo(0x1A86, 0x7523, [Interfaz(CLASE_DEL_FABRICANTE, [Extremo(0x02)])])]

    with caplog.at_level(logging.INFO), pytest.raises(ph.PrinterProblem):
        _impresora()._raw(b"HOLA")

    log = _lineas(caplog)
    assert "no está entre los 1 dispositivos USB conectados" in log
    assert "1a86:7523" in log


def test_el_detalle_de_cada_dispositivo_trae_sus_interfaces_y_extremos(usb, caplog):
    with caplog.at_level(logging.INFO):
        ua.impresoras_conectadas()

    log = _lineas(caplog)
    assert "interfaz 0: clase 7" in log
    assert "extremo 0x82 entrada bulk" in log
    assert "extremo 0x01 salida bulk" in log


def test_un_error_al_revisar_el_usb_queda_en_el_log_con_su_traza(monkeypatch, caplog):
    def roto():
        raise RuntimeError("jnius roto")

    monkeypatch.setattr(ua, "_sistema_usb", roto)

    with caplog.at_level(logging.INFO):
        assert ua.pedir_permisos_pendientes() == 0

    registro = [r for r in caplog.records if "jnius roto" in r.getMessage() or r.exc_info]
    assert registro and registro[0].levelno >= logging.WARNING
    assert registro[0].exc_info, "con la traza: es lo que dice dónde falló"


def test_al_imprimir_el_servicio_deja_en_su_log_lo_que_ve_conectado(usb, caplog):
    """La pantalla y el servicio son dos procesos: lo que listó la pantalla al
    abrir puede haber quedado lejos del intento de impresión."""
    with caplog.at_level(logging.INFO):
        p = _impresora()
        p._raw(b"UNO")
        p.close()
        p._raw(b"DOS")

    lineas = [r.getMessage() for r in caplog.records]
    assert sum("Impresora USB conectada" in linea for linea in lineas) == 1, "una vez, no por ticket"
    assert lineas.index(next(l for l in lineas if "Impresora USB conectada" in l)) < \
        lineas.index(next(l for l in lineas if "encontrada en" in l))
