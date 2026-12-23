"""Diagnóstico del broker a mano (`python -m fiscalberry.diagnostics.rabbitmq_check`)."""

import sys

from fiscalberry.diagnostics import rabbitmq_check


def test_sin_datos_del_broker_en_config_ini_lo_dice_y_no_prueba_nada(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["rabbitmq_check", "--from-config"])
    monkeypatch.setattr(rabbitmq_check, "get_config_from_file",
                        lambda: {"host": None, "port": 1883, "user": None, "password": None})
    monkeypatch.setattr(rabbitmq_check, "check_dns_resolution",
                        lambda host: (_ for _ in ()).throw(AssertionError("probó contra %r" % host)))

    assert rabbitmq_check.main() == 1
    assert "--host" in capsys.readouterr().out
