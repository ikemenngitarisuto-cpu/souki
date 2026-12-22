# -*- coding: utf-8 -*-
"""試す版（受け入れ前の版を、見本の台帳で開くもの）を作る。

  python tests/tools/make_mihon.py 置き場 [--count 60] [--port 8766] [--comfy-port 8767]

置き場に、配るファイル（make_zip.py と同じもの）・見本の絵・見本の台帳・目印（試す版.json）を作る。
絵は模様だけ、ワークフローは tests/ の見本。本物の台帳・絵・設定は、読みも書きもしない。
置き場は、無いか、空か、前に作った試す版だけ（ほかの物が入っていたら止まる）。

できるもの
  souki.py ほか        この版のプログラム
  試す版.json          目印。これがあると、想起は見本の外（本物のポート・ComfyUI・フォルダ）に触ろうとすると止まる
  見本/output・input   絵　　見本/nise_comfy.py  偽の ComfyUI（投入を受けるが、絵は作らない）
  見本/data・config.json   最初の状態。開くたびに、ここから data・config.json へ写し直す
"""
import argparse
import json
import random
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "tests" / "tools")]
from PIL import Image, ImageDraw  # noqa: E402

import make_zip  # noqa: E402
import mihon_e  # noqa: E402
import test_souki as T  # noqa: E402

MARK = "試す版.json"
PEOPLE = {"ルル": "silver hair, blue eyes, long hair", "ピナ": "pink hair, red eyes, short hair",
          "ナナ": "black hair, green eyes, twintails"}
LORA = {"ルル": ("rulu", "chara/rulu_v1.safetensors"), "ピナ": ("pinachan", "pina_xl.safetensors"), "ナナ": ("nanachan", "nana_v2.safetensors")}
CLOTHES = ["sailor dress", "denim jacket", "hoodie", "kimono", "school uniform", "white dress"]
DAYS = ["2025-3-14", "2025-3-15", "2025-4-2"]
NEG = "worst quality, lowres"
SIZE = (416, 608)
HEADS = """
import sqlite3, chara
from PIL import Image
con = sqlite3.connect(chara.DB_PATH)
for iid, path, *box in con.execute("SELECT i.id, m.path, i.x1, i.y1, i.x2, i.y2 FROM c_instances i JOIN images m ON m.id = i.image_id").fetchall():
    im, f = Image.open(path).convert("RGB"), chara.head_path(iid)
    f.parent.mkdir(parents=True, exist_ok=True)
    im.crop(tuple(int(v * n) for v, n in zip(box, im.size * 2))).save(f, quality=88)
con.close()
"""                                       # 顔の切り抜き（この版のプログラムが決めた置き場に作る）


def prepare(dest: Path) -> None:
    if dest.exists() and any(dest.iterdir()):
        if not (dest / MARK).exists():
            sys.exit(f"止めます: 置き場に、試す版ではない物が入っています: {dest}")
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    for f in make_zip.FILES:
        (dest / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / f, dest / f)


def icon(dest: Path) -> None:
    """タスクバーの絵。いつもの絵に、画面の帯と同じ橙の枠を付けて、本物と見間違えないようにする。"""
    im = Image.open(dest / "souki_256.png").convert("RGBA").resize((256, 256))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((0, 0, 255, 255), 44, outline="#c2410c", width=30)
    d.rounded_rectangle((0, 176, 255, 255), 44, fill="#c2410c")
    im.save(dest / "試す版.ico", sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])


