# coding=utf-8
"""
Lo que la pantalla principal dice sobre las conexiones.

La pantalla mostraba "Listo para imprimir" en verde con MQTT sin conectar
nunca, "Sin conexión - verificando..." para siempre con el servicio muerto, y
no distinguía "sin internet" de "reintentando" ni de "el servicio no corre".

`resumir()` recibe el estado tal como lo publica el servicio
(docs/conexion-y-estado-del-servicio.md) y devuelve qué mostrar.
"""

import pytest

from fiscalberry.ui import estado_en_pantalla as pantalla
from fiscalberry.ui.estado_en_pantalla import ATENCION, OK, PROBLEMA, resumir

AHORA = 1_800_000_000.0


def _estado(sio=True, mqtt="conectado", fase=None, red=True, sio_en=None, mqtt_en=None,
            sio_error=None, ts=AHORA, **extra):
    estado = {
        "ts": ts,
        "sio_connected": sio,
        "mqtt_connected": mqtt == "conectado",
        "fase": fase or ("conectado" if sio else "conectando"),
        "sio": {"conectado": sio, "desde": AHORA - 5, "transporte": "websocket" if sio else None,
                "reconexiones": 0, "ultimo_error": sio_error, "proximo_intento_en": sio_en},
        "mqtt": None if mqtt is None else {
            "estado": mqtt, "desde": AHORA - 5, "ultimo_error": None,
            "proximo_intento_en": mqtt_en, "reconexiones": 0, "ultimo_mensaje": None},
        "red": red,
        "printer_problems": [],
        "pending_jobs": 0,
    }
    estado.update(extra)
    return estado


def test_verde_solo_con_las_dos_conexiones_arriba():
    r = resumir(_estado(), ahora=AHORA)

    assert (r.nivel, r.mensaje) == (OK, "Listo para imprimir")
    assert r.servidor == ("conectado", OK)
    assert r.impresion == ("conectada", OK)


@pytest.mark.parametrize("mqtt", ["conectando", "esperando", "detenido", None])
def test_nunca_verde_si_mqtt_no_esta_conectado(mqtt):
    """El servicio publica mqtt_connected, pero lo que vale es el estado real."""
    estado = _estado(mqtt=mqtt)
    estado["mqtt_connected"] = True       # un dato viejo o mentiroso no alcanza

    r = resumir(estado, ahora=AHORA)

    assert r.nivel != OK
    assert r.mensaje != "Listo para imprimir"
    assert r.impresion.nivel != OK


def test_nunca_verde_si_mqtt_esta_conectado_pero_le_falta_algo_para_recibir():
    """Suscripto pero sin la cola enlazada no llega ninguna comanda: el
    servicio lo deja dicho en el `ultimo_error` de MQTT."""
    estado = _estado(sio=True, mqtt="conectado")
    estado["mqtt"]["ultimo_error"] = "no se pudo enlazar la cola"

    r = resumir(estado, ahora=AHORA)

    assert r.nivel == ATENCION
    assert r.mensaje != pantalla.LISTO
    assert r.impresion.nivel == ATENCION


def test_nunca_verde_si_socketio_no_esta_conectado():
    r = resumir(_estado(sio=False, sio_error="timeout", sio_en=4), ahora=AHORA)

    assert r.nivel == ATENCION
    assert "servidor" in r.mensaje.lower()
    assert "siguen" in r.detalle           # las comandas siguen saliendo por MQTT
    assert r.servidor == ("reintenta en 4 s", ATENCION)
    assert r.impresion == ("conectada", OK)


def test_mqtt_conectando_es_ambar():
    r = resumir(_estado(mqtt="conectando"), ahora=AHORA)

    assert r.nivel == ATENCION
    assert r.impresion == ("conectando…", ATENCION)


def test_mqtt_esperando_dice_cuanto_falta_para_el_proximo_intento():
    r = resumir(_estado(mqtt="esperando", mqtt_en=12.4), ahora=AHORA)

    assert r.nivel == ATENCION
    assert r.impresion == ("reintenta en 13 s", ATENCION)
    assert "13 s" in r.detalle


def test_los_segundos_descuentan_lo_que_paso_desde_que_se_escribio_el_estado():
    """El archivo se escribe cada 5 s: sin descontar, la cuenta iría a saltos."""
    r = resumir(_estado(mqtt="esperando", mqtt_en=12.0, ts=AHORA - 4), ahora=AHORA)

    assert r.impresion.texto == "reintenta en 8 s"


def test_cuando_la_espera_ya_paso_dice_que_esta_reintentando():
    r = resumir(_estado(mqtt="esperando", mqtt_en=2.0, ts=AHORA - 4), ahora=AHORA)

    assert r.impresion == ("reintentando…", ATENCION)


def test_mqtt_detenido_con_socketio_arriba_espera_al_servidor():
    r = resumir(_estado(mqtt="detenido"), ahora=AHORA)

    assert r.nivel == ATENCION
    assert r.impresion.nivel == ATENCION
    assert "servidor" in r.impresion.texto


def test_sin_red_tiene_su_propio_mensaje():
    r = resumir(_estado(sio=False, mqtt="esperando", red=False, sio_error="x", sio_en=3,
                        mqtt_en=3, fase="reintentando"), ahora=AHORA)

    assert (r.nivel, r.mensaje) == (PROBLEMA, "Sin internet")
    assert "wifi" in r.detalle.lower()


def test_si_las_dos_conexiones_andan_no_importa_lo_que_diga_el_sistema_de_la_red():
    """Hay redes (un wifi sin salida validada) que Android informa como caídas."""
    r = resumir(_estado(red=False), ahora=AHORA)

    assert r.nivel == OK


