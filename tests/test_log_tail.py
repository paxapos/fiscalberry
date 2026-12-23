# coding=utf-8
"""
Tests de readLogTail.

La UI refresca los logs cada segundo en su hilo principal. Leer el archivo
entero (hasta 1 MB antes de rotar) y volcarlo en un Label de Kivy genera una
textura gigante en cada refresco: en Android eso tumbaba la app al arrancar.
Estos tests fijan que solo se lea el final.
"""

from fiscalberry.common.fiscalberry_logger import readLogTail


def test_devuelve_solo_el_final(tmp_path):
    log = tmp_path / "fiscalberry.log"
    log.write_text("".join(f"linea {i}\n" for i in range(100000)), encoding="utf-8")
    assert log.stat().st_size > 100_000

    cola = readLogTail(max_bytes=4096, path=str(log))

    assert len(cola.encode("utf-8")) <= 4096
    assert "linea 99999" in cola, "debe contener el final del archivo"
    assert "linea 0\n" not in cola, "no debe contener el principio"


def test_archivo_chico_se_devuelve_entero(tmp_path):
    log = tmp_path / "fiscalberry.log"
    log.write_text("una sola linea\n", encoding="utf-8")

    assert readLogTail(max_bytes=4096, path=str(log)) == "una sola linea\n"


def test_descarta_la_primera_linea_cortada(tmp_path):
    log = tmp_path / "fiscalberry.log"
    log.write_text("AAAA\n" * 1000, encoding="utf-8")

    cola = readLogTail(max_bytes=52, path=str(log))

    # No debe empezar a mitad de una línea.
    assert cola.startswith("AAAA")


def test_bytes_invalidos_no_explotan(tmp_path):
    log = tmp_path / "fiscalberry.log"
    log.write_bytes(b"linea ok\n\xff\xfe basura binaria\n")

    cola = readLogTail(max_bytes=4096, path=str(log))
    assert "linea ok" in cola


def test_sin_archivo_devuelve_vacio(tmp_path):
    assert readLogTail(path=str(tmp_path / "no-existe.log")) == ""


# ---------------------------------------------------------------------------
# Android: un archivo por proceso, una sola vista
# ---------------------------------------------------------------------------
#
# En Android la pantalla y el servicio de impresión son dos procesos. Cuando
# escribían el mismo archivo, cada uno lo rotaba por su cuenta y las líneas del
# servicio (las que soporte necesita) terminaban en un .1 que nadie mostraba.
# Ahora cada proceso tiene su archivo y la pantalla de registro los ve juntos.

def _dos_logs(tmp_path, servicio, pantalla):
    (tmp_path / "fiscalberry.log").write_text(servicio, encoding="utf-8")
    (tmp_path / "fiscalberry-ui.log").write_text(pantalla, encoding="utf-8")
    return str(tmp_path / "fiscalberry.log")


def test_el_registro_junta_el_del_servicio_y_el_de_la_pantalla_por_hora(tmp_path):
    ruta = _dos_logs(
        tmp_path,
        "2026-12-04 22:00:01 [service:7] INFO AndroidService: arranca\n"
        "2026-12-04 22:00:05 [service:7] INFO MQTT: conectado\n",
        "2026-12-04 22:00:03 [app:9] INFO GUI: se abrió la pantalla\n")

    assert readLogTail(path=ruta).splitlines() == [
        "2026-12-04 22:00:01 [service:7] INFO AndroidService: arranca",
        "2026-12-04 22:00:03 [app:9] INFO GUI: se abrió la pantalla",
        "2026-12-04 22:00:05 [service:7] INFO MQTT: conectado",
    ]


def test_en_el_mismo_segundo_va_primero_el_servicio(tmp_path):
    ruta = _dos_logs(
        tmp_path,
        "2026-12-04 22:00:01 [service:7] INFO A: servicio\n",
        "2026-12-04 22:00:01 [app:9] INFO B: pantalla\n")

    assert [linea.split()[-1] for linea in readLogTail(path=ruta).splitlines()] == [
        "servicio", "pantalla"]


def test_una_traza_no_queda_cortada_por_lineas_del_otro_proceso(tmp_path):
    ruta = _dos_logs(
        tmp_path,
        "2026-12-04 22:00:01 [service:7] ERROR A: falló\n"
        "Traceback (most recent call last):\n"
        "  File \"x.py\", line 1, in <module>\n"
        "ValueError: algo\n"
        "2026-12-04 22:00:09 [service:7] INFO A: sigue\n",
        "2026-12-04 22:00:01 [app:9] INFO B: uno\n"
        "2026-12-04 22:00:02 [app:9] INFO B: dos\n")

    lineas = readLogTail(path=ruta).splitlines()

    inicio = lineas.index("2026-12-04 22:00:01 [service:7] ERROR A: falló")
    assert lineas[inicio + 1:inicio + 4] == [
        "Traceback (most recent call last):",
        "  File \"x.py\", line 1, in <module>",
        "ValueError: algo",
    ]
    assert lineas[-1] == "2026-12-04 22:00:09 [service:7] INFO A: sigue"


