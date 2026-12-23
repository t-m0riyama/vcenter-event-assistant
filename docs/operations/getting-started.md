# 利用開始ガイド

このドキュメントでは、vCenter Event Assistant の導入・設定・起動方法について説明します。

## 前提

- Python 3.12+
- 依存管理: [uv](https://github.com/astral-sh/uv)

## セットアップ

```bash
uv sync --all-groups
cp .env.example .env
# .env の DATABASE_URL を編集（下記）
```

### データベース URL（`DATABASE_URL`）


| 用途               | 例                                                                       |
| ---------------- | ----------------------------------------------------------------------- |
| PostgreSQL（本番向け） | `postgresql+asyncpg://user:pass@localhost:5432/vcenter_event_assistant` |
| SQLite ファイル      | `sqlite+aiosqlite:///./data/vea.db`（先に `mkdir -p data`）                 |
| SQLite メモリ       | `sqlite+aiosqlite:///:memory:`（主にテスト）                                   |

**運用上の目安:** SQLite（ファイル・メモリとも）は **小規模・単一ノード・開発向け**。vCenter を多数接続する本番や同時に API・取り込み・評価が走る環境では **PostgreSQL を推奨**する。SQLite は書き込みを直列化するため、大きな取り込みトランザクション中は API 応答が遅くなることがある。詳細は [backend-operations.md](backend-operations.md) を参照。

### ダイジェスト用 LLM（任意）

利用者向けのダイジェストの読み方・画面操作は [../userguide/digests.md](../userguide/digests.md) を参照する。チャットの使い方は [../userguide/chat.md](../userguide/chat.md) を参照する（ダイジェストと同じ `LLM_DIGEST_*` を基本に利用）。

環境変数の一覧は [.env.example](../../.env.example) の「Batch digest」と LLM 節を参照する。

- **OpenAI 互換**（`LLM_DIGEST_PROVIDER=openai_compatible`）は、**Ollama** や **LM Studio** など、Chat Completions 形式（`POST …/chat/completions`）のローカル API にも向けられる。
- **Ollama の例:** `LLM_DIGEST_BASE_URL=http://127.0.0.1:11434/v1`、`LLM_DIGEST_MODEL` には `ollama pull` 済みのモデル名（例: `llama3.2`）。
- **`LLM_DIGEST_API_KEY` が空のときはテンプレートのみ**でダイジェストを保存し、外部 LLM は呼ばない。ローカルでキー不要なサーバでも、現状は **非空のダミー値**（例: `ollama`）を入れないと LLM 呼び出しに進まない。チャットは任意で `LLM_CHAT_*` で上書き（詳細は `.env.example`）。
- **`LLM_DIGEST_API_KEY` を設定すると、ダイジェストだけでなく、チャットとインシデントの LLM の要約も使えるようになる。** 要約は、operator 以上が画面で確かめて押したときに、インシデントの情報の一部と、その期間のタイムラインの手掛かりを匿名化して送る。使わせないときは `INCIDENT_LLM_SUMMARY_ENABLED=false` にする（[運用ガイドの 4.4](backend-operations.md#44-インシデントの-llm-の要約既定で有効)）。
- **Docker Compose で app を動かし**、ホスト上の Ollama に繋ぐ場合は、`LLM_DIGEST_BASE_URL` を `http://host.docker.internal:11434/v1` にする（`localhost` はコンテナ自身を指す。Docker Desktop の macOS / Windows を想定した例）。

## 起動

- **通常利用**: UI と API を **同一オリジン**（既定は `http://localhost:8000`）で使う。Docker Compose、またはローカルでフロントをビルドしてからバックエンドを起動する。
- **開発用途**: バックエンド（既定はポート 8000）と Vite 開発サーバー（既定はポート 5173）の **二窓**。ブラウザは Vite の URL を開き、`/api` などは開発サーバーがバックエンドへプロキシする。

バックエンドの待受ポートは、リポジトリルートの `.env` で `UVICORN_PORT` に 1〜65535 の値を指定して変更できる。未設定時は `8000`。この設定はローカル CLI、Docker Compose、Vite 開発プロキシで共通して使われる。

```dotenv
UVICORN_PORT=9000
```

### 通常利用（UI をブラウザで使う）（本番ビルド済み UI）

フロントのソースを編集せず UI を使う、または本番に近い単一プロセスで試す場合。

#### Docker Compose で起動

前提: [Docker](https://docs.docker.com/get-docker/) および Docker Compose v2（`docker compose` コマンド）。

1. リポジトリルートで `.env` を用意する（未作成なら `cp .env.example .env`）。Compose は `env_file` として参照する。待受ポートを変更する場合は、同じファイルに `UVICORN_PORT=9000` のように指定する。
2. 利用する DB に合わせて、**テンプレートのいずれかを `docker-compose.yml` にコピー**する（このファイル名が Compose の既定である）。
   - **SQLite（単一コンテナ・名前付きボリューム）:** `cp docker-compose.sqlite.yml docker-compose.yml`
   - **PostgreSQL（`postgres` サービス付き）:** `cp docker-compose.postgres.yml docker-compose.yml` のうえ、`.env` に **`POSTGRES_PASSWORD`** を設定する（`postgres` コンテナと `app` の `DATABASE_URL` の両方で同じ値が使われる）。指定例は次のとおり。
     - `.env` に 1 行追加する例: `POSTGRES_PASSWORD=your-strong-password`
     - シェルで一時指定して起動する例: `POSTGRES_PASSWORD='your-secure-password' docker compose up --build`
     - **未設定の場合は compose が起動に失敗する**（弱い既定パスワードを排除）。
     - パスワードに `@` や `:` などが含まれる場合は、URL 用に**エンコード**した値を `POSTGRES_PASSWORD` に渡すか、シンプルな文字列に変更すること。
3. ビルドして起動する。

```bash
docker compose up --build
```

UI と API は既定で `http://localhost:8000`（動作確認は `http://localhost:8000/health` でもよい）。例えば `UVICORN_PORT=9000` の場合は `http://localhost:9000` となる。Compose は指定ポートをコンテナ内の待受と `127.0.0.1` の公開ポートの両方に適用する。

DB は起動時に自動で最新のスキーマへ更新する。既存 SQLite DB の変更前には DB 隣の `backups/` にバックアップを保存する。PostgreSQL は更新前に運用側でバックアップを取得する。更新時は旧 app を停止してから新しい app を起動する。設定・失敗時の復旧方法は [開発者向け手順](../development/development.md#自動移行の設定と排他制御) を参照する。

**初回ログイン:** 起動前に `.env` へ `VEA_BOOTSTRAP_ADMIN_USERNAME` と `VEA_BOOTSTRAP_ADMIN_PASSWORD` を設定しておくと、空の DB に初期 admin が作られる（詳しくは下の「ログイン」）。

**セキュリティ:** コンテナをインターネットに直接晒さず、リバースプロキシ側で TLS 終端とネットワーク制限を行うこと。HTTPS で配信する場合は `VEA_SESSION_COOKIE_SECURE=true` にする（`APP_ENV=production` では既定で有効）。

テンプレートはリポジトリで `docker-compose.sqlite.yml` / `docker-compose.postgres.yml` として管理し、コピーで生成した `docker-compose.yml` は `.gitignore` により追跡しない。

#### ローカルで Python から起動する

`frontend/dist` にビルド成果物があり `index.html` が存在するとき、FastAPI の `create_app()` が **同一プロセス**で SPA と API を配信する。`dist` が無い場合は API のみ応答し、ブラウザ用の UI は出ない。

1. リポジトリルートで `.env` を用意する（未作成なら `cp .env.example .env`）。待受ポートを変更する場合は `UVICORN_PORT=9000` のように指定する。

2. 初回または依存変更時: `frontend` で `npm install`

```bash
(cd frontend; npm install)
```

3. フロントエンドをビルドし、起動する

```bash
(cd frontend; npm run build); uv run vcenter-event-assistant
```
4. ブラウザで既定の `http://localhost:8000`、または `UVICORN_PORT` で指定したポートを開く。起動に成功すると概要タブが表示されます（下図は `MOCK_MODE=1` で取得した例。ヘッダ下にモックバナーが出ます）。

![起動後の概要タブ](../images/summary.png)

### ログイン

認証は既定で有効で、ブラウザで開くとログイン画面が出る。ユーザーが 1 人もいない DB では、起動前に `.env` で初期 admin を指定する。

```dotenv
VEA_BOOTSTRAP_ADMIN_USERNAME=admin
VEA_BOOTSTRAP_ADMIN_PASSWORD=12文字以上のパスワード
```

ログインできたら `VEA_BOOTSTRAP_ADMIN_PASSWORD` は `.env` から削除する。CLI（`uv run vcenter-event-assistant-admin create-user admin --role admin`）で作ってもよい。ロールごとの権限やユーザーの追加は [ログインとロール](../userguide/authentication.md) を参照する。

ローカル開発でログインを省きたい場合だけ `VEA_AUTH_ENABLED=false` にできる（本番 `APP_ENV=production` では起動を止める）。

### 開発用途（フロントエンドの改修・HMR）（Vite 開発サーバー）

React / Vite のホットリロードで UI を開発する場合は **別ターミナル**で次を実行する。

**ターミナル 1（バックエンド）**

```bash
uv run vcenter-event-assistant
```

`uv run` は開発用の起動方法です。本番では `exec .venv/bin/vcenter-event-assistant` で起動します（`exec` を付けないとシェルが親として残ります。理由は [コレクタプラグイン](collector-plugins.md) の「脅威モデル」）。

**ターミナル 2（フロント）** — `npm install` は初回または `package.json` 更新時。

```bash
cd frontend && npm install && npm run dev
```

**ブラウザ**: 既定では `http://localhost:5173`（Vite が表示する URL でもよい）。`/api` と `/health` は、リポジトリルートの `.env` にある `UVICORN_PORT`（未設定時は 8000）を使ってバックエンドへプロキシする。フロントの npm スクリプト一覧は [frontend.md](../development/frontend.md) を参照する。

### 起動後の主な画面例

下図は `MOCK_MODE=1`（デモ用 DB）で起動したときのキャプチャです。タブごとの説明と追加の画面例は [frontend.md](../development/frontend.md) を参照してください。

![グラフタブ](../images/metrics.png)

### モックモード（外部サービスなしのデモ・開発）

vCenter・SMTP・LLM・WEB 検索 API が無い環境でも、UI と主要フローを試せます。手順・画面の見え方・注意事項の正本は **[モックモードの使い方](../userguide/mock-mode.md)** です。

最短の起動例:

```bash
# .env に追記（またはシェルで指定）
MOCK_MODE=1
DATABASE_URL=sqlite+aiosqlite:///./data/vea.dev.db
# 初回だけ: ログイン用の初期 admin（ログイン後は削除してよい）
VEA_BOOTSTRAP_ADMIN_USERNAME=admin
VEA_BOOTSTRAP_ADMIN_PASSWORD=demo-admin-password

uv run vcenter-event-assistant
```

起動に成功するとヘッダ付近にモックバナーが表示され、シード済みのデモイベントや登録済みの `mock-demo-vc` を確認できます。

![モックモード時のイベントタブ](../images/events.png)

![モックモード時の vCenter 設定](../images/settings-vcenters.png)

実装詳細は [development.md](../development/development.md#モックモードmock_mode1) を参照してください。

## 利用者向けガイド

画面の操作やアラート通知の仕組み（開発者向け API 説明ではない）:

- [ログインとロール](../userguide/authentication.md) — 初期 admin、ロールごとの権限、ユーザー管理 CLI
- [モックモードの使い方](../userguide/mock-mode.md) — 外部サービスなしのデモ・開発起動
- [アラート機能の使い方](../userguide/alerts.md) — ルール設定、メール通知、通知履歴
- [タイムラインタブの使い方](../userguide/timeline.md) — 障害の初動で、出来事を時系列に見る
- [グラフタブの使い方](../userguide/graph.md) — メトリクス時系列、イベント件数オーバーレイ、エクスポート

## セキュリティ

アプリはログインとロールによる権限制御を持つ（[ログインとロール](../userguide/authentication.md)）。TLS は持たないので、本番ではリバースプロキシで TLS 終端とネットワーク制限を行い、インターネットに直接公開しないこと。
