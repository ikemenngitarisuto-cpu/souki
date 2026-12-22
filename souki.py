#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
想起 (Souki) -- ComfyUI 出力台帳  v2
====================================

ComfyUI が出力した PNG に埋め込まれている API 形式ワークフロー (tEXt: prompt)
を読み取って SQLite に台帳化し、ブラウザから絞り込み・再投入できるようにする。
キャラの判定は chara.py / vision.py が受け持つ。

ふだんは 起動.bat から起動する（専用の Python 環境で動く）。
    python souki.py serve                          # 画面を開く
    python souki.py index  F:/ComfyUI/output      # 台帳だけ作る / 更新する

台帳の部分は Pillow だけで動く。キャラの部分は numpy と ONNX Runtime が要る。
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import mimetypes
import os
import random
import re
import socket
import sqlite3
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

try:
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None
except ImportError:
    sys.stderr.write("Pillow が必要です:  pip install Pillow\n")
    raise

VERSION = "3.0.3"
APP_NAME = "想起"
APP_DIR = Path(__file__).resolve().parent
DATA_DIR = APP_DIR / "data"
DB_PATH = DATA_DIR / "souki.db"
THUMB_DIR = DATA_DIR / "thumbs"
CONFIG_PATH = APP_DIR / "config.json"
TRIAL_PATH = APP_DIR / "試す版.json"      # この目印があるときだけ、見本の台帳で開く「試す版」になる
BRIDGE_SRC = APP_DIR / "comfyui_node" / "souki_bridge"   # ComfyUI に入れる受け口
BRIDGE_VERSION = "1.0.0"

THUMB_MAX = 360
THUMB_QUALITY = 82
SCAN_EXTS = {".png", ".webp", ".jpg", ".jpeg"}

DEFAULT_CONFIG = {
    "output_dirs": [],
    "comfy_url": "http://127.0.0.1:8188",
    "server_port": 8765,
    "scan_workers": 6,
}


# --------------------------------------------------------------------------
# 設定
# --------------------------------------------------------------------------

def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except Exception as e:
            sys.stderr.write(f"config.json の読み込みに失敗しました: {e}\n")
    return cfg


def save_config(cfg: dict) -> None:
    """書きかけで止まっても壊れないよう、別名に書いてから差し替える。
    キャラの設定（"chara" 欄）は chara.py が書くので、ここでは読み直して残す。"""
    try:
        cur = json.loads(CONFIG_PATH.read_text(encoding="utf-8")) if CONFIG_PATH.exists() else {}
    except Exception:
        cur = {}
    merged = dict(cur)
    merged.update({k: v for k, v in cfg.items() if k != "chara"})
    tmp = CONFIG_PATH.with_name(CONFIG_PATH.name + ".tmp")
    tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(CONFIG_PATH)


# --------------------------------------------------------------------------
# 試す版（受け入れ前の版を、見本の台帳で開く。いつもの想起では何もしない）
# --------------------------------------------------------------------------

REAL_PORTS = (8765, 8188)                # いつもの想起と、本物の ComfyUI


class TrialError(RuntimeError):
    """試す版が、本物に触れそうになった。"""


def trial() -> dict | None:
    """目印（試す版.json）の中身。無ければ None。読めない目印は、いつもの想起とみなさずに止める。"""
    if not TRIAL_PATH.exists():
        return None
    try:
        return {"comfy_url": str(json.loads(TRIAL_PATH.read_text(encoding="utf-8"))["comfy_url"])}
    except Exception as e:
        raise TrialError(f"試す版の目印（{TRIAL_PATH.name}）が読めません: {e}")


def trial_check(port=None, comfy_url=None, dirs=()) -> None:
    """試す版のとき、使うポート・つなぐ ComfyUI・触るフォルダが見本のものかを確かめる。違えば TrialError。"""
    t = trial()
    if t is None:
        return
    if port is not None and int(port) in REAL_PORTS:
        raise TrialError(f"試す版は、本物が使うポート（{port}）では起動しません。")
    if comfy_url is not None:
        url = str(comfy_url).strip().rstrip("/")
        if url != t["comfy_url"].rstrip("/") or urlparse(url).port in REAL_PORTS + (None,):
            raise TrialError(f"試す版は、見本の ComfyUI（{t['comfy_url']}）にしかつなぎません: {comfy_url}")
    for d in dirs:
        if not Path(d).resolve().is_relative_to(APP_DIR):
            raise TrialError(f"試す版は、自分のフォルダの外には触りません: {d}")


def trial_dirs(cfg: dict) -> list:
    """設定にある、読み書きするフォルダ全部。"""
    return [d for d in [*(cfg.get("output_dirs") or []), cfg.get("comfy_input"), cfg.get("comfy_custom_nodes")] if d]


def trial_check_ledger() -> None:
    """試す版は、見本の印（meta の mihon）がある台帳しか開かない。無ければ、書き込む前に止める。"""
    if trial() is None:
        return
    try:
        con = sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro", uri=True)
        try:
            ok = con.execute("SELECT 1 FROM meta WHERE key='mihon'").fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        ok = None
    if not ok:
        raise TrialError(f"見本の印が無い台帳なので、試す版では開きません: {DB_PATH}")


def page_bytes(f: Path) -> bytes:
    """画面の HTML。試す版のときは、題と帯で、本物と見間違えないようにする。"""
    b = f.read_bytes()
    if trial() is None:
        return b
    band = ('<div id="trial-band" style="position:fixed;left:0;right:0;bottom:0;z-index:2147483647;pointer-events:none;'
            'background:#c2410c;color:#fff;font:700 18px/34px sans-serif;text-align:center">'
            '試す版・見本の台帳（本物の台帳と ComfyUI には触りません）</div>')
    s = b.decode("utf-8").replace("<title>", "<title>【試す版】", 1).replace("<body>", "<body>" + band, 1)
    return s.replace("</head>", "<style>body{padding-bottom:34px}</style></head>", 1).encode("utf-8")


# --------------------------------------------------------------------------
# データベース
# --------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS images (
    id            INTEGER PRIMARY KEY,
    path          TEXT UNIQUE NOT NULL,
    root          TEXT,
    rel_path      TEXT,
    filename      TEXT,
    folder        TEXT,
    mtime         REAL,
    size          INTEGER,
    width         INTEGER,
    height        INTEGER,
    dhash         TEXT,
    has_api       INTEGER DEFAULT 0,
    has_ui        INTEGER DEFAULT 0,
    checkpoint    TEXT,
    positive      TEXT,
    negative      TEXT,
    sampler       TEXT,
    scheduler     TEXT,
    steps         INTEGER,
    cfg           REAL,
    seed          TEXT,
    prompt_json   TEXT,
    workflow_json TEXT,
    node_types    TEXT,
    model_files   TEXT,
    indexed_at    REAL
);
CREATE INDEX IF NOT EXISTS ix_images_mtime      ON images(mtime DESC);
CREATE INDEX IF NOT EXISTS ix_images_checkpoint ON images(checkpoint);
CREATE INDEX IF NOT EXISTS ix_images_dhash      ON images(dhash);
CREATE INDEX IF NOT EXISTS ix_images_folder     ON images(folder);

CREATE TABLE IF NOT EXISTS loras (
    image_id  INTEGER NOT NULL,
    name      TEXT NOT NULL,
    strength  REAL
);
CREATE INDEX IF NOT EXISTS ix_loras_image ON loras(image_id);
CREATE INDEX IF NOT EXISTS ix_loras_name  ON loras(name);

CREATE TABLE IF NOT EXISTS tags (
    image_id  INTEGER NOT NULL,
    tag       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_tags_image ON tags(image_id);
CREATE INDEX IF NOT EXISTS ix_tags_tag   ON tags(tag);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    val TEXT
);

-- 参照画像: どの絵の、どの枠（image_1 …）に、どのファイルを入れたか
CREATE TABLE IF NOT EXISTS refs (
    image_id  INTEGER NOT NULL,
    slot      TEXT NOT NULL,
    node      TEXT,
    filename  TEXT NOT NULL,
    sha       TEXT
);
CREATE INDEX IF NOT EXISTS ix_refs_image ON refs(image_id);
CREATE INDEX IF NOT EXISTS ix_refs_sha   ON refs(sha);
-- 参照画像の控え（data/refs。中身が同じものは 1 つ）
CREATE TABLE IF NOT EXISTS ref_files (
    sha          TEXT PRIMARY KEY,
    ext          TEXT,
    size         INTEGER,
    width        INTEGER,
    height       INTEGER,
    dhash        TEXT,
    src_image_id INTEGER,
    first_name   TEXT,
    saved_at     REAL
);

-- 差し替えの記録（できた絵 → 元の絵・参照画像にした絵）。投入した PNG の souki（extra_pnginfo）から読む
CREATE TABLE IF NOT EXISTS lineage (
    image_id    INTEGER NOT NULL,
    kind        TEXT NOT NULL,
    slot        TEXT,
    src_path    TEXT,
    src_file    TEXT,
    src_dhash   TEXT,
    src_size    INTEGER,
    to_chara    TEXT,
    from_chara  TEXT,
    outfit      TEXT,
    data        TEXT
);
CREATE INDEX IF NOT EXISTS ix_lineage_image ON lineage(image_id);
CREATE INDEX IF NOT EXISTS ix_lineage_path  ON lineage(src_path);
CREATE INDEX IF NOT EXISTS ix_lineage_dhash ON lineage(src_dhash);
-- キャラの LoRA（差し替えで入れ替える）。手で決めたもの。無ければ台帳から推し量る
CREATE TABLE IF NOT EXISTS c_lora (
    character_id INTEGER PRIMARY KEY,
    lora       TEXT,
    strength   REAL,
    trigger    TEXT,
    updated_at REAL
);

CREATE TABLE IF NOT EXISTS outfits (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    words TEXT NOT NULL,
    character TEXT,
    created_at REAL
);
"""


def connect(readonly: bool = False) -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.executescript(SCHEMA)
    # v3.0: 注文の鍵（同じ注文＝同じキャラの窓（無ければポジティブ）と LoRA）
    if "order_key" not in {r[1] for r in con.execute("PRAGMA table_info(images)")}:
        con.execute("ALTER TABLE images ADD COLUMN order_key TEXT")
        con.commit()
    con.execute("CREATE INDEX IF NOT EXISTS ix_images_order ON images(order_key)")
    return con


# --------------------------------------------------------------------------
# ワークフロー解析
# --------------------------------------------------------------------------

SAMPLER_HINTS = ("ksampler", "samplercustom", "sampler_custom")
SEED_KEYS = ("seed", "noise_seed")
MODEL_SUFFIXES = (".safetensors", ".ckpt", ".pt", ".pth", ".bin", ".sft", ".gguf")

CKPT_CLASSES = {
    "CheckpointLoaderSimple": "ckpt_name",
    "CheckpointLoader": "ckpt_name",
    "UNETLoader": "unet_name",
    "UnetLoaderGGUF": "unet_name",
    "ImageOnlyCheckpointLoader": "ckpt_name",
}
LORA_CLASSES = {
    "LoraLoader": ("lora_name", "strength_model"),
    "LoraLoaderModelOnly": ("lora_name", "strength_model"),
    "LoraLoader|pysssss": ("lora_name", "strength_model"),
}
TEXT_KEYS = ("text", "text_g", "text_l", "prompt", "string", "positive", "wildcard_text")
_POWER_KEY = re.compile(r"^lora_(\d+)$", re.I)


def is_power_lora(ct: str) -> bool:
    """rgthree の Power Lora Loader か。"""
    return "power lora loader" in str(ct).lower()


def power_entries(inputs: dict) -> list:
    """Power Lora Loader の LoRA の欄。[(欄の名前, {on, lora, strength, …})]、番号順。"""
    out = []
    for k, v in (inputs or {}).items():
        m = _POWER_KEY.match(str(k))
        if m and isinstance(v, dict) and isinstance(v.get("lora"), str) and v.get("lora"):
            out.append((int(m.group(1)), k, v))
    out.sort()
    return [(k, v) for _, k, v in out]


def is_link(v) -> bool:
    """ComfyUI の API 形式では、他ノードからの入力は [node_id, slot] になる。"""
    return (
        isinstance(v, list)
        and len(v) == 2
        and isinstance(v[0], (str, int))
        and isinstance(v[1], int)
    )


def parse_api_prompt(raw: str):
    try:
        d = json.loads(raw)
    except Exception:
        return None
    if not isinstance(d, dict):
        return None
    # {"prompt": {...}} で包まれている場合をほどく
    if "prompt" in d and isinstance(d.get("prompt"), dict) and "class_type" not in d:
        d = d["prompt"]
    ok = any(isinstance(v, dict) and "class_type" in v for v in d.values())
    return d if ok else None


def find_sampler_nodes(prompt: dict) -> list[str]:
    out = []
    for nid, node in prompt.items():
        if not isinstance(node, dict):
            continue
        ct = str(node.get("class_type", ""))
        if any(h in ct.lower() for h in SAMPLER_HINTS):
            out.append(nid)
    return out


# --- プロンプトのたどり方 ---------------------------------------------------
#
# サンプラの positive / negative から線をさかのぼって、人が書いた文字の欄
# （＝「窓」）を集める。窓は {node, key, line, title, text, role} の形。
#   node  … API 形式のノード番号（サブグラフの中は "外:中"）
#   key   … そのノードの入力の名前
#   line  … 着替工房の服の窓のように、1 行だけを指すときの行番号（それ以外は None）
#   role  … 窓の名前から読んだ役目（"chara" / "outfit" / None）
# 同時に、実際にモデルへ入る文（つないだ・置き換えたあとの文）も組み立てる。

# 文字が入っている欄の名前
STR_KEYS = ("text", "text_g", "text_l", "prompt", "string", "positive", "wildcard_text",
            "value", "populated_text", "text_positive", "string_a", "string_b", "string_c",
            "string_d", "text_a", "text_b", "text_c", "text_d", "text1", "text2", "text3",
            "text4", "source")
# 決して読まない欄（区切り・正規表現・置き換え先・システムプロンプト・ネガティブ）
SKIP_KEYS = {"delimiter", "separator", "sep", "regex_pattern", "pattern", "replace",
             "replacement", "replace_with", "find", "search", "substring", "system_prompt",
             "negative", "negative_prompt", "text_negative", "neg", "clean_whitespace",
             "case_insensitive", "multiline", "dotall", "count"}
# 文字を運ばない線（ここから先はたどらない）
NON_TEXT_KEYS = {"clip", "model", "vae", "image", "images", "pixels", "latent", "latent_image",
                 "samples", "mask", "control_net", "upscale_model", "clip_vision",
                 "clip_vision_output", "style_model", "audio", "video", "noise", "guider",
                 "sigmas", "sampler", "seed", "noise_seed", "width", "height", "batch_size"}
KIGAE_CLASS = "KigaeKoboPrompt"
KIGAE_WINDOWS = ("品質・画風", "キャラ", "服", "ポーズ・表情", "背景・構図")
CHARA_WORDS = ("キャラ", "character", "chara", "人物", "容姿", "見た目")
OUTFIT_WORDS = ("服", "衣装", "outfit", "cloth", "costume", "コスチューム", "wear")
PROSE_CLASSES = ("TextEncodeQwenImage", "TextEncodeQwen")
_LABEL_RE = re.compile(r"^\s*【([^】]*)】\s*")


def node_title(node: dict) -> str:
    t = ((node or {}).get("_meta") or {}).get("title")
    return str(t) if t else ""


def window_role(title: str) -> str | None:
    t = (title or "").lower()
    if not t:
        return None
    if any(w in t for w in ("ネガ", "negative")):
        return "negative"
    if any(w.lower() in t for w in OUTFIT_WORDS):
        return "outfit"
    if any(w.lower() in t for w in CHARA_WORDS):
        return "chara"
    return None


def kigae_lines(text: str) -> list:
    """服の窓の行。[(行番号, ラベル, 中身)]。// や # で始まる行・空の行は除く。"""
    out = []
    for i, ln in enumerate(str(text or "").split("\n")):
        s = ln.strip()
        if not s or s.startswith("//") or s.startswith("#"):
            continue
        m = _LABEL_RE.match(s)
        label = m.group(1).strip() if m else ""
        body = s[m.end():].strip() if m else s
        out.append((i, label, body))
    return out


KIGAE_FILE_RE = re.compile(r"^(\d{1,3})_")


def kigae_number_from_filename(filename: str | None) -> int | None:
    """着替工房/01_メイド_00001_.png の 01。"""
    if not filename:
        return None
    m = KIGAE_FILE_RE.match(Path(str(filename)).name)
    return int(m.group(1)) if m else None


def _switch_side(inputs: dict):
    """切り替えノードの、いま有効な側の欄の名前。決まらなければ None。"""
    for k in ("switch", "boolean", "condition", "select", "on"):
        v = inputs.get(k)
        if isinstance(v, bool) or (isinstance(v, (int, float)) and not is_link(v)):
            if "on_true" in inputs or "on_false" in inputs:
                return "on_true" if bool(v) else "on_false"
            if "true" in inputs or "false" in inputs:
                return "true" if bool(v) else "false"
    return None


class Tracer:
    """1 つの API 形式ワークフローを読むための道具。"""

    def __init__(self, prompt: dict, filename: str | None = None):
        self.p = prompt
        self.filename = filename
        self.kigae_no = kigae_number_from_filename(filename)
        self.prose = False

    # -- 着替工房の専用ノード ------------------------------------------------
    def kigae_selected(self, nid: str):
        """その絵の服の行 (行番号, ラベル, 中身, 番号) か None（全部の行）。"""
        inputs = (self.p.get(nid) or {}).get("inputs") or {}
        lines = kigae_lines(inputs.get("服") if isinstance(inputs.get("服"), str) else "")
        no = self.kigae_no
        mode = str(inputs.get("服の出し方") or "")
        if no is None and "番号" in mode:
            v = inputs.get("番号")
            no = int(v) if isinstance(v, (int, float)) and not is_link(v) else None
        if no is None or not lines:
            return None
        if 1 <= no <= len(lines):
            i, label, body = lines[no - 1]
            return (i, label, body, no)
        return None

    def _kigae(self, nid: str, node: dict, seen, depth):
        inputs = node.get("inputs") or {}
        title = node_title(node)
        parts, segs = [], []
        sel = self.kigae_selected(nid)
        for k in KIGAE_WINDOWS:
            v = inputs.get(k)
            role = "chara" if k == "キャラ" else "outfit" if k == "服" else None
            if is_link(v):
                t, s = self.trace(v, seen, depth + 1)
                for x in s:
                    x.setdefault("role", role)
                segs += s
                if t:
                    parts.append(t)
                continue
            if not isinstance(v, str):
                continue
            if k == "服":
                if sel is not None:
                    i, label, body, no = sel
                    segs.append({"node": nid, "key": k, "line": i, "label": label, "no": no,
                                 "title": f"{title or KIGAE_CLASS}：{k}", "text": body,
                                 "role": role})
                    if body:
                        parts.append(body)
                else:
                    for i, label, body in kigae_lines(v):
                        segs.append({"node": nid, "key": k, "line": i, "label": label,
                                     "title": f"{title or KIGAE_CLASS}：{k}", "text": body,
                                     "role": role})
                        if body:
                            parts.append(body)
                continue
            segs.append({"node": nid, "key": k, "line": None,
                         "title": f"{title or KIGAE_CLASS}：{k}", "text": v, "role": role})
            if v.strip():
                parts.append(v.strip())
        return ", ".join(parts), segs

    # -- 本体 -----------------------------------------------------------------
    def trace(self, link, seen=None, depth: int = 0):
        """線 [ノード番号, 出口番号] の先にある文を (組み立てた文, 窓の一覧) で返す。"""
        if seen is None:
            seen = set()
        if not is_link(link) or depth > 40:
            return "", []
        nid, slot = str(link[0]), int(link[1])
        if (nid, slot) in seen:
            return "", []
        seen.add((nid, slot))
        node = self.p.get(nid)
        if not isinstance(node, dict):
            return "", []
        ct = str(node.get("class_type", ""))
        inputs = node.get("inputs") or {}
        title = node_title(node)

        if ct == KIGAE_CLASS:
            return self._kigae(nid, node, seen, depth) if slot == 0 else ("", [])

        def take(key):
            v = inputs.get(key)
            if is_link(v):
                t, s = self.trace(v, seen, depth + 1)
                return t, s
            if isinstance(v, str):
                return v.strip(), [{"node": nid, "key": key, "line": None, "title": title,
                                    "text": v, "role": window_role(title), "class_type": ct}]
            return "", []

        # 切り替え: 有効な側だけ
        side = _switch_side(inputs)
        if side:
            return take(side)

        # プロンプトとネガティブを 1 つで持つノード（TextEncodeQwenImage21 など）
        if "negative_prompt" in inputs and ("prompt" in inputs or "positive_prompt" in inputs):
            if any(c.lower() in ct.lower() for c in PROSE_CLASSES):
                self.prose = True
            if slot == 1:
                return take("negative_prompt")
            return take("prompt" if "prompt" in inputs else "positive_prompt")

        # positive / negative を通すノード（ControlNet など）は、出口で読み分ける
        if is_link(inputs.get("positive")) and is_link(inputs.get("negative")):
            return take("negative" if slot == 1 else "positive")

        # 文字を作り替えるノード
        lc = ct.lower()
        if "concat" in lc or "join" in lc:
            keys = [k for k in inputs if k not in SKIP_KEYS and k not in NON_TEXT_KEYS
                    and (is_link(inputs[k]) or isinstance(inputs[k], str))]
            delim = inputs.get("delimiter", inputs.get("separator", ", "))
            delim = delim if isinstance(delim, str) else ", "
            delim = delim.replace("\\n", "\n")
            texts, segs = [], []
            for k in keys:
                t, s = take(k)
                segs += s
                if t:
                    texts.append(t)
            return delim.join(texts), segs
        if "regex" in lc and ("replace" in lc or "sub" in lc):
            t, segs = take("string") if "string" in inputs else take("text")
            pat, rep = inputs.get("regex_pattern", inputs.get("pattern")), inputs.get("replace", "")
            if isinstance(pat, str) and isinstance(rep, str):
                flags = 0
                if inputs.get("case_insensitive"):
                    flags |= re.IGNORECASE
                if inputs.get("multiline"):
                    flags |= re.MULTILINE
                if inputs.get("dotall"):
                    flags |= re.DOTALL
                try:
                    cnt = inputs.get("count")
                    t = re.sub(pat, rep.replace("\\n", "\n"), t, count=int(cnt or 0), flags=flags)
                except Exception:
                    pass
            return t, segs
        if "replace" in lc and isinstance(inputs.get("find"), str):
            t, segs = take("string") if "string" in inputs else take("text")
            rep = inputs.get("replace")
            if isinstance(rep, str) and inputs["find"]:
                t = t.replace(inputs["find"], rep)
            return t, segs
        if "textgenerate" in lc or "llm" in lc or "enhanc" in lc:
            # 生成した文はファイルに残らないので、元にした人の文を読む
            for k in ("prompt", "text", "string"):
                if k in inputs:
                    return take(k)
            return "", []

        # ふつうのノード: 文字の欄があればそれ、なければ線をたどる
        texts, segs, hit = [], [], False
        for k in STR_KEYS:
            v = inputs.get(k)
            if isinstance(v, str):
                hit = True
                segs.append({"node": nid, "key": k, "line": None, "title": title, "text": v,
                             "role": window_role(title), "class_type": ct})
                if v.strip():
                    texts.append(v.strip())
        if hit:
            return "\n".join(texts), segs
        for k, v in inputs.items():
            if not is_link(v) or k in SKIP_KEYS or k in NON_TEXT_KEYS:
                continue
            if k.startswith(("images.", "image_", "image")):
                continue
            t, s = self.trace(v, seen, depth + 1)
            segs += s
            if t:
                texts.append(t)
        return "\n".join(texts), segs

    # -- サンプラから ---------------------------------------------------------
    def roots(self) -> list:
        """positive / negative を受けるノード（サンプラ・ガイダ）。steps が多い順。"""
        out = []
        for nid, node in self.p.items():
            if not isinstance(node, dict):
                continue
            lc = str(node.get("class_type", "")).lower()
            inputs = node.get("inputs") or {}
            if not ("sampler" in lc or "guider" in lc):
                continue
            pos = inputs.get("positive", inputs.get("conditioning"))
            if is_link(pos):
                score = sum(1 for k in ("steps", "cfg", "sampler_name") if k in inputs)
                out.append((score, nid))
        out.sort(key=lambda x: -x[0])
        return [n for _, n in out]

    def read(self) -> dict:
        """positive・negative の文と窓。"""
        pos_text = neg_text = None
        pos, neg = [], []
        seen_p, seen_n = set(), set()
        for nid in self.roots():
            inputs = self.p[nid].get("inputs") or {}
            pl = inputs.get("positive", inputs.get("conditioning"))
            t, s = self.trace(pl, set())
            if pos_text is None and t:
                pos_text = t
            for x in s:
                k = (x["node"], x["key"], x.get("line"))
                if k not in seen_p:
                    seen_p.add(k)
                    pos.append(x)
            nl = inputs.get("negative")
            if is_link(nl):
                t, s = self.trace(nl, set())
                if neg_text is None and t:
                    neg_text = t
                for x in s:
                    k = (x["node"], x["key"], x.get("line"))
                    if k not in seen_n:
                        seen_n.add(k)
                        neg.append(x)
        # ネガティブにも入っている窓は、書き換えの対象にしない
        neg_keys = {(x["node"], x["key"], x.get("line")) for x in neg}
        neg_fields = {(x["node"], x["key"]) for x in neg}
        pos = [x for x in pos if (x["node"], x["key"], x.get("line")) not in neg_keys
               and (x["node"], x["key"]) not in neg_fields and x.get("role") != "negative"]
        return {"positive": pos_text, "negative": neg_text, "pos": pos, "neg": neg,
                "neg_fields": neg_fields, "prose": self.prose}


def read_prompts(prompt: dict, filename: str | None = None) -> dict:
    return Tracer(prompt, filename).read()


PROSE_SPLIT = re.compile(r"[,、\n]")


def looks_like_prose(text: str | None) -> bool:
    """文章で書いたプロンプトか（タグの並びではないか）。"""
    if not text:
        return False
    chunks = [c.strip() for c in PROSE_SPLIT.split(text) if c.strip()]
    if not chunks:
        return False
    words = [len(c.split()) for c in chunks]
    long = sum(1 for w in words if w >= 5)
    return long / len(chunks) >= 0.5 or bool(re.search(r"[.!?。]\s", text + " ")) and long >= 1


def extract_workflow_info(prompt: dict, filename: str | None = None) -> dict:
    """API形式ワークフローから台帳に載せる情報を抜き出す。"""
    info = {
        "checkpoint": None,
        "positive": None,
        "negative": None,
        "sampler": None,
        "scheduler": None,
        "steps": None,
        "cfg": None,
        "seed": None,
        "loras": [],
        "node_types": [],
        "model_files": [],
        "prose": False,
        "refs": [],
    }

    node_types, model_files = set(), set()
    for nid, node in prompt.items():
        if not isinstance(node, dict):
            continue
        ct = str(node.get("class_type", ""))
        if ct:
            node_types.add(ct)
        inputs = node.get("inputs") or {}

        if ct in CKPT_CLASSES and not info["checkpoint"]:
            v = inputs.get(CKPT_CLASSES[ct])
            if isinstance(v, str):
                info["checkpoint"] = v

        if ct in LORA_CLASSES:
            nk, sk = LORA_CLASSES[ct]
            name = inputs.get(nk)
            st = inputs.get(sk)
            if isinstance(name, str) and name:
                info["loras"].append(
                    {"name": name, "strength": float(st) if isinstance(st, (int, float)) else None}
                )
        elif is_power_lora(ct):
            # rgthree の Power Lora Loader: lora_1, lora_2 … に {on, lora, strength}
            for k, v in power_entries(inputs):
                model_files.add(v["lora"])
                if v.get("on"):
                    st = v.get("strength")
                    info["loras"].append({"name": v["lora"],
                                          "strength": float(st) if isinstance(st, (int, float)) else None})

        for v in inputs.values():
            if isinstance(v, str) and v.lower().endswith(MODEL_SUFFIXES):
                model_files.add(v)

    info["node_types"] = sorted(node_types)
    info["model_files"] = sorted(model_files)

    # サンプラ系ノードから条件を拾う。steps が入っているものを優先。
    samplers = find_sampler_nodes(prompt)
    best = None
    for nid in samplers:
        inputs = (prompt[nid].get("inputs") or {})
        score = sum(1 for k in ("steps", "cfg", "sampler_name") if k in inputs)
        if best is None or score > best[0]:
            best = (score, nid)

    if best:
        nid = best[1]
        inputs = prompt[nid].get("inputs") or {}
        for k, dst, cast in (
            ("sampler_name", "sampler", str),
            ("scheduler", "scheduler", str),
            ("steps", "steps", int),
            ("cfg", "cfg", float),
        ):
            v = inputs.get(k)
            if v is not None and not is_link(v):
                try:
                    info[dst] = cast(v)
                except Exception:
                    pass
        for k in SEED_KEYS:
            v = inputs.get(k)
            if isinstance(v, (int, float)) and info["seed"] is None:
                info["seed"] = str(int(v))

    rd = read_prompts(prompt, filename)
    if rd["positive"]:
        info["positive"] = rd["positive"]
    # 注文の比べ方: キャラの窓があれば、その窓だけ（服だけ違う絵は同じ注文）
    chara_w = [x.get("text") or "" for x in rd["pos"] if x.get("role") == "chara"]
    info["order_text"] = "\n".join(chara_w) if any(t.strip() for t in chara_w) else None
    if rd["negative"]:
        info["negative"] = rd["negative"]

    # サンプラが無い / 拾えなかった場合は CLIPTextEncode を順に見る（ネガティブは選ばない）
    if not info["positive"]:
        texts = []
        for nid, node in prompt.items():
            if not isinstance(node, dict):
                continue
            if "cliptextencode" in str(node.get("class_type", "")).lower():
                if (str(nid), "text") in rd["neg_fields"] or window_role(node_title(node)) == "negative":
                    continue
                v = (node.get("inputs") or {}).get("text")
                if isinstance(v, str) and v.strip():
                    texts.append((nid, v.strip()))
        if texts:
            texts.sort(key=lambda x: str(x[0]))
            info["positive"] = texts[0][1]
    info["prose"] = bool(rd["prose"] or looks_like_prose(info["positive"]))
    info["refs"] = find_ref_images(prompt)
    info["order_key"] = order_key(info.get("order_text") or info["positive"], info["loras"])

    if info["seed"] is None:
        for nid, node in prompt.items():
            if not isinstance(node, dict):
                continue
            for k in SEED_KEYS:
                v = (node.get("inputs") or {}).get(k)
                if isinstance(v, (int, float)):
                    info["seed"] = str(int(v))
                    break
            if info["seed"]:
                break

    return info


def order_key(text: str | None, loras: list) -> str | None:
    """注文の鍵。ポジティブ（キャラの窓があれば窓だけ）と、使った LoRA（強さ 0 は除く）。
    seed・枚数・保存名は見ない。参照画像の中身は、キャラ帳（orders.py）が足して注文の署名にする。"""
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    if not t:
        return None
    names = sorted({str(l.get("name")) for l in (loras or [])
                    if l.get("name") and not (isinstance(l.get("strength"), (int, float))
                                              and abs(float(l["strength"])) < 0.05)})
    h = hashlib.sha1((t + "\n" + "|".join(names)).encode("utf-8")).hexdigest()
    return h[:24]


# --- 参照画像（Qwen-Image 2.1 などの image_1, image_2 …） --------------------

REF_KEY_RE = re.compile(r"^(?:images\.)?(image_?\d+)$")
LOAD_IMAGE_KEYS = ("image", "image_path", "filename")


def _trace_image(prompt: dict, link, depth: int = 0):
    """画像の線をさかのぼって、Load Image のノードとファイル名を探す。"""
    if not is_link(link) or depth > 12:
        return None
    nid = str(link[0])
    node = prompt.get(nid)
    if not isinstance(node, dict):
        return None
    ct = str(node.get("class_type", ""))
    inputs = node.get("inputs") or {}
    if "loadimage" in ct.lower():
        for k in LOAD_IMAGE_KEYS:
            v = inputs.get(k)
            if isinstance(v, str) and v:
                return {"node": nid, "key": k, "file": v, "class_type": ct}
        return None
    for k in ("image", "images", "pixels", "image1", "source"):
        if is_link(inputs.get(k)):
            return _trace_image(prompt, inputs[k], depth + 1)
    return None


