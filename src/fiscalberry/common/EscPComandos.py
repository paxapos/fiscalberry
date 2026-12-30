# -*- coding: utf-8 -*-
import datetime
import logging
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
import json
import base64
from fiscalberry.common.fiscalberry_logger import getLogger
from fiscalberry.common.rabbitmq.error_publisher import publish_error
from fiscalberry.common.printer_error_detector import PrinterErrorDetector, analyze_printer_response
from fiscalberry.common.print_spooler import PermanentJobError
from escpos.escpos import EscposIO
from escpos.constants import QR_ECLEVEL_H,CD_KICK_2
from escpos.exceptions import DeviceNotFoundError

logger = getLogger()



# Add this new helper function for safe date parsing
def safe_parse_date(date_str, default_format=None, return_current_on_error=True):
    """
    Safely parse a date string with multiple format attempts.

    Args:
        date_str (str): The date string to parse
        default_format (str, optional): Format to try first
        return_current_on_error (bool): Return current datetime if parsing fails

    Returns:
        datetime.datetime: The parsed datetime object or current datetime on error
    """
    if not date_str:
        logger.warning(f"Empty date string provided")
        return datetime.datetime.now() if return_current_on_error else None

    # List of formats to try (add more as needed)
    formats = []
    if default_format:
        formats.append(default_format)

    # Add common formats
    formats.extend([
        '%d-%m-%Y %H:%M',
        '%Y-%m-%d %H:%M:%S',
        '%Y-%m-%d %H:%M',
        '%d/%m/%Y %H:%M',
        '%d/%m/%y %H:%M',
        '%Y-%m-%d',
        '%d/%m/%Y',
        '%d/%m/%y',
        '%d-%m-%Y',
        '%d-%m-%y',
    ])

    for fmt in formats:
        try:
            return datetime.datetime.strptime(date_str, fmt)
        except ValueError:
            continue

    logger.error(f"Failed to parse date: '{date_str}'. Using current date instead.")
    return datetime.datetime.now() if return_current_on_error else None



def floatToString(inputValue):
    if ( not isinstance(inputValue, float) ):
        inputValue = float(inputValue)
    return ('%.2f' % inputValue).rstrip('0').rstrip('.')

# Cantidad maxima de decimales que se imprimen en una cantidad (kg, lts, etc.).
# Coincide con la precision que maneja el servidor (decimal(14,4)).
CANTIDAD_DECIMALES = 4

def cantidadToString(inputValue):
    """Formatea una CANTIDAD (no un importe): hasta 4 decimales, sin ceros colgantes.

    0.125 -> '0.125', 2.0 -> '2', 1.5 -> '1.5', 3.3751 -> '3.3751'.
    Los importes siguen usando floatToString (2 decimales).
    """
    if ( not isinstance(inputValue, float) ):
        inputValue = float(inputValue)
    texto = ('%.*f' % (CANTIDAD_DECIMALES, inputValue)).rstrip('0').rstrip('.')
    # un valor que redondea a cero no debe salir como '-0'
    return '0' if texto in ('', '-0') else texto

def pad(texto, size, relleno, float = 'l'):
    text = str(texto)
    if float.lower() == 'l':
        return text[0:size].ljust(size, relleno)
    else:
        return text[0:size].rjust(size,relleno)


def cell(texto, size, relleno=" ", align='l'):
    """pad() tolerante a None/ausente: un campo nulo nunca debe romper la impresion."""
    return pad("" if texto is None else texto, size, relleno, align)


def to_float(value, default=0.0):
    """Convierte a float tolerando None, '', strings no numericos."""
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (ValueError, TypeError):
        return default


def money(value):
    """Formatea un importe como '#,##0.00' sin romper ante None/str/valores invalidos."""
    return "{:,.2f}".format(to_float(value))


# Codigo de moneda de AFIP -> ISO 4217 legible para el ticket. Espejo (invertido)
# del mapeo que usa el servidor al emitir; un codigo que no este en la tabla se
# imprime tal cual, nunca se asume una moneda.
MONEDA_COD_A_ISO = {
    "PES": "ARS",
    "DOL": "USD",
    "060": "EUR",
    "012": "BRL",
    "029": "PYG",
    "033": "CLP",
    "011": "UYU",
}

# Redondeo de la conversion de moneda: se divide con 6 decimales de margen
# (truncando, como bcdiv) y recien despues se redondea half-up al decimal del
# documento. Mismo procedimiento que el backend al emitir el comprobante, para
# que el papel cierre al centavo con lo autorizado.
_CONVERSION_MARGEN = Decimal("0.00000001")
_CONVERSION_DOCUMENTO = Decimal("0.01")


def convertirDesdeBase(importe, cotizacion):
    """Convierte un importe de la moneda funcional a la moneda del documento.

    `cotizacion` son unidades de moneda funcional por 1 unidad de la moneda del
    documento (misma convencion que el campo MonCotiz de AFIP), asi que la
    conversion es una division. Cotizacion 0/invalida: devuelve el importe sin
    tocar (el caller ya descarto ese caso antes de convertir nada).
    """
    rate = Decimal(str(to_float(cotizacion)))
    if rate == 0:
        return to_float(importe)

    cociente = (Decimal(str(to_float(importe))) / rate).quantize(
        _CONVERSION_MARGEN, rounding=ROUND_DOWN
    )
    return float(cociente.quantize(_CONVERSION_DOCUMENTO, rounding=ROUND_HALF_UP))


class PrinterException(Exception):
    pass


# Errores que son de la conexión con la impresora y no del contenido del
# ticket. OSError incluye timeouts, "broken pipe" y los de USB y Bluetooth.
FALLAS_DE_CONEXION = (OSError, DeviceNotFoundError)


class _BytesEnviados:
    """Cuenta los bytes que el driver dio por mandados mientras dura el `with`.

    Que el driver los haya aceptado no prueba que la impresora los recibió
    (en red quedan en el buffer del sistema): cero es "no salió nada" seguro,
    más de cero es "puede haber salido algo".

    python-escpos no avisa cuánto llegó a mandar: se envuelve el `_raw` de ESE
    driver (no el de la clase) y al salir se lo deja como estaba.
    """

    _SIN_ATRIBUTO = object()

    def __init__(self, impresora):
        self._impresora = impresora
        self.total = 0

    def __enter__(self):
        self._previo = vars(self._impresora).get("_raw", self._SIN_ATRIBUTO)
        enviar = self._impresora._raw

        def enviar_y_contar(msg):
            enviar(msg)
            self.total += len(msg)

        self._impresora._raw = enviar_y_contar
        return self

    def __exit__(self, *exc):
        if self._previo is self._SIN_ATRIBUTO:
            vars(self._impresora).pop("_raw", None)
        else:
            self._impresora._raw = self._previo


