# -*- coding: utf-8 -*-
"""引っ越し：中身が全部同じになる・途中で切れても続きから・いまの想起に何も書かない・自分の印を上書きしない。"""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import tukurimono as T
from souki import hikkoshi
from souki.daichou import OWN, Daichou
from souki.hikkoshi import Hikkoshi, Yameta
from souki.ireru import read_flow
from souki.yomudake import YomuDake


class HikkoshiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.w = w = T.Sekai(self.tmp.name)
        self.siro, self.hina = w.kid("シロ"), w.kid("ヒナ")
        self.ids = []
        for k in range(12):
            text, lora = ("1girl, white hair, beach", None) if k % 3 else ("1girl, pink hair, city", "chara/pink.safetensors")
            i = w.register(w.comfy(text, T.T0 + k * 60, lora=lora))
            self.ids.append(i)
            w.head(i, self.siro if k % 3 else self.hina, "confirmed" if k < 9 else "review", chigau=[self.hina] if k % 3 else [])
        w.sanshou(b"sanshou-gazou")
        self.b = w.app()
        self.d = Daichou(self.b.daichou)

    def tearDown(self):
        self.d.close()
        self.w.con.close()
        self.w.y.close()
        self.tmp.cleanup()

    def run_(self, **kw):
        return Hikkoshi(self.d, self.b, **kw).run()

    def same(self):
        """1枚ずつ、いまの想起の台帳と同じか。"""
        for r in self.w.con.execute("SELECT id,path,mtime,size,width,height,seed,positive,negative,checkpoint,prompt_json,workflow_json FROM images"):
            n = self.d.q("SELECT i.id,p.path||'/'||i.rel,i.t,i.size,i.w,i.h,i.seed,r.positive,r.negative,m.name FROM image i JOIN place p ON p.id=i.place "
                         "JOIN recipe r ON r.id=i.recipe LEFT JOIN model m ON m.id=i.model WHERE i.old_id=?", r[0])[0]
            self.assertEqual((Path(n[1]), *n[2:]), (Path(r[1]), *r[2:10]))
            with self.d.read() as con:
                self.assertEqual(read_flow(con, n[0]), r[10:])

    def test_all(self):
        self.w.close()                               # いまの想起は閉じている
        before = T.snapshot(self.w.old)
        r = self.run_()
        self.assertEqual(before, T.snapshot(self.w.old), "いまの想起のフォルダが変わった")
        self.assertTrue(all(a == b for a, b in r["照合"].values()), r["照合"])
        self.assertEqual({k: v[0] for k, v in r["照合"].items()}, {"絵": 12, "頭": 12, "確定": 9, "ちがう": 8, "子": 2, "参照画像": 1})
        self.assertEqual(self.run_(), {"same": True})
        self.w.con = sqlite3.connect(self.w.old / "data" / "souki.db")
        self.same()
        self.assertEqual(self.d.one("SELECT COUNT(*) FROM recipe"), 2)
        self.assertEqual(self.d.one("SELECT positive FROM recipe WHERE loras<>'[]'"), "1girl, pink hair, city")
        self.assertEqual(json.loads(self.d.one("SELECT traits FROM head LIMIT 1")), {"h": {"blue": 0.9}, "sat": 0.4})
        self.assertEqual(len(list(self.b.refs.rglob("*.png"))), 1)

    def test_open_ledger(self):
        """いまの想起が動いている・書きかけの控え（-wal）が残っていても、最後に書いた分まで読める。"""
        self.assertTrue((self.w.old / "data" / "souki.db-wal").stat().st_size > 0)
        r = self.run_()
        self.assertEqual(r["照合"]["絵"], [12, 12])
        self.same()

    def test_resume(self):
        """途中で切れても、続きから。二重にも、抜けもしない。"""
        old, hikkoshi.KUGIRI = hikkoshi.KUGIRI, 5
        try:
            n = [0]

            def stop():
                n[0] += 1
                return n[0] > 2
            with self.assertRaises(Yameta):
                self.run_(stop=stop)
            half = self.d.one("SELECT COUNT(*) FROM image")
            self.assertTrue(0 < half < 12, half)
            r = self.run_()
        finally:
            hikkoshi.KUGIRI = old
        self.assertEqual(r["絵"], 12 - half)
        self.assertTrue(all(a == b for a, b in r["照合"].values()), r["照合"])
        self.same()

    def test_follow(self):
        """2回目からは、増えた分・変わった印だけ。新しい想起で付けた印は残る。"""
        self.run_()
        w, d = self.w, self.d
        with d.write() as con:                       # 新しい想起で、1枚目の頭を「ちがう」に、2枚目を別の子にした
            con.execute("UPDATE mark SET yes=0,mine=1 WHERE head=1")
            con.execute("DELETE FROM mark WHERE head=2")
            con.execute("INSERT INTO mark VALUES(2,?,1,1,NULL,0)", (self.hina,))
        i = w.register(w.comfy("1girl, white hair, beach", T.T0 + 9999))
        h = w.head(i, self.siro)
        w.con.execute("DELETE FROM c_assign WHERE instance_id=5")          # いまの想起で、確定を取り消した
        w.con.execute("UPDATE c_characters SET name='ナナ' WHERE id=?", (self.hina,))
        w.con.commit()
        r = self.run_()
        self.assertEqual((r["絵"], r["頭"]), (1, 1))
        self.assertEqual(d.q("SELECT kid,yes,mine FROM mark WHERE head=1"), [(self.hina, 0, 1)])
        self.assertEqual(d.q("SELECT kid,yes FROM mark WHERE head=2 AND yes=1"), [(self.hina, 1)])
        self.assertEqual(d.q("SELECT kid,yes FROM mark WHERE head=? ", h), [(self.siro, 1)])
        self.assertFalse(d.q("SELECT 1 FROM mark WHERE head=5 AND yes=1"))
        self.assertEqual(d.one("SELECT name FROM kid WHERE id=?", self.hina), "ナナ")
        self.same()

    def test_reused_number(self):
        """いまの想起が、消した絵と頭の番号を別の絵に使い回しても、印は取りちがえない。消した絵の記録と印も残る。"""
        self.run_()
        w, d, last = self.w, self.d, self.ids[-1]
        w.forget(last)
        i = w.register(w.comfy("1girl, night", T.T0 + 9999))
        h = w.head(i, self.siro)
        self.assertEqual((i, h), (last, 12))                                # 同じ番号になった
        r = self.run_()
        self.assertTrue(all(a == b for a, b in r["照合"].values()), r["照合"])
        self.assertEqual(r["照合"]["絵"], [12, 12])
        self.assertEqual(d.one("SELECT COUNT(*) FROM image"), 13)
        new, text = d.q("SELECT i.id,r.positive FROM image i JOIN recipe r ON r.id=i.recipe WHERE i.old_id=?", i)[0]
        self.assertEqual((new, text), (OWN, "1girl, night"))
        self.assertEqual(d.q("SELECT kid,sure FROM decide WHERE image=?", new), [(self.siro, 1)])
        self.assertEqual(d.q("SELECT old_id FROM image WHERE id=?", last), [(None,)])
        self.assertEqual(d.q("SELECT m.kid,m.yes FROM head h JOIN mark m ON m.head=h.id WHERE h.image=?", last), [(self.hina, 0)])
        self.same()
        self.assertEqual(self.run_(), {"same": True})

    def test_read_again(self):
        """いまの想起が顔を読み直したら、新しい頭に合わせる。新しい想起で付けた印は残す。"""
        self.run_()
        w, d = self.w, self.d
        with d.write() as con:
            con.execute("UPDATE mark SET mine=1 WHERE head=2 AND yes=1")
        for i in self.ids[:2]:
            w.forget(i, heads_only=True)
            w.head(i, None, box=(0.1, 0.1, 0.5, 0.5))
        r = self.run_()
        self.assertTrue(all(a == b for a, b in r["照合"].values()), r["照合"])
        self.assertEqual(d.q("SELECT x1 FROM head WHERE image=?", self.ids[0]), [(0.1,)])
        self.assertFalse(d.q("SELECT 1 FROM decide WHERE image=? AND why=1", self.ids[0]))
        self.assertEqual(d.q("SELECT kid,sure FROM decide WHERE image=?", self.ids[1]), [(self.siro, 1)])

    def test_merged_kid(self):
        """いまの想起で、子を1つにまとめた・書きかえた。"""
        self.run_()
        w = self.w
        w.con.execute("UPDATE c_assign SET character_id=? WHERE character_id=?", (self.siro, self.hina))
        w.con.execute("DELETE FROM c_reject WHERE character_id=?", (self.hina,))
        w.con.execute("DELETE FROM c_characters WHERE id=?", (self.hina,))
        w.con.execute("UPDATE c_characters SET note='しろい', star=1 WHERE id=?", (self.siro,))
        w.con.commit()
        r = self.run_()
        self.assertTrue(all(a == b for a, b in r["照合"].values()), r["照合"])
        self.assertEqual(self.d.q("SELECT id,note,star FROM kid"), [(self.siro, "しろい", 1)])
        self.assertEqual(self.d.q("SELECT DISTINCT kid FROM decide"), [(self.siro,)])

    def test_own_edits(self):
        """新しい想起で直した名前は、いまの想起で変わっても残る。直していない所は、いまの想起に合わせる。"""
        self.run_()
        with self.d.write() as con:
            con.execute("UPDATE kid SET name='ミオ' WHERE id=?", (self.siro,))
        self.w.con.execute("UPDATE c_characters SET name='ソラ', note='めも' WHERE id=?", (self.siro,))
        self.w.con.commit()
        self.run_()
        self.assertEqual(self.d.q("SELECT name,note FROM kid WHERE id=?", self.siro), [("ミオ", "めも")])

    def test_grow_while_reading(self):
        """写している最中に、いまの想起に増えた絵も、次に取りこぼさない。"""
        late = []

        def say(what, *_):
            if what.startswith("数を照らし") and not late:
                late.append(self.w.register(self.w.comfy("1girl, night", T.T0 + 7777)))
        self.assertEqual(self.run_(say=say)["絵"], 12)
        self.assertEqual(self.run_().get("絵"), 1)

    def test_changed_while_reading(self):
        """読んでいる間に、閉じていたいまの想起が起きて書いたら、読み直す（古い中身を返さない）。"""
        self.w.close()
        db = self.w.old / "data" / "souki.db"
        with YomuDake(db) as y:
            self.assertEqual(y.rows("SELECT COUNT(*) FROM images"), [(12,)])
            con = sqlite3.connect(db)
            con.execute("DELETE FROM images WHERE id=1")
            con.commit()
            con.close()
            self.assertEqual(y.rows("SELECT COUNT(*) FROM images"), [(11,)])

    def test_broken(self):
        """設計図が元に戻らなければ、そこで止まる。参照画像の控えが壊れていたら、それだけ入れずに、数の違いで知らせる。"""
        with mock.patch.object(hikkoshi, "read_flow", lambda con, i: ("ちがう", None)), self.assertRaisesRegex(RuntimeError, "設計図"):
            self.run_()
        self.assertEqual(self.d.one("SELECT COUNT(*) FROM image"), 0)
        for p in (self.w.old / "data" / "refs").rglob("*.png"):
            p.write_bytes(b"x" * p.stat().st_size)
        r = self.run_()
        self.assertEqual((r["照合"]["参照画像"], r["照合"]["絵"]), ([1, 0], [12, 12]))
        self.assertEqual([p for p in self.b.refs.rglob("*") if p.is_file()], [])

    def test_found_first(self):
        """新しい想起が先に見つけた絵は、二重にならず、あとから番号と顔がつながる。"""
        from souki.torikomi import Torikomi
        self.run_()
        p = self.w.comfy("1girl, white hair, beach", T.T0 + 5000)
        self.assertEqual(Torikomi(self.d, self.b).run()["新しい"], 1)
        i = self.w.register(p)
        self.w.head(i, self.siro)
        r = self.run_()
        self.assertEqual(r["照合"]["絵"], [13, 13])
        self.assertEqual(self.d.one("SELECT COUNT(*) FROM image"), 13)
        self.assertEqual(self.d.q("SELECT d.kid,d.sure FROM image i JOIN decide d ON d.image=i.id WHERE i.old_id=?", i), [(self.siro, 1)])


if __name__ == "__main__":
    unittest.main()
