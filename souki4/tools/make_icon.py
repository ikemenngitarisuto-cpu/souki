# -*- coding: utf-8 -*-
"""アイコンを描く（gamen/souki4.ico と、試す版の gamen/tameshi.ico）。重なった束の、いちばん上が光っている絵。

  python tools/make_icon.py
"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

OUT = Path(__file__).resolve().parents[1] / "gamen"
S = 1024


def card(im, x, y, fill, edge):
    ImageDraw.Draw(im).rounded_rectangle((x, y, x + 400, y + 540), 56, fill=fill, outline=edge, width=10)


def draw(trial: bool) -> Image.Image:
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(im).rounded_rectangle((8, 8, S - 9, S - 9), 220, fill="#0d141c", outline="#2b3c4d", width=14)
    card(im, 452, 330, "#2c4257", "#0d141c")
    card(im, 366, 258, "#48637d", "#0d141c")
    glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(glow).rounded_rectangle((240, 146, 720, 766), 90, fill="#46c9b4b0")
    im.alpha_composite(glow.filter(ImageFilter.GaussianBlur(46)))
    card(im, 280, 186, "#5fdcc7", "#0d141c")
    d = ImageDraw.Draw(im)
    d.ellipse((400, 300, 560, 460), fill="#0f4f47")
    d.pieslice((340, 490, 620, 900), 180, 360, fill="#0f4f47")
    if trial:                                        # 試す版は、橙の枠で見分ける
        d.rounded_rectangle((20, 20, S - 21, S - 21), 210, outline="#e9a23b", width=84)
    return im.resize((256, 256), Image.Resampling.LANCZOS)


if __name__ == "__main__":
    for name, trial in (("souki4.ico", False), ("tameshi.ico", True)):
        draw(trial).save(OUT / name, sizes=[(n, n) for n in (16, 20, 24, 32, 48, 64, 128, 256)])
        print(name, (OUT / name).stat().st_size)
