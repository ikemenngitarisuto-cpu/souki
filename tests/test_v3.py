# -*- coding: utf-8 -*-
"""v3.0・v3.1 の判定の試験（作り物の特徴＝合成データ。サーバは立てない）。

  python -m unittest tests.test_v3 -v        （リポの一番上で）

確かめること（仕様 4 の「試験」）
  ・見ていない確定は見本にならない
  ・その他大勢に近い顔は自動にならない
  ・同じ子は 1 枚に 1 回
ほかに: 同じ注文・洗い直し待ち・何度判定し直しても同じ・取り消しで元に戻る・特徴の食い違い・
抜き取り検査・診断に絵の名前やプロンプトが入らないこと・近所の表を足していっても作り直しと同じ。
"""
import json
import shutil
import sys
import tempfile
import time
import unittest
from collections import Counter
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import synth  # noqa: E402
import multi as M  # noqa: E402

C = synth.C
J = C.J


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="souki_v3_"))

    def tearDown(self):
        try:
            self.w.con.close()
        except Exception:
            pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def machine_rows(self):
        return sorted(tuple(r) for r in self.w.con.execute(
            "SELECT instance_id, character_id, state, reason FROM c_assign WHERE state IN ('auto','review')"))


class Exemplars(Base):
    def test_unseen_confirms_are_not_exemplars(self):
        """まとめて確定（2 割が別の子 Z）は見本にならない。v2 では Z が A の自動に入り、v3 では入らない。"""
        d = synth.lookalike_world(self.tmp)
        self.w = w = d["w"]
        w.con.execute("DELETE FROM c_reject")
        w.settings(judge="v2")
        w.classify()
        z_v2 = synth.rates(w, d["ids"], d["A"], "Z_un")
        w.settings(judge="v3", use_crowd=False)
        w.classify()
        z_v3 = synth.rates(w, d["ids"], d["A"], "Z_un")
        a_v3 = synth.rates(w, d["ids"], d["A"], "A_un")
        self.assertGreater(z_v2, 0.3, "前の版でそっくりさんが入る（試験の前提）")
        self.assertLess(z_v3, 0.02)
        self.assertGreater(a_v3, 0.9)

    def test_bulk_only_exemplar_set_gives_no_auto(self):
        """見た確定が 1 枚も無ければ（まとめてだけ）、見た目では自動にしない。"""
        w = self.w = synth.World(self.tmp)
        w.center("A")
        A = w.char("A", audit="done")
        bulk = [w.face("A") for _ in range(80)]
        un = [w.face("A") for _ in range(50)]
        w.confirm(bulk, A, "bulk")
        w.settings(judge="v3")
        w.classify()
        got = w.assigned(un)
        self.assertFalse(any(v[1] == "auto" for v in got.values()), got)


class Crowd(Base):
    def make(self):
        w = self.w = synth.World(self.tmp, seed=1)
        w.center("A")
        w.center("Z", near="A", dist=0.09)
        w.center("B")
        A, B = w.char("A", audit="done"), w.char("B", audit="done")
        ids = {"A_seen": [w.face("A", spread=0.06, order_key=f"a{k}") for k in range(150)],
               "B_seen": [w.face("B", spread=0.06, order_key=f"b{k}") for k in range(100)],
               "A_un": [w.face("A", spread=0.06, order_key=f"au{k}") for k in range(400)],
               "Z_un": [w.face("Z", spread=0.06, order_key=f"zu{k}") for k in range(400)]}
        w.confirm(ids["A_seen"], A)
        w.confirm(ids["B_seen"], B)
        w.commit()
        return A, ids

    def test_crowd_blocks_unnamed_lookalike(self):
        """名前のない子（だれも否にしていない）でも、その他大勢と比べれば自動にならない。"""
        A, ids = self.make()
        w = self.w
        w.settings(judge="v3", use_crowd=False)
        w.classify()
        z0, a0 = synth.rates(w, ids, A, "Z_un"), synth.rates(w, ids, A, "A_un")
        w.settings(use_crowd=True)
        w.classify()
        z1, a1 = synth.rates(w, ids, A, "Z_un"), synth.rates(w, ids, A, "A_un")
        self.assertGreater(z0, 0.1, "その他大勢と比べないと入る（試験の前提）")
        self.assertLess(z1, 0.05)
        self.assertGreater(a1, a0 - 0.05, "本人の取りこぼしが大きく増えない")
        reasons = Counter(r for (r,) in w.con.execute("SELECT reason FROM c_assign WHERE state='review'"))
        self.assertIn("その他大勢のほうが近い", reasons)

    def test_graph_incremental_equals_full(self):
        """近所の表は、顔が増えた分だけ足しても、作り直したときと同じになる。"""
        A, ids = self.make()
        w = self.w
        w.settings(use_crowd=True)
        w.eng.ensure(w.con)
        J.ensure_graph(w.con, w.eng)
        for k in range(60):
            w.face("A", spread=0.06)
        w.commit()
        w.eng.ensure(w.con)
        g1 = J.ensure_graph(w.con, w.eng)
        nb1, nd1 = g1.nb.copy(), g1.nd.copy()
        (C.DATA_DIR / "knn.npz").unlink()
        w.eng.graph = None
        g2 = J.ensure_graph(w.con, w.eng)
        self.assertTrue(np.allclose(nd1, g2.nd, atol=1e-5))
        # 近い順が入れかわるのは、差がほぼ同じ（計算の端数）ところだけ
        same = (nb1 == g2.nb).all(axis=1).mean()
        self.assertGreater(same, 0.99)


