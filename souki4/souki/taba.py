# -*- coding: utf-8 -*-
"""束を組む。同じ配合の絵を時間の順に並べ、6時間以上あいたら別の束にする。

束と、束ごとの子の数（roll・roll_kid）は、いつでも作り直せる。ふだんは、変わった配合の分だけ組み直す。
"""
from itertools import groupby

from . import kimeru

AIDA = 6 * 3600
HIDE = "(yo IS 0 OR yo_mark IS '×')"                  # ふだんは隠す絵（夜鍋の落選と ×）
LOVE = "COALESCE(love, yo_mark IS '◎')"               # 好きな絵（想起の★。付けていなければ、夜鍋の◎）
YO_RANK = {"◎": 3, "○": 2, "": 1, None: 1, "△": 0}


def _cover(rows: list):
    """表紙：★ → 使い回した絵 → 夜鍋の合格（◎ ○ の順）→ 新しい絵"""
    return max(rows, key=lambda r: (r[5], r[6] > 0, YO_RANK.get(r[4], 0) if r[3] == 1 else 0, r[1], r[0]))[0]


def kumu(con, recipes=None) -> int:
    """束を組み直し、子の見立てもやり直す。recipes を渡せば、その配合だけ。戻り値は束の数。"""
    con.execute("CREATE TEMP TABLE IF NOT EXISTS _r(id INTEGER PRIMARY KEY)")
    con.execute("DELETE FROM _r")
    if recipes is None:
        con.execute("INSERT INTO _r SELECT id FROM recipe")
    else:
        con.executemany("INSERT OR IGNORE INTO _r VALUES(?)", [(r,) for r in recipes])
        con.execute("INSERT OR IGNORE INTO _r SELECT b.id FROM recipe a JOIN recipe b ON b.chumon=a.chumon WHERE a.id IN (SELECT id FROM _r)")
    con.execute("DELETE FROM roll_kid WHERE roll IN (SELECT l.id FROM _r JOIN roll l ON l.recipe=_r.id)")
    con.execute("DELETE FROM roll WHERE recipe IN (SELECT id FROM _r)")
    rows = con.execute(f"SELECT i.id,i.t,i.recipe,i.yo,i.yo_mark,{LOVE},i.used,{HIDE},i.roll,i.gone,p.kind FROM _r CROSS JOIN image i ON i.recipe=_r.id "
                       "JOIN place p ON p.id=i.place ORDER BY i.recipe,i.gone,i.t,i.id").fetchall()
    rolls, moved = [], [(None, r[0]) for r in rows if r[9] and r[8] is not None]
    for rid, group in groupby((r for r in rows if not r[9]), key=lambda r: r[2]):
        parts = []
        for r in group:
            if not parts or r[1] - parts[-1][-1][1] > AIDA:
                parts.append([])
            parts[-1].append(r)
        for p in parts:
            show = [r for r in p if not r[7]]
            num = p[0][0]
            moved += [(num, r[0]) for r in p if r[8] != num]
            rolls.append((num, rid, p[0][1], p[-1][1], len(show), len(p), _cover(show or p), sum(r[5] for r in show), p[0][10]))
    con.executemany("UPDATE image SET roll=? WHERE id=?", moved)
    con.executemany("INSERT INTO roll(id,recipe,t0,t1,n,nall,cover,love,src) VALUES(?,?,?,?,?,?,?,?,?)", rolls)
    kimeru.kimeru(con)
    con.execute(f"INSERT INTO roll_kid SELECT i.roll,d.kid,SUM(NOT {HIDE}),SUM(d.sure AND NOT {HIDE}),COUNT(*) FROM _r CROSS JOIN image i ON i.recipe=_r.id "
                "CROSS JOIN decide d ON d.image=i.id WHERE i.gone=0 GROUP BY i.roll,d.kid")
    return len(rolls)
