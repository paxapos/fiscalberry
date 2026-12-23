# coding=utf-8
"""
Las pantallas se tienen que poder leer en un teléfono.

La pantalla de vinculación es la primera que ve cualquier usuario nuevo, y
estaba armada en dos columnas de alto fijo pensadas para una tablet. En un
teléfono de 360 dp de ancho (el más común):

  - "Usar navegador" quedaba ENCIMA del título, porque el contenido de la
    columna era más alto que el espacio fijo que tenía;
  - el botón decía "egistrando dispositivo" (texto más ancho que media pantalla);
  - arriba de todo había un rectángulo blanco: el lugar de un logo que no existe.

En la pantalla principal los dos indicadores decían "desconectado
desconectado": el nombre del canal (Socket.IO, RabbitMQ) no entraba en el
ancho y se recortaba.

Estos tests arman las pantallas reales (main.kv) a distintos tamaños y revisan
que ningún texto se encime con otro, se salga de su lugar o quede cortado.
"""

import itertools
import os

import pytest

from test_boton_servicio_android import _acomodar, pantalla_principal  # noqa: F401

TELEFONOS = [(360, 640), (320, 568), (412, 915)]
TABLETS = [(800, 1280), (1280, 800), (960, 600)]

ERROR_LARGO = ("No se pudo registrar el dispositivo en el servidor (intento 2). "
               "Reintentando en 4 s; revisá la conexión.")


@pytest.fixture
def vinculacion(pantalla_principal):  # noqa: F811
    """La pantalla de vinculación real, sin entrar en ella (no arranca hilos)."""
    from fiscalberry.ui import adopt_screen

    app, _ = pantalla_principal
    return app, adopt_screen.AdoptScreen(name="adopt")


def _se_ve(widget, pantalla):
    """Visible de verdad: ni él ni ninguno de sus contenedores está oculto."""
    w = widget
    while w is not None and w is not pantalla:
        if w.opacity == 0 or w.width <= 0 or w.height <= 0:
            return False
        w = w.parent
    return True


def _con_contenido(pantalla):
    """Los textos, botones e imágenes que el usuario ve."""
    from kivy.uix.image import Image
    from kivy.uix.label import Label

    for w in pantalla.walk():
        if not _se_ve(w, pantalla):
            continue
        if isinstance(w, Label) and w.text.strip():
            yield w
        elif isinstance(w, Image):
            yield w


def _caja(w):
    """La parte del elemento que se ve: lo que quedó deslizado fuera de una
    zona deslizable no está en pantalla."""
    from kivy.uix.scrollview import ScrollView

    x, y = w.to_window(w.x, w.y)
    x0, y0, x1, y1 = x, y, x + w.width, y + w.height
    for zona in _ancestros(w):
        if isinstance(zona, ScrollView):
            zx, zy = zona.to_window(zona.x, zona.y)
            x0, y0 = max(x0, zx), max(y0, zy)
            x1, y1 = min(x1, zx + zona.width), min(y1, zy + zona.height)
    return x0, y0, x1, y1


def _nombre(w):
    return repr(getattr(w, "text", "") or type(w).__name__)[:45]


def _encimados(pantalla):
    """Pares de elementos visibles cuyas cajas se pisan."""
    pisados = []
    for a, b in itertools.combinations(list(_con_contenido(pantalla)), 2):
        ax0, ay0, ax1, ay1 = _caja(a)
        bx0, by0, bx1, by1 = _caja(b)
        if min(ax1, bx1) - max(ax0, bx0) > 1 and min(ay1, by1) - max(ay0, by0) > 1:
            pisados.append((_nombre(a), _nombre(b)))
    return pisados


def _lo_que_ocupa_el_texto(etiqueta):
    """Tamaño del texto de la etiqueta dibujado sin recortes (respetando el
    ancho al que se parte en renglones, si la etiqueta tiene uno)."""
    from kivy.uix.label import Label

    copia = Label(text=etiqueta.text, font_size=etiqueta.font_size, bold=etiqueta.bold,
                  markup=etiqueta.markup, font_name=etiqueta.font_name,
                  line_height=etiqueta.line_height, halign=etiqueta.halign,
                  text_size=(etiqueta.text_size[0], None))
    copia.texture_update()
    return copia.texture_size


def _cortados(pantalla):
    """Textos que no entran en el lugar que tienen."""
    from kivy.uix.label import Label

    cortados = []
    for w in _con_contenido(pantalla):
        if not isinstance(w, Label):
            continue
        if w.shorten:
            # Se acorta solo con puntos suspensivos: no queda cortado al medio.
            continue
        ancho, alto = _lo_que_ocupa_el_texto(w)
        if ancho > w.width + 1 or alto > w.height + 1:
            cortados.append("%s necesita %dx%d y tiene %dx%d"
                            % (_nombre(w), ancho, alto, w.width, w.height))
    return cortados


