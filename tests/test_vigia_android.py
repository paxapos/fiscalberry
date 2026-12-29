# coding=utf-8
"""
El vigía: algo fuera del servicio de impresión que lo vuelve a levantar.

En Android la impresión corre en un servicio en primer plano. Si su proceso
muere, Android lo reinicia solo... casi siempre. No lo hace cuando alguien toca
"Detener" en la lista de apps activas (Android 13+), ni cuando el servicio se
cae varias veces seguidas (cada reinicio tarda más), ni después de que Android
le negó el reinicio. Hasta ahora, en esos casos nadie imprimía hasta que
alguien abría la app.

El vigía (android_src/.../Vigia.java) es un trabajo periódico de Android
(JobScheduler, cada 15 minutos, sobrevive a un reinicio del equipo). Si el
equipo está vinculado y el servicio no da señales de vida, lo inicia igual que
al prender el equipo. Tiene tres límites:

- En un equipo sin vincular no inicia nada ni queda programado.
- Nunca detiene ni mata al servicio: de uno colgado pero vivo se ocupa su
  propio proceso (ver test_autocontrol_android.py).
- Desde Android 12 no se puede iniciar el servicio con la app en segundo
  plano. Ahí avisa con una notificación ("Fiscalberry no está imprimiendo"),
  que trae el botón «Reanudar», y deja anotado el rechazo para que la app lo
  pueda explicar.

Es Java: se prueba con las clases reales contra dobles de Android
(ver soporte_java_android.py).
"""

import os
import re
import subprocess
import sys
import time

import pytest

import soporte_java_android as soporte

pytestmark = pytest.mark.skipif(not soporte.JDK, reason="hace falta un JDK (javac y java)")

INICIA_EL_SERVICIO = "startForegroundService argumento=arranque-del-sistema"
QUINCE_MINUTOS = 15 * 60 * 1000


@pytest.fixture
def equipo(tmp_path):
    return soporte.Equipo(tmp_path)


def android(equipo, *pasos, api=36, deja_iniciar=True):
    """Lo que la app le pidió a Android al darse esos pasos, en orden."""
    return soporte.correr("PruebaVigia", equipo.archivos, api,
                       "permitido" if deja_iniciar else "denegado", *pasos)


def android_con_registro(equipo, *pasos, api=36):
    """Lo mismo, y además lo que la app dejó en el registro de Android."""
    return soporte.correr_con_registro("PruebaVigia", equipo.archivos, api, "permitido", *pasos)


def _avisos(diario):
    return [linea for linea in diario if linea.startswith("notificacion id=")]


def _arranques(diario):
    return [linea for linea in diario if linea.startswith(("startService", "startForegroundService"))]


# ---------------------------------------------------------------------------
# El vigía corre
# ---------------------------------------------------------------------------

def test_si_el_servicio_no_esta_corriendo_el_vigia_lo_inicia(equipo):
    equipo.vincular()

    diario, registro = android_con_registro(equipo, "vigia")

    assert INICIA_EL_SERVICIO in diario
    assert _avisos(diario) == []
    assert equipo.rechazo() is None
    assert any("Servicio de impresión iniciado por el vigía" in linea for linea in registro)
    assert not any("No se pudo" in linea for linea in registro)


def test_un_estado_viejo_es_un_servicio_caido(equipo):
    """El servicio reescribe su estado cada 5 segundos: si hace 10 minutos que
    nadie lo toca, el proceso murió sin llegar a borrarlo."""
    equipo.vincular()
    equipo.el_servicio_escribio_su_estado_hace(600)

    assert INICIA_EL_SERVICIO in android(equipo, "vigia")


@pytest.mark.parametrize("hace", [0, 20, 45])
def test_con_el_servicio_vivo_el_vigia_no_hace_nada(equipo, hace):
    equipo.vincular()
    equipo.el_servicio_escribio_su_estado_hace(hace)

    diario = android(equipo, "vigia")

    assert _arranques(diario) == []
    assert _avisos(diario) == []


def test_un_estado_con_fecha_futura_no_cuenta_como_vivo(equipo):
    """Si el reloj del equipo se atrasó, un estado "de dentro de una hora" no
    dice nada sobre si el servicio corre ahora."""
    equipo.vincular()
    equipo.el_servicio_escribio_su_estado_hace(-3600)

    assert INICIA_EL_SERVICIO in android(equipo, "vigia")


