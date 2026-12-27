# coding=utf-8
"""
La notificación fija del servicio de Android dice en qué anda el servicio.

Decía siempre "Fiscalberry Activo / Sistema de impresión fiscal en ejecución":
con las dos conexiones caídas, esperando para reintentar o sin el permiso de
batería, en el local veían lo mismo que cuando todo andaba.

La notificación ya la publica el Java al pasar el servicio a primer plano
(Avisos.java). Python le cambia el texto publicando otra con el mismo número
cuando cambia el estado que el propio servicio deja en su archivo; no vuelve a
pedir el primer plano. En Android 7 (antes de los canales) el cambio de texto
reventaba y la notificación no se actualizaba nunca.

Android se reemplaza por dobles.
"""

import os
import re

import pytest

from fiscalberry.android.app import service

PAQUETE = "com.paxapos.fiscalberry"
RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ---------------------------------------------------------------------------
# Qué dice
# ---------------------------------------------------------------------------

def _estado(**cambios):
    estado = {
        "pid": os.getpid(),
        "fase": "conectado",
        "sio_connected": True,
        "mqtt_connected": True,
        "sio": {"conectado": True, "ultimo_error": None},
        "mqtt": {"estado": "conectado", "ultimo_error": None},
        "red": True,
        "printer_problems": [],
        "pending_jobs": 0,
    }
    estado.update(cambios)
    return estado


def test_con_mqtt_conectado_esta_listo_para_imprimir():
    assert service.aviso_para(_estado(), [], 0) == ("Listo para imprimir", "")


def test_si_quedaron_tickets_que_no_salieron_lo_dice():
    estado = _estado(pending_jobs=2, failed_jobs=2)

    assert service.aviso_para(estado, [], 0) == (
        "Hay tickets sin imprimir", "Quedaron 2 tickets que no salieron.")


def test_listo_aunque_socketio_este_reconectando():
    """Los tickets llegan por MQTT."""
    estado = _estado(sio_connected=False, fase="reintentando",
                     sio={"conectado": False, "ultimo_error": "timeout"})

    assert service.aviso_para(estado, [], 0)[0] == "Listo para imprimir"


def test_sin_mqtt_y_con_un_error_esta_sin_conexion():
    estado = _estado(mqtt_connected=False,
                     mqtt={"estado": "esperando", "ultimo_error": "sin ruta al broker"})

    assert service.aviso_para(estado, [], 0) == ("Sin conexión, reintentando…", "")


def test_sin_red_esta_sin_conexion():
    estado = _estado(sio_connected=False, mqtt_connected=False, red=False,
                     sio={"conectado": False, "ultimo_error": None}, mqtt=None)

    assert service.aviso_para(estado, [], 0)[0] == "Sin conexión, reintentando…"


def test_en_el_primer_intento_todavia_esta_conectando():
    """Recién arranca y nada falló: no es para alarmar a nadie."""
    estado = _estado(fase="conectando", sio_connected=False, mqtt_connected=False,
                     sio={"conectado": False, "ultimo_error": None},
                     mqtt={"estado": "detenido", "ultimo_error": None})

    assert service.aviso_para(estado, [], 0) == ("Conectando…", "")


def test_suscripto_pero_sin_lo_que_falta_para_recibir_no_esta_listo():
    """El broker confirmó la suscripción pero la cola todavía no tiene su
    binding: no llega ningún ticket. El servicio lo dice en el error de MQTT."""
    estado = _estado(mqtt={"estado": "conectado",
                           "ultimo_error": "falta el binding AMQP: 403 access refused"})

    assert service.aviso_para(estado, [], 0) == ("Sin conexión, reintentando…", "")


def test_esperando_el_proximo_intento_ya_no_es_el_primero():
    """Socket.IO se cortó sin dejar un texto de error: igual ya falló."""
    estado = _estado(fase="reintentando", sio_connected=False, mqtt_connected=False,
                     sio={"conectado": False, "ultimo_error": None, "proximo_intento_en": 27.3},
                     mqtt={"estado": "detenido", "ultimo_error": None})

    assert service.aviso_para(estado, [], 0)[0] == "Sin conexión, reintentando…"


