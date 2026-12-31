#!/usr/bin/env python3
"""Arma las imágenes publicitarias de la ficha de Google Play.

Toma las capturas reales de la app (`captura-*.png`) y el ícono
(`icono-512.png`), que están en esta misma carpeta, y arma:

    promo-1-principal.png, promo-2-vincular.png, promo-3-detener.png  1080x1920
    promo-destacado-1024x500.png                                       1024x500

Cada imagen es una página HTML que se rinde con Chrome sin ventana. Hacen falta
Google Chrome o Chromium (o la variable `CHROME` con la ruta del ejecutable) y
las fuentes Inter e Inter Display instaladas; con otra fuente los textos no
entran igual.

Uso:

    python3 docs/google-play/generar_promo.py [carpeta-de-salida]

Sin carpeta de salida, escribe al lado de las capturas. Para cambiar un texto,
editar `CAPTURAS` o `DESTACADO` y volver a correrlo. Los textos tienen que decir
lo mismo que la ficha: nada de USB, que en Android no funciona.
"""

import os
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

AQUI = Path(__file__).resolve().parent

# (archivo de salida, captura de origen, título, bajada, etiquetas, brillo 1, brillo 2)
CAPTURAS = [
    (
        "promo-1-principal.png",
        "captura-1-principal.png",
        "Tus comandas<br><em>salen solas</em>",
        "Recibe las comandas y los tickets de PaxaPos y los imprime en el momento.",
        ["Red y Bluetooth", "Pantalla apagada", "Se reconecta sola"],
        "100% 0%",
        "0% 100%",
    ),
    (
        "promo-2-vincular.png",
        "captura-2-vincular.png",
        "Vinculala con<br><em>un código QR</em>",
        "Conectá el equipo con tu cuenta de PaxaPos, con el QR o desde el navegador.",
        ["Código QR", "Desde el navegador", "Cuenta de PaxaPos"],
        "0% 8%",
        "100% 92%",
    ),
    (
        "promo-3-detener.png",
        "captura-3-detener.png",
        "La detenés<br><em>cuando quieras</em>",
        "Con un botón. Vuelve a imprimir cuando tocás «Iniciar servicio».",
        ["Un solo botón", "Con confirmación", "Vuelve al reiniciar"],
        "100% 14%",
        "0% 86%",
    ),
]

# (archivo de salida, antetítulo, título, bajada)
DESTACADO = (
    "promo-destacado-1024x500.png",
    "Servidor de impresión",
    "Fiscalberry",
    "Las comandas de PaxaPos,<br>en tus impresoras.",
)

CSS_BASE = """
*{box-sizing:border-box;margin:0;padding:0}
html,body{overflow:hidden}
body{font-family:"Inter Display","Inter",sans-serif;color:#fff;position:relative;
  -webkit-font-smoothing:antialiased;text-rendering:geometricPrecision}
.bg{position:absolute;inset:0}
.dots{position:absolute;inset:0;
  background-image:radial-gradient(rgba(255,255,255,.13) 1.6px,transparent 1.8px);
  background-size:38px 38px;
  -webkit-mask-image:linear-gradient(160deg,rgba(0,0,0,.95),transparent 58%);
          mask-image:linear-gradient(160deg,rgba(0,0,0,.95),transparent 58%)}
"""

CSS_CAPTURA = CSS_BASE + """
html,body{width:1080px;height:1920px}
.bg{background:
  radial-gradient(820px 640px at BRILLO_1, rgba(255,86,150,.62), transparent 62%),
  radial-gradient(900px 900px at BRILLO_2, rgba(84,116,255,.34), transparent 60%),
  linear-gradient(158deg,#131950 0%,#35136a 44%,#8f1458 78%,#b5174f 100%)}
.brand{position:absolute;left:84px;top:70px;display:flex;align-items:center;gap:20px;
  font-weight:700;font-size:38px;letter-spacing:-.015em}
.brand .ico{width:68px;height:68px;border-radius:18px;background:#fff;display:grid;place-items:center;
  box-shadow:0 10px 28px rgba(6,4,30,.35)}
.brand img{width:58px;height:58px}
h1{position:absolute;left:84px;right:60px;top:172px;font-size:98px;line-height:1.03;font-weight:800;
  letter-spacing:-.02em;text-shadow:0 6px 30px rgba(10,6,40,.28)}
h1 em{font-style:normal;color:#ffd0e2}
p.sub{position:absolute;left:84px;right:84px;top:394px;font-family:"Inter",sans-serif;font-size:37px;
  line-height:1.3;font-weight:500;color:rgba(255,255,255,.88);letter-spacing:-.005em}
.chips{position:absolute;left:84px;right:60px;top:522px;display:flex;gap:14px;flex-wrap:nowrap}
.chip{display:flex;align-items:center;gap:12px;height:58px;padding:0 24px 0 18px;border-radius:999px;
  background:rgba(255,255,255,.15);border:1.5px solid rgba(255,255,255,.30);
  font-family:"Inter",sans-serif;font-weight:600;font-size:26px;white-space:nowrap;letter-spacing:-.005em}
.chip i{width:26px;height:26px;border-radius:50%;background:#2bd06b;display:grid;place-items:center;flex:none}
.chip svg{width:15px;height:15px}
.halo{position:absolute;left:50%;top:1240px;width:1100px;height:1100px;transform:translate(-50%,-50%);
  background:radial-gradient(circle,rgba(255,255,255,.26),rgba(255,255,255,0) 62%)}
.phone{position:absolute;left:50%;top:632px;transform:translateX(-50%);width:708px;padding:14px;
  border-radius:66px;background:linear-gradient(145deg,#23242c,#07080b);
  box-shadow:0 0 0 2px rgba(255,255,255,.22),0 50px 110px rgba(8,5,34,.62),0 14px 34px rgba(8,5,34,.40)}
.phone img{display:block;width:680px;height:1209px;border-radius:52px}
.phone:before,.phone:after{content:"";position:absolute;right:-6px;width:6px;border-radius:0 4px 4px 0;
  background:#15161c}
.phone:before{top:230px;height:150px}
.phone:after{top:420px;height:86px}
"""

