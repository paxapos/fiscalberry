# coding=utf-8
"""
En Android la pantalla gira como el resto del equipo.

El APK permite las cuatro orientaciones (ver tests/test_orientacion_del_apk.py)
y quien pide una al sistema es SDL, al crear la ventana. El SDL 2.28 del APK de
GitHub Releases pide «según el sensor» (FULL_SENSOR): la app gira con el sensor
aunque el equipo tenga el giro bloqueado. En un equipo de mostrador, donde el
giro se bloquea justamente porque el sensor no dice cómo está puesta la
pantalla, la app podía quedar de costado mientras todo lo demás se ve bien.

Acá se pide «como el equipo» (FULL_USER): con el giro automático gira, con el
giro bloqueado se queda como lo dejaron. Es lo que ya pide solo el SDL 2.30 de
la variante de Google Play.
"""

from fiscalberry.common.fiscalberry_logger import getLogger

logger = getLogger("GUI.Giro")

# android.content.pm.ActivityInfo.SCREEN_ORIENTATION_FULL_USER
COMO_EL_EQUIPO = 13

# Lo busca build_tools/probar_en_emulador.sh en logcat.
GIRA_COMO_EL_EQUIPO = "La pantalla gira como el resto del equipo"


def _actividad():
    from jnius import autoclass

    return autoclass("org.kivy.android.PythonActivity").mActivity


def girar_como_el_equipo(actividad=_actividad):
    """
    Le pide a Android la orientación «como el equipo». Devuelve si quedó pedida.

    Hay que llamarla con la ventana ya creada: SDL pide la suya al crearla, y si
    esta va antes la pisa. Se puede llamar desde el hilo de Kivy, que es el
    mismo desde el que la pide SDL. Nunca lanza: si no se puede, la pantalla
    queda como la dejó SDL.
    """
    try:
        activity = actividad()
        if activity is None:
            return False
        pedia = activity.getRequestedOrientation()
        if pedia != COMO_EL_EQUIPO:
            activity.setRequestedOrientation(COMO_EL_EQUIPO)
        logger.info(f"{GIRA_COMO_EL_EQUIPO} (pedía la orientación {pedia}).")
        return True
    except ImportError:
        return False  # Escritorio
    except Exception as e:
        logger.warning(f"No se pudo pedir que la pantalla gire como el equipo: {e}")
        return False
