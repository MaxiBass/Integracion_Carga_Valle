"""Icono de Carga Valle: una batería cargando y una luna, en blanco sobre un
cuadrado redondeado azul de noche.

    /tmp/hav/bin/python docs/icono/generar.py custom_components/carga_valle/brand
"""
import sys

from PIL import Image, ImageDraw


def dibujar(lado: int) -> Image.Image:
    S = 4  # sobremuestreo para bordes suaves
    W = lado * S
    u = W / 256  # unidades de un lienzo de 256

    fondo = Image.new("RGBA", (W, W))
    arriba, abajo = (92, 107, 192), (26, 35, 126)
    df = ImageDraw.Draw(fondo)
    for y in range(W):
        t = y / (W - 1)
        df.line([(0, y), (W, y)], fill=tuple(round(arriba[i] + (abajo[i] - arriba[i]) * t) for i in range(3)) + (255,))
    mascara = Image.new("L", (W, W), 0)
    ImageDraw.Draw(mascara).rounded_rectangle([0, 0, W - 1, W - 1], radius=56 * u, fill=255)
    img = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    img.paste(fondo, (0, 0), mascara)

    capa = Image.new("L", (W, W), 0)
    d = ImageDraw.Draw(capa)

    # Batería vertical con su borne arriba.
    d.rounded_rectangle([62 * u, 78 * u, 146 * u, 222 * u], radius=18 * u, outline=255, width=round(13 * u))
    d.rounded_rectangle([86 * u, 58 * u, 122 * u, 80 * u], radius=6 * u, fill=255)
    # Rayo dentro: carga desde la red.
    rayo = [(112, 100), (80, 156), (102, 156), (94, 202), (128, 140), (106, 140), (118, 100)]
    d.polygon([(x * u, y * u) for x, y in rayo], fill=255)

    # Luna creciente arriba a la derecha: un círculo menos otro desplazado.
    cx, cy, r = 190 * u, 72 * u, 34 * u
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=255)
    ox, oy, ro = 210 * u, 58 * u, 30 * u
    d.ellipse([ox - ro, oy - ro, ox + ro, oy + ro], fill=0)

    blanco = Image.new("RGBA", (W, W), (255, 255, 255, 255))
    img.paste(blanco, (0, 0), capa)
    return img.resize((lado, lado), Image.LANCZOS)


destino = sys.argv[1]
dibujar(256).save(f"{destino}/icon.png", optimize=True)
dibujar(512).save(f"{destino}/icon@2x.png", optimize=True)
print("ok")
