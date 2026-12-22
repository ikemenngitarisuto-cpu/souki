# -*- coding: utf-8 -*-
"""絵のファイルから、作ったときの条件を読む。

ComfyUI は、絵の中に設計図を2つ入れる。API 形式（作り直しに使う。ここから文章などを読む）と、画面用。
読み方は、いまの想起（3.0.0）と同じ答えになるようにしてある（台帳の控えの全部の絵で確かめる）。
"""
import hashlib
import json
import re
from pathlib import Path

from PIL import Image

EXTS = {".png", ".webp", ".jpg", ".jpeg"}
SEED_KEYS = ("seed", "noise_seed")
CKPT = {"CheckpointLoaderSimple": "ckpt_name", "CheckpointLoader": "ckpt_name", "UNETLoader": "unet_name",
        "UnetLoaderGGUF": "unet_name", "ImageOnlyCheckpointLoader": "ckpt_name"}
LORA = {"LoraLoader", "LoraLoaderModelOnly", "LoraLoader|pysssss"}
# 文字が入っている欄
STR_KEYS = ("text", "text_g", "text_l", "prompt", "string", "positive", "wildcard_text", "value", "populated_text", "text_positive",
            "string_a", "string_b", "string_c", "string_d", "text_a", "text_b", "text_c", "text_d", "text1", "text2", "text3", "text4", "source")
# 決して読まない欄（区切り・置き換え先・ネガティブなど）と、文字を運ばない線
SKIP_KEYS = {"delimiter", "separator", "sep", "regex_pattern", "pattern", "replace", "replacement", "replace_with", "find", "search",
             "substring", "system_prompt", "negative", "negative_prompt", "text_negative", "neg", "clean_whitespace", "case_insensitive",
             "multiline", "dotall", "count"}
NON_TEXT = {"clip", "model", "vae", "image", "images", "pixels", "latent", "latent_image", "samples", "mask", "control_net",
            "upscale_model", "clip_vision", "clip_vision_output", "style_model", "audio", "video", "noise", "guider", "sigmas", "sampler",
            "seed", "noise_seed", "width", "height", "batch_size"}
KIGAE = "KigaeKoboPrompt"                       # 着替工房の専用ノード
KIGAE_MADO = {"品質・画風": None, "キャラ": "chara", "服": "outfit", "ポーズ・表情": None, "背景・構図": None}
CHARA_WORDS = ("キャラ", "character", "chara", "人物", "容姿", "見た目")
OUTFIT_WORDS = ("服", "衣装", "outfit", "cloth", "costume", "コスチューム", "wear")


def is_link(v) -> bool:
    """ほかのノードからの線（[ノード番号, 出口番号]）か。"""
    return isinstance(v, list) and len(v) == 2 and isinstance(v[0], (str, int)) and isinstance(v[1], int)


def parse_api(raw):
    """API 形式の設計図。違うものなら None。"""
    try:
        d = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if isinstance(d, dict) and isinstance(d.get("prompt"), dict) and "class_type" not in d:
        d = d["prompt"]
    ok = isinstance(d, dict) and any(isinstance(v, dict) and "class_type" in v for v in d.values())
    return d if ok else None


def window_role(title: str):
    """窓（文字の欄）の名前から読んだ役目。"""
    t = (title or "").lower()
    for role, words in (("negative", ("ネガ", "negative")), ("outfit", OUTFIT_WORDS), ("chara", CHARA_WORDS)):
        if any(w in t for w in words):
            return role
    return None


def kigae_lines(text: str) -> list:
    """着替工房の服の窓の行 [(行番号, ラベル, 中身)]。// や # で始まる行・空の行は除く。"""
    out = []
    for i, ln in enumerate(str(text or "").split("\n")):
        s = ln.strip()
        if s and not s.startswith(("//", "#")):
            m = re.match(r"^\s*【([^】]*)】\s*", s)
            out.append((i, m.group(1).strip() if m else "", s[m.end():].strip() if m else s))
    return out


