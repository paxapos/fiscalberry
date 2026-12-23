# coding=utf-8
"""
El aviso de la pantalla principal cuando Android puede frenar la impresión.

`fiscalberry.android.salud` dice qué problemas hay; acá está la frase que lee
quien está en la caja y el texto del botón que lleva al ajuste que lo arregla.
Se muestra un solo aviso por vez, el del problema más grave.
"""

from collections import namedtuple

from fiscalberry.android import salud

Aviso = namedtuple("Aviso", "problema mensaje boton")
SIN_AVISO = Aviso("", "", "")

# problema -> (frase, botón). La frase dice qué pasa y qué hay que hacer; la de
# batería explica para qué es el permiso ANTES de que se abra el diálogo del
# sistema, que recién aparece cuando tocan el botón.
TEXTOS = {
    salud.SEGUNDO_PLANO: (
        "Este equipo tiene a Fiscalberry restringida y no la deja imprimir. "
        "Tocá el botón, entrá a Batería y elegí «Sin restricciones».",
        "Abrir ajustes"),
    salud.BATERIA: (
        "Para que las comandas sigan saliendo con la pantalla apagada o la app "
        "cerrada, Fiscalberry necesita funcionar sin ahorro de batería.",
        "Permitir"),
    salud.ARRANQUE_RECHAZADO: (
        "Android frenó la impresión mientras Fiscalberry estaba cerrada. "
        "Tocá el botón y revisá que la batería quede «Sin restricciones».",
        "Revisar"),
    salud.NOTIFICACIONES: (
        "Las notificaciones de Fiscalberry están apagadas: si la impresión se "
        "detiene, no te vas a enterar.",
        "Activar"),
}

NO_SE_PUDO_ABRIR = ("No se pudo abrir el ajuste. Buscalo en Ajustes → Aplicaciones → "
                    "Fiscalberry.")


def aviso_de(problemas):
    """El aviso para una lista de problemas ordenada por gravedad."""
    for problema in problemas or []:
        if problema in TEXTOS:
            mensaje, boton = TEXTOS[problema]
            return Aviso(problema, mensaje, boton)
    return SIN_AVISO


def aviso_para(lectura):
    """El aviso para una lectura de `salud.leer_salud()`."""
    return aviso_de(salud.problemas(lectura))
