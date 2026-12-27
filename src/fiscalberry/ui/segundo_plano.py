# coding=utf-8
"""
Trabajo fuera del hilo de la pantalla.

Todo lo que puede tardar (hablarle a Android, armar una imagen, la red) corre
en otro hilo, y el resultado vuelve al hilo de Kivy, que es el único que puede
tocar la pantalla. Mientras tanto la pantalla sigue respondiendo.
"""

import threading

from kivy.clock import Clock

from fiscalberry.common.fiscalberry_logger import getLogger

logger = getLogger("GUI.SegundoPlano")


def en_segundo_plano(trabajo, al_terminar=None, nombre="pantalla-trabajo"):
    """
    Corre `trabajo()` en otro hilo y devuelve ese hilo. Si se pasa
    `al_terminar`, recibe el resultado en el hilo de Kivy. Si `trabajo` falla,
    queda en el log y `al_terminar` no se llama.
    """
    def correr():
        try:
            resultado = trabajo()
        except Exception as e:
            logger.error(f"Falló un trabajo en segundo plano ({nombre}): {e}", exc_info=True)
            return
        if al_terminar is not None:
            Clock.schedule_once(lambda _dt: al_terminar(resultado), 0)

    # Con target y no heredando de Thread: en Android, pyjnius solo desengancha
    # de la máquina de Java a los hilos que corren Thread.run, y uno que
    # termina enganchado tira abajo el proceso.
    hilo = threading.Thread(target=correr, daemon=True, name=nombre)
    hilo.start()
    return hilo
