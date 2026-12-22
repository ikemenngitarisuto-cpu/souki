# -*- coding: utf-8 -*-
"""場所と設定。何がどこにあるかは、ここだけが知っている。

設定（config.json）
  port     この想起の番号（ポート）
  mukashi  いまの想起のフォルダ。引っ越しと、入れ替えまでの追いかけに使う（読むだけ）
  oku      ComfyUI の出力フォルダ。空なら、いまの想起の設定から読む（読むだけ）
  yonabe   夜鍋工房のフォルダ（読むだけ）
「試す版.json」があるフォルダは試す版。見本の外に触ろうとしたら、起動せずに止まる。
"""
import json
import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
DEFAULT = {"port": 8768, "mukashi": "", "oku": [], "yonabe": ""}
REAL_PORTS = {8188, 8760, 8765, 8766, 8768, 8790}      # 本物の ComfyUI・想起・夜鍋工房など


class Tomaru(RuntimeError):
    """人に見せる、止まった理由。"""


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path, data) -> None:
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


class Basho:
    def __init__(self, app=None):
        self.app = Path(app or APP_DIR).resolve()
        self.data = self.app / "data"
        self.gamen = self.app / "gamen"
        self.trial = read_json(self.app / "試す版.json")
        self.cfg = {**DEFAULT, **(read_json(self.app / "config.json") or {})}
        self.daichou = self.data / "daichou.db"        # 台帳
        self.chiisai = self.data / "chiisai.db"        # 小さい絵（消えても作り直せる）
        self.refs = self.data / "sanshou"              # 参照画像の控え
        self.hikae = self.data / "hikae"               # 台帳の控え（1日1つ、7つまで）
        self.log = self.data / "souki.log"
        if self.trial is not None:
            self.check_trial()

    @property
    def port(self) -> int:
        return int(self.cfg["port"])

    @property
    def mukashi(self):
        """いまの想起のフォルダ。無ければ None。"""
        p = Path(self.cfg["mukashi"]) if self.cfg["mukashi"] else None
        return p if p and (p / "data" / "souki.db").is_file() else None

    @property
    def yonabe(self):
        """夜鍋工房のフォルダ。無ければ None。"""
        p = Path(self.cfg["yonabe"]) if self.cfg["yonabe"] else None
        return p if p and (p / "data" / "img").is_dir() else None

    def outputs(self) -> list:
        """ComfyUI の出力フォルダ。"""
        dirs = self.cfg["oku"] or (read_json(Path(self.cfg["mukashi"]) / "config.json") or {}).get("output_dirs") or [] \
            if self.cfg["oku"] or self.cfg["mukashi"] else []
        out = []
        for d in dirs:
            d = str(Path(str(d)).expanduser())
            if d not in out:
                out.append(d)
        return out

    def save(self) -> None:
        write_json(self.app / "config.json", self.cfg)

    def check_trial(self) -> None:
        """試す版は、見本の外に触れない。"""
        if self.port in REAL_PORTS:
            raise Tomaru(f"試す版は、本物が使う番号（{self.port}）では開けません。")
        for d in [self.cfg["mukashi"], self.cfg["yonabe"], *self.outputs()]:
            if d and self.app not in Path(d).resolve().parents:
                raise Tomaru("試す版の設定が、見本の外のフォルダを指しています。")
