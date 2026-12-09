"""Рисует иконку приложения и сохраняет assets/icon.png, icon.ico (Windows), icon.icns (macOS).

    python packaging/make_icons.py
"""
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
S = 1024


def draw() -> Image.Image:
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    # фон: скруглённый квадрат с вертикальным градиентом (как у иконок macOS: поле ~10%)
    grad = Image.new("RGBA", (S, S))
    gd = ImageDraw.Draw(grad)
    top, bottom = (40, 98, 214), (16, 46, 120)
    for y in range(S):
        t = y / (S - 1)
        gd.line([(0, y), (S, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(top, bottom)) + (255,))
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([100, 100, S - 100, S - 100], radius=185, fill=255)
    img.paste(grad, (0, 0), mask)

    d = ImageDraw.Draw(img)
    white = (255, 255, 255, 255)
    # микрофон
    d.rounded_rectangle([402, 230, 622, 600], radius=110, fill=white)
    d.arc([322, 400, 702, 720], start=0, end=180, fill=white, width=44)
    d.rectangle([490, 718, 534, 800], fill=white)
    d.rounded_rectangle([392, 786, 632, 830], radius=22, fill=white)
    # медицинский крест
    cx, cy, a, w = 700, 300, 92, 34
    d.ellipse([cx - a - 18, cy - a - 18, cx + a + 18, cy + a + 18], fill=(229, 57, 53, 255))
    d.rounded_rectangle([cx - w, cy - a + 22, cx + w, cy + a - 22], radius=10, fill=white)
    d.rounded_rectangle([cx - a + 22, cy - w, cx + a - 22, cy + w], radius=10, fill=white)
    return img


def main() -> None:
    ASSETS.mkdir(exist_ok=True)
    img = draw()
    img.save(ASSETS / "icon.png")
    img.save(ASSETS / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    img.save(ASSETS / "icon.icns")
    print("Иконки сохранены в", ASSETS)


if __name__ == "__main__":
    main()
