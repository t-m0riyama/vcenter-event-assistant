# 開発者向けメモ


## ローカル SQLite の使い分け

| ファイル | 用途 |
| --- | --- |
| `./data/vea.db` | 手元の永続データ（UI で触る本番相当）。**開発・スクリプト・エージェントでは触らない** |
| `./data/vea.dev.db` | 日常開発・Alembic 試行・ベンチマーク・エージェント検証用（`.env` の推奨 `DATABASE_URL`） |

開発用 DB の初期化:

```bash
uv run scripts/init_dev_db.py
```

vCenter 削除 + 関連 events の CASCADE スモーク:

```bash
uv run scripts/verify_dev_db.py
```

どちらも `VEA_DEV_DATABASE_URL` 未設定時は `./data/vea.dev.db` を使う（**シェルの `DATABASE_URL` は読まない**）。一時的に別ファイルへ向ける例:

```bash
VEA_DEV_DATABASE_URL=sqlite+aiosqlite:///./data/vea.dev.db uv run scripts/init_dev_db.py
```

**ルール:** ad-hoc の Python ワンライナー・ベンチマークは `:memory:` または `vea.dev.db` のみ。`vea.db` への直接 INSERT は禁止。

**worktree 推奨:** リポジトリ直下（`main` チェックアウト）の `.env` や `./data/vea.db` を触らないため、DB 初期化・アプリ起動・Alembic 試行は **隔離 worktree** で行う。

```bash
git check-ignore -q .worktrees   # 未 ignore なら .gitignore に追加してから
git worktree add .worktrees/<topic> -b feature/<topic>
cd .worktrees/<topic>
cp .env.example .env             # DATABASE_URL は vea.dev.db を既定に
uv run scripts/init_dev_db.py
```

worktree 内の `./data/` はリポジトリ直下の `data/` とは別ディレクトリになる。リポジトリ直下の `.env` は **`vea.db`（手元の永続データ）** のまま維持する。

`pytest` は [`tests/conftest.py`](../../tests/conftest.py) で `:memory:` を強制するため、単体テストはどちらのファイル DB も変更しない。

## モックモード（`MOCK_MODE=1`）

**使い方（起動・画面・FAQ）の正本:** [../userguide/mock-mode.md](../userguide/mock-mode.md)

外部の vCenter / SMTP / LLM / Tavily・Firecrawl なしでアプリを動かすデモ・開発用フラグ。実装上の挙動は次のとおり。

| 項目 | 挙動 |
| --- | --- |
| 起動時 | [`mock_mode_seed.py`](../../src/vcenter_event_assistant/dev/mock_mode_seed.py) がデモ vCenter・イベント・メトリクス等を冪等投入 |
| 収集・接続テスト | pyVmomi を呼ばず合成データを返す |
| アラートメール | SMTP せずログへ出力し成功扱い |
| LLM / WEB 検索 | 決定論的な固定応答（API キー不要） |
| LangSmith | `MOCK_MODE` 中はトレーサを付けない（外部送信なし） |
| `SCHEDULER_ENABLED` | 独立。`true` ならモック収集が定期実行、`false` ならシードのみ |

```bash
MOCK_MODE=1 DATABASE_URL=sqlite+aiosqlite:///./data/vea.dev.db \
  VEA_BOOTSTRAP_ADMIN_USERNAME=admin VEA_BOOTSTRAP_ADMIN_PASSWORD=demo-admin-password \
  uv run vcenter-event-assistant
```

認証は既定で有効なので、新しい DB では `VEA_BOOTSTRAP_ADMIN_*` で初期 admin を作り、その資格情報でログインする（ユーザーがいる DB では無視される）。ログインを省きたいローカル開発では、代わりに `VEA_AUTH_ENABLED=false` を付けてもよい。

Playwright 用の最小シード（`SCREENSHOT_E2E_SEED=1`）とは別物。併存可能。テストは `tests/test_mock_mode.py`。

## 基本的な開発操作

### データベースマイグレーション（Alembic）

#### 運用ルール

**スキーマ変更は Alembic リビジョン追加のみ**で行う。次は **行わない**（2-1 で廃止済み）。

- `Base.metadata.create_all` を起動時に呼ぶ
- `session.py` 等に手書きの `_ensure_*` 列追加関数を足す
- モデルだけ変更して Alembic を更新しない

モデルを [`src/vcenter_event_assistant/db/models.py`](../../src/vcenter_event_assistant/db/models.py) で変更したら、必ず `alembic/versions/` にリビジョンを追加し、PR では **モデルとマイグレーションをセット**でレビューする。起動時は [`init_db()`](../../src/vcenter_event_assistant/db/session.py) が 排他制御・SQLite バックアップ付きで Alembic **`upgrade head`** を実行する。

SQLite の起動時移行は `PRAGMA foreign_keys=ON` の接続で実行する。`event_entities` は
`events` を参照する最初の外部キーを持つため、`batch_alter_table` で `events` を作り直すと、
`DROP TABLE` に伴う暗黙の `DELETE` が `ON DELETE CASCADE` を起こし、子表が空になる。
`events` を作り直す移行では、トランザクションを始める前に外部キーを無効にして移行後に戻すか、
子表の行を退避して作り直し後に復元する。

#### 起動時の `init_db()` の挙動

| DB の状態 | 処理 |
| --- | --- |
| `alembic_version` あり | `upgrade head` のみ（未適用リビジョンがあれば適用） |
| 空 DB（テーブルなし） | stamp せず `upgrade head`（全テーブル作成） |
| 旧 DB（`alembic_version` なし・`vcenters` 等あり） | 列 fingerprint で stamp → `upgrade head` |
| fingerprint が曖昧 | **起動 abort**（`LegacySchemaStampError`） |

fingerprint は次の 3 列の有無で stamp 先を推定する（[`alembic_runner.py`](../../src/vcenter_event_assistant/db/alembic_runner.py)）。

| `events.user_comment` | `event_type_guides.action_required` | `alert_states.last_notified_at` | stamp 先リビジョン |
| --- | --- | --- | --- |
| あり | あり | あり | `k4l5m6n7o8p9`（旧リビジョン） |
| あり | あり | なし | `j3k4l5m6n7o8` |
| あり | なし | なし | `b2c3d4e5f6a7` |
| なし | なし | なし | `c4d27748ae50` |

上記以外の組み合わせは自動 stamp できない。**バックアップから復元**するか、スキーマを確認のうえ手動で `alembic stamp` する（下記「トラブルシューティング」）。

#### 自動移行の設定と排他制御

通常の更新では、アプリ起動だけで未適用のマイグレーションを適用する。Docker イメージには `alembic.ini` と `alembic/` を同梱している。

- `VEA_DB_AUTO_MIGRATE=true`（既定）: 起動時に移行する。`false` は手動移行用で、DB が head の場合だけ起動できる。空 DB・旧 DB では停止する。
- `VEA_DB_MIGRATION_LOCK_TIMEOUT_SECS=300`（既定）: ロック待機の上限秒数。0 は即時取得のみ。負数は設定エラー。
- `VEA_DB_BACKUP_GENERATIONS=5`（既定）: SQLite 自動バックアップの保持世代数。0 は無制限。負数は設定エラー。

SQLite ファイルは DB 隣の `<DB名>.migrate.lock` の `flock`、PostgreSQL は session advisory lock で同時起動を直列化する。待機後にリビジョンを読み直し、先行プロセスが更新済みならスキップする。SQLite のメモリ DB はプロセスごとに独立するためファイルロックとバックアップは不要。SQLite ファイルの排他制御は Linux/macOS が対象で、ロック機構がない環境では起動を停止する。ロックファイルはプロセス終了後も存在してよい。稼働中に削除しないこと。

移行が必要な既存 SQLite DB は、stamp より前に SQLite backup API で WAL 内の書き込みを含めて退避する。保存先は DB 隣の `backups/<DB名>.<UTC日時>.<一意ID>.pre-migrate.bak`、権限は所有者のみ読み書き可能な `0600`。空 DB・head 到達済み DB は退避しない。成功後に同じ DB の自動バックアップだけを世代整理する。失敗時のバックアップと手動バックアップは保持する。PostgreSQL のバックアップは運用側で取得する。

ログには `DB_MIGRATION_STARTED`、`DB_MIGRATION_BACKUP_CREATED`、`DB_MIGRATION_COMPLETED`、`DB_MIGRATION_SKIPPED`、`DB_MIGRATION_FAILED` を出す。DB 接続 URL や認証情報は出力しない。バックアップ失敗・移行失敗・ロック待ち超過では API 受付とスケジューラ開始前に停止する。自動 downgrade や自動復元は行わない。

ロックは起動処理同士の排他制御であり、稼働中の旧アプリへのアクセスを停止するものではない。更新時は旧アプリを停止してから新しいアプリを起動する。手動の Alembic コマンドもアプリ停止後に実行する。

#### モデル変更の開発手順

1. `models.py` を編集する。
2. リビジョンを生成する（内容は必ず目視確認する）。

