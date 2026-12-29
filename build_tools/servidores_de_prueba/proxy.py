#!/usr/bin/env python3
"""
Proxy TCP para simular fallas de red entre Fiscalberry y un servidor.

Pasa todo de un lado al otro hasta que le ordenan una falla:

- `agujero`: la red deja de pasar tráfico sin avisarle a nadie. Las conexiones
  abiertas quedan mudas (no se reenvía nada y no se cierra nada: ni FIN ni
  RST) y las nuevas se aceptan pero no llegan al servidor. Es el router que
  perdió la salida, o el equipo intermedio que descarta los paquetes.
- `normal`: la red vuelve. Las conexiones nuevas pasan; las que quedaron
  mudas siguen mudas para siempre, como las de una red que se cortó de verdad.
- `cortar`: todas las conexiones abiertas se cortan con un RST. El modo no
  cambia.
- `estado`: responde en qué modo está y cuántas conexiones tiene.

Si el servidor de destino no atiende, la conexión del cliente se corta.

Eventos que anota: `arranque`, `conexion`, `cierre`, `destino_inalcanzable` y
`orden`.

    python build_tools/servidores_de_prueba/proxy.py servir --puerto 1883 \\
        --destino 127.0.0.1:11883 --control 19001 --eventos proxy-mqtt.jsonl
    python build_tools/servidores_de_prueba/proxy.py ordenar --control 19001 agujero
"""

import argparse
import asyncio
import json
import os
import socket
import struct
import sys

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from servidores_de_prueba.eventos import Registro

ORDENES = ("agujero", "normal", "cortar", "estado")


def _cortar_con_rst(transporte):
    if transporte is None or transporte.is_closing():
        return
    sock = transporte.get_extra_info("socket")
    if sock is not None:
        try:
            # Con linger en cero el cierre manda RST en vez de FIN.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        except OSError:
            pass
    transporte.abort()


class _Lado(asyncio.Protocol):
    """Una de las dos puntas de una conexión que pasa por el proxy."""

    def __init__(self, par, es_cliente):
        self._par = par
        self._es_cliente = es_cliente
        self.transporte = None
        self.cerrado = False

    def connection_made(self, transporte):
        self.transporte = transporte
        if self._es_cliente:
            self._par.llego_el_cliente()

    def data_received(self, datos):
        self._par.llegaron_datos(self._es_cliente, datos)

    def connection_lost(self, error):
        self.cerrado = True
        self._par.se_cerro(self._es_cliente, error)


class _Par:
    """Una conexión del cliente y la que el proxy abrió por ella al destino."""

    def __init__(self, proxy, numero, muda):
        self._proxy = proxy
        self.numero = numero
        self.muda = muda
        self.cliente = _Lado(self, es_cliente=True)
        self.destino = None
        self._en_espera = []
        self._terminada = False

    def llego_el_cliente(self):
        self._proxy.abrir_destino(self)

    def destino_listo(self, lado):
        self.destino = lado
        en_espera, self._en_espera = self._en_espera, []
        if not self.muda:
            for datos in en_espera:
                lado.transporte.write(datos)

    def llegaron_datos(self, del_cliente, datos):
        if self.muda:
            return
        if not del_cliente:
            self.cliente.transporte.write(datos)
        elif self.destino is not None:
            self.destino.transporte.write(datos)
        else:
            self._en_espera.append(datos)

    def se_cerro(self, del_cliente, error):
        if self._terminada:
            return
        otro = self.destino if del_cliente else self.cliente
        falta_el_otro = otro is not None and not otro.cerrado
        if self.muda and falta_el_otro:
            # En un agujero negro ninguna punta se entera de lo que hizo la
            # otra: la que queda sigue abierta hasta que se canse sola.
            return
        self._terminada = True
        self._proxy.termino(self, "cliente" if del_cliente else "destino")
        if not falta_el_otro:
            return
        if isinstance(error, ConnectionResetError):
            _cortar_con_rst(otro.transporte)
        else:
            otro.transporte.close()

    def cortar(self):
        self._terminada = True
        _cortar_con_rst(self.cliente.transporte)
        if self.destino is not None:
            _cortar_con_rst(self.destino.transporte)


