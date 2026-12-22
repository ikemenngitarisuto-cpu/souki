#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
想起 — 判定 v3 (judge.py)
==========================

手がかりを 2 種類に分けて、両方で決める（仕様 1.4）。

  素性（その絵を誰のつもりで作ったか）  強い順
    1. 想起が差し替えて作った絵の記録（PNG の souki。「誰に」が書いてある）
    2. 決めた注文と同じ注文（orders.py）
    4. キャラ LoRA（ほぼその子でしか使っていない LoRA。キャラの画面で持たせた LoRA も数える）
    5. プロンプトの特徴語（1 人の絵だけ。食い違いの歯止め）
  見た目（絵に写っているのは誰か）
    1. 見本（見た確定）への近さ。use_crowd なら、その他大勢と比べた近さ
       （全部の顔の中で近い順に 30 枚を取り、その子の見本が先に来て、別の子・否が混ざらないこと）
    2. 絵から読んだ特徴（traits.py。use_traits のとき）
    3. 頭のまわりの色

  自動     … 見た目が全部その子で、素性が食い違わない。または、素性の 1・2 があり、見た目が食い違わない
  確認待ち … 素性と見た目が食い違う／近いが近所に別の子／素性だけ、など（理由を出す）

キャラごとの線は「手持ちで測る」（確定と否を 5 つに分け、4 つで判定して残り 1 つで答え合わせ）で、
混入の見込みが目標（既定 2%）以下になる所に引く。測れない子は見た目では自動にしない。
見本の洗い直しが済んでいない子は自動にしない。

守ること（v2 のまま）: 機械は確定と否に触らない／見本は 1 枚 1 枚で平均しない／何度判定し直しても同じ結果。
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from collections import Counter
from pathlib import Path

import numpy as np

import chara as C          # 読み込みの途中でも使えるよう、関数の中でだけ C.… を引く
import traits as T

VERSION = "3.0.3"

MIN_POS = 20               # 手持ちで測るのに要る、その子の見本（見た確定）の数
MIN_NEG = 30               # 同じく、その子ではない顔（ほかの子の見た確定と、その子の否）の数
MIN_TP = 10                # 線を引いた所で、本人が何枚は自動に入ること
FOLDS = 5

REASON_ORDER = "同じ注文"
REASON_LINEAGE = "差し替えの記録"


def _set(key, default=None):
    v = C.settings().get(key)
    return default if v is None else v


# --------------------------------------------------------------------------
# 近所の表（全部の顔の近い順 K 枚）。名前に依らないので、顔が増えたときだけ足す。
# --------------------------------------------------------------------------

class Graph:
    def __init__(self, K: int):
        self.K = K
        self.nb = np.zeros((0, K), dtype=np.int64)      # Store の並びでの位置（-1 = なし）
        self.nd = np.zeros((0, K), dtype=np.float32)
        self.sig = None

    def __len__(self):
        return len(self.nb)


def _graph_path() -> Path:
    return C.DATA_DIR / "knn.npz"


def _merge_topk(best_d, best_i, D, cols, K):
    """いまの近い順（best）に、新しい候補（D の列 = cols）を混ぜて近い順 K 枚にする。"""
    cand_d = np.concatenate([best_d, D], axis=1)
    cand_i = np.concatenate([best_i, np.broadcast_to(cols[None, :], D.shape)], axis=1)
    k = min(K, cand_d.shape[1])
    part = np.argpartition(cand_d, k - 1, axis=1)[:, :k]
    pd = np.take_along_axis(cand_d, part, 1)
    pi = np.take_along_axis(cand_i, part, 1)
    # 近い順（同じ差なら番号の小さい順。いつも同じ結果になるように）
    order = np.lexsort((pi, pd), axis=1)
    pd = np.take_along_axis(pd, order, 1)
    pi = np.take_along_axis(pi, order, 1)
    return pd, pi


def _knn_rows(metric, store, rows: np.ndarray, K: int, progress=None, stage="", stop=None,
              done0: int = 0, total: int | None = None) -> tuple[np.ndarray, np.ndarray]:
    """rows の各顔について、全部の顔の中で近い順 K 枚（自分は除く）。"""
    n = len(store.ids)
    rows = np.asarray(rows, dtype=np.int64)
    best_d = np.full((len(rows), K), np.inf, dtype=np.float32)
    best_i = np.full((len(rows), K), -1, dtype=np.int64)
    CB = 8192
    RB = 1024
    total = total or len(rows)
    for c0 in range(0, n, CB):
        cols = np.arange(c0, min(c0 + CB, n))
        FC = store.feats(cols)
        for r0 in range(0, len(rows), RB):
            if stop is not None and stop.is_set():
                raise InterruptedError
            rr = rows[r0:r0 + RB]
            D = C.mdiff(metric, store.feats(rr), FC).astype(np.float32)
            own = (rr >= c0) & (rr < c0 + len(cols))
            if own.any():
                D[np.where(own)[0], rr[own] - c0] = np.inf
            bd, bi = _merge_topk(best_d[r0:r0 + RB], best_i[r0:r0 + RB], D, cols, K)
            best_d[r0:r0 + RB], best_i[r0:r0 + RB] = bd, bi
        if progress:
            progress(stage, done0 + int(round(total * min(c0 + CB, n) / n)), done0 + total)
    best_i[~np.isfinite(best_d)] = -1
    return best_d, best_i


def graph_signature(store, K: int) -> tuple:
    return (tuple(store.sig) if store.sig else None, int(K))


def load_graph(store, K: int) -> Graph | None:
    """前に作った表を読み、いまの顔の並びに合わせる。
    g.done … 近い順が出来上がっている行（作りかけの表は、途中までの行だけ True）
    g._fresh … 表を作ったあとに増えた顔（出来上がっている行の近所に入るか、足して確かめる）"""
    p = _graph_path()
    if not p.exists():
        return None
    try:
        z = np.load(p, allow_pickle=False)
        if int(z["K"]) != K or str(z["variant"]) != C.feature_variant():
            return None
        ids, nbid, nd = z["ids"].astype(np.int64), z["nbid"].astype(np.int64), z["nd"].astype(np.float32)
        done_f = z["done"].astype(bool) if "done" in z.files else np.ones(len(ids), dtype=bool)
    except Exception:
        return None
    n = len(store.ids)
    sids = store.ids.astype(np.int64)

    def where_in(sorted_ids, q):
        if not len(sorted_ids):
            return np.full(q.shape, -1, dtype=np.int64)
        i = np.minimum(np.searchsorted(sorted_ids, q), len(sorted_ids) - 1)
        return np.where((sorted_ids[i] == q) & (q >= 0), i, -1)

    order = np.argsort(ids, kind="stable")
    rows_old = where_in(ids[order], sids)
    rows_old = np.where(rows_old >= 0, order[np.maximum(rows_old, 0)], -1)
    g = Graph(K)
    g.nb = np.full((n, K), -1, dtype=np.int64)
    g.nd = np.full((n, K), np.inf, dtype=np.float32)
    g.done = np.zeros(n, dtype=bool)
    have = rows_old >= 0
    if have.any():
        src = rows_old[have]
        old_nb = nbid[src]
        mapped = where_in(sids, old_nb)          # store.ids は小さい順に並んでいる
        g.nb[have] = mapped
        dd = nd[src].copy()
        dd[mapped < 0] = np.inf
        g.nd[have] = dd
        lost = ((old_nb >= 0) & (mapped < 0)).any(axis=1)     # 近所の顔が台帳から消えた行は作り直す
        g.done[have] = done_f[src] & ~lost
    g._fresh = np.where(~have)[0]
    return g


def save_graph(g: Graph, store) -> None:
    p = _graph_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    nbid = np.where(g.nb >= 0, store.ids[np.maximum(g.nb, 0)], -1).astype(np.int64)
    tmp = p.with_name("knn_tmp.npz")
    done = getattr(g, "done", None)
    if done is None:
        done = np.ones(len(store.ids), dtype=bool)
    np.savez(tmp, ids=store.ids.astype(np.int64), nbid=nbid, nd=g.nd.astype(np.float32),
             done=done.astype(bool), K=np.int64(g.K), variant=np.str_(C.feature_variant()))
    tmp.replace(p)


def graph_complete() -> bool:
    """近所の表が出来上がっているか（ファイルだけを見る。顔が増えた分は解析のあとに足す）。"""
    p = _graph_path()
    if not p.exists():
        return False
    try:
        z = np.load(p, allow_pickle=False)
        return bool(z["done"].all()) if "done" in z.files else True
    except Exception:
        return False


GRAPH_CHUNK = 4096           # 一度に作る行（作りかけを残すときの区切り）
GRAPH_SAVE_S = 120           # 作りかけを書き残す間隔（秒）


