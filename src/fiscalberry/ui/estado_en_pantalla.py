# coding=utf-8
"""
Qué muestra la pantalla principal sobre el servicio de impresión.

Recibe el estado tal como lo publica el servicio (ver
docs/conexion-y-estado-del-servicio.md) y lo pasa a palabras para quien está
en la caja: un nivel (verde, ámbar, rojo), una frase, un detalle y el estado
de cada una de las dos conexiones. No toca Kivy ni lee nada: la pantalla le
pasa el estado y aplica lo que devuelve.

Reglas:
  - Verde solo con Socket.IO conectado Y MQTT conectado y suscripto. Los
    trabajos llegan por MQTT: con MQTT caído no se imprime aunque el servidor
    responda.
  - Conectando o esperando el próximo intento es ámbar, con los segundos que
    faltan. Rojo es que no hay nada conectado y ya falló al menos un intento.
  - Sin internet y "el servicio no está corriendo" tienen su propio mensaje.
  - Un problema de impresora tapa todo lo demás: si el ticket no sale, eso es
    lo único que importa en la caja.
  - Si quedaron tickets que no salieron y no hay ningún problema activo, no es
    verde: se avisa, con los botones para imprimirlos o descartarlos.
"""

import math
import time
from collections import namedtuple

from fiscalberry.common.printer_health import resumen_para_pantalla

OK = "ok"
ATENCION = "warn"
PROBLEMA = "error"

# Por qué no hay estado del servicio.
INICIANDO = "iniciando"   # recién pedido: todavía no publicó nada
CAIDO = "caido"           # debería estar corriendo y no publica
DETENIENDO = "deteniendo" # pidieron detenerlo y todavía no terminó (escritorio)
DETENIDO = "detenido"     # lo detuvieron desde esta pantalla (escritorio)

Canal = namedtuple("Canal", "texto nivel")
Resumen = namedtuple(
    "Resumen",
    "nivel mensaje detalle servidor impresion "
    "problema_titulo problema_mensaje problema_aviso pendientes",
    defaults=(0,))

LISTO = "Listo para imprimir"
NO_IMPRIME = "No está imprimiendo"


def _resumen(nivel, mensaje, detalle, servidor, impresion, problema=None,
             no_imprime=False, pendientes=0):
    titulo, texto, aviso = problema or ("", "", "")
    if no_imprime:
        nivel, mensaje, detalle = PROBLEMA, NO_IMPRIME, ""
    elif titulo and nivel == OK:
        nivel, mensaje = ATENCION, titulo
    return Resumen(nivel, mensaje, detalle, servidor, impresion, titulo, texto, aviso,
                   pendientes)


def _segundos(proximo_intento_en, atraso):
    """Segundos enteros hasta el próximo intento, o None si ya debería estar intentando."""
    if not isinstance(proximo_intento_en, (int, float)):
        return None
    restante = proximo_intento_en - atraso
    return int(math.ceil(restante)) if restante > 0 else None


def _reintento(segundos):
    return f"reintenta en {segundos} s" if segundos else "reintentando…"


def _nuevo_intento(segundos):
    return f"Nuevo intento en {segundos} s." if segundos else "Reintentando…"


