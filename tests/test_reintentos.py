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


def test_lo_que_tardo_en_fallar_el_intento_cuenta_como_espera():
    """Un intento que se queda colgado contra una red muda tarda en fallar. La
    espera se cuenta desde que empezó: entre un intento y el siguiente nunca
    pasa más que el tope."""
    r = Reintentos(minimo=30, maximo=30, rng=sin_azar)
    empezo = time.monotonic() - 29.9

    inicio = time.monotonic()
    assert r.esperar(threading.Event(), desde=empezo) is False
    assert time.monotonic() - inicio < 2


def test_un_intento_que_tardo_mas_que_la_espera_se_reintenta_enseguida():
    r = Reintentos(minimo=5, maximo=5, rng=sin_azar)

    inicio = time.monotonic()
    assert r.esperar(threading.Event(), desde=time.monotonic() - 20) is False
    assert time.monotonic() - inicio < 1


def test_un_intento_que_fallo_enseguida_espera_lo_de_siempre():
    r = Reintentos(minimo=0.3, maximo=0.3, rng=sin_azar)

    inicio = time.monotonic()
    assert r.esperar(threading.Event(), desde=inicio) is False
    assert time.monotonic() - inicio >= 0.25


def test_lo_que_falta_se_informa_descontando_lo_que_tardo_el_intento():
    r = Reintentos(minimo=30, maximo=30, rng=sin_azar)
    parar = threading.Event()
    hilo = threading.Thread(
        target=r.esperar, args=(parar,), kwargs={"desde": time.monotonic() - 20}, daemon=True)
    hilo.start()
    try:
        vence = time.monotonic() + 2
        while r.segundos_restantes() is None and time.monotonic() < vence:
            time.sleep(0.01)
        assert 8 < r.segundos_restantes() <= 10
    finally:
        parar.set()
        hilo.join(2)


def test_avisa_cuanto_va_a_esperar_de_verdad():
    """Lo que queda en el log es lo que falta, ya descontado lo que tardó el intento."""
    avisos = []

    class ConAviso(Reintentos):
        def al_esperar(self, segundos):
            avisos.append(segundos)

    r = ConAviso(minimo=0.3, maximo=0.3, rng=sin_azar)
    r.esperar(threading.Event(), desde=time.monotonic() - 0.2)
    r.esperar(threading.Event(), desde=time.monotonic() - 5)

    assert 0.05 < avisos[0] <= 0.1
    assert avisos[1] == 0
