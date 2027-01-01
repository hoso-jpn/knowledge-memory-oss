# Notionからの取り込み

`km fetch-notion` と `km import-notion` の手順と保証範囲。データベースごとの設定ファイルは[knowledge-import.md](knowledge-import.md)、表・添付の変換は[notion-conversion.md](notion-conversion.md)、継続同期は[sync.md](sync.md)・[data-source-sync.md](data-source-sync.md)を参照。

Notionが正本、`fetch-notion` が保存するスナップショットが中間、Markdownと索引が派生物。
読み取りだけを行う。Notion側の作成・編集・公開は一切しない。

接続設定（トークンはチャットや履歴に貼らない）：

1. <https://www.notion.so/profile/integrations> で内部インテグレーションを作る。
   必要な権限は読み取りのみ。Insert・Update content は付けない。
2. 発行されたシークレットを控える。
3. 対象データベースのページを開き、右上の `...` → `Connections` → 作ったインテグレーションを追加する。
   これをしないと、トークンが正しくても404になる。
4. シェルの環境変数へ入れる。リポジトリにも会話にも書かない。

```bash
read -rs NOTION_TOKEN && export NOTION_TOKEN     # 入力は画面に出ない
```

```bash
.venv/bin/km fetch-notion --out ~/knowledge-snapshot --data-source <data source id> --vault ~/knowledge-vault
.venv/bin/km describe-snapshot --snapshot ~/knowledge-snapshot
.venv/bin/km import-notion --snapshot ~/knowledge-snapshot --vault ~/knowledge-vault --scope personal --body-source page
.venv/bin/km index --vault ~/knowledge-vault --db ~/knowledge.sqlite3
.venv/bin/km search --db ~/knowledge.sqlite3 --scope personal --include-candidates 検索語
```

`fetch-notion` は一覧・本文・プロパティを最後まで辿り、途中で止まった場合は何も書かずに失敗する。
各応答について `results` が配列であること、`has_more` と `next_cursor` が矛盾しないこと、
カーソルが前へ進むことを確認する。件数がmanifestと合わない場合も不完全として扱う。
成功した取得だけが既存のスナップショットを置き換え、置き換えに失敗した場合は元へ戻す。

## 書き込みの保証

取り込みは全件を組み立てて検証してから書き出す。書き出しは、全ファイルを隣に用意し、
既存ファイルを退避してから置き換える。**実行時の例外**（I/Oエラー、権限、容量不足など）では、
置き換え済みのファイルを元に戻し、その実行で新規作成したファイルを削除する。結果として
vaultは実行前と同じになる。

**プロセスの強制終了**（SIGKILL、電源断）は保証の対象外。置き換えの途中で落ちた場合は一部だけが
新しい状態で残りうる。その場合は取り込みを再実行すれば揃う。ファイルシステムのfsyncは行っていない。

## 既存の記録を黙って上書きしない

再取り込みの判定は原データと出力を分けて行う。`content_sha256` が原データ、`render_sha256` が
生成したノート自身のダイジェストで、後者には変換の版と設定（`render_settings`）が含まれる。

- 取り込み設定や変換実装を変えると、原データが同じでも `revised` として作り直す。
- 同じ設定で同じ記録を読み直しただけなら `unchanged` で、ファイルには触れない。
- 取り込み後に人が手で編集した記録は `locally_modified` として報告し、上書きしない。
- `active` などへ昇格済みの記録は `promoted` として報告し、上書きしない。
- 既存の記録と `scope` が異なる取り込みは、何も書かずに中止する。

`describe-snapshot` は、本文がページ本文と`Content`のようなプロパティのどちらに入っているかを
実データで数えて示す。構造は記録ごとに違いうるので、決め打ちせずここで確認する。

本文の採用元は、発行側の規則を写した `--page-body-slugs` で決めるのが基本。指定した slug は
ページ本文、それ以外はプロパティを使う。「本文がある方を使う」にしないのは、移行の副産物として
ページに文が残っている記録まで勝手に切り替わるため。指定した slug のページ本文が空なら
プロパティへ退避し、どちらにも本文が無い記録は取り込まずに保留する。採用元は `origin.body_from`、
理由は `origin.body_rule` に記録するので、再実行しても同じ選択になる。

`--page-body-slugs` を渡さない場合は `--body-source auto` になり、本文がどちらか一方にしかない
記録だけを取り込み、両方にある記録は `needs_body_choice` として理由付きで保留する。
黙って連結も優先もしない。

`--title-property` はカンマ区切りを受け取り、空でない部分を `；` でつなぐ。
分類用の title プロパティと記事名のプロパティが分かれている場合に、発行側と同じ見出しにできる。

プロパティの本文は、装飾とリンクを `<strong>` `<em>` `<a href>` として復元してから扱う。
Notionは`**`や`[]()`をplain_textから落とすため、復元しないと強調とリンクが消える。
装飾もリンクも無い断片は1バイトも変えないので、元からHTMLの記事はそのまま通る。

プロパティの中身がHTMLかMarkdownかも記録ごとに違いうる。判定は閉じたブロック要素
（`</p>`・`</h2>`・`</blockquote>` など）の有無で行う。Markdownに`<a>`や`<br>`が混じっていても
HTMLとは見なさず、原文のまま通す。HTMLと判定した場合だけ見出し・引用・コード・リンク・
箇条書きを保ったMarkdownへ変換する。強調（`<strong>`・`<em>`）は文字だけを残し、記号は付けない。

スナップショット・vault・DBはこのリポジトリの外に置く。取得した記事本文はコミットしない。
