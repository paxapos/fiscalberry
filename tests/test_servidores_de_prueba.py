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
    ("1798033171: New connection from 127.0.0.1:50628 on port 8883.",
     "mqtt_entrada", {"origen": "127.0.0.1:50628", "puerto": 8883}),
    ("1798033171: mosquitto version 2.0.18 running", "mqtt_log", {}),
])
def test_el_log_del_broker_se_lee_como_eventos(linea, evento, datos):
    leido, extra = broker.interpretar(linea)

    assert leido == evento
    for clave, valor in datos.items():
        assert extra[clave] == valor


def test_el_broker_escribe_su_log_donde_cada_linea_sale_en_el_momento(tmp_path):
    """Por la salida estándar, hacia un programa, mosquitto 2.0.11 (el de
    Ubuntu 22.04) junta las líneas y las suelta de a muchas: la prueba pregunta
    "¿se conectó?" y el broker todavía no lo contó. La salida de errores no se
    acumula en ninguna versión."""
    opciones = broker.leer_opciones(["--puerto", "1883"])

    with open(broker._configuracion(opciones, str(tmp_path)), encoding="utf-8") as archivo:
        lineas = archivo.read().splitlines()

    assert [linea for linea in lineas if linea.startswith("log_dest")] == ["log_dest stderr"]


# --- el broker con TLS ---------------------------------------------------------

def test_el_broker_escucha_ademas_por_tls_solo_si_se_le_pide(tmp_path):
    sin_tls = broker.leer_opciones(["--puerto", "1883"])
    con_tls = broker.leer_opciones(["--puerto", "1883", "--tls-puerto", "8883"])

    def configuracion(opciones):
        with open(broker._configuracion(opciones, str(tmp_path)), encoding="utf-8") as archivo:
            return archivo.read().splitlines()

    assert [linea for linea in configuracion(sin_tls) if linea.startswith("listener")] == [
        "listener 1883 127.0.0.1"]
    lineas = configuracion(con_tls)
    assert "listener 8883 127.0.0.1" in lineas
    cifrado = lineas[lineas.index("listener 8883 127.0.0.1"):]
    assert f"certfile {tmp_path}/servidor.pem" in cifrado
    assert f"keyfile {tmp_path}/servidor.key" in cifrado
    # El certificado es de la puerta cifrada: la de siempre queda sin cifrar.
    sin_cifrar = lineas[lineas.index("listener 1883 127.0.0.1"):lineas.index("listener 8883 127.0.0.1")]
    assert not [linea for linea in sin_cifrar if linea.startswith(("certfile", "keyfile"))]


@pytest.mark.skipif(broker.buscar_openssl() is None, reason="openssl no está instalado")
def test_el_certificado_del_broker_vale_para_las_direcciones_por_las_que_lo_ven(tmp_path):
    """La app valida el certificado contra la dirección a la que se conecta:
    desde un emulador el broker es 10.0.2.2, no 127.0.0.1."""
    import ssl
    broker.hacer_certificados(str(tmp_path), ["127.0.0.1", "10.0.2.2"])

    del_servidor = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    del_servidor.load_cert_chain(tmp_path / "servidor.pem", tmp_path / "servidor.key")
    escucha = socket.create_server(("127.0.0.1", 0))
    puerto = escucha.getsockname()[1]

    def atender():
        for _ in range(4):
            try:
                conexion, _origen = escucha.accept()
                with del_servidor.wrap_socket(conexion, server_side=True) as cifrada:
                    cifrada.recv(1)
            except (ssl.SSLError, OSError):
                pass

    hilo = threading.Thread(target=atender, daemon=True)
    hilo.start()
    ca = (tmp_path / "ca.pem").read_text(encoding="utf-8")

    def conectar(contexto, nombre):
        with socket.create_connection(("127.0.0.1", puerto), timeout=5) as crudo:
            with contexto.wrap_socket(crudo, server_hostname=nombre) as cifrada:
                cifrada.sendall(b"x")

    con_la_ca = ssl.create_default_context(cadata=ca)
    conectar(con_la_ca, "127.0.0.1")
    conectar(con_la_ca, "10.0.2.2")
    otra_ca = (tmp_path / "otra-ca.pem").read_text(encoding="utf-8")
    for no_la_firmo in (ssl.create_default_context(), ssl.create_default_context(cadata=otra_ca)):
        with pytest.raises(ssl.SSLCertVerificationError):
            conectar(no_la_firmo, "127.0.0.1")
    escucha.close()
    assert "PRIVATE KEY" not in ca


# --- la pasarela ---------------------------------------------------------------

def _opciones_de_la_pasarela(tmp_path, *extra):
    from servidores_de_prueba import pasarela
    return pasarela, pasarela.leer_opciones(
        ["--mqtt-host", "10.0.2.2", "--mqtt-puerto", "1883", *extra])