class Determinism(Base):
    def test_same_result_every_time(self):
        d = synth.lookalike_world(self.tmp, n_unl=150)
        w = self.w = d["w"]
        w.settings(judge="v3", use_crowd=True)
        w.classify()
        a = self.machine_rows()
        w.eng.invalidate()
        w.eng.cache = C.DistCache()
        w.eng.graph = None
        C.meta_set(w.con, "judge_lines", {})
        w.classify()
        self.assertEqual(a, self.machine_rows())

    def test_machine_never_touches_confirmed_or_rejected(self):
        d = synth.lookalike_world(self.tmp, n_unl=100)
        w = self.w = d["w"]
        before_c = sorted(tuple(r) for r in w.con.execute(
            "SELECT instance_id, character_id, how FROM c_assign WHERE state='confirmed'"))
        before_r = sorted(tuple(r) for r in w.con.execute("SELECT instance_id, character_id FROM c_reject"))
        w.settings(judge="v3", use_crowd=True)
        w.classify()
        self.assertEqual(before_c, sorted(tuple(r) for r in w.con.execute(
            "SELECT instance_id, character_id, how FROM c_assign WHERE state='confirmed'")))
        self.assertEqual(before_r, sorted(tuple(r) for r in w.con.execute(
            "SELECT instance_id, character_id FROM c_reject")))
        bad = w.con.execute("SELECT COUNT(*) FROM c_assign a JOIN c_reject r ON r.instance_id=a.instance_id "
                            "AND r.character_id=a.character_id").fetchone()[0]
        self.assertEqual(bad, 0)


class AuditAndUndo(Base):
    def test_pending_audit_stops_auto_until_core_is_chosen(self):
        w = self.w = synth.World(self.tmp)
        w.center("A")
        w.center("B")
        A = w.char("A", audit="pending")
        B = w.char("B", audit="done")
        conf = [w.face("A", order_key=f"a{k}") for k in range(80)]
        wrong = [w.face("B", order_key=f"w{k}") for k in range(2)]      # まちがって A にした B
        bconf = [w.face("B", order_key=f"b{k}") for k in range(60)]
        un = [w.face("A", order_key=f"u{k}") for k in range(60)]
        w.confirm(conf + wrong, A, "bulk")
        w.confirm(bconf, B, "seen")
        w.settings(judge="v3")
        w.classify()
        got = w.assigned(un)
        self.assertTrue(got and all(v[1] == "review" and v[2] == "洗い直し待ち" for v in got.values()), got)
        info = C.SO.audit_info(w.con, w.eng, A)
        self.assertTrue(10 <= len(info["core"]) <= C.SO.CORE_MAX)
        self.assertFalse(set(wrong) & set(info["core"]), "別の子は芯に入らない")
        self.assertEqual(set(C.SO.audit_lists(w.con, w.eng, A)["sus"][:2]), set(wrong), "別の子は怪しい順の先頭")
        r = C.act(w.con, "audit_core", {"id": A, "ids": conf[:38] + wrong, "reject": wrong})
        self.assertTrue(r["ok"], r)
        self.assertEqual(w.con.execute("SELECT audit FROM c_characters WHERE id=?", (A,)).fetchone()[0], "done")
        self.assertEqual(w.con.execute("SELECT COUNT(*) FROM c_assign WHERE character_id=? AND how='seen'",
                                       (A,)).fetchone()[0], 38)
        w.classify()
        got = w.assigned(un)
        self.assertGreater(sum(1 for v in got.values() if v[1] == "auto"), 50)
        # 取り消しで、見た／まとめての区別も、洗い直しの状態も元に戻る
        C.undo_last(w.con)
        self.assertEqual(w.con.execute("SELECT audit FROM c_characters WHERE id=?", (A,)).fetchone()[0], "pending")
        self.assertEqual(w.con.execute("SELECT COUNT(*) FROM c_assign WHERE character_id=? AND how='seen'",
                                       (A,)).fetchone()[0], 0)
        self.assertEqual(w.con.execute("SELECT COUNT(*) FROM c_reject WHERE character_id=?", (A,)).fetchone()[0], 0)

    def test_scope_confirm_marks_only_shown_faces_seen(self):
        w = self.w = synth.World(self.tmp)
        w.center("A")
        ids = [w.face("A") for _ in range(30)]
        w.commit()
        r = C.act(w.con, "assign", {"to": {"name": "A"}, "confirm": ids, "seen": ids[:10]})
        self.assertTrue(r["ok"])
        hows = Counter(h for (h,) in w.con.execute("SELECT how FROM c_assign WHERE state='confirmed'"))
        self.assertEqual(hows, Counter({"seen": 10, "bulk": 20}))
        C.undo_last(w.con)
        self.assertEqual(w.con.execute("SELECT COUNT(*) FROM c_assign").fetchone()[0], 0)

    def test_migration_marks_old_confirms_bulk_and_chars_pending(self):
        w = self.w = synth.World(self.tmp)
        w.center("A")
        A = w.char("A")
        ids = [w.face("A") for _ in range(5)]
        w.con.executemany("INSERT INTO c_assign(instance_id, character_id, state, updated_at) VALUES(?,?,?,?)",
                          [(i, A, "confirmed", 0) for i in ids])
        w.con.execute("DELETE FROM meta WHERE key='v3_migrated'")
        w.con.commit()
        C._migrate(w.con)
        self.assertEqual({h for (h,) in w.con.execute("SELECT how FROM c_assign")}, {"bulk"})
        self.assertEqual(w.con.execute("SELECT audit FROM c_characters").fetchone()[0], "pending")


