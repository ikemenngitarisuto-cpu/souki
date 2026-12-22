# -*- coding: utf-8 -*-
"""取り込みと束：新しい・動かした・消えた・変わった絵、夜鍋の合否と印、6時間の区切り、表紙、子の見立て、控え。"""
import os
import shutil
import sqlite3
import tempfile
import time
import unittest

import tukurimono as T
from souki import taba, torikomi
from souki.daichou import Daichou
from souki.hikkoshi import Hikkoshi
from souki.torikomi import Torikomi

H = 3600


class TorikomiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.w = T.Sekai(self.tmp.name)
        self.b = self.w.app()
        self.d = Daichou(self.b.daichou)

    def tearDown(self):
        self.d.close()
        self.w.con.close()
        self.w.y.close()
        self.tmp.cleanup()

    def look(self):
        r = Torikomi(self.d, self.b).run()
        self.last = r
        return {k: r[k] for k in ("新しい", "動かした", "見えない", "読めない")}, len(r["見えない置き場"])

    def rolls(self):
        return self.d.q("SELECT n,nall,love,src FROM roll ORDER BY t0")

    def test_changes(self):
        w = self.w
        ps = [w.comfy("beach", T.T0 + k * 60) for k in range(4)]
        (w.out / "kowareta.png").write_bytes(b"not a picture")
        os.utime(w.out / "kowareta.png", (T.T0, T.T0))
        self.assertEqual(self.look(), ({"新しい": 4, "動かした": 0, "見えない": 0, "読めない": 1}, 0))
        ids = dict(self.d.q("SELECT rel,id FROM image"))
        (w.out / "yoi").mkdir()
        shutil.move(ps[0], w.out / "yoi" / ps[0].name)                      # 動かした
        ps[1].unlink()                                                      # 消した
        os.utime(ps[2], (T.T0 + 7000, T.T0 + 7000))                         # 日時だけ変わった
        w.picture(ps[3], "city", T.T0 + 8000)                               # 中身が別の絵になった
        self.assertEqual(self.look(), ({"新しい": 1, "動かした": 1, "見えない": 1, "読めない": 1}, 0))
        now = {r[0]: r[1:] for r in self.d.q("SELECT id,rel,gone,t FROM image")}
        rel = [p.relative_to(w.out).as_posix() for p in ps]
        self.assertEqual(now[ids[rel[0]]][:2], ("yoi/" + ps[0].name, 0))
        self.assertEqual(now[ids[rel[1]]][1], 1)
        self.assertEqual(now[ids[rel[2]]][1:], (0, T.T0 + 7000))
        self.assertEqual(now[ids[rel[3]]][1], 1)                            # 前の絵の記録は残る
        self.assertEqual(self.d.q("SELECT r.positive FROM image i JOIN recipe r ON r.id=i.recipe WHERE i.rel=? AND gone=0", rel[3]), [("city",)])
        w.picture(ps[1], "beach", T.T0 + 60, seed=1002, im=T.moyou(2))      # 消した絵が戻った
        self.assertEqual(self.look()[0]["見えない"], 0)
        self.assertEqual(self.d.one("SELECT gone FROM image WHERE id=?", ids[rel[1]]), 0)

    def test_place_lost(self):
        """置き場が見えない・急にほとんど消えたときは、記録を変えない。"""
        for k in range(120):
            self.w.comfy("beach", T.T0 + k)
        self.look()
        away = self.w.root / "away"
        self.w.out.rename(away)
        self.assertEqual(self.look(), ({"新しい": 0, "動かした": 0, "見えない": 0, "読めない": 0}, 1))
        self.w.out.mkdir()
        self.assertEqual(self.look()[1], 1)
        self.assertEqual(self.d.one("SELECT COUNT(*) FROM image WHERE gone=1"), 0)

    def test_moved_in_bulk(self):
        """ほとんどの絵を別の置き場へ動かしても、動かしたと分かる。見えなくなった絵が、あとで別の場所で見つかったときも。"""
        away = self.w.root / "output2"
        away.mkdir()
        self.b.cfg["oku"] = [str(self.w.out), str(away)]
        ps = [self.w.comfy("beach", T.T0 + k) for k in range(80)]
        self.look()
        ids = dict(self.d.q("SELECT rel,id FROM image"))
        for p in ps[:75]:
            shutil.move(p, away / p.name)
        self.assertEqual(self.look(), ({"新しい": 0, "動かした": 75, "見えない": 0, "読めない": 0}, 0))
        ps[79].rename(self.w.root / ps[79].name)
        self.assertEqual(self.look()[0]["見えない"], 1)
        shutil.move(self.w.root / ps[79].name, away / ps[79].name)
        self.assertEqual(self.look()[0], {"新しい": 0, "動かした": 1, "見えない": 0, "読めない": 0})
        self.assertEqual(self.d.q("SELECT id,gone FROM image WHERE rel=?", ps[79].name), [(ids[ps[79].relative_to(self.w.out).as_posix()], 0)])
        self.assertEqual(self.d.one("SELECT COUNT(*) FROM image WHERE gone=0"), 80)

    def test_blind_folder(self):
        """中を読めないフォルダがあっても、ほかは取り込む。読めない所の絵を、消えたことにしない。書きかけの絵は、次に回す。"""
        self.w.comfy("beach", T.T0, day="2025-12-01")
        self.w.comfy("beach", T.T0 + 60, day="2025-12-02")
        self.look()
        self.w.comfy("beach", T.T0 + 120, day="2025-12-02")
        self.w.comfy("beach", time.time(), day="2025-12-02")
        real = os.scandir

        def scandir(p):
            if str(p).endswith("2025-12-01"):
                raise PermissionError(p)
            return real(p)
        torikomi.os.scandir = scandir
        try:
            self.assertEqual(self.look(), ({"新しい": 1, "動かした": 0, "見えない": 0, "読めない": 0}, 0))
        finally:
            torikomi.os.scandir = real
        self.assertEqual(self.last["書きかけ"], 1)

    def test_yonabe(self):
        w = self.w
        for ok, mark in ((True, "◎"), (True, "○"), (True, "×"), (False, ""), (False, "")):
            w.yonabe("night, 1girl", T.T0 + w.n, ok, mark)
        w.picture(w.yo / "data" / "img" / "_試し" / "t.png", "test", T.T0)
        before = T.snapshot(w.yo)
        self.assertEqual(self.look()[0]["新しい"], 5)
        self.assertEqual({k: v for k, v in T.snapshot(w.yo).items() if "-shm" not in k}, {k: v for k, v in before.items() if "-shm" not in k})
        self.assertEqual(self.rolls(), [(2, 5, 1, 1)])                      # 出すのは ◎ と ○ だけ。◎ は ★
        self.assertEqual(self.d.one("SELECT i.yo_mark FROM roll r JOIN image i ON i.id=r.cover"), "◎")
        w.y.execute("UPDATE images SET mark='◎' WHERE mark='×'")           # 夜鍋で付け直した
        w.y.commit()
        self.look()
        self.assertEqual(self.rolls(), [(3, 5, 2, 1)])
        with self.d.write() as con:                                         # 想起で★を外したら、夜鍋の◎より優先
            con.execute("UPDATE image SET love=0 WHERE yo_mark='◎'")
            taba.kumu(con)
        self.assertEqual(self.rolls(), [(3, 5, 0, 1)])
        w.y.execute("ALTER TABLE images RENAME TO mukashi_images")          # 夜鍋の作りが変わっても、合否だけで動く
        w.y.commit()
        w.yonabe = None
        self.assertEqual(self.look()[0]["読めない"], 0)
        self.assertEqual(self.rolls(), [(3, 5, 0, 1)])

    def test_rolls(self):
        """6時間あいたら別の束。日付が変わっただけでは分けない。"""
        for t in (0, 5 * H, 10 * H, 16.5 * H, 17 * H):
            self.w.comfy("beach", T.T0 + t)
        self.w.comfy("city", T.T0)
        self.look()
        self.assertEqual(sorted(r[0] for r in self.rolls()), [1, 2, 3])
        first = self.d.q("SELECT id FROM roll ORDER BY id")
        self.w.comfy("beach", T.T0 + 17.2 * H)                              # 足しても、前の束の番号は変わらない
        self.look()
        self.assertEqual(self.d.q("SELECT id FROM roll ORDER BY id"), first)
        self.assertEqual(self.d.one("SELECT COUNT(*) FROM image WHERE roll IS NULL"), 0)
        with self.d.write() as con:
            self.assertEqual(taba.kumu(con), 3)                             # 全部組み直しても同じ
        self.assertEqual(self.d.q("SELECT id FROM roll ORDER BY id"), first)

    def test_kids(self):
        """人の確定 → 同じ文章の多数決 → 顔の見立ての多数決。「ちがう」を付けた絵には付けない。"""
        w = self.w
        siro, hina = w.kid("シロ"), w.kid("ヒナ")
        a = [w.register(w.comfy("beach, 1girl", T.T0 + k)) for k in range(6)]
        for i in a[:4]:
            w.head(i, siro)
        w.head(a[4], chigau=[siro])
        w.head(a[5])
        b = [w.register(w.comfy("city, 1girl", T.T0 + k)) for k in range(5)]
        for k, i in enumerate(b):
            w.head(i, hina if k < 4 else siro, "review")
        c = w.register(w.comfy("room, 1girl", T.T0))
        w.head(c, siro, "auto")
        Hikkoshi(self.d, self.b).run()
        got = {}
        for i, k, sure, why in self.d.q("SELECT i.old_id,d.kid,d.sure,d.why FROM decide d JOIN image i ON i.id=d.image"):
            got[i] = (k, sure, why)
        self.assertEqual([got.get(i) for i in a], [(siro, 1, 1)] * 4 + [None, (siro, 0, 2)])
        self.assertEqual([got.get(i) for i in b], [(hina, 0, 3)] * 5)
        self.assertIsNone(got.get(c))                                       # 1つだけの見立てでは付けない
        self.assertEqual(self.d.q("SELECT n,sure FROM roll_kid WHERE kid=? ORDER BY n DESC", siro), [(5, 4)])

    def test_backup(self):
        self.w.comfy("beach", T.T0)
        self.look()
        out = self.d.backup(self.b.hikae)
        con = sqlite3.connect(out)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM image").fetchone(), (1,))
        con.close()
        self.assertIsNone(self.d.backup(self.b.hikae))
        for k in range(9):
            (self.b.hikae / f"daichou_2024010{k}.db").write_bytes(b"x")
        out.unlink()
        self.d.backup(self.b.hikae)
        self.assertEqual(len(list(self.b.hikae.glob("daichou_*.db"))), 7)
        self.assertTrue(out.exists())


if __name__ == "__main__":
    unittest.main()
