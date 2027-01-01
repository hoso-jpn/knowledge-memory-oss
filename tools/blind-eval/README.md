# 未使用の質問セットで検索方式を比べる

字面検索（baseline）・語分割（`split_query`）・AIが作る別表記（`alternative_queries`）を、
**検索結果を見ずに作った質問**で比べる手順と道具。埋め込みモデルによる意味検索を足すかどうかを決める材料になる。

実データの質問・正解ID・別表記・結果は、このリポジトリに置かない（`run` はリポジトリ内への出力を拒否する）。
`template/` は架空データ（`examples/vault`）の見本で、手順の確認だけに使う。

## 0. 見本で手順を確認する（5分）

```bash
.venv/bin/km index --vault examples/vault --db /tmp/demo.sqlite3
cd tools/blind-eval/template
../../../.venv/bin/python ../blind_eval.py run --db /tmp/demo.sqlite3 --scope demo \
  --questions questions.yaml --variants variants.yaml --out /tmp/blind-demo --allow-repo-questions
```

見本では baseline 1/4 hit → 語分割・別表記ともに 4/4 hit、未収録1問は両方とも返さない。

## 1. 質問を書く（検索する前に）

作業場所はリポジトリ外にする（例：`~/km-eval/2026-12/`）。`template/questions.yaml` を写して書き換える。

- **20〜30問**を目安にする。内訳の目安：
  - 自然文のまま聞く質問：半分以上（ふだんAIに聞く言い方のまま）
  - 短い語での検索：数問（baselineとの比較用）
  - 横断質問（`min_hits: 2` 以上）：3問以上
  - 英語・略語・表記ゆれを含む質問：数問
  - **未収録の質問（`expect: unknown`）：5問以上**。語分割と別表記は誤取得を増やしうるので、これが無いと比較にならない
- `expect_ids` は **`km search` を使わずに**、vaultのファイルやNotionを見て決める。検索結果を見て決めると、検索で見つかるものだけが正解になる。
- 過去の評価や調整で使った質問・表記は入れない（すでに結果を見ているため）。
- 書き終えたら凍結する。以後このファイルは編集しない（直したくなったら新しいファイルを作る）。

```bash
.venv/bin/python tools/blind-eval/blind_eval.py freeze ~/km-eval/2026-12/questions.yaml
```

## 2. 別表記をAIに作らせる（正解IDを渡さない）

```bash
.venv/bin/python tools/blind-eval/blind_eval.py prompt ~/km-eval/2026-12/questions.yaml
```

出力（idとqueryだけで、正解IDは含まない）を、ふだん使うAI（Claude、ローカルのQwenなど）に**新しい会話で**そのまま渡す。
返ってきたYAMLを手を加えずに `variants.yaml` として保存し、使ったモデル名と日時をメモしておく。
AIの別表記を自分で直さない（直すと「正解を知る人が選んだ表記」になる）。

## 3. 比較を実行する

```bash
.venv/bin/python tools/blind-eval/blind_eval.py run \
  --db /path/to/index.sqlite3 --scope personal \
  --questions ~/km-eval/2026-12/questions.yaml --variants ~/km-eval/2026-12/variants.yaml \
  --out ~/km-eval/2026-12/result
```

- 取り込み直後の記録が `candidate` のままなら `--include-candidates` を付ける（付けたかどうかは結果に残る）。
- 出力：`summary.md`（表と、質問ごとの変化）、`split_query.json`・`variants.json`（全結果）、`meta.json`（コードのcommit、質問・別表記のsha256、索引の時刻）。

## 4. 結果を共有する

Issueなどに書くときは `summary.md` の**表と件数だけ**にし、質問文・記録ID・本文は貼らない。
あわせて次を書く：質問数と内訳、別表記に使ったモデル、`--include-candidates` の有無、気づいた失敗の型
（例：一般的な語で誤取得、漢字複合語の分け方の誤り、英語の言い換えが必要だった、など）。

## 判断の目安

- 語分割または別表記で **miss が十分減り、false_hit がほとんど増えない** → 字面検索＋これらで当面運用し、意味検索モデルは見送る。
- miss が減らない、または **false_hit が目立って増える** → 失敗の型を見て、意味検索モデルの試験（[ハイブリッド検索](../../docs/hybrid-search.md)）に進む。
- どちらの場合も、結果を見て語分割の規則を直したら、同じ質問セットでの再測定は改善の根拠にしない。次の質問セットで測る。

数値はいずれも「期待IDが上位に入ったか」であり、回答が正しいかは別に確認する。

## テスト

```bash
.venv/bin/python -m unittest discover -s tools/blind-eval -p 'test_*.py'
```
