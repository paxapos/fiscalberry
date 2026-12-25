# coding=utf-8
"""
La escucha de la pantalla de vinculación.

Mientras el equipo no está vinculado, la pantalla espera por Socket.IO el
mensaje `start_rabbit`, que es el que trae a qué tenant quedó asignado. Antes
lo hacía con la misma clase que usa el servicio de impresión, y eso traía dos
problemas:

- Un solo intento de conexión: si el servidor no respondía en ese momento, la
  pantalla se quedaba mostrando el QR para siempre aunque el equipo ya
  estuviera vinculado del lado del servidor.
- Al llegar `start_rabbit` levantaba un cliente MQTT en el proceso de la
  pantalla, con el mismo identificador que el del servicio: el broker los
  desconectaba uno al otro.

La escucha reintenta, y al recibir el mensaje solo guarda los datos de la
vinculación.
"""

import os
import subprocess
import sys
import threading

import pytest

pytest.importorskip("socketio")

from fiscalberry.common import conexion_sio  # noqa: E402
from fiscalberry.common import escucha_de_adopcion  # noqa: E402
from fiscalberry.common.escucha_de_adopcion import EscuchaDeAdopcion  # noqa: E402
from soporte_sio import ClienteFalso, ConfigFalso, esperar_hasta  # noqa: E402

SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))


class ReintentosAlToque:
    """Sin pausa, para no esperar en los tests. Anota lo que le piden."""

    creados = []

    def __init__(self, *a, **k):
        self.esperas = 0
        self.reinicios = 0
        ReintentosAlToque.creados.append(self)

    def esperar(self, parar):
        self.esperas += 1
        return parar.wait(0.01)

    def reiniciar(self):
        self.reinicios += 1


@pytest.fixture
def escucha(monkeypatch):
    ClienteFalso.reiniciar()
    ReintentosAlToque.creados = []
    monkeypatch.setattr(conexion_sio.socketio, "Client", ClienteFalso)
    monkeypatch.setattr(escucha_de_adopcion, "Reintentos", ReintentosAlToque)
    guardados = []
    monkeypatch.setattr(escucha_de_adopcion.config_del_servidor, "persistir",
                        lambda data, *a, **k: guardados.append(data))
    config = ConfigFalso(adoptado=False, valores={
        ("SERVIDOR", "sio_host"): "http://servidor",
        ("SERVIDOR", "uuid"): "uuid-de-prueba",
    })
    monkeypatch.setattr(escucha_de_adopcion, "Configberry", lambda: config)

    instancia = EscuchaDeAdopcion()
    instancia.guardados = guardados
    instancia.config = config
    yield instancia
    instancia.detener()


def _conectada(escucha, cuantos=1):
    assert esperar_hasta(
        lambda: len(ClienteFalso.creados) >= cuantos and ClienteFalso.creados[-1].connected)
    return ClienteFalso.creados[-1]


def test_conecta_con_los_datos_del_config(escucha):
    escucha.iniciar()

    cliente = _conectada(escucha)

    assert cliente.connect_url == "http://servidor"
    assert cliente.connect_kwargs["headers"]["x-uuid"] == "uuid-de-prueba"
    assert cliente.connect_kwargs["namespaces"] == "/paxaprinter"


def test_start_rabbit_guarda_la_vinculacion_y_nada_mas(escucha):
    escucha.iniciar()
    cliente = _conectada(escucha)
    datos = {"RabbitMq": {"user": "u", "password": "p"}, "Paxaprinter": {"tenant": "un-local"}}

    cliente.recibir("start_rabbit", datos)

    assert escucha.guardados == [datos]


