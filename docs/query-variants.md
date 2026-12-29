# 自然文の質問と別表記での検索

通常の `km search` は入力した語をそのまま探す字面検索です。自然な文の質問や、資料側が別の表記
（英語・略称など）で書かれている場合は0件になりがちです。次の2つの任意指定で補えます。
どちらもモデル・辞書・自動翻訳は使わず、指定しない検索とcontextの結果は変わりません。

| 指定 | CLI | MCPの任意引数 | 内容 |
| --- | --- | --- | --- |
| 語分割 | `km search --split-query` | `split_query` | 質問から最大6語を決まった規則で取り出し、追加で検索する |
| 別表記 | `km search --alternative-query`（最大3回） | `alternative_queries`（最大3件） | 利用者・AIが指定した別表記を追加で検索する |

両方を同時には指定できません。

## 語分割（--split-query）

```bash
km search --db state/personal.sqlite3 --scope personal --split-query '収量予測の見直しを再開したい'
```

- 規則は `src/knowledge_memory/query_terms.py` の冒頭に書いた決定的なものです。同じ質問からは常に同じ語が出ます。
  形態素解析ではないため、漢字の複合語の切れ目・活用・同義語は扱いません。
- 取り出した語は `terms`、各語の取得IDは `queries` に残ります。
- 並びは、質問全体での一致、一致した語の数（多い順）、各検索での最良順位、IDの順です。各語は最大50件まで読みます。
- 一般的な語が取り出されると、関係のない記録まで拾うことがあります。再現率が上がる代わりに誤取得が増えうるので、
  答えのない質問を含む質問セットで両方を測ってください（下記 `compare-queries`）。

## 別表記（--alternative-query）

```bash
km search --db state/personal.sqlite3 --scope personal --include-candidates \
  --alternative-query 'reference implementation' -- '参照実装'
```

- 元の1検索に、別表記を最大3検索まで足します。各検索語は1〜512文字で、正規化後に同じ語になる表記は1回だけ検索します。
- 元の検索の順位を保ち、別表記の結果は指定順に後ろへ連結して重複IDを除きます。最終結果も `--limit`（1〜50）以内で、
  元の検索がlimitを埋めていれば別表記の結果は入りません。
- 各検索は同じscope・候補/履歴の設定・利用状態の制約を使い、古い索引を拒否します。
  1つのDB接続・SQLiteの読み取りトランザクションで実行します。vaultの書き手との直列化は、既存のCLIと同じく呼び出し側の責務です。

## 質問セットで比べる（km compare-queries）

`km evaluate` 用の質問ファイルを変えずに、元の質問（baseline）と、語分割または別表記を足した検索（combined）を比べます。
別表記は質問IDごとに別ファイルへ書きます（IDは架空例）。

```yaml
query_variants:
  synthetic-recall:
    - reference implementation
```

```bash
km compare-queries --db state/frozen.sqlite3 --scope personal \
  --questions questions.yaml --variants variants.yaml --include-candidates --limit 10
km compare-queries --db state/frozen.sqlite3 --scope personal \
  --questions questions.yaml --split-query
```

- `--variants` と `--split-query` はどちらか一方を指定します。
- 未知の質問ID、重複したYAMLキー、不正な検索語、4件以上の別表記は、索引を開く前に拒否します。
  質問ファイルも重複キーを拒否し、質問ID・queryは空でない文字列、期待IDは重複のない文字列のリストに限ります。
- ファイルがUTF-8でなければJSONの診断を出して終了コード2で止まり、部分的な結果は返しません。
- 全ての質問について、元のquery、実際に検索した語、baseline/combinedの取得ID・一致ID・欠落ID・判定を返します。
  `min_hits` と `expect: unknown` は両方式で共通です。答えのない質問で誤取得が増えれば `false_hit` として現れます。
- 入力ファイル・索引・ノートは変更せず、期待値を緩めません。比較は稼働中のvaultではなく、固定した別の索引で行ってください。
- 正解の資料を見て選んだ別表記の結果は開発用の診断であり、未知の質問での性能とは区別してください。

## MCPから使う

`search_memory` と `search_memory_bounded` は、任意引数 `alternative_queries`（文字列の配列、最大3件）と
`split_query`（真偽値）を受け取ります。検索の規則はCLIと同じです。

- 省略した場合（または空の配列）、結果は従来と同じです。
- `search_memory` は従来どおりノートの配列を返し、統合後の結果だけを返します。
- `search_memory_bounded` は、指定したときだけ `queries`（各検索語と取得ID）をヘッダーに加えます。
  ヘッダーも応答上限に数え、収まらない場合は記録を返さずに拒否します。
- `km-eval-budget` の検索上限は、元の検索語と別表記・取り出した語を1語1回として数えます。

0件は情報が存在しないことの証明ではなく、取得できたことも回答の網羅性を保証しません。