def test_un_servicio_cuyo_proceso_existe_no_se_da_por_caido(equipo):
    """Con el equipo en reposo Android congela también al servicio: cuando el
    vigía por fin corre, el estado lleva un rato largo sin escribirse y el
    servicio está perfectamente vivo. Pedir que inicie no serviría de nada, y
    en Android 12+ sin el permiso de batería terminaría en un aviso de "no está
    imprimiendo" que es mentira."""
    equipo.vincular()
    equipo.el_servicio_escribio_su_estado_hace(1800)

    diario = android(equipo, "proceso-del-servicio", "vigia", deja_iniciar=False)

    assert _arranques(diario) == []
    assert _avisos(diario) == []
    assert equipo.rechazo() is None


def test_que_la_pantalla_este_abierta_no_es_que_el_servicio_corra(equipo):
    """La pantalla y el servicio son dos procesos de la misma app. El vigía
    corre en el de la pantalla: ese existe siempre que el vigía corre."""
    equipo.vincular()
    equipo.el_servicio_escribio_su_estado_hace(1800)

    assert INICIA_EL_SERVICIO in android(equipo, "solo-la-pantalla", "vigia")


@pytest.mark.parametrize("hace, lo_inicia", [(10, False), (1800, True)])
def test_si_android_no_dice_que_procesos_hay_decide_el_estado(equipo, hace, lo_inicia):
    equipo.vincular()
    equipo.el_servicio_escribio_su_estado_hace(hace)

    diario = android(equipo, "sin-lista-de-procesos", "vigia")

    assert (INICIA_EL_SERVICIO in diario) == lo_inicia


def test_el_proceso_que_busca_el_vigia_es_el_que_el_build_exige():
    """El nombre del proceso lo pone python-for-android a partir de
    `services =`. Si un día cambia, el build se corta en vez de dejar un vigía
    que nunca encuentra al servicio."""
    sys.path.insert(0, os.path.join(soporte.RAIZ, "p4a_hooks"))
    try:
        import play_manifest_hook
    finally:
        sys.path.pop(0)

    declarado, = re.findall(r'PROCESO_DEL_SERVICIO\s*=\s*"([^"]+)"', soporte.fuente("Vigia.java"))

    assert declarado == play_manifest_hook.PROCESO_DEL_SERVICIO


def test_el_trabajo_termina_enseguida(equipo):
    """Sin dejar nada pendiente: Android le cuenta el tiempo a cada trabajo."""
    equipo.vincular()

    assert "el trabajo terminó" in android(equipo, "vigia")


@pytest.mark.parametrize("api, llamada", [
    (24, "startService"), (25, "startService"),
    (26, "startForegroundService"), (30, "startForegroundService"),
    (36, "startForegroundService"),
])
def test_inicia_el_servicio_como_lo_pide_cada_android(equipo, api, llamada):
    """startForegroundService() existe desde Android 8; antes es startService()."""
    equipo.vincular()

    diario = android(equipo, "vigia", api=api)

    assert _arranques(diario) == [llamada + " argumento=arranque-del-sistema"]


# ---------------------------------------------------------------------------
# Equipo sin vincular
# ---------------------------------------------------------------------------

SERVIDOR = "[SERVIDOR]\nuuid = 0f8fad5b-d9cb-469f-a165-70867728950e\n\n"

# (config.ini, está vinculado)
CONFIGURACIONES = [
    (SERVIDOR + "[Paxaprinter]\nalias = paxaprinter\ntenant = la-parrilla\n", True),
    (SERVIDOR + "[Paxaprinter]\ntenant: la-parrilla\n", True),
    (SERVIDOR + "[Paxaprinter]\ntenant=la-parrilla\n\n[caja]\ndriver = Network\n", True),
    (SERVIDOR, False),
    (SERVIDOR + "[Paxaprinter]\nalias = paxaprinter\n", False),
    (SERVIDOR + "[Paxaprinter]\ntenant =\n", False),
    (SERVIDOR + "[Paxaprinter]\ntenant =    \n", False),
    (SERVIDOR + "[Paxaprinter]\ntenant = Example\n", False),
    (SERVIDOR + "[Paxaprinter]\ntenant = your-tenant-name\n", False),
    (SERVIDOR + "[Paxaprinter]\n# tenant = la-parrilla\n; tenant = la-parrilla\n", False),
    (SERVIDOR + "[Paxaprinter]\nalias = paxaprinter\n\n[caja]\ntenant = la-parrilla\n", False),
]


