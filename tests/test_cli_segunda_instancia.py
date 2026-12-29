# coding=utf-8
"""
Abrir la consola de Windows con otra ya abierta.

El instalador la deja arrancando con la sesión, minimizada, y con un ícono en el
escritorio: tocar ese ícono es lo normal. Si la ventana se cierra en el acto,
parece que Fiscalberry se rompió.
"""

import pytest

from fiscalberry.cli import main as cli
from fiscalberry.common import single_instance
from fiscalberry.common.updater import cli_modes


@pytest.fixture
def ocupado(monkeypatch):
    monkeypatch.setattr(cli_modes, "handle_early_modes", lambda: False)
    monkeypatch.setattr(single_instance, "acquire_single_instance_lock", lambda: False)
    esperas = []
    monkeypatch.setattr(cli.time, "sleep", esperas.append)
    return esperas


def test_en_windows_explica_que_ya_esta_abierto_y_deja_leerlo(ocupado, monkeypatch, capsys):
    monkeypatch.setattr(cli.sys, "platform", "win32")

    with pytest.raises(SystemExit) as salida:
        cli.main()

    texto = capsys.readouterr().out
    assert "ya esta abierto" in texto and "sigue imprimiendo" in texto
    assert "systemctl" not in texto
    assert ocupado == [cli.SEGUNDOS_DE_AVISO]
    assert salida.value.code == 0


def test_en_linux_falla_enseguida_como_siempre(ocupado, monkeypatch, capsys):
    monkeypatch.setattr(cli.sys, "platform", "linux")

    with pytest.raises(SystemExit) as salida:
        cli.main()

    assert "systemctl stop fiscalberry" in capsys.readouterr().out
    assert ocupado == []
    assert salida.value.code == 1