class Tracer:
    """サンプラの positive・negative から線をさかのぼって、人が書いた文字の欄（窓）を集め、つないだ文を組み立てる。

    窓は {node, key, line, title, text, role}。line は、着替工房の服の窓のように1行だけを指すときの行番号。
    """

    def __init__(self, prompt: dict, filename: str = None):
        self.p, self.prose = prompt, False
        m = re.match(r"^(\d{1,3})_", Path(str(filename or "")).name)      # 01_メイド_00001_.png の 01
        self.kigae_no = int(m.group(1)) if m else None

    def _kigae(self, nid, node, seen, depth):
        inputs, parts, segs = node.get("inputs") or {}, [], []
        head = (node_title(node) or KIGAE) + "："
        for k, role in KIGAE_MADO.items():
            v = inputs.get(k)
            if is_link(v):
                t, s = self.trace(v, seen, depth + 1)
                for x in s:
                    x.setdefault("role", role)
                segs += s
                parts += [t] if t else []
            elif isinstance(v, str) and k == "服":
                for i, label, body in self.kigae_selected(inputs):
                    segs.append({"node": nid, "key": k, "line": i, "label": label, "title": head + k, "text": body, "role": role})
                    parts += [body] if body else []
            elif isinstance(v, str):
                segs.append({"node": nid, "key": k, "line": None, "title": head + k, "text": v, "role": role})
                parts += [v.strip()] if v.strip() else []
        return ", ".join(parts), segs

    def kigae_selected(self, inputs: dict) -> list:
        """その絵で使った服の行。決まらなければ全部の行。"""
        lines, no = kigae_lines(inputs.get("服")), self.kigae_no
        if no is None and "番号" in str(inputs.get("服の出し方") or ""):
            v = inputs.get("番号")
            no = int(v) if isinstance(v, (int, float)) else None
        return [lines[no - 1]] if no is not None and 1 <= no <= len(lines) else lines

    def trace(self, link, seen=None, depth: int = 0):
        """線の先にある文を (組み立てた文, 窓の一覧) で返す。"""
        seen = set() if seen is None else seen
        if not is_link(link) or depth > 40 or (str(link[0]), link[1]) in seen:
            return "", []
        nid, slot = str(link[0]), int(link[1])
        seen.add((nid, slot))
        node = self.p.get(nid)
        if not isinstance(node, dict):
            return "", []
        ct, inputs, title = str(node.get("class_type", "")), node.get("inputs") or {}, node_title(node)
        lc = ct.lower()
        if ct == KIGAE:
            return self._kigae(nid, node, seen, depth) if slot == 0 else ("", [])

        def seg(key, v):
            return {"node": nid, "key": key, "line": None, "title": title, "text": v, "role": window_role(title), "class_type": ct}

        def take(key):
            v = inputs.get(key)
            if is_link(v):
                return self.trace(v, seen, depth + 1)
            return (v.strip(), [seg(key, v)]) if isinstance(v, str) else ("", [])

        side = _switch_side(inputs)                  # 切り替え: 有効な側だけ
        if side:
            return take(side)
        if "negative_prompt" in inputs and ("prompt" in inputs or "positive_prompt" in inputs):
            self.prose = self.prose or "textencodeqwen" in lc
            return take("negative_prompt" if slot == 1 else "prompt" if "prompt" in inputs else "positive_prompt")
        if is_link(inputs.get("positive")) and is_link(inputs.get("negative")):      # ControlNet など、両方を通すもの
            return take("negative" if slot == 1 else "positive")
        if "concat" in lc or "join" in lc:
            delim = inputs.get("delimiter", inputs.get("separator", ", "))
            got = [take(k) for k in inputs if k not in SKIP_KEYS and k not in NON_TEXT and (is_link(inputs[k]) or isinstance(inputs[k], str))]
            return (delim if isinstance(delim, str) else ", ").replace("\\n", "\n").join(t for t, _ in got if t), [x for _, s in got for x in s]
        if "regex" in lc and ("replace" in lc or "sub" in lc):
            t, segs = take("string" if "string" in inputs else "text")
            return _regex(t, inputs), segs
        if "replace" in lc and isinstance(inputs.get("find"), str):
            t, segs = take("string" if "string" in inputs else "text")
            rep = inputs.get("replace")
            return (t.replace(inputs["find"], rep) if isinstance(rep, str) and inputs["find"] else t), segs
        if "textgenerate" in lc or "llm" in lc or "enhanc" in lc:      # 生成した文は残らないので、元にした人の文を読む
            return next((take(k) for k in ("prompt", "text", "string") if k in inputs), ("", []))

        own = [(k, inputs[k]) for k in STR_KEYS if isinstance(inputs.get(k), str)]
        if own:                                      # 文字の欄があればそれ、なければ線をたどる
            return "\n".join(v.strip() for _, v in own if v.strip()), [seg(k, v) for k, v in own]
        got = [self.trace(v, seen, depth + 1) for k, v in inputs.items()
               if is_link(v) and k not in SKIP_KEYS and k not in NON_TEXT and not k.startswith("image")]
        return "\n".join(t for t, _ in got if t), [x for _, s in got for x in s]

    def read(self) -> dict:
        """positive・negative の文と窓。steps などをたくさん持つサンプラから先に読む。"""
        roots = []
        for nid, node in self.p.items():
            if isinstance(node, dict) and re.search("sampler|guider", str(node.get("class_type", "")).lower()):
                inputs = node.get("inputs") or {}
                if is_link(inputs.get("positive", inputs.get("conditioning"))):
                    roots.append((-sum(k in inputs for k in ("steps", "cfg", "sampler_name")), inputs))
        text, segs = {"pos": None, "neg": None}, {"pos": {}, "neg": {}}
        for _, inputs in sorted(roots, key=lambda r: r[0]):
            for side, link in (("pos", inputs.get("positive", inputs.get("conditioning"))), ("neg", inputs.get("negative"))):
                t, s = self.trace(link, set())
                text[side] = text[side] or t or None
                for x in s:
                    segs[side].setdefault((x["node"], x["key"], x.get("line")), x)
        fields = {k[:2] for k in segs["neg"]}        # ネガティブにも入っている窓は、人の文とみなさない
        pos = [x for k, x in segs["pos"].items() if k[:2] not in fields and x.get("role") != "negative"]
        return {"positive": text["pos"], "negative": text["neg"], "pos": pos, "neg": list(segs["neg"].values()), "neg_fields": fields}