def find_ref_images(prompt: dict) -> list:
    """参照画像の枠（image_1 …）と、そこへ入れた絵のファイル名。"""
    out, seen = [], set()
    for nid, node in prompt.items():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs") or {}
        if not ("negative_prompt" in inputs and "prompt" in inputs):
            continue
        for k, v in inputs.items():
            m = REF_KEY_RE.match(k)
            if not m or not is_link(v):
                continue
            hit = _trace_image(prompt, v)
            if not hit:
                continue
            slot = m.group(1).replace("image", "image_").replace("__", "_")
            if slot in seen:
                continue
            seen.add(slot)
            out.append(dict(hit, slot=slot, encoder=str(nid)))
    out.sort(key=lambda r: int(re.sub(r"\D", "", r["slot"]) or 0))
    return out


# --------------------------------------------------------------------------
# タグ正規化
# --------------------------------------------------------------------------

WEIGHT_RE = re.compile(r":\s*-?\d+(?:\.\d+)?\s*$")
LORA_TAG_RE = re.compile(r"<[^>]*>")


def normalize_tags(positive: str | None) -> list[str]:
    if not positive:
        return []
    txt = LORA_TAG_RE.sub(" ", positive)
    txt = txt.replace("\n", ",").replace("|", ",")
    out, seen = [], set()
    for chunk in txt.split(","):
        t = chunk.strip()
        if not t:
            continue
        # (tag:1.2) → tag / [tag] → tag / {tag} → tag
        for _ in range(4):
            t2 = t.strip()
            if len(t2) >= 2 and t2[0] in "([{" and t2[-1] in ")]}":
                t2 = t2[1:-1]
            t2 = WEIGHT_RE.sub("", t2).strip()
            if t2 == t:
                break
            t = t2
        t = t.replace("\\(", "(").replace("\\)", ")").replace("\\", "")
        t = re.sub(r"\s+", " ", t).strip().lower()
        if not t or t in ("break", "and"):
            continue
        if len(t) > 80:      # 文章っぽいものはタグ扱いしない
            continue
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out


# --------------------------------------------------------------------------
# 画像処理
# --------------------------------------------------------------------------

def dhash(im: Image.Image, size: int = 8) -> str:
    g = im.convert("L").resize((size + 1, size), Image.Resampling.LANCZOS)
    px = g.tobytes()
    bits = 0
    n = 0
    for row in range(size):
        base = row * (size + 1)
        for col in range(size):
            bits = (bits << 1) | (1 if px[base + col] > px[base + col + 1] else 0)
            n += 1
    return f"{bits:0{n // 4}x}"


DEGENERATE_HASHES = {"0" * 16, "f" * 16}


def useful_hash(h: str | None) -> str | None:
    """平坦な画像 (単色・べた塗り) は dHash が全0/全fに潰れて
    無関係な画像同士が同一判定されるので、重複判定から外す。"""
    return None if (not h or h.lower() in DEGENERATE_HASHES) else h


def thumb_path(image_id: int) -> Path:
    sub = f"{image_id % 256:02x}"
    return THUMB_DIR / sub / f"{image_id}.jpg"


def thumb_bytes(im: Image.Image) -> bytes:
    """デコード済み画像を JPEG バイト列に落とす。
    PIL の Image をそのまま持ち回すとメモリが持たないので、
    走査ワーカーの中でここまで済ませてしまう。"""
    t = im.copy()
    t.thumbnail((THUMB_MAX, THUMB_MAX), Image.Resampling.LANCZOS)
    if t.mode not in ("RGB", "L"):
        t = t.convert("RGB")
    buf = io.BytesIO()
    t.save(buf, "JPEG", quality=THUMB_QUALITY, optimize=True)
    t.close()
    return buf.getvalue()


def read_embedded(im: Image.Image) -> tuple[str | None, str | None]:
    """PNG tEXt / WebP・JPEG の EXIF から prompt / workflow を取り出す。"""
    info = im.info or {}
    api = info.get("prompt")
    ui = info.get("workflow")
    if isinstance(api, bytes):
        api = api.decode("utf-8", "replace")
    if isinstance(ui, bytes):
        ui = ui.decode("utf-8", "replace")

    if not api:
        # ComfyUI は WebP/JPEG では EXIF UserComment に入れることがある
        try:
            exif = im.getexif()
            for tag in (0x9286, 0x010E):  # UserComment, ImageDescription
                v = exif.get(tag)
                if not v:
                    continue
                if isinstance(v, bytes):
                    v = v.decode("utf-8", "replace")
                v = v.lstrip("\x00").replace("UNICODE\x00", "").strip()
                if "Prompt:" in v:
                    v = v.split("Prompt:", 1)[1]
                if v.strip().startswith("{"):
                    api = v.strip()
                    break
        except Exception:
            pass
    return api, ui


def scan_file(path: Path, root: Path, want_thumb: bool) -> dict | None:
    try:
        st = path.stat()
    except OSError:
        return None

    rec: dict = {
        "path": str(path),
        "root": str(root),
        "rel_path": str(path.relative_to(root)).replace("\\", "/"),
        "filename": path.name,
        "folder": str(path.parent.relative_to(root)).replace("\\", "/"),
        "mtime": st.st_mtime,
        "size": st.st_size,
        "width": None, "height": None, "dhash": None,
        "has_api": 0, "has_ui": 0,
        "checkpoint": None, "positive": None, "negative": None,
        "sampler": None, "scheduler": None, "steps": None,
        "cfg": None, "seed": None,
        "prompt_json": None, "workflow_json": None,
        "node_types": None, "model_files": None,
        "loras": [], "tags": [], "refs": [], "lineage": [], "_thumb": None,
        "indexed_at": time.time(), "order_key": None,
    }
    if rec["folder"] == ".":
        rec["folder"] = ""

    api_raw = ui_raw = None
    try:
        with Image.open(path) as im:
            rec["width"], rec["height"] = im.size
            api_raw, ui_raw = read_embedded(im)
            rec["lineage"] = lineage_rows((im.info or {}).get("souki"))
            im.load()
            rec["dhash"] = useful_hash(dhash(im))
            if want_thumb:
                rec["_thumb"] = thumb_bytes(im)
    except Exception:
        return rec

    if ui_raw:
        rec["has_ui"] = 1
        rec["workflow_json"] = ui_raw
    if api_raw:
        prompt = parse_api_prompt(api_raw)
        if prompt:
            rec["has_api"] = 1
            rec["prompt_json"] = json.dumps(prompt, ensure_ascii=False, separators=(",", ":"))
            info = extract_workflow_info(prompt, path.name)
            for k in ("checkpoint", "positive", "negative", "sampler",
                      "scheduler", "steps", "cfg", "seed"):
                rec[k] = info[k]
            rec["loras"] = info["loras"]
            rec["node_types"] = json.dumps(info["node_types"], ensure_ascii=False)
            rec["model_files"] = json.dumps(info["model_files"], ensure_ascii=False)
            # 文章で書いたプロンプトはタグ一覧に入れない（検索欄では探せる）
            rec["tags"] = [] if info["prose"] else normalize_tags(info["positive"])
            rec["refs"] = info["refs"]
            rec["order_key"] = info["order_key"]
    return rec


# --------------------------------------------------------------------------
# インデクサ
# --------------------------------------------------------------------------

INSERT_COLS = [
    "path", "root", "rel_path", "filename", "folder", "mtime", "size",
    "width", "height", "dhash", "has_api", "has_ui", "checkpoint",
    "positive", "negative", "sampler", "scheduler", "steps", "cfg",
    "seed", "prompt_json", "workflow_json", "node_types", "model_files",
    "indexed_at", "order_key",
]


def run_index(dirs: list[str], full: bool = False, workers: int = 6,
              progress=None) -> dict:
    con = connect()
    cur = con.cursor()

    known = {}
    for r in cur.execute("SELECT id, path, mtime, size FROM images"):
        known[r["path"]] = (r["id"], r["mtime"], r["size"])

    stats = {"total_found": 0, "scanned": 0, "with_api": 0, "no_meta": 0,
             "errors": 0, "removed": 0, "moved": 0, "skipped_roots": [],
             "elapsed": 0.0}
    t0 = time.time()

    # --- 走査できたフォルダだけを削除判定の対象にする ------------------
    # 外付け・別ドライブが繋がっていないときに、そこの記録を
    # 「消えたファイル」と誤判定して台帳ごと消してしまわないための防波堤。
    reachable: list[Path] = []
    for d in dirs:
        root = Path(d).expanduser()
        if root.is_dir():
            reachable.append(root)
        else:
            stats["skipped_roots"].append(str(root))
            sys.stderr.write(f"  !! フォルダに到達できません（この分は台帳を保持します）: {root}\n")

    if not reachable:
        con.close()
        stats["elapsed"] = time.time() - t0
        return stats

    def under_scan(p: str) -> bool:
        try:
            rp = Path(p)
        except Exception:
            return False
        return any(rp.is_relative_to(r) for r in reachable)

    # --- 全ファイルを列挙 ---------------------------------------------
    found: list[tuple[Path, Path, os.stat_result]] = []
    seen_paths = set()
    for root in reachable:
        for p in root.rglob("*"):
            if p.suffix.lower() not in SCAN_EXTS or not p.is_file():
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            seen_paths.add(str(p))
            found.append((p, root, st))
    stats["total_found"] = len(seen_paths)

    # --- 消えたファイル（到達できたフォルダ配下のみ）------------------
    gone = {p: known[p] for p in known if p not in seen_paths and under_scan(p)}

    # --- 移動の検出 ----------------------------------------------------
    # C: から K: へ退避したときに、同じ中身を読み直すのは無駄なので、
    # ファイル名とサイズが一致する「消えた記録」があればパスだけ書き換える。
    # 一意に決まる場合だけ移動とみなす（曖昧なら普通に読み直す）。
    move_pool: dict[tuple, list[str]] = {}
    for p, (iid, mt, sz) in gone.items():
        move_pool.setdefault((Path(p).name, sz), []).append(p)

    targets: list[tuple[Path, Path]] = []
    moves: list[tuple[str, Path, Path]] = []
    for p, root, st in found:
        sp = str(p)
        if sp in known:
            _id, mt, sz = known[sp]
            if not full and abs(st.st_mtime - (mt or 0)) < 1 and st.st_size == sz:
                continue
            targets.append((p, root))
            continue
        cand = move_pool.get((p.name, st.st_size)) if not full else None
        if cand and len(cand) == 1:
            moves.append((cand[0], p, root))
            move_pool.pop((p.name, st.st_size))
        else:
            targets.append((p, root))

    for old_path, p, root in moves:
        iid = gone.pop(old_path)[0]
        rel = str(p.relative_to(root)).replace("\\", "/")
        folder = str(p.parent.relative_to(root)).replace("\\", "/")
        mt = p.stat().st_mtime
        cur.execute(
            "UPDATE images SET path=?, root=?, rel_path=?, folder=?, mtime=? WHERE id=?",
            (str(p), str(root), rel, "" if folder == "." else folder, mt, iid),
        )
        # 同じファイルが場所を変えただけなので、キャラの解析結果もそのまま使う
        try:
            cur.execute("UPDATE c_analysis SET mtime=? WHERE image_id=?", (mt, iid))
        except sqlite3.Error:
            pass
    stats["moved"] = len(moves)
    if moves:
        con.commit()

    def worker(item):
        p, root = item
        try:
            return scan_file(p, root, True)
        except Exception:
            return {"__error__": str(p), "trace": traceback.format_exc()}

    # 読み直す前の見た目（dHash と大きさ）を控えておく。中身が同じなら
    # キャラの判定結果を残せる（メタデータだけ書き換わった場合など）。
    before = {}
    for i in range(0, len(targets), 800):
        paths = [str(p) for p, _ in targets[i:i + 800] if str(p) in known]
        if paths:
            qm = ",".join("?" * len(paths))
            for r in cur.execute(f"SELECT id, dhash, width, height FROM images "
                                 f"WHERE path IN ({qm})", paths):
                before[r["id"]] = (r["dhash"], r["width"], r["height"])
    new_ids: list[int] = []

    # ThreadPoolExecutor.map は渡した分を一度に全部投入してしまうので、
    # チャンクに切って処理する。こうしないと数万枚でメモリが尽きる。
    CHUNK = 240
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for i in range(0, len(targets), CHUNK):
            batch = []
            for rec in ex.map(worker, targets[i:i + CHUNK]):
                if rec is None:
                    continue
                if "__error__" in rec:
                    stats["errors"] += 1
                    continue
                batch.append(rec)
                stats["scanned"] += 1
                if rec["has_api"]:
                    stats["with_api"] += 1
                else:
                    stats["no_meta"] += 1
            if batch:
                new_ids += _flush(con, cur, batch, known)
            if progress:
                progress(stats["scanned"], len(targets))

    # --- キャラの記録の後始末 -------------------------------------------
    # 読み直した絵のうち、見た目が変わっていないものは判定を残す。
    # 消えた絵と同じ見た目の絵が新しく現れたら（リネームやメタデータの
    # 削除で保存し直されたもの）、顔と確定をそちらへ引き継ぐ。
    chara_mod = load_chara()
    if chara_mod is not None:
        chara_mod.connect().close()
        if before:
            ids = list(before)
            same = []
            for i in range(0, len(ids), 800):
                ch = ids[i:i + 800]
                qm = ",".join("?" * len(ch))
                for r in cur.execute(f"SELECT id, dhash, width, height, mtime, size "
                                     f"FROM images WHERE id IN ({qm})", ch):
                    if useful_hash(r["dhash"]) and before[r["id"]] == (r["dhash"], r["width"],
                                                                         r["height"]):
                        same.append(r)
            for r in same:
                tags = [t[0] for t in cur.execute("SELECT tag FROM tags WHERE image_id=?",
                                                  (r["id"],))]
                words = chara_mod.identity_slots(tags)
                words["multi"] = chara_mod.multi_hint(tags)
                cur.execute("UPDATE c_analysis SET mtime=?, size=?, words=? WHERE image_id=?",
                            (r["mtime"], r["size"], json.dumps(words, ensure_ascii=False),
                             r["id"]))
            stats["kept_analysis"] = len(same)
        if gone and new_ids:
            look = {}
            for i in range(0, len(new_ids), 800):
                ch = new_ids[i:i + 800]
                qm = ",".join("?" * len(ch))
                for r in cur.execute(f"SELECT id, dhash, width, height FROM images "
                                     f"WHERE id IN ({qm})", ch):
                    if useful_hash(r["dhash"]):
                        look.setdefault((r["dhash"], r["width"], r["height"]), []).append(r["id"])
            moved = 0
            gone_ids = [v[0] for v in gone.values()]
            for i in range(0, len(gone_ids), 800):
                ch = gone_ids[i:i + 800]
                qm = ",".join("?" * len(ch))
                for r in list(cur.execute(f"SELECT id, dhash, width, height FROM images "
                                          f"WHERE id IN ({qm})", ch)):
                    cands = look.get((r["dhash"], r["width"], r["height"])) or []
                    if len(cands) == 1 and chara_mod.transfer_image(con, r["id"], cands[0]):
                        moved += 1
            stats["transferred"] = moved
        con.commit()

    # --- 本当に消えたものを台帳から落とす ------------------------------
    if gone:
        gone_list = list(gone)
        for i in range(0, len(gone_list), 500):
            chunk = gone_list[i:i + 500]
            ids = [gone[p][0] for p in chunk]
            qm = ",".join("?" * len(ids))
            cur.execute(f"DELETE FROM images WHERE id IN ({qm})", ids)
            cur.execute(f"DELETE FROM loras  WHERE image_id IN ({qm})", ids)
            cur.execute(f"DELETE FROM tags   WHERE image_id IN ({qm})", ids)
            cur.execute(f"DELETE FROM refs   WHERE image_id IN ({qm})", ids)
            cur.execute(f"DELETE FROM lineage WHERE image_id IN ({qm})", ids)
            if chara_mod is not None:
                chara_mod.purge_images(con, ids)
            for iid in ids:
                try:
                    thumb_path(iid).unlink(missing_ok=True)
                except OSError:
                    pass
        stats["removed"] = len(gone_list)
        bump_ledger_gen(cur)
        con.commit()

    con.commit()
    cur.execute("INSERT OR REPLACE INTO meta(key,val) VALUES('last_index',?)",
                (str(time.time()),))
    cur.execute("INSERT OR REPLACE INTO meta(key,val) VALUES('roots',?)",
                (json.dumps(dirs, ensure_ascii=False),))
    con.commit()
    try:
        con.execute("PRAGMA optimize")
    except Exception:
        pass
    con.close()
    stats["elapsed"] = time.time() - t0
    return stats


def _flush(con, cur, batch: list[dict], known: dict) -> list[int]:
    """書き込んで、新しく台帳に載った画像の id を返す。"""
    fresh = []
    for rec in batch:
        vals = [rec[c] for c in INSERT_COLS]
        cur.execute(
            f"INSERT INTO images ({','.join(INSERT_COLS)}) "
            f"VALUES ({','.join('?' * len(INSERT_COLS))}) "
            f"ON CONFLICT(path) DO UPDATE SET "
            + ",".join(f"{c}=excluded.{c}" for c in INSERT_COLS if c != "path"),
            vals,
        )
        row = cur.execute("SELECT id FROM images WHERE path=?", (rec["path"],)).fetchone()
        iid = row["id"]
        if rec["path"] not in known:
            fresh.append(iid)
        cur.execute("DELETE FROM loras WHERE image_id=?", (iid,))
        cur.execute("DELETE FROM tags  WHERE image_id=?", (iid,))
        write_refs(cur, iid, rec.get("refs") or [])
        write_lineage(cur, iid, rec.get("lineage") or [])
        if rec["loras"]:
            cur.executemany(
                "INSERT INTO loras(image_id,name,strength) VALUES(?,?,?)",
                [(iid, l["name"], l["strength"]) for l in rec["loras"]],
            )
        if rec["tags"]:
            cur.executemany(
                "INSERT INTO tags(image_id,tag) VALUES(?,?)",
                [(iid, t) for t in rec["tags"]],
            )
        tb = rec.pop("_thumb", None)
        if tb:
            try:
                tp = thumb_path(iid)
                tp.parent.mkdir(parents=True, exist_ok=True)
                tp.write_bytes(tb)
            except Exception:
                pass
    if batch:
        bump_ledger_gen(cur)
    con.commit()
    return fresh


def bump_ledger_gen(cur) -> None:
    """台帳（images）が変わったしるし。キャラ帳の注文はこれを見て作り直す。
    （images の後ろのほうの列を毎回集計すると、ワークフローの大きな列を全部読むことになり、とても重い）"""
    cur.execute("INSERT OR REPLACE INTO meta(key,val) VALUES('ledger_gen',?)", (json.dumps(time.time()),))


# --------------------------------------------------------------------------
# 参照画像の控え（data/refs）
# --------------------------------------------------------------------------

REF_DIR = DATA_DIR / "refs"


def write_refs(cur, iid: int, refs: list) -> None:
    """その絵の参照画像の記録を書き直す。控えの印（sha）は、同じ枠・同じファイル名なら残す。"""
    old = {(r[0], r[1]): r[2] for r in cur.execute(
        "SELECT slot, filename, sha FROM refs WHERE image_id=?", (iid,))}
    cur.execute("DELETE FROM refs WHERE image_id=?", (iid,))
    for r in refs or []:
        cur.execute("INSERT INTO refs(image_id, slot, node, filename, sha) VALUES(?,?,?,?,?)",
                    (iid, r["slot"], r.get("node"), r["file"], old.get((r["slot"], r["file"]))))


def ref_file_path(sha: str, ext: str | None = None) -> Path:
    return REF_DIR / sha[:2] / f"{sha}{ext or '.png'}"


def comfy_input_dirs(cfg: dict) -> list[Path]:
    out = []
    if cfg.get("comfy_input"):
        out.append(Path(cfg["comfy_input"]))
    for root in comfy_roots(cfg):
        out.append(root / "input")
    return [d for d in out if d.is_dir()]


def _split_input_name(name: str) -> tuple[str, str]:
    """LoadImage の値（"sub/a.png [input]" など）を (subfolder, filename) に。"""
    n = re.sub(r"\s*\[(input|output|temp)\]\s*$", "", str(name or "")).replace("\\", "/")
    if "/" in n:
        sub, fn = n.rsplit("/", 1)
        return sub, fn
    return "", n


def read_input_file(cfg: dict, base: str, name: str) -> bytes | None:
    """ComfyUI の input にある絵を読む。フォルダから直接、だめなら /view で。"""
    sub, fn = _split_input_name(name)
    for d in comfy_input_dirs(cfg):
        p = d / sub / fn if sub else d / fn
        try:
            if p.is_file():
                return p.read_bytes()
        except OSError:
            pass
    try:
        qs = urllib.parse.urlencode({"filename": fn, "subfolder": sub, "type": "input"})
        with urllib.request.urlopen(f"{base.rstrip('/')}/view?{qs}", timeout=20) as r:
            if r.status == 200:
                return r.read()
    except Exception:
        pass
    return None


def capture_refs(cfg: dict, base: str, image_ids=None, limit: int = 400) -> dict:
    """控えのない参照画像を ComfyUI の input から写しておく。中身が同じものは 1 つ。
    台帳の絵と同じ絵なら「元の絵」としてつなぐ。"""
    import hashlib
    con = connect()
    try:
        if image_ids:
            qm = ",".join("?" * len(image_ids))
            names = [r[0] for r in con.execute(
                f"SELECT DISTINCT filename FROM refs WHERE sha IS NULL AND image_id IN ({qm})",
                list(image_ids))]
        else:
            names = [r[0] for r in con.execute(
                "SELECT DISTINCT filename FROM refs WHERE sha IS NULL LIMIT ?", (limit,))]
        got = missing = 0
        for name in names:
            data = read_input_file(cfg, base, name)
            if not data:
                missing += 1
                continue
            sha = hashlib.sha256(data).hexdigest()
            row = con.execute("SELECT sha FROM ref_files WHERE sha=?", (sha,)).fetchone()
            if not row:
                ext = Path(_split_input_name(name)[1]).suffix.lower() or ".png"
                w = h = dh = None
                try:
                    with Image.open(io.BytesIO(data)) as im:
                        w, h = im.size
                        im.load()
                        dh = useful_hash(dhash(im))
                except Exception:
                    pass
                fp = ref_file_path(sha, ext)
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_bytes(data)
                src = None
                if dh:
                    r = con.execute("SELECT id FROM images WHERE dhash=? AND width=? AND height=? "
                                    "ORDER BY mtime LIMIT 1", (dh, w, h)).fetchone()
                    src = r[0] if r else None
                con.execute("INSERT OR REPLACE INTO ref_files(sha, ext, size, width, height, dhash, "
                            "src_image_id, first_name, saved_at) VALUES(?,?,?,?,?,?,?,?,?)",
                            (sha, ext, len(data), w, h, dh, src, name, time.time()))
            con.execute("UPDATE refs SET sha=? WHERE filename=? AND sha IS NULL", (sha, name))
            got += 1
        con.commit()
        return {"captured": got, "missing": missing}
    finally:
        con.close()


def link_ref_sources() -> int:
    """控えのうち、まだ元の絵が分かっていないものを台帳と突き合わせる（新しく台帳に載った絵）。"""
    con = connect()
    try:
        n = 0
        for sha, dh, w, h in list(con.execute(
                "SELECT sha, dhash, width, height FROM ref_files WHERE src_image_id IS NULL "
                "AND dhash IS NOT NULL")):
            r = con.execute("SELECT id FROM images WHERE dhash=? AND width=? AND height=? "
                            "ORDER BY mtime LIMIT 1", (dh, w, h)).fetchone()
            if r:
                con.execute("UPDATE ref_files SET src_image_id=? WHERE sha=?", (r[0], sha))
                n += 1
        con.commit()
        return n
    finally:
        con.close()


def image_refs(image_id: int) -> list:
    rows = q("SELECT r.slot, r.node, r.filename, r.sha, f.ext, f.width, f.height, f.src_image_id "
             "FROM refs r LEFT JOIN ref_files f ON f.sha=r.sha WHERE r.image_id=?", (image_id,))
    rows.sort(key=lambda r: int(re.sub(r"\D", "", r["slot"]) or 0))
    # 想起が参照画像を差し替えたときは、記録に元の絵がそのまま書いてある（絵柄で探すより確か）
    lin = {r["slot"]: r for r in q("SELECT slot, src_path, src_file, src_dhash, src_size FROM lineage "
                                    "WHERE image_id=? AND kind='ref'", (image_id,))}
    for r in rows:
        l = lin.get(r["slot"])
        if l:
            sid = resolve_image(l["src_path"], l["src_file"], l["src_dhash"], l["src_size"])
            if sid:
                r["src_image_id"] = sid
        r["kept"] = bool(r["sha"] and r["ext"] and ref_file_path(r["sha"], r["ext"]).exists())
        r["url"] = f"/ref/{r['sha']}" if r["kept"] else None
        if r["src_image_id"]:
            s = q("SELECT filename FROM images WHERE id=?", (r["src_image_id"],))
            r["src_filename"] = s[0]["filename"] if s else None
    return rows


# --------------------------------------------------------------------------
# 差し替えの記録 — 投入した PNG に「どの絵から・誰に・どの服で」を残し、台帳でつなぐ
# --------------------------------------------------------------------------

def lineage_rows(raw) -> list:
    """PNG の souki（想起が投入のときに入れた記録）を、台帳の行にする。"""
    if raw is None:
        return []
    try:
        d = json.loads(raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw) \
            if not isinstance(raw, dict) else raw
    except Exception:
        return []
    if not isinstance(d, dict):
        return []
    out = []
    outfit = d.get("outfit")
    oj = json.dumps(outfit, ensure_ascii=False) if outfit else None
    src = d.get("source") if isinstance(d.get("source"), dict) else None
    if src:
        out.append({"kind": "source", "slot": None, "src_path": src.get("path"),
                    "src_file": src.get("file"), "src_dhash": src.get("dhash"),
                    "src_size": src.get("size"), "to_chara": d.get("to"), "from_chara": d.get("from"),
                    "outfit": oj, "data": json.dumps(d, ensure_ascii=False)[:4000]})
    for slot, r in (d.get("refs") or {}).items():
        if isinstance(r, dict):
            out.append({"kind": "ref", "slot": str(slot), "src_path": r.get("path"),
                        "src_file": r.get("file"), "src_dhash": r.get("dhash"),
                        "src_size": r.get("size"), "to_chara": d.get("to"),
                        "from_chara": d.get("from"), "outfit": None, "data": None})
    return out


LINEAGE_COLS = ("kind", "slot", "src_path", "src_file", "src_dhash", "src_size", "to_chara",
                "from_chara", "outfit", "data")


def write_lineage(cur, iid: int, rows: list) -> None:
    cur.execute("DELETE FROM lineage WHERE image_id=?", (iid,))
    for r in rows or []:
        cur.execute(f"INSERT INTO lineage(image_id,{','.join(LINEAGE_COLS)}) "
                    f"VALUES(?{',?' * len(LINEAGE_COLS)})", [iid] + [r.get(c) for c in LINEAGE_COLS])


def resolve_image(path=None, file=None, dhash=None, size=None) -> int | None:
    """記録にある絵が、台帳のどの絵か（場所 → 絵柄と名前 → 名前と大きさ の順に探す）。"""
    if path:
        r = q("SELECT id FROM images WHERE path=?", (path,))
        if r:
            return r[0]["id"]
    if dhash and file:
        r = q("SELECT id FROM images WHERE dhash=? AND filename=? ORDER BY mtime LIMIT 1", (dhash, file))
        if r:
            return r[0]["id"]
    if file and size:
        r = q("SELECT id FROM images WHERE filename=? AND size=? ORDER BY mtime LIMIT 1", (file, size))
        if r:
            return r[0]["id"]
    return None


def image_record(image_id: int) -> dict:
    """その絵の場所と見た目の印（記録に書く形）。"""
    r = q("SELECT path, filename, dhash, size FROM images WHERE id=?", (image_id,))
    if not r:
        return {}
    r = r[0]
    return {"file": r["filename"], "path": r["path"], "dhash": r["dhash"], "size": r["size"]}


def made_from(image_id: int) -> list:
    """この絵の元（想起の記録から）。[{kind, slot, image_id, filename, to, from, outfit}]"""
    out = []
    for r in q("SELECT * FROM lineage WHERE image_id=? ORDER BY kind DESC, slot", (image_id,)):
        sid = resolve_image(r["src_path"], r["src_file"], r["src_dhash"], r["src_size"])
        out.append({"kind": r["kind"], "slot": r["slot"], "image_id": sid,
                    "filename": r["src_file"], "to": r["to_chara"], "from": r["from_chara"],
                    "outfit": json.loads(r["outfit"]) if r["outfit"] else None})
    return out


def made_here(image_id: int, limit: int = 80) -> list:
    """この絵から作った絵（想起の記録と、参照画像にした絵）。新しい順。"""
    me = q("SELECT path, filename, dhash FROM images WHERE id=?", (image_id,))
    if not me:
        return []
    me = me[0]
    rows = q("SELECT l.image_id, l.kind, l.slot, l.to_chara, i.filename, i.mtime FROM lineage l "
             "JOIN images i ON i.id=l.image_id WHERE l.image_id<>? AND (l.src_path=? "
             "OR (l.src_dhash IS NOT NULL AND l.src_dhash=? AND l.src_file=?))",
             (image_id, me["path"], me["dhash"], me["filename"]))
    rows += q("SELECT r.image_id, 'ref' AS kind, r.slot, NULL AS to_chara, i.filename, i.mtime "
              "FROM ref_files f JOIN refs r ON r.sha=f.sha JOIN images i ON i.id=r.image_id "
              "WHERE f.src_image_id=? AND r.image_id<>?", (image_id, image_id))
    best = {}
    for r in rows:
        e = best.get(r["image_id"])
        if e is None or (e["kind"] == "ref" and r["kind"] == "source"):
            best[r["image_id"]] = {"image_id": r["image_id"], "kind": r["kind"], "slot": r["slot"],
                                   "to": r["to_chara"], "filename": r["filename"], "mtime": r["mtime"]}
    out = sorted(best.values(), key=lambda x: -(x["mtime"] or 0))
    return out[:limit]


# --------------------------------------------------------------------------
# 台帳の読み直し（読み取り方を直した版で、保存してあるワークフローから）
# --------------------------------------------------------------------------

PARSE_VERSION = "3.0.0"      # 読み取り方を変えたら上げる。上がっていれば起動時に 1 回読み直す


