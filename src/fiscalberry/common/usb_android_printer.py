# coding=utf-8
"""
Impresora ESC/POS enchufada por USB a un equipo con Android.

El driver `Usb` de python-escpos habla con el USB por libusb, que el APK no
trae y que en Android, además, no puede abrir un dispositivo por su cuenta: hay
que pedírselo al sistema (UsbManager), y el sistema le pregunta al usuario.

Acá se usa la API de Android: se busca el dispositivo por idVendor e idProduct,
se le pide el permiso si falta, se abre, se reclama la interfaz de impresora y
el ticket se manda por su salida (bulk OUT), por tandas.

El permiso es del dispositivo enchufado: Android lo olvida cuando se lo
desenchufa o se reinicia el equipo, y hay que volver a aceptar el cartel. Lo
pide la app al abrir (`pedir_permisos_pendientes`) y también el intento de
impresión que se encuentra sin él.

En el servidor la impresora se carga con el driver «USB», idVendor e idProduct:
los números salen en el log al abrir la app (`impresoras_conectadas`).

Todo queda en el log, de INFO para arriba (que es lo que entra al archivo): qué
dispositivos ve Android, con sus interfaces y extremos, por dónde se manda cada
ticket y qué contestó cada envío. Sin el aparato a mano, de una prueba en un
local lo único que vuelve es ese archivo.
"""

import glob
import os
import time

from escpos.escpos import Escpos

from fiscalberry.common.fiscalberry_logger import getLogger
from fiscalberry.common.printer_health import NO_RESPONDE, SIN_PERMISO_USB, PrinterProblem

logger = getLogger("UsbAndroid")

ANDROID = False
try:
    from jnius import autoclass, cast
    ANDROID = True
except ImportError:
    pass

# android.hardware.usb.UsbConstants
_CLASE_IMPRESORA = 7        # USB_CLASS_PRINTER
_TIPO_BULK = 2              # USB_ENDPOINT_XFER_BULK
_HACIA_EL_DISPOSITIVO = 0   # USB_DIR_OUT
_TIPOS = {0: "control", 1: "isócrono", 2: "bulk", 3: "interrupción"}

# Bytes por envío. Android no garantiza más de 16 KB por bulkTransfer, y cada
# envío tiene su plazo: con el ticket entero de una vez, un logo en una
# impresora lenta lo vencería estando todo bien.
TANDA = 4096

# El `timeout` de la impresora llega del servidor: menos que esto cortaría
# envíos normales.
PLAZO_MINIMO = 5.0

# Lo que identifica el pedido de permiso. Nadie espera la respuesta: en cada
# intento se vuelve a mirar si el permiso está.
_ACCION_DE_PERMISO = "com.paxapos.fiscalberry.USB_PERMISSION"
_FLAG_IMMUTABLE = 0x04000000    # PendingIntent.FLAG_IMMUTABLE (Android 6+)

# Archivos por los que algunos equipos dejan escribirle a una impresora sin
# pasar por el USB de Android. No se usan: se listan en el log, para saber qué
# otro camino hay si por USB no sale.
_ARCHIVOS_DE_IMPRESORA = ("/dev/usb/lp*", "/dev/ttyUSB*", "/dev/ttyACM*", "/dev/ttyS*")

# Dispositivos a los que ya se les pidió el permiso desde que arrancó el
# proceso: el cartel no se repite si el usuario dijo que no.
_ya_pedidos = set()

# Lo último que se dejó en el log sobre los dispositivos conectados: la
# pantalla los revisa cada vez que vuelve al frente, y repetirlo sería ruido.
_ultimo_informe = [None]


class ErrorUsb(OSError):
    """El dispositivo no se pudo abrir, o el envío se cortó o no avanzó."""


