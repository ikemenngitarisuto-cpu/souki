# -*- coding: utf-8 -*-
"""画面に出す中身を、台帳から集める（読むだけ）。"""
import json

from . import taba, yomu
from .ireru import read_flow
from .kimeru import WHY


WAKU = 3 / 4             # 一覧の枠の形（横÷縦）


def _kao(con, sql: str, *args) -> dict:
    """{絵: (横, 縦)}。いちばん大きい顔の真ん中（0〜1）。"""
    out = {}
    for i, x1, y1, x2, y2 in con.execute("SELECT h.image,h.x1,h.y1,h.x2,h.y2 FROM head h WHERE h.minor=0 AND h.image IN (" + sql + ")", args):
        size = (x2 - x1) * (y2 - y1)
        if size > out.get(i, (0,))[0]:
            out[i] = (size, (x1 + x2) / 2, (y1 + y2) / 2)
    return {i: v[1:] for i, v in out.items()}


def okibasho(kao, w, h) -> list:
    """絵を枠いっぱいに入れるときの置き場所 [横%, 縦%]。はみ出す分を切るときに、顔が枠の真ん中へ来るようにする。"""
    def one(at, over):
        return 50 if over <= 1.001 else round(100 * min(1, max(0, (at * over - 0.5) / (over - 1))))
    fx, fy = kao or (0.5, 0.3)
    wide = (w or 3) / (h or 4) / WAKU
    return [one(fx, wide), one(fy, 1 / wide)]


def narabi(d) -> dict:
    """全部の束（新しい順）と子。1束は [番号, 終わりの時刻, ふだんの枚数, 全部の枚数, 表紙, 表紙の日時, ★の数, 出どころ, 置く横%, 置く縦%, [[子, 枚数, 決まり, 隠した絵も入れた枚数], …]]"""
    with d.read() as con:
        con.execute("BEGIN")
        try:
            at = _kao(con, "SELECT cover FROM roll")
            kids = {}
            for r, *k in con.execute("SELECT roll,kid,n,sure,nall FROM roll_kid"):
                kids.setdefault(r, []).append(k)
            rolls = [[r, int(t1), n, nall, c, int(t), love, src, *okibasho(at.get(c), w, h), sorted(kids.get(r, []), key=lambda k: (-k[1], -k[3]))]
                     for r, t1, n, nall, c, t, love, src, w, h in con.execute(
                         "SELECT r.id,r.t1,r.n,r.nall,r.cover,i.t,r.love,r.src,i.w,i.h FROM roll r JOIN image i ON i.id=r.cover ORDER BY r.t1 DESC,r.id DESC")]
            ks = con.execute("SELECT k.id,k.name,k.star,COALESCE(SUM(n),0),COALESCE(SUM(sure),0) FROM kid k LEFT JOIN roll_kid r ON r.kid=k.id "
                             "GROUP BY k.id ORDER BY k.star DESC,4 DESC").fetchall()
        finally:
            con.execute("COMMIT")
    return {"rolls": rolls, "kids": [dict(zip(("id", "name", "star", "n", "sure"), k)) for k in ks]}


def kao(d, kid: int):
    """子の列に出す顔。人が確定した、1人だけの絵のうち、★・新しい絵を先に。"""
    r = d.q(f"SELECT h.image,i.t,h.x1,h.y1,h.x2,h.y2,i.w,i.h FROM mark m JOIN head h ON h.id=m.head JOIN image i ON i.id=h.image "
            f"WHERE m.kid=? AND m.yes=1 AND i.gone=0 AND NOT {taba.HIDE} AND h.minor=0 "
            f"ORDER BY h.solo DESC,(h.score>0.8 AND h.x2-h.x1 BETWEEN 0.2 AND 0.7) DESC,{taba.LOVE} DESC,i.t DESC LIMIT 1", kid)
    return dict(zip(("image", "v", "x1", "y1", "x2", "y2", "w", "h"), (r[0][0], int(r[0][1]), *r[0][2:]))) if r else None


def hiraku(d, roll: int):
    """1つの束の中身。絵は古い順。"""
    r = d.q("SELECT r.id,r.t0,r.t1,r.src,c.positive,c.negative,c.loras,c.refs FROM roll r JOIN recipe c ON c.id=r.recipe WHERE r.id=?", roll)
    if not r:
        return None
    with d.read() as con:
        at = _kao(con, "SELECT id FROM image WHERE roll=?", roll)
        who = {}
        for i, k, sure, why in con.execute("SELECT d.image,d.kid,d.sure,d.why FROM image i JOIN decide d ON d.image=i.id WHERE i.roll=?", (roll,)):
            who.setdefault(i, []).append([k, sure, WHY.get(why, "")])
        images = [{"id": i, "v": int(t), "t": t, "w": w, "h": h, "love": love, "hide": hide, "mark": m or "", "yo": yo,
                   "at": okibasho(at.get(i), w, h), "kids": who.get(i, [])}
                  for i, t, w, h, love, hide, m, yo in con.execute(
                      f"SELECT id,t,w,h,{taba.LOVE},{taba.HIDE},yo_mark,yo FROM image WHERE roll=? AND gone=0 ORDER BY t,id", (roll,))]
    out = dict(zip(("id", "t0", "t1", "src", "positive", "negative"), r[0]), images=images)
    return {**out, "loras": json.loads(r[0][6] or "[]"), "refs": json.loads(r[0][7] or "[]")}


def kuwashiku(d, image: int):
    """1枚のくわしいこと。SEED などは、しまってある設計図から読む。"""
    r = d.q("SELECT i.id,i.rel,p.path,p.kind,i.size,i.w,i.h,i.t,i.seed,m.name,i.gone FROM image i JOIN place p ON p.id=i.place "
            "LEFT JOIN model m ON m.id=i.model WHERE i.id=?", image)
    if not r:
        return None
    out = dict(zip(("id", "rel", "place", "src", "size", "w", "h", "t", "seed", "model", "gone"), r[0]))
    with d.read() as con:
        api, ui = read_flow(con, image)
    x = yomu.read_prompt(yomu.parse_api(api) or {}, out["rel"]) if api else {}
    return {**out, "flow": bool(api), "ui": bool(ui), **{k: x.get(k) for k in ("steps", "cfg", "sampler", "scheduler", "loras")}}
