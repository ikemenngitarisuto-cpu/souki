# -*- coding: utf-8 -*-
"""取り込み。ComfyUI の出力フォルダと夜鍋工房を見回って、新しい絵を台帳に入れる。元の絵と夜鍋の記録には何も書かない。

- 絵は「置き場＋その中の場所」で見分ける。動かした絵（名前・大きさ・日時が同じ）は、読み直さずに場所だけ直す。
- 見つからなくなった絵は gone=1 にして、記録と印は残す（あとで別の場所で見つかれば、元に戻す）。
  置き場ごと見えない・急に9割以上が見えないときは、置き場の故障かもしれないので、何も変えない。
- 夜鍋：data/img/（日） が合格、その中の _落選 が落選、_試し は入れない。印（◎○△×）は夜鍋の記録から読む。
"""
import os
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import taba, yomu
from .hikkoshi import Yameta, _kiru
from .ireru import Ireru, read_flow
from .yomudake import YomuDake

RAKUSEN, TAMESHI = "_落選", "_試し"
MADA = 5                 # 書き終わって何秒たった絵から読むか（書いている最中の絵を読まない）


def walk(root: str, skip=()) -> tuple:
    """({その中の場所: (日時, 大きさ)}, [中を読めなかったフォルダ])。絵だけ。"""
    out, todo, blind = {}, [""], []
    while todo:
        rel = todo.pop()
        try:
            with os.scandir(os.path.join(root, rel)) as it:
                items = list(it)
        except OSError:
            if not rel:
                raise
            blind.append(rel + "/")
            continue
        for e in items:
            name = f"{rel}/{e.name}" if rel else e.name
            if e.is_dir(follow_symlinks=False):
                if e.name not in skip:
                    todo.append(name)
            elif os.path.splitext(e.name)[1].lower() in yomu.EXTS:
                try:
                    s = e.stat(follow_symlinks=False)
                except OSError:                      # 見ている間に消えた
                    continue
                out[name] = (s.st_mtime, s.st_size)
    return out, blind


