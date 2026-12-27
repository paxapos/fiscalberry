"""
Banco de pruebas: levanta juntos los servidores de mentira y un Fiscalberry de
verdad en otro proceso, con su propia carpeta de configuración.

    equipo --> proxy --> pasarela (Socket.IO, discover, confirmaciones)
    equipo --> proxy --> broker MQTT (mosquitto)
    equipo --> impresora de red

El equipo llega a la pasarela y al broker a través de un proxy cada uno, que es
donde se simulan las fallas de red. Lo que pasó de verdad se lee de los eventos
de cada servidor, no de lo que el equipo dice de sí mismo.
"""

import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
import uuid as _uuid

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from servidores_de_prueba import eventos as _eventos
from servidores_de_prueba import proxy as _proxy
from servidores_de_prueba import publicar as _publicar
from servidores_de_prueba.broker import buscar_mosquitto, buscar_openssl

AQUI = os.path.dirname(os.path.abspath(__file__))
FUENTES = os.path.join(os.path.dirname(os.path.dirname(AQUI)), "src")
LOCAL = "127.0.0.1"
TENANT = "emulador-ci"
IMPRESORA = "caja"


def hay_broker():
    """True si mosquitto está instalado en esta máquina."""
    return buscar_mosquitto() is not None


def puerto_libre():
    with socket.socket() as sock:
        sock.bind((LOCAL, 0))
        return sock.getsockname()[1]


def esperar(condicion, plazo, paso=0.1):
    """Espera a que `condicion()` sea verdadera. Devuelve los segundos que
    tardó, o None si no lo fue dentro del `plazo`."""
    inicio = time.monotonic()
    while True:
        if condicion():
            return time.monotonic() - inicio
        if time.monotonic() - inicio >= plazo:
            return None
        time.sleep(paso)


def _atiende(puerto):
    try:
        socket.create_connection((LOCAL, puerto), timeout=0.5).close()
        return True
    except OSError:
        return False


class Proceso:
    """Un proceso que se puede levantar, matar y volver a levantar."""

    def __init__(self, nombre, argumentos, carpeta, entorno=None):
        self.nombre = nombre
        self._argumentos = argumentos
        self._carpeta = carpeta
        self._entorno = entorno
        self._proceso = None
        self.salida = os.path.join(carpeta, f"{nombre}.salida")

    @property
    def pid(self):
        return self._proceso.pid if self._proceso is not None else None

    def vivo(self):
        return self._proceso is not None and self._proceso.poll() is None

    def levantar(self):
        if self.vivo():
            raise RuntimeError(f"{self.nombre} ya está corriendo")
        with open(self.salida, "ab") as salida:
            self._proceso = subprocess.Popen(
                self._argumentos, cwd=self._carpeta, env=self._entorno,
                stdin=subprocess.DEVNULL, stdout=salida, stderr=subprocess.STDOUT)

    def matar(self):
        """SIGKILL: el proceso no llega a cerrar nada."""
        self._senal(signal.SIGKILL, plazo=10)

    def terminar(self, plazo=40):
        """SIGTERM, y SIGKILL si no terminó en `plazo` segundos."""
        self._senal(signal.SIGTERM, plazo)

    def _senal(self, senal, plazo):
        proceso, self._proceso = self._proceso, None
        if proceso is None or proceso.poll() is not None:
            return
        proceso.send_signal(senal)
        try:
            proceso.wait(plazo)
        except subprocess.TimeoutExpired:
            proceso.kill()
            proceso.wait(10)

    def ultimas_lineas(self, cuantas=40):
        try:
            with open(self.salida, encoding="utf-8", errors="replace") as archivo:
                return "".join(archivo.readlines()[-cuantas:])
        except FileNotFoundError:
            return ""