class Orders(Base):
    def test_decided_order_auto_and_conflict(self):
        """決めた注文の絵は、顔が食い違わないかぎり自動（同じ注文）。顔がはっきり別の子なら確認待ち。"""
        w = self.w = synth.World(self.tmp)
        w.center("A")
        w.center("B")
        A, B = w.char("A", audit="done"), w.char("B", audit="done")
        w.confirm([w.face("A", order_key=f"a{k}") for k in range(60)], A)
        w.confirm([w.face("B", order_key=f"b{k}") for k in range(60)], B)
        first = [w.face("A", spread=0.25, order_key="ORDER1") for _ in range(6)]      # ぼやけた A
        w.commit()
        C.OR.refresh(w.con, force=True)
        sig = w.con.execute("SELECT sig FROM c_image_order WHERE image_id=(SELECT image_id FROM c_instances "
                            "WHERE id=?)", (first[0],)).fetchone()[0]
        r = C.act(w.con, "order", {"sig": sig, "to": {"id": A}, "seen": first[:3], "reject": []})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["confirmed"], 6)
        hows = Counter(h for (h,) in w.con.execute(
            f"SELECT how FROM c_assign WHERE instance_id IN ({','.join(map(str, first))})"))
        self.assertEqual(hows, Counter({"seen": 3, "bulk": 3}))
        later = [w.face("A", spread=0.25, order_key="ORDER1") for _ in range(4)]
        odd = w.face("B", order_key="ORDER1")                  # 同じ注文なのに顔ははっきり B
        w.settings(judge="v3")
        w.classify()
        got = w.assigned(later + [odd])
        for i in later:
            self.assertEqual(got[i][:3], (A, "auto", "同じ注文"), got[i])
        self.assertEqual(got[odd][1], "review")
        self.assertIn("注文", got[odd][2])
        C.undo_last(w.con)
        self.assertIsNone(w.con.execute("SELECT 1 FROM c_orders").fetchone())

    def test_listing_guess_and_mismatch(self):
        w = self.w = synth.World(self.tmp)
        w.center("A")
        w.center("B")
        A, B = w.char("A", star=True, audit="done"), w.char("B", audit="done")
        w.confirm([w.face("A", order_key=f"a{k}") for k in range(60)], A)
        w.confirm([w.face("B", order_key=f"b{k}") for k in range(60)], B)
        fa = [w.face("A", order_key="OA") for _ in range(8)]
        fb = w.face("B", order_key="OA")
        w.settings(judge="v3")
        w.classify()
        rows = C.OR.listing(w.con, w.eng)
        row = next(r for r in rows if fb in r["mismatch"] or set(fa) & set(r["sample"]))
        self.assertEqual(row["guess"], A)
        self.assertTrue(row["star"])
        self.assertIn(fb, row["mismatch"])
        self.assertEqual(row["images"], 9)


