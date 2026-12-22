# -*- coding: utf-8 -*-
"""小さい絵。一覧に並べるための、長いほうが 640 の WebP。data/chiisai.db に入れる（消えても作り直せる）。

まだ無い絵は、頼まれたときにその場で作る。すぐにできないとき（ハードディスクが寝ているなど）は、いまの想起の小さい絵を
先に借りて出す（読むだけ）。手の空いているときに、表紙と新しい絵から順に作っておく。
"""
import io
import os
import sqlite3
import threading
import time
from concurrent.futures import CancelledError, ThreadPoolExecutor
from pathlib import Path

from PIL import Image

from .mukashi import Mukashi

NAGASA, SHITSU = 640, 82
MATSU = 0.7              # その場で作るのを、何秒まで待つか（借りられる絵があるとき）
FLAT = {"0" * 16, "f" * 16}                          # べた塗りの絵の印（似た絵さがしに使わない）


def dhash(im: Image.Image):
    """絵柄の印（隣どうしの明るさの大小）。いまの想起と同じ計算。"""
    px = im.convert("L").resize((9, 8), Image.Resampling.LANCZOS).tobytes()
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = bits << 1 | (px[row * 9 + col] > px[row * 9 + col + 1])
    h = f"{bits:016x}"
    return None if h in FLAT else h


def shrink(path) -> tuple:
    """(小さい絵の中身, 絵柄の印)"""
    with Image.open(path) as im:
        im.load()
        mark = dhash(im)
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGBA") if "transparency" in im.info or im.mode in ("RGBA", "LA", "PA") else im.convert("RGB")
        im.thumbnail((NAGASA, NAGASA), Image.Resampling.LANCZOS, reducing_gap=2.0)
        buf = io.BytesIO()
        im.save(buf, "WEBP", quality=SHITSU, method=2)
    return buf.getvalue(), mark


class Chiisai:
    def __init__(self, d, basho):
        self.d, self.basho = d, basho
        self.old = Mukashi(basho.mukashi) if basho.mukashi else None
        basho.chiisai.parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(basho.chiisai, timeout=30, check_same_thread=False, isolation_level=None)
        self.con.executescript("PRAGMA page_size=16384; PRAGMA journal_mode=WAL; PRAGMA synchronous=OFF; PRAGMA cache_size=-16000;"
                               "CREATE TABLE IF NOT EXISTS t(image INTEGER PRIMARY KEY, v INTEGER NOT NULL, data BLOB NOT NULL);")
        self.lock, self.pool, self.jobs = threading.Lock(), ThreadPoolExecutor(4, "chiisai-ima"), {}
        self.last, self.closed = 0.0, False          # 最後に絵を頼まれた時刻（手が空いているかを見る）

    def _load(self, image: int, v: int):
        with self.lock:
            r = None if self.closed else self.con.execute("SELECT data FROM t WHERE image=? AND v=?", (image, v)).fetchone()
        return r[0] if r else None

    def _make(self, image: int, v: int, path: str):
        data, mark = shrink(path)
        with self.lock:
            if self.closed:
                return data
            self.con.execute("INSERT OR REPLACE INTO t VALUES(?,?,?)", (image, v, data))
        if mark and not self.d.one("SELECT dhash FROM image WHERE id=?", image):
            with self.d.write() as con:
                con.execute("UPDATE image SET dhash=? WHERE id=?", (mark, image))
        return data

    def get(self, image: int):
        """(中身, 種類, できあがりか)。出せる絵が無ければ None。"""
        self.last = time.time()
        r = self.d.q("SELECT i.t,p.path,i.rel,i.old_id FROM image i JOIN place p ON p.id=i.place WHERE i.id=?", image)
        if not r:
            return None
        t, root, rel, old = r[0]
        data = self._load(image, int(t))
        if data:
            return data, "image/webp", True
        borrow = self.old.thumb_path(old) if self.old and old else None
        borrow = borrow if borrow and borrow.is_file() else None
        try:
            return self._job(image, int(t), os.path.join(root, rel)).result(MATSU if borrow else None), "image/webp", True
        except (Exception, CancelledError):          # noqa: BLE001  間に合わない・元の絵が見えない・壊れている
            return (borrow.read_bytes(), "image/jpeg", False) if borrow else None

    def _job(self, image: int, v: int, path: str):
        """作る仕事を頼む。もう頼んであれば、それを待つ。"""
        with self.lock:
            job = self.jobs.get(image)
            if job is None:
                job = self.jobs[image] = self.pool.submit(self._make, image, v, path)
                job.add_done_callback(lambda _: self.jobs.pop(image, None))
        return job

    def fill(self, stop, busy, limit=None) -> int:
        """手の空いているときに作っておく。表紙（新しい束から）→ ほかの絵（新しい順）。戻り値は作った数。"""
        with self.lock:
            have = {i for i, in self.con.execute("SELECT image FROM t")}
        todo = [i for i, in self.d.q("SELECT cover FROM roll WHERE n>0 ORDER BY t1 DESC") if i not in have]
        todo += [i for i, in self.d.q("SELECT i.id FROM roll r JOIN image i ON i.roll=r.id WHERE i.gone=0 ORDER BY r.t1 DESC,i.t") if i not in have]
        n, todo = 0, list(dict.fromkeys(todo))[:limit]
        with ThreadPoolExecutor(2, "chiisai") as pool:
            for k in range(0, len(todo), 4):
                while not stop() and (busy() or time.time() - self.last < 2):
                    time.sleep(0.5)
                if stop():
                    break
                n += sum(pool.map(self._quiet, todo[k:k + 4]))
        return n

    def _quiet(self, image: int) -> int:
        r = self.d.q("SELECT i.t,p.path,i.rel FROM image i JOIN place p ON p.id=i.place WHERE i.id=?", image)
        try:
            self._make(image, int(r[0][0]), os.path.join(r[0][1], r[0][2]))
            return 1
        except Exception:                            # noqa: BLE001  読めない絵は飛ばす
            return 0

    def close(self) -> None:
        self.pool.shutdown(cancel_futures=True)
        with self.lock:
            self.closed = True
            self.con.close()


def path_of(d, image: int):
    """元の絵の場所。台帳に無い・見えないなら None。"""
    r = d.q("SELECT p.path,i.rel FROM image i JOIN place p ON p.id=i.place WHERE i.id=? AND i.gone=0", image)
    p = Path(r[0][0]) / r[0][1] if r else None
    return p if p and p.is_file() else None
