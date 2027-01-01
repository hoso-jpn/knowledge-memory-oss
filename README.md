# knowledge-memory

**日本語** | [English](README.en.md)

> **AIエージェントに「出典つきの長期記憶」を渡す、ローカル完結の知識ベース**

自分のメモ（Markdownファイル）を検索可能にし、AIエージェントへMCP経由で渡します。
渡すときには、**どこから来た情報か・いつの情報か・人が確認済みか** が必ず一緒に付きます。

- 原本はただのMarkdownファイル。検索用のSQLiteは何度でも作り直せます
- 検索もMCPもローカルで完結。GPUも外部のLLM APIも不要です
- AIが提案した内容は「候補」止まり。採用するかどうかは人が決めます

| | |
| --- | --- |
| 向いている人 | 1人で使う小規模なメモ（vault）を、出典・日時・確認状態つきでAIエージェントに渡したい人 |
| 必要なもの | Python 3.11以上、SQLite 3.34以上（FTS5のtrigramに対応したもの） |
| しないこと | 内容の正しさの検証、アクセス制御、複数人での共有。既定の検索は文字列一致で、意味の近さでは探しません（[一覧](#できないこと保証しないこと)） |

---

## 5分で試す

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

## 入力と出力

| | 内容 |
| --- | --- |
| 入力（原本） | vaultフォルダのMarkdown（YAMLヘッダー付き）。書き方は [使い方ガイド](docs/usage.md#1-メモを書く)、全項目は [docs/schema.md](docs/schema.md) |
| 取り込み | Notion（読み取りのみ）・CSV・frontmatterのないMarkdownフォルダからは「候補」として取り込む。テキストメモはInboxで提案を作り、人が確認してから保存する |
| 索引 | `km index` で作るSQLite。vaultの外に置き、消しても作り直せる |
| 出力 | CLI（`km search` / `km get` / `km context`）と、読み取り専用のMCPサーバー `km-mcp` |
| 記録の状態 | `candidate`（候補）・`active`（採用済み）・`superseded`（置き換え済み）・`retracted`（撤回）の4種類。通常の検索に出るのは `active` だけ |

状態は人がコマンドで明示的に変えます（自動では変わりません）。用語と、一般的なRAGとの違いは [考え方と用語](docs/concepts.md)。

## よく使うコマンド

| コマンド | 用途 |
| --- | --- |
| `km validate` / `km index` | vaultの書式チェック / 検索索引を作る（メモを編集したら作り直す） |
| `km search` / `km get` | 検索 / 1件取得（自然文の質問は `--split-query`、別表記は `--alternative-query`。[詳細](docs/query-variants.md)） |
| `km context` | 目的に沿ったコンテキストを文字数上限つきで作る |
| `km promote` / `km retract` / `km supersede` | 記録の状態を変える（採用・撤回・置き換え） |
| `km-mcp` | MCPサーバー（[接続方法](docs/usage.md#aiエージェントにつなぐmcp)） |

取り込み・同期・Inbox・運用・実験的なコマンドを含む全一覧は [使い方ガイド](docs/usage.md#コマンド一覧)。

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
| 使い方 | [使い方ガイド](docs/usage.md)（自分のメモ・MCP・取り込み・Inbox・全コマンド） / [考え方と用語](docs/concepts.md) |
| 設計を知る | [アーキテクチャ](docs/architecture.md) / [記録のスキーマ](docs/schema.md) / [MCP](docs/mcp.md) |
| 検索・コンテキスト | [検索の規則](docs/search.md) / [コンテキスト生成](docs/context.md) / [自然文・別表記での検索と比較](docs/query-variants.md) / [未使用の質問での評価](tools/blind-eval/README.md) |
| 取り込み・同期 | [Notionから](docs/notion-import.md) / [CSVから](docs/csv-import.md) / [取り込み設定](docs/knowledge-import.md) / [変換](docs/notion-conversion.md) / [同期](docs/sync.md) / [データソース同期](docs/data-source-sync.md) |
| 運用 | [受け入れ確認](docs/knowledge-acceptance.md) / [バックアップ・復元](docs/operations.md) / [Inboxレビュー](docs/inbox-review.md) / [オフライン環境へのインストール](docs/offline-install.md) |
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
