# -*- coding: utf-8 -*-
"""通しの試験：配るファイルだけで試す版を作り、本物と同じ入口（main.py）で開いて、閉じる。"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

from tukurimono import ROOT

ENV = {**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1", "SOUKI_TAMESHI": "1"}


def free() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class TooshiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.dest = Path(cls.tmp.name) / "試す版"
        cls.make = subprocess.run([sys.executable, str(ROOT / "tools" / "make_mihon.py"), str(cls.dest), "--moyou"], env=ENV, capture_output=True, encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_(self, *args):
        return subprocess.Popen([sys.executable, "main.py", *args], cwd=self.dest, env=ENV, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8")

    def ask(self, port, name, body=None):
        url = f"http://127.0.0.1:{port}"
        r = urllib.request.Request(f"{url}/api/{name}", None if body is None else json.dumps(body).encode(),
                                   {} if body is None else {"Content-Type": "application/json", "Origin": url})
        with urllib.request.urlopen(r, timeout=10) as f:
            return json.load(f)

    def wait(self, port):
        for _ in range(150):
            try:
                return self.ask(port, "youu")
            except OSError:
                time.sleep(0.1)
        self.fail("サーバが答えない")

    def test_all(self):
        self.assertEqual(self.make.returncode, 0, self.make.stdout + self.make.stderr)
        self.assertTrue((self.dest / "見本" / "data" / "daichou.db").exists())       # 見本を元に戻すための控え
        port = free()
        app = self.run_("serve", "--app", "--port", str(port))
        try:
            s = self.wait(port)
            self.assertEqual((s["app"], s["trial"]), ("想起", True))
            self.assertGreater(len(self.ask(port, "narabi")["rolls"]), 30)
            self.assertTrue(all(a == b for a, b in s["moved"]["照合"].values()))
            again = self.run_("serve", "--app", "--port", str(port))                # もう一度開くと、動いている方の窓を出して終わる
            self.assertEqual(again.wait(20), 0)
            self.ask(port, "ping", {"window": {"x": 10, "y": 20, "w": 1500, "h": 900}})
            self.ask(port, "bye", {})                                                # 窓を閉じた
            self.assertEqual(app.wait(30), 0)
        finally:
            if app.poll() is None:
                app.kill()
            app.communicate()
            again.communicate()
        log = (self.dest / "data" / "souki.log").read_text(encoding="utf-8")
        self.assertEqual(log.count("窓を開くところ"), 2)
        self.assertIn("終わりました", log)
        self.assertNotIn("Traceback", log)
        self.assertEqual(json.loads((self.dest / "data" / "mado.json").read_text(encoding="utf-8")), {"x": 10, "y": 20, "w": 1500, "h": 900})
        self.assertEqual([p.name for p in (self.dest / "data").glob("*-wal")], [])

    def test_ports(self):
        """いつもの番号がふさがっていたら、空いた番号で開く。試す版は、本物の番号では開かない。"""
        cfg = self.dest / "config.json"
        was, port = cfg.read_text(encoding="utf-8"), free()
        with socket.socket() as s:
            s.bind(("127.0.0.1", port))
            s.listen()
            cfg.write_text(json.dumps({**json.loads(was), "port": port}), encoding="utf-8")
            app = self.run_("serve")
            try:
                got = None
                for _ in range(150):
                    try:
                        got = json.loads((self.dest / "data" / "ima.json").read_text(encoding="utf-8"))["port"]
                        if got != port and self.ask(got, "youu")["trial"]:
                            break
                    except (OSError, ValueError):
                        pass
                    time.sleep(0.1)
                self.assertIn(got, range(8770, 8780))
            finally:
                app.kill()
                app.communicate()
                cfg.write_text(was, encoding="utf-8")
        bad = self.run_("serve", "--port", "8768")
        self.assertIn("本物が使う番号", bad.communicate(timeout=20)[0])
        self.assertEqual(bad.returncode, 2)


if __name__ == "__main__":
    unittest.main()
