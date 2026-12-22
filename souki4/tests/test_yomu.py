# -*- coding: utf-8 -*-
"""絵から条件を読む所：いまの想起（souki.py）と同じ答えになるか。設計図を縮めて戻せるか。"""
import importlib.util
import json
import sys
import unittest
from pathlib import Path

import tukurimono as T
from souki import sekkei, yomu

OLD = Path(__file__).resolve().parents[2] / "souki.py"
MIHON = Path(__file__).resolve().parents[2] / "tests" / "fixtures"


def link(n, s=0):
    return [str(n), s]


def text_node(text, title="Positive", ct="CLIPTextEncode", key="text"):
    return {"class_type": ct, "inputs": {key: text}, "_meta": {"title": title}}


def with_text(**nodes):
    """サンプラと、文章のところだけを差し替えた設計図。"""
    api, _ = T.workflow("x", 7)
    api.update({k.strip("_"): v for k, v in nodes.items()})
    return api


CASES = {
    "ふつう": T.workflow("1girl, (smile:1.2), beach", 12345, lora="a/b.safetensors")[0],
    "つなぐ": with_text(_6={"class_type": "CLIPTextEncode", "inputs": {"text": link(20)}},
                    _20={"class_type": "StringConcatenate", "inputs": {"string_a": link(21), "string_b": link(22), "delimiter": ", "}},
                    _21=text_node("1girl, blue eyes", "キャラ", "PrimitiveStringMultiline", "value"), _22=text_node("sailor", "服", "PrimitiveStringMultiline", "value")),
    "置き換え": with_text(_6={"class_type": "CLIPTextEncode", "inputs": {"text": link(20)}},
                     _20={"class_type": "RegexReplace", "inputs": {"string": link(21), "regex_pattern": "BLUE", "replace": "red", "case_insensitive": True, "count": 0}},
                     _21=text_node("1girl, blue eyes, blue hair", ct="StringConstant", key="string")),
    "切り替え": with_text(_6={"class_type": "CLIPTextEncode", "inputs": {"text": link(20)}},
                     _20={"class_type": "Switch any", "inputs": {"switch": False, "on_true": link(21), "on_false": link(22)}},
                     _21=text_node("A", ct="StringConstant", key="string"), _22=text_node("B side", ct="StringConstant", key="string")),
    "ControlNet": with_text(_3={"class_type": "KSamplerAdvanced", "inputs": {"noise_seed": 5, "steps": 20, "positive": link(30, 0), "negative": link(30, 1)}},
                            _30={"class_type": "ControlNetApplyAdvanced", "inputs": {"positive": link(6), "negative": link(7), "image": link(31)}}),
    "LoRA の束": with_text(_40={"class_type": "Power Lora Loader (rgthree)", "inputs": {"lora_2": {"on": True, "lora": "b.safetensors", "strength": 0.5},
                          "lora_1": {"on": False, "lora": "a.safetensors", "strength": 1}, "lora_3": {"on": True, "lora": "c.safetensors", "strength": 0}}}),
    "サンプラなし": {"6": text_node("only text"), "7": text_node("bad", "Negative"), "8": {"class_type": "RandomNoise", "inputs": {"noise_seed": 99}}},
    "文章": T.workflow("A girl is standing on the wide sandy beach. She smiles at the camera and waves.", 3)[0],
}


class YomuTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("mukashi_no_souki", OLD)
        cls.old = importlib.util.module_from_spec(spec)
        sys.modules["mukashi_no_souki"] = cls.old
        spec.loader.exec_module(cls.old)

    def test_same_as_now(self):
        """設計図の見本と、作った形の全部で、いまの想起と同じに読む。"""
        cases = {**CASES, **{p.stem: json.loads(p.read_text(encoding="utf-8")) for p in MIHON.glob("*.api.json")}}
        self.assertGreaterEqual(len(cases), len(CASES) + 3)
        for name, prompt in cases.items():
            for fn in ("a_00001_.png", "02_服_00001_.png"):
                with self.subTest(name=name, file=fn):
                    a, b = self.old.extract_workflow_info(prompt, fn), yomu.read_prompt(prompt, fn)
                    self.assertEqual([b[k] for k in ("positive", "negative", "seed", "steps", "cfg", "sampler", "scheduler", "model", "prose")],
                                     [a[k] for k in ("positive", "negative", "seed", "steps", "cfg", "sampler", "scheduler", "checkpoint", "prose")])
                    self.assertEqual(b["loras"], [[x["name"], x["strength"]] for x in a["loras"]])
                    self.assertEqual([(r["slot"], r["node"], r["file"]) for r in b["refs"]], [(r["slot"], r["node"], r["file"]) for r in a["refs"]])
                    self.assertEqual(yomu.text_key(b["chara"] or b["positive"], b["loras"]), a["order_key"])

    def test_sig(self):
        s = yomu.recipe_sig
        self.assertEqual(s("a,  b\n c", [["x", 1.0]], []), s("a, b c", [["x", 0.3], ["y", 0.0]], []))      # 空白・強さ・強さ0 は見ない
        self.assertNotEqual(s("a", [], []), s("a", [["x", 1]], []))
        self.assertNotEqual(s("a", [], [("image_1", "p.png")]), s("a", [], [("image_1", "q.png")]))
        self.assertNotEqual(s(None, [], [], "1/x"), s(None, [], [], "1/y"))                                # 文章の無い絵は、フォルダごと

    def test_sekkei(self):
        """手本との違いだけで持っても、元どおりに戻る。"""
        base = json.dumps(CASES["つなぐ"], ensure_ascii=False) * 40
        for text in (base.replace("sailor", "着物"), "短い", base[:100] + "\ud800" + base[100:], "x" * 90000):
            for tehon in (None, base):
                blob = sekkei.pack(text, tehon)
                self.assertEqual(sekkei.unpack(blob, tehon), text)
        self.assertLess(len(sekkei.pack(base.replace("sailor", "着物"), base)), 400)
        self.assertIsNone(sekkei.pack(None, base))


if __name__ == "__main__":
    unittest.main()