class Proxy:

    def __init__(self, destino, registro):
        self._destino = destino
        self._registro = registro
        self._modo = "normal"
        self._pares = set()
        self._numero = 0

    def cliente_nuevo(self):
        self._numero += 1
        par = _Par(self, self._numero, muda=self._modo == "agujero")
        self._pares.add(par)
        return par.cliente

    def abrir_destino(self, par):
        origen = par.cliente.transporte.get_extra_info("peername")
        self._registro.anotar("conexion", n=par.numero, muda=par.muda,
                              origen=f"{origen[0]}:{origen[1]}" if origen else None)
        if not par.muda:
            asyncio.get_running_loop().create_task(self._conectar_al_destino(par))

    async def _conectar_al_destino(self, par):
        try:
            _, lado = await asyncio.get_running_loop().create_connection(
                lambda: _Lado(par, es_cliente=False), *self._destino)
        except OSError as e:
            if par in self._pares and not par.muda:
                self._registro.anotar("destino_inalcanzable", n=par.numero, error=str(e))
                self._pares.discard(par)
                par.cortar()
            return
        if par not in self._pares:
            lado.transporte.abort()
            return
        par.destino_listo(lado)

    def termino(self, par, quien):
        self._pares.discard(par)
        self._registro.anotar("cierre", n=par.numero, quien=quien, muda=par.muda)

    def estado(self):
        return {
            "modo": self._modo,
            "conexiones": len(self._pares),
            "mudas": sum(1 for par in self._pares if par.muda),
        }

    def ordenar(self, orden):
        if orden == "agujero":
            self._modo = "agujero"
            for par in self._pares:
                par.muda = True
        elif orden == "normal":
            self._modo = "normal"
        elif orden == "cortar":
            pares, self._pares = self._pares, set()
            for par in pares:
                par.cortar()
        elif orden != "estado":
            return {"error": f"orden desconocida: {orden}", "ordenes": list(ORDENES)}
        estado = self.estado()
        if orden != "estado":
            self._registro.anotar("orden", orden=orden, **estado)
        return estado

    async def atender_control(self, lector, escritor):
        try:
            linea = await asyncio.wait_for(lector.readline(), 5)
            respuesta = self.ordenar(linea.decode("utf-8", "replace").strip())
            escritor.write((json.dumps(respuesta) + "\n").encode("utf-8"))
            await escritor.drain()
        except (asyncio.TimeoutError, OSError):
            pass
        finally:
            escritor.close()


def ordenar(puerto_de_control, orden, host="127.0.0.1", plazo=5):
    """Le manda una orden a un proxy que está corriendo y devuelve su respuesta."""
    with socket.create_connection((host, puerto_de_control), timeout=plazo) as conexion:
        conexion.sendall((orden + "\n").encode("utf-8"))
        respuesta = b""
        while not respuesta.endswith(b"\n"):
            parte = conexion.recv(4096)
            if not parte:
                break
            respuesta += parte
    return json.loads(respuesta.decode("utf-8"))


async def _servir(opciones):
    registro = Registro(opciones.eventos)
    host_destino, _, puerto_destino = opciones.destino.rpartition(":")
    proxy = Proxy((host_destino, int(puerto_destino)), registro)
    bucle = asyncio.get_running_loop()
    servidor = await bucle.create_server(
        proxy.cliente_nuevo, opciones.host, opciones.puerto, reuse_address=True)
    control = await asyncio.start_server(
        proxy.atender_control, opciones.host_de_control, opciones.control, reuse_address=True)
    registro.anotar("arranque", servidor="proxy", host=opciones.host, puerto=opciones.puerto,
                    destino=opciones.destino, control=opciones.control, pid=os.getpid())
    async with servidor, control:
        await asyncio.gather(servidor.serve_forever(), control.serve_forever())


def leer_opciones(argv=None):
    parser = argparse.ArgumentParser(
        description="Proxy TCP que simula fallas de red (agujero negro, cortes).")
    comandos = parser.add_subparsers(dest="comando", required=True)

    servir = comandos.add_parser("servir", help="levanta el proxy")
    servir.add_argument("--host", default="127.0.0.1",
                        help="dirección en la que escucha (0.0.0.0 para un emulador)")
    servir.add_argument("--puerto", type=int, required=True, help="puerto en el que escucha")
    servir.add_argument("--destino", required=True, help="HOST:PUERTO del servidor de verdad")
    servir.add_argument("--control", type=int, required=True,
                        help="puerto por el que recibe las órdenes")
    servir.add_argument("--host-de-control", default="127.0.0.1")
    servir.add_argument("--eventos", default=None,
                        help="archivo de eventos (JSON por línea); sin esto, a la salida estándar")

    orden = comandos.add_parser("ordenar", help="le manda una orden a un proxy que está corriendo")
    orden.add_argument("--control", type=int, required=True)
    orden.add_argument("--host-de-control", default="127.0.0.1")
    orden.add_argument("orden", choices=ORDENES)
    return parser.parse_args(argv)


def main(argv=None):
    opciones = leer_opciones(argv)
    if opciones.comando == "ordenar":
        print(json.dumps(ordenar(opciones.control, opciones.orden, opciones.host_de_control)))
        return
    try:
        asyncio.run(_servir(opciones))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
