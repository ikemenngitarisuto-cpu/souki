# -*- coding: utf-8 -*-
"""判定の試験用の、作り物の台帳（合成データ）。

CCIP の特徴の代わりに、キャラごとの中心のまわりにばらつかせた小さなベクトルを置く。
差は 1 - cos（CCIP の差のモデルと同じ「余弦の一次式」の形）。

  A … 主要キャラ。見た確定（見本）と、まとめて確定がある
  Z … 名前のない、A のそっくりさん（A の公開値の線の内側に来るほど近い）
  B … 別のキャラ
  O … その他大勢（ばらばら）

「まとめて確定」の A には Z が 2 割まざっている（仕様 0.1 の A）。
"""
import json
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import vision as V  # noqa: E402
import chara as C  # noqa: E402
import souki as S  # noqa: E402

DIM = 48


def unit(v):
    return v / np.linalg.norm(v, axis=-1, keepdims=True)


class World:
    def __init__(self, tmp: Path, seed: int = 0, color: bool = False):
        self.tmp = tmp
        self.rng = np.random.default_rng(seed)
        self.color = color             # 頭のまわりの色（color-v1）も入れる
        self.colors = {}
        data = tmp / "data"
        data.mkdir(parents=True, exist_ok=True)
        # chara.py・souki.py の置き場所を一時フォルダへ
        for mod in (C,):
            mod.DATA_DIR = data
            mod.DB_PATH = data / "souki.db"
            mod.HEAD_DIR = data / "heads"
            mod.CONFIG_PATH = tmp / "config.json"
        S.DATA_DIR = data
        S.DB_PATH = data / "souki.db"
        (tmp / "config.json").write_text(json.dumps({"chara": {}}), encoding="utf-8")
        S.connect().close()
        self.con = C.connect()
        self.eng = C.Engine()
        self.eng.metric = V.Metric("cos_linear", {"a": 1.0, "b": -1.0})
        self.eng.base = {"auto": 0.15, "review": 0.20}
        self.eng.ready = lambda: True
        self.n_img = 0
        self.centers = {}

    def settings(self, **kw):
        cfg = json.loads((self.tmp / "config.json").read_text(encoding="utf-8"))
        cfg.setdefault("chara", {}).update(kw)
        (self.tmp / "config.json").write_text(json.dumps(cfg), encoding="utf-8")

    def center(self, name, near=None, dist=0.0):
        if near is None:
            c = unit(self.rng.normal(size=DIM))
        else:
            # near の中心から、差（1 - cos）がおよそ dist の所
            base = self.centers[near]
            u = unit(self.rng.normal(size=DIM) - base * (self.rng.normal(size=DIM) @ base))
            th = np.arccos(1 - dist)
            c = unit(np.cos(th) * base + np.sin(th) * u)
        self.centers[name] = c
        return c

    def face(self, who: str, spread: float = 0.035, order_key: str | None = None, solo: bool = True,
             image_id: int | None = None, idx: int = 0, x1: float = 0.1, w: float = 0.3, traits=None,
             mtime=None) -> int:
        """顔を 1 つ足す（絵も 1 枚。image_id を渡すと同じ絵の 2 人目）。戻り値は顔の番号。"""
        cur = self.con.cursor()
        if image_id is None:
            self.n_img += 1
            cur.execute("INSERT INTO images(path, filename, rel_path, folder, mtime, size, has_api, order_key) "
                        "VALUES(?,?,?,?,?,?,1,?)",
                        (f"/x/{self.n_img}.png", f"{self.n_img}.png", f"{self.n_img}.png", "",
                         mtime or 1.7e9 + self.n_img, 1000, order_key))
            image_id = cur.lastrowid
            cur.execute("INSERT INTO c_analysis(image_id, mtime, size, n_heads, status, words) VALUES(?,?,?,?,?,?)",
                        (image_id, 1.7e9, 1000, 1, "ok", json.dumps({"multi": not solo})))
        if who in self.centers:
            v = unit(self.centers[who] + self.rng.normal(size=DIM) * spread)
        else:
            v = unit(self.rng.normal(size=DIM))
        cur.execute("INSERT INTO c_instances(image_id, idx, x1, y1, x2, y2, score, solo, created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?)", (image_id, idx, x1, 0.1, x1 + w, 0.1 + w, 0.9,
                                                  1 if solo else 0, time.time()))
        iid = cur.lastrowid
        cur.execute("INSERT INTO c_features(instance_id, model, variant, vec) VALUES(?,?,?,?)",
                    (iid, V.MODELS["ccip"]["dir"], "crop", C.vec_to_blob(v)))
        if self.color:
            base = self.colors.setdefault(who, self.rng.dirichlet(np.ones(V.COLOR_DIM)))
            h = np.abs(base + self.rng.normal(size=V.COLOR_DIM) * 0.01)
            cur.execute("INSERT INTO c_features(instance_id, model, variant, vec) VALUES(?,?,?,?)",
                        (iid, V.COLOR_MODEL, "color", C.vec_to_blob(np.sqrt(h / h.sum()))))
        if traits is not None:
            cur.execute("INSERT INTO c_traits(instance_id, model, data, at) VALUES(?,?,?,?)",
                        (iid, C.TR.MODEL_TAG, json.dumps(traits), time.time()))
        self.last_image = image_id
        return iid

    def char(self, name: str, star: bool = False, audit=None) -> int:
        cur = self.con.execute("INSERT INTO c_characters(name, created_at, star, audit) VALUES(?,?,?,?)",
                               (name, time.time(), 1 if star else 0, audit))
        return cur.lastrowid

    def confirm(self, ids, cid, how="seen"):
        self.con.executemany("INSERT OR REPLACE INTO c_assign(instance_id, character_id, state, source, "
                             "updated_at, how) VALUES(?,?,?,?,?,?)",
                             [(i, cid, "confirmed", "user", time.time(), how) for i in ids])

    def reject(self, ids, cid):
        self.con.executemany("INSERT OR IGNORE INTO c_reject(instance_id, character_id, created_at) VALUES(?,?,?)",
                             [(i, cid, time.time()) for i in ids])

    def commit(self):
        self.con.commit()
        self.eng.invalidate()

    def classify(self):
        self.commit()
        return C.classify_all(self.con, self.eng)

    def assigned(self, ids):
        out = {}
        for ch in C._chunks(list(ids)):
            for iid, cid, st, rs in self.con.execute(
                    f"SELECT instance_id, character_id, state, reason FROM c_assign "
                    f"WHERE instance_id IN ({C._qm(len(ch))})", ch):
                out[iid] = (cid, st, rs)
        return out