class Traits(Base):
    def test_trait_conflict_blocks_auto(self):
        """絵から読んだ髪の色がふだんと違う顔は、use_traits のとき自動にしない（理由に違いが出る）。"""
        w = self.w = synth.World(self.tmp)
        w.center("A")
        w.center("B")
        A, B = w.char("A", audit="done"), w.char("B", audit="done")
        blonde = {"h": {"blonde": 0.9}, "e": {"blue": 0.8}, "len": [0, 0, 0.9], "mono": 0}
        blue = {"h": {"blue": 0.9}, "e": {"blue": 0.8}, "len": [0, 0, 0.9], "mono": 0}
        w.confirm([w.face("A", traits=blonde, order_key=f"a{k}") for k in range(60)], A)
        w.confirm([w.face("B", traits=blue, order_key=f"b{k}") for k in range(60)], B)
        ok = [w.face("A", traits=blonde) for _ in range(20)]
        bad = [w.face("A", traits=blue) for _ in range(20)]
        mono = [w.face("A", traits=dict(blue, mono=1.0)) for _ in range(10)]   # 白黒では色を使わない
        w.settings(judge="v3", use_traits=True)
        w.classify()
        got = w.assigned(ok + bad + mono)
        self.assertTrue(all(got[i][1] == "auto" for i in ok))
        self.assertTrue(all(got[i][1] == "review" and "髪:金→青" in got[i][2] for i in bad), [got[i] for i in bad])
        self.assertTrue(all(got[i][1] == "auto" for i in mono))


class Multi(Base):
    def test_same_character_once_per_image(self):
        """何人もいる絵で、2 つの頭がどちらも A に近くても、A は 1 回だけ。"""
        w = self.w = synth.World(self.tmp)
        w.center("A")
        w.center("B")
        A, B = w.char("A", audit="done"), w.char("B", audit="done")
        w.confirm([w.face("A", order_key=f"a{k}") for k in range(60)], A)
        w.confirm([w.face("B", order_key=f"b{k}") for k in range(60)], B)
        pairs = []
        for k in range(10):
            f1 = w.face("A", solo=False, x1=0.1, w=0.3)
            f2 = w.face("A", solo=False, image_id=w.last_image, idx=1, x1=0.6, w=0.3)
            pairs.append((f1, f2))
        w.settings(judge="v3")
        w.classify()
        got = w.assigned([i for p in pairs for i in p])
        for f1, f2 in pairs:
            a = [got.get(i) for i in (f1, f2)]
            self.assertLessEqual(sum(1 for v in a if v and v[0] == A), 1, a)

    def test_minor_heads_are_not_judged(self):
        w = self.w = synth.World(self.tmp)
        w.center("A")
        A = w.char("A", audit="done")
        w.confirm([w.face("A", order_key=f"a{k}") for k in range(60)], A)
        big = w.face("A", solo=False, x1=0.1, w=0.5)
        small = w.face("A", solo=False, image_id=w.last_image, idx=1, x1=0.7, w=0.1)
        w.settings(judge="v3")
        w.classify()
        got = w.assigned([big, small])
        self.assertNotIn(small, got)
        self.assertEqual(w.con.execute("SELECT minor FROM c_instances WHERE id=?", (small,)).fetchone()[0], 1)
        r = C.act(w.con, "minor", {"ids": [small], "on": False})
        self.assertTrue(r["ok"])
        self.assertEqual(w.con.execute("SELECT minor FROM c_instances WHERE id=?", (small,)).fetchone()[0], 2)
        C.undo_last(w.con)
        self.assertEqual(w.con.execute("SELECT minor FROM c_instances WHERE id=?", (small,)).fetchone()[0], 1)

    def test_decided_multi_order_left_to_right(self):
        w = self.w = synth.World(self.tmp)
        w.center("A")
        w.center("B")
        A, B = w.char("A", audit="done"), w.char("B", audit="done")
        w.confirm([w.face("A", order_key=f"a{k}") for k in range(60)], A)
        w.confirm([w.face("B", order_key=f"b{k}") for k in range(60)], B)
        imgs = []
        for k in range(3):
            l = w.face("A", solo=False, x1=0.1, order_key="M1")
            r = w.face("B", solo=False, image_id=w.last_image, idx=1, x1=0.6)
            imgs.append((l, r))
        w.commit()
        C.OR.refresh(w.con, force=True)
        sig = w.con.execute("SELECT sig FROM c_image_order WHERE image_id=(SELECT image_id FROM c_instances WHERE id=?)",
                            (imgs[0][0],)).fetchone()[0]
        res = C.act(w.con, "order_multi", {"sig": sig, "chars": [A, B], "seen": []})
        self.assertTrue(res["ok"], res)
        got = w.assigned([i for p in imgs for i in p])
        for l, r in imgs:
            self.assertEqual(got[l][:2], (A, "confirmed"))
            self.assertEqual(got[r][:2], (B, "confirmed"))


