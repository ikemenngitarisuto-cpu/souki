# -*- coding: utf-8 -*-
"""大きさの試験（手元で動かす）。作り物の 15万枚・17万の頭の台帳で、開く・並べる・絞る・開いた絵・めくる の速さとメモリを測る。

  python souki4/tests/ookisa.py [置き場]     約1分。置き場を渡すと、そこに残っている台帳を使い回す
決まり（仕様書15章）：開いて 3 秒、1枚を開くのは 0.2 秒、ふだん 1GB 以内
"""
import ctypes
import json
import os
import random
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import tukurimono as T
from souki import sekkei, taba
from souki.basho import write_json
from souki.chiisai import shrink
from souki.daichou import Daichou

MAI, KUMI, KO = 150_000, 6_000, 23           # 絵・配合・子の数（いまの台帳と同じくらい）
PORT = 8771


def make(app: Path) -> None:
    """台帳と小さい絵を、じかに作る（元の絵は 1 枚だけを使い回す）。"""
    rnd, t0 = random.Random(1), time.time()
    d = Daichou(app / "data" / "daichou.db")
    pic = app / "e.png"
    T.moyou(5, (904, 1200)).save(pic)
    small = shrink(pic)[0]
    base = json.dumps(T.workflow("1girl, " + "word, " * 200, 1)[0])
    whole = sekkei.pack(base, None)
    with d.write() as con:
        con.execute("INSERT INTO place VALUES(1,?,0)", (str(app / "output"),))
        con.executemany("INSERT INTO kid(id,name) VALUES(?,?)", [(k, f"子{k:02d}") for k in range(1, KO + 1)])
        images, heads, marks, flows, n = [], [], [], [], 0
        cuts = sorted(rnd.sample(range(1, MAI), KUMI - 1)) + [MAI]
        for r, end in enumerate(cuts, 1):
            con.execute("INSERT INTO recipe(id,sig,chumon,positive,negative,loras,refs,tehon) VALUES(?,?,?,?,?,?,?,?)",
                        (r, f"s{r}", f"c{r}", f"1girl, kumi {r}, " + "word, " * 200, "lowres", "[]", "[]", n + 1))
            kid, t = rnd.randint(1, KO), T.T0 + r * 4000
            while n < end:
                n += 1
                t += 40
                images.append((n, 1, f"{r}/{n}.png", r, t, 1000, *((904, 1200) if n % 3 else (1200, 904)), str(n)))
                flows.append((n, whole))
                for k in range(2 if n % 6 == 0 else 1):
                    heads.append((n * 2 + k, n, k, .3, .1, .6, .4, .9, int(k == 0)))
                    if n % 4:
                        marks.append((n * 2 + k, kid, 1, 0))
        con.executemany("INSERT INTO image(id,place,rel,recipe,t,size,w,h,seed) VALUES(?,?,?,?,?,?,?,?,?)", images)
        con.executemany("INSERT INTO flow(image,api) VALUES(?,?)", flows)
        con.executemany("INSERT INTO head(id,image,idx,x1,y1,x2,y2,score,solo) VALUES(?,?,?,?,?,?,?,?,?)", heads)
        con.executemany("INSERT INTO mark(head,kid,yes,mine) VALUES(?,?,?,?)", marks)
        t1 = time.time()
        rolls = taba.kumu(con)
        print(f"作った: 絵 {n:,}・頭 {len(heads):,}・印 {len(marks):,}・束 {rolls:,}（{t1 - t0:.0f} 秒、束を組むのは {time.time() - t1:.1f} 秒）")
    import sqlite3
    c = sqlite3.connect(app / "data" / "chiisai.db", isolation_level=None)
    c.executescript("PRAGMA page_size=16384; PRAGMA journal_mode=WAL; CREATE TABLE t(image INTEGER PRIMARY KEY, v INTEGER NOT NULL, data BLOB NOT NULL); BEGIN")
    c.executemany("INSERT INTO t VALUES(?,?,?)", [(i, int(t), small) for i, t in d.q("SELECT i.id,i.t FROM roll r JOIN image i ON i.id=r.cover")])
    c.execute("COMMIT")
    c.close()
    d.close()


def memory(pid: int) -> int:
    """そのプログラムが使っているメモリ（MB）。"""
    class Pmc(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_uint32), ("faults", ctypes.c_uint32)] + [(k, ctypes.c_size_t) for k in "abcdefgh"]
    h, p = ctypes.windll.kernel32.OpenProcess(0x410, False, pid), Pmc()
    p.cb = ctypes.sizeof(p)
    ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(h), ctypes.byref(p), p.cb)
    ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(h))
    return round(p.a / 1e6), round(p.b / 1e6)        # いちばん多かったとき、いま