def reparse_ledger(progress=None, force: bool = False) -> dict:
    """保存してあるワークフロー（prompt_json）から、ポジティブ・ネガティブ・タグ・参照画像を
    読み直す。画像ファイルは読まない。直った絵は、キャラ帳の特徴語も読み直す。"""
    con = connect()
    cur = con.cursor()
    st = {"checked": 0, "changed": 0, "multi": 0, "skipped": False}
    try:
        row = cur.execute("SELECT val FROM meta WHERE key='parse_version'").fetchone()
        if row and row[0] == PARSE_VERSION and not force:
            st["skipped"] = True
            return st
        total = cur.execute("SELECT COUNT(*) FROM images WHERE prompt_json IS NOT NULL").fetchone()[0]
        last, changed = 0, []
        while True:
            rows = list(cur.execute(
                "SELECT id, filename, prompt_json, positive, negative, order_key FROM images "
                "WHERE prompt_json IS NOT NULL AND id>? ORDER BY id LIMIT 500", (last,)))
            if not rows:
                break
            for r in rows:
                last = r["id"]
                st["checked"] += 1
                try:
                    info = extract_workflow_info(json.loads(r["prompt_json"]), r["filename"])
                except Exception:
                    continue
                write_refs(cur, r["id"], info["refs"])
                if info["order_key"] != r["order_key"]:
                    # v3.0 から: 注文の鍵（キャラ帳の「注文で仕分ける」）
                    cur.execute("UPDATE images SET order_key=? WHERE id=?", (info["order_key"], r["id"]))
                    bump_ledger_gen(cur)
                if any(is_power_lora(c) for c in info["node_types"]):
                    # v2.5.0 から Power Lora Loader の LoRA も台帳に載せる
                    cur.execute("DELETE FROM loras WHERE image_id=?", (r["id"],))
                    cur.executemany("INSERT INTO loras(image_id,name,strength) VALUES(?,?,?)",
                                    [(r["id"], x["name"], x["strength"]) for x in info["loras"]])
                if (info["positive"] == r["positive"] and info["negative"] == r["negative"]
                        and not info["prose"]):
                    continue
                tags = [] if info["prose"] else normalize_tags(info["positive"])
                cur.execute("UPDATE images SET positive=?, negative=? WHERE id=?",
                            (info["positive"], info["negative"], r["id"]))
                cur.execute("DELETE FROM tags WHERE image_id=?", (r["id"],))
                cur.executemany("INSERT INTO tags(image_id,tag) VALUES(?,?)",
                                [(r["id"], t) for t in tags])
                if info["positive"] != r["positive"] or info["negative"] != r["negative"]:
                    changed.append((r["id"], tags))
            con.commit()
            if progress:
                progress(st["checked"], total)
        st["changed"] = len(changed)
        chara_mod = load_chara()
        if chara_mod is not None and changed:
            chara_mod.connect().close()
            for iid, tags in changed:
                words = chara_mod.identity_slots(tags)
                words["multi"] = chara_mod.multi_hint(tags)
                cur.execute("UPDATE c_analysis SET words=? WHERE image_id=?",
                            (json.dumps(words, ensure_ascii=False), iid))
                if words["multi"]:
                    # 「2 人以上」と分かった絵は 1 人扱いをやめる（逆は変えない）
                    cur.execute("UPDATE c_instances SET solo=0 WHERE image_id=? AND solo=1", (iid,))
                    st["multi"] += cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
            con.commit()
            try:
                chara_mod.ENGINE.invalidate()
                chara_mod.request_engine()
            except Exception:
                pass
        if changed:
            _TRAITS_CACHE.clear()
            _CHARTAGS_CACHE.update({"tags": None, "at": 0.0})
            _USUAL_CACHE.clear()
        cur.execute("INSERT OR REPLACE INTO meta(key,val) VALUES('parse_version',?)", (PARSE_VERSION,))
        con.commit()
        return st
    finally:
        con.close()


# --------------------------------------------------------------------------
# ComfyUI クライアント
# --------------------------------------------------------------------------