class ManyHeads(unittest.TestCase):
    """何人もいる絵の組み合わせの解き方（multi._best_assignments）の試験。"""

    def check_combo(self, cost, combo, total, allow_dupe):
        """組が本当に選べるもので、合計と合っていて、同じ子を 2 回使っていないこと。"""
        nf, nc = cost.shape
        self.assertEqual(len(combo), nf)
        self.assertTrue(all(0 <= j < nc and np.isfinite(cost[f, j]) for f, j in enumerate(combo)), combo)
        self.assertAlmostEqual(sum(cost[f, j] for f, j in enumerate(combo)), total, delta=1e-9)
        if not allow_dupe:
            used = [j for j in combo if j != nc - 1]
            self.assertEqual(len(used), len(set(used)), combo)

    def test_impossible_tables_give_nothing(self):
        """誰にも決められない頭があるときは、総当たりでも速い解き方でも、答えなし。"""
        self.addCleanup(setattr, M, "BRUTE_MAX", M.BRUTE_MAX)
        inf = np.inf
        for cost, dupe in ((np.array([[0.1, inf], [0.2, inf]]), False), (np.array([[0.1, 0.2], [inf, inf]]), True),
                           (np.array([[0.1, 0.2], [inf, inf]]), False)):
            for m in (10 ** 9, 0):
                M.BRUTE_MAX = m
                self.assertEqual(list(M._best_assignments(cost, dupe)), [], (cost.tolist(), dupe, m))

    def test_fast_solver_gives_the_same_totals(self):
        """総当たりと速い解き方で、答えの数と合計が一致する（同点や np.inf を含む 1,000 個の表）。"""
        old = M.BRUTE_MAX
        self.addCleanup(setattr, M, "BRUTE_MAX", old)
        rng = np.random.default_rng(0)
        for k in range(1000):
            nf = int(rng.integers(1, 7))
            nc = int(rng.integers(2, 8))
            cost = rng.random((nf, nc))
            if k % 3 == 0:
                cost = np.round(cost, 1)
            sub = cost[:, :-1]
            sub[rng.random(sub.shape) < 0.25] = np.inf
            for allow_dupe in (False, True):
                M.BRUTE_MAX = 10 ** 9
                brute = M._best_assignments(cost, allow_dupe)
                M.BRUTE_MAX = 0
                fast = M._best_assignments(cost, allow_dupe)
                self.assertEqual(len(fast), len(brute), (k, allow_dupe, nf, nc))
                for (tb, _), (tf, combo) in zip(brute, fast):
                    self.assertAlmostEqual(tf, tb, delta=1e-9, msg=(k, allow_dupe, nf, nc))
                    self.check_combo(cost, combo, tf, allow_dupe)
                if len(fast) == 2:
                    self.assertNotEqual(tuple(fast[0][1]), tuple(fast[1][1]), "1 番と 2 番が同じ組")

    def test_more_rows_than_columns_is_not_endless(self):
        self.assertIsNone(M._solve(np.zeros((2, 1))))

    def test_forty_heads_finish(self):
        """頭が 40 個あっても、10 秒以内に重複なしの割り当てが返る。"""
        rng = np.random.default_rng(1)
        cost = rng.random((40, 30))
        cost[:, -1] = 0.25
        t0 = time.monotonic()
        best = M._best_assignments(cost, allow_dupe=False)
        self.assertLess(time.monotonic() - t0, 10.0)
        self.assertGreaterEqual(len(best), 1)
        combo = best[0][1]
        self.assertEqual(len(combo), 40)
        used = [j for j in combo if j != 29]
        self.assertEqual(len(used), len(set(used)))