def test_mqtt_esperando_su_proximo_intento_esta_sin_conexion():
    estado = _estado(mqtt_connected=False,
                     mqtt={"estado": "esperando", "ultimo_error": None,
                           "proximo_intento_en": 12.0})

    assert service.aviso_para(estado, [], 0)[0] == "Sin conexión, reintentando…"


def test_conectando_tiene_plazo():
    """Con el servidor conectado y sin que mande los datos del broker no hay
    ningún error que mostrar, y el servicio recicla la conexión cada tanto:
    "Conectando…" quedaba durante horas."""
    estado = _estado(mqtt_connected=False,
                     mqtt={"estado": "detenido", "ultimo_error": None})

    assert service.aviso_para(estado, [], 59)[0] == "Conectando…"
    assert service.aviso_para(estado, [], 60)[0] == "Sin conexión, reintentando…"


def test_el_plazo_no_le_saca_el_listo_a_quien_esta_recibiendo():
    assert service.aviso_para(_estado(), [], 3600)[0] == "Listo para imprimir"


def test_con_los_servicios_detenidos_entre_dos_intentos_esta_sin_conexion():
    assert service.aviso_para(None, [], 0) == ("Sin conexión, reintentando…", "")


def test_una_impresora_con_problemas_va_antes_que_todo():
    """Lo mismo que muestra la pantalla principal."""
    estado = _estado(printer_problems=[{"impresora": "cocina", "titulo": "No responde",
                                        "mensaje": "Revisá que esté prendida."}])

    titulo, texto = service.aviso_para(estado, ["segundo_plano"], 0)

    assert titulo == "No está imprimiendo"
    assert "cocina" in texto


@pytest.mark.parametrize("estado", [_estado(), None,
                                    _estado(mqtt_connected=False, red=False)])
def test_si_falta_un_permiso_el_texto_invita_a_abrir_la_app(estado):
    titulo_sin, _ = service.aviso_para(estado, [], 0)

    titulo, texto = service.aviso_para(estado, ["segundo_plano", "notificaciones"], 0)

    assert titulo == titulo_sin, "el estado de la conexión se sigue viendo"
    assert texto == "Falta un permiso: tocá para abrir"


# ---------------------------------------------------------------------------
# Cómo la publica
# ---------------------------------------------------------------------------

class _Builder:
    def __init__(self, contexto, canal=None):
        self.contexto, self.canal = contexto, canal
        self.campos = {}

    def __getattr__(self, nombre):
        if not nombre.startswith("set"):
            raise AttributeError(nombre)

        def guardar(valor):
            self.campos[nombre] = valor
            return self

        return guardar

    def build(self):
        return self


class _Gestor:
    def __init__(self, canales):
        self.canales = dict(canales)
        self.publicadas = []
        self.quitadas = []
        self.falla = None
        self.al_publicar = None

    def getNotificationChannel(self, canal):
        return self.canales.get(canal)

    def createNotificationChannel(self, canal):
        self.canales[canal.id] = canal

    def notify(self, numero, notificacion):
        if self.falla:
            raise self.falla
        self.publicadas.append((numero, notificacion))
        if self.al_publicar:
            self.al_publicar()

    def cancel(self, numero):
        self.quitadas.append(numero)


class _Canal:
    def __init__(self, id, nombre, importancia):
        self.id, self.nombre, self.importancia = id, nombre, importancia


class _PendingIntent:
    @staticmethod
    def getActivity(contexto, numero, pedido, flags):
        return ("abrir", pedido, flags)


class _Servicio:
    def __init__(self, canales=(), pantalla="pantalla principal"):
        self.gestor = _Gestor(canales)
        self._pantalla = pantalla
        self.llamadas = []

    def getSystemService(self, nombre):
        assert nombre == "notification"
        return self.gestor

    def getPackageName(self):
        return PAQUETE

    def getPackageManager(self):
        servicio = self

        class PackageManager:
            def getLaunchIntentForPackage(self, paquete):
                assert paquete == PAQUETE
                return servicio._pantalla

        return PackageManager()

    def getApplicationInfo(self):
        class Info:
            icon = 777

        return Info()

    def startForeground(self, *args):
        self.llamadas.append("startForeground")


