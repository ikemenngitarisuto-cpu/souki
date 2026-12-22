# -*- coding: utf-8 -*-
"""画面を Edge で動かして確かめる。playwright か Edge が無ければ飛ばす（SOUKI_GAMEN=1 なら、飛ばさずに失敗にする）。"""
import os
import tempfile
import threading
import time
import unittest

import tukurimono as T
from souki import hikkoshi
from souki.server import Server, Souki

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None
MUST, YORU, H = os.environ.get("SOUKI_GAMEN") == "1", T.T0 + 86400 * 20 + 12 * 3600, 3600       # YORU＝夜鍋の晩の 22 時
os.environ["SOUKI_TAMESHI"] = "1"        # フォルダを開かない


@unittest.skipUnless(sync_playwright or MUST, "playwright がありません")
class GamenTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        try:
            cls.edge = cls.pw.chromium.launch(channel="msedge")
        except Exception:
            cls.pw.stop()
            if MUST:
                raise
            raise unittest.SkipTest("Edge がありません") from None

    @classmethod
    def tearDownClass(cls):
        cls.edge.close()
        cls.pw.stop()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.w, self.srv, self.bad = T.Sekai(self.tmp.name), None, []

    def tearDown(self):
        if self.srv:
            self.page.close()
            self.srv.shutdown()
            self.srv.server_close()
            self.srv.app.close()
        self.w.con.close()
        self.w.y.close()
        self.tmp.cleanup()
        self.assertEqual(self.bad, [], "画面でエラーが出た")

    def start(self, w=2560, h=1440, wait=".card"):
        self.srv = Server(None, 0)
        self.app = self.srv.app = Souki(self.w.app(), lambda m: None)
        self.app.ura.start()
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        p = self.page = self.edge.new_page(viewport={"width": w, "height": h}, device_scale_factor=1.5, locale="ja-JP", timezone_id="Asia/Tokyo")
        p.set_default_timeout(10000)
        p.on("pageerror", lambda e: self.bad.append(str(e)))
        p.on("console", lambda m: self.bad.append(m.text) if m.type == "error" else None)
        p.goto(f"http://127.0.0.1:{self.srv.server_address[1]}/")
        p.wait_for_selector(wait)
        return p

    def world(self):
        """シロ 3束（1つは「たぶん」）、ヒナ 1束、夜鍋 1束（合格 3・落選 2）、子の無い束 1つ。"""
        w = self.w
        siro, hina = w.kid("シロ"), w.kid("ヒナ")

        def roll(text, t, n, kid=None, state="confirmed"):
            for k in range(n):
                w.head(w.register(w.comfy(text, t + k * 60, im=T.moyou(w.n, (300, 400)))), kid, state)
        roll("umi", T.T0, 14, siro)
        roll("umi", T.T0 + 9 * H, 2, siro)
        roll("mori", T.T0 + 86400 * 3, 3, siro, "review")
        roll("machi", T.T0 + 86400 * 40, 4, hina)
        roll("heya", T.T0 + 86400 * 41, 1)
        for k, (ok, mark) in enumerate(((True, "○"), (True, "◎"), (True, "○"), (False, ""), (False, ""))):
            w.yonabe("yoru", YORU + 5 * H + k * 60, ok, mark, im=T.moyou(w.n, (300, 400)))

    def heads(self):
        return self.page.eval_on_selector_all("h2", "l => l.map(e => e.textContent)")

    def cards(self):
        return self.page.locator(".card").count()

    def test_list_and_filters(self):
        self.world()
        p = self.start()
        self.assertEqual(self.cards(), 6)
        self.assertEqual(p.title(), "新しい想起")
        self.assertTrue(p.locator("#trial").is_hidden())
        self.assertIn("12月21日の夜夜鍋で合格　1束・3枚", " ".join(h.replace("2025年", "") for h in self.heads()))      # 朝3時の夜鍋は、前の日の夜
        self.assertEqual(p.eval_on_selector_all(".kid span", "l => l.map(e => e.firstChild.textContent)"), ["みんな", "シロ", "ヒナ"])
        p.locator(".kid", has_text="シロ").click()
        self.assertEqual((self.cards(), p.locator(".cap b.maybe").inner_text()), (3, "たぶん シロ"))
        self.assertEqual(len(self.heads()), 1)                               # 絞ったら月ごと
        p.get_by_text("「たぶん」の絵も出す").click()
        self.assertEqual(self.cards(), 2)
        p.get_by_text("「たぶん」の絵も出す").click()
        p.locator(".kid", has_text="シロ").click()                          # もう一度押すと、外れる
        self.assertEqual(self.cards(), 6)
        p.locator("[data-month]").last.click()
        self.assertEqual(self.cards(), 2)
        p.locator("[data-month]").last.click()
        p.get_by_text("★ 好き").click()
        self.assertEqual((self.cards(), p.locator(".n").inner_text()), (1, "3枚"))
        p.get_by_text("隠した絵も出す").click()
        self.assertEqual(p.locator(".n").inner_text(), "5枚")
        p.get_by_text("★ 好き").click()
        first = p.locator(".card").first.get_attribute("data-roll")
        p.get_by_text("古い順").click()
        self.assertEqual(p.locator(".card").last.get_attribute("data-roll"), first)
        p.get_by_text("ランダム").click()
        self.assertEqual((self.cards(), len(self.heads())), (6, 1))

    def test_flip_and_open(self):
        self.world()
        p = self.start()
        card = p.locator(".card.many", has_text="14枚")
        card.scroll_into_view_if_needed()
        src, box = card.locator("img").get_attribute("src"), card.locator(".pic").bounding_box()
        got = set()
        for f in (0.05, 0.4, 0.95):                                          # 横に動かすと、めくれる
            p.mouse.move(box["x"] + box["width"] * f, box["y"] + 90)
            p.wait_for_function("e => e.querySelector('.scrub i.on')", arg=card.element_handle())
            got.add(card.locator("img").get_attribute("src"))
        self.assertEqual(len(got), 3)
        last = card.locator("img").get_attribute("src")
        p.mouse.click(box["x"] + box["width"] * 0.95, box["y"] + 90)          # めくって見えていた絵が開く
        big = p.locator(".frame img.ok")
        big.wait_for()
        self.assertEqual(big.get_attribute("src").split("/")[2], last.split("/")[2])
        self.assertEqual((p.locator(".strip small").inner_text(), p.locator(".film button").count()), ("14 / 14枚", 14))
        self.assertIn("シロ", p.locator(".info h3").inner_text())
        p.locator("#more dl").wait_for()
        self.assertIn("mihon", p.locator("#more").inner_text())
        p.keyboard.press("ArrowDown")                                        # 束の中を回る
        self.assertEqual(p.locator(".strip small").inner_text(), "1 / 14枚")
        p.keyboard.press("ArrowUp")
        self.assertEqual(p.locator(".strip small").inner_text(), "14 / 14枚")
        now = p.locator(".card.now").get_attribute("data-roll")
        p.keyboard.press("ArrowLeft")                                        # となりの束
        p.wait_for_function("n => document.querySelector('.card.now')?.dataset.roll !== n", arg=now)
        p.keyboard.press("ArrowRight")
        p.wait_for_function("n => document.querySelector('.card.now')?.dataset.roll === n", arg=now)
        p.keyboard.press("Space")
        self.assertTrue(p.locator("#open.wide").is_visible())
        p.keyboard.press("Escape")
        self.assertEqual(p.locator("#open.wide").count(), 0)
        p.get_by_text("フォルダで見る").click()
        p.keyboard.press("Escape")
        self.assertTrue(p.locator("#open").is_hidden())
        p.mouse.move(5, 5)
        self.assertEqual(card.locator("img").get_attribute("src"), src)      # マウスが離れたら、表紙に戻る

    def test_new_picture(self):
        """新しい絵が入ったら、更新で並ぶ。絵を開いているときは、勝手に並べ替えない。"""
        self.world()
        p = self.start()
        p.locator(".card").last.click()
        p.locator(".frame img.ok").wait_for()
        self.w.comfy("atarashii", T.T0 + 86400 * 50)
        p.locator("#reload").click()
        p.locator("#fresh").wait_for()
        self.assertEqual(self.cards(), 6)
        p.locator("#fresh").click()
        p.wait_for_function("() => document.querySelectorAll('.card').length === 7")
        self.assertTrue(p.locator("#open").is_visible())                     # 開いていた絵は、開いたまま

    def test_first_move(self):
        """はじめの引っ越しは、進みぐあいを見せて、終わったら数が合ったことを知らせる。"""
        self.world()
        old, hikkoshi.KUGIRI = hikkoshi.KUGIRI, 1
        read, gate = hikkoshi.Mukashi.images, threading.Event()
        try:
            hikkoshi.Mukashi.images = lambda m, ids: (gate.wait(0.3), read(m, ids))[1]
            p = self.start(wait=".move progress")
            self.assertIn("引っ越しています", p.locator(".move").inner_text())
            self.assertEqual(self.cards(), 0)
            gate.set()
            p.wait_for_selector(".card")
            p.locator("#note").wait_for()
        finally:
            hikkoshi.KUGIRI, hikkoshi.Mukashi.images = old, read
        self.assertIn("絵 24・頭 24・確定 20・ちがう 0・子 2・参照画像 0 が、全部そろっています", p.locator("#note").inner_text())
        p.get_by_text("閉じる", exact=True).click()
        self.assertTrue(p.locator("#note").is_hidden())

    def test_layout(self):
        """4K（150%）と、小さめの窓で、はみ出し・小さすぎる字・重なりが無い。開いても、上の段の高さが変わらない。"""
        self.world()
        p = self.start()
        for w, h in ((2560, 1440), (1700, 1050), (1280, 800)):
            p.set_viewport_size({"width": w, "height": h})
            for opened in (False, True):
                with self.subTest(w=w, opened=opened):
                    if opened:
                        top = p.locator("header").bounding_box()["height"]
                        p.locator(".card").first.click()
                        p.locator(".frame img.ok").wait_for()
                        if w > 1500:
                            self.assertEqual(p.locator("header").bounding_box()["height"], top)
                    p.wait_for_timeout(150)                                  # 幅が変わったあとの並べ直しを待つ
                    r = p.evaluate("""() => {
                      const seen = [...document.querySelectorAll('body *')].filter(e => e.offsetParent && [...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim()));
                      const box = e => e.getBoundingClientRect(), hit = (a, b) => a.right > b.left + 1 && b.right > a.left + 1 && a.bottom > b.top + 1 && b.bottom > a.top + 1;
                      const row = [...document.querySelectorAll('.bar > *')].filter(e => e.offsetWidth).map(box);
                      return {over: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                        small: Math.min(...seen.map(e => parseFloat(getComputedStyle(e).fontSize))),
                        low: Math.min(...[...document.querySelectorAll('header button, .info button')].filter(e => e.offsetHeight).map(e => e.offsetHeight)),
                        hits: row.some((a, i) => row.some((b, j) => i < j && hit(a, b)))};
                    }""")
                    self.assertLessEqual(r["over"], 0)
                    self.assertGreaterEqual(r["small"], 15)
                    self.assertGreaterEqual(r["low"], 36)
                    self.assertFalse(r["hits"])
            p.keyboard.press("Escape")


if __name__ == "__main__":
    unittest.main()
