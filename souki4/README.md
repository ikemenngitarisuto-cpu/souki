# 想起 4（作り直し中）

ComfyUI で作った絵の台帳です。同じ文章で作った絵を1つの「束」にして並べ、子ごとに見られます。
いまの想起（このリポジトリのいちばん上）の隣で動きます。いまの想起・元の絵・夜鍋工房の記録は、読むだけで、書き込みません。

- 開く：`起動.bat`（専用の窓。閉じると終わる）
- 台帳：`data/daichou.db`。毎日1つ控えを取ります（`data/hikae`、7つまで）
- 小さい絵：`data/chiisai.db`（消えても作り直します）
- 設定：`config.json`（`mukashi`＝いまの想起のフォルダ、`yonabe`＝夜鍋工房のフォルダ、`port`＝番号）

## できること（4.0.1）

- いまの想起から引っ越す。2回目からは、増えた絵と印だけを追いかける
- ComfyUI の出力フォルダと、夜鍋工房の合格・落選の絵を、自分で見つけて入れる
- 束で並べる・めくる・右に大きく開く・子や月や★で絞る

## 作る人へ

- 動かす部品は Python 3.12 と `setup/requirements.txt` の numpy・Pillow・onnxruntime-directml だけ。1ファイルは500行まで
- 試験：`python -m unittest discover -s souki4/tests`（画面の試験には playwright と Edge が要る。無ければ飛ばす）
- 試す版：`python souki4/tools/make_mihon.py 置き場`（作り物の台帳と絵だけで動く）
- いまの想起の台帳を開いてよいのは `souki/mukashi.py` だけ。書ける形では開かない
- 配るファイルは `tools/kubaru.py` の一覧