@pytest.fixture
def android(monkeypatch):
    clases = {
        "android.app.Notification$Builder": _Builder,
        "android.app.NotificationChannel": _Canal,
        "android.app.PendingIntent": _PendingIntent,
    }
    monkeypatch.setattr(service, "autoclass", lambda nombre: clases[nombre])
    equipo = type("Equipo", (), {})()
    equipo.primer_plano = True
    equipo.consultados = []

    def en_primer_plano(servicio=None):
        equipo.consultados.append(servicio)
        return equipo.primer_plano

    monkeypatch.setattr(service, "en_primer_plano", en_primer_plano)
    return equipo


def _con_canal():
    return _Servicio(canales={"fiscalberry_service": object()})


def test_cambia_el_texto_publicando_con_el_mismo_numero_que_el_java(android):
    servicio = _con_canal()

    service.Notificacion(servicio, api=36).mostrar("Listo para imprimir", "")

    ((numero, notificacion),) = servicio.gestor.publicadas
    assert numero == 1
    assert notificacion.canal == "fiscalberry_service"
    assert notificacion.campos["setContentTitle"] == "Listo para imprimir"
    assert "setContentText" not in notificacion.campos, "sin texto no se pone un renglón vacío"
    assert notificacion.campos["setSmallIcon"] == 777
    assert notificacion.campos["setOngoing"] is True
    assert notificacion.campos["setOnlyAlertOnce"] is True


def test_el_texto_va_en_el_segundo_renglon(android):
    servicio = _con_canal()

    service.Notificacion(servicio, api=36).mostrar("Listo para imprimir",
                                                   "Falta un permiso: tocá para abrir")

    notificacion = servicio.gestor.publicadas[0][1]
    assert notificacion.campos["setContentText"] == "Falta un permiso: tocá para abrir"


def test_nunca_vuelve_a_pedir_el_primer_plano(android):
    """El servicio ya está en primer plano desde el Java; pedirlo de nuevo
    desde acá fallaba distinto en cada versión de Android."""
    servicio = _con_canal()
    notificacion = service.Notificacion(servicio, api=36)

    notificacion.mostrar("Listo para imprimir", "")
    notificacion.mostrar("Sin conexión, reintentando…", "")

    assert servicio.llamadas == []


def test_tocarla_abre_la_app_como_lo_hace_su_icono(android):
    """El pedido de inicio del paquete trae al frente la app si ya está
    abierta; el que se usaba antes la cerraba y la volvía a arrancar."""
    servicio = _con_canal()

    service.Notificacion(servicio, api=36).mostrar("Listo para imprimir", "")

    _, pedido, flags = servicio.gestor.publicadas[0][1].campos["setContentIntent"]
    assert pedido == "pantalla principal"
    assert flags == 0x04000000 | 0x08000000  # FLAG_IMMUTABLE | FLAG_UPDATE_CURRENT


def test_sin_pantalla_que_abrir_la_notificacion_sale_igual(android):
    servicio = _Servicio(canales={"fiscalberry_service": object()}, pantalla=None)

    service.Notificacion(servicio, api=36).mostrar("Listo para imprimir", "")

    assert "setContentIntent" not in servicio.gestor.publicadas[0][1].campos


def test_solo_publica_cuando_cambia_lo_que_dice(android):
    servicio = _con_canal()
    notificacion = service.Notificacion(servicio, api=36)

    for _ in range(5):
        notificacion.mostrar("Listo para imprimir", "")
    notificacion.mostrar("Sin conexión, reintentando…", "")

    assert [n.campos["setContentTitle"] for _, n in servicio.gestor.publicadas] == [
        "Listo para imprimir", "Sin conexión, reintentando…"]