@pytest.mark.parametrize("config, vinculado", CONFIGURACIONES)
def test_el_vigia_sabe_si_el_equipo_esta_vinculado(equipo, config, vinculado):
    equipo.escribir_config(config)

    diario = android(equipo, "vigia")

    assert (INICIA_EL_SERVICIO in diario) is vinculado


@pytest.mark.parametrize("config, vinculado", CONFIGURACIONES)
def test_vinculado_es_lo_mismo_para_el_vigia_que_para_la_app(tmp_path, config, vinculado):
    """El vigía no puede preguntarle a Python (arrancarlo cada 15 minutos para
    saberlo es justo lo que no hay que hacer): lee el config.ini por su cuenta.
    Tiene que entender lo mismo que Configberry.is_comercio_adoptado()."""
    # Donde solo se compila el APK no están las dependencias de la app.
    pytest.importorskip("platformdirs")
    carpeta = tmp_path / "Fiscalberry"
    carpeta.mkdir()
    (carpeta / "config.ini").write_text(config, encoding="utf-8")
    entorno = dict(os.environ, XDG_CONFIG_HOME=str(tmp_path), HOME=str(tmp_path),
                   APPDATA=str(tmp_path), PYTHONPATH=os.path.join(soporte.RAIZ, "src"))

    resultado = subprocess.run(
        [sys.executable, "-c",
         "from fiscalberry.common.Configberry import Configberry;"
         "print('vinculado=%s' % Configberry().is_comercio_adoptado())"],
        capture_output=True, text=True, env=entorno, timeout=60)

    assert resultado.returncode == 0, resultado.stderr
    assert ("vinculado=%s" % vinculado) in resultado.stdout.splitlines()


def test_sin_config_el_equipo_no_esta_vinculado(equipo):
    diario = android(equipo, "vigia")

    assert _arranques(diario) == []
    assert _avisos(diario) == []


def test_en_un_equipo_sin_vincular_el_vigia_no_inicia_ni_avisa_nada(equipo):
    equipo.escribir_config(SERVIDOR)

    diario = android(equipo, "vigia", deja_iniciar=False)

    assert _arranques(diario) == []
    assert _avisos(diario) == []
    assert equipo.rechazo() is None


def test_si_el_equipo_se_desvinculo_el_vigia_deja_de_correr(equipo):
    """Un trabajo cada 15 minutos, para siempre, en un equipo que ya no imprime
    es batería gastada. Al volver a vincularlo se programa de nuevo."""
    equipo.escribir_config(SERVIDOR)

    diario = android(equipo, "ya-programado", "vigia")

    assert "trabajo cancelado id=4801" in diario
    assert _arranques(diario) == []


def test_vinculado_el_vigia_sigue_programado(equipo):
    equipo.vincular()

    diario = android(equipo, "ya-programado", "vigia", "vigia")

    assert not any(linea.startswith("trabajo cancelado") for linea in diario)


# ---------------------------------------------------------------------------
# Android no deja iniciar el servicio (12+, en segundo plano)
# ---------------------------------------------------------------------------

def test_si_android_no_deja_iniciarlo_avisa_con_una_notificacion(equipo):
    equipo.vincular()

    diario = android(equipo, "vigia", deja_iniciar=False)

    assert _arranques(diario) == []
    avisos = _avisos(diario)
    assert len(avisos) == 1
    assert "texto=Fiscalberry no está imprimiendo / Tocá «Reanudar» para volver a imprimir." in avisos[0]
    # Tocarla abre la app, y ahí Android sí deja iniciar el servicio.
    assert "abre=com.paxapos.fiscalberry" in avisos[0]
    assert "inmutable=true" in avisos[0], "Android 12+ exige declararlo"
    # No es la notificación fija del servicio: se puede descartar, y se va
    # sola al tocarla (abrir la app es justo lo que pide).
    assert "id=2 " in avisos[0] and "fija=false" in avisos[0]
    assert "seVaAlTocarla=true" in avisos[0]
    assert "el trabajo terminó" in diario


@pytest.mark.parametrize("api, como", [(24, "startService"), (36, "startForegroundService")])
def test_el_aviso_trae_el_boton_reanudar_que_inicia_el_servicio(equipo, api, como):
    """Sin abrir la app: que alguien toque el botón de una notificación es de
    los pocos casos en que Android 12+ deja iniciarlo en segundo plano."""
    equipo.vincular()

    aviso, = _avisos(soporte.correr("PruebaVigia", equipo.archivos, api, "denegado",
                                    "aviso-a-mano"))

    assert "boton=Reanudar(%s argumento=arranque-del-sistema inmutable=true)" % como in aviso