class EscPComandos():

    __preFillTrailer = None
    
    printer = None

    # Columnas por defecto según ancho de papel:
    # 58mm = 32 columnas (formato compacto)
    # 80mm = 40 columnas (valores originales v1.0.26)
    DEFAULT_COLUMNS = 40

    def __init__(self, printer, columns=None):
        self.printer = printer
        # La primera falla de conexión que run() atajó con parte del ticket ya
        # enviada (None si no hubo): el ticket no se reintenta, pero quien
        # llama tiene que saber que la impresora no quedó bien.
        self.falla_de_conexion = None
        
        # Usar columns del parámetro, o default 40 (80mm según v1.0.26)
        self.total_cols = int(columns) if columns else self.DEFAULT_COLUMNS
        
        # Log informativo cuando se usa columns personalizado
        if columns:
            logger.debug(f"Usando tamaño de {self.total_cols} caracteres (papel {'58mm' if self.total_cols <= 32 else '80mm'})")
        
        # Calcular proporciones de columnas según el total
        # Para 40 cols (80mm v1.0.26): price=12, cant=6, desc=22
        # Para 32 cols (58mm compacto): price=10, cant=4, desc=18
        if self.total_cols <= 32:
            # Configuración compacta para 58mm
            self.price_cols = 10
            self.cant_cols = 4
        else:
            # Configuración original v1.0.26 para 80mm
            self.price_cols = 12
            self.cant_cols = 6
        
        self.desc_cols = self.total_cols - self.cant_cols - self.price_cols
        self.desc_cols_ext = self.total_cols - self.price_cols
        self.signo = "$"
        
        logger.debug(f"EscPComandos inicializado: total_cols={self.total_cols}, price={self.price_cols}, cant={self.cant_cols}, desc={self.desc_cols}")

    def _columnasItem(self, itemCant, ds, totalProducto):
        """Arma las columnas CANT, DESCRIPCION y PRECIO de un item sin truncar ni la cantidad ni el total.

        CANT mide cant_cols (4 en 58mm, 6 en 80mm) y PRECIO price_cols (10 y 12).
        Una cantidad con decimales (0.125, 3.3751) o un total de linea alto
        (9,876,543.12 en 58mm) puede no entrar: en vez de cortarlo (pad() corta
        por la derecha y se imprimiria otro valor) o pegarlo a la columna de al
        lado, se ensancha esa columna y se achica DESCRIPCION lo mismo, para que
        la linea siga midiendo total_cols y PRECIO quede alineado al borde.
        Si todo entra (CANT con al menos un espacio de separacion) el resultado
        es el de siempre, byte a byte.
        """
        extraCant = max(0, len(itemCant) + 1 - self.cant_cols)
        extraPrecio = max(0, len(totalProducto) - self.price_cols)
        anchoDs = max(0, self.desc_cols - extraCant - extraPrecio)
        cantTxt = pad(itemCant, self.cant_cols + extraCant, " ", "l")
        dsTxt = pad(ds[0:max(0, anchoDs - 2)], anchoDs, " ", "l")
        totalTxt = pad(totalProducto, self.price_cols + extraPrecio, " ", "r")
        return cantTxt, dsTxt, totalTxt

    def _columnasDescImporte(self, ds, totalProducto):
        """Igual que _columnasItem para el formato de factura A (la cantidad va en la linea de arriba)."""
        extraPrecio = max(0, len(totalProducto) - self.price_cols)
        anchoDs = max(0, self.desc_cols_ext - extraPrecio)
        dsTxt = pad(ds[0:anchoDs], anchoDs, " ", "l")
        totalTxt = pad(totalProducto, self.price_cols + extraPrecio, " ", "r")
        return dsTxt, totalTxt

    def _lineaImporte(self, etiqueta, importe, signo=None):
        """Linea "etiqueta + signo + importe" (subtotal, descuento, IVA, pagos...) sin truncar el importe.

        El importe va alineado a la derecha en price_cols (10 en 58mm, 12 en 80mm).
        Si no entra, en vez de cortarlo (pad() corta por la derecha y se
        imprimiria otro importe) se ensancha esa columna a costa de la etiqueta,
        que es lo que se acorta; la linea sigue midiendo total_cols. Si entra, el
        resultado es el de siempre, byte a byte.
        """
        signo = self.signo if signo is None else signo
        extra = max(0, len(importe) - self.price_cols)
        anchoEtiqueta = max(0, self.total_cols - len(signo) - self.price_cols - extra)
        return (
            pad(etiqueta, anchoEtiqueta, " ", "l")
            + signo
            + pad(importe, self.price_cols + extra, " ", "r")
        )

    # Acciones que imprimen un comprobante y terminan con corte de papel.
    # Si una falla a mitad de render, igual debe cortarse (ver run()).
    TICKET_ACTIONS = (
        "printPedido",
        "printComanda",
        "printFacturaElectronica",
        "printRemito",
        "printArqueo",
    )

    def run(self, jsonTicket):
        # Se abre antes de escribir: si la impresora no está, no salió nada y la
        # excepción llega al spooler, que reintenta sin riesgo de duplicar. Lo
        # mismo si el driver sabe ver que la impresora conectó y cortó.
        self.printer.open()
        comprobar = getattr(self.printer, "comprobar_recien_conectada", None)
        if comprobar is not None:
            try:
                comprobar()
            except Exception:
                self.printer.close()
                raise
        self.falla_de_conexion = None
        sin_imprimir = None
        try:
            with _BytesEnviados(self.printer) as enviados, \
                    EscposIO(self.printer, autocut=False, autoclose=True) as escpos:
                actions = jsonTicket.keys()
                rta = []
                
                for action in actions:
                    fnAction = getattr(self, action, None)

                    if fnAction:
                        params = jsonTicket[action]

                        if action == "openDrawer":
                            # LOG 1: llegó un ticket que abre el cajón. Solo sus
                            # acciones: el contenido son datos de la venta.
                            logger.info("[CAJON] ticket con openDrawer recibido (acciones: %s)"
                                        % ", ".join(str(k) for k in jsonTicket))

                        try:
                            if isinstance(params, list):
                                res = fnAction(escpos, *params)
                            elif isinstance(params, dict):
                                res = fnAction(escpos, **params)
                            else:
                                res = fnAction(escpos, params)

                            # LOG 3: El JSON se convirtio en comando correctamente
                            if action == "openDrawer":
                                logger.info("[CAJON] openDrawer ejecutado correctamente. Resultado: %s" % res)
                            rta.append({"action": action, "rta": res})
                        except Exception as e:
                            if isinstance(e, FALLAS_DE_CONEXION):
                                if not enviados.total:
                                    # La impresora cortó sin recibir un solo
                                    # byte: no hay nada impreso que duplicar,
                                    # así que el spooler lo reintenta, igual
                                    # que si no hubiera abierto.
                                    sin_imprimir = e
                                    raise
                                if self.falla_de_conexion is None:
                                    self.falla_de_conexion = e

                            # LOG 2: Donde se produce el error
                            if action == "openDrawer":
                                logger.error("[CAJON] ERROR al ejecutar openDrawer. Tipo: %s | Detalle: %s" % (type(e).__name__, e))
                            logger.error(f"Error '{action}': {e}", exc_info=True)

                            # 🔒 GARANTÍA: una acción de ticket que falla a mitad de camino NO debe
                            # dejar el papel colgado sin cortar (era la causa del "ticket cortado a la
                            # mitad"). Cortamos best-effort para terminar el comprobante y que el
                            # siguiente arranque limpio. El contenido ya enviado se imprime igual.
                            if action in self.TICKET_ACTIONS:
                                try:
                                    escpos.printer.cut()
                                except Exception as cut_err:
                                    logger.error(f"No se pudo cortar tras error en '{action}': {cut_err}")

                            try:
                                PrinterErrorDetector.detect_and_publish_error(
                                    error_message=str(e),
                                    exception=e,
                                    context={"action": action}
                                )
                            except:
                                pass

                            rta.append({"action": action, "rta": f"Error: {e}"})
                    else:
                        logger.error(f"Función '{action}' no encontrada")
                        rta.append({"action": action, "rta": "Function not found"})

                for item in rta:
                    if isinstance(item, dict) and 'rta' in item:
                        analyze_printer_response(item['rta'], "current_printer")
                
                return rta
                
        except Exception as e:
            if e is sin_imprimir or isinstance(e, PermanentJobError):
                raise
            error_msg = f"Error crítico en EscPComandos.run: {e}"
            logger.error(error_msg, exc_info=True)
            
            # Detectar tipo específico de error crítico y publicar
            try:
                PrinterErrorDetector.detect_and_publish_error(
                    error_message=error_msg,
                    exception=e,
                    context={
                        "jsonTicket": jsonTicket,
                        "exception_type": type(e).__name__
                    }
                )
            except Exception as publish_err:
                logger.error(f"Error publicando error crítico a RabbitMQ: {publish_err}")
            
            raise PrinterException(f"Error ejecutando comandos: {e}")


    def _sendCommand(self, comando, skipStatusErrors=False):
        logger.debug(f"Enviando comando a impresora: {comando}")
        try:
            ret = self.printer.sendCommand(comando, skipStatusErrors)
            return ret
        except PrinterException as e:
            logger.error("Error de la impresora: %s.\nComando enviado: %s" % (str(e),comando))

    def getStatus(self):
        printer = self.printer
        printer.start()
        rta = printer.connected
        printer.end()
        if rta:
            if hasattr(printer , "host"):
                return f"Conectada en {printer.host}"
        else:
            return False

    def printTexto(self, escpos: EscposIO, texto=None, **kwargs):
        printer = escpos.printer
        self.__initPrinter(printer)

        if texto:
            printer.text(texto)
        elif 'texto' in kwargs:
            printer.text(kwargs['texto'])
        else:
            raise ValueError("No text provided to print")
        
    
    def printBytes(self, escpos: EscposIO, bytes=None, **kwargs):
        """ Imprimir bytes crudos en la impresora """
        
        printer = escpos.printer
        self.__initPrinter(printer)

        if bytes:
            printer._raw(bytes)
        elif 'bytes' in kwargs:
            printer._raw(kwargs['bytes'])
        else:
            raise ValueError("No bytes provided to print")
        

    def openDrawer(self, escpos: EscposIO, params=None, **kwargs):
        escpos.printer.cashdraw(CD_KICK_2)


    def printPedido(self, escpos: EscposIO, **kwargs):
        "imprimir pedido de compras"
        
        printer = escpos.printer
        self.__initPrinter(printer)

        encabezado = kwargs.get("encabezado", None)
        items = kwargs.get("items", [])


        printer.set(font='a', height=1, align='center', normal_textsize=True)

        if "es_pedido" in encabezado:
            printer.text(u"Nuevo Pedido \n")
        else:
            printer.text(u"Nueva OC \n")
        printer.set(font='a', height=1, align='left', normal_textsize=True)
        fecha = datetime.datetime.strftime(datetime.datetime.now(), '%H:%M %x')
        if encabezado:
            if "nombre_proveedor" in encabezado:
                printer.text(u"Proveedor: " + encabezado.get("nombre_proveedor") )
                printer.text("\n")
            if "cuit" in encabezado and len(encabezado.get("cuit")) > 1: 
                printer.text(u"CUIT: "+encabezado.get("cuit") )
                printer.text("\n")
            if "telefono" in encabezado and len(encabezado.get("telefono")) > 1:
                printer.text(u"Telefono: "+encabezado.get("telefono") )
                printer.text("\n")
            if "email" in encabezado and len(encabezado.get("email")) > 1:
                printer.text(u"E-mail: "+encabezado.get("email") )
            printer.text("\n")
            if "pedido_recepcionado" in encabezado:
                if encabezado.get("pedido_recepcionado") == 1:
                    printer.text(u"Esta orden de compra ya ha sido recepcionada\n")
        printer.text(u"Fecha: %s \n\n\n" % fecha)

        # Columna CANT de ancho fijo con espacios (no tabuladores): con 3 o 4
        # decimales ("0.125 kg") el texto pasaba el tab stop y la descripcion
        # saltaba de columna. Mide 8 como siempre, y se ensancha solo si alguna
        # cantidad no entra, igual para todos los renglones.
        cantidades = [
            u"%s %s" % (cantidadToString(float(item.get('qty'))), item.get('unidad_de_medida'))
            for item in items
        ]
        anchoCant = max([8] + [len(c) + 1 for c in cantidades])
        anchoDesc = max(0, min(24, self.total_cols - anchoCant))

        printer.text(pad(u"CANT", anchoCant, " ", "l") + u"DESCRIPCIÓN\n")
        printer.text("\n")
        
        for item, cantidad in zip(items, cantidades):
            printer.set(font='a', height=1, align='left', normal_textsize=True)
            desc = item.get('ds')[0:anchoDesc]
            observacion = item.get('observacion')

            printer.text(pad(cantidad, anchoCant, " ", "l") + desc + u"\n")

            if observacion:
                printer.set(font='b', bold=True, align='left', normal_textsize=True)
                printer.text(u"OBS: %s\n" % observacion)

        printer.text("\n")

        barcode = kwargs.get("barcode", None)
        if barcode:            
            printer.barcode(str(barcode).rjust(8, "0"), 'EAN13')

        printer.set(font='a', height=2, width=2, align='center', bold=True)

        # volver a poner en modo ESC Bematech, temporal para testing
        # printer._raw(chr(0x1D) + chr(0xF9) + chr(0x35) + "0")

        # dejar letra chica alineada izquierda
        printer.set(font='a', height=1, align='left', normal_textsize=True)
        
        printer.cut()

        return True

    def __printExtras(self, escpos: EscposIO, kwargs):
        "Imprimir QRs y Barcodes"
        
        printer = escpos.printer
        printer.set(font='a', height=1, align='center')

        barcode = kwargs.get("barcode", None)
        if barcode:
            printer.barcode(str(barcode).rjust(8, "0"), 'EAN13')

        qrcode = kwargs.get("qr", None)
        if qrcode:
            printer.qr(qrcode, size=5)
            printer.ln()

        qrcodeml = kwargs.get("qr-mercadopago", None)
        if qrcodeml:
            
            escpos.writelines(u'ABONE SU CUENTA')
            escpos.writelines(u'ESCANEANDO EL QR')
            escpos.writelines(u'\\______/ ')
            escpos.writelines(u' \\    /  ')
            escpos.writelines(u'  \\  /   ')
            escpos.writelines(u'   \\/    ')
            printer.qr(qrcodeml, size=5)
            printer.ln()
    
    def printFacturaElectronica(self, escpos: EscposIO, **kwargs):
        "Imprimir Factura Electronica"
        
        printer = escpos.printer
        
        self.__initPrinter(printer)

        # Secciones de la Factura
        encabezado = kwargs.get("encabezado", None)
        items = kwargs.get("items", [])
        ivas = kwargs.get("ivas", [])
        pagos = kwargs.get("pagos", [])
        addAdditional = kwargs.get("addAdditional", False)
        setTrailer = kwargs.get("setTrailer", False)

        if encabezado is None or len(items) == 0:
            logger.error("No hay datos en el encabezado para imprimir factura electronica")
            return False

        # COMPROBANTE EN MONEDA EXTRANJERA
        # neto/iva/total del encabezado ya vienen en la moneda declarada, pero
        # los items, el descuento y el desglose de IVA del payload son el
        # snapshot de la venta en la moneda funcional. Se convierten al
        # imprimir para que TODO el ticket quede en la moneda del comprobante
        # (solo display: el redondeo por linea no altera lo autorizado).
        # En PES el ticket queda byte a byte igual al de siempre.
        monedaComprobante = str(encabezado.get("moneda", "PES") or "").strip().upper()
        ctzComprobante = to_float(encabezado.get("ctz", 1))
        esMonedaExtranjera = monedaComprobante not in ("", "PES") and ctzComprobante > 0

        def convertirImporte(importe):
            if not esMonedaExtranjera:
                return float(importe)
            return convertirDesdeBase(importe, ctzComprobante)

        # El desglose de IVA se convierte una sola vez aca: lo consumen tanto el
        # detalle de IVAs (solo inscripto) como la transparencia fiscal (solo B),
        # que vuelve a sumar la lista por su cuenta. Se copia cada fila para no
        # mutar el payload del caller.
        if esMonedaExtranjera:
            ivas = [
                dict(iva, importe=convertirImporte(iva.get("importe")))
                if isinstance(iva, dict) and iva.get("importe") is not None
                else iva
                for iva in ivas
            ]

        tiposInscriptoString = ["Factura A", "NOTAS DE CREDITO A", "Factura M", "NOTAS DE CREDITO M", "Factura \"A\"", "NOTAS DE CREDITO \"A\"", "Factura \"M\"", "NOTAS DE CREDITO \"M\""]
        tiposInscriptoCod = ["001","051","003","053"]
        tiposNC = ["NOTAS DE CREDITO A", "NOTAS DE CREDITO B", "NOTAS DE CREDITO C", "NOTAS DE CREDITO M",
                      "NOTAS DE CREDITO \"A\"" "NOTAS DE CREDITO \"B\"", "NOTAS DE CREDITO \"C\"", "NOTAS DE CREDITO \"M\"",
                      "003", "008", "013", "053"]
        

        # 1- DATOS DEL COMERCIO
        nombreComercio = encabezado.get('nombre_comercio')
        razonSocial = encabezado.get('razon_social')
        cuitComercio = encabezado.get('cuit_empresa')
        ingresosBrutos = encabezado.get('ingresos_brutos')
        domicilioComercial = encabezado.get('domicilio_comercial')
        inicioActividades = encabezado.get('inicio_actividades')
        tipoResponsabilidad = encabezado.get('tipo_responsable')

        printer.set(font='a', height=1, bold=True, align='center')
        printer.text(f"{ nombreComercio }\n\n")

        printer.set(font='a', height=1, align='left', normal_textsize=True)
        printer.text(f"{ razonSocial }\n")
        printer.text(f"CUIT: { cuitComercio }\n")        

        if ingresosBrutos:
            printer.text(f"Ingresos Brutos: {ingresosBrutos}\n")
        printer.text(f"{ domicilioComercial }\n")
        printer.text(f"Inicio de actividades: {inicioActividades}\n")
        printer.text(f"{ tipoResponsabilidad }\n")        

        printer.set(font='a', height=1, align='center')
        printer.text("-" * self.total_cols + "\n")

        # 2- IDENTIFICACIÓN DEL COMPROBANTE
        tipoComprobante = encabezado.get('tipo_comprobante')
        tipoCmp = encabezado.get('tipo_comprobante_codigo')
        nroComprobante = encabezado.get('numero_comprobante')
        fechaComprobante = encabezado.get('fecha_comprobante')
        horaComprobante = encabezado.get('hora_comprobante', '')
        cae = encabezado.get("cae")
        caeVto = encabezado.get("cae_vto")

        printer.set(font='a', height=1, bold=True, align='center')
        printer.text(f"{ tipoComprobante } Nro. { nroComprobante }\n")
        printer.text(f"Fecha { fechaComprobante }\n")

        # RG 1415: condicion de venta. Key opcional (servers nuevos, ago-2026):
        # si el server no la manda, no se imprime nada — compat hacia atras.
        condicionVenta = encabezado.get('condicion_venta')
        if condicionVenta:
            printer.text(f"Condicion de venta: {condicionVenta}\n")

        # RG 4540: una NC referencia al comprobante que anula. Key opcional
        # (el server solo la manda con contenido en notas de credito).
        comprobanteAsociado = encabezado.get('comprobante_asociado')
        if comprobanteAsociado:
            printer.text("Comprobante asociado:\n")
            printer.text(f"{comprobanteAsociado}\n")

        # RG 1575: leyenda obligatoria en Factura M
        tiposFacturaMString = ["Factura M", "Factura \"M\"", "FACTURAS M"]
        if tipoComprobante in tiposFacturaMString or tipoCmp == "051":
            printer.text("Operacion sujeta a retencion\n")
            printer.text("RG (AFIP) 1575\n")

        printer.set(font='a', height=1, align='center')
        printer.text("-" * self.total_cols + "\n")

        tipoDocRec = False
        documentoCliente = False
        
        # 3- DATOS DEL CLIENTE
        if "nombre_cliente" in encabezado and encabezado.get('nombre_cliente'):
            nombreCliente = f"A {encabezado.get('nombre_cliente', 'Consumidor Final')}"
            tipoRespCliente = encabezado.get('tipo_responsable_cliente', False)
            tipoDocCliente = encabezado.get('nombre_tipo_documento', False)
            documentoCliente = encabezado.get('documento_cliente', False)
            domicilioCliente = encabezado.get("domicilio_cliente", False)
            tipoDocRec = encabezado.get('tipoDocRec')

            printer.text(nombreCliente + "\n")
            if documentoCliente and tipoDocCliente:
                printer.text(f"{tipoDocCliente}: {documentoCliente}\n")
            if domicilioCliente:
                printer.text(domicilioCliente + "\n")
            if tipoRespCliente:
                printer.text( tipoRespCliente + "\n")
        else:
            printer.text("A Consumidor Final \n")

        printer.text("=" * self.total_cols + "\n")
        
        # 4- ITEMS
        # 4.1- ENCABEZADOS ITEMS
        if tipoComprobante in tiposInscriptoString or tipoCmp in tiposInscriptoCod:

            cantHeader = "Cant. x Precio Unit. (%IVA)"
            dsHeader = pad("Descripción", (self.desc_cols_ext), " ", "l")
            precioHeader = pad("Importe", self.price_cols, " ", "r")
            
            printer.set(font='b', bold=True, align='left', normal_textsize=True)
            printer.text(f"{cantHeader}\n")
            printer.set(font='a', height=1, align='left', normal_textsize=True)
            printer.text(f"{dsHeader}{precioHeader}\n")
            printer.text("-" * self.total_cols + "\n")
        else:
            cantHeader = pad( "CANT", self.cant_cols, " ", "l")
            dsCentrador = (" " * (self.price_cols - self.cant_cols))
            dsHeader = (dsCentrador + "DESCRIPCIÓN").center(self.desc_cols, " ")
            precioHeader = pad( "PRECIO", self.price_cols, " ", "r")

            
            printer.set(font='a', bold=True, height=1, width=1, align='left')
            printer.text( f"{cantHeader}{dsHeader}{precioHeader}\n" )
            printer.text("\n")
            
        printer.set(font='a', height=1, align='left', normal_textsize=True)

        # 4.2- TABLA ITEMS
        for item in items:

            if item.get('alic_iva'):
                alicIva = float(item.get('alic_iva'))
            else:
                alicIva = 21.00

            qty = float(item.get('qty'))
            importe = convertirImporte(float(item.get('importe')))
            ds = item.get('ds')[0:self.desc_cols-2]
           
            itemCant = cantidadToString( qty )
            importeUnitario = floatToString( importe )
            totalProducto = f"{round( qty * importe , 2 ):,.2f}"
            
            if tipoComprobante in tiposInscriptoString or tipoCmp in tiposInscriptoCod:
                printer.set(font='b', bold=True, align='left', normal_textsize=True)
                printer.text(f"{itemCant} x {importeUnitario} ({floatToString(alicIva)})\n")
                printer.set(font='a', height=1, align='left', normal_textsize=True)
                dsTxt, totalTxt = self._columnasDescImporte(ds, totalProducto)
                printer.text(f'{dsTxt}{totalTxt}\n' )
            else:
                printer.set(font='a', height=1, align='left', normal_textsize=True)
                cantTxt, dsTxt, totalTxt = self._columnasItem(itemCant, ds, totalProducto)
                printer.text(f'{cantTxt}{dsTxt}{totalTxt}\n')

        printer.text("-" * self.total_cols + "\n")

        totalNeto = float( encabezado.get("importe_neto") )
        total    = float( encabezado.get("importe_total") )

        # 5- DESCUENTOS / RECARGOS
        descuentoRatio = 1
        if addAdditional:
            sAmount = convertirImporte(float(addAdditional.get('amount', 0)))
            descuentoDesc = addAdditional.get('description')[0:20]
            desporcentaje = float(addAdditional.get('descuento_porcentaje'))
            sAmount = -sAmount
            descuentoRatio = (1 - (desporcentaje/100)) if desporcentaje != 0 else 1

            # 5.1- SUBTOTAL
            lineaSubtotal = self._lineaImporte("SUBTOTAL:", f"{round(total - sAmount,2):,.2f}")
            lineaDescuento = self._lineaImporte(descuentoDesc, f"{round(sAmount, 2):,.2f}")

            printer.set(font='a', bold=True, height=1, width=1, align='left')
            printer.text(f'{lineaSubtotal}\n')
            printer.set(font='a', height=1, align='left', normal_textsize=True)
            printer.text(f'{lineaDescuento}\n\n')

        # 6- DETALLE IVAS (INSCRIPTO)
        # si tiene el array de ivas tiene items, se detallan los IVAs
        # SOLO para Factura A y M (Inscriptos) - Para B se usa Transparencia Fiscal
        es_inscripto = tipoComprobante in tiposInscriptoString or tipoCmp in tiposInscriptoCod
        
        if ivas and es_inscripto:
            lineaTotal = self._lineaImporte("SUBTOTAL:", f"{round(float(total),2):,.2f}")
            escpos.writelines(lineaTotal, bold=True, align='left', height=2, width=2)
            printer.ln();

            lineaSinIva = self._lineaImporte("Neto sin IVA:", f"{round(float(totalNeto), 2):,.2f}")
            printer.set(font='a', height=1, align='left', normal_textsize=True)

            printer.text(f'{lineaSinIva}\n')

            for iva in ivas:
                alicIva = iva["alic_iva"]
                importeIva = iva["importe"]
                lineaIva = self._lineaImporte(f"IVA {alicIva}:", f"{round(float(importeIva), 2):,.2f}")
                printer.set(font='a', height=1, align='left', normal_textsize=True)

                printer.text(f'{lineaIva}\n')

        # 7- TOTAL
        # Imprimir total
        escpos.writelines(f'TOTAL: {self.signo}{round(total,2):,.2f}', bold=True, align='center', height=2, width=2, double_height=True, double_width=True)
        printer.ln();

        # 7.1- MONEDA DEL COMPROBANTE
        # Solo cuando no es la moneda local: sin esta linea un total en dolares
        # seria indistinguible de uno en pesos. El importe queda en tamano
        # normal (el TOTAL viene en doble alto/ancho).
        if esMonedaExtranjera:
            monedaVisible = MONEDA_COD_A_ISO.get(monedaComprobante, monedaComprobante)
            printer.set(normal_textsize=True)
            printer.text(f'Moneda: {monedaVisible} - Cotiz: {self.signo}{money(round(ctzComprobante, 2))}\n')
            printer.ln();

        # 8- TRANSPARENCIA FISCAL AL CONSUMIDOR (Ley 27.743)
        # Factura B (006) y NC B (008) — mismo alcance que el facturador de
        # ARCA y que el render raw server-side (no A, M ni C)
        tiposTransparenciaString = ["Factura B", "Factura \"B\"", "NOTAS DE DEBITO B", "NOTAS DE DEBITO \"B\"", "NOTAS DE CREDITO B", "NOTAS DE CREDITO \"B\""]
        # 007 (ND B) incluida: las notas llevan la clase de la operacion que
        # ajustan y comparten sus requisitos (Anexo II RG 1415 / RG 5614)
        tiposTransparenciaCod = ["006", "007", "008"]
        if tipoComprobante in tiposTransparenciaString or tipoCmp in tiposTransparenciaCod:
            otros_impuestos = kwargs.get("otros_impuestos", 0)
            if esMonedaExtranjera and otros_impuestos:
                otros_impuestos = convertirImporte(otros_impuestos)
            self._printTransparenciaFiscal(escpos, encabezado, ivas, otros_impuestos)

        # NC si hay que firmar

        printer.set(font='b', bold=False, width=1, height=1, align='left', normal_textsize=True)

        if tipoComprobante in tiposNC or tipoCmp in tiposNC:
            printer.text(u"Firma.......................................\n\n")
            printer.text(u"Aclaración..................................\n")
        else:
            self._printPagoDetallado(escpos, pagos)

        printer.set(font='a', height=1, align='left', normal_textsize=True)
        printer.text("-" * self.total_cols + "\n\n")

        printer.set(font='a', height=1, align='center')

        if self.__preFillTrailer:
            self._setTrailer(escpos, self.__preFillTrailer)

        if setTrailer:
            self._setTrailer(escpos, setTrailer)

        # 8- AFIP
        # 8.1- Json Datos AFIP
        felist = fechaComprobante.split("/") if "/" in fechaComprobante else fechaComprobante.split("-")
        fecha = felist[2]+"-"+felist[1]+"-"+felist[0]

        fullnumero = nroComprobante
        numlist = fullnumero.split("-")
        pdv = int(numlist[0])
        numticket = int(numlist[1])

        # RG 4291: 'ctz' tiene que viajar como numero (un "1350.50" string no
        # valida) y 'moneda' cae a la local si llega vacia o nula. Se reusa el
        # mismo float que el cuerpo del ticket y se emite como entero cuando lo
        # es, para no alterar el QR de los comprobantes en pesos.
        ctzQr = ctzComprobante if ctzComprobante > 0 else 1
        if isinstance(ctzQr, float) and ctzQr.is_integer():
            ctzQr = int(ctzQr)

        qrcode = {
            "ver":1,
            "fecha":fecha,
            "cuit": int(cuitComercio),
            "ptoVta":pdv,
            "tipoCmp":int(tipoCmp),
            "nroCmp":numticket,
            "importe":total,
            "moneda": encabezado.get("moneda") or "PES",
            "ctz": ctzQr,
            #tipoDocRec OPCIONAL,
            #nroDocRec OPCIONAL,
            #tipoCodAut,
            #codAut
        }

        # Opcionales si vienen en el JSON
        if ( tipoDocRec and documentoCliente ):
            qrcode["tipoDocRec"] = int(tipoDocRec)
            qrcode["nroDocRec"]  = int(documentoCliente)

        qrcode["tipoCodAut"] = "E"
        qrcode["codAut"] = int(cae)  

        printer.set(font='a', height=1, align='center')
        printer.text("Comprobante Autorizado por AFIP")
        printer.text("\n")

        # 8.2- QR nueva disposicion de la AFIP
        jsonqr = json.dumps(qrcode)
        qrcode = base64.encodebytes( jsonqr.encode() )
        
        if qrcode:
            data = "https://www.afip.gob.ar/fe/qr/?p=" + qrcode.decode().replace("\n", "")
            printer.qr(data, QR_ECLEVEL_H, size=3)

        printer.set(font='a', height=1, align='center')
        caeTxt = f"CAE: {cae}"
        caeVtoTxt = f"CAE VTO: {caeVto}"
        printer.text("\n")
        printer.text(f"{caeTxt}    {caeVtoTxt}")
        printer.text("\n")
        printer.text(datetime.datetime.now().strftime("Fecha: %d/%m/%Y %H:%M\n"))

        printer.set(font='a', height=1, bold=True, align='center')
        printer.text("\n** Software PAXAPOS **")
        printer.cut()
        
        return True

    

    def printRemito(self, escpos: EscposIO, **kwargs):
        "Imprimir remito"
        
        
        printer = escpos.printer
        self.__initPrinter(printer)
        
        logger.info("Imprimiendo Remito en printer %s" % printer)
        
        encabezado = kwargs.get("encabezado", None)
        items = kwargs.get("items", [])
        pagos = kwargs.get("pagos", [])
        addAdditional = kwargs.get("addAdditional", None)
        setTrailer = kwargs.get("setTrailer", None)

        printer.set(font='a', height=1, align='center')

        if encabezado and "imprimir_fecha_remito" in encabezado:
            fecha = datetime.datetime.strftime(datetime.datetime.now(), "%d/%m/%Y %H:%M")
            escpos.writelines(f"Fecha: {fecha}")
            printer.ln(2)

        escpos.writelines("Verifique su cuenta por favor")
        escpos.writelines("NO VÁLIDO COMO FACTURA")
        printer.ln()

        if encabezado:
            printer.set(font='b', height=1, align='center', normal_textsize=True)

            if "nombre_cliente" in encabezado:
                escpos.writelines(f'{encabezado.get("nombre_cliente")}')
                if "telefono" in encabezado:
                    escpos.writelines(f'{encabezado.get("telefono")}')
                if "domicilio_cliente" in encabezado:
                    escpos.writelines(f'{encabezado.get("domicilio_cliente")}')
                printer.ln()

        printer.set(font='a', height=1, align='left', bold=False, normal_textsize=True)

        cantHeader = pad( "CANT", self.cant_cols, " ", "l")
        dsCentrador = (" " * (self.price_cols - self.cant_cols))
        dsHeader = (dsCentrador + "DESCRIPCIÓN").center(self.desc_cols, " ")
        precioHeader = pad( "PRECIO", self.price_cols, " ", "r")
        
        escpos.writelines( f"{cantHeader}{dsHeader}{precioHeader}")
        printer.ln()


        importeSubTotal = 0.0

        for item in items:
            qty = float(item.get('qty', 1))
            importe = float(item.get('importe'))
            ds = item.get('ds')[0:self.desc_cols-2]
            total = importe * qty

            itemCant = cantidadToString( qty )
            totalProducto = f"{round( qty * importe , 2 ):,.2f}"

            cantTxt, dsTxt, totalTxt = self._columnasItem(itemCant, ds, totalProducto)

            escpos.writelines(f'{cantTxt}{dsTxt}{totalTxt}')            
            
            importeSubTotal += total

        printer.ln()

        importeTotal = importeSubTotal

        if addAdditional:
            sAmount = float(addAdditional.get('amount', 0))
            descuentoDesc = addAdditional.get('description')[0:self.desc_cols_ext - 2]
            negative = addAdditional.get('negative', True)
            sAmount = -sAmount
            importeTotal += sAmount

            lineaSubtotal = self._lineaImporte("SUBTOTAL:", f"{round(importeSubTotal,2):,.2f}")
            lineaDescuento = self._lineaImporte(descuentoDesc, f"{round(sAmount, 2):,.2f}")

            escpos.writelines(lineaSubtotal)
            escpos.writelines(lineaDescuento)
            printer.ln()

        # Imprimir total
        escpos.writelines(f'TOTAL: {self.signo}{round(importeTotal,2):,.2f}', bold=True, align='center', height=2, width=2, double_height=True, double_width=True)
        printer.ln();

        # Imprimir pagos "Simple"
        self._printPagoSimple(escpos, pagos)

        # Imprimir pagos "Detallado" (uncomment)
        #self._printPagoDetallado(pagos)

        printer.ln()

        self.__printExtras(escpos, kwargs)

        printer.set(double_height=True, double_width=True, align='center', bold=True)
        if self.__preFillTrailer:
            self._setTrailer(escpos, self.__preFillTrailer)

        if setTrailer:
            self._setTrailer(escpos, setTrailer)   
        

        printer.set(font='a', height=1, bold=True, align='center', normal_textsize=True)
        printer.text("\n** Software PAXAPOS **")
        printer.cut()
        
        
        return True

    def _printPagoSimple(self, escpos: EscposIO, pagos):
        printer = escpos.printer
        if len(pagos) > 0:
            printer.set(font='a', height=2, align='right', normal_textsize=True)
        else:
            return False

        for pago in pagos:
            desc = pago.get('ds', "Pago")[0:20]
            importe = float(pago.get('importe'))

            escpos.writelines(self._lineaImporte(desc, f"{importe:,.2f}"))
        
        return True

    def _printPagoDetallado(self, escpos: EscposIO, pagos):
        printer = escpos.printer
        if len(pagos) > 0:
            escpos.writelines("Recibimos:", bold=True)
        else: 
            return False

        vuelto = 0
        totalPagos = 0
        cantPagos = 0
        printer.set(font='a', height=1, align='left', normal_textsize=True)
        for pago in pagos:
            importe = float(pago.get('importe'))
            if importe > 0:
                totalPagos += importe
                desc = str(pago.get('ds')[0:20]).upper()
                printer.text(self._lineaImporte(desc, f"{importe:,.2f}", signo="") + "\n")
                cantPagos += 1
            else:
                vuelto += importe
        if totalPagos > 0 and cantPagos > 1:
            printer.set(font='a', bold=True, height=1, width=1, align='left')
            printer.text(self._lineaImporte("La suma de sus pagos:", f"{totalPagos:,.2f}", signo="") + "\n")
        if vuelto < 0: 
            printer.set(font='a', bold=True, height=1, width=1, align='left')
            printer.text(self._lineaImporte("Su vuelto:", f"{abs(vuelto):,.2f}", signo="") + "\n")
        
        return True

    def setTrailer(self, setTrailer):
        self.__preFillTrailer = setTrailer

    def _setTrailer(self, escpos: EscposIO, setTrailer):
        #print(self.printer)
        printer = escpos.printer
        for trailerLine in setTrailer:
            if trailerLine:
                escpos.writelines(trailerLine, align='center', bold=True)

            printer.ln()

    def _printTransparenciaFiscal(self, escpos: EscposIO, encabezado, ivas, otros_impuestos=0):
        """Imprime sección Transparencia Fiscal al Consumidor (Ley 27.743)
        
        Según Resolución General N° 5614/2024 de ARCA, los comprobantes deben
        mostrar el IVA contenido y otros impuestos nacionales indirectos.
        Solo para facturas A, M y B (no C).
        """
        printer = escpos.printer
        
        # Calcular IVA contenido
        iva_contenido = 0
        if ivas:
            for iva in ivas:
                iva_contenido += float(iva.get("importe", 0))
        elif encabezado.get("importe_iva"):
            iva_contenido = float(encabezado.get("importe_iva"))
        
        # Convertir otros_impuestos
        otros_imp = float(otros_impuestos) if otros_impuestos else 0
        
        # Solo imprimir si hay algún impuesto
        if iva_contenido > 0 or otros_imp > 0:
            printer.set(font='a', height=1, align='left', normal_textsize=True)
            printer.text("-" * self.total_cols + "\n")
            
            printer.set(font='b', bold=True, align='center', normal_textsize=True)
            printer.text("Transparencia Fiscal (Ley 27.743)\n")
            
            printer.set(font='a', height=1, align='left', normal_textsize=True)
            
            if iva_contenido > 0:
                printer.text(self._lineaImporte("IVA Contenido:", f"{iva_contenido:,.2f}") + "\n")
            
            if otros_imp > 0:
                printer.text(self._lineaImporte("Otros Imp. Nac. Indirectos:", f"{otros_imp:,.2f}") + "\n")
            
            printer.text("\n")

    def printComanda(self, escpos: EscposIO, comanda, setHeader=None, setTrailer=None):

        """id,observacion, entradas{observacion, cant, nombre, sabores}, platos{observacion, cant, nombre, sabores}"""

        printer = escpos.printer
            
        self.__initPrinter(printer)

        printer.set(font='a', height=1, width=1, align='center', normal_textsize=True)

        if setHeader:
            for headerLine in setHeader:
                printer.textln(headerLine)
            printer.text("\n")

        if "id" in comanda:
            printer.text(f"Comanda #{comanda['id']}\n")

        if "created" in comanda:
            fecha = datetime.datetime.strptime(comanda['created'], '%Y-%m-%d %H:%M:%S').strftime('%H:%M',)
        else:
            fecha = datetime.datetime.strftime(datetime.datetime.now(), '%H:%M')

        printer.text(fecha + "\n")

        def print_plato(plato):
            "Imprimir platos"
            printer.set(font='a', bold=False, height=2, width=2, align='left', double_height=True, double_width=False)

            # El nombre cierra siempre su propia línea; antes las líneas en blanco entre
            # sabores/OBS/ítems desperdiciaban mucho papel. Se mantienen las fuentes, se
            # sacan los \n en blanco. Ver issue #47.
            printer.text(f"{plato['cant']}) {plato['nombre']}\n")

            if 'sabores' in plato:
                for sabor in plato['sabores']:
                    printer.text(f"   - {sabor}\n")

            if 'observacion' in plato:
                printer.set(font='b', bold=False, height=2, width=2, align='left', double_height=False, double_width=False)
                printer.text(f"   OBS: {plato['observacion']}\n")

        if 'observacion' in comanda:
            printer.set(font='a', bold=True, height=2, width=2, align='center', double_height=True, double_width=True)
            printer.text(u"OBSERVACIÓN\n")
            printer.text(comanda['observacion'])
            printer.text("\n")

        if 'entradas' in comanda:
            printer.set(font='a', bold=True, height=2, width=2, align='center', double_height=True, double_width=True)
            printer.text(u"** ** ENTRADA ** **\n")
            for entrada in comanda['entradas']:
                print_plato(entrada)
            printer.text("\n")

        if 'platos' in comanda:
            printer.set(font='a', bold=True, height=2, width=2, align='center', double_height=True, double_width=True)
            printer.text(u"----- PRINCIPAL -----\n")
            for plato in comanda['platos']:
                print_plato(plato)
            printer.text("\n")

        printer.set(font='a', bold=True, height=2, width=2, align='left', double_height=True, double_width=True)
        if self.__preFillTrailer:
            self._setTrailer(escpos, self.__preFillTrailer)

        if setTrailer:
            self._setTrailer(escpos, setTrailer)   

        # volver a poner en modo ESC Bematech, temporal para testing
        # printer._raw(chr(0x1D)+chr(0xF9)+chr(0x35)+"0")

        # dejar letra chica alineada izquierda
        printer.cut()
        
        printer.buzzer(1, 1)
        
        return True
    
    def __initPrinter(self, printer):
        # set all the params printer.set(align='left', font='a', bold=False, underline=?, width=?, height=?, density=?, invert=False, smooth=?, flip=?, normal_textsize=?, double_width=?, double_height=?, custom_size=?)
        
        printer.set(align='left', font='a', bold=False, underline=False, width=1, height=1, density=9, invert=False, smooth=False, flip=False, normal_textsize=True, double_width=False, double_height=False, custom_size=False)
    
    def printArqueo(self, escpos: EscposIO, **kwargs):
        printer = escpos.printer
        
        self.__initPrinter(printer)

        encabezado: dict = kwargs.get('encabezado', None)

        if encabezado is None:
            logger.error("No hay datos suficientes para imprimir: Encabezado es obligatorio")
            return False

        totalIngresosPorVenta = 0
        ingresosEfectivo = 0
        otrosIngresos = 0

        totalEgresosPorPagos = 0
        egresosEfectivo = 0
        otrosEgresos = 0

        totalRetiros  = 0
        totalIngresos = 0

        fechaDesde = safe_parse_date(encabezado.get('fechaDesde'), '%d-%m-%Y %H:%M').strftime('%d/%m %H:%M',)
        fechaHasta = safe_parse_date(encabezado.get('fechaHasta'), '%d-%m-%Y %H:%M').strftime('%d/%m %H:%M',)
        fechaArqueo = safe_parse_date(encabezado.get('ArqueoDateTime'), '%Y-%m-%d %H:%M:%S').strftime('%d/%m/%y %H:%M',)

        # ID del arqueo: identifica de qué cierre es el papel. Se acepta en el
        # encabezado o al nivel de printArqueo; si no viene (backends viejos),
        # simplemente no se imprime la línea.
        arqueoId = encabezado.get('arqueo_id')
        if arqueoId in (None, ""):
            arqueoId = kwargs.get('arqueo_id')


        def imprimirEncabezado():            
            printer.set(font='a', height=1, bold=True, align='center')
            printer.text("ARQUEO DE CAJA")
            printer.text("\n\n")
            printer.set(font='a', height=1, bold=True, align='center')
            printer.text(f"{encabezado.get('nombreComercio', '')}")
            printer.text("\n")
            printer.set(font='a', height=1, align='center', normal_textsize=True)
            printer.text("-" * self.total_cols + "\n")
            printer.set(font='a', height=1, align='left', normal_textsize=True)
            if arqueoId not in (None, ""):
                printer.text(f"'Arqueo ID': {arqueoId}\n")
            printer.text(f"'Fecha de Cierre': {fechaArqueo}\n")
            printer.text(f"'Fecha de Turno': {fechaDesde} al {fechaHasta}\n")
            printer.text(f"'Reporte de Caja': {encabezado.get('nombreCaja', '')}\n")
            printer.text(f"'Usuario': {encabezado.get('aliasUsuario', '')}\n")
            printer.text(f"'Observación': {encabezado.get('observacion', '')}\n\n")

        def imprimirTitulo(titulo, ancho=1, alto=1):
            printer.set(font='a', height=1, bold=True, align='center')
            printer.text("-" * self.total_cols + "\n")
            printer.set(font='a', height=1, bold=True, align='center')
            printer.text(f"{titulo}\n")
            printer.set(font='a', height=1, bold=True, align='center')
            printer.text("-" * self.total_cols + "\n")

        #########   ENCABEZADO
        
        imprimirEncabezado()

        ######### INGRESOS POR VENTA

        if 'ingresosPorVentas' in kwargs:
            ingresosPorVentas = kwargs.get("ingresosPorVentas", [])
            if (len(ingresosPorVentas['detalle']) > 0) or ingresosPorVentas['otros']:
                imprimirTitulo(u"INGRESOS POR COBROS")

                printer.set(font='a', height=1, align='left', normal_textsize=True)
                for cobro in ingresosPorVentas['detalle']:
                    try:
                        importe = to_float(cobro.get('importe'))
                        printer.text(cell(cobro.get('cant'), self.cant_cols)
                                    + cell(cobro.get('tipoPago'), self.desc_cols)
                                    + "$" + pad(money(importe), self.price_cols - 1, " ", "r") + "\n")
                        totalIngresosPorVenta += importe
                        if (cobro.get('tipoPago') == 'Efectivo'):
                            ingresosEfectivo = importe
                    except Exception as e:
                        logger.error(f"[ARQUEO] fila de cobro omitida por error: {e} | data={cobro}")
                        continue

                if (ingresosPorVentas['otros']):
                    printer.text(pad("    Otros Cobros",(self.desc_cols_ext)," ", "l")
                                + "$" + pad(money(ingresosPorVentas['otros']), self.price_cols - 1," ","r") + "\n\n")
                    totalIngresosPorVenta += to_float(ingresosPorVentas['otros'])
                    otrosIngresos += to_float(ingresosPorVentas['otros'])

                printer.set(font='a', bold=True, height=1, width=1, align='left')
                printer.text(pad("    TOTAL",self.desc_cols_ext, " ", "l")
                            + "$" +  pad(f"{totalIngresosPorVenta:,.2f}", self.price_cols - 1, " ","r") + "\n\n")

        ######### EGRESOS POR PAGOS

        if 'egresosPorPagos' in kwargs:
            egresosPorPagos = kwargs.get("egresosPorPagos", []) 
            if (len(egresosPorPagos['detalle']) > 0) or egresosPorPagos['otros']:
                imprimirTitulo(u"EGRESOS POR PAGOS")

                printer.set(font='a', height=1, align='left', normal_textsize=True)
                for pago in egresosPorPagos['detalle']:
                    try:
                        importe = to_float(pago.get('importe'))
                        printer.text(cell(pago.get('cant'), self.cant_cols)
                                    + cell(pago.get('tipoPago'), self.desc_cols)
                                    + "$" + pad(money(importe), self.price_cols - 1, " ", "r") + "\n")
                        totalEgresosPorPagos += importe
                        if (pago.get('tipoPago') == 'Efectivo'):
                            egresosEfectivo = importe
                    except Exception as e:
                        logger.error(f"[ARQUEO] fila de pago omitida por error: {e} | data={pago}")
                        continue

                if (egresosPorPagos['otros']):
                    printer.text(pad("    Otros Pagos",(self.desc_cols_ext)," ", "l")
                                + "$" + pad(money(egresosPorPagos['otros']), self.price_cols - 1," ","r") + "\n\n")
                    totalEgresosPorPagos += to_float(egresosPorPagos['otros'])
                    otrosEgresos += to_float(egresosPorPagos['otros'])

                printer.set(font='a', bold=True, height=1, width=1, align='left')
                printer.text(pad("    TOTAL",self.desc_cols_ext, " ", "l")
                            + "$" +  pad(f"{totalEgresosPorPagos:,.2f}", self.price_cols - 1, " ","r") + "\n\n")



        ######### RETIROS TRASPASOS

        if ('retiros' in kwargs):
            retiros = kwargs.get("retiros", [])            
            if (len(retiros) > 0):
                #Solo imprime cuando llega retiros en el JSON

                imprimirTitulo(u"RETIROS DE CAJA")

                printer.set(font='a', height=1, align='left', normal_textsize=True)

                for retiro in retiros:
                    try:
                        monto = to_float(retiro.get('monto'))
                        fechaRetiro = safe_parse_date(retiro.get('fechaTraspaso'), '%Y-%m-%d %H:%M:%S').strftime('%d/%m/%Y %H:%M',)
                        printer.text(pad(fechaRetiro,self.desc_cols_ext, " ","l")
                                    + "$" + pad(money(monto),self.price_cols - 1," ","r") + "\n")
                        totalRetiros += monto
                    except Exception as e:
                        logger.error(f"[ARQUEO] fila de retiro omitida por error: {e} | data={retiro}")
                        continue
                    #TODO traer las observaciones del retiro
                    # if retiro['observacion']:
                    #     printer.set(font='a', height=1, bold=True, align='center'), "A", "A", 1, 1)
                    #     printer.text(retiro['observacion'])        

                printer.text("\n")
                printer.set(font='a', bold=True, height=1, width=1, align='left')
                printer.text(pad("    TOTAL",self.desc_cols_ext, " ", "l")
                            + "$" +  pad(f"{totalRetiros:,.2f}", self.price_cols - 1, " ","r") + "\n\n")

        ######### INGRESOS TRASPASOS

        if ('ingresos' in kwargs):
            ingresos = kwargs.get("ingresos", None)
            if(len(ingresos) > 0):            
                #Solo imprime cuando hay traspasos        

                imprimirTitulo(u"INGRESOS DE CAJA")

                printer.set(font='a', height=1, align='left', normal_textsize=True)

                for ingreso in ingresos:
                    try:
                        monto = to_float(ingreso.get('monto'))
                        fechaIngreso = safe_parse_date(ingreso.get('fechaTraspaso'), '%Y-%m-%d %H:%M:%S').strftime('%d/%m/%Y %H:%M',)
                        printer.text(pad(fechaIngreso,self.desc_cols_ext, " ","l")
                                    + "$" + pad(money(monto),self.price_cols - 1," ","r") + "\n")
                        totalIngresos += monto
                    except Exception as e:
                        logger.error(f"[ARQUEO] fila de ingreso omitida por error: {e} | data={ingreso}")
                        continue
                    #TODO traer observaciones de ingresos
                    # if ingreso['observacion']:
                    #     printer.set(font='a', height=1, bold=True, align='center'), "A", "A", 1, 1)
                    #     printer.text(ingreso['observacion'])

                printer.text("\n")
                printer.set(font='a', bold=True, height=1, width=1, align='left')
                printer.text(pad("    TOTAL",self.desc_cols_ext, " ", "l")
                            + "$" +  pad(f"{totalIngresos:,.2f}", self.price_cols - 1, " ","r") + "\n\n")
        
        ######### RESULTADO
        importeFinal = to_float(encabezado.get('importeFinal'))
        importeInicial = to_float(encabezado.get('importeInicial'))

        imprimirTitulo(u"RESÚMEN (Efectivo)", 1, 2)

        printer.set(font='a', height=1, align='left', normal_textsize=True)

        ingresosDict = {"Importe Inicial:"    : money(importeInicial),
                        "Ingresos por Cobros:": money(ingresosEfectivo),
                        "Ingresos de Caja:"   : money(totalIngresos),
                        "Otros Ingresos:"     : money(otrosIngresos)}

        for key in ingresosDict:
            printer.text(pad("+",self.cant_cols," ","l") + pad(key,self.desc_cols," ","l") + "$" 
                        + pad(ingresosDict[key],self.price_cols - 1 ," ","r") + "\n")
        
        printer.set(font='a', bold=True, height=1, width=1, align='left')

        sumaIngresos = (ingresosEfectivo + totalIngresos + float(encabezado['importeInicial']))
        printer.text(" " * (self.desc_cols_ext) + "$" 
                    + pad(f"{sumaIngresos:,.2f}",self.price_cols - 1, " ","r") + "\n\n")
        
        printer.set(font='a', height=1, align='left', normal_textsize=True)

        egresosDict = {"Retiros de Caja:"   :   f"{totalRetiros:,.2f}",
                       "Egresos por Pagos"  :   f"{egresosEfectivo:,.2f}",
                       "Otros Egresos"      :   f"{otrosEgresos:,.2f}",
                       "Importe Final:"     :   f"{importeFinal:,.2f}"}

        for key in egresosDict:
            printer.text(pad("-",self.cant_cols," ","l") + pad(key,self.desc_cols," ","l") + "$" 
                        + pad(egresosDict[key],self.price_cols - 1 ," ","r") + "\n")

        printer.set(font='a', bold=True, height=1, width=1, align='left') 

        sumaEgresos = (egresosEfectivo + totalRetiros + importeFinal)
        printer.text(" " * (self.desc_cols_ext) + "$" 
                    + pad(f"{sumaEgresos:,.2f}",self.price_cols - 1, " ","r") + "\n\n")
        
        printer.set(font='a', bold=True, width=2, height=1, align='left', normal_textsize=True, invert=True)

        montoSaldo = float(encabezado['diferencia'])
        if (montoSaldo < 0):
            saldo = "SOBRANTE"
        elif (montoSaldo > 0):
            saldo = "FALTANTE"
        else:
            saldo = ""
            
        printer.set(invert=False)

        printer.text(pad(f"    Saldo {saldo}", self.desc_cols_ext , " ", "l") 
                    + "$" + pad(f"{abs(montoSaldo):,.2f}",self.price_cols - 1, " ", "r"))

        ##########   FIRMA

        printer.text("\n" * 7)
        printer.set(font='a', height=1, align='center', normal_textsize=True)
        printer.text("_" * self.desc_cols + "\n")
        printer.text("Firma Responsable")
        printer.text("\n\n")
        printer.set(font='a', height=1, bold=True, align='center')
        printer.text("Reporte de Cierre de Caja\n")
        printer.text(datetime.datetime.strftime(datetime.datetime.now(), '%d/%m/%y %H:%M'))


        printer.set(font='a', height=1, align='left', normal_textsize=True)
        
        printer.cut()
        return True