def ensure_graph(con, eng, progress=None, stop=None, build: bool = True) -> Graph | None:
    """近所の表を用意する。前に作った表があれば、増えた顔の分だけ足す。
    作るのに時間がかかるので、2 分おきと止めたときに作りかけを書き残し、次は続きから作る
    （v3.0.0 は止めると最初からやり直しだったので、窓を閉じるたびに毎回作り直していた）。"""
    K = int(_set("crowd_k", 30))
    eng.ensure(con)
    store, metric = eng.store, eng.metric
    sig = graph_signature(store, K)
    eng._graph_work = 0
    g = getattr(eng, "graph", None)
    if g is not None and g.sig == sig:
        return g
    if not len(store.ids):
        return None
    if not build and getattr(eng, "_graph_miss", None) == sig:
        return None                      # 前に見たとき使えなかった（顔が増えたまま）。読み直さない
    n = len(store.ids)
    g = load_graph(store, K)
    if g is not None and g.done.all() and not len(g._fresh):
        g.sig = sig
        eng.graph = g
        return g
    if not build:
        eng._graph_miss = sig
        return None
    if g is None or len(g._fresh) > 0.3 * n:
        g = Graph(K)
        g.nb = np.full((n, K), -1, dtype=np.int64)
        g.nd = np.full((n, K), np.inf, dtype=np.float32)
        g.done = np.zeros(n, dtype=bool)
        g._fresh = np.zeros(0, dtype=np.int64)
    # 1. 出来上がっている行の近所に、増えた顔が入るか（増えた顔の行そのものは 2. で作る）
    fresh = g._fresh
    if len(fresh):
        g.done[fresh] = False
        FN = store.feats(fresh)
        old = np.where(g.done)[0]
        for a in range(0, len(old), 4096):
            if stop is not None and stop.is_set():
                raise InterruptedError        # ここで止めたときは書き残さない（次に同じことをやり直す）
            rr = old[a:a + 4096]
            D = C.mdiff(metric, store.feats(rr), FN).astype(np.float32)
            bd2, bi2 = _merge_topk(g.nd[rr], g.nb[rr], D, fresh, K)
            g.nd[rr], g.nb[rr] = bd2, bi2
        g._fresh = np.zeros(0, dtype=np.int64)
        save_graph(g, store)
    # 2. まだの行を、区切りごとに作る（作りかけは書き残す）
    todo = np.where(~g.done)[0]
    total = len(todo)
    last = time.time()
    try:
        for a in range(0, total, GRAPH_CHUNK):
            rows = todo[a:a + GRAPH_CHUNK]
            bd, bi = _knn_rows(metric, store, rows, K, stop=stop)
            g.nd[rows], g.nb[rows] = bd, bi
            g.done[rows] = True
            eng._graph_work += len(rows)
            if progress:
                progress("近所の表", min(a + GRAPH_CHUNK, total), total)
            if time.time() - last > GRAPH_SAVE_S:
                save_graph(g, store)
                last = time.time()
    except InterruptedError:
        save_graph(g, store)
        raise
    g.nb[~np.isfinite(g.nd)] = -1
    g.sig = sig
    save_graph(g, store)
    eng.graph = g
    return g


# --------------------------------------------------------------------------
# 名前（確定・否）と、手がかりの一式
# --------------------------------------------------------------------------

class Labels:
    """顔ごとの名前。CV で一部を隠すときは copy して書き換える。"""

    def __init__(self, n: int, C_: int):
        self.n, self.C = n, C_
        self.conf = np.full(n, -1, dtype=np.int64)     # 確定したキャラ（キャラの並びの番号）
        self.seen = np.zeros(n, dtype=bool)            # 「見た」確定
        self.rej_keys = np.zeros(0, dtype=np.int64)    # 否: 位置 * C + キャラ（並べてある）

    def copy(self) -> "Labels":
        L = Labels(self.n, self.C)
        L.conf, L.seen, L.rej_keys = self.conf.copy(), self.seen.copy(), self.rej_keys.copy()
        return L

    def rejected(self, pos: np.ndarray, ci: np.ndarray) -> np.ndarray:
        if not len(self.rej_keys):
            return np.zeros(np.broadcast(pos, ci).shape, dtype=bool)
        k = np.asarray(pos, dtype=np.int64) * self.C + np.asarray(ci, dtype=np.int64)
        idx = np.searchsorted(self.rej_keys, k)
        idx = np.minimum(idx, len(self.rej_keys) - 1)
        return (self.rej_keys[idx] == k) & (np.asarray(pos) >= 0)


class Ctx:
    """判定 1 回分の材料。"""
    pass


def load_ctx(con, eng, cv_mask=None) -> Ctx:
    """判定の材料を集める（モデル・顔の特徴・名前・素性・特徴）。"""
    eng.ensure(con)
    x = Ctx()
    x.store, x.metric, x.base = eng.store, eng.metric, eng.base
    store = x.store
    n = len(store.ids)
    chars = {r[0]: r for r in con.execute(
        "SELECT id, name, COALESCE(star,0), audit FROM c_characters ORDER BY id")}
    x.cids = sorted(chars)
    x.names = {c: chars[c][1] for c in x.cids}
    x.cindex = {c: i for i, c in enumerate(x.cids)}
    Cn = x.C = len(x.cids)
    x.star = np.array([bool(chars[c][2]) for c in x.cids], dtype=bool)
    x.pending = np.array([chars[c][3] == "pending" for c in x.cids], dtype=bool)
    L = Labels(n, Cn)
    for iid, cid, how in con.execute(
            "SELECT instance_id, character_id, how FROM c_assign WHERE state='confirmed'"):
        p = store.pos.get(int(iid))
        ci = x.cindex.get(cid)
        if p is None or ci is None:
            continue
        L.conf[p] = ci
        L.seen[p] = (how == "seen")
    keys = []
    for iid, cid in con.execute("SELECT instance_id, character_id FROM c_reject"):
        p = store.pos.get(int(iid))
        ci = x.cindex.get(cid)
        if p is not None and ci is not None:
            keys.append(p * Cn + ci)
    L.rej_keys = np.unique(np.asarray(keys, dtype=np.int64))
    x.labels = L
    # 1 人の絵か（v3.0 は 1 人の絵の素性だけを使う。何人もいる絵は v3.1 で絵ごとに決める）
    x.solo = store.solo.copy()
    # 素性 1: 差し替えの記録（その絵を「誰に」したか）
    byname = {v: k for k, v in x.names.items()}
    x.lin_img = {}
    for im, to in con.execute("SELECT image_id, to_chara FROM lineage WHERE kind='source' "
                              "AND to_chara IS NOT NULL"):
        ci = x.cindex.get(byname.get(to))
        if ci is not None:
            x.lin_img[int(im)] = ci
    # 素性 2: 決めた注文
    x.order_of_img = {}
    x.decided = {}
    for im, sig in con.execute("SELECT image_id, sig FROM c_image_order WHERE sig IS NOT NULL"):
        x.order_of_img[int(im)] = sig
    for sig, chs in con.execute("SELECT sig, chars FROM c_orders"):
        try:
            lst = [x.cindex.get(int(c)) for c in json.loads(chs)]
        except Exception:
            continue
        if lst and all(c is not None for c in lst):
            x.decided[sig] = lst
    # 素性 4: キャラ LoRA（手で持たせたもの＋台帳から推し量ったもの）
    aux = C._row_aux(con, eng)
    x.sig_id, x.sigs, x.lset_id, x.lsets = aux["sig_id"], aux["sigs"], aux["lset_id"], aux["lsets"]
    x.manual_lora = {}
    try:
        for cid, lora in con.execute("SELECT character_id, lora FROM c_lora WHERE lora IS NOT NULL "
                                     "AND lora<>''"):
            if cid in x.cindex:
                x.manual_lora[str(lora)] = x.cindex[cid]
    except Exception:
        pass
    # 特徴（traits）
    tsig = T.Table.signature(con)
    tc = getattr(eng, "_traits", None)
    if tc is None or tc[0] is not store or tc[1] != tsig:
        eng._traits = (store, tsig, T.Table.load(con, store))
    x.traits = eng._traits[2]
    x.graph = getattr(eng, "graph", None)
    if x.graph is not None and x.graph.sig != graph_signature(store, x.graph.K):
        x.graph = None
    x.cache = eng.cache
    x.cap = int(C.settings().get("exemplar_cap") or 400)
    x.use_crowd = bool(_set("use_crowd", False))
    x.use_traits = bool(_set("use_traits", False))
    x.use_learned = bool(_set("use_learned", False))
    x.need = int(_set("crowd_need", 2))
    x.target = float(_set("target_mix", 0.02))
    return x


def exemplar_mask(x: Ctx, L: Labels) -> np.ndarray:
    """見本になる顔: 見た確定。洗い直しの済んでいない子は確定ぜんぶ（確認待ちどまりにする前提）。"""
    m = (L.conf >= 0) & L.seen
    if x.pending.any():
        m |= (L.conf >= 0) & x.pending[np.maximum(L.conf, 0)]
    return m


def char_loras(x: Ctx, L: Labels) -> dict:
    """ほぼ特定のキャラでしか使っていない LoRA（確定した 1 人の絵から）。手で持たせたものを優先。"""
    per: dict = {}
    P = np.where((L.conf >= 0) & x.solo & (x.lset_id >= 0))[0]
    for p in P:
        for name in x.lsets[x.lset_id[p]]:
            per.setdefault(name, Counter())[int(L.conf[p])] += 1
    out = {}
    for name, cnt in per.items():
        tot = sum(cnt.values())
        ci, c = cnt.most_common(1)[0]
        if tot >= 10 and c / tot >= 0.9:
            out[name] = ci
    out.update(x.manual_lora)
    return out


def lora_char(x: Ctx, rows: np.ndarray, cl: dict) -> np.ndarray:
    lset_char = np.full(len(x.lsets) + 1, -1, dtype=np.int64)
    for j, names in enumerate(x.lsets):
        cs = {cl[nm] for nm in names if nm in cl}
        if len(cs) == 1:
            lset_char[j] = cs.pop()
    lid = x.lset_id[rows].copy()
    lid[(lid < 0) | ~x.solo[rows]] = len(x.lsets)
    return lset_char[lid]


