# Imágenes de la ficha de Google Play

Lo que está cargado en Play Console, en la ficha predeterminada de Fiscalberry
(español de Latinoamérica):

| En Play Console                     | Archivo                                                                  |
| ----------------------------------- | ------------------------------------------------------------------------ |
| Ícono de la app                     | `icono-512.png`                                                          |
| Gráfico de funciones                | `promo-destacado-1024x500.png`                                           |
| Capturas de teléfono, en este orden | `promo-1-principal.png`, `promo-2-vincular.png`, `promo-3-detener.png`   |

Los demás archivos son el material de origen:

- `captura-*.png`: las capturas reales de la app (1080×1920), sacadas contra
  los servidores de prueba, sin datos de ningún local.
- `destacado-1024x500.png`: el gráfico destacado anterior, sin diseño.

## Volver a armar las imágenes publicitarias

Las `promo-*` salen de las capturas y del ícono con `generar_promo.py`: pone
cada captura dentro de un teléfono, con un título, una bajada y tres etiquetas
sobre un fondo de marca.

```sh
python3 docs/google-play/generar_promo.py
```

Hacen falta Google Chrome o Chromium y las fuentes Inter e Inter Display. Los
textos están al principio del script y tienen que decir lo mismo que la ficha.
No mencionar USB: en Android no funciona.

Después de cambiar una captura o un texto hay que volver a subir la imagen a
Play Console (Aumenta la cantidad de usuarios → Fichas de Play Store): el
repositorio no la actualiza solo.
