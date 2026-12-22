# coding=utf-8
"""
Tests de la espera entre reintentos de conexión.

Socket.IO y MQTT reintentan con la misma regla: la espera crece hasta un tope
bajo (un equipo que imprime comandas no puede quedarse minutos sin probar), no
es exacta (para que cien equipos no golpeen al servidor en el mismo segundo) y
se puede adelantar cuando el sistema avisa que volvió la red.
"""

import threading
import time

import pytest

from fiscalberry.common.reintentos import Reintentos


def sin_azar():
    return 0.5  # con 0.5 el jitter no mueve la espera


def test_la_espera_crece_hasta_el_tope():
    r = Reintentos(minimo=1, maximo=30, rng=sin_azar)

    esperas = [r.proxima_espera() for _ in range(8)]

    assert esperas == [1, 2, 4, 8, 16, 30, 30, 30]


def test_reiniciar_vuelve_a_la_espera_minima():
    r = Reintentos(minimo=1, maximo=30, rng=sin_azar)
    for _ in range(5):
        r.proxima_espera()

    r.reiniciar()

    assert r.proxima_espera() == 1


def test_el_jitter_queda_dentro_del_margen_y_nunca_pasa_el_tope():
    minimos = Reintentos(minimo=10, maximo=30, jitter=0.2, rng=lambda: 0.0)
    maximos = Reintentos(minimo=10, maximo=30, jitter=0.2, rng=lambda: 1.0)

    assert minimos.proxima_espera() == pytest.approx(8)
    assert maximos.proxima_espera() == pytest.approx(12)
    for _ in range(5):
        assert maximos.proxima_espera() <= 30


def test_esperar_devuelve_true_si_piden_parar():
    r = Reintentos(minimo=30, maximo=30, rng=sin_azar)
    parar = threading.Event()
    parar.set()

    inicio = time.monotonic()
    assert r.esperar(parar) is True
    assert time.monotonic() - inicio < 1


def test_esperar_se_corta_cuando_piden_parar_a_mitad_de_la_espera():
    r = Reintentos(minimo=30, maximo=30, rng=sin_azar)
    parar = threading.Event()
    threading.Timer(0.1, parar.set).start()

    inicio = time.monotonic()
    assert r.esperar(parar) is True
    assert time.monotonic() - inicio < 2


def test_esperar_cumple_la_espera_y_devuelve_false():
    r = Reintentos(minimo=0.05, maximo=0.05, rng=sin_azar)

    assert r.esperar(threading.Event()) is False


def test_adelantar_corta_la_espera_en_curso_y_reinicia_la_escala():
    r = Reintentos(minimo=1, maximo=30, rng=sin_azar)
    for _ in range(5):
        r.proxima_espera()  # la próxima sería de 30 s
    threading.Timer(0.1, r.adelantar).start()

    inicio = time.monotonic()
    assert r.esperar(threading.Event()) is False
    assert time.monotonic() - inicio < 2
    assert r.proxima_espera() == 1


def test_un_adelanto_viejo_no_anula_la_espera_siguiente():
    """Adelantar sin nadie esperando no puede dejar la próxima espera en cero:
    con la red rebotando eso sería reintentar sin pausa."""
    r = Reintentos(minimo=0.2, maximo=0.2, rng=sin_azar)
    r.adelantar()

    inicio = time.monotonic()
    assert r.esperar(threading.Event()) is False
    assert time.monotonic() - inicio >= 0.15


def test_informa_cuanto_falta_para_el_proximo_intento():
    r = Reintentos(minimo=30, maximo=30, rng=sin_azar)
    assert r.segundos_restantes() is None

    parar = threading.Event()
    hilo = threading.Thread(target=r.esperar, args=(parar,), daemon=True)
    hilo.start()
    time.sleep(0.1)

    restantes = r.segundos_restantes()
    assert restantes is not None and 28 < restantes <= 30

    parar.set()
    hilo.join(2)
    assert r.segundos_restantes() is None