def _fuera_de_los_costados(pantalla):
    fuera = []
    for w in _con_contenido(pantalla):
        x0, _, x1, _ = _caja(w)
        if x0 < -1 or x1 > pantalla.width + 1:
            fuera.append(_nombre(w))
    return fuera


def _revisar(pantalla):
    assert _encimados(pantalla) == []
    assert _cortados(pantalla) == []
    assert _fuera_de_los_costados(pantalla) == []


# ---------------------------------------------------------------------------
# Vinculación
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("ancho, alto", TELEFONOS + TABLETS)
def test_vinculacion_mientras_registra_y_con_un_error(vinculacion, ancho, alto):
    """El peor caso: sin conexión, con el botón "Registrando..." y el aviso."""
    _, pantalla = vinculacion
    pantalla.registrando = True
    pantalla.linkError = ERROR_LARGO

    _acomodar(pantalla, ancho, alto)

    _revisar(pantalla)


@pytest.mark.parametrize("ancho, alto", TELEFONOS + TABLETS)
def test_vinculacion_lista_para_escanear(vinculacion, ancho, alto):
    from fiscalberry.ui import main_screen

    _, pantalla = vinculacion
    pantalla.registrando = False
    pantalla.qrCodeLink = os.path.join(os.path.dirname(main_screen.__file__),
                                       "assets", "fiscalberry.png")

    _acomodar(pantalla, ancho, alto)

    _revisar(pantalla)


@pytest.mark.parametrize("ancho, alto", TELEFONOS)
def test_en_un_telefono_los_botones_usan_todo_el_ancho(vinculacion, ancho, alto):
    """En dos columnas, media pantalla no alcanza ni para el texto del botón."""
    from kivy.uix.button import Button

    _, pantalla = vinculacion
    _acomodar(pantalla, ancho, alto)

    botones = {w.text: w for w in pantalla.walk() if isinstance(w, Button)}
    assert botones["Abrir vinculación"].width > ancho * 0.7


@pytest.mark.parametrize("ancho, alto", TABLETS)
def test_en_una_tablet_el_boton_y_el_qr_van_lado_a_lado(vinculacion, ancho, alto):
    from kivy.uix.button import Button
    from kivy.uix.image import AsyncImage

    _, pantalla = vinculacion
    _acomodar(pantalla, ancho, alto)

    boton = next(w for w in pantalla.walk()
                 if isinstance(w, Button) and w.text == "Abrir vinculación")
    qr = next(w for w in pantalla.walk() if isinstance(w, AsyncImage))
    assert _caja(boton)[2] <= _caja(qr)[0], "el botón a la izquierda del QR"


def test_sin_logo_no_queda_un_rectangulo_blanco(vinculacion):
    """Una imagen sin archivo se dibuja como un bloque blanco."""
    from kivy.uix.image import Image

    _, pantalla = vinculacion
    _acomodar(pantalla, 360, 640)

    sin_archivo = [w for w in pantalla.walk()
                   if isinstance(w, Image) and not w.source and _se_ve(w, pantalla)]
    assert sin_archivo == []


def test_en_un_telefono_sin_qr_todavia_no_hay_media_pantalla_en_blanco(vinculacion):
    """Mientras el dispositivo no está registrado no hay QR para mostrar: el
    botón de verificar se tiene que ver sin deslizar."""
    from kivy.uix.button import Button

    _, pantalla = vinculacion
    pantalla.registrando = True
    pantalla.linkError = ERROR_LARGO
    pantalla.qrCodeLink = ""
    _acomodar(pantalla, 360, 640)

    verificar = next(w for w in pantalla.walk()
                     if isinstance(w, Button) and "Verificar" in w.text)
    _, abajo, _, arriba = _caja(verificar)
    assert 0 <= abajo and arriba <= 640
    _revisar(pantalla)


def test_en_un_telefono_chico_se_llega_a_todo_deslizando(vinculacion):
    """Si no entra en la pantalla, que se pueda deslizar: nada inalcanzable."""
    from kivy.uix.scrollview import ScrollView

    _, pantalla = vinculacion
    pantalla.linkError = ERROR_LARGO
    _acomodar(pantalla, 320, 480)

    deslizables = [w for w in pantalla.walk() if isinstance(w, ScrollView)]
    assert len(deslizables) == 1
    contenido = deslizables[0].children[0]
    hojas = [w for w in _con_contenido(pantalla)]
    assert hojas and all(contenido in _ancestros(w) for w in hojas)
    _revisar(pantalla)


def _ancestros(w):
    resultado = []
    while w.parent is not None and w.parent is not w:
        w = w.parent
        resultado.append(w)
    return resultado


