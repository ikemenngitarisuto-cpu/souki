# -*- coding: utf-8 -*-
"""サーバ：画面に出す中身・絵の出し方・よその画面から使えないこと・試す版の守り・閉じ方。"""
import http.client
import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

import tukurimono as T
from PIL import Image
from souki.basho import Basho, Tomaru, write_json
from souki.mado import Mado
from souki.server import Server, Souki


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        w = cls.w = T.Sekai(cls.tmp.name)
        siro = w.kid("シロ")
        for k in range(5):
            w.head(w.register(w.comfy("beach, 1girl", T.T0 + k * 60, im=T.moyou(k, (1200, 900)), lora="kid/siro_v1.safetensors")), siro, box=(0.7, 0.1, 0.9, 0.4))
        w.yonabe("night", T.T0 + 90000, True, "◎")
        w.yonabe("night", T.T0 + 90001, False)
        w.close()
        cls.b = w.app()
        cls.srv = Server(None, 0)
        cls.app = cls.srv.app = Souki(cls.b, lambda m: None)
        cls.port = cls.srv.server_address[1]
        cls.app.ura.start()
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        for _ in range(200):
            if cls.app.ura.last:
                break
            time.sleep(0.05)

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.app.close()
        left = [p.name for p in cls.b.data.glob("*-wal")]
        cls.tmp.cleanup()
        assert not left, f"書き残しがある: {left}"

    def ask(self, path, body=None, **head):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.port}"} if body is not None else {}
        h.update({k.replace("_", "-"): v for k, v in head.items()})
        c.request("POST" if body is not None else "GET", path, json.dumps(body) if body is not None else None, h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data, r.headers

    def api(self, name, body=None):
        return json.loads(self.ask("/api/" + name, body)[1])

    def test_list(self):
        d = self.api("narabi")
        self.assertEqual(len(d["rolls"]), 2)
        yo, sea = d["rolls"]
        self.assertEqual((yo[2], yo[3], yo[6], yo[7]), (1, 2, 1, 1))
        self.assertEqual((sea[2], sea[7], sea[10]), (5, 0, [[1, 5, 5, 5]]))
        self.assertEqual(sea[8], 100)                # 顔が右にある横長の絵は、右に寄せて出す
        self.assertEqual((d["kids"][0]["name"], d["kids"][0]["n"], d["kids"][0]["kao"]["x1"]), ("シロ", 5, 0.7))

    def test_open(self):
        roll = self.api("narabi")["rolls"][1][0]
        d = self.api(f"taba?id={roll}")
        self.assertEqual((d["positive"], len(d["images"]), d["images"][0]["kids"]), ("beach, 1girl", 5, [[1, 1, "あなたが決めた子です"]]))
        k = self.api(f"kuwashiku?id={d['images'][0]['id']}")
        self.assertEqual((k["seed"], k["steps"], k["sampler"], k["loras"], k["ui"]), ("1001", 28, "euler", [["kid/siro_v1.safetensors", 0.8]], True))
        self.assertEqual(self.ask("/api/taba?id=99")[0], 404)
        self.assertEqual(self.ask("/api/taba?id=x")[0], 400)

    def test_pictures(self):
        i = self.api("narabi")["rolls"][1][4]
        s, data, h = self.ask(f"/t/{i}?v=1")
        self.assertEqual((s, h["Content-Type"], Image.open(io.BytesIO(data)).size), (200, "image/webp", (640, 480)))
        self.assertIn("immutable", h["Cache-Control"])
        s, data, h = self.ask(f"/e/{i}")
        self.assertEqual((s, h["Content-Type"], Image.open(io.BytesIO(data)).size), (200, "image/png", (1200, 900)))
        self.assertEqual(self.ask("/t/999")[0], 404)
        self.assertTrue(self.app.d.one("SELECT dhash FROM image WHERE id=?", i))

    def test_borrow(self):
        """すぐに作れないときは、いまの想起の小さい絵を借りる（覚えさせない）。できあがったら、そちらを出す。"""
        i = self.api("narabi")["rolls"][1][4] % 5 + 1        # 表紙でない絵
        p = self.w.old / "data" / "thumbs" / f"{i:02x}" / f"{i}.jpg"
        p.parent.mkdir(parents=True, exist_ok=True)
        T.moyou(1, (36, 48)).save(p)
        c, gate = self.app.chiisai, threading.Event()
        with c.lock:
            c.con.execute("DELETE FROM t WHERE image=?", (i,))
        real, c._make = c._make, lambda *a: (gate.wait(5), type(c)._make(c, *a))[1]
        try:
            s, data, h = self.ask(f"/t/{i}?v=1")
            self.assertEqual((s, h["Content-Type"], h["Cache-Control"]), (200, "image/jpeg", "no-store"))
            gate.set()
            for _ in range(100):
                if self.ask(f"/t/{i}?v=1")[2]["Content-Type"] == "image/webp":
                    break
                time.sleep(0.02)
            self.assertEqual(self.ask(f"/t/{i}?v=1")[2]["Content-Type"], "image/webp")
        finally:
            c._make = real
            p.unlink()

    def test_safe(self):
        """よその画面・よその宛先からは使えない。フォルダの外の物は出さない。"""
        me = f"http://127.0.0.1:{self.port}"
        self.assertEqual(self.ask("/api/youu", Host="evil.example")[0], 403)
        self.assertEqual(self.ask("/api/youu", Origin="http://evil.example")[0], 403)
        self.assertEqual(self.ask("/api/mimawari", {}, Origin="http://evil.example")[0], 403)
        self.assertEqual(self.ask("/api/mimawari", {}, Content_Type="text/plain")[0], 403)
        self.assertEqual(self.ask("/api/mimawari", {}, Origin=me)[0], 200)
        for bad in ("/gamen/../main.py", "/gamen/..%2fmain.py", "/config.json", "/gamen/x.js", "/data/daichou.db", "/api/close", "/api/__init__"):
            self.assertEqual(self.ask(bad)[0], 404, bad)
        self.assertEqual(self.ask("/")[2]["Cross-Origin-Resource-Policy"], "same-origin")
        self.assertIn(b"main.js", self.ask("/")[1])
        self.assertEqual(self.ask("/souki4")[2]["Location"], "/")

    def test_alive(self):
        a = type(self.app.alive)()
        self.assertFalse(a.closed())                 # まだ窓が開いていない
        a.ping()
        a.goodbye()
        self.assertFalse(a.closed())                 # 読み直しかもしれないので、すぐには終わらない
        a.bye -= a.BYE + 1
        self.assertTrue(a.closed())
        a.ping()
        self.assertFalse(a.closed())
        a.seen -= 9000                               # PC が眠っていた
        self.assertTrue(a.closed())
        a.slept(9000)
        self.assertFalse(a.closed())

    def test_window(self):
        """専用の窓は、Edge の自動サインイン・同期・拡張機能を使わず、前と同じ大きさと場所で開く。"""
        m = Mado(self.b, lambda m: None)
        m.remember({"x": 5, "y": 6, "w": 1200, "h": 800})
        m.remember({"x": 5, "y": 6, "w": 160, "h": 28})                     # しまったときの大きさは覚えない
        cmd = m.command("msedge.exe", "http://127.0.0.1:1/")
        self.assertLessEqual({"--disable-extensions", "--disable-sync", "--disable-features=msImplicitSignin", "--window-size=1200,800", "--window-position=5,6",
                              f"--user-data-dir={self.b.data / 'souki4_edge'}"}, set(cmd))

    def test_trial(self):
        """試す版は、本物の番号と、見本の外のフォルダでは開けない。"""
        app = Path(self.tmp.name) / "trial"
        app.mkdir()
        write_json(app / "試す版.json", {})
        for cfg, ok in (({"port": 8769}, True), ({"port": 8765}, False), ({"port": 8768}, False), ({"port": 8769, "yonabe": str(self.w.yo)}, False),
                        ({"port": 8769, "mukashi": str(app / "見本")}, True), ({"port": 8769, "mukashi": str(self.w.old)}, False)):
            write_json(app / "config.json", cfg)
            if ok:
                self.assertTrue(Basho(app).trial is not None)
            else:
                self.assertRaises(Tomaru, Basho, app)


if __name__ == "__main__":
    unittest.main()
