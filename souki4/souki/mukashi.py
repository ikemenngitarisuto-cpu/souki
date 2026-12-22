# -*- coding: utf-8 -*-
"""いまの想起の台帳（souki.db）を読む。読むだけ。この台帳を開いてよいのは、このファイルだけ。"""
from pathlib import Path

from .yomudake import YomuDake


class Mukashi(YomuDake):
    def __init__(self, folder):
        self.folder = Path(folder)
        super().__init__(self.folder / "data" / "souki.db")

    def paths(self) -> dict:
        """{番号: 場所}（索引だけを読むので速い）"""
        return dict(self.rows("SELECT id, path FROM images"))

    def names(self, ids: list) -> dict:
        """{番号: (ファイル名, 大きさ, 日時)}"""
        return {r[0]: r[1:] for r in self.rows(f"SELECT id,filename,size,mtime FROM images WHERE id IN ({','.join('?' * len(ids))})", *ids)}

    def images(self, ids: list) -> list:
        """絵の行と、その LoRA・参照画像・設計図。ids は小さく切って渡す。"""
        mark = ",".join("?" * len(ids))
        out = {r[0]: dict(zip(("id", "path", "root", "rel", "t", "size", "w", "h", "dhash", "model", "positive", "negative", "seed", "api", "ui", "key"), r),
                          loras=[], refs=[])
               for r in self.rows("SELECT id,path,root,rel_path,mtime,size,width,height,dhash,checkpoint,positive,negative,seed,"
                                  f"prompt_json,workflow_json,order_key FROM images WHERE id IN ({mark}) ORDER BY id", *ids)}
        for i, name, st in self.rows(f"SELECT image_id,name,strength FROM loras WHERE image_id IN ({mark}) ORDER BY rowid", *ids):
            if i in out:
                out[i]["loras"].append([name, st])
        for i, slot, node, file, sha in self.rows(f"SELECT image_id,slot,node,filename,sha FROM refs WHERE image_id IN ({mark})", *ids):
            if i in out:
                out[i]["refs"].append({"slot": slot, "node": node, "file": file, "sha": sha})
        return list(out.values())

    def head_keys(self) -> dict:
        """{頭: (絵, 何番目, 左, 上)}。同じ番号でも、これが違えば別の頭。"""
        return {r[0]: r[1:] for r in self.rows("SELECT id,image_id,idx,x1,y1 FROM c_instances")}

    def heads(self, ids: list) -> list:
        mark = ",".join("?" * len(ids))
        return self.rows("SELECT i.id,i.image_id,i.idx,i.x1,i.y1,i.x2,i.y2,i.score,i.solo,COALESCE(i.minor,0),t.data FROM c_instances i "
                         f"LEFT JOIN c_traits t ON t.instance_id=i.id WHERE i.id IN ({mark}) ORDER BY i.id", *ids)

    def kids(self) -> list:
        return self.rows("SELECT id,name,COALESCE(star,0),note,words,created_at FROM c_characters")

    def marks(self) -> dict:
        """人が付けた印 {(頭, 子): (この子か, 付け方, いつ)}"""
        out = {(h, k): (0, None, at) for h, k, at in self.rows("SELECT instance_id,character_id,created_at FROM c_reject")}
        out.update({(h, k): (1, how, at) for h, k, how, at in
                    self.rows("SELECT instance_id,character_id,how,updated_at FROM c_assign WHERE state='confirmed'")})
        return out

    def guesses(self) -> dict:
        """いまの想起の見立て（自動と、確認待ち）{頭: 子}"""
        return dict(self.rows("SELECT instance_id,character_id FROM c_assign WHERE state<>'confirmed'"))

    def ref_files(self) -> list:
        return self.rows("SELECT sha,ext,size,width,height,first_name,saved_at FROM ref_files")

    def ref_path(self, sha: str, ext: str):
        p = self.folder / "data" / "refs" / sha[:2] / f"{sha}{ext or ''}"
        return p if p.is_file() else None

    def thumb_path(self, old_id: int) -> Path:
        """いまの想起の小さい絵（新しい小さい絵ができるまで借りる）。"""
        return self.folder / "data" / "thumbs" / f"{old_id % 256:02x}" / f"{old_id}.jpg"
