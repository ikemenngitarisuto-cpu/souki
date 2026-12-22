# -*- coding: utf-8 -*-
"""公開してよい中身か、決まりどおりの作りかを、ファイルの文字だけで確かめる（漏れの検査）。

子の名前との照らし合わせは、名前の一覧を外に出せないので、ここではしない（届ける係が手元でする）。
"""
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MOJI = {".py", ".js", ".mjs", ".css", ".html", ".md", ".bat"}
YOI = MOJI | {".ico", ".txt"}                                # これ以外の物（絵・台帳・学んだ重みなど）は置かない
DAME = {"人の名前が入った場所": r"[A-Za-z]:[\\/]+Users[\\/]+(?!Public)[^\\/\s\"'%<{]+",
        "メール": r"[\w.+-]+@(?!users\.noreply\.github\.com|anthropic\.com)[\w-]+\.[\w.]+",
        "鍵": r"AIza[\w-]{30}|gh[pousr]_\w{30}|github_pat_\w{20}|sk-[\w-]{20}|hf_\w{30}|AKIA[A-Z0-9]{16}|-----BEGIN [A-Z ]*PRIVATE KEY",
        "PC の中の場所": r"\b[D-Zd-z]:[\\/]{1,2}[\w぀-鿿]"}


class MoreTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        got = subprocess.run(["git", "-c", "core.quotepath=off", "ls-files", "-co", "--exclude-standard", "."], cwd=ROOT, capture_output=True, encoding="utf-8")
        cls.files = [ROOT / f for f in got.stdout.splitlines()] if got.returncode == 0 and got.stdout else \
            [p for p in ROOT.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
        cls.text = {p.relative_to(ROOT).as_posix(): p.read_text(encoding="utf-8") for p in cls.files if p.suffix in MOJI}

    def test_files(self):
        self.assertGreater(len(self.text), 25)
        self.assertEqual([str(p) for p in self.files if p.suffix not in YOI], [])
        self.assertEqual([p.name for p in self.files if p.stat().st_size > 200_000], [])

    def test_leak(self):
        for name, text in self.text.items():
            for what, pattern in DAME.items():
                hit = re.search(pattern, text)
                with self.subTest(file=name, what=what):
                    self.assertFalse(hit and name != "tests/test_more.py", hit)

    def test_rules(self):
        """1ファイル500行まで。いまの想起の台帳を知っているのは mukashi.py だけ。ほかの道具の記録は、読むだけの係を通す。"""
        self.assertEqual({n: len(t.splitlines()) for n, t in self.text.items() if len(t.splitlines()) > 500}, {})
        code = {n: t for n, t in self.text.items() if n.startswith("souki/") or n == "main.py"}
        self.assertEqual([n for n, t in code.items() if '"souki.db"' in t], ["souki/basho.py", "souki/mukashi.py"])
        self.assertEqual([n for n, t in code.items() if "sqlite3.connect" in t], ["souki/chiisai.py", "souki/daichou.py", "souki/yomudake.py"])
        self.assertIn("mode=ro", code["souki/yomudake.py"])
        self.assertNotIn("0.0.0.0", "".join(code.values()))

    def test_list(self):
        """配るファイルの一覧に、足し忘れ・消し忘れが無い。"""
        ns = {}
        exec(self.text["tools/kubaru.py"], ns)       # noqa: S102  自分のファイル
        want = {n for n in (p.relative_to(ROOT).as_posix() for p in self.files) if not n.startswith(("tests/", "tools/"))}
        self.assertEqual(set(ns["FILES"]), want)


if __name__ == "__main__":
    unittest.main()