def test_no_carga_mqtt_ni_el_spooler_en_el_proceso_de_la_pantalla():
    """Con importar la escucha no puede venir nada del camino de impresión."""
    codigo = (
        "import sys\n"
        "import fiscalberry.common.escucha_de_adopcion\n"
        "prohibidos = ['paho', 'fiscalberry.common.rabbitmq.process_handler',\n"
        "              'fiscalberry.common.rabbitmq.consumer',\n"
        "              'fiscalberry.common.fiscalberry_sio',\n"
        "              'fiscalberry.common.ComandosHandler',\n"
        "              'fiscalberry.common.print_spooler']\n"
        "print([m for m in prohibidos if m in sys.modules])\n"
    )
    entorno = dict(os.environ, PYTHONPATH=SRC)

    salida = subprocess.run([sys.executable, "-c", codigo], env=entorno, text=True,
                            capture_output=True, timeout=60)

    assert salida.returncode == 0, salida.stderr
    assert salida.stdout.strip().splitlines()[-1] == "[]"


def test_si_el_primer_intento_falla_sigue_intentando(escucha):
    fallos = []

    def sin_servidor(cliente):
        if len(fallos) < 3:
            fallos.append(1)
            raise RuntimeError("Connection refused")

    ClienteFalso.al_conectar = sin_servidor
    escucha.iniciar()

    cliente = _conectada(escucha, cuantos=4)

    assert len(fallos) == 3
    cliente.recibir("start_rabbit", {"Paxaprinter": {"tenant": "un-local"}})
    assert len(escucha.guardados) == 1


def test_si_la_conexion_se_cae_vuelve_a_conectar(escucha):
    escucha.iniciar()
    primero = _conectada(escucha)

    primero.cortar()

    segundo = _conectada(escucha, cuantos=2)
    assert segundo is not primero
    assert ReintentosAlToque.creados[-1].esperas >= 1


def test_cuando_el_equipo_queda_vinculado_deja_de_escuchar(escucha):
    """El servicio de impresión va a conectar con el mismo uuid: no pueden
    quedar dos conexiones del mismo equipo."""
    escucha.iniciar()
    cliente = _conectada(escucha)

    escucha.config.adoptado = True
    cliente.recibir("start_rabbit", {"Paxaprinter": {"tenant": "un-local"}})

    assert esperar_hasta(lambda: not escucha.activa())
    assert esperar_hasta(lambda: cliente.connected is False)
    assert not esperar_hasta(lambda: len(ClienteFalso.creados) > 1, segundos=0.2), \
        "no reintenta después de vincularse"


def test_si_el_mensaje_no_alcanza_para_vincular_sigue_escuchando(escucha):
    escucha.iniciar()
    cliente = _conectada(escucha)

    cliente.recibir("start_rabbit", {"RabbitMq": {}})

    assert not esperar_hasta(lambda: not escucha.activa(), segundos=0.2)
    assert cliente.connected


def test_detener_cierra_la_conexion_y_no_reintenta(escucha):
    escucha.iniciar()
    cliente = _conectada(escucha)

    escucha.detener()

    assert not escucha.activa()
    assert esperar_hasta(lambda: cliente.connected is False)
    assert not esperar_hasta(lambda: len(ClienteFalso.creados) > 1, segundos=0.2)


