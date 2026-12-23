# coding=utf-8
"""
Los servidores de prueba (build_tools/servidores_de_prueba/) son la vara con
la que se miden las conexiones del equipo: si el proxy de fallas dejara pasar
un cierre durante un "corte mudo", o el lector del log del broker no viera un
cliente pisando a otro, las pruebas de integración medirían otra cosa.
"""

import os
import socket
import sys
import threading

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "build_tools"))

from servidores_de_prueba import banco, broker, publicar  # noqa: E402


# --- el log del broker ---------------------------------------------------------

@pytest.mark.parametrize("linea, evento, datos", [
    ("1798033171: New client connected from 127.0.0.1:50628 as fiscalberry-abc "
     "(p2, c0, k30, u'fiscalberry').",
     "mqtt_conexion",
     {"cliente": "fiscalberry-abc", "origen": "127.0.0.1:50628", "keepalive": 30,
      "sesion_limpia": False}),
    ("1798033171: New client connected from ::1:40001 as publicador (p2, c1, k60).",
     "mqtt_conexion",
     {"cliente": "publicador", "origen": "::1:40001", "keepalive": 60, "sesion_limpia": True}),
    ("1798033171: Client fiscalberry-abc already connected, closing old connection.",
     "mqtt_reemplazo", {"cliente": "fiscalberry-abc"}),
    ("1798033171: Client fiscalberry-abc has exceeded timeout, disconnecting.",
     "mqtt_vencido", {"cliente": "fiscalberry-abc"}),
    ("1798033171: Client fiscalberry-abc closed its connection.",
     "mqtt_desconexion", {"cliente": "fiscalberry-abc"}),
    ("1798033171: Client fiscalberry-abc disconnected.",
     "mqtt_desconexion", {"cliente": "fiscalberry-abc"}),
    ("1798033171: Received PUBACK from fiscalberry-abc (Mid: 3, RC:0)",
     "mqtt_confirmado", {"cliente": "fiscalberry-abc"}),
    ("1798033171: mosquitto version 2.0.18 running", "mqtt_log", {}),
])
def test_el_log_del_broker_se_lee_como_eventos(linea, evento, datos):
    leido, extra = broker.interpretar(linea)

    assert leido == evento
    for clave, valor in datos.items():
        assert extra[clave] == valor


# --- los trabajos de impresión -------------------------------------------------

def test_un_trabajo_publicado_se_reconoce_en_lo_que_recibe_la_impresora():
    import base64
    mensaje = publicar.trabajo("pedido-7", "caja")

    assert mensaje["jobId"] == "pedido-7"
    assert mensaje["printerName"] == "caja"
    ticket = base64.b64decode(mensaje["printRaw"]["data"]).decode()
    assert publicar.trabajos_en(ticket) == ["pedido-7"]
    assert publicar.trabajos_en("cualquier otra cosa\n") == []


# --- el proxy de fallas --------------------------------------------------------

class Eco:
    """Un servidor que devuelve lo que recibe y recuerda quién se conectó."""

    def __init__(self):
        self._escucha = socket.socket()
        self._escucha.bind(("127.0.0.1", 0))
        self._escucha.listen(8)
        self.puerto = self._escucha.getsockname()[1]
        self.conexiones = []
        self.cerradas = []
        threading.Thread(target=self._aceptar, daemon=True).start()

    def _aceptar(self):
        while True:
            try:
                conexion, _ = self._escucha.accept()
            except OSError:
                return
            self.conexiones.append(conexion)
            threading.Thread(target=self._atender, args=(conexion,), daemon=True).start()

    def _atender(self, conexion):
        try:
            while True:
                datos = conexion.recv(4096)
                if not datos:
                    break
                conexion.sendall(datos)
        except OSError:
            pass
        self.cerradas.append(conexion)

    def cerrar(self):
        self._escucha.close()
        for conexion in self.conexiones:
            conexion.close()


