# coding=utf-8
"""
El servicio de Android cuando Android lo vuelve a levantar por su cuenta, y la
notificación con la que corre.

El servicio de impresión es "sticky": si su proceso muere (falta de memoria, un
error), Android lo reinicia solo, sin que nadie abra la app. De ese reinicio se
ocupa FiscalberryService.java:

1. python-for-android lo arranca igual que cuando lo inicia la app. En un
   equipo sin vincular el servicio quedaba entonces "esperando la vinculación"
   para siempre, con su notificación fija: justo lo que se evita al prender el
   equipo (ver test_servicio_android_arranque.py). Un reinicio de Android se
   marca como iniciado por el sistema.

2. Desde Android 12 una app en segundo plano no puede pasar un servicio a
   primer plano, salvo excepciones (el reinicio de Android tras morir el
   proceso es una). Si dice que no, terminaba en una excepción sin atender: la
   app se cerraba con error, Android reintentaba y se volvía a cerrar. El
   servicio se detiene sin error y no arranca Python. Pero no en silencio:
   muestra "Fiscalberry no está imprimiendo", con el botón «Reanudar», y deja
   anotado el rechazo, para que la app pueda explicar qué pasó.

Y de la notificación del servicio: la arma Java desde el primer momento, por
el canal de Fiscalberry y de manera que tocarla abra la app. Antes aparecía
primero la de relleno de python-for-android (vacía cuando lo reinicia Android)
y Python la reemplazaba después; en Android 7 ni siquiera la reemplazaba.

Es Java: se prueba con las clases reales contra dobles de Android y de
python-for-android (ver soporte_java_android.py). Sin JDK estos tests se saltean.
"""

import os
import re
import time

import pytest

import soporte_java_android as soporte

SERVICIO_PY = os.path.join(soporte.RAIZ, "src", "fiscalberry", "android", "app", "service.py")


def _iniciado_por_el_sistema():
    """La palabra con que Python reconoce un arranque del sistema, leída del
    fuente: importar el módulo del servicio arrastra todas las dependencias de
    la app, y estos tests también corren en el workflow que compila el APK,
    que instala lo mínimo."""
    with open(SERVICIO_PY, encoding="utf-8") as fuente:
        return re.search(r'^INICIADO_POR_EL_SISTEMA = "([^"]+)"$', fuente.read(), re.M).group(1)


pytestmark = pytest.mark.skipif(not soporte.JDK, reason="hace falta un JDK (javac y java)")


@pytest.fixture
def equipo(tmp_path):
    return soporte.Equipo(tmp_path)


def _servicio(equipo, caso, api=36):
    """Lo que hizo el servicio, en orden (lo que imprime PruebaServicio)."""
    return soporte.correr("PruebaServicio", equipo.archivos, api, caso)


def _primer_plano(pasos):
    return [paso for paso in pasos if paso.startswith("primer plano")]


def _avisos(pasos):
    return [paso for paso in pasos if paso.startswith("notificacion id=")]


# ---------------------------------------------------------------------------
# Arranque y reinicio
# ---------------------------------------------------------------------------

def test_iniciado_por_la_app_arranca_como_siempre(equipo):
    pasos = _servicio(equipo, "app")

    assert "argumento=" in pasos
    assert len(_primer_plano(pasos)) == 1 and "python" in pasos
    assert "stopSelf" not in pasos


def test_un_reinicio_de_android_cuenta_como_iniciado_por_el_sistema(equipo):
    pasos = _servicio(equipo, "reinicio")

    assert "argumento=" + _iniciado_por_el_sistema() in pasos
    assert "python" in pasos


def test_la_palabra_del_arranque_del_sistema_es_la_misma_que_en_python():
    """El servicio y el receptor de arranque la toman de un solo lugar."""
    assert ('INICIADO_POR_EL_SISTEMA = "%s"' % _iniciado_por_el_sistema()
            in soporte.fuente("Arranque.java"))
    for archivo in ("FiscalberryService.java", "BootReceiver.java", "Vigia.java"):
        assert '"%s"' % _iniciado_por_el_sistema() not in soporte.fuente(archivo), archivo


@pytest.mark.parametrize("caso", ["app", "reinicio"])
def test_el_equipo_no_se_duerme_mientras_arranca_python(equipo, caso):
    """Con la pantalla apagada y sin nadie que retenga la CPU, el equipo se
    dormía a mitad del arranque: en Android 7 tardó tres minutos en volver a
    imprimir. Con vencimiento: después la retiene Python, si está vinculado."""
    pasos = _servicio(equipo, caso)

    candado, = [paso for paso in pasos if paso.startswith("candado ")]
    assert candado == "candado Fiscalberry:Arranque tipo=1 ms=180000"
    assert pasos.index(candado) < pasos.index(_primer_plano(pasos)[0]) < pasos.index("python")