def test_la_pasarela_manda_el_broker_sin_cifrar_mientras_no_se_le_pida_otra_cosa(tmp_path):
    pasarela, opciones = _opciones_de_la_pasarela(tmp_path)

    config = pasarela.config_del_broker(opciones, "equipo-1", cifrado=False)

    assert config["RabbitMq"]["host"] == "10.0.2.2"
    assert config["RabbitMq"]["mqtt_port"] == "1883"
    assert config["RabbitMq"]["queue"] == "equipo-1"
    assert "use_tls" not in config["RabbitMq"] and "ca_cert" not in config["RabbitMq"]


def test_la_pasarela_puede_mandar_el_broker_cifrado_con_su_ca(tmp_path):
    """Como PaxaPos cuando el broker es TLS con una CA propia: `use_tls`, el
    puerto cifrado y la CA como texto en `ca_cert`."""
    ca = tmp_path / "ca.pem"
    ca.write_text("-----BEGIN CERTIFICATE-----\nabc\n-----END CERTIFICATE-----\n", encoding="utf-8")
    pasarela, opciones = _opciones_de_la_pasarela(
        tmp_path, "--mqtt-tls-puerto", "8883", "--mqtt-ca", str(ca))

    config = pasarela.config_del_broker(opciones, "equipo-1", cifrado=True)

    assert config["RabbitMq"]["mqtt_port"] == "8883"
    assert config["RabbitMq"]["use_tls"] is True
    assert config["RabbitMq"]["ca_cert"] == ca.read_text(encoding="utf-8")
    assert config["RabbitMq"]["host"] == "10.0.2.2"


def test_la_pasarela_puede_mandar_una_ca_que_no_firmo_el_certificado(tmp_path):
    otra_ca = tmp_path / "otra-ca.pem"
    otra_ca.write_text("-----BEGIN CERTIFICATE-----\nxyz\n-----END CERTIFICATE-----\n",
                       encoding="utf-8")
    pasarela, opciones = _opciones_de_la_pasarela(
        tmp_path, "--mqtt-tls-puerto", "8883", "--mqtt-otra-ca", str(otra_ca))

    config = pasarela.config_del_broker(opciones, "equipo-1", cifrado=True, con_otra_ca=True)

    assert config["RabbitMq"]["use_tls"] is True
    assert config["RabbitMq"]["ca_cert"] == otra_ca.read_text(encoding="utf-8")


def test_el_banco_distingue_las_conexiones_que_entraron_por_la_puerta_cifrada():
    eventos = [
        {"ev": "mqtt_entrada", "origen": "127.0.0.1:1000", "puerto": 1883},
        {"ev": "mqtt_conexion", "origen": "127.0.0.1:1000", "cliente": "equipo"},
        {"ev": "mqtt_entrada", "origen": "127.0.0.1:1001", "puerto": 8883},
        {"ev": "mqtt_conexion", "origen": "127.0.0.1:1001", "cliente": "otro"},
        {"ev": "mqtt_entrada", "origen": "127.0.0.1:1002", "puerto": 8883},
        {"ev": "mqtt_conexion", "origen": "127.0.0.1:1002", "cliente": "equipo"},
        # El sistema reusa el puerto de origen: cuenta la última entrada.
        {"ev": "mqtt_entrada", "origen": "127.0.0.1:1002", "puerto": 1883},
        {"ev": "mqtt_conexion", "origen": "127.0.0.1:1002", "cliente": "equipo"},
    ]

    cifradas = banco.conexiones_por_el_puerto(eventos, "equipo", 8883)

    assert cifradas == [eventos[5]]


def test_el_banco_anda_igual_si_le_pasan_una_carpeta_relativa(tmp_path, monkeypatch):
    """Cada servidor arranca parado en la carpeta del banco: una ruta relativa
    a otro lado le quedaría apuntando a cualquier parte y no levantaría."""
    monkeypatch.chdir(tmp_path)

    armado = banco.Banco("resultado/conexion", crear_equipo=lambda url, puerto: None)

    assert armado.carpeta == str(tmp_path / "resultado" / "conexion")
    for servidor in (armado.broker, armado.pasarela, armado.impresora, armado.proxy_sio):
        assert os.path.isabs(servidor.ruta_de_eventos)
        assert os.path.isabs(servidor.salida)
        for argumento in servidor._argumentos:
            assert "resultado" not in argumento or os.path.isabs(argumento), argumento


def test_si_un_servidor_no_levanta_el_error_trae_lo_ultimo_que_anoto(tmp_path):
    """El broker escribe su log como eventos, no por su salida: sin esto, de
    un mosquitto que no arranca no quedaba dicho por qué."""
    servidor = banco.Servidor("broker", "broker.py", ["--puerto", "1"], str(tmp_path),
                              banco.puerto_libre())
    with open(servidor.ruta_de_eventos, "w", encoding="utf-8") as archivo:
        archivo.write('{"ev": "mqtt_log", "linea": "Error: Unable to open config file", "t": 1}\n')
    servidor._argumentos = [sys.executable, "-c", "print('no arranco')"]

    with pytest.raises(RuntimeError) as error:
        servidor.levantar(plazo=10)

    assert "no arranco" in str(error.value)
    assert "Unable to open config file" in str(error.value)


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