def node_title(node: dict) -> str:
    return str(((node or {}).get("_meta") or {}).get("title") or "")


def _switch_side(inputs: dict):
    for k in ("switch", "boolean", "condition", "select", "on"):
        v = inputs.get(k)
        if isinstance(v, (bool, int, float)):
            for a, b in (("on_true", "on_false"), ("true", "false")):
                if a in inputs or b in inputs:
                    return a if v else b
    return None


def _regex(t: str, inputs: dict) -> str:
    pat, rep = inputs.get("regex_pattern", inputs.get("pattern")), inputs.get("replace", "")
    if not (isinstance(pat, str) and isinstance(rep, str)):
        return t
    flags = sum(f for k, f in (("case_insensitive", re.I), ("multiline", re.M), ("dotall", re.S)) if inputs.get(k))
    try:
        return re.sub(pat, rep.replace("\\n", "\n"), t, count=int(inputs.get("count") or 0), flags=flags)
    except (re.error, TypeError, ValueError):
        return t


def looks_like_prose(text) -> bool:
    """文章で書いたプロンプトか（言葉の並びではないか）。"""
    chunks = [c.strip() for c in re.split(r"[,、\n]", text or "") if c.strip()]
    long = sum(len(c.split()) >= 5 for c in chunks)
    return bool(chunks) and (long / len(chunks) >= 0.5 or long >= 1 and bool(re.search(r"[.!?。]\s", text + " ")))


def find_loras(prompt: dict) -> list:
    """使った LoRA [[名前, 強さ], …]。rgthree の Power Lora Loader は、入になっている欄だけ。"""
    def num(v):
        return float(v) if isinstance(v, (int, float)) else None
    out = []
    for node in prompt.values():
        ct, inputs = (str(node.get("class_type", "")), node.get("inputs") or {}) if isinstance(node, dict) else ("", {})
        if ct in LORA:
            if isinstance(inputs.get("lora_name"), str) and inputs["lora_name"]:
                out.append([inputs["lora_name"], num(inputs.get("strength_model"))])
        elif "power lora loader" in ct.lower():
            rows = [(int(k[5:]), v) for k, v in inputs.items() if re.match(r"(?i)^lora_\d+$", str(k)) and isinstance(v, dict)]
            out += [[v["lora"], num(v.get("strength"))] for _, v in sorted(rows, key=lambda r: r[0])
                    if isinstance(v.get("lora"), str) and v["lora"] and v.get("on")]
    return out


def find_refs(prompt: dict) -> list:
    """参照画像 [{slot, node, file}, …]（Qwen-Image 2.1 などの image_1, image_2 …）。"""
    def source(link, depth=0):
        node = prompt.get(str(link[0])) if is_link(link) and depth <= 12 else None
        if not isinstance(node, dict):
            return None
        inputs = node.get("inputs") or {}
        if "loadimage" in str(node.get("class_type", "")).lower():
            f = next((inputs[k] for k in ("image", "image_path", "filename") if isinstance(inputs.get(k), str) and inputs[k]), None)
            return {"node": str(link[0]), "file": f} if f else None
        up = next((inputs[k] for k in ("image", "images", "pixels", "image1", "source") if is_link(inputs.get(k))), None)
        return source(up, depth + 1) if up else None
    out = {}
    for node in prompt.values():
        inputs = (node.get("inputs") or {}) if isinstance(node, dict) else {}
        if "negative_prompt" in inputs and "prompt" in inputs:
            for k, v in inputs.items():
                m = re.match(r"^(?:images\.)?image_?(\d+)$", k)
                hit = source(v) if m else None
                if hit:
                    out.setdefault(f"image_{m.group(1)}", hit)
    return [dict(h, slot=s) for s, h in sorted(out.items(), key=lambda x: int(x[0][6:]))]