class _UsbDeAndroid:
    """El USB del sistema (UsbManager). Lo único que toca Java."""

    def __init__(self):
        from fiscalberry.common.android_context import get_android_context

        self._contexto = get_android_context()
        if self._contexto is None:
            raise ErrorUsb("no hay contexto de Android para usar el USB")
        self._usb = cast("android.hardware.usb.UsbManager",
                         self._contexto.getSystemService("usb"))    # Context.USB_SERVICE

    def dispositivos(self):
        # Igual que la detección de printer_detector.py, que ya anda en los
        # equipos: por nombre, y el dispositivo sale del mapa.
        conectados = self._usb.getDeviceList()
        return [conectados.get(nombre) for nombre in conectados.keySet().toArray()]

    def tiene_permiso(self, dispositivo):
        return bool(self._usb.hasPermission(dispositivo))

    def pedir_permiso(self, dispositivo):
        Intent = autoclass("android.content.Intent")
        PendingIntent = autoclass("android.app.PendingIntent")
        intent = Intent(_ACCION_DE_PERMISO)
        # Explícito: Android 14 no acepta uno implícito para esto.
        intent.setPackage(self._contexto.getPackageName())
        self._usb.requestPermission(
            dispositivo, PendingIntent.getBroadcast(self._contexto, 0, intent, _FLAG_IMMUTABLE))

    def abrir(self, dispositivo):
        return self._usb.openDevice(dispositivo)

    def entorno(self):
        """Lo que hay que saber del equipo para leer el resto del log."""
        api = autoclass("android.os.Build$VERSION").SDK_INT
        modelo = "%s %s" % (autoclass("android.os.Build").MANUFACTURER,
                            autoclass("android.os.Build").MODEL)
        anfitrion = self._contexto.getPackageManager().hasSystemFeature(
            "android.hardware.usb.host")
        return ("Android API %s, %s, puede ser anfitrión USB: %s, proceso de %s"
                % (api, modelo, "sí" if anfitrion else "NO",
                   type(self._contexto).__name__))


def _sistema_usb():
    if not ANDROID:
        raise ErrorUsb("la impresión por USB de este driver es la de Android")
    return _UsbDeAndroid()


def _dato(objeto, metodo, si_falla="?"):
    """Lo que contesta `objeto.metodo()`, o `si_falla`: para armar el log no
    puede fallar nada (hay datos que Android no da sin el permiso)."""
    try:
        valor = getattr(objeto, metodo)()
        return si_falla if valor is None else valor
    except Exception:
        return si_falla


def _extremos(interfaz):
    return [interfaz.getEndpoint(i) for i in range(interfaz.getEndpointCount())]


def _es_salida(extremo):
    return (extremo.getType() == _TIPO_BULK
            and extremo.getDirection() == _HACIA_EL_DISPOSITIVO)


def _interfaces(dispositivo):
    return [dispositivo.getInterface(i) for i in range(dispositivo.getInterfaceCount())]


def _es_impresora(dispositivo):
    return any(interfaz.getInterfaceClass() == _CLASE_IMPRESORA
               for interfaz in _interfaces(dispositivo))


def _numeros(dispositivo):
    return "%04x:%04x" % (dispositivo.getVendorId(), dispositivo.getProductId())


def _describir_extremo(extremo):
    return "extremo 0x%02x %s %s (paquete de %s bytes)" % (
        extremo.getAddress(),
        "salida" if extremo.getDirection() == _HACIA_EL_DISPOSITIVO else "entrada",
        _TIPOS.get(extremo.getType(), "tipo %s" % extremo.getType()),
        _dato(extremo, "getMaxPacketSize"))


def _describir_interfaz(posicion, interfaz):
    return "interfaz %s: clase %s, subclase %s, protocolo %s" % (
        _dato(interfaz, "getId", posicion), interfaz.getInterfaceClass(),
        _dato(interfaz, "getInterfaceSubclass"), _dato(interfaz, "getInterfaceProtocol"))


def describir(dispositivo):
    """El dispositivo entero, en renglones para el log."""
    renglones = ["    %s: fabricante «%s», producto «%s», clase %s, subclase %s, protocolo %s" % (
        _dato(dispositivo, "getDeviceName"), _dato(dispositivo, "getManufacturerName"),
        _dato(dispositivo, "getProductName"), _dato(dispositivo, "getDeviceClass"),
        _dato(dispositivo, "getDeviceSubclass"), _dato(dispositivo, "getDeviceProtocol"))]
    for posicion, interfaz in enumerate(_interfaces(dispositivo)):
        renglones.append("    " + _describir_interfaz(posicion, interfaz))
        renglones.extend("        " + _describir_extremo(extremo)
                         for extremo in _extremos(interfaz))
    return renglones


