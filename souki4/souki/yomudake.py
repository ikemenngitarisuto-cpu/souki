# -*- coding: utf-8 -*-
"""ほかの道具の記録（SQLite）を、読むだけで開く。いまの想起の台帳と、夜鍋工房の記録に使う。

守ること
- 書ける形では決して開かない（mode=ro）。1回の読み取りは小さく切って、すぐ終える（持ち主のじゃまをしない）。
- 持ち主が動いていないときは immutable で開く（そばに余計なファイルを作らない）。
  読んでいる間に持ち主が起きたら、その回の読み取りは捨てて、開き直してから読み直す。
"""
import sqlite3
from pathlib import Path


class YomuDake:
    def __init__(self, db):
        self.db = Path(db)
        self.wal = Path(str(self.db) + "-wal")
        self.con, self.still, self.seen = None, False, None

    def _state(self):
        s = self.db.stat()
        return s.st_mtime_ns, s.st_size, self.wal.exists() and self.wal.stat().st_size > 0

    def _open(self) -> None:
        self.close()
        self.seen = self._state()
        self.still = not self.seen[2]                # 書きかけの控え（-wal）が無い = だれも書いていない
        self.con = sqlite3.connect(self.db.resolve().as_uri() + ("?mode=ro&immutable=1" if self.still else "?mode=ro"), uri=True,
                                   timeout=30, check_same_thread=False)
        self.con.execute("PRAGMA query_only=1")

    def rows(self, sql: str, *args) -> list:
        for _ in range(5):
            if self.con is None:
                self._open()
            try:
                out = self.con.execute(sql, args).fetchall()
            except sqlite3.DatabaseError:
                if not self.still or self._state() == self.seen:
                    raise
                out = None
            if not self.still or self._state() == self.seen:
                return out
            self.close()                             # 読んでいる間に変わった。開き直して読み直す
        raise RuntimeError(f"{self.db.name} が、読んでいる間に何度も変わりました。")

    def close(self) -> None:
        if self.con is not None:
            self.con.close()
            self.con = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def stamp(self) -> list:
        """前に見たときから変わったかを、開かずに見分ける印。"""
        return [[p.stat().st_mtime_ns, p.stat().st_size] if p.exists() else None for p in (self.db, self.wal)]
