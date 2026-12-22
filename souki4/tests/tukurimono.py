# -*- coding: utf-8 -*-
"""試験と試す版のための、作り物の「いまの想起」「ComfyUI の出力」「夜鍋工房」。

本物の台帳・絵・設定は、読みも書きもしない。子の名前は、本物と重ならないものだけ（シロ・ヒナ・ナナ・ミオ・ソラ）。
"""
import hashlib
import json
import os
import sqlite3
import sys
from pathlib import Path

from PIL import Image, ImageDraw, PngImagePlugin

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from souki import yomu  # noqa: E402

T0 = 1_764_550_800.0     # 2025-12-01 10:00（日本時間）
# いまの想起 3.0.3 の台帳の表（引っ越しで読む所）
OLD = """
CREATE TABLE images(id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, root TEXT, rel_path TEXT, filename TEXT, folder TEXT, mtime REAL, size INTEGER,
  width INTEGER, height INTEGER, dhash TEXT, has_api INTEGER DEFAULT 0, has_ui INTEGER DEFAULT 0, checkpoint TEXT, positive TEXT, negative TEXT,
  sampler TEXT, scheduler TEXT, steps INTEGER, cfg REAL, seed TEXT, prompt_json TEXT, workflow_json TEXT, node_types TEXT, model_files TEXT,
  indexed_at REAL, order_key TEXT);
CREATE INDEX ix_images_mtime ON images(mtime DESC);
CREATE TABLE loras(image_id INTEGER NOT NULL, name TEXT NOT NULL, strength REAL);
CREATE INDEX ix_loras_image ON loras(image_id);
CREATE TABLE refs(image_id INTEGER NOT NULL, slot TEXT NOT NULL, node TEXT, filename TEXT NOT NULL, sha TEXT);
CREATE INDEX ix_refs_image ON refs(image_id);
CREATE TABLE ref_files(sha TEXT PRIMARY KEY, ext TEXT, size INTEGER, width INTEGER, height INTEGER, dhash TEXT, src_image_id INTEGER, first_name TEXT, saved_at REAL);
CREATE TABLE c_characters(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, note TEXT, words TEXT, created_at REAL, star INTEGER DEFAULT 0, audit TEXT, audit_at REAL);
CREATE TABLE c_instances(id INTEGER PRIMARY KEY, image_id INTEGER NOT NULL, idx INTEGER NOT NULL, x1 REAL, y1 REAL, x2 REAL, y2 REAL, score REAL,
  solo INTEGER DEFAULT 0, created_at REAL, minor INTEGER DEFAULT 0);
CREATE TABLE c_traits(instance_id INTEGER PRIMARY KEY, model TEXT, data TEXT, at REAL);
CREATE TABLE c_assign(instance_id INTEGER PRIMARY KEY, character_id INTEGER NOT NULL, state TEXT NOT NULL, score REAL, margin REAL, reason TEXT, source TEXT,
  updated_at REAL, how TEXT);
CREATE TABLE c_reject(instance_id INTEGER NOT NULL, character_id INTEGER NOT NULL, created_at REAL, PRIMARY KEY(instance_id, character_id));
"""


def workflow(text: str, seed: int, negative="lowres", model="mihon.safetensors", lora=None) -> tuple:
    """小さな設計図 (API 形式, 画面用)。"""
    api = {"3": {"class_type": "KSampler", "inputs": {"seed": seed, "steps": 28, "cfg": 5.5, "sampler_name": "euler", "scheduler": "normal", "denoise": 1.0,
                                                      "model": ["10" if lora else "4", 0], "positive": ["6", 0], "negative": ["7", 0], "latent_image": ["5", 0]}},
           "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": model}},
           "5": {"class_type": "EmptyLatentImage", "inputs": {"width": 90, "height": 120, "batch_size": 1}},
           "6": {"class_type": "CLIPTextEncode", "inputs": {"text": text, "clip": ["4", 1]}, "_meta": {"title": "Positive"}},
           "7": {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["4", 1]}, "_meta": {"title": "Negative"}},
           "9": {"class_type": "SaveImage", "inputs": {"filename_prefix": "mihon", "images": ["8", 0]}}}
    if lora:
        api["10"] = {"class_type": "LoraLoader", "inputs": {"lora_name": lora, "strength_model": 0.8, "strength_clip": 1.0, "model": ["4", 0], "clip": ["4", 1]}}
    ui = {"id": "mihon", "nodes": [{"id": int(k), "type": v["class_type"], "widgets_values": [x for x in v["inputs"].values() if not isinstance(x, list)]}
                                   for k, v in api.items()], "links": [], "version": 0.4}
    return api, ui