def test_detener_justo_cuando_reintenta_no_deja_una_conexion_viva(escucha, monkeypatch):
    """Si `detener()` mira cuál es la conexión y recién después avisa que hay
    que parar, en el medio el hilo puede abrir la conexión siguiente: nadie la
    cierra y queda conectada con el uuid que va a usar el servicio."""
    en_pausa, fin_de_la_pausa = threading.Event(), threading.Event()

    class ReintentosConPausa:
        def __init__(self, *a, **k):
            pass

        def esperar(self, parar):
            en_pausa.set()
            fin_de_la_pausa.wait(timeout=3)
            return parar.is_set()

        def reiniciar(self):
            pass

    class LockQueFrenaAlSoltar:
        """Deja al hilo que detiene parado justo después de soltar el lock."""

        def __init__(self):
            self._lock = threading.Lock()
            self.frenar_a = None
            self.solto = threading.Event()
            self.seguir = threading.Event()

        def __enter__(self):
            self._lock.acquire()

        def __exit__(self, *a):
            self._lock.release()
            if threading.current_thread() is self.frenar_a:
                self.solto.set()
                self.seguir.wait(timeout=3)

    def falla_el_primero(cliente):
        if len(ClienteFalso.creados) == 1:
            raise RuntimeError("Connection refused")

    monkeypatch.setattr(escucha_de_adopcion, "Reintentos", ReintentosConPausa)
    ClienteFalso.al_conectar = falla_el_primero
    escucha.iniciar()
    assert en_pausa.wait(timeout=3), "el primer intento falló y está por reintentar"
    hilo = escucha._hilo
    lock = escucha._lock = LockQueFrenaAlSoltar()
    lock.frenar_a = threading.current_thread()

    def el_hilo_reintenta_mientras_detienen():
        lock.solto.wait(timeout=3)
        fin_de_la_pausa.set()
        esperar_hasta(lambda: not hilo.is_alive()
                      or (len(ClienteFalso.creados) > 1 and ClienteFalso.creados[-1].connected))
        lock.seguir.set()

    threading.Thread(target=el_hilo_reintenta_mientras_detienen, daemon=True).start()
    escucha.detener()
    lock.frenar_a = None

    assert esperar_hasta(lambda: not hilo.is_alive()), "la escucha siguió después de detener"
    assert not any(cliente.connected for cliente in ClienteFalso.creados)


def test_detener_no_bloquea_a_la_pantalla_con_la_red_muerta(escucha, monkeypatch):
    import time

    monkeypatch.setattr(conexion_sio, "ESPERA_DE_CIERRE", 0.2)
    ClienteFalso.desconexion_colgada = threading.Event()
    escucha.iniciar()
    _conectada(escucha)

    inicio = time.monotonic()
    escucha.detener()

    assert time.monotonic() - inicio < 0.1
    ClienteFalso.desconexion_colgada.set()


def test_un_mensaje_que_llega_despues_de_detener_no_guarda_nada(escucha):
    escucha.iniciar()
    cliente = _conectada(escucha)
    escucha.detener()

    cliente.recibir("start_rabbit", {"Paxaprinter": {"tenant": "un-local"}})

    assert escucha.guardados == []


def test_iniciar_dos_veces_no_abre_dos_conexiones(escucha):
    escucha.iniciar()
    _conectada(escucha)

    escucha.iniciar()

    assert not esperar_hasta(lambda: len(ClienteFalso.creados) > 1, segundos=0.2)


def test_se_puede_volver_a_iniciar_despues_de_detener(escucha):
    escucha.iniciar()
    _conectada(escucha)
    escucha.detener()
    assert esperar_hasta(lambda: not escucha.activa())

    escucha.iniciar()

    assert _conectada(escucha, cuantos=2).connected


def test_detener_sin_haber_iniciado_no_falla(escucha):
    escucha.detener()
    escucha.detener()


def test_sin_servidor_configurado_no_arranca(escucha):
    escucha.config._valores.pop(("SERVIDOR", "sio_host"))

    escucha.iniciar()

    assert not escucha.activa()
    assert ClienteFalso.creados == []


def test_el_servidor_y_el_uuid_se_pueden_pasar_a_mano(escucha):
    otra = EscuchaDeAdopcion(servidor="http://otro", uuid="otro-uuid")
    otra.iniciar()

    cliente = _conectada(otra)

    assert cliente.connect_url == "http://otro"
    assert cliente.connect_kwargs["headers"]["x-uuid"] == "otro-uuid"
    otra.detener()


def test_un_error_al_guardar_no_tumba_la_escucha(escucha, monkeypatch):
    def explota(data, *a, **k):
        raise OSError("disco lleno")

    monkeypatch.setattr(escucha_de_adopcion.config_del_servidor, "persistir", explota)
    escucha.iniciar()
    cliente = _conectada(escucha)

    cliente.recibir("start_rabbit", {"Paxaprinter": {"tenant": "un-local"}})

    assert escucha.activa()