def measure(app: Path, port: int = PORT, me=__file__) -> dict:
    """サーバを動かし、Edge で開いて測る。{項目: (値, 上限)}"""
    from playwright.sync_api import sync_playwright
    out, t0 = {}, time.time()
    srv = subprocess.Popen([sys.executable, "-B", str(me), "--serve", str(app), str(port)],
                           env={**os.environ, "SOUKI_TAMESHI": "1", "PYTHONUTF8": "1"})
    try:
        while True:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/youu", timeout=1).read()
                break
            except OSError:
                time.sleep(0.05)
        with sync_playwright() as pw:
            b = pw.chromium.launch(channel="msedge")
            p = b.new_page(viewport={"width": 2560, "height": 1440}, device_scale_factor=1.5)
            p.goto(f"http://127.0.0.1:{port}/")
            p.wait_for_function("() => { const l = [...document.querySelectorAll('.card img')].slice(0, 16); return l.length && l.every(i => i.complete && i.naturalWidth); }")
            out["開いて、最初の画面の絵が並ぶまで（秒）"] = (time.time() - t0, 3)

            def click(sel, done, arg=None):
                return p.evaluate("""async ([sel, done, arg]) => { const t = performance.now(); document.querySelector(sel).click();
                    const ok = {cards: () => 1, big: () => document.querySelector('.frame img.ok'), info: () => document.querySelector('#more dl')}[done];
                    while (!ok()) await new Promise(r => setTimeout(r, 4)); await new Promise(r => requestAnimationFrame(() => setTimeout(r))); return (performance.now() - t) / 1000; }""",
                                  [sel, done, arg])
            out["子で絞る（秒）"] = (click(".kid:nth-child(3)", "cards"), 0.2)
            out["外す（秒）"] = (click(".kid:nth-child(1)", "cards"), 0.2)
            out["月で絞る（秒）"] = (click("[data-month]:last-child", "cards"), 0.2)
            out["古い順（秒）"] = (click("[data-v=old]", "cards"), 0.2)
            out["束を開いて、元の絵が出る（秒）"] = (click(".card:nth-child(2)", "big"), 0.2)
            out["次の絵（秒）"] = (click(".nav.f", "big"), 0.2)
            p.wait_for_selector("#more dl")
            for name in ("narabi", f"taba?id={p.get_attribute('.card.now', 'data-roll')}", "kuwashiku?id=99999"):
                t = time.time()
                n = len(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/{name}").read())
                out[f"{name.split('?')[0]}（秒、{n // 1000}KB）"] = (time.time() - t, 0.5 if name == "narabi" else 0.2)
            p.keyboard.press("Escape")
            for _ in range(30):                      # 下まで送る
                p.mouse.wheel(0, 3000)
                p.wait_for_timeout(30)
            b.close()
        most, now = memory(srv.pid)
        out["メモリ いちばん多いとき（MB）"], out["メモリ いま（MB）"] = (most, 1000), (now, 1000)
    finally:
        srv.terminate()
        srv.wait(10)
    return out


def serve(app: Path, port: int) -> None:
    from souki import server
    from souki.basho import Basho
    from souki.chiisai import Chiisai
    b, real = Basho(app), Chiisai._make
    server.path_of = lambda d, image: app / "e.png"                         # 元の絵は1枚だけ。どの絵を開いても、これを出す
    Chiisai._make = lambda self, image, v, path: real(self, image, v, str(app / "e.png"))
    b.gamen = T.ROOT / "gamen"
    srv = server.Server(None, port)
    srv.app = server.Souki(b, print)
    srv.app.ura.start()
    srv.serve_forever()


def main() -> int:
    if sys.argv[1:2] == ["--serve"]:
        return serve(Path(sys.argv[2]), int(sys.argv[3]))
    with tempfile.TemporaryDirectory(prefix="souki_ookisa_", ignore_cleanup_errors=True) as tmp:
        app = Path(sys.argv[1] if len(sys.argv) > 1 else tmp).resolve()
        if not (app / "data" / "daichou.db").exists():
            app.mkdir(parents=True, exist_ok=True)
            write_json(app / "config.json", {"port": PORT})
            make(app)
        bad = 0
        for k, (v, top) in measure(app).items():
            bad += v > top
            print(f"{'○' if v <= top else '×'} {k}: {v:.3g}（上限 {top}）")
    return bad


if __name__ == "__main__":
    sys.exit(main())