def pictures(out: Path, inp: Path, count: int) -> list:
    """見本の絵。[(ファイル名, [左からの顔の子])] を返す。"""
    rnd, made, size = random.Random(20261222), [], SIZE
    for k, name in enumerate(("kigae_special", "kigae_standard", "qwen21_edit")):
        T.save_png(out / "見本のワークフロー" / f"{name}_00001_.png", T.load(name + ".api.json"), T.load(name + ".ui.json"),
                   im=mihon_e.draw(900 + k, size))
    names = list(PEOPLE)
    for i in range(count - 3):
        day, who = DAYS[i % len(DAYS)], names[i % 3]
        two = i % 7 == 6
        faces = [who, names[(i + 1) % 3]] if two else [who]
        words = ", ".join(PEOPLE[n] for n in faces)
        head = "2girls, multiple girls" if two else "1girl, solo"
        lora = None
        if not two and i % 4 == 1:
            trig, f = LORA[who]
            head, lora = f"{trig}, {head}", ("loader", f, 0.8)
        label = "だれか" if two else who
        api, ui = T.plain_workflow(f"{head}, {words}, {rnd.choice(CLOTHES)}", NEG, f"{day}/{day}illu{label}", lora=lora)
        api["3"]["inputs"]["seed"] = 1000 + i
        f = f"{day}illu{label}_{i + 1:05d}_.png"
        T.save_png(out / day / f, api, ui, im=mihon_e.draw(i, size))
        made.append((f, faces))
    inp.mkdir(parents=True, exist_ok=True)
    mihon_e.draw(901, (320, 320)).save(inp / "portrait_model_denim.png")
    mihon_e.draw(902, (320, 320)).save(inp / "clothing_light_blue_denim_shirt.png")
    return made


def people(db: Path, made: list) -> None:
    """キャラと顔を直接書く（顔の解析はしない）。3 枚に 1 枚は確認待ちにして、仕分けも試せるようにする。"""
    con = sqlite3.connect(db)
    now, (w, h), size = time.time(), SIZE, 120
    cid = {n: con.execute("INSERT INTO c_characters(name, words, created_at) VALUES(?,?,?)", (n, w, now)).lastrowid
           for n, w in PEOPLE.items()}
    ids = dict(con.execute("SELECT filename, id FROM images"))
    for i, (f, faces) in enumerate(made):
        for k, who in enumerate(faces):
            x = 40 + k * 200
            iid = con.execute("INSERT INTO c_instances(image_id, idx, x1, y1, x2, y2, score, solo, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                              (ids[f], k, x / w, 60 / h, (x + size) / w, (60 + size) / h, 0.9, int(len(faces) == 1), now)).lastrowid
            con.execute("INSERT INTO c_assign(instance_id, character_id, state, updated_at) VALUES(?,?,?,?)",
                        (iid, cid[who], "review" if i % 3 == 2 else "confirmed", now))
    con.execute("INSERT OR REPLACE INTO meta(key,val) VALUES('mihon','1')")
    con.commit()
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="試す版（見本の台帳つき）を作る")
    ap.add_argument("dest", type=Path)
    ap.add_argument("--count", type=int, default=60)
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--comfy-port", type=int, default=8767)
    a = ap.parse_args()
    dest = a.dest.resolve()
    prepare(dest)
    icon(dest)
    moto = dest / "見本"
    comfy = f"http://127.0.0.1:{a.comfy_port}"
    made = pictures(moto / "output", moto / "input", a.count)
    shutil.copyfile(ROOT / "tests" / "fake_comfy.py", moto / "nise_comfy.py")
    (moto / "classes.json").write_text(json.dumps(T.model_classes(), ensure_ascii=False), encoding="utf-8")
    cfg = {"output_dirs": [str(moto / "output")], "comfy_url": comfy, "comfy_input": str(moto / "input"), "server_port": a.port,
           "scan_workers": 2, "chara": {"auto_analyze": False}}
    (dest / "config.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    r = subprocess.run([sys.executable, "-B", "souki.py", "index", str(moto / "output")], cwd=dest, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=dict(T.os.environ, PYTHONUTF8="1"))
    if r.returncode:
        sys.exit("見本の台帳を作れませんでした:\n" + (r.stdout + r.stderr)[-2000:])
    subprocess.run([sys.executable, "-B", "-c", "import chara; chara.connect().close()"], cwd=dest, check=True)   # キャラ帳の表
    people(dest / "data" / "souki.db", made)
    subprocess.run([sys.executable, "-B", "-c", HEADS], cwd=dest, check=True)
    # 目印は最後に置く（ここから先は、見本の外に触れない）
    (dest / MARK).write_text(json.dumps({"comfy_url": comfy, "port": a.port}, ensure_ascii=False), encoding="utf-8")
    shutil.copytree(dest / "data", moto / "data")
    shutil.copyfile(dest / "config.json", moto / "config.json")
    print(f"試す版 {make_zip.version()} を作りました: {dest}（見本の絵 {len(made) + 3} 枚）")


if __name__ == "__main__":
    main()
