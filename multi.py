#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
想起 — 何人も写っている絵 (multi.py)（v3.1）
=============================================

頭を 1 つずつ別々に判定すると、何人もいる絵は顔だけが頼りになり、いちばん混ざりやすい。
v3.1 では絵ごとにまとめて割り当てる（仕様 2.2）。

  1. その絵にいるはずの子を先に出す
       参照画像に写っている子（台帳の絵とつながっていれば、その絵の判定）
       差し替えの記録（元の絵の子を、差し替えた子に入れ替えたもの）
       決めた注文（「左からルル・ピナ」）
       タグのプロンプトで人数と特徴が書いてあるとき（2girls など）、特徴の組が合うキャラ
  2. 頭の数と「いるはずの子」を突き合わせ、全体でいちばん無理のない組み合わせを選ぶ
       同じ子は 1 枚の絵に 1 回だけ（双子・分身の絵は、絵ごとに手で直せる）
       「いるはずの子」が分かっている絵は、その中から選ぶのを優先。外の子は見た目がはっきりしているときだけ
  3. 自動にする条件は 1 人の絵より厳しく。組み合わせの 2 番手との差が小さいときは、その絵ごと確認待ち
  4. 小さい顔・うしろの人（いちばん大きい頭のある割合より小さい頭）は「その他の人」にして判定しない。手で戻せる

