# -*- coding: utf-8 -*-
"""引っ越し。いまの想起の台帳から、こちらに無い物（子・絵・頭・人の印・参照画像）を写す。いまの想起には何も書かない。

1回目は全部、2回目からは増えた分だけになる（同じ流れ）。小さく区切って確定するので、途中で切れても続きから始まる。
新しい想起で付けた印（mark.mine=1）は、上書きしない。

いまの想起は、消した絵や頭の番号を、次に入れた別の絵や頭に使い回すことがある。だから番号だけでなく、中身（場所・枠）も見比べる。
"""
import hashlib
import json
import shutil
import time

from . import taba
from .daichou import OWN
from .ireru import Ireru, read_flow
from .mukashi import Mukashi

KUGIRI = 500             # 一度に写す絵の数


class Yameta(Exception):
    """途中でやめた（窓が閉じられたなど）。続きは、次に始めたとき。"""


def _key(path: str) -> str:
    return path.replace("\\", "/").lower()


def _kiru(items: list, n: int):
    for i in range(0, len(items), n):
        yield items[i:i + n]


def _traits(raw):
    """髪や目の読み取り。0 の項目は省く（場所を取らないように）。"""
    try:
        d = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return json.dumps({k: v for k, v in d.items() if v not in (0, {}, [], None)}, ensure_ascii=False, separators=(",", ":"))


