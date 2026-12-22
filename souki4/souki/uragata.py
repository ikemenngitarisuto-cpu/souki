# -*- coding: utf-8 -*-
"""裏の仕事。引っ越し → 見回り → 台帳の控え → 小さい絵 の順に、1つずつ進める。窓が閉じられたら、区切りのよい所でやめる。"""
import threading
import time
import traceback

from .hikkoshi import Hikkoshi, Yameta
from .torikomi import Torikomi

AIDA = 120               # 画面に戻ったときの見回りを、前の見回りから何秒あけるか


class Uragata:
    def __init__(self, d, basho, chiisai, log=print):
        self.d, self.basho, self.chiisai, self.log = d, basho, chiisai, log
        self.rev = 1                                 # 一覧が変わるたびに増える
        self.now = {"what": "", "done": 0, "total": 0}
        self.last, self.error, self.result = 0.0, "", {}
        self._ask, self._stop = threading.Event(), threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True, name="souki-uragata")

    def start(self) -> None:
        self._ask.set()
        self._t.start()

    def mimawari(self, force: bool = False) -> bool:
        """見回りを頼む。画面に戻ったときは force なし（続けて何度も見回らない）。"""
        if force or time.time() - self.last > AIDA:
            self._ask.set()
            return True
        return False

    def stop(self, wait: float = 20) -> None:
        self._stop.set()
        self._ask.set()
        if self._t.is_alive():
            self._t.join(wait)

    def state(self) -> dict:
        return {**self.now, "rev": self.rev, "last": self.last, "error": self.error, "result": self.result}

    def _say(self, what, done=0, total=0) -> None:
        self.now = {"what": what, "done": done, "total": total}

    def _one(self, name, job):
        """仕事を1つ。失敗しても、ほかの仕事は続ける。"""
        try:
            return job()
        except Yameta:
            return None
        except Exception as e:                       # noqa: BLE001
            self.error = f"{name}が途中で止まりました：{e}"
            self.log(traceback.format_exc())
            return None

    def _run(self) -> None:
        again = None
        while not self._stop.is_set():
            self._ask.wait(again)
            self._ask.clear()
            if self._stop.is_set():
                return
            self.error = ""
            r = self._one("引っ越し", lambda: Hikkoshi(self.d, self.basho, self._say, self._stop.is_set).run()) or {}
            if "照合" in r:
                self.rev += 1
                self.log(f"引っ越し: {r}")
            r = self._one("見回り", lambda: Torikomi(self.d, self.basho, self._say, self._stop.is_set).run()) or {}
            if r:
                self.result = {k: v for k, v in r.items() if k != "秒"}
                self.rev += bool(r["変わった"])
                self.log(f"見回り: 新しい絵 {r['新しい']}・動かした絵 {r['動かした']}・見えない絵 {r['見えない']}・読めない絵 {r['読めない']}（{r['秒']} 秒）")
            again = 8 if r.get("書きかけ") else None      # 書いている最中の絵があった。少し待って、もう一度見る
            self.last = time.time()
            self._say("")
            if not self._stop.is_set():
                self._one("台帳の控え", lambda: self.d.backup(self.basho.hikae))
                self._one("小さい絵", lambda: self.chiisai.fill(lambda: self._stop.is_set() or self._ask.is_set(), lambda: False))
