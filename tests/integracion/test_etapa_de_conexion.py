# coding=utf-8
"""
La prueba de conexión del emulador de Android, corrida en la PC.

build_tools/probar_conexion_en_emulador.py le hace a la app, en un emulador,
lo mismo que test_conexion_real.py le hace a un Fiscalberry de escritorio. En
la CI de Android cada vuelta lleva media hora: acá sus partes que no dependen
de Android (`Etapa`) corren contra un Fiscalberry de escritorio, para que un
error de la prueba misma no se descubra recién allá.

Quien vuelve a levantar al servicio muerto es este test, que hace de Android.
"""

import itertools
import os
import sys
import threading

import pytest

_RAIZ = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(_RAIZ, "build_tools"))

import probar_conexion_en_emulador as prueba  # noqa: E402
from servidores_de_prueba.banco import Banco, Equipo, hay_broker  # noqa: E402

pytestmark = [
    pytest.mark.integracion,
    pytest.mark.skipif(
        not hay_broker(),
        reason="mosquitto no está instalado (sudo apt-get install -y mosquitto)"),
]


_NUMERO_DE_BANCO = itertools.count(1)


class EquipoQueVuelveSolo(Equipo):
    """Un Fiscalberry de escritorio al que, si lo matan, alguien lo vuelve a
    levantar a los pocos segundos (en Android lo hace el sistema)."""

    DEMORA = 2.0

    def pid_del_servicio(self):
        return self.pid if self.vivo() else None

    def matar_el_servicio(self):
        anterior = self.pid_del_servicio()
        self.matar()
        threading.Timer(self.DEMORA, self.levantar).start()
        return anterior


@pytest.fixture
def banco(tmp_path_factory):
    carpeta_pedida = os.environ.get("FISCALBERRY_CARPETA_DE_INTEGRACION")
    # Una por test: el equipo recuerda en disco lo que ya imprimió. Y corta: al
    # lado del config.ini va un socket Unix (108 caracteres de tope).
    carpeta = (os.path.join(carpeta_pedida, f"etapa-{next(_NUMERO_DE_BANCO)}") if carpeta_pedida
               else str(tmp_path_factory.mktemp("etapa")))
    banco = Banco(carpeta, crear_equipo=lambda url, puerto: EquipoQueVuelveSolo(
        carpeta, url, puerto))
    try:
        banco.levantar()
        banco.equipo.levantar()
        yield banco
    finally:
        banco.detener()


def _plazos_de_pc():
    # Los de test_conexion_real.py: una PC no tiene la demora del emulador.
    return prueba.Plazos(arranque=30, aviso_de_caida=10, recuperacion=35, corte_mudo=66,
                         impresion=20, vuelta_del_servicio=45)


def test_las_partes_comunes_pasan_contra_un_fiscalberry_de_escritorio(banco, capsys):
    informe = prueba.Informe()
    etapa = prueba.Etapa(banco, informe, _plazos_de_pc(), paso_de_sondeo=0.1)

    assert etapa.correr("conecta e imprime", etapa.conecta_e_imprime, sanear=False)
    assert etapa.correr("se cae la pasarela", etapa.se_cae_la_pasarela)
    assert etapa.correr("se cae el broker", etapa.se_cae_el_broker)
    vueltas = []
    assert etapa.correr("la red queda muda",
                        lambda: etapa.la_red_queda_muda(lambda: vueltas.append(1)))
    assert len(vueltas) > 1, "durante el corte no se siguió mirando la pantalla"
    assert etapa.correr("matan al servicio", etapa.matan_al_servicio)

    assert informe.fallas == [], capsys.readouterr().out
    for medida in ("conectado a todo desde que se abre la app", "vuelve Socket.IO",
                   "vuelve MQTT", "nota el corte mudo de Socket.IO", "nota el corte mudo de MQTT",
                   "impreso lo que llegó con el servicio muerto"):
        assert medida in informe.mediciones
    assert banco.impresos() == ["arranque-1", "arranque-2", "pasarela-1", "broker-1",
                                "broker-2", "mudo-1", "mudo-2", "muerto-1"]