def test_el_aviso_va_por_un_canal_que_se_hace_notar(equipo):
    """El canal del servicio es silencioso a propósito (es una notificación
    fija). Que no se esté imprimiendo tiene que verse y sonar."""
    equipo.vincular()

    diario = android(equipo, "vigia", deja_iniciar=False)

    assert "canal fiscalberry_avisos importancia=4" in diario
    assert "canal=fiscalberry_avisos" in _avisos(diario)[0]
    assert "suena id=2" in diario



def test_el_rechazo_queda_anotado_para_que_la_app_lo_pueda_explicar(equipo):
    """Al lado del estado del servicio, que es donde miran Python y la pantalla."""
    equipo.vincular()
    antes = time.time()

    android(equipo, "vigia", deja_iniciar=False)

    rechazo = equipo.rechazo()
    assert rechazo["origen"] == "vigia"
    assert antes - 1 <= rechazo["ts"] <= time.time() + 1
    assert "not allowed" in rechazo["motivo"]
    # Nada a medio escribir al lado: la app lee esta carpeta todo el tiempo.
    assert sorted(os.listdir(equipo.datos)) == ["arranque_rechazado.json", "config.ini"]


def test_si_android_sigue_sin_dejar_el_vigia_no_insiste_por_su_cuenta(equipo):
    """Un intento por pasada, y la pasada siguiente es la de Android (15
    minutos después). Y una sola notificación, no una por intento."""
    equipo.vincular()

    diario = android(equipo, "vigia", "vigia", "vigia", deja_iniciar=False)

    assert diario.count("el trabajo terminó") == 3
    assert {linea.split(" ")[1] for linea in _avisos(diario)} == {"id=2"}
    assert not any(linea.startswith("trabajo programado") for linea in diario)


def test_el_aviso_que_sigue_a_la_vista_no_vuelve_a_sonar_en_cada_pasada(equipo):
    """El vigía lo publica de nuevo cada 15 minutos mientras Android no deje
    iniciar el servicio. Si sonara y se asomara cada vez, lo primero que haría
    quien lo escucha es silenciar las notificaciones de la app. Suena una vez;
    si lo descartan sin abrir la app, la pasada siguiente lo vuelve a mostrar."""
    equipo.vincular()

    diario = android(equipo, "vigia", "vigia", "vigia", deja_iniciar=False)

    avisos = _avisos(diario)
    assert len(avisos) == 3
    assert all("unaVez=true" in aviso for aviso in avisos)
    assert diario.count("suena id=2") == 1


def test_cuando_el_servicio_vuelve_a_arrancar_se_va_el_aviso(equipo):
    equipo.vincular()

    diario = android(equipo, "vigia", "servicio", deja_iniciar=False)

    assert "notificacion quitada id=2" in diario[diario.index("-- servicio"):]


def test_el_vigia_nunca_detiene_ni_mata_al_servicio():
    """Corren en otro proceso y no saben si está colgado o solo ocupado. Y a un
    servicio detenido Android no lo reinicia."""
    for archivo in ("Vigia.java", "Arranque.java"):
        fuente = soporte.fuente(archivo)
        assert "stopService" not in fuente, archivo
        assert "killProcess" not in fuente, archivo


# ---------------------------------------------------------------------------
# Cuándo queda programado
# ---------------------------------------------------------------------------

PROGRAMADO = ("trabajo programado id=4801 servicio=com.paxapos.fiscalberry.Vigia "
              "cada=%d persistente=true" % QUINCE_MINUTOS)


@pytest.mark.parametrize("paso", ["boot", "actualizacion", "servicio"])
def test_el_vigia_queda_programado(equipo, paso):
    """Cada 15 minutos (el mínimo de Android) y persistente: sigue programado
    después de reiniciar el equipo."""
    equipo.vincular()

    assert PROGRAMADO in android(equipo, paso)


def test_no_se_vuelve_a_programar_si_ya_estaba(equipo):
    """Programarlo de nuevo reinicia la cuenta de los 15 minutos: un servicio
    que se cae y vuelve cada 10 nunca dejaría correr al vigía."""
    equipo.vincular()

    diario = android(equipo, "boot", "servicio", "servicio")

    assert diario.count(PROGRAMADO) == 1