c_instances.minor: 0 主役 / 1 その他の人（機械） / 2 主役（手で戻した） / 3 その他の人（手で決めた）
"""

from __future__ import annotations

import itertools
import json
import re
from collections import Counter, defaultdict

import numpy as np

import chara as C

VERSION = "3.0.3"

STRICT = 0.92            # 何人もいる絵の自動の線（1 人の絵の線にこれを掛ける。小さいほど厳しい）
GAP = 0.02               # 組み合わせの 1 番手と 2 番手の差がこれより小さければ、絵ごと確認待ち
OUTSIDE = 0.03           # 「いるはずの子」の外の子に割り当てるときの上乗せ（見た目がはっきりしているときだけ）
MAX_CAND = 4             # 1 つの頭について考えるキャラの数
BRUTE_MAX = 20000        # 組み合わせがこの数までなら全部ためす。多い絵（一覧の絵など、頭がたくさん）は割り当ての解き方で出す


# --------------------------------------------------------------------------
# その他の人（小さい顔・うしろの人）
# --------------------------------------------------------------------------

def mark_minor(con) -> int:
    """何人もいる絵で、いちばん大きい頭の minor_ratio 倍より小さい頭を「その他の人」にする（機械の印だけ）。"""
    ratio = float(C.settings().get("minor_ratio") or 0.45)
    by = defaultdict(list)
    for iid, img, x1, x2, mn in con.execute(
            "SELECT ci.id, ci.image_id, ci.x1, ci.x2, COALESCE(ci.minor,0) FROM c_instances ci "
            "JOIN (SELECT image_id FROM c_instances GROUP BY image_id HAVING COUNT(*)>=2) m "
            "ON m.image_id=ci.image_id"):
        by[int(img)].append((int(iid), float(x2) - float(x1), int(mn)))
    on, off = [], []
    for img, fs in by.items():
        wmax = max(w for _, w, _ in fs) or 1e-6
        for iid, w, mn in fs:
            small = w < ratio * wmax
            if small and mn == 0:
                on.append(iid)
            elif not small and mn == 1:
                off.append(iid)
    if on or off:
        with con:
            for ch in C._chunks(on):
                con.execute(f"UPDATE c_instances SET minor=1 WHERE minor=0 AND id IN ({C._qm(len(ch))})", ch)
            for ch in C._chunks(off):
                con.execute(f"UPDATE c_instances SET minor=0 WHERE minor=1 AND id IN ({C._qm(len(ch))})", ch)
    return len(on) + len(off)


# --------------------------------------------------------------------------
# いるはずの子
# --------------------------------------------------------------------------

_COUNT_RE = re.compile(r"^(\d+)\+?\s*(girls?|boys?|others?)$")


def prompt_count(tags) -> int | None:
    n = 0
    for t in tags:
        m = _COUNT_RE.match(str(t).strip().lower().replace("_", " "))
        if m:
            n += int(m.group(1))
    return n or None


def expected_chars(con, x, images: list[int]) -> dict:
    """絵ごとの「いるはずの子」: {image_id: {"chars": [キャラの番号…], "strong": bool, "from": [...], "lr": [...] }}
    lr は左からの並び（決めた注文のとき）。"""
    out: dict = {}
    if not images:
        return out
    imgset = set(images)
    names = {v: k for k, v in x.names.items()}
    # 確定・自動のキャラ（参照画像の元の絵・差し替えの元の絵の判定に使う）
    img_chars = defaultdict(list)
    for img, cid, xx in con.execute(
            "SELECT ci.image_id, a.character_id, ci.x1 FROM c_assign a JOIN c_instances ci ON ci.id=a.instance_id "
            "WHERE a.state IN ('confirmed','auto') AND COALESCE(ci.minor,0) IN (0,2) ORDER BY ci.image_id, ci.x1"):
        ci = x.cindex.get(cid)
        if ci is not None:
            img_chars[int(img)].append(ci)

    def put(img, cis, how, strong, lr=None):
        e = out.setdefault(img, {"chars": [], "strong": False, "from": [], "lr": None})
        for c in cis:
            if c not in e["chars"]:
                e["chars"].append(c)
        e["from"].append(how)
        e["strong"] = e["strong"] or strong
        if lr:
            e["lr"] = lr
    # 参照画像（台帳の絵とつながっているもの）。何人も写っている絵の参照は使わない（どの子か分からない）
    for img, src in con.execute("SELECT r.image_id, f.src_image_id FROM refs r JOIN ref_files f ON f.sha=r.sha "
                                "WHERE f.src_image_id IS NOT NULL"):
        if int(img) in imgset:
            cs = img_chars.get(int(src), [])
            if len(cs) == 1:
                put(int(img), cs, "参照画像", True)
    # 参照画像の控えそのものを解析した顔（台帳につながっていない控え）
    try:
        for img, cid in con.execute("SELECT r.image_id, f.character_id FROM refs r JOIN c_ref_faces f ON f.sha=r.sha "
                                    "WHERE f.character_id IS NOT NULL"):
            if int(img) in imgset and x.cindex.get(cid) is not None:
                put(int(img), [x.cindex[cid]], "参照画像", True)
    except Exception:
        pass
    # 差し替えの記録: 元の絵の子から「from」を外して「to」を足す
    for img, data, frm, to in con.execute("SELECT image_id, data, from_chara, to_chara FROM lineage "
                                          "WHERE kind='source'"):
        img = int(img)
        if img not in imgset:
            continue
        try:
            d = json.loads(data) if data else {}
        except Exception:
            d = {}
        src = (d.get("source") or {}).get("path")
        sid = None
        if src:
            r = con.execute("SELECT id FROM images WHERE path=?", (src,)).fetchone()
            sid = int(r[0]) if r else None
        cs = list(img_chars.get(sid, [])) if sid else []
        fci, tci = x.cindex.get(names.get(frm)), x.cindex.get(names.get(to))
        if fci is not None and fci in cs and tci is not None:
            cs[cs.index(fci)] = tci
        elif tci is not None and tci not in cs:
            cs.append(tci)
        if cs:
            put(img, cs, "差し替えの記録", True)
    # 決めた注文（左から）
    for img in images:
        sig = x.order_of_img.get(img)
        lst = x.decided.get(sig) if sig else None
        if lst and len(lst) >= 2:
            put(img, lst, "注文", True, lr=lst)
    # タグの人数と特徴の組
    profs = {}
    for ci in range(x.C):
        lst = [x.sigs[x.sig_id[p]] for p in np.where((x.labels.conf == ci) & x.solo)[0] if x.sig_id[p] >= 0]
        profs[ci] = C.build_profile(lst)
    for img, w in con.execute("SELECT image_id, words FROM c_analysis WHERE words IS NOT NULL"):
        img = int(img)
        if img not in imgset or (img in out and out[img]["strong"]):
            continue
        try:
            words = json.loads(w)
        except Exception:
            continue
        hair, eyes = set(words.get("hair") or []), set(words.get("eyes") or [])
        if not hair:
            continue
        cand = []
        for ci, pr in profs.items():
            ph = pr.get("hair")
            if not ph or ph["n"] < 8 or ph["share"] < 0.8 or ph["top"] not in hair:
                continue
            pe = pr.get("eyes")
            if eyes and pe and pe["n"] >= 8 and pe["share"] >= 0.8 and pe["top"] not in eyes:
                continue
            cand.append(ci)
        if cand:
            put(img, cand, "プロンプトの特徴", False)
    return out


# --------------------------------------------------------------------------
# 絵ごとの割り当て
# --------------------------------------------------------------------------

def _solve(A: np.ndarray) -> list | None:
    """行 × 列のコスト表（inf は使えない）で、列を 1 回ずつしか使わない、合計のいちばん小さい割り当て
    （ハンガリー法。行の数の 3 乗くらいの手間で済む）。行ごとの列を返す。組めなければ None。"""
    n, m = A.shape
    if n > m:                            # 行が列より多いと組めない（下の探し方だと終わらなくなる）
        return None
    big = 1e9
    a = np.where(np.isfinite(A), A, big)
    u, v = np.zeros(n + 1), np.zeros(m + 1)
    p = np.zeros(m + 1, dtype=np.int64)            # 列 → 行（1 から。0 は空き）
    way = np.zeros(m + 1, dtype=np.int64)
    for i in range(1, n + 1):
        p[0], j0 = i, 0
        minv = np.full(m + 1, np.inf)
        used = np.zeros(m + 1, dtype=bool)
        while True:
            used[j0] = True
            i0 = int(p[j0])
            cur = np.full(m + 1, np.inf)
            cur[1:] = a[i0 - 1] - u[i0] - v[1:]
            better = ~used & (cur < minv)
            minv[better], way[better] = cur[better], j0
            free = ~used
            free[0] = False
            j1 = int(np.argmin(np.where(free, minv, np.inf)))
            delta = minv[j1]
            u[p[used]] += delta
            v[used] -= delta
            minv[free] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while j0:
            j1 = int(way[j0])
            p[j0], j0 = p[j1], j1
    out = [-1] * n
    for j in range(1, m + 1):
        if p[j]:
            out[int(p[j]) - 1] = j - 1
    return out if all(j >= 0 and np.isfinite(A[f, j]) for f, j in enumerate(out)) else None


def _best_assignments(cost: np.ndarray, allow_dupe: bool, top: int = 2) -> list:
    """頭 × 候補（最後の列は「どの子でもない」）のコスト表から、合計の小さい組み合わせを 2 番目まで。
    同じ子（「どの子でもない」以外）は 1 回まで（allow_dupe なら何回でも）。

    組み合わせの数は頭の数で掛け算に増える（候補 6 つで頭 13 個なら 130 億、40 個なら終わらない）。
    v3.0.1 までは全部ためしていたので、頭の多い絵が 1 枚あると判定が永久に終わらなかった。
    少ないときだけ全部ためし、多いときは割り当ての解き方で同じ答え（1 番手と 2 番手）を出す。"""
    nf, nc = cost.shape
    none = nc - 1
    opts = []
    n = 1
    for f in range(nf):
        o = np.argsort(cost[f], kind="stable")[:MAX_CAND + 1].tolist()
        if none not in o:
            o.append(none)
        opts.append([j for j in o if np.isfinite(cost[f, j])])
        n *= len(opts[-1])
    if not n:
        return []

    def total(combo) -> float:
        return float(sum(cost[f, j] for f, j in enumerate(combo)))

    if n <= BRUTE_MAX:
        best = []
        for combo in itertools.product(*opts):
            used = [j for j in combo if j != none]
            if not allow_dupe and len(used) != len(set(used)):
                continue
            best.append((total(combo), combo))
        best.sort(key=lambda t: (t[0], t[1]))
        return best[:top]

    if allow_dupe:                      # 頭ごとに別々に選べる。2 番手は、どれか 1 つだけ次の候補にしたもの
        first = tuple(o[0] for o in opts)
        rest = [first[:f] + (o[1],) + first[f + 1:] for f, o in enumerate(opts) if len(o) > 1]
    else:
        # 「どの子でもない」は何回でも使えるので、頭ごとに 1 列ずつ自分専用の列を足す
        A = np.full((nf, none + nf), np.inf)
        for f, o in enumerate(opts):
            for j in o:
                A[f, none + f if j == none else j] = cost[f, j]
        sol = _solve(A)
        if sol is None:
            return []
        first = tuple(min(j, none) for j in sol)
        rest = []                       # 2 番手は、1 番手の組をどれか 1 つ使えなくしたときの、いちばん良いもの
        for f, j in enumerate(sol):
            keep, A[f, j] = A[f, j], np.inf
            if np.isfinite(A[f]).any():
                s2 = _solve(A)
                if s2 is not None:
                    rest.append(tuple(min(k, none) for k in s2))
            A[f, j] = keep
    best = [(total(first), first)]
    if rest:
        best.append(min(((total(c), c) for c in rest), key=lambda t: (t[0], t[1])))
    return best[:top]


def assign_images(con, x, blocks: list, t_auto, t_rev, allow_look, allow_any) -> None:
    """judge.classify の結果のうち、何人もいる絵の顔を、絵ごとにまとめて割り当て直す（その場で書き換える）。
    blocks = [(行の位置, 特徴 F, c_out, state, reason)]"""
    try:
        mark_minor(con)
    except Exception:
        pass
    minor = dict(con.execute("SELECT id, COALESCE(minor,0) FROM c_instances").fetchall())
    store = x.store
    # 位置 → (ブロック, 行)
    where = {}
    for bi, (blk, F, c_out, state, reason) in enumerate(blocks):
        for k, p in enumerate(blk):
            where[int(p)] = (bi, k)
    # その他の人は判定しない
    for p, (bi, k) in where.items():
        if minor.get(int(store.ids[p]), 0) in (1, 3):
            blocks[bi][3][k] = 0
            blocks[bi][2][k] = -1
            blocks[bi][4][k] = None
    # 何人もいる絵（主役の頭が 2 つ以上）
    by_img = defaultdict(list)
    for p in range(len(store.ids)):
        if minor.get(int(store.ids[p]), 0) in (1, 3):
            continue
        by_img[int(store.image[p])].append(p)
    multi = {im: ps for im, ps in by_img.items() if len(ps) >= 2}
    if not multi:
        return
    dupes = {int(r[0]) for r in con.execute("SELECT image_id FROM c_image_fix WHERE allow_dupe=1")}
    exp = expected_chars(con, x, list(multi))
    L = x.labels
    Cn = x.C
    t_m = np.asarray(t_auto, dtype=np.float32) * STRICT
    for im, ps in multi.items():
        ps = sorted(ps, key=lambda p: (store.image[p], p))
        fixed = {p: int(L.conf[p]) for p in ps if L.conf[p] >= 0}
        free = [p for p in ps if p not in fixed and p in where]
        if not free:
            continue
        e = exp.get(im) or {"chars": [], "strong": False, "from": [], "lr": None}
        E = set(e["chars"])
        taken = set(fixed.values()) if im not in dupes else set()
        cost = np.full((len(free), Cn + 1), np.inf, dtype=np.float64)
        for f, p in enumerate(free):
            bi, k = where[p]
            F = blocks[bi][1]
            R = F["Rnv"][k]
            for ci in range(Cn):
                if ci in taken or not np.isfinite(R[ci]) or R[ci] > t_rev[ci]:
                    continue
                if E and ci not in E:
                    if R[ci] > t_m[ci]:
                        continue                   # 外の子は、見た目がはっきりしているときだけ
                    cost[f, ci] = R[ci] + OUTSIDE
                else:
                    cost[f, ci] = R[ci]
            cost[f, Cn] = float(np.max(t_rev)) if Cn else 1.0          # どの子でもない
        best = _best_assignments(cost, im in dupes)
        if not best:
            continue
        tot1, combo = best[0]
        gap = (best[1][0] - tot1) if len(best) > 1 else np.inf
        lr_bad = False
        if e.get("lr"):
            order = sorted(free, key=lambda p: _x1(con, store, p))
            want = [c for c in e["lr"] if c not in taken]
            if len(want) == len(order):
                got = [combo[free.index(p)] for p in order]
                lr_bad = got != want
        for f, p in enumerate(free):
            bi, k = where[p]
            blk, F, c_out, state, reason = blocks[bi]
            j = combo[f]
            if j == Cn:
                # 組み合わせで外れた: 確認待ちにしていた子が入れなかったなら、何もしない（未分類）
                if state[k] > 0 and c_out[k] >= 0 and (c_out[k] in taken or c_out[k] in combo):
                    state[k], c_out[k], reason[k] = 0, -1, None
                continue
            ci = int(j)
            R = F["Rnv"][k]
            in_E = ci in E
            look = (R[ci] <= t_m[ci]) and _gates_ok(x, F, k, ci)
            strong = in_E and e["strong"] and _no_look_conflict(x, F, k, ci, t_m)
            ok_auto = (gap >= GAP) and not lr_bad and (
                (look and allow_look[ci] and (in_E or not E)) or (strong and allow_any[ci]))
            c_out[k] = ci
            if ok_auto:
                state[k] = 1
                reason[k] = ("いるはずの子（" + "・".join(e["from"]) + "）") if strong and not look else None
            else:
                state[k] = 2
                if not allow_any[ci]:
                    reason[k] = "洗い直し待ち"
                elif gap < GAP:
                    reason[k] = "組み合わせが決めきれない"
                elif lr_bad:
                    reason[k] = "立ち位置が違う"
                elif E and not in_E:
                    reason[k] = "いるはずの子ではない"
                elif not allow_look[ci] and not strong:
                    reason[k] = "測れない子"
                else:
                    reason[k] = "何人もいる絵"


def _x1(con, store, p):
    r = con.execute("SELECT x1 FROM c_instances WHERE id=?", (int(store.ids[p]),)).fetchone()
    return float(r[0]) if r else 0.0


def _gates_ok(x, F, k, ci) -> bool:
    if F["NR"][k, ci] <= F["R"][k, ci]:
        return False
    if F["best"][k] == ci:
        if x.use_traits and F["tbad"][k]:
            return False
        if x.use_crowd and not F["crowd_ok"][k]:
            return False
        if F["cr"][k] > 1.0:
            return False
    return True


def _no_look_conflict(x, F, k, ci, t_m) -> bool:
    """見た目が、はっきり別の子を指していないか。"""
    b = int(F["best"][k])
    if b != ci and F["Rnv"][k, b] <= t_m[b] and F["Rnv"][k, ci] > t_m[ci]:
        return False
    if b == ci and x.use_traits and F["tbad"][k]:
        return False
    return True


# --------------------------------------------------------------------------
# 画面向け: 絵ごとに確かめる
# --------------------------------------------------------------------------

def image_list(con, cid: int | None = None, state: str = "open", offset: int = 0, limit: int = 40) -> dict:
    """何人もいる絵（確かめるもの）。state: open（自動・確認待ちが残っている）/ all"""
    q = ("SELECT ci.image_id, MAX(im.mtime) FROM c_instances ci JOIN images im ON im.id=ci.image_id "
         "WHERE ci.image_id IN (SELECT image_id FROM c_instances WHERE COALESCE(minor,0) IN (0,2) "
         "GROUP BY image_id HAVING COUNT(*)>=2)")
    args: list = []
    if state == "open":
        q += (" AND EXISTS (SELECT 1 FROM c_instances c2 JOIN c_assign a ON a.instance_id=c2.id "
              "WHERE c2.image_id=ci.image_id AND a.state IN ('auto','review'))")
    if cid is not None:
        q += (" AND EXISTS (SELECT 1 FROM c_instances c3 JOIN c_assign a3 ON a3.instance_id=c3.id "
              "WHERE c3.image_id=ci.image_id AND a3.character_id=?)")
        args.append(cid)
    q += " GROUP BY ci.image_id ORDER BY MAX(im.mtime) DESC"
    rows = con.execute(q, args).fetchall()
    sl = rows[offset:offset + limit]
    return {"total": len(rows), "offset": offset,
            "images": [image_faces(con, int(r[0])) for r in sl]}


def image_faces(con, image_id: int) -> dict:
    r = con.execute("SELECT id, filename, width, height FROM images WHERE id=?", (image_id,)).fetchone()
    if not r:
        return {"error": "見つかりません"}
    faces = []
    for f in con.execute(
            "SELECT ci.id, ci.x1, ci.y1, ci.x2, ci.y2, COALESCE(ci.minor,0) AS minor, a.state, a.reason, "
            "a.character_id, a.how, c.name FROM c_instances ci LEFT JOIN c_assign a ON a.instance_id=ci.id "
            "LEFT JOIN c_characters c ON c.id=a.character_id WHERE ci.image_id=? ORDER BY ci.x1", (image_id,)):
        faces.append(dict(zip(("instance_id", "x1", "y1", "x2", "y2", "minor", "state", "reason",
                               "character_id", "how", "name"), f)))
    fix = con.execute("SELECT allow_dupe FROM c_image_fix WHERE image_id=?", (image_id,)).fetchone()
    return {"image_id": image_id, "filename": r[1], "width": r[2], "height": r[3], "faces": faces,
            "allow_dupe": bool(fix and fix[0])}


def together(con, cid: int, limit: int = 20) -> list[dict]:
    """一緒に写っている子（多い順）。確定と自動で数える。"""
    rows = con.execute(
        "SELECT c.id, c.name, COUNT(DISTINCT i2.image_id) AS n FROM c_assign a1 "
        "JOIN c_instances i1 ON i1.id=a1.instance_id "
        "JOIN c_instances i2 ON i2.image_id=i1.image_id AND i2.id<>i1.id "
        "JOIN c_assign a2 ON a2.instance_id=i2.id AND a2.state IN ('confirmed','auto') "
        "JOIN c_characters c ON c.id=a2.character_id "
        "WHERE a1.character_id=? AND a1.state IN ('confirmed','auto') AND a2.character_id<>? "
        "GROUP BY c.id ORDER BY n DESC LIMIT ?", (cid, cid, limit)).fetchall()
    return [{"id": r[0], "name": r[1], "n": r[2]} for r in rows]


# --------------------------------------------------------------------------
# 操作
# --------------------------------------------------------------------------

def act(con, kind: str, body: dict, now: float) -> dict:
    if kind == "minor":
        ids = [int(i) for i in (body.get("ids") or [])]
        on = bool(body.get("on", True))
        if not ids:
            return {"ok": False, "error": "顔が選ばれていません"}
        snap = C._snapshot(con, ids)
        with con:
            for ch in C._chunks(ids):
                con.execute(f"UPDATE c_instances SET minor=? WHERE id IN ({C._qm(len(ch))})", [3 if on else 2] + ch)
                if on:
                    con.execute(f"DELETE FROM c_assign WHERE state IN ('auto','review') "
                                f"AND instance_id IN ({C._qm(len(ch))})", ch)
            label = f"{len(ids)} 人を{'その他の人にした' if on else '主役に戻した'}"
            C._record(con, kind, label, snap)
        return {"ok": True, "label": label}

    if kind == "twins":
        im = int(body.get("image_id"))
        on = bool(body.get("on", True))
        snap = C._snapshot(con, image_ids=[im])
        with con:
            con.execute("INSERT OR REPLACE INTO c_image_fix(image_id, allow_dupe) VALUES(?,?)", (im, 1 if on else 0))
            label = "この絵は同じ子が何人いてもよい（双子・分身）" if on else "この絵は同じ子を 1 回だけにする"
            C._record(con, kind, label, snap)
        return {"ok": True, "label": label}

    if kind == "image_set":
        # 絵ごとに確かめる: 顔ごとに {iid, to: キャラ番号 | 名前, x: × , minor: その他の人}
        im = int(body.get("image_id"))
        items = body.get("faces") or []
        ids = [int(f["iid"]) for f in items]
        if not ids:
            return {"ok": False, "error": "顔がありません"}
        allow = bool((con.execute("SELECT allow_dupe FROM c_image_fix WHERE image_id=?", (im,)).fetchone() or [0])[0])
        targets = []
        for f in items:
            to = f.get("to")
            if f.get("minor") or f.get("x") or to in (None, ""):
                continue
            cid, new = C._character_id(con, {"id": to} if isinstance(to, int) else {"name": str(to)})
            targets.append((int(f["iid"]), cid, new, str(to)))
        used = [c for _, c, _, _ in targets]
        if not allow and len(used) != len(set(used)):
            return {"ok": False, "error": "同じ子が 2 回入っています。双子・分身の絵なら「同じ子が何人いてもよい」にしてください"}
        cur_chars = set()
        for ch in C._chunks(ids):
            cur_chars |= {r[0] for r in con.execute(
                f"SELECT character_id FROM c_assign WHERE instance_id IN ({C._qm(len(ch))})", ch)}
        snap = C._snapshot(con, ids, cur_chars | set(used))
        n_ok = n_x = n_m = 0
        with con:
            for iid, cid, new, nm in targets:
                if new:
                    con.execute("INSERT INTO c_characters(id,name,created_at) VALUES(?,?,?)", (cid, nm.strip(), now))
                C._confirm(con, [iid], cid, now, seen=[iid])
                n_ok += 1
            for f in items:
                iid = int(f["iid"])
                if f.get("minor"):
                    con.execute("UPDATE c_instances SET minor=3 WHERE id=?", (iid,))
                    con.execute("DELETE FROM c_assign WHERE instance_id=? AND state IN ('auto','review')", (iid,))
                    n_m += 1
                elif f.get("x"):
                    a = con.execute("SELECT character_id FROM c_assign WHERE instance_id=?", (iid,)).fetchone()
                    xc = f.get("x_char") or (a[0] if a else None)
                    if xc:
                        C._reject(con, [iid], int(xc), now)
                        n_x += 1
            label = f"絵を確かめた: 確定 {n_ok}" + (f"・× {n_x}" if n_x else "") + (f"・その他の人 {n_m}" if n_m else "")
            C._record(con, kind, label, snap)
        return {"ok": True, "label": label}

    if kind == "order_multi":
        # 何人もいる絵の注文:「左からルル・ピナ」。頭の数が同じ絵だけ、左から順に確定する
        sig = str(body.get("sig") or "")
        names = body.get("chars") or []
        if not sig or len(names) < 2:
            return {"ok": False, "error": "注文と、左からのキャラ（2 人以上）を選んでください"}
        cids = []
        for nm in names:
            cid, new = C._character_id(con, {"id": nm} if isinstance(nm, int) else {"name": str(nm)}, create=False)
            cids.append(cid)
        if len(set(cids)) != len(cids):
            return {"ok": False, "error": "同じ子が 2 回入っています"}
        imgs = C.OR.order_images(con, sig)
        faces_by = {}
        for im in imgs:
            fs = [r[0] for r in con.execute("SELECT id FROM c_instances WHERE image_id=? AND COALESCE(minor,0) IN (0,2) "
                                            "ORDER BY x1", (im,))]
            if len(fs) == len(cids):
                faces_by[im] = fs
        ids = [i for fs in faces_by.values() for i in fs]
        seen = {int(i) for i in (body.get("seen") or [])}
        rej = {int(i) for i in (body.get("reject") or [])}
        cur_chars = set()
        for ch in C._chunks(ids):
            cur_chars |= {r[0] for r in con.execute(
                f"SELECT character_id FROM c_assign WHERE instance_id IN ({C._qm(len(ch))})", ch)}
        snap = C._snapshot(con, ids, set(cids) | cur_chars, order_sigs=[sig])
        n_ok = 0
        with con:
            con.execute("INSERT OR REPLACE INTO c_orders(sig, chars, n, decided_at) VALUES(?,?,?,?)",
                        (sig, json.dumps(cids), len(imgs), now))
            for im, fs in faces_by.items():
                for iid, cid in zip(fs, cids):
                    if iid in rej:
                        C._reject(con, [iid], cid, now)
                        continue
                    a = con.execute("SELECT state, character_id FROM c_assign WHERE instance_id=?", (iid,)).fetchone()
                    if a and a[0] == "confirmed" and a[1] != cid:
                        continue
                    if con.execute("SELECT 1 FROM c_reject WHERE instance_id=? AND character_id=?", (iid, cid)).fetchone():
                        continue
                    C._confirm(con, [iid], cid, now, seen=[iid] if iid in seen else [])
                    n_ok += 1
            label = "この注文は 左から " + "・".join(C._cname(con, c) for c in cids) + f": {n_ok} 人を確定"
            C._record(con, kind, label, snap)
        return {"ok": True, "label": label, "confirmed": n_ok, "images": len(faces_by)}

    return {"ok": False, "error": f"知らない操作です: {kind}"}