def test_un_mensaje_de_varias_lineas_con_fechas_adentro_no_se_desarma(tmp_path):
    """El rastro de una caída que el servicio copia a su log trae líneas que
    empiezan con la fecha del día en que pasó. No son registros: ordenadas por
    esa fecha se iban al principio, lejos de su encabezado, y con el tope
    quedaban fuera de lo que muestra "Ver Logs"."""
    ruta = _dos_logs(
        tmp_path,
        "2026-12-04 22:00:05 [service:7] ERROR AndroidService: dejó este rastro:\n"
        "2026-12-01 03:10:00 El servicio de impresión terminó por un error sin atajar\n"
        "Traceback (most recent call last):\n"
        "ImportError: wrong ELF class\n"
        "2026-12-04 22:00:06 [service:7] INFO AndroidService: sigue\n",
        "2026-12-04 21:59:00 [app:9] INFO GUI: antes\n"
        "2026-12-04 22:00:05 [app:9] INFO GUI: a la vez\n")

    assert readLogTail(path=ruta).splitlines() == [
        "2026-12-04 21:59:00 [app:9] INFO GUI: antes",
        "2026-12-04 22:00:05 [service:7] ERROR AndroidService: dejó este rastro:",
        "2026-12-01 03:10:00 El servicio de impresión terminó por un error sin atajar",
        "Traceback (most recent call last):",
        "ImportError: wrong ELF class",
        "2026-12-04 22:00:05 [app:9] INFO GUI: a la vez",
        "2026-12-04 22:00:06 [service:7] INFO AndroidService: sigue",
    ]


def test_se_reconoce_donde_empieza_un_registro():
    from fiscalberry.common.fiscalberry_logger import comienzo_de_registro

    assert comienzo_de_registro(
        "2026-12-04 22:00:05 [service:7] ERROR AndroidService: algo") == "2026-12-04 22:00:05"
    assert comienzo_de_registro("2026-12-04 22:00:05 [actualizador:123] INFO X: y")
    assert comienzo_de_registro("2026-12-01 03:10:00 El servicio terminó") is None
    assert comienzo_de_registro("Traceback (most recent call last):") is None
    assert comienzo_de_registro("") is None


def test_el_formato_del_archivo_es_el_que_se_reconoce(tmp_path, monkeypatch):
    """Si cambia el formato de las líneas tiene que cambiar con él cómo se las
    reconoce al juntar los registros."""
    import logging

    from fiscalberry.common import fiscalberry_logger as registro

    raiz = logging.getLogger()
    nivel, antes = raiz.level, list(raiz.handlers)
    monkeypatch.setattr(registro, "_file_handler", None)
    monkeypatch.setattr(registro, "_motivo_sin_archivo", None)
    monkeypatch.setattr(registro, "_log_dir", lambda: str(tmp_path))
    try:
        registro.setup_file_logging(role="service")
        logging.getLogger("AndroidService").warning("una línea\ny su continuación")
    finally:
        for handler in list(raiz.handlers):
            if handler not in antes:
                raiz.removeHandler(handler)
                handler.close()
        raiz.setLevel(nivel)

    lineas = (tmp_path / "fiscalberry.log").read_text(encoding="utf-8").splitlines()
    assert [bool(registro.comienzo_de_registro(linea)) for linea in lineas[-2:]] == [True, False]


def test_juntos_tampoco_pasan_del_tope_y_queda_lo_mas_nuevo(tmp_path):
    ruta = _dos_logs(
        tmp_path,
        "".join("2026-12-04 22:%02d:%02d [service:7] INFO A: servicio %d\n"
                % (i // 60, i % 60, i) for i in range(600)),
        "".join("2026-12-04 22:%02d:%02d [app:9] INFO B: pantalla %d\n"
                % (i // 60, i % 60, i) for i in range(600)))

    cola = readLogTail(max_bytes=4096, path=ruta)

    assert len(cola.encode("utf-8")) <= 4096
    assert cola.startswith("2026-12-04 22:"), "no empieza a mitad de una línea"
    assert "servicio 599" in cola and "pantalla 599" in cola
    assert "servicio 0\n" not in cola


def test_si_el_servicio_todavia_no_escribio_se_ve_el_de_la_pantalla(tmp_path):
    (tmp_path / "fiscalberry-ui.log").write_text(
        "2026-12-04 22:00:03 [app:9] INFO GUI: sola\n", encoding="utf-8")

    cola = readLogTail(path=str(tmp_path / "fiscalberry.log"))

    assert cola == "2026-12-04 22:00:03 [app:9] INFO GUI: sola\n"


def test_otro_archivo_se_lee_solo(tmp_path):
    """Lo que se junta son los registros de Fiscalberry; cualquier otra ruta
    (el log de Kivy, uno que alguien pide ver) se muestra tal cual."""
    _dos_logs(tmp_path, "2026-12-04 22:00:01 servicio\n", "2026-12-04 22:00:02 pantalla\n")
    otro = tmp_path / "kivy_26-12-04_0.txt"
    otro.write_text("[INFO] Kivy\n", encoding="utf-8")

    assert readLogTail(path=str(otro)) == "[INFO] Kivy\n"