def test_sin_poder_retener_la_cpu_el_servicio_arranca_igual(equipo):
    assert "python" in _servicio(equipo, "reinicio-sin-candado")


# ---------------------------------------------------------------------------
# La notificación del servicio
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("caso", ["app", "reinicio"])
def test_la_notificacion_del_servicio_es_la_de_fiscalberry_desde_el_arranque(equipo, caso):
    """Nunca la de relleno de python-for-android."""
    pasos = _servicio(equipo, caso)

    notificacion, = _primer_plano(pasos)
    # El canal y el número que usa Python para cambiarle el texto después.
    assert "id=1 canal=fiscalberry_service " in notificacion
    assert "fija=true" in notificacion and "icono=true" in notificacion
    assert "texto=Fiscalberry / " in notificacion
    assert "python-for-android" not in notificacion


def test_tocar_la_notificacion_abre_la_app(equipo):
    """Con la pantalla de inicio del paquete: si la app ya está abierta la trae
    al frente en vez de arrancarla de nuevo."""
    notificacion, = _primer_plano(_servicio(equipo, "app"))

    assert "abre=com.paxapos.fiscalberry" in notificacion
    assert "inmutable=true" in notificacion, "Android 12+ exige declararlo"


def test_el_canal_del_servicio_es_silencioso(equipo):
    """Es una notificación fija: no tiene que sonar ni asomarse."""
    pasos = _servicio(equipo, "app")

    assert "canal fiscalberry_service importancia=2" in pasos
    assert pasos.index("canal fiscalberry_service importancia=2") < pasos.index(
        _primer_plano(pasos)[0])
    assert "suena id=1" not in pasos


def test_se_borra_el_canal_de_relleno_que_dejaban_las_versiones_anteriores(equipo):
    """Quedaba en los ajustes de notificaciones de la app como "Background
    Service1", al lado del de Fiscalberry."""
    assert "canal borrado org.kivy.p4a1" in _servicio(equipo, "app")


@pytest.mark.parametrize("api", [24, 25])
def test_en_android_7_la_notificacion_no_usa_canales(equipo, api):
    """Los canales son de Android 8. En 7 va con prioridad baja, que es lo que
    hace las veces de canal silencioso."""
    pasos = _servicio(equipo, "app", api=api)

    notificacion, = _primer_plano(pasos)
    assert "id=1 canal=null prioridad=-1 " in notificacion
    assert not any(paso.startswith("canal") for paso in pasos)
    assert "suena id=1" not in pasos
    assert "python" in pasos


# ---------------------------------------------------------------------------
# Android no lo deja pasar a primer plano
# ---------------------------------------------------------------------------

def test_si_android_no_lo_deja_pasar_a_primer_plano_se_detiene_sin_error(equipo):
    """El proceso de prueba termina bien (código 0): la excepción no se escapa."""
    pasos = _servicio(equipo, "reinicio-denegado")

    assert "stopSelf" in pasos
    assert _primer_plano(pasos) == []
    assert "python" not in pasos


def test_python_no_arranca_antes_de_saber_si_android_dejo(equipo):
    """python-for-android lanza el hilo de Python y recién después pide el
    primer plano. Si el hilo llegara antes que la respuesta, Python arrancaría
    en un servicio que se está por detener: alcanza a borrar lo que quedó
    anotado del rechazo, y muere a los pocos milisegundos."""
    equipo.vincular()

    pasos = _servicio(equipo, "reinicio-denegado-tarde")

    assert "python" not in pasos
    assert "stopSelf" in pasos
    assert equipo.rechazo()["origen"] == "servicio"


@pytest.mark.parametrize("caso", ["app", "reinicio"])
def test_python_arranca_con_el_servicio_ya_en_primer_plano(equipo, caso):
    pasos = _servicio(equipo, caso)

    assert pasos.index(_primer_plano(pasos)[0]) < pasos.index("python")


def test_si_android_no_lo_deja_avisa_que_no_esta_imprimiendo(equipo):
    equipo.vincular()

    pasos = _servicio(equipo, "reinicio-denegado")

    aviso, = _avisos(pasos)
    assert "id=2 canal=fiscalberry_avisos " in aviso
    assert "texto=Fiscalberry no está imprimiendo / Tocá «Reanudar» para volver a imprimir." in aviso
    assert "abre=com.paxapos.fiscalberry" in aviso
    assert "stopSelf" in pasos