def test_todo_caido_y_reintentando_es_rojo_con_los_segundos():
    r = resumir(_estado(sio=False, mqtt="esperando", fase="reintentando",
                        sio_error="Connection refused", sio_en=7, mqtt_en=20), ahora=AHORA)

    assert (r.nivel, r.mensaje) == (PROBLEMA, "Sin conexión con el servidor")
    assert "7 s" in r.detalle
    assert r.servidor == ("reintenta en 7 s", ATENCION)


def test_el_rojo_no_parpadea_entre_un_intento_y_la_espera_siguiente():
    """Mientras no vuelva a conectar, intentar y esperar se ven igual de mal."""
    esperando = resumir(_estado(sio=False, mqtt="detenido", fase="reintentando",
                                sio_error="timeout", sio_en=7), ahora=AHORA)
    intentando = resumir(_estado(sio=False, mqtt="detenido", fase="conectando",
                                 sio_error="timeout"), ahora=AHORA)

    assert esperando.nivel == intentando.nivel == PROBLEMA
    assert esperando.mensaje == intentando.mensaje


@pytest.mark.parametrize("fase, palabra", [("iniciando", "Iniciando"),
                                           ("registrando", "Registrando"),
                                           ("conectando", "Conectando")])
def test_el_primer_intento_es_ambar_y_dice_en_que_anda(fase, palabra):
    r = resumir(_estado(sio=False, mqtt="detenido", fase=fase), ahora=AHORA)

    assert r.nivel == ATENCION
    assert palabra in r.mensaje
    assert r.servidor.nivel == ATENCION


def test_un_problema_de_impresora_tapa_al_estado_de_conexion():
    from fiscalberry.common import printer_health as ph

    origen, mensaje = ph.MENSAJES[ph.SIN_PAPEL]
    problemas = [{"impresora": "Ticketera", "tipo": ph.SIN_PAPEL, "origen": origen,
                  "titulo": ph.TITULOS[origen], "mensaje": mensaje, "desde": AHORA}]
    r = resumir(_estado(printer_problems=problemas, pending_jobs=2), ahora=AHORA)

    assert (r.nivel, r.mensaje) == (PROBLEMA, "No está imprimiendo")
    assert "Ticketera" in r.problema_titulo
    assert r.problema_mensaje == ph.MENSAJES[ph.SIN_PAPEL][1]
    assert r.problema_aviso
    assert r.servidor == ("conectado", OK)


def test_sin_problemas_de_impresora_no_hay_aviso():
    r = resumir(_estado(), ahora=AHORA)

    assert (r.problema_titulo, r.problema_mensaje, r.problema_aviso) == ("", "", "")


def test_un_estado_incompleto_no_rompe_ni_da_verde():
    """Un servicio de una versión anterior publica solo los dos booleanos."""
    r = resumir({"ts": AHORA, "sio_connected": True, "mqtt_connected": True}, ahora=AHORA)

    assert r.nivel != OK


# -- sin datos del servicio ---------------------------------------------------

def test_mientras_el_servicio_arranca_lo_dice_en_ambar():
    r = pantalla.sin_servicio(pantalla.INICIANDO)

    assert r.nivel == ATENCION
    assert "Iniciando" in r.mensaje
    assert r.servidor.nivel == r.impresion.nivel == ATENCION


def test_el_servicio_caido_es_rojo_y_dice_cuando_se_vuelve_a_iniciar():
    r = pantalla.sin_servicio(pantalla.CAIDO, reinicio_en=41.2)

    assert r.nivel == PROBLEMA
    assert "no está corriendo" in r.mensaje
    assert "42 s" in r.detalle
    assert r.servidor.nivel == r.impresion.nivel == PROBLEMA


def test_el_servicio_caido_recien_relanzado_dice_que_lo_esta_iniciando():
    r = pantalla.sin_servicio(pantalla.CAIDO, reinicio_en=None)

    assert r.nivel == PROBLEMA
    assert "no está corriendo" in r.mensaje
    assert "s." not in r.detalle


def test_el_servicio_detenido_a_mano_explica_como_volver():
    r = pantalla.sin_servicio(pantalla.DETENIDO)

    assert r.nivel == PROBLEMA
    assert "detenido" in r.mensaje.lower()
    assert "Iniciar servicio" in r.detalle


def test_mientras_se_detiene_no_figura_ni_listo_ni_detenido():
    r = pantalla.sin_servicio(pantalla.DETENIENDO)

    assert r.nivel == ATENCION
    assert "Deteniendo" in r.mensaje
    assert "ticket" in r.detalle
    assert r.servidor.nivel == r.impresion.nivel == ATENCION


def test_ningun_texto_habla_de_comercio():
    textos = []
    for r in (resumir(_estado(), ahora=AHORA),
              resumir(_estado(sio=False, mqtt="esperando", red=False), ahora=AHORA),
              resumir(_estado(sio=False, mqtt="detenido", sio_error="x"), ahora=AHORA),
              resumir(_estado(mqtt="detenido"), ahora=AHORA),
              pantalla.sin_servicio(pantalla.INICIANDO),
              pantalla.sin_servicio(pantalla.CAIDO, 3),
              pantalla.sin_servicio(pantalla.DETENIENDO),
              pantalla.sin_servicio(pantalla.DETENIDO)):
        textos += [r.mensaje, r.detalle, r.servidor.texto, r.impresion.texto]

    assert not [t for t in textos if "comercio" in t.lower()]