CSS_DESTACADO = CSS_BASE + """
html,body{width:1024px;height:500px}
.bg{background:
  radial-gradient(520px 420px at 100% 0%, rgba(255,86,150,.60), transparent 62%),
  radial-gradient(520px 480px at 0% 100%, rgba(84,116,255,.32), transparent 60%),
  linear-gradient(150deg,#131950 0%,#35136a 46%,#8f1458 80%,#b5174f 100%)}
.halo{position:absolute;left:230px;top:250px;width:560px;height:560px;transform:translate(-50%,-50%);
  background:radial-gradient(circle,rgba(255,255,255,.42),rgba(255,255,255,0) 64%)}
.icon{position:absolute;left:48px;top:68px;width:364px;height:364px;
  filter:drop-shadow(0 26px 34px rgba(8,5,34,.50))}
.eyebrow{position:absolute;left:446px;top:122px;font-family:"Inter",sans-serif;font-weight:700;
  font-size:19px;letter-spacing:.2em;text-transform:uppercase;color:#ffd0e2}
h1{position:absolute;left:442px;top:150px;font-size:92px;line-height:1.05;font-weight:800;
  letter-spacing:-.02em;text-shadow:0 6px 26px rgba(10,6,40,.30)}
p{position:absolute;left:446px;top:268px;font-family:"Inter",sans-serif;font-size:33px;line-height:1.28;
  font-weight:500;color:rgba(255,255,255,.92);letter-spacing:-.005em}
"""

TILDE = (
    '<svg viewBox="0 0 16 16" fill="none"><path d="M3.2 8.4l3.1 3.1 6.5-6.9" stroke="#fff" '
    'stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg>'
)


def html_de_captura(origen, titulo, bajada, etiquetas, brillo_1, brillo_2):
    css = CSS_CAPTURA.replace("BRILLO_1", brillo_1).replace("BRILLO_2", brillo_2)
    chips = "".join(f'<div class="chip"><i>{TILDE}</i>{e}</div>' for e in etiquetas)
    icono = (AQUI / "icono-512.png").as_uri()
    captura = (AQUI / origen).as_uri()
    return (
        f'<!doctype html><html lang="es"><head><meta charset="utf-8"><style>{css}</style></head>'
        '<body><div class="bg"></div><div class="dots"></div>'
        f'<div class="brand"><div class="ico"><img src="{icono}"></div>Fiscalberry</div>'
        f"<h1>{titulo}</h1>"
        f'<p class="sub">{bajada}</p>'
        f'<div class="chips">{chips}</div>'
        '<div class="halo"></div>'
        f'<div class="phone"><img src="{captura}"></div>'
        "</body></html>"
    )


def html_del_destacado(antetitulo, titulo, bajada):
    icono = (AQUI / "icono-512.png").as_uri()
    return (
        '<!doctype html><html lang="es"><head><meta charset="utf-8">'
        f"<style>{CSS_DESTACADO}</style></head>"
        '<body><div class="bg"></div><div class="dots"></div><div class="halo"></div>'
        f'<img class="icon" src="{icono}">'
        f'<div class="eyebrow">{antetitulo}</div>'
        f"<h1>{titulo}</h1>"
        f"<p>{bajada}</p>"
        "</body></html>"
    )


def buscar_chrome():
    candidatos = [os.environ.get("CHROME")] + [
        shutil.which(nombre)
        for nombre in ("google-chrome-stable", "google-chrome", "chromium", "chromium-browser")
    ]
    for candidato in candidatos:
        if candidato:
            return candidato
    sys.exit("No encontré Chrome ni Chromium. Instalá uno o pasá la ruta en la variable CHROME.")


def medidas_del_png(ruta):
    with open(ruta, "rb") as archivo:
        cabecera = archivo.read(24)
    return struct.unpack(">II", cabecera[16:24])


def rendir(chrome, html, ancho, alto, destino, temporal):
    pagina = temporal / (destino.stem + ".html")
    pagina.write_text(html, encoding="utf-8")
    # Perfil aparte: no toca el Chrome que esté abierto en la máquina.
    subprocess.run(
        [
            chrome,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            f"--user-data-dir={temporal / 'perfil'}",
            "--hide-scrollbars",
            "--force-device-scale-factor=1",
            f"--window-size={ancho},{alto}",
            "--virtual-time-budget=3000",
            f"--screenshot={destino}",
            pagina.as_uri(),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if medidas_del_png(destino) != (ancho, alto):
        sys.exit(f"{destino.name} no salió de {ancho}x{alto}: Play no lo va a aceptar.")
    print(f"{destino.name}  {ancho}x{alto}")


def main():
    salida = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else AQUI
    salida.mkdir(parents=True, exist_ok=True)
    chrome = buscar_chrome()
    with tempfile.TemporaryDirectory() as carpeta:
        temporal = Path(carpeta)
        for archivo, origen, titulo, bajada, etiquetas, brillo_1, brillo_2 in CAPTURAS:
            html = html_de_captura(origen, titulo, bajada, etiquetas, brillo_1, brillo_2)
            rendir(chrome, html, 1080, 1920, salida / archivo, temporal)
        archivo, antetitulo, titulo, bajada = DESTACADO
        rendir(chrome, html_del_destacado(antetitulo, titulo, bajada), 1024, 500, salida / archivo, temporal)


if __name__ == "__main__":
    main()