# ---------------------------------------------------------------------------
# Principal
# ---------------------------------------------------------------------------

# Lo más largo que puede decir cada conexión.
CONEXIONES = [("conectado", "conectada", "ok"),
              ("reintenta en 300 s", "esperando al servidor", "warn"),
              ("sin servicio", "sin servicio", "error")]


@pytest.mark.parametrize("ancho, alto", TELEFONOS + TABLETS)
@pytest.mark.parametrize("servidor, impresion, nivel", CONEXIONES)
def test_en_la_principal_se_lee_como_esta_cada_conexion(pantalla_principal,  # noqa: F811
                                                       ancho, alto, servidor, impresion,
                                                       nivel):
    """Dos "desconectado" sin nombre no le dicen nada a nadie."""
    from kivy.uix.label import Label

    app, pantalla = pantalla_principal
    app.servidor_texto, app.impresion_texto = servidor, impresion
    app.servidor_nivel = app.impresion_nivel = nivel
    app.service_toggle_available = False        # como en Android
    _acomodar(pantalla, ancho, alto)

    conexiones = [w.text for w in pantalla.walk() if isinstance(w, Label)
                  and ("Servidor[" in w.text or "Cola de impresión" in w.text)]
    assert len(conexiones) == 2
    assert servidor in conexiones[0] + conexiones[1]
    assert impresion in conexiones[0] + conexiones[1]
    _revisar(pantalla)


AVISO_LARGO = ("Este equipo tiene a Fiscalberry restringida y no la deja imprimir. "
               "Tocá el botón, entrá a Batería y elegí «Sin restricciones».")


def test_sin_aviso_de_android_no_queda_un_hueco_ni_un_boton_tocable(pantalla_principal):  # noqa: F811
    from kivy.uix.button import Button

    app, pantalla = pantalla_principal
    app.salud_mensaje = app.salud_boton = ""
    _acomodar(pantalla)

    aviso = pantalla.ids.aviso_de_salud
    assert aviso.height == 0 and aviso.opacity == 0
    assert all(b.disabled for b in aviso.walk(restrict=True) if isinstance(b, Button))


@pytest.mark.parametrize("ancho, alto", TELEFONOS + TABLETS)
def test_el_aviso_de_android_se_ve_arriba_sin_deslizar(pantalla_principal,  # noqa: F811
                                                      ancho, alto):
    """Es lo que frena la impresión con la app cerrada: no puede quedar abajo."""
    from kivy.uix.button import Button

    app, pantalla = pantalla_principal
    app.salud_mensaje, app.salud_boton = AVISO_LARGO, "Abrir ajustes"
    app.status_level, app.status_message = "error", "El servicio de impresión no está corriendo"
    app.status_detail = "Se vuelve a iniciar en 240 s."
    app.service_toggle_available = False
    _acomodar(pantalla, ancho, alto)

    boton = next(w for w in pantalla.walk() if isinstance(w, Button)
                 and w.text == "Abrir ajustes")
    x0, abajo, x1, arriba = _caja(boton)
    assert arriba - abajo >= 40, "se tiene que poder tocar con el dedo"
    assert abajo >= alto / 2, "en la mitad de arriba de la pantalla"
    assert not boton.disabled
    _revisar(pantalla)


def _avisos_de_android():
    from fiscalberry.ui import salud_en_pantalla

    return [(mensaje.format(impresora="Impresora de la cocina del fondo"), boton)
            for mensaje, boton in salud_en_pantalla.TEXTOS.values()]


@pytest.mark.parametrize("ancho, alto", TELEFONOS + TABLETS)
@pytest.mark.parametrize("mensaje, boton", _avisos_de_android())
def test_cada_aviso_de_android_entra_entero(pantalla_principal,  # noqa: F811
                                            ancho, alto, mensaje, boton):
    app, pantalla = pantalla_principal
    app.salud_mensaje, app.salud_boton = mensaje, boton
    app.service_toggle_available = False
    _acomodar(pantalla, ancho, alto)

    _revisar(pantalla)


LOCAL_LARGO = "Parrilla y Restaurante Don Julio del Centro - Sucursal Avenida del Libertador"
ALIAS_LARGO = "caja principal de la planta baja"


@pytest.mark.parametrize("ancho, alto", TELEFONOS + TABLETS)
def test_un_local_de_nombre_largo_no_se_encima_con_lo_de_arriba_ni_con_los_botones(
        pantalla_principal, ancho, alto):  # noqa: F811
    """El renglón del local tenía un alto fijo de un renglón: con un nombre
    largo ocupaba dos o tres y pisaba las conexiones y la botonera."""
    app, pantalla = pantalla_principal
    app.siteName, app.siteAlias = LOCAL_LARGO, ALIAS_LARGO
    app.service_toggle_available = False
    _acomodar(pantalla, ancho, alto)

    _revisar(pantalla)


