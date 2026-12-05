# -*- coding: utf-8 -*-
# pylint: disable=invalid-name

"""
Fiscalberry Server Package
"""
from fiscalberry.version import VERSION
from fiscalberry.common import cache_de_escpos

__version__ = VERSION

# Antes de que cualquier módulo importe `escpos` (ver cache_de_escpos).
cache_de_escpos.preparar()
