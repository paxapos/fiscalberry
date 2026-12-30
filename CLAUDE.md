# Instrucciones para Claude

- En Windows, Fiscalberry se distribuye con instalador: `FiscalberrySetup.exe` (interfaz gráfica) y `FiscalberrySetup-CLI.exe` (consola, para las PC sin drivers de video). Todo release publica los dos, y cualquier botón, link o instrucción de descarga apunta a uno de ellos, nunca a un `.zip` ni a un `.exe` suelto.
- Los `fiscalberry-windows-*.zip` se siguen publicando solo para que las versiones viejas se actualicen solas, con la etiqueta «No bajar». Cuándo se pueden sacar: `docs/installer-windows.md` → «Transición desde los zip portables».

## Antes de subir una versión

**No se publica una versión que no se haya instalado y abierto en cada plataforma.** v3.6.5, v3.6.8, v3.6.9 y v3.7.0 pasaron los tests, compilaron y en Android no pasaban del ícono: nadie había abierto el APK terminado. Que compile y que pasen los tests no alcanza.

1. Antes de cambiar la versión en `v3.0.x`, correr el ensayo sobre la rama de trabajo: **Actions → Build and Release Fiscalberry → Run workflow**. Compila todo y prueba los archivos terminados, sin publicar. Tiene que quedar todo en verde.
2. Mirar en ese ensayo que `probar-android` haya corrido (no que figure como salteado).
3. Recién ahí subir la versión a `v3.0.x`. El release repite las mismas pruebas y, si una falla, no se publica nada en ninguna plataforma.
4. No saltear, desactivar ni volver opcional una de esas pruebas para poder publicar. Si falla, se arregla lo que falla.
5. Un error que llega a un local sin que la prueba lo vea se arregla y además se agrega a la prueba.
6. Al avisar que salió una versión, decir qué se probó y qué no (por ejemplo, en un equipo real con impresora).

Qué prueba cada plataforma, qué no cubre y cómo correrla en una PC: `docs/probar-antes-de-publicar.md`.
