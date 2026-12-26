# オフライン環境へのインストール

ネットワークにつながらないマシン（閉域網・持ち出し不可の端末など）へ knowledge-memory を入れる手順です。
ネットワークのあるマシンで依存パッケージ一式（wheelhouse）を作り、それを運び込んで
`pip install --no-index --find-links` で入れます。インストール後の動作に外部サービスは要りません。

CI（`package` workflow の `offline` ジョブ）は、この手順を Linux / Python 3.13 で毎回確認しています。
wheelhouse を作る段階だけネットワークを使い、インストール・テスト・Docker + mcpo の起動は
`docker run --network none` / `docker build --network none` で行います。

## 1. wheelhouse を作る（ネットワークのあるマシン）

**運び込み先と同じ OS・CPU アーキテクチャ・Python のマイナーバージョン** で作ってください。
依存パッケージの一部（PyYAML、pydantic-core など）はプラットフォームごとに別の wheel になります。

```bash
git clone https://github.com/hoso-jpn/knowledge-memory-oss.git
cd knowledge-memory-oss
git checkout <使うコミット>              # scripts/offline_check.sh を含むコミット
python3.13 -m venv .venv                 # 運び込み先と同じマイナーバージョン
.venv/bin/python -m pip wheel --wheel-dir ../wheelhouse '.[mcp]'
```

- `.[mcp]` は MCP サーバー `km-mcp` を使う場合です。CLI だけなら `.` で足ります
- Docker + mcpo で HTTP として公開する場合は、同じコマンドに `mcpo` を加えます（[4.](#4-docker--mcpo-で動かす)）
- `semantic` extra（実験的なハイブリッド検索）は PyTorch を含み大きくなります。必要な場合だけ加えてください。
  モデルの重みは wheelhouse に入らないので、別に運び込む必要があります（[hybrid-search.md](hybrid-search.md)）

運び込み先と OS・アーキテクチャが違うマシンでしか作れない場合は、`pip download` に
`--platform`・`--python-version`・`--only-binary=:all:` を指定する方法があります。
この方法は CI で確認していません。インストール後に [3.](#3-動作を確認する) の確認を必ず行ってください。

運ぶ前に一覧とハッシュを控えておくと、運び込んだ後に中身が変わっていないことを確かめられます:

```bash
(cd ../wheelhouse && sha256sum *.whl > SHA256SUMS)
```

チェックアウト（テスト・サンプルデータ・`scripts/offline_check.sh` を含む）も一緒に運び込みます。
`git archive --format=tar.gz -o ../knowledge-memory-src.tar.gz HEAD` で1ファイルにできます。

## 2. インストールする（オフラインのマシン）

```bash
(cd wheelhouse && sha256sum -c SHA256SUMS)
python3.13 -m venv .venv
.venv/bin/python -m pip install --no-index --find-links wheelhouse 'knowledge-memory[mcp]'
```

`--no-index` によって pip はパッケージインデックスに一切接続せず、`wheelhouse` の中だけから解決します。
足りないパッケージがあればインストールは失敗します（ネットワークへ取りに行くことはありません）。
その場合は、1. の環境（OS・アーキテクチャ・Python）が運び込み先と一致しているかを確認してください。

## 3. 動作を確認する

運び込んだチェックアウトのルートで、CI と同じ確認を実行できます:

```bash
sh scripts/offline_check.sh /path/to/wheelhouse "$PWD"
```

このスクリプトは次を順に行います。

1. `pypi.org` に接続できないことを確認する（接続できたら止まる。オフラインでの確認であることを示すため）
2. チェックアウトを一時フォルダへコピーし、新しい venv に `--no-index` でインストールする
3. パッケージが `src/` ではなく site-packages から読み込まれていることを確認する
4. 単体テスト（`python -m unittest discover -s tests`）、`km validate` / `index` / `search` / `get`、デモを実行する
5. wheelhouse に mcpo があれば、`127.0.0.1` で mcpo を起動し、OpenAPI 経由で `search_memory` を呼ぶ

テストはローカルの loopback（`127.0.0.1`）上に架空の HTTP サーバーを立てるものを含みます。
loopback まで止めた環境ではそれらのテストが失敗します。

## 4. Docker + mcpo で動かす

[mcpo](https://github.com/open-webui/mcpo) は MCP サーバーを OpenAPI（HTTP）として公開するプロキシです。
stdio の MCP クライアントを使えない環境で `km-mcp` を使う場合の手順です。
`km-mcp` 自体は読み取り専用のままで、vault・索引・scope はコンテナ起動時に固定されます。

### イメージを作る

1. の wheelhouse を `mcpo` 入りで作ります（[`examples/docker/Dockerfile`](../examples/docker/Dockerfile) の
   ベースイメージと同じ Python マイナーバージョン、既定は 3.13）:

   ```bash
   .venv/bin/python -m pip wheel --wheel-dir ../offline/wheelhouse '.[mcp]' mcpo
   ```

2. ベースイメージ（既定は `python:3.13-slim`）をオフラインのマシンへ運び込みます
   （`docker save` / `docker load`）。
3. ビルドします。Dockerfile の `RUN` はネットワークを使わないので、`--network none` を付けられます:

   ```bash
   docker build --network none -t km-offline -f examples/docker/Dockerfile ../offline
   ```

   ビルドコンテキスト（ここでは `../offline`）には `wheelhouse/` だけを置きます。
   vault や索引をイメージに入れないでください。

### 索引を作って起動する

索引に記録される vault のパスと、サーバーに渡す vault のパスは一致している必要があります。
コンテナの中のパス（`/data/vault`）で索引を作ってください。

```bash
docker volume create km-state
docker run --rm --network none -v /path/to/my-vault:/data/vault:ro -v km-state:/data/state \
  --entrypoint km km-offline index --vault /data/vault --db /data/state/index.sqlite3

docker run -d --name km-mcpo -p 127.0.0.1:8000:8000 \
  -e MCPO_API_KEY=<任意の長いランダム文字列> \
  -v /path/to/my-vault:/data/vault:ro -v km-state:/data/state \
  km-offline km-mcp --vault /data/vault --db /data/state/index.sqlite3 --scope personal
```

- **`MCPO_API_KEY` を必ず設定してください。** 設定しないと mcpo は認証なしで応答します。
  設定すると、`Authorization: Bearer <キー>` のないリクエストは 401 で拒否されます
- ポートは `127.0.0.1` にだけ公開してください（`-p 127.0.0.1:8000:8000`）。`scope` はアクセス制御ではありません
- vault は読み取り専用（`:ro`）でマウントします。メモを編集したら、上の `km index` をやり直してください
- 候補（`candidate`）を見せる場合は、`km-mcp` の引数に `--include-candidates` を加えます

動作確認（API キーを設定した場合）:

```bash
curl -s -H "Authorization: Bearer <キー>" -H 'Content-Type: application/json' \
  -d '{"query":"清書"}' http://127.0.0.1:8000/search_memory
```

ツール一覧は `http://127.0.0.1:8000/docs` で確認できます。

## 確認している範囲

- CI で確認しているのは Linux（x86_64）・Python 3.13・`mcp` extra・mcpo 0.0.23 の組み合わせです
- macOS・Windows、他の Python バージョン、`semantic` extra、`pip download --platform` で作った wheelhouse は
  CI では確認していません
- mcpo は外部のプロジェクトです。このリポジトリは mcpo の安全性や将来の互換性を保証しません