```bash
export DATABASE_URL=sqlite+aiosqlite:///./data/vea.dev.db   # または PostgreSQL URL
uv run alembic revision --autogenerate -m "describe_change"
```

3. 生成された `alembic/versions/*.py` をレビューし、不要な drop/create が無いか確認する。
4. ローカル DB で適用する。

```bash
uv run alembic upgrade head
```

5. `uv run pytest -q`（特に [`tests/test_db_session_migrations.py`](../../tests/test_db_session_migrations.py)）を実行する。

手動でマイグレーションのみ実行する場合も同じく `upgrade head` を使う。

```bash
export DATABASE_URL=sqlite+aiosqlite:///./data/vea.dev.db
uv run alembic upgrade head
```

現在の head リビジョン ID は `uv run alembic heads` で確認できる（コードでは `get_alembic_head()` が `ScriptDirectory` から導出する）。

#### 既存 DB を新バージョンに上げる前（バックアップ必須）

**Grilling 決定:** 本番・ステージングなど **既存データを持つ DB** をアップグレードする前に、必ずバックアップを取る。起動時の自動 stamp / upgrade は通常成功するが、失敗時や曖昧 fingerprint 時に復旧できるようにする。

**SQLite（ローカル `./data/vea.db`）**

1. アプリ（または `docker compose`）を停止する。
2. DB ファイルをコピーする。

```bash
mkdir -p backup
cp ./data/vea.db "./backup/vea.db.$(date +%Y%m%d-%H%M%S).bak"
```

**SQLite（Docker Compose・ボリューム `vea_data`）**

1. `docker compose stop` で app を止める。
2. ボリュームからファイルを退避する（例）。

```bash
mkdir -p backup
docker run --rm \
  -v "$(docker volume ls -q | grep vea_data | head -1):/data:ro" \
  -v "$(pwd)/backup:/backup" \
  alpine cp /data/vea.db "/backup/vea.db.$(date +%Y%m%d-%H%M%S).bak"
```

ボリューム名は環境により `プロジェクト名_vea_data` になる。`docker volume ls` で確認する。

**PostgreSQL**

1. アプリを停止する（書き込みを止める）。
2. 論理ダンプを取得する。

```bash
export DATABASE_URL=postgresql+asyncpg://user:pass@localhost:5432/vcenter_event_assistant
# 接続情報に合わせて pg_dump（asyncpg URL ではなく libpq 形式）
pg_dump -h localhost -U user -d vcenter_event_assistant -Fc -f "./backup/vea-$(date +%Y%m%d-%H%M%S).dump"
```

復元例（SQLite）: アプリ停止 → 問題の `vea.db` を退避 → バックアップを `data/vea.db` に戻す → 再起動。

#### バージョンアップ手順（運用）

1. 上記のとおり **バックアップ**を取る。
2. 新しいイメージ／コードをデプロイし、アプリを起動する（lifespan 内の `init_db()` が `upgrade head` を実行）。
3. 起動ログで `DB_MIGRATION_COMPLETED` または `DB_MIGRATION_SKIPPED` を確認する。
4. 必要なら `GET /health` および主要画面で DB 参照が成功することを確認する。

手動のみ適用する場合は、バックアップ後に `DATABASE_URL` を設定して `uv run alembic upgrade head` を実行してから起動してもよい。

#### トラブルシューティング

**起動ログに `DB_MIGRATION_FAILED` が出る**

アプリを停止して原因を解消してから再起動する。ロック待ち超過は先行プロセスの状態を確認し、必要なら待機上限を延ばす。バックアップ失敗は DB 隣のディレクトリへの書き込み権限・空き容量を確認する。未知リビジョンや複数 head はイメージ／コードと DB の履歴を照合し、安易に head へ stamp しない。

SQLite の移行途中で失敗した場合は、全アプリを停止し、DB 本体と `-wal` / `-shm` があればまとめて別の場所へ退避してから、移行前バックアップを DB 本体へ戻す。古い WAL を復元した DB に適用しないこと。失敗原因を直してから起動する。PostgreSQL は運用側のバックアップから復旧する。

自動適用を止める場合は `VEA_DB_AUTO_MIGRATE=false` を設定し、アプリ停止・バックアップ後に `uv run alembic upgrade head`（Docker は `docker compose run --rm app alembic upgrade head`）を実行する。更新前の DB のままでは起動できない。旧 DB の stamp が必要な場合は次の手順も参照する。

**起動時に `LegacySchemaStampError`（fingerprint 曖昧）**

- ログに `user_comment` / `action_required` / `last_notified_at` の有無が出る。手動で列を追加・削除した DB、または部分マイグレーション状態の可能性がある。
- **バックアップから復元**し、スキーマを Alembic 履歴と一致させる。
- 復元後も解決しない場合は、実スキーマに合うリビジョンを特定し、**バックアップを取ったうえで**手動 stamp する。

```bash
export DATABASE_URL=...
uv run alembic stamp <revision_id>   # 例: k4l5m6n7o8p9
uv run alembic upgrade head
```

stamp は「この DB は既にそのリビジョン相当のスキーマである」と Alembic に記録する操作であり、**スキーマを自動修正しない**。stamp 先を誤ると以降の `upgrade` が失敗するため、不明な場合はバックアップ復元を優先する。

**`alembic_version` と実スキーマがずれた**

- 同様にバックアップ復元 → 正しいリビジョンへの stamp → `upgrade head`、またはクリーン DB への再構築（データ移行が別途必要）を検討する。

### 開発・テストコマンド

```bash
uv run ruff check src tests
uv run mypy
uv run pytest -q
uv run pytest --durations=30  # 逐次実行で遅いテストと setup / teardown を確認
uv run pytest -n 4 --dist loadfile --durations=30  # テスト全体を4プロセスで実行
uv run python -m pytest -p scripts.pytest_ci_shard --ci-shard 1/3 -n 4 --dist loadfile  # CI の第1シャード。残りは 2/3 と 3/3
uv run pytest --test-db-setup=migrate -n 4 --dist loadfile --durations=30  # 従来の DB 準備と比較
uv run pytest -m digest_heavy -n 2 --dist loadfile  # 通常は除外するダイジェストテスト
uv run pytest --cov=vcenter_event_assistant --cov-report=term-missing:skip-covered -q  # カバレッジ確認
```

CI の `python-tests` は3ジョブに分かれ、各ジョブで `pytest-xdist` の4プロセスを使う。実測時間を使い、通常のテストはファイルごと、`test_route_policy.py` はケースごとにジョブへ割り当てる。ジョブ内では `loadfile` で同じファイルの担当分を同じプロセスで実行する。Ruff・Mypy・Plugin API 検証は `python-checks` で並列に実行する。ローカルの `uv run pytest` は逐次実行で、`digest_heavy` の既定除外とテストごとの DB 分離は共通。 [CI を3分以内にする計画](../plans/2026-11-29-ci-under-three-minutes.md)

**テスト用 DB の準備:** 既定の `--test-db-setup=template` は worker ごとに一度、pytest の一時ディレクトリに全マイグレーションを適用した空 DB を作成する。接続を閉じたテンプレートを読み取り専用で開き、各テストの新しいインメモリ DB へ SQLite backup API で複製する。テンプレートを実行間で使い回さず、テストのデータやスキーマ変更を次のテストへ持ち越さない。設定の bind／解除、外部キー有効化、エンジンの dispose は従来どおりで、本体の `init_db()` は変更・モックしていない。

`--test-db-setup=migrate` は従来の各テストでマイグレーションする方式に切り替える。`real_db_init` マーカーはこのオプションより優先して実際の `init_db()` を実行し、起動時マイグレーション・DB 移行・複合インデックスの検証モジュールに付与している。fixture の DB がインメモリ SQLite 以外の場合も実際の初期化を使う。

DB 準備の短縮効果は、同一コミットでワーカー数を揃え、`--test-db-setup=template` と `--test-db-setup=migrate` を各3回比較する。pytest・`python` ジョブ・CI 全体の中央値、テストの対象と成功・スキップ件数を記録し、複製方式の3回すべての成功と実測での短縮を確認する。

**DB 準備の比較結果（2026-10-03、日本時間）:** 同一コミット `6e236c0b72200a7519295005aafbb3cef9b429e3` の比較専用ブランチで、`ubuntu-latest`・2プロセス実行を各3回計測した。全6回の Python テストが対象972件・成功970件・スキップ2件で一致し、追加したDB複製の回帰テスト3件も含む。中央値は pytest **106.13秒 → 51.39秒**、`python` ジョブ **143秒 → 85秒**、CI 全体 **177秒 → 89秒（49.7%短縮）**。複製方式のCIは3回すべて成功し、追加25%短縮の目標を達成した。通常は除外するダイジェストテストも、ローカルで両方式とも52件成功した。

