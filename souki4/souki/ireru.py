# -*- coding: utf-8 -*-
"""絵を台帳に入れる係。配合を見つけるか作り、設計図を縮めてしまう。引っ越しと取り込みの両方が、ここを通る。"""
import json
from collections import OrderedDict

from . import sekkei, yomu


class Ireru:
    """1回の仕事のあいだ使い回す（配合や置き場の番号を覚えておく）。書き込みに失敗したら、作り直して使う。"""

    def __init__(self, d):
        self.d = d
        self.places = dict(d.q("SELECT path,id FROM place"))
        self.models = dict(d.q("SELECT name,id FROM model"))
        self.recipes = {s: (i, t) for s, i, t in d.q("SELECT sig,id,tehon FROM recipe")}
        self.tehon = OrderedDict()                   # {配合: 手本の設計図}。最近使った分だけ
        self.touched = set()                         # 絵が増えた・変わった配合（あとで束を組み直す）

    def place(self, con, path: str, kind: int) -> int:
        if path not in self.places:
            self.places[path] = con.execute("INSERT INTO place(path,kind) VALUES(?,?)", (path, kind)).lastrowid
        return self.places[path]

    def model(self, con, name):
        if name and name not in self.models:
            self.models[name] = con.execute("INSERT INTO model(name) VALUES(?)", (name,)).lastrowid
        return self.models.get(name)

    def _tehon(self, con, rid: int, image: int) -> tuple:
        if rid not in self.tehon:
            row = con.execute("SELECT api,ui FROM flow WHERE image=?", (image,)).fetchone() or (None, None)
            self.tehon[rid] = tuple(sekkei.unpack(b) for b in row)
            if len(self.tehon) > 200:
                self.tehon.popitem(last=False)
        self.tehon.move_to_end(rid)
        return self.tehon[rid]

    def put(self, con, x: dict, place: int, rel: str, t: float, size: int, image: int, **more) -> int:
        """x は読んだ中身（w, h, positive, negative, loras, refs, prose, chara, model, seed, api, ui）。image は付ける番号。"""
        folder = f"{place}/{rel.rpartition('/')[0]}"
        refs = [(r["slot"], r["file"]) for r in x["refs"]]
        sig = yomu.recipe_sig(x["positive"], x["loras"], refs, folder)
        if sig not in self.recipes:
            chumon = x.get("key") or yomu.text_key(x.get("chara") or x["positive"], x["loras"])
            prose = x["prose"] if "prose" in x else yomu.looks_like_prose(x["positive"])
            rid = con.execute("INSERT INTO recipe(sig,chumon,positive,negative,prose,loras,refs,tehon) VALUES(?,?,?,?,?,?,?,?)",
                              (sig, chumon, x["positive"], x["negative"], int(bool(prose)), json.dumps(x["loras"], ensure_ascii=False),
                               json.dumps(refs, ensure_ascii=False), image)).lastrowid
            self.recipes[sig] = (rid, image)
            self.tehon[rid] = (None, None)           # 自分が手本になる（丸ごとしまう）
        rid, first = self.recipes[sig]
        base = (None, None) if first == image else self._tehon(con, rid, first)
        con.execute("INSERT INTO flow VALUES(?,?,?)", (image, *(sekkei.pack(a, b) for a, b in zip((x["api"], x["ui"]), base))))
        if first == image:
            self.tehon[rid] = (x["api"], x["ui"])
        cols = dict(id=image, place=place, rel=rel, recipe=rid, t=t, size=size, w=x["w"], h=x["h"], seed=x["seed"],
                    model=self.model(con, x["model"]), **more)
        con.execute(f"INSERT INTO image({','.join(cols)}) VALUES({','.join('?' * len(cols))})", tuple(cols.values()))
        con.executemany("INSERT OR REPLACE INTO ref(image,slot,node,file,sha) VALUES(?,?,?,?,?)",
                        [(image, r["slot"], r["node"], r["file"], r.get("sha")) for r in x["refs"]])
        self.touched.add(rid)
        return image


def read_flow(con, image: int) -> tuple:
    """しまってある設計図を、元の文字 (API 形式, 画面用) に戻す。"""
    row = con.execute("SELECT f.api,f.ui,t.api,t.ui FROM image i JOIN recipe r ON r.id=i.recipe JOIN flow f ON f.image=i.id "
                      "JOIN flow t ON t.image=r.tehon WHERE i.id=?", (image,)).fetchone()
    if not row:
        return None, None
    return tuple(sekkei.unpack(b, sekkei.unpack(t) if t is not None and bytes(b[:1]) == sekkei.DIFF else None) if b is not None else None
                 for b, t in ((row[0], row[2]), (row[1], row[3])))