_VETO: dict = {}


def words_veto(x: Ctx, L: Labels, ex: np.ndarray) -> np.ndarray:
    """(特徴語の書き方の種類 + 1) × キャラ: プロンプトの特徴語が、その子の書き分けと食い違うか。
    書き分け（profile）が同じなら、前に作った列を使い回す。"""
    V = np.zeros((len(x.sigs) + 1, max(x.C, 1)), dtype=bool)
    if id(x.sigs) != _VETO.get("_sigs"):
        _VETO.clear()
        _VETO["_sigs"] = id(x.sigs)
    for ci in range(x.C):
        lst = [x.sigs[x.sig_id[p]] for p in np.where((L.conf == ci) & x.solo)[0] if x.sig_id[p] >= 0]
        prof = C.build_profile(lst)
        if prof:
            key = json.dumps(prof, sort_keys=True, default=str)
            col = _VETO.get(key)
            if col is None:
                col = np.array([bool(C.conflicts(prof, w)) for w in x.sigs], dtype=bool)
                _VETO[key] = col
                while len(_VETO) > 400:
                    _VETO.pop(next(k for k in _VETO if k != "_sigs"))
            V[:-1, ci] = col
    return V


def provenance(x: Ctx, rows: np.ndarray, hide_orders=None) -> tuple[np.ndarray, np.ndarray]:
    """強い素性（差し替えの記録・決めた注文）。(キャラ, 種類 1=記録 2=注文)。1 人の絵だけ。"""
    P = np.full(len(rows), -1, dtype=np.int64)
    K = np.zeros(len(rows), dtype=np.int8)
    for k, p in enumerate(rows):
        if not x.solo[p]:
            continue
        im = int(x.store.image[p])
        ci = x.lin_img.get(im)
        if ci is not None:
            P[k], K[k] = ci, 1
            continue
        sig = x.order_of_img.get(im)
        if sig is not None and (hide_orders is None or sig not in hide_orders):
            lst = x.decided.get(sig)
            if lst and len(lst) == 1:
                P[k], K[k] = lst[0], 2
    return P, K


# --------------------------------------------------------------------------
# 見た目: その他大勢と比べた近さ・特徴・色
# --------------------------------------------------------------------------

def crowd_check(x: Ctx, L: Labels, ex: np.ndarray, rows: np.ndarray, cand: np.ndarray):
    """近い順 K 枚の顔ぶれ。戻り値 (よい, 理由 0=よい 1=その他大勢のほうが近い 2=近所に別の子 3=否に近い,
    近所の見本の数, 最初の見本の順位)。"""
    g = x.graph
    b = len(rows)
    ok = np.ones(b, dtype=bool)
    why = np.zeros(b, dtype=np.int8)
    nex = np.zeros(b, dtype=np.int64)
    first = np.full(b, g.K if g is not None else 30, dtype=np.int64)
    if g is None or not b:
        return ok, why, nex, first
    NB = g.nb[rows]
    valid = NB >= 0
    NBc = np.maximum(NB, 0)
    cc = cand[:, None]
    is_ex = valid & ex[NBc] & (L.conf[NBc] == cc)
    other = valid & (L.conf[NBc] >= 0) & (L.conf[NBc] != cc)
    rej = valid & L.rejected(NBc, np.broadcast_to(cc, NB.shape))
    cs = np.cumsum(is_ex, axis=1)
    nex = cs[:, -1]
    first = np.where(is_ex.any(axis=1), is_ex.argmax(axis=1), g.K)
    need = x.need
    reach = (cs >= need).any(axis=1)
    kneed = np.where(reach, (cs >= need).argmax(axis=1), g.K - 1)
    upto = np.arange(g.K)[None, :] <= kneed[:, None]
    bad_o = (other & upto).any(axis=1)
    bad_r = (rej & upto).any(axis=1)
    why[~reach] = 1
    why[reach & bad_o] = 2
    why[reach & ~bad_o & bad_r] = 3
    ok = why == 0
    return ok, why, nex, first


COLOR_CAP = 400            # 色の見本も、1 人あたりこの数までにする（v2 と同じ。全部だと見本の数の 2 乗の大きさになる）


def color_info(x: Ctx, ex_rows_by_char: dict) -> tuple[dict, dict]:
    """見本の顔どうしの色の近さ（ふだんの範囲）。
    見本が多い子は 400 枚に間引いてから測る（v3.0.0 は間引かずに全部の組を一度に作っていたため、
    確定が 1 万枚をこえる子で何十 GB ものメモリを使っていた）。"""
    store = x.store
    col_ex, col_tau = {}, {}
    for ci, ps in ex_rows_by_char.items():
        ps = np.asarray([int(p) for p in ps if store.has_col[p]], dtype=np.int64)
        if len(ps) < 10:
            continue
        if len(ps) > COLOR_CAP:
            rng = np.random.default_rng(int(x.cids[ci]) if ci < len(x.cids) else ci)
            ps = np.sort(rng.choice(ps, COLOR_CAP, replace=False))
        X = store.Xcol[ps].astype(np.float32)
        sq = (X * X).sum(1)
        D = np.sqrt(np.maximum(sq[:, None] + sq[None, :] - 2.0 * (X @ X.T), 0))
        np.fill_diagonal(D, np.inf)
        col_ex[ci] = X
        col_tau[ci] = float(np.percentile(C._robust(D, 3), 95))
    return col_ex, col_tau


def color_ratio(x: Ctx, rows: np.ndarray, ci: int, col_ex: dict, col_tau: dict) -> np.ndarray:
    """色の遠さ ÷ ふだんの範囲（1 を超えると色が違う）。測れない顔は 0。"""
    out = np.zeros(len(rows), dtype=np.float32)
    if ci not in col_ex or not len(rows):
        return out
    has = x.store.has_col[rows]
    if not has.any():
        return out
    Xq = x.store.Xcol[rows[has]]
    E = col_ex[ci]
    d2 = (Xq * Xq).sum(1)[:, None] + (E * E).sum(1)[None, :] - 2.0 * (Xq @ E.T)
    dc = np.sqrt(np.maximum(d2, 0))
    k3 = np.partition(dc, min(2, dc.shape[1] - 1), axis=1)[:, :3].mean(axis=1)
    out[has] = k3 / max(col_tau[ci], 1e-6)
    return out


# --------------------------------------------------------------------------
# 1 回分の特徴（顔 × いちばん近いキャラ）を計算する。判定と CV の両方で使う。
# --------------------------------------------------------------------------

def features(x: Ctx, L: Labels, rows: np.ndarray, near: list, negmin: list, prep: dict,
             hide_orders=None) -> dict:
    """rows の顔について、判定に使う量をまとめて出す。
    near[ci] … 全部の顔（または rows）から、そのキャラの見本までの近い順 3 つ（(len, 3)）
    negmin[ci] … 否にした顔までのいちばん小さい差（無ければ None）"""
    Cn = x.C
    b = len(rows)
    INF = np.float32(np.inf)
    R = np.full((b, Cn), INF, dtype=np.float32)
    DN = np.full((b, Cn), INF, dtype=np.float32)      # need 枚目の見本までの差
    NR = np.full((b, Cn), INF, dtype=np.float32)
    n_ex = prep["n_ex"]
    for ci in range(Cn):
        if n_ex[ci] and near[ci] is not None:
            Tm = near[ci].astype(np.float32)
            kk = min(3, int(n_ex[ci]))
            R[:, ci] = Tm[:, :kk].mean(axis=1)
            nd_ = min(max(1, min(x.need, int(n_ex[ci]))), Tm.shape[1]) - 1
            DN[:, ci] = Tm[:, nd_]
        if negmin[ci] is not None:
            NR[:, ci] = negmin[ci]
    if len(L.rej_keys):
        rr, cc = np.nonzero(L.rejected(np.repeat(rows, Cn).reshape(b, Cn),
                                       np.broadcast_to(np.arange(Cn)[None, :], (b, Cn))))
        R[rr, cc] = INF
    sid = x.sig_id[rows].copy()
    sid[(sid < 0) | ~x.solo[rows]] = len(x.sigs)
    Vt = prep["Vsig"][sid, :Cn] if Cn else np.zeros((b, 0), dtype=bool)
    Rnv = np.where(Vt, INF, R)
    best = np.argmin(Rnv, axis=1) if Cn else np.zeros(b, dtype=np.int64)
    rb = Rnv[np.arange(b), best] if Cn else np.full(b, INF)
    second = np.partition(Rnv, 1, axis=1)[:, 1] if Cn > 1 else np.full(b, INF)
    best_all = np.argmin(R, axis=1) if Cn else np.zeros(b, dtype=np.int64)
    Lc = lora_char(x, rows, prep["char_lora"])
    P, PK = provenance(x, rows, hide_orders)
    out = {"rows": rows, "R": R, "Rnv": Rnv, "DN": DN, "NR": NR, "Vt": Vt, "best": best, "rb": rb,
           "second": second, "best_all": best_all, "L": Lc, "P": P, "PK": PK}
    # 見た目（いちばん近いキャラと、素性のキャラについて）
    ok_c = np.ones(b, dtype=bool)
    why_c = np.zeros(b, dtype=np.int8)
    nex = np.zeros(b, dtype=np.int64)
    first = np.full(b, 30, dtype=np.int64)
    tbad = np.zeros(b, dtype=bool)
    twhy: list = [None] * b
    cr = np.zeros(b, dtype=np.float32)
    ex = prep["ex"]
    if x.graph is not None:
        ok_c, why_c, nex, first = crowd_check(x, L, ex, rows, best)
    for ci in np.unique(best):
        idx = np.where(best == ci)[0]
        if prep["profiles"].get(int(ci)):
            bad, why = T.conflicts(x.traits, rows[idx], prep["profiles"][int(ci)],
                                   prep["mono_char"].get(int(ci), False))
            tbad[idx] = bad
            for k, w in zip(idx, why):
                twhy[k] = w
        cr[idx] = color_ratio(x, rows[idx], int(ci), prep["col_ex"], prep["col_tau"])
    out.update({"crowd_ok": ok_c, "crowd_why": why_c, "nex": nex, "first": first,
                "tbad": tbad, "twhy": twhy, "cr": cr})
    # 素性のキャラについての見た目の食い違い（いちばん近いキャラと違う行だけ計算し直す）
    ptb = np.zeros(b, dtype=bool)
    pcr = np.zeros(b, dtype=np.float32)
    pwhy: list = [None] * b
    hasP = P >= 0
    same = hasP & (P == best)
    ptb[same], pcr[same] = tbad[same], cr[same]
    for k in np.where(same)[0]:
        pwhy[k] = twhy[k]
    for ci in np.unique(P[hasP & ~same]):
        idx = np.where(hasP & ~same & (P == ci))[0]
        if prep["profiles"].get(int(ci)):
            bad, why = T.conflicts(x.traits, rows[idx], prep["profiles"][int(ci)],
                                   prep["mono_char"].get(int(ci), False))
            ptb[idx] = bad
            for k, w in zip(idx, why):
                pwhy[k] = w
        pcr[idx] = color_ratio(x, rows[idx], int(ci), prep["col_ex"], prep["col_tau"])
    out.update({"ptbad": ptb, "pcr": pcr, "pwhy": pwhy})
    return out


