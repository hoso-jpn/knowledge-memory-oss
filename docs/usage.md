# 使い方ガイド

自分のメモでの使い方、AIエージェントへの接続、取り込み、Inboxレビュー、全コマンドの一覧です。
インストールとサンプルデータでの試し方は [README](../README.md#5分で試す) を見てください。（以前はREADMEにあった内容です。）

## 目次

1. [自分のメモで使う](#自分のメモで使う)
2. [AIエージェントにつなぐ（MCP）](#aiエージェントにつなぐmcp)
3. [Notionから取り込む](#notionから取り込む)
4. [frontmatterのないMarkdownフォルダを取り込む](#frontmatterのないmarkdownフォルダを取り込む)
5. [AIの提案をレビューする（Inbox）](#aiの提案をレビューするinbox)
6. [コマンド一覧](#コマンド一覧)

## 自分のメモで使う

### 1. メモを書く

vaultフォルダの中に、YAMLのヘッダー（frontmatter）付きのMarkdownを置きます。
最小限の例:

```markdown
---
id: note-first
title: 会議メモは当日中に清書する
kind: note
status: active
scope: personal
claim_kind: user_statement
updated: 2026-12-05
sources:
  - ref: self:2026-12-05
    locator: 自分の判断
---
会議メモはその日のうちに清書し、決定事項を先頭に書く。
```

| 項目 | 必須 | 書き方 |
| --- | --- | --- |
| `id` | ✓ | 英小文字で始まる一意な名前（`a-z 0-9 . _ -`） |
| `title` | ✓ | タイトル |
| `kind` | ✓ | `note` `source` `idea` `log` `moc` `decision` `project` `procedure` のどれか |
| `status` | ✓ | `candidate` `active` `superseded` `retracted` のどれか |
| `scope` | ✓ | グループ名（`id` と同じ文字種） |
| `claim_kind` | ✓ | 誰の主張か: `user_statement`（自分の発言） `observation`（観察） `source_report`（資料の内容） `hypothesis`（仮説） `interpretation`（解釈） |
| `updated` | ✓ | 更新日（`2026-12-05` など。日時の場合はタイムゾーン必須） |
| `sources` | ✓ | 出典のリスト。各要素に `ref` と `locator` が必要。`active` なら1件以上必須 |
| `aliases`, `domain`, `related_ids`, `supersedes`, `verified_at`, `event_at` | | 任意 |

全項目の仕様は [schema.md](schema.md)。

### 2. 索引を作って検索する

```bash
km validate --vault my-vault
km index    --vault my-vault --db state/personal.sqlite3
km search   --db state/personal.sqlite3 --scope personal 清書
```

- **索引（`--db`）はvaultの外に置いてください**（中に置くとエラーになります）
- **メモを編集したら `km index` をやり直してください。** 索引が古いまま検索すると、
  誤った結果を返す代わりにエラーで止まります（意図した動作です）

### 3. 検索のコツ

検索は **入力した語がそのまま含まれる記録** を探します（意味の近さでは探しません）。

- `清書` `育種データ` のような短いキーワードで探すのが基本です
- `育種 観測` のようにスペースで区切ると、**すべての語を含む記録** を探します（AND検索）
- `"育種 観測"` のようにダブルクォートで囲むと、その並びのまま探します（フレーズ検索）
- 見つからないときは、語を短くするか、`aliases` に登録した別名で探してください
- 0件でも「情報が存在しない」とは限りません
- 自然な文の質問は `--split-query`（質問から語を取り出して追加検索）、別の表記は `--alternative-query`（最大3つ）で補えます。
  どちらもモデルは使いません。詳しくは [自然文・別表記での検索と比較](query-variants.md)
- 並び順や抜粋などの細かい規則は [検索と原文取得の仕様](search.md)

### 4. 記録の状態を変える

状態は人がコマンドで明示的に変えます（自動では変わりません）。

```bash
km promote   --vault my-vault --id note-draft             # 候補 → 採用済み（出典が必要）
km retract   --vault my-vault --id note-wrong             # 採用済み・候補 → 撤回
km supersede --vault my-vault --id note-old --by note-new # 古い記録を置き換え済みにし、新しい記録の supersedes に追記
km index     --vault my-vault --db state/personal.sqlite3 # 変更後は索引を作り直す
```

- 書き換えるのはヘッダーの `status`・`updated`（置き換えでは `supersedes` も）の行だけで、本文や他の項目はそのまま残ります
- `--dry-run` を付けると、ファイルを変えずに差分だけを表示します
- 書き込む前にvault全体を検査し、問題があれば何も書きません
- ファイルを直接編集して変えることもできます

## AIエージェントにつなぐ（MCP）

標準入出力（stdio）で動くMCPサーバー `km-mcp` が付属しています。**読み取り専用** です。

```bash
km-mcp --vault my-vault --db state/personal.sqlite3 --scope personal
```

MCPクライアントへの登録方法はクライアントごとに異なります。多くのクライアントでは次のような設定になります（パスは絶対パスで）:

```json
{
  "mcpServers": {
    "knowledge-memory": {
      "command": "/path/to/.venv/bin/km-mcp",
      "args": ["--vault", "/path/to/my-vault",
               "--db", "/path/to/state/personal.sqlite3",
               "--scope", "personal"]
    }
  }
}
```

### 提供するツール

| モード | ツール | 内容 |
| --- | --- | --- |
| 通常 | `search_memory` / `get_memory` / `build_context` | 検索 / 1件取得 / コンテキスト生成 |
| 上限付き（`--bounded`） | `search_memory_bounded` / `get_memory_chunk` / `build_context_bounded` | 1回の応答の大きさに上限をかける。長い記録は分割して返す |

`build_context` の `goal` は「何のためのコンテキストか」の説明です。記録を選ぶための検索語は `query` に短いキーワードで渡します（省略すると `goal` の文をそのまま検索するため、自然な文では0件になりがちです）。CLIの `km context` では `--goal` と `--query` です。

`search_memory` / `search_memory_bounded` は任意引数 `split_query`（自然文の質問から語を取り出して追加検索）と `alternative_queries`（AIが選んだ別表記、最大3件）も受け取ります。省略すると結果は従来と同じです。詳しくは [自然文・別表記での検索と比較](query-variants.md)。

```bash
km-mcp --vault my-vault --db state/personal.sqlite3 --scope personal \
  --bounded --response-max-chars 12000 --response-max-bytes 24000
```

### 安全のための設計

- vault・索引・scopeはサーバー起動時に固定され、AIがツールの引数で変えることはできません
- 候補（`candidate`）は起動時に `--include-candidates` を付けた場合だけ見えます
- ファイルの任意読み取りやシェル実行はできません
- `--audit-log ファイル`（または環境変数 `KM_MCP_AUDIT_LOG`）を指定すると、呼び出しごとに時刻・ツール名・返した記録のID・検索語のハッシュをJSONLで記録します（既定は無効。検索語の本文は記録しません）。詳しくは [mcp.md](mcp.md#アクセス監査ログopt-injsonl)

### 注意

MCPにつながっても、AIが自分から検索してくれるとは限りません。
「接続できたか」と「実際にAIが検索 → 取得 → 出典付きで回答するか」は別々に確認してください。
手順: [mcp.md](mcp.md) / [導入後の受け入れ確認](knowledge-acceptance.md)

## Notionから取り込む

Notionへは**一切書き込みません**（読み取りAPIのみ使用）。取り込んだ記録はすべて「候補」になります。

```text
Notion
  ↓ km fetch-notion       … 読み取ってスナップショットを保存（vaultの外）
  ↓ km import-notion      … 候補のMarkdownとしてvaultへ
  ↓ km index              … 索引を作り直す
人がレビューして採用
```

- アクセストークンは環境変数 `NOTION_TOKEN` に設定します
- ページ送りの途中で失敗した取得は「成功」として扱いません
- Notion側で取得できなくなった記録は、本文を残したまま検索対象から外れます
- CSVからは `km import-csv` で取り込めます
- 設定ファイルにもとづく同期（新規・更新・取得不能の反映）は `km-sync` を使います

詳しくは [Notionからの取り込み](notion-import.md) / [CSVの取り込み](csv-import.md) / [取り込み設定](knowledge-import.md) / [変換仕様](notion-conversion.md) / [同期](sync.md)

## frontmatterのないMarkdownフォルダを取り込む

YAMLヘッダーのない既存のMarkdownフォルダ（他のツールで書きためたメモなど）を、そのまま候補として取り込めます。
元のフォルダは読むだけで、書き換えません。

```bash
km import-markdown --source path/to/notes --vault my-vault --scope personal --dry-run   # 何が起きるかだけ表示
km import-markdown --source path/to/notes --vault my-vault --scope personal
km index  --vault my-vault --db state/personal.sqlite3
km search --db state/personal.sqlite3 --scope personal --include-candidates 草丈
```

各 `.md` ファイルが1件の記録になり、次のメタデータが自動で付きます。本文はファイルの内容そのままです。

| 項目 | 付く値 |
| --- | --- |
| `id` | `md-` ＋ 相対パスの英数字部分 ＋ 相対パスのハッシュ16桁（同じパスなら毎回同じ） |
| `title` | 最初の `# 見出し`（コードブロック内は除く）。なければファイル名 |
| `status` / `kind` / `claim_kind` | `candidate` / `source` / `source_report` |
| `sources` | `markdown-file:<相対パス>`（locatorも相対パス） |
| `origin` | `kind: markdown_folder`、ファイルのSHA-256、読み取った時刻、ファイル名 |
| `updated` | 取り込んだ日 |

- 取り込んだ記録はすべて **候補（`candidate`）** です。通常の検索には出ず、`--include-candidates` を付けたときだけ見えます。
  `origin.kind: markdown_folder` で、他の経路の記録と区別できます。採用するときは内容を確認して `km promote` します
- 置き先は既定で `20-sources/`（`--subdir` で変更）。取り込み元のフォルダごとに `--subdir` を分けると、
  `absent_from_source`（取り込み元から消えたファイル）の報告が混ざりません
- もう一度実行すると、変わっていないファイルはそのまま、変わったファイルだけ更新します。
  vault側で編集・採用した記録は上書きせず `locally_modified` として報告します。取り込み元から消えたファイルの記録は消しません
- 先頭が `---` のファイル（frontmatterがあるもの）は取り込まず、`skipped_with_frontmatter` に一覧を出します
- UTF-8でないファイル・大きすぎるファイル・シンボリックリンクがあると、何も書かずに止まります。
  取り込み元とvaultが互いの中にある場合も止まります
- 隠しファイル・隠しフォルダ（`.` で始まるもの）と `.md` 以外のファイルは対象外です

## AIの提案をレビューする（Inbox）

テキストメモから記録の提案を作り、人が確認してから保存する仕組みです。

```bash
# 提案を作る（既定ではLLMを使わず、本文をそのまま1件の提案にする）
km-inbox propose --vault my-vault --db state/review.sqlite3 --source inbox.txt --scope personal

# 中身と差分を見る
km-inbox show --vault my-vault --db state/review.sqlite3 --id <提案ID>

# 承認する（--activate を付けると採用済みとして、付けなければ候補として保存）
km-inbox approve --vault my-vault --db state/review.sqlite3 --id <提案ID> \
  --actor 自分の名前 --reason 承認理由
```

ローカルLLM（`localhost` のエンドポイントのみ）で提案を作ることもできます。
詳しくは [inbox-review.md](inbox-review.md)。

## コマンド一覧

**よく使うもの**

| コマンド | 用途 |
| --- | --- |
| `km validate` | vaultの書式チェック |
| `km index` | 検索索引を作る |
| `km promote` / `km retract` / `km supersede` | 記録の状態を変える（採用・撤回・置き換え） |
| `km search` / `km get` | 検索 / 1件取得（`--split-query` / `--alternative-query`。[詳細](query-variants.md)） |
| `km context` | 目的に沿ったコンテキストを文字数上限つきで作る（`--query` で記録を選ぶ検索語を指定） |
| `km-mcp` | MCPサーバー |
| `km fetch-notion` / `km import-notion` / `km import-csv` / `km import-markdown` | 取り込み |
| `km-sync` | Notionとの同期 |
| `km-inbox` | 提案のレビュー |
| `km-ops` | バックアップ・復元・復旧確認・性能測定 |
| `km evaluate` | 質問セットで検索を評価 |
| `km compare-queries` | 質問セットを変えずに、元の検索と語分割・別表記の検索を比べる（[詳細](query-variants.md)） |

**運用者向け（必要なときだけ）**

| コマンド | 用途 |
| --- | --- |
| `km-profile` | 個人用・仕事用などの分離設定を配備前に検査 |
| `python -m knowledge_memory.runtime` | 同期・索引作成・MCPの排他制御と状態確認（手で編集するvaultの索引は `index-manual`。[詳細](managed-runtime.md#手動管理vaultnotion同期なし)） |
| `km-retention` | 同期記録の保持期間の計画と削除 |

**実験的**

| コマンド | 用途 |
| --- | --- |
| `km-hybrid` | 文字n-gram／埋め込みモデルを使った検索の比較（既定の検索は変わりません） |
| `km-eval-budget` | 評価用に取得量の上限を強制するMCPサーバー |
