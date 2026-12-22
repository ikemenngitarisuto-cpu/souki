# -*- coding: utf-8 -*-
"""画面とのやりとり（127.0.0.1 だけで待つ）。ほかのサイトのページから操作されないよう、宛先と出どころを確かめる。"""
import json
import mimetypes
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import APP_NAME, VERSION, dasu
from .chiisai import Chiisai, path_of
from .daichou import Daichou
from .uragata import Uragata

IRIGUCHI = "/souki4"     # 専用の窓が開く場所（タスクバーで、ほかの道具とまとめられないように名前を付ける）
KATA = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".ico": "image/x-icon"}
CSP = "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'"


class Alive:
    """窓が開いているか。画面は数秒ごとに知らせてくる。閉じた知らせのあと何も来なければ、終わってよい。"""
    BYE, SILENT = 8, 150         # 閉じた知らせのあと待つ秒数／知らせが無いまま待つ秒数（最小化中は間遠になる）

    def __init__(self):
        self.seen = self.bye = 0.0

    def ping(self):
        self.seen, self.bye = time.time(), 0.0

    def goodbye(self):
        self.bye = time.time()

    def slept(self, sec: float):
        """PC が眠っていた分は、待った時間に数えない。"""
        self.seen, self.bye = self.seen and self.seen + sec, self.bye and self.bye + sec

    def closed(self) -> bool:
        now = time.time()
        return bool(self.seen) and (bool(self.bye) and now - self.bye > self.BYE or now - self.seen > self.SILENT)


class Souki:
    """想起の本体。台帳・小さい絵・裏の仕事をまとめて持つ。"""

    def __init__(self, basho, log=print):
        self.basho, self.log = basho, log
        self.d = Daichou(basho.daichou)
        self.chiisai = Chiisai(self.d, basho)
        self.ura = Uragata(self.d, basho, self.chiisai, log)
        self.alive, self._kao = Alive(), {}
        self.on_window = lambda g: None              # 窓の大きさと場所が変わったとき

    def close(self) -> None:
        self.ura.stop()
        self.chiisai.close()
        self.d.close()

    # ---- 画面からの頼みごと。戻り値がそのまま JSON になる
    def get_youu(self, q):
        return {"app": APP_NAME, "version": VERSION, "trial": bool(self.basho.trial), "images": self.d.one("SELECT COUNT(*) FROM image WHERE gone=0"), "rolls": self.d.one("SELECT COUNT(*) FROM roll"),
                "moved": self.d.get("hikkoshi"), **self.ura.state()}

    def get_narabi(self, q):
        rev, out = self.ura.rev, dasu.narabi(self.d)
        for k in out["kids"]:
            if k["id"] not in self._kao or self._kao[k["id"]] and not path_of(self.d, self._kao[k["id"]]["image"]):
                self._kao[k["id"]] = dasu.kao(self.d, k["id"])
            k["kao"] = self._kao[k["id"]]
        return {**out, "rev": rev}

    def get_taba(self, q):
        return dasu.hiraku(self.d, int(q["id"]))

    def get_kuwashiku(self, q):
        return dasu.kuwashiku(self.d, int(q["id"]))

    def post_ping(self, b):
        self.alive.ping()
        g = b.get("window")
        if isinstance(g, dict):
            self.on_window(g)
        if b.get("back"):
            self.ura.mimawari()
        return self.get_youu({})

    def post_bye(self, b):
        self.alive.goodbye()
        return {}

    def post_mimawari(self, b):
        self.ura.mimawari(force=True)
        return {}

    def post_folder(self, b):
        p = path_of(self.d, int(b["id"]))
        if not p:
            return {"error": "絵のファイルが見つかりません。動かしたか、消したのかもしれません。"}
        if sys.platform == "win32" and not os.environ.get("SOUKI_TAMESHI"):
            subprocess.Popen(f'explorer /select,"{os.path.normpath(p)}"')      # noqa: S603  場所は台帳にある絵だけ
        return {"ok": True}