@pytest.mark.parametrize("api", [24, 25])
def test_en_android_7_no_hay_canales_y_la_prioridad_es_baja(android, api):
    """Antes de Android 8 no existen los canales: la notificación se arma sin
    canal y con prioridad baja (Notification.PRIORITY_LOW)."""
    servicio = _Servicio()

    service.Notificacion(servicio, api=api).mostrar("Listo para imprimir", "")

    notificacion = servicio.gestor.publicadas[0][1]
    assert notificacion.canal is None
    assert notificacion.campos["setPriority"] == -1
    assert servicio.gestor.canales == {}


@pytest.mark.parametrize("api", [26, 30, 36])
def test_desde_android_8_va_por_el_canal_y_sin_prioridad(android, api):
    servicio = _con_canal()

    service.Notificacion(servicio, api=api).mostrar("Listo para imprimir", "")

    notificacion = servicio.gestor.publicadas[0][1]
    assert notificacion.canal == "fiscalberry_service"
    assert "setPriority" not in notificacion.campos


def test_no_pisa_el_canal_que_ya_creo_el_java(android):
    canal_del_java = object()
    servicio = _Servicio(canales={"fiscalberry_service": canal_del_java})

    service.Notificacion(servicio, api=36)

    assert servicio.gestor.canales == {"fiscalberry_service": canal_del_java}


def test_si_el_canal_no_existe_lo_crea_igual_que_el_java(android):
    """El APK de GitHub no trae FiscalberryService.java: arranca con la
    notificación de python-for-android y el canal de Fiscalberry no existe.
    Sin canal Android descarta la notificación sin avisar."""
    servicio = _Servicio()

    service.Notificacion(servicio, api=34)

    canal = servicio.gestor.canales["fiscalberry_service"]
    assert canal.nombre == "Servicio de impresión"
    assert canal.importancia == 2  # NotificationManager.IMPORTANCE_LOW


def test_si_publicar_falla_no_rompe_y_reintenta_en_la_vuelta_siguiente(android, caplog):
    servicio = _con_canal()
    notificacion = service.Notificacion(servicio, api=36)
    servicio.gestor.falla = RuntimeError("SecurityException")

    with caplog.at_level("WARNING", logger="AndroidService"):
        notificacion.mostrar("Listo para imprimir", "")
        notificacion.mostrar("Listo para imprimir", "")
    servicio.gestor.falla = None
    notificacion.mostrar("Listo para imprimir", "")

    assert len(servicio.gestor.publicadas) == 1
    assert len([r for r in caplog.records if "notificación" in r.getMessage()]) == 1, \
        "el mismo error no se repite en el log cada 5 segundos"


# Con la batería de la app en "Restringido" Android no deja al servicio en
# primer plano, o se lo saca: ya no hay notificación fija con el número 1.
# Publicar con ese número creaba una notificación común, fija, que quedaba en
# la bandeja diciendo "Listo para imprimir" después de que Android cerraba el
# servicio.

def test_sin_primer_plano_no_publica_nada(android, caplog):
    android.primer_plano = False
    servicio = _con_canal()
    notificacion = service.Notificacion(servicio, api=36)

    with caplog.at_level("WARNING", logger="AndroidService"):
        for _ in range(3):
            notificacion.mostrar("Listo para imprimir", "Falta un permiso: tocá para abrir")

    assert servicio.gestor.publicadas == []
    assert servicio.gestor.quitadas == [1], "y saca la que pudo haber quedado, una vez"
    assert len([r for r in caplog.records if "primer plano" in r.getMessage()]) == 1


def test_pregunta_por_su_servicio_sin_volver_a_buscarlo(android):
    """La publica el hilo de seguimiento, que no es un hilo de Java: desde ahí
    pyjnius no siempre encuentra las clases de la app, y PythonService lo es."""
    servicio = _con_canal()

    service.Notificacion(servicio, api=36).mostrar("Listo para imprimir", "")

    assert android.consultados == [servicio, servicio]


def test_si_android_no_contesta_se_publica_igual(android):
    """Lo normal es que esté en primer plano: sin respuesta no se da por perdido."""
    android.primer_plano = None
    servicio = _con_canal()

    service.Notificacion(servicio, api=36).mostrar("Listo para imprimir", "")

    assert len(servicio.gestor.publicadas) == 1
    assert servicio.gestor.quitadas == []


