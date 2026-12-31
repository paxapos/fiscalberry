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
"""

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

# Dispositivos a los que ya se les pidió el permiso desde que arrancó el
# proceso: el cartel no se repite si el usuario dijo que no.
_ya_pedidos = set()

# Lo último que se dejó en el log sobre las impresoras conectadas: la pantalla
# las revisa cada vez que vuelve al frente, y repetirlo sería ruido.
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


def _sistema_usb():
    if not ANDROID:
        raise ErrorUsb("la impresión por USB de este driver es la de Android")
    return _UsbDeAndroid()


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
        return False
    _ya_pedidos.add(nombre)
    try:
        usb.pedir_permiso(dispositivo)
        return True
    except Exception as e:
        logger.warning(f"No se pudo pedir el permiso USB de {nombre}: {e}")
        return False


def impresoras_conectadas(usb=None):
    """Las impresoras enchufadas por USB, con los números que hay que cargar en
    el servidor. Deja en el log esas y los demás dispositivos USB: es donde se
    van a buscar los números, y hay térmicas que no se anuncian como impresora.
    """
    usb = usb or _sistema_usb()
    encontradas, lineas = [], []
    for dispositivo in usb.dispositivos():
        vendedor = "%04x" % dispositivo.getVendorId()
        producto = "%04x" % dispositivo.getProductId()
        if not _es_impresora(dispositivo):
            clases = sorted({interfaz.getInterfaceClass() for interfaz in _interfaces(dispositivo)})
            lineas.append("Otro dispositivo USB conectado: idVendor %s, idProduct %s (clases %s)"
                          % (vendedor, producto, ", ".join(map(str, clases)) or "sin interfaces"))
            continue
        impresora = {
            "idVendor": vendedor,
            "idProduct": producto,
            "permiso": usb.tiene_permiso(dispositivo),
            "dispositivo": dispositivo.getDeviceName(),
        }
        encontradas.append(impresora)
        lineas.append("Impresora USB conectada: idVendor %s, idProduct %s (permiso de Android: %s)"
                      % (vendedor, producto, "sí" if impresora["permiso"] else "falta"))
    if lineas != _ultimo_informe[0]:
        _ultimo_informe[0] = lineas
        for linea in lineas or ["No hay dispositivos USB conectados a este equipo."]:
            logger.info(linea)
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
    except Exception as e:
        logger.debug(f"No se pudieron revisar las impresoras USB: {e}")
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
        dispositivo = next(
            (d for d in usb.dispositivos()
             if d.getVendorId() == self.id_vendor and d.getProductId() == self.id_product),
            None)
        if dispositivo is None:
            raise PrinterProblem(
                NO_RESPONDE, f"la impresora USB {self.nombre} no está conectada")
        if not usb.tiene_permiso(dispositivo):
            # El servicio también puede abrir el cartel: lo muestra el sistema.
            _ya_pedidos.discard(dispositivo.getDeviceName())
            _pedir_permiso(usb, dispositivo)
            raise PrinterProblem(
                SIN_PERMISO_USB, f"falta el permiso de Android para la impresora USB {self.nombre}")
        salida = _salida_de(dispositivo, self.out_ep)
        if salida is None:
            raise ErrorUsb(f"la impresora USB {self.nombre} no tiene una salida de datos"
                           + ("" if self.out_ep is None else " 0x%02x" % self.out_ep))
        conexion = usb.abrir(dispositivo)
        if conexion is None:
            raise ErrorUsb(f"Android no pudo abrir la impresora USB {self.nombre}")
        interfaz, extremo = salida
        if not conexion.claimInterface(interfaz, True):
            conexion.close()
            raise ErrorUsb(f"la impresora USB {self.nombre} está en uso por otra aplicación")
        self._conexion, self._interfaz, self._salida = conexion, interfaz, extremo

    def write(self, data):
        if self._conexion is None:
            raise ErrorUsb(f"la impresora USB {self.nombre} no está abierta")
        # `bytes` y no una lista de números: pyjnius lo copia a Java de una vez.
        data = bytes(data)
        plazo_ms = int(self.plazo * 1000)
        try:
            enviados = 0
            while enviados < len(data):
                tanda = data[enviados:enviados + TANDA]
                aceptados = self._conexion.bulkTransfer(self._salida, tanda, len(tanda), plazo_ms)
                if aceptados is None or aceptados <= 0:
                    raise ErrorUsb(
                        f"la impresora USB {self.nombre} no recibió datos en {self.plazo:g} s "
                        f"(iban {enviados} de {len(data)} bytes)")
                enviados += aceptados
        except Exception:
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
            logger.debug(f"No se pudo soltar la interfaz de {self.nombre}: {e}")
        try:
            conexion.close()
        except Exception as e:
            logger.debug(f"No se pudo cerrar la impresora USB {self.nombre}: {e}")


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
            if not raise_not_found:
                logger.error(f"Impresora USB {conexion.nombre} no disponible: {e}")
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