def moyou(n: int, size=(90, 120)) -> Image.Image:
    """模様だけの絵。番号ごとに違う。"""
    im = Image.new("RGB", size, ((n * 53) % 200 + 30, (n * 97) % 200 + 30, (n * 31) % 200 + 30))
    d, (w, h) = ImageDraw.Draw(im), size
    for k in range(5):
        x, y, r = (n * 37 + k * 61) % w, (n * 71 + k * 43) % h, 8 + (n + k * 7) % 20
        d.ellipse((x - r, y - r, x + r, y + r), fill=((n * 11 + k * 90) % 255, (n * 23 + k * 50) % 255, 210 - k * 30))
    return im


class Sekai:
    """作り物の世界。root の中に mukashi（いまの想起）・output（出力フォルダ）・yonabe（夜鍋工房）を作る。"""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.old, self.out, self.yo = self.root / "mukashi", self.root / "output", self.root / "yonabe"
        for p in (self.old / "data", self.out, self.yo / "data" / "img"):
            p.mkdir(parents=True, exist_ok=True)
        (self.old / "config.json").write_text(json.dumps({"output_dirs": [str(self.out)]}), encoding="utf-8")
        self.con = sqlite3.connect(self.old / "data" / "souki.db")
        self.con.executescript("PRAGMA journal_mode=WAL;" + OLD)
        self.y = sqlite3.connect(self.yo / "data" / "yonabe.sqlite3")
        self.y.executescript("PRAGMA journal_mode=WAL; CREATE TABLE images(id INTEGER PRIMARY KEY, file TEXT, status TEXT, mark TEXT)")
        self.n = 0

    def picture(self, path: Path, text: str, t: float, seed=None, im=None, ui=True, **kw) -> Path:
        """設計図の入った絵を1枚置く。"""
        self.n += 1
        api, wf = workflow(text, seed if seed is not None else 1000 + self.n, **kw)
        info = PngImagePlugin.PngInfo()
        info.add_text("prompt", json.dumps(api))
        if ui:
            info.add_text("workflow", json.dumps(wf))
        path.parent.mkdir(parents=True, exist_ok=True)
        (im or moyou(self.n)).save(path, pnginfo=info)
        os.utime(path, (t, t))
        return path

    def comfy(self, text: str, t: float, day="2025-12-01", **kw) -> Path:
        return self.picture(self.out / day / f"{day}illu_{self.n + 1:05d}_.png", text, t, **kw)

    def yonabe(self, text: str, t: float, ok=True, mark="", day="2025-12-01", **kw) -> Path:
        p = self.picture(self.yo / "data" / "img" / day / ("" if ok else "_落選") / f"yo_{self.n + 1:03d}.png", text, t, ui=False, **kw)
        self.y.execute("INSERT INTO images(file,status,mark) VALUES(?,?,?)", (str(p), "pass" if ok else "fail", mark))
        self.y.commit()
        return p

    # ---- いまの想起の台帳に書く
    def register(self, path: Path) -> int:
        """いまの想起が、この絵を台帳に入れたことにする。"""
        x, s, rel = yomu.read_file(path), path.stat(), path.relative_to(self.out).as_posix()
        i = self.con.execute("INSERT INTO images(path,root,rel_path,filename,folder,mtime,size,width,height,has_api,has_ui,checkpoint,positive,negative,seed,"
                             "prompt_json,workflow_json,order_key) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (str(path), str(self.out), rel, path.name, rel.rpartition("/")[0], s.st_mtime, s.st_size, x["w"], x["h"], int(bool(x["api"])),
                              int(bool(x["ui"])), x["model"], x["positive"], x["negative"], x["seed"], x["api"], x["ui"],
                              yomu.text_key(x["chara"] or x["positive"], x["loras"]))).lastrowid
        self.con.executemany("INSERT INTO loras VALUES(?,?,?)", [(i, n, st) for n, st in x["loras"]])
        self.con.executemany("INSERT INTO refs VALUES(?,?,?,?,NULL)", [(i, r["slot"], r["node"], r["file"]) for r in x["refs"]])
        self.con.commit()
        return i

    def kid(self, name: str) -> int:
        i = self.con.execute("INSERT INTO c_characters(name,created_at) VALUES(?,?)", (name, T0)).lastrowid
        self.con.commit()
        return i

    def head(self, image: int, kid=None, state="confirmed", box=(0.3, 0.1, 0.7, 0.4), chigau=()) -> int:
        """頭を1つ。kid があれば、その子の確定（か、見立て）も付ける。"""
        idx = self.con.execute("SELECT COUNT(*) FROM c_instances WHERE image_id=?", (image,)).fetchone()[0]
        h = self.con.execute("INSERT INTO c_instances(image_id,idx,x1,y1,x2,y2,score,solo,created_at) VALUES(?,?,?,?,?,?,0.9,?,?)",
                             (image, idx, *box, int(idx == 0), T0)).lastrowid
        self.con.execute("INSERT INTO c_traits VALUES(?,?,?,?)", (h, "t", json.dumps({"h": {"blue": 0.9}, "e": {}, "pe": 0.0, "sat": 0.4}), T0))
        if kid:
            self.con.execute("INSERT INTO c_assign VALUES(?,?,?,0.9,0.1,NULL,'user',?,'bulk')", (h, kid, state, T0))
        self.con.executemany("INSERT INTO c_reject VALUES(?,?,?)", [(h, k, T0) for k in chigau])
        self.con.commit()
        return h

    def forget(self, image: int, heads_only=False) -> None:
        """いまの想起が、絵（か、その顔の記録だけ）を台帳から消した。消した番号は、次に入れた物に使い回される。"""
        for table in ("c_assign", "c_reject", "c_traits"):
            self.con.execute(f"DELETE FROM {table} WHERE instance_id IN (SELECT id FROM c_instances WHERE image_id=?)", (image,))
        self.con.execute("DELETE FROM c_instances WHERE image_id=?", (image,))
        if not heads_only:
            for table, col in (("images", "id"), ("loras", "image_id"), ("refs", "image_id")):
                self.con.execute(f"DELETE FROM {table} WHERE {col}=?", (image,))
        self.con.commit()

    def sanshou(self, data: bytes) -> str:
        """参照画像の控えを1つ。"""
        sha = hashlib.sha256(data).hexdigest()
        p = self.old / "data" / "refs" / sha[:2] / f"{sha}.png"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        self.con.execute("INSERT INTO ref_files(sha,ext,size,width,height,first_name,saved_at) VALUES(?,'.png',?,8,8,'a.png',?)", (sha, len(data), T0))
        self.con.commit()
        return sha

    def close(self) -> None:
        """いまの想起と夜鍋を閉じる（書き残しなし）。"""
        for con in (self.con, self.y):
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            con.close()

    def app(self, name="souki4", **cfg):
        """この世界を見る、新しい想起の場所。"""
        from souki.basho import Basho, write_json
        app = self.root / name
        app.mkdir(exist_ok=True)
        write_json(app / "config.json", {"port": 0, "mukashi": str(self.old), "yonabe": str(self.yo), **cfg})
        b = Basho(app)
        b.gamen = ROOT / "gamen"
        return b


def snapshot(folder: Path) -> dict:
    """フォルダの中身の印（引っ越しの前後で、いまの想起に何も書かなかったことを確かめる）。"""
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.rglob("*")) if p.is_file()}
