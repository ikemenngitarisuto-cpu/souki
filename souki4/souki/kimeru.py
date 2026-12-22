# -*- coding: utf-8 -*-
"""子の見立て。絵ごとに「この子」か「たぶんこの子」を決めて、decide に書く。いつでもやり直せる。

1〜3段目のあいだの、つなぎの決まり（4段目で、文章・顔・保存名の2つ一致に替える）
  1  人が確定した絵                              → 決まり
  2  同じ注文（キャラの文章）の絵が、もう1人の子に決まっている → たぶん
  3  束の中の顔の見立て（いまの想起）が、同じ子に集まっている  → たぶん
人が「ちがう」を付けた子には、2 と 3 はしない。
"""
from collections import Counter, defaultdict

HITO, ONAJI, KAO = 1, 2, 3
WHY = {HITO: "あなたが決めた子です", ONAJI: "同じ文章の絵が、この子に決まっています", KAO: "顔が似ています（いまの想起の見立て）"}
FROM = "FROM _r CROSS JOIN image i ON i.recipe=_r.id CROSS JOIN head h ON h.image=i.id"
CHIGAU = "NOT EXISTS(SELECT 1 FROM head h CROSS JOIN mark m ON m.head=h.id WHERE h.image=i.id AND m.kid=?1 AND m.yes=0)"
MADA = "NOT EXISTS(SELECT 1 FROM decide d WHERE d.image=i.id)"


def _top(rows, least: int, share: float) -> dict:
    """{まとまり: いちばん多い子}。数が least 以上で、割合が share 以上のときだけ。"""
    got = defaultdict(Counter)
    for key, kid, n in rows:
        got[key][kid] += n
    out = {}
    for key, c in got.items():
        kid, n = c.most_common(1)[0]
        if key is not None and n >= least and n >= share * sum(c.values()):
            out[key] = kid
    return out


def kimeru(con) -> None:
    """一時表 _r にある配合の絵を、決め直す。"""
    con.execute("DELETE FROM decide WHERE image IN (SELECT i.id FROM _r CROSS JOIN image i ON i.recipe=_r.id)")
    con.execute(f"INSERT INTO decide SELECT DISTINCT i.id,m.kid,1,{HITO} {FROM} CROSS JOIN mark m ON m.head=h.id WHERE m.yes=1")
    same = _top(con.execute(f"SELECT r.chumon,m.kid,COUNT(*) {FROM} CROSS JOIN mark m ON m.head=h.id JOIN recipe r ON r.id=i.recipe "
                            "WHERE m.yes=1 GROUP BY 1,2"), 3, 0.9)
    con.executemany(f"INSERT INTO decide SELECT i.id,?1,0,{ONAJI} FROM recipe r CROSS JOIN image i ON i.recipe=r.id "
                    f"WHERE r.chumon=?2 AND {MADA} AND {CHIGAU}", [(kid, c) for c, kid in same.items()])
    face = _top(con.execute(f"SELECT i.roll,g.kid,COUNT(*) {FROM} CROSS JOIN guess g ON g.head=h.id WHERE h.minor=0 AND {MADA} GROUP BY 1,2"), 2, 0.6)
    con.executemany(f"INSERT INTO decide SELECT i.id,?1,0,{KAO} FROM image i WHERE i.roll=?2 AND {MADA} AND {CHIGAU}",
                    [(kid, roll) for roll, kid in face.items()])
