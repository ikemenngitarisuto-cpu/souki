# -*- coding: utf-8 -*-
"""試す版（受け入れ前の版を、見本の台帳で開くもの）を作る。

  python souki4/tools/make_mihon.py 置き場 [--port 8769] [--moyou]

置き場に、配るファイルと、作り物の「いまの想起」「ComfyUI の出力」「夜鍋工房」（見本/）を作り、引っ越しと見回りまで済ませておく。
絵は Edge で描いた作り物の人物（--moyou なら模様だけ）。本物の台帳・絵・設定は、読みも書きもしない。
置き場は、無いか、空か、前に作った試す版だけ（ほかの物が入っていたら止まる）。
"""
import argparse
import json
import random
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "tools"), str(ROOT)]
from PIL import Image  # noqa: E402

import tukurimono as T  # noqa: E402
from kubaru import FILES  # noqa: E402
from souki import VERSION  # noqa: E402
from souki.basho import write_json  # noqa: E402
from souki.mado import find_edge  # noqa: E402

MARK, DAY = "試す版.json", 86400
KIDS = {"シロ": dict(hair="#c9d3e6", style="long", eye="#4b86d8", w="silver hair, blue eyes, long hair"),
        "ヒナ": dict(hair="#f09ab5", style="twin", eye="#3fae7a", w="pink hair, green eyes, twintails"),
        "ナナ": dict(hair="#2f2a3d", style="bob", eye="#c8474f", w="black hair, red eyes, bob cut"),
        "ミオ": dict(hair="#9a6238", style="pony", eye="#c98b2b", w="brown hair, orange eyes, ponytail"),
        "ソラ": dict(hair="#ecca72", style="short", eye="#2f9fb0", w="blonde hair, aqua eyes, short hair")}
WEAR = {"seifuku": ("school uniform", "#31507e"), "kimono": ("kimono", "#a8425a"), "coat": ("coat", "#8a7358"), "dress": ("white dress", "#e6e0d2")}
SCENE = {"umi": "ocean, beach", "yuuyake": "sunset", "machi": "city", "heya": "indoors", "mori": "forest", "yoru": "night, stars"}
MOOD = ("looking at viewer", "head tilt", "smile", "closed eyes")
TATE, YOKO = (480, 640), (640, 480)
KAO = {TATE: (0.27, 0.2, 0.73, 0.56), YOKO: (0.27, 0.13, 0.73, 0.78)}      # 見本の人物の、頭の枠


def prepare(dest: Path) -> None:
    if dest.exists() and any(dest.iterdir()):
        if not (dest / MARK).exists():
            sys.exit(f"止めます: 置き場に、試す版ではない物が入っています: {dest}")
        shutil.rmtree(dest)
    for f in FILES:
        (dest / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / f, dest / f)


def plan(rnd) -> list:
    """作る束。[{who, look, wear, scene, mood, t, n, yo, size, sure}]"""
    now, out, names = time.time(), [], list(KIDS)
    night = now - now % 60 - (time.localtime(now).tm_hour + 24 - 22) % 24 * 3600 - 3600 * (24 if time.localtime(now).tm_hour >= 22 else 0)      # きのうの夜の 22 時ごろ

    def roll(t, n, yo=False, k=0):
        who = rnd.choice(names if k % 3 else names[:3])
        out.append(dict(who=who, wear=rnd.choice(list(WEAR)), scene=rnd.choice(list(SCENE)), mood=rnd.randrange(4), t=t, n=n, yo=yo,
                        size=YOKO if not yo and rnd.random() < .2 else TATE, sure=rnd.choice(("人", "人", "人", "顔", "")) if k > 5 else rnd.choice(("顔", ""))))
    for k in range(9):
        roll(night + k * 2400, rnd.randint(5, 11), True, 9 + k)
    ago = 0.9
    for k in range(46):
        roll(now - ago * DAY - rnd.random() * 9000, rnd.choice((1, 3, 5, 6, 8, 9, 14)), False, k)
        ago += 0.12 if k < 8 else rnd.choice((0.2, 0.6, 1.3, 7.5))
    return out


