"""Páginas que la app abre en el navegador del equipo."""

from fiscalberry.common.fiscalberry_logger import getLogger
from fiscalberry.common.updater.install_kind import is_android

logger = getLogger("GUI.Enlaces")

# Google Play exige el enlace dentro de la app, además del de la ficha.
POLITICA_DE_PRIVACIDAD = "https://www.paxapos.com/privacy"


def abrir_url(url):
    """Abre la URL en el navegador del sistema. False si no se pudo."""
    try:
        if is_android():
            abierto = _abrir_en_android(url)
        else:
            import webbrowser
            abierto = webbrowser.open(url)
    except Exception as e:
        logger.error(f"Error al abrir el navegador: {e}", exc_info=True)
        abierto = False
    if not abierto:
        logger.error("No se pudo abrir el navegador con %s", url)
    return abierto


def _abrir_en_android(url):
    from jnius import autoclass

    Intent = autoclass('android.content.Intent')
    Uri = autoclass('android.net.Uri')
    intent = Intent()
    intent.setAction(Intent.ACTION_VIEW)
    intent.setData(Uri.parse(url))
    autoclass('org.kivy.android.PythonActivity').mActivity.startActivity(intent)
    return True