def prepare(x: Ctx, L: Labels) -> dict:
    """キャラごとの見本・書き分け・ふだんの特徴・色・LoRA（L の名前から）。"""
    ex = exemplar_mask(x, L)
    ex_rows = {ci: np.where(ex & (L.conf == ci))[0] for ci in range(x.C)}
    prep = {"ex": ex, "ex_rows": ex_rows,
            "n_ex": np.array([len(ex_rows[ci]) for ci in range(x.C)], dtype=np.int64)}
    prep["Vsig"] = words_veto(x, L, ex)
    prep["char_lora"] = char_loras(x, L)
    prep["profiles"] = {}
    prep["mono_char"] = {}
    for ci in range(x.C):
        rs = ex_rows[ci]
        prep["profiles"][ci] = T.profile(x.traits, rs) if (x.use_traits and len(rs)) else {}
        th = rs[x.traits.has[rs]] if len(rs) else rs
        prep["mono_char"][ci] = bool(len(th) >= 8 and x.traits.mono[th].mean() >= 0.5)
    prep["col_ex"], prep["col_tau"] = color_info(x, ex_rows)
    return prep


# --------------------------------------------------------------------------
# 決め方
# --------------------------------------------------------------------------

def decide(x: Ctx, F: dict, t_auto: np.ndarray, t_rev: np.ndarray, allow_look: np.ndarray,
           allow_any: np.ndarray, learned: dict | None = None) -> tuple:
    """特徴（features の戻り値）から、自動／確認待ち／なし と理由を決める。
    allow_look[ci] … 見た目で自動にしてよい子（洗い直し済み・線が引けた）
    allow_any[ci]  … 素性で自動にしてよい子（洗い直し済み）
    戻り値: (キャラの番号, 状態 0/1 自動/2 確認待ち, 理由の文字)"""
    rows = F["rows"]
    b = len(rows)
    Cn = x.C
    c_out = np.full(b, -1, dtype=np.int64)
    state = np.zeros(b, dtype=np.int8)
    reason: list = [None] * b
    if not Cn or not b:
        return c_out, state, reason
    INF = np.float32(np.inf)
    rr = np.arange(b)
    best, rb = F["best"], F["rb"]
    Rnv, R, NR = F["Rnv"], F["R"], F["NR"]
    close_all = Rnv <= t_auto[None, :]
    n_close = close_all.sum(axis=1)
    near_neg = NR[rr, best] <= R[rr, best]
    s_ok = F["DN"][rr, best] <= t_auto[best]
    crowd_ok = F["crowd_ok"] if x.use_crowd else np.ones(b, dtype=bool)
    trait_ok = ~F["tbad"] if x.use_traits else np.ones(b, dtype=bool)
    color_ok = F["cr"] <= 1.0
    close = rb <= t_auto[best]
    Lc, P, PK = F["L"], F["P"], F["PK"]
    if learned:
        lk = np.zeros(b, dtype=bool)
        sc = learned_scores(x, F, learned)
        for ci, m in learned.items():
            sel = best == ci
            close[sel] = sc[sel] >= m["thr"]
            s_ok[sel] = True
            lk[sel] = True
    look_ok = close & s_ok & ~near_neg & crowd_ok & trait_ok & color_ok & \
        ((n_close <= 1) | learned_mask(learned, best))
    prov_conf = (Lc >= 0) & (Lc != best)

    # A. 強い素性（差し替えの記録・決めた注文）
    hasP = P >= 0
    Pi = np.maximum(P, 0)
    p_trait = F["ptbad"] if x.use_traits else np.zeros(b, dtype=bool)
    p_color = F["pcr"] > 1.0
    look_says_other = look_ok & (best != P)
    p_bad = p_trait | p_color | look_says_other | F["Vt"][rr, Pi]
    sel = hasP & ~p_bad & allow_any[Pi]
    c_out[sel], state[sel] = P[sel], 1
    for k in np.where(sel)[0]:
        reason[k] = REASON_LINEAGE if PK[k] == 1 else REASON_ORDER
    sel2 = hasP & ~sel
    c_out[sel2], state[sel2] = P[sel2], 2
    for k in np.where(sel2)[0]:
        what = "記録" if PK[k] == 1 else "注文"
        if not allow_any[P[k]]:
            reason[k] = "洗い直し待ち"
        elif p_trait[k]:
            reason[k] = f"{what}と特徴が違う（{T.why_label(F['pwhy'][k])}）"
        else:
            reason[k] = f"{what}と見た目が食い違う"

    # B. 見た目でいちばん近い子
    rest = ~hasP
    cand = rest & np.isfinite(rb) & (rb <= t_rev[best])
    auto = cand & look_ok & ~prov_conf & allow_look[best]
    c_out[auto], state[auto] = best[auto], 1
    rv = cand & ~auto
    c_out[rv], state[rv] = best[rv], 2
    crowd_why = F["crowd_why"]
    for k in np.where(rv)[0]:
        ci = best[k]
        if x.pending[ci]:
            r = "洗い直し待ち"
        elif n_close[k] >= 2 and not (learned and ci in learned):
            r = "複数のキャラに近い"
        elif near_neg[k]:
            r = "否に近い"
        elif Lc[k] >= 0 and Lc[k] != ci:
            r = "LoRAと食い違う"
        elif x.use_traits and F["tbad"][k]:
            r = f"特徴が違う（{T.why_label(F['twhy'][k])}）"
        elif x.use_crowd and not crowd_ok[k]:
            r = {1: "その他大勢のほうが近い", 2: "近所に別の子", 3: "否に近い"}.get(int(crowd_why[k]), "近所に別の子")
        elif not color_ok[k]:
            r = "色が違う"
        elif not close[k]:
            r = "やや遠い"
        elif not s_ok[k]:
            r = "見本が少ない"
        elif not allow_look[ci]:
            r = "測れない子"
        else:
            r = "やや遠い"
        reason[k] = r

    # C. LoRA だけ・特徴語の食い違い（見た目ではどの子にも近くない）
    zero = rest & ~cand
    l = np.maximum(Lc, 0)
    lora_only = zero & (Lc >= 0) & np.isfinite(R[rr, l]) & (R[rr, l] <= t_rev[l]) & \
        ~(NR[rr, l] <= R[rr, l]) & ~F["Vt"][rr, l]
    c_out[lora_only], state[lora_only] = Lc[lora_only], 2
    for k in np.where(lora_only)[0]:
        reason[k] = "LoRAだけ"
    ba = F["best_all"]
    ra = R[rr, ba]
    wv = zero & ~lora_only & np.isfinite(ra) & (ra <= t_auto[ba])
    c_out[wv], state[wv] = ba[wv], 2
    for k in np.where(wv)[0]:
        reason[k] = "特徴語が食い違う"
    return c_out, state, reason


def learned_mask(learned, best) -> np.ndarray:
    if not learned:
        return np.zeros(len(best), dtype=bool)
    return np.isin(best, np.array(list(learned), dtype=np.int64))


# --------------------------------------------------------------------------
# 学んだ物差し（★ の子で、見本と否が十分あるとき）
# --------------------------------------------------------------------------