def resumir(estado, ahora=None):
    """El `Resumen` para un estado publicado por el servicio."""
    ahora = time.time() if ahora is None else ahora
    ts = estado.get("ts")
    # Lo que pasó desde que se escribió: el archivo se renueva cada 5 s.
    atraso = max(0.0, ahora - ts) if isinstance(ts, (int, float)) else 0.0

    sio = estado.get("sio") or {}
    mqtt = estado.get("mqtt") or {}
    sio_conectado = bool(sio.get("conectado"))
    estado_mqtt = mqtt.get("estado") or "detenido"
    mqtt_conectado = estado_mqtt == "conectado"
    # Suscripto no alcanza: si al servicio le falta algo para recibir (la cola
    # sin enlazar) lo deja dicho en `ultimo_error` y no llega ninguna comanda.
    mqtt_recibe = mqtt_conectado and not mqtt.get("ultimo_error")
    fase = estado.get("fase")

    sio_en = _segundos(sio.get("proximo_intento_en"), atraso)
    mqtt_en = _segundos(mqtt.get("proximo_intento_en"), atraso)
    # Ya falló un intento y todavía no volvió: no es el arranque.
    sio_fallo = bool(sio.get("ultimo_error")) or fase == "reintentando"

    if sio_conectado:
        servidor = Canal("conectado", OK)
    elif sio_fallo:
        servidor = Canal(_reintento(sio_en), ATENCION)
    else:
        servidor = Canal("conectando…", ATENCION)

    if mqtt_recibe:
        impresion = Canal("conectada", OK)
    elif mqtt_conectado:
        impresion = Canal("preparando la cola…", ATENCION)
    elif estado_mqtt == "conectando":
        impresion = Canal("conectando…", ATENCION)
    elif estado_mqtt == "esperando":
        impresion = Canal(_reintento(mqtt_en), ATENCION)
    elif sio_conectado:
        # MQTT se conecta con los datos que manda el servidor al conectar.
        impresion = Canal("esperando al servidor", ATENCION)
    else:
        impresion = Canal("sin conexión", ATENCION if not sio_fallo else PROBLEMA)

    pendientes = estado.get("pending_jobs") or 0
    try:
        problema = resumen_para_pantalla(estado.get("printer_problems") or [], pendientes,
                                         estado.get("failed_jobs") or 0)
    except Exception:
        problema = None

    if sio_conectado and mqtt_recibe:
        nivel, mensaje, detalle = OK, LISTO, ""
    elif mqtt_conectado and not mqtt_recibe:
        nivel, mensaje = ATENCION, "Conectando la impresión…"
        detalle = "Todavía no llegan comandas. Se sigue intentando solo."
    elif estado.get("red") is False:
        nivel, mensaje = PROBLEMA, "Sin internet"
        detalle = "Revisá el wifi o la red de este equipo. Se vuelve a conectar solo."
    elif sio_conectado:
        nivel, mensaje = ATENCION, "Conectando la impresión…"
        detalle = _nuevo_intento(mqtt_en) if estado_mqtt == "esperando" else ""
    elif mqtt_conectado:
        nivel, mensaje = ATENCION, "Reconectando con el servidor…"
        detalle = "Las comandas se siguen imprimiendo."
    elif sio_fallo:
        nivel, mensaje = PROBLEMA, "Sin conexión con el servidor"
        detalle = _nuevo_intento(sio_en)
    elif fase == "iniciando":
        nivel, mensaje, detalle = ATENCION, "Iniciando…", ""
    elif fase == "registrando":
        nivel, mensaje, detalle = ATENCION, "Registrando el equipo…", ""
    else:
        nivel, mensaje, detalle = ATENCION, "Conectando…", ""

    return _resumen(nivel, mensaje, detalle, servidor, impresion, problema,
                    no_imprime=bool(problema and estado.get("printer_problems")),
                    pendientes=pendientes)


def sin_servicio(motivo, reinicio_en=None):
    """El `Resumen` cuando el servicio no publica estado."""
    if motivo == INICIANDO:
        canal = Canal("iniciando…", ATENCION)
        return _resumen(ATENCION, "Iniciando el servicio de impresión…", "", canal, canal)

    if motivo == DETENIENDO:
        canal = Canal("deteniendo…", ATENCION)
        return _resumen(ATENCION, "Deteniendo el servicio…",
                        "Si se está imprimiendo un ticket, espera a que termine.",
                        canal, canal)

    if motivo == DETENIDO:
        canal = Canal("detenido", PROBLEMA)
        return _resumen(PROBLEMA, "Servicio detenido",
                        "Tocá «Iniciar servicio» para volver a imprimir.", canal, canal)

    canal = Canal("sin servicio", PROBLEMA)
    segundos = _segundos(reinicio_en, 0)
    detalle = (f"Se vuelve a iniciar en {segundos} s." if segundos
               else "Se está volviendo a iniciar…")
    return _resumen(PROBLEMA, "El servicio de impresión no está corriendo", detalle,
                    canal, canal)