- 従来方式の実行ログ: [1回目](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/37070909664)、[2回目](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/37070910356)、[3回目](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/37070909749)。
- 複製方式の実行ログ: [1回目](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/37070909867)、[2回目](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/37070909932)、[3回目](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/37070910480)。

従来方式の2回目は `frontend-unit` の `LogsPanel.test.tsx` で、ページング後の offset が期待値 `0` に対して `40` となり失敗した。Python ジョブは成功し、全体の終了時刻もPythonジョブで決まっている。失敗した実行も計測に含め、修正や再試行はしていない。CI 全体の時間はrunner待ち時間を含む作成から完了までで、実行時間にもばらつきがあるため、短縮率はこの各3回の観測結果として扱う。

CI の短縮効果を比較するときは、アプリ・テスト・依存関係が同じコードと同等の GitHub runner を使い、pytest コマンドだけを逐次／並列で切り替えて各3回実行する。pytest の実行時間、`python` ジョブの開始から終了まで、CI 全体の作成から完了までの時間の中央値を比較する。実行対象と成功・スキップ・除外件数が一致し、並列の3回すべてが成功することを確認する。CI 全体の25%以上の短縮を目標とし、失敗を隠す再試行は追加しない。

**比較結果（2026-10-03、日本時間）:** 同一コミット `5e73f6c8c77391241e48ae6172aa056d8a4cb0c1` の比較専用ブランチで、`ubuntu-latest`・Python 3.12.3 を使い、push 時の全3ジョブを各3回実行した。すべて成功し、pytest の対象969件・成功967件・スキップ2件は一致した（`digest_heavy` 52件を除外。xdist の集約表示には除外件数が出ない）。中央値は pytest **176.71秒 → 139.14秒**、`python` ジョブ **206秒 → 178秒**、CI 全体 **209秒 → 181秒（13.4%短縮）**。目標25%には未達。逐次の pytest は162.33〜239.15秒、並列は137.81〜140.44秒で、実行時間のばらつきもあるため、3回の比較結果として扱う。

- 逐次の実行ログ: [1回目](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/37069113106)、[2回目](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/37069113226)、[3回目](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/37069113743)。
- 並列の実行ログ: [1回目](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/37069111976)、[2回目](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/37069112364)、[3回目](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/37069112501)。

初回の並列比較では `test_run_ingest_all_passes_settings_to_ingest_functions` がレジストリの初期化状態に依存し、3回中2回で失敗した。このテストが検証するレジストリ未初期化時の経路を明示的にモックして、実行順序への依存を解消したうえで上記6回を計測した。実処理や DB fixture は変更していない。

**バックエンド単体カバレッジ baseline（2026-07 時点）:** lines **~78%**（閾値ゲートなし）。CI ジョブ `python` は通常の単体テストを実行し、カバレッジ計測・レポート保存は行わない。必要時にローカルで上記のカバレッジ確認コマンドを実行する。

フロントエンド単体テスト（Vitest）:

```bash
cd frontend
npm run test              # 単体テスト
npm run test:coverage     # カバレッジ付き（HTML: frontend/coverage/index.html）
```

**フロント単体カバレッジ baseline（2026-07 時点）:** lines **~79%**（閾値ゲートなし）。CI ジョブ `frontend-unit` は通常の単体テストを実行し、カバレッジ計測・レポート保存は行わない。必要時にローカルで `npm run test:coverage` を実行する。

### PR 前のローカルチェック

CI（[`.github/workflows/ci.yml`](../../.github/workflows/ci.yml)）と同じ失敗を PR 上で踏まないため、**push / PR 作成前**に次を実行する。

| 変更内容 | 最低限 | CI と揃える（推奨） |
|----------|--------|---------------------|
| `tests/` を触った | `uv run ruff check tests/` | `uv run ruff check src tests` + `uv run mypy` |
| `src/` のみ | `uv run ruff check src` + `uv run mypy` | `uv run ruff check src tests` + `uv run mypy` |
| `frontend/` を触った | `cd frontend && npm run test` | `cd frontend && npm run test` |
| 広く変更 | — | `uv run ruff check src tests` + `uv run mypy` |

あわせて関連 pytest を実行する（例: `uv run pytest tests/test_alert_eval_events.py -q`）。

**CI のチェックを手元で実行:** `uv run python scripts/ci_local.py --list` で `ci.yml` から読んだコマンドと除外手順を確認できる。引数なしでは Python の Ruff・Mypy・全テスト、フロントの lint・ユニットテスト、e2e、PostgreSQL テストを順に流し、各手順と全体の結果を表示する。依存関係と Playwright の準備は済ませておく。CI の差分判定、セットアップ、配布用 wheel、Docker Compose によるプラグイン分離の検証は省く。PostgreSQL を選んだ場合は下記と同じ Docker コンテナを使う。未分類の手順があれば警告を出し、終了コード 1 を返す。同じマシンで別の `ci_local.py` か `ci_postgres_local.py` が動いているときは、作業ツリーや `TMPDIR` が違っても、その PID を表示して終了コード 3 で止まる（E2E と PostgreSQL のポートとコンテナを取り合うため。ロックは `~/.cache/vcenter-event-assistant/ci-local.lock`）。`--list` は止まらない。`fcntl` の無い Windows では排他を取らない。強制終了したときは、ロックは外れるが、孫のプロセス（E2E のサーバーなど）が残ってポートを持ち続けることがある。

```bash
uv run python scripts/ci_local.py --only python-checks,frontend-unit
uv run python scripts/ci_local.py --skip e2e,auth-postgres,data-postgres
```

127.0.0.1 で待ち受けできない環境で直接 `pytest` を実行すると、`needs_loopback` を付けた統合テストを理由付きでスキップする。CI と `ci_local.py` は `VEA_REQUIRE_LOOPBACK=1` を渡すので、その環境では失敗する。手元でスキップを許す場合は `ci_local.py --allow-loopback-skip` を使う。

Docker に接続できない環境（サンドボックスなど）では、`--allow-docker-skip` を付けると、PostgreSQL の手順を失敗にせず「スキップ（Docker に接続できません）」と書き、終了コードはほかの手順で決める（手順がすべてスキップなら 1）。付けないときは、従来どおり失敗にする。PostgreSQL の失敗に本当の失敗が紛れないようにするための設定で、Docker が使える手元と CI では付けない。

**PostgreSQL のテスト:** CI の `auth-postgres`・`data-postgres` ジョブの手順は、`uv run python scripts/ci_postgres_local.py` で手元でも同じように流せる（Docker が要る）。スクリプトは `ci.yml` から手順を読むので、テストのファイルや `-k` の条件を写さなくてよい。コンテナ `vea-pg-test`（ポート 55432）が無ければ CI と同じイメージで立て、流し終えたあとも残す。`--list` で流す手順を表示し、`--stop` で流し終えたあとコンテナを止める。

- **1 つのファイルだけ流す:** コンテナを残したまま、`VEA_TEST_POSTGRES_URL=postgresql+asyncpg://vea_ci:vea_ci@127.0.0.1:55432/vea_ci uv run pytest -q -k postgres <ファイル>` で流す。PostgreSQL のテストは直列で数十秒〜数分かかるので、Bash のタイムアウト（既定 2 分）を超えそうなら裏で流す。
- **並列で流す:** 複数のファイルなら `-n 4 --dist loadfile` を付ける。作業プロセスごとに、元の DB の名前に `_gw0` などを付けた DB を作り直し、そのプロセスの `VEA_TEST_POSTGRES_URL` を差し替える（`tests/postgres_worker_db.py`）。`public` スキーマを作り直すテストも自分の DB だけを消すので、足しても並列で安全である。DB が違えば勧告ロックも分かれる。`pg_stat_activity`・`pg_locks` のようにサーバー全体が見える表を読むテストは、`current_database()` で絞る。同じコンテナで並列の実行を 2 つ同時に流すと、同じ名前の DB を作り直して消し合うので避ける。流した後は、手元のコンテナ `vea-pg-test` に `vea_ci_gw0`〜`vea_ci_gw3` が残り、次の並列の実行で作り直される。`VEA_TEST_AUTH_POSTGRES_URL` は差し替えないので、`tests/test_auth_postgres.py` は直列で流す。
- **CI での分け方:** `data-postgres` は 3 つのジョブに分かれる。テストのファイルの一覧は `ci.yml` に 1 つだけで、`python-tests` と同じ `scripts/pytest_ci_shard.py` が、時間の表 `scripts/pytest_ci_shard_postgres_timings.json` で振り分ける。全体の約 2 割を占める `test_baseline_unusual_alerts.py` は、表にテストごとの時間を持たせて、テストごとに分ける。手元の `ci_postgres_local.py`・`ci_local.py` は、分けずに全部流す。
  - 新しいファイルは表に無くてもどれかのジョブに入るので、足すたびに表を直さなくてよい。ジョブの時間が大きくずれたら作り直す。`ci_postgres_local.py --list` に出る `data-postgres` のコマンドを、`uv run --no-sync python -m pytest` の後に `-p scripts.pytest_ci_shard --ci-shard-timings scripts/pytest_ci_shard_postgres_timings.json --ci-write-timings scripts/pytest_ci_shard_postgres_timings.json` を足し、上の「1 つのファイルだけ流す」と同じ `VEA_TEST_POSTGRES_URL` を付けて流すと、成功したときに書き換わる。URL を付け忘れるなどして、skip が成功より多いときは、表を書き換えずに終了コード 4 で止まる。
