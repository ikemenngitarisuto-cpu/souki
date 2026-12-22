# -*- coding: utf-8 -*-
"""試す版（受け入れ前の版を、見本の台帳で開くもの）の試験。本物に届く口が、全部ふさがっているかを見る。

  python -m unittest discover -s tests -p "test_trial.py" -v
"""
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
UTF8 = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
REAL = "http://127.0.0.1:8188"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def call(url, body=None):
    """(状態の番号, 中身)。断られたときも中身を返す。"""
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


class Trial(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="souki_trial_", ignore_cleanup_errors=True)
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.dest, cls.port, cls.cport = Path(cls.tmp.name) / "uke", free_port(), free_port()
        r = subprocess.run([sys.executable, "-B", str(HERE / "tools" / "make_mihon.py"), str(cls.dest), "--count", "24",
                            "--port", str(cls.port), "--comfy-port", str(cls.cport)],
                           capture_output=True, text=True, encoding="utf-8", env=UTF8)
        if r.returncode:
            raise AssertionError(r.stdout + r.stderr)
        cls.db, cls.cfg, cls.mark = cls.dest / "data" / "souki.db", cls.dest / "config.json", cls.dest / "試す版.json"
        cls.mark_bytes = cls.mark.read_bytes()

    def setUp(self):
        """見本を最初の状態に戻す（届ける係が、開くたびにするのと同じ）。"""
        shutil.rmtree(self.dest / "data")
        shutil.copytree(self.dest / "見本" / "data", self.dest / "data")
        shutil.copyfile(self.dest / "見本" / "config.json", self.cfg)
        self.mark.write_bytes(self.mark_bytes)

    def config(self, **kw):
        self.cfg.write_text(json.dumps(dict(json.loads(self.cfg.read_text(encoding="utf-8")), **kw), ensure_ascii=False), encoding="utf-8")

    def refused(self, word, *args):
        """起動せずに、理由を言って終わること（起動してしまったら時間切れで落ちる）。"""
        r = subprocess.run([sys.executable, "-B", "souki.py", "serve", "--no-browser", *args], cwd=self.dest, timeout=30,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", env=UTF8)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn(word, r.stderr)

    # ---- 見本
    def test_sample_stays_in_its_own_folder(self):
        cfg = json.loads(self.cfg.read_text(encoding="utf-8"))
        for d in cfg["output_dirs"] + [cfg["comfy_input"]]:
            self.assertTrue(Path(d).is_relative_to(self.dest.resolve()), d)
        self.assertFalse((self.dest / "models").exists())
        self.assertTrue((self.dest / "試す版.ico").is_file())
        con = sqlite3.connect(self.db)
        self.addCleanup(con.close)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM images").fetchone()[0], 24)
        states = dict(con.execute("SELECT state, COUNT(*) FROM c_assign GROUP BY state"))
        self.assertGreater(states["confirmed"], 0)
        self.assertGreater(states["review"], 0)

    def test_tool_never_clears_a_folder_that_is_not_a_trial(self):
        other = Path(self.tmp.name) / "だいじ"
        other.mkdir()
        (other / "メモ.txt").write_text("だいじ", encoding="utf-8")
        r = subprocess.run([sys.executable, "-B", str(HERE / "tools" / "make_mihon.py"), str(other)], capture_output=True, env=UTF8)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual([p.name for p in other.iterdir()], ["メモ.txt"])

    # ---- 起動を断る
    def test_does_not_start_on_the_real_ports(self):
        for p in ("8765", "8188"):
            self.refused("本物が使うポート", "--port", p)
        self.config(server_port=8765)
        self.refused("本物が使うポート")

    def test_does_not_start_with_the_real_comfyui(self):
        self.refused("見本の ComfyUI", "--comfy", REAL)
        self.config(comfy_url=REAL)
        self.refused("見本の ComfyUI")
        self.mark.write_text(json.dumps({"comfy_url": REAL}), encoding="utf-8")     # 目印まで本物を指していても
        self.refused("見本の ComfyUI")

    def test_does_not_start_with_folders_outside(self):
        self.config(output_dirs=[str(HERE)])
        self.refused("自分のフォルダの外")

    def test_does_not_open_a_ledger_without_the_sample_mark(self):
        con = sqlite3.connect(self.db)
        con.execute("DELETE FROM meta WHERE key='mihon'")
        con.commit()
        con.close()
        before = self.db.read_bytes()
        self.refused("見本の印が無い台帳")
        self.assertEqual(self.db.read_bytes(), before)
        self.db.unlink()
        self.refused("見本の印が無い台帳")
        self.assertFalse(self.db.exists(), "空の台帳を作った")

    def test_broken_mark_is_not_taken_for_the_usual_one(self):
        self.mark.write_text("{", encoding="utf-8")
        self.refused("目印")

    # ---- 動いているとき
    def start(self, *cmd):
        p = subprocess.Popen([sys.executable, "-B", *cmd], cwd=self.dest, env=UTF8, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(p.wait, 20)
        self.addCleanup(p.terminate)

    def wait(self, url, ok=lambda text: True):
        for _ in range(200):
            try:
                text = call(url)[1]
                if ok(text):
                    return text
            except OSError:
                pass
            time.sleep(0.1)
        self.fail("返事がありません: " + url)

    def test_running_trial_reaches_only_the_sample(self):
        fake, app = f"http://127.0.0.1:{self.cport}", f"http://127.0.0.1:{self.port}"
        self.start("見本/nise_comfy.py", "--port", str(self.cport), "--input", "見本/input", "--classes", "見本/classes.json")
        self.wait(fake + "/_test/log")
        self.start("souki.py", "serve", "--no-browser", "--no-index")
        self.wait(app + "/api/status", lambda t: json.loads(t).get("comfy", {}).get("online") is not False)
        for page in ("/", "/chara"):
            html = call(app + page)[1]
            self.assertIn("<title>【試す版】", html, page)
            self.assertIn('id="trial-band"', html, page)
        # 投入は、にせの ComfyUI に届く
        con = sqlite3.connect(self.db)
        iid = con.execute("SELECT id FROM images WHERE filename LIKE '%illu%' ORDER BY id").fetchone()[0]
        con.close()
        r = json.loads(call(app + "/api/requeue", {"id": iid, "seed_mode": "fixed", "seed_value": "12345"})[1])
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(len(json.loads(call(fake + "/_test/log")[1])["prompts"]), 1)
        # 本物につなぐ設定・外のフォルダは断り、保存もしない
        before, out = self.cfg.read_bytes(), Path(self.tmp.name) / "外"
        for path, body in (("/api/settings", {"comfy_url": REAL}), ("/api/settings", {"output_dirs": [str(HERE)]}),
                           ("/api/chara/export", {"out": str(out)}), ("/api/reindex", {"dirs": [str(HERE)]})):
            code, text = call(app + path, body)
            self.assertEqual(code, 500, (path, body, text))
            self.assertIn("試す版は", json.loads(text)["error"])
        self.assertEqual(self.cfg.read_bytes(), before)
        self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
