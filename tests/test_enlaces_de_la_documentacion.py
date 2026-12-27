"""Los enlaces relativos de la documentación apuntan a archivos que existen."""

import re
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent
DOCUMENTOS = [RAIZ / "readme.md", *sorted((RAIZ / "docs").rglob("*.md"))]


def _enlaces(texto):
    texto = re.sub(r"```.*?```", "", texto, flags=re.S)
    texto = re.sub(r"`[^`\n]*`", "", texto)
    for destino in re.findall(r"\]\(([^)\s]+)\)", texto):
        if not re.match(r"[a-z]+:|#", destino):
            yield destino.split("#")[0]


@pytest.mark.parametrize("documento", DOCUMENTOS, ids=lambda d: str(d.relative_to(RAIZ)))
def test_los_enlaces_llevan_a_algun_lado(documento):
    rotos = [e for e in _enlaces(documento.read_text(encoding="utf-8"))
             if not (documento.parent / e).exists()]
    assert not rotos