def read_prompt(prompt: dict, filename: str = None) -> dict:
    """設計図から、台帳に載せることを読む。"""
    nodes = [n for n in prompt.values() if isinstance(n, dict)]
    inp = [(str(n.get("class_type", "")), n.get("inputs") or {}) for n in nodes]
    out = {"model": next((i[CKPT[c]] for c, i in inp if c in CKPT and isinstance(i.get(CKPT[c]), str) and i[CKPT[c]]), None),
           "loras": find_loras(prompt), "refs": find_refs(prompt), "seed": None, "steps": None, "cfg": None, "sampler": None, "scheduler": None}
    samplers = [i for c, i in inp if any(h in c.lower() for h in ("ksampler", "samplercustom", "sampler_custom"))]
    if samplers:
        s = max(samplers, key=lambda i: sum(k in i for k in ("steps", "cfg", "sampler_name")))
        for k, name, cast in (("sampler_name", "sampler", str), ("scheduler", "scheduler", str), ("steps", "steps", int), ("cfg", "cfg", float)):
            if s.get(k) is not None and not is_link(s[k]):
                try:
                    out[name] = cast(s[k])
                except (TypeError, ValueError):
                    pass
        samplers = [s]
    for i in samplers + [i for _, i in inp]:         # いちばん条件のそろったサンプラ → ほかのノードの順に SEED を探す
        v = next((i[k] for k in SEED_KEYS if isinstance(i.get(k), (int, float))), None)
        if v is not None:
            out["seed"] = str(int(v))
            break
    tr = Tracer(prompt, filename)
    rd = tr.read()
    positive = rd["positive"]
    if not positive:                                 # サンプラから読めなければ、CLIPTextEncode を順に見る（ネガティブは選ばない）
        texts = [(str(nid), n["inputs"]["text"].strip()) for nid, n in prompt.items()
                 if isinstance(n, dict) and "cliptextencode" in str(n.get("class_type", "")).lower()
                 and isinstance((n.get("inputs") or {}).get("text"), str) and n["inputs"]["text"].strip()
                 and (str(nid), "text") not in rd["neg_fields"] and window_role(node_title(n)) != "negative"]
        positive = min(texts)[1] if texts else None
    chara = [x.get("text") or "" for x in rd["pos"] if x.get("role") == "chara"]
    out.update(positive=positive, negative=rd["negative"], prose=bool(tr.prose or looks_like_prose(positive)),
               chara="\n".join(chara) if any(t.strip() for t in chara) else None)
    return out


def text_key(text, loras: list):
    """文章と、使った LoRA（強さ 0 は除く）の印。いまの想起の order_key と同じ。文章が無ければ None。"""
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    if not t:
        return None
    names = sorted({str(n) for n, s in loras or [] if n and not (isinstance(s, (int, float)) and abs(float(s)) < 0.05)})
    return hashlib.sha1((t + "\n" + "|".join(names)).encode("utf-8", "replace")).hexdigest()[:24]


def recipe_sig(positive, loras: list, refs: list, folder: str = ""):
    """配合の印。文章・LoRA・参照画像の名前が同じなら同じ。文章の無い絵は、フォルダごとに1つの配合とみなす。"""
    key = text_key(positive, loras) or "-" + hashlib.sha1(folder.encode("utf-8", "replace")).hexdigest()[:20]
    return key + "".join(f"|{s}={f}" for s, f in sorted(refs or []))


def embedded(im: Image.Image) -> tuple:
    """絵に入っている設計図の、元の文字 (API 形式, 画面用)。"""
    api, ui = (v.decode("utf-8", "replace") if isinstance(v, bytes) else v for v in (im.info.get("prompt"), im.info.get("workflow")))
    if not api:
        for tag in (0x9286, 0x010E):                 # WebP・JPEG は、EXIF の UserComment か ImageDescription に入る
            v = im.getexif().get(tag)
            v = v.decode("utf-8", "replace") if isinstance(v, bytes) else v
            v = str(v or "").lstrip("\x00").replace("UNICODE\x00", "").strip()
            v = v.split("Prompt:", 1)[1].strip() if "Prompt:" in v else v
            if v.startswith("{"):
                return v, ui
    return api or None, ui or None


def read_file(path) -> dict:
    """1枚を読む。絵として開けなければ OSError など。{w, h, api, ui, ほか read_prompt の中身}"""
    path = Path(path)
    with Image.open(path) as im:
        (w, h), (api, ui) = im.size, embedded(im)
    prompt = parse_api(api) if api else None
    out = {"w": w, "h": h, "ui": ui, "api": json.dumps(prompt, ensure_ascii=False, separators=(",", ":")) if prompt else None}
    return {**out, **read_prompt(prompt or {}, path.name)}