class Servidor(Proceso):
    """Uno de los servidores de mentira: atiende en `puerto` y anota eventos."""

    def __init__(self, nombre, guion, opciones, carpeta, puerto):
        self.puerto = puerto
        self.ruta_de_eventos = os.path.join(carpeta, f"{nombre}.jsonl")
        argumentos = ([sys.executable, os.path.join(AQUI, guion)] + opciones
                      + ["--eventos", self.ruta_de_eventos])
        super().__init__(nombre, argumentos, carpeta)

    def levantar(self, plazo=20):
        super().levantar()
        if esperar(lambda: _atiende(self.puerto) or not self.vivo(), plazo) is None or not self.vivo():
            # Lo que dijo por su salida y lo último que anotó: el broker deja
            # su log entre los eventos.
            anotado = "\n".join(json.dumps(evento, ensure_ascii=False, sort_keys=True)
                                for evento in self.eventos()[-15:])
            raise RuntimeError(
                f"{self.nombre} no quedó atendiendo en el puerto {self.puerto}:\n"
                + self.ultimas_lineas() + anotado)

    def eventos(self, evento=None):
        return _eventos.leer(self.ruta_de_eventos, evento)


class Proxy(Servidor):
    """El proxy de fallas delante de un servidor."""

    def __init__(self, nombre, destino, carpeta):
        self._control = puerto_libre()
        puerto = puerto_libre()
        super().__init__(
            nombre, "proxy.py",
            ["servir", "--puerto", str(puerto), "--destino", f"{LOCAL}:{destino}",
             "--control", str(self._control)],
            carpeta, puerto)

    def _ordenar(self, orden):
        return _proxy.ordenar(self._control, orden)

    def agujero_negro(self):
        """La red deja de pasar tráfico, sin cerrar nada."""
        return self._ordenar("agujero")

    def normal(self):
        """La red vuelve (las conexiones que quedaron mudas siguen mudas)."""
        return self._ordenar("normal")

    def cortar(self):
        """Corta con RST las conexiones abiertas."""
        return self._ordenar("cortar")

    def estado(self):
        return self._ordenar("estado")


class Equipo(Proceso):
    """
    Un Fiscalberry de verdad (el CLI, como corre en una Raspberry), ya
    vinculado, en su propio proceso y con sus propias carpetas.
    """

    def __init__(self, carpeta, url_del_servidor, puerto_de_la_impresora, uuid=None):
        self.uuid = uuid or f"prueba-{_uuid.uuid4().hex[:12]}"
        self.cliente_mqtt = f"fiscalberry-{self.uuid}"
        self._url_del_servidor = url_del_servidor
        self._puerto_de_la_impresora = puerto_de_la_impresora
        self._carpeta_de_config = os.path.join(carpeta, "equipo", "config", "Fiscalberry")
        self.ruta_del_estado = os.path.join(self._carpeta_de_config, "service_status.json")
        entorno = dict(os.environ)
        for variable in ("FISCALBERRY_MQTT_HOST", "FISCALBERRY_MQTT_PORT"):
            entorno.pop(variable, None)
        base = os.path.join(carpeta, "equipo")
        entorno.update({
            "HOME": base,
            "XDG_CONFIG_HOME": os.path.join(base, "config"),
            "XDG_DATA_HOME": os.path.join(base, "data"),
            "XDG_CACHE_HOME": os.path.join(base, "cache"),
            "XDG_STATE_HOME": os.path.join(base, "state"),
            "PYTHONPATH": FUENTES,
            "PYTHONUNBUFFERED": "1",
            # Los servidores están en esta máquina: nada sale por un proxy.
            "NO_PROXY": f"{LOCAL},localhost",
            "no_proxy": f"{LOCAL},localhost",
        })
        super().__init__("equipo", [sys.executable, "-m", "fiscalberry.cli.main"], carpeta, entorno)
        self._escribir_config()

    def _escribir_config(self):
        os.makedirs(self._carpeta_de_config, exist_ok=True)
        config = f"""[SERVIDOR]
uuid = {self.uuid}
sio_host = {self._url_del_servidor}
sio_password =

[Paxaprinter]
tenant = {TENANT}

[RabbitMq]
create_amqp_binding = false

[Updater]
enabled = false

[{IMPRESORA}]
driver = Network
host = {LOCAL}
port = {self._puerto_de_la_impresora}
"""
        with open(os.path.join(self._carpeta_de_config, "config.ini"), "w", encoding="utf-8") as archivo:
            archivo.write(config)

    def estado(self, edad_maxima=8.0):
        """
        Lo que el equipo publica en su archivo de estado, con `edad` (segundos
        desde que lo escribió). None si no hay archivo, si es más viejo que
        `edad_maxima` o si lo escribió un proceso anterior.
        """
        try:
            with open(self.ruta_del_estado, encoding="utf-8") as archivo:
                estado = json.load(archivo)
        except (FileNotFoundError, ValueError):
            return None
        estado["edad"] = time.time() - estado.get("ts", 0)
        if edad_maxima is not None and estado["edad"] > edad_maxima:
            return None
        if estado.get("pid") != self.pid:
            return None
        return estado

    def conectado(self):
        """True si el equipo dice tener Socket.IO y MQTT conectados."""
        estado = self.estado()
        return bool(estado and estado["sio_connected"] and estado["mqtt_connected"])