- **新しく足すとき:** テストの名前（パラメータの id を含む）に `postgres` を入れ、ファイルを `ci.yml` のどちらかのジョブに載せる。`-k` は `postgres` だけで選び、語を足して絞らない。`tests/test_ci_postgres_local.py` が、`VEA_TEST_POSTGRES_URL` か `incident_db` を使うファイルの載せ忘れと、`-k` の絞り込みを見つける。

**CI の `e2e` の分け方と準備:** `e2e` は 2 つのジョブに分かれ、Playwright の `--shard` でテストごとに振り分ける。数は `ci.yml` の `matrix.shard` の並びだけで決まる。ログインの `setup` は両方で流れるので、件数の合計は分けないときより 1 件多い。DB はジョブごとに空から始まるので、ほかの spec が作ったデータを当てにしない。手元の `ci_local.py` は分けずに全部流す。片方だけ再現するときは、`frontend` で `CI=true npm run e2e -- --shard=1/2` と流す。

- **ブラウザのキャッシュ:** `~/.cache/ms-playwright` を、ランナーの OS の版と `frontend/package-lock.json` の `@playwright/test` の版をキーにして持つ。取得のコマンドは当たっても流す。そろっていれば取得せずに終わり、足りないブラウザがあれば取り直す。フォントなどの OS の依存はキャッシュに入らないので、毎回入れる。ランナーの版を上げるときは、キーの版も合わせる。
- **apt の待ちの上限:** 無通信の時間切れを 20 秒、再試行を 3 回にする。1 つのパッケージの待ちは、配布元 1 つにつき最悪で約 167 秒（20 秒 × 2 接続 × 4 回 + 再試行の間隔 7 秒）。少しずつ届く遅い取得はこの時間切れに掛からないので、OS の依存を入れる手順を `timeout-minutes: 10` で打ち切る。打ち切られたら、そのジョブだけを流し直す。
- **ジョブの上限:** ほかの手順が止まったときに既定の 360 分まで待たないように、ジョブ全体を `timeout-minutes: 30` で打ち切る。

**CI を省く変更:** push で増えたコミットが `docs/` 配下と `*.md` だけ（計画書の更新など）なら、CI の `python-tests`・`python-checks`・`frontend-unit`・`e2e` は skipped になる（Issue #262）。判定は `ci.yml` の `changes` ジョブで、PR への追加の push と main への push は push の前の先頭からの差分（同じブランチ・同じ種類の実行で、その先頭の CI が成功しているときだけ。失敗・中断・実行中・照会の失敗なら、PR は main との分岐点からの差分で判定する。成功の後に main が進んでいても省く。push しなくても GitHub は main の前進で PR の CI を走らせ直さないので、それより弱くはならず、マージ後の main への push では全部走る）、PR の作成時は main との分岐点からの差分を見る。改名は削除と追加として扱う（`on.paths` は PR 全体の差分で判定するので、コードを含む PR に後からドキュメントだけを push しても省けないため使わない）。force push などで範囲を決められないとき、差分を取れないときはすべて走らせる。テストやビルドが読む `docs/userguide/`、ヘルプ（`frontend/src/help/tabHelpContent.ts`）が参照するドキュメント（`tabHelpContent.test.ts` が存在と見出しを確かめる。`docs/development/backend.md` など）と `README.md`・`packages/*/README.md`（パッケージのメタデータ）の変更では従来どおり走る。skipped のジョブはブランチ保護の必須チェックでも成功として扱われる。同じ PR に新しい push が来ると、前の実行は取り消される（`ci.yml` の `concurrency`）。取り消された実行は成功に数えないので、コードの実行中に文書だけを push すると、新しい実行がすべてを流す。

**よくある CI 失敗:** テストに `rule_id = rule.id` など**未使用の代入**を残すと Ruff **F841** になる。テストだけ直した PR でも `uv run ruff check tests/` を忘れないこと。

UI ドキュメント用のスクリーンショットの再取得は、**起動済みのインスタンス**（既定 `http://127.0.0.1:8000`）に向けて `uv run scripts/capture_ui_screenshots.py` を実行する（詳細は本ドキュメントの「UI スクリーンショット」セクションを参照）。一方、**Playwright E2E**（`frontend` で `npm run e2e`）は **テスト専用プロセスを新規起動**して実施する（既定は別ポート `9323`）。

### 依存する PR のマージ確認

先行 PR のブランチを一時的なマージ先にして差分を見せる場合は、後続 PR を下書きで作る。

1. 先行 PR の変更が `main` に入ったら、後続 PR のマージ先を `main` に変える。先行 PR の squash や rebase マージで元のコミットが後続 PR の差分に残る場合は、最新の `main` に後続分のコミットだけを載せ直す。差分に後続分だけが含まれることと、最新の CI の結果を確認してからレビュー可能にする。
2. `main` に入れる予定の PR は、マージを案内する直前に GitHub 上の `baseRefName` が `main` であることを確かめる。以下の `pr_number` には案内する PR の番号を設定する。

   ```bash
   gh pr view "$pr_number" --json number,baseRefName,isDraft,mergeStateStatus
   ```

3. マージ後は GitHub が返すマージコミットを取得し、`origin/main` の履歴に入ったことを確かめる。次のコマンドが終了コード 0 なら反映済み。

   ```bash
   git fetch origin main &&
     merge_sha=$(gh pr view "$pr_number" --json state,mergeCommit \
       --jq 'select(.state == "MERGED") | .mergeCommit.oid // empty') &&
     test -n "$merge_sha" &&
     git merge-base --is-ancestor "$merge_sha" origin/main
   ```

PR #408 は先行 PR の作業ブランチにマージされたため、`main` への取り込みに PR #409 が必要だった。[PR #408](https://github.com/t-m0riyama/vcenter-event-assistant/pull/408) · [PR #409](https://github.com/t-m0riyama/vcenter-event-assistant/pull/409)

### 組み込みコレクタを実機で 1 回試す

リポジトリルートから、アプリが使う DB と登録済み vCenter を指定して実行する。第 1 引数は組み込みコレクタの ID、第 2 引数は登録済みの vCenter 名。`--config キー=値` は繰り返し指定でき、値は文字列のまま渡す。

```bash
uv run python scripts/probe_collector.py builtin.vcenter.host_quickstats lab-vcenter --json
```

メトリクスのサンプルまたはイベントを 1 回取得し、総件数、メトリクスキーまたはイベント種別ごとの件数、先頭 5 件の概要、読み残しがないかを表す `complete`、接続と切断を含む所要時間を表示する。本番と同じ収集・検証を呼び、バッチが拒否された場合は理由を表示して終了する。DB は読み取り専用で開く。結果や収集カーソルは保存せず、イベント本文や認証情報も出力しない。

### VM とホストの状態のパスを実機で確かめる