class ComfyClient:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self._obj = None
        self._obj_at = 0.0
        self._obj_ms = 0.0
        self._obj_err = None
        self._fetching = False
        self._lock = threading.Lock()

    def _get(self, path: str, timeout: float = 20):
        req = urllib.request.Request(self.base + path, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    def object_info(self, force: bool = False):
        """今持っている object_info を返す。無ければ None。

        ComfyUI はこの要求のたびにモデルフォルダを走査するので、
        構成によっては応答に数秒かかる。要求の中で待つと、その裏で
        画面の表示まで巻き込んで止まる。だから取得は裏で行い、
        呼び出し側は「今あるもの」だけを受け取る。"""
        with self._lock:
            fresh = self._obj is not None and (time.time() - self._obj_at) < 900
            if fresh and not force:
                return self._obj
            if self._fetching:
                return self._obj          # 取得中。今あるもので済ませる
            self._fetching = True
        threading.Thread(target=self._fetch_object_info, daemon=True).start()
        return self._obj

    def _fetch_object_info(self) -> None:
        """取得と解釈は重い。画面の初回表示と重ならないよう、
        少し待ってから始める。ランプは後から灯ればよい。"""
        time.sleep(2.0)
        t0 = time.time()
        try:
            data = self._get("/object_info", timeout=120)
            with self._lock:
                self._obj = data
                self._obj_at = time.time()
                self._obj_ms = (time.time() - t0) * 1000
        except Exception as e:
            with self._lock:
                self._obj_err = str(e)
                self._obj_at = time.time() - 840   # 1分後に再挑戦
        finally:
            with self._lock:
                self._fetching = False

    def ping_now(self, timeout: float = 5) -> dict:
        """その場で 1 回だけ問い合わせる（起動時の表示用）。"""
        try:
            q = self._get("/queue", timeout=timeout)
            return {"online": True, "state": "ok", "running": len(q.get("queue_running", [])),
                    "pending": len(q.get("queue_pending", []))}
        except Exception as e:
            return {"online": False, "state": "down", "error": str(e)}

    def ping(self) -> dict:
        """ComfyUI の様子（裏で 3 秒ごとに問い合わせた結果を返す。ここでは待たない）。

        生成中、とくにモデルを読み込んでいる間は、ComfyUI の返事が一時的に遅れることがある。
        1 回返事が遅れただけで「未接続」にすると投入できなくなるので、
          ok   … 返事があった
          slow … 返事が遅れているが、少し前（2 分以内）までは返事があった（生成中かも）
          down … つながらない（拒否された、または 2 分以上返事がない）
        の 3 段で返す。投入は down でも試せる（画面は知らせるだけ）。"""
        with self._lock:
            if not getattr(self, "_pinger", None):
                self._pinger = threading.Thread(target=self._ping_loop, daemon=True,
                                                name="souki-comfy-ping")
                self._ping_state = {"online": False, "state": "down", "running": 0,
                                    "pending": 0, "checking": True}
                self._pinger.start()
            return dict(self._ping_state)

    def stop(self) -> None:
        self._stopped = True

    def _ping_loop(self) -> None:
        last_ok = 0.0
        last = {"running": 0, "pending": 0}
        while not getattr(self, "_stopped", False):
            t0 = time.time()
            try:
                q = self._get("/queue", timeout=4)
                last = {"running": len(q.get("queue_running", [])),
                        "pending": len(q.get("queue_pending", []))}
                last_ok = time.time()
                st = {"online": True, "state": "ok", **last,
                      "ms": round((time.time() - t0) * 1000)}
            except Exception as e:
                refused = isinstance(getattr(e, "reason", None), ConnectionRefusedError) or \
                    isinstance(e, ConnectionRefusedError)
                if not refused and last_ok and time.time() - last_ok < 120:
                    st = {"online": True, "state": "slow", **last,
                          "since": round(time.time() - last_ok), "error": str(e)}
                else:
                    st = {"online": False, "state": "down", "running": 0, "pending": 0,
                          "error": str(e)}
            with self._lock:
                self._ping_state = st
            time.sleep(max(0.5, 3.0 - (time.time() - t0)))

    def bridge(self) -> dict:
        """ComfyUI に想起の受け口（souki_bridge）が入っているか。"""
        try:
            d = self._get("/souki/ping", timeout=5)
            return {"online": True, "installed": True, "version": d.get("version"),
                    "clients": int(d.get("clients") or 0)}
        except urllib.error.HTTPError as e:
            return {"online": True, "installed": False, "status": e.code}
        except Exception as e:
            return {"online": False, "installed": False, "error": str(e)}

    def open_in_ui(self, data: dict) -> dict:
        """開いている ComfyUI の画面にワークフローを読み込ませる（受け口が要る）。"""
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.base + "/souki/open", data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                d = json.loads(r.read().decode("utf-8"))
                return {"ok": bool(d.get("ok")), "how": "bridge",
                        "clients": int(d.get("clients") or 0), "error": d.get("error")}
        except urllib.error.HTTPError as e:
            if e.code in (404, 405):
                return {"ok": False, "no_bridge": True}
            return {"ok": False, "error": f"ComfyUI が受け付けませんでした（{e.code}）"}
        except Exception as e:
            return {"ok": False, "offline": True, "error": f"ComfyUI に届きません: {e}"}

    def has_input(self, name: str) -> bool | None:
        """ComfyUI の input にその絵があるか。分からなければ None。"""
        sub, fn = _split_input_name(name)
        qs = urllib.parse.urlencode({"filename": fn, "subfolder": sub, "type": "input"})
        req = urllib.request.Request(f"{self.base}/view?{qs}", method="GET")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status == 200
        except urllib.error.HTTPError as e:
            return False if e.code == 404 else None
        except Exception:
            return None

    def upload_image(self, name: str, data: bytes) -> dict:
        """ComfyUI の input に絵を送る（POST /upload/image）。同じ名前で戻す。"""
        sub, fn = _split_input_name(name)
        boundary = "----souki" + "%016x" % random.getrandbits(64)
        parts = []

        def field(k, v):
            parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n"
                         .encode("utf-8"))
        field("type", "input")
        field("subfolder", sub)
        field("overwrite", "false")
        ctype = mimetypes.guess_type(fn)[0] or "application/octet-stream"
        parts.append((f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; "
                      f"filename=\"{fn}\"\r\nContent-Type: {ctype}\r\n\r\n").encode("utf-8"))
        parts.append(data)
        parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
        req = urllib.request.Request(self.base + "/upload/image", data=b"".join(parts), method="POST",
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                d = json.loads(r.read().decode("utf-8") or "{}")
                return {"ok": True, "name": d.get("name"), "subfolder": d.get("subfolder")}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def submit(self, prompt: dict, client_id: str = "souki", extra_pnginfo: dict | None = None,
               front: bool = False) -> dict:
        """投入する。extra_pnginfo に画面用のワークフローを入れると、できた PNG にも残る
        （ComfyUI の画面から回したときと同じ。入れないと API 用の形しか残らない）。"""
        payload = {"prompt": prompt, "client_id": client_id}
        if extra_pnginfo:
            payload["extra_data"] = {"extra_pnginfo": extra_pnginfo}
        if front:
            payload["front"] = True          # キューの先頭へ（今の生成の次）
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.base + "/prompt", data=body, method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            # 生成中は返事が遅れることがあるので長めに待つ
            with urllib.request.urlopen(req, timeout=120) as r:
                return {"ok": True, "result": json.loads(r.read().decode("utf-8"))}
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                detail = json.loads(raw)
            except Exception:
                detail = {"raw": raw}
            return {"ok": False, "status": e.code, "detail": detail}
        except (TimeoutError, socket.timeout) as e:
            return {"ok": False, "status": 0, "timeout": True,
                    "detail": {"raw": "ComfyUI から 120 秒返事がありませんでした（生成中で忙しいのかもしれません）。"
                                      "キューに入ったかどうかは ComfyUI で確かめてください。"}}
        except Exception as e:
            if isinstance(getattr(e, "reason", None), (TimeoutError, socket.timeout)):
                return {"ok": False, "status": 0, "timeout": True,
                        "detail": {"raw": "ComfyUI から返事がありませんでした（生成中で忙しいのかもしれません）。"
                                          "キューに入ったかどうかは ComfyUI で確かめてください。"}}
            return {"ok": False, "status": 0, "detail": {"raw": str(e)}}


def enum_values(schema: dict, key: str):
    """object_info のノード定義から、その入力が取りうる選択肢リストを返す。"""
    for section in ("required", "optional"):
        d = (schema.get("input") or {}).get(section) or {}
        if key in d:
            spec = d[key]
            if isinstance(spec, list) and spec and isinstance(spec[0], list):
                return spec[0]
    return None


_ENUM_CACHE: dict = {}
_ENUM_CACHE_AT = [0.0]


def enum_set(obj: dict, ct: str, key: str):
    """選択肢を集合にして覚えておく。

    毎回リストから集合を作り直していた。モデル一覧が数百〜数千あると、
    画像1枚ごと・入力ごとにそれを繰り返すことになって効かない。"""
    if _ENUM_CACHE_AT[0] != id(obj):
        _ENUM_CACHE.clear()
        _ENUM_CACHE_AT[0] = id(obj)
    k = (ct, key)
    if k not in _ENUM_CACHE:
        vals = enum_values(obj.get(ct) or {}, key)
        _ENUM_CACHE[k] = ({str(c).replace("\\", "/") for c in vals}
                          if vals is not None else None)
    return _ENUM_CACHE[k]


def validate_prompt(prompt: dict, obj: dict) -> dict:
    """今の ComfyUI 環境でこのワークフローが再現できるか調べる。"""
    missing_nodes, missing_models = [], []
    for nid, node in prompt.items():
        if not isinstance(node, dict):
            continue
        ct = str(node.get("class_type", ""))
        if not ct:
            continue
        schema = obj.get(ct)
        if schema is None:
            if ct not in missing_nodes:
                missing_nodes.append(ct)
            continue
        for k, v in (node.get("inputs") or {}).items():
            if not isinstance(v, str) or not v.lower().endswith(MODEL_SUFFIXES):
                continue
            norm = enum_set(obj, ct, k)
            if norm is None:
                continue
            if v.replace("\\", "/") not in norm:
                entry = {"node": ct, "input": k, "value": v}
                if entry not in missing_models:
                    missing_models.append(entry)

    # 参照画像（Load Image の絵）が ComfyUI の input にあるか
    missing_images = []
    for r in find_ref_images(prompt):
        norm = enum_set(obj, r["class_type"], r["key"])
        if norm is None:
            continue
        if r["file"].replace("\\", "/") not in norm:
            entry = {"node": r["class_type"], "slot": r["slot"], "value": r["file"]}
            if entry not in missing_images:
                missing_images.append(entry)

    if missing_nodes:
        status = "fault"
    elif missing_models or missing_images:
        status = "partial"
    else:
        status = "ok"
    return {"status": status, "missing_nodes": missing_nodes,
            "missing_models": missing_models, "missing_images": missing_images}


def seed_targets(prompt: dict) -> list[dict]:
    """seed を差し替える候補ノードを列挙する。サンプラ系を優先。"""
    prio, other = [], []
    for nid, node in prompt.items():
        if not isinstance(node, dict):
            continue
        ct = str(node.get("class_type", ""))
        inputs = node.get("inputs") or {}
        for k in SEED_KEYS:
            v = inputs.get(k)
            if isinstance(v, (int, float)) and not is_link(v):
                item = {"node_id": str(nid), "class_type": ct,
                        "key": k, "current": int(v)}
                lowered = ct.lower()
                if any(h in lowered for h in SAMPLER_HINTS) or "noise" in lowered:
                    prio.append(item)
                else:
                    other.append(item)
    return prio if prio else other


def apply_seed(prompt: dict, mode: str, value: int | None = None) -> tuple[dict, list[dict]]:
    """mode: 'same' | 'random' | 'fixed'"""
    changed = []
    if mode == "same":
        return prompt, changed
    for t in seed_targets(prompt):
        new = value if (mode == "fixed" and value is not None) else random.randint(0, 2**63 - 1)
        prompt[t["node_id"]]["inputs"][t["key"]] = new
        changed.append({**t, "new": new})
    return prompt, changed


# --------------------------------------------------------------------------
# HTTP サーバ
# --------------------------------------------------------------------------

class State:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self._local = threading.local()
        self.con = connect()          # 書き込み用（直列でよい）
        self.comfy = ComfyClient(cfg["comfy_url"])
        self.index_lock = threading.Lock()
        self.index_status = {"running": False, "done": 0, "total": 0, "last": None}
        # 書き込みは 1 本の接続を複数の要求で使い回すので、同時に書かないよう鍵をかける
        self.wlock = threading.RLock()
        if load_chara() is not None:
            CHARA.connect().close()          # キャラ用の表を用意しておく

    @property
    def rcon(self) -> sqlite3.Connection:
        """読み取り用の接続をスレッドごとに持つ。

        接続を1本で共有すると SQLite がそこで直列化するので、
        時間のかかる処理の後ろに軽い検索が並んで待たされる。
        実測で、単独 55ms の検索が同時実行時に 3000ms になっていた。"""
        c = getattr(self._local, "con", None)
        if c is None:
            c = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA query_only=ON")
            c.execute("PRAGMA cache_size=-40000")
            self._local.con = c
        return c


STATE: State | None = None


def q(sql: str, args=()) -> list[dict]:
    cur = STATE.rcon.execute(sql, args)
    return [dict(r) for r in cur.fetchall()]


def api_facets() -> dict:
    ck = q("SELECT checkpoint AS v, COUNT(*) AS n FROM images "
           "WHERE checkpoint IS NOT NULL AND checkpoint<>'' "
           "GROUP BY checkpoint ORDER BY n DESC LIMIT 100")
    lo = q("SELECT name AS v, COUNT(*) AS n FROM loras "
           "GROUP BY name ORDER BY n DESC LIMIT 150")
    tg = q("SELECT tag AS v, COUNT(*) AS n FROM tags "
           "GROUP BY tag ORDER BY n DESC LIMIT 300")
    fo = q("SELECT folder AS v, COUNT(*) AS n FROM images "
           "GROUP BY folder ORDER BY n DESC LIMIT 100")
    tot = q("SELECT COUNT(*) AS n, SUM(has_api) AS api FROM images")[0]
    last = q("SELECT val FROM meta WHERE key='last_index'")
    try:
        # ★ の子は確定だけ、ほかの子は確定と自動を数える。確認待ちはまだ本人か分からないので入れない。
        ch = q("SELECT c.name AS v, c.name AS label, COALESCE(c.star,0) AS star, "
               "COUNT(DISTINCT i.image_id) AS n "
               "FROM c_characters c JOIN c_assign a ON a.character_id=c.id "
               "AND (a.state='confirmed' OR (a.state='auto' AND COALESCE(c.star,0)=0)) "
               "JOIN c_instances i ON i.id=a.instance_id "
               "GROUP BY c.id ORDER BY star DESC, n DESC LIMIT 60")
        for r in ch:
            if r["star"]:
                r["label"] = "★ " + r["label"]
        hd = q("SELECT CASE WHEN n>=3 THEN '3' ELSE CAST(n AS TEXT) END AS v, COUNT(*) AS n FROM "
               "(SELECT image_id, COUNT(*) AS n FROM c_instances WHERE COALESCE(minor,0) IN (0,2) "
               "GROUP BY image_id) GROUP BY v ORDER BY v")
        for r in hd:
            r["label"] = {"1": "1 人", "2": "2 人", "3": "3 人以上"}.get(r["v"], r["v"])
    except Exception:
        ch, hd = [], []
    return {
        "characters": ch, "heads": hd,
        "checkpoints": ck, "loras": lo, "tags": tg, "folders": fo,
        "total": tot["n"] or 0, "with_api": tot["api"] or 0,
        "last_index": float(last[0]["val"]) if last else None,
        "comfy_url": STATE.cfg["comfy_url"],
        "roots": json.loads((q("SELECT val FROM meta WHERE key='roots'") or [{"val": "[]"}])[0]["val"]),
    }


def build_where(p: dict) -> tuple:
    """検索条件を組み立てる。一覧と時系列グラフで同じものを使う。
    片方だけ条件が抜けると、グラフと件数が食い違う。"""
    where, args = [], []

    def multi(key):
        v = p.get(key)
        if not v:
            return []
        return [x for x in (v if isinstance(v, list) else [v]) if x]

    for ck in multi("checkpoint"):
        where.append("i.checkpoint = ?"); args.append(ck)
    for fo in multi("folder"):
        where.append("i.folder = ?"); args.append(fo)
    for name in multi("lora"):
        where.append("EXISTS (SELECT 1 FROM loras l WHERE l.image_id=i.id AND l.name=?)")
        args.append(name)
    for tag in multi("tag"):
        where.append("EXISTS (SELECT 1 FROM tags t WHERE t.image_id=i.id AND t.tag=?)")
        args.append(tag)
    for tag in multi("nottag"):
        where.append("NOT EXISTS (SELECT 1 FROM tags t WHERE t.image_id=i.id AND t.tag=?)")
        args.append(tag)
    # キャラ: ★ の子は「確定だけ」、ほかの子は「確定＋自動」が初期値（v3.0）。
    # chara_mode = "auto"（★ の子も自動を含める）/ "maybe"（確認待ち＝たぶん も含める）
    # 何人か選ぶと「全員が写っている絵」（一緒に写っている子）
    mode = str(p.get("chara_mode") or "")
    for nm in multi("chara"):
        star = 0
        try:
            r = STATE.rcon.execute("SELECT COALESCE(star,0) FROM c_characters WHERE name=?", (str(nm),)).fetchone()
            star = int(r[0]) if r else 0
        except Exception:
            star = 0
        states = ("'confirmed','auto','review'" if mode == "maybe"
                  else "'confirmed','auto'" if (mode == "auto" or not star) else "'confirmed'")
        where.append("EXISTS (SELECT 1 FROM c_instances ci "
                     "JOIN c_assign a ON a.instance_id=ci.id "
                     f"AND a.state IN ({states}) "
                     "JOIN c_characters c ON c.id=a.character_id "
                     "WHERE ci.image_id=i.id AND c.name=?)")
        args.append(str(nm))
    # 人数（v3.1）: その他の人を除いた頭の数
    hd = str(p.get("heads") or "")
    if hd in ("1", "2", "3"):
        cmp = ">=3" if hd == "3" else f"={hd}"
        where.append("(SELECT COUNT(*) FROM c_instances ch WHERE ch.image_id=i.id "
                     f"AND COALESCE(ch.minor,0) IN (0,2)) {cmp}")

    # 期間。mtime は epoch 秒なので、境界を秒に直して比べる。
    df = _as_epoch(p.get("date_from"))
    dt = _as_epoch(p.get("date_to"), end=True)
    if df is not None:
        where.append("i.mtime >= ?"); args.append(df)
    if dt is not None:
        where.append("i.mtime <= ?"); args.append(dt)

    text = (p.get("text") or "").strip()
    if text:
        for term in [t for t in text.split() if t]:
            where.append("(i.positive LIKE ? OR i.filename LIKE ?)")
            args += [f"%{term}%", f"%{term}%"]

    if p.get("api_only"):
        where.append("i.has_api = 1")
    if p.get("seed"):
        where.append("i.seed = ?"); args.append(str(p["seed"]).strip())
    return where, args


def _as_epoch(v, end: bool = False):
    """'2026-08' や '2026-08-16' を epoch 秒に直す。
    end=True ならその日/その月の終わりを返す。"""
    import calendar
    v = str(v or "").strip()
    if not v:
        return None
    try:
        if v.isdigit() and len(v) >= 9:
            return float(v)
        parts = [int(x) for x in re.split(r"[-/]", v) if x != ""]
        if not parts:
            return None
        y = parts[0]
        m = parts[1] if len(parts) > 1 else (12 if end else 1)
        if len(parts) > 2:
            d = parts[2]
        else:
            d = calendar.monthrange(y, m)[1] if end else 1
        d = min(d, calendar.monthrange(y, m)[1])
        return time.mktime((y, m, d, 23 if end else 0, 59 if end else 0,
                            59 if end else 0, 0, 0, -1))
    except Exception:
        return None


def api_search(p: dict) -> dict:
    where, args = build_where(p)

    sql_where = ("WHERE " + " AND ".join(where)) if where else ""

    order = {"new": "i.mtime DESC", "old": "i.mtime ASC",
             "name": "i.filename ASC", "random": "RANDOM()"}.get(p.get("sort", "new"), "i.mtime DESC")

    limit = min(int(p.get("limit", 120) or 120), 500)
    offset = max(int(p.get("offset", 0) or 0), 0)

    cols = ("i.id,i.filename,i.folder,i.rel_path,i.mtime,i.width,i.height,i.dhash,"
            "i.has_api,i.checkpoint,i.seed,i.steps,i.cfg,i.sampler,"
            "substr(i.positive,1,400) AS positive_head")

    if p.get("dedup"):
        # 同一 dhash は 1 枚に畳む（差分ワークフローのノイズ対策）
        sql = (f"SELECT {cols}, grp.n AS dup_count FROM images i "
               f"JOIN (SELECT COALESCE(NULLIF(dhash,''),'#'||id) AS k, MAX(id) AS keep, COUNT(*) AS n "
               f"      FROM images GROUP BY k) grp ON grp.keep = i.id "
               f"{sql_where} ORDER BY {order} LIMIT ? OFFSET ?")
        rows = q(sql, args + [limit, offset])
        cnt = q(f"SELECT COUNT(*) AS n FROM images i "
                f"JOIN (SELECT COALESCE(NULLIF(dhash,''),'#'||id) AS k, MAX(id) AS keep "
                f"      FROM images GROUP BY k) grp ON grp.keep=i.id {sql_where}", args)
    else:
        sql = f"SELECT {cols}, 1 AS dup_count FROM images i {sql_where} ORDER BY {order} LIMIT ? OFFSET ?"
        rows = q(sql, args + [limit, offset])
        cnt = q(f"SELECT COUNT(*) AS n FROM images i {sql_where}", args)

    return {"items": rows, "total": cnt[0]["n"], "offset": offset, "limit": limit}


def api_timeline(p: dict) -> dict:
    """月ごとの枚数。1万枚を「新しい順」で追うのは現実的でないので、
    どの時期に固まっているかを見て、そこへ飛べるようにする。
    自分自身の期間条件は外して集計する（外すと全期間の形が見えるため）。"""
    p2 = dict(p); p2.pop("date_from", None); p2.pop("date_to", None)
    where, args = build_where(p2)
    sql_where = ("WHERE " + " AND ".join(where)) if where else ""
    rows = q(f"SELECT strftime('%Y-%m', i.mtime, 'unixepoch', 'localtime') AS ym, "
             f"COUNT(*) AS n FROM images i {sql_where} "
             f"GROUP BY ym HAVING ym IS NOT NULL ORDER BY ym", args)
    return {"months": rows, "total": sum(r["n"] for r in rows)}


SEARCH_COLS = ("i.id,i.filename,i.folder,i.rel_path,i.mtime,i.width,i.height,i.dhash,"
               "i.has_api,i.checkpoint,i.seed,i.steps,i.cfg,i.sampler,"
               "substr(i.positive,1,400) AS positive_head")


def api_similar(body: dict) -> dict:
    """指定した画像に似た絵を探す。

    顔のベクトルが取れていればそれで、無ければ dHash で。
    「前にこんな感じのを描いたな」を辿るための道。"""
    iid = int(body.get("image_id"))
    limit = max(1, min(int(body.get("limit", 60)), 200))

    if chara_ok() and chara_ready_tables() and CHARA.ENGINE.ready():
        import numpy as np
        eng = CHARA.ENGINE
        try:
            eng.ensure(STATE.rcon)
        except Exception:
            eng = None
        store = eng.store if eng else None
        seeds = [r["id"] for r in q(
            "SELECT id FROM c_instances WHERE image_id=? ORDER BY (x2-x1)*(y2-y1) DESC",
            (iid,))] if store is not None else []
        seeds = [s for s in seeds if s in store.pos] if store is not None else []
        if seeds:
            x = store.rows([store.pos[seeds[0]]])
            d = np.empty(len(store.ids), dtype=np.float32)
            for a in range(0, len(store.ids), 50000):
                d[a:a + 50000] = eng.metric.diff(x, store.rows(np.arange(a, min(
                    a + 50000, len(store.ids)))))[0]
            best = {}
            for k in np.argsort(d)[:limit * 6]:
                img = int(store.image[k])
                if img == iid:
                    continue
                if img not in best:
                    best[img] = float(d[k])
                if len(best) >= limit:
                    break
            ids = list(best)
            if ids:
                qm = ",".join("?" * len(ids))
                got = q(f"SELECT {SEARCH_COLS}, 1 AS dup_count FROM images i "
                        f"WHERE i.id IN ({qm})", ids)
                order = {k: n for n, k in enumerate(ids)}
                for g in got:
                    g["similarity"] = round(1.0 - best.get(g["id"], 1.0), 3)
                got.sort(key=lambda g: order.get(g["id"], 9999))
                return {"ok": True, "by": "face", "items": got, "total": len(got)}

    row = q("SELECT dhash FROM images WHERE id=?", (iid,))
    if row and row[0]["dhash"]:
        got = q(f"SELECT {SEARCH_COLS}, 1 AS dup_count FROM images i "
                f"WHERE i.dhash=? AND i.id<>? LIMIT ?",
                (row[0]["dhash"], iid, limit))
        return {"ok": True, "by": "hash", "items": got, "total": len(got)}
    return {"ok": False, "error": "似た絵を探す手がかりがありません"}


def api_detail(iid: int) -> dict:
    rows = q("SELECT * FROM images WHERE id=?", (iid,))
    if not rows:
        return {"error": "not found"}
    r = rows[0]
    r["loras"] = q("SELECT name, strength FROM loras WHERE image_id=?", (iid,))
    r["tags"] = [x["tag"] for x in q("SELECT tag FROM tags WHERE image_id=? ORDER BY rowid", (iid,))]
    for k in ("node_types", "model_files"):
        try:
            r[k] = json.loads(r[k]) if r[k] else []
        except Exception:
            r[k] = []
    if useful_hash(r.get("dhash")):
        r["siblings"] = q("SELECT id, filename FROM images WHERE dhash=? AND id<>? LIMIT 40",
                          (r["dhash"], iid))
    else:
        r["siblings"] = []
    if r.get("prompt_json"):
        try:
            r["seed_targets"] = seed_targets(json.loads(r["prompt_json"]))
        except Exception:
            r["seed_targets"] = []
    else:
        r["seed_targets"] = []
    r.pop("workflow_json", None)   # 大きいので詳細では返さない
    r["refs"] = image_refs(iid)
    r["made_from"] = made_from(iid)
    r["made_here"] = made_here(iid)
    r["characters"] = image_characters(iid, order="lr")      # 左から順
    big = image_characters(iid)
    r["main_character"] = big[0] if big else None              # いちばん大きく写っている子
    r["faces"] = image_faces(iid)                              # v3.0: 顔ごとの名前と確かさ（たぶん・その他の人）
    try:
        r["order"] = CHARA.OR.provenance_of_image(STATE.rcon, iid) if chara_ok() else None
    except Exception:
        r["order"] = None
    r["prose"] = bool(r.get("has_api")) and not r["tags"] and looks_like_prose(r.get("positive"))
    return r


VALIDATE_CACHE: dict = {}
VALIDATE_EPOCH = [0]


def api_validate(ids: list[int]) -> dict:
    obj = STATE.comfy.object_info()
    if not obj:
        # まだ取得できていない。待たずに返す。少し後に画面から再度尋ねてもらう。
        return {"online": True, "pending": True, "results": {}}

    # object_info が入れ替わったら（ノードやモデルを足した等）覚え直す
    if VALIDATE_EPOCH[0] != id(obj):
        VALIDATE_CACHE.clear()
        VALIDATE_EPOCH[0] = id(obj)

    ids = ids[:200]
    out, need = {}, []
    for iid in ids:
        c = VALIDATE_CACHE.get(iid)
        if c is not None:
            out[str(iid)] = c
        else:
            need.append(iid)

    if need:
        # 1件ずつ問い合わせず、まとめて取る
        for i in range(0, len(need), 200):
            chunk = need[i:i + 200]
            qm = ",".join("?" * len(chunk))
            rows = q(f"SELECT id, prompt_json FROM images WHERE id IN ({qm})", chunk)
            got = {r["id"]: r["prompt_json"] for r in rows}
            for iid in chunk:
                pj = got.get(iid)
                if not pj:
                    r = {"status": "nometa"}
                else:
                    try:
                        r = validate_prompt(json.loads(pj), obj)
                    except Exception as e:
                        r = {"status": "fault", "missing_nodes": [], "error": str(e)}
                VALIDATE_CACHE[iid] = r
                out[str(iid)] = r
        if len(VALIDATE_CACHE) > 40000:
            VALIDATE_CACHE.clear()
    return {"online": True, "results": out}


def comfy_roots(cfg: dict) -> list[Path]:
    """出力フォルダから遡って ComfyUI のルートを推定する。"""
    roots = []
    for d in cfg.get("output_dirs", []):
        qd = Path(d)
        for _ in range(3):
            qd = qd.parent
            if (qd / "models").is_dir() or (qd / "user").is_dir():
                if qd not in roots:
                    roots.append(qd)
                break
    return roots


def save_workflow_to_comfy(name: str, ui_workflow: str) -> dict:
    """画面用のワークフローを ComfyUI 側に置く。

    /prompt に投げるだけだと生成は走るが画面には何も出ない。
    投げているのが API 形式で、画面が読むのは UI 形式だから。
    UI 形式を ComfyUI のワークフロー置き場に書けば、
    左のワークフロー一覧から開いて手直しできる。

    まず ComfyUI の userdata API を試し、駄目ならファイルを直接置く。"""
    cfg = STATE.cfg
    fname = re.sub(r'[<>:"/\\|?*]', "_", name)[:80] or "souki"
    fname = f"想起_{fname}.json"

    # 1) userdata API
    try:
        import urllib.parse
        enc = urllib.parse.quote("workflows/" + fname, safe="")
        for base in (f"{STATE.comfy.base}/api/userdata/{enc}",
                     f"{STATE.comfy.base}/userdata/{enc}"):
            req = urllib.request.Request(
                base + "?overwrite=true", data=ui_workflow.encode("utf-8"),
                method="POST", headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=15) as r:
                    if r.status < 300:
                        return {"ok": True, "how": "api", "name": fname}
            except Exception:
                continue
    except Exception:
        pass

    # 2) ファイルを直接置く
    for root in comfy_roots(cfg):
        for rel in ("user/default/workflows", "user/workflows"):
            d = root / rel
            try:
                if not d.parent.exists():
                    continue
                d.mkdir(parents=True, exist_ok=True)
                (d / fname).write_text(ui_workflow, encoding="utf-8")
                return {"ok": True, "how": "file", "name": fname, "dir": str(d)}
            except Exception:
                continue
    return {"ok": False, "error": "ComfyUI のワークフロー置き場が見つかりませんでした"}


# --------------------------------------------------------------------------
# ComfyUI の画面で開く（受け口 souki_bridge 経由）
# --------------------------------------------------------------------------

def comfy_custom_nodes_dirs() -> list[Path]:
    """ComfyUI の custom_nodes フォルダの候補。ComfyUI に聞き、だめなら出力フォルダから推定する。"""
    out: list[Path] = []

    def add(p):
        try:
            pp = Path(str(p))
            if pp.is_dir() and pp not in out:
                out.append(pp)
        except Exception:
            pass

    if STATE.cfg.get("comfy_custom_nodes"):
        add(STATE.cfg["comfy_custom_nodes"])
    for path in ("/internal/folder_paths", "/api/internal/folder_paths"):
        try:
            d = STATE.comfy._get(path, timeout=8)
            v = d.get("custom_nodes") if isinstance(d, dict) else None
            if isinstance(v, list):
                for x in v:
                    for y in (x if isinstance(x, list) else [x]):
                        if isinstance(y, str):
                            add(y)
            if out:
                break
        except Exception:
            continue
    for root in comfy_roots(STATE.cfg):
        add(root / "custom_nodes")
    return out


def api_bridge_status() -> dict:
    b = STATE.comfy.bridge()
    b["latest"] = BRIDGE_VERSION
    b["url"] = STATE.comfy.base
    b["outdated"] = bool(b.get("installed") and b.get("version") != BRIDGE_VERSION)
    b["can_install"] = BRIDGE_SRC.is_dir()
    return b


def api_bridge_install(body: dict) -> dict:
    """受け口を ComfyUI の custom_nodes に写す。効くのは ComfyUI を再起動してから。"""
    import shutil
    if not BRIDGE_SRC.is_dir():
        return {"ok": False, "error": "想起のフォルダに comfyui_node\\souki_bridge がありません（zip の上書き漏れ）"}
    want = str(body.get("dir") or "").strip()
    dirs = [Path(want)] if want else comfy_custom_nodes_dirs()
    dirs = [d for d in dirs if d.is_dir()]
    if not dirs:
        return {"ok": False, "need_dir": True,
                "error": "ComfyUI の custom_nodes フォルダが見つかりませんでした。"
                         "ComfyUI を起動してからもう一度押すか、フォルダの場所を入れてください。"}
    dst = dirs[0] / "souki_bridge"
    trial_check(dirs=[dst])
    try:
        shutil.copytree(BRIDGE_SRC, dst, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__"))
    except Exception as e:
        return {"ok": False, "error": f"写せませんでした: {e}"}
    if want:
        cfg = load_config()
        cfg["comfy_custom_nodes"] = str(dirs[0])
        save_config(cfg)
        STATE.cfg["comfy_custom_nodes"] = str(dirs[0])
    return {"ok": True, "dir": str(dst), "restart": True}


def api_comfy_open(body: dict) -> dict:
    """ComfyUI の画面に開く（差し替え・服・保存名も反映。名前が決まらなければ聞く）。"""
    P = prepare(int(body.get("id") or body.get("image_id")), body)
    if not P.get("ok"):
        return P
    return open_prepared(P)


def api_requeue(body: dict) -> dict:
    return run_submit(body)


# --------------------------------------------------------------------------
# キャラ — chara.py の判定を画面へつなぐ
# --------------------------------------------------------------------------

CHARA = None
CHARA_ERROR = None


def fresh_bytecode(names=("vision", "traits", "judge", "orders", "sorting", "multi", "chara")) -> None:
    """Python の控え（__pycache__ の .pyc）を、中身で確かめる形にしておく。

    Python はふつう、元のファイルの「日時と大きさ」が同じなら控えをそのまま使う。
    zip で上書きしたとき、版の数字だけ変わったファイルは大きさが同じなので、日時まで同じだと
    前の版の控えが使われてしまう（v2.4.1 で「chara.py の版（2.4.0）が違います」と出た）。
    中身の印（ハッシュ）で確かめる形の控えなら、Python が読み込むたびに中身と突き合わせる。"""
    import importlib.util
    import py_compile
    for name in names:
        src = APP_DIR / f"{name}.py"
        if not src.is_file():
            continue
        try:
            pyc = Path(importlib.util.cache_from_source(str(src)))
            with open(pyc, "rb") as f:
                head = f.read(16)
        except (OSError, NotImplementedError, ValueError):
            head = b""
        if len(head) == 16 and head[:4] == importlib.util.MAGIC_NUMBER and \
                int.from_bytes(head[4:8], "little") == 0b11:
            continue                       # もう中身で確かめる形
        try:
            py_compile.compile(str(src), cfile=str(pyc), doraise=True,
                               invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
        except Exception:
            try:
                pyc.unlink()               # 作れなければ消す（元のファイルから読み直される）
            except Exception:
                pass


def load_chara():
    """chara.py を読み込む。numpy や ONNX Runtime が無い環境でも台帳は使えるように、
    失敗しても落とさず、理由だけ覚えておく。"""
    global CHARA, CHARA_ERROR
    if CHARA is not None or CHARA_ERROR is not None:
        return CHARA
    try:
        fresh_bytecode()
        import chara as _c
        if _c.VERSION != VERSION:
            raise ImportError(f"chara.py の版（{_c.VERSION}）が souki.py（{VERSION}）と違います。"
                              "ファイルの差し替え漏れがないか確認してください。")
        CHARA = _c
    except Exception as e:
        CHARA_ERROR = f"{type(e).__name__}: {e}"
    return CHARA


def chara_ok() -> bool:
    return load_chara() is not None


def chara_ready_tables() -> bool:
    try:
        STATE.rcon.execute("SELECT 1 FROM c_characters LIMIT 1")
        return True
    except Exception:
        return False


def _need_chara():
    if not chara_ok():
        return {"ok": False, "error": "キャラ判定の部品を読み込めませんでした: " + str(CHARA_ERROR),
                "hint": "起動.bat から起動してください（専用の Python 環境で動かす必要があります）"}
    return None


def api_chara_status() -> dict:
    err = _need_chara()
    if err:
        return {"available": False, **err, "version": VERSION}
    st = CHARA.status(STATE.rcon)
    st["available"] = True
    st["old_data"] = old_data_info()          # 覚えた値（数え直しは裏で 1 回だけ）
    return st


def api_chara_action(body: dict) -> dict:
    err = _need_chara()
    if err:
        return err
    kind = str(body.get("kind") or "")
    try:
        with STATE.wlock:
            r = CHARA.act(STATE.con, kind, body)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    if r.get("ok"):
        _CHAR_CACHE_BUST()
        # 顔が未分類に戻る操作のときだけ候補を作り直す（名前を付けただけなら不要）
        CHARA.request_engine(proposals=kind in ("undismiss", "unassign", "delete"))
    return r


def api_chara_undo() -> dict:
    err = _need_chara()
    if err:
        return err
    with STATE.wlock:
        r = CHARA.undo_last(STATE.con)
    if r.get("ok"):
        _CHAR_CACHE_BUST()
        CHARA.request_engine(proposals=True)
    return r


def api_chara_job(body: dict) -> dict:
    err = _need_chara()
    if err:
        return err
    return CHARA.start_job(str(body.get("kind") or ""), **{k: v for k, v in body.items()
                                                         if k != "kind"})


def api_chara_settings(body: dict) -> dict:
    err = _need_chara()
    if err:
        return err
    patch = {k: v for k, v in body.items() if k in CHARA.DEFAULTS}
    before = CHARA.feature_variant()
    try:
        s = CHARA.save_settings(patch)
    except RuntimeError as e:
        return {"ok": False, "error": str(e)}
    out = {"ok": True, "settings": s}
    if any(k in patch for k in ("judge", "target_mix", "use_crowd", "use_traits", "use_learned",
                                "crowd_k", "crowd_need", "minor_ratio")):
        CHARA.ENGINE.cache.outl.clear()
        CHARA.request_engine(delay=0.2)
    if "feature_variant" in patch and CHARA.feature_variant() != before:
        # 見方を変えたら、足りない特徴を取り足してから判定し直す
        CHARA.ENGINE.invalidate()
        out["job"] = CHARA.start_job("variant", variant=CHARA.feature_variant())
    elif "device" in patch:
        CHARA.ENGINE.invalidate()
    return out


def api_chara_scorecard() -> dict:
    """成績表（いまの判定で引いた線と、手持ちで測った見込み・抜き取り検査・診断の要約）。"""
    err = _need_chara()
    if err:
        return err
    con = STATE.rcon
    lines = CHARA.meta_get(con, "judge_lines") or {}
    calib = CHARA.meta_get(con, "chara_calib") or {}
    chars = CHARA.list_characters(con)
    samples = CHARA.SO.sample_list(con)
    last = {}
    for sm in samples:
        if sm.get("done_at") and sm["character_id"] not in last:
            last[sm["character_id"]] = sm
    rows = []
    for c in chars:
        rec = (lines.get("per") or {}).get(str(c["id"])) or {}
        rows.append({"id": c["id"], "name": c["name"], "star": c["star"], "audit": c["audit"],
                     "seen": c["seen"], "bulk": c["bulk"], "auto": c["auto"], "review": c["review"],
                     "rejected": c["rejected"], "line": rec.get("auto"), "mix": rec.get("mix"),
                     "miss": rec.get("miss"), "measurable": rec.get("measurable"), "why": rec.get("why"),
                     "n_pos": rec.get("n_pos"), "n_neg": rec.get("n_neg"), "learned": rec.get("learned"),
                     "solo": rec.get("solo"), "multi": rec.get("multi"), "sample": last.get(c["id"])})
    st = CHARA.settings()
    return {"chars": rows, "at": lines.get("at"), "calib": calib,
            "settings": {k: st.get(k) for k in ("judge", "target_mix", "use_crowd", "use_traits",
                                                 "use_learned", "crowd_k", "crowd_need")},
            "last_diag": CHARA.meta_get(con, "chara_last_diag"), "orders": CHARA._orders_count(con)}


def api_chara_export(body: dict) -> dict:
    err = _need_chara()
    if err:
        return err
    out_dir = Path(body.get("out") or (APP_DIR / "export"))
    trial_check(dirs=[out_dir])
    mode = body.get("mode", "sheet")
    res = {"ok": True, "dir": str(out_dir)}
    con = STATE.rcon
    if mode in ("sheet", "both"):
        res["sheet"] = CHARA.export_sheets(con, out_dir / "キャラ設定シート.html")
    if mode in ("lora", "both"):
        ids = body.get("ids")
        chars = CHARA.list_characters(con)
        if ids:
            chars = [c for c in chars if c["id"] in {int(x) for x in ids}]
        res["lora"] = [CHARA.export_lora(con, c["id"], out_dir / "lora",
                                         repeats=int(body.get("repeats", 10)),
                                         cap=int(body.get("max", 200)),
                                         include_auto=bool(body.get("include_auto")))
                       for c in chars]
    if sys.platform == "win32" and body.get("open"):
        try:
            os.startfile(str(out_dir))          # noqa: E1101 (Windows のみ)
        except Exception:
            pass
    return res


def _profile_words(cid: int) -> list:
    try:
        return CHARA.character_profile(STATE.rcon, cid)
    except Exception:
        return []


_OLD_INFO = {"value": None, "running": False}
_OLD_LOCK = threading.Lock()


def old_data_info(refresh: bool = False) -> dict:
    """前の版（顔クラスタ方式）が残したものの大きさ。

    前の版の顔の切り抜きは何万ファイルもあり、数えるだけで数秒〜数十秒かかる。
    画面を開くたびに数えると全部の操作が遅くなるので、裏で 1 回だけ数えて覚えておく。"""
    with _OLD_LOCK:
        if _OLD_INFO["value"] is not None and not refresh:
            return _OLD_INFO["value"]
        tables = []
        try:
            names = {r[0] for r in STATE.rcon.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            tables = sorted(names & {"faces", "clusters", "face_scan"})
        except Exception:
            pass
        has_files = (DATA_DIR / "faces").exists() or (DATA_DIR / "models").exists()
        if not has_files:
            _OLD_INFO["value"] = {"tables": tables, "faces_dir_mb": 0.0, "files": []}
            return _OLD_INFO["value"]
        base = {"tables": tables, "faces_dir_mb": None, "files": [], "counting": True}
        if _OLD_INFO["running"]:
            return base
        _OLD_INFO["running"] = True

    def count():
        tot = 0
        for d, pat in ((DATA_DIR / "faces", "*.jpg"), (DATA_DIR / "models", "*.pt")):
            if d.exists():
                for p in d.rglob(pat):
                    try:
                        tot += p.stat().st_size
                    except OSError:
                        pass
        with _OLD_LOCK:
            _OLD_INFO["value"] = {"tables": tables, "faces_dir_mb": round(tot / 1e6, 1), "files": []}
            _OLD_INFO["running"] = False

    threading.Thread(target=count, daemon=True, name="souki-oldinfo").start()
    return base


def api_old_data_delete() -> dict:
    import shutil
    with STATE.wlock:
        for t in ("faces", "clusters", "face_scan"):
            STATE.con.execute(f"DROP TABLE IF EXISTS {t}")
        STATE.con.commit()
    fd = DATA_DIR / "faces"
    if fd.exists():
        shutil.rmtree(fd, ignore_errors=True)
    md = DATA_DIR / "models"          # 前の版の顔検出モデル（*.pt）。新しい版は models\ を使う
    if md.exists():
        for p in md.rglob("*.pt"):
            try:
                p.unlink()
            except OSError:
                pass
        try:
            md.rmdir()
        except OSError:
            pass
    try:
        STATE.con.execute("VACUUM")
    except Exception:
        pass
    with _OLD_LOCK:
        _OLD_INFO["value"] = None
    return {"ok": True, "left": old_data_info()}


_CHAR_CACHE_BUST = lambda: (_TRAITS_CACHE.clear(),  # noqa: E731
                            _CHARTAGS_CACHE.update({"tags": None, "at": 0.0}))


def api_settings(body: dict | None = None) -> dict:
    """出力フォルダなどの基本設定。書くときは読んでから一部だけ書き換える。"""
    cfg = load_config()
    if body:
        if "output_dirs" in body:
            dirs = [str(Path(str(d).strip().strip('"')).expanduser())
                    for d in body["output_dirs"] if str(d).strip()]
            cfg["output_dirs"] = dirs
        if "comfy_url" in body and str(body["comfy_url"]).strip():
            cfg["comfy_url"] = str(body["comfy_url"]).strip()
        if "save_template" in body:
            t = str(body.get("save_template") or "").strip()
            if t and t != DEFAULT_SAVE_TEMPLATE:
                cfg["save_template"] = t
            else:
                cfg.pop("save_template", None)
        trial_check(comfy_url=cfg.get("comfy_url") or "", dirs=trial_dirs(cfg))
        save_config(cfg)
        if "save_template" in body:
            STATE.cfg["save_template"] = cfg.get("save_template")
        STATE.cfg.update({k: cfg[k] for k in ("output_dirs", "comfy_url") if k in cfg})
        if "comfy_url" in body:
            old = STATE.comfy
            STATE.comfy = ComfyClient(STATE.cfg["comfy_url"])
            old.stop()
    return {"ok": True, "output_dirs": cfg.get("output_dirs", []),
            "comfy_url": cfg.get("comfy_url"), "save_template": save_template(),
            "reachable": {d: Path(d).is_dir() for d in cfg.get("output_dirs", [])}}


# --------------------------------------------------------------------------
# キャラの差し替え — 状況はそのまま、キャラだけ入れ替えて投入する
# --------------------------------------------------------------------------

# 体の造形を指す語。着替えても変わらないもの。
BODY_PARTS = (
    "hair", "eyes", "eye", "horn", "horns", "ears", "ear", "tail", "tails",
    "wings", "wing", "halo", "fang", "fangs", "freckles", "mole", "skin",
    "髪", "目", "瞳", "角", "耳", "尻尾", "翼",
)

# 着替えや場面で変わる語。特徴として拾わない。
SITUATION_WORDS = (
    "uniform", "shirt", "skirt", "dress", "jacket", "coat", "hoodie", "sweater",
    "kimono", "yukata", "swimsuit", "bikini", "apron", "glove", "sock", "shoe",
    "boot", "hat", "cap", "scarf", "armor", "cape", "camisole",
    "pants", "jeans", "shorts", "smile", "blush", "open mouth",
    "looking", "sitting", "standing", "lying", "holding", "background",
    "indoors", "outdoors", "night", "day", "sky", "light", "shadow",
    "upper body", "full body", "cowboy shot", "portrait", "close-up",
    "from side", "from behind", "from above", "from below", "masterpiece",
    "best quality", "highres", "absurdres", "solo", "1girl", "1boy", "2girls",
)


# 部位名を伴わずに単独で使う造形語。
# blonde のように「hair」を書かない書き方が多いので、語そのもので持つ。
STANDALONE_IDENTITY = {
    # 髪の色・質
    "blonde", "blond", "brunette", "redhead", "platinum blonde", "silver-haired",
    "white-haired", "black-haired", "blonde girl", "albino",
    # 髪型
    "twintails", "twintail", "ponytail", "side ponytail", "ahoge", "bangs",
    "blunt bangs", "braid", "braids", "twin braids", "hime cut", "bob cut",
    "bun", "double bun", "sidelocks", "drill hair", "updo", "afro", "mohawk",
    "messy hair", "wavy hair", "straight hair", "curly hair",
    # 年齢・体格（キャラを分ける記述になりやすい）
    "loli", "shota", "child", "female child", "male child", "toddler",
    "teenage", "teenager", "teenage girl", "teenage boy", "young girl",
    "young boy", "adult", "young adult", "mature", "mature female",
    "mature male", "milf", "middle-aged", "elderly", "old woman", "old man",
    "aged up", "aged down", "petite", "tall", "short", "tall girl",
    "flat chest", "small breasts", "medium breasts", "large breasts",
    "huge breasts", "muscular", "muscular female", "toned", "plump", "chubby",
    "slender", "slim", "skinny", "thin", "curvy", "wide hips", "thick thighs",
    "slender body", "slim body", "thin body",
    # 種族・属性
    "elf", "dark elf", "half-elf", "demon", "demon girl", "demon boy",
    "oni", "angel", "fallen angel", "vampire", "dragon girl", "dragon boy",
    "catgirl", "foxgirl", "wolf girl", "bunny girl", "mermaid", "android",
    "robot", "cyborg", "ghost", "monster girl", "kemonomimi", "youkai",
}

# 語尾がこれなら造形（部位名を伴わない書き方）
IDENTITY_SUFFIX = ("-haired", "-eyed", "-skinned", "haired", "eyed")

# 語そのものが飾り・表情・道具であるもの（部位名を含んでいても造形ではない）
NOT_IDENTITY_EXACT = (
    "hair ribbon", "hair ornament", "hair clip", "hair bow", "hairband",
    "hair band", "hair flower", "hairpin", "hair pin", "hair over one eye",
    "hair between eyes", "closed eyes", "half-closed eyes", "eyes visible",
    "eyes visible through hair", "glowing eyes", "eyepatch", "eyewear",
    "glasses", "sunglasses", "earrings", "ear piercing", "eyelashes",
    "eyeshadow", "eyeliner", "headphones", "cat ear headphones",
    "wind lift", "hair up", "hair down",
)


def _extra_words(key: str) -> set:
    """config.json で語を足せるようにする。
    実際の書き方は人によって違うので、こちらで抱え込まない。"""
    try:
        v = (STATE.cfg or {}).get(key) or []
        return {str(x).strip().lower() for x in v if str(x).strip()}
    except Exception:
        return set()


def is_body_tag(tag: str) -> bool:
    """その語が「その子である」ことを表しているか。

    完全一致だけで消そうとすると、silver hair / long silver hair /
    silver_hair のような表記ゆれで消し残る。残ると新旧の特徴が混ざるので、
    語の中身を見て判定する。

    判定は3通り。
      ・部位名で終わる     … red horns, blue eyes, long silver hair
      ・単独で使う造形語   … blonde, loli, elf, flat chest
      ・語尾が -haired 等  … silver-haired
    飾り（hair ribbon）や表情（closed eyes）は先に除外する。"""
    t = re.sub(r"[_\-]+(?=[a-z])", " ", tag.lower()).strip()
    t = re.sub(r"\s+", " ", t)
    if not t:
        return False
    if t in _extra_words("not_identity_words"):
        return False
    if t in NOT_IDENTITY_EXACT or any(t.endswith(" " + w) for w in NOT_IDENTITY_EXACT):
        return False
    if t in STANDALONE_IDENTITY or t in _extra_words("identity_words"):
        return True
    if any(t.endswith(sfx) for sfx in IDENTITY_SUFFIX):
        return True
    words = t.split(" ")
    if words[-1] in BODY_PARTS:
        return True
    # 「… の loli」「… hair」のように、末尾が単独語のときも拾う
    if words[-1] in STANDALONE_IDENTITY:
        return True
    return any(w in t for w in ("髪", "瞳", "角", "尻尾", "翼"))


def _is_identity(tag: str) -> bool:
    if any(w in tag.lower() for w in SITUATION_WORDS):
        return False
    return is_body_tag(tag)


_TRAITS_CACHE: dict = {}
_TRAITS_AT = [0.0]


def identity_tags(name: str) -> dict:
    """そのキャラを「その子」たらしめている語を選ぶ。

    キャラシートは偏っている語をすべて出すが、その中には
    「いつも同じ服を着ている」ような語も混ざる。それを持ち込むと
    差し替えたときに服まで付いてくるので、ここで分ける。

    判定は 2 段階。
      ・髪/目/角 のような語 … 出現率が中くらいでも採る
      ・それ以外            … ほぼ毎回出ている語だけ採る（服は落ちる）
    手で直した内容があれば、そちらを優先する。
    集計に使うのは確定と自動の 1 人の絵だけ（確認待ちはまだ本人か分からない）。"""
    if not chara_ok() or not chara_ready_tables():
        return {"tags": [], "source": "none"}
    rows = q("SELECT words FROM c_characters WHERE name=? AND words IS NOT NULL "
             "AND words<>'' LIMIT 1", (name,))
    if rows:
        return {"tags": [t.strip() for t in rows[0]["words"].split(",") if t.strip()],
                "source": "manual"}
    # 同じキャラを何度も計算し直さない。集計が重いので効く。
    if time.time() - _TRAITS_AT[0] > 600:
        _TRAITS_CACHE.clear(); _TRAITS_AT[0] = time.time()
    hit = _TRAITS_CACHE.get(name)
    if hit is not None:
        return hit
    try:
        sheet = CHARA.character_sheet(STATE.rcon, name=name)
    except Exception:
        return {"tags": [], "source": "none"}

    picked, dropped = [], []
    for t in sheet.get("tags", []):
        tag, sup, lift = t["tag"], t["support"], t["lift"]
        if lift < 1.5:
            continue
        if _is_identity(tag) and sup >= 0.35:
            picked.append(tag)
        elif sup >= 0.85 and not any(w in tag.lower() for w in SITUATION_WORDS):
            picked.append(tag)
        else:
            dropped.append(tag)
    out = {"tags": picked[:16], "dropped": dropped[:16],
           "source": "auto", "n_images": sheet.get("n_images", 0)}
    _TRAITS_CACHE[name] = out
    return out


_CHARTAGS_CACHE = {"tags": None, "at": 0.0}


def character_distinguishing_tags() -> dict:
    """命名済みキャラのうち、特定の子に強く偏っている語を集める。

    語リストだけに頼ると必ず漏れる（blonde のような書き方は無数にある）。
    そこで台帳そのものから学ぶ。ある語が特定のキャラにだけ集中して
    出ているなら、それはそのキャラを他と分けている記述であり、
    差し替えのときに残してはいけない語である。

    逆に、複数のキャラにまたがって出る語（school uniform など）は
    状況の語なので残す。"""
    if (_CHARTAGS_CACHE["tags"] is not None
            and time.time() - _CHARTAGS_CACHE["at"] < 600):
        return _CHARTAGS_CACHE["tags"]
    out = {}
    try:
        if not chara_ok():
            raise RuntimeError("chara unavailable")
        chars = q("SELECT id, name FROM c_characters")
        if len(chars) >= 2:
            # キャラごとの画像数と、タグの出現数（確定と自動の 1 人の絵）
            per = {}
            for ch in chars:
                nm = ch["name"]
                ids = CHARA.character_image_ids(STATE.rcon, ch["id"])
                if not ids:
                    continue
                cnt = {}
                for i in range(0, len(ids), 900):
                    part = ids[i:i + 900]
                    qm = ",".join("?" * len(part))
                    for r in q(f"SELECT tag, COUNT(DISTINCT image_id) c FROM tags "
                               f"WHERE image_id IN ({qm}) GROUP BY tag", part):
                        cnt[r["tag"]] = cnt.get(r["tag"], 0) + r["c"]
                per[nm] = (cnt, len(ids))

            # 各タグについて「どのキャラでどれだけ出るか」を見る
            tags = set()
            for cnt, _ in per.values():
                tags |= set(cnt)
            for t in tags:
                rates = [(cnt.get(t, 0) / n, nm) for nm, (cnt, n) in per.items()]
                rates.sort(reverse=True)
                top, owner = rates[0]
                others = [r for r, _ in rates[1:]]
                second = max(others) if others else 0.0
                # その子ではほぼ毎回出て、他の子ではめったに出ない語
                if top >= 0.6 and second <= 0.15:
                    out[t] = owner
    except Exception:
        pass
    _CHARTAGS_CACHE.update({"tags": out, "at": time.time()})
    return out


def find_positive_nodes(prompt: dict, filename: str | None = None) -> list:
    """書き換える窓（ポジティブ側だけ）。ネガティブには決して触らない。
    たどれないときは空（最初の CLIPTextEncode に逃げない）。"""
    return read_prompts(prompt, filename)["pos"]


def body_tags_in(text: str) -> list:
    """その本文に書かれている「体の造形」の語を全部拾う。"""
    out = []
    for chunk in text.split(","):
        norm = normalize_tags(chunk)
        core = norm[0] if norm else chunk.strip().lower()
        if core and is_body_tag(core):
            out.append(core)
    return out


def swap_in_text(text: str, remove: list, add: list) -> dict:
    """プロンプト本文の中で、キャラの語だけを入れ替える。

    書式は極力そのまま残す。重み付き `(tag:1.2)` も、中身を見て
    一致すれば丸ごと外す。入れる場所は、最初に外した語のところ。
    外すものが無ければ先頭に足す。"""
    rm = {r.strip().lower() for r in remove if r.strip()}
    parts = [c for c in text.split(",")]
    kept, removed, insert_at = [], [], None
    for chunk in parts:
        norm = normalize_tags(chunk)
        core = norm[0] if norm else chunk.strip().lower()
        if not core:
            kept.append(chunk)
            continue
        if core in rm:
            removed.append(chunk.strip())
            if insert_at is None:
                insert_at = len(kept)
            continue
        kept.append(chunk)
    if insert_at is None:
        insert_at = 0
    add_clean = [a for a in add if a.strip()
                 and a.strip().lower() not in
                 {x for c in kept for x in normalize_tags(c)}]
    out = kept[:insert_at] + [" " + a for a in add_clean] + kept[insert_at:]
    new = ",".join(out)
    new = re.sub(r",\s*,", ", ", new).strip().strip(",")
    return {"text": new, "removed": removed, "added": add_clean}


DATE_IN_PATH = re.compile(r"(?<!\d)(\d{4})([-/_.])(\d{1,2})\2(\d{1,2})(?!\d)")
SAVE_KEYS = ("filename_prefix", "filename", "output_path", "path", "save_path",
             "subdirectory", "folder", "directory")


def retarget_save_date(prompt: dict, when=None) -> dict:
    """保存先に焼き込まれた日付を、今日のものに差し替える。

    ComfyUI に投げる時点では %date:yyyy% のような書式ではなく、
    生成した当時の日付が文字列として入っている。そのまま投げ直すと
    何年も前のフォルダに保存されて見つからない。
    桁数は元の書き方（2025-3-14 か 2025-03-14 か）に合わせる。"""
    t = time.localtime(when if when is not None else time.time())
    changed = []

    def sub(m):
        sep, mo, d = m.group(2), m.group(3), m.group(4)
        nm = f"{t.tm_mon:02d}" if len(mo) == 2 else str(t.tm_mon)
        nd = f"{t.tm_mday:02d}" if len(d) == 2 else str(t.tm_mday)
        return f"{t.tm_year}{sep}{nm}{sep}{nd}"

    for nid, node in prompt.items():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs") or {}
        for k, v in list(inputs.items()):
            if k not in SAVE_KEYS or not isinstance(v, str) or not v:
                continue
            nv = DATE_IN_PATH.sub(sub, v)
            if nv != v:
                inputs[k] = nv
                changed.append({"node": str(nid),
                                "class_type": node.get("class_type"),
                                "key": k, "before": v, "after": nv})
    return {"prompt": prompt, "changed": changed}


def source_character(image_id: int) -> str | None:
    """その絵に写っているキャラ（いちばん大きく写っている子）。"""
    if not chara_ok() or not chara_ready_tables():
        return None
    rows = q("SELECT c.name FROM c_instances i JOIN c_assign a ON a.instance_id=i.id "
             "AND a.state IN ('confirmed','auto') JOIN c_characters c ON c.id=a.character_id "
             "WHERE i.image_id=? ORDER BY (i.x2-i.x1)*(i.y2-i.y1) DESC LIMIT 1", (image_id,))
    return rows[0]["name"] if rows else None


def _field_lines_set(value: str, line: int, text: str) -> str:
    lines = str(value or "").split("\n")
    if 0 <= line < len(lines):
        lines[line] = text
    return "\n".join(lines)


_MULTI_RE = re.compile(r"\b([2-9]|\d{2,})\s*(girls|boys|others)\b|\bmultiple (girls|boys|others)\b")


def is_multi_prompt(text: str | None) -> bool:
    """プロンプトから「2 人以上の絵」と読めるか。"""
    tags = normalize_tags(text)
    if chara_ok():
        try:
            return bool(CHARA.multi_hint(tags))
        except Exception:
            pass
    return any(_MULTI_RE.search(t) for t in tags)


def build_swap(image_id: int, to_name: str, extra_remove=None, extra_add=None,
               outfit=None, strength: str = "full", keep_char: bool = False,
               outfit_name: str | None = None, child: str | None = None,
               trig_rm=(), trig_add=()) -> dict:
    """キャラ（と服）を入れ替えたプロンプトを作る。

    窓（文字の欄）ごとに入れ替える。キャラの語はキャラの窓へ、服は服の窓へ。
    名前で決まらないときは、元の語があった窓に入れる。同じ語を 2 つの窓に入れない。
    ネガティブの欄には決して触らない。

    outfit: None なら服はそのまま。語の並びなら、元の服の語（髪飾りも含む）を外してそれを入れる。
    strength: "full" は体格・年齢・種族まで、"light" は髪と目だけ入れ替える。
    keep_char: キャラはそのまま（服だけ替える）。
    child: 2 人以上の絵で、差し替える子（無ければいちばん大きく写っている子）。
           2 人以上の絵では、その子の特徴の語だけを入れ替える（ほかの子の語は残す）。"""
    rows = q("SELECT prompt_json, positive, filename FROM images WHERE id=?",
             (image_id,))
    if not rows or not rows[0]["prompt_json"]:
        return {"ok": False, "error": "この画像にはワークフローがありません"}
    prompt = json.loads(rows[0]["prompt_json"])
    rd = read_prompts(prompt, rows[0]["filename"])
    segs = rd["pos"]
    if not segs:
        return {"ok": False, "error": "書き換える欄が見つかりません（ネガティブの欄には触りません）。"
                                      "ComfyUI の画面で開いて、手で直してください"}
    if rd["prose"] or looks_like_prose(rd["positive"]):
        return {"ok": False, "error": "文章で書いたプロンプトなので、語の入れ替えはしません"}

    chars = image_characters(image_id)
    src = child if child and child in chars else (chars[0] if chars else None)
    multi = len(chars) >= 2 or is_multi_prompt(rd["positive"])
    if not keep_char and src and src == to_name:
        if outfit is None:
            return {"ok": False,
                    "error": f"この画像はすでに「{to_name}」です。別のキャラを選ぶか、服装を選んでください"}
        keep_char = True
    if keep_char and outfit is None:
        return {"ok": False, "error": "服装を選んでください（キャラはそのまま）"}
    light = strength == "light"
    rm, add, tgt = [], [], {"tags": []}
    if not keep_char:
        rm = list(identity_tags(src)["tags"]) if src else []
        rm += [t.strip() for t in (extra_remove or []) if t.strip()]
        tgt = identity_tags(to_name)
        add = list(tgt["tags"]) + [t.strip() for t in (extra_add or []) if t.strip()]
        if light:
            rm = [t for t in rm if is_hair_eye_tag(t)]
            add = [t for t in add if is_hair_eye_tag(t)]
        # LoRA のトリガー語も入れ替える（入れる語の先頭に）
        rm += [t for t in trig_rm if t and t.lower() not in [x.lower() for x in rm]]
        add = [t for t in trig_add if t] + [t for t in add if t.lower() not in [x.lower() for x in trig_add]]
        if not add:
            return {"ok": False,
                    "error": f"「{to_name}」の特徴が取れませんでした。"
                             f"キャラ画面で特徴を設定してください"}
    new_outfit = [w.strip() for w in (outfit or []) if w and w.strip()] if outfit is not None else None

    n = len(segs)
    texts = [s["text"] for s in segs]
    removed = [[] for _ in segs]
    added = [[] for _ in segs]
    learned_by = [[] for _ in segs]
    roles = [s.get("role") for s in segs]

    def others_tags(skip):
        out = set()
        for j in range(n):
            if j != skip:
                out.update(normalize_tags(texts[j]))
        return out

    if not keep_char:
        # 元キャラの特徴だけでなく、その本文に書かれている造形の語をすべて外す。
        # 表記ゆれ（silver hair / long silver hair / silver_hair）で消し残ると、
        # 新旧の特徴が混ざるため。除外は 3 段構え。
        #   1. 元キャラのキャラシート（完全一致）
        #   2. 語の中身から造形と判る語（表記ゆれに強い）
        #   3. 台帳から学んだ「特定の子に偏っている語」（語リストの漏れを補う）
        learned = character_distinguishing_tags()
        has_chara_window = any(r == "chara" for r in roles)
        rm_at = []
        for i, s in enumerate(segs):
            if roles[i] == "outfit":
                rm_at.append([])           # 服の窓からはキャラの語を外さない
                continue
            if has_chara_window and roles[i] != "chara":
                # キャラの窓があるときは、ほかの窓（品質・ポーズなど）からは元の子の語だけ外す
                rm_at.append(list(dict.fromkeys(rm)))
                continue
            if multi:
                # 2 人以上の絵: 差し替える子の語だけ外す（ほかの子の髪や目の語は残す）
                auto = [t for t in normalize_tags(texts[i])
                        if src and learned.get(t) == src and not is_outfit_tag(t)]
                if light:
                    auto = [t for t in auto if is_hair_eye_tag(t)]
                rm_at.append(list(dict.fromkeys(rm + auto)))
                learned_by[i] = [t for t in auto if t not in [x.lower() for x in rm]]
                continue
            auto = [t for t in normalize_tags(texts[i])
                    if t in learned and learned[t] != to_name and not is_outfit_tag(t)]
            body = body_tags_in(texts[i])
            if light:
                auto = [t for t in auto if is_hair_eye_tag(t)]
                body = [t for t in body if is_hair_eye_tag(t)]
            rm_at.append(list(dict.fromkeys(rm + body + auto)))
            learned_by[i] = [t for t in auto if t not in [x.lower() for x in rm]]
        # 入れる窓: キャラの窓 → 元の語があった窓 → 最初の窓（服の窓は除く）
        # （2 人以上の絵は、差し替える子の語があった窓を先に）
        target = None if multi else next((i for i in range(n) if roles[i] == "chara"), None)
        if target is None:
            for i in range(n):
                if rm_at[i] and swap_in_text(texts[i], rm_at[i], [])["removed"]:
                    target = i
                    break
        if target is None:
            target = next((i for i in range(n) if roles[i] == "chara"), None)
        if target is None:
            target = next((i for i in range(n) if roles[i] != "outfit"), 0)
        for i in range(n):
            if i == target:
                continue
            r = swap_in_text(texts[i], rm_at[i], [])
            texts[i], removed[i] = r["text"], removed[i] + r["removed"]
        have = others_tags(target)
        r = swap_in_text(texts[target], rm_at[target], [a for a in add if a.strip().lower() not in have])
        texts[target] = r["text"]
        removed[target] += r["removed"]
        added[target] += r["added"]

    kigae = None
    for s in segs:
        if s.get("no"):
            kigae = {"node": s["node"], "no": s["no"], "label": s.get("label") or ""}
            break
    label_out = kigae["label"] if kigae else ""
    if new_outfit is not None:
        oidx = [i for i in range(n) if roles[i] == "outfit"]
        if len([i for i in oidx if segs[i].get("line") is not None]) > 1:
            return {"ok": False, "error": "どの服の行で描いた絵か分からないので、服を替えられません"
                                          "（一覧の絵など）。1 枚ずつの絵から替えてください"}
        if oidx:
            t = oidx[0]
            for i in range(n):
                if i == t:
                    continue
                r2 = swap_in_text(texts[i], outfit_tags_in(texts[i]), [])
                texts[i], removed[i] = r2["text"], removed[i] + r2["removed"]
            old = [c.strip() for c in texts[t].split(",") if c.strip()]
            have = others_tags(t)
            keep_new = [w for w in new_outfit if w.lower() not in have]
            removed[t] += [w for w in old if w.lower() not in {x.lower() for x in keep_new}]
            added[t] += [w for w in keep_new if w.lower() not in {x.lower() for x in old}]
            texts[t] = ", ".join(keep_new)
        else:
            t = None
            for i in range(n):
                if outfit_tags_in(texts[i]):
                    t = i
                    break
            if t is None:
                t = next((i for i in range(n) if roles[i] == "chara"), 0)
            for i in range(n):
                if i == t:
                    continue
                r2 = swap_in_text(texts[i], outfit_tags_in(texts[i]), [])
                texts[i], removed[i] = r2["text"], removed[i] + r2["removed"]
            have = others_tags(t)
            r2 = swap_in_text(texts[t], outfit_tags_in(texts[t]),
                              [w for w in new_outfit if w.lower() not in have])
            texts[t] = r2["text"]
            removed[t] += r2["removed"]
            added[t] += r2["added"]
        label_out = (outfit_name or "").strip() or (new_outfit[0] if new_outfit else "")

    # 窓ごとの変更を、欄ごとの変更にまとめる
    edits, fields = [], {}
    for i, s in enumerate(segs):
        if texts[i] == s["text"] and not removed[i] and not added[i]:
            continue
        key = (s["node"], s["key"])
        node = prompt[s["node"]]
        if key not in fields:
            fields[key] = {"node": s["node"], "key": s["key"],
                           "class_type": node.get("class_type"),
                           "title": s.get("title") or node_title(node),
                           "role": s.get("role"),
                           "before": node["inputs"][s["key"]], "after": node["inputs"][s["key"]],
                           "removed": [], "added": [], "learned": []}
            edits.append(fields[key])
        f = fields[key]
        if s.get("line") is not None:
            lab = label_out if (new_outfit is not None and s.get("role") == "outfit") else s.get("label")
            line = (f"【{lab}】" if lab else "") + texts[i]
            f["after"] = _field_lines_set(f["after"], s["line"], line)
        else:
            f["after"] = texts[i]
        f["removed"] += removed[i]
        f["added"] += added[i]
        f["learned"] += learned_by[i]
    for f in edits:
        prompt[f["node"]]["inputs"][f["key"]] = f["after"]
    to = src if keep_char else to_name
    return {"ok": True, "prompt": prompt, "edits": edits,
            "from": src, "to": to, "keep_char": keep_char, "multi": multi, "characters": chars,
            "to_tags": tgt["tags"], "from_tags": rm, "kigae": kigae,
            "outfit_label": label_out if (new_outfit is not None or kigae) else "",
            "filename": rows[0]["filename"]}


def api_swap_preview(body: dict) -> dict:
    P = prepare(int(body.get("image_id")), body, preview=True)
    return _preview_out(P)


def api_swap_submit(body: dict) -> dict:
    return run_submit(body)


# --------------------------------------------------------------------------
# 服装 — 服の語の見分けと、いつもの服・登録した服
# --------------------------------------------------------------------------

# 語の最後がこれなら服（色や状態の語が前に付いていても：red ribbon / open jacket）
OUTFIT_NOUNS = {
    "shirt", "shirts", "t-shirt", "blouse", "skirt", "skirts", "miniskirt", "dress", "dresses",
    "gown", "uniform", "uniforms", "serafuku", "blazer", "jacket", "coat", "overcoat", "raincoat",
    "hoodie", "sweater", "cardigan", "vest", "kimono", "yukata", "hakama", "haori", "obi",
    "swimsuit", "swimsuits", "bikini", "leotard", "bodysuit", "apron", "gloves", "glove", "mittens",
    "socks", "sock", "kneehighs", "thighhighs", "pantyhose", "stockings", "legwear", "shoes", "shoe",
    "boots", "boot", "sneakers", "sandals", "loafers", "heels", "footwear", "slippers", "hat", "beret",
    "cap", "helmet", "hood", "scarf", "necktie", "tie", "bowtie", "bow", "ribbon", "ribbons",
    "neckerchief", "collar", "choker", "cape", "cloak", "armor", "armour", "belt", "pants", "jeans",
    "shorts", "trousers", "leggings", "bloomers", "sleeves", "camisole", "bra", "panties", "lingerie",
    "underwear", "pajamas", "robe", "suit", "tuxedo", "jumpsuit", "overalls", "costume", "outfit",
    "clothes", "clothing", "attire", "garter", "garters", "armband", "wristband", "bracelet",
    "necklace", "earrings", "jewelry", "pendant", "brooch", "headphones", "headband", "headdress",
    "headwear", "tiara", "crown", "veil", "hairband", "hairclip", "hairpin", "scrunchie", "maid",
    "sarashi", "bandeau", "poncho", "parka", "windbreaker", "tabard", "corset", "petticoat",
}
# 2 語で 1 つの服（最後の語だけでは決まらないもの）
OUTFIT_EXACT = {"tank top", "crop top", "tube top", "hair ornament", "hair ornaments",
                "hair ribbon", "hair bow", "hair flower", "hair clip", "hair band",
                "hair pin", "hair tie", "hair bobbles", "hair bun cover"}
# 髪飾りは服の一部として扱う（服を替えると入れ替わる）
OUTFIT_SUFFIX = ("hair ornament", "hair ribbon", "hair bow", "hair flower", "hair clip",
                 "hairclip", "hairpin", "hair pin", "hairband", "hair band")


def is_outfit_tag(tag: str) -> bool:
    t = re.sub(r"[_]+", " ", tag.lower()).strip()
    t = re.sub(r"\s+", " ", t)
    if not t:
        return False
    if t in _extra_words("not_outfit_words"):
        return False
    if t in _extra_words("outfit_words") or t in OUTFIT_EXACT:
        return True
    if any(t.endswith(s) for s in OUTFIT_SUFFIX):
        return True
    words = t.split(" ")
    last = words[-1]
    if last in OUTFIT_NOUNS:
        # 体の語（red eyes など）や、髪型の語（hair bun）は服ではない
        return not (len(words) >= 2 and words[-2] in ("hair",) and last in ("bun", "buns"))
    return False


def outfit_tags_in(text: str) -> list:
    """本文に書かれている服の語（中身の語）を、書かれている順に。"""
    out = []
    for chunk in (text or "").split(","):
        norm = normalize_tags(chunk)
        core = norm[0] if norm else chunk.strip().lower()
        if core and is_outfit_tag(core) and core not in out:
            out.append(core)
    return out


# 「髪と目だけ」で入れ替える語
HAIR_EYE_LAST = {"hair", "eyes", "eye", "bangs", "ahoge", "sidelocks", "ponytail", "twintails",
                 "twintail", "braid", "braids", "pupils", "hairstyle", "bun", "buns"}
HAIR_EYE_STANDALONE = {"blonde", "blond", "brunette", "redhead", "platinum blonde",
                       "silver-haired", "white-haired", "black-haired", "hime cut", "bob cut",
                       "bun", "double bun", "drill hair", "updo", "afro", "mohawk",
                       "side ponytail", "twin braids", "heterochromia", "albino"}


def is_hair_eye_tag(tag: str) -> bool:
    t = re.sub(r"[_\-]+(?=[a-z])", " ", tag.lower()).strip()
    t = re.sub(r"\s+", " ", t)
    if not t or is_outfit_tag(t):
        return False
    if t in HAIR_EYE_STANDALONE:
        return True
    if t.endswith(("haired", "eyed")):
        return True
    return t.split(" ")[-1] in HAIR_EYE_LAST or any(w in t for w in ("髪", "瞳"))


_USUAL_CACHE: dict = {}


def usual_outfits(name: str, limit: int = 5) -> list:
    """その子がよく着ている服（確定・自動の絵のプロンプトから、よく一緒に書かれる服の語の組）。"""
    if not name or not chara_ok() or not chara_ready_tables():
        return []
    sig = q("SELECT COUNT(*) AS n, COALESCE(MAX(id),0) AS m FROM images")[0]
    key = (name, sig["n"], sig["m"])
    hit = _USUAL_CACHE.get(name)
    if hit and hit[0] == key:
        return hit[1][:limit]
    rows = q("SELECT DISTINCT im.id, im.positive FROM c_characters c "
             "JOIN c_assign a ON a.character_id=c.id AND a.state IN ('confirmed','auto') "
             "JOIN c_instances i ON i.id=a.instance_id JOIN images im ON im.id=i.image_id "
             "WHERE c.name=? AND i.solo=1 ORDER BY im.mtime DESC LIMIT 4000", (name,))
    sets: dict = {}
    for r in rows:
        tags = outfit_tags_in(r["positive"] or "")
        if not tags:
            continue
        fs = frozenset(tags)
        e = sets.setdefault(fs, {"n": 0, "words": tags, "sample": r["id"]})
        e["n"] += 1
    groups = []
    for fs, e in sorted(sets.items(), key=lambda kv: -kv[1]["n"]):
        for g in groups:
            inter = len(fs & g["set"])
            if inter / max(1, len(fs | g["set"])) >= 0.6:
                g["n"] += e["n"]
                break
        else:
            groups.append({"set": fs, "words": e["words"], "n": e["n"], "sample": e["sample"]})
    groups.sort(key=lambda g: -g["n"])
    out = [{"words": g["words"], "n": g["n"], "sample": g["sample"]} for g in groups[:12]]
    _USUAL_CACHE[name] = (key, out)
    return out[:limit]


def api_outfits(qs: dict) -> dict:
    name = str(qs.get("chara") or "").strip()
    if qs.get("all"):
        saved = q("SELECT id, name, words, character FROM outfits ORDER BY character, name")
    else:
        saved = q("SELECT id, name, words, character FROM outfits WHERE character IS NULL "
                  "OR character='' OR character=? ORDER BY (character IS NULL OR character=''), name",
                  (name,))
    for s in saved:
        s["words"] = [w for w in (s["words"] or "").split("\n") if w.strip()]
    return {"usual": usual_outfits(name) if name else [], "saved": saved}


def api_outfit_of(qs: dict) -> dict:
    iid = int(qs.get("id") or 0)
    rows = q("SELECT positive FROM images WHERE id=?", (iid,))
    if not rows:
        return {"words": [], "character": None}
    chars = image_characters(iid)
    return {"words": outfit_tags_in(rows[0]["positive"] or ""),
            "character": chars[0] if len(chars) == 1 else None, "characters": chars}


def api_outfit_save(body: dict) -> dict:
    name = str(body.get("name") or "").strip()
    words = body.get("words")
    if isinstance(words, str):
        words = [w.strip() for w in words.replace("\n", ",").split(",")]
    words = [str(w).strip() for w in (words or []) if str(w).strip()]
    if not name or not words:
        return {"ok": False, "error": "名前と服の語を入れてください"}
    ch = str(body.get("character") or "").strip() or None
    with STATE.wlock:
        STATE.con.execute("INSERT INTO outfits(name, words, character, created_at) VALUES(?,?,?,?)",
                          (name, "\n".join(words), ch, time.time()))
        STATE.con.commit()
    return {"ok": True}


def api_outfit_delete(body: dict) -> dict:
    with STATE.wlock:
        STATE.con.execute("DELETE FROM outfits WHERE id=?", (int(body.get("id") or 0),))
        STATE.con.commit()
    return {"ok": True}


# --------------------------------------------------------------------------
# 保存名 — %date:yyyy%-%date:M%-%date:d%/…illu{キャラ}
# --------------------------------------------------------------------------

DEFAULT_SAVE_TEMPLATE = "%date:yyyy%-%date:M%-%date:d%/%date:yyyy%-%date:M%-%date:d%illu{キャラ}"
_DATE_TOKEN = re.compile(r"%date:([^%]+)%")
_DATE_FMT = re.compile(r"yyyy|yy|MM|M|dd|d|hh|h|mm|m|ss|s")


def save_template() -> str:
    t = str((STATE.cfg or {}).get("save_template") or "").strip()
    return t if t else DEFAULT_SAVE_TEMPLATE


def expand_dates(s: str, when=None) -> str:
    """ComfyUI の画面と同じ書き方の %date:…% を、今日の日付にする。
    （API から送ると ComfyUI はこれを日付にしないので、想起が入れてから送る）"""
    t = time.localtime(when if when is not None else time.time())
    vals = {"yyyy": f"{t.tm_year}", "yy": f"{t.tm_year % 100:02d}", "MM": f"{t.tm_mon:02d}",
            "M": f"{t.tm_mon}", "dd": f"{t.tm_mday:02d}", "d": f"{t.tm_mday}",
            "hh": f"{t.tm_hour:02d}", "h": f"{t.tm_hour}", "mm": f"{t.tm_min:02d}",
            "m": f"{t.tm_min}", "ss": f"{t.tm_sec:02d}", "s": f"{t.tm_sec}"}
    return _DATE_TOKEN.sub(lambda m: _DATE_FMT.sub(lambda k: vals[k.group(0)], m.group(1)), s)


def safe_name(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|]', "_", str(name or "").strip())


def image_characters(image_id: int, order: str = "size") -> list:
    """その絵に写っているキャラ（確定と自動）。
    order="size" は大きく写っている順、"lr" は左から順（保存名に並べるとき）。"""
    if not chara_ok() or not chara_ready_tables():
        return []
    od = "(i.x1+i.x2) ASC" if order == "lr" else "(i.x2-i.x1)*(i.y2-i.y1) DESC"
    rows = q("SELECT c.name FROM c_instances i JOIN c_assign a ON a.instance_id=i.id "
             "AND a.state IN ('confirmed','auto') JOIN c_characters c ON c.id=a.character_id "
             f"WHERE i.image_id=? ORDER BY {od}", (image_id,))
    out = []
    for r in rows:
        if r["name"] not in out:
            out.append(r["name"])
    return out


def image_faces(image_id: int) -> list:
    """その絵の顔（左から）。名前と確かさ: 確定（見た／まとめて）・自動・たぶん（確認待ち）・その他の人。"""
    if not chara_ok() or not chara_ready_tables():
        return []
    try:
        rows = q("SELECT i.id, i.x1, COALESCE(i.minor,0) AS minor, a.state, a.how, c.name, COALESCE(c.star,0) AS star "
                 "FROM c_instances i LEFT JOIN c_assign a ON a.instance_id=i.id "
                 "LEFT JOIN c_characters c ON c.id=a.character_id WHERE i.image_id=? ORDER BY i.x1", (image_id,))
    except Exception:
        return []
    out = []
    for r in rows:
        st = r["state"]
        lab = ("その他の人" if r["minor"] in (1, 3) and not st else
               {"confirmed": "確定" + ("（見た）" if r["how"] == "seen" else ""), "auto": "自動",
                "review": "たぶん"}.get(st, "未分類"))
        out.append({"instance_id": r["id"], "name": r["name"], "state": st, "label": lab,
                    "star": bool(r["star"]), "minor": r["minor"]})
    return out


def save_nodes(prompt: dict) -> list:
    """保存の欄（filename_prefix）を持つノード。文字でも線でもよい。
    ひな形の名前や日付が入っているものを先に、あとは番号順。"""
    out = []
    for nid, node in prompt.items():
        if not isinstance(node, dict):
            continue
        v = (node.get("inputs") or {}).get("filename_prefix")
        if isinstance(v, str) or is_link(v):
            dated = isinstance(v, str) and bool(DATE_IN_PATH.search(v) or "%date:" in v)
            out.append((0 if dated else 1, _id_key(nid), str(nid)))
    out.sort()
    return [n for _, _, n in out]


def _id_key(nid) -> tuple:
    return tuple(int(x) if x.isdigit() else 0 for x in str(nid).split(":"))


def has_save_prefix(prompt: dict) -> bool:
    return bool(save_nodes(prompt))


def _fill_outfit(tpl: str, outfit: str) -> str:
    """ひな形の {服} を服の名前にする。空なら、まわりの区切りごと消す。"""
    if "{服}" not in tpl:
        return tpl
    o = safe_name(outfit or "")
    if o:
        return tpl.replace("{服}", o)
    t = re.sub(r"[_\-\s]*\{服\}", "", tpl)
    return t.replace("{服}", "")


def apply_save_template(prompt: dict, name: str, old_names=(), outfit: str = "") -> list:
    """保存名をひな形で書き直す。戻り値は変えた所（API 用の値と、画面用の値）。

    元の名前が「…illu名前_up」のような形なら、後ろの付け足し（_up）は残す
    （拡大前と拡大後で 2 つ保存しているワークフローで、名前がぶつからないように）。
    保存の欄が 2 つ以上あって名前がぶつかるときは、2 つ目以降に元の名前の最後の部分を
    付け足す（例: …illuルル_一覧）。線でつながった保存名も、線を外して名前を入れる。"""
    tpl = _fill_outfit(save_template(), outfit)
    head, tail = (tpl.split("{キャラ}", 1) + [""])[:2] if "{キャラ}" in tpl else (tpl, "")
    marker = re.split(r"%[^%]*%", head)[-1]
    if "/" in marker:
        marker = marker.rsplit("/", 1)[-1]
    nm = safe_name(name)
    olds = sorted({safe_name(o) for o in old_names if o}, key=len, reverse=True)
    changes, used = [], []
    for i, nid in enumerate(save_nodes(prompt)):
        node = prompt[nid]
        inputs = node.get("inputs") or {}
        v = inputs.get("filename_prefix")
        suffix = ""
        if isinstance(v, str) and marker and marker in v:
            rest = v[v.rfind(marker) + len(marker):]
            for o in olds:
                if rest.startswith(o):
                    suffix = rest[len(o):]
                    break
            else:
                suffix = re.match(r"[^_\-]*(.*)$", rest).group(1)
        ui_after = head + nm + suffix + tail
        if ui_after in used:
            last = v.rsplit("/", 1)[-1] if isinstance(v, str) else ""
            last = DATE_IN_PATH.sub("", last)
            for o in olds + ([marker] if marker else []):
                last = last.replace(o, "")
            last = last.strip("_- ")
            extra = last or str(i + 1)
            ui_after = head + nm + suffix + "_" + safe_name(extra) + tail
        used.append(ui_after)
        after = expand_dates(ui_after)
        inputs["filename_prefix"] = after
        changes.append({"node": str(nid), "class_type": node.get("class_type"),
                        "key": "filename_prefix", "before": v, "after": after,
                        "ui_after": ui_after, "kind": "save", "marker": marker,
                        "linked": is_link(v), "title": node_title(node)})
    # ほかの保存先の欄（フォルダ名など）は、日付だけ今日にする
    rr = retarget_save_date({k: {"class_type": n.get("class_type"),
                                 "inputs": {kk: vv for kk, vv in (n.get("inputs") or {}).items()
                                            if kk != "filename_prefix"}}
                             for k, n in prompt.items() if isinstance(n, dict)})
    for c in rr["changed"]:
        prompt[c["node"]]["inputs"][c["key"]] = c["after"]
        changes.append(dict(c, ui_after=None, kind="date"))
    return changes


# --------------------------------------------------------------------------
# 参照画像の差し替え（Qwen-Image 2.1 など） — 枠ごとに「このまま／ほかの絵に替える」
# --------------------------------------------------------------------------

def slot_info(image_id: int) -> dict:
    """その絵の参照画像の枠ごとの様子。{枠: {filename, sha, src_image_id, who: [写っている子], kind}}
    kind は "chara"（キャラ帳で子が分かる絵）か "other"（服などの絵）。"""
    out = {}
    for r in image_refs(image_id):
        who = image_characters(r["src_image_id"]) if r.get("src_image_id") else []
        out[r["slot"]] = {"slot": r["slot"], "filename": r["filename"], "sha": r.get("sha"),
                          "src_image_id": r.get("src_image_id"), "who": who,
                          "kind": "chara" if who else "other", "url": r.get("url")}
    return out


def _outfit_overlap(words: set, positive: str | None) -> int:
    if not words:
        return 0
    return len(words & set(outfit_tags_in(positive or "")))


def ref_candidates(image_id: int, slot: str, to: str | None = None, outfit=None, limit: int = 40) -> dict:
    """参照画像の枠に入れる絵の候補。キャラの枠なら差し替え先の子の絵（その服を着た絵を先に）、
    服などの枠なら、その服の絵と、前に参照画像に使った服などの絵。"""
    info = slot_info(image_id).get(slot)
    if not info:
        return {"ok": False, "error": "その枠は見つかりません"}
    want = {w.strip().lower() for w in (outfit or []) if w and w.strip()}
    if not want and info.get("src_image_id"):
        r = q("SELECT positive FROM images WHERE id=?", (info["src_image_id"],))
        want = set(outfit_tags_in(r[0]["positive"] if r else ""))      # 元の枠の絵の服
    cands = []
    if info["kind"] == "chara" or (to and info["kind"] != "other"):
        if to and chara_ok() and chara_ready_tables():
            rows = q("SELECT DISTINCT im.id, im.filename, im.positive, im.mtime, a.state, i.solo, "
                     "(i.x2-i.x1)*(i.y2-i.y1) AS face FROM c_characters c "
                     "JOIN c_assign a ON a.character_id=c.id AND a.state IN ('confirmed','auto') "
                     "JOIN c_instances i ON i.id=a.instance_id JOIN images im ON im.id=i.image_id "
                     "WHERE c.name=? ORDER BY im.mtime DESC LIMIT 3000", (to,))
            best = {}
            for r in rows:
                ov = _outfit_overlap(want, r["positive"])
                key = (ov, r["solo"] or 0, 1 if r["state"] == "confirmed" else 0, r["face"] or 0, r["mtime"] or 0)
                if r["id"] not in best or key > best[r["id"]][0]:
                    best[r["id"]] = (key, r)
            for key, r in sorted(best.values(), key=lambda x: x[0], reverse=True)[:limit]:
                cands.append({"image_id": r["id"], "filename": r["filename"], "thumb": f"/thumb/{r['id']}",
                              "outfit_match": key[0], "solo": bool(key[1]),
                              "why": "同じ服" if key[0] and want else ("1 人の絵" if key[1] else "")})
    else:
        if want:
            qm = ",".join("?" * len(want))
            rows = q(f"SELECT t.image_id AS id, COUNT(DISTINCT t.tag) AS n, im.filename, im.mtime FROM tags t "
                     f"JOIN images im ON im.id=t.image_id WHERE t.tag IN ({qm}) AND t.image_id<>? "
                     f"GROUP BY t.image_id ORDER BY n DESC, im.mtime DESC LIMIT ?",
                     list(want) + [image_id, limit])
            for r in rows:
                cands.append({"image_id": r["id"], "filename": r["filename"], "thumb": f"/thumb/{r['id']}",
                              "outfit_match": r["n"], "why": "同じ服"})
        for r in q("SELECT f.sha, f.ext, f.first_name, f.src_image_id FROM ref_files f "
                   "WHERE f.sha<>COALESCE(?, '') ORDER BY f.saved_at DESC LIMIT 200", (info.get("sha"),)):
            if r["src_image_id"] and image_characters(r["src_image_id"]):
                continue                      # キャラの絵は除く（服などの絵だけ）
            if not ref_file_path(r["sha"], r["ext"]).exists():
                continue
            cands.append({"sha": r["sha"], "filename": r["first_name"], "thumb": f"/ref/{r['sha']}",
                          "outfit_match": 0, "why": "前に参照画像に使った絵"})
            if len(cands) >= limit * 2:
                break
    return {"ok": True, "slot": slot, "kind": info["kind"], "who": info["who"], "outfit": sorted(want),
            "current": {"filename": info["filename"], "url": info.get("url")}, "candidates": cands}


def _ref_source(spec: dict) -> dict | None:
    """候補（台帳の絵か、参照画像の控え）のファイルと、記録に書く形。"""
    if spec.get("image_id"):
        r = q("SELECT id, path, filename, dhash, size FROM images WHERE id=?", (int(spec["image_id"]),))
        if not r or not Path(r[0]["path"]).is_file():
            return None
        r = r[0]
        return {"path": Path(r["path"]), "filename": r["filename"], "image_id": r["id"],
                "record": {"file": r["filename"], "path": r["path"], "dhash": r["dhash"], "size": r["size"]}}
    if spec.get("sha"):
        sha = re.sub(r"[^0-9a-f]", "", str(spec["sha"]))[:64]
        r = q("SELECT ext, first_name, src_image_id FROM ref_files WHERE sha=?", (sha,))
        if not r or not ref_file_path(sha, r[0]["ext"]).exists():
            return None
        rec = image_record(r[0]["src_image_id"]) if r[0]["src_image_id"] else {}
        return {"path": ref_file_path(sha, r[0]["ext"]), "filename": r[0]["first_name"],
                "image_id": r[0]["src_image_id"], "record": rec or {"file": r[0]["first_name"], "sha": sha}}
    return None


def plan_ref_swaps(prompt: dict, image_id: int, spec: dict | None, to: str | None, src: str | None,
                   outfit=None) -> dict:
    """参照画像の枠を替える。spec は {枠: "keep" | "auto" | {"image_id": n} | {"sha": "…"}}。
    指定の無い枠は、差し替え先の子があれば「おまかせ」（差し替える子が写っている枠を、その子の絵に）。
    prompt の Load Image の値を書き換える。送り込み（/upload/image）は ensure_ref_uploads で行う。"""
    spec = spec if isinstance(spec, dict) else {}
    refs = find_ref_images(prompt)
    out = {"changes": [], "node_changes": [], "uploads": [], "record": {}, "notes": []}
    if not refs:
        return out
    infos = slot_info(image_id)
    chara_slots = [s for s, i in infos.items() if i["kind"] == "chara"]
    import hashlib
    for r in refs:
        s = r["slot"]
        sp = spec.get(s, "auto")
        if sp == "keep":
            continue
        info = infos.get(s, {"who": [], "kind": "other"})
        if sp == "auto" or not isinstance(sp, dict):
            pick = None
            if to and info["kind"] == "chara" and ((src and src in info["who"]) or
                                                   (not src and len(chara_slots) == 1)):
                c = ref_candidates(image_id, s, to, outfit, limit=1).get("candidates") or []
                pick = c[0] if c else None
                if not pick:
                    out["notes"].append(f"{s}: 「{to}」の絵が台帳に見つからないので、このままにします")
            elif outfit and info["kind"] == "other":
                c = [x for x in (ref_candidates(image_id, s, None, outfit, limit=5).get("candidates") or [])
                     if x.get("outfit_match")]
                pick = c[0] if c else None
            if not pick:
                continue
            sp = {"image_id": pick["image_id"]} if pick.get("image_id") else {"sha": pick["sha"]}
        got = _ref_source(sp)
        if not got:
            out["notes"].append(f"{s}: 選んだ絵のファイルが見つかりません（このままにします）")
            continue
        data = got["path"].read_bytes()
        name = f"souki_{hashlib.sha256(data).hexdigest()[:16]}{got['path'].suffix.lower() or '.png'}"
        before = prompt[r["node"]]["inputs"][r["key"]]
        prompt[r["node"]]["inputs"][r["key"]] = name
        out["node_changes"].append({"node": r["node"], "key": r["key"], "before": before, "after": name,
                                    "kind": "value"})
        out["uploads"].append({"node": r["node"], "key": r["key"], "name": name, "path": str(got["path"])})
        out["record"][s] = got["record"]
        out["changes"].append({"slot": s, "from": before, "to": got["filename"], "image_id": got.get("image_id"),
                               "thumb": f"/thumb/{got['image_id']}" if got.get("image_id") and "sha" not in sp
                               else f"/ref/{sp.get('sha')}" if sp.get("sha") else None})
    return out


def ensure_ref_uploads(P: dict) -> list:
    """差し替えた参照画像を ComfyUI の input に送る（同じ中身がもうあれば送らない）。"""
    done = []
    for u in P.get("ref_uploads") or []:
        if STATE.comfy.has_input(u["name"]) is True:
            done.append({"name": u["name"], "ok": True, "sent": False})
            continue
        r = STATE.comfy.upload_image(u["name"], Path(u["path"]).read_bytes())
        if r.get("ok"):
            got = (r.get("subfolder") + "/" if r.get("subfolder") else "") + (r.get("name") or u["name"])
            if got != u["name"]:
                P["prompt"][u["node"]]["inputs"][u["key"]] = got
                for c in P.get("node_changes") or []:
                    if c.get("node") == u["node"] and c.get("key") == u["key"]:
                        c["after"] = got
        done.append({"name": u["name"], "ok": bool(r.get("ok")), "sent": True, "error": r.get("error")})
    if any(d["sent"] and d["ok"] for d in done):
        STATE.comfy.object_info(force=True)
    return done


def api_ref_candidates(qs: dict) -> dict:
    outfit = qs.get("outfit")
    if isinstance(outfit, str):
        try:
            outfit = json.loads(outfit)
        except Exception:
            outfit = [w for w in outfit.split(",") if w.strip()]
    return ref_candidates(int(qs.get("image_id") or 0), str(qs.get("slot") or ""),
                          str(qs.get("to") or "").strip() or None, outfit,
                          limit=max(1, min(int(qs.get("limit") or 40), 120)))


# --------------------------------------------------------------------------
# LoRA — キャラの LoRA（強さ・トリガー語）と、差し替えでの入れ替え
# --------------------------------------------------------------------------

def lora_key(name: str | None) -> str:
    """LoRA の名前を比べる形に（フォルダと拡張子を外して小文字）。"""
    n = str(name or "").replace("\\", "/").rsplit("/", 1)[-1]
    return re.sub(r"\.(safetensors|ckpt|pt|pth|bin)$", "", n, flags=re.I).strip().lower()


def _split_words(v) -> list:
    if isinstance(v, list):
        items = v
    else:
        items = str(v or "").replace("\n", ",").replace("、", ",").split(",")
    return [str(w).strip() for w in items if str(w).strip()]


_LORA_CACHE: dict = {}
TRIGGER_SKIP = {"masterpiece", "best quality", "amazing quality", "absurdres", "highres", "1girl", "1boy",
                "solo", "looking at viewer", "smile", "simple background", "white background", "full body",
                "upper body", "cowboy shot", "standing", "very aesthetic", "newest"}


def _character_id(name: str) -> int | None:
    r = q("SELECT id FROM c_characters WHERE name=?", (name,)) if chara_ready_tables() else []
    return r[0]["id"] if r else None


def infer_lora(name: str) -> dict | None:
    """台帳から、その子の LoRA を推し量る。その子の絵によく出て、ほかの絵にはあまり出ない LoRA。
    トリガー語は、その LoRA を使った絵にほぼ毎回書かれ、ほかの絵にはあまり出ない語（髪・目・服の語を除く）。"""
    if not chara_ok() or not chara_ready_tables():
        return None
    cid = _character_id(name)
    if cid is None:
        return None
    sig = q("SELECT COUNT(*) AS n, COALESCE(MAX(rowid),0) AS m FROM loras")[0]
    key = (cid, sig["n"], sig["m"], q("SELECT COUNT(*) AS n FROM c_assign")[0]["n"])
    hit = _LORA_CACHE.get(cid)
    if hit and hit[0] == key and time.time() - hit[2] < 600:
        return hit[1]
    con = STATE.rcon
    ids = CHARA.character_image_ids(con, cid)
    out = None
    if ids:
        if len(ids) > 3000:
            ids = sorted(random.Random(cid).sample(ids, 3000))
        n = len(ids)
        total = con.execute("SELECT COUNT(*) FROM images WHERE has_api=1").fetchone()[0] or 1
        mine: dict = {}
        for i in range(0, n, 900):
            ch = ids[i:i + 900]
            qm = ",".join("?" * len(ch))
            for nm, c, s in con.execute(f"SELECT name, COUNT(DISTINCT image_id), AVG(strength) FROM loras "
                                        f"WHERE image_id IN ({qm}) GROUP BY name", ch):
                e = mine.setdefault(nm, [0, 0.0])
                e[0] += c
                e[1] = s if s is not None else e[1]
        best = None
        for nm, (c, s) in mine.items():
            g = con.execute("SELECT COUNT(DISTINCT image_id) FROM loras WHERE name=?", (nm,)).fetchone()[0] or 1
            sup, lift = c / n, (c / n) / (g / total)
            if sup >= 0.3 and lift >= 2.0:
                score = sup * math.log(lift)
                if best is None or score > best[0]:
                    best = (score, nm, s, sup)
        if best:
            _, nm, s, sup = best
            with_l = [r[0] for i in range(0, n, 900) for r in con.execute(
                f"SELECT DISTINCT image_id FROM loras WHERE name=? AND image_id IN "
                f"({','.join('?' * len(ids[i:i + 900]))})", [nm] + ids[i:i + 900])]
            trig = []
            if with_l:
                m = len(with_l)
                cnt: dict = {}
                for i in range(0, m, 900):
                    ch = with_l[i:i + 900]
                    for t, c in con.execute(f"SELECT tag, COUNT(DISTINCT image_id) FROM tags WHERE image_id IN "
                                            f"({','.join('?' * len(ch))}) GROUP BY tag", ch):
                        cnt[t] = cnt.get(t, 0) + c
                cands = []
                for t, c in cnt.items():
                    if c / m < 0.8 or t in TRIGGER_SKIP or is_body_tag(t) or is_outfit_tag(t) \
                            or is_hair_eye_tag(t):
                        continue
                    g = con.execute("SELECT COUNT(DISTINCT image_id) FROM tags WHERE tag=?", (t,)).fetchone()[0] or 1
                    lift = (c / m) / (g / total)
                    if lift >= 3.0:
                        cands.append((lift, c, t))
                cands.sort(key=lambda x: (-x[0], -x[1]))
                trig = [t for _, _, t in cands[:2]]
            st = round((s if s is not None else 1.0) * 20) / 20
            out = {"lora": nm, "strength": st, "trigger": trig, "source": "auto",
                   "share": round(sup, 3)}
    _LORA_CACHE[cid] = (key, out, time.time())
    return out


def character_lora(name: str | None) -> dict:
    """差し替えで使う、その子の LoRA。手で決めたもの → 台帳から推し量ったもの → なし。
    {"lora": 名前 or None, "strength": 強さ, "trigger": [語], "source": "manual"/"auto"/"none"}"""
    none = {"lora": None, "strength": 1.0, "trigger": [], "source": "none"}
    if not name or not chara_ok() or not chara_ready_tables():
        return none
    cid = _character_id(name)
    if cid is None:
        return none
    r = q("SELECT lora, strength, trigger FROM c_lora WHERE character_id=?", (cid,))
    if r:
        r = r[0]
        return {"lora": r["lora"] or None,
                "strength": float(r["strength"]) if r["strength"] is not None else 1.0,
                "trigger": _split_words(r["trigger"]), "source": "manual"}
    return infer_lora(name) or none


def api_chara_lora_get(cid: int) -> dict:
    nm = q("SELECT name FROM c_characters WHERE id=?", (cid,)) if chara_ready_tables() else []
    if not nm:
        return {"ok": False, "error": "そのキャラは見つかりません"}
    name = nm[0]["name"]
    man = q("SELECT lora, strength, trigger FROM c_lora WHERE character_id=?", (cid,))
    known = q("SELECT name, COUNT(DISTINCT image_id) AS n FROM loras GROUP BY name ORDER BY n DESC LIMIT 400")
    return {"ok": True, "name": name, "manual": man[0] if man else None, "auto": infer_lora(name),
            "effective": character_lora(name), "known": known}


def api_chara_lora_set(body: dict) -> dict:
    err = _need_chara()
    if err:
        return err
    cid = int(body.get("id") or 0)
    if not q("SELECT 1 FROM c_characters WHERE id=?", (cid,)):
        return {"ok": False, "error": "そのキャラは見つかりません"}
    with STATE.wlock:
        if body.get("reset"):
            STATE.con.execute("DELETE FROM c_lora WHERE character_id=?", (cid,))
        else:
            lora = str(body.get("lora") or "").strip() or None
            try:
                st = float(body.get("strength")) if str(body.get("strength") or "").strip() else 1.0
            except ValueError:
                return {"ok": False, "error": "強さは数で入れてください（例: 0.8）"}
            trig = ", ".join(_split_words(body.get("trigger")))
            STATE.con.execute("INSERT OR REPLACE INTO c_lora(character_id, lora, strength, trigger, updated_at) "
                              "VALUES(?,?,?,?,?)", (cid, lora, st, trig, time.time()))
        STATE.con.commit()
    _LORA_CACHE.pop(cid, None)
    return dict(api_chara_lora_get(cid), ok=True)


# --- ワークフローの LoRA を入れ替える ---------------------------------------

LOADER_LORA_KEYS = {"LoraLoader": ("lora_name", ("strength_model", "strength_clip")),
                    "LoraLoaderModelOnly": ("lora_name", ("strength_model",)),
                    "LoraLoader|pysssss": ("lora_name", ("strength_model", "strength_clip"))}


def lora_uses(prompt: dict) -> list:
    """ワークフローにある LoRA。[{node, kind: "loader"/"power", key, name, on}]"""
    out = []
    for nid, node in prompt.items():
        if not isinstance(node, dict):
            continue
        ct = str(node.get("class_type", ""))
        inputs = node.get("inputs") or {}
        if ct in LOADER_LORA_KEYS:
            nk, sks = LOADER_LORA_KEYS[ct]
            if isinstance(inputs.get(nk), str):
                on = any(isinstance(inputs.get(k), (int, float)) and inputs.get(k) != 0 for k in sks)
                out.append({"node": str(nid), "kind": "loader", "key": nk, "name": inputs[nk], "on": on,
                            "class_type": ct})
        elif is_power_lora(ct):
            for k, v in power_entries(inputs):
                out.append({"node": str(nid), "kind": "power", "key": k, "name": v["lora"],
                            "on": bool(v.get("on")), "class_type": ct})
    return out


def _model_loader(prompt: dict):
    """サンプラの model をさかのぼって、モデルを読み込むノードを探す。(番号, class) か None。"""
    for root in Tracer(prompt).roots():
        link = (prompt[root].get("inputs") or {}).get("model")
        seen = set()
        while is_link(link) and str(link[0]) not in seen:
            nid = str(link[0])
            seen.add(nid)
            node = prompt.get(nid) or {}
            ct = str(node.get("class_type", ""))
            inputs = node.get("inputs") or {}
            if ct in CKPT_CLASSES or ("loader" in ct.lower() and ("ckpt_name" in inputs or "unet_name" in inputs)):
                return nid, ct
            link = inputs.get("model")
    return None


def _clip_loader(prompt: dict, model_loader: str, ct: str):
    """LoRA の clip に入れるもの。チェックポイントなら その出口 1、別の CLIP Loader ならそれ。"""
    if "checkpoint" in ct.lower():
        return [model_loader, 1]
    found = [str(n) for n, nd in prompt.items() if isinstance(nd, dict) and ":" not in str(n)
             and "cliploader" in str(nd.get("class_type", "")).lower()]
    return [found[0], 0] if len(found) == 1 else None


def plan_lora_swap(prompt: dict, src: dict, dst: dict, new_id_floor: int = 0) -> dict:
    """差し替え元の子の LoRA を、差し替え先の子の LoRA に入れ替える。prompt は書き換える。
    戻り値 {"changes": [人向けの説明], "ui": [画面用ワークフローへの写し], "warning": 文 or None}"""
    out = {"changes": [], "ui": [], "warning": None}
    uses = lora_uses(prompt)
    sk, dk = lora_key(src.get("lora")), lora_key(dst.get("lora"))
    if sk and sk == dk:
        return out                                   # 同じ LoRA の子どうし
    src_hits = [u for u in uses if sk and lora_key(u["name"]) == sk]
    dst_hits = [u for u in uses if dk and lora_key(u["name"]) == dk]
    st = float(dst.get("strength") or 1.0)

    def set_loader(u, name=None, strength=None):
        node = prompt[u["node"]]["inputs"]
        nk, sks = LOADER_LORA_KEYS[u["class_type"]]
        if name is not None:
            out["ui"].append({"op": "set", "node": u["node"], "key": nk, "before": node[nk], "after": name})
            node[nk] = name
        if strength is not None:
            for k in sks:
                if k in node and not is_link(node[k]):
                    out["ui"].append({"op": "set", "node": u["node"], "key": k, "before": node[k], "after": strength})
                    node[k] = strength

    def set_power(u, **kv):
        v = prompt[u["node"]]["inputs"][u["key"]]
        v.update(kv)
        out["ui"].append({"op": "power", "node": u["node"], "key": u["key"], "lora": u["name"], "set": dict(kv)})

    def off(u):
        if u["kind"] == "loader":
            set_loader(u, strength=0)
        else:
            set_power(u, on=False)
        out["changes"].append(f"止める: {lora_key(u['name'])}")

    if not dk:
        for u in src_hits:
            off(u)
        return out
    if dst_hits:
        for u in dst_hits:
            if not u["on"]:
                if u["kind"] == "loader":
                    set_loader(u, strength=st)
                else:
                    set_power(u, on=True, strength=st)
                out["changes"].append(f"入れる: {lora_key(u['name'])}（{st:g}）")
        for u in src_hits:
            off(u)
        return out
    if src_hits:
        u = src_hits[0]
        if u["kind"] == "loader":
            set_loader(u, name=dst["lora"], strength=st)
        else:
            set_power(u, lora=dst["lora"], strength=st, on=True)
        out["changes"].append(f"入れ替え: {lora_key(u['name'])} → {lora_key(dst['lora'])}（{st:g}）")
        for u2 in src_hits[1:]:
            off(u2)
        return out
    # 元の絵に、差し替え元の子の LoRA が無い → 足す
    power = [str(n) for n, nd in prompt.items() if isinstance(nd, dict) and ":" not in str(n)
             and is_power_lora(nd.get("class_type", ""))]
    if power:
        nid = power[0]
        inputs = prompt[nid]["inputs"]
        k = 1 + max([int(_POWER_KEY.match(x).group(1)) for x in inputs if _POWER_KEY.match(str(x))] or [0])
        inputs[f"lora_{k}"] = {"on": True, "lora": dst["lora"], "strength": st}
        out["ui"].append({"op": "power_add", "node": nid, "key": f"lora_{k}", "lora": dst["lora"], "strength": st})
        out["changes"].append(f"足す: {lora_key(dst['lora'])}（{st:g}）")
        return out
    ml = _model_loader(prompt)
    if not ml or ":" in ml[0]:
        out["warning"] = ("LoRA を足せる場所が見つかりませんでした（モデルの読み込みがサブグラフの中か、たどれません）。"
                          "LoRA は入れずに投入します")
        return out
    loader, ct = ml
    clip = _clip_loader(prompt, loader, ct)
    ids = [int(x) for x in prompt if str(x).isdigit()]
    new = str(max(ids + [new_id_floor]) + 1)
    if clip:
        node = {"class_type": "LoraLoader", "_meta": {"title": "LoRA（想起が足した）"},
                "inputs": {"lora_name": dst["lora"], "strength_model": st, "strength_clip": st,
                           "model": [loader, 0], "clip": list(clip)}}
    else:
        node = {"class_type": "LoraLoaderModelOnly", "_meta": {"title": "LoRA（想起が足した）"},
                "inputs": {"lora_name": dst["lora"], "strength_model": st, "model": [loader, 0]}}
    for nid2, nd in prompt.items():
        for k, v in (nd.get("inputs") or {}).items() if isinstance(nd, dict) else ():
            if is_link(v) and str(v[0]) == loader and int(v[1]) == 0:
                nd["inputs"][k] = [new, 0]
            elif clip and is_link(v) and str(v[0]) == str(clip[0]) and int(v[1]) == int(clip[1]):
                nd["inputs"][k] = [new, 1]
    prompt[new] = node
    out["ui"].append({"op": "insert_lora", "node": new, "after": loader, "clip": clip,
                      "class_type": node["class_type"],
                      "values": [dst["lora"], st, st] if clip else [dst["lora"], st]})
    out["changes"].append(f"足す: {lora_key(dst['lora'])}（{st:g}）をモデルのすぐ後ろに")
    return out


# --------------------------------------------------------------------------
# 画面用ワークフロー — 差し替え・保存名・seed を反映する
# --------------------------------------------------------------------------

CONTROL_VALUES = ("fixed", "increment", "decrement", "randomize")
WIDGET_TYPES = {"INT", "FLOAT", "STRING", "BOOLEAN", "COMBO"}
# 古い画面用ワークフロー（ウィジェットの名前が書かれていない形）のための、よく使うノードの並び
KNOWN_WIDGETS = {
    "LoraLoader": ["lora_name", "strength_model", "strength_clip"],
    "LoraLoaderModelOnly": ["lora_name", "strength_model"],
    "CheckpointLoaderSimple": ["ckpt_name"],
    "CLIPTextEncode": ["text"],
    "SaveImage": ["filename_prefix"],
    "LoadImage": ["image", "upload"],
    "KSampler": ["seed", "~", "steps", "cfg", "sampler_name", "scheduler", "denoise"],
}


class UIGraph:
    """画面用ワークフローを、API 形式のノード番号と欄の名前で書き換える道具。

    - 値は widgets_values（並び順）と widgets_values_named（名前つき）の両方に入れる
    - サブグラフの中のノード（"459:458"）は、その欄がサブグラフの入口から来ていれば
      外側のノード（459）の値を直す（seed など）。中のノードの値も一緒に直す
    - unlink=True なら、その欄に入っている線を外してから値を入れる（線でつながった保存名）"""

    def __init__(self, g: dict):
        self.g = g
        self.subs = {sg.get("id"): sg for sg in (g.get("definitions") or {}).get("subgraphs", [])
                     if isinstance(sg, dict)}

    @staticmethod
    def _links(container) -> dict:
        out = {}
        for l in container.get("links") or []:
            if isinstance(l, dict):
                out[l.get("id")] = (l.get("origin_id"), l.get("origin_slot"),
                                    l.get("target_id"), l.get("target_slot"))
            elif isinstance(l, list) and len(l) >= 5:
                out[l[0]] = (l[1], l[2], l[3], l[4])
        return out

    @staticmethod
    def _find(nodes, nid):
        for nd in nodes or []:
            if isinstance(nd, dict) and str(nd.get("id")) == str(nid):
                return nd
        return None

    def widget_names(self, nd) -> list | None:
        """widgets_values の並びに対応する欄の名前（control_after_generate は "~"）。"""
        wv = nd.get("widgets_values")
        if not isinstance(wv, list):
            return None
        if nd.get("type") in self.subs:
            sg = self.subs[nd["type"]]
            names = [i.get("name") for i in sg.get("inputs", [])
                     if str(i.get("type")) in WIDGET_TYPES or isinstance(i.get("type"), list)]
            return names if len(names) == len(wv) else None
        names = [i.get("name") for i in nd.get("inputs", []) or [] if i.get("widget")]
        if not names:
            named = nd.get("widgets_values_named")
            if isinstance(named, dict) and len(named) == len(wv):
                return list(named.keys())
            known = KNOWN_WIDGETS.get(nd.get("type"))
            if known and len(known) == len(wv):
                return list(known)
            if known and "~" in known and len(known) - 1 == len(wv):
                return [k for k in known if k != "~"]
            return None
        out, vi = [], 0
        for n in names:
            if vi >= len(wv):
                return None
            out.append(n)
            vi += 1
            if (vi < len(wv) and wv[vi] in CONTROL_VALUES and isinstance(wv[vi - 1], (int, float))
                    and not isinstance(wv[vi - 1], bool)):
                out.append("~")
                vi += 1
        return out if vi == len(wv) else None

    def _unlink(self, container, nd, key) -> None:
        for inp in nd.get("inputs", []) or []:
            if inp.get("name") != key or inp.get("link") is None:
                continue
            lid = inp["link"]
            inp["link"] = None
            links = container.get("links") or []
            src = None
            for l in list(links):
                if (isinstance(l, dict) and l.get("id") == lid) or (isinstance(l, list) and l and l[0] == lid):
                    src = (l.get("origin_id"), l.get("origin_slot")) if isinstance(l, dict) else (l[1], l[2])
                    links.remove(l)
            if src:
                o = self._find(container.get("nodes"), src[0])
                if o:
                    outs = o.get("outputs") or []
                    if 0 <= int(src[1]) < len(outs) and isinstance(outs[int(src[1])].get("links"), list):
                        outs[int(src[1])]["links"] = [x for x in outs[int(src[1])]["links"] if x != lid]

    def _set_on(self, nd, key, value, before=None) -> bool:
        hit = False
        named = nd.get("widgets_values_named")
        if isinstance(named, dict) and key in named:
            named[key] = value
            hit = True
        wv = nd.get("widgets_values")
        if isinstance(wv, dict) and key in wv:
            wv[key] = value
            return True
        if isinstance(wv, list):
            names = self.widget_names(nd)
            if names and key in names:
                wv[names.index(key)] = value
                return True
            if before is not None:
                for i, v in enumerate(wv):
                    if v == before and type(v) is type(before):
                        wv[i] = value
                        return True
        return hit

    def set(self, api_id, key, value, before=None, unlink=False) -> bool:
        parts = str(api_id).split(":")
        container, nd = self.g, self._find(self.g.get("nodes"), parts[0])
        chain = [(container, nd)]
        for p in parts[1:]:
            if not nd or nd.get("type") not in self.subs:
                return False
            container = self.subs[nd["type"]]
            nd = self._find(container.get("nodes"), p)
            chain.append((container, nd))
        if not nd:
            return False
        return self._set_chain(chain, key, value, before, unlink)

    def _set_chain(self, chain, key, value, before, unlink) -> bool:
        container, nd = chain[-1]
        ok = False
        if len(chain) > 1:
            # サブグラフの入口から来ている欄なら、外側のノードの値を直す
            lt = self._links(container)
            for inp in nd.get("inputs", []) or []:
                if inp.get("name") != key or inp.get("link") is None:
                    continue
                o = lt.get(inp["link"])
                if o and o[0] == -10:
                    sg_inputs = container.get("inputs") or []
                    if 0 <= int(o[1]) < len(sg_inputs):
                        outer_key = sg_inputs[int(o[1])].get("name")
                        ok = self._set_chain(chain[:-1], outer_key, value, before, unlink) or ok
                    if not unlink:
                        self._set_on(nd, key, value, before)
                        return ok
        if unlink:
            self._unlink(container, nd, key)
        return self._set_on(nd, key, value, before) or ok

    # --- LoRA（plan_lora_swap の写し） -----------------------------------------
    @staticmethod
    def _power_dicts(nd) -> list:
        wv = nd.get("widgets_values")
        if not isinstance(wv, list):
            return []
        return [i for i, v in enumerate(wv) if isinstance(v, dict) and "lora" in v and "on" in v]

    def power_set(self, nid, key, lora, values: dict) -> bool:
        nd = self._find(self.g.get("nodes"), nid)
        if not nd:
            return False
        idx = self._power_dicts(nd)
        m = _POWER_KEY.match(str(key))
        pos = None
        if m and 1 <= int(m.group(1)) <= len(idx) and \
                lora_key(nd["widgets_values"][idx[int(m.group(1)) - 1]].get("lora")) == lora_key(lora):
            pos = idx[int(m.group(1)) - 1]
        if pos is None:
            pos = next((i for i in idx if lora_key(nd["widgets_values"][i].get("lora")) == lora_key(lora)), None)
        if pos is None:
            return False
        nd["widgets_values"][pos].update(values)
        named = nd.get("widgets_values_named")
        if isinstance(named, dict) and isinstance(named.get(key), dict):
            named[key].update(values)
        return True

    def power_add(self, nid, key, lora, strength) -> bool:
        nd = self._find(self.g.get("nodes"), nid)
        wv = nd.get("widgets_values") if nd else None
        if not isinstance(wv, list):
            return False
        entry = {"on": True, "lora": lora, "strength": strength, "strengthTwo": None}
        idx = self._power_dicts(nd)
        if idx:
            at = idx[-1] + 1
        else:
            at = next((i + 1 for i, v in enumerate(wv) if isinstance(v, dict)
                       and v.get("type") == "PowerLoraLoaderHeaderWidget"), len(wv))
        wv.insert(at, entry)
        named = nd.get("widgets_values_named")
        if isinstance(named, dict):
            named[key] = dict(entry)
        return True

    def _links_list(self):
        return self.g.setdefault("links", [])

    def _next_link_id(self) -> int:
        ids = [l[0] if isinstance(l, list) else l.get("id") for l in self._links_list()]
        return max([int(x) for x in ids if isinstance(x, int)] + [int(self.g.get("last_link_id") or 0)]) + 1

    def _move_origin(self, src_id, src_slot, new_id, new_slot) -> list:
        """src_id の出口 src_slot から出ている線を、new_id の出口 new_slot から出るように付け替える。"""
        moved = []
        for l in self._links_list():
            if isinstance(l, list) and len(l) >= 5 and str(l[1]) == str(src_id) and int(l[2]) == int(src_slot):
                l[1], l[2] = new_id, new_slot
                moved.append(l[0])
            elif isinstance(l, dict) and str(l.get("origin_id")) == str(src_id) and int(l.get("origin_slot")) == int(src_slot):
                l["origin_id"], l["origin_slot"] = new_id, new_slot
                moved.append(l.get("id"))
        src = self._find(self.g.get("nodes"), src_id)
        if src:
            outs = src.get("outputs") or []
            if 0 <= int(src_slot) < len(outs) and isinstance(outs[int(src_slot)].get("links"), list):
                outs[int(src_slot)]["links"] = [x for x in outs[int(src_slot)]["links"] if x not in moved]
        return moved

    def insert_lora(self, new_id, after, clip, class_type, values) -> bool:
        """モデルを読み込むノードのすぐ後ろに LoRA のノードを足し、線を付け替える。"""
        nodes = self.g.get("nodes")
        L = self._find(nodes, after)
        if not L or self._find(nodes, new_id):
            return False
        nid = int(new_id)
        new = {"id": nid, "type": class_type, "pos": [], "size": [315, 126 if clip else 82], "flags": {},
               "order": int(L.get("order") or 0) + 1, "mode": 0, "inputs": [], "outputs": [],
               "title": "LoRA（想起が足した）",
               "properties": {"Node name for S&R": class_type}, "widgets_values": list(values)}
        try:
            x, y = (L.get("pos") or [0, 0])[:2] if isinstance(L.get("pos"), list) else \
                (L["pos"].get("0", 0), L["pos"].get("1", 0))
            h = (L.get("size") or [0, 100])[1] if isinstance(L.get("size"), list) else 100
            new["pos"] = [x, y + h + 60]
        except Exception:
            new["pos"] = [0, 0]
        wires = [("model", "MODEL", [after, 0], 0)]
        if clip:
            wires.append(("clip", "CLIP", [str(clip[0]), int(clip[1])], 1))
        for name, typ, (sid, sslot), slot in wires:
            moved = self._move_origin(sid, sslot, nid, slot)
            lid = self._next_link_id()
            self._links_list().append([lid, int(sid), int(sslot), nid, slot, typ])
            self.g["last_link_id"] = max(int(self.g.get("last_link_id") or 0), lid)
            src = self._find(nodes, sid)
            if src:
                outs = src.setdefault("outputs", [])
                while len(outs) <= int(sslot):
                    outs.append({"name": typ, "type": typ, "links": []})
                outs[int(sslot)].setdefault("links", [])
                if outs[int(sslot)]["links"] is None:
                    outs[int(sslot)]["links"] = []
                outs[int(sslot)]["links"].append(lid)
            new["inputs"].append({"name": name, "type": typ, "link": lid})
            new["outputs"].append({"name": typ, "type": typ, "links": moved, "slot_index": slot})
        nodes.append(new)
        self.g["last_node_id"] = max(int(self.g.get("last_node_id") or 0), nid)
        return True

    def apply_ops(self, ops) -> None:
        for o in ops or []:
            try:
                if o["op"] == "set":
                    self.set(o["node"], o["key"], o["after"], before=o.get("before"))
                elif o["op"] == "power":
                    self.power_set(o["node"], o["key"], o["lora"], o["set"])
                elif o["op"] == "power_add":
                    self.power_add(o["node"], o["key"], o["lora"], o["strength"])
                elif o["op"] == "insert_lora":
                    self.insert_lora(o["node"], o["after"], o.get("clip"), o["class_type"], o["values"])
            except Exception:
                continue

    def max_node_id(self) -> int:
        ids = [nd.get("id") for nd in self.g.get("nodes") or [] if isinstance(nd, dict)]
        return max([int(x) for x in ids if isinstance(x, int)] + [int(self.g.get("last_node_id") or 0)])

    def swap_strings(self, swaps: dict) -> None:
        """同じ文字列を探して置き換える（番号で見つからなかったときの予備）。"""
        def walk(nodes):
            for nd in nodes or []:
                for k in ("widgets_values", "widgets_values_named"):
                    wv = nd.get(k)
                    items = list(enumerate(wv)) if isinstance(wv, list) else \
                        list(wv.items()) if isinstance(wv, dict) else []
                    for i, v in items:
                        if isinstance(v, str) and v in swaps:
                            wv[i] = swaps[v]
        walk(self.g.get("nodes"))
        for sg in self.subs.values():
            walk(sg.get("nodes"))


def ui_build(ui_json: str, text_edits=None, node_changes=None, ops=None) -> str:
    """画面用ワークフローに、API 側で変えたことを写す。

    プロンプト・保存名・seed・着替工房の番号を、同じ番号のノードの同じ欄で置き換える
    （画面側の保存名は %date:…% のままなので、API 側の値とは一致しないため）。
    番号で見つからないプロンプトは、同じ文字列を探して置き換える。"""
    if not ui_json:
        return ui_json
    try:
        g = json.loads(ui_json)
    except Exception:
        return ui_json
    G = UIGraph(g)
    G.apply_ops(ops)
    swaps = {}
    for e in text_edits or []:
        if e.get("before") == e.get("after"):
            continue
        if not G.set(e.get("node"), e.get("key"), e.get("after"), before=e.get("before")):
            if isinstance(e.get("before"), str):
                swaps[e["before"]] = e["after"]
    if swaps:
        G.swap_strings(swaps)
    for c in node_changes or []:
        kind = c.get("kind")
        new = c.get("ui_after") if kind == "save" else c.get("after")
        if new is None:
            new = c.get("after")
        before = c.get("before")
        ok = G.set(c.get("node"), c.get("key"), new, before=before if not is_link(before) else None,
                   unlink=bool(c.get("linked")))
        if not ok and kind == "save":
            # 名前で決まらない古い形: %date:…% や目印の入った値を探す
            nd = G._find(g.get("nodes"), c.get("node"))
            wv = nd.get("widgets_values") if nd else None
            if isinstance(wv, list):
                for i, v in enumerate(wv):
                    if isinstance(v, str) and ("%date:" in v or (c.get("marker") and c["marker"] in v)):
                        wv[i] = new
                        break
    return json.dumps(g, ensure_ascii=False)


# --------------------------------------------------------------------------
# 投入の準備 — 普通の投入・差し替え・服だけ・ComfyUI で開く、すべてここを通る
# --------------------------------------------------------------------------

def save_name_for(image_id: int, swapped_to: str | None = None, src: str | None = None) -> list:
    """保存名に入れる子の名前（左から順）。差し替えたときは、その子の名前だけ入れ替える。"""
    names = image_characters(image_id, order="lr")
    if swapped_to:
        if src and src in names:
            names = [swapped_to if n == src else n for n in names]
        elif names:
            names = [swapped_to] + names[1:] if len(names) == 1 else names + [swapped_to]
        else:
            names = [swapped_to]
    return list(dict.fromkeys(n for n in names if n))


def prepare(image_id: int, body: dict, preview: bool = False) -> dict:
    rows = q("SELECT prompt_json, workflow_json, filename FROM images WHERE id=?", (image_id,))
    if not rows:
        return {"ok": False, "error": "画像が見つかりません"}
    row = rows[0]
    if not row["prompt_json"]:
        return {"ok": False, "error": "この画像には API 形式ワークフローがありません"}
    to = str(body.get("to") or "").strip() or None
    keep = bool(body.get("keep_char"))
    outfit = body.get("outfit")
    if isinstance(outfit, str):
        outfit = [w.strip() for w in outfit.replace("\n", ",").split(",") if w.strip()]
    if outfit is not None and not isinstance(outfit, list):
        outfit = None
    outfit_name = str(body.get("outfit_name") or "").strip() or None
    strength = "light" if body.get("strength") == "light" else "full"
    chars = image_characters(image_id)
    child = str(body.get("child") or "").strip() or None
    src = child if child and child in chars else (chars[0] if chars else None)
    out = {"ok": True, "edits": [], "from": src, "to": to or src, "filename": row["filename"],
           "characters": image_characters(image_id, order="lr")}
    node_changes = []
    base = json.loads(row["prompt_json"])
    rd0 = read_prompts(base, row["filename"])
    # 文章で書いたプロンプト（Qwen-Image 2.1 など）は語を入れ替えない。参照画像の枠で替える
    prose = bool(rd0["prose"] or looks_like_prose(rd0["positive"]))
    out["prose"] = prose

    # LoRA: 差し替え元の子の LoRA とトリガー語を、差し替え先の子のものに入れ替える
    lora_on = bool(to) and not keep and to != src and not prose and body.get("lora", True) is not False
    src_l = character_lora(src) if lora_on else {"lora": None, "trigger": []}
    dst_l = character_lora(to) if lora_on else {"lora": None, "trigger": []}

    if (to or keep or outfit is not None) and not prose:
        r = build_swap(image_id, to or src or "", body.get("remove"), body.get("add"),
                       outfit=outfit, strength=strength, keep_char=keep or not to,
                       outfit_name=outfit_name, child=src,
                       trig_rm=src_l.get("trigger") or [], trig_add=dst_l.get("trigger") or [])
        if not r.get("ok"):
            return r
        prompt = r["prompt"]
        out.update({"edits": r["edits"], "from": r.get("from"), "to": r.get("to"),
                    "to_tags": r.get("to_tags"), "from_tags": r.get("from_tags"),
                    "multi": r.get("multi")})
        swapped = bool(to) and not keep and r.get("from") != r.get("to")
        kigae, outfit_label = r.get("kigae"), r.get("outfit_label") or ""
    else:
        prompt = base
        swapped = bool(prose and to and not keep and to != src)
        if prose and to and not keep and to == src and outfit is None:
            return {"ok": False, "error": f"この画像はすでに「{to}」です。別のキャラを選ぶか、服装を選んでください"}
        kigae, outfit_label = None, ""
        for s in rd0["pos"]:
            if s.get("no"):
                kigae = {"node": s["node"], "no": s["no"], "label": s.get("label") or ""}
                outfit_label = kigae["label"]
                break

    # 参照画像: 文章のプロンプトなら差し替え先の子の絵に（おまかせ）。語の絵は、選んだ枠だけ
    spec = body.get("refs") if isinstance(body.get("refs"), dict) else {}
    if not prose:
        spec = {k: v for k, v in spec.items() if isinstance(v, dict)}     # 語の絵は、選んだ枠だけ替える
    if prose or spec:
        rp = plan_ref_swaps(prompt, image_id, spec, to if (prose and to and not keep) else None, src,
                            outfit if prose else None)
    else:
        rp = {"changes": [], "node_changes": [], "uploads": [], "record": {}, "notes": []}
    node_changes += rp["node_changes"]
    out.update({"ref_changes": rp["changes"], "ref_notes": rp["notes"], "ref_uploads": rp["uploads"]})
    if prose and (to or keep or outfit is not None) and not rp["changes"]:
        msg = "文章で書いたプロンプトなので、語の入れ替えはしません。参照画像の枠で、替える絵を選んでください"
        return {"ok": False, "error": msg + ("（" + "／".join(rp["notes"]) + "）" if rp["notes"] else ""),
                "prose": True, "ref_notes": rp["notes"]}

    ui_ops = []
    if lora_on and swapped and (src_l.get("lora") or dst_l.get("lora")):
        try:
            floor = UIGraph(json.loads(row["workflow_json"])).max_node_id() if row["workflow_json"] else 0
        except Exception:
            floor = 0
        lp = plan_lora_swap(prompt, src_l, dst_l, new_id_floor=floor)
        ui_ops += lp["ui"]
        out["lora"] = {"from": src_l, "to": dst_l, "changes": lp["changes"], "warning": lp["warning"]}

    # 着替工房の専用ノード: その絵の服の行だけ出し直す
    if kigae:
        inputs = prompt[kigae["node"]]["inputs"]
        for k, v in (("服の出し方", "番号の行だけ"), ("番号", int(kigae["no"]))):
            if k in inputs and not is_link(inputs[k]) and inputs[k] != v:
                node_changes.append({"node": kigae["node"], "key": k, "before": inputs[k],
                                     "after": v, "kind": "value"})
                inputs[k] = v
        out["kigae"] = kigae

    # 保存名
    tpl_on = body.get("template", body.get("today", True))
    save_changes = []
    if tpl_on and has_save_prefix(prompt):
        name = str(body.get("save_name") or "").strip() or None
        if not name:
            names = save_name_for(image_id, to if swapped else None, out.get("from"))
            name = "と".join(names) if names else None
        if not name:
            out["need_name"] = True
            out["candidates"] = chars
            if not preview:
                out["ok"] = False
                out["error"] = "保存名に入れるキャラの名前が決まっていません"
                return out
            name = "（名前）"
        save_changes = apply_save_template(prompt, name, chars + ([to] if to else []),
                                           outfit=outfit_label)
        out["save_name"] = name
    out["prompt"] = prompt
    out["save_changes"] = save_changes
    out["node_changes"] = node_changes
    out["ui_ops"] = ui_ops
    out["ui"] = row["workflow_json"]
    stem = Path(row["filename"]).stem
    out["stem"] = f"{stem}_{out['to']}" if swapped and out.get("to") else stem
    out["image_id"] = image_id
    # 差し替えの記録（できた PNG に souki として残る）
    rec = {"v": 1, "app": f"{APP_NAME} {VERSION}", "at": int(time.time()),
           "source": image_record(image_id)}
    if swapped:
        rec["from"], rec["to"] = out.get("from"), out.get("to")
    elif out.get("from"):
        rec["to"] = out.get("from")
    if outfit is not None:
        rec["outfit"] = {"name": outfit_name or outfit_label or None, "words": outfit}
    if out.get("lora") and out["lora"]["changes"]:
        rec["lora"] = {"from": src_l.get("lora"), "to": dst_l.get("lora")}
    if rp["record"]:
        rec["refs"] = rp["record"]
    out["record"] = rec
    return out


def _ui_for(P: dict, seed_changes=()) -> str | None:
    if not P.get("ui"):
        return None
    nc = list(P.get("save_changes") or []) + list(P.get("node_changes") or [])
    nc += [{"node": c["node_id"], "key": c["key"], "before": c["current"], "after": c["new"],
            "kind": "seed"} for c in seed_changes]
    return ui_build(P["ui"], P.get("edits"), nc, ops=P.get("ui_ops"))


def restore_refs(P: dict) -> list:
    """参照画像が ComfyUI の input から消えていたら、控えから戻す（/upload/image）。"""
    prompt, iid = P.get("prompt") or {}, P.get("image_id")
    refs = find_ref_images(prompt)
    if not refs or not iid:
        return []
    try:
        capture_refs(STATE.cfg, STATE.comfy.base, [iid])     # 控えがまだなら、今あるうちに取る
    except Exception:
        pass
    kept = {r["filename"]: r for r in image_refs(iid)}
    out = []
    for r in refs:
        if STATE.comfy.has_input(r["file"]) is not False:
            continue
        k = kept.get(r["file"])
        if not k or not k["kept"]:
            out.append({"slot": r["slot"], "file": r["file"], "ok": False,
                        "error": "ComfyUI の input に無く、控えもありません"})
            continue
        u = STATE.comfy.upload_image(r["file"], ref_file_path(k["sha"], k["ext"]).read_bytes())
        if u.get("ok"):
            sub, fn = _split_input_name(r["file"])
            got = (u.get("subfolder") + "/" if u.get("subfolder") else "") + (u.get("name") or fn)
            if got != r["file"].replace("\\", "/"):
                prompt[r["node"]]["inputs"][r["key"]] = got
        out.append({"slot": r["slot"], "file": r["file"], "ok": bool(u.get("ok")),
                    "error": u.get("error")})
    if any(x["ok"] for x in out):
        VALIDATE_CACHE.pop(iid, None)
        STATE.comfy.object_info(force=True)
    return out


def open_prepared(P: dict) -> dict:
    """準備したワークフローを ComfyUI の画面に開く。受け口が無ければ一覧に保存する。"""
    P["ref_sent"] = ensure_ref_uploads(P)
    P["restored"] = restore_refs(P)
    ui = _ui_for(P)
    data = {"workflow": json.loads(ui), "name": P["stem"]} if ui else \
        {"api": P["prompt"], "name": P["stem"]}
    r = STATE.comfy.open_in_ui(data)
    if r.get("ok"):
        return {"ok": True, "how": "bridge", "clients": r["clients"], "name": P["stem"]}
    if r.get("no_bridge"):
        out = {"ok": False, "no_bridge": True, "error": "ComfyUI に想起の受け口が入っていません"}
        if ui:
            out["saved"] = save_workflow_to_comfy(P["stem"], ui)
        return out
    return {"ok": False, "error": r.get("error") or "ComfyUI の画面に開けませんでした"}


def run_submit(body: dict) -> dict:
    """投入する（普通の投入も差し替えも）。画面用のワークフローも一緒に送る。"""
    import copy
    iid = int(body.get("image_id") or body.get("id"))
    P = prepare(iid, body)
    if not P.get("ok"):
        return P
    mode = body.get("seed_mode", "random")
    fixed = body.get("seed_value")
    fixed = int(fixed) if str(fixed or "").strip().isdigit() else None
    batch = 1 if mode == "same" else max(1, min(int(body.get("batch", 1) or 1), 20))
    front = bool(body.get("front"))
    P["ref_sent"] = ensure_ref_uploads(P)      # 差し替えた参照画像を ComfyUI へ
    restored = restore_refs(P)
    results, all_changes = [], []
    for n in range(batch):
        pr = copy.deepcopy(P["prompt"])
        pr, changed = apply_seed(pr, mode, fixed)
        all_changes += changed
        ui = _ui_for(P, changed)
        extra = {"workflow": json.loads(ui)} if ui else {}
        if P.get("record"):
            extra["souki"] = P["record"]          # どの絵から・誰に・どの服で（台帳でつなぐ）
        res = STATE.comfy.submit(pr, extra_pnginfo=extra or None, front=front)
        results.append(res)
        if not res["ok"]:
            break
    out = {"ok": all(r["ok"] for r in results), "submitted": sum(1 for r in results if r["ok"]),
           "seed_changes": all_changes, "results": results,
           "save_changes": P["save_changes"], "save_name": P.get("save_name"),
           "edits": P["edits"], "from": P.get("from"), "to": P.get("to"), "source": P["filename"],
           "restored": restored, "kigae": P.get("kigae"), "lora": P.get("lora"),
           "ref_changes": P.get("ref_changes"), "ref_sent": P.get("ref_sent")}
    if any(r.get("timeout") for r in results):
        out["timeout"] = True
    if body.get("open_workflow"):       # 受け付けられなかったときも、画面で直せるように開く
        out["workflow"] = open_prepared(P)
    return out


def api_swap_batch(body: dict) -> dict:
    """まとめて差し替え: 差し替え先を何人か選んで、1 人ずつ投入する。
    outfit_mode: "keep"（全員元の絵のまま）/ "usual"（それぞれのいつもの服）/ "same"（全員同じ登録服）
    same_seed: 全員同じ seed（同じ構図のまま見比べる）。参照画像の枠の指定（refs）は全員に同じく効く。"""
    iid = int(body.get("image_id") or 0)
    targets = list(dict.fromkeys(str(t).strip() for t in (body.get("targets") or []) if str(t).strip()))
    if not targets:
        return {"ok": False, "error": "差し替え先を選んでください"}
    if len(targets) > 30:
        return {"ok": False, "error": "一度に選べるのは 30 人までです"}
    mode = str(body.get("outfit_mode") or "keep")
    same_outfit = body.get("outfit")
    if mode == "same" and not same_outfit:
        return {"ok": False, "error": "全員に着せる服を選んでください"}
    seed_mode = body.get("seed_mode", "random")
    shared = None
    if body.get("same_seed", True):
        if seed_mode == "fixed" and str(body.get("seed_value") or "").strip().isdigit():
            shared = int(body["seed_value"])
        elif seed_mode != "same":
            shared = random.randint(0, 2**63 - 1)
    results = []
    for t in targets:
        b = {k: v for k, v in body.items() if k not in ("targets", "outfit_mode", "same_seed")}
        b.update({"image_id": iid, "to": t, "batch": 1, "open_workflow": False})
        note = None
        b.pop("outfit", None)
        b.pop("outfit_name", None)
        if mode == "usual":
            u = usual_outfits(t, 1)
            if u:
                b["outfit"] = u[0]["words"]
            else:
                note = "いつもの服が分からないので、服は元の絵のまま"
        elif mode == "same":
            b["outfit"] = same_outfit
            if body.get("outfit_name"):
                b["outfit_name"] = body["outfit_name"]
        if body.get("same_seed", True):
            if shared is None:
                b["seed_mode"] = "same"
            else:
                b["seed_mode"], b["seed_value"] = "fixed", str(shared)
        r = run_submit(b)
        err = r.get("error")
        if not r.get("ok") and not err:
            bad = next((x for x in (r.get("results") or []) if not x.get("ok")), {})
            det = bad.get("detail") or {}
            err = (det.get("error") or {}).get("message") if isinstance(det.get("error"), dict) else det.get("raw")
        results.append({"to": t, "ok": bool(r.get("ok")), "error": err, "note": note,
                        "save_name": r.get("save_name"),
                        "seed": [c["new"] for c in (r.get("seed_changes") or [])][:1],
                        "lora": (r.get("lora") or {}).get("changes"),
                        "refs": [c["to"] for c in (r.get("ref_changes") or [])]})
    return {"ok": all(x["ok"] for x in results), "submitted": sum(1 for x in results if x["ok"]),
            "results": results, "seed": shared}


def _preview_out(P: dict) -> dict:
    P = dict(P)
    for k in ("prompt", "ui", "ref_uploads", "ui_ops", "record"):
        P.pop(k, None)
    return P


def api_characters() -> dict:
    # キャラがまだいない台帳でも、画面を壊さないよう空で返す。
    # 名前と枚数だけ返す。特徴の算出は重いので、差し替えの下見のときだけ行う。
    if not chara_ok() or not chara_ready_tables():
        return {"characters": []}
    rows = q("SELECT c.name, COUNT(DISTINCT i.image_id) AS n "
             "FROM c_characters c JOIN c_assign a ON a.character_id=c.id "
             "AND a.state IN ('confirmed','auto') JOIN c_instances i ON i.id=a.instance_id "
             "GROUP BY c.id ORDER BY n DESC")
    return {"characters": rows}


def api_set_traits(body: dict) -> dict:
    err = _need_chara()
    if err:
        return err
    name = str(body.get("name") or "").strip()
    row = q("SELECT id FROM c_characters WHERE name=?", (name,))
    if not row:
        return {"ok": False, "error": "そのキャラは見つかりません"}
    tags = body.get("tags")
    r = api_chara_action({"kind": "words", "id": row[0]["id"], "words": tags})
    _TRAITS_CACHE.pop(name, None)
    return {"ok": r.get("ok", False), "name": name, "tags": identity_tags(name)["tags"],
            "error": r.get("error")}


def maintenance() -> None:
    """読み直しのあとの片付け: 読み取り方が新しくなっていれば台帳を読み直し（1 回だけ）、
    参照画像の控えを取る。"""
    try:
        STATE.index_status["reparse"] = {"running": True, "done": 0, "total": 0}

        def prog(done, total):
            STATE.index_status["reparse"].update(done=done, total=total)
        r = reparse_ledger(progress=prog)
        STATE.index_status["reparse"] = dict(r, running=False)
    except Exception as e:
        STATE.index_status["reparse"] = {"running": False, "error": str(e)}
    try:
        capture_refs(STATE.cfg, STATE.comfy.base)
        link_ref_sources()
    except Exception:
        pass


def start_maintenance_bg() -> None:
    def run():
        maintenance()
        # v3.0: 解析の追加分（近所の表・絵から読む特徴）が足りなければ、裏で回す（全件の解析を済ませた人だけ）
        try:
            if chara_ok() and chara_ready_tables():
                CHARA.maybe_auto_analyze()
        except Exception:
            pass
    threading.Thread(target=run, daemon=True, name="souki-maintenance").start()


def start_index_bg(dirs: list[str], full: bool) -> bool:
    def run():
        STATE.index_status.update({"running": True, "done": 0, "total": 0})

        def prog(done, total):
            STATE.index_status["done"] = done
            STATE.index_status["total"] = total

        try:
            st = run_index(dirs, full=full,
                           workers=STATE.cfg.get("scan_workers", 6), progress=prog)
            STATE.index_status["last"] = st
            maintenance()
            # 新しい絵が増えていれば、続けてキャラの解析も回す
            if chara_ok() and (st.get("scanned") or st.get("removed")):
                st["auto_analyze"] = CHARA.maybe_auto_analyze()
                if st.get("removed") and not st["auto_analyze"]:
                    CHARA.ENGINE.invalidate()
                    CHARA.request_engine()
        except Exception as e:
            STATE.index_status["last"] = {"error": str(e)}
        finally:
            STATE.index_status["running"] = False

    if STATE.index_lock.acquire(blocking=False):
        try:
            threading.Thread(target=run, daemon=True).start()
        finally:
            threading.Timer(1.0, STATE.index_lock.release).start()
        return True
    return False        # 続けて押されたとき（1 秒以内）は 1 回にまとめる


PERF: dict = {}
PERF_LOCK = threading.Lock()


def note_perf(path: str, ms: float) -> None:
    """どの要求に何ミリ秒かかったかを控える。遅いと感じたとき、
    推測ではなく数字で原因を絞り込めるようにするため。"""
    key = path.split("?")[0]
    for pre in ("/thumb/", "/head/", "/full/", "/api/detail/", "/api/chara/character/",
                "/api/chara/list", "/api/chara/groups",
                "/api/chara/proposal/", "/api/chara/instance/", "/api/chara/sheet/",
                "/api/chara/similar/", "/swapwf/", "/workflow/", "/api/reveal/"):
        if key.startswith(pre):
            key = pre + "*"
            break
    with PERF_LOCK:
        e = PERF.setdefault(key, {"n": 0, "total": 0.0, "max": 0.0, "last": 0.0})
        e["n"] += 1; e["total"] += ms; e["last"] = ms
        e["max"] = max(e["max"], ms)


class Server(ThreadingHTTPServer):
    """Windows では SO_REUSEADDR を付けると、使用中のポートにも重ねて待ち受けできてしまう。
    それだと二重起動（前の版が動いたまま等）に気付けないので、Windows では付けずに
    SO_EXCLUSIVEADDRUSE で独占する。"""
    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"

    def server_bind(self):
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            try:
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            except OSError:
                pass
        super().server_bind()


class Handler(BaseHTTPRequestHandler):
    server_version = "Souki/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *a):
        pass

    def _send(self, code, body: bytes, ctype="application/json; charset=utf-8",
              extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        # 画像だけキャッシュする。HTML や JSON をキャッシュすると、
        # ファイルを差し替えてもブラウザが古い画面を出し続ける。
        cacheable = ctype.startswith("image/")
        self.send_header("Cache-Control",
                         "max-age=86400" if cacheable else "no-store, must-revalidate")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"))

    def do_GET(self):
        _t0 = time.time()
        try:
            return self._do_GET()
        finally:
            note_perf(unquote(urlparse(self.path).path), (time.time() - _t0) * 1000)

    def _do_GET(self):
        u = urlparse(self.path)
        path = unquote(u.path)
        qs = {k: (v if len(v) > 1 else v[0]) for k, v in parse_qs(u.query).items()}
        try:
            if path in ("/", "/index.html"):
                f = APP_DIR / "ui.html"
                if not f.exists():
                    return self._send(404, "ui.html が見つかりません".encode("utf-8"),
                                      "text/plain; charset=utf-8")
                return self._send(200, page_bytes(f), "text/html; charset=utf-8")

            if path in ("/" + APP_PATH, "/" + APP_PATH + "/"):
                # 専用の窓の入口。台帳へ案内する（窓の名札は、最初に開いた URL で決まる）
                return self._send(302, b"", "text/plain",
                                  {"Location": "/" + ("?" + u.query if u.query else "")})

            if path in ("/chara", "/chara.html"):
                f = APP_DIR / "chara.html"
                if not f.exists():
                    return self._send(404, "chara.html が見つかりません".encode("utf-8"),
                                      "text/plain; charset=utf-8")
                return self._send(200, page_bytes(f), "text/html; charset=utf-8")

            if path in ("/favicon.ico", "/icon/souki.png", "/icon/chara.png"):
                name = {"/favicon.ico": WINDOW_ICON if (APP_DIR / WINDOW_ICON).exists() else "souki.ico", "/icon/souki.png": "souki_256.png",
                        "/icon/chara.png": "chara_256.png"}[path]
                f = APP_DIR / name
                if not f.exists():
                    return self._send(404, b"no icon", "text/plain")
                return self._send(200, f.read_bytes(),
                                  "image/x-icon" if name.endswith(".ico") else "image/png")

            if path in ("/kao", "/kao.html"):
                # 前の版のキャラ画面。新しい画面へ案内する。
                return self._send(302, b"", "text/plain", {"Location": "/chara"})

            if path == "/api/version":
                load_chara()
                return self._json({"version": VERSION,
                                   "chara": CHARA.VERSION if CHARA else None,
                                   "chara_error": CHARA_ERROR})

            if path == "/api/settings":
                return self._json(api_settings())

            if path.startswith("/head/"):
                if not chara_ok():
                    return self._send(404, b"no head", "text/plain")
                iid = int(path.rsplit("/", 1)[1].split(".")[0])
                fp = CHARA.head_path(iid)
                if not fp.exists():
                    return self._send(404, b"no head", "text/plain")
                return self._send(200, fp.read_bytes(), "image/jpeg")

            if path.startswith("/api/chara/"):
                if path == "/api/chara/status":
                    return self._json(api_chara_status())
                if path == "/api/chara/review_summary":
                    if not chara_ok():
                        return self._json({"total": 0, "groups": []})
                    return self._json(CHARA.review_summary(STATE.rcon))
                if path == "/api/chara/counts":
                    if not chara_ok():
                        return self._json({"available": False})
                    return self._json(CHARA.counts(STATE.rcon))
                if path in ("/api/chara/list", "/api/chara/groups"):
                    if not chara_ok():
                        return self._json({"total": 0, "faces": [], "groups": []})
                    try:
                        src = json.loads(str(qs.get("src") or "{}"))
                        if path == "/api/chara/list":
                            return self._json(CHARA.list_page(
                                STATE.rcon, src, int(qs.get("offset", 0) or 0),
                                int(qs.get("limit", 300) or 300)))
                        return self._json(CHARA.list_groups(STATE.rcon, src,
                                                            int(qs.get("per", 12) or 12)))
                    except ValueError as e:
                        return self._json({"error": str(e), "total": 0, "faces": [], "groups": []})
                if path == "/api/chara/jobs":
                    # 画面が数秒おきに尋ねる軽い問い合わせ（重い集計はしない）
                    if not chara_ok():
                        return self._json({"available": False})
                    return self._json({
                        "available": True,
                        "analysis": CHARA.JOB_ANALYSIS.snapshot(),
                        "engine": CHARA.JOB_ENGINE.snapshot(),
                        "last_action": CHARA.last_action(STATE.rcon),
                        "gen": CHARA.ENGINE.gen,
                        "index": STATE.index_status})
                err = _need_chara()
                if err:
                    return self._json(err)
                con = STATE.rcon
                lim = int(qs.get("limit", 120) or 120)
                off = int(qs.get("offset", 0) or 0)
                if path == "/api/chara/characters":
                    return self._json({"characters": CHARA.list_characters(con)})
                if path.startswith("/api/chara/character/"):
                    return self._json(CHARA.faces_of(
                        con, int(path.rsplit("/", 1)[1]), str(qs.get("state", "confirmed")),
                        order=str(qs.get("order", "score")), limit=lim, offset=off))
                if path == "/api/chara/proposals":
                    return self._json({"proposals": CHARA.list_proposals(con)})
                if path.startswith("/api/chara/proposal/"):
                    return self._json(CHARA.proposal_faces(
                        con, int(path.rsplit("/", 1)[1]), limit=lim, offset=off))
                if path == "/api/chara/review":
                    cid = qs.get("character")
                    return self._json(CHARA.review_queue(
                        con, int(cid) if cid else None, limit=lim, offset=off))
                if path == "/api/chara/unassigned":
                    return self._json(CHARA.unassigned(
                        con, limit=lim, offset=off, order=str(qs.get("order", "new")),
                        dismissed=qs.get("dismissed") in ("1", "true")))
                if path.startswith("/api/chara/similar/"):
                    if not CHARA.ENGINE.ready():
                        return self._json({"total": 0, "faces": [],
                                           "error": "モデルがまだありません"})
                    return self._json(CHARA.similar_faces(
                        con, int(path.rsplit("/", 1)[1]), scope=str(qs.get("scope", "unassigned")),
                        limit=lim))
                if path.startswith("/api/chara/instance/"):
                    return self._json(CHARA.instance_detail(con, int(path.rsplit("/", 1)[1])))
                if path.startswith("/api/chara/lora/"):
                    return self._json(api_chara_lora_get(int(path.rsplit("/", 1)[1])))
                # --- v3.0 / v3.1 ---
                if path in ("/api/chara/orders", "/api/chara/progress", "/api/chara/next") or \
                        path.startswith(("/api/chara/progress/", "/api/chara/next/")):
                    with STATE.wlock:
                        CHARA.OR.refresh(STATE.con)       # 絵ごとの注文（台帳が変わったときだけ作り直す）
                if path == "/api/chara/scorecard":
                    return self._json(api_chara_scorecard())
                if path == "/api/chara/orders":
                    cid = qs.get("character")
                    return self._json(CHARA.OR.page(
                        con, CHARA.ENGINE, cid=int(cid) if cid else None, offset=off,
                        limit=int(qs.get("limit", 20) or 20), include_done=qs.get("done") in ("1", "true"),
                        multi=qs.get("multi") in ("1", "true")))
                if path == "/api/chara/audit_queue":
                    return self._json({"queue": CHARA.SO.audit_queue(con)})
                if path.startswith("/api/chara/audit/"):
                    return self._json(CHARA.SO.audit_info(con, CHARA.ENGINE, int(path.rsplit("/", 1)[1])))
                if path.startswith("/api/chara/progress/"):
                    return self._json(CHARA.SO.progress(con, CHARA.ENGINE, int(path.rsplit("/", 1)[1])))
                if path.startswith("/api/chara/next/"):
                    return self._json(CHARA.SO.next_item(con, CHARA.ENGINE, int(path.rsplit("/", 1)[1])))
                if path == "/api/chara/samples":
                    cid = qs.get("character")
                    return self._json({"samples": CHARA.SO.sample_list(con, int(cid) if cid else None)})
                if path == "/api/chara/images":
                    cid = qs.get("character")
                    return self._json(CHARA.MU.image_list(
                        con, int(cid) if cid else None, str(qs.get("state", "open")), off,
                        int(qs.get("limit", 30) or 30)))
                if path.startswith("/api/chara/image/"):
                    return self._json(CHARA.MU.image_faces(con, int(path.rsplit("/", 1)[1])))
                if path.startswith("/api/chara/together/"):
                    return self._json({"together": CHARA.MU.together(con, int(path.rsplit("/", 1)[1]))})
                if path.startswith("/api/chara/sheet/"):
                    cid = int(path.rsplit("/", 1)[1])
                    sh = CHARA.character_sheet(con, cid)
                    nm = q("SELECT name FROM c_characters WHERE id=?", (cid,))
                    if nm:
                        sh["identity"] = identity_tags(nm[0]["name"])
                        sh["profile"] = _profile_words(cid)
                        try:
                            sh["traits"] = CHARA.character_traits(con, cid)
                        except Exception:
                            sh["traits"] = []
                    return self._json(sh)
                return self._send(404, b"not found", "text/plain")

            if path == "/api/characters":
                return self._json(api_characters())

            if path == "/api/timeline":
                for k in ("checkpoint", "lora", "tag", "nottag", "folder", "chara"):
                    if k in qs and isinstance(qs[k], str):
                        qs[k] = [x for x in qs[k].split("\u0001") if x]
                return self._json(api_timeline(qs))

            if path == "/api/facets":
                return self._json(api_facets())

            if path == "/api/search":
                for k in ("checkpoint", "lora", "tag", "nottag", "folder", "chara"):
                    if k in qs and isinstance(qs[k], str):
                        qs[k] = [x for x in qs[k].split("\u0001") if x]
                for k in ("dedup", "api_only"):
                    qs[k] = qs.get(k) in ("1", "true", True)
                return self._json(api_search(qs))

            if path.startswith("/api/detail/"):
                return self._json(api_detail(int(path.rsplit("/", 1)[1])))

            if path == "/api/ref_candidates":
                return self._json(api_ref_candidates(qs))
            if path == "/api/outfits":
                return self._json(api_outfits(qs))
            if path == "/api/outfit_of":
                return self._json(api_outfit_of(qs))
            if path == "/api/save_template":
                return self._json({"template": save_template(), "default": DEFAULT_SAVE_TEMPLATE})
            if path == "/api/comfy/bridge":
                return self._json(api_bridge_status())
            if path == "/api/status":
                c = STATE.comfy
                out = {
                    "version": VERSION,
                    "comfy": c.ping(), "index": STATE.index_status,
                    "objinfo": {"ready": c._obj is not None,
                                "fetching": c._fetching,
                                "ms": round(c._obj_ms),
                                "error": c._obj_err}}
                if chara_ok():
                    out["chara"] = {"analysis": CHARA.JOB_ANALYSIS.snapshot(),
                                    "engine": CHARA.JOB_ENGINE.snapshot()}
                    try:
                        out["chara"]["review"] = STATE.rcon.execute(
                            "SELECT COUNT(*) FROM c_assign WHERE state='review'").fetchone()[0]
                    except Exception:
                        out["chara"]["review"] = 0
                return self._json(out)

            if path == "/api/perf":
                if qs.get("reset"):
                    with PERF_LOCK:
                        PERF.clear()
                    return self._json({"ok": True})
                with PERF_LOCK:
                    rows = [{"path": k, "n": v["n"],
                             "avg": round(v["total"] / max(v["n"], 1)),
                             "max": round(v["max"]), "last": round(v["last"])}
                            for k, v in PERF.items()]
                rows.sort(key=lambda r: -r["avg"])
                c = STATE.comfy
                return self._json({
                    "requests": rows,
                    "objinfo_ms": round(c._obj_ms),
                    "objinfo_ready": c._obj is not None,
                    "objinfo_error": c._obj_err})

            if path.startswith("/ref/"):
                sha = re.sub(r"[^0-9a-f]", "", path.rsplit("/", 1)[1])[:64]
                row = q("SELECT ext FROM ref_files WHERE sha=?", (sha,))
                fp = ref_file_path(sha, row[0]["ext"]) if row else None
                if not fp or not fp.exists():
                    return self._send(404, b"no ref", "text/plain")
                return self._send(200, fp.read_bytes(),
                                  mimetypes.guess_type(fp.name)[0] or "image/png")

            if path.startswith("/thumb/"):
                iid = int(path.rsplit("/", 1)[1])
                tp = thumb_path(iid)
                if not tp.exists():
                    return self._send(404, b"no thumb", "text/plain")
                return self._send(200, tp.read_bytes(), "image/jpeg")

            if path.startswith("/swapwf/"):
                iid = int(path.rsplit("/", 1)[1].split(".")[0])
                P = prepare(iid, {"to": str(qs.get("to") or ""), "save_name": str(qs.get("name") or "")},
                            preview=True)
                if not P.get("ok"):
                    return self._send(400, (P.get("error") or "").encode("utf-8"),
                                      "text/plain; charset=utf-8")
                ensure_ref_uploads(P)
                ui = _ui_for(P)
                if not ui:
                    return self._send(
                        404, "この画像には画面用のワークフローがありません".encode("utf-8"),
                        "text/plain; charset=utf-8")
                fn = urllib.parse.quote("想起_" + safe_name(P["stem"])[:70] + ".json")
                return self._send(
                    200, ui.encode("utf-8"), "application/json; charset=utf-8",
                    {"Content-Disposition":
                     f"attachment; filename=workflow.json; filename*=UTF-8''{fn}"})
            if path.startswith("/workflow/"):
                iid = int(path.rsplit("/", 1)[1].split(".")[0])
                rows = q("SELECT workflow_json, prompt_json, filename "
                         "FROM images WHERE id=?", (iid,))
                if not rows:
                    return self._send(404, b"not found", "text/plain")
                wf = rows[0]["workflow_json"]
                if not wf:
                    return self._send(
                        404, "この画像には画面用のワークフローが入っていません".encode("utf-8"),
                        "text/plain; charset=utf-8")
                stem = re.sub(r'[<>:"/\\|?*]', "_", Path(rows[0]["filename"]).stem)[:60]
                fn = urllib.parse.quote(f"想起_{stem}.json")
                return self._send(
                    200, wf.encode("utf-8"), "application/json; charset=utf-8",
                    {"Content-Disposition":
                     f"attachment; filename=workflow.json; filename*=UTF-8''{fn}"})

            if path.startswith("/full/"):
                iid = int(path.rsplit("/", 1)[1])
                rows = q("SELECT path FROM images WHERE id=?", (iid,))
                if not rows:
                    return self._send(404, b"not found", "text/plain")
                fp = Path(rows[0]["path"])
                if not fp.exists():
                    return self._send(404, b"file missing", "text/plain")
                ctype = mimetypes.guess_type(fp.name)[0] or "application/octet-stream"
                return self._send(200, fp.read_bytes(), ctype)

            if path.startswith("/api/reveal/"):
                iid = int(path.rsplit("/", 1)[1])
                rows = q("SELECT path FROM images WHERE id=?", (iid,))
                if rows and sys.platform == "win32":
                    os.system(f'explorer /select,"{rows[0]["path"]}"')
                    return self._json({"ok": True})
                return self._json({"ok": False, "error": "Windows でのみ動作します"})

            return self._send(404, b"not found", "text/plain")
        except Exception as e:
            return self._json({"error": str(e), "trace": traceback.format_exc()}, 500)

    def do_POST(self):
        _t0 = time.time()
        try:
            return self._do_POST()
        finally:
            note_perf(unquote(urlparse(self.path).path), (time.time() - _t0) * 1000)

    def _do_POST(self):
        u = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            body = {}
        try:
            if u.path == "/api/alive":
                ALIVE.ping(body)
                return self._json({"ok": True})
            if u.path == "/api/bye":
                ALIVE.goodbye()
                return self._json({"ok": True})
            if u.path == "/api/open_window":
                url = str(body.get("url") or "")
                if not re.match(r"^https?://", url):
                    return self._json({"ok": False, "error": "URL ではありません"})
                return self._json({"ok": True, "how": open_app_window(url, remember=False)})
            if u.path == "/api/outfits":
                return self._json(api_outfit_save(body))
            if u.path == "/api/outfits/delete":
                return self._json(api_outfit_delete(body))
            if u.path == "/api/comfy/open":
                return self._json(api_comfy_open(body))
            if u.path == "/api/comfy/bridge/install":
                return self._json(api_bridge_install(body))
            if u.path == "/api/requeue":
                return self._json(api_requeue(body))
            if u.path == "/api/validate":
                return self._json(api_validate([int(x) for x in body.get("ids", [])]))
            if u.path == "/api/swap/preview":
                return self._json(api_swap_preview(body))
            if u.path == "/api/swap/submit":
                return self._json(api_swap_submit(body))
            if u.path == "/api/swap/batch":
                return self._json(api_swap_batch(body))
            if u.path == "/api/traits":
                return self._json(api_set_traits(body))
            if u.path == "/api/similar":
                return self._json(api_similar(body))
            if u.path == "/api/chara/lora":
                return self._json(api_chara_lora_set(body))
            if u.path == "/api/chara/action":
                return self._json(api_chara_action(body))
            if u.path == "/api/chara/undo":
                return self._json(api_chara_undo())
            if u.path == "/api/chara/job":
                return self._json(api_chara_job(body))
            if u.path == "/api/chara/settings":
                return self._json(api_chara_settings(body))
            if u.path == "/api/chara/export":
                return self._json(api_chara_export(body))
            if u.path == "/api/chara/sample/new":
                err = _need_chara()
                if err:
                    return self._json(err)
                with STATE.wlock:
                    return self._json(CHARA.SO.sample_new(STATE.con, int(body.get("id")), int(body.get("n") or 50)))
            if u.path == "/api/chara/olddata/delete":
                return self._json(api_old_data_delete())
            if u.path == "/api/settings":
                return self._json(api_settings(body))
            if u.path == "/api/reindex":
                dirs = body.get("dirs") or STATE.cfg.get("output_dirs") or []
                trial_check(dirs=dirs)
                started = start_index_bg(dirs, bool(body.get("full")))
                return self._json({"ok": True, "started": started})
            return self._send(404, b"not found", "text/plain")
        except Exception as e:
            return self._json({"error": str(e), "trace": traceback.format_exc()}, 500)


# --------------------------------------------------------------------------
# 専用の窓（Edge の --app 窓。タブもアドレス欄もない）と、黒い窓を出さない動かし方
# --------------------------------------------------------------------------

# Edge は、--app の窓のタスクバーの名札（AppUserModelID）を
#   「MSEdge.<URL のホスト>_<URL のパス>.<設定フォルダの名前>.Default」
# で付ける（Chromium の shell_integration_win.cc の GetAppUserModelIdForApp。ポート番号は入らない）。
# 台割工房も「http://127.0.0.1:<ポート>/」と設定フォルダ「edge」なので、同じ名札になってまとめられていた。
# 想起は、パスを /souki、設定フォルダを souki_edge にして、Edge が別の名札を付けるようにする。
EDGE_DIR = DATA_DIR / ("souki_trial_edge" if TRIAL_PATH.exists() else "souki_edge")   # 想起専用の Edge の設定フォルダ（名前を「edge」にしない）
OLD_EDGE_DIR = DATA_DIR / "edge"       # v2.4.0〜2.4.1 の設定フォルダ
APP_PATH = "souki"                     # 専用の窓で開く URL のパス（/souki → / へ案内する）
LOG_PATH = DATA_DIR / "souki.log"


def find_edge() -> str | None:
    if sys.platform != "win32":
        return None
    for env in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if base:
            p = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if p.is_file():
                return str(p)
    try:
        import winreg
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe") as k:
                    v = winreg.QueryValue(k, None)
                    if v and Path(v).is_file():
                        return v
            except OSError:
                continue
    except Exception:
        pass
    return None


def edge_profile_dir() -> Path:
    """想起専用の Edge の設定フォルダ。前の版のもの（data\\edge）があれば名前を変えて使う。"""
    if OLD_EDGE_DIR.is_dir() and not EDGE_DIR.exists():
        try:
            OLD_EDGE_DIR.rename(EDGE_DIR)
        except OSError:
            pass                       # Edge が使っている間は変えられない。新しく作る
    return EDGE_DIR


def chromium_app_id(url: str, user_data_dir, prefix: str = "MSEdge") -> str:
    """Edge（Chromium）が --app の窓に付ける名札の見込み（記録と確かめ用）。"""
    u = urlparse(url)
    app_name = f"{u.hostname or ''}_{u.path or '/'}"
    from pathlib import PureWindowsPath
    name = PureWindowsPath(str(user_data_dir)).name
    profile_id = "".join(c for c in f"{name}.Default" if (c.isascii() and c.isalnum()) or c == ".")
    return ".".join([prefix, app_name, profile_id]).replace(" ", "_")


def app_window_url(port: int) -> str:
    return f"http://127.0.0.1:{port}/{APP_PATH}"


def window_geometry(cfg: dict) -> dict:
    w = cfg.get("window") if isinstance(cfg.get("window"), dict) else {}
    out = {"w": 1500, "h": 950}
    for k in ("w", "h", "x", "y"):
        v = w.get(k)
        if isinstance(v, (int, float)):
            out[k] = int(v)
    out["w"] = max(640, min(out["w"], 7680))
    out["h"] = max(480, min(out["h"], 4320))
    return out


def edge_command(edge: str, url: str, cfg: dict | None = None, remember: bool = True) -> list:
    args = [edge, f"--app={url}", f"--user-data-dir={edge_profile_dir()}", "--no-first-run",
            "--no-default-browser-check"]
    if remember and cfg is not None:
        g = window_geometry(cfg)
        args.append(f"--window-size={g['w']},{g['h']}")
        if "x" in g and "y" in g:
            args.append(f"--window-position={g['x']},{g['y']}")
    return args


def open_app_window(url: str, cfg: dict | None = None, remember: bool = True) -> str:
    """専用の窓で開く。Edge が無ければ、いつものブラウザで開く。戻り値は "edge" か "browser"。"""
    edge = find_edge()
    if edge:
        import subprocess
        args = edge_command(edge, url, cfg, remember)
        try:
            flags = 0x00000008 | 0x00000200      # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            subprocess.Popen(args, creationflags=flags, close_fds=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            log(f"Edge の専用窓を開きます: {url}（Edge が付ける名札の見込み: "
                f"{chromium_app_id(url, edge_profile_dir())}）")
            return "edge"
        except Exception as e:
            log(f"Edge を開けませんでした: {e}")
    webbrowser.open(url)
    return "browser"


# 念のための 2 段目: 想起の窓に、想起の名札・アイコン・ピン留めしたときの起動口を直接付ける。
# Edge はプロファイルのアイコンができたときなどに名札を付け直すので、戻されたら付け直す。
APP_USER_MODEL_ID = "Souki.Ledger"
WINDOW_TITLE_HEAD = "想起"               # ui.html・chara.html の <title> の頭
WINDOW_ICON = "souki.ico"
if TRIAL_PATH.exists():                  # 試す版は、タスクバーでも別の物にする（本物の窓に名札を付けない）
    APP_USER_MODEL_ID, WINDOW_TITLE_HEAD, WINDOW_ICON = "Souki.Trial", "【試す版】想起", "試す版.ico"
_PKEY_FMT = "{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}"   # System.AppUserModel.*
PID_ID, PID_RELAUNCH_COMMAND, PID_RELAUNCH_ICON, PID_RELAUNCH_NAME = 5, 2, 3, 4


class _Win:
    """タスクバーの名札を読み書きするための Windows の呼び出し（ctypes）。"""

    def __init__(self):
        import ctypes
        import uuid
        from ctypes import wintypes
        self.ct, self.wt = ctypes, wintypes

        class GUID(ctypes.Structure):
            _fields_ = [("d1", ctypes.c_uint32), ("d2", ctypes.c_uint16), ("d3", ctypes.c_uint16),
                        ("d4", ctypes.c_ubyte * 8)]

        class PROPERTYKEY(ctypes.Structure):
            _fields_ = [("fmtid", GUID), ("pid", ctypes.c_uint32)]

        class PROPVARIANT(ctypes.Structure):      # 64 ビットで 24 バイト
            _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort),
                        ("r3", ctypes.c_ushort), ("p", ctypes.c_void_p), ("pad", ctypes.c_void_p)]

        def guid(s):
            u = uuid.UUID(s)
            g = GUID(u.time_low, u.time_mid, u.time_hi_version)
            g.d4[:] = list(u.bytes[8:])
            return g

        self.GUID, self.PROPERTYKEY, self.PROPVARIANT, self.guid = GUID, PROPERTYKEY, PROPVARIANT, guid
        self.iid_store = guid("{886D8EEB-8CF2-4446-8D02-79F1B4AF7E1D}")    # IID_IPropertyStore
        self.fmt = guid(_PKEY_FMT)
        H = wintypes.HWND
        self.EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, H, wintypes.LPARAM)
        u = self.user32 = ctypes.WinDLL("user32")
        s = self.shell32 = ctypes.WinDLL("shell32")
        o = self.ole32 = ctypes.WinDLL("ole32")
        u.EnumWindows.argtypes = [self.EnumProc, wintypes.LPARAM]
        u.IsWindowVisible.argtypes = [H]
        u.IsWindow.argtypes = [H]
        u.GetClassNameW.argtypes = [H, wintypes.LPWSTR, ctypes.c_int]
        u.GetWindowTextLengthW.argtypes = [H]
        u.GetWindowTextW.argtypes = [H, wintypes.LPWSTR, ctypes.c_int]
        u.SendMessageW.argtypes = [H, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.SendMessageW.restype = wintypes.LPARAM
        u.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int,
                                 ctypes.c_int, wintypes.UINT]
        u.LoadImageW.restype = wintypes.HANDLE
        s.SHGetPropertyStoreForWindow.argtypes = [H, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
        s.SHGetPropertyStoreForWindow.restype = ctypes.c_long
        o.PropVariantClear.argtypes = [ctypes.POINTER(PROPVARIANT)]
        o.CoInitialize.argtypes = [ctypes.c_void_p]
        o.CoInitialize(None)

    def windows(self) -> list:
        """想起の窓（題が「想起」で始まる Edge の窓）。[(hwnd, 題)]"""
        ct, u, found = self.ct, self.user32, []

        def cb(hwnd, _):
            try:
                if not u.IsWindowVisible(hwnd):
                    return True
                cls = ct.create_unicode_buffer(64)
                u.GetClassNameW(hwnd, cls, 64)
                if not cls.value.startswith("Chrome_WidgetWin"):
                    return True
                n = u.GetWindowTextLengthW(hwnd)
                t = ct.create_unicode_buffer(n + 1)
                u.GetWindowTextW(hwnd, t, n + 1)
                # 専用の窓の題はページの題だけ。ふつうのブラウザの窓（「… - Microsoft Edge」など）は除く
                if t.value.startswith(WINDOW_TITLE_HEAD) and \
                        not any(x in t.value for x in ("Edge", "Chrome", "Firefox")):
                    found.append((int(hwnd), t.value))
            except Exception:
                pass
            return True
        u.EnumWindows(self.EnumProc(cb), 0)
        return found

    def _store(self, hwnd):
        ct = self.ct
        p = ct.c_void_p()
        hr = self.shell32.SHGetPropertyStoreForWindow(hwnd, ct.byref(self.iid_store), ct.byref(p))
        if hr != 0 or not p:
            raise OSError(f"SHGetPropertyStoreForWindow が失敗しました（{hr & 0xFFFFFFFF:#010x}）")
        vt = ct.cast(ct.cast(p, ct.POINTER(ct.c_void_p))[0], ct.POINTER(ct.c_void_p))
        HR = ct.c_long
        K, V = ct.POINTER(self.PROPERTYKEY), ct.POINTER(self.PROPVARIANT)
        fns = {"release": ct.WINFUNCTYPE(ct.c_ulong, ct.c_void_p)(vt[2]),
               "get": ct.WINFUNCTYPE(HR, ct.c_void_p, K, V)(vt[5]),
               "set": ct.WINFUNCTYPE(HR, ct.c_void_p, K, V)(vt[6]),
               "commit": ct.WINFUNCTYPE(HR, ct.c_void_p)(vt[7])}
        return p, fns

    def get_id(self, hwnd) -> str | None:
        ct = self.ct
        p, f = self._store(hwnd)
        try:
            pv = self.PROPVARIANT()
            hr = f["get"](p, ct.byref(self.PROPERTYKEY(self.fmt, PID_ID)), ct.byref(pv))
            val = ct.wstring_at(pv.p) if hr == 0 and pv.vt == 31 and pv.p else None
            self.ole32.PropVariantClear(ct.byref(pv))
            return val
        finally:
            f["release"](p)

    def set_identity(self, hwnd, values: dict) -> list:
        """values は {pid: 文字}。名札（PID_ID）は最後に付ける。戻り値は各 SetValue の結果。"""
        ct = self.ct
        p, f = self._store(hwnd)
        out = []
        try:
            for pid in sorted(values, key=lambda k: k == PID_ID):
                buf = ct.create_unicode_buffer(values[pid])
                pv = self.PROPVARIANT()
                pv.vt = 31                                    # VT_LPWSTR（SetValue は中身を写し取る）
                pv.p = ct.addressof(buf)
                out.append(f["set"](p, ct.byref(self.PROPERTYKEY(self.fmt, pid)), ct.byref(pv)) & 0xFFFFFFFF)
            out.append(f["commit"](p) & 0xFFFFFFFF)
        finally:
            f["release"](p)
        return out

    def set_icon(self, hwnd, icon: str) -> None:
        for which, size in ((1, 32), (0, 16)):                # ICON_BIG, ICON_SMALL
            h = self.user32.LoadImageW(None, icon, 1, size, size, 0x10)   # IMAGE_ICON, LR_LOADFROMFILE
            if h:
                self.user32.SendMessageW(hwnd, 0x80, which, h)            # WM_SETICON


def relaunch_command(bat: Path) -> str:
    """ピン留めした想起のボタンから開くときのコマンド（場所に空白があっても動くよう、cmd でくるむ）。"""
    comspec = os.environ.get("ComSpec") or r"C:\Windows\System32\cmd.exe"
    return f'"{comspec}" /c ""{bat}""'


def identity_values() -> dict:
    return {PID_RELAUNCH_COMMAND: relaunch_command(APP_DIR / "起動.bat"),
            PID_RELAUNCH_ICON: f"{APP_DIR / WINDOW_ICON},0",
            PID_RELAUNCH_NAME: WINDOW_TITLE_HEAD,
            PID_ID: APP_USER_MODEL_ID}


def identity_pass(w, values: dict, seen: dict) -> dict:
    """想起の窓をひと通り見て、名札が想起のものでなければ付ける（Edge に戻されていたら付け直す）。
    seen は {窓: 付けた回数}。今ある窓の分だけ返す。"""
    live = set()
    for hwnd, title in w.windows():
        live.add(hwnd)
        cur = w.get_id(hwnd)
        if cur == APP_USER_MODEL_ID:
            continue
        n = seen.get(hwnd, 0)
        res = w.set_identity(hwnd, values)
        if n == 0:
            w.set_icon(hwnd, str(APP_DIR / WINDOW_ICON))
        after = w.get_id(hwnd)
        seen[hwnd] = n + 1
        if n < 3:
            log(f"タスクバーの名札: 窓 {hwnd}「{title}」 {cur!r} → {after!r}"
                f"（結果 {', '.join(f'{x:#x}' for x in res)}）")
        elif n == 3:
            log("タスクバーの名札: Edge が何度も名札を戻しています（このあとは記録しません）")
    return {h: c for h, c in seen.items() if h in live}


def watch_window_identity() -> None:
    """想起の窓が現れたら名札を付け、Edge に戻されたら付け直す。様子は data\\souki.log に書く。
    Edge が無い（いつものブラウザで開いた）ときは何もしない。"""
    if sys.platform != "win32" or not find_edge():
        return

    def run():
        try:
            w = _Win()
        except Exception as e:
            log(f"タスクバーの名札: 準備できませんでした: {e}")
            return
        values, seen, fails = identity_values(), {}, 0
        while True:
            try:
                seen = identity_pass(w, values, seen)
                fails = 0
            except Exception as e:
                fails += 1
                if fails <= 3:
                    log(f"タスクバーの名札: 付けられませんでした: {e}")
                if fails > 30:
                    return
            time.sleep(2.0)
    threading.Thread(target=run, daemon=True, name="souki-window-identity").start()


def log(msg: str) -> None:
    try:
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}", flush=True)
    except Exception:
        pass


def windowless() -> bool:
    """黒い窓なし（pythonw）で動いているか。"""
    return sys.stdout is None or not hasattr(sys.stdout, "write") or \
        Path(sys.executable).name.lower().startswith("pythonw")


def to_log_file() -> None:
    """記録を data\\souki.log に書く（大きくなったら 1 つ前を .old に回す）。"""
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if LOG_PATH.exists() and LOG_PATH.stat().st_size > 2_000_000:
            LOG_PATH.replace(LOG_PATH.with_suffix(".log.old"))
        f = open(LOG_PATH, "a", encoding="utf-8", buffering=1)
        sys.stdout = f
        sys.stderr = f
        f.write("\n" + "=" * 60 + "\n")
    except Exception:
        pass


def message_box(msg: str, error: bool = True) -> None:
    """黒い窓が無いときは、メッセージの窓で知らせる。"""
    log(msg)
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, str(msg), APP_NAME, 0x10 if error else 0x40)
            return
        except Exception:
            pass
    try:
        sys.__stderr__.write(msg + "\n")
    except Exception:
        pass


