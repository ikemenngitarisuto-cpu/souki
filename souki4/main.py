# -*- coding: utf-8 -*-
"""想起の入口。

  python main.py serve --app     専用の窓で開く（起動.bat と同じ。窓を閉じると終わる）
  python main.py serve           サーバだけ動かす（Ctrl+C で終わる）
  python main.py mimawari        画面を出さずに、引っ越しと見回りだけをする
"""
import argparse
import json
import sys
import threading
import time
import traceback
import urllib.request

from souki import APP_NAME, VERSION
from souki.basho import REAL_PORTS, Basho, Tomaru, read_json, write_json

AKI = range(8770, 8780)      # いつもの番号がふさがっていたときに使う番号


def log(msg) -> None:
    try:
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}", flush=True)
    except (OSError, ValueError, AttributeError):
        pass


def to_file(basho) -> None:
    """黒い窓なし（pythonw）で動くときは、記録をファイルに書く（2MB を超えたら、1つ前を .old に回す）。"""
    basho.data.mkdir(parents=True, exist_ok=True)
    if basho.log.exists() and basho.log.stat().st_size > 2_000_000:
        basho.log.replace(basho.log.with_suffix(".log.old"))
    sys.stdout = sys.stderr = open(basho.log, "a", encoding="utf-8", buffering=1, errors="replace")      # noqa: SIM115


def tell(msg: str) -> None:
    """人に見せる知らせ。"""
    log(msg)
    if sys.platform == "win32" and (sys.stdout is None or getattr(sys.stdout, "name", "").endswith("souki.log")):
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, str(msg), "新しい想起", 0x40)


def running(basho, port: int) -> bool:
    """この番号で、この想起がもう動いているか。"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/youu", timeout=5) as r:
            other = json.load(r)
    except (OSError, ValueError):
        return False
    return other.get("app") == APP_NAME and other.get("trial") == bool(basho.trial)


def serve(a, basho) -> int:
    from souki.mado import Mado
    from souki.server import Server, Souki, watch_closed
    if basho.trial is not None and a.port in REAL_PORTS:
        raise Tomaru(f"試す版は、本物が使う番号（{a.port}）では開けません。")
    mado, srv, memo = Mado(basho, log), None, basho.data / "ima.json"
    last = (read_json(memo) or {}).get("port")       # 前に空いた番号で開いていたら、まだ動いていないかを先に見る
    if last in AKI and not a.port and running(basho, last):
        mado.open(last)
        return 0
    for port in [a.port] if a.port else [basho.port, *AKI]:
        try:
            srv = Server(None, port)
            break
        except OSError:
            if running(basho, port):
                mado.open(port)                      # もう動いている。窓だけ開く
                return 0
    if not srv:
        tell(f"番号 {port} を、ほかのプログラムが使っているので開けません。")
        return 1
    log(f"{APP_NAME} {VERSION}{'（試す版）' if basho.trial else ''}  番号 {port}")
    basho.data.mkdir(parents=True, exist_ok=True)
    write_json(memo, {"port": port})
    app = srv.app = Souki(basho, log)
    app.on_window = mado.remember
    try:
        app.ura.start()
        if a.app:
            threading.Timer(0.3, mado.open, [port]).start()
            mado.watch()
            watch_closed(srv)
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        app.close()
        log("終わりました")
    return 0


def mimawari(a, basho) -> int:
    from souki.server import Souki
    app = Souki(basho, log)
    try:
        last = [0.0]

        def say(what, done=0, total=0):
            if time.time() - last[0] > 5:
                last[0] = time.time()
                log(f"{what} {done:,} / {total:,}" if total else what)
        from souki.hikkoshi import Hikkoshi
        from souki.torikomi import Torikomi
        log(json.dumps(Hikkoshi(app.d, basho, say).run(), ensure_ascii=False))
        log(json.dumps({k: v for k, v in Torikomi(app.d, basho, say).run().items() if k != "見えない置き場"}, ensure_ascii=False))
    finally:
        app.close()
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="souki", description=f"{APP_NAME} — ComfyUI で作った絵の台帳")
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="画面を開く")
    s.add_argument("--port", type=int)
    s.add_argument("--app", action="store_true", help="専用の窓で開き、窓を閉じたら終わる")
    sub.add_parser("mimawari", help="引っ越しと見回りだけをする")
    a = ap.parse_args(argv)
    try:
        basho = Basho()
        if getattr(a, "app", False) or sys.stdout is None:
            to_file(basho)
        return {"serve": serve, "mimawari": mimawari}[a.cmd](a, basho)
    except Tomaru as e:
        tell(str(e))
        return 2
    except Exception as e:                           # noqa: BLE001
        log(traceback.format_exc())
        tell(f"想起を開けませんでした。\n\n{e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