[Issue #564 の計画書](../plans/2026-12-08-entity-state.md) の 9 章の道具。表と保存を作る前に、状態のパス（電源、Tools、ハートビート、スナップショット、ホストの起動時刻・メンテナンスモード・接続の状態）が実機でどう返るかを確かめる。アプリの `.env` と DB があるチェックアウトをカレントディレクトリにして、登録済みの vCenter の名前を渡す。`<worktree>` はスクリプトを含む作業ツリーのパス。

```bash
uv run --project <worktree> python <worktree>/scripts/probe_entity_state.py '<vCenter 名>'
uv run --project <worktree> python <worktree>/scripts/probe_entity_state.py '<vCenter 名>' --reads 4 --interval-seconds 60
uv run --project <worktree> python <worktree>/scripts/probe_entity_state.py '<vCenter 名>' --once
```

既定では 300 秒おきに 3 回読むので、終わるまで約 10 分かかる。待ちの間は 60 秒ごとに `CurrentTime` を呼んでセッションを保つ。Ctrl-C で止めると終了コード 130 で終わる。

- パスを 1 つずつ読み、受け付けられたか（拒まれたら例外の型）と、propSet・missingSet・どちらにも無い・None・空の配列の件数を表示する（行の頭は `path`）。拒まれたとみなすのは `InvalidProperty` と `InvalidType` だけで、ほかの例外（タイムアウトやセッションの切れなど）では型の名前だけを出して終了コード 1 で止まる。全体の読み取りは、受け付けられたパスだけで行い、拒まれたパスは集計の行に `not_read` と出す。`path` の行はテンプレートを含み、全体の読み取りの行（`read1` など）はテンプレートを除く（件数は `templates=` に出す）。
- 全体を `--reads` 回（既定 3、最小 2）、`--interval-seconds`（既定 300 秒。0 なら待たない）おきに読む。回ごとに時間、種類ごとの件数と大きさ、パスごとの返り方、接続と電源の状態ごとのハートビート・Tools・`guest.guestState` の値の件数、`toolsVersionStatus2` の分布、`guest.guestState` と並べた `guest.toolsRunningStatus` の返り方、スナップショットの返り方と件数、ホストの状態の件数を表示する（行の頭は `read1`・`read2`…）。スナップショットの `returned=zero_nodes` は、SnapshotInfo はあるが節が 0 の場合で、パスの行の `empty_array`（空の配列）とは別である。
- `bytes=` は SOAP の通信量ではなく、読んだ値を JSON にした大きさの目安である。`seconds=` には、道具だけが読む `guest.guestState` の分も入る。
- 読む権限が無い対象は、vCenter が結果に入れないため黙って抜ける。`objects=` の件数を、vCenter の画面で見える数と比べて確かめる。
- 隣どうしの読み取りの差として（行の頭は `read1->read2` など）、電源が変わった VM と変わらなかった VM に分けたハートビート・Tools の動作・Tools の版の変化の件数と値の移り、スナップショットの数の変化、`bootTime` の変化を表示する。`bootTime` は、値どうしの変化（`host.boot.value`、差の秒数つき）と、返り方の変化（`host.boot.returned`、値と None の入れ替わりなど）を分ける。
- 3 回以上読んだときは、変わった後に次の回で元の値に戻った（A→B→A）件数を、キーごと・電源の変化の有無ごとに表示する（行の頭は `reverted`）。`bootTime` の差の秒数は、すべての隣どうしから集めたもの（`adjacent`）と、最初と最後の差（`first_last`）を表示する。`--once` は 1 回だけ読み、差を比べない。
- 値は pyVmomi の列挙にある値だけを表示し、ほかは `other` にまとめる。対象の名前、moid、スナップショットの名前、ホスト名は表示しない。DB は読み取り専用で開き、vCenter にも書き込まない。
- 「スナップショットが無い VM の `snapshot` が 0 件として返るか」を確かめるときは、スナップショットを 1 つ作る前と消した後に `--once` で流し、`snapshot` の返り方の件数を比べる。
- 道具は、本体と共有するパスの一覧（`src/vcenter_event_assistant/collectors/entity_state.py`）に加えて、道具だけで `guest.guestState` を読む。

### データストアの遅延の対応を実機で確かめる

`scripts/probe_perf.py --datastores` を使う（Issue #563）。流し方と出力の読み方は、[バックエンド運用ガイド](../operations/backend-operations.md#データストアの遅延の対応を実機で確認する)にある。実機の形が分かったら、`tests/fixtures/datastore_perf_samples.py` に `origin="real"` の見本を足す。

### VM の性能値の返り方と時間を実機で確かめる

`scripts/probe_perf.py --vms N` を使う（Issue #563）。流し方、台数の増やし方、出力の読み方は、[バックエンド運用ガイド](../operations/backend-operations.md#vm-の性能値を実機で確認する)にある。結果は、1 回の問い合わせの VM の数（`collectors/vm_perf.py` の `VMS_PER_QUERY`）と `read_budget_seconds` の既定を決める材料にする。

### 再接続のイベントと、失敗したタスクの名前を実機で確かめる

[Issue #575 の計画書](../plans/2027-01-02-event-pattern-extension.md) の 3.1 の道具。組み込みの「切断の後に再接続がない」と、移行の失敗のタスクのパターンの前提を、vCenter に残っている過去のイベントとタスクから確かめる。アプリの `.env` と DB があるチェックアウトをカレントディレクトリにして、登録済みの vCenter の名前を渡す。

```bash
uv run --project <worktree> python <worktree>/scripts/probe_pattern_events.py '<vCenter 名>' --reconnect --days 30
uv run --project <worktree> python <worktree>/scripts/probe_pattern_events.py '<vCenter 名>' --task-failures --days 30
```

`--days` は 1〜365（既定 30）。過去に切断や移行の失敗があった期間を選ぶ。vCenter にも DB にも書き込まない。名前・moid・本文・利用者の名前は出さない。知らない種別と操作の名前は `shape:xxx.xxxx-xx` のような形だけにする。表示するのは、既知の接頭辞（`vim.event.`・`esx.` など、操作は `VirtualMachine.`・`Drm.` など）の後が英字だけの名前と、pyVmomi の定義にあるメソッドの名前である。接頭辞の後が英字だけの固有の名前は、そのまま出る。**出力を外に出す前に、操作の名前の行（`[8-4]`・`[2.7]`）と、種別の並び（`[8-2] episode` の `types=`）を人が見る。** 接続で止まったら Ctrl-C で止める（最初の接続と、その直後の 2 つの要求は、道具の時間の上限の外にある）。

最後の `verdict=` の読み方は次のとおり。**0 件の項目は「確かめられた」にならない。** 読み残し（`complete=no`）があるときは「該当なし」とも言わない。「該当なし」は、vCenter の保持期間で消えた後かもしれない。

| 項目 | 確かめられた | 違った | 判断できない |
|---|---|---|---|
| `8-1` 自動の復旧で `HostConnectedEvent` が出る（`HostConnectionLostEvent` を含む回） | 30 分以内で、利用者の名前の無い再接続（`counted`）が 1 件以上あり、下の「妨げ」が 1 つも無い | `no_event` が 1 件以上 | 切断はあるが `counted` が 0、または「妨げ」がある |
| `8-2a` 手動の切断（`HostDisconnectedEvent` のうち、理由が `userRequest` のもの）の後 | 30 分以内の再接続（利用者の名前は問わない）が 1 件以上あり、「妨げ」が無い | `no_event` が 1 件以上 | `8-1` と同じ |
| `8-2b` ホストの停止のイベント（`HostShutdownEvent`）の後 | `8-2a` と同じ | `no_event` が 1 件以上 | `8-1` と同じ |
| `8-2c` vCenter の再起動の後 | 出ない | 出ない | 再接続が 1 件以上ある。`connected_without_start`（切断の無い再接続）と `max_hosts_in_60s`（60 秒の間に再接続したホストの最大の数）を、再起動した時刻と照らして人が決める |
| `8-3` `HostRemovedEvent` にホストの moid が入る | 全部に入る | 入らないものがある | 読み残し |
| `8-4a`・`8-4b` 候補の操作の名前がある | 失敗が 1 件以上 | 出ない | 読み残しがあって 0 件 |
| `8-4c` 移行の失敗は候補の 2 つだけ | 利用者以外（`system`・`schedule`・`alarm`）が始めた候補の失敗（`by_other`）が 1 件以上あり、右の 2 列に当たらない | 候補に無い移行の名前（`Drm.ExecuteVMotionLRO` など）の失敗がある（`others`） | 候補の失敗が手動（`by_user`）か理由の不明なものだけ、表示できない名前の失敗（`hidden_names`）か、移行かどうか名前で分からない失敗（`unclassified`。`Drm.`・`StorageResourceManager.` と、推奨の適用）がある、または読み残し |
| `1.4` 移行のタスクの `entity` に VM の moid が入る | 全部に入る | 入らないものがある | 読み残し、移行かどうか分からないタスクがある（`unsure`） |
| `8-5` `locked` にアプリが読める対象が入る | 1 件以上ある | 読んだタスクの全部で無い | 読み残しがあって、まだ無い |

- **判定の行に出す数（`8-1`・`8-2a`・`8-2b`）:** 再接続の無いまま続く切断を 1 回（`episodes`）とし、秒数は最初の切断から測る。「違った」の根拠（`no_event`）が無く、「妨げ」が 1 件でもあれば「判断できない」にする。正常な回が別にあっても、「確かめられた」とも「該当なし」とも言わない。

  | 数 | 意味 | 妨げ |
  |---|---|---|
  | `reconnected`・`counted` | 再接続で終わった回。そのうち「確かめられた」の根拠に数える回 | — |
  | `over_30min` | 再接続が 30 分より後の回。間で復旧していて、別の理由の再接続（vCenter の再起動など）と組になったのかもしれないので、`counted` に入れない | いいえ。**「確かめられた」でも 0 でなければ、再接続が出なかった回が混ざっているかもしれない**（`[8-1] reconnect_seconds` と `[8-2] episode` の行を人が見る） |
  | `by_user` | 再接続のイベントに利用者の名前がある回。`8-1` では `counted` に入れない | いいえ |
  | `no_event` | 切れてから 30 分以上たち、今は接続中なのに、再接続のイベントが無い回 | 「違った」の根拠 |
  | `still_down`・`waiting` | 今も切断中の回と、切れてから 30 分未満の回 | いいえ |
  | `removed` | `HostRemovedEvent` で終わった回。削除の前に復旧していたかもしれない | はい |
  | `detached`（`8-1` だけ） | `HostDisconnectedEvent` が混ざる回。その前に復旧していたかもしれない。`episodes` のほかの数には入れない | はい |
  | `repeated_starts` | 間に再接続が無いまま続けて出た切断の数。切れたままのホストを切り離した分（`HostConnectionLostEvent` の次の `HostDisconnectedEvent`）は除く | はい |
  | `without_moid` | ホストの moid が無い切断のイベント（2 種別の合計）。どの回のものか分からない | はい |
  | `unlinked_shutdowns`（`8-2b` だけ） | 30 分以内の切断と結び付かない停止のイベント | はい |
  | `unknown`・`complete=no` | ホストの今の状態か、再接続のホストが分からない回と、読み残し | はい |
- **自動か手動か:** イベントの利用者の名前の有無（`user=`）と、手動の切断の有無だけで分ける。vCenter が自動の復旧にも利用者の名前を入れるなら、いつも「判断できない」になる。`HostDisconnectedEvent` は、ライセンスやエージェントの更新でも出るので、理由ごとの件数を `[8-2] disconnected` に出す。`[8-2] episode` の行の `minutes_ago` を、自分の操作の時刻と照らして決める。
- **何が出るか:** `[8-2] episode` の行は、20 回まで（再接続が見つからない `no_event` の回を先に、残りは新しい順）について、切断の 10 分前から再接続の 5 分後まで（再接続が無ければ切断の 65 分後まで）の全種別を、`種別*件数@最初に出た秒` で並べる。再接続が別の種別で出ていれば、ここに見える。種別は 15 個までで、超えた数は `more_types` に出る。1 回につき古い側から 500 件で切れるので、`truncated=yes` なら再接続の前後まで読めていないことがある。
- **vCenter の再起動:** `connected_without_start` には、読む期間の前に切れたホストの再接続も混ざる。
- **タスク:** `reason` は始めたもの（`user`・`system`・`schedule`・`alarm`・`other`）で、手動と DRS を分ける手掛かりになる。`[8-5]` の `scope=migration` は移行だけの数。`[2.7]` は、同じ VM の 60 分（ちょうどを含む）の中の失敗の最大の回数で、`candidates` は候補の 2 つの合計である。成功したタスクは読まない。拡張機能のタスクの失敗が 1 件でもあると、`8-4c` は「判断できない」になる。そのときは `[8-4]` の行を人が読んで決める。Storage vMotion かどうかは操作の名前だけでは分からないので、`8-4c` の判定には含めず、試した操作と照らして人が決める。
- **0 件のとき:** 始まりのイベント（切断）が 0 件なら、判定の前に注意の行（`[8-1] note`）を出す。**この「該当なし」を、切断が無かった証拠にしない。** イベントの種別の絞り込み（`eventTypeId`）が、型のあるイベントをどの名前で照合するかは、実機で未確認である（vcsim は接頭辞の無い名前だけで照合する。道具は両方の名前を渡す）。切断があったはずの環境で 0 件なら、絞り込みが効いていないことを疑い、vCenter の画面のイベントと照らす。
- **上限:** 1 回の読み取りは 10,000 件と 120 秒、切断の前後は 1 回につき 500 件と 10 秒、合わせて 60 秒まで。切れると `stopped_by` に `row_limit`・`TimeoutError` など（切断の前後では `truncated=yes` か `time_limit`）が出る。古い順に読むので、読み残すのは新しい側である。`--days` を減らしてもう一度流す。
- **終了コード:** 判定の結果によらず、読み切れば 0。イベントかタスクの読み残し、ホストの状態の読み取りの失敗、ログインの切れ、履歴のコレクタの片付けやログアウトの失敗では 1。切断の前後の読み取りの失敗だけなら 0 のまま。Ctrl-C では 130。

### AD / LDAP の手動確認

AD / LDAP でのログインは、自動テストでは ldap3 の MOCK とスタブで確かめている。AD の入れ子グループの照合、実サーバが返す DN の表記、自己署名の証明書での TLS などは MOCK では再現できないので、ldap3 を更新したときや `auth/directory/`・ディレクトリ管理画面を変えたときは、実際のサーバでも確かめる。

[`tests/manual/directory-lab/`](../../tests/manual/directory-lab/README.md) に、Samba AD DC と OpenLDAP を Docker Compose で立て、検証用のユーザーとグループを投入する環境と、検証用の設定でアプリを起動するスクリプトを置いている（pytest や CI では動かさない）。使い方・投入されるユーザーとグループ・アプリに登録する設定の例は、その README を参照する。

---

## 期間コンテキスト付きチャット

- `POST /api/chat` … 本文 JSON で `from` / `to`（UTC）、`messages`（`role`: `user` | `assistant`、`content`）。**最後の要素は `user`**。任意で `vcenter_id`（単一 vCenter に絞る）、`top_notable_min_score`（既定 1）。**期間メトリクス（いずれも既定 `false`、追加 DB クエリあり）:** `include_period_metrics_cpu`、`include_period_metrics_memory`、`include_period_metrics_disk_io`、`include_period_metrics_network_io`。オンにしたカテゴリだけ `MetricSample` を期間・`vcenter_id` で読み、時間バケット平均で `period_metrics` として LLM コンテキストにマージする（チャット用の `digest_context` からはホスト別 CPU/メモリのピーク一覧は含めない）。**メトリクストグルが 1 つでもオン**のときは、同じバケット幅で `events` を集計した `event_time_buckets`（件数 0 のバケットは省略）もマージする。バッチダイジェストには含めない。イベント集約は `build_digest_context` と同じ（期間は DB 上 **UTC の `[from, to)`**）。会話履歴はクライアントが送るだけでサーバーは保持しない。フロントのチャットパネルは **`sessionStorage`**（キー `vea.chat_panel.v2`、同じログインセッションだけで復元）に会話・集計期間・vCenter・期間メトリクス ON/OFF・下書きを保存しリロード後に復元する（会話メッセージは表示・保存とも既定で最大 200 件、超過分は先頭から欠落）。**同一ブラウザ内の表示**でもこの上限を適用する。`POST /api/chat` の `messages` はフロントで直近 **20 件**に収めて送り、サーバー側 LLM 入力のトリム（`_MAX_CHAT_MESSAGES`）と帯域を揃える。応答は `assistant_content` と `error`（LLM 失敗時は前者が空で後者に短文）。**`llm_context`**（省略可）に、LLM 直前の目安として `json_truncated`（JSON をトークン上限で切り詰めたか）、`estimated_input_tokens` / `max_input_tokens`、`message_turns` が入る。サーバーログにも `json_truncated` 等が出る。
- 上記の **会話の最大保持件数**（`vea.chat_panel.v2` のメッセージ配列のトリム）は、設定の「一般」で **0〜1000**（既定 200）にでき、値は **`vea.chat_max_stored_messages.v1`** に保存する（0 は常に空表示・空保存）。

環境変数は **ダイジェスト用 `LLM_DIGEST_*`** と、任意の **チャット上書き `LLM_CHAT_*`**（`.env.example` の LLM 節を参照）。実効チャット API キー（`LLM_CHAT_API_KEY` が非空ならそれ、否则 `LLM_DIGEST_API_KEY`）が空のときは **503**。

## LLM 実装（バックエンド）

ダイジェスト要約（`augment_digest_with_llm`）、期間チャット（`run_period_chat`）、インシデントの LLM の要約（`services/incident_llm_generate.py`。設定はチャットと同じ）は、実効プロバイダが `openai_compatible` または `gemini` のとき **LangChain** の `ChatOpenAI` または `ChatGoogleGenerativeAI` を [`llm_factory`](../../src/vcenter_event_assistant/services/llm/llm_factory.py)（`purpose`: `digest` / `chat`）で組み立て、応答本文は `astream` でチャンク連結する。依存は `langchain-core`・`langchain-openai`・`langchain-google-genai`・`langsmith`（トレース用クライアント）。

**GitHub Copilot CLI（チャットとインシデントの LLM の要約）:** `LLM_CHAT_PROVIDER=copilot_cli` のとき、この 2 つは LangChain を経由せず [`copilot_cli_llm`](../../src/vcenter_event_assistant/services/llm/copilot_cli_llm.py) が **github-copilot-sdk** 経由で Copilot CLI と通信する。`LLM_DIGEST_PROVIDER` に `copilot_cli` は指定できない（ダイジェストは従来どおり `openai_compatible` / `gemini`）。認証は次のいずれか:（1）`LLM_CHAT_API_KEY` に GitHub トークンを渡し SDK の `SubprocessConfig.github_token` に載せる、（2）`LLM_COPILOT_CLI_SESSION_AUTH=true` のとき **PAT を SDK に渡さず**、マシン上の `gh auth login` / Copilot CLI のログインセッションのみを使う（一部モデル・エンドポイントは PAT を拒否するため（2）が必要になることがある）。同一マシンに Copilot CLI のインストールと認証が必要であり、本番コンテナでは運用が難しい場合がある。サーバ API 経由ではツール権限を付与しない（SDK の権限ハンドラで拒否）。この経路では **LangSmith の `RunnableConfig` は渡さない**（OpenAI/Gemini チャットとトレース挙動が一致しない場合がある）。`.env.example` の Copilot 節を参照する。

**LangSmith:** [`llm_tracing.build_llm_runnable_config`](../../src/vcenter_event_assistant/services/llm/llm_tracing.py) が `RunnableConfig`（`tags` / `metadata`、任意で `LangChainTracer`）を組み立て、チャット API とバッチ `run_digest_once` から `run_period_chat` / `augment_digest_with_llm` に渡す。インシデントの LLM の要約も、同じ関数で `run_kind=incident_summary` の設定を作る。`LANGSMITH_TRACING_ENABLED=false` でも、プロセスの環境変数に `LANGSMITH_TRACING=true` などがあると、LangChain が直接トレースする（[運用ガイドの 4.4](../operations/backend-operations.md#langsmith)）。環境変数は `LANGSMITH_TRACING_ENABLED`（既定 `false`）・`LANGSMITH_API_KEY` 等（`.env.example` 参照）。トレースをオンにするとホスト名・イベント本文を含むプロンプトが LangSmith に送られる可能性があるため、本番では運用判断すること。設計は [`docs/superpowers/specs/2026-04-04-langsmith-tracing-design.md`](../superpowers/specs/2026-04-04-langsmith-tracing-design.md)。

**LLM 入力の匿名化:** 環境変数 `LLM_ANONYMIZATION_ENABLED`（[`Settings`](../../src/vcenter_event_assistant/settings.py) の `llm_anonymization_enabled`、既定 `true`）がオンのとき、[`llm_anonymization`](../../src/vcenter_event_assistant/services/llm/llm_anonymization.py) がチャット・ダイジェストの LLM 呼び出し直前にホスト名・IP・エンティティ名などをトークン化する。チャットの応答本文とダイジェストの LLM 要約はサーバ側で逆変換してから返す／テンプレに連結するため、API 応答と保存 Markdown に実名が載る挙動は従来どおりである。外部 LLM プロバイダへ送るペイロードだけがマスクされる。検証で実名をそのまま送りたい場合は `false` にする。インシデントの LLM の要約は、送る欄を許可リスト（[`incident_llm_material`](../../src/vcenter_event_assistant/services/llm/incident_llm_material.py)）で選んでトークン化し、`false` のときは送らずに断る（409）。

## バッチダイジェスト API（実験的）

- `GET /api/digests` … 保存済みダイジェスト一覧（`limit` / `offset`）
- `GET /api/digests/{id}` … 1 件取得
- `POST /api/digests/run` … 手動生成。JSON 省略時は **`kind` と `DIGEST_DISPLAY_TIMEZONE` に基づく直前期間**（日次=直前暦日、週次=直前週、月次=直前月）を対象。`from_time` / `to_time` を両方指定すると任意期間（タイムゾーンの無い値は UTC とみなす。UTC に直すと日時の範囲を外れる値は 422）

環境変数は `.env.example` の「Batch digest」と LLM 節を参照。`LLM_DIGEST_API_KEY` 未設定時は集約テンプレートのみで保存され、外部 LLM は呼ばれない。Ollama などローカルの OpenAI 互換 API の例は README の「ダイジェスト用 LLM」と `.env.example` を参照する。

**定期実行:** `DIGEST_DAILY_*` / `DIGEST_WEEKLY_*` / `DIGEST_MONTHLY_*` で種別ごとに有効化と cron（5 フィールド）を指定。`DIGEST_SCHEDULER_ENABLED` / `DIGEST_CRON` は日次向けレガシー名（非推奨）。週次の集計ウィンドウは **`DIGEST_DISPLAY_TIMEZONE` 上で日曜 0:00 始まりの直前に完了した暦週**（7 日）、月次は **その TZ の直前暦月**。手動 `POST /api/digests/run` は任意 `from`/`to` と `kind`、または期間省略で上記と同じ既定窓。

ダイジェスト本文は **Jinja2**（`DIGEST_TEMPLATE_*` / 同梱 `digest.md.j2`）。**任意の** `DIGEST_TEMPLATE_WEEKLY_PATH` / `DIGEST_TEMPLATE_MONTHLY_PATH` は、対応する `kind`（`weekly` / `monthly`）の実行時だけ最優先で読み、未設定または空のときは従来どおり `DIGEST_TEMPLATE_PATH` → `DIR`+`FILE` → 同梱へフォールバックする。**解決順**・PATH 指定時のエラー扱い・**次回の API / スケジュール実行から**テンプレ変更が反映されることは `.env.example` のコメントを参照。**集計期間**は DB 上 **UTC の `[from, to)`** で、**暦の切り口**（日／週／月の境界）は **`DIGEST_DISPLAY_TIMEZONE`（IANA）** で解釈する。テンプレ構文エラーやファイル不可のときは `DigestRecord.status=error` で保存され LLM は呼ばれない。

**件数の上限:** 同梱テンプレでは要注意イベントを `ctx.top_notable_event_groups[:20]` のように**テンプレ内でスライス**している（**種別ごとに 1 エントリ**）。`ctx` に載る**グループ数**は `_TOP_NOTABLE_EVENT_GROUPS_LIMIT`（既定 10）、集約前に DB から読む行の上限は `_TOP_NOTABLE_RAW_FETCH_LIMIT`（既定 200）。テンプレだけ行数を増やしても、集約側の定数を上げない限り **表示は増えない**（必要なら `digest_context.py` の定数を変更する）。

## UI スクリーンショット（`docs/images`）

ドキュメント用の画面キャプチャは Playwright で取得し、`docs/images/*.png` に保存します。テスト定義は `frontend/e2e/screenshots.spec.ts` です。

### ドキュメント用キャプチャと Playwright E2E の前提

| 用途 | 前提 |
|------|------|
| **ドキュメント用 PNG**（本節） | 手元で **既に起動している** `http://127.0.0.1:8000`（API とフロントを同一オリジンで配信）を対象にする。`capture_ui_screenshots.py` の既定では Playwright は API を起動しない。 |
| **`frontend/e2e/*.spec.ts` の E2E** | `npm run e2e` では **テスト専用**の uvicorn を **新規起動**する（既定ポートは環境変数 `E2E_PORT`、既定値は **9323**。開発用 8000 と別）。ログインは `e2e/auth.setup.ts` が画面から 1 回だけ行い、Cookie を `e2e/.auth/admin.json` に保存して各 spec で使い回す。起動するサーバーには同じ資格情報を `VEA_BOOTSTRAP_ADMIN_*` で渡す（値は `e2e/credentials.ts`）。**`screenshots.spec.ts` はシード DB 前提のため `npm run e2e` の対象外**（ドキュメント取得は `capture_ui_screenshots.py` / `npm run screenshots*`）。設定は [frontend/playwright.config.ts](../../frontend/playwright.config.ts)。spec は `test` を `e2e/fixtures.ts` から取る（`src/test/e2eFixtures.test.ts` が守る）。負荷で落ちる E2E は、`E2E_CPU_THROTTLE=6 npx playwright test e2e/<spec> --repeat-each 3` のように CPU を遅くして手元で再現できる（spec を書き換えなくてよい。CI では付けない）。`incident-llm-summary.spec.ts` は、モックモード（LLM が設定済みの扱い。機能は既定で有効）で認証を無効にした 2 台目のサーバーを `E2E_PORT` の次の番号（`E2E_LLM_PORT` で変えられる）で起動する（Playwright の `llm-summary` プロジェクト）。`log-host-links.spec.ts` は、IP で集めたログとインベントリのシード（`SCREENSHOT_E2E_SEED=1`）を入れて認証を無効にした 3 台目を、その次の番号（`E2E_LOG_HOSTS_PORT` で変えられる）で起動する（`log-host-links` プロジェクト）。2 台目と 3 台目は使い回さないので、**`E2E_PORT` から続く 3 つのポートを空けておく**（使われていると起動できずに落ちる）。`PLAYWRIGHT_USE_EXISTING_SERVER=1` のときは、`E2E_LLM_PORT` か `E2E_LLM_BASE_URL` を渡したときだけ要約の spec を流し、`log-host-links.spec.ts` は流さない。 |
| **例外** | ドキュメント PNG を 8000 なしで取るときは `--spawn-server` または `npm run screenshots:spawn`（Playwright がメモリ DB＋シードで API を起動。E2E の `webServer` と同系）。 |

### 前提

- リポジトリルートで実行する（`scripts/` の相対パスが正しく解決されること）。
- `frontend` で `npm install` と `npx playwright install`（初回のみ）を済ませる。

### 推奨: `uv run` スクリプト

**既定**は **既に起動しているアプリ**（例: `http://127.0.0.1:8000`）へ接続し、Playwright はサーバーを起動しません。認証が有効なサーバーでは、ログインに使う admin が必要です。`capture_ui_screenshots.py` は接続先の認証状態を確かめ、有効なら環境変数 `E2E_USERNAME` / `E2E_PASSWORD` を使い、無ければユーザー名（`--username` でも指定可）とパスワードを対話で尋ねます。`npx playwright test` を直接使う場合は `E2E_USERNAME` / `E2E_PASSWORD` が必須で、未指定だとログインの準備段階でエラーにして止めます。認証を無効にしたサーバー（`VEA_AUTH_ENABLED=false`）では資格情報は不要で、ログインの E2E（`auth.spec.ts`）はスキップされます。事前に API＋フロント配信を動かしておき、必要なら `npm run build` 後にサーバーを再起動してください。

| コマンド | 内容 |
|---------|------|
| `uv run scripts/capture_ui_screenshots.py` | 既定で `http://127.0.0.1:8000`（`--port` / `--base-url` で変更可）に接続し PNG を更新 |
| `uv run scripts/capture_ui_screenshots.py --build` | 実行前に `frontend` で `npm run build` する |
| `uv run scripts/capture_ui_screenshots.py --port 9000` | 既存サーバーのポートのみ変更 |
| `uv run scripts/capture_ui_screenshots.py --base-url http://127.0.0.1:8000` | 接続先 URL を明示 |
| `uv run scripts/capture_ui_screenshots.py --spawn-server` | Playwright が uvicorn（メモリ DB・`SCREENSHOT_E2E_SEED=1`）を起動。単体テストや CI 向け |
| `uv run scripts/capture_ui_screenshots.py --only timeline-baseline,metrics-baseline.png` | 更新を残す画像名をカンマ区切りで指定（`.png` は省略可）。指定名を取得前に検証し、指定外の PNG は取得前の状態に戻す |

スクリーンショット取得時の接続先は `PLAYWRIGHT_USE_EXISTING_SERVER=1` と `E2E_PORT` または `E2E_BASE_URL` で制御します（上表のドキュメント用キャプチャ向け。E2E 全般の挙動は `frontend/playwright.config.ts` の先頭コメントを参照）。**リポジトリの `docs/images/*.png` を更新するのは `WRITE_DOC_SCREENSHOTS_TO_REPO=1` のときだけ**（`capture_ui_screenshots.py` と `npm run screenshots*` が付与）。未設定で `screenshots.spec.ts` だけを実行した場合は `frontend/test-results/` に出力され、コミット対象の画像は置き換わりません。

### 代替: `frontend` で npm

```bash
cd frontend
E2E_USERNAME=admin E2E_PASSWORD='...' npm run screenshots
```

組み込みサーバーで取得する例（`npm run build` 付き）:

```bash
cd frontend
npm run screenshots:spawn
```

ポートを変える例:

```bash
cd frontend
PLAYWRIGHT_USE_EXISTING_SERVER=1 E2E_PORT=9000 E2E_USERNAME=admin E2E_PASSWORD='...' npx playwright test e2e/screenshots.spec.ts
```

Windows のコマンドプロンプトでは環境変数の付け方が異なるため、**`uv run scripts/capture_ui_screenshots.py`** の利用を推奨します。

### PR のレビュー用の画像

PR の説明に載せる画像は、`docs/images` を更新せずに `uv run python scripts/pr_screenshots/run.py <場面> --out <ディレクトリ>` で撮る（`--list` で場面の一覧、`--build` で先に `npm run build`）。撮るたびに一時の SQLite でモックモードのサーバー（認証と診断を有効にしたもの）を立て、場面のデモデータを入れ、明暗の両テーマで撮ってから止める。場面は `scripts/pr_screenshots/scenarios/` に、デモデータを入れる `<名前>.py`（`seed(client, db_path)`）と撮る `<名前>.mjs`（`shots(page, ctx)`）の組で足す。`save` に要素を渡して撮ると、固定の操作バーが上に重なり、要素の外へ重ねて出す欄は写らないことがある。そのときは見えている範囲を撮る（`shoot.mjs` の `save` の説明を参照。例は `timeline_marker_highlight.mjs`）。

シードのスナップショット（`screenshot_e2e_seed.py` の `operator_note`）は、`scripts/pr_screenshots/lib/snapshots.mjs` の `openSeededSnapshot`・`seededSnapshot` で、名前の完全一致で選ぶ。名前を正規表現で探すと、同じ名前を含むほかのボタンにも当たり、strict mode で止まる（PR #491・#492）。場面に名前を直接書くと `tests/test_pr_screenshots_scenarios.py` が落ちる。

`--publish <名前>` を付けると、撮った PNG だけを入れた親の無いコミットを作り、`origin` の `screenshots/<名前>` ブランチに push して、PR の説明に貼る画像の Markdown を出す。作業ツリーと今のブランチには触れない。撮る前に、名前の形、`origin` が GitHub か、同じ名前のブランチが無いか、出力先が空か（前の PNG を一緒に公開しないため）を確かめ、どれかに当たれば撮らずに止まる。

### 出力ファイル

すべて **1280×720 ピクセル**（固定ビューポート・ページ全体ではない）です。**既定で既起動の API に向ける場合**、DB の内容は手元環境に依存します（ガイド列・グラフ・イベント種別一覧など、画面にデータが無いと見え方が変わります）。**`--spawn-server`** で Playwright が API を起動するときだけ `SCREENSHOT_E2E_SEED=1` によりガイド付きイベント・メトリクス時系列などがメモリ DB に挿入されます（タイムライン用に、対象名つきのイベント、デモ用ホストの CPU・メモリの超過区間、重大度 error 以上のログも入ります。名前はすべてデモと分かるものです）。

| ファイル名 | 画面 |
|-----------|------|
| `login.png` | ログイン（未ログイン・資格情報は空欄） |
| `summary.png` | 概要 |
| `events.png` | イベント |
| `events-event-type-guide-expanded.png` | イベント → ガイド列「表示」展開 |
| `logs.png` | ログ |
| `metrics.png` | グラフ |
| `metrics-baseline.png` | グラフ（vCenter を 1 つ選び、`host.cpu.usage_pct` を 1 系列だけ表示して平常の帯を重ねる） |
| `digests.png` | ダイジェスト |
| `alerts-history.png` | 通知履歴 |
| `chat.png` | チャット |
| `timeline-initial.png` | タイムライン（ページ先頭の移動ボタン・調査条件・「今起きていること（期間に関係なし）」の折りたたんだ現在のアラームと実行中のタスク・「選んだ期間の出来事」の選択期間のアラーム） |
| `timeline.png` | タイムライン（起点なしの既定表示。現在のアラームと自動で見つけた手掛かりは閉じ、件数の推移と重要な出来事と構成変更・アラームの帯から出来事の一覧へ続く位置を撮る） |
| `timeline-baseline.png` | タイムライン（自動で見つけた手掛かりを開き、平常との比較のカードを撮る） |
| `timeline-alarm-history.png` | タイムライン（「選択期間のアラーム」を開き、区間の状態・解消・期間より前の表示を撮る） |
| `timeline-top-vms.png` | タイムライン（ESXi ホストで絞った「負荷の高い VM」、明るいテーマ） |
| `timeline-top-vms-dark.png` | タイムライン（ESXi ホストで絞った「負荷の高い VM」、暗いテーマ） |
| `entity-detail.png` | 対象の詳細（イベント一覧の対象名から demo-esxi-01 を開き、見出しとアラームとアラートの区画を撮る。タイムラインの手順の後に撮る） |
| `settings-general.png` | 設定 → 一般 |
| `settings-vcenters.png` | 設定 → vCenter |
| `settings-score-rules.png` | 設定 → スコアルール |
| `settings-event-type-guides-list.png` | 設定 → イベント種別ガイド（一覧先頭付近） |
| `settings-alerts.png` | 設定 → アラート |
| `settings-plugins.png` | 設定 → プラグイン |
| `settings-chat.png` | 設定 → チャット |

診断の画像（`diagnostics-*.png`）は、モックモードと診断の機能を有効にしたサーバーが要るため、`screenshots.spec.ts` ではなく「PR のレビュー用の画像」の `scripts/pr_screenshots/run.py` で撮る。画面の一部だけを撮るので大きさは 1280×720 ではない。明るいテーマの画像（`light-<名前>.png`）を次の名前で置く。

| ファイル名 | 場面と元の画像 |
|-----------|------|
| `diagnostics-settings-ssh.png` | `diagnostics-settings` の `light-ssh.png`（設定 → 診断の SSH の鍵と接続先） |
| `diagnostics-procedures.png` | `incident-diagnostics` の `light-procedures.png`（インシデントの対応手順） |
| `diagnostics-run-dialog.png` | `incident-diagnostics` の `light-run-dialog.png`（実行のダイアログのプレビュー） |
| `diagnostics-results.png` | `incident-diagnostics` の `light-results.png`（診断の結果） |

エージェント向けの再取得手順はプロジェクト Skill [capture-ui-screenshots](../../skills/capture-ui-screenshots/SKILL.md)（正本は `skills/`。公開は `uv run python scripts/link_skills.py`）を参照する。