def feat_matrix(x: Ctx, F: dict) -> np.ndarray:
    """学んだ物差しに渡す量（顔 × 12）。"""
    b = len(F["rows"])
    rr = np.arange(b)
    best = F["best"]
    a = max(float(x.base["auto"]), 1e-6)
    R = F["Rnv"][rr, best]
    DN = F["DN"][rr, best]
    sec = F["second"]
    NR = F["NR"][rr, best]
    K = x.graph.K if x.graph is not None else 30
    clip = lambda v, hi: np.clip(np.where(np.isfinite(v), v, hi), 0, hi)
    Lc = F["L"]
    cols = [
        clip(R / a, 3), clip(DN / a, 3), clip((sec - R) / a, 2), clip(NR / a, 3),
        F["nex"] / K, (F["crowd_why"] > 1).astype(np.float32), F["first"] / K,
        F["tbad"].astype(np.float32), clip(F["cr"], 3),
        ((Lc >= 0) & (Lc == best)).astype(np.float32), ((Lc >= 0) & (Lc != best)).astype(np.float32),
        np.ones(b, dtype=np.float32),
    ]
    return np.stack([np.asarray(c, dtype=np.float32) for c in cols], axis=1)


def fit_logistic(X: np.ndarray, y: np.ndarray, lam: float = 1.0, iters: int = 30) -> dict:
    """ロジスティック回帰（ニュートン法・L2）。何度やっても同じ答えになる。"""
    mu = X.mean(axis=0)
    sd = X.std(axis=0)
    sd[sd < 1e-6] = 1.0
    mu[-1], sd[-1] = 0.0, 1.0
    Z = (X - mu) / sd
    w = np.zeros(Z.shape[1])
    reg = np.full(Z.shape[1], lam)
    reg[-1] = 0.0
    for _ in range(iters):
        p = 1 / (1 + np.exp(-np.clip(Z @ w, -30, 30)))
        g = Z.T @ (p - y) + reg * w
        H = (Z * (p * (1 - p))[:, None]).T @ Z + np.diag(reg + 1e-6)
        step = np.linalg.solve(H, g)
        w -= step
        if np.abs(step).max() < 1e-6:
            break
    return {"w": w.tolist(), "mu": mu.tolist(), "sd": sd.tolist()}


def apply_logistic(m: dict, X: np.ndarray) -> np.ndarray:
    Z = (X - np.asarray(m["mu"])) / np.asarray(m["sd"])
    return 1 / (1 + np.exp(-np.clip(Z @ np.asarray(m["w"]), -30, 30)))


def learned_scores(x: Ctx, F: dict, learned: dict) -> np.ndarray:
    X = feat_matrix(x, F)
    out = np.zeros(len(F["rows"]), dtype=np.float64)
    for ci, m in learned.items():
        sel = F["best"] == ci
        if sel.any():
            out[sel] = apply_logistic(m["model"], X[sel])
    return out


# --------------------------------------------------------------------------
# 手持ちで測る（5 つに分けて 4 つで判定、残り 1 つで答え合わせ）
# --------------------------------------------------------------------------

def _fold_of(x: Ctx, rows: np.ndarray) -> np.ndarray:
    """同じ注文（無ければ同じ絵）は同じ組に入れる（よく似た絵が両方にあると、甘く出るため）。"""
    out = np.empty(len(rows), dtype=np.int64)
    for k, p in enumerate(rows):
        im = int(x.store.image[p])
        key = x.order_of_img.get(im) or f"img{im}"
        out[k] = int(hashlib.blake2b(key.encode(), digest_size=4).hexdigest(), 16) % FOLDS
    return out


