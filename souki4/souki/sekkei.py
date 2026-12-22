# -*- coding: utf-8 -*-
"""設計図（ワークフロー）を縮めてしまう。同じ配合の1枚目を手本にすると、2枚目からはほとんど場所を取らない。

しまうときに必ず元に戻して照らし合わせる。1文字でも違えば、手本を使わずに丸ごとしまう。
"""
import zlib

WHOLE, DIFF = b"\0", b"\1"
WINDOW = 32768          # zlib が手本として覚えていられる長さ


def _raw(text: str) -> bytes:
    return text.encode("utf-8", "surrogatepass")


def unpack(blob, tehon: str = None):
    """しまった物を元の文字に戻す。tehon は、しまったときの手本。"""
    if blob is None:
        return None
    blob = bytes(blob)
    if blob[:1] == WHOLE:
        return zlib.decompress(blob[1:]).decode("utf-8", "surrogatepass")
    d = zlib.decompressobj(-15, zdict=_raw(tehon)[-WINDOW:])
    return (d.decompress(blob[1:]) + d.flush()).decode("utf-8", "surrogatepass")


def pack(text, tehon: str = None):
    """しまう形にする。tehon は同じ配合の1枚目の設計図（自分が1枚目なら None）。"""
    if text is None:
        return None
    if tehon:
        c = zlib.compressobj(6, zlib.DEFLATED, -15, 9, zlib.Z_DEFAULT_STRATEGY, _raw(tehon)[-WINDOW:])
        blob = DIFF + c.compress(_raw(text)) + c.flush()
        try:
            if unpack(blob, tehon) == text:
                return blob
        except zlib.error:
            pass
    blob = WHOLE + zlib.compress(_raw(text), 6)
    if unpack(blob) != text:
        raise ValueError("設計図をしまえませんでした（元に戻りません）")
    return blob