def test_si_quedo_programado_con_otro_intervalo_se_corrige(equipo):
    """Los trabajos persistentes sobreviven a las actualizaciones de la app."""
    equipo.vincular()

    diario = android(equipo, "programado-viejo", "servicio")

    assert diario.count(PROGRAMADO) == 1


@pytest.mark.parametrize("paso", ["boot", "actualizacion", "servicio"])
def test_en_un_equipo_sin_vincular_no_queda_programado(equipo, paso):
    equipo.escribir_config(SERVIDOR)

    diario = android(equipo, paso)

    assert not any(linea.startswith("trabajo programado") for linea in diario)


# ---------------------------------------------------------------------------
# Al prender el equipo y después de una actualización
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("paso", ["boot", "actualizacion"])
def test_al_prender_el_equipo_se_inicia_el_servicio(equipo, paso):
    equipo.vincular()

    assert INICIA_EL_SERVICIO in android(equipo, paso)


def test_sin_vincular_tambien_se_inicia_y_el_servicio_decide(equipo):
    """Como siempre: Python ve que no hay vinculación y se detiene solo
    (test_servicio_android_arranque.py)."""
    equipo.escribir_config(SERVIDOR)

    assert INICIA_EL_SERVICIO in android(equipo, "boot")


def test_un_aviso_que_no_es_de_arranque_no_inicia_nada(equipo):
    equipo.vincular()

    diario = android(equipo, "otro-aviso")

    assert diario == ["-- otro-aviso"]


def test_si_al_prender_android_no_deja_iniciarlo_tambien_se_avisa(equipo):
    equipo.vincular()

    diario = android(equipo, "boot", deja_iniciar=False)

    assert len(_avisos(diario)) == 1
    assert equipo.rechazo()["origen"] == "arranque"


# ---------------------------------------------------------------------------
# Lo detuvieron desde la app
# ---------------------------------------------------------------------------
# Google Play exige que quien usa la app pueda detener el servicio. Detenido es
# detenido: nada lo vuelve a iniciar hasta que lo pidan o se reinicie el equipo.

def test_si_lo_detuvieron_desde_la_app_el_vigia_no_lo_inicia_ni_avisa(equipo):
    equipo.vincular()
    equipo.lo_detuvieron()

    assert android(equipo, "vigia") == ["-- vigia", "el trabajo terminó"]


def test_detenido_el_vigia_sigue_programado_para_cuando_lo_inicien(equipo):
    equipo.vincular()
    equipo.lo_detuvieron()

    diario = android(equipo, "ya-programado", "vigia")

    assert not any("cancel" in linea for linea in diario)


def test_una_actualizacion_no_inicia_lo_que_detuvieron(equipo):
    """Las de Google Play llegan solas, de madrugada: nadie pidió iniciarlo."""
    equipo.vincular()
    equipo.lo_detuvieron()

    assert not _arranques(android(equipo, "actualizacion"))
    assert equipo.sigue_detenido()


@pytest.mark.parametrize("prende", ["reinicio-del-equipo", "sin-numero-de-arranque"])
def test_al_prender_el_equipo_vuelve_a_imprimir_aunque_lo_hayan_detenido(equipo, prende):
    """Si no, quien lo detuvo una noche se encuentra a la mañana con una cocina
    que no recibe comandas. También si Android no dice qué arranque es."""
    equipo.vincular()
    equipo.lo_detuvieron()

    assert INICIA_EL_SERVICIO in android(equipo, prende, "boot")
    assert not equipo.sigue_detenido()


def test_salir_de_una_detencion_forzada_no_es_prender_el_equipo(equipo):
    """Android 15+: al abrir una app que forzaron a detener le llega el mismo
    aviso que al prender el equipo. Lo que habían detenido sigue detenido."""
    equipo.vincular()
    android(equipo, "servicio")
    equipo.lo_detuvieron()

    assert not _arranques(android(equipo, "boot"))
    assert equipo.sigue_detenido()


# ---------------------------------------------------------------------------
# Al prender el equipo corren los dos: el receptor y el vigía
# ---------------------------------------------------------------------------
# El trabajo del vigía quedó vencido mientras el equipo estaba apagado, así que
# Android lo corre apenas prende, y no dice si antes o después de avisarle a la
# app que el equipo arrancó. Al receptor Android le deja iniciar el servicio;
# al vigía, desde Android 12, no.

