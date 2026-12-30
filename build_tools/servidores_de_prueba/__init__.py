"""
Servidores de mentira para probar las conexiones de Fiscalberry contra algo de
verdad: una pasarela de PaxaPos (Socket.IO), un broker MQTT (mosquitto), una
impresora de red y un proxy TCP que simula fallas de red.

Cada uno es un comando (`python build_tools/servidores_de_prueba/<nombre>.py
--help`) y deja lo que va pasando en un archivo de eventos, una línea de JSON
por evento. `banco.py` los levanta juntos desde los tests.
"""