def conexiones_por_el_puerto(eventos, cliente, puerto):
    """De los eventos del broker, las veces que `cliente` se presentó habiendo
    entrado por `puerto`. El log del broker dice el puerto al aceptar la
    conexión y el cliente después, con el mismo origen."""
    puerto_de = {}
    conexiones = []
    for evento in eventos:
        if evento.get("ev") == "mqtt_entrada":
            puerto_de[evento.get("origen")] = evento.get("puerto")
        elif (evento.get("ev") == "mqtt_conexion" and evento.get("cliente") == cliente
              and puerto_de.get(evento.get("origen")) == puerto):
            conexiones.append(evento)
    return conexiones


class Banco:
    """
    Todo levantado en `carpeta`. Usar `levantar()` y, al final, `detener()`.

    El equipo es, por omisión, un Fiscalberry de escritorio en esta máquina.
    Para probar otro (la app en un emulador de Android) se pasa `direccion`,
    que es cómo ese equipo ve a esta máquina (10.0.2.2 desde un emulador, que
    llega así al 127.0.0.1 de acá), y `crear_equipo`, que recibe la URL del
    servidor y el puerto de la impresora y devuelve el equipo: algo con
    `uuid`, `cliente_mqtt` y `matar()`.
    """

    def __init__(self, carpeta, ping_interval=25, ping_timeout=20, direccion=LOCAL,
                 crear_equipo=None):
        # Absoluta: cada servidor arranca parado en esta carpeta.
        carpeta = os.path.abspath(carpeta)
        self.carpeta = carpeta
        self.direccion = direccion
        os.makedirs(carpeta, exist_ok=True)

        puerto_broker = puerto_libre()
        carpeta_del_broker = os.path.join(carpeta, "mosquitto")
        # El broker atiende además por TLS, con una CA propia. Los equipos van
        # ahí recién cuando se llama a `pasar_a_mqtt_cifrado()`.
        self.puerto_mqtt_cifrado = puerto_libre() if buscar_openssl() else None
        con_tls = []
        if self.puerto_mqtt_cifrado:
            con_tls = ["--tls-puerto", str(self.puerto_mqtt_cifrado), "--tls-direccion", LOCAL]
            if direccion != LOCAL:
                con_tls += ["--tls-direccion", direccion]
        self.broker = Servidor(
            "broker", "broker.py",
            ["--puerto", str(puerto_broker), "--carpeta", carpeta_del_broker,
             "--persistente"] + con_tls,
            carpeta, puerto_broker)
        self.proxy_mqtt = Proxy("proxy-mqtt", puerto_broker, carpeta)

        puerto_pasarela = puerto_libre()
        con_tls = []
        if self.puerto_mqtt_cifrado:
            con_tls = ["--mqtt-tls-puerto", str(self.puerto_mqtt_cifrado),
                       "--mqtt-ca", os.path.join(carpeta_del_broker, "ca.pem"),
                       "--mqtt-otra-ca", os.path.join(carpeta_del_broker, "otra-ca.pem")]
        self.pasarela = Servidor(
            "pasarela", "pasarela.py",
            ["--puerto", str(puerto_pasarela), "--mqtt-host", direccion,
             "--mqtt-puerto", str(self.proxy_mqtt.puerto), "--tenant", TENANT,
             "--ping-interval", str(ping_interval), "--ping-timeout", str(ping_timeout)] + con_tls,
            carpeta, puerto_pasarela)
        self.proxy_sio = Proxy("proxy-sio", puerto_pasarela, carpeta)

        puerto_impresora = puerto_libre()
        self.impresora = Servidor(
            "impresora", "impresora.py", ["--puerto", str(puerto_impresora)],
            carpeta, puerto_impresora)

        if crear_equipo is None:
            def crear_equipo(url_del_servidor, puerto_de_la_impresora):
                return Equipo(carpeta, url_del_servidor, puerto_de_la_impresora)
        self.url_del_servidor = f"http://{direccion}:{self.proxy_sio.puerto}"
        self.equipo = crear_equipo(self.url_del_servidor, puerto_impresora)
        self._servidores = [self.broker, self.proxy_mqtt, self.pasarela, self.proxy_sio,
                            self.impresora]

    def levantar(self):
        """Levanta los servidores. El equipo se arranca aparte: `equipo.levantar()`."""
        for servidor in self._servidores:
            servidor.levantar()

    def detener(self):
        self.equipo.matar()
        self.detener_servidores()

    def detener_servidores(self):
        for servidor in reversed(self._servidores):
            servidor.matar()

    def publicar(self, *job_ids):
        """Publica trabajos para el equipo, directo en el broker (sin pasar por el proxy)."""
        _publicar.publicar(LOCAL, self.broker.puerto, self.equipo.uuid, job_ids, IMPRESORA)

    def impresos(self):
        """Los `job_id` que llegaron a la impresora, en el orden en que llegaron
        y repetidos si salieron más de una vez."""
        impresos = []
        for ticket in self.impresora.eventos("ticket"):
            impresos.extend(_publicar.trabajos_en(ticket.get("texto", "")))
        return impresos

    def conexiones_sio_del_equipo(self):
        """Las veces que el equipo abrió una conexión de Socket.IO con la pasarela."""
        return [e for e in self.pasarela.eventos("sio_conexion")
                if e.get("uuid") == self.equipo.uuid]

    def conexiones_mqtt_del_equipo(self):
        """Las veces que el equipo se presentó al broker (un evento por CONNECT aceptado)."""
        return [e for e in self.broker.eventos("mqtt_conexion")
                if e.get("cliente") == self.equipo.cliente_mqtt]

    def pasar_a_mqtt_cifrado(self, con_otra_ca=False):
        """Desde ahora la pasarela informa el broker por TLS, y se lo avisa al
        equipo conectado, que tiene que cambiarse de conexión. `con_otra_ca`:
        la autoridad que manda no es la que firmó el certificado del broker."""
        pedido = urllib.request.Request(
            f"http://{LOCAL}:{self.pasarela.puerto}/prueba/mqtt-cifrado",
            data=json.dumps({"activo": True, "con_otra_ca": con_otra_ca}).encode("utf-8"),
            headers={"Content-Type": "application/json"})
        # Sin el proxy que pueda tener configurado esta máquina: es local.
        abridor = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with abridor.open(pedido, timeout=10) as respuesta:
            if not json.load(respuesta).get("activo"):
                raise RuntimeError("la pasarela no pudo pasar al broker cifrado")

    def conexiones_mqtt_cifradas_del_equipo(self):
        """Las veces que el equipo se presentó al broker por la puerta TLS."""
        return conexiones_por_el_puerto(
            self.broker.eventos(), self.equipo.cliente_mqtt, self.puerto_mqtt_cifrado)

    def reemplazos_mqtt_del_equipo(self):
        """Las veces que el broker cerró una conexión del equipo porque llegó
        otra con el mismo identificador."""
        return [e for e in self.broker.eventos("mqtt_reemplazo")
                if e.get("cliente") == self.equipo.cliente_mqtt]

    def informe(self):
        """Las últimas líneas de cada proceso, para entender una falla."""
        partes = []
        for proceso in [self.equipo] + self._servidores:
            partes.append(f"--- {proceso.nombre} ---\n{proceso.ultimas_lineas()}")
        return "\n".join(partes)