class Torikomi:
    def __init__(self, d, basho, say=None, stop=None):
        self.d, self.basho = d, basho
        self.say, self.stop = say or (lambda *a: None), stop or (lambda: False)

    def run(self) -> dict:
        t0, ire, out = time.time(), Ireru(self.d), {"新しい": 0, "動かした": 0, "見えない": 0, "読めない": 0, "書きかけ": 0, "見えない置き場": []}
        yo = self.basho.yonabe
        spots = [(p, 0, ()) for p in self.basho.outputs()] + ([(str(yo / "data" / "img"), 1, (TAMESHI,))] if yo else [])
        lost, fresh, sizes = defaultdict(list), [], {}      # {(名前, 大きさ): [(日時, 番号, 配合, 置き場, 前から見えないか)]}、新しい絵、置き場ごとの絵の数
        for path, kind, skip in spots:
            self.say("絵のフォルダを見ています", 0, 0)
            try:
                seen, blind = walk(path, skip)
            except OSError:
                out["見えない置き場"].append(path)
                continue
            with self.d.write() as con:
                place = ire.place(con, path, kind)
            sizes[path] = self._compare(place, path, seen, blind, ire, lost, fresh)
        fresh = [f for f in fresh if not self._moved(f, ire, out, lost)]
        self._read_new(sorted(fresh, key=lambda f: -f[2]), ire, out, yo)
        for path, n in sizes.items():
            away = [r for v in lost.values() for r in v if r[3] == path and not r[4]]
            if len(away) > 50 and len(away) > n * 0.9:
                out["見えない置き場"].append(path)
                continue
            with self.d.write() as con:
                con.executemany("UPDATE image SET gone=1 WHERE id=?", [(r[1],) for r in away])
            ire.touched |= {r[2] for r in away}
            out["見えない"] += len(away)
        if yo:
            self.yonabe_marks(yo, ire)
        if ire.touched:
            with self.d.write() as con:
                taba.kumu(con, ire.touched if len(ire.touched) < 2000 else None)
        out["変わった"], out["秒"] = len(ire.touched), round(time.time() - t0, 1)
        return out

    def _compare(self, place, path, seen, blind, ire, lost, fresh) -> int:
        """前に見たものと比べて、無くなったもの・新しいもの・中身が変わったものに分ける。戻り値は、前に見えていた数。"""
        known = {r[0]: r[1:] for r in self.d.q("SELECT rel,id,t,size,gone,recipe FROM image WHERE place=?", place)}
        for rel, (i, t, size, gone, recipe) in known.items():
            if rel not in seen and not any(rel.startswith(b) for b in blind):
                lost[rel.rpartition("/")[2], size].append((t, i, recipe, path, gone))
        for rel, (t, size) in seen.items():
            old = known.get(rel)
            if old is None:
                fresh.append((place, path, t, size, rel))
            elif old[2] != size or abs(old[1] - t) > 2:
                self._changed(place, path, rel, t, size, old, ire, fresh)
            elif old[3]:
                with self.d.write() as con:          # また見えるようになった
                    con.execute("UPDATE image SET gone=0 WHERE id=?", (old[0],))
                ire.touched.add(old[4])
        return sum(not r[3] for r in known.values())

    def _changed(self, place, path, rel, t, size, old, ire, fresh):
        """同じ場所の絵の、日時か大きさが変わった。中身が同じなら日時だけ直し、違う絵なら新しい絵として入れ直す。"""
        try:
            x = yomu.read_file(os.path.join(path, rel))
        except Exception:                            # noqa: BLE001  壊れた絵は、いまの記録のままにする
            return
        with self.d.write() as con:
            if read_flow(con, old[0]) == (x["api"], x["ui"]) and con.execute("SELECT w,h FROM image WHERE id=?", (old[0],)).fetchone() == (x["w"], x["h"]):
                con.execute("UPDATE image SET t=?,size=?,gone=0 WHERE id=?", (t, size, old[0]))
                ire.touched.add(old[4])
                return
            con.execute("UPDATE image SET gone=1,rel=rel||'?'||id WHERE id=?", (old[0],))       # 前の絵の記録と印は残す
        ire.touched.add(old[4])
        fresh.append((place, path, t, size, rel))

    def _moved(self, f, ire, out, lost) -> bool:
        place, _, t, size, rel = f
        hit = next((r for r in lost.get((rel.rpartition("/")[2], size), ()) if abs(r[0] - t) <= 2), None)
        if not hit:
            return False
        lost[rel.rpartition("/")[2], size].remove(hit)
        with self.d.write() as con:
            con.execute("UPDATE image SET place=?,rel=?,gone=0 WHERE id=?", (place, rel, hit[1]))
        ire.touched.add(hit[2])
        out["動かした"] += 1
        return True

    def _read_new(self, fresh, ire, out, yo):
        """新しい絵を読む。新しい順に、少しずつ確定する。"""
        def read(f):
            try:
                return yomu.read_file(os.path.join(f[1], f[4]))
            except Exception:                        # noqa: BLE001  壊れた絵・消えた絵は数えて飛ばす
                return None
        now, every = time.time(), len(fresh)
        fresh = [f for f in fresh if abs(now - f[2]) > MADA]
        out["書きかけ"] = every - len(fresh)
        with ThreadPoolExecutor(4, "yomu") as pool:
            for k, part in enumerate(_kiru(fresh, 200)):
                if self.stop():
                    raise Yameta()
                self.say("新しい絵を読んでいます", k * 200, len(fresh))
                got = list(pool.map(read, part))
                with self.d.write() as con:
                    num = self.d.next_id(con, "image")
                    for (place, path, t, size, rel), x in zip(part, got):
                        if x is None:
                            out["読めない"] += 1
                            continue
                        more = {"yo": 0 if f"/{RAKUSEN}/" in f"/{rel}" else 1} if yo and path == str(yo / "data" / "img") else {}
                        ire.put(con, x, place, rel, t, size, num, **more)
                        num += 1
                        out["新しい"] += 1

    def yonabe_marks(self, yo: Path, ire) -> None:
        """夜鍋の合否と印を写す。合否は置いてある場所で決め、印は夜鍋の記録から読む。記録が読めなければ、合否だけで動く。"""
        marks = {}
        try:
            with YomuDake(yo / "data" / "yonabe.sqlite3") as y:
                marks = {os.path.normcase(os.path.normpath(f)): m or "" for f, m in y.rows("SELECT file,mark FROM images") if f}
        except Exception:                            # noqa: BLE001  夜鍋の作りが変わっていても、止まらない
            marks = None
        diff = []
        for i, rel, was, mark, recipe, path in self.d.q("SELECT i.id,i.rel,i.yo,i.yo_mark,i.recipe,p.path FROM image i JOIN place p ON p.id=i.place "
                                                        "WHERE p.kind=1 AND i.gone=0"):
            now = 0 if f"/{RAKUSEN}/" in f"/{rel}" else 1
            m = mark if marks is None else marks.get(os.path.normcase(os.path.normpath(os.path.join(path, rel))), mark)
            if (now, m) != (was, mark):
                diff.append((now, m, i))
                ire.touched.add(recipe)
        with self.d.write() as con:
            con.executemany("UPDATE image SET yo=?,yo_mark=? WHERE id=?", diff)
