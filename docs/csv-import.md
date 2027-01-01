# CSVの取り込みと評価

Notionから書き出した形式のCSVを取り込む補助経路と、質問ファイルによる検索の評価（`km evaluate`）の説明。
Notionから直接取り込む場合は[Notionからの取り込み](notion-import.md)を参照。

```bash
.venv/bin/km import-csv --csv examples/notion-csv/blog-sample.csv --vault .state/demo-vault --scope demo
.venv/bin/km import-csv --csv examples/notion-csv/blog-sample.csv --vault .state/demo-vault --scope demo
.venv/bin/km index --vault .state/demo-vault --db .state/demo-import.sqlite3
.venv/bin/km search --db .state/demo-import.sqlite3 --scope demo --include-candidates 露出
.venv/bin/km evaluate --db .state/demo-import.sqlite3 \
    --questions evaluation/blog-sample-questions.yaml --scope demo --include-candidates
```

二回目の`import-csv`は何も書き換えない。行が変わった記録だけを書き直し、記録の数は増えない。
列名は自動で判定し、合わないときは `--id-column` `--title-column` `--body-column`
`--date-column` `--published-column` `--status-column` で指定する。`--dry-run` は結果だけを出す。
`--raw` を付けると、取り込んだ行そのものをvault外の指定ディレクトリへJSONで残す。

評価質問は `expect_ids` に加えて `min_hits` を持てる。複数記事を突き合わせる質問で
「4件中3件以上返ること」のような基準を書くため。`expect: unknown` は0件を期待する。

取り込んだ記録は`candidate`なので、検索・評価には `--include-candidates` が要る。
評価を通すためだけに`active`へ上げない。`active`への昇格はレビューを伴う別の作業（`km promote`）。
`evaluate`が測るのは目的の記録が返るかどうかで、その記録の内容が正しいかではない。