def test_pasa_al_broker_cifrado_cuando_el_servidor_se_lo_manda(banco, capsys):
    """Como en producción: MQTT por TLS, con el certificado del broker firmado
    por una CA que no es pública y que llega en el mensaje del servidor."""
    informe = prueba.Informe()
    etapa = prueba.Etapa(banco, informe, _plazos_de_pc(), paso_de_sondeo=0.1)
    assert etapa.correr("conecta e imprime", etapa.conecta_e_imprime, sanear=False)
    assert banco.conexiones_mqtt_cifradas_del_equipo() == []

    assert etapa.correr("MQTT cifrado", etapa.mqtt_cifrado)

    assert informe.fallas == [], capsys.readouterr().out
    assert "conectado a MQTT por TLS" in informe.mediciones
    assert len(banco.conexiones_mqtt_cifradas_del_equipo()) == 1
    assert banco.impresos() == ["arranque-1", "arranque-2", "cifrado-1", "cifrado-2"]


SIN_VALIDAR_CERTIFICADOS = """\
import ssl
_de_verdad = ssl.create_default_context
def _sin_validar(*args, **opciones):
    opciones.pop("cadata", None)
    contexto = _de_verdad(*args, **opciones)
    contexto.check_hostname = False
    contexto.verify_mode = ssl.CERT_NONE
    return contexto
ssl.create_default_context = _sin_validar
"""


def test_un_equipo_que_no_valida_certificados_no_pasa(banco, tmp_path, capsys):
    """Le mandaría la contraseña del broker a cualquiera que se ponga en el medio."""
    (tmp_path / "sitecustomize.py").write_text(SIN_VALIDAR_CERTIFICADOS, encoding="utf-8")
    banco.equipo.matar()
    banco.equipo._entorno["PYTHONPATH"] += os.pathsep + str(tmp_path)
    banco.equipo.levantar()
    informe = prueba.Informe()
    etapa = prueba.Etapa(banco, informe, _plazos_de_pc(), paso_de_sondeo=0.1)

    assert not etapa.correr("MQTT cifrado", etapa.mqtt_cifrado)

    assert len(informe.fallas) == 1, capsys.readouterr().out
    assert "aceptó un broker con un certificado que no firmó la CA" in informe.fallas[0]


def test_una_parte_que_no_se_cumple_queda_como_falla_y_las_siguientes_corren(banco, capsys):
    """El broker vuelve pero el equipo no le llega: la parte falla diciendo
    qué no pasó, y la que sigue arranca con todo andando de nuevo."""
    informe = prueba.Informe()
    plazos = _plazos_de_pc()
    plazos.recuperacion = 3
    etapa = prueba.Etapa(banco, informe, plazos, paso_de_sondeo=0.1)
    assert etapa.correr("conecta e imprime", etapa.conecta_e_imprime, sanear=False)

    levantar = banco.broker.levantar

    def levantar_sin_red():
        banco.proxy_mqtt.agujero_negro()
        levantar()

    banco.broker.levantar = levantar_sin_red
    try:
        assert not etapa.correr("se cae el broker", etapa.se_cae_el_broker)
    finally:
        banco.broker.levantar = levantar

    assert len(informe.fallas) == 1
    assert "se cae el broker: reconectar con el broker: no pasó en 3 s" in informe.fallas[0]
    salida = capsys.readouterr().out
    assert "::error::se cae el broker" in salida
    assert "estado del equipo" in salida

    plazos.recuperacion = 35
    assert etapa.correr("se cae la pasarela", etapa.se_cae_la_pasarela)
    assert len(informe.fallas) == 1


def test_si_la_prueba_misma_se_rompe_tambien_es_una_falla(banco, capsys):
    informe = prueba.Informe()
    etapa = prueba.Etapa(banco, informe, _plazos_de_pc(), paso_de_sondeo=0.1)

    def parte_rota():
        raise RuntimeError("el broker de prueba no levantó")

    assert not etapa.correr("una parte", parte_rota, sanear=False)
    assert informe.fallas == ["una parte: la prueba no se pudo completar "
                              "(RuntimeError: el broker de prueba no levantó)"]
