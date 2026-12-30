#!/usr/bin/env python3
# coding=utf-8
"""
Las conexiones de la app, probadas en un emulador de Android.

    python build_tools/probar_conexion_en_emulador.py \\
        --config /data/data/com.paxapos.fiscalberry/shared_prefs/Fiscalberry/config.ini \\
        --salida resultado-emulador/conexion

Lo llama build_tools/probar_en_emulador.sh al final, con la app ya instalada y
vinculada a un tenant de mentira. Levanta en esta máquina los servidores de
build_tools/servidores_de_prueba (pasarela Socket.IO, broker MQTT, impresora de
red y un proxy de fallas delante de la pasarela y del broker), apunta la app a
ellos por su config.ini (el emulador ve a esta máquina como 10.0.2.2) y
comprueba, en un Android de verdad:

  1. que el servicio se conecta a Socket.IO y a MQTT e imprime;
  2. que mantiene el candado de CPU y el de Wi-Fi, la notificación fija y el
     vigía programado;
  3. que si se cae la pasarela, o el broker, vuelve a conectarse solo, y que
     lo que le pasa a una conexión no toca a la otra;
  4. que nota una red que deja de pasar tráfico sin avisar, y vuelve;
  5. que si Android mata el proceso del servicio, vuelve, se conecta e imprime
     una sola vez lo que llegó mientras estaba muerto;
  6. que con la pantalla apagada, desenchufado y en reposo (Doze) las
     conexiones siguen arriba y un trabajo se imprime;
  7. que el vigía, corrido a mano con el servicio detenido, lo vuelve a
     iniciar o deja el aviso de "no está imprimiendo", sin cerrarse con error.

Lo que se da por cierto es lo que vieron los servidores (los eventos de la
pasarela, el log del broker, lo que recibió la impresora). Lo que la app dice
de sí misma (su archivo de estado) es parte de lo que se prueba.

La app nunca llega al PaxaPos de verdad: el emulador arranca con un DNS que no
contesta y la app se apunta a una dirección IP. Antes de abrirla se comprueba
que el emulador no resuelva nombres de Internet; si resuelve, no se la abre.

Las partes que no dependen de Android (`Etapa`) se prueban en la PC contra un
Fiscalberry de escritorio: tests/integracion/test_etapa_de_conexion.py.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid as _uuid
from dataclasses import dataclass
from xml.etree import ElementTree

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from servidores_de_prueba.banco import Banco, Servidor, esperar, hay_broker, puerto_libre  # noqa: E402

PKG = "com.paxapos.fiscalberry"
PROCESO_UI = PKG
PROCESO_SERVICIO = PKG + ":service_fiscalberryservice"
ACTIVIDAD = PKG + "/org.kivy.android.PythonActivity"
SERVICIO = PKG + "/.ServiceFiscalberryservice"
CANDADO_DE_CPU = "Fiscalberry:ServiceWakeLock"
ID_DEL_VIGIA = 4801
# Los números de las dos notificaciones de la app (Avisos.java).
NOTIFICACION_DEL_SERVICIO = 1
NOTIFICACION_NO_ESTA_IMPRIMIENDO = 2
TITULO_NO_ESTA_IMPRIMIENDO = "Fiscalberry no está imprimiendo"
VOLCADO_DE_PANTALLA = "/data/local/tmp/fiscalberry-pantalla.xml"
# Cómo ve el emulador a la máquina que lo corre (su 127.0.0.1).
DIRECCION_DEL_ANFITRION = "10.0.2.2"
TENANT = "emulador-ci"
IMPRESORA = "caja"
# Un nombre que solo existe en Internet: si el emulador lo resuelve, tiene
# salida de verdad y la app no se abre.
NOMBRE_DE_INTERNET = "example.com"


@dataclass
class Plazos:
    """Los plazos que se hacen cumplir, en segundos. Los de un emulador en la
    CI: lo medido en la PC (tests/integracion) más el margen de un Android
    emulado y de leer cada cosa por adb."""
    # Desde que se abre la app hasta estar conectado a todo.
    arranque: float = 120
    # Notar un servidor que se cayó cerrando la conexión.
    aviso_de_caida: float = 20
    # Desde que el servidor vuelve hasta estar conectado otra vez (la espera
    # entre reintentos tiene un tope de 30 s).
    recuperacion: float = 50
    # Notar una red que dejó de pasar tráfico (Socket.IO: 45 s; MQTT: 60 s).
    corte_mudo: float = 85
    # Lo que tarda en salir por la impresora un trabajo ya publicado.
    impresion: float = 30
    # Desde que matan al proceso del servicio hasta que imprime de nuevo.
    vuelta_del_servicio: float = 120
    # Lo mismo, si la CPU se durmió antes de que Android lo reiniciara: primero
    # tiene que sonar la alarma de Despertador.java (hasta 5 minutos y cuarto).
    vuelta_en_reposo: float = 400
    # Cuánto se deja al equipo en reposo.
    reposo: float = 120
    # Lo que tarda el vigía en actuar una vez que Android lo corre.
    vigia: float = 60
    # Lo que espera la pantalla a que el servicio termine solo
    # (ServicioAndroid.PLAZO_PARA_TERMINAR_SECONDS).
    detencion: float = 30
    # Cuánto se mira que siga detenido, con la app recién abierta.
    detenido: float = 45


class Falla(Exception):
    """Algo no se cumplió: la parte termina y se informa."""


class Informe:
    """Lo que se va diciendo en la salida, con el formato de probar_en_emulador.sh."""

    def __init__(self):
        self.fallas = []
        self.mediciones = {}

    def paso(self, titulo):
        print(f"\n--- {titulo} ---", flush=True)

    def bien(self, texto):
        print(f"  OK    {texto}", flush=True)

    def aviso(self, texto):
        print(f"  aviso: {texto}", flush=True)

    def falla(self, texto):
        self.fallas.append(texto)
        print(f"  FALLA {texto}", flush=True)
        print(f"::error::{texto.splitlines()[0]}", flush=True)

    def medir(self, nombre, segundos):
        self.mediciones[nombre] = round(segundos, 1)
        print(f"  midió {nombre}: {segundos:.1f} s", flush=True)
        return segundos


# ---------------------------------------------------------------------------
# Lo que no depende de Android
# ---------------------------------------------------------------------------

class Etapa:
    """
    Las partes de la prueba que valen para cualquier equipo. `banco.equipo`
    tiene que tener `uuid`, `cliente_mqtt`, `estado()`, `conectado()`,
    `pid_del_servicio()` y `matar_el_servicio()` (que lo mata sin aviso; que
    vuelva es cosa del equipo, como en Android).
    """

    def __init__(self, banco, informe, plazos, paso_de_sondeo=1.0):
        self.banco = banco
        self.equipo = banco.equipo
        self.informe = informe
        self.plazos = plazos
        self._paso = paso_de_sondeo
        self._reemplazos_antes = 0

    # -- apoyo --------------------------------------------------------------

    def esperar(self, que, condicion, plazo):
        """Los segundos que tardó `condicion`; Falla si no se cumplió en `plazo`."""
        tardo = esperar(condicion, plazo, self._paso)
        if tardo is None:
            raise Falla(f"{que}: no pasó en {plazo:.0f} s")
        return tardo

    def _estado(self):
        return self.equipo.estado() or {}

    def _impresos(self, prefijo):
        return [job for job in self.banco.impresos() if job.startswith(prefijo)]

    def imprimir(self, trabajos, plazo=None):
        """Publica los trabajos y espera a que salgan. Los segundos que tardó."""
        prefijo = trabajos[0].rsplit("-", 1)[0] + "-"
        inicio = time.monotonic()
        self.banco.publicar(*trabajos)
        self.esperar(f"imprimir {', '.join(trabajos)}",
                     lambda: set(trabajos) <= set(self._impresos(prefijo)),
                     plazo or self.plazos.impresion)
        return time.monotonic() - inicio

    def una_sola_vez(self, prefijo, esperados):
        """Lo que salió por la impresora con ese prefijo es justo `esperados`."""
        # Un repetido saldría enseguida después del original.
        time.sleep(2)
        impresos = self._impresos(prefijo)
        if impresos != esperados:
            raise Falla(f"por la impresora salió {impresos} y tenía que salir {esperados}")

    def sin_reemplazos(self):
        """Durante la parte que está corriendo; lo de una anterior ya se informó."""
        reemplazos = len(self.banco.reemplazos_mqtt_del_equipo()) - self._reemplazos_antes
        if reemplazos:
            raise Falla("el broker cerró una conexión del equipo porque llegó otra con el "
                        f"mismo identificador ({reemplazos} vez/veces): dos conexiones "
                        "MQTT del mismo equipo se pisan")

    def sanear(self):
        """Antes de cada parte todo está arriba y conectado: una parte que
        falló a mitad de camino no arrastra a las que siguen."""
        banco = self.banco
        for proxy in (banco.proxy_mqtt, banco.proxy_sio):
            if proxy.vivo():
                proxy.normal()
        for servidor in (banco.broker, banco.proxy_mqtt, banco.pasarela, banco.proxy_sio,
                         banco.impresora):
            if not servidor.vivo():
                servidor.levantar()
        self.esperar("el equipo conectado a todo antes de empezar la parte",
                     self.equipo.conectado, self.plazos.vuelta_del_servicio)

    def correr(self, titulo, parte, sanear=True):
        """Corre una parte y, al final, mira que en ella el equipo no haya
        tenido dos conexiones MQTT a la vez. True si pasó."""
        self.informe.paso(titulo)
        try:
            if sanear:
                self.sanear()
            self._reemplazos_antes = len(self.banco.reemplazos_mqtt_del_equipo())
            parte()
            self.sin_reemplazos()
            return True
        except Falla as e:
            self.informe.falla(f"{titulo}: {e}")
        except Exception as e:
            # Un servidor de prueba que no levanta, un trabajo que no se pudo
            # publicar: la prueba no se pudo hacer, que no es lo mismo que pasar.
            self.informe.falla(f"{titulo}: la prueba no se pudo completar "
                               f"({type(e).__name__}: {e})")
        estado = json.dumps(self.equipo.estado(None), ensure_ascii=False)
        self.informe.aviso(f"estado del equipo: {estado}")
        return False

    # -- las partes ---------------------------------------------------------

    def conecta_e_imprime(self, desde=None):
        """`desde`: time.monotonic() de cuando se abrió la app."""
        banco, informe = self.banco, self.informe
        desde = time.monotonic() if desde is None else desde

        def lo_vieron_los_servidores():
            return (banco.conexiones_sio_del_equipo()
                    and any(e.get("cliente") == self.equipo.cliente_mqtt
                            for e in banco.broker.eventos("mqtt_suscripcion")))

        self.esperar("conectarse a la pasarela y suscribirse en el broker",
                     lo_vieron_los_servidores, self.plazos.arranque)
        informe.medir("conectado a todo desde que se abre la app", time.monotonic() - desde)
        informe.bien("la pasarela vio la conexión de Socket.IO y el broker la suscripción MQTT")

        if not any(e.get("uuid") == self.equipo.uuid for e in banco.pasarela.eventos("discover")):
            raise Falla("el equipo no se registró en la pasarela (discover)")
        conexion = banco.conexiones_mqtt_del_equipo()[-1]
        if conexion["keepalive"] != 30 or conexion["sesion_limpia"]:
            raise Falla("el equipo se presentó al broker con keepalive "
                        f"{conexion['keepalive']} y sesión limpia={conexion['sesion_limpia']} "
                        "(tenía que ser 30 y sesión persistente)")

        self.esperar("que el archivo de estado diga que está conectado",
                     self.equipo.conectado, 15)
        estado = self._estado()
        transporte = (estado.get("sio") or {}).get("transporte")
        if estado.get("fase") != "conectado" or transporte != "websocket":
            raise Falla(f"conectado, pero el estado dice fase={estado.get('fase')!r} y "
                        f"transporte={transporte!r} (se esperaba 'conectado' por 'websocket')")
        informe.bien("el estado que publica el servicio dice lo mismo, por websocket")

        trabajos = ["arranque-1", "arranque-2"]
        informe.medir("dos trabajos impresos", self.imprimir(trabajos))
        self.una_sola_vez("arranque-", trabajos)
        self.esperar("confirmarle los dos trabajos a la pasarela", lambda: sorted(
            e["job_id"] for e in banco.pasarela.eventos("confirmacion")
            if e["ok"] and str(e["job_id"]).startswith("arranque-")) == trabajos, 20)
        informe.bien("imprimió dos trabajos, una vez cada uno, y se los confirmó al servidor")

    def se_cae_la_pasarela(self):
        banco, informe = self.banco, self.informe
        presentaciones = len(banco.conexiones_mqtt_del_equipo())
        conexiones = len(banco.conexiones_sio_del_equipo())

        banco.pasarela.matar()
        informe.medir("nota la caída de Socket.IO", self.esperar(
            "notar la caída de la pasarela",
            lambda: self._estado().get("sio_connected") is False, self.plazos.aviso_de_caida))
        # Sin pasarela se sigue imprimiendo: los trabajos llegan por MQTT.
        self.imprimir(["pasarela-1"])
        informe.bien("sin la pasarela sigue imprimiendo lo que llega por MQTT")

        time.sleep(5)
        banco.pasarela.levantar()
        informe.medir("vuelve Socket.IO", self.esperar(
            "reconectar con la pasarela",
            lambda: len(banco.conexiones_sio_del_equipo()) > conexiones, self.plazos.recuperacion))
        self.esperar("recibir otra vez la configuración del broker", lambda: len(
            [e for e in banco.pasarela.eventos("start_rabbit")
             if e.get("uuid") == self.equipo.uuid and e.get("enviado")]) > conexiones, 10)
        self.esperar("que el estado diga que Socket.IO volvió",
                     lambda: self._estado().get("sio_connected") is True, 15)
        # MQTT andaba: que vuelva Socket.IO (y con él otro start_rabbit) no lo toca.
        time.sleep(2)
        ahora = len(banco.conexiones_mqtt_del_equipo())
        if ahora != presentaciones:
            raise Falla("al volver Socket.IO el equipo se presentó de nuevo al broker "
                        f"({ahora - presentaciones} vez/veces): una conexión MQTT que andaba "
                        "se recicló sin motivo")
        informe.bien("volvió a conectarse a la pasarela sin tocar la conexión MQTT")
        self.una_sola_vez("pasarela-", ["pasarela-1"])

    def se_cae_el_broker(self):
        banco, informe = self.banco, self.informe
        presentaciones = len(banco.conexiones_mqtt_del_equipo())
        conexiones = len(banco.conexiones_sio_del_equipo())

        banco.broker.matar()
        informe.medir("nota la caída de MQTT", self.esperar(
            "notar la caída del broker",
            lambda: self._estado().get("mqtt_connected") is False, self.plazos.aviso_de_caida))
        time.sleep(5)
        if self._estado().get("sio_connected") is not True:
            raise Falla("con el broker caído el estado dice que Socket.IO tampoco está")

        banco.broker.levantar()
        # Publicados antes de que el equipo vuelva: los guarda el broker, que
        # conserva la sesión del equipo.
        banco.publicar("broker-1", "broker-2")
        informe.medir("vuelve MQTT", self.esperar(
            "reconectar con el broker",
            lambda: len(banco.conexiones_mqtt_del_equipo()) > presentaciones,
            self.plazos.recuperacion))
        self.esperar("imprimir lo que llegó con el broker recién vuelto",
                     lambda: {"broker-1", "broker-2"} <= set(self._impresos("broker-")),
                     self.plazos.impresion)
        self.una_sola_vez("broker-", ["broker-1", "broker-2"])
        self.esperar("que el estado diga que MQTT volvió",
                     lambda: self._estado().get("mqtt_connected") is True, 15)
        if len(banco.conexiones_sio_del_equipo()) != conexiones:
            raise Falla("la caída del broker hizo reciclar un Socket.IO que andaba")
        informe.bien("volvió a conectarse al broker, imprimió lo pendiente en orden y no "
                     "tocó Socket.IO")

    def mqtt_cifrado(self):
        """El servidor pasa a mandar el broker por TLS, con una CA propia: el
        equipo cambia de conexión, valida el certificado con esa CA e imprime.
        Antes se le manda una CA que no firmó ese certificado: no tiene que
        presentarse, o le daría la contraseña a cualquiera."""
        banco, informe = self.banco, self.informe
        if not banco.puerto_mqtt_cifrado:
            informe.aviso("en esta máquina no hay openssl: no se prueba MQTT por TLS")
            return
        conexiones = len(banco.conexiones_sio_del_equipo())
        cifradas = len(banco.conexiones_mqtt_cifradas_del_equipo())

        def presentaciones():
            return len(banco.conexiones_mqtt_cifradas_del_equipo())

        def rechazado():
            error = (self._estado().get("mqtt") or {}).get("ultimo_error") or ""
            return "certificate" in error.lower()

        banco.pasar_a_mqtt_cifrado(con_otra_ca=True)
        self.esperar("que el estado diga que no aceptó el certificado del broker",
                     lambda: presentaciones() > cifradas or rechazado(), self.plazos.recuperacion)
        # Lo que tarda en volver a intentar, un par de veces.
        time.sleep(5)
        if presentaciones() > cifradas:
            raise Falla("aceptó un broker con un certificado que no firmó la CA que mandó el "
                        "servidor")
        informe.bien("no acepta un broker con un certificado que no firmó la CA que mandó el "
                     "servidor")

        banco.pasar_a_mqtt_cifrado()
        informe.medir("conectado a MQTT por TLS", self.esperar(
            "conectarse al broker por TLS",
            lambda: presentaciones() > cifradas,
            self.plazos.recuperacion))
        self.imprimir(["cifrado-1", "cifrado-2"])
        self.una_sola_vez("cifrado-", ["cifrado-1", "cifrado-2"])
        self.esperar("que el estado diga que MQTT está conectado",
                     lambda: self._estado().get("mqtt_connected") is True, 15)
        if len(banco.conexiones_sio_del_equipo()) != conexiones:
            raise Falla("cambiar de broker hizo reciclar un Socket.IO que andaba")
        informe.bien("pasó al broker cifrado, aceptó su certificado con la CA que mandó "
                     "el servidor e imprimió")

    def la_red_queda_muda(self, mientras_tanto=None):
        """El peor corte: los paquetes dejan de pasar y nadie avisa.
        `mientras_tanto()` se llama cada pocos segundos durante el corte."""
        banco, informe = self.banco, self.informe
        presentaciones = len(banco.conexiones_mqtt_del_equipo())
        conexiones = len(banco.conexiones_sio_del_equipo())
        # Recién usado, el keepalive de MQTT empieza a contar desde acá: es el
        # caso más lento de detectar.
        self.imprimir(["mudo-1"])

        inicio = time.monotonic()
        banco.proxy_sio.agujero_negro()
        banco.proxy_mqtt.agujero_negro()
        # El broker todavía cree que el equipo está: se lo manda y no llega.
        banco.publicar("mudo-2")

        notado = {}
        ultima_vez = [0.0]

        def los_dos_notados():
            estado = self._estado()
            for clave in ("sio_connected", "mqtt_connected"):
                if clave not in notado and estado.get(clave) is False:
                    notado[clave] = time.monotonic() - inicio
            if mientras_tanto is not None and time.monotonic() - ultima_vez[0] >= 8:
                ultima_vez[0] = time.monotonic()
                mientras_tanto()
            return len(notado) == 2

        try:
            self.esperar("notar el corte mudo en las dos conexiones", los_dos_notados,
                         self.plazos.corte_mudo)
        except Falla as e:
            raise Falla(f"{e} (notado hasta ahora: {notado})")
        informe.medir("nota el corte mudo de Socket.IO", notado["sio_connected"])
        informe.medir("nota el corte mudo de MQTT", notado["mqtt_connected"])
        if self._impresos("mudo-") != ["mudo-1"]:
            raise Falla("durante el corte salió algo por la impresora: "
                        f"{self._impresos('mudo-')}")

        vuelta = time.monotonic()
        banco.proxy_sio.normal()
        banco.proxy_mqtt.normal()
        self.esperar("reconectar Socket.IO y MQTT cuando vuelve la red",
                     lambda: len(banco.conexiones_sio_del_equipo()) > conexiones
                     and len(banco.conexiones_mqtt_del_equipo()) > presentaciones,
                     self.plazos.recuperacion)
        informe.medir("vuelve todo tras el corte mudo", time.monotonic() - vuelta)
        self.esperar("imprimir lo que se publicó durante el corte",
                     lambda: "mudo-2" in self._impresos("mudo-"), self.plazos.impresion)
        self.una_sola_vez("mudo-", ["mudo-1", "mudo-2"])
        informe.bien("notó el corte, volvió sola cuando volvió la red e imprimió lo pendiente")

    def matan_al_servicio(self, trabajo="muerto-1", cuando="", plazo=None):
        banco, informe = self.banco, self.informe
        plazo = plazo or self.plazos.vuelta_del_servicio
        presentaciones = len(banco.conexiones_mqtt_del_equipo())
        anterior = self.equipo.matar_el_servicio()
        if anterior is None:
            raise Falla("el servicio no estaba corriendo: no hay a quién matar")
        inicio = time.monotonic()
        time.sleep(1)
        # Llega con el servicio muerto (o recién vuelto): lo guarda el broker.
        banco.publicar(trabajo)

        self.esperar("que el proceso del servicio vuelva",
                     lambda: self.equipo.pid_del_servicio() not in (None, anterior),
                     plazo)
        informe.medir("vuelve el proceso del servicio" + cuando, time.monotonic() - inicio)
        queda = max(5.0, plazo - (time.monotonic() - inicio))
        self.esperar("que el servicio vuelva a presentarse al broker",
                     lambda: len(banco.conexiones_mqtt_del_equipo()) > presentaciones, queda)
        informe.medir("conectado a MQTT tras la muerte del servicio" + cuando,
                      time.monotonic() - inicio)
        queda = max(5.0, plazo - (time.monotonic() - inicio))
        self.esperar("imprimir lo que llegó con el servicio muerto",
                     lambda: trabajo in self._impresos(trabajo), queda)
        informe.medir("impreso lo que llegó con el servicio muerto" + cuando,
                      time.monotonic() - inicio)
        self.una_sola_vez(trabajo, [trabajo])
        self.esperar("que el estado diga que está conectado a todo", self.equipo.conectado,
                     self.plazos.recuperacion)
        informe.bien("el servicio volvió solo, se conectó e imprimió una sola vez lo que "
                     "llegó mientras estaba muerto")


# ---------------------------------------------------------------------------
# config.ini
# ---------------------------------------------------------------------------

def poner_en_config(texto, seccion, valores):
    """
    Deja en `texto` (un config.ini) las claves de `valores` dentro de
    `[seccion]`, en el lugar: cambia la línea de la clave si está, la agrega
    al final de la sección si no, y agrega la sección si no existe. El resto
    del archivo no se toca.
    """
    lineas = texto.splitlines()
    inicio = fin = None
    for i, linea in enumerate(lineas):
        nombre = re.match(r"^\s*\[(.+?)\]\s*$", linea)
        if not nombre:
            continue
        if inicio is not None:
            fin = i
            break
        if nombre.group(1) == seccion:
            inicio = i
    if inicio is None:
        if lineas and lineas[-1].strip():
            lineas.append("")
        lineas.append(f"[{seccion}]")
        inicio = len(lineas) - 1
    if fin is None:
        fin = len(lineas)
    # Las líneas en blanco del final de la sección quedan después de lo agregado.
    while fin > inicio + 1 and not lineas[fin - 1].strip():
        fin -= 1
    for clave, valor in valores.items():
        nueva = f"{clave} = {valor}"
        for i in range(inicio + 1, fin):
            if re.match(rf"^\s*{re.escape(clave)}\s*[=:]", lineas[i]):
                lineas[i] = nueva
                break
        else:
            lineas.insert(fin, nueva)
            fin += 1
    return "\n".join(lineas) + "\n"


def leer_de_config(texto, seccion, clave):
    """El valor de `clave` en `[seccion]`, o None."""
    en_la_seccion = False
    for linea in texto.splitlines():
        nombre = re.match(r"^\s*\[(.+?)\]\s*$", linea)
        if nombre:
            en_la_seccion = nombre.group(1) == seccion
            continue
        if en_la_seccion:
            par = re.match(rf"^\s*{re.escape(clave)}\s*[=:]\s*(.*?)\s*$", linea)
            if par:
                return par.group(1)
    return None


def config_para_la_prueba(texto, url_del_servidor, direccion, puerto_de_la_impresora):
    """El config.ini de la app, apuntado a los servidores de prueba."""
    texto = poner_en_config(texto, "SERVIDOR", {"sio_host": url_del_servidor})
    texto = poner_en_config(texto, "Paxaprinter", {"tenant": TENANT})
    # mosquitto no habla AMQP: sin esto el servicio intentaría crear el binding.
    texto = poner_en_config(texto, "RabbitMq", {"create_amqp_binding": "false"})
    return poner_en_config(texto, IMPRESORA, {
        "driver": "Network", "host": direccion, "port": str(puerto_de_la_impresora)})


# ---------------------------------------------------------------------------
# adb
# ---------------------------------------------------------------------------

class Adb:
    """`adb shell` con un límite de tiempo: un emulador colgado no cuelga la corrida."""

    def __init__(self, ejecutable=None):
        self._adb = ejecutable or shutil.which("adb") or "adb"

    def correr(self, argumentos, limite=60, entrada=None):
        """(código de salida, salida). 124 si pasó el límite."""
        try:
            resultado = subprocess.run(
                [self._adb] + list(argumentos), input=entrada, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, timeout=limite)
        except subprocess.TimeoutExpired:
            return 124, ""
        return resultado.returncode, resultado.stdout.decode("utf-8", "replace").replace("\r", "")

    def shell(self, comando, limite=60, entrada=None):
        """La salida del comando en el equipo ('' si falló)."""
        return self.correr(["shell", comando], limite, entrada)[1]


def procesos_en(salida_de_ps):
    """{nombre del proceso: pid} de la salida de `ps` (el PID es la segunda
    columna en Android 7 y en los posteriores)."""
    procesos = {}
    for linea in salida_de_ps.splitlines():
        campos = linea.split()
        if len(campos) >= 3 and campos[1].isdigit():
            procesos.setdefault(campos[-1], int(campos[1]))
    return procesos


# Los volcados de `dumpsys` traen, además de lo vigente, historiales y ajustes
# que nombran lo mismo: cada cosa se busca solo en la lista de lo que hay ahora.

def candado_de_cpu_tomado(volcado, etiqueta):
    """¿`dumpsys power` lista ese candado entre los tomados (y no anulado)?"""
    tomados = re.search(r"^Wake Locks: size=.*\n((?:[ \t]+\S.*\n)*)", volcado, re.M)
    return bool(tomados and re.search(
        rf"^\s+PARTIAL_WAKE_LOCK\s+'{re.escape(etiqueta)}'(?!.* DISABLED\b)",
        tomados.group(1), re.M))


def notificacion_publicada(volcado, paquete, numero):
    """¿`dumpsys notification` lista esa notificación del paquete como publicada?"""
    publicadas = re.search(r"^  Notification List:\n(.*?)(?=^  \S|\Z)", volcado, re.M | re.S)
    return bool(publicadas and re.search(
        rf"NotificationRecord\(\S+ pkg={re.escape(paquete)} user=\S+ id={numero} ",
        publicadas.group(1)))


def nodos_en_pantalla(volcado):
    """Lo que hay en un volcado de `uiautomator dump`: texto, id y centro."""
    try:
        raiz = ElementTree.fromstring(volcado.strip())
    except ElementTree.ParseError:
        return []
    nodos = []
    for nodo in raiz.iter("node"):
        limites = [int(n) for n in re.findall(r"\d+", nodo.get("bounds", ""))]
        if len(limites) == 4:
            nodos.append({"texto": nodo.get("text", ""), "id": nodo.get("resource-id", ""),
                          "x": (limites[0] + limites[2]) // 2,
                          "y": (limites[1] + limites[3]) // 2})
    return nodos


def vigia_programado(volcado):
    """¿`dumpsys jobscheduler` lista el trabajo del vigía entre los registrados?"""
    return re.search(rf"^\s*JOB #\S+/{ID_DEL_VIGIA}: .*\.Vigia\b", volcado, re.M) is not None


# Las dos formas: desde Android 8 hace falta `ps -A` para ver todo; en Android
# 7 `ps` a secas ya lista todo y `ps -A` no lista nada.
_PS = "ps -A 2>/dev/null; ps 2>/dev/null"
_MARCA = "=====fiscalberry====="


ETIQUETA_DE_LA_PRUEBA = "FiscalberryPrueba"
ETIQUETAS_DE_JAVA = ("FiscalberryVigia", "FiscalberryBoot", "FiscalberryAvisos",
                     "FiscalberryEstado", "FiscalberryService")


class EquipoAndroid:
    """La app instalada en el emulador, vista por adb (como root)."""

    def __init__(self, adb, config):
        self.adb = adb
        self._config = config
        self.carpeta = os.path.dirname(config)
        self.uuid = None
        self.cliente_mqtt = None
        self.api = int(adb.shell("getprop ro.build.version.sdk").strip() or 0)

    # -- lo que usa Etapa -----------------------------------------------------

    def procesos(self):
        return procesos_en(self.adb.shell(_PS))

    def pid_del_servicio(self):
        return self.procesos().get(PROCESO_SERVICIO)

    def estado(self, edad_maxima=8.0):
        """El archivo de estado del servicio, con `edad` según el reloj del
        equipo. None si no hay, si es viejo o si lo escribió otro proceso."""
        salida = self.adb.shell(
            f"cat '{self.carpeta}/service_status.json' 2>/dev/null; echo; echo '{_MARCA}'; "
            f"date +%s; echo '{_MARCA}'; {_PS}")
        partes = salida.split(_MARCA)
        if len(partes) != 3:
            return None
        try:
            estado = json.loads(partes[0])
            ahora = float(partes[1].strip())
        except ValueError:
            return None
        if not isinstance(estado, dict):
            return None
        estado["edad"] = ahora - estado.get("ts", 0)
        if edad_maxima is not None:
            # `date +%s` no tiene decimales: un segundo de gracia.
            if estado["edad"] > edad_maxima + 1:
                return None
            if estado.get("pid") != procesos_en(partes[2]).get(PROCESO_SERVICIO):
                return None
        return estado

    def conectado(self):
        estado = self.estado()
        return bool(estado and estado.get("sio_connected") and estado.get("mqtt_connected"))

    def matar_el_servicio(self):
        """SIGKILL al proceso del servicio, como cuando Android se queda sin
        memoria. Devuelve el pid que tenía."""
        pid = self.pid_del_servicio()
        if pid is not None:
            self.adb.shell(f"kill -9 {pid}")
        return pid

    def matar(self):
        self.adb.shell(f"am force-stop {PKG}")

    # -- preparación ----------------------------------------------------------

    def detener_la_app(self):
        """Insiste: si justo estaba por correr el vigía, Android vuelve a
        levantar el proceso de la app apenas lo mata."""
        def detenida():
            self.adb.shell(f"am force-stop {PKG}")
            return not {PROCESO_UI, PROCESO_SERVICIO} & set(self.procesos())

        if esperar(detenida, 30, 1) is None:
            raise Falla("la app no terminó después de `am force-stop`")

    def leer_config(self):
        return self.adb.shell(f"cat '{self._config}'")

    def apuntar_a(self, url_del_servidor, puerto_de_la_impresora):
        """Deja el config.ini apuntando a los servidores de prueba. Lo escribe
        la propia app (`run-as`): mismo dueño, mismos permisos, misma etiqueta
        de SELinux que si lo hubiera escrito ella."""
        original = self.leer_config()
        self.uuid = leer_de_config(original, "SERVIDOR", "uuid")
        if not self.uuid:
            raise Falla(f"el config.ini de la app no tiene uuid ({self._config})")
        self.cliente_mqtt = f"fiscalberry-{self.uuid}"
        nuevo = config_para_la_prueba(
            original, url_del_servidor, DIRECCION_DEL_ANFITRION, puerto_de_la_impresora)
        antes = self.adb.shell(f"ls -l '{self._config}'").split()[:4]
        self.adb.shell(f"run-as {PKG} sh -c \"cat > '{self._config}'\"", entrada=nuevo.encode())
        if self.leer_config() != nuevo:
            # Sin `run-as` (un APK que no es de prueba): como root, sobre el
            # mismo archivo, que así conserva dueño y etiqueta.
            self.adb.shell(f"cat > '{self._config}'", entrada=nuevo.encode())
        if self.leer_config() != nuevo:
            raise Falla(f"no se pudo escribir {self._config}")
        despues = self.adb.shell(f"ls -l '{self._config}'").split()[:4]
        if antes != despues:
            raise Falla(f"al escribir el config.ini cambiaron sus permisos o su dueño: "
                        f"{antes} -> {despues}")

    def prender_la_red(self):
        adb = self.adb
        # Sin Internet, Android da la red por mala y puede no usarla: que no la
        # ponga a prueba. Y que no busque otro DNS por su cuenta.
        adb.shell("settings put global captive_portal_mode 0")
        adb.shell("settings put global captive_portal_detection_enabled 0")
        adb.shell("settings put global private_dns_mode off")
        adb.shell("settings put global airplane_mode_on 0")
        adb.shell("cmd connectivity airplane-mode disable")
        adb.shell("am broadcast -a android.intent.action.AIRPLANE_MODE --ez state false")
        adb.shell("svc wifi enable")
        adb.shell("svc data enable")

    def resuelve_nombres_de_internet(self):
        """Lo dice `ping`: si resolvió el nombre empieza por la dirección, y si
        no, se queja del nombre. Falla si no dice ninguna de las dos cosas."""
        salida = self.adb.shell(f"ping -c 1 -W 3 {NOMBRE_DE_INTERNET} 2>&1", limite=90)
        nombre = re.escape(NOMBRE_DE_INTERNET)
        if re.search(rf"^ping {nombre} ", salida, re.M | re.I):
            return True
        if re.search(rf"^(\S*/)?ping: .*{nombre}", salida, re.M):
            return False
        raise Falla("no se pudo saber si el emulador resuelve nombres de Internet "
                    f"(`ping {NOMBRE_DE_INTERNET}` dijo {salida.strip()!r})")

    def tiene_nc(self):
        return bool(self.adb.shell("command -v nc").strip())

    def mandar_por_tcp(self, puerto, texto):
        """Abre una conexión TCP desde el equipo a esta máquina y manda `texto`.
        En segundo plano y con su propio límite: el `nc` de Android 7 no
        termina solo, ni cuando del otro lado ya le cerraron la conexión."""
        self.adb.shell(
            f"echo {texto} | nc -w 3 {DIRECCION_DEL_ANFITRION} {puerto} >/dev/null 2>&1 & "
            "sleep 2; kill -9 $! 2>/dev/null", limite=30)

    def le_contesta_el_anfitrion(self):
        """`ping` a esta máquina. Solo para un Android sin `nc`: es el equipo
        el que dice si le contestaron."""
        salida = self.adb.shell(f"ping -c 1 -W 2 {DIRECCION_DEL_ANFITRION} 2>&1", limite=20)
        return "bytes from" in salida

    def abrir_la_app(self):
        self.adb.shell(f"am start -n {ACTIVIDAD}")

    # -- lo que solo se puede mirar en Android ---------------------------------

    def tocar_en_las_notificaciones(self, boton, titulo):
        """Despliega las notificaciones y toca ese botón de la que lleva ese
        título, como lo haría una persona. Si está plegada, primero la abre."""
        nodos = []
        for _ in range(5):
            self.adb.shell("cmd statusbar expand-notifications")
            time.sleep(2)
            self.adb.shell(f"uiautomator dump {VOLCADO_DE_PANTALLA}")
            nodos = nodos_en_pantalla(self.adb.shell(f"cat {VOLCADO_DE_PANTALLA}"))
            blanco = [n for n in nodos if n["texto"].lower() == boton.lower()]
            if not blanco:
                aviso = [n for n in nodos if n["texto"] == titulo]
                blanco = sorted((n for n in nodos if aviso and n["id"].endswith("/expand_button")),
                                key=lambda n: abs(n["y"] - aviso[0]["y"]))
            if blanco:
                self.adb.shell(f"input tap {blanco[0]['x']} {blanco[0]['y']}")
                if blanco[0]["texto"].lower() == boton.lower():
                    return
        raise Falla(f"no se encontró el botón «{boton}» en las notificaciones; a la vista: "
                    f"{[n['texto'] for n in nodos if n['texto']]}")

    def volcar(self, servicio, limite=60):
        return self.adb.shell(f"dumpsys {servicio}", limite)

    def log_de_la_app(self, lineas=60):
        return self.adb.shell(f"tail -n {lineas} '{self.carpeta}/logs/fiscalberry.log'")

    def marcar_logcat(self):
        """Deja una línea propia en logcat y la devuelve, para después leer
        solo lo que vino a continuación (sin borrar lo anterior)."""
        marca = f"marca-{_uuid.uuid4().hex[:12]}"
        self.adb.shell(f"log -t {ETIQUETA_DE_LA_PRUEBA} {marca}")
        return marca

    def logcat(self, *etiquetas, desde=None):
        """Lo que dijeron esas etiquetas (o todas). Con `desde` (lo que
        devolvió marcar_logcat), solo lo posterior a esa marca."""
        if etiquetas:
            etiquetas += (ETIQUETA_DE_LA_PRUEBA,)
        filtro = " ".join(f"{e}:V" for e in etiquetas)
        salida = self.adb.shell(f"logcat -d {'-s ' + filtro if filtro else ''}", limite=90)
        if desde is not None and desde in salida:
            salida = salida.split(desde, 1)[1].partition("\n")[2]
        return salida


# ---------------------------------------------------------------------------
# Lo que solo existe en Android
# ---------------------------------------------------------------------------

class EtapaAndroid(Etapa):

    def __init__(self, banco, sonda, informe, plazos):
        super().__init__(banco, informe, plazos)
        self._sonda = sonda
        self._adb = banco.equipo.adb
        self._hay_nc = banco.equipo.tiene_nc()

    # -- la red, vista desde esta máquina -------------------------------------

    def llega_a_esta_maquina(self):
        """¿Una conexión TCP abierta desde el equipo llega acá? Lo dice quien
        la recibe, no el equipo: es la prueba de que hay red, o de que no."""
        if not self._hay_nc:
            return self.equipo.le_contesta_el_anfitrion()
        marca = f"sonda-{_uuid.uuid4().hex[:10]}"
        self.equipo.mandar_por_tcp(self._sonda.puerto, marca)
        return esperar(lambda: any(marca in e.get("texto", "")
                                   for e in self._sonda.eventos("ticket")), 3, 0.2) is not None

    def preparar(self):
        """Apunta la app a los servidores de prueba, le devuelve la red al
        emulador y abre la app. Devuelve time.monotonic() de cuando la abrió."""
        informe, equipo = self.informe, self.equipo
        equipo.detener_la_app()
        equipo.apuntar_a(self.banco.url_del_servidor, self.banco.impresora.puerto)
        informe.bien(f"la app quedó apuntada a {self.banco.url_del_servidor} "
                     f"(equipo {equipo.uuid})")

        if self.llega_a_esta_maquina():
            informe.aviso("el emulador ya tenía red antes de prendérsela")
        equipo.prender_la_red()
        informe.medir("vuelve la red del emulador", self.esperar(
            "que una conexión TCP del emulador llegue a esta máquina",
            self.llega_a_esta_maquina, 90))
        if equipo.resuelve_nombres_de_internet():
            raise Falla(f"con la red prendida el emulador resuelve {NOMBRE_DE_INTERNET}: "
                        "tiene salida a Internet y la app no se abre")
        informe.bien("el emulador llega a esta máquina y sigue sin resolver nombres de Internet")

        equipo.abrir_la_app()
        return time.monotonic()

    # -- candados, notificación y vigía ----------------------------------------

    def lo_que_mantiene_vivo_al_servicio(self):
        informe, equipo = self.informe, self.equipo
        faltas = []

        if candado_de_cpu_tomado(equipo.volcar("power"), CANDADO_DE_CPU):
            informe.bien(f"el servicio tiene tomado el candado de CPU ({CANDADO_DE_CPU})")
        else:
            faltas.append(f"el candado de CPU ({CANDADO_DE_CPU}) no figura entre los tomados en "
                          "`dumpsys power`: con la pantalla apagada el equipo puede dormirse")

        wifi = equipo.volcar("wifi")
        if "Fiscalberry:ServiceWifiLock" in wifi:
            informe.bien("el servicio tiene tomado el candado de Wi-Fi (Fiscalberry:ServiceWifiLock)")
        elif re.search(r"Wi-Fi is enabled", wifi):
            faltas.append("el candado de Wi-Fi (Fiscalberry:ServiceWifiLock) no figura en "
                          "`dumpsys wifi` con el Wi-Fi prendido")
        else:
            informe.aviso("este emulador no tiene Wi-Fi prendido: el candado de Wi-Fi no se mira")

        servicios = equipo.volcar(f"activity services {PKG}")
        if "isForeground=true" in servicios:
            informe.bien("el servicio está en primer plano")
        else:
            faltas.append("el servicio no figura en primer plano en `dumpsys activity services`")

        if notificacion_publicada(equipo.volcar("notification"), PKG, NOTIFICACION_DEL_SERVICIO):
            informe.bien("la notificación fija del servicio está publicada")
        else:
            faltas.append("la notificación del servicio no figura entre las publicadas en "
                          "`dumpsys notification`")

        if vigia_programado(equipo.volcar("jobscheduler")):
            informe.bien(f"el vigía está programado (trabajo {ID_DEL_VIGIA})")
        else:
            faltas.append(f"el vigía (trabajo {ID_DEL_VIGIA}) no figura entre los trabajos "
                          "programados en `dumpsys jobscheduler`")

        if faltas:
            raise Falla("; ".join(faltas))

    # -- reposo ----------------------------------------------------------------

    def _entrar_en_reposo(self):
        adb = self._adb
        adb.shell("svc power stayon false")
        adb.shell("dumpsys battery unplug")
        adb.shell("input keyevent KEYCODE_SLEEP")
        adb.shell("dumpsys deviceidle enable")
        return adb.shell("dumpsys deviceidle force-idle").strip()

    def _salir_del_reposo(self):
        adb = self._adb
        adb.shell("dumpsys deviceidle unforce")
        adb.shell("dumpsys battery reset")
        adb.shell("svc power stayon true")
        adb.shell("input keyevent KEYCODE_WAKEUP")
        adb.shell("wm dismiss-keyguard")
        adb.shell("input keyevent KEYCODE_MENU")

    def _reposo_y_pantalla(self):
        """(estado del reposo profundo, estado de la pantalla), como los dice Android."""
        pantalla = re.search(r"mWakefulness=(\w+)", self.equipo.volcar("power"))
        return (self._adb.shell("dumpsys deviceidle get deep").strip(),
                pantalla.group(1) if pantalla else "?")

    def _esta_en_reposo(self):
        reposo, pantalla = self._reposo_y_pantalla()
        return reposo == "IDLE" and pantalla in ("Asleep", "Dozing")

    def en_reposo(self):
        """Pantalla apagada, desenchufado y en reposo profundo (Doze). La
        app no tiene "sin restricciones de batería": alcanza con el servicio en
        primer plano y sus candados."""
        banco, informe, equipo = self.banco, self.informe, self.equipo
        presentaciones = len(banco.conexiones_mqtt_del_equipo())
        conexiones = len(banco.conexiones_sio_del_equipo())
        vencidos = len([e for e in banco.broker.eventos("mqtt_vencido")
                        if e.get("cliente") == equipo.cliente_mqtt])
        try:
            respuesta = self._entrar_en_reposo()
            entro = esperar(self._esta_en_reposo, 10, 1) is not None
            reposo, pantalla = self._reposo_y_pantalla()
            como_quedo = (f"`force-idle` dijo {respuesta!r}, reposo profundo {reposo!r}, "
                          f"pantalla {pantalla}")
            if not entro:
                raise Falla(f"el equipo no entró en reposo: {como_quedo}")
            informe.bien(f"equipo en reposo: {como_quedo}")

            inicio = time.monotonic()
            # El trabajo se publica sobre el final: lo que se prueba es que la
            # conexión siga sirviendo después de un rato en reposo.
            hasta = inicio + max(0.0, self.plazos.reposo - 20)
            while time.monotonic() < hasta:
                time.sleep(min(10, max(0.1, hasta - time.monotonic())))
                if equipo.pid_del_servicio() is None:
                    raise Falla("el proceso del servicio desapareció con el equipo en reposo "
                                f"(a los {time.monotonic() - inicio:.0f} s)")
            if not self._esta_en_reposo():
                raise Falla("el equipo salió del reposo antes de tiempo (reposo profundo {!r}, "
                            "pantalla {})".format(*self._reposo_y_pantalla()))
            informe.medir("trabajo impreso con el equipo en reposo", self.imprimir(["reposo-1"]))
            self.una_sola_vez("reposo-", ["reposo-1"])

            if (len(banco.conexiones_sio_del_equipo()) != conexiones
                    or len(banco.conexiones_mqtt_del_equipo()) != presentaciones):
                raise Falla(
                    "en reposo el equipo tuvo que reconectarse (Socket.IO "
                    f"{len(banco.conexiones_sio_del_equipo()) - conexiones} vez/veces, MQTT "
                    f"{len(banco.conexiones_mqtt_del_equipo()) - presentaciones}): las "
                    "conexiones no aguantaron el reposo")
            ahora = len([e for e in banco.broker.eventos("mqtt_vencido")
                         if e.get("cliente") == equipo.cliente_mqtt])
            if ahora != vencidos:
                raise Falla("en reposo el broker dio por muerta la conexión del equipo "
                            "(dejó de mandar el keepalive)")
            if not equipo.conectado():
                raise Falla("después del reposo el estado no dice que está conectado a todo")
            informe.medir("en reposo sin reconectar", time.monotonic() - inicio)
            informe.bien("en reposo las dos conexiones siguieron arriba, sin reconectar, y "
                         "el trabajo se imprimió")
        finally:
            self._salir_del_reposo()

    def lo_matan_en_reposo(self):
        """Lo peor que le pasa a un equipo que nadie mira: el servicio muere con
        la pantalla apagada, desenchufado y en reposo profundo."""
        try:
            respuesta = self._entrar_en_reposo()
            if esperar(self._esta_en_reposo, 10, 1) is None:
                raise Falla(f"el equipo no entró en reposo: `force-idle` dijo {respuesta!r}")
            time.sleep(30)
            self.matan_al_servicio("muerto-en-reposo-1", " (en reposo)",
                                   self.plazos.vuelta_en_reposo)
            if not self._esta_en_reposo():
                raise Falla("el equipo salió del reposo antes de tiempo (reposo profundo {!r}, "
                            "pantalla {})".format(*self._reposo_y_pantalla()))
        finally:
            self._salir_del_reposo()

    # -- vigía -----------------------------------------------------------------

    def _correr_el_vigia(self):
        """Lo que contesta Android al pedirle que corra el trabajo ya."""
        orden = f"cmd jobscheduler run -f {PKG} {ID_DEL_VIGIA}"
        respuesta = self._adb.shell(orden).strip()
        if "not permitted" in respuesta:
            # Android 7.0 le pide el permiso a quien llama: root no lo tiene y
            # shell (2000) sí.
            respuesta = self._adb.shell(f"su 2000 {orden}").strip()
        return respuesta

    def el_vigia(self):
        """
        El servicio queda detenido de verdad (no muerto: a un servicio que
        muere Android lo vuelve a levantar solo), la pantalla cerrada. Se corre el vigía a mano: o vuelve a iniciar
        el servicio, o Android no lo deja y queda el aviso de "no está
        imprimiendo". En ningún caso la app se cierra con error.
        """
        adb, banco, informe, equipo = self._adb, self.banco, self.informe, self.equipo
        carpeta = equipo.carpeta
        presentaciones = len(banco.conexiones_mqtt_del_equipo())
        try:
            adb.shell("input keyevent KEYCODE_HOME")
            time.sleep(3)
            # Con la pantalla abierta, es ella la que vuelve a pedir el servicio.
            pantalla = equipo.procesos().get(PROCESO_UI)
            if pantalla is not None:
                adb.shell(f"kill -9 {pantalla}")
            respuesta = adb.shell(f"am stopservice -n {SERVICIO}").strip()
            if esperar(lambda: equipo.pid_del_servicio() is None, 30, 1) is None:
                raise Falla("no se pudo detener el servicio para probar el vigía "
                            f"(`am stopservice` dijo: {respuesta!r})")
            time.sleep(3)
            if equipo.pid_del_servicio() is not None:
                raise Falla("el servicio detenido volvió a arrancar antes de correr el vigía")
            # El vigía da al servicio por vivo mientras su estado sea reciente.
            adb.shell(f"rm -f '{carpeta}/service_status.json' '{carpeta}/arranque_rechazado.json'")
            marca = equipo.marcar_logcat()

            inicio = time.monotonic()
            respuesta = self._correr_el_vigia()
            if "Running job" not in respuesta:
                if equipo.api <= 24 and re.search(r"not permitted|\bsu: ", respuesta):
                    # Lo que haría quien nota que no imprime: abrir la app.
                    equipo.abrir_la_app()
                    informe.aviso("este Android no deja correr el vigía a mano "
                                  f"(`cmd jobscheduler run` dijo {respuesta!r}): no se prueba")
                    self.esperar("que al abrir la app el servicio vuelva a conectarse",
                                 lambda: len(banco.conexiones_mqtt_del_equipo()) > presentaciones,
                                 self.plazos.vuelta_del_servicio)
                    return
                raise Falla(f"Android no corrió el vigía: {respuesta!r}")

            def actuo():
                if equipo.pid_del_servicio() is not None:
                    return True
                return "arranque_rechazado.json" in adb.shell(f"ls '{carpeta}'")

            self.esperar("que el vigía inicie el servicio o deje el aviso", actuo,
                         self.plazos.vigia)
            informe.medir("actúa el vigía", time.monotonic() - inicio)
            time.sleep(5)
            de_java = equipo.logcat(*ETIQUETAS_DE_JAVA, desde=marca)
            print("\n".join("    " + linea for linea in de_java.splitlines()[-25:]), flush=True)
            if "no da señales de vida" not in de_java:
                raise Falla("el vigía no dejó dicho en logcat que vio al servicio caído")
            if re.search(rf"FATAL EXCEPTION[^\n]*\n[^\n]*Process: {re.escape(PKG)}",
                         equipo.logcat(desde=marca)):
                raise Falla("la app se cerró con error al correr el vigía")

            if equipo.pid_del_servicio() is not None:
                informe.bien("el vigía volvió a iniciar el servicio")
            else:
                # Android no dejó (pasa desde Android 12: no es un reinicio).
                if "arranque_rechazado.json" not in adb.shell(f"ls '{carpeta}'"):
                    raise Falla("el vigía inició el servicio, que arrancó y se cayó enseguida")
                if not notificacion_publicada(equipo.volcar("notification"), PKG,
                                              NOTIFICACION_NO_ESTA_IMPRIMIENDO):
                    raise Falla("Android no dejó iniciar el servicio y no quedó el aviso de "
                                "'no está imprimiendo'")
                informe.bien("Android no dejó iniciar el servicio: quedó el aviso de 'no está "
                             "imprimiendo' y el rechazo anotado para la pantalla")
                # Lo que haría quien ve el aviso. La app sigue cerrada.
                equipo.tocar_en_las_notificaciones("Reanudar", TITULO_NO_ESTA_IMPRIMIENDO)
                self.esperar("que al tocar «Reanudar» el servicio arranque en primer plano",
                             lambda: equipo.pid_del_servicio() is not None
                             and "isForeground=true" in equipo.volcar(f"activity services {PKG}"),
                             self.plazos.vuelta_del_servicio)
                self.esperar("que el aviso se vaya al volver el servicio",
                             lambda: not notificacion_publicada(
                                 equipo.volcar("notification"), PKG,
                                 NOTIFICACION_NO_ESTA_IMPRIMIENDO), 30)
                informe.bien("«Reanudar» inició el servicio sin abrir la app")
            self.esperar("que el servicio vuelva a presentarse al broker",
                         lambda: len(banco.conexiones_mqtt_del_equipo()) > presentaciones,
                         self.plazos.vuelta_del_servicio)
            informe.medir("conectado a MQTT desde que corre el vigía", time.monotonic() - inicio)
            self.imprimir(["vigia-1"])
            self.una_sola_vez("vigia-", ["vigia-1"])
            informe.bien("el servicio quedó conectado e imprimiendo")
            if "arranque_rechazado.json" in adb.shell(f"ls '{carpeta}'"):
                self.esperar("que el servicio, ya corriendo, borre el rechazo anotado",
                             lambda: "arranque_rechazado.json" not in adb.shell(f"ls '{carpeta}'"),
                             30)
        finally:
            adb.shell("cmd statusbar collapse")
            if equipo.pid_del_servicio() is None:
                equipo.abrir_la_app()

    def lo_detienen(self):
        """
        Detenido desde la app: termina solo y no lo vuelven a iniciar ni el
        vigía ni forzar la detención de la app y abrirla (desde Android 15 ahí
        le llega el aviso de que el equipo prendió), hasta que lo pidan. El
        botón lo dibuja Kivy y `uiautomator` no lo ve: se deja el mismo archivo
        que deja él.
        """
        adb, banco, informe, equipo = self._adb, self.banco, self.informe, self.equipo
        parada = f"{equipo.carpeta}/detenido_por_el_usuario"
        presentaciones = len(banco.conexiones_mqtt_del_equipo())
        inicio = time.monotonic()
        adb.shell(f"run-as {PKG} touch '{parada}' || touch '{parada}'")
        try:
            self.esperar("que el servicio termine al detenerlo desde la app",
                         lambda: equipo.pid_del_servicio() is None, self.plazos.detencion)
            informe.medir("termina el servicio al detenerlo", time.monotonic() - inicio)
            banco.publicar("detenido-1")
            self._correr_el_vigia()
            equipo.detener_la_app()
            equipo.abrir_la_app()
            volvio = esperar(lambda: equipo.pid_del_servicio() is not None,
                             self.plazos.detenido, 1)
            if volvio is not None:
                raise Falla("lo habían detenido desde la app y volvió a arrancar")
            if notificacion_publicada(equipo.volcar("notification"), PKG,
                                      NOTIFICACION_NO_ESTA_IMPRIMIENDO):
                raise Falla("lo habían detenido desde la app y avisó que no está imprimiendo")
            informe.bien("detenido desde la app, no lo iniciaron el vigía ni abrir la app")
        finally:
            adb.shell(f"rm -f '{parada}'")
            equipo.abrir_la_app()
        self.esperar("que al volver a iniciarlo se presente al broker",
                     lambda: len(banco.conexiones_mqtt_del_equipo()) > presentaciones,
                     self.plazos.vuelta_del_servicio)
        self.esperar("imprimir lo que llegó mientras estaba detenido",
                     lambda: "detenido-1" in self._impresos("detenido-"), self.plazos.impresion)
        self.una_sola_vez("detenido-", ["detenido-1"])
        informe.bien("al volver a iniciarlo imprimió lo que había llegado mientras tanto")

    def tocar_la_pantalla(self):
        """Una tecla que no hace nada: si la pantalla está trabada, Android lo
        nota al no poder entregársela (ANR) y queda en logcat."""
        self._adb.shell("input keyevent KEYCODE_SHIFT_LEFT")

    def diagnostico_de_la_red(self):
        """Cómo quedó la red del equipo y qué le llegó a la sonda."""
        adb = self._adb
        print("\n--- diagnóstico: la red del emulador ---")
        print("modo avión: " + adb.shell("settings get global airplane_mode_on").strip())
        print(adb.shell("ip -o -4 addr 2>&1"))
        print(adb.shell("dumpsys connectivity 2>/dev/null | grep -i -A 3 'Active default network'"))
        print(adb.shell("dumpsys wifi 2>/dev/null | grep -m 1 '^Wi-Fi is'"))
        self._ultimos_eventos(self._sonda)
        sys.stdout.flush()

    @staticmethod
    def _ultimos_eventos(servidor):
        print(f"--- diagnóstico: últimos eventos de {servidor.nombre} ---")
        for evento in servidor.eventos()[-12:]:
            evento.pop("datos", None)
            print("    " + json.dumps(evento, ensure_ascii=False, sort_keys=True)[:300])

    def diagnostico(self):
        """Lo que hace falta para entender una falla, en la salida de la corrida."""
        equipo, banco = self.equipo, self.banco
        print("\n--- diagnóstico: últimas líneas del log del servicio ---")
        print(equipo.log_de_la_app(80))
        print("--- diagnóstico: Java de la app en logcat ---")
        print("\n".join(equipo.logcat(*ETIQUETAS_DE_JAVA).splitlines()[-40:]))
        for servidor in (banco.pasarela, banco.broker, banco.proxy_sio, banco.proxy_mqtt,
                         banco.impresora):
            self._ultimos_eventos(servidor)
        sys.stdout.flush()


# ---------------------------------------------------------------------------

def correr(opciones, adb=None, plazos=None):
    informe = Informe()
    plazos = plazos or Plazos()
    if not hay_broker():
        informe.falla("mosquitto no está instalado en esta máquina "
                      "(sudo apt-get install -y mosquitto)")
        return informe
    salida = os.path.abspath(opciones.salida)
    os.makedirs(salida, exist_ok=True)
    adb = adb or Adb()

    informe.paso("Servidores de prueba y red del emulador")
    banco = Banco(
        salida, direccion=DIRECCION_DEL_ANFITRION,
        crear_equipo=lambda url, puerto: EquipoAndroid(adb, opciones.config))
    puerto_de_la_sonda = puerto_libre()
    sonda = Servidor("sonda", "impresora.py", ["--puerto", str(puerto_de_la_sonda)],
                     salida, puerto_de_la_sonda)
    etapa = EtapaAndroid(banco, sonda, informe, plazos)
    api = banco.equipo.api
    inicio = time.monotonic()
    try:
        try:
            banco.levantar()
            sonda.levantar()
        except RuntimeError as e:
            informe.falla(f"no levantaron los servidores de prueba: {e}")
            return informe
        try:
            abierta = etapa.preparar()
        except Falla as e:
            informe.falla(f"no se pudo preparar la prueba de conexión: {e}")
            etapa.diagnostico_de_la_red()
            return informe

        conectada = etapa.correr(
            "Se conecta a Socket.IO y a MQTT e imprime",
            lambda: etapa.conecta_e_imprime(abierta), sanear=False)
        if conectada and opciones.solo_lo_basico:
            etapa.correr("Se cae la pasarela y vuelve", etapa.se_cae_la_pasarela)
            etapa.correr("Se cae el broker y vuelve", etapa.se_cae_el_broker)
        elif conectada:
            etapa.correr("Candados, notificación y vigía", etapa.lo_que_mantiene_vivo_al_servicio)
            etapa.correr("Se cae la pasarela y vuelve", etapa.se_cae_la_pasarela)
            etapa.correr("Se cae el broker y vuelve", etapa.se_cae_el_broker)
            etapa.correr("La red deja de pasar tráfico sin avisar, y vuelve",
                         lambda: etapa.la_red_queda_muda(etapa.tocar_la_pantalla))
            etapa.correr("Android mata el proceso del servicio", etapa.matan_al_servicio)
            etapa.correr("Pantalla apagada, desenchufado y en reposo", etapa.en_reposo)
            etapa.correr("Android mata el proceso del servicio con el equipo en reposo",
                         etapa.lo_matan_en_reposo)
            etapa.correr("El vigía, con el servicio detenido",
                         etapa.el_vigia)
            etapa.correr("Lo detienen desde la app", etapa.lo_detienen)
            # Al final: de acá en más MQTT no pasa por el proxy que corta la red.
            etapa.correr("MQTT cifrado (TLS) con una CA propia", etapa.mqtt_cifrado)
        if informe.fallas:
            etapa.diagnostico()
    finally:
        informe.medir("toda la prueba de conexión", time.monotonic() - inicio)
        sonda.matar()
        # Los servidores, no la app: lo que sigue de la corrida la mira como quedó.
        banco.detener_servidores()
        with open(os.path.join(salida, "mediciones.json"), "w", encoding="utf-8") as f:
            json.dump({"api": api, "mediciones": informe.mediciones,
                       "fallas": informe.fallas}, f, ensure_ascii=False, indent=1)
        # En una línea, para leerlo del log de la corrida sin bajar nada.
        print(f"\nMEDICIONES api={api} "
              + json.dumps(informe.mediciones, ensure_ascii=False, sort_keys=True), flush=True)
    return informe


def leer_opciones(argv=None):
    parser = argparse.ArgumentParser(
        description="Prueba las conexiones de la app en un emulador de Android.")
    parser.add_argument("--config", required=True,
                        help="ruta del config.ini de la app dentro del equipo")
    parser.add_argument("--salida", required=True,
                        help="carpeta donde quedan los eventos de los servidores y las mediciones")
    parser.add_argument("--solo-lo-basico", action="store_true",
                        help="conectarse, imprimir y volver de un servidor caído; sin lo que "
                             "hace el Java de la variante de Google Play")
    return parser.parse_args(argv)


def main(argv=None):
    informe = correr(leer_opciones(argv))
    if informe.fallas:
        print(f"\nCONEXIÓN: {len(informe.fallas)} falla/s")
        return 1
    print("\nCONEXIÓN: todo bien")
    return 0


if __name__ == "__main__":
    sys.exit(main())
