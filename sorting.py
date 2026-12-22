#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
想起 — 仕分けの段取り (sorting.py)
==================================

v3.0 で足した、人の手を主要キャラに集めるための段取り。

  見本の洗い直し（仕様 1.2）
    v2.5 までの確定は「見たかどうか」の記録がないので、いったん全部「まとめて」にしてある。
    キャラごとに確定の顔を「芯」（互いに近く、別の子・否が近くにいない）と「怪しい」に分け、
      1. 芯を 1 画面で見せる（数十枚）。× を付けて「これを見本にする」→ × は否、残りは「見た」
      2. 怪しい顔を怪しい順に見せる。× は否、残りは「見た」
    洗い直しの済んでいない子は「自動」を止め、「確認待ち」どまりにする（judge.py）。

  主要キャラ ★（仕様 1.5）
    進み具合（見た／まとめて／自動／確認待ち）と、残りのまとまりの数（注文 → 似た顔のかたまり）。
    「次を片付ける」で、残りを減らす効果の大きい順に出す。

  抜き取り検査（仕様 1.1）
    「自動」から無作為に 50 枚を出し、作者が × を付ける。× は否、残りは「見た」確定。結果を成績表に残す。
"""

from __future__ import annotations

import json
import math
import random
import time

import numpy as np

import chara as C

VERSION = "3.0.2"

CORE_MAX = 48            # 芯として 1 画面に出す数
KINDS = {"star", "audit_core", "audit_more", "audit_reopen", "order", "sample_done",
         "minor", "twins", "image_set", "order_multi"}


# --------------------------------------------------------------------------
# 見本の洗い直し
# --------------------------------------------------------------------------

_AUDIT_CACHE: dict = {}


def _labeled_knn(x, rows: np.ndarray, K: int = 30) -> tuple[np.ndarray, np.ndarray]:
    """近所の表がまだ無いとき: 名前の付いた顔（確定・否）の中で近い順 K 枚。"""
    L = x.labels
    pool = np.where(L.conf >= 0)[0]
    if len(L.rej_keys):
        pool = np.union1d(pool, np.divmod(L.rej_keys, x.C)[0])
    nb = np.full((len(rows), K), -1, dtype=np.int64)
    nd = np.full((len(rows), K), np.inf, dtype=np.float32)
    if not len(pool):
        return nb, nd
    FP = x.store.feats(pool)
    for a in range(0, len(rows), 1024):
        rr = rows[a:a + 1024]
        D = C.mdiff(x.metric, x.store.feats(rr), FP).astype(np.float32)
        D[rr[:, None] == pool[None, :]] = np.inf
        k = min(K, D.shape[1])
        part = np.argpartition(D, k - 1, axis=1)[:, :k]
        pd = np.take_along_axis(D, part, 1)
        o = np.argsort(pd, axis=1, kind="stable")
        nb[a:a + len(rr), :k] = pool[np.take_along_axis(part, o, 1)]
        nd[a:a + len(rr), :k] = np.take_along_axis(pd, o, 1)
    nb[~np.isfinite(nd)] = -1
    return nb, nd


def audit_lists(con, eng, cid: int) -> dict:
    """その子の確定を「芯」と「怪しい（怪しい順）」に分ける。結果は名前が変わるまで覚えておく。"""
    J = C.J
    x = J.load_ctx(con, eng)
    ci = x.cindex.get(cid)
    if ci is None:
        return {"core": [], "sus": [], "n": 0}
    L = x.labels
    ps = np.where(L.conf == ci)[0]
    key = (C._poskey(ps), C._poskey(np.where(L.seen & (L.conf == ci))[0]), len(L.rej_keys),
           id(x.store), x.graph is not None)
    hit = _AUDIT_CACHE.get(cid)
    if hit and hit[0] == key:
        return hit[1]
    if not len(ps):
        res = {"core": [], "sus": [], "n": 0, "seen": 0}
        _AUDIT_CACHE[cid] = (key, res)
        return res
    if x.graph is not None:
        nb = x.graph.nb[ps]
    else:
        nb, _ = _labeled_knn(x, ps)
    valid = nb >= 0
    nbc = np.maximum(nb, 0)
    same = valid & (L.conf[nbc] == ci)
    other = valid & (L.conf[nbc] >= 0) & (L.conf[nbc] != ci)
    rej = valid & L.rejected(nbc, np.full(nb.shape, ci))
    K = nb.shape[1]
    s_in = same.sum(axis=1) / K
    s_out = (other | rej).sum(axis=1)
    # 近いところで別の子・否に当たるほど怪しい
    w = 1.0 / (1.0 + np.arange(K))[None, :]
    near_bad = ((other | rej) * w).sum(axis=1)
    # 絵から読んだ特徴（あれば）: 確定の多数派と食い違う顔は怪しい
    tbad = np.zeros(len(ps), dtype=bool)
    if x.traits.has[ps].sum() >= 8:
        prof = C.TR.profile(x.traits, ps)
        tbad, _ = C.TR.conflicts(x.traits, ps, prof)
    # 見本としての確かさ: 近所の同じ子の割合が高く、別の子・否が近くにいない
    score = s_in - 0.5 * near_bad - 0.3 * tbad
    clean = (s_out == 0) & ~tbad
    order = np.lexsort((ps, -score))
    cand = [k for k in order if clean[k]]
    if len(cand) > CORE_MAX:
        top = np.array(cand[:max(CORE_MAX * 4, int(len(cand) * 0.4))], dtype=np.int64)
        sel = C.fps_subset(x.metric, x.store.rows(ps[top]), CORE_MAX, seed=cid)
        core_k = top[sel]
    else:
        core_k = np.array(cand, dtype=np.int64)
    core_set = set(int(k) for k in core_k)
    susp = (1.0 - s_in) + near_bad + 0.5 * tbad
    sus_k = [int(k) for k in np.lexsort((ps, -susp)) if int(k) not in core_set]
    ids = x.store.ids
    res = {"core": [int(ids[ps[k]]) for k in core_k],
           "sus": [int(ids[ps[k]]) for k in sus_k],
           "sus_score": {int(ids[ps[k]]): round(float(susp[k]), 3) for k in sus_k[:2000]},
           "n": int(len(ps)), "seen": int((L.seen & (L.conf == ci)).sum()),
           "graph": x.graph is not None}
    _AUDIT_CACHE[cid] = (key, res)
    return res


def audit_info(con, eng, cid: int) -> dict:
    r = con.execute("SELECT name, audit, audit_at, COALESCE(star,0) FROM c_characters WHERE id=?",
                    (cid,)).fetchone()
    if not r:
        return {"error": "そのキャラは見つかりません"}
    lists = audit_lists(con, eng, cid)
    left = [i for i in lists["sus"]]
    seen = set()
    for ch in C._chunks(left):
        seen |= {q[0] for q in con.execute(
            f"SELECT instance_id FROM c_assign WHERE state='confirmed' AND how='seen' AND character_id=? "
            f"AND instance_id IN ({C._qm(len(ch))})", [cid] + list(ch))}
    sus_left = [i for i in left if i not in seen]
    return {"id": cid, "name": r[0], "audit": r[1], "audit_at": r[2], "star": bool(r[3]),
            "n": lists["n"], "seen": lists["seen"], "core": lists["core"],
            "core_faces": list(C._face_rows(con, lists["core"]).values()),
            "sus_left": len(sus_left), "graph": lists.get("graph")}


def audit_queue(con) -> list[dict]:
    """洗い直しを待っている子（★ の子から、確定の多い順）。"""
    out = []
    for r in con.execute(
            "SELECT c.id, c.name, COALESCE(c.star,0), COUNT(a.instance_id) FROM c_characters c "
            "LEFT JOIN c_assign a ON a.character_id=c.id AND a.state='confirmed' "
            "WHERE c.audit='pending' GROUP BY c.id"):
        out.append({"id": r[0], "name": r[1], "star": bool(r[2]), "confirmed": r[3]})
    out.sort(key=lambda d: (not d["star"], -d["confirmed"]))
    return out


def audit_sus_ids(con, eng, cid: int) -> list[int]:
    """怪しい顔（怪しい順）のうち、まだ「見た」になっていない顔。一覧（type=audit）に使う。"""
    lists = audit_lists(con, eng, cid)
    ids = lists["sus"]
    seen = set()
    for ch in C._chunks(ids):
        seen |= {q[0] for q in con.execute(
            f"SELECT instance_id FROM c_assign WHERE state='confirmed' AND character_id=? "
            f"AND (how='seen') AND instance_id IN ({C._qm(len(ch))})", [cid] + list(ch))}
    conf = set()
    for ch in C._chunks(ids):
        conf |= {q[0] for q in con.execute(
            f"SELECT instance_id FROM c_assign WHERE state='confirmed' AND character_id=? "
            f"AND instance_id IN ({C._qm(len(ch))})", [cid] + list(ch))}
    return [i for i in ids if i in conf and i not in seen]


# --------------------------------------------------------------------------
# ★ 主要キャラ: 進み具合と「次を片付ける」
# --------------------------------------------------------------------------

def progress(con, eng, cid: int) -> dict:
    cnt = {"seen": 0, "bulk": 0, "auto": 0, "review": 0}
    for st, how, n in con.execute("SELECT state, how, COUNT(*) FROM c_assign WHERE character_id=? "
                                  "GROUP BY state, how", (cid,)):
        if st == "confirmed":
            cnt["seen" if how == "seen" else "bulk"] += n
        elif st in cnt:
            cnt[st] += n
    rej = con.execute("SELECT COUNT(*) FROM c_reject WHERE character_id=?", (cid,)).fetchone()[0]
    try:
        ords = C.OR.listing(con, eng, cid=cid)
    except Exception:
        ords = []
    in_orders = set()
    for o in ords:
        for f in C.OR.order_faces(con, o["sig"]):
            in_orders.add(f)
    rest = [r[0] for r in con.execute("SELECT instance_id FROM c_assign WHERE character_id=? "
                                      "AND state IN ('auto','review')", (cid,)) if r[0] not in in_orders]
    groups = 0
    if rest:
        groups = 1 if len(rest) <= 40 else int(min(300, max(2, round(1.5 * math.sqrt(len(rest))))))
    r = con.execute("SELECT audit, COALESCE(star,0) FROM c_characters WHERE id=?", (cid,)).fetchone()
    return {"id": cid, **cnt, "rejected": rej, "orders": len(ords),
            "order_faces": sum(o["open"] for o in ords), "rest_faces": len(rest), "groups": groups,
            "remaining": len(ords) + groups, "audit": r[0] if r else None, "star": bool(r[1]) if r else False}


def next_item(con, eng, cid: int) -> dict:
    """残りを減らす効果の大きい順に、次に片付けるもの（注文 → 似た顔のかたまり → 1 枚ずつ）。"""
    r = con.execute("SELECT audit FROM c_characters WHERE id=?", (cid,)).fetchone()
    if r and r[0] == "pending":
        return {"kind": "audit", "id": cid, "label": "見本の洗い直し"}
    try:
        ords = C.OR.listing(con, eng, cid=cid)
    except Exception:
        ords = []
    if ords:
        o = max(ords, key=lambda d: (d["open"], d["n"]))
        return {"kind": "order", "sig": o["sig"], "id": cid, "n": o["open"],
                "label": f"注文 {o['open']} 枚"}
    n_rev = con.execute("SELECT COUNT(*) FROM c_assign WHERE character_id=? AND state='review'",
                        (cid,)).fetchone()[0]
    n_auto = con.execute("SELECT COUNT(*) FROM c_assign WHERE character_id=? AND state='auto'",
                         (cid,)).fetchone()[0]
    star = con.execute("SELECT COALESCE(star,0) FROM c_characters WHERE id=?", (cid,)).fetchone()
    if n_rev:
        return {"kind": "groups", "tab": "review", "id": cid, "n": n_rev, "label": f"確認待ち {n_rev} 枚"}
    if n_auto and star and star[0]:
        return {"kind": "groups", "tab": "auto", "id": cid, "n": n_auto,
                "label": f"自動 {n_auto} 枚（★ の子は最後に人が確かめる）"}
    return {"kind": "done", "id": cid, "label": "残りはありません"}


# --------------------------------------------------------------------------
# 抜き取り検査
# --------------------------------------------------------------------------

def sample_new(con, cid: int, n: int = 50) -> dict:
    ids = [r[0] for r in con.execute("SELECT instance_id FROM c_assign WHERE character_id=? AND state='auto'",
                                     (cid,))]
    if not ids:
        return {"ok": False, "error": "この子の「自動」はまだありません"}
    rnd = random.Random(int(time.time() * 1000) ^ cid)
    pick = sorted(rnd.sample(ids, min(n, len(ids))))
    lines = C.meta_get(con, "judge_lines") or {}
    rec = (lines.get("per") or {}).get(str(cid)) or {}
    expect = rec.get("mix")
    cur = con.execute("INSERT INTO c_samples(character_id, ids, created_at, n, expect) VALUES(?,?,?,?,?)",
                      (cid, json.dumps(pick), time.time(), len(pick), expect))
    con.commit()
    return {"ok": True, "id": cur.lastrowid, "n": len(pick), "expect": expect, "pool": len(ids),
            "faces": list(C._face_rows(con, pick).values())}


def sample_list(con, cid: int | None = None) -> list[dict]:
    q = "SELECT id, character_id, n, bad, expect, created_at, done_at FROM c_samples"
    args = ()
    if cid is not None:
        q += " WHERE character_id=?"
        args = (cid,)
    out = []
    for r in con.execute(q + " ORDER BY id DESC LIMIT 50", args):
        d = dict(zip(("id", "character_id", "n", "bad", "expect", "created_at", "done_at"), r))
        if d["done_at"] and d["n"]:
            d["mix"] = round(d["bad"] / d["n"], 4)
            d["ci"] = wilson(d["bad"], d["n"])
        out.append(d)
    return out


def wilson(k: int, n: int, z: float = 1.96) -> list:
    """割合の 95% の幅（Wilson）。"""
    if not n:
        return [0.0, 1.0]
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(max(0.0, c - h), 4), round(min(1.0, c + h), 4)]


# --------------------------------------------------------------------------
# 操作（どれも 1 回の取り消しで戻る）
# --------------------------------------------------------------------------

def act(con, kind: str, body: dict, now: float) -> dict:
    if kind == "star":
        cid = int(body.get("id"))
        on = bool(body.get("on", True))
        snap = C._snapshot(con, (), [cid])
        with con:
            con.execute("UPDATE c_characters SET star=? WHERE id=?", (1 if on else 0, cid))
            label = f"「{C._cname(con, cid)}」を{'主要キャラ（★）にした' if on else '★ から外した'}"
            C._record(con, kind, label, snap)
        return {"ok": True, "label": label}

    if kind in ("audit_core", "audit_more"):
        cid = int(body.get("id"))
        shown = [int(i) for i in (body.get("ids") or [])]
        rej = {int(i) for i in (body.get("reject") or [])}
        conf = set()
        for ch in C._chunks(shown):
            conf |= {r[0] for r in con.execute(
                f"SELECT instance_id FROM c_assign WHERE character_id=? AND state='confirmed' "
                f"AND instance_id IN ({C._qm(len(ch))})", [cid] + list(ch))}
        keep = [i for i in shown if i in conf and i not in rej]
        rej = [i for i in rej if i in conf]
        if kind == "audit_core" and not keep:
            return {"ok": False, "error": "見本にする顔がありません（全部に × が付いています）"}
        snap = C._snapshot(con, keep + rej, [cid])
        with con:
            for ch in C._chunks(keep):
                con.execute(f"UPDATE c_assign SET how='seen' WHERE character_id=? AND state='confirmed' "
                            f"AND instance_id IN ({C._qm(len(ch))})", [cid] + list(ch))
            C._reject(con, rej, cid, now)
            if kind == "audit_core":
                con.execute("UPDATE c_characters SET audit='done', audit_at=? WHERE id=?", (now, cid))
                label = f"「{C._cname(con, cid)}」の見本を {len(keep)} 枚にした" + (f"・{len(rej)} 枚を否" if rej else "")
            else:
                label = f"「{C._cname(con, cid)}」の確定 {len(keep)} 枚を見た" + (f"・{len(rej)} 枚を否" if rej else "")
            C._record(con, kind, label, snap)
        _AUDIT_CACHE.pop(cid, None)
        return {"ok": True, "label": label, "seen": len(keep), "rejected": len(rej)}

    if kind == "audit_reopen":
        cid = int(body.get("id"))
        snap = C._snapshot(con, (), [cid])
        with con:
            con.execute("UPDATE c_characters SET audit='pending' WHERE id=?", (cid,))
            label = f"「{C._cname(con, cid)}」の見本を洗い直す"
            C._record(con, kind, label, snap)
        _AUDIT_CACHE.pop(cid, None)
        return {"ok": True, "label": label}

    if kind == "order":
        sig = str(body.get("sig") or "")
        if not sig:
            return {"ok": False, "error": "注文が選ばれていません"}
        cid, new = C._character_id(con, body.get("to"))
        ids = C.OR.order_faces(con, sig)
        if not ids:
            return {"ok": False, "error": "この注文の 1 人の絵が見つかりません"}
        cur_chars = set()
        for ch in C._chunks(ids):
            cur_chars |= {r[0] for r in con.execute(
                f"SELECT character_id FROM c_assign WHERE instance_id IN ({C._qm(len(ch))})", ch)}
        snap = C._snapshot(con, ids, {cid} | cur_chars, order_sigs=[sig])
        with con:
            if new:
                con.execute("INSERT INTO c_characters(id,name,created_at) VALUES(?,?,?)",
                            (cid, str((body.get("to") or {}).get("name")).strip(), now))
            r = C.OR.decide(con, sig, [cid], body.get("seen") or [], body.get("reject") or [], now)
            label = (f"この注文は「{C._cname(con, cid)}」: {r['confirmed']:,} 枚を確定"
                     + (f"（見た {r['seen']}）" if r["seen"] else "")
                     + (f"・{r['rejected']} 枚を否" if r["rejected"] else ""))
            C._record(con, kind, label, snap)
        return {"ok": True, "label": label, "character_id": cid, **r}

    if kind == "sample_done":
        sid = int(body.get("sample_id"))
        row = con.execute("SELECT character_id, ids, expect FROM c_samples WHERE id=?", (sid,)).fetchone()
        if not row:
            return {"ok": False, "error": "その抜き取り検査は見つかりません"}
        cid = int(row[0])
        ids = [int(i) for i in json.loads(row[1])]
        rej = sorted({int(i) for i in (body.get("reject") or [])} & set(ids))
        still = set()
        for ch in C._chunks(ids):
            still |= {r[0] for r in con.execute(
                f"SELECT instance_id FROM c_assign WHERE character_id=? AND state='auto' "
                f"AND instance_id IN ({C._qm(len(ch))})", [cid] + list(ch))}
        ok_ids = [i for i in ids if i in still and i not in rej]
        snap = C._snapshot(con, ids, [cid])
        with con:
            C._confirm(con, ok_ids, cid, now, seen=ok_ids)
            C._reject(con, rej, cid, now)
            con.execute("UPDATE c_samples SET done_at=?, bad=?, n=?, data=? WHERE id=?",
                        (now, len(rej), len(ids), json.dumps({"reject": rej}), sid))
            label = f"抜き取り検査（「{C._cname(con, cid)}」{len(ids)} 枚）: × {len(rej)} 枚"
            C._record(con, kind, label, snap)
        return {"ok": True, "label": label, "n": len(ids), "bad": len(rej),
                "mix": round(len(rej) / max(len(ids), 1), 4), "ci": wilson(len(rej), len(ids)),
                "expect": row[2]}

    # v3.1（何人も写っている絵）
    return C.MU.act(con, kind, body, now)
