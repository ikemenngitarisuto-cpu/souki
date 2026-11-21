#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
想起 — 注文のまとまり (orders.py)
==================================

生成絵は「同じ注文（同じプロンプト・LoRA・参照画像）」で何枚も作る。注文が同じなら写っている子も同じ。
仕分けの単位を「顔 1 枚」から「注文のまとまり」に上げる（仕様 1.3）。

  注文の署名 = 台帳の注文の鍵（images.order_key: ポジティブ（キャラの窓があれば窓だけ）と LoRA。souki.py が作る）
              ＋ 参照画像の中身（控えの sha。まだ控えていなければファイル名）
  seed・枚数・保存名は見ない。服だけ違う絵（着替工房）は同じ注文。

「この注文はルル」で決めると、その注文の絵（1 人の絵）をまとめて確定する。
見本の列と、見立てと合わない顔として画面に出た分は「見た」、残りは「まとめて」。
決めた注文に、あとから同じ注文の絵が来たら、顔が食い違わないかぎり自動で入る（理由「同じ注文」。judge.py）。
v3.1 から、何人もいる絵の注文も「左からルル・ピナ」のように決められる。
"""

from __future__ import annotations

import hashlib
import json
import time
from collections import Counter, defaultdict

import numpy as np

import chara as C

VERSION = "3.0.1"

SAMPLE = 12          # 見本の列に出す顔の数


def _sig(order_key: str, refs: list) -> str:
    h = hashlib.sha1(order_key.encode("utf-8"))
    for slot, sha, fn in sorted(refs, key=lambda r: str(r[0])):
        h.update(f"|{slot}={sha or ('f:' + str(fn))}".encode("utf-8"))
    return h.hexdigest()[:20]


def _stale_key(con) -> tuple:
    """台帳・参照画像・顔が変わったかの目安（軽い問い合わせだけ）。
    images の order_key や indexed_at を集計してはいけない。ワークフローの大きな列より後ろにあるので、
    SQLite が全部の絵のワークフローを読むことになる（v3.0.0 で、判定のたびに台帳を丸ごと読んでいた）。"""
    gen = con.execute("SELECT val FROM meta WHERE key='ledger_gen'").fetchone()
    a = con.execute("SELECT COALESCE(MAX(id),0) FROM images").fetchone()
    b = con.execute("SELECT COUNT(*), COALESCE(SUM(LENGTH(sha)),0) FROM refs").fetchone()
    c = con.execute("SELECT COUNT(*), COALESCE(MAX(id),0), COALESCE(SUM(minor),0) FROM c_instances").fetchone()
    return (gen[0] if gen else None,) + tuple(a) + tuple(b) + tuple(c)


def refresh(con, force: bool = False) -> int:
    """絵ごとの注文（c_image_order）を作り直す。台帳か顔が変わったときだけ。"""
    key = list(_stale_key(con))
    if not force and C.meta_get(con, "orders_key") == key:
        return 0
    try:
        if con.execute("PRAGMA query_only").fetchone()[0]:
            return 0                      # 読み取り専用の接続（画面の問い合わせ）では作り直さない
    except Exception:
        pass
    refs = defaultdict(list)
    for im, slot, sha, fn in con.execute("SELECT image_id, slot, sha, filename FROM refs"):
        refs[int(im)].append((slot, sha, fn))
    heads = dict(con.execute("SELECT image_id, COUNT(*) FROM c_instances WHERE COALESCE(minor,0)=0 "
                             "GROUP BY image_id").fetchall())
    rows = []
    try:      # order_key の索引だけを読む（絵の行そのものは読まない）
        cur = con.execute("SELECT id, order_key FROM images INDEXED BY ix_images_order WHERE order_key IS NOT NULL")
    except Exception:
        cur = con.execute("SELECT id, order_key FROM images WHERE order_key IS NOT NULL")
    for im, ok in cur:
        if not ok:
            continue
        rows.append((int(im), _sig(ok, refs.get(int(im), [])), int(heads.get(im, 0))))
    with con:
        con.execute("DELETE FROM c_image_order")
        con.executemany("INSERT INTO c_image_order(image_id, sig, heads) VALUES(?,?,?)", rows)
    C.meta_set(con, "orders_key", key)
    con.commit()
    return len(rows)


def order_faces(con, sig: str, solo_only: bool = True) -> list[int]:
    """その注文の絵の顔（1 人の絵の顔だけ。その他の人は除く）。古い順。"""
    q = ("SELECT ci.id FROM c_image_order o JOIN c_instances ci ON ci.image_id=o.image_id "
         "JOIN images im ON im.id=o.image_id WHERE o.sig=? AND COALESCE(ci.minor,0)=0")
    if solo_only:
        q += " AND o.heads=1 AND ci.solo=1"
    return [r[0] for r in con.execute(q + " ORDER BY im.mtime, ci.image_id, ci.idx", (sig,))]


def order_images(con, sig: str) -> list[int]:
    return [r[0] for r in con.execute(
        "SELECT o.image_id FROM c_image_order o JOIN images im ON im.id=o.image_id WHERE o.sig=? "
        "ORDER BY im.mtime", (sig,))]


def _views(con, eng) -> dict:
    """顔ごとの「機械の見立て」: 確定ならそのキャラ、機械の行ならそのキャラ、無ければいちばん近いキャラ。"""
    out = {}
    for iid, cid, st in con.execute("SELECT instance_id, character_id, state FROM c_assign"):
        out[int(iid)] = (int(cid), st)
    store = getattr(eng, "best_owner", None)
    if store is not None and store is eng.store and getattr(eng, "best_ci", None) is not None:
        cids = sorted(r[0] for r in con.execute("SELECT id FROM c_characters"))
        bc = eng.best_ci
        for k in np.where(bc >= 0)[0]:
            iid = int(store.ids[k])
            if iid not in out and int(bc[k]) < len(cids):
                out[iid] = (cids[int(bc[k])], "guess")
    return out


_CACHE: dict = {}


def listing(con, eng=None, cid: int | None = None, include_done: bool = False,
            multi: bool = False) -> list[dict]:
    """注文の一覧（1 行 = 1 つの注文）。枚数が 2 枚以上で、まだ片付いていない注文。
    並びは ★ の子の見立てを先に、枚数の多い順。cid を渡すと、その子の見立ての注文だけ。"""
    eng = eng or C.ENGINE
    refresh(con)
    token = (eng.gen, C.GENS["machine"], tuple(C.meta_get(con, "orders_key") or []), cid, include_done, multi)
    hit = _CACHE.get("list")
    if hit and hit[0] == token:
        return hit[1]
    names = {r[0]: (r[1], bool(r[2])) for r in con.execute(
        "SELECT id, name, COALESCE(star,0) FROM c_characters")}
    decided = {}
    for sig, chs in con.execute("SELECT sig, chars FROM c_orders"):
        try:
            decided[sig] = [int(c) for c in json.loads(chs)]
        except Exception:
            pass
    views = _views(con, eng)
    rejected = defaultdict(set)
    for iid, c in con.execute("SELECT instance_id, character_id FROM c_reject"):
        rejected[int(iid)].add(int(c))
    want_heads = "o.heads>=2" if multi else "o.heads=1 AND ci.solo=1"
    faces = defaultdict(list)
    for sig, iid, img in con.execute(
            "SELECT o.sig, ci.id, ci.image_id FROM c_image_order o JOIN c_instances ci ON ci.image_id=o.image_id "
            f"JOIN images im ON im.id=o.image_id WHERE {want_heads} AND COALESCE(ci.minor,0)=0 "
            "ORDER BY im.mtime, ci.image_id, ci.x1"):
        faces[sig].append((int(iid), int(img)))
    out = []
    for sig, fl in faces.items():
        imgs = {im for _, im in fl}
        if len(imgs) < 2:
            continue
        cnt = Counter()
        open_n = 0
        for iid, _ in fl:
            v = views.get(iid)
            if v:
                cnt[v[0]] += 1
            if not v or v[1] != "confirmed":
                open_n += 1
        dec = decided.get(sig)
        if not include_done and open_n == 0:
            continue
        guess, share = None, 0.0
        if cnt:
            guess, gc = cnt.most_common(1)[0]
            share = gc / len(fl)
        if dec and not multi:
            guess = dec[0]
            share = cnt.get(guess, 0) / len(fl)
        if cid is not None and guess != cid:
            continue
        mism = [iid for iid, _ in fl if (views.get(iid, (None,))[0] != guess) or guess in rejected[iid]]
        star = bool(guess is not None and names.get(guess, ("", False))[1])
        out.append({"sig": sig, "n": len(fl), "images": len(imgs), "open": open_n,
                    "guess": guess, "guess_name": names.get(guess, (None,))[0] if guess else None,
                    "share": round(share, 3), "star": star,
                    "decided": [names.get(c, (f"#{c}",))[0] for c in dec] if dec else None,
                    "sample": [iid for iid, _ in fl[:SAMPLE]], "mismatch": mism,
                    "confirmed": sum(1 for iid, _ in fl if views.get(iid, (0, ""))[1] == "confirmed")})
    out.sort(key=lambda r: (not r["star"], -r["open"], -r["n"], r["sig"]))
    _CACHE["list"] = (token, out)
    return out


def page(con, eng=None, cid=None, offset: int = 0, limit: int = 20, include_done: bool = False,
         multi: bool = False) -> dict:
    """画面用: 注文の一覧の 1 ページ分（顔の表示に要る列つき）。"""
    rows = listing(con, eng, cid=cid, include_done=include_done, multi=multi)
    sl = rows[offset:offset + limit]
    need = set()
    for r in sl:
        need.update(r["sample"])
        need.update(r["mismatch"][:200])
    fr = C._face_rows(con, list(need))
    res = []
    for r in sl:
        d = dict(r)
        d["sample_faces"] = [fr[i] for i in r["sample"] if i in fr]
        d["mismatch_faces"] = [fr[i] for i in r["mismatch"][:200] if i in fr]
        d["mismatch_n"] = len(r["mismatch"])
        res.append(d)
    images = sum(r["images"] for r in rows)
    return {"total": len(rows), "offset": offset, "orders": res, "images": images,
            "faces": sum(r["open"] for r in rows)}


def decide(con, sig: str, cids: list[int], seen, reject, now: float) -> dict:
    """注文を決める（1 人の絵）。決めた子へ確定（見た／まとめて）し、× は否にする。
    もうほかの子に確定している顔はそのまま。"""
    cid = int(cids[0])
    ids = order_faces(con, sig)
    rej = {int(i) for i in (reject or [])} & set(ids)
    conf_other = set()
    for ch in C._chunks(ids):
        conf_other |= {r[0] for r in con.execute(
            f"SELECT instance_id FROM c_assign WHERE state='confirmed' AND character_id<>? "
            f"AND instance_id IN ({C._qm(len(ch))})", [cid] + list(ch))}
    already_rej = set()
    for ch in C._chunks(ids):
        already_rej |= {r[0] for r in con.execute(
            f"SELECT instance_id FROM c_reject WHERE character_id=? AND instance_id IN ({C._qm(len(ch))})",
            [cid] + list(ch))}
    target = [i for i in ids if i not in rej and i not in conf_other and i not in already_rej]
    n = len(order_images(con, sig))
    con.execute("INSERT OR REPLACE INTO c_orders(sig, chars, n, decided_at) VALUES(?,?,?,?)",
                (sig, json.dumps([cid]), n, now))
    C._confirm(con, target, cid, now, seen=seen)
    C._reject(con, sorted(rej), cid, now)
    return {"confirmed": len(target), "rejected": len(rej), "kept": len(conf_other),
            "seen": len(set(target) & {int(x) for x in (seen or ())})}


def provenance_of_image(con, image_id: int) -> dict | None:
    """その絵の注文と、決めた子（画面の詳細用）。"""
    r = con.execute("SELECT sig FROM c_image_order WHERE image_id=?", (image_id,)).fetchone()
    if not r or not r[0]:
        return None
    sig = r[0]
    n = con.execute("SELECT COUNT(*) FROM c_image_order WHERE sig=?", (sig,)).fetchone()[0]
    d = con.execute("SELECT chars FROM c_orders WHERE sig=?", (sig,)).fetchone()
    names = []
    if d:
        for c in json.loads(d[0]):
            nm = con.execute("SELECT name FROM c_characters WHERE id=?", (c,)).fetchone()
            names.append(nm[0] if nm else f"#{c}")
    return {"sig": sig, "n": int(n), "decided": names or None}
