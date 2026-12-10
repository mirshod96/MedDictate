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


BOLD_FONTS = ["segoeuib.ttf", "C:/Windows/Fonts/segoeuib.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
              "DejaVuSans-Bold.ttf", "arialbd.ttf"]
REGULAR_FONTS = ["segoeui.ttf", "C:/Windows/Fonts/segoeui.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf",
                 "DejaVuSans.ttf", "arial.ttf"]


def _font(candidates, size):
    from PIL import ImageFont
    for name in candidates:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return None


def draw_splash(icon: Image.Image):
    """Заставка установщика (показывается, пока Windows распаковывает Setup.exe)."""
    w, h = 520, 260
    img = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(img)
    for y in range(h):
        t = y / (h - 1)
        d.line([(0, y), (w, y)], fill=(int(11 + 9 * t), int(16 + 11 * t), int(34 + 24 * t)))
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    for r in range(120, 0, -4):
        a = int(70 * (1 - r / 120) ** 2)
        gd.ellipse([110 - r, 120 - r, 110 + r, 120 + r], fill=(61, 123, 255, a))
    img.paste(glow, (0, 0), glow)
    img.paste(icon.resize((120, 120), Image.LANCZOS), (50, 60), icon.resize((120, 120), Image.LANCZOS))
    big = _font(BOLD_FONTS, 34)
    small = _font(REGULAR_FONTS, 15)
    if big is None or small is None:
        return None                                   # нет шрифта с кириллицей — оставим готовую картинку
    d.text((200, 88), "MedDictate", font=big, fill=(238, 242, 255))
    d.text((202, 136), "Медицинская голосовая диктовка", font=small, fill=(154, 164, 199))
    d.rounded_rectangle([200, 175, 480, 179], radius=2, fill=(40, 50, 90))
    d.rounded_rectangle([200, 175, 320, 179], radius=2, fill=(61, 123, 255))
    return img


def main() -> None:
    ASSETS.mkdir(exist_ok=True)
    img = draw()
    img.save(ASSETS / "icon.png")
    img.save(ASSETS / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    img.save(ASSETS / "icon.icns")
    splash = draw_splash(img)
    if splash is not None:
        splash.save(ASSETS / "setup_splash.png")
    print("Иконки сохранены в", ASSETS)


if __name__ == "__main__":
    main()