def _archivos_de_impresora():
    """Los archivos de dispositivo que hay, y si este proceso puede escribirles."""
    encontrados = []
    for patron in _ARCHIVOS_DE_IMPRESORA:
        for ruta in sorted(glob.glob(patron)):
            encontrados.append("%s (%s)" % (
                ruta, "se puede escribir" if os.access(ruta, os.W_OK) else "sin acceso"))
    return encontrados


def _salida_de(dispositivo, out_ep=None):
    """(interfaz, extremo) por donde se le manda el ticket, o None.

    Primero la interfaz de clase impresora; si no hay, cualquiera con una
    salida: hay térmicas que se anuncian con la clase del fabricante. Con
    `out_ep` (la dirección del extremo, como en el driver de Linux) vale solo
    ese.
    """
    interfaces = _interfaces(dispositivo)
    interfaces.sort(key=lambda interfaz: interfaz.getInterfaceClass() != _CLASE_IMPRESORA)
    for interfaz in interfaces:
        for extremo in _extremos(interfaz):
            if not _es_salida(extremo):
                continue
            if out_ep is None or extremo.getAddress() == out_ep:
                return interfaz, extremo
    return None


def _pedir_permiso(usb, dispositivo):
    """Abre el cartel de Android, una vez por dispositivo. Nunca lanza."""
    nombre = dispositivo.getDeviceName()
    if nombre in _ya_pedidos:
        logger.info("USB %s: el permiso ya se pidió antes y no se vuelve a pedir",
                    _numeros(dispositivo))
        return False
    _ya_pedidos.add(nombre)
    try:
        usb.pedir_permiso(dispositivo)
        logger.info("USB %s: se le pidió el permiso a Android (tiene que aparecer un cartel)",
                    _numeros(dispositivo))
        return True
    except Exception as e:
        logger.warning("USB %s: no se pudo pedir el permiso a Android: %s",
                       _numeros(dispositivo), e, exc_info=True)
        return False


def impresoras_conectadas(usb=None):
    """Las impresoras enchufadas por USB, con los números que hay que cargar en
    el servidor. Deja en el log esas y los demás dispositivos USB, con sus
    interfaces y extremos: es donde se van a buscar los números, y hay térmicas
    que no se anuncian como impresora.
    """
    usb = usb or _sistema_usb()
    encontradas, renglones = [], []
    for dispositivo in usb.dispositivos():
        vendedor = "%04x" % dispositivo.getVendorId()
        producto = "%04x" % dispositivo.getProductId()
        if _es_impresora(dispositivo):
            impresora = {
                "idVendor": vendedor,
                "idProduct": producto,
                "permiso": usb.tiene_permiso(dispositivo),
                "dispositivo": dispositivo.getDeviceName(),
            }
            encontradas.append(impresora)
            renglones.append(
                "Impresora USB conectada: idVendor %s, idProduct %s (permiso de Android: %s)"
                % (vendedor, producto, "sí" if impresora["permiso"] else "falta"))
        else:
            clases = sorted({interfaz.getInterfaceClass() for interfaz in _interfaces(dispositivo)})
            renglones.append(
                "Otro dispositivo USB conectado: idVendor %s, idProduct %s (clases %s)"
                % (vendedor, producto, ", ".join(map(str, clases)) or "sin interfaces"))
        renglones.extend(describir(dispositivo))
    if renglones != _ultimo_informe[0]:
        _ultimo_informe[0] = renglones
        logger.info("USB: %s", _dato(usb, "entorno", "sin datos del equipo"))
        for renglon in renglones or ["No hay dispositivos USB conectados a este equipo."]:
            logger.info(renglon)
        archivos = _archivos_de_impresora()
        logger.info("USB: archivos de dispositivo: %s", ", ".join(archivos) or "ninguno")
    return encontradas


