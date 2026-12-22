# -*- coding: utf-8 -*-
"""台帳（data/daichou.db、SQLite 1つ）。表の形と、開き方・書き方・控え。

番号（id）の決まり
  いまの想起から引っ越した絵・頭・子は、前と同じ番号のまま。新しい想起が自分で見つけた物は OWN から数える。
人が付けた物（mark・image.love）は、機械が作り直す物（roll・decide・roll_kid）と別の表に置く。
"""
import contextlib
import datetime as dt
import json
import queue
import sqlite3
import threading
from pathlib import Path

OWN = 1_000_000          # 新しい想起が自分で付ける番号の始まり
KATACHI = 1              # 表の形の版（変えたら上げて、UPGRADE に直し方を足す）
UPGRADE = {}             # {前の版: 直す SQL}

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, val TEXT) WITHOUT ROWID;

-- 絵の置き場。kind 0 = ComfyUI の出力、1 = 夜鍋工房
CREATE TABLE place(id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, kind INTEGER NOT NULL);
CREATE TABLE model(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL);

-- 配合：文章・LoRA・参照画像が同じもの。文章はここに1つだけ持つ
CREATE TABLE recipe(
  id INTEGER PRIMARY KEY,
  sig TEXT UNIQUE NOT NULL,            -- 配合の印（中身から決まる）
  chumon TEXT,                         -- いまの想起の「注文」の印（キャラの窓だけで比べたもの）
  positive TEXT, negative TEXT,
  prose INTEGER NOT NULL DEFAULT 0,    -- 1 = 言葉の並びではなく、文章で書いたもの
  loras TEXT,                          -- [[名前, 強さ], …]
  refs TEXT,                           -- [[枠, ファイル名], …]
  tehon INTEGER                        -- 設計図の手本にする絵
);
CREATE INDEX ix_recipe_chumon ON recipe(chumon);

-- 束：同じ配合で、間が6時間あかないもの。id は最初の絵の番号（組み直しても変わりにくい）
CREATE TABLE roll(
  id INTEGER PRIMARY KEY, recipe INTEGER NOT NULL,
  t0 REAL NOT NULL, t1 REAL NOT NULL,
  n INTEGER NOT NULL, nall INTEGER NOT NULL,         -- ふだん出す枚数、隠した絵も入れた枚数
  cover INTEGER NOT NULL, love INTEGER NOT NULL,     -- 表紙の絵、好きな絵の数
  src INTEGER NOT NULL                               -- 0 = ComfyUI、1 = 夜鍋工房
);
CREATE INDEX ix_roll_t ON roll(t1);
CREATE INDEX ix_roll_recipe ON roll(recipe);

CREATE TABLE image(
  id INTEGER PRIMARY KEY,
  old_id INTEGER UNIQUE,               -- いまの想起での番号
  place INTEGER NOT NULL, rel TEXT NOT NULL,
  recipe INTEGER NOT NULL, roll INTEGER,
  t REAL NOT NULL, size INTEGER, w INTEGER, h INTEGER,
  seed TEXT, model INTEGER, dhash TEXT,
  yo INTEGER, yo_mark TEXT,            -- 夜鍋の合否（1 合格・0 落選）と、夜鍋で付けた印 ◎○△×
  love INTEGER,                        -- 想起で付けた★（NULL なら、夜鍋の◎に従う）
  used INTEGER NOT NULL DEFAULT 0,     -- この絵から差し替えて作った回数
  gone INTEGER NOT NULL DEFAULT 0,     -- 1 = ファイルが見つからない（記録は残す）
  UNIQUE(place, rel)
);
CREATE INDEX ix_image_roll ON image(roll);
CREATE INDEX ix_image_recipe ON image(recipe);

-- 設計図。手本（recipe.tehon）の絵だけ丸ごとで、ほかは手本との違いだけ
CREATE TABLE flow(image INTEGER PRIMARY KEY, api BLOB, ui BLOB);

CREATE TABLE head(
  id INTEGER PRIMARY KEY, image INTEGER NOT NULL, idx INTEGER NOT NULL,
  x1 REAL, y1 REAL, x2 REAL, y2 REAL, score REAL,    -- 枠は絵の幅・高さを 1 とした割合
  solo INTEGER NOT NULL DEFAULT 0, minor INTEGER NOT NULL DEFAULT 0,
  traits TEXT,                         -- 髪や目の読み取り（0 の項目は省く）
  UNIQUE(image, idx)
);
CREATE TABLE kid(
  id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, star INTEGER NOT NULL DEFAULT 0,
  note TEXT, words TEXT, lora TEXT, created REAL
);

-- 人が付けた印。yes 1 = この子、0 = ちがう。mine 0 = いまの想起で、1 = 新しい想起で付けた
CREATE TABLE mark(
  head INTEGER NOT NULL, kid INTEGER NOT NULL, yes INTEGER NOT NULL,
  mine INTEGER NOT NULL, how TEXT, at REAL,
  PRIMARY KEY(head, kid)
) WITHOUT ROWID;
CREATE INDEX ix_mark_kid ON mark(kid, yes);