class Hikkoshi:
    def __init__(self, d, basho, say=None, stop=None):
        self.d, self.basho = d, basho
        self.say = say or (lambda *a: None)          # say(していること, 済んだ数, 全部の数)
        self.stop = stop or (lambda: False)

    def _step(self, what, done, total):
        if self.stop():
            raise Yameta()
        self.say(what, done, total)

    def run(self) -> dict:
        if not self.basho.mukashi:
            return {"skip": "いまの想起のフォルダが見つかりません"}
        with Mukashi(self.basho.mukashi) as m:
            stamp = m.stamp()
            if self.d.get("hikkoshi_stamp") == stamp:
                return {"same": True}
            t0, ire = time.time(), Ireru(self.d)
            first, self.seen = not self.d.get("hikkoshi"), {}          # seen＝読み取った、いまの想起の中身（最後の照らし合わせに使う）
            out = {"子": self.kids(m), "絵": self.images(m, ire), "頭": self.heads(m, ire)}
            out["印"] = self.marks(m, ire)
            out["参照画像"] = self.refs(m)
            self._step("束を組んでいます", 0, 0)
            if first or ire.touched:
                with self.d.write() as con:
                    taba.kumu(con, None if first or len(ire.touched) > 2000 else ire.touched)
            out["照合"] = self.check()
            out["秒"] = round(time.time() - t0, 1)
            # 読み始めたあとに増えた分は、次に始めたときに写す（読み始めの印を残すので、取りこぼさない）
            self.d.set("hikkoshi", {"at": time.time(), "照合": out["照合"]})
            self.d.set("hikkoshi_stamp", stamp)
            return out

    # ---- 1つずつ
    def kids(self, m) -> int:
        new, rows = 0, m.kids()
        before = self.d.get("mukashi_kids") or {}                      # 前に見たときの、いまの想起での中身
        self.seen["子"] = {r[0] for r in rows}
        with self.d.write() as con:
            for i, in con.execute("SELECT id FROM kid WHERE id<?", (OWN,)).fetchall():
                if i not in self.seen["子"] and not con.execute("SELECT 1 FROM mark WHERE kid=? AND mine=1", (i,)).fetchone():
                    con.execute("DELETE FROM kid WHERE id=?", (i,))    # いまの想起で、消した・ほかの子にまとめた
            for i, *now, at in rows:
                new += con.execute("INSERT OR IGNORE INTO kid(id,name,star,note,words,created) VALUES(?,?,?,?,?,?)", (i, *now, at)).rowcount
                for col, a, b in zip(("name", "star", "note", "words"), before.get(str(i), now), now):
                    if a != b:                       # いまの想起で変わった。新しい想起で直していなければ、合わせる
                        con.execute(f"UPDATE OR IGNORE kid SET {col}=? WHERE id=? AND {col} IS ?", (b, i, a))
            self.d.set("mukashi_kids", {r[0]: r[1:5] for r in rows})
        return new

    def images(self, m, ire) -> int:
        paths = self.seen["絵"] = m.paths()
        have = {o: _key(f"{p}/{rel}") for o, p, rel in self.d.q("SELECT i.old_id,p.path,i.rel FROM image i JOIN place p ON p.id=i.place "
                                                                "WHERE i.old_id IS NOT NULL")}
        for ids in _kiru([o for o, k in have.items() if o in paths and _key(paths[o]) != k], KUGIRI):
            now = m.names(ids)
            with self.d.write() as con:
                for o in ids:
                    i, rel, size, t = con.execute("SELECT id,rel,size,t FROM image WHERE old_id=?", (o,)).fetchone()
                    if o in now and (now[o][:2] != (rel.rpartition("/")[2], size) or abs(now[o][2] - t) > 2):
                        con.execute("UPDATE image SET old_id=NULL WHERE id=?", (i,))       # 消した絵の番号を、別の絵に使い回している
                        del have[o]                  # （同じ絵が動いただけなら、見回りが場所を直す）
        used, todo = {i for i, in self.d.q("SELECT id FROM image")}, sorted(paths.keys() - have.keys())
        for k, ids in enumerate(_kiru(todo, KUGIRI)):
            self._step("絵の記録を写しています", k * KUGIRI, len(todo))
            rows = m.images(ids)
            with self.d.write() as con:
                for x in rows:
                    place = ire.place(con, x["root"], 0)
                    same = con.execute("SELECT id,recipe FROM image WHERE place=? AND rel=?", (place, x["rel"])).fetchone()
                    if same:                         # 新しい想起が、先に自分で見つけていた絵
                        con.execute("UPDATE image SET old_id=?,dhash=COALESCE(dhash,?) WHERE id=?", (x["id"], x["dhash"], same[0]))
                        ire.touched.add(same[1])
                        continue
                    num = x["id"] if x["id"] not in used else self.d.next_id(con, "image")
                    ire.put(con, x, place, x["rel"], x["t"], x["size"], num, old_id=x["id"], dhash=x["dhash"])
                    if read_flow(con, num) != (x["api"], x["ui"]):
                        raise RuntimeError("設計図が元に戻りませんでした。引っ越しを止めました。")
        return len(todo)

    def heads(self, m, ire) -> int:
        old = self.seen["頭"] = {h: k for h, k in m.head_keys().items() if k[0] in self.seen["絵"]}
        num = {o: (i, r) for o, i, r in self.d.q("SELECT old_id,id,recipe FROM image WHERE old_id IS NOT NULL")}
        have = self._heads()
        lost = [h for h, k in have.items() if old.get(h) != k]
        with self.d.write() as con:
            for h in lost:                           # いまの想起で、無くなったか、番号が別の頭になった
                ire.touched.add(con.execute("SELECT i.recipe FROM head h JOIN image i ON i.id=h.image WHERE h.id=?", (h,)).fetchone()[0])
                mine = con.execute("SELECT 1 FROM mark WHERE head=? AND mine=1", (h,)).fetchone()
                if have.pop(h)[0] in self.seen["絵"] and not mine:       # 絵を読み直しただけ。新しい頭をこのあと写す
                    con.execute("DELETE FROM mark WHERE head=?", (h,))
                    con.execute("DELETE FROM head WHERE id=?", (h,))
                else:                                # 絵が消えた・新しい想起で印を付けた。印ごと、こちらの番号に付け替えて残す
                    n = self.d.next_id(con, "head")
                    con.execute("UPDATE head SET id=?,idx=? WHERE id=?", (n, n, h))
                    con.execute("UPDATE mark SET head=?,mine=1 WHERE head=?", (n, h))
                con.execute("DELETE FROM guess WHERE head=?", (h,))
        todo = sorted(old.keys() - have.keys())
        for k, ids in enumerate(_kiru(todo, 5000)):
            self._step("顔の記録を写しています", k * 5000, len(todo))
            rows = [r for r in m.heads(ids) if r[1] in num]
            with self.d.write() as con:
                con.executemany("INSERT OR IGNORE INTO head(id,image,idx,x1,y1,x2,y2,score,solo,minor,traits) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                                [(r[0], num[r[1]][0], *r[2:10], _traits(r[10])) for r in rows])
            ire.touched |= {num[r[1]][1] for r in rows}
        return len(todo)

    def _heads(self) -> dict:
        """こちらに写した頭 {頭: (いまの想起での絵の番号, 何番目, 左, 上)}"""
        return {r[0]: r[1:] for r in self.d.q("SELECT h.id,i.old_id,h.idx,h.x1,h.y1 FROM head h JOIN image i ON i.id=h.image WHERE h.id<?", OWN)}

    def marks(self, m, ire) -> int:
        self._step("人が付けた印を写しています", 0, 0)
        old, cur = m.marks(), {(h, k): (yes, mine) for h, k, yes, mine in self.d.q("SELECT head,kid,yes,mine FROM mark")}
        self.seen["印"] = {k: v[0] for k, v in old.items() if k[0] in self.seen["頭"]}
        where = dict(self.d.q("SELECT h.id,i.recipe FROM head h JOIN image i ON i.id=h.image"))
        mine = {h for (h, _), (yes, me) in cur.items() if me and yes}                    # 新しい想起で子を決めた頭
        gone = [k for k, (_, me) in cur.items() if not me and k not in old]
        put = [(*k, v[0], 0, v[1], v[2]) for k, v in old.items()
               if k[0] in where and (k not in cur or cur[k] == (1 - v[0], 0)) and not (v[0] and k[0] in mine)]
        guess, had = {h: k for h, k in m.guesses().items() if h in where}, dict(self.d.q("SELECT head,kid FROM guess"))
        diff = [h for h in set(guess) | set(had) if guess.get(h) != had.get(h)]
        with self.d.write() as con:
            con.executemany("DELETE FROM mark WHERE head=? AND kid=? AND mine=0", gone)
            con.executemany("INSERT OR REPLACE INTO mark(head,kid,yes,mine,how,at) VALUES(?,?,?,?,?,?)", put)
            con.executemany("DELETE FROM guess WHERE head=?", [(h,) for h in diff])
            con.executemany("INSERT INTO guess VALUES(?,?)", [(h, guess[h]) for h in diff if h in guess])
        ire.touched |= {where[h] for h in {k[0] for k in gone} | {p[0] for p in put} | set(diff) if h in where}
        return len(gone) + len(put)

    def refs(self, m) -> int:
        have, n, rows = {s for s, in self.d.q("SELECT sha FROM ref_file")}, 0, m.ref_files()
        self.seen["参照画像"] = {r[0] for r in rows}
        for sha, ext, size, w, h, name, at in rows:
            src = m.ref_path(sha, ext)
            if sha in have or not src:
                continue
            dst = self.basho.refs / sha[:2] / f"{sha}{ext or ''}"
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(dst.name + ".tmp")
            shutil.copyfile(src, tmp)
            kind = {40: "sha1", 64: "sha256"}.get(len(sha))
            if tmp.stat().st_size != size or kind and hashlib.new(kind, tmp.read_bytes()).hexdigest() != sha:
                tmp.unlink()                         # 元の控えが壊れている。入れずに進み、照らし合わせの数の違いとして知らせる
                continue
            tmp.replace(dst)
            with self.d.write() as con:
                con.execute("INSERT INTO ref_file VALUES(?,?,?,?,?,?,?)", (sha, ext, size, w, h, name, at))
            n += 1
        return n

    # ---- 照らし合わせ
    def check(self) -> dict:
        """{何: [いまの想起にある数, そのうち、こちらにも同じ中身である数]}。新しい想起で付け直した印は、同じとみなす。"""
        self._step("数を照らし合わせています", 0, 0)
        s, q, heads = self.seen, self.d.q, self._heads()
        marks, mine = {(h, k): yes for h, k, yes in q("SELECT head,kid,yes FROM mark")}, {h for h, in q("SELECT head FROM mark WHERE mine=1")}
        out = {"絵": [len(s["絵"]), len(s["絵"].keys() & {i for i, in q("SELECT old_id FROM image WHERE old_id IS NOT NULL")})],
               "頭": [len(s["頭"]), sum(heads.get(h) == k for h, k in s["頭"].items())]}
        for name, yes in (("確定", 1), ("ちがう", 0)):
            ks = [k for k, y in s["印"].items() if y == yes]
            out[name] = [len(ks), sum(marks.get(k) == yes or k[0] in mine for k in ks)]
        for name, table in (("子", "SELECT id FROM kid"), ("参照画像", "SELECT sha FROM ref_file")):
            out[name] = [len(s[name]), len(s[name] & {x for x, in q(table)})]
        return out
