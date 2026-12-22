#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
想起 — 絵から読んだ特徴 (traits.py)
====================================

頭と上半身の切り抜きをタグ読みのモデル（WD タガー v3）にかけ、髪の色・長さ・髪型、目の色、
ツノ、獣耳、眼鏡、肌の色を 1 人ずつ読む。プロンプトではなく絵から読むので、
文章のプロンプト（Qwen）でも、何人もいる絵でも使える。

キャラごとの「ふだんの特徴」は、その子の見本（見た確定）の多数派。
顔の特徴がそれとはっきり食い違えば、その子へは自動で入れない（判定 judge.py が使う）。
白黒の絵（マンガ調）では色が読めないので、色の特徴は歯止めに使わない。

保存（c_traits.data）は小さな JSON:
  h  髪の色の系統ごとの確率      e   目の色の系統ごとの確率
  len [短い, 中くらい, 長い]      st  髪型ごとの確率（0.25 以上だけ）
  ea 獣耳がある確率   ears 獣耳の種類ごとの確率   pe とがった耳
  horn ツノ   gl 眼鏡   dk 褐色の肌   cs 色の付いた肌（青い肌など）
  multi 髪が何色か   het 左右で目の色が違う   mono 白黒らしさ   sat 色の鮮やかさ
"""

from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image

import vision as V

VERSION = "3.0.2"

MODEL_TAG = "wd-swinv2-tagger-v3"      # c_traits.model に入れる名前（モデルを変えたら読み直す）

# 色の系統（chara.py の _FAMILY と同じ分け方）
FAMILIES = ("black", "pale", "blonde", "orange", "red", "pink", "purple", "blue", "aqua", "green", "brown")
FAM_LABEL = {"black": "黒", "pale": "白銀", "blonde": "金", "orange": "橙", "red": "赤", "pink": "桃",
             "purple": "紫", "blue": "青", "aqua": "水色", "green": "緑", "brown": "茶"}
_COLOR_WORD = {
    "black": "black", "white": "pale", "silver": "pale", "grey": "pale", "gray": "pale",
    "platinum": "pale", "blonde": "blonde", "blond": "blonde", "yellow": "blonde", "gold": "blonde",
    "golden": "blonde", "orange": "orange", "amber": "orange", "red": "red", "crimson": "red",
    "pink": "pink", "magenta": "pink", "purple": "purple", "violet": "purple", "lavender": "purple",
    "blue": "blue", "aqua": "aqua", "cyan": "aqua", "teal": "aqua", "green": "green", "brown": "brown",
}
HAIR_MULTI = ("multicolored_hair", "two-tone_hair", "gradient_hair", "streaked_hair",
              "colored_inner_hair", "split-color_hair", "rainbow_hair", "colored_tips")
LEN_TAGS = {"very_short_hair": 0, "short_hair": 0, "medium_hair": 1,
            "long_hair": 2, "very_long_hair": 2, "absurdly_long_hair": 2}
LEN_LABEL = ("短い", "中くらい", "長い")
STYLES = ("twintails", "low_twintails", "short_twintails", "ponytail", "high_ponytail", "side_ponytail",
          "low_ponytail", "braid", "twin_braids", "single_braid", "french_braid", "hair_bun", "double_bun",
          "single_hair_bun", "drill_hair", "twin_drills", "bob_cut", "hime_cut", "ahoge", "two_side_up",
          "one_side_up", "half_updo", "bowl_cut", "pixie_cut")
STYLE_LABEL = {"twintails": "ツインテール", "low_twintails": "低いツインテール", "short_twintails": "短いツインテール",
               "ponytail": "ポニーテール", "high_ponytail": "高いポニーテール", "side_ponytail": "サイドポニー",
               "low_ponytail": "低いポニーテール", "braid": "三つ編み", "twin_braids": "おさげ", "single_braid": "一本の三つ編み",
               "french_braid": "編み込み", "hair_bun": "おだんご", "double_bun": "ふたつおだんご",
               "single_hair_bun": "おだんご（1 つ）", "drill_hair": "縦ロール", "twin_drills": "ツインドリル",
               "bob_cut": "ボブ", "hime_cut": "姫カット", "ahoge": "アホ毛", "two_side_up": "ツーサイドアップ",
               "one_side_up": "サイドアップ", "half_updo": "ハーフアップ", "bowl_cut": "マッシュ", "pixie_cut": "ベリーショート"}
# どれか 1 つになる髪型のまとまり（ツインテールとポニーテールは同時にならない）
STYLE_EXCLUSIVE = ("twintails", "ponytail", "side_ponytail", "twin_braids", "single_braid", "double_bun",
                   "single_hair_bun", "two_side_up", "twin_drills", "hime_cut", "bob_cut")
EAR_FAMILY = {"cat_ears": "cat", "tiger_ears": "cat", "lion_ears": "cat", "leopard_ears": "cat",
              "jaguar_ears": "cat", "dog_ears": "dog", "wolf_ears": "dog", "fox_ears": "fox",
              "jackal_ears": "dog", "rabbit_ears": "rabbit", "horse_ears": "horse", "mouse_ears": "mouse",
              "cow_ears": "cow", "sheep_ears": "sheep", "goat_ears": "sheep", "deer_ears": "deer",
              "bear_ears": "bear", "panda_ears": "bear", "raccoon_ears": "raccoon", "squirrel_ears": "squirrel",
              "bat_ears": "bat", "bird_ears": "bird", "owl_ears": "bird"}
EAR_LABEL = {"cat": "猫耳", "dog": "犬耳", "fox": "狐耳", "rabbit": "うさ耳", "horse": "馬耳", "mouse": "ねずみ耳",
             "cow": "牛耳", "sheep": "羊耳", "deer": "鹿耳", "bear": "熊耳", "raccoon": "狸耳",
             "squirrel": "りす耳", "bat": "こうもり耳", "bird": "鳥の耳"}
EAR_FAMS = tuple(sorted(set(EAR_FAMILY.values())))
HORN_SKIP = {"horn_grab", "horn_ornament", "horned_headwear", "horn_bow", "horn_ribbon", "fake_horns", "horned_helmet",
             "horns_through_headwear", "horn_ring", "hair_on_horn", "thorns", "hair_horns"}
GLASSES = ("glasses", "semi-rimless_eyewear", "rimless_eyewear", "round_eyewear", "rectangular_eyewear",
           "under-rim_eyewear", "over-rim_eyewear", "black-framed_eyewear", "red-framed_eyewear",
           "blue-framed_eyewear", "pink-framed_eyewear", "grey-framed_eyewear", "white-framed_eyewear",
           "brown-framed_eyewear", "purple-framed_eyewear", "green-framed_eyewear", "yellow-framed_eyewear",
           "opaque_glasses", "coke-bottle_glasses")
DARK_SKIN = ("dark_skin", "dark-skinned_female", "dark-skinned_male", "very_dark_skin")
COLORED_SKIN = ("colored_skin", "blue_skin", "green_skin", "grey_skin", "red_skin", "purple_skin",
                "pink_skin", "yellow_skin", "orange_skin", "black_skin", "white_skin")
MONO_TAGS = ("monochrome", "greyscale")

ATTR_LABEL = {"hair": "髪", "eyes": "目", "len": "髪の長さ", "style": "髪型", "horn": "ツノ", "ears": "獣耳",
              "glasses": "眼鏡", "skin": "肌"}
COLOR_ATTRS = ("hair", "eyes", "skin")


def _family(word: str) -> str | None:
    w = word.replace("-", "_").split("_")
    for x in reversed(w):
        if x in _COLOR_WORD:
            return _COLOR_WORD[x]
    return None


class Vocab:
    """タグ読みの語彙から、特徴ごとに見る語の番号を引いておく。"""

    def __init__(self, names: list[str], cats: list[int] | None = None):
        # 一般のタグ（category 0）だけを見る（キャラ名のタグに horn などが入っているため）
        idx = {n: i for i, n in enumerate(names) if cats is None or int(cats[i]) == 0}
        self.hair = {f: [] for f in FAMILIES}
        self.eyes = {f: [] for f in FAMILIES}
        for n, i in idx.items():
            m = re.match(r"^([a-z_\-]+)_hair$", n)
            if m and n not in HAIR_MULTI and n not in LEN_TAGS:
                f = _family(m.group(1))
                if f and not any(x in n for x in ("pubic", "facial", "body", "chest", "arm", "leg", "navel",
                                                  "armpit", "hand", "holding", "adjusting", "tying")):
                    self.hair[f].append(i)
            m = re.match(r"^([a-z_\-]+)_eyes$", n)
            if m:
                f = _family(m.group(1))
                if f and not any(x in n for x in ("closed", "covered", "glowing", "empty", "half", "blank",
                                                  "rolling", "hair_", "bags", "ringed")):
                    self.eyes[f].append(i)
        self.multi = [idx[n] for n in HAIR_MULTI if n in idx]
        self.het = [idx[n] for n in ("heterochromia",) if n in idx]
        self.len = [[idx[n] for n, k in LEN_TAGS.items() if k == j and n in idx] for j in range(3)]
        self.styles = {s: idx[s] for s in STYLES if s in idx}
        self.ears = {f: [idx[n] for n, g in EAR_FAMILY.items() if g == f and n in idx] for f in EAR_FAMS}
        self.animal_ears = [idx[n] for n in ("animal_ears",) if n in idx] + \
            [i for f in EAR_FAMS for i in self.ears[f]]
        self.pointy = [idx[n] for n in ("pointy_ears", "long_pointy_ears") if n in idx]
        self.horn = [i for n, i in idx.items() if ("horn" in n) and n not in HORN_SKIP
                     and not n.startswith("unicorn") and "horny" not in n]
        self.glasses = [idx[n] for n in GLASSES if n in idx]
        self.dark = [idx[n] for n in DARK_SKIN if n in idx]
        self.colored = [idx[n] for n in COLORED_SKIN if n in idx]
        self.mono = [idx[n] for n in MONO_TAGS if n in idx]


def _mx(p: np.ndarray, ix: list) -> float:
    return float(p[ix].max()) if ix else 0.0


def saturation(im: Image.Image) -> float:
    """色の鮮やかさ（0〜1）。白黒の絵は 0 に近い。"""
    a = np.asarray(im.convert("HSV").resize((96, 96)), dtype=np.float32) / 255.0
    return float(a[..., 1].mean())


def read_one(p: np.ndarray, vocab: Vocab, sat: float) -> dict:
    """1 人分のタグの確率を、保存する形（小さな dict）にする。"""
    r2 = lambda x: round(float(x), 2)
    out = {}
    h = {f: _mx(p, vocab.hair[f]) for f in FAMILIES}
    out["h"] = {f: r2(v) for f, v in h.items() if v >= 0.05}
    e = {f: _mx(p, vocab.eyes[f]) for f in FAMILIES}
    out["e"] = {f: r2(v) for f, v in e.items() if v >= 0.05}
    out["len"] = [r2(_mx(p, ix)) for ix in vocab.len]
    out["st"] = {s: r2(p[i]) for s, i in vocab.styles.items() if p[i] >= 0.25}
    out["ea"] = r2(_mx(p, vocab.animal_ears))
    out["ears"] = {f: r2(_mx(p, vocab.ears[f])) for f in EAR_FAMS if _mx(p, vocab.ears[f]) >= 0.1}
    out["pe"] = r2(_mx(p, vocab.pointy))
    out["horn"] = r2(_mx(p, vocab.horn))
    out["gl"] = r2(_mx(p, vocab.glasses))
    out["dk"] = r2(_mx(p, vocab.dark))
    out["cs"] = r2(_mx(p, vocab.colored))
    out["multi"] = r2(_mx(p, vocab.multi))
    out["het"] = r2(_mx(p, vocab.het))
    out["sat"] = r2(sat)
    out["mono"] = r2(max(_mx(p, vocab.mono), 1.0 if sat < 0.05 else 0.0))
    return out


def is_mono(d: dict) -> bool:
    return float(d.get("mono") or 0) >= 0.5


# --------------------------------------------------------------------------
# 顔ごとの値（判定のときに行列にして使う）
# --------------------------------------------------------------------------

class Table:
    """全ての顔の特徴を行列にしたもの（Store の並びと同じ）。has が偽の行は読んでいない顔。"""

    def __init__(self, n: int):
        F = len(FAMILIES)
        self.has = np.zeros(n, dtype=bool)
        self.H = np.zeros((n, F), dtype=np.float32)
        self.E = np.zeros((n, F), dtype=np.float32)
        self.L = np.zeros((n, 3), dtype=np.float32)
        self.ST = np.zeros((n, len(STYLES)), dtype=np.float32)
        self.EA = np.zeros(n, dtype=np.float32)
        self.EARS = np.zeros((n, len(EAR_FAMS)), dtype=np.float32)
        self.horn = np.zeros(n, dtype=np.float32)
        self.gl = np.zeros(n, dtype=np.float32)
        self.dk = np.zeros(n, dtype=np.float32)
        self.multi = np.zeros(n, dtype=np.float32)
        self.het = np.zeros(n, dtype=np.float32)
        self.mono = np.zeros(n, dtype=bool)

    @classmethod
    def load(cls, con, store) -> "Table":
        t = cls(len(store.ids))
        fi = {f: k for k, f in enumerate(FAMILIES)}
        si = {s: k for k, s in enumerate(STYLES)}
        ei = {f: k for k, f in enumerate(EAR_FAMS)}
        for iid, data in con.execute("SELECT instance_id, data FROM c_traits WHERE model=?", (MODEL_TAG,)):
            k = store.pos.get(int(iid))
            if k is None:
                continue
            try:
                d = json.loads(data)
            except Exception:
                continue
            if "x" in d:              # 絵が読めなかった顔（印だけ）
                continue
            t.has[k] = True
            for f, v in (d.get("h") or {}).items():
                if f in fi:
                    t.H[k, fi[f]] = v
            for f, v in (d.get("e") or {}).items():
                if f in fi:
                    t.E[k, fi[f]] = v
            ln = d.get("len") or [0, 0, 0]
            t.L[k, :len(ln)] = ln[:3]
            for s, v in (d.get("st") or {}).items():
                if s in si:
                    t.ST[k, si[s]] = v
            t.EA[k] = d.get("ea") or 0
            for f, v in (d.get("ears") or {}).items():
                if f in ei:
                    t.EARS[k, ei[f]] = v
            t.horn[k] = d.get("horn") or 0
            t.gl[k] = d.get("gl") or 0
            t.dk[k] = d.get("dk") or 0
            t.multi[k] = d.get("multi") or 0
            t.het[k] = d.get("het") or 0
            t.mono[k] = is_mono(d)
        return t

    @staticmethod
    def signature(con) -> tuple:
        """読んだ特徴が変わったかの目安（表を数えると全部読むので、書いたときに増やす印と最後の番号で見る）。"""
        g = con.execute("SELECT val FROM meta WHERE key='traits_gen'").fetchone()
        r = con.execute("SELECT COALESCE(MAX(rowid),0) FROM c_traits").fetchone()
        return (g[0] if g else None, int(r[0]))


# --------------------------------------------------------------------------
# キャラのふだんの特徴と、食い違い
# --------------------------------------------------------------------------

def _cat_value(P: np.ndarray, hi: float = 0.5) -> np.ndarray:
    """確率の行列から、はっきりしている値の番号（はっきりしなければ -1）。"""
    if not len(P):
        return np.zeros(0, dtype=np.int64)
    j = P.argmax(axis=1)
    v = P[np.arange(len(P)), j]
    return np.where(v >= hi, j, -1)


def _bin_value(p: np.ndarray, hi: float = 0.5, lo: float = 0.1) -> np.ndarray:
    return np.where(p >= hi, 1, np.where(p < lo, 0, -1))


def profile(t: Table, rows: np.ndarray, min_n: int = 8) -> dict:
    """見本の顔（rows）から、項目ごとの多数派と割合。strong はそれを歯止めに使える確かさ。"""
    rows = np.asarray([r for r in rows if t.has[r]], dtype=np.int64)
    prof = {}
    if not len(rows):
        return prof
    colorful = rows[~t.mono[rows]]

    def put(name, vals, need_share, n_min=min_n):
        vals = vals[vals >= 0]
        n = len(vals)
        if not n:
            return
        cnt = np.bincount(vals)
        top = int(cnt.argmax())
        share = float(cnt[top] / n)
        prof[name] = {"top": top, "share": round(share, 3), "n": int(n),
                      "strong": bool(n >= n_min and share >= need_share)}

    if len(colorful):
        hv = _cat_value(t.H[colorful])
        hv[t.multi[colorful] >= 0.5] = -1
        put("hair", hv, 0.8)
        ev = _cat_value(t.E[colorful])
        ev[t.het[colorful] >= 0.5] = -1
        put("eyes", ev, 0.8)
        put("skin", _bin_value(t.dk[colorful], 0.5, 0.1), 0.85)
    lv = _cat_value(t.L[rows])
    lv[lv == 1] = -1                       # 中くらいは決め手にしない（短い／長いだけ）
    put("len", lv, 0.8)
    put("horn", _bin_value(t.horn[rows], 0.5, 0.1), 0.85)
    put("glasses", _bin_value(t.gl[rows], 0.5, 0.1), 0.9)
    ears = np.where(t.EA[rows] < 0.1, len(EAR_FAMS), np.where(
        t.EA[rows] >= 0.5, t.EARS[rows].argmax(axis=1) if len(EAR_FAMS) else 0, -1))
    put("ears", ears, 0.85)
    ex = [STYLES.index(s) for s in STYLE_EXCLUSIVE if s in STYLES]
    sv = np.full(len(rows), -1, dtype=np.int64)
    if ex:
        sub = t.ST[rows][:, ex]
        j = sub.argmax(axis=1)
        mx = sub[np.arange(len(rows)), j]
        sv = np.where(mx >= 0.5, np.asarray(ex)[j], -1)
    put("style", sv, 0.9, n_min=12)
    return prof


def conflicts(t: Table, rows: np.ndarray, prof: dict, mono_char: bool = False) -> tuple[np.ndarray, list]:
    """rows の各顔が、そのキャラのふだんの特徴と食い違うか。
    戻り値: (食い違う行の印, 食い違いの説明の一覧（行ごと。無ければ None）)"""
    rows = np.asarray(rows, dtype=np.int64)
    n = len(rows)
    bad = np.zeros(n, dtype=bool)
    why: list = [None] * n
    if not n or not prof:
        return bad, why
    has = t.has[rows]
    colorful = has & ~t.mono[rows] & (not mono_char)

    def mark(mask, attr, f_from, f_to):
        for k in np.where(mask & ~bad)[0]:
            why[k] = (attr, f_from, f_to(int(k)))
        bad[mask] = True

    p = prof.get("hair")
    if p and p["strong"]:
        H = t.H[rows]
        top = p["top"]
        j = H.argmax(axis=1)
        m = colorful & (t.multi[rows] < 0.5) & (H[np.arange(n), j] >= 0.6) & (j != top) & (H[:, top] < 0.15)
        mark(m, "hair", FAMILIES[top], lambda k: FAMILIES[int(j[k])])
    p = prof.get("eyes")
    if p and p["strong"]:
        E = t.E[rows]
        top = p["top"]
        j = E.argmax(axis=1)
        m = colorful & (t.het[rows] < 0.5) & (E[np.arange(n), j] >= 0.6) & (j != top) & (E[:, top] < 0.15)
        mark(m, "eyes", FAMILIES[top], lambda k: FAMILIES[int(j[k])])
    p = prof.get("skin")
    if p and p["strong"]:
        dk = t.dk[rows]
        m = colorful & ((dk >= 0.7) if p["top"] == 0 else (dk < 0.05))
        mark(m, "skin", "dark" if p["top"] else "light", lambda k: "light" if p["top"] else "dark")
    p = prof.get("len")
    if p and p["strong"]:
        L = t.L[rows]
        top = p["top"]
        other = 2 - top                    # 短い↔長い
        m = has & (L[:, other] >= 0.6) & (L[:, top] < 0.15)
        mark(m, "len", top, lambda k: other)
    p = prof.get("horn")
    if p and p["strong"]:
        hv = t.horn[rows]
        m = has & ((hv >= 0.7) if p["top"] == 0 else (hv < 0.03))
        mark(m, "horn", p["top"], lambda k: 1 - p["top"])
    p = prof.get("glasses")
    if p and p["strong"]:
        g = t.gl[rows]
        m = has & ((g >= 0.8) if p["top"] == 0 else (g < 0.03))
        mark(m, "glasses", p["top"], lambda k: 1 - p["top"])
    p = prof.get("ears")
    if p and p["strong"]:
        ea = t.EA[rows]
        none = len(EAR_FAMS)
        if p["top"] == none:
            m = has & (ea >= 0.8)
            mark(m, "ears", none, lambda k: int(t.EARS[rows[k]].argmax()))
        else:
            EA_ = t.EARS[rows]
            j = EA_.argmax(axis=1)
            m = has & (ea >= 0.5) & (EA_[np.arange(n), j] >= 0.5) & (j != p["top"]) & (EA_[:, p["top"]] < 0.1)
            mark(m, "ears", p["top"], lambda k: int(j[k]))
    p = prof.get("style")
    if p and p["strong"]:
        ex = [STYLES.index(s) for s in STYLE_EXCLUSIVE if s in STYLES]
        ST = t.ST[rows]
        top = p["top"]
        others = [x for x in ex if x != top]
        if others:
            sub = ST[:, others]
            j = sub.argmax(axis=1)
            m = has & (sub[np.arange(n), j] >= 0.7) & (ST[:, top] < 0.03)
            mark(m, "style", top, lambda k: others[int(j[k])])
    return bad, why


def _val_label(attr: str, v) -> str:
    if attr in ("hair", "eyes"):
        return FAM_LABEL.get(v, str(v))
    if attr == "skin":
        return "褐色" if v == "dark" else "色白"
    if attr == "len":
        return LEN_LABEL[int(v)]
    if attr in ("horn", "glasses"):
        return "あり" if int(v) else "なし"
    if attr == "ears":
        v = int(v)
        return "なし" if v >= len(EAR_FAMS) else EAR_LABEL.get(EAR_FAMS[v], EAR_FAMS[v])
    if attr == "style":
        return STYLE_LABEL.get(STYLES[int(v)], STYLES[int(v)])
    return str(v)


def why_label(w) -> str:
    """('hair', 'blonde', 'blue') → 「髪:金→青」"""
    if not w:
        return ""
    attr, a, b = w
    return f"{ATTR_LABEL.get(attr, attr)}:{_val_label(attr, a)}→{_val_label(attr, b)}"


def profile_labels(prof: dict) -> list[dict]:
    """画面に出す「ふだんの特徴」。"""
    out = []
    for attr in ("hair", "eyes", "len", "style", "horn", "ears", "glasses", "skin"):
        p = prof.get(attr)
        if not p:
            continue
        v = p["top"]
        if attr in ("hair", "eyes"):
            v = FAMILIES[v]
        elif attr == "skin":
            v = "dark" if v else "light"
        out.append({"attr": attr, "label": f"{ATTR_LABEL[attr]}:{_val_label(attr, v)}",
                    "share": p["share"], "n": p["n"], "strong": p["strong"]})
    return out


def face_labels(d: dict) -> list[str]:
    """1 人分の読んだ特徴を、短い言葉にする（顔の詳細に出す）。"""
    out = []
    h = d.get("h") or {}
    if h:
        f, v = max(h.items(), key=lambda x: x[1])
        if v >= 0.5:
            out.append(f"髪:{FAM_LABEL.get(f, f)}" + ("（何色か）" if (d.get("multi") or 0) >= 0.5 else ""))
    ln = d.get("len") or []
    if ln and max(ln) >= 0.5:
        out.append(f"髪の長さ:{LEN_LABEL[int(np.argmax(ln))]}")
    for s, v in sorted((d.get("st") or {}).items(), key=lambda x: -x[1]):
        if v >= 0.5:
            out.append(STYLE_LABEL.get(s, s))
    e = d.get("e") or {}
    if e:
        f, v = max(e.items(), key=lambda x: x[1])
        if v >= 0.5:
            out.append(f"目:{FAM_LABEL.get(f, f)}" + ("（左右で違う）" if (d.get("het") or 0) >= 0.5 else ""))
    if (d.get("horn") or 0) >= 0.5:
        out.append("ツノ")
    if (d.get("ea") or 0) >= 0.5:
        ears = d.get("ears") or {}
        out.append(EAR_LABEL.get(max(ears, key=ears.get), "獣耳") if ears else "獣耳")
    if (d.get("pe") or 0) >= 0.5:
        out.append("とがった耳")
    if (d.get("gl") or 0) >= 0.5:
        out.append("眼鏡")
    if (d.get("dk") or 0) >= 0.5:
        out.append("褐色の肌")
    if is_mono(d):
        out.append("白黒")
    return out


# --------------------------------------------------------------------------
# 裏の仕事: まだ読んでいない顔を読む（止めても続きから）
# --------------------------------------------------------------------------

def targets(con) -> list:
    """まだ特徴を読んでいない顔（絵ごとにまとめる）。"""
    rows = con.execute(
        "SELECT ci.id, ci.image_id, ci.x1, ci.y1, ci.x2, ci.y2, im.path, im.mtime FROM c_instances ci "
        "JOIN images im ON im.id=ci.image_id "
        "WHERE NOT EXISTS (SELECT 1 FROM c_traits t WHERE t.instance_id=ci.id AND t.model=?) "
        "ORDER BY im.mtime DESC, ci.image_id, ci.idx", (MODEL_TAG,)).fetchall()
    by: dict = {}
    for r in rows:
        by.setdefault(int(r["image_id"]), {"path": r["path"], "faces": []})["faces"].append(
            (int(r["id"]), (r["x1"], r["y1"], r["x2"], r["y2"])))
    return list(by.values())


def count_missing(con) -> int:
    return con.execute(
        "SELECT COUNT(*) FROM c_instances ci WHERE NOT EXISTS "
        "(SELECT 1 FROM c_traits t WHERE t.instance_id=ci.id AND t.model=?)", (MODEL_TAG,)).fetchone()[0]


def bump_gen(con) -> None:
    """読んだ特徴が変わったしるし（Table.signature が見る）。"""
    con.execute("INSERT OR REPLACE INTO meta(key,val) VALUES('traits_gen',?)", (json.dumps(time.time()),))


def run(connect, progress=None, stop=None, log=None, device: str | None = None,
        workers: int = 4, batch: int = 8, retry: bool = False, initializer=None) -> dict:
    """読んでいない顔の特徴を読む。connect は chara.connect（書き込み用の接続を作る関数）。
    絵が見つからない・読めない顔には印（{"x": …}）を付けて、次からは数えない
    （v3.0.0 は印を付けなかったので、読めない絵が 1 枚でもあると、この仕事が何度でも始まり直していた）。
    retry=True なら、印を付けた顔ももう一度読む（外付けのドライブをつなぎ直したときなど）。"""
    log = log or (lambda *a: None)
    st = {"faces": 0, "images": 0, "missing": 0, "errors": 0, "stopped": False}
    con0 = connect()
    try:
        if retry:
            con0.execute("DELETE FROM c_traits WHERE data LIKE '{\"x\"%'")
            con0.commit()
        if not count_missing(con0):
            st["total"] = 0
            return st                  # 読む顔が無ければ、モデルも読み込まない
    finally:
        con0.close()
    if not V.tagger_ready():
        if progress:
            progress("特徴を読むモデルを取得", 0, 1)

        def prog(name, done, total):
            if progress:
                progress("特徴を読むモデルを取得", done, total or 1)
        fm = V.fetch_models(progress=prog, log=log, keys=("tagger",))
        if not fm["ok"]:
            st["error"] = "特徴を読むモデルを取得できませんでした: " + str(fm.get("error") or "")
            return st
        st["fetched"] = True
    env = V.load_env()
    if not env.get("tagger"):
        if progress:
            progress("タグ読みの GPU 試験", 0, 1)
        try:
            V.selftest_tagger(env.get("device"), log=log)
        except Exception as e:
            log(f"  タグ読みの試験に失敗しました（{e}）。CPU で読みます。")
    dev = device or V.tagger_device()
    try:
        reader = V.TagReader(dev)
    except Exception as e:
        if dev == "cpu":
            raise
        log(f"  {dev} で開けませんでした（{e}）。CPU で続けます。")
        dev = "cpu"
        reader = V.TagReader(dev)
    st["device"] = dev
    vocab = Vocab(reader.names, reader.cats)
    con = connect()
    todo = targets(con)
    total = sum(len(t["faces"]) for t in todo)
    st["total"] = total

    def prep(item):
        p = Path(item["path"])
        if not p.exists():
            return item, None
        try:
            im = V.load_rgb(Image.open(p))
        except Exception:
            return item, "error"
        W, H = im.size
        out = []
        for iid, (x1, y1, x2, y2) in item["faces"]:
            box = (x1 * W, y1 * H, x2 * W, y2 * H)
            crop = im.crop(V.upper_body_box(box, W, H))
            out.append((iid, V.tag_prepare(crop), saturation(crop)))
        return item, out

    buf: list = []
    now = time.time

    def flush():
        if not buf:
            return
        P = reader.predict(np.stack([a for _, a, _ in buf]))
        rows = [(iid, MODEL_TAG, json.dumps(read_one(P[k], vocab, sat), ensure_ascii=False,
                                            separators=(",", ":")), now())
                for k, (iid, _, sat) in enumerate(buf)]
        con.executemany("INSERT OR REPLACE INTO c_traits(instance_id, model, data, at) VALUES(?,?,?,?)", rows)
        st["faces"] += len(buf)
        buf.clear()

    done = 0
    t0 = time.time()
    def mark(item, why):
        con.executemany("INSERT OR REPLACE INTO c_traits(instance_id, model, data, at) VALUES(?,?,?,?)",
                        [(iid, MODEL_TAG, json.dumps({"x": why}), now()) for iid, _ in item["faces"]])

    with ThreadPoolExecutor(max_workers=max(1, workers), initializer=initializer) as pool:
        for a in range(0, len(todo), 32):
            if stop is not None and stop.is_set():
                st["stopped"] = True
                break
            for item, faces in pool.map(prep, todo[a:a + 32]):
                if faces is None:
                    st["missing"] += 1
                    mark(item, "missing")
                elif faces == "error":
                    st["errors"] += 1
                    mark(item, "error")
                else:
                    st["images"] += 1
                    for f in faces:
                        buf.append(f)
                        if len(buf) >= batch:
                            flush()
                done += len(item["faces"])
            flush()
            bump_gen(con)
            con.commit()
            if progress:
                progress("特徴を読む", done, total)
    flush()
    bump_gen(con)
    con.commit()
    con.close()
    el = time.time() - t0
    st["rate"] = round(st["faces"] / el, 2) if el > 0 and st["faces"] else None
    return st


_LOCK = threading.Lock()