def _cap_rows(x: Ctx, ps: np.ndarray, pool: np.ndarray | None, seed: int) -> np.ndarray:
    """見本が多すぎるときに間引く。全部の見本で間引いたもの（pool。判定と同じ顔ぶれ）があれば、
    その中から使う（組ごとに間引き直すと遅いため）。"""
    if len(ps) <= x.cap:
        return ps
    if pool is not None and len(pool):
        sub = np.intersect1d(ps, pool)
        if len(sub) >= min(x.cap // 2, len(ps)):
            return sub
    rng = np.random.default_rng(seed)
    return np.sort(rng.choice(ps, x.cap, replace=False))


def _near_for(x: Ctx, rows: np.ndarray, ex_rows: dict, rej_rows: dict, pools: dict | None = None):
    """rows から、各キャラの見本（間引いたもの）までの近い順 3 つと、否までのいちばん小さい差。"""
    metric, store = x.metric, x.store
    near, negmin = [], []
    FR = store.feats(rows)
    pools = pools or {}
    for ci in range(x.C):
        ps = ex_rows.get(ci, np.zeros(0, dtype=np.int64))
        if len(ps) > x.cap:
            ps = _cap_rows(x, ps, pools.get(("ex", ci)), x.cids[ci])
        if len(ps):
            D = C.mdiff(metric, FR, store.feats(ps)).astype(np.float32)
            # 自分自身は見本から除く（CV では起きないが、念のため）
            same = rows[:, None] == ps[None, :]
            D[same] = np.inf
            k = min(3, D.shape[1])
            part = np.partition(D, k - 1, axis=1)[:, :k] if D.shape[1] > k else D.copy()
            part.sort(axis=1)
            T3 = np.full((len(rows), 3), np.inf, dtype=np.float32)
            T3[:, :k] = part
            near.append(T3)
        else:
            near.append(None)
        rs = rej_rows.get(ci, np.zeros(0, dtype=np.int64))
        if len(rs) > x.cap:
            rs = _cap_rows(x, rs, pools.get(("neg", ci)), 100000 + x.cids[ci])
        if len(rs):
            D = C.mdiff(metric, FR, store.feats(rs)).astype(np.float32)
            D[rows[:, None] == rs[None, :]] = np.inf
            negmin.append(D.min(axis=1))
        else:
            negmin.append(None)
    return near, negmin


def _all_seen(L: Labels) -> Labels:
    L2 = L.copy()
    L2.seen = L2.conf >= 0
    return L2


def _rej_rows(x: Ctx, L: Labels) -> dict:
    out: dict = {}
    if len(L.rej_keys):
        pos, ci = np.divmod(L.rej_keys, x.C)
        for c in np.unique(ci):
            out[int(c)] = np.sort(pos[ci == c])
    return out


def crossval(x: Ctx, labels: str = "seen", modes=("base",), progress=None, exemplars: str | None = None) -> dict:
    """手持ちの確定と否で、判定の答え合わせをする。
    labels: 答えにする確定。"seen"（見た確定だけ。v3）/ "all"（確定ぜんぶ。洗い直しの前）
    exemplars: 見本にする確定。省くと labels と同じ。"all" にすると前の版（確定ぜんぶが見本）の形
    （決め方を変えても、答え（物差し）は同じにして比べる）
    戻り値: {"faces": 答え合わせした顔の特徴, ...}。線は choose_lines で引く。"""
    exemplars = exemplars or labels
    L0 = x.labels
    if labels == "all":
        lab_mask = L0.conf >= 0
    else:
        lab_mask = (L0.conf >= 0) & L0.seen
    rej_pos = np.unique(np.divmod(L0.rej_keys, max(x.C, 1))[0]) if len(L0.rej_keys) else np.zeros(0, np.int64)
    held_all = np.union1d(np.where(lab_mask)[0], rej_pos).astype(np.int64)
    if not len(held_all) or not x.C:
        return {"n": 0, "F": None}
    fold = _fold_of(x, held_all)
    # 間引きの顔ぶれ（全部の名前で間引いたもの）。組ごとには、その中から使う
    pools = {}
    prep0 = prepare(x, L0 if exemplars != "all" else _all_seen(L0))
    rej0 = _rej_rows(x, L0)
    for ci, cid in enumerate(x.cids):
        e = prep0["ex_rows"][ci]
        if len(e) > x.cap:
            pools[("ex", ci)] = x.cache.subset(x.metric, x.store, ("ex3", cid), e, x.cap, seed=cid)
        r_ = rej0.get(ci, np.zeros(0, np.int64))
        if len(r_) > x.cap:
            pools[("neg", ci)] = x.cache.subset(x.metric, x.store, ("neg", cid), r_, x.cap, seed=100000 + cid)
    parts = []
    for f in range(FOLDS):
        held = held_all[fold == f]
        if not len(held):
            continue
        L = L0.copy()
        # 答え合わせの組の名前を隠す（確定も否も）
        L.conf[held] = -1
        L.seen[held] = False
        if len(L.rej_keys):
            keep = ~np.isin(np.divmod(L.rej_keys, x.C)[0], held)
            L.rej_keys = L.rej_keys[keep]
        if exemplars == "all":
            L.seen = L.conf >= 0            # 確定ぜんぶを見本にする（洗い直しの前・前の版の形）
        hide = {x.order_of_img.get(int(x.store.image[p])) for p in held} - {None}
        prep = prepare(x, L)
        near, negmin = _near_for(x, held, prep["ex_rows"], _rej_rows(x, L), pools)
        F = features(x, L, held, near, negmin, prep, hide_orders=hide)
        F["truth"] = L0.conf[held]
        F["rej_keys_truth"] = L0.rej_keys
        F["fold"] = np.full(len(held), f)
        parts.append(F)
        if progress:
            progress("手持ちで測る", f + 1, FOLDS)
    if not parts:
        return {"n": 0, "F": None}
    keys = [k for k in parts[0] if isinstance(parts[0][k], np.ndarray)]
    F = {k: np.concatenate([p[k] for p in parts]) for k in keys if k != "rej_keys_truth"}
    for k in ("twhy", "pwhy"):
        F[k] = sum((p[k] for p in parts), [])
    F["rej_keys_truth"] = L0.rej_keys
    return {"n": int(len(F["rows"])), "F": F, "labels": labels}


def _truth_sets(x: Ctx, F: dict, ci: int, labels: str):
    """答え合わせの顔のうち、その子（本人）と、その子ではない顔。"""
    rows, truth = F["rows"], F["truth"]
    L0 = x.labels
    if labels == "all":
        pos = truth == ci
    else:
        pos = (truth == ci) & L0.seen[rows]
    rej_c = L0.rejected(rows, np.full(len(rows), ci))
    other = (truth >= 0) & (truth != ci)
    if labels != "all":
        other &= L0.seen[rows]
    neg = (other | rej_c) & ~pos
    return pos, neg


def choose_lines(x: Ctx, cv: dict, target: float | None = None, learned_on: bool = False) -> dict:
    """キャラごとに、手持ちで測った混入の見込みが目標以下になる、いちばん緩い線を引く。"""
    target = x.target if target is None else target
    base_a = float(x.base["auto"])
    base_r = float(x.base["review"])
    per = {}
    F = cv.get("F")
    labels = cv.get("labels", "seen")
    for ci in range(x.C):
        rec = {"auto": None, "review": base_r, "measurable": False, "why": "",
               "n_pos": 0, "n_neg": 0, "mix": None, "miss": None, "tp": 0, "fp": 0, "learned": False}
        per[ci] = rec
        if x.pending[ci]:
            rec["why"] = "洗い直し待ち"
            continue
        if F is None:
            rec["why"] = "測れません（見本が足りません）"
            continue
        pos, neg = _truth_sets(x, F, ci, labels)
        rec["n_pos"], rec["n_neg"] = int(pos.sum()), int(neg.sum())
        if rec["n_pos"] < MIN_POS or rec["n_neg"] < MIN_NEG:
            rec["why"] = "測れません（見た確定 %d 枚・ちがう顔 %d 枚。%d 枚・%d 枚は要ります）" % (
                rec["n_pos"], rec["n_neg"], MIN_POS, MIN_NEG)
            continue
        rec["measurable"] = True
        sweep = _sweep(x, F, ci, pos, neg, base_a, learned_on)
        rec.update(sweep["rec"])
        # 線を引く: 混入が目標以下で、本人がいちばん多く入る線
        ok = [s for s in sweep["grid"] if s["mix"] <= target and s["tp"] >= MIN_TP]
        if not ok:
            rec["auto"] = None
            rec["why"] = "目標の混入まで下げられません（見た目では自動にしません）"
            if sweep["grid"]:
                g0 = min(sweep["grid"], key=lambda s: s["mix"])
                rec.update({"mix": g0["mix"], "miss": g0["miss"], "tp": g0["tp"], "fp": g0["fp"]})
            continue
        # 本人がほぼ全部（99%）入る中で、いちばん厳しい線（本人の外側へ線を広げても、
        # 手持ちでは測れないそっくりさんを拾うだけなので）
        top = max(s["tp"] for s in ok)
        g = min((s for s in ok if s["tp"] >= 0.99 * top), key=lambda s: s["t"] if not sweep.get("learned") else -s["t"])
        rec.update({"auto": float(g["t"]), "mix": g["mix"], "miss": g["miss"], "tp": g["tp"], "fp": g["fp"],
                    "why": "手持ちで測った線" + ("（学んだ物差し）" if sweep.get("learned") else "")})
        # 1 人の絵と、何人もいる絵に分けた見込み（仕様 2.4）
        a = sweep["auto_at"](g["t"])
        solo = x.solo[F["rows"]]
        for name, m in (("solo", solo), ("multi", ~solo)):
            tp = int((a & pos & m).sum())
            fp = int((a & neg & m).sum())
            npos = int((pos & m).sum())
            rec[name] = {"tp": tp, "fp": fp, "n_pos": npos, "n_neg": int((neg & m).sum()),
                         "mix": round(fp / max(tp + fp, 1), 4) if (tp + fp) else None,
                         "miss": round(1 - tp / npos, 4) if npos else None}
        if sweep.get("learned"):
            rec["learned"] = True
            rec["model"] = sweep["model"]
            rec["thr"] = float(g["t"])
    return per


def _sweep(x: Ctx, F: dict, ci: int, pos: np.ndarray, neg: np.ndarray, base_a: float,
           learned_on: bool) -> dict:
    """線（t）を動かしたときの、本人の入り方（tp）と別人の入り方（fp）。"""
    rr = np.arange(len(F["rows"]))
    best = F["best"]
    R = F["Rnv"][rr, best]
    DN = F["DN"][rr, best]
    s = np.maximum(R, DN)
    NR = F["NR"][rr, best]
    Rall = F["Rnv"]
    other_close = (Rall <= base_a).sum(axis=1) >= 2
    gates = ~(NR <= F["R"][rr, best]) & ~other_close & (F["cr"] <= 1.0)
    if x.use_crowd:
        gates &= F["crowd_ok"]
    if x.use_traits:
        gates &= ~F["tbad"]
    Lc = F["L"]
    gates &= ~((Lc >= 0) & (Lc != best))
    # 強い素性での自動（線に依らない）
    P = F["P"]
    prov_auto = (P == ci)
    if x.use_traits:
        prov_auto &= ~F["ptbad"]
    prov_auto &= F["pcr"] <= 1.0
    prov_auto &= ~((best != ci) & (s <= base_a) & gates)
    cand = (best == ci) & gates & (P < 0)
    out = {"rec": {}, "grid": []}
    score = s
    hi_is_good = False
    if learned_on and x.star[ci]:
        sel = (best == ci) & (pos | neg)
        if (pos & sel).sum() >= 50 and (neg & sel).sum() >= 30:
            X = feat_matrix(x, F)
            y = pos.astype(np.float64)
            pr = np.zeros(len(rr))
            for f in range(FOLDS):
                tr = sel & (F["fold"] != f)
                te = sel & (F["fold"] == f)
                if tr.sum() < 20 or te.sum() == 0 or len(np.unique(y[tr])) < 2:
                    continue
                m = fit_logistic(X[tr], y[tr])
                pr[te] = apply_logistic(m, X[te])
            score = pr
            hi_is_good = True
            cand = (best == ci) & (P < 0) & ~(NR <= F["R"][rr, best])
            if x.use_crowd:
                cand &= F["crowd_ok"]
            out["learned"] = True
            out["model"] = fit_logistic(X[sel], y[sel])
    vals = np.unique(score[cand & (pos | neg)])
    if not hi_is_good:
        vals = vals[vals <= base_a]
        vals = np.concatenate([vals, [base_a]])
    else:
        vals = np.concatenate([[1.01], vals])
    npos = max(int(pos.sum()), 1)
    out["auto_at"] = lambda t: (cand & ((score >= t) if hi_is_good else (score <= t))) | prov_auto
    for t in vals:
        a = cand & ((score >= t) if hi_is_good else (score <= t))
        tp = int((a & pos).sum() + (prov_auto & pos & ~a).sum())
        fp = int((a & neg).sum() + (prov_auto & neg & ~a).sum())
        mix = fp / max(tp + fp, 1)
        out["grid"].append({"t": float(t), "tp": tp, "fp": fp, "mix": round(mix, 4),
                            "miss": round(1 - tp / npos, 4)})
    return out


# --------------------------------------------------------------------------
# 判定（全部の顔）
# --------------------------------------------------------------------------

def _cv_key(x: Ctx) -> str:
    """線を引き直すかどうかの目安（見た確定と否の数が 5% 以上変わったら引き直す）。"""
    L = x.labels
    parts = []
    for ci in range(x.C):
        ns = int(((L.conf == ci) & L.seen).sum())
        nr = int((np.divmod(L.rej_keys, x.C)[1] == ci).sum()) if len(L.rej_keys) else 0
        b = lambda v: int(round(math.log1p(v) / math.log(1.05)))
        parts.append(f"{x.cids[ci]}:{b(ns)}:{b(nr)}:{int(x.pending[ci])}:{int(x.star[ci])}")
    parts.append(f"{x.use_crowd}{x.use_traits}{x.use_learned}{x.target}{x.need}"
                 f"{x.graph is not None}")
    return hashlib.blake2b("|".join(parts).encode(), digest_size=12).hexdigest()


def lines_for(con, x: Ctx, progress=None, force: bool = False) -> dict:
    """キャラごとの線（前に測った結果が使えるならそれを使う）。"""
    key = _cv_key(x)
    saved = C.meta_get(con, "judge_lines") or {}
    if not force and saved.get("key") == key and saved.get("v") == VERSION:
        per = {}
        for cid_s, rec in (saved.get("per") or {}).items():
            ci = x.cindex.get(int(cid_s))
            if ci is not None:
                per[ci] = rec
        if len(per) == x.C:
            return per
    cv = crossval(x, "seen", progress=progress)
    per = choose_lines(x, cv, learned_on=x.use_learned)
    C.meta_set(con, "judge_lines", {"key": key, "v": VERSION, "at": time.time(),
                                    "per": {str(x.cids[ci]): r for ci, r in per.items()}})
    with con:
        for ci, r in per.items():
            con.execute("INSERT OR REPLACE INTO c_scores(character_id, mode, at, data) VALUES(?,?,?,?)",
                        (x.cids[ci], "cv", time.time(),
                         json.dumps({k: v for k, v in r.items() if k != "model"}, ensure_ascii=False)))
    return per


def classify(con, eng, progress=None, log=None) -> dict:
    """確定していない全ての顔について、自動 / 確認待ち / 未分類 を決め直す（v3）。"""
    t0 = time.time()
    eng.ensure(con, log=log)
    store = eng.store
    gen_at_start = eng.gen
    if bool(_set("use_crowd", False)):
        try:
            ensure_graph(con, eng, progress=progress)
        except Exception:
            pass
    else:
        try:
            ensure_graph(con, eng, build=False)
        except Exception:
            pass
    x = load_ctx(con, eng)
    try:
        C.label_ref_faces(con, eng)
    except Exception:
        pass
    L = x.labels
    stats = {"characters": x.C, "confirmed": int((L.conf >= 0).sum()), "auto": 0, "review": 0,
             "outliers": 0, "instances": int(len(store.ids)), "judge": "v3"}
    if not len(store.ids):
        C._write_machine_rows(con, [], [])
        stats["elapsed"] = time.time() - t0
        return stats
    prep = prepare(x, L)
    cache = eng.cache
    E_parts = []
    for ci, cid in enumerate(x.cids):
        ps = prep["ex_rows"][ci]
        E_parts.append(cache.subset(x.metric, store, ("ex3", cid), ps, x.cap, seed=cid))
    rej_rows = _rej_rows(x, L)
    neg_parts = [cache.subset(x.metric, store, ("neg", cid),
                              rej_rows.get(ci, np.zeros(0, np.int64)), x.cap, seed=100000 + cid)
                 for ci, cid in enumerate(x.cids)]
    near = cache.ensure(x.metric, store, "near", [(("v3", c), p) for c, p in zip(x.cids, E_parts)], 3,
                        progress=progress, stage="見本までの近さ")
    negmin = [None if v is None else v[:, 0]
              for v in cache.ensure(x.metric, store, "neg", list(zip(x.cids, neg_parts)), 1,
                                    progress=progress, stage="否にした顔までの近さ")]
    per = lines_for(con, x, progress=progress)
    base_a, base_r = float(x.base["auto"]), float(x.base["review"])
    t_auto = np.array([per[ci]["auto"] if per[ci].get("auto") is not None else base_a
                       for ci in range(x.C)], dtype=np.float32)
    t_rev = np.full(x.C, base_r, dtype=np.float32)
    allow_any = ~x.pending
    allow_look = allow_any & np.array([per[ci].get("auto") is not None for ci in range(x.C)], dtype=bool)
    learned = {ci: {"model": per[ci]["model"], "thr": per[ci]["thr"]} for ci in range(x.C)
               if x.use_learned and per[ci].get("learned") and per[ci].get("model")}
    # 1 人の絵の顔（v3.1 では、何人もいる絵は絵ごとにまとめて割り当てる）
    targets = np.where(L.conf < 0)[0]
    rows_out = []
    best_ci = np.full(len(store.ids), -1, dtype=np.int64)
    best_r = np.full(len(store.ids), np.inf, dtype=np.float32)
    best_ci[L.conf >= 0] = L.conf[L.conf >= 0]
    B = 16384
    done = 0
    multi_rows = []
    for a in range(0, len(targets), B):
        blk = targets[a:a + B]
        nb = [None if v is None else v[blk] for v in near]
        ng = [None if v is None else v[blk] for v in negmin]
        F = features(x, L, blk, nb, ng, prep)
        c_out, state, reason = decide(x, F, t_auto, t_rev, allow_look, allow_any, learned or None)
        ok = np.isfinite(F["rb"]) & (F["rb"] <= t_rev[F["best"]])
        best_ci[blk[ok]] = F["best"][ok]
        best_r[blk] = F["rb"]
        multi_rows.append((blk, F, c_out, state, reason))
        done += len(blk)
        if progress:
            progress("判定", done, len(targets))
    # 何人もいる絵は、絵ごとにまとめて割り当て直す（v3.1。同じ子は 1 枚に 1 回）
    try:
        import multi as M
        M.assign_images(con, x, multi_rows, t_auto, t_rev, allow_look, allow_any)
    except ImportError:
        pass
    for blk, F, c_out, state, reason in multi_rows:
        hit = np.where(state > 0)[0]
        R = F["R"]
        for k in hit:
            ci = int(c_out[k])
            sc = float(R[k, ci]) if np.isfinite(R[k, ci]) else float(base_r)
            other = np.delete(F["Rnv"][k], ci) if x.C > 1 else np.array([np.inf])
            om = float(other.min()) if len(other) else float("inf")
            mg = (om - sc) if np.isfinite(om) else None
            rows_out.append((int(store.ids[blk[k]]), x.cids[ci], "auto" if state[k] == 1 else "review",
                             sc, mg, reason[k]))
    # 確定の中で浮いている顔（v2 と同じ。公開値でも別人に見えるほど、ほかの確定から離れている顔）
    outliers = _outliers(x, eng, prep)
    w = C._write_machine_rows(con, rows_out, outliers)
    eng.best_ci, eng.best_r, eng.best_owner = best_ci, best_r, store
    eng.lines = per
    stats.update({"written": w, "auto": sum(1 for r in rows_out if r[2] == "auto"),
                  "review": sum(1 for r in rows_out if r[2] == "review"), "outliers": len(outliers),
                  "elapsed": round(time.time() - t0, 2), "stale": eng.gen != gen_at_start,
                  "graph": x.graph is not None})
    calib = {"base": x.base, "judge": "v3", "target": x.target,
             "use": {"crowd": x.use_crowd, "traits": x.use_traits, "learned": x.use_learned},
             "per": {x.cids[ci]: {"auto": float(t_auto[ci]) if allow_look[ci] else None,
                                  "review": float(t_rev[ci]), "why": per[ci].get("why"),
                                  "mix": per[ci].get("mix"), "miss": per[ci].get("miss"),
                                  "n_pos": per[ci].get("n_pos"), "n_neg": per[ci].get("n_neg"),
                                  "measurable": per[ci].get("measurable"),
                                  "learned": bool(per[ci].get("learned")),
                                  "color": round(prep["col_tau"][ci], 4) if ci in prep["col_tau"] else None}
                     for ci in range(x.C)}}
    eng.calib = calib
    C.meta_set(con, "chara_calib", calib)
    C.meta_set(con, "chara_last_classify", stats)
    con.commit()
    return stats


def _outliers(x: Ctx, eng, prep: dict) -> list:
    store, metric = x.store, x.metric
    L = x.labels
    line_out = float(x.base["review"])
    found_all = []
    ocache = eng.cache.outl
    for ci, cid in enumerate(x.cids):
        ps = np.where(L.conf == ci)[0]
        E = prep["ex_rows"][ci]
        if len(E) > x.cap:
            E = eng.cache.subset(metric, store, ("ex3", cid), E, x.cap, seed=cid)
        if len(ps) < 10 or len(E) < 6:
            continue
        key = (C._poskey(ps), C._poskey(E), line_out, "v3")
        hit = ocache.get(cid)
        if hit and hit[0] == key:
            found_all += hit[1]
            continue
        found = []
        ex_set = {int(v): j for j, v in enumerate(E)}
        FE = store.feats(E)
        for a in range(0, len(ps), 4096):
            chunk = ps[a:a + 4096]
            D = C.mdiff(metric, store.feats(chunk), FE)
            for r, p in enumerate(chunk):
                j = ex_set.get(int(p))
                if j is not None:
                    D[r, j] = np.inf
            rr_ = C._robust(D, 3)
            found += [int(store.ids[chunk[r]]) for r in np.where(rr_ > line_out)[0]]
        ocache[cid] = (key, found)
        found_all += found
    return found_all


# --------------------------------------------------------------------------
# 成績表・入った理由の内訳・診断
# --------------------------------------------------------------------------

MODES = (
    ("v2", "確定ぜんぶが見本（前の版の見本の選び方）"),
    ("base", "v3 の土台（見た確定だけが見本・線は手持ちで測る・素性）"),
    ("crowd", "＋その他大勢と比べる"),
    ("traits", "＋絵から読んだ特徴"),
    ("all", "＋その他大勢＋特徴＋学んだ物差し（★）"),
)


def _with_mode(x: Ctx, mode: str) -> Ctx:
    y = Ctx()
    y.__dict__.update(x.__dict__)
    y.use_crowd = mode in ("crowd", "all")
    y.use_traits = mode in ("traits", "all")
    y.use_learned = mode == "all"
    if mode == "v2":
        y.use_crowd = y.use_traits = y.use_learned = False
    return y


def scorecard(con, eng, modes=("current",), labels: str | None = None, progress=None) -> dict:
    """成績表。キャラごと・全体で、混入の見込み・取りこぼしの見込み・根拠の数。"""
    x = load_ctx(con, eng)
    if x.graph is None:
        try:
            ensure_graph(con, eng, build=False)
            x.graph = getattr(eng, "graph", None)
        except Exception:
            pass
    has_seen = bool(((x.labels.conf >= 0) & x.labels.seen).sum() >= MIN_POS)
    labels = labels or ("seen" if has_seen else "all")
    out = {"at": time.time(), "labels": labels, "target": x.target, "modes": {}, "chars": []}
    for mode in modes:
        y = x if mode == "current" else _with_mode(x, mode)
        if mode == "v2":
            y.pending = np.zeros(x.C, dtype=bool)
            cv = crossval(y, labels, progress=progress, exemplars="all")
        else:
            if labels == "all":
                y.pending = np.zeros(x.C, dtype=bool)
            cv = crossval(y, labels, progress=progress)
        per = choose_lines(y, cv, learned_on=y.use_learned)
        tot_tp = sum(r.get("tp") or 0 for r in per.values() if r.get("auto") is not None)
        tot_fp = sum(r.get("fp") or 0 for r in per.values() if r.get("auto") is not None)
        tot_pos = sum(r.get("n_pos") or 0 for r in per.values() if r.get("measurable"))
        out["modes"][mode] = {
            "per": {str(x.cids[ci]): {k: v for k, v in r.items() if k != "model"} for ci, r in per.items()},
            "total": {"mix": round(tot_fp / max(tot_tp + tot_fp, 1), 4),
                      "miss": round(1 - tot_tp / max(tot_pos, 1), 4) if tot_pos else None,
                      "tp": tot_tp, "fp": tot_fp, "n_pos": tot_pos}}
    L = x.labels
    for ci, cid in enumerate(x.cids):
        nr = int((np.divmod(L.rej_keys, x.C)[1] == ci).sum()) if len(L.rej_keys) else 0
        out["chars"].append({"id": cid, "star": bool(x.star[ci]), "pending": bool(x.pending[ci]),
                             "seen": int(((L.conf == ci) & L.seen).sum()),
                             "bulk": int(((L.conf == ci) & ~L.seen).sum()), "rejected": nr})
    return out


def reject_breakdown(con, eng, progress=None) -> dict:
    """否にした顔が、なぜその子に入っていたか（入るか）を数える（仕様 0.1 の A・B・C のどれが効いているか）。

    否にした (顔, キャラ) の組ごとに、その否を隠して判定し直し、
      v2  … 前の版の決め方（確定ぜんぶが見本・公開値の線）なら自動に入るか
      A   … 見本を「見た確定」だけにすると止まるか
      B   … その他大勢と比べると止まるか
      C   … 絵から読んだ特徴・素性（LoRA・注文・記録）で止まるか
    を数える。否にしたときの機械の判定（c_reject_why）も、理由ごとに数える。"""
    x = load_ctx(con, eng)
    if x.graph is None:
        try:
            x.graph = ensure_graph(con, eng, build=False)
        except Exception:
            x.graph = None
    L0 = x.labels
    out = {"at": time.time(), "pairs": int(len(L0.rej_keys)), "v2_auto": 0, "stopped_by": Counter(),
           "still_auto": 0, "recorded": {}, "graph": x.graph is not None,
           "traits": bool(x.traits.has.any())}
    rec = Counter()
    for st, rs, n in con.execute("SELECT state, COALESCE(reason,'—'), COUNT(*) FROM c_reject_why w "
                                 "WHERE EXISTS (SELECT 1 FROM c_reject r WHERE r.instance_id=w.instance_id "
                                 "AND r.character_id=w.character_id) GROUP BY state, reason"):
        rec[f"{'自動' if st == 'auto' else '確認待ち'}: {rs}"] += n
    out["recorded"] = dict(rec.most_common())
    if not len(L0.rej_keys) or not x.C:
        out["stopped_by"] = {}
        return out
    pos_all, ci_all = np.divmod(L0.rej_keys, x.C)
    # 多すぎるときは決まった 3000 組で数える
    sel = np.arange(len(pos_all))
    if len(sel) > 3000:
        sel = np.sort(np.random.default_rng(0).choice(len(sel), 3000, replace=False))
    out["sampled"] = int(len(sel))
    fold = _fold_of(x, pos_all[sel])
    per_mode = {m: np.zeros(len(sel), dtype=bool) for m in ("v2", "base", "crowd", "traits", "all")}
    base_a = float(x.base["auto"])
    for f in range(FOLDS):
        idx = np.where(fold == f)[0]
        if not len(idx):
            continue
        held = np.unique(pos_all[sel][idx])
        L = L0.copy()
        L.conf[held] = -1
        L.seen[held] = False
        L.rej_keys = L.rej_keys[~np.isin(np.divmod(L.rej_keys, x.C)[0], held)]
        hide = {x.order_of_img.get(int(x.store.image[p])) for p in held} - {None}
        for mode in per_mode:
            y = _with_mode(x, mode)
            Lm = L.copy()
            if mode == "v2":
                Lm.seen = Lm.conf >= 0
                y.pending = np.zeros(x.C, dtype=bool)
            prep = prepare(y, Lm)
            near, negmin = _near_for(y, held, prep["ex_rows"], _rej_rows(y, Lm))
            F = features(y, Lm, held, near, negmin, prep, hide_orders=hide)
            t_auto = np.full(x.C, base_a, dtype=np.float32)
            t_rev = np.full(x.C, float(x.base["review"]), dtype=np.float32)
            if mode == "v2":
                F["L"] = F["L"]
            allow = np.ones(x.C, dtype=bool) if mode == "v2" else ~y.pending
            c_out, state, _ = decide(y, F, t_auto, t_rev, allow, allow, None)
            where = {int(p): k for k, p in enumerate(held)}
            for j in idx:
                k = where[int(pos_all[sel][j])]
                per_mode[mode][j] = state[k] == 1 and c_out[k] == ci_all[sel][j]
        if progress:
            progress("入った理由の内訳", f + 1, FOLDS)
    v2 = per_mode["v2"]
    out["v2_auto"] = int(v2.sum())
    st = Counter()
    for j in np.where(v2)[0]:
        if not per_mode["base"][j]:
            st["A 見本を見た確定だけにすると止まる"] += 1
        elif not per_mode["crowd"][j]:
            st["B その他大勢と比べると止まる"] += 1
        elif not per_mode["traits"][j]:
            st["C 絵から読んだ特徴で止まる"] += 1
        elif not per_mode["all"][j]:
            st["＋ぜんぶ入れると止まる"] += 1
        else:
            st["まだ自動に入る"] += 1
    out["stopped_by"] = dict(st)
    out["still_auto"] = {m: int(v.sum()) for m, v in per_mode.items()}
    return out


def orders_stats(con) -> dict:
    """全部で何枚が、何個の注文になるか（手数がどれだけ減るかの目安）。"""
    rows = con.execute("SELECT o.sig, COUNT(*) FROM c_image_order o GROUP BY o.sig").fetchall()
    sizes = sorted((int(n) for s, n in rows if s), reverse=True)
    imgs = sum(sizes)
    hist = Counter()
    for n in sizes:
        hist["1" if n == 1 else "2-4" if n < 5 else "5-19" if n < 20 else "20-99" if n < 100 else "100+"] += 1
    total = con.execute("SELECT COUNT(*) FROM images").fetchone()[0]
    return {"images": int(total), "with_order": int(imgs), "orders": len(sizes),
            "orders_2plus": sum(1 for n in sizes if n >= 2),
            "images_in_2plus": sum(n for n in sizes if n >= 2), "hist": dict(hist),
            "decided": con.execute("SELECT COUNT(*) FROM c_orders").fetchone()[0]}


def diagnosis(con, eng, progress=None, write: bool = True) -> dict:
    """数字だけの診断（絵・ファイル名・プロンプト・キャラの名前は入れない）。"""
    t0 = time.time()
    st = C.settings()
    rep = {"app": "souki", "version": VERSION, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
           "settings": {k: st.get(k) for k in ("judge", "target_mix", "use_crowd", "use_traits", "use_learned",
                                                "crowd_k", "crowd_need", "feature_variant", "exemplar_cap")}}
    rep["counts"] = C.counts(con)
    rep["counts"]["traits"] = con.execute("SELECT COUNT(*) FROM c_traits").fetchone()[0]
    rep["counts"]["multi_images"] = con.execute(
        "SELECT COUNT(DISTINCT image_id) FROM c_instances WHERE solo=0").fetchone()[0]
    rep["states"] = [dict(zip(("character", "state", "how", "n"), r)) for r in con.execute(
        "SELECT character_id, state, COALESCE(how,''), COUNT(*) FROM c_assign GROUP BY character_id, state, how")]
    rep["reasons"] = [dict(zip(("state", "reason", "n"), r)) for r in con.execute(
        "SELECT state, COALESCE(reason,''), COUNT(*) FROM c_assign WHERE state IN ('auto','review') "
        "GROUP BY state, reason ORDER BY COUNT(*) DESC")]
    rep["orders"] = orders_stats(con)
    rep["samples"] = [dict(zip(("character", "n", "bad", "expect", "at"), r)) for r in con.execute(
        "SELECT character_id, n, bad, expect, done_at FROM c_samples WHERE done_at IS NOT NULL ORDER BY id")]
    rep["calib"] = C.meta_get(con, "chara_calib")
    rep["last_classify"] = C.meta_get(con, "chara_last_classify")
    rep["scorecard"] = scorecard(con, eng, modes=tuple(m for m, _ in MODES), progress=progress)
    rep["reject_breakdown"] = reject_breakdown(con, eng, progress=progress)
    rep["elapsed_s"] = round(time.time() - t0, 1)
    if write:
        p = C.DATA_DIR / f"診断_{time.strftime('%Y%m%d_%H%M')}.json"
        p.write_text(json.dumps(rep, ensure_ascii=False, indent=1, default=_jsonable), encoding="utf-8")
        rep["path"] = str(p)
    return rep


def _jsonable(o):
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, Counter):
        return dict(o)
    return str(o)