class Alive:
    """開いている画面の様子。画面は数秒ごとに知らせてくる。
    専用の窓を閉じた（どの画面からも知らせが来なくなった）ら、想起も終わる。"""
    BYE_GRACE = 10          # 閉じた知らせのあと、台帳⇄キャラ帳の切り替えを待つ秒数
    SILENT = 150            # 知らせが無いまま待つ秒数（最小化中は知らせが間遠になるため長め）

    def __init__(self):
        self.last = 0.0
        self.bye = 0.0
        self.seen = False
        self.lock = threading.Lock()
        self.geom = None

    def ping(self, body: dict | None = None) -> None:
        with self.lock:
            self.last = time.time()
            self.bye = 0.0
            self.seen = True
        b = body or {}
        try:
            g = {k: int(b[k]) for k in ("x", "y", "w", "h") if isinstance(b.get(k), (int, float))}
        except Exception:
            g = {}
        if len(g) == 4 and g["w"] >= 400 and g["h"] >= 300 and g != self.geom:
            self.geom = g
            try:
                cfg = load_config()
                cfg["window"] = g
                save_config(cfg)
                if STATE:
                    STATE.cfg["window"] = g
            except Exception:
                pass

    def goodbye(self) -> None:
        with self.lock:
            self.bye = time.time()

    def closed(self) -> bool:
        with self.lock:
            if not self.seen:
                return False
            now = time.time()
            if self.bye and now - self.bye > self.BYE_GRACE and self.bye >= self.last:
                return True
            return now - self.last > self.SILENT


