"""生成应用图标（纯 Pillow，无外部素材）。

    python tools/make_icon.py

产出:
    resources/app.ico   多尺寸图标（16/24/32/48/64/128/256）
    resources/app.png   256x256 预览图
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "resources"
S = 1024
BLUE_TOP = (0x2B, 0x6E, 0xF6)
BLUE_BOTTOM = (0x4F, 0x9A, 0xFF)
WHITE = (255, 255, 255, 255)


def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def vertical_gradient(size: int, top, bottom) -> Image.Image:
    img = Image.new("RGB", (size, size))
    d = ImageDraw.Draw(img)
    for y in range(size):
        d.line([(0, y), (size, y)], fill=lerp(top, bottom, y / max(1, size - 1)))
    return img


def rounded_mask(size: int, radius: int) -> Image.Image:
    m = Image.new("L", (size, size), 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
    return m


def build() -> Image.Image:
    canvas = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    # 蓝色渐变圆角底
    bg = vertical_gradient(S, BLUE_TOP, BLUE_BOTTOM).convert("RGBA")
    mask = rounded_mask(S, int(S * 0.22))
    canvas.paste(bg, (0, 0), mask)

    # 顶部柔和高光
    gloss = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gd = ImageDraw.Draw(gloss)
    gd.ellipse([-int(S * 0.25), -int(S * 0.55), int(S * 1.25), int(S * 0.42)], fill=(255, 255, 255, 36))
    gloss.putalpha(Image.composite(gloss.getchannel("A"), Image.new("L", (S, S), 0), mask))
    canvas = Image.alpha_composite(canvas, gloss)

    # 闪电（加速）主体
    bolt = [
        (0.60, 0.13), (0.26, 0.56), (0.47, 0.56), (0.38, 0.87),
        (0.76, 0.42), (0.54, 0.42), (0.68, 0.13),
    ]
    pts = [(x * S, y * S) for x, y in bolt]

    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    off = int(S * 0.025)
    sd.polygon([(x, y + off) for x, y in pts], fill=(0, 30, 90, 90))
    shadow = shadow.filter(ImageFilter.GaussianBlur(int(S * 0.03)))
    shadow.putalpha(Image.composite(shadow.getchannel("A"), Image.new("L", (S, S), 0), mask))
    canvas = Image.alpha_composite(canvas, shadow)

    fg = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    fd = ImageDraw.Draw(fg)
    fd.polygon(pts, fill=WHITE)
    canvas = Image.alpha_composite(canvas, fg)

    return canvas


def main() -> int:
    RES.mkdir(parents=True, exist_ok=True)
    img = build()
    img.resize((256, 256), Image.LANCZOS).save(RES / "app.png")
    sizes = [256, 128, 64, 48, 32, 24, 16]
    img.save(RES / "app.ico", format="ICO", sizes=[(s, s) for s in sizes])
    print("icon written:", RES / "app.ico")
    return 0


if __name__ == "__main__":
    sys.exit(main())