def pedir_permisos_pendientes():
    """Le pide a Android el permiso de cada impresora USB enchufada que no lo
    tenga. Devuelve cuántos carteles abrió. Nunca lanza: corre al abrir la app.
    """
    try:
        usb = _sistema_usb()
        impresoras_conectadas(usb)
        pedidos = 0
        for dispositivo in usb.dispositivos():
            if _es_impresora(dispositivo) and not usb.tiene_permiso(dispositivo):
                pedidos += _pedir_permiso(usb, dispositivo)
        return pedidos
    except ErrorUsb as e:
        logger.debug(f"No se revisan las impresoras USB: {e}")
        return 0
    except Exception as e:
        logger.warning(f"No se pudieron revisar las impresoras USB: {e}", exc_info=True)
        return 0


class ConexionUsb:
    """Una impresora USB abierta, con su interfaz reclamada."""

    def __init__(self, id_vendor, id_product, timeout=10, out_ep=None):
        self.id_vendor = id_vendor
        self.id_product = id_product
        self.plazo = max(float(timeout or 0), PLAZO_MINIMO)
        self.out_ep = out_ep
        self._conexion = None
        self._interfaz = None
        self._salida = None

    @property
    def nombre(self):
        return "%04x:%04x" % (self.id_vendor, self.id_product)

    def connect(self):
        usb = _sistema_usb()
        # Lo que ve este proceso, que puede no ser el que lo listó al abrir la
        # app: queda al lado del intento de impresión. Una vez, no por ticket.
        impresoras_conectadas(usb)
        conectados = usb.dispositivos()
        dispositivo = next(
            (d for d in conectados
             if d.getVendorId() == self.id_vendor and d.getProductId() == self.id_product),
            None)
        if dispositivo is None:
            logger.info(
                "USB %s: no está entre los %d dispositivos USB conectados (%s)",
                self.nombre, len(conectados),
                ", ".join(_numeros(d) for d in conectados) or "ninguno")
            raise PrinterProblem(
                NO_RESPONDE, f"la impresora USB {self.nombre} no está conectada")
        permiso = usb.tiene_permiso(dispositivo)
        logger.info("USB %s: encontrada en %s (permiso de Android: %s)",
                    self.nombre, _dato(dispositivo, "getDeviceName"),
                    "sí" if permiso else "falta")
        if not permiso:
            # El servicio también puede abrir el cartel: lo muestra el sistema.
            _ya_pedidos.discard(dispositivo.getDeviceName())
            _pedir_permiso(usb, dispositivo)
            raise PrinterProblem(
                SIN_PERMISO_USB, f"falta el permiso de Android para la impresora USB {self.nombre}")
        salida = _salida_de(dispositivo, self.out_ep)
        if salida is None:
            for renglon in describir(dispositivo):
                logger.info("USB %s: %s", self.nombre, renglon.strip())
            raise ErrorUsb(f"la impresora USB {self.nombre} no tiene una salida de datos"
                           + ("" if self.out_ep is None else " 0x%02x" % self.out_ep))
        interfaz, extremo = salida
        logger.info("USB %s: se manda por la salida 0x%02x de la %s; %s",
                    self.nombre, extremo.getAddress(),
                    _describir_interfaz("?", interfaz), _describir_extremo(extremo))
        conexion = usb.abrir(dispositivo)
        if conexion is None:
            logger.info("USB %s: openDevice devolvió null", self.nombre)
            raise ErrorUsb(f"Android no pudo abrir la impresora USB {self.nombre}")
        if not conexion.claimInterface(interfaz, True):
            logger.info("USB %s: claimInterface devolvió false", self.nombre)
            conexion.close()
            raise ErrorUsb(f"la impresora USB {self.nombre} está en uso por otra aplicación")
        logger.info("USB %s: abierta, interfaz reclamada", self.nombre)
        self._conexion, self._interfaz, self._salida = conexion, interfaz, extremo

    def write(self, data):
        if self._conexion is None:
            raise ErrorUsb(f"la impresora USB {self.nombre} no está abierta")
        # `bytes` y no una lista de números: pyjnius lo copia a Java de una vez.
        data = bytes(data)
        plazo_ms = int(self.plazo * 1000)
        desde = time.monotonic()
        enviados = envios = 0
        try:
            while enviados < len(data):
                tanda = data[enviados:enviados + TANDA]
                aceptados = self._conexion.bulkTransfer(self._salida, tanda, len(tanda), plazo_ms)
                if aceptados is None or aceptados <= 0:
                    logger.info(
                        "USB %s: bulkTransfer devolvió %s al mandar %d bytes con %d ms de plazo "
                        "(iban %d de %d bytes, %d envíos, %.0f ms)", self.nombre, aceptados,
                        len(tanda), plazo_ms, enviados, len(data), envios,
                        (time.monotonic() - desde) * 1000)
                    raise ErrorUsb(
                        f"la impresora USB {self.nombre} no recibió datos en {self.plazo:g} s "
                        f"(iban {enviados} de {len(data)} bytes)")
                enviados += aceptados
                envios += 1
            logger.info("USB %s: mandados %d bytes en %d envío%s y %.0f ms", self.nombre,
                        enviados, envios, "" if envios == 1 else "s",
                        (time.monotonic() - desde) * 1000)
        except Exception as e:
            if not isinstance(e, ErrorUsb):
                logger.error("USB %s: el envío falló (iban %d de %d bytes): %s", self.nombre,
                             enviados, len(data), e, exc_info=True)
            # Una conexión que falló no se reusa: el intento siguiente abre otra.
            self.close()
            raise

    def close(self):
        conexion, self._conexion = self._conexion, None
        if conexion is None:
            return
        try:
            conexion.releaseInterface(self._interfaz)
        except Exception as e:
            logger.info(f"USB {self.nombre}: no se pudo soltar la interfaz: {e}")
        try:
            conexion.close()
        except Exception as e:
            logger.info(f"USB {self.nombre}: no se pudo cerrar: {e}")
        logger.info("USB %s: cerrada", self.nombre)