ALIVE = Alive()


def busy_jobs() -> list:
    """終わる前に待つ仕事（台帳の読み直し・キャラの解析など）。"""
    out = []
    if STATE and STATE.index_status.get("running"):
        out.append("台帳の読み直し")
    if STATE and (STATE.index_status.get("reparse") or {}).get("running"):
        out.append("台帳の読み直し（ワークフロー）")
    if chara_ok():
        try:
            # 解析・近所の表・特徴は止めても続きからできるので、止めてから終わる（何時間も裏で回さない）
            out += CHARA.stop_for_exit()
        except Exception:
            pass
    return out


def watch_window(srv) -> None:
    """専用の窓が閉じられたら、仕事が終わるのを待ってから終わる。"""
    def run():
        while True:
            time.sleep(2)
            if not ALIVE.closed():
                continue
            jobs = busy_jobs()
            if jobs:
                log("窓が閉じられました。終わるまで裏で続けます: " + "・".join(jobs))
                while busy_jobs() and ALIVE.closed():
                    time.sleep(3)
                if not ALIVE.closed():
                    continue           # その間にまた開かれた
            log("窓が閉じられたので終わります")
            try:
                STATE.comfy.stop()
            except Exception:
                pass
            srv.shutdown()
            return
    threading.Thread(target=run, daemon=True, name="souki-window-watch").start()


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def cmd_index(args) -> None:
    cfg = load_config()
    dirs = args.dirs or cfg.get("output_dirs") or []
    if not dirs:
        sys.stderr.write("出力フォルダを指定してください:\n"
                         "  python souki.py index F:/ComfyUI/output\n")
        sys.exit(1)
    cfg["output_dirs"] = [str(Path(d).expanduser()) for d in dirs]
    save_config(cfg)

    print(f"[{APP_NAME}] 版 {VERSION}")
    print(f"  走査中: {', '.join(cfg['output_dirs'])}")
    last = [0]

    def prog(done, total):
        if done - last[0] >= 200 or done == total:
            last[0] = done
            pct = (done / total * 100) if total else 0
            print(f"  {done}/{total}  ({pct:.0f}%)", end="\r", flush=True)

    st = run_index(cfg["output_dirs"], full=args.full,
                   workers=cfg.get("scan_workers", 6), progress=prog)
    print(" " * 60, end="\r")
    print(f"  対象ファイル   {st['total_found']:,}")
    print(f"  新規/更新      {st['scanned']:,}")
    print(f"    ワークフロー有 {st['with_api']:,}")
    print(f"    メタデータ無し {st['no_meta']:,}")
    if st["moved"]:
        print(f"  移動を検出     {st['moved']:,}  (読み直さずパスだけ更新)")
    if st["removed"]:
        print(f"  台帳から削除   {st['removed']:,}")
    for r in st.get("skipped_roots", []):
        print(f"  !! 未到達      {r}  (この分の記録は残しています)")
    if st["errors"]:
        print(f"  エラー         {st['errors']:,}")
    print(f"  所要時間       {st['elapsed']:.1f} 秒")
    print(f"  台帳: {DB_PATH}")


