# src/main.py
"""
Punto de entrada de la pantalla en Android.

Buildozer exige un main.py en la raíz de source.dir; el arranque de verdad
está en fiscalberry.android.app.main, que deja en el log por qué no pudo abrir.
"""
import os
import runpy
import sys

src_dir = os.path.dirname(os.path.abspath(__file__))
if src_dir not in sys.path:
    sys.path.insert(0, src_dir)

runpy.run_module('fiscalberry.android.app.main', run_name='__main__')
