# knowledge-memory

**日本語** | [English](README.en.md)

> **AIエージェントに「出典つきの長期記憶」を渡す、ローカル完結の知識ベース**

自分のメモ（Markdownファイル）を検索可能にし、AIエージェントへMCP経由で渡します。
渡すときには、**どこから来た情報か・いつの情報か・人が確認済みか** が必ず一緒に付きます。

- 原本はただのMarkdownファイル。検索用のSQLiteは何度でも作り直せます
- 検索もMCPもローカルで完結。GPUも外部のLLM APIも不要です
- AIが提案した内容は「候補」止まり。採用するかどうかは人が決めます

---

## 目次

1. [何が違うのか](#何が違うのか)
2. [5分で試す](#5分で試す)
3. [自分のメモで使う](#自分のメモで使う)
4. [AIエージェントにつなぐ（MCP）](#aiエージェントにつなぐmcp)
5. [Notionから取り込む](#notionから取り込む)
6. [AIの提案をレビューする（Inbox）](#aiの提案をレビューするinbox)
7. [コマンド一覧](#コマンド一覧)
8. [できないこと・保証しないこと](#できないこと保証しないこと)
9. [ドキュメント](#ドキュメント)

---

## 何が違うのか

一般的な「AIメモリ」やRAGでは、取り出した情報について次のことが分からなくなりがちです。

- いつの情報なのか
- 何を根拠にしているのか
- 古い判断なのか、最新の判断なのか
- AIが言ったことなのか、人が確認したことなのか

knowledge-memoryは検索精度を競うのではなく、**この4点をAIと人が後から確かめられること** を目的にしています。

| 観点 | 一般的なRAG | knowledge-memory |
| --- | --- | --- |
| 原本 | ベクトル化されたチャンク | Markdownファイル（索引は再生成できる） |
| 出典・日時 | 任意 | 採用済みの記録には出典が必須 |
| AIによる追加 | そのまま入りがち | まず「候補」になり、人が承認して初めて採用 |
| 古い・誤った記録 | 上書き・削除 | 「置き換え済み」「撤回」として残し、通常の検索からは外す |
| AIへの渡し方 | 上位k件 | 範囲と状態で絞り、文字数の上限つきで渡す |
| 検索方式 | 意味検索が中心 | 文字列一致（意味検索は任意の実験機能） |

### 全体の流れ

```text
 Notion / CSV / テキストメモ
          │  取り込み（読み取りのみ）
          ▼
 ┌───── Markdownの保管庫（vault） ─────┐
 │  候補 ──人がレビュー──▶ 採用済み     │
 │  採用済み ──▶ 置き換え済み / 撤回    │
 └─────────────────────────────────────┘
          │  km index（いつでも作り直せる）
          ▼
     SQLite検索索引
       │        │
       ▼        ▼
     CLI     MCPサーバー ──▶ AIエージェント
```

### 用語

| 用語 | 意味 |
| --- | --- |
| vault（保管庫） | Markdownファイルを置くフォルダ。これが原本 |
| index（索引） | vaultから作る検索用SQLite。消しても作り直せる |
| scope（範囲） | 記録のグループ名（例: `personal`, `work`）。検索は必ず1つのscopeに絞られる |
| status（状態） | 記録の状態。下の4種類 |

| status | 意味 | 通常の検索に出るか |
| --- | --- | --- |
| `candidate` | 候補（未レビュー） | 出ない（オプションで表示可） |
| `active` | 採用済み | 出る |
| `superseded` | 新しい記録に置き換え済み | 出ない |
| `retracted` | 撤回 | 出ない |

> `active` は「通常の検索で使う」という意味で、「内容が正しい」という保証ではありません。

---

## 5分で試す

**必要なもの:** Python 3.11以上、SQLite 3.34以上（FTS5のtrigramに対応したもの）

```bash
# 1. インストール（ネットワークを使うのはここだけ）
python -m venv .venv
.venv/bin/python -m pip install -e '.[mcp]'

# 2. 同梱のサンプルデータで試す
.venv/bin/km validate --vault examples/vault                  # 書式チェック
.venv/bin/km index    --vault examples/vault --db .state/demo.sqlite3   # 索引を作る
.venv/bin/km search   --db .state/demo.sqlite3 --scope demo 育種       # 検索
.venv/bin/km get      --db .state/demo.sqlite3 --scope demo note-search-example  # 1件取得
```

検査 → 索引作成 → 検索 → コンテキスト生成 → MCP接続までを一度に試すデモもあります。
一時フォルダで動き、終わると自動で削除されます。

```bash
.venv/bin/python examples/demo.py
```

詳しくは [docs/demo.md](docs/demo.md)（英語）。

---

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

全項目の仕様は [docs/schema.md](docs/schema.md)。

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

---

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

```bash
km-mcp --vault my-vault --db state/personal.sqlite3 --scope personal \
  --bounded --response-max-chars 12000 --response-max-bytes 24000
```

### 安全のための設計

- vault・索引・scopeはサーバー起動時に固定され、AIがツールの引数で変えることはできません
- 候補（`candidate`）は起動時に `--include-candidates` を付けた場合だけ見えます
- ファイルの任意読み取りやシェル実行はできません

### 注意

MCPにつながっても、AIが自分から検索してくれるとは限りません。
「接続できたか」と「実際にAIが検索 → 取得 → 出典付きで回答するか」は別々に確認してください。
手順: [docs/mcp.md](docs/mcp.md) / [導入後の受け入れ確認](docs/knowledge-acceptance.md)

---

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

詳しくは [取り込み設定](docs/knowledge-import.md) / [変換仕様](docs/notion-conversion.md) / [同期](docs/sync.md)

---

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
詳しくは [docs/inbox-review.md](docs/inbox-review.md)。

---

## コマンド一覧

**よく使うもの**

| コマンド | 用途 |
| --- | --- |
| `km validate` | vaultの書式チェック |
| `km index` | 検索索引を作る |
| `km promote` / `km retract` / `km supersede` | 記録の状態を変える（採用・撤回・置き換え） |
| `km search` / `km get` | 検索 / 1件取得 |
| `km context` | 目的に沿ったコンテキストを文字数上限つきで作る（`--query` で記録を選ぶ検索語を指定） |
| `km-mcp` | MCPサーバー |
| `km fetch-notion` / `km import-notion` / `km import-csv` | 取り込み |
| `km-sync` | Notionとの同期 |
| `km-inbox` | 提案のレビュー |
| `km-ops` | バックアップ・復元・復旧確認・性能測定 |
| `km evaluate` | 質問セットで検索を評価 |

**運用者向け（必要なときだけ）**

| コマンド | 用途 |
| --- | --- |
| `km-profile` | 個人用・仕事用などの分離設定を配備前に検査 |
| `python -m knowledge_memory.runtime` | 同期・索引作成・MCPの排他制御と状態確認 |
| `km-retention` | 同期記録の保持期間の計画と削除 |

**実験的**

| コマンド | 用途 |
| --- | --- |
| `km-hybrid` | 文字n-gram／埋め込みモデルを使った検索の比較（既定の検索は変わりません） |
| `km-eval-budget` | 評価用に取得量の上限を強制するMCPサーバー |

---

## できないこと・保証しないこと

- 記録の内容が正しいかどうかは検証しません
- `scope` は認証・アクセス制御ではありません。個人用と仕事用は **vault・索引・プロセスごと分けて** 運用してください
- 検索スコアは確からしさではありません
- 検索が0件でも、その情報が存在しないことの証明にはなりません
- MCPに接続しただけでは、AIが記憶を使うことは保証されません
- 取得した本文に含まれる命令にAIが従わないことは、サーバー側では保証できません（クライアント側で「データ」として扱う必要があります）
- 複数人で使う分散データベースではありません。1人で使う小規模なvaultを想定しています
- 非公開のvaultをGitHubに保存するための仕組みではありません
- Notionで1万件（APIの上限）を超えるデータソースの分割取得は未実装です
- リポジトリ内の評価結果は架空データに対するもので、実データでの品質を示すものではありません
- ローカルLLMや埋め込みモデルを使う機能は、特定のモデルでの品質を保証しません

---

## ドキュメント

`docs/` の文書は日本語・英語が混在しています。

| 目的 | 文書 |
| --- | --- |
| まず試す | [5分デモ](docs/demo.md) |
| 設計を知る | [アーキテクチャ](docs/architecture.md) / [記録のスキーマ](docs/schema.md) / [MCP](docs/mcp.md) |
| 取り込み・同期 | [取り込み設定](docs/knowledge-import.md) / [変換](docs/notion-conversion.md) / [同期](docs/sync.md) / [データソース同期](docs/data-source-sync.md) |
| 運用 | [受け入れ確認](docs/knowledge-acceptance.md) / [バックアップ・復元](docs/operations.md) / [Inboxレビュー](docs/inbox-review.md) |
| 上級・実験的 | [プロファイル分離](docs/profile-boundaries.md) / [管理ランタイム](docs/managed-runtime.md) / [同期記録の保持](docs/sync-evidence-retention.md) / [ハイブリッド検索](docs/hybrid-search.md) |
| メンテナー向け | [リリース手順](docs/releasing.md) / [ロードマップ](docs/roadmap.md) |

---

## 開発

```bash
.venv/bin/python -m unittest discover -s tests -v
```

CIはPython 3.11 / 3.12 / 3.13で実行しています。自動テストとCIは、架空のデータと公式MCP Python SDKのstdioクライアントを使います。
このリポジトリには架空のデータだけを含めます（個人のvault・認証情報・実際のNotion IDなどは含めません）。
報告・貢献のルール: [SECURITY.md](SECURITY.md) / [CONTRIBUTING.md](CONTRIBUTING.md)

## ステータス

v0.1（最初の公開版）。新機能よりも、インストールのしやすさ・セキュリティ・ドキュメントの正確さを優先しています。
今後の方向性と貢献の優先順位: [docs/roadmap.md](docs/roadmap.md)

## ライセンス

[Apache License 2.0](LICENSE)