# 前の版の部品。新しい版では使わないので、起動時に _旧版 へ移す（消しはしない）。
OLD_FILES = ("kao.py", "kao.html", "キャラ解析.bat", "クラスタ健康診断.bat", "診断.bat",
             "書き出し.bat", "台帳を更新.bat", "python_path.txt", "kao.ico", "kao_256.png")


def tidy_old_files() -> list[str]:
    moved = []
    dest = APP_DIR / "_旧版"
    for name in OLD_FILES:
        src = APP_DIR / name
        if not src.exists():
            continue
        if name == "kao.py":
            try:
                head = src.read_text(encoding="utf-8", errors="replace")[:6000]
            except Exception:
                continue
            if "run_cluster" not in head and "HDBSCAN" not in head and "kao" not in head:
                continue
        try:
            dest.mkdir(exist_ok=True)
            target = dest / name
            if target.exists():
                target = dest / f"{src.stem}_{int(time.time())}{src.suffix}"
            src.replace(target)
            moved.append(name)
        except Exception:
            pass
    return moved


def cmd_serve(args) -> None:
    global STATE
    cfg = load_config()
    if args.comfy:
        cfg["comfy_url"] = args.comfy
    port = args.port or cfg.get("server_port", 8765)
    trial_check(port=port, comfy_url=cfg.get("comfy_url") or "", dirs=trial_dirs(cfg))
    trial_check_ledger()
    url = f"http://127.0.0.1:{port}/"
    win_url = app_window_url(port)       # 専用の窓は /souki で開く（タスクバーの名札を台割工房と分けるため）

    print(f"[{APP_NAME}] 版 {VERSION}")
    print(f"  Python   {sys.version.split()[0]}  ({sys.executable})")

    try:
        srv = Server(("127.0.0.1", port), Handler)
    except OSError:
        # 二重に起動したとき。同じ版が動いているなら、そちらを開けば済む。
        # 前の版が動いたままだと、古い画面が開いてしまうので知らせる。
        other = None
        try:
            with urllib.request.urlopen(url + "api/version", timeout=3) as r:
                other = json.loads(r.read().decode("utf-8")).get("version")
        except Exception:
            other = None
        if other == VERSION:
            # 動いているときに 起動.bat を開いたら、窓だけ開く
            print(f"  すでに起動しています。窓を開きます: {url}")
            if not args.no_browser:
                if args.app:
                    open_app_window(win_url, cfg)
                else:
                    webbrowser.open(url)
        else:
            msg = (f"ポート {port} を別のプログラムが使っています"
                   + ("（前の版の想起が動いたままのようです）" if other is None else f"（版 {other} の想起）")
                   + "。\nその想起を終わらせてから（窓を閉じる・タスクマネージャーで python を終わらせる）、"
                     "もう一度 起動.bat を開いてください。")
            if args.app or windowless():
                message_box(msg)
            else:
                print("  !! " + msg)
        return

    # 前の版の部品を片付ける（前の版が動いたままのときは触らない＝ここまで来ない）
    moved = tidy_old_files()
    if moved:
        print(f"  前の版の部品を _旧版 フォルダへ移しました: {', '.join(moved)}")

    STATE = State(cfg)
    if load_chara() is not None:
        old_data_info()          # 前の版のデータの大きさを裏で数え始める
        try:
            # 顔の特徴を先に読み込んでおく（最初の操作で何秒も待たせないため）
            if chara_ready_tables() and CHARA.ENGINE.ready():
                CHARA.request_engine(delay=1.5)
        except Exception:
            pass
    n = q("SELECT COUNT(*) AS n FROM images")[0]["n"]
    ping = STATE.comfy.ping_now()
    print(f"  台帳     {n:,} 件  ({DB_PATH})")
    if load_chara() is not None:
        import vision
        mr = vision.models_ready()
        env = vision.load_env()
        print(f"  キャラ   {'準備済み' if mr['ready'] else 'モデル未取得（画面の「準備する」から）'}"
              + (f" / 解析: {env.get('device')}" if mr["ready"] and env.get("device") else ""))
    else:
        print(f"  キャラ   使えません: {CHARA_ERROR}")
        print("           起動.bat から起動すると使えるようになります。")
    print(f"  ComfyUI  {cfg['comfy_url']}  ... " +
          ("接続OK" if ping.get("online") else "未接続（再投入は使えません）"))
    print(f"  画面     {url}")
    print("  終了: " + ("専用の窓を閉じる" if args.app else "この窓を閉じるか Ctrl+C"))

    # 起動したら出力フォルダを読み直す（変わったものだけ読むので速い）
    dirs = STATE.cfg.get("output_dirs") or []
    if dirs and cfg.get("index_on_start", True) and not args.no_index:
        start_index_bg(dirs, False)
    else:
        start_maintenance_bg()

    if args.app:
        watch_window(srv)          # 専用の窓を閉じたら終わる
        watch_window_identity()    # タスクバーで台割工房などとまとめられないように
    if not args.no_browser:
        if args.app:
            threading.Timer(0.5, lambda: log("窓: " + open_app_window(win_url, cfg))).start()
        else:
            threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n終了しました。")
    log("終了しました")