def test_si_pierde_el_primer_plano_justo_al_publicar_la_saca(android):
    servicio = _con_canal()
    servicio.gestor.al_publicar = lambda: setattr(android, "primer_plano", False)
    notificacion = service.Notificacion(servicio, api=36)

    notificacion.mostrar("Listo para imprimir", "")

    assert servicio.gestor.quitadas == [1]


def test_cuando_vuelve_al_primer_plano_publica_lo_que_habia_que_decir(android):
    """Android vuelve a iniciar el servicio con la app a la vista."""
    android.primer_plano = False
    servicio = _con_canal()
    notificacion = service.Notificacion(servicio, api=36)
    notificacion.mostrar("Listo para imprimir", "")

    android.primer_plano = True
    notificacion.mostrar("Listo para imprimir", "")

    assert [n.campos["setContentTitle"] for _, n in servicio.gestor.publicadas] == [
        "Listo para imprimir"]


def test_si_pierde_y_recupera_el_primer_plano_vuelve_a_publicar_el_mismo_texto(android):
    """Al recuperarlo el Java publica "Iniciando el servicio de impresión…":
    aunque el estado no haya cambiado, hay que reemplazarla."""
    servicio = _con_canal()
    notificacion = service.Notificacion(servicio, api=36)
    for en_primer_plano in (True, True, False, True, True):
        android.primer_plano = en_primer_plano
        notificacion.mostrar("Listo para imprimir", "")

    assert len(servicio.gestor.publicadas) == 2


def test_al_terminar_el_servicio_saca_la_notificacion_y_no_publica_mas(android):
    servicio = _con_canal()
    notificacion = service.Notificacion(servicio, api=36)
    notificacion.mostrar("Listo para imprimir", "")

    notificacion.quitar()
    notificacion.mostrar("Sin conexión, reintentando…", "")

    assert servicio.gestor.quitadas == [1]
    assert len(servicio.gestor.publicadas) == 1


def test_si_no_se_puede_sacar_la_notificacion_no_rompe(android):
    servicio = _con_canal()
    notificacion = service.Notificacion(servicio, api=36)
    servicio.gestor.cancel = lambda numero: (_ for _ in ()).throw(RuntimeError("jni"))

    notificacion.quitar()


# ---------------------------------------------------------------------------
# Si el servicio está en primer plano se le pregunta a Android
# ---------------------------------------------------------------------------

class _ServicioCorriendo:
    def __init__(self, pid, foreground):
        self.pid, self.foreground = pid, foreground


class _ListaDeJava:
    def __init__(self, elementos):
        self._elementos = elementos

    def size(self):
        return len(self._elementos)

    def get(self, i):
        return self._elementos[i]


def _android_con_servicios(monkeypatch, servicios):
    class Pedidos(list):
        pass

    pedidos = Pedidos()

    class Actividad:
        def getRunningServices(self, cuantos):
            pedidos.append(cuantos)
            if isinstance(servicios, Exception):
                raise servicios
            return None if servicios is None else _ListaDeJava(servicios)

    class Servicio:
        def getSystemService(self, nombre):
            assert nombre == "activity"
            return Actividad()

    monkeypatch.setattr(service, "_servicio", lambda: Servicio())
    pedidos.servicio = Servicio()
    return pedidos


def test_en_primer_plano_es_lo_que_dice_android_de_este_proceso(monkeypatch):
    pedidos = _android_con_servicios(monkeypatch, [
        _ServicioCorriendo(os.getpid() + 1, False), _ServicioCorriendo(os.getpid(), True)])

    assert service.en_primer_plano() is True
    assert pedidos == [2147483647], "todos los servicios (Integer.MAX_VALUE)"


def test_se_puede_preguntar_por_un_servicio_que_ya_se_tiene(monkeypatch):
    pedidos = _android_con_servicios(monkeypatch, [_ServicioCorriendo(os.getpid(), True)])
    monkeypatch.setattr(service, "_servicio", lambda: 1 / 0)

    assert service.en_primer_plano(pedidos.servicio) is True