@pytest.mark.parametrize("ancho, alto", [(360, 640)] + TABLETS)
def test_el_boton_que_dice_que_se_esta_deteniendo_entra_en_su_lugar(
        pantalla_principal, ancho, alto):  # noqa: F811
    """En escritorio, con los tres botones a la vista."""
    app, pantalla = pantalla_principal
    app.service_toggle_available = True
    app.printer_wizard_available = True
    app.deteniendo_servicio = True
    app.status_level, app.status_message = "warn", "Deteniendo el servicio…"
    app.status_detail = "Si se está imprimiendo un ticket, espera a que termine."
    _acomodar(pantalla, ancho, alto)

    _revisar(pantalla)


def test_con_aviso_y_problema_de_impresora_en_un_telefono_chico_se_llega_a_los_botones(
        pantalla_principal):  # noqa: F811
    """Todo junto no entra en 320x480: se desliza, nada queda encimado."""
    from kivy.uix.scrollview import ScrollView

    app, pantalla = pantalla_principal
    app.salud_mensaje, app.salud_boton = AVISO_LARGO, "Abrir ajustes"
    app.status_level, app.status_message = "error", "No está imprimiendo"
    app.printer_problem_title = "La impresora no responde"
    app.printer_problem_message = "Fijate que esté prendida y con el cable puesto."
    app.printer_problem_hint = "Impresora: Cocina · desde hace 3 min"
    _acomodar(pantalla, 320, 480)

    zona = next(w for w in pantalla.walk() if isinstance(w, ScrollView))
    contenido = zona.children[0]
    assert contenido.height > 480
    assert all(contenido in _ancestros(w) for w in _con_contenido(pantalla))
    assert _encimados(pantalla) == []
    assert _cortados(pantalla) == []


# ---------------------------------------------------------------------------
# Logs
# ---------------------------------------------------------------------------

# Donde queda el log en un teléfono: una ruta larga, que no entra en un renglón.
RUTA_EN_ANDROID = ("/data/user/0/com.paxapos.fiscalberry/files/.config/Fiscalberry/"
                   "logs/fiscalberry.log")


@pytest.fixture
def logs(pantalla_principal, monkeypatch):  # noqa: F811
    """La pantalla de logs real, con un log de mentira."""
    from fiscalberry.ui import log_screen

    monkeypatch.setattr(log_screen, "getLogFilePath", lambda: RUTA_EN_ANDROID)
    monkeypatch.setattr(log_screen, "readLogTail", lambda path=None: "\n".join(
        "2026-12-04 22:00:%02d INFO una línea de log bastante larga, número %d" % (i, i)
        for i in range(40)))
    app, _ = pantalla_principal
    pantalla = log_screen.LogScreen(name="logs")
    pantalla.update_logs(0)
    return app, pantalla


@pytest.mark.parametrize("ancho, alto", TELEFONOS + TABLETS)
@pytest.mark.parametrize("en_android", [True, False])
def test_en_los_logs_no_queda_nada_cortado(logs, ancho, alto, en_android):
    """En un teléfono de 360 dp el título decía "ogs en Tiempo Rea": los dos
    botones del encabezado le dejaban 100 dp y necesita 151."""
    _, pantalla = logs
    pantalla.en_android = en_android

    _acomodar(pantalla, ancho, alto)

    _revisar(pantalla)


def test_la_ruta_del_log_muestra_el_final_cuando_no_entra(logs):
    """De una ruta larga lo que sirve es el final (el nombre del archivo)."""
    from kivy.uix.label import Label

    _, pantalla = logs
    _acomodar(pantalla, 360, 640)

    ruta = next(w for w in pantalla.walk()
                if isinstance(w, Label) and w.text == RUTA_EN_ANDROID)
    assert ruta.shorten and ruta.shorten_from == "left"


def test_en_android_el_boton_de_los_logs_es_compartir(logs):
    """"Abrir archivo" en un teléfono no hacía nada: no hay con qué abrir un
    archivo de la carpeta privada de la app."""
    from test_boton_servicio_android import _botones

    _, pantalla = logs
    pantalla.en_android = True
    _acomodar(pantalla)

    assert "Compartir" in _botones(pantalla)
    assert "Abrir archivo" not in _botones(pantalla)


def test_en_la_pc_el_boton_de_los_logs_sigue_abriendo_el_archivo(logs):
    from test_boton_servicio_android import _botones

    _, pantalla = logs
    assert pantalla.en_android is False
    _acomodar(pantalla)

    assert "Abrir archivo" in _botones(pantalla)
    assert "Compartir" not in _botones(pantalla)