@pytest.fixture(scope="module")
def eco():
    servidor = Eco()
    yield servidor
    servidor.cerrar()


@pytest.fixture(scope="module")
def proxy(eco, tmp_path_factory):
    proxy = banco.Proxy("proxy", eco.puerto, str(tmp_path_factory.mktemp("proxy")))
    proxy.levantar()
    yield proxy
    proxy.terminar(plazo=5)


@pytest.fixture
def conectar(proxy):
    proxy.normal()
    abiertos = []

    def abrir():
        cliente = socket.create_connection(("127.0.0.1", proxy.puerto), timeout=3)
        abiertos.append(cliente)
        return cliente

    yield abrir
    for cliente in abiertos:
        cliente.close()
    proxy.normal()


def _ida_y_vuelta(cliente, datos=b"hola"):
    cliente.sendall(datos)
    return cliente.recv(len(datos))


def _no_llega_nada(cliente, segundos=0.6):
    """True si en ese tiempo no llegó ni un byte ni un cierre."""
    cliente.settimeout(segundos)
    try:
        cliente.recv(1)
    except socket.timeout:
        return True
    return False


def test_el_proxy_pasa_los_datos_en_los_dos_sentidos(conectar):
    assert _ida_y_vuelta(conectar()) == b"hola"


def test_en_el_agujero_negro_no_pasa_nada_y_nadie_se_entera(conectar, proxy, eco):
    cliente = conectar()
    assert _ida_y_vuelta(cliente) == b"hola"
    del_otro_lado = eco.conexiones[-1]

    estado = proxy.agujero_negro()
    assert estado["modo"] == "agujero"
    cliente.sendall(b"se pierde")

    assert _no_llega_nada(cliente)
    # Ni siquiera si el servidor cierra: un corte mudo no avisa.
    del_otro_lado.close()
    assert _no_llega_nada(cliente)


def test_en_el_agujero_negro_una_conexion_nueva_se_acepta_y_queda_muda(conectar, proxy, eco):
    proxy.agujero_negro()
    antes = len(eco.conexiones)

    cliente = conectar()
    cliente.sendall(b"hay alguien?")

    assert _no_llega_nada(cliente)
    assert len(eco.conexiones) == antes, "no tiene que llegar al servidor"


def test_al_volver_la_red_la_conexion_vieja_sigue_muerta_y_una_nueva_anda(conectar, proxy):
    vieja = conectar()
    assert _ida_y_vuelta(vieja) == b"hola"
    proxy.agujero_negro()

    proxy.normal()

    vieja.sendall(b"sigo aca?")
    assert _no_llega_nada(vieja)
    assert _ida_y_vuelta(conectar(), b"nueva") == b"nueva"


def test_cortar_le_manda_un_reset_a_cada_conexion(conectar, proxy):
    cliente = conectar()
    assert _ida_y_vuelta(cliente) == b"hola"

    proxy.cortar()

    cliente.settimeout(3)
    with pytest.raises(ConnectionResetError):
        cliente.recv(1)
    assert _ida_y_vuelta(conectar(), b"otra") == b"otra"


def test_si_el_servidor_cierra_el_cliente_lo_ve_cerrado(conectar, eco):
    cliente = conectar()
    assert _ida_y_vuelta(cliente) == b"hola"

    eco.conexiones[-1].shutdown(socket.SHUT_RDWR)
    eco.conexiones[-1].close()

    cliente.settimeout(3)
    try:
        assert cliente.recv(1) == b""
    except ConnectionResetError:
        pass


def test_el_proxy_deja_anotado_lo_que_hizo(conectar, proxy):
    conectar()
    proxy.agujero_negro()
    proxy.normal()

    ordenes = [e["orden"] for e in proxy.eventos("orden")]
    assert ordenes[-2:] == ["agujero", "normal"]
    assert proxy.eventos("arranque")[0]["servidor"] == "proxy"
    assert proxy.eventos("conexion")