def test_sin_primer_plano_segun_android(monkeypatch):
    _android_con_servicios(monkeypatch, [_ServicioCorriendo(os.getpid(), False)])

    assert service.en_primer_plano() is False


@pytest.mark.parametrize("servicios", [[], None, RuntimeError("jni"),
                                        [_ServicioCorriendo(1, False)]])
def test_si_android_no_lo_informa_no_se_sabe(monkeypatch, servicios):
    _android_con_servicios(monkeypatch, servicios)

    assert service.en_primer_plano() is None


def test_fuera_de_android_no_se_sabe_si_esta_en_primer_plano():
    assert service.en_primer_plano() is None


def test_fuera_de_android_no_hay_notificacion_que_actualizar():
    assert service.crear_notificacion(api=0) is None


def test_si_no_se_puede_armar_el_servicio_sigue_sin_notificacion(android, monkeypatch):
    class ServicioRoto:
        def getSystemService(self, nombre):
            raise RuntimeError("jni")

    monkeypatch.setattr(service, "_servicio", lambda: ServicioRoto())

    assert service.crear_notificacion(api=36) is None


def test_el_canal_y_el_numero_son_los_del_java():
    with open(os.path.join(RAIZ, "android_src", "com", "paxapos", "fiscalberry",
                           "Avisos.java"), encoding="utf-8") as fuente:
        java = fuente.read()

    assert 'CANAL_DEL_SERVICIO = "%s"' % service.CANAL_DEL_SERVICIO in java
    assert "ID_DEL_SERVICIO = %d;" % service.ID_DEL_SERVICIO in java
    nombre = re.search(r'CANAL_DEL_SERVICIO, "([^"]+)"', java).group(1)
    assert nombre == service.NOMBRE_DEL_CANAL


# ---------------------------------------------------------------------------
# Cuándo la cambia: el hilo de seguimiento
# ---------------------------------------------------------------------------

class _NotificacionFalsa:
    def __init__(self):
        self.mostradas = []

    def mostrar(self, titulo, texto):
        self.mostradas.append((titulo, texto))


class _Config:
    def __init__(self):
        self.vinculado = True
        self.consultas = 0
        self.falla = None

    def is_comercio_adoptado(self):
        self.consultas += 1
        if self.falla:
            raise self.falla
        return self.vinculado


class _Salud:
    ultima = None


@pytest.fixture
def seguimiento(monkeypatch):
    equipo = type("Equipo", (), {})()
    equipo.notificacion = _NotificacionFalsa()
    equipo.config = _Config()
    equipo.salud = _Salud()
    equipo.estado = None
    equipo.ahora = 1000.0
    equipo.desvinculaciones = []
    equipo.parada = False
    monkeypatch.setattr(service, "parada_pedida", lambda: equipo.parada)
    equipo.seguimiento = service.Seguimiento(
        equipo.notificacion, service.Vinculacion(lambda: equipo.config), equipo.salud,
        lambda: equipo.desvinculaciones.append(equipo.ahora),
        leer_estado=lambda: equipo.estado, reloj=lambda: equipo.ahora)
    return equipo


def test_refleja_el_estado_que_publico_el_servicio(seguimiento):
    seguimiento.estado = _estado()

    seguimiento.seguimiento.dar_una_vuelta()

    assert seguimiento.notificacion.mostradas == [("Listo para imprimir", "")]


def test_mientras_arranca_deja_el_iniciando_que_puso_el_java(seguimiento):
    seguimiento.estado = None

    seguimiento.seguimiento.dar_una_vuelta()

    assert seguimiento.notificacion.mostradas == []


def test_si_los_servicios_no_llegan_a_arrancar_no_queda_en_iniciando(seguimiento):
    """Sin la dirección del servidor en el config, o con otro Fiscalberry
    corriendo, los servicios fallan antes de publicar nada: la notificación
    decía "Iniciando…" para siempre."""
    seguimiento.estado = None
    seguimiento.seguimiento.dar_una_vuelta()
    assert seguimiento.notificacion.mostradas == []

    seguimiento.seguimiento.los_servicios_terminaron()
    seguimiento.seguimiento.dar_una_vuelta()

    assert seguimiento.notificacion.mostradas == [("Sin conexión, reintentando…", "")]