-- いまの想起の見立て（4段目で新しい決め方に替えるまでの、つなぎ）
CREATE TABLE guess(head INTEGER PRIMARY KEY, kid INTEGER NOT NULL);

-- 絵ごとの見立て。sure 1 = 決まり、0 = たぶん。いつでも作り直せる
CREATE TABLE decide(
  image INTEGER NOT NULL, kid INTEGER NOT NULL, sure INTEGER NOT NULL, why INTEGER NOT NULL,
  PRIMARY KEY(image, kid)
) WITHOUT ROWID;
CREATE TABLE roll_kid(
  roll INTEGER NOT NULL, kid INTEGER NOT NULL,
  n INTEGER NOT NULL, sure INTEGER NOT NULL, nall INTEGER NOT NULL,      -- ふだん出す枚数、うち決まり、隠した絵も入れた枚数
  PRIMARY KEY(roll, kid)
) WITHOUT ROWID;

CREATE TABLE ref(image INTEGER NOT NULL, slot TEXT NOT NULL, node TEXT, file TEXT NOT NULL, sha TEXT, PRIMARY KEY(image, slot)) WITHOUT ROWID;
CREATE TABLE ref_file(sha TEXT PRIMARY KEY, ext TEXT, size INTEGER, w INTEGER, h INTEGER, first_name TEXT, saved_at REAL) WITHOUT ROWID;
"""


def _open(path: Path, readonly: bool) -> sqlite3.Connection:
    con = sqlite3.connect(path.as_uri() + ("?mode=ro" if readonly else ""), uri=True, timeout=30, check_same_thread=False,
                          isolation_level=None)
    con.execute("PRAGMA cache_size=-32000")
    con.execute("PRAGMA temp_store=MEMORY")
    if not readonly:
        con.execute("PRAGMA synchronous=NORMAL")
    return con


class Daichou:
    """台帳を開く。読む線は使い回し、書く線は1本だけ。終わるときは必ず close で、書き残しなく閉じる。"""

    def __init__(self, path):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._pool, self._all, self._closed = queue.LifoQueue(), [], False
        self._w = _open(self.path, False)
        self._w.execute("PRAGMA journal_mode=WAL")
        ver = self._w.execute("PRAGMA user_version").fetchone()[0]
        if ver > KATACHI:
            raise RuntimeError("台帳が、この版より新しい想起で作られています。")
        if ver == 0:
            self._w.executescript(f"BEGIN; {SCHEMA} PRAGMA user_version={KATACHI}; COMMIT;")
        while 0 < ver < KATACHI:
            self._w.executescript(f"BEGIN; {UPGRADE[ver]} PRAGMA user_version={ver + 1}; COMMIT;")
            ver += 1

    @contextlib.contextmanager
    def read(self):
        """読む線を1本借りる。"""
        try:
            con = self._pool.get_nowait()
        except queue.Empty:
            con = _open(self.path, True)
            self._all.append(con)
        try:
            yield con
        finally:
            self._pool.put(con)

    @contextlib.contextmanager
    def write(self):
        """書く線。with を抜けたときにまとめて確定し、途中で失敗したら無かったことにする。"""
        with self._lock:
            if self._w.in_transaction:          # もう書いている最中（同じ流れの中）
                yield self._w
                return
            self._w.execute("BEGIN IMMEDIATE")
            try:
                yield self._w
            except BaseException:
                self._w.execute("ROLLBACK")
                raise
            self._w.execute("COMMIT")

    def q(self, sql: str, *args) -> list:
        with self.read() as con:
            return con.execute(sql, args).fetchall()

    def one(self, sql: str, *args):
        r = self.q(sql, *args)
        return r[0][0] if r else None

    def get(self, key: str, default=None):
        r = self.q("SELECT val FROM meta WHERE key=?", key)
        return json.loads(r[0][0]) if r else default

    def set(self, key: str, val) -> None:
        with self.write() as con:
            con.execute("INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET val=excluded.val", (key, json.dumps(val, ensure_ascii=False)))

    def next_id(self, con, table: str) -> int:
        return max(OWN, (con.execute(f"SELECT MAX(id) FROM {table}").fetchone()[0] or 0) + 1)

    def backup(self, folder: Path, keep: int = 7):
        """1日に1つ、台帳の控えを取る。もうあれば何もしない。戻り値は新しい控えの場所。"""
        out = Path(folder) / f"daichou_{dt.date.today():%Y%m%d}.db"
        if out.exists() or not self.one("SELECT COUNT(*) FROM image"):
            return None
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".tmp")
        tmp.unlink(missing_ok=True)
        dst = sqlite3.connect(tmp)
        try:
            with self.read() as con:
                con.backup(dst, pages=4000, sleep=0.005)
        finally:
            dst.close()
        tmp.replace(out)
        for old in sorted(out.parent.glob("daichou_*.db"))[:-keep]:
            old.unlink(missing_ok=True)
        return out

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for con in self._all:
                con.close()
            self._w.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self._w.close()