class Handler(BaseHTTPRequestHandler):
    server_version, protocol_version = "Souki", "HTTP/1.1"
    timeout = 60

    def log_message(self, *a):
        pass

    def _send(self, code: int, body: bytes, kind: str, cache: str = "no-store", **head) -> None:
        self.send_response(code)
        for k, v in {"Content-Type": kind, "Content-Length": len(body), "Cache-Control": cache, "X-Content-Type-Options": "nosniff",
                     "Content-Security-Policy": CSP, "Cross-Origin-Resource-Policy": "same-origin", **head}.items():
            self.send_header(k.replace("_", "-"), str(v))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace"), "application/json; charset=utf-8")

    def _safe(self, post: bool) -> bool:
        """宛先がこの PC の想起で、出どころが想起の画面のときだけ受ける。"""
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origin = self.headers.get("Origin")
        ok = self.headers.get("Host") in hosts and (origin is None and not post or origin in {"http://" + h for h in hosts})
        if post and ok:
            ok = (self.headers.get("Content-Type") or "").startswith("application/json")
        return ok

    def _do(self, method: str) -> None:
        app = self.server.app
        u = urlparse(self.path)
        try:
            body = {}
            if method == "post":
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(min(n, 1_000_000))
                body = json.loads(raw or b"{}") if n <= 1_000_000 else None
            if not self._safe(method == "post") or not isinstance(body, dict):
                return self._json({"error": "この画面からは使えません。"}, 403)
            if u.path.startswith("/api/"):
                job = getattr(app, f"{method}_{u.path[5:]}", None)
                out = job(body if method == "post" else {k: v[0] for k, v in parse_qs(u.query).items()}) if job else None
                return self._json(out if out is not None else {"error": "見つかりません。"}, 200 if out is not None else 404)
            return self._file(app, u) if method == "get" else self._json({"error": "見つかりません。"}, 404)
        except (ConnectionError, TimeoutError):
            self.close_connection = True             # 画面が先に閉じた・別の絵に移った
        except (KeyError, ValueError, TypeError):
            self._json({"error": "頼み方がまちがっています。"}, 400)
        except Exception as e:                       # noqa: BLE001
            app.log(f"{method} {u.path}: {type(e).__name__}: {e}")
            self._json({"error": "うまくいきませんでした。もう一度試してください。"}, 500)

    def _file(self, app, u) -> None:
        head, _, name = u.path.strip("/").rpartition("/")
        if u.path == IRIGUCHI:
            return self._send(302, b"", "text/plain", Location="/")
        if head in ("t", "e") and name.isdigit():
            if head == "t":
                got = app.chiisai.get(int(name))
                if got:                              # 借り物の小さい絵は、覚えさせない（できあがったら替わるように）
                    return self._send(200, got[0], got[1], "private, max-age=31536000, immutable" if got[2] and u.query else "no-store")
            else:
                app.chiisai.last = time.time()       # 見ている間は、裏で小さい絵を作らない
                p = path_of(app.d, int(name))
                if p:
                    return self._send(200, p.read_bytes(), mimetypes.guess_type(p.name)[0] or "image/png", "private, max-age=3600")
            return self._json({"error": "絵が見つかりません。"}, 404)
        if u.path in ("/", "/favicon.ico"):
            head, name = "gamen", "index.html" if u.path == "/" else ("tameshi.ico" if app.basho.trial else "souki4.ico")
        f = app.basho.gamen / name
        if head == "gamen" and f.suffix in KATA and f.parent == app.basho.gamen and f.is_file():
            return self._send(200, f.read_bytes(), KATA[f.suffix])
        return self._json({"error": "見つかりません。"}, 404)

    def do_GET(self):
        self._do("get")

    def do_POST(self):
        self._do("post")


class Server(ThreadingHTTPServer):
    """二重に起動したときに気付けるよう、Windows では番号（ポート）をひとり占めにする。"""
    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"
    request_queue_size = 64

    def __init__(self, app, port: int):
        self.app = app
        super().__init__(("127.0.0.1", port), Handler)

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            super().handle_error(request, client_address)


def watch_closed(srv) -> None:
    """専用の窓が閉じられたら、サーバを終える。"""
    def run():
        last = time.time()
        while not srv.app.alive.closed():
            time.sleep(1)
            gap, last = time.time() - last, time.time()
            if gap > 20:
                srv.app.alive.slept(gap)
        srv.app.log("窓が閉じられたので終わります")
        srv.shutdown()
    threading.Thread(target=run, daemon=True, name="souki-closed").start()