class UsbAndroidPrinter(Escpos):
    """Impresora USB en Android: un driver más de python-escpos.

    Recibe lo mismo que el `Usb` de python-escpos (idVendor, idProduct y,
    opcionales, in_ep y out_ep), para que en el servidor la impresora se cargue
    igual que en Linux.
    """

    @staticmethod
    def is_usable() -> bool:
        """El USB de este driver es el de Android (pyjnius)."""
        return ANDROID

    def __init__(self, idVendor, idProduct, timeout=10, in_ep=None, out_ep=None,
                 *args, **kwargs):
        Escpos.__init__(self, *args, **kwargs)
        self.idVendor = idVendor
        self.idProduct = idProduct
        self.timeout = timeout
        self.out_ep = out_ep
        # Convención de python-escpos: False = sin abrir, None = no se pudo
        # abrir. La propiedad `device` abre sola la primera vez que se usa.
        self._device = False

    def open(self, raise_not_found=True):
        """Abre la impresora. Lo que se arregla en el equipo (el permiso sin
        aceptar, el cable) sale como PrinterProblem, con su propio mensaje; lo
        demás, como un error de impresora, que el spooler reintenta."""
        if self._device:
            self.close()
        conexion = ConexionUsb(self.idVendor, self.idProduct, self.timeout, self.out_ep)
        try:
            conexion.connect()
        except Exception as e:
            self._device = None
            if not isinstance(e, (PrinterProblem, ErrorUsb)):
                # Lo que no se esperaba (una llamada a Android que falla):
                # con la traza, que es lo que dice dónde.
                logger.error("USB %s: no se pudo abrir: %s", conexion.nombre, e, exc_info=True)
            else:
                logger.info("USB %s: no se pudo abrir: %s", conexion.nombre, e)
            if not raise_not_found:
                return
            raise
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
        # No se le pregunta nada a la impresora: solo se le manda el ticket.
        return b""

    def close(self):
        """Cierra la conexión. Llamarlo de más no es un error."""
        conexion, self._device = self._device, False
        if conexion:
            conexion.close()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