def test_si_al_prender_el_vigia_llega_antes_que_el_receptor_no_da_una_falsa_alarma(equipo):
    """Sonaba "Fiscalberry no está imprimiendo" en cada encendido, segundos
    antes de que el servicio arrancara sin problemas."""
    equipo.vincular()

    diario = android(equipo, "reinicio-del-equipo", "android-no-deja", "vigia",
                     "android-deja", "boot")

    assert _avisos(diario) == []
    assert "suena id=2" not in diario
    assert equipo.rechazo() is None
    assert INICIA_EL_SERVICIO in diario[diario.index("-- boot"):]


def test_si_el_receptor_no_llega_el_vigia_avisa_en_la_pasada_siguiente(equipo):
    """Hay equipos que no le entregan a la app el aviso de arranque. Callar
    una vez no puede volverse callar siempre."""
    equipo.vincular()

    diario = android(equipo, "reinicio-del-equipo", "android-no-deja", "vigia", "vigia")

    segunda_pasada = len(diario) - 1 - diario[::-1].index("-- vigia")
    assert _avisos(diario[:segunda_pasada]) == []
    assert len(_avisos(diario[segunda_pasada:])) == 1
    assert equipo.rechazo()["origen"] == "vigia"


def test_al_prender_el_vigia_no_espera_al_receptor_para_intentarlo(equipo):
    """Con el permiso de batería Android lo deja: cuanto antes, mejor."""
    equipo.vincular()

    assert INICIA_EL_SERVICIO in android(equipo, "reinicio-del-equipo", "vigia")


@pytest.mark.parametrize("antes", ["boot", "actualizacion", "servicio"])
def test_si_desde_que_prendio_ya_le_toco_a_otro_el_vigia_avisa_enseguida(equipo, antes):
    """El receptor ya pasó, o el servicio ya corrió porque alguien abrió la
    app: que Android le diga que no al vigía es una falla de verdad."""
    equipo.vincular()

    diario = android(equipo, "reinicio-del-equipo", antes, "android-no-deja", "vigia")

    assert len(_avisos(diario)) == 1
    assert equipo.rechazo()["origen"] == "vigia"


def test_si_android_no_dice_que_arranque_es_el_vigia_avisa_como_siempre(equipo):
    equipo.vincular()

    diario = android(equipo, "reinicio-del-equipo", "sin-numero-de-arranque",
                     "android-no-deja", "vigia")

    assert len(_avisos(diario)) == 1


def test_si_no_puede_recordar_que_ya_callo_el_vigia_no_calla(equipo):
    """Callar depende de dejar anotado que ya se calló. Si lo anotado no se
    puede volver a leer, callaría en todas las pasadas: mejor una falsa alarma
    al prender que un equipo que no imprime y nunca avisa."""
    equipo.vincular()

    diario = android(equipo, "reinicio-del-equipo", "almacenamiento-roto",
                     "android-no-deja", "vigia")

    assert len(_avisos(diario)) == 1


def test_el_vigia_calla_una_sola_vez_por_arranque_del_equipo(equipo):
    equipo.vincular()

    diario = android(equipo, "android-no-deja",
                     "reinicio-del-equipo", "vigia", "vigia",
                     "reinicio-del-equipo", "vigia", "vigia")

    # Las notificaciones no sobreviven a un reinicio: cada una vuelve a sonar.
    assert len(_avisos(diario)) == 2
    assert diario.count("suena id=2") == 2


# ---------------------------------------------------------------------------
# La batería de la app en "Restringida" (Android 9+)
# ---------------------------------------------------------------------------
# Ahí Android no lanza ningún error: descarta el pedido de inicio y devuelve
# null. El arranque quedaba dado por bueno ("Servicio de impresión iniciado"),
# sin aviso ni nada anotado, y nadie imprimía.

@pytest.mark.parametrize("paso", ["boot", "actualizacion"])
def test_si_android_descarta_el_pedido_sin_decir_nada_tambien_se_avisa(equipo, paso):
    equipo.vincular()

    diario, registro = android_con_registro(equipo, "bateria-restringida", paso)

    assert "Android descartó startForegroundService" in diario
    assert len(_avisos(diario)) == 1
    rechazo = equipo.rechazo()
    assert rechazo["origen"] == "arranque"
    assert "descartó" in rechazo["motivo"] and "Restringida" in rechazo["motivo"]
    assert not any("iniciado por" in linea for linea in registro)
    assert any("FiscalberryBoot: No se pudo iniciar" in linea for linea in registro)