def test_conectando_dura_un_minuto_desde_que_arranco(seguimiento):
    seguimiento.estado = _estado(mqtt_connected=False,
                                 mqtt={"estado": "detenido", "ultimo_error": None})

    seguimiento.ahora += 55
    seguimiento.seguimiento.dar_una_vuelta()
    seguimiento.ahora += 5
    seguimiento.seguimiento.dar_una_vuelta()

    assert [titulo for titulo, _ in seguimiento.notificacion.mostradas] == [
        "Conectando…", "Sin conexión, reintentando…"]


def test_el_minuto_se_cuenta_desde_la_ultima_vez_que_estuvo_recibiendo(seguimiento):
    """Una hora andando y el servidor pide reiniciar los servicios: mientras
    vuelven a conectar, sin ningún error, no es para alarmar a nadie."""
    seguimiento.ahora += 3600
    seguimiento.estado = _estado()
    seguimiento.seguimiento.dar_una_vuelta()

    seguimiento.estado = _estado(fase="conectando", sio_connected=False, mqtt_connected=False,
                                 sio={"conectado": False, "ultimo_error": None},
                                 mqtt={"estado": "detenido", "ultimo_error": None})
    seguimiento.ahora += 5
    seguimiento.seguimiento.dar_una_vuelta()

    assert seguimiento.notificacion.mostradas[-1] == ("Conectando…", "")


def test_un_estado_del_proceso_anterior_no_cuenta(seguimiento):
    """Si Android reinició el servicio hace segundos, el archivo todavía es el
    del proceso que murió y puede decir "conectado"."""
    seguimiento.estado = _estado(pid=os.getpid() + 1)

    seguimiento.seguimiento.dar_una_vuelta()

    assert seguimiento.notificacion.mostradas == []


def test_cuando_los_servicios_se_detienen_deja_de_decir_que_esta_listo(seguimiento):
    """Entre un intento y el siguiente no hay archivo de estado."""
    seguimiento.estado = _estado()
    seguimiento.seguimiento.dar_una_vuelta()

    seguimiento.estado = None
    seguimiento.seguimiento.dar_una_vuelta()

    assert seguimiento.notificacion.mostradas[-1] == ("Sin conexión, reintentando…", "")


def test_los_problemas_de_salud_salen_de_la_ultima_lectura_del_servicio(seguimiento):
    seguimiento.estado = _estado()
    seguimiento.salud.ultima = {"notificaciones": False}

    seguimiento.seguimiento.dar_una_vuelta()

    assert seguimiento.notificacion.mostradas == [
        ("Listo para imprimir", "Falta un permiso: tocá para abrir")]


def test_sin_notificacion_igual_vigila_la_vinculacion(seguimiento):
    seguimiento.seguimiento = service.Seguimiento(
        None, service.Vinculacion(lambda: seguimiento.config), seguimiento.salud,
        lambda: seguimiento.desvinculaciones.append(seguimiento.ahora),
        leer_estado=lambda: _estado(), reloj=lambda: seguimiento.ahora)
    seguimiento.config.vinculado = False
    seguimiento.ahora += 30

    seguimiento.seguimiento.dar_una_vuelta()

    assert seguimiento.desvinculaciones == [1030.0]


def test_la_vinculacion_se_revisa_espaciado_porque_relee_el_config(seguimiento):
    for _ in range(12):          # un minuto de vueltas cada 5 s
        seguimiento.ahora += 5
        seguimiento.seguimiento.dar_una_vuelta()

    assert seguimiento.config.consultas == 2
    assert seguimiento.desvinculaciones == []


def test_si_lo_detienen_desde_la_app_lo_ve_en_la_vuelta_siguiente(seguimiento):
    """La persona está mirando «Deteniendo…»: no espera a la consulta de la
    vinculación, que es cada medio minuto."""
    seguimiento.seguimiento.dar_una_vuelta()
    assert seguimiento.desvinculaciones == []

    seguimiento.parada = True
    seguimiento.seguimiento.dar_una_vuelta()

    assert seguimiento.desvinculaciones == [1000.0]


