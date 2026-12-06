"""Generates assets/app.ico (Windows 11 style: gradient squircle + white glyph). Needs: pip install pillow"""
import math
import os
from PIL import Image, ImageChops, ImageDraw, ImageFilter

S = 1024
HERE = os.path.dirname(os.path.abspath(__file__))
GREEN, MID, ORANGE = (40, 200, 120), (245, 210, 75), (255, 120, 55)


def squircle(size, n=5.0):
    pts = []
    for i in range(720):
        a = 2 * math.pi * i / 720
        c, s = math.cos(a), math.sin(a)
        x = math.copysign(abs(c) ** (2 / n), c)
        y = math.copysign(abs(s) ** (2 / n), s)
        pts.append((size / 2 + x * size * 0.46, size / 2 + y * size * 0.46))
    m = Image.new("L", (size, size), 0)
    ImageDraw.Draw(m).polygon(pts, fill=255)
    return m


def gradient(size, c1, c2):
    g = Image.new("RGB", (256, 256))
    px = g.load()
    for y in range(256):
        for x in range(256):
            t = (x + y) / 510
            a, b, u = (c1, MID, t * 2) if t < 0.5 else (MID, c2, t * 2 - 1)  # 3 stops: no muddy middle
            px[x, y] = tuple(int(a[i] + (b[i] - a[i]) * u) for i in range(3))
    return g.resize((size, size), Image.BICUBIC)


def leaf(a, b, w):
    """Pointed oval from a to b, w = max width."""
    (ax, ay), (bx, by) = a, b
    dx, dy = bx - ax, by - ay
    ln = math.hypot(dx, dy)
    nx, ny = -dy / ln, dx / ln
    left, right = [], []
    for i in range(41):
        t = i / 40
        k = math.sin(math.pi * t) ** 0.8 * w / 2
        left.append((ax + dx * t + nx * k, ay + dy * t + ny * k))
        right.append((ax + dx * t - nx * k, ay + dy * t - ny * k))
    return left + right[::-1]


def bolt(cx, cy, k):
    base = [(36, 8), (16, 36), (30, 36), (26, 58), (48, 26), (34, 26)]
    return [(cx + (x - 32) * k, cy + (y - 33) * k) for x, y in base]


def render(c1, c2, glyphs, size=S):
    mask = squircle(size)
    img = gradient(size, c1, c2).convert("RGBA")
    # soft top highlight
    hl = Image.new("RGBA", (size, size), (255, 255, 255, 0))
    ImageDraw.Draw(hl).ellipse((-size * 0.2, -size * 0.75, size * 1.2, size * 0.45), fill=(255, 255, 255, 46))
    img = Image.alpha_composite(img, hl)
    # glyph with soft shadow
    g = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(g)
    for poly in glyphs:
        d.polygon(poly, fill=255)
    shadow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    shadow.putalpha(g.filter(ImageFilter.GaussianBlur(size * 0.02)).point(lambda v: int(v * 0.28)))
    shadow = ImageChops.offset(shadow, 0, int(size * 0.014))
    img = Image.alpha_composite(img, shadow)
    white = Image.new("RGBA", (size, size), (255, 255, 255, 255))
    white.putalpha(g)
    img = Image.alpha_composite(img, white)
    img.putalpha(ImageChops.multiply(img.getchannel("A"), mask))
    return img


def app_icon():
    k = S / 64
    glyphs = [leaf((S * 0.20, S * 0.80), (S * 0.50, S * 0.22), S * 0.30), bolt(S * 0.64, S * 0.52, k * 0.82)]
    return render(GREEN, ORANGE, glyphs)


if __name__ == "__main__":
    icon = app_icon()
    icon.save(os.path.join(HERE, "app.ico"), sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    icon.resize((256, 256), Image.LANCZOS).save(os.environ.get("PREVIEW", os.path.join(HERE, "preview.png")))
    print("ok")