class Measure(Base):
    def test_scorecard_and_unmeasurable(self):
        d = synth.lookalike_world(self.tmp, n_unl=100)
        w = self.w = d["w"]
        C_small = w.char("S", audit="done")
        w.center("S")
        few = [w.face("S") for _ in range(5)]
        w.confirm(few, C_small)
        un = [w.face("S") for _ in range(10)]
        w.settings(judge="v3")
        w.classify()
        lines = C.meta_get(w.con, "judge_lines")["per"]
        self.assertTrue(lines[str(d["A"])]["measurable"])
        self.assertIn("solo", lines[str(d["A"])])           # 1 人の絵と何人もいる絵に分けた見込み
        self.assertIn("multi", lines[str(d["A"])])
        self.assertFalse(lines[str(C_small)]["measurable"])
        self.assertFalse(any(v[1] == "auto" for v in w.assigned(un).values()), "測れない子は見た目では自動にしない")
        sc = J.scorecard(w.con, w.eng, modes=("v2", "base"))
        self.assertIn("v2", sc["modes"])
        self.assertLessEqual(sc["modes"]["base"]["per"][str(d["A"])]["mix"], 0.02 + 1e-9)

    def test_sample_inspection(self):
        d = synth.lookalike_world(self.tmp, n_unl=100)
        w = self.w = d["w"]
        w.settings(judge="v3")
        w.classify()
        s = C.SO.sample_new(w.con, d["A"], n=20)
        self.assertTrue(s["ok"])
        ids = [f["instance_id"] for f in s["faces"]]
        r = C.act(w.con, "sample_done", {"sample_id": s["id"], "reject": ids[:2]})
        self.assertTrue(r["ok"], r)
        self.assertEqual((r["n"], r["bad"]), (20, 2))
        self.assertEqual(w.con.execute("SELECT COUNT(*) FROM c_assign WHERE how='seen' AND instance_id IN (%s)"
                                       % ",".join(map(str, ids[2:]))).fetchone()[0], 18)
        lst = C.SO.sample_list(w.con, d["A"])
        self.assertEqual(lst[0]["bad"], 2)
        self.assertEqual(len(lst[0]["ci"]), 2)

    def test_diagnosis_has_numbers_only(self):
        d = synth.lookalike_world(self.tmp, n_unl=80)
        w = self.w = d["w"]
        w.settings(judge="v3")
        w.classify()
        rep = J.diagnosis(w.con, w.eng)
        txt = Path(rep["path"]).read_text(encoding="utf-8")
        self.assertNotIn(".png", txt)
        self.assertNotIn("/x/", txt)
        self.assertNotIn('"A"', txt)                       # キャラの名前も入れない
        self.assertIn("reject_breakdown", txt)
        rb = rep["reject_breakdown"]
        self.assertGreater(rb["v2_auto"], 0)
        self.assertIn("A 見本を見た確定だけにすると止まる", rb["stopped_by"])