def test_cuando_el_equipo_se_desvincula_avisa(seguimiento):
    seguimiento.config.vinculado = False

    seguimiento.ahora += 29
    seguimiento.seguimiento.dar_una_vuelta()
    assert seguimiento.desvinculaciones == []

    seguimiento.ahora += 1
    seguimiento.seguimiento.dar_una_vuelta()
    assert seguimiento.desvinculaciones == [1030.0]


def test_un_error_en_una_vuelta_no_frena_las_siguientes(seguimiento):
    def leer_roto():
        raise RuntimeError("disco")

    seguimiento.seguimiento._leer_estado = leer_roto
    seguimiento.config.vinculado = False
    seguimiento.ahora += 30

    seguimiento.seguimiento.dar_una_vuelta()

    assert seguimiento.desvinculaciones == [1030.0], "el otro paso corrió igual"


def test_un_error_del_seguimiento_queda_en_el_log_una_vez(seguimiento, caplog):
    """El log en archivo guarda de INFO para arriba: a DEBUG, una notificación
    congelada o un equipo desvinculado que sigue con el servicio corriendo no
    dejaban ni una línea que lo explicara. Y da una vuelta cada 5 segundos."""
    def leer_roto():
        raise RuntimeError("disco")

    seguimiento.seguimiento._leer_estado = leer_roto

    with caplog.at_level("INFO", logger="AndroidService"):
        for _ in range(4):
            seguimiento.seguimiento.dar_una_vuelta()

    (aviso,) = [r for r in caplog.records if "seguimiento" in r.getMessage()]
    assert aviso.levelname == "WARNING"
    assert "disco" in aviso.getMessage()


def test_un_error_que_vuelve_despues_de_andar_bien_se_anota_de_nuevo(seguimiento, caplog):
    estados = [RuntimeError("disco"), _estado(), RuntimeError("disco")]

    def leer():
        estado = estados.pop(0)
        if isinstance(estado, Exception):
            raise estado
        return estado

    seguimiento.seguimiento._leer_estado = leer

    with caplog.at_level("INFO", logger="AndroidService"):
        for _ in range(3):
            seguimiento.seguimiento.dar_una_vuelta()

    assert len([r for r in caplog.records if "seguimiento" in r.getMessage()]) == 2


def test_si_no_se_puede_cortar_los_servicios_al_desvincular_queda_en_el_log(seguimiento, caplog):
    def cortar():
        raise RuntimeError("no se pudo detener")

    seguimiento.seguimiento._terminar = cortar
    seguimiento.config.vinculado = False
    seguimiento.ahora += 30

    with caplog.at_level("INFO", logger="AndroidService"):
        seguimiento.seguimiento.dar_una_vuelta()

    assert "no se pudo detener" in caplog.text


def test_una_consulta_de_vinculacion_que_falla_no_corta_los_servicios(seguimiento):
    seguimiento.config.vinculado = True
    seguimiento.ahora += 30
    seguimiento.seguimiento.dar_una_vuelta()

    seguimiento.config.falla = RuntimeError("config.ini ilegible")
    seguimiento.ahora += 30
    seguimiento.seguimiento.dar_una_vuelta()

    assert seguimiento.desvinculaciones == []


def test_el_hilo_da_vueltas_solo_y_se_detiene_enseguida(seguimiento, monkeypatch):
    import threading

    vueltas = threading.Semaphore(0)
    monkeypatch.setattr(service.Seguimiento, "CADA_SEGUNDOS", 0.01)
    monkeypatch.setattr(seguimiento.seguimiento, "dar_una_vuelta", vueltas.release)

    seguimiento.seguimiento.iniciar()
    assert vueltas.acquire(timeout=2) and vueltas.acquire(timeout=2)
    seguimiento.seguimiento.detener()

    assert not seguimiento.seguimiento._hilo.is_alive()