def test_un_pedido_que_android_acepta_queda_en_el_registro(equipo):
    """Es la línea que busca build_tools/probar_en_emulador.sh."""
    equipo.vincular()

    diario, registro = android_con_registro(equipo, "boot")

    assert INICIA_EL_SERVICIO in diario
    assert any("FiscalberryBoot: Servicio de impresión iniciado por "
               "android.intent.action.BOOT_COMPLETED" in linea for linea in registro)
    assert equipo.rechazo() is None


def test_un_pedido_descartado_en_un_equipo_sin_vincular_no_avisa_nada(equipo):
    equipo.escribir_config(SERVIDOR)

    diario = android(equipo, "bateria-restringida", "boot")

    assert _avisos(diario) == []
    assert equipo.rechazo() is None


def test_con_la_bateria_restringida_el_aviso_manda_a_abrir_la_app(equipo):
    """«Reanudar» no alcanza: Android cerraría el servicio al rato. El ajuste
    que hay que cambiar lo explica la pantalla."""
    equipo.vincular()

    aviso, = _avisos(android(equipo, "bateria-restringida", "boot"))

    assert "Tocá para abrir." in aviso
    assert "Reanudar" not in aviso


def test_con_la_bateria_restringida_abrir_la_app_no_quita_el_aviso(equipo):
    """Con la app a la vista el servicio arranca, pero Android ignora su paso a
    primer plano: va a cerrarlo apenas la app deje de verse. El aviso de que no
    se está imprimiendo no se puede dar por resuelto."""
    equipo.vincular()

    diario = android(equipo, "bateria-restringida", "boot", "servicio")

    assert len(_avisos(diario)) == 1
    del_servicio = diario[diario.index("-- servicio"):]
    assert "Android ignoró Service.startForeground()" in del_servicio
    assert "notificacion quitada id=2" not in del_servicio


def test_al_prender_un_equipo_sin_vincular_no_se_avisa_nada(equipo):
    """Nadie espera que imprima: una notificación de "no está imprimiendo" en
    el teléfono de quien instaló la app y no la usó sería un error nuestro."""
    equipo.escribir_config(SERVIDOR)

    diario = android(equipo, "boot", deja_iniciar=False)

    assert _avisos(diario) == []
    assert equipo.rechazo() is None


# ---------------------------------------------------------------------------
# Lo que comparte con Python
# ---------------------------------------------------------------------------

def test_los_tenants_de_ejemplo_son_los_mismos_que_en_python():
    with open(os.path.join(soporte.RAIZ, "src", "fiscalberry", "common", "Configberry.py"),
              encoding="utf-8") as archivo:
        de_python = re.search(r"example_values = \[([^\]]+)\]", archivo.read()).group(1)
    de_java = re.search(r"TENANTS_DE_EJEMPLO =\s*new HashSet<String>\(Arrays\.asList\(([^)]+)\)",
                        soporte.fuente("EstadoEnDisco.java")).group(1)

    assert sorted(re.findall(r'"([^"]+)"', de_java)) == sorted(re.findall(r'"([^"]+)"', de_python))


def test_el_estado_y_el_config_se_buscan_donde_los_deja_python():
    """Python los guarda en platformdirs.user_config_dir("Fiscalberry"), que en
    Android es <datos de la app>/shared_prefs/Fiscalberry."""
    from fiscalberry.common import service_status

    fuente = soporte.fuente("EstadoEnDisco.java")

    assert '"%s"' % service_status.STATUS_FILE_NAME in fuente
    assert 'ARCHIVO_DE_PARADA = "%s"' % service_status.STOP_FILE_NAME in fuente
    assert '"shared_prefs"' in fuente and '"Fiscalberry"' in fuente and '"config.ini"' in fuente


@pytest.mark.parametrize("mensaje", [
    'Service.startForeground() not allowed: "mAllowStartForeground" false',
    "dos\nlineas\ty una \\ barra",
    "",
])
def test_el_motivo_del_rechazo_se_anota_como_json_valido(equipo, mensaje):
    equipo.vincular()

    soporte.correr("PruebaRechazo", equipo.archivos, "servicio", mensaje)

    rechazo = equipo.rechazo()
    assert rechazo["origen"] == "servicio"
    assert rechazo["motivo"].endswith(mensaje)