def test_volver_a_pedirlo_con_el_servicio_en_primer_plano_no_toca_la_notificacion(equipo):
    """Python ya le cambió el texto: publicarla de nuevo diría "Iniciando…"."""
    pasos = _servicio(equipo, "app-dos-veces")

    assert len(_primer_plano(pasos[:pasos.index("-- otra vez")])) == 1
    assert _primer_plano(pasos[pasos.index("-- otra vez"):]) == []


def test_volver_a_pedirlo_sin_el_primer_plano_lo_pide_de_nuevo(equipo):
    """Con «Reanudar», por ejemplo. Android cierra con error al servicio que no
    contesta el pedido; y si ya le sacaron la restricción, queda bien."""
    equipo.vincular()

    pasos = _servicio(equipo, "app-restringida-y-se-arregla")

    assert len(_primer_plano(pasos[pasos.index("-- otra vez"):])) == 1
    assert pasos.count("python") == 1


def test_si_android_no_lo_deja_queda_anotado_al_lado_del_estado(equipo):
    equipo.vincular()
    antes = time.time()

    _servicio(equipo, "reinicio-denegado")

    rechazo = equipo.rechazo()
    assert rechazo["origen"] == "servicio"
    assert antes - 1 <= rechazo["ts"] <= time.time() + 1
    assert "not allowed" in rechazo["motivo"]


def test_en_un_equipo_sin_vincular_el_rechazo_no_avisa_nada(equipo):
    """No se esperaba que imprimiera."""
    pasos = _servicio(equipo, "reinicio-denegado")

    assert _avisos(pasos) == []
    assert equipo.rechazo() is None
    assert "stopSelf" in pasos


@pytest.mark.parametrize("api", [24, 25])
def test_en_android_7_el_aviso_tampoco_usa_canales(equipo, api):
    equipo.vincular()

    pasos = _servicio(equipo, "reinicio-denegado", api=api)

    aviso, = _avisos(pasos)
    assert "id=2 canal=null prioridad=1 " in aviso
    assert not any(paso.startswith("canal") for paso in pasos)
    # Sin canales, que suene lo pide la propia notificación.
    assert "suena id=2" in pasos


def test_cuando_arranca_bien_no_queda_un_rechazo_nuevo(equipo):
    equipo.vincular()

    _servicio(equipo, "reinicio")

    assert equipo.rechazo() is None


# ---------------------------------------------------------------------------
# Android ignora el paso a primer plano sin decir nada
# ---------------------------------------------------------------------------
# Con la batería de la app en "Restringida" (Android 9+) startForeground() no
# lanza ningún error: Android lo ignora y el servicio queda como uno común, que
# cierra apenas la app deja de estar a la vista.

@pytest.mark.parametrize("caso", ["app-restringida", "reinicio-restringido"])
@pytest.mark.parametrize("api", [28, 36])
def test_si_android_ignora_el_primer_plano_queda_anotado(equipo, caso, api):
    equipo.vincular()

    pasos = _servicio(equipo, caso, api=api)

    assert "Android ignoró Service.startForeground()" in pasos
    assert _primer_plano(pasos) == []
    rechazo = equipo.rechazo()
    assert rechazo["origen"] == "servicio"
    assert "ignoró" in rechazo["motivo"] and "Restringida" in rechazo["motivo"]


def test_si_android_ignora_el_primer_plano_el_servicio_sigue(equipo):
    """Mientras la app esté a la vista, imprime: detenerlo sería pasar de
    andar mal a no andar. Tampoco se muestra el aviso de que no se imprime,
    que en ese momento sería mentira: lo explica la pantalla."""
    equipo.vincular()

    pasos = _servicio(equipo, "app-restringida")

    assert "python" in pasos
    assert "stopSelf" not in pasos
    assert _avisos(pasos) == []


def test_en_un_equipo_sin_vincular_el_primer_plano_ignorado_no_anota_nada(equipo):
    pasos = _servicio(equipo, "app-restringida")

    assert "python" in pasos
    assert equipo.rechazo() is None


def test_si_android_no_informa_sus_servicios_el_arranque_se_da_por_bueno(equipo):
    """Solo se anota un rechazo cuando Android dice que el servicio no quedó
    en primer plano; que no conteste no alcanza para alarmar a nadie."""
    equipo.vincular()

    pasos = _servicio(equipo, "app-sin-lista-de-servicios")

    assert len(_primer_plano(pasos)) == 1 and "python" in pasos
    assert equipo.rechazo() is None
