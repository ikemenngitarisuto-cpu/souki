# -*- coding: utf-8 -*-
"""専用の窓（Edge）で開く。タスクバーで、いまの想起やほかの道具とまとめられないように、窓に名札を付ける。"""
import ctypes
import os
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from ctypes import wintypes
from pathlib import Path

from .basho import read_json, write_json
from .server import IRIGUCHI

FMT = "{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}"       # System.AppUserModel（窓の名札）
STORE = "{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}"     # IPropertyStore


def find_edge():
    for env in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        p = Path(os.environ.get(env) or "?") / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        if p.is_file():
            return p
    return None


class Mado:
    """窓を開く・大きさを覚える・名札を付ける。"""

    def __init__(self, basho, log=print):
        self.basho, self.log = basho, log
        self.trial = bool(basho.trial)
        self.head = "【試す版】新しい想起" if self.trial else "新しい想起"      # 画面の題（gamen/main.js）の頭と同じ
        self.app_id = "Souki4.Trial" if self.trial else "Souki4.Ledger"
        self.icon = basho.gamen / ("tameshi.ico" if self.trial else "souki4.ico")
        self.memo = basho.data / "mado.json"

    def remember(self, g: dict) -> None:
        try:
            g = {k: int(g[k]) for k in ("x", "y", "w", "h")}
        except (KeyError, TypeError, ValueError):
            return
        if g["w"] >= 400 and g["h"] >= 300 and g != read_json(self.memo):
            write_json(self.memo, g)

    def command(self, edge, url: str) -> list:
        """専用の窓を開く命令。Edge の自動サインインと同期（お気に入り・パスワード・履歴が、この窓の入れ物に入ってくる）と、
        拡張機能（入れ物を作った直後に、その設定の画面が別の窓で開くことがある）は、想起には要らないので止める。"""
        g = {"x": 60, "y": 40, "w": 1700, "h": 1050, **(read_json(self.memo) or {})}
        return [edge, f"--app={url}", f"--user-data-dir={self.basho.data / 'souki4_edge'}", "--no-first-run", "--no-default-browser-check",
                "--disable-extensions", "--disable-sync", "--disable-features=msImplicitSignin",
                f"--window-size={g['w']},{g['h']}", f"--window-position={g['x']},{g['y']}"]

    def open(self, port: int) -> None:
        url, edge = f"http://127.0.0.1:{port}{IRIGUCHI}", find_edge() if sys.platform == "win32" else None
        if os.environ.get("SOUKI_TAMESHI"):          # 自動の試験では、窓を開かない
            self.log(f"窓を開くところ: {url}")
            return
        if not edge:
            webbrowser.open(url)
            return
        cmd = self.command(edge, url)
        subprocess.Popen([str(c) for c in cmd], creationflags=0x208, close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)      # 0x208 = 想起とは別に動かす

    def watch(self) -> None:
        """窓が現れたら名札を付け、Edge に戻されたら付け直す。付けられなくても、使うのには困らない。"""
        def run():
            try:
                w, fails = _Fuda(self), 0
            except Exception as e:                   # noqa: BLE001
                self.log(f"窓の名札の準備ができませんでした: {e}")
                return
            while fails < 5:
                try:
                    w.once()
                    fails = 0
                except Exception as e:               # noqa: BLE001
                    fails += 1
                    self.log(f"窓の名札を付けられませんでした: {e}")
                time.sleep(2)
        if sys.platform == "win32" and find_edge():
            threading.Thread(target=run, daemon=True, name="souki-fuda").start()


class _Guid(ctypes.Structure):
    _fields_ = [("b", ctypes.c_ubyte * 16)]

    def __init__(self, text):
        super().__init__((ctypes.c_ubyte * 16)(*uuid.UUID(text).bytes_le))


class _Key(ctypes.Structure):
    _fields_ = [("fmt", _Guid), ("pid", ctypes.c_uint32)]


class _Var(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("r", ctypes.c_ushort * 3), ("p", ctypes.c_void_p), ("pad", ctypes.c_void_p)]


class _Fuda:
    """窓の名札（AppUserModelID など）を読み書きする。"""

    def __init__(self, mado: Mado):
        self.m = mado
        self.user, self.shell, self.ole = ctypes.WinDLL("user32"), ctypes.WinDLL("shell32"), ctypes.WinDLL("ole32")
        self.user.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        self.user.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT]
        self.user.LoadImageW.restype = wintypes.HANDLE
        self.shell.SHGetPropertyStoreForWindow.argtypes = [wintypes.HWND, ctypes.POINTER(_Guid), ctypes.POINTER(ctypes.c_void_p)]
        self.ole.PropVariantClear.argtypes = [ctypes.POINTER(_Var)]
        self.ole.CoInitialize(None)
        self.proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def windows(self) -> list:
        """題が「新しい想起」で始まる Edge の窓。"""
        found = []

        def each(hwnd, _):
            cls, title = ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(200)
            self.user.GetClassNameW(hwnd, cls, 64)
            self.user.GetWindowTextW(hwnd, title, 200)
            if cls.value.startswith("Chrome_WidgetWin") and title.value.startswith(self.m.head) and self.user.IsWindowVisible(hwnd):
                found.append(hwnd)
            return True
        self.user.EnumWindows(self.proc(each), 0)
        return found

    def once(self) -> None:
        for hwnd in self.windows():
            store = ctypes.c_void_p()
            hr = self.shell.SHGetPropertyStoreForWindow(hwnd, ctypes.byref(_Guid(STORE)), ctypes.byref(store))
            if hr or not store:
                raise OSError(f"SHGetPropertyStoreForWindow {hr & 0xFFFFFFFF:#010x}")
            table = ctypes.cast(ctypes.cast(store, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
            K, V = ctypes.POINTER(_Key), ctypes.POINTER(_Var)
            release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])
            get, put = (ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, K, V)(table[n]) for n in (5, 6))
            commit = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(table[7])
            try:
                v = _Var()
                get(store, ctypes.byref(_Key(_Guid(FMT), 5)), ctypes.byref(v))
                now = ctypes.wstring_at(v.p) if v.vt == 31 and v.p else ""
                self.ole.PropVariantClear(ctypes.byref(v))
                if now == self.m.app_id:
                    continue
                py = Path(sys.executable).with_name("pythonw.exe")
                for pid, text in ((2, f'"{py}" "{self.m.basho.app / "main.py"}" serve --app'), (3, f"{self.m.icon},0"), (4, self.m.head), (5, self.m.app_id)):
                    buf = ctypes.create_unicode_buffer(text)
                    v = _Var(vt=31, p=ctypes.addressof(buf))
                    put(store, ctypes.byref(_Key(_Guid(FMT), pid)), ctypes.byref(v))
                commit(store)
            finally:
                release(store)
            for which, size in ((1, 32), (0, 16)):   # 大きいアイコン・小さいアイコン
                h = self.user.LoadImageW(None, str(self.m.icon), 1, size, size, 0x10)
                if h:
                    self.user.SendMessageW(hwnd, 0x80, which, h)
