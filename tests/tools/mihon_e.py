#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""見本の絵（幾何学模様）を描く小さな部品。人物や文字は描かない。

  python tests/tools/mihon_e.py 出力.png        （12 枚を並べた見本帳を書き出す）
"""
from __future__ import annotations

import math
import random
import sys
from pathlib import Path

from PIL import Image, ImageDraw

__all__ = ["draw"]

# 感じのよい 5 色の組を 8 つ（先頭が地色、残りが模様の色）
_PALETTES = (
    ("#f4f1ea", "#1d3557", "#457b9d", "#a8dadc", "#e63946"),  # 藍と生成り
    ("#fdf0d5", "#3c1642", "#e76f51", "#f4a261", "#d62828"),  # 夕焼け
    ("#eff6ee", "#1b4332", "#40916c", "#95d5b2", "#d9a05b"),  # 森と苔
    ("#16213e", "#0f3460", "#e94560", "#f3c623", "#70d6ff"),  # 夜空と金
    ("#fff0f3", "#2b2d42", "#ff758f", "#c77dff", "#80ed99"),  # 桜と墨
    ("#f8f9fa", "#005f73", "#0a9396", "#ee9b00", "#ca6702"),  # 地中海
    ("#f5ebe0", "#3d2c2e", "#b07d62", "#e09f3e", "#52b788"),  # 珈琲と紅茶
    ("#f3eff5", "#3a0ca3", "#7209b7", "#4cc9f0", "#f72585"),  # 菫と檸檬
)


def _draw_circles(dr: ImageDraw.ImageDraw, w: int, h: int, fg: list[str], rnd: random.Random) -> None:
    """重なる円。"""
    m = max(min(w, h), 1)
    lw = max(2, m // 45)
    for i in range(rnd.randint(9, 14)):
        cx = rnd.uniform(-0.05 * w, 1.05 * w)
        cy = rnd.uniform(-0.05 * h, 1.05 * h)
        r = rnd.uniform(0.11 * m, 0.42 * m)
        c = fg[i % len(fg)]
        if i % 3 == 2:
            dr.ellipse((cx - r, cy - r, cx + r, cy + r), outline=c, width=lw)
        else:
            dr.ellipse((cx - r, cy - r, cx + r, cy + r), fill=c)
            if r > 0.24 * m and rnd.random() < 0.55:
                r2 = r * rnd.uniform(0.35, 0.62)
                dr.ellipse((cx - r2, cy - r2, cx + r2, cy + r2), fill=fg[(i + 1) % len(fg)])


def _draw_waves(dr: ImageDraw.ImageDraw, w: int, h: int, fg: list[str], rnd: random.Random) -> None:
    """重なる波の帯。"""
    m = max(min(w, h), 1)
    n = rnd.randint(5, 8)
    amp = rnd.uniform(0.05, 0.11) * h
    freq = rnd.uniform(1.0, 2.5)
    tilt = rnd.uniform(-0.08, 0.08) * h
    steps = 48
    lw = max(1, m // 90)
    for i in range(n):
        y0 = h * (i + 0.5) / (n + 0.5)
        ph = rnd.uniform(0.0, math.tau)
        pts = [(s / steps * w, y0 + tilt * (s / steps - 0.5) + amp * math.sin(math.tau * freq * (s / steps) + ph))
               for s in range(steps + 1)]
        dr.polygon(pts + [(w, h), (0, h)], fill=fg[i % len(fg)])
        dr.line(pts, fill=fg[(i + 1) % len(fg)], width=lw)


def _draw_checkers(dr: ImageDraw.ImageDraw, w: int, h: int, fg: list[str], rnd: random.Random) -> None:
    """市松模様。"""
    m = max(min(w, h), 1)
    step = max(m / rnd.randint(4, 7), 4.0)
    cols = int(math.ceil(w / step)) + 1
    rows = int(math.ceil(h / step)) + 1
    style = rnd.randrange(3)
    for r in range(rows):
        y0, y1 = r * step, (r + 1) * step
        for c in range(cols):
            x0, x1 = c * step, (c + 1) * step
            if (r + c) % 2 == 0:
                dr.rectangle((x0, y0, x1, y1), fill=fg[(r + c // 2) % len(fg)])
                if style == 1:
                    d = step * 0.26
                    dr.rectangle((x0 + d, y0 + d, x1 - d, y1 - d), fill=fg[(r + c + 1) % len(fg)])
                elif style == 2:
                    dr.polygon([(x0, y0), (x1, y0), (x0, y1)], fill=fg[(r + 2) % len(fg)])
            elif style == 0 and r % 2 == 0:
                d = step * 0.32
                dr.ellipse((x0 + d, y0 + d, x1 - d, y1 - d), fill=fg[(c + 1) % len(fg)])


def _draw_rays(dr: ImageDraw.ImageDraw, w: int, h: int, fg: list[str], rnd: random.Random) -> None:
    """放射模様。"""
    m = max(min(w, h), 1)
    cx = rnd.uniform(0.25 * w, 0.75 * w)
    cy = rnd.uniform(0.25 * h, 0.75 * h)
    n = rnd.choice((12, 16, 20, 24))
    rad = math.hypot(w, h) * 1.2
    a0 = rnd.uniform(0.0, math.tau)
    da = math.tau / n
    for i in range(0, n, 2):
        t1, t2 = a0 + i * da, a0 + (i + 1) * da
        poly = [(cx, cy), (cx + rad * math.cos(t1), cy + rad * math.sin(t1)),
                (cx + rad * math.cos(t2), cy + rad * math.sin(t2))]
        dr.polygon(poly, fill=fg[(i // 2) % len(fg)])
    for k, frac in enumerate((0.22, 0.13, 0.06)):
        r = m * frac
        dr.ellipse((cx - r, cy - r, cx + r, cy + r), fill=fg[(k + 1) % len(fg)])


def _draw_diamonds(dr: ImageDraw.ImageDraw, w: int, h: int, fg: list[str], rnd: random.Random) -> None:
    """ひし形の並び。"""
    m = max(min(w, h), 1)
    dx = max(m / rnd.randint(3, 6), 6.0)
    dy = dx * rnd.uniform(1.15, 1.55)
    rx = dx * rnd.uniform(0.42, 0.5)
    ry = dy * rnd.uniform(0.42, 0.5)
    cols = int(math.ceil(w / dx)) + 2
    rows = int(math.ceil(h / (dy * 0.5))) + 2
    for r in range(-1, rows):
        cy = r * (dy * 0.5)
        shift = (dx * 0.5) if (r % 2) else 0.0
        for c in range(-1, cols):
            cx = c * dx + shift
            col = fg[(r + c) % len(fg)]
            dr.polygon([(cx, cy - ry), (cx + rx, cy), (cx, cy + ry), (cx - rx, cy)], fill=col)
            if (r + c) % 2 == 0:
                irx, iry = rx * 0.45, ry * 0.45
                dr.polygon([(cx, cy - iry), (cx + irx, cy), (cx, cy + iry), (cx - irx, cy)],
                           fill=fg[(r + c + 2) % len(fg)])


def _draw_dots(dr: ImageDraw.ImageDraw, w: int, h: int, fg: list[str], rnd: random.Random) -> None:
    """水玉模様。"""
    m = max(min(w, h), 1)
    step = max(m / rnd.randint(4, 7), 6.0)
    r0 = step * rnd.uniform(0.24, 0.36)
    dy = step * 0.866
    lw = max(1, int(step * 0.06))
    cols = int(math.ceil(w / step)) + 2
    rows = int(math.ceil(h / dy)) + 2
    ring_mode = rnd.random() < 0.45
    for row in range(-1, rows):
        cy = row * dy
        shift = (step * 0.5) if (row % 2) else 0.0
        for col in range(-1, cols):
            cx = col * step + shift
            r = r0 * (1.0 if (row + col) % 2 == 0 else 0.65)
            dr.ellipse((cx - r, cy - r, cx + r, cy + r), fill=fg[(row + col) % len(fg)])
            if ring_mode and (row + col) % 3 == 0:
                rr = r * 1.25
                dr.ellipse((cx - rr, cy - rr, cx + rr, cy + rr),
                           outline=fg[(row + col + 1) % len(fg)], width=lw)


_PATTERNS = (_draw_circles, _draw_waves, _draw_checkers, _draw_rays, _draw_diamonds, _draw_dots)


def draw(seed: int, size: tuple[int, int]) -> Image.Image:
    """seed と大きさ (幅, 高さ) から、幾何学模様の RGB 画像を 1 枚描いて返す。"""
    seed = int(seed)
    w, h = int(size[0]), int(size[1])
    if w <= 0 or h <= 0:
        raise ValueError(f"size は正の (幅, 高さ) を指定してください: {size!r}")
    rnd = random.Random(seed)
    pal = list(_PALETTES[seed % len(_PALETTES)])
    bg, fg = pal[0], pal[1:]
    rnd.shuffle(fg)
    if rnd.random() < 0.25:
        bg, fg[0] = fg[0], bg
    im = Image.new("RGB", (w, h), bg)
    dr = ImageDraw.Draw(im)
    _PATTERNS[seed % len(_PATTERNS)](dr, w, h, fg, rnd)
    return im


def _sheet(out_path: Path, count: int = 12, cols: int = 4, tile: tuple[int, int] = (208, 304), gap: int = 16) -> None:
    """見本の絵を並べて 1 枚の見本帳 PNG を書き出す。"""
    rows = (count + cols - 1) // cols
    tw, th = tile
    sheet = Image.new("RGB", (cols * tw + (cols + 1) * gap, rows * th + (rows + 1) * gap), "#e9ecef")
    for i in range(count):
        r, c = divmod(i, cols)
        sheet.paste(draw(i, tile), (gap + c * (tw + gap), gap + r * (th + gap)))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path)


def _main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("使い方: python tests/tools/mihon_e.py 出力.png", file=sys.stderr)
        return 1
    _sheet(Path(argv[1]))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