def main() -> None:
    ap = argparse.ArgumentParser(prog="souki", description=f"{APP_NAME} — ComfyUI 出力台帳")
    ap.add_argument("--version", action="version", version=f"souki.py 版 {VERSION}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    pi = sub.add_parser("index", help="出力フォルダを走査して台帳を作る")
    pi.add_argument("dirs", nargs="*", help="ComfyUI の output フォルダ（複数可）")
    pi.add_argument("--full", action="store_true", help="更新判定を無視して全件やり直す")
    pi.set_defaults(func=cmd_index)

    ps = sub.add_parser("serve", help="ブラウザUIを起動する")
    ps.add_argument("--port", type=int)
    ps.add_argument("--comfy", help="ComfyUI の URL (既定 http://127.0.0.1:8188)")
    ps.add_argument("--no-browser", action="store_true")
    ps.add_argument("--no-index", action="store_true", help="起動時に出力フォルダを読み直さない")
    ps.add_argument("--app", action="store_true",
                    help="専用の窓（Edge）で開き、窓を閉じたら終わる（起動.bat から pythonw で使う）")
    ps.set_defaults(func=cmd_serve)

    args = ap.parse_args()
    if windowless() or getattr(args, "app", False) and sys.platform == "win32":
        to_log_file()          # 黒い窓が無いので、記録はファイルに残す
    try:
        args.func(args)
    except SystemExit:
        raise
    except Exception as e:
        log(traceback.format_exc())
        if windowless() or getattr(args, "app", False):
            message_box(f"想起を起動できませんでした。\n\n{e}\n\n記録: {LOG_PATH}")
        else:
            raise


if __name__ == "__main__":
    main()