class Heavy(Base):
    """v3.0.0 で作者の PC が重くなった件（メモリを使い切る・台帳を何度も丸ごと読む・仕事が何度も始まり直す）の歯止め。"""

    def test_memory_with_many_confirms(self):
        """確定が何千枚もある子（洗い直し待ち）でも、判定のメモリは見本の数の 2 乗にならない。
        v3.0.0 は色の比べで（確定の数）×（確定の数）×16 の配列を作っていた（1 万 4 千枚で約 12 GB）。"""
        import subprocess
        code = (
            "import sys, tempfile; from pathlib import Path\n"
            f"sys.path.insert(0, {str(Path(__file__).resolve().parent)!r})\n"
            "import synth\n"
            "def peak():\n"
            "    if sys.platform == 'win32':\n"
            "        import ctypes\n"
            "        from ctypes import wintypes\n"
            "        class PMC(ctypes.Structure):\n"
            "            _fields_ = [\n"
            "                ('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD),\n"
            "                ('PeakWorkingSetSize', ctypes.c_size_t), ('WorkingSetSize', ctypes.c_size_t),\n"
            "                ('QuotaPeakPagedPoolUsage', ctypes.c_size_t),\n"
            "                ('QuotaPagedPoolUsage', ctypes.c_size_t),\n"
            "                ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t),\n"
            "                ('QuotaNonPagedPoolUsage', ctypes.c_size_t),\n"
            "                ('PagefileUsage', ctypes.c_size_t), ('PeakPagefileUsage', ctypes.c_size_t),\n"
            "            ]\n"
            "        k32, psapi = ctypes.windll.kernel32, ctypes.windll.psapi\n"
            "        k32.GetCurrentProcess.argtypes, k32.GetCurrentProcess.restype = [], wintypes.HANDLE\n"
            "        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]\n"
            "        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL\n"
            "        pmc = PMC()\n"
            "        pmc.cb = ctypes.sizeof(pmc)\n"
            "        if not psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):\n"
            "            raise ctypes.WinError()\n"
            "        return pmc.PeakWorkingSetSize // 1024\n"
            "    import resource\n"
            "    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss\n"
            "w = synth.World(Path(tempfile.mkdtemp()), color=True)\n"
            "w.center('A'); w.center('B')\n"
            "A = w.char('A', audit='pending'); B = w.char('B', audit='done')\n"
            "w.confirm([w.face('A') for _ in range(6000)], A, 'bulk')\n"
            "w.confirm([w.face('B') for _ in range(100)], B)\n"
            "[w.face('A') for _ in range(200)]\n"
            "w.settings(judge='v3'); w.commit(); w.eng.ensure(w.con)\n"
            "b = peak()\n"
            "w.classify()\n"
            "a = peak()\n"
            "print((a - b) // 1024)\n")
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=600)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        grew_mb = int(r.stdout.strip().splitlines()[-1])
        self.assertLess(grew_mb, 600, f"判定で {grew_mb} MB 増えた")

    def test_order_check_does_not_read_whole_ledger(self):
        """注文が変わったかの確かめで、絵のワークフロー（大きな列）を読まない。"""
        rc = Path("/proc/self/io")
        if not rc.exists():
            self.skipTest("/proc/self/io がありません")
        w = self.w = synth.World(self.tmp)
        w.center("A")
        for k in range(400):
            w.face("A", order_key=f"o{k // 4}")
        big = "x" * 60000
        w.con.execute("UPDATE images SET prompt_json=?, workflow_json=?", (big, big))
        w.commit()
        C.OR.refresh(w.con, force=True)

        def rchar():
            for ln in rc.read_text().splitlines():
                if ln.startswith("rchar"):
                    return int(ln.split()[1])
        con = C.connect()
        con.execute("PRAGMA cache_size=0")
        a = rchar()
        for _ in range(3):
            C.OR.refresh(con)             # 変わっていない
            C.Store.signature(con, V_MODEL)
            C.TR.Table.signature(con)
        got = (rchar() - a) / 1e6
        con.close()
        self.assertLess(got, 3.0, f"{got:.1f} MB 読んだ（台帳は約 {400 * 120000 / 1e6:.0f} MB）")

    def test_signatures_still_notice_changes(self):
        w = self.w = synth.World(self.tmp)
        w.center("A")
        ids = [w.face("A") for _ in range(5)]
        w.commit()
        s0 = C.Store.signature(w.con, V_MODEL)
        w.face("A")
        w.commit()
        s1 = C.Store.signature(w.con, V_MODEL)
        self.assertNotEqual(s0, s1)
        C.purge_images(w.con, [w.con.execute("SELECT image_id FROM c_instances WHERE id=?", (ids[0],)).fetchone()[0]])
        w.commit()
        self.assertNotEqual(s1, C.Store.signature(w.con, V_MODEL))
        k0 = list(C.meta_get(w.con, "orders_key") or [])
        C.OR.refresh(w.con)
        w.con.execute("UPDATE images SET order_key='zz' WHERE id=(SELECT MAX(id) FROM images)")
        synth.S.bump_ledger_gen(w.con.cursor())
        w.commit()
        self.assertGreater(C.OR.refresh(w.con), 0, "台帳が変わったら注文を作り直す")
        self.assertNotEqual(k0, C.meta_get(w.con, "orders_key"))

    def test_traits_job_marks_unreadable_and_stops(self):
        """絵が見つからない顔には印を付け、次はモデルも読み込まずに終わる（何度も始まり直さない）。"""
        w = self.w = synth.World(self.tmp)
        w.center("A")
        for _ in range(5):
            w.face("A")                  # 絵のファイルは無い（/x/…）
        w.commit()
        made = []

        class FakeReader:
            def __init__(self, device="cpu"):
                made.append(device)
                self.names, self.cats = ["blue_eyes"], [0]

            def predict(self, b):
                return np.zeros((len(b), 1), np.float32)
        V = synth.V
        old = (V.tagger_ready, V.TagReader, V.load_env, V.tagger_device)
        V.tagger_ready, V.TagReader = (lambda: True), FakeReader
        V.load_env, V.tagger_device = (lambda: {"tagger": {"device": "cpu"}}), (lambda: "cpu")
        try:
            st = C.TR.run(C.connect)
            self.assertEqual(st["missing"], 5)
            self.assertEqual(C.TR.count_missing(w.con), 0)
            st2 = C.TR.run(C.connect)
            self.assertEqual(st2.get("total"), 0)
            self.assertEqual(len(made), 1, "2 回目はモデルを読み込まない")
            st3 = C.TR.run(C.connect, retry=True)       # 「足りない分を回す」はもう一度読む
            self.assertEqual(st3["missing"], 5)
            t = C.TR.Table.load(w.con, (w.eng.ensure(w.con), w.eng.store)[1])
            self.assertFalse(t.has.any(), "印だけの顔は、読んだ特徴として使わない")
        finally:
            V.tagger_ready, V.TagReader, V.load_env, V.tagger_device = old

    def test_extras_start_once_per_session(self):
        w = self.w = synth.World(self.tmp)
        w.center("A")
        w.face("A")
        w.commit()
        C._EXTRAS_TRIED["faces"] = None
        self.assertTrue(C._extras_wanted())
        self.assertFalse(C._extras_wanted(), "同じ起動の中で 2 回目は始めない")
        w.face("A")
        w.commit()
        self.assertTrue(C._extras_wanted(), "顔が増えたら、もう 1 回")

    def test_graph_build_resumes_after_stop(self):
        """近所の表は、止めても作りかけが残り、次は続きから作る（出来上がりは一度に作ったものと同じ）。"""
        import threading
        w = self.w = synth.World(self.tmp)
        w.center("A")
        w.center("B")
        for k in range(300):
            w.face("A" if k % 2 else "B")
        w.commit()
        old = J.GRAPH_CHUNK
        J.GRAPH_CHUNK = 64
        try:
            stop = threading.Event()
            calls = []

            def prog(stage, done, total):
                calls.append(done)
                if len(calls) == 2:
                    stop.set()
            with self.assertRaises(InterruptedError):
                J.ensure_graph(w.con, w.eng, progress=prog, stop=stop)
            self.assertFalse(J.graph_complete())
            w.eng.graph = None
            g = J.ensure_graph(w.con, w.eng)
            self.assertEqual(w.eng._graph_work, 300 - 128, "続きの行だけ作る")
            self.assertTrue(J.graph_complete())
            nb = g.nb.copy()
            (C.DATA_DIR / "knn.npz").unlink()
            w.eng.graph = None
            g2 = J.ensure_graph(w.con, w.eng)
            self.assertGreater((nb == g2.nb).all(axis=1).mean(), 0.99)
        finally:
            J.GRAPH_CHUNK = old