def lookalike_world(tmp: Path, seed: int = 0, n_unl: int = 400) -> dict:
    """A（★）と、名前のない A のそっくりさん Z。まとめて確定の A に Z が 2 割まざっている。"""
    w = World(tmp, seed)
    w.center("A")
    w.center("Z", near="A", dist=0.10)        # 公開値の自動の線（0.15）の内側
    w.center("B")
    A = w.char("A", star=True, audit="done")
    B = w.char("B", audit="done")
    ids = {"A_seen": [], "A_bulk_good": [], "A_bulk_z": [], "B_seen": [], "A_un": [], "Z_un": [], "B_un": [],
           "O_un": [], "Z_rej": []}
    for k in range(120):
        ids["A_seen"].append(w.face("A", order_key=f"a{k // 4}"))
    for k in range(240):
        ids["A_bulk_good"].append(w.face("A", order_key=f"ab{k // 6}"))
    for k in range(60):
        ids["A_bulk_z"].append(w.face("Z", order_key=f"zb{k // 6}"))
    for k in range(120):
        ids["B_seen"].append(w.face("B", order_key=f"b{k // 4}"))
    for k in range(40):
        ids["Z_rej"].append(w.face("Z", order_key=f"zr{k // 4}"))
    for k in range(n_unl):
        ids["A_un"].append(w.face("A", order_key=f"au{k // 5}"))
        ids["Z_un"].append(w.face("Z", order_key=f"zu{k // 5}"))
    for k in range(n_unl // 2):
        ids["B_un"].append(w.face("B", order_key=f"bu{k // 5}"))
        ids["O_un"].append(w.face("O"))
    w.confirm(ids["A_seen"], A, "seen")
    w.confirm(ids["A_bulk_good"] + ids["A_bulk_z"], A, "bulk")
    w.confirm(ids["B_seen"], B, "seen")
    w.reject(ids["Z_rej"], A)
    w.commit()
    return {"w": w, "A": A, "B": B, "ids": ids}


def rates(w: World, ids: dict, cid: int, key: str, state: str = "auto") -> float:
    got = w.assigned(ids[key])
    n = sum(1 for i in ids[key] if got.get(i, (None, None))[:2] == (cid, state))
    return n / max(len(ids[key]), 1)


if __name__ == "__main__":
    tmp = Path(tempfile.mkdtemp(prefix="synth_"))
    d = lookalike_world(tmp)
    w, A = d["w"], d["A"]
    for mode in ("v2", "v3"):
        w.settings(judge=mode, use_crowd=(mode == "v3"))
        t0 = time.time()
        st = w.classify()
        print(mode, round(time.time() - t0, 2), {k: st.get(k) for k in ("auto", "review", "elapsed")})
        print("  A_un auto", rates(w, d["ids"], A, "A_un"), " Z_un auto→A", rates(w, d["ids"], A, "Z_un"),
              " B_un auto→B", rates(w, d["ids"], d["B"], "B_un"))