def draw(jobs: list, size: tuple, tmp: Path) -> list:
    """人物の絵を、Edge に何十枚かまとめて描かせて切り分ける。Edge が無ければ模様にする。"""
    edge, (w, h), cols, rows = find_edge(), size, 8, 5
    if not edge or not jobs:
        return [T.moyou(k, size) for k in range(len(jobs))]
    js, sheets = (ROOT / "tools" / "mihon_chara.js").read_text(encoding="utf-8"), [jobs[i:i + cols * rows] for i in range(0, len(jobs), cols * rows)]
    wide = f"svg{{width:100%;height:auto;display:block;margin-top:-{16 if w > h else 0}%}}"

    def one(k):
        page, png = tmp / f"{w}_{k}.html", tmp / f"{w}_{k}.png"
        page.write_text(f"<!doctype html><meta charset=utf-8><style>body{{margin:0;display:grid;grid-template-columns:repeat({cols},{w}px);grid-auto-rows:{h}px}}"
                        f"div{{overflow:hidden}}{wide}</style><body><script>{js}\nfor(const o of {json.dumps(sheets[k])}){{const d=document.createElement('div');"
                        "d.innerHTML=charaSvg(o);document.body.append(d)}</script>", encoding="utf-8")
        subprocess.run([str(edge), "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run", f"--user-data-dir={tmp / f'edge{w}_{k}'}",
                        "--force-device-scale-factor=1", f"--window-size={cols * w},{rows * h}", f"--screenshot={png}", page.as_uri()],
                       check=True, timeout=120, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with Image.open(png) as im:
            im = im.convert("RGB")
            return [im.crop((i % cols * w, i // cols * h, i % cols * w + w, i // cols * h + h)) for i in range(len(sheets[k]))]
    with ThreadPoolExecutor(3) as pool:
        return [im for part in pool.map(one, range(len(sheets))) for im in part]


def world(moto: Path, moyou: bool) -> int:
    """見本の世界を作る。古い絵は、いまの想起にも登録しておく（子の印つき）。"""
    rnd, w = random.Random(20261223), T.Sekai(moto)
    kid, rolls, shots = {n: w.kid(n) for n in KIDS}, plan(rnd), []
    for r in rolls:
        for i in range(r["n"]):
            k = KIDS[r["who"]]
            look = dict(hair=k["hair"], style=k["style"], eye=k["eye"], cloth=WEAR[r["wear"]][1], wear=r["wear"], scene=r["scene"],
                        pose=(r["mood"] + (i % 4 == 3)) % 4, seed=rnd.randrange(9999))
            shots.append((r, i, look))
    with tempfile.TemporaryDirectory(prefix="souki_mihon_", ignore_cleanup_errors=True) as tmp:
        pics = {}
        for size in (TATE, YOKO):
            mine = [k for k, s in enumerate(shots) if s[0]["size"] == size]
            done = [T.moyou(k, size) for k in mine] if moyou else draw([shots[k][2] for k in mine], size, Path(tmp))
            pics.update(zip(mine, done))
    for k, (r, i, _) in enumerate(shots):
        text = f"1girl, solo, {KIDS[r['who']]['w']}, {WEAR[r['wear']][0]}, {SCENE[r['scene']]}, {MOOD[r['mood']]}, masterpiece"
        t, day = r["t"] + i * 45, time.strftime("%Y-%m-%d", time.localtime(r["t"]))
        if r["yo"]:
            ok = i % 4 != 3
            w.yonabe(text, t, ok, rnd.choice(("◎", "○", "○", "△", "×")) if ok else "", day, im=pics[k])
            continue
        p = w.comfy(text, t, day, im=pics[k])
        if time.time() - t < 2 * DAY:                # 新しい絵は、いまの想起がまだ知らない（新しい想起が自分で見つける）
            continue
        h = w.register(p)
        w.head(h, kid[r["who"]] if r["sure"] else None, "confirmed" if r["sure"] == "人" else "review", KAO[r["size"]])
    w.close()
    return len(shots)


def main() -> None:
    ap = argparse.ArgumentParser(description="試す版（見本の台帳つき）を作る")
    ap.add_argument("dest", type=Path)
    ap.add_argument("--port", type=int, default=8769)
    ap.add_argument("--moyou", action="store_true", help="人物を描かずに、模様だけにする（試験用。速い）")
    a = ap.parse_args()
    dest = a.dest.resolve()
    prepare(dest)
    moto = dest / "見本"
    n = world(moto, a.moyou)
    cfg = {"port": a.port, "mukashi": str(moto / "mukashi"), "yonabe": str(moto / "yonabe"), "oku": [str(moto / "output")]}
    write_json(dest / "config.json", cfg)
    write_json(dest / MARK, {"版": VERSION})         # 目印。ここから先は、見本の外に触れない
    r = subprocess.run([sys.executable, "-B", "main.py", "mimawari"], cwd=dest, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode:
        sys.exit("見本の台帳を作れませんでした:\n" + (r.stdout + r.stderr)[-2000:])
    shutil.copytree(dest / "data", moto / "data", ignore=shutil.ignore_patterns("*.log"))
    shutil.copyfile(dest / "config.json", moto / "config.json")
    print(f"試す版 {VERSION} を作りました: {dest}（見本の絵 {n} 枚）")


if __name__ == "__main__":
    main()