V_MODEL = synth.V.MODELS["ccip"]["dir"]


class Speed(Base):
    """10 万枚・顔 15 万で、判定し直しが前の版と同じくらいの時間で終わること（SOUKI_BIG=1 のときだけ）。"""

    @unittest.skipUnless(__import__("os").environ.get("SOUKI_BIG"), "SOUKI_BIG=1 で回します（数分かかります）")
    def test_big(self):
        n = int(__import__("os").environ.get("SOUKI_BIG_N") or 150000)
        w = self.w = synth.World(self.tmp, seed=3)
        rng = np.random.default_rng(3)
        names = [f"c{k}" for k in range(40)]
        for k, nm in enumerate(names):
            w.center(nm)
        cids = [w.char(nm, star=(k < 3), audit="done") for k, nm in enumerate(names)]
        t0 = time.time()
        cur = w.con.cursor()
        dimg = 0
        for k in range(n):
            who = names[int(rng.integers(len(names)))] if rng.random() < 0.8 else "other"
            w.face(who, order_key=f"o{k // 6}")
        w.commit()
        seen = [r[0] for r in w.con.execute("SELECT id FROM c_instances ORDER BY id LIMIT 6000")]
        # 見本: 最初の 6000 枚のうち、名前の付いた子を見た確定に
        feats = {}
        for nm, cid in zip(names, cids):
            feats[nm] = cid
        print(f"\n  作った: {n:,} 人 {time.time() - t0:.0f} 秒")
        # 確定は中心に近い顔（作り物なので、中心との近さで子を決める）
        w.eng.ensure(w.con)
        X = w.eng.store.rows(np.arange(min(6000, len(w.eng.store.ids))))
        Cm = np.stack([w.centers[nm] for nm in names])
        lab = np.argmax(X @ Cm.T, axis=1)
        ok = (X @ Cm.T).max(axis=1) > 0.8
        rows = [(int(w.eng.store.ids[p]), cids[int(lab[p])]) for p in range(len(X)) if ok[p]]
        w.con.executemany("INSERT INTO c_assign(instance_id, character_id, state, updated_at, how) "
                          "VALUES(?,?,'confirmed',0,'seen')", rows)
        w.commit()
        for mode, kw in (("v2", dict(judge="v2")), ("v3", dict(judge="v3", use_crowd=False)),
                         ("v3+crowd", dict(judge="v3", use_crowd=True))):
            w.settings(**kw)
            if mode == "v3+crowd":
                t0 = time.time()
                w.eng.ensure(w.con)
                J.ensure_graph(w.con, w.eng)
                print(f"  近所の表（初回）: {time.time() - t0:.0f} 秒")
            t0 = time.time()
            w.classify()
            t1 = time.time() - t0
            C.act(w.con, "confirm", {"ids": [rows[0][0]], "to": {"id": rows[0][1]}})
            t0 = time.time()
            w.classify()
            t2 = time.time() - t0
            print(f"  {mode}: 初回 {t1:.1f} 秒・1 操作のあと {t2:.1f} 秒")


if __name__ == "__main__":
    unittest.main(verbosity=2)
