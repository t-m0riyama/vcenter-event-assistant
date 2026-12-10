# バックエンド運用ガイド

本書は `docs/development/backend.md` の運用詳細版です。運用者が日次監視と変更作業を安全に実行するための最小手順を定義します。

監視ミドルウェアを利用する際の設定例は **[2.6 監視ミドルウェア非依存の設定例（推奨）](#monitoring-generic-examples)** を参照する。

## 1. 対象範囲

- 日次監視（ヘルス/API/ジョブ/ログ）
- 障害時の一次切り分け（概要）
- 運用設定の確認観点
- 変更管理（事前確認、変更後確認、ロールバック）

## 2. 監視項目（実務向け最小）

この章は、5分以内に実施する日次チェックを想定しています。

一次切り分けや復旧手順は **「3. 障害対応 Runbook」** を参照する。

### 2.1 ヘルスチェック

- 対象: `GET /health`
- 正常サイン: `200` かつ `{"status":"ok"}`
- 要対応サイン: タイムアウト、`5xx`、想定外ボディ

### 2.2 主要 API 疎通

- 対象:
  - `GET /api/config`
  - `GET /api/vcenters`
  - `GET /api/events?limit=1`
- 正常サイン: すべて `2xx`、JSON 構造が破損していない
- 要対応サイン: `5xx` の継続、`4xx` の急増（認証・設定不整合の可能性）

### 2.3 定期ジョブ監視

`SCHEDULER_ENABLED=true` のとき、次のジョブが実行されます（`src/vcenter_event_assistant/jobs/scheduler.py`）。

- `poll_events`（イベント収集）
- `poll_perf`（メトリクス収集）
- `inventory_sync`（インベントリの関係を収集。`INVENTORY_SYNC_ENABLED=true` のときに登録）
- `storage_mount_sync`（ホストごとのデータストアのマウントの状態を記録、既定 300 秒ごと。`INVENTORY_SYNC_ENABLED=true` かつ `STORAGE_MOUNT_ENABLED=true` のときに登録。[マウントの状態の記録](#ホストごとのデータストアのマウントの状態の記録)）
- `storage_mapping_sync`（データストアと LUN の対応と NFS の接続先を記録、既定 3600 秒ごと。`INVENTORY_SYNC_ENABLED=true` かつ `STORAGE_MAPPING_ENABLED=true` のときに登録。[対応の記録](#データストアと-lun-の対応と-nfs-の接続先の記録)）
- `storage_paths_sync`（ホストごとの LUN とパスの状態を記録、既定 300 秒ごと。`INVENTORY_SYNC_ENABLED=true` かつ `STORAGE_PATHS_ENABLED=true` のときに登録。既定で無効。[LUN とパスの記録](#lun-とパスの今の値と変化の記録)）
- `evaluate_alerts`（アラート評価）
- `log_pattern_backfill`（ログの型の埋め戻しと追いつき、5 分ごと。1 回で最大 50,000 行）
- `purge_metrics`（古いログ・型の台帳など、保持期限を超えたデータの削除。既定は 6 時間ごと）
- `digest_daily` / `digest_weekly` / `digest_monthly`（有効化時のみ）

正常サイン:

- `events ingested ...` / `metrics ingested ...` が周期的に出力される
- `digest created kind=...` が対象スケジュールで出力される

要対応サイン:

- `event poll failed` / `perf poll failed` / `alert evaluation job failed` が連続発生
- 想定時刻に `digest created` が出ない
- `log pattern backfill failed` が連続発生

型の埋め戻しは、初回の実行でログの最大 id とその観測時刻を記録する。
記録から 270 秒以上たった実行で境界を確定し、処理を始める。進捗は
`log_pattern_backfill_state` の `last_id` と `upper_id` で見られる。完了すると
`completed_at` が入り、その後も旧コードで取り込まれた行があれば追いつきで型を付ける。

### 2.4 設定依存の監視ポイント

- 収集周期:
  - `EVENT_POLL_INTERVAL_SECONDS`（組み込みのイベントと完了したタスクの収集間隔。既定 120 秒）
  - `PERF_SAMPLE_INTERVAL_SECONDS`
- アラート評価周期:
  - `ALERT_EVAL_INTERVAL_SECONDS`
- ダイジェスト:
  - `DIGEST_DAILY_ENABLED`, `DIGEST_DAILY_CRON`
  - `DIGEST_WEEKLY_ENABLED`, `DIGEST_WEEKLY_CRON`
  - `DIGEST_MONTHLY_ENABLED`, `DIGEST_MONTHLY_CRON`
- 実行停止スイッチ:
  - `SCHEDULER_ENABLED=false` の場合、上記ジョブは実行されない

### 2.5 ログ運用の最小ルール

`src/vcenter_event_assistant/logging_config.py` の仕様:

- `APP_LOG_FILE` 未設定: アプリログは標準エラーのみ
- `UVICORN_LOG_FILE` 未設定: uvicorn ログは標準エラーのみ
- ファイル出力有効時はローテーション:
  - 最大 10MB / ファイル
  - バックアップ 5 世代

運用推奨:

- 本番は `APP_LOG_FILE` と `UVICORN_LOG_FILE` を分離設定する
- `LOG_LEVEL` は通常 `INFO`、調査時のみ一時的に `DEBUG`

#### HTTP リクエスト本文の上限

アプリは `Content-Length` が上限を超えるリクエストや、受信中に本文が上限を超えたリクエストに `413 Request body too large` を返します。POST、PUT、PATCH、DELETE では本文を読む際に実バイト数を累計するため、`Content-Length` のない転送にも適用されます。認証や CSRF 検査などで本文を読む前に応答する場合は、その応答が返ります。

- ログインは 64 KiB、通常は 16 MiB。
- プラグインのアップロードは multipart 全体で 51 MiB。ファイル単体の上限は 50 MiB。
- チャットと送信プレビューは、会話履歴と JSON の構造に 49 MiB、添付可能な1件につき最大約 13.34 MiB（画像の標準 Base64 表現に相当）を加算します。添付5件の既定設定では約 116 MiB、最大20件の設定では約 316 MiBです。Base64 を JSON エスケープした場合も、転送時の実バイト数で判定します。認証有効時は、両 API とも本文を読む前に Operator 以上の権限を確認します。

リバースプロキシにも本文上限を設定している場合は、アプリとプロキシの両方の上限が適用されます。

<a id="monitoring-generic-examples"></a>

### 2.6 監視ミドルウェア非依存の設定例（推奨）

この節は、特定の監視製品に依存せず、運用者が任意の監視ミドルウェアへ写し替えられる「観測対象と判定条件の例」です。

#### 前提（プレースホルダ）

- `BASE_URL`: 監視対象のベースURL（例: `https://vea.example.com`）
- リバースプロキシ配下では、TLS終端やパスプレフィックスの有無に合わせてURLを調整する

このプレースホルダは **「3. 障害対応 Runbook」** でも同じ意味で使う。

#### A) HTTPプローブ（可用性）

監視対象（例）:

- `GET {BASE_URL}/health`
- `GET {BASE_URL}/api/config`
- `GET {BASE_URL}/api/vcenters`
- `GET {BASE_URL}/api/events?limit=1`

判定条件（例）:

- HTTPステータスが `200`
- 応答時間は環境差が大きいため、まず平常時の分布を計測し、その上で `p95` などのしきい値を設定する
- `/health` は本文が `{"status":"ok"}` であることを任意で検証してもよい

注意:

- 本アプリは `/api` 応答に `Cache-Control: no-store` を付与する（`src/vcenter_event_assistant/main.py`）。中間キャッシュ起因の誤判定は起きにくいが、監視側のキャッシュ設定は無効化を推奨する

#### B) プロセス/サービス死活（稼働）

監視対象（例）:

- アプリケーションプロセスの生存
- リッスンポートの生存（運用で決めた待受ポート）

判定条件（例）:

- プロセスが存在しない状態が継続しない
- 短時間に異常な再起動が連続しない

#### C) ログ監視（ジョブ健全性）

観測先:

- `APP_LOG_FILE` / `UVICORN_LOG_FILE` が設定されていればファイル
- 未設定なら標準エラー（コンテナ運用ならログドライバ側で集約）

`SCHEDULER_ENABLED=true` のとき、次のログパターンを監視する（`src/vcenter_event_assistant/jobs/scheduler.py`）。

成功の目安:

- `events ingested ...`
- `metrics ingested ...`
- `digest created kind=...`

失敗の目安:

- `event poll failed`
- `perf poll failed`
- `inventory sync failed`
- `alert evaluation job failed`
- `purge failed`
- `daily digest job failed` / `weekly digest job failed` / `monthly digest job failed`

注意:

- `SCHEDULER_ENABLED=false` の場合、上記ジョブは動かないため「ログが出ない」こと自体は異常ではない
- `digest_*` ジョブは `DIGEST_*` の有効化時のみ登録される。無効なら `digest created` は出ない

#### D) DB監視（接続と容量）

監視対象（例）:

- `DATABASE_URL` が指すDBへの接続成功
- SQLite ファイル運用なら、DBファイルのディスク使用量とinode
- PostgreSQL 運用なら、DBディスク使用量と接続数

整合確認:

- アプリの保持設定（`EVENT_RETENTION_DAYS`, `METRIC_RETENTION_DAYS`, `ALERT_HISTORY_RETENTION_DAYS`, `ALARM_HISTORY_RETENTION_DAYS`, `DETECTION_RECORD_RETENTION_DAYS`, `COLLECTOR_RUN_RETENTION_DAYS`, `DIGEST_RETENTION_DAYS`, `INCIDENT_RETENTION_DAYS`, `INCIDENT_TIMELINE_SNAPSHOT_RETENTION_DAYS`, `INCIDENT_TIMELINE_SNAPSHOT_RESULT_RETENTION_DAYS`）と、DBディスクの増加傾向が矛盾していないかを週次で確認する

- インベントリは `EVENT_RETENTION_DAYS`（既定 7 日）を使う。週次の容量点検では、期限を超えた閉じた関係、見えなくなった管理対象、成功した観測の記録が削除されているかも確認する。開いている関係と見えている管理対象は、収集を停止しても残る。

**ログと型の台帳の保持:**

- `LOG_RETENTION_DAYS`（既定 7 日）でログ本文の保持期間を設定する。
- `LOG_PATTERN_RETENTION_DAYS`（既定 90 日）で、型を最後に見てから台帳に残す日数を設定する。
  `LOG_RETENTION_DAYS` 以上か `0` を指定する。`0` の場合は、期間による削除を行わない。
- `LOG_PATTERN_MAX_PER_VCENTER`（既定 20,000）を超えた場合は、最終観測が古い型から削除する。
  ログの保持期間内の型と、ログにキーが残る型は削除の対象外なので、台帳が上限を超えることがある。
- `LOG_PATTERN_WARMUP_DAYS`（既定 3 日）は、出どころごとの慣らしの期間を設定する。
  埋め戻しの完了後、出どころの台帳を開始した時刻からこの日数が過ぎて初めて警告以上で出た型を判定できる。

台帳には伏せ方を適用した型を保存する。ホスト名や VM 名など、型に残ったログの語は本文の保持期間を過ぎても台帳に残る。
タイムラインの結果に含まれる型は、保存結果の保持期間に従って残り、調査資料にも入る。

**アラームの区間の保持期間**

収集のたびに、発生したアラームと解消したアラームの区間が `vcenter_alarm_intervals` に残る。行が増えるのはアラームの発生 1 回につき 1 行で、取得のたびには増えない。2 分間隔のため、1 つのアラームが出たり消えたりを繰り返しても最大で 1 日 360 行である。最悪の場合、100 個のアラームが 2 分ごとに出入りすると 1 日 3.6 万行、90 日で 324 万行になる。

閉じた区間は、閉じた時刻から `ALARM_HISTORY_RETENTION_DAYS`（既定 90、0 で削除しない）日を過ぎると削除する。開いている区間は消さない。出入りの多い環境では、この値を短くすると行数を減らせる。区間を間引く仕組みは無い。

**障害パターンの検知の記録**

イベントは `EVENT_RETENTION_DAYS`（既定 7 日）で消えるため、障害パターンの検知も作れなくなる。検知を後から数えられるよう、記録のジョブ `record_event_pattern_detections` が、検知とまとまりの 1 回分を `event_pattern_detection_records` に 1 行ずつ残す（Issue #574）。アラートのルールが無くても動き、アラートの評価とは独立に動く（評価はこの表を読まない）。

| 設定 | 既定 | 内容 |
|------|------|------|
| `DETECTION_RECORD_INTERVAL_SECONDS` | 300 | ジョブの間隔（秒）。`0` でジョブを止める |
| `DETECTION_RECORD_WINDOW_MINUTES` | 120 | 毎回読み直す窓（分）。60 以下にすると起動時に警告を出す |
| `DETECTION_RECORD_RETENTION_DAYS` | 90 | 1 回分の終わりの時刻からこの日数を過ぎた行を、保持期間の削除のジョブが消す。`0` で消さない |

- 同じパターン・対象（デバイスが主語のパターンはデバイスも）で時間の重なる検知は、同じ行を延ばす。窓を読み直しても行と件数は増えない。件数は、前の回より新しいイベントの ID の数を足すので目安である。まとまりに新しく加わったホストは、そのホストの検知のイベントをすべて数える。ただし、数えるための moid が 500 台に達した（`member_overflow`）まとまりは新しく加わったかが分からないため、前の回より古い ID のイベントを数えず、件数が少なく出ることがある。
- 行には、根拠のイベントの見本（時刻の順の最初の 5 件と最後の 5 件の ID・時刻・種別・対象の moid と名前）を入れる。**イベントの本文は入れない。** まとまりの行は、数えるためのホストの moid（500 台まで）と、表示の見本（20 台まで）を持つ。
- vCenter ごとに問い合わせる。1 つの vCenter でパターンの読む行が上限（10,000 行）を超えると、その回のそのパターンは記録せず、警告をログに残す。
- 処理し終えたイベントの ID を vCenter ごとに `event_pattern_record_cursors` に覚える。接続が切れた後の追いつきで、パターンの手順の種別のイベントが窓より古い時刻で入ったときは、次の回にその時刻から窓の始まりまでを別に読む（`EVENT_RETENTION_DAYS` より前は読まない）。前の回に記録したほかのホストの検知とまとまりを作れるよう、この範囲は前後に 3 時間（組み込みのパターンの最大の時間幅 60 分の 3 倍）広げて読む。この範囲が行数の上限を超えると、その範囲の検知は記録せず、範囲の時刻を警告に残す。カーソルは進めるので、その範囲は次の回から読まない（いつもの窓の検知は記録する）。
- 最初の回（カーソルが無い）は、窓（既定 2 時間）だけを読む。登録の直後に過去のイベントを取り込んだ vCenter では、最初の回がカーソルを作るまでに取り込んだ分は読まないことがあり、それより後に取り込んだ古い時刻のイベントは次の回に読む。記録の始まりは `recorded_since` に残る。
- 鍵の書き込みを一意の違反で戻した回は、カーソルを進めない（次の回に同じ範囲を読み直す）。
- イベントの ID が戻ったとき（SQLite ではイベントの表が空になると ID を使い回す。その vCenter のイベントが全部消えたときも同じに見える）は、カーソルより最大の ID が小さいことで見分け、警告をログに残して、その回は保持期間の範囲で読み直す。今の最大の ID より大きい ID で数えた記録の行は、数えた位置を 0 に戻す。表が空になった後、次の回までに前の最大の ID を超えるほどイベントが入ると、ID が戻ったと分からない。そのとき、使い回された ID のうちカーソル以下で窓より古い時刻のイベントは記録しない（窓の中のものは記録する）。
- PostgreSQL では、イベントの ID は確定の順と一致しない。記録の回が読む時点で確定していない小さい ID をカーソルが越えると、そのイベントが窓より古い時刻のときは読まない（窓の中なら次の回に読む）。
- 1 行の大きさ（JSON の列、テストのデータで測った値）: 検知の単位は約 1.3 KB、30 台のまとまりは約 2.5 KB。500 台のまとまりは moid の一覧が約 6.5 KB 増える。見本と表示の見本の名前は 256 文字で切る（`name_snapshot` は 512 文字）。最悪の例（500 台のまとまりで、名前がすべて 1,024 文字）は、JSON の列と名前で約 17 KB、名前が日本語（1 文字 3 バイト）なら約 32 KB である。
- PostgreSQL では advisory lock で、記録のジョブを同時に 1 つだけ動かす。vCenter を消すと、その記録とカーソルも消える。

**収集の実行の履歴**

`collector_run_states` は、収集処理と vCenter の組ごとに最新の 1 件だけを持ち、次の実行で上書きする。経過を後から確かめられるよう、実行 1 回ごとの履歴を `collector_runs` に 1 行ずつ残す（Issue #571）。組み込みの収集処理も外部プラグインも、同じ実行の処理（`plugins/runtime.py` の `run_collector_for_vcenter`）で記録する。

| 列 | 内容 |
|---|---|
| `collector_id`, `collector_version`, `vcenter_id` | 収集処理とその版、vCenter。vCenter を削除すると行も消える |
| `started_at`, `finished_at` | 開始と終了の時刻（アプリの時計、UTC）。`started_at` は最新の 1 件の `last_started_at` と同じ値 |
| `status` | `ok` か `failed`。無効な収集処理と、前の回がまだ動いていて飛ばした回は、実行していないので残さない。アプリの停止などで取り消された（`CancelledError`）回も記録しない |
| `events_inserted`, `metrics_inserted`, `logs_inserted` | 取り込んだ件数（重複で捨てた行は数えない） |
| `truncated` | 1 回の上限（イベントとタスクは 100 ページ × 500 件）に達して読み残した回。続きは次の回に読む |
| `error_type` | 失敗した回の例外の型の名前。外部プラグインはプラグイン側の型の名前（またはワーカーの定型句）、タイムアウトは `TimeoutError` |
| `error_message` | 最新の 1 件の `error_message` と同じ要約。秘密の値を含みうる例外の文言は載せない（「4.1.1 プラグインの失敗を調べる」） |

履歴の書き込みは、収集のデータとは別のトランザクションで行う。書き込みに失敗しても、取り込んだデータ・カーソル・最新の 1 件はそのまま残り、`failed to record collector run history` の行がアプリのログに出る（履歴が 1 行欠ける）。

アプリの停止などで実行の途中に取り消された回は、履歴にも最新の 1 件にも結果が残らない（最新の 1 件は `running` のまま、次の実行で上書きされる）。

履歴は `GET /api/plugins/collectors/runs` で、イベントを取りこぼさずに取った範囲（`event_collection_spans`）は `GET /api/plugins/collectors/event-spans` で、期間を指定して読める（[バックエンドガイド](../development/backend.md#25-収集ダイジェストチャット)）。

開始から `COLLECTOR_RUN_RETENTION_DAYS`（既定 30、0 で削除しない）日を過ぎた行は、定期の削除（`PURGE_INTERVAL_HOURS` ごと）で消す。最新の 1 件（`collector_run_states`）は消さない。行は収集処理 1 つ・vCenter 1 台につき実行 1 回で 1 行増える。既定の間隔では、組み込みの収集処理だけで vCenter 1 台あたり 1 日約 2,600 行（イベントとタスクが 120 秒ごとに各 720 行、4 つのメトリクスの収集処理が 300 秒ごとに各 288 行）、30 日で約 7.8 万行になる。外部プラグインを足すと、その間隔の分だけ増える。`EVENT_POLL_INTERVAL_SECONDS` を下限の 10 秒にすると、イベントとタスクだけで 1 日 17,280 行になる。行が多い環境では、この値を短くする。

**実行中のタスクの取得**

アラームの現在値と同じ子プロセス・同じ接続で、2 分ごとに `taskManager.recentTask` を読み、`queued` と `running` のタスクを vCenter ごとに `vcenter_task_snapshots`（最新の一覧だけ、履歴は残さない）へ保存する。完了したタスクは、従来どおりイベント（`task.*`）として取り込まれる。

- `VEA_RUNNING_TASKS_ENABLED`（既定 `true`）で取得を止める。`VEA_ALARMS_ENABLED` とは独立で、取得のジョブはどちらかが有効なら動き、子プロセスは有効な方だけを読む。アラームだけを止めても、区間は閉じない（読まなかった取得は、アラームの一覧と区間に触れない）。
- `VEA_RUNNING_TASK_LONG_MINUTES`（既定 30）は、実行中のタスクを「長時間」とする開始からの分数である。待ち行列のタスクは待ち始めから 10 分で固定する。大きな VM のクローンやスナップショットの統合では 30 分を超えることがあるので、環境に合わせて変えられる。判定は API の応答のときに行うので、変更はすぐ反映される。
- 一覧は 500 件までで、超えたときは開始（待ち行列は待ち始め）が古い順に残し、捨てた件数を `dropped_count` で返す。上限で切るため、親と子が別々に残ったり落ちたりして、親子が揃わないことがある。
- タスクの取得だけが失敗しても、アラームの取得結果は保存される。1 回の取得は 30 秒で打ち切る。タスクの読み取りには、取得を始めた時刻（子プロセスの起動を含む）から 25 秒の期限を付け、超えたらタスクだけを失敗にする。子プロセスは、最後の結果を返す前に vCenter からログアウトする。ただし、vCenter の 1 回の応答が 30 秒の打ち切りを越えて止まった場合は、ログアウトできずに子プロセスを止めるので、そのセッションは vCenter のアイドルの期限まで残る。
- API は `GET /api/tasks/running/summary`（vCenter ごとの状態と件数）と `GET /api/tasks/running`（`vcenter_id`・`entity_moid` で絞る）である。収集アカウントから見える範囲のタスクだけが対象になる。

**インシデントの保持期間**

`INCIDENT_RETENTION_DAYS`（既定 90 日）は、解決したインシデントの `resolved_at` から数える。未解決のインシデントは自動削除の対象外。解決後に紐付けやメモを足しても期限は延びない。0 で自動削除を無効にする。インシデントの削除に伴い、経過と紐付けも消える。

インシデント 1 件あたり、イベントの写し 500 件で約 10 MB、通知の写し 200 件で約 0.4 MB、ログの写し 500 件で約 5 MB、メモ 1,000 件で約 12 MB、要約で約 60 KB が上限の目安になる。日本語を UTF-8 で 1 文字 3 バイトとして、合計は約 28 MB。操作の自動記録は 1 行約 2 KB で、件数の上限はない。紐付けたスナップショットの保存結果は 1 件最大 8 MiB、10 件で最大 80 MiB。インシデントの件数に上限はない。

**スナップショットの保存結果の保持期間:**

タイムラインのスナップショットは、保存時に集計した結果（イベント・ログの本文を含む）を持つ。結果の保持は次の 2 つで決まる。

- `INCIDENT_TIMELINE_SNAPSHOT_RETENTION_DAYS`（既定 90）: スナップショットの行ごと削除する。
- `INCIDENT_TIMELINE_SNAPSHOT_RESULT_RETENTION_DAYS`（既定 `0`）: `created_at` からこの日数を過ぎたスナップショットの**保存結果だけ**を消す。`0` は結果だけを先に消さない（行と同じ期間残る）。

結果だけを消したとき、行・保存した条件・運用メモは残る。画面は「結果なし」として、保存した条件で現在のデータから再集計する（元のイベント・ログ・メトリクスが保持期間を過ぎていれば、再集計の結果は空になる）。パージの周期は `PURGE_INTERVAL_HOURS` で、他の保持設定と同じジョブで実行する。行の保持期間より長い値を設定しても害はない（行が先に消える）。

インシデントに紐付いたスナップショットは、行の削除と結果だけの削除の両方から外れる。紐付けがすべて外れた後は、スナップショットの作成時刻を基準に通常の保持期間を適用する。ジョブはインシデントを先に削除するので、期限を過ぎたスナップショットは同じ実行で削除できる。`INCIDENT_RETENTION_DAYS=0` でインシデントを残し続ける場合、その紐付けがある間はスナップショットも残り続ける。

インシデントに紐付いていないスナップショットで、イベント・ログの本文を元データの保持期間より長く残したくないときは、イベント・ログの保持期間に合わせた値（例: `7`）にする。

**SQLite と PostgreSQL の選び方:**

- **SQLite**（`sqlite+aiosqlite://...`）: 開発・試用・単一ノードの小規模向け。ファイル DB ではセッションごとに接続を借り、SQLite が書き込みを DB 単位で直列化する。インメモリ DB では通常のセッションが接続を共有し、アラートルールの更新とインシデントの書き込みは専用の接続で独立したトランザクションを使う。vCenter を多数登録する本番では **PostgreSQL を推奨**する。
- **PostgreSQL**: 本番・複数 vCenter・同時負荷向け。接続プールと書き込み性能に余裕がある。
- 保持期間の削除は 1 つのトランザクションで行う。SQLite で書き込みが 30 秒を超えて待つと、`database is locked` で API が 500 を返す。
- PostgreSQL では、保持期間の処理が `incident_snapshots` を表ロックしている間、スナップショットの紐付けと解除、インシデントの削除（CASCADE）、スナップショットを同時に紐付けるインシデントの作成は、保持期間の処理のトランザクション全体が終わるまで待つ。
- 取り込みトランザクションが長大になると SQLite では API が待たされる。緩和策としてイベント挿入の途中 commit 分割は将来検討（現状は vCenter 単位で 1 トランザクション）。

**パスワード・秘密鍵の暗号化（`VEA_SECRET_KEY`）:**

- 対象は `EncryptedString` の列: vCenter のパスワード（`vcenters.password`）、AD/LDAP のサービスアカウントの bind パスワード（`directory_configs.bind_password`）、プラグインの SSH 秘密鍵（`ssh_credentials.private_key`）。一覧は `db/secret_storage_migration.py` の `ENCRYPTED_COLUMNS`。
- 起動時に `ensure_secret_storage()` が、鍵があれば平文の行を `enc:` 形式へ一括更新する（鍵を後から設定した場合の移行）。鍵がなければ WARNING を出す。
- 鍵は bind 済み Settings または環境変数 `VEA_SECRET_KEY` から解決する（`resolve_vea_secret_key`）。Alembic・単発スクリプトでは **環境変数を設定**してから対象の行に触れる。
- API では `enc:` で始まるパスワード文字列は拒否される。DB 直接投入では `enc:` 始まりの平文が暗号化済みと誤判定されうる（稀な縁ケース）。

#### E) SMTP/メール通知（配信経路）

設定（環境変数名の例）:

- `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_USE_TLS`, `SMTP_TIMEOUT_SECONDS`
- `SMTP_CA_BUNDLE`, `SMTP_TLS_VERIFY`
- `ALERT_EMAIL_FROM`, `ALERT_EMAIL_TO`

TLS:

- `SMTP_USE_TLS=true`（既定）では STARTTLS を使い、サーバ証明書とホスト名を検証する。以前のバージョンは検証していなかったので、自己署名や社内 CA の証明書の SMTP では、アップグレード後にメールが届かなくなる
- 社内 CA の証明書なら、`SMTP_CA_BUNDLE` に CA バンドル（PEM）のパスを指定する。未設定なら OS 既定の信頼ストアを使う。指定したファイルがなければ起動しない
- Docker では、CA バンドルをコンテナに読み取り専用でマウントし、`SMTP_CA_BUNDLE` にはコンテナの中のパスを指定する（ホストのパスを書いても、コンテナの中にファイルがないので起動しない）。compose のテンプレートはルートファイルシステムが読み取り専用なので、`/data` に置くかマウントする。ファイルはコンテナの実行ユーザー（UID 1000）が読める権限にする。vCenter 用の `VCENTER_CA_BUNDLE` も、コンテナの中のパスを指定する必要がある点は同じ

  ```yaml
  services:
    app:
      environment:
        SMTP_CA_BUNDLE: /etc/vea/smtp-ca.pem
      volumes:
        - ./certs/smtp-ca.pem:/etc/vea/smtp-ca.pem:ro
  ```

- `SMTP_TLS_VERIFY=false` で検証をやめられる。経路上の攻撃者に SMTP の資格情報とアラートの内容を盗み見られるので、検証用の環境だけで使う。本番でも起動は止めず、起動時に WARNING を出す
- 暗黙の TLS（465 番ポート、SMTPS）には対応していない。STARTTLS（587 番など）を使う

配送と再送:

- 評価・手動解消は、アラート状態、通知履歴、送信予定（outbox）を同じトランザクションで保存する。SMTP は独立した配送ジョブで実行する。
- `SCHEDULER_ENABLED=true` が配送にも必要。単一アプリプロセス・単一スケジューラで運用する（複数 worker／レプリカの配送排他は未対応）。
- `ALERT_DELIVERY_INTERVAL_SECONDS=10`、`ALERT_DELIVERY_BATCH_SIZE=20`。期日の来た通知を作成順に直列配送し、SMTP通信中にDBトランザクションは保持しない。
- SMTP送信例外（認証エラーを含む）は、`ALERT_RETRY_INITIAL_SECONDS=60` から倍増、`ALERT_RETRY_MAX_SECONDS=3600` を上限に再送する。作成から `ALERT_RETRY_TTL_SECONDS=86400`（24時間）で打ち切る。設定値は正数で `initial <= max <= ttl`。
- `SMTP_TIMEOUT_SECONDS=10` は個々のブロッキング操作のタイムアウトであり、メール1件の総所要時間の上限ではない。
- 件名・本文・From/To・Message-ID は登録時に固定する。接続先と認証情報は配送時の設定を使う。環境変数の変更は再起動で反映する。
- SMTP または宛先未設定は `channel=none`, `success=null`, `delivery_status=skipped`（未送信）。再送対象にしない。既存の待機通知も配送時に設定が未完備なら未送信で終了する。
- テンプレート描画エラーは失敗履歴を残し、再送しない。スナップショット保存失敗はメール配送を止めずログに残す。メール未設定でも自動スナップショットの保存を試みる。
- 件名・本文のテンプレートは `ALERT_TEMPLATE_FIRING_PATH`・`ALERT_TEMPLATE_RESOLVED_PATH`・`ALERT_TEMPLATE_STALE_PATH` で差し替えられる（1 行目が件名）。組み込みのテンプレートは、件名と `Resource:` に変数 `resource_label` を使う。ホストごとに通知するルール（既定）では `resource_label` は `context_key` と同じ値なので、出力は前の版と変わらない。障害パターンのルールで **通知のまとめ方** を「まとめて通知」（`config.grouping: "shared"`）にすると、2 台以上のまとまりの `context_key` が `{vcenter_id}:@cluster/{クラスタの moid}:{パターン}`・`{vcenter_id}:@device/{デバイス ID}:{パターン}` になり、`resource_label` は「クラスタ cl01（ホスト 16 台）」「デバイス naa.xxx（ホスト 3 台）」のような表記になる。差し替えたテンプレートは `context_key` のまま動くが、件名を読みやすくするなら `resource_label` に書き換える。
- イベントの対象の moid が `@` で始まる行は、障害パターンの判定に使わず、`Skipped … event rows whose moid starts with '@'` の警告をログに出す（通知の鍵の印と取り違えないため。今の vCenter の moid の形には出ない見込み）。警告は、同じ vCenter・moid・パターンの組ごとに、プロセスを起動してから 1 回だけ出す（評価や画面を開くたびには繰り返さない。覚える組は 1,024 までで、超えたら覚え直すので、同じ組をもう一度警告することがある）。
- 障害パターンのルールの **通知のまとめ方** を切り替えたとき（ホストごと ⇔ まとめて通知）は、送り直さない。まとめて通知するルールは、ホストごとの通知の状態を表 `alert_event_pattern_units` に持ち、ホストごとに通知するルールと同じ規則で、通知するかどうかと時期を決める（まとめる設定は、通知するかどうかと時期をホストごとの判定のまま変えず、同じデバイス ID かクラスタの 2 台以上で検知したまとまりの中のホストを、まとまりの通知で知らせる（同じ評価で通知するホストは、まとまりごとに 1 通））。切り替えたときは、ホストの鍵の状態とこの表の間で状態（発火の時刻・最後の通知の時刻・手動の解消）を写すので、再通知間隔もそのまま続く。
- `alert_states` の行（通知履歴・概要に出る鍵）は、ホストごとの状態から写す。台数やまとまりの形が変わったときは行が付け替わるだけで、前の行は回復のメールなしで解消する。手動で解消した行は、その行のホストをすべて解消にし、ホストは新しい検知が来るまで解消のまま。
- `naa.`・`eui.` のデバイスがローカルか共有かは、データストアと LUN の対応の記録（`storage_mapping_sync` のジョブ、表 `inventory_datastore_devices`）の、検知の始まりの時刻の行で決める（Issue #573 の PR G）。ホストで修飾した要素だけに当たればローカルとしてクラスタでまとめ、修飾なしの要素だけに当たれば共有としてデバイスでまとめる。記録が無い・記録を始める前（`mapping_first_success_at` と、今 − `STORAGE_MAPPING_RETENTION_DAYS` の遅いほうより前）・両方に当たる、のどれかなら接頭辞だけで決める。ジョブを止めた・失敗が続く場合も、その時点で開いている行を使い、カードには「対応の記録が止まっていたため、古い可能性があります」と添える（最後の成功から `STORAGE_MAPPING_INTERVAL_SECONDS` の 2 倍を超えた時点の検知）。対応の表やクラスタの関係の読み取りが失敗しても、通知・タイムライン・概要は止まらない（対応の表は接頭辞だけ、関係はクラスタでまとめずに続け、警告のログに例外の型の名前だけを残す）。分類が変わってもまとまりの行が付け替わるだけで、通知するかどうかと時期はホストごとの判定のままなので、記録が欠けても通知は抜けない。データストアの名前はタイムラインのカードにだけ出し、通知・調査資料の出力には入れない。評価のたびに、ジョブの状態を全 vCenter で 1 回、対応の表を vCenter ごとに 1 回（デバイスの要素 500 件ごとに 1 回）読む。読むのは、同じパターン・vCenter のストレージの検知のホストが 2 台以上ある（デバイス ID の無い APD のホストも数える）ときで、`naa.`・`eui.` のデバイスについてだけ引く。通知と概要はデータストアの名前を読まず、名前を読むのはタイムラインの画面だけ。
- まとめて通知する鍵の通知を登録したときの表記（台数つき）は `alert_history.resource_label` に残り、通知履歴・インシデントへの写し・タイムラインはこれを出す。概要の発火中の行は、状態の `alert_states.resource_label`（今のメンバーの表記）を出す（配信のやり直しで時刻が進んだ前の発火の通知や、解消の通知の表記は当たらない）。ホストごとの通知の行と、この列を足す前の行は空（NULL）で、今までの表示のまま。
- SMTP受理後の切断、または送信後の結果保存失敗では重複メールが起こり得る。固定 Message-ID は追跡用であり、重複排除を保証しない。
- 回復・ルール無効化後も確定済みの発火通知は配送する。履歴／ルールの削除は待機中通知も削除するが、送信開始済みメールは取り消せない。
- 再送はアラート状態や event_score の cooldown を更新しない。旧バージョンの失敗履歴は自動再送しない。

監視:

- 通知履歴の `delivery_status` は `pending`（配送待ち）、`retrying`（再送待ち）、`succeeded`、`failed`、`skipped`。再送しても1通知1行を更新する。
- `success` は配送待ち・未送信で null、再送待ち・最終失敗で false、成功で true。`attempt_count`、`last_attempt_at`、`next_attempt_at` を確認する。旧履歴の試行回数は不明（null）。
- `notified_at` は配送待ちでは登録時刻、試行後は最新試行時刻。待機通知は保持期間パージから除外する。
- `alert delivery complete queued=... oldest_age_seconds=... succeeded=... retrying=... failed=... skipped=...` で残件数・最古の待機時間・サイクル内結果を確認する。`failed > 0` は打ち切りの調査対象。
- `Alert delivery failed history_id=...; continuing batch` は配送途中のDB等の異常。後続の配送を続行し、残った送信予定は再試行する。
- `alert notification delivery job failed` と `alert evaluation job failed` はジョブ全体の異常。SMTP未設定の警告も、メール必須運用では監視する。
- 本文・宛先は未配送の間DBに保存される。配送終了時にoutboxを削除し、本文を含まない結果履歴は従来の保持期間で管理する。

### 2.7 ログの型の集計

`LOG_PATTERN_SCAN_MAX_ROWS`（既定 500,000 行）は、`GET /api/logs/patterns` の条件に合うログの上限を設定する。上限を超えると HTTP 422（`detail.code` が `log_pattern_scan_limit`）を返す。期間を短くするか、vCenter などの検索条件を追加して対象を絞り込む。

開発機の Docker 上で PostgreSQL 16 を使用して計測した。`log_records` は 605 万行（vCenter 2 台、7 日分、型 1,000 個、全行がキー付き）で、集計上限は 500,000 行とした。

| 処理・条件 | 条件に合う行数 | 所要時間 |
| --- | ---: | ---: |
| 型の集計・12 時間、全 vCenter | 約 43 万行 | 0.64〜1.10 秒 |
| 型の集計・12 時間、vCenter 1 台 | 約 22 万行 | 0.21〜0.27 秒 |
| 型の集計・1 時間 | 約 3.6 万行 | 0.05 秒 |
| 型の集計・1 日 | 約 86 万行 | 0.16〜0.22 秒で HTTP 422 |
| 型の集計・7 日、重大度 `error` | 約 100 万行 | 0.60 秒で HTTP 422 |
| 型の集計・7 日、本文の部分一致 | 1 行 | 1.77 秒 |
| タイムラインの警告以上の行の集計・1 日、`(vcenter_id, pattern_key) IN (...)` で 500 組 | — | 0.20 秒 |

型の集計は `aggregate_log_patterns` を計測した。タイムラインは `ix_log_records_severity_norm_effective` と `BitmapOr` を使う `Bitmap Heap Scan` で実行され、`Seq Scan` は発生しなかった。

- 上限が適用されるのは条件に合う行数。本文の部分一致のように一致する行が少ない条件では、7 日間で 1 行だけ一致した計測と同様に、指定期間内の全行を読んで一致を確かめる。
- `pattern_key` だけを指定すると、索引 `(vcenter_id, pattern_key, effective_at)` の先頭列を絞れず、時間がかかる。vCenter も指定すると、その索引の先頭列で絞れる。

## 3. 障害対応 Runbook

### 大量ログのCSV出力

ログタブの収集状況は、タブ表示時・画面復帰時と、表示中の30秒間隔で更新する。収集が復旧すれば過去のエラー表示は消える。別タブ表示中とブラウザの非表示中は状況確認を休止する。状況確認APIが失敗しても保存済みログの検索は継続できる。

ログ画面のCSVはブラウザが直接ダウンロードする。進捗・完了・キャンセルはブラウザで確認する。数百万件でもサーバーと画面で全件を保持しないが、同時ダウンロード数と各ログ本文の大きさによって負荷は増える。

プロキシ経由の導入時は、`/api/logs/export.csv` のストリーミングがバッファされないこと、最初のDB検索と転送中の待ち時間がプロキシのタイムアウト内に収まることを確認する。APIは `X-Accel-Buffering: no` を返すが、実際のプロキシ設定でも確認する。初回更新では `(effective_at, id)` のインデックス作成が走るため、大量データがある環境では起動時の作成時間も確認する。転送中のエラーは `Log CSV export failed after N rows` として記録される。HTTP 200は転送完了を保証しない。

日時列がExcelで文字列になる環境では、CSV取り込み時に年月日形式の日時を指定する。Excelの1シート上限は1,048,576行であり、数百万件のCSVを全行表示するには期間や条件を絞った出力が必要。

再測定は `python scripts/benchmark_log_export.py --rows 2000000` で実行する（環境のPythonにプロジェクト依存が必要）。一時SQLite DBは終了時に削除される。PostgreSQLは `--database-url` に空の検証専用DBを指定する。出力をメモリに蓄積せず、行数・生成サイズ・時間・ピークRSS・バッチ間の検索応答時間を確認する。既存テーブルのあるDBは拒否する。PostgreSQLの検証DBは測定後に削除する。

2026-10-03のローカル検証では、各DBで200万件（395,777,951バイト）のCSVを生成し、ヘッダーを除いた出力件数を確認した。SQLiteは55.02秒、出力開始時から完了までのピークRSSは76.6→77.4MiB。PostgreSQL 16は32.65秒、ピークRSSは77.9MiBで一定だった。時間はデータ作成を除き、DB読み取りとCSV生成を含む。バッチ間の検索は最大3.82ms／3.06ms。ネットワーク転送、実運用の本文サイズや同時負荷、Excelでの日時認識、本番プロキシのタイムアウトはこの測定に含まない。

この章は、障害発生時の一次切り分けと復旧のための手順である。日常点検は **「2. 監視項目」** と **「2.6 監視ミドルウェア非依存の設定例」** を先に実施する。

### 3.1 使い方（このRunbookの読み方）

`{BASE_URL}` は **「2.6 監視ミドルウェア非依存の設定例」** と同じ前提である。

各節は次の型で書く。

1. 症状
2. まず確認すること（ログ/設定/API）
3. よくある原因と対処
4. 復旧確認（同じ手順で再チェック）

### 3.2 アプリが応答しない/遅い

症状:

- ブラウザやクライアントから UI/API が開けない
- 応答が極端に遅い

確認:

- `GET {BASE_URL}/health` が `200` か
- リバースプロキシ配下なら、TLS終端・Upstream・タイムアウト設定を確認する
- `LOG_LEVEL` を一時的に上げ、例外が増えていないか確認する

対処の例:

- プロセス再起動
- Upstream の過負荷や接続枯渇を解消する

### 3.3 収集が進まない（イベント/メトリクスが増えない）

症状:

- 画面のイベント/メトリクスが更新されない
- 手動収集を押しても増えない

確認:

- `SCHEDULER_ENABLED` が意図どおりか（`false` なら定期収集は動かない）
- vCenter が有効か（無効 vCenter は収集対象外）
- `GET {BASE_URL}/api/vcenters/{id}/test` が成功するか
- `VCENTER_HTTP_PROXY` が必要な環境で未設定になっていないか（`src/vcenter_event_assistant/collectors/connection.py`）
- ログに `event poll failed` / `perf poll failed` が出ていないか（`src/vcenter_event_assistant/jobs/scheduler.py`）

対処の例:

- vCenter 資格情報・FQDN・ポート・プロトコルを修正する
- プロキシ設定を修正する
- 一時的に `POST {BASE_URL}/api/ingest/run` を実行し、戻り値の件数とログを確認する

#### 本番環境で既存の HTTP 登録を HTTPS に移行する

`APP_ENV=production` では、保存済みの vCenter が HTTP の場合も、接続テストや収集などの vCenter API 接続を拒否する。アップグレード前に「設定 → vCenter」で HTTP の登録を確認し、次の手順で移行する。

1. 対象の接続方式を HTTPS に変更し、実際の TLS ポート（通常は 443）を指定する。
2. 「SSL 証明書を検証（HTTPS のみ）」を有効にする。独自 CA を使う場合は CA バンドルをアプリから読み取れる場所に置き、`VCENTER_CA_BUNDLE` にそのパスを指定する。
3. 保存して接続テストを実行し、成功したら対象の収集結果を確認する。

アップグレード後に HTTP の登録が残っていた場合は、起動ログの `vCenter requires HTTPS in production` に対象 ID と有効・無効の状態が出る。HTTPS の登録で保存済みポートが 1〜65535 の整数でない場合は、`vCenter requires a valid port in production` が出る。アプリは起動を続けるので、設定を修正できる。小数のポートが DB に保存されていて管理画面の一覧を取得できない場合は、管理者権限で `PATCH /api/vcenters/{id}` に正しい `port`（例 `{"port": 443}`）を送る。`{id}` には起動ログの対象 ID を使う。

#### インベントリの関係の収集が進まない

インベントリの収集には、対象の VM、ホスト、クラスタ、データストア、ポートグループを参照できる vCenter の読み取り権限が必要。見える範囲は登録したアカウントの権限に従う。管理対象の件数が前回の成功から半分以下に減った場合は、`inventory_sync_states` の `last_warning` と `last_warning_at` を確認する。

構成の読み取りは `SCHEDULER_ENABLED`、`INVENTORY_SYNC_ENABLED`、`INVENTORY_CONFIG_ENABLED` がすべて真のときに動く。`GET /api/inventory/status` の `config_enabled` と、vCenter ごとの `config_last_success_at`、`config_last_failure_at`、`config_last_error`、`config_last_warning`、`config_deferred_count` で状況を確認できる。差分の保持期間は `INVENTORY_CONFIG_RETENTION_DAYS`（既定 30 日、最小 1 日）で設定する。画面では、設定の vCenter 一覧にある [構成の読み取りの状態](../userguide/summary.md#構成の読み取りの状態) で確認できる。

`INVENTORY_SYNC_TIMEOUT_SECONDS` は vCenter ごとの観測の待ち時間と、収集用の HTTP ソケットのタイムアウトに使う。pyVmomi の制約により、`SmartConnect` の最初の API バージョン探索（`vimServiceVersions.xml` の取得）には HTTP タイムアウトが効かない。

構成と状態の読み取りも `INVENTORY_SYNC_TIMEOUT_SECONDS` の待ち時間に含まれる。構成の読み取りでは、専用スレッドの開始からこの値の 8 割を締め切りとする。状態の読み取りは構成の前に行い、この値の 2 割を取り分とする（[VM とホストの状態の記録](#vm-とホストの状態の記録)）。構成に使える時間は、状態の読み取りにかかった時間だけ減る。構成の要求や切断が長引くと、関係の保存後もスレッド枠を占め続ける。次の関係の収集で「前回の読み取りがまだ実行中です」や「専用スレッドに空きがありません」と記録されることがある。

探索で止まったデーモンスレッドは、呼び出しが戻るまで専用の収集枠を占める。ジョブは観測がタイムアウトすると次の vCenter に進む。前回の読み取りが残っている場合や専用スレッドに空きがない場合は、待たずにその回の失敗として記録する。イベントの取り込みは別のスレッドで動く。アプリの終了時は新しい読み取りの受付を閉じ、実行中のデーモンスレッドの完了を待たずに終了する。

vCenter を順に収集するため、1 回のジョブの読み取り待ち時間は最大で「有効な vCenter の数 × `INVENTORY_SYNC_TIMEOUT_SECONDS`」になり、DB 更新時間が加わる。前のジョブが収集間隔を超えて次回の実行時刻にも動いていると、APScheduler は次の実行を飛ばし、`maximum number of running instances reached` を WARNING で記録する。

#### 構成の差分の記録

- `INVENTORY_CONFIG_ENABLED`（既定 `true`）で、インベントリ収集時にホスト・クラスタ・VM の構成を読み、差分を記録する。動作には `SCHEDULER_ENABLED` と `INVENTORY_SYNC_ENABLED` も必要。無効にしている間は今の構成を保持し、再開時はその値と比較する。
- `INVENTORY_CONFIG_RETENTION_DAYS`（既定 30、最小 1）は構成の差分の保持期間。イベントの保持期間とは独立している。構成の読み取りが無効でも、保持期間を過ぎた差分は定期削除の対象になる。

#### VM とホストの状態の記録

インベントリの収集のたびに、VM のスナップショット（数と最も古い作成日時）・VMware Tools・ハートビート・電源と、ホストの起動時刻・メンテナンスモード・接続の状態を読み、今の値と変化を記録する（Issue #564）。今の値は `inventory_entity_states`、変化は `inventory_entity_state_changes` に入る。ホストの起動時刻が 60 秒以上進んだときは再起動（`kind = reboot`）として記録する。接続の状態は今の値だけを残し、変化の履歴は作らない。記録した値は viewer 以上の API（`GET /api/inventory/entity-states`・`GET /api/inventory/entity-state-changes`・`GET /api/inventory/attention/vms`・`GET /api/inventory/attention/hosts`・`GET /api/inventory/attention/expirations`。[バックエンド開発ガイド](../development/backend.md#27-インベントリ)）で読める。対象ごとの状態の画面は今後の Issue #553 で追加する。

- `INVENTORY_STATE_ENABLED`（既定 `true`）で、状態の読み取りを構成の読み取りとは別に切り替える。動作には `SCHEDULER_ENABLED` と `INVENTORY_SYNC_ENABLED` も必要。構成の読み取りを無効にしていても、状態は読む。無効にしている間は読み取りも保存もせず、今の値と収集の状態（`inventory_sync_states` の `state_*` の列）をそのまま残す。再開すると、残した値と比べる。
- **ハードウェアの状態とセンサー（Issue #561）:** ホストとデータストアの全体の状態（`overallStatus`）を、VM とホストの状態と同じ要求で読み、変化を残す。ホストのセンサー（`runtime.healthSystemRuntime` の数値のセンサーと、メモリ・CPU・ストレージのハードウェアの状態）は、VM とホストの状態と構成を読んだ後に、20 台ずつの別の要求で読む（状態と構成の読み取りを遅らせない）。1 つのセンサーごとに 1 行で、温度や回転数などの読み値は今の値だけを毎回新しくし、変化の行は状態（緑・黄・赤など）が変わったときだけ作る。読み値はメトリクス（時系列）には入れない。
  - `INVENTORY_STATE_SENSORS_ENABLED`（既定 `true`）を `false` にすると、センサーの要求を出さず、センサーの値は前回のまま残す（全体の状態は読む）。センサーの読み取りが重いときに使う。
  - センサーの読み取りは、読み始めから `INVENTORY_SYNC_TIMEOUT_SECONDS` の 2 割まで（かつ同期の締め切りの 95% まで。ホストの時刻や証明書と期限も読むときは、センサーを先に読み、95% までの残りをまだ読んでいない読み取りの数で割った時間までにして、残りを後の読み取りに回す。時刻だけなら残りの半分、証明書と期限も読む既定では 4 分の 1）。超えたら残りのホストは前回の値を引き継ぎ、警告（「センサーの読み取りが上限の時間を超えたため、N 台のホストは前回の値を引き継ぎました（次の回はこれらのホストから読みます）。」）を残す。前回読めた時刻の古いホストから読むので、毎回同じホストが残ることはない（失敗したホストも、試した時刻を覚えて次の回はほかのホストの後に 1 台ずつ読む。そのために上限の残りの 1/4 以上を取っておくので、ほかのホストが上限を使い切る回でも読み直す。最後に失敗してから 1 時間が過ぎたら忘れて普通の順に戻す。覚えるのはプロセスの中だけなので、再起動の後の最初の回は一度だけ先に試す）。この警告が毎回出る場合は、`INVENTORY_SYNC_TIMEOUT_SECONDS` を延ばすか、センサーを無効にする。
  - あるホストを含む要求が失敗したら、1 台ずつ読み直して失敗したホストだけを持ち越し（「センサーを読めなかったホストが N 台あり（型の名前）、前回の値を引き継ぎました（次の回は後に回します）。」）、ほかのホストは読む。1 台ずつの読み直しが続けて 3 台失敗したら、接続の失敗とみなして打ち切る。
  - センサーの読み取りが同期の締め切りまでに終わらない・失敗する・値を正規化できないときも、状態の読み取りは失敗にせず、前回の値を引き継いで警告を残す（「ホストのセンサーの読み取りが時間内に終わらなかったため、前回の値を引き継ぎました。」「ホストのセンサーを読めませんでした（型の名前）。N 台のホストは前回の値を引き継ぎました。」「センサーの値を正規化できなかったホストが N 台あり、前回の値を引き継ぎました。」）。
  - 読み取りのログは `inventory host read vcenter_id=… read=sensors elapsed_seconds=… limit_seconds=… hosts=… read_hosts=… elements=…`（INFO）。`read_hosts` が `hosts` より少なければ読み残しがある。
  - センサーの情報を返さないホスト（物理マシンでも起こる。数値のセンサーが 0 件など）は、`host.sensors` に「情報が無い」と記録し、失敗にも警告にもしない。前回まで値があったホストが 0 件を返したときは、行を消さずに前回の値を残す（API では `carried_over` になる）。
  - センサーやハードウェアの状態の要素が前回（10 件以上）の半分未満に急に減ったホストは、応答の欠けとみなして 1 回だけ前回の値を引き継ぎ、警告（「センサーやハードウェアの状態の要素が前回の半分未満に減ったホストが N 台あり、今回は前回の値を引き継ぎました（次の回も同じなら記録します）。」）を残す。次の回も同じなら、消えた要素として記録する。
  - ハードウェアでないと分かっている種類のセンサー（今は `Software Components`。ソフトウェアの部品の版）は記録せず、`host.sensors` の `non_hardware_sensors` に件数だけを残す。ほかの種類は、vSphere の列挙値に無いもの（`Processors` など）も記録する。除外する種類は、実機で道具の `type_groups` の行（`unlisted`・`excluded` の件数）を見て足す。名前などの制御文字は除いて保存する。
  - 状態の保存は、構成とセンサーの読み取りが終わるか期限になるまで待つ。構成が止まった回は、状態（VM・ホスト・データストア）の反映が最大で同期の締め切り（`INVENTORY_SYNC_TIMEOUT_SECONDS`）まで遅れる。その場合も状態は保存され、センサーは前回の値を引き継いで警告を残す。接続中のホストが無い回は、構成を待たずに保存する。アプリの停止で取り消されたときは、受け取り済みの状態を 4 秒まで保存してから止まる（停止の合計 75 秒の内）。
  - **間隔と締め切りの目安。** 読み取りのスレッドは、構成とセンサーの要求が応答しないと、最悪で `INVENTORY_SYNC_TIMEOUT_SECONDS` の約 1.95 倍まで生き残る（その間、同じ vCenter の次の読み取りは始まらず、「前の読み取りが終わっていない」として失敗に記録される）。`INVENTORY_SYNC_INTERVAL_SECONDS` は `INVENTORY_SYNC_TIMEOUT_SECONDS` の 2 倍以上にする（既定の 600 秒と 300 秒はちょうど 2 倍で、余裕は小さい）。締め切りを延ばすときは間隔も合わせて延ばす。
  - 1 台のホストで 1 回に 20 件を超えるセンサーが消えたときは、変化の行を 1 つの要約（`kind = summary`）にまとめる。新しく現れた要素は今の値の行を足すだけで、変化の行は作らない。要素はキーごとに 1 台 1,000 件までで、超えた分は記録せず警告に件数を出す。
  - 行数の目安は、ホスト 1 台あたりセンサーとハードウェアの数（数十〜数百）に 5 を足した数。100 台 × 200 センサーで約 2 万行。SQLite で 1 回の保存は約 0.4 秒だった（計画書 `docs/plans/2026-12-08-entity-state.md` の 3.7 節）。
  - 実機の件数・時間は、読み取り専用の道具 `uv run python scripts/probe_entity_state.py <vCenter 名> --sensors` で確かめられる（名前や moid は出さず、件数・分布・大きさ・時間だけを出す）。
- **ホストの時刻の差と NTP の設定（Issue #565）:** 接続中のホストごとに、ホストの時刻（`QueryDateTime`）と vCenter の時刻（`CurrentTime`）の差と、NTP の設定（サーバー・`ntpd` のサービスの動作と方針・PTP）を読み、`host.time`・`host.ntp` に記録する。差は往復の時間の中点で補正し、往復の半分を不確かさとして残す。差の数値は毎回新しくするが、変化の行は「しきい値を超えた・戻った」ときだけ作る。NTP の設定は変わったときに変化の行を作る。要注意のホストは `GET /api/inventory/attention/hosts`（時刻の差がしきい値を超えた・NTP のサーバーが無い・NTP のサービスが止まっている。PTP で合わせているホストは NTP の理由に入れない）で読める。
  - `INVENTORY_STATE_TIME_ENABLED`（既定 `true`）を `false` にすると、時刻と NTP の要求を出さず、前回の値を残す。
  - `INVENTORY_STATE_TIME_SKEW_SECONDS`（既定 30、1〜86,400）は、要注意にする時刻の差の秒数。判定は読んだときに行って記録するので、変えた値は次にそのホストを読んだ回から効く。差がこの値に近すぎて、往復の時間による誤差（往復の半分の和。0.005 秒以上）の内にある回は、超えたかを決められないので記録せずに前回の値を引き継ぎ、警告（「時刻の差がしきい値に近く、往復の時間による誤差の内にあるため、しきい値を超えたかを決められなかったホストが N 台あり、前回の値を引き継ぎました。」）を残す。往復が長いだけでは捨てないので、この値を 1 秒などに小さくしても、差がこの値から十分遠いホストは記録される。
  - **権限。** ホストの時刻は System.Read、vCenter の時刻は System.View の権限で読む（関係と構成の読み取りと同じ読み取り権限で足りる）。権限が足りないホストは前回の値を引き継ぎ、警告（「ホストの時刻を読めなかったホストが N 台あり（NoPermission）、前回の値を引き継ぎました（次の回は後に回します）。」）を残す。NTP の設定は読める。
  - **ホストが多いとき。** ホストの時刻は 1 台ごとに 1 回の呼び出しで、まとめられない（実機の 1 台で往復 0.05 秒）。時刻の読み取りは、構成とセンサーの後に読み、上限は `min(読み始めから INVENTORY_SYNC_TIMEOUT_SECONDS の 2 割, 同期の締め切りの 95% まで)`（先に読む読み取り〔センサー・証明書と期限〕は、それぞれ 95% までの残りをまだ読んでいない読み取りの数で割った時間までしか使えない）。既定（300 秒）で関係・状態・構成に 30 秒かかった回は、前の読み取りが上限を使い切っても時刻は 60 秒を使え（前の 3 つの上限はどれも 60 秒で、時刻の番には 95% までの残りが 75 秒ある）、往復 0.05 秒なら約 1,000 台が上限の目安になる。この数は、20 台ごとの前段の要求、ページごと・10 秒ごとの vCenter の時刻の読み直し、前回失敗・遅かったホストが居る回の取り分（ほかのホストは残りの 3/4 まで）を引いていないので、実際にはこれより少ない。読み切れないホストは前回の値を引き継ぎ（「ホストの時刻の読み取りが上限の時間を超えたため、N 台のホストは前回の値を引き継ぎました（次の回はこれらのホストから読みます）。」）、次の回はそのホストから読む。1 台に 5 秒を超えたホストと読めなかったホストは、次の回はほかのホストの後に 1 台ずつ読む（センサーと同じく上限の残りの 1/4 以上を取っておき、最後に失敗してから 1 時間が過ぎたら忘れる）。続けて 3 台失敗したら残りを読まない。
  - **止められない呼び出し。** 応答の無いホストの時刻の問い合わせは途中で止められず、接続の時間切れ（`INVENTORY_SYNC_TIMEOUT_SECONDS`）まで待つ。そのときは、その回の時刻と NTP を前回の値のまま残し、警告（「ホストの時刻と NTP の設定の読み取りが時間内に終わらなかったため、前回の値を引き継ぎました。」）を残す（VM とホストの状態とセンサーは保存する。時刻は最後に読むので巻き添えにならない）。時間切れで問い合わせが失敗として返れば、そのホストは次の回はほかのホストの後に読む。読み取りのスレッドは最悪で `INVENTORY_SYNC_TIMEOUT_SECONDS` の約 2 倍まで残り、それが `INVENTORY_SYNC_INTERVAL_SECONDS` を超えると、次の回は「前回の読み取りがまだ実行中です。」として失敗に記録される（間隔は締め切りの 2 倍以上にする）。毎回出る場合は `INVENTORY_STATE_TIME_ENABLED` を `false` にする。
  - 読み取りのログは `inventory host read vcenter_id=… read=time elapsed_seconds=… limit_seconds=… hosts=… read_hosts=… elements=0`（INFO）。
  - NTP のサーバーの名前は、構成の差分のポートグループ名と同じく viewer 以上の API にだけ返し、LLM には渡さない。
  - 実機の差と時間は、読み取り専用の道具 `uv run python scripts/probe_entity_state.py <vCenter 名> --once --time` で確かめられる（名前・moid・NTP サーバーの名前は出さず、差の分布・往復の最大・NTP サーバーの数と動作の分布・時間だけを出す）。
- **証明書とライセンスの期限（Issue #565 の 2 つ目）:** 接続中のホストの証明書の期限（`certificateInfo` の `notAfter` と、vCenter が判定した `status`）、vCenter のライセンスの割り当て（ライセンスの名前・エディション・評価版か・割り当て先・期限）、vCenter の TLS の証明書の期限を読み、`host.certificate`・`vcenter.license`・`vcenter.licenses`・`vcenter.certificate` に記録する。ライセンスと vCenter の証明書は、moid が `ServiceInstance` の vCenter 単位の対象に付く。期限が近い・切れたものは `GET /api/inventory/attention/expirations`（すべての vCenter、期限の近い順）で読める。期限までの日数は記録せず、API の要求のたびに今の時刻で判定する。一覧に入れるかは期限と日数だけで決め、vCenter が判定した `status` は使わない（vCenter が `expiring` と言っていても、残りが日数より長ければ出ない）。ただし `notAfter` の無いホストの証明書で `status` が `expired`・`expiring` のものは、期限を不明として一覧の先頭に出す。変化の行は、期限の時刻や `status` が変わった（証明書を更新した・割り当てを変えた）ときだけ作る。
  - `INVENTORY_STATE_EXPIRY_ENABLED`（既定 `true`）を `false` にすると、3 つの読み取りをせず、前回の値を残す（期限の一覧は残した値で判定し続ける）。
  - `INVENTORY_STATE_EXPIRY_WARN_DAYS`（既定 30、1〜3,650）は、期限まで残りこの日数以内を「期限が近い」にする日数。判定は要求のたびに行うので、変えた値はすぐに効く。API の `days` で 1 回だけ変えられる。
  - **権限。** ホストの証明書は Certificate.Manage の権限が要る（読み取り専用のロールには無い見込み）。無いホストは前回の値を引き継ぎ、警告（「証明書（certificateInfo）を読めなかったホストが N 台あり、前回の値を引き継ぎました（読むには Certificate.Manage の権限が要ります）。」）を残す。ライセンスの割り当ては System.View で読む。vCenter の TLS の証明書は、今の接続の相手の証明書を読むので権限は要らない。**TLS を終端する逆プロキシや負荷分散装置を通して vCenter を登録していると、読んだ証明書は vCenter のものではなく、その装置の証明書になる**（期限の一覧の `vcenter_certificate` は、その装置の期限を示す）。
  - **読む順と時間。** センサー → ホストの証明書 → ライセンスと vCenter の証明書 → ホストの時刻の順に読み、95% までの残りを、まだ読んでいない読み取りの数で等分した時間も上限にする（4 つとも有効なら、センサーは残りの 4 分の 1 まで）。ホストの証明書はセンサーと同じく 20 台ずつ（1 ページで 2 つの要求）。ライセンスの読み取りは vCenter ごとに 3 つの呼び出し（`licenseAssignmentManager` の読み取り・`QueryAssignedLicenses`・未割り当ての数のための `licenses` の読み取り）で、どれも途中で止められないが、ホストの台数に依らない。読み取りのログは `read=certificate`・`read=vcenter`。
  - **失敗。** ライセンスの問い合わせが失敗したら、ライセンスの値は前回のまま残して警告（「ライセンスの割り当てを読めませんでした（型の名前）。前回の値を引き継ぎました。」）を残す。割り当てが 0 件で返った回は、1 回目は割り当ての行を残して警告（「ライセンスの割り当てが 0 件で返ったため、今回は前回の値を引き継ぎました（次の回も 0 件なら割り当ての記録を消します）。」）を残し、次の回も 0 件なら割り当ての行を消す（間に読めなかった回が挟まっても数え直さない）。`expirationDate` が無く残りの時間（`expirationHours`・`expirationMinutes`）だけのライセンスは、期限を読めなかったものとして数え、警告（「期限を読めなかったライセンスの割り当てが N 件ありました（期限の一覧には出ません）。」）を残す。vCenter の TLS の証明書を読めなかった回も警告（「vCenter の TLS の証明書を読めませんでした。前回の値を引き継ぎました。」）を残す。どれも状態の読み取りは失敗にしない。
  - **保存しないもの。** ライセンスキー・ライセンスのラベル・証明書の subject と issuer は保存せず、API にも返さない。割り当ては 1 vCenter あたり 5,000 件まで記録する（超えた件数は警告に出す）。
  - 実機の件数と時間は、読み取り専用の道具 `uv run python scripts/probe_entity_state.py <vCenter 名> --once --expirations` で確かめられる（名前・moid・ホスト名・ライセンスキー・ライセンスの名前は出さず、台数・残りの日数の分布・`status` の分布・割り当ての件数・`properties` のキーの名前・時間だけを出す）。評価版の判定を確かめるため、`editionKey` の分布（`eval` と一致・それ以外・`eval` を含むの件数）、`properties` のキーごとの値の型の名前と、割り当て（`assignment`）・ライセンス（`license`）のどちらの側にあるか、`Evaluation` の真偽の件数も出す（`editionKey` と `properties` の値そのものは出さない）。出力の形の例（件数と型は仮の値）:

    ```text
    read1 license edition eval=0 other=2 contains_eval=0
    read1 license property name=Evaluation types=bool sides=license
    read1 license property name=expirationDate types=datetime sides=license
    read1 license property_evaluation true=0 false=2 other_types=-
    ```
- `INVENTORY_STATE_SNAPSHOT_AGE_DAYS`（既定 7、最小 1）は、要注意の VM の一覧（`GET /api/inventory/attention/vms` の `snapshot_old`）で、最も古いスナップショットがこの日数より前に作られた VM を拾う日数。既定はイベントの保持日数の既定と同じで、作成のイベントが消えた後も残っているスナップショットを見つけるためのもの。判定は API の要求のたびに行い、記録の内容は変えない。
- `INVENTORY_STATE_RETENTION_DAYS`（既定 30、最小 1）は状態の変化の履歴の保持期間。すべての種類の状態に同じ日数を使う。今の状態は日数では消さず、対象が見えなくなったときと vCenter の削除で消える。状態の読み取りが無効でも、保持期間を過ぎた変化は定期削除の対象になる。
- **読み取りの順序と締め切り:** 関係の読み取りの直後に、同じ専用スレッドと接続で状態を読み、その後に構成を読む。状態の取り分は `INVENTORY_SYNC_TIMEOUT_SECONDS` の 2 割（既定 300 秒なら 60 秒）。構成の読み取りが締め切りまで続いても、状態はその前に読み終えている。
  - 取り分は、1,000 件ごとのページの間でだけ確かめる。取り分を過ぎてページの間で打ち切った回は、途中までの観測なので状態の失敗（「状態の読み取りがタイムアウトしました。」）として記録する。
  - 取り分を超えても、構成の締め切り（スレッドの開始から 8 割）の内に読み終えた結果は捨てずに保存し、警告（`state_last_warning` の「状態の読み取りに N 秒かかりました（取り分は M 秒）。」）を残す。構成の締め切りを過ぎて読み終えた回は、状態の失敗として記録する。
  - 構成の締め切りは変わらないので、構成に使える時間は、状態の読み取りにかかった時間だけ減る。状態の要求が応答しないまま止まると、その回の構成も時間切れになる（同じスレッドで順に読むため）。
  - 読み取りのたびに、かかった秒数と取り分と件数をログ（INFO）に残す: `inventory state read vcenter_id=… elapsed_seconds=0.2 share_seconds=60.0 vms=22 hosts=1`。失敗した回は `inventory state read failed vcenter_id=… elapsed_seconds=… share_seconds=… error=<例外の型>`。
- **失敗の記録:** 状態の失敗は `state_last_failure_at`・`state_last_error` だけに残る。関係の読み取り自体が失敗した回（接続の失敗など）は、状態も読めていないので同じ文言を状態の列にも残す。状態の失敗は、関係と構成の保存（記録）を変えない。読み取りが 0 件だったのに、同じ回の関係の読み取りで VM かホストが見えていた場合は、今の値を消さないように失敗（「状態の読み取り結果を受け取れませんでした。」）として扱う。一部の VM・ホストだけが状態の応答に無かった場合（関係と状態は別の要求なので、その間に増減した対象など）は、行を消さずに前の値を持ち越し、件数を警告に残す。ホストの接続の状態だけは、読めなかったものとして消す。収集の状態は `GET /api/inventory/status` の `state_enabled` と、vCenter ごとの `state_last_success_at`・`state_last_failure_at`・`state_last_error`・`state_last_warning`・`state_object_count` で確認できる。画面では、設定の vCenter 一覧にある [状態の読み取りの状態](../userguide/summary.md#状態の読み取りの状態) で確認できる。
- **値の扱い:** ハートビートの値は `{"status": …, "reason": …}`、Tools の値は `{"running": …, "version": …, "reason": …}` の形で、`reason` は常にある（理由が無ければ null）。vCenter が値を返さなかった欄は null にし、`reason` を `not_reported` にする。電源が切れた VM のハートビートと Tools の動作は、vCenter の返す値（`gray`・`guestToolsNotRunning`）や読めたかどうかに関わらず null にし、`reason` を `powered_off` にする。Tools の版は読めた値をそのまま記録する。`suspended` の VM は電源が切れたとはみなさない（ハートビートは `gray` のまま記録される）。vCenter と接続していない VM とホストは、前の値を持ち越す（ホストの接続の状態だけは読めた値を記録する）。権限などで読めなかった値（missingSet）も持ち越す。テンプレートは対象にしない。スナップショットの名前と説明は保存しない。
- **権限と負荷:** 関係と構成の読み取りと同じく、対象の VM とホストを参照できる読み取り権限で足り、追加の権限は要らない。見える範囲は登録したアカウントの権限に従う。要求は 1 回の `RetrievePropertiesEx`（1,000 件ごとのページ）で、検証用の vCenter（ホスト 1 台・VM 22 台）では 1 回 0.15〜0.18 秒、応答は約 18 KB だった。今の値は VM 1 台あたり 4 行、ホスト 1 台あたり 3 行。変化の行は値が変わったときだけ増える。スナップショットの変化は観測の間（インベントリの収集の間隔）の数の差なので、バックアップ製品が毎晩スナップショットを作って消す環境では、スナップショットが収集の間隔より長く残った夜に、VM ごとに 2 行（作成で数が増えた行と、削除で減った行）増える。収集の間に作って消したスナップショットは記録に残らない。

#### ホストごとのデータストアのマウントの状態の記録

ホストごとに、データストア（VMFS と NFS）のマウントの状態を読み、今の値と変化を記録する（Issue #562 の PR E1。[計画書の 2.9](../plans/2026-12-08-storage-paths.md)）。今の値と変化は VM とホストの状態と同じ表（`inventory_entity_states`・`inventory_entity_state_changes`）に、キー `storage.mount`（`moid` はホスト、要素はデータストアの moid）で入る。収集の状態は別の表 `inventory_storage_sync_states` の `mount_*` の列に入る。記録した値は viewer 以上の `GET /api/inventory/entity-states`・`GET /api/inventory/entity-state-changes` に `key=storage.mount` を付けて読める（`key` を省くと返さない）。画面は今後の PR（計画書の F1）で追加する。

- **設定。** `STORAGE_MOUNT_ENABLED`（既定 `true`）で切り替え、`STORAGE_MOUNT_INTERVAL_SECONDS`（既定 300、最小 60）で間隔を変える。動作には `SCHEDULER_ENABLED` と `INVENTORY_SYNC_ENABLED` も必要（VM とホストの状態の `INVENTORY_STATE_ENABLED` とは独立）。無効にしている間は読み取りも保存もせず、今の値と収集の状態をそのまま残す。
- **ジョブ。** `storage_mount_sync`（600 秒のインベントリの同期とは別のジョブ）。読み取りはジョブ専用のスレッドで、インベントリの同期と vCenter ごとのロックを取り合わずに行い、保存のトランザクションのときだけロックを取る。600 秒の同期が読んでいる間は保存がその終わりを待つので、記録は最長で同期の 1 回分（`INVENTORY_SYNC_TIMEOUT_SECONDS` まで）遅れる。vCenter ごとに、5 分（間隔）に 1 組のログインとログアウトが増える（同期とは別の接続）。読み取りの上限と HTTP のタイムアウトは `min(INVENTORY_SYNC_TIMEOUT_SECONDS, STORAGE_MOUNT_INTERVAL_SECONDS)`。上限を過ぎたら「読み取りがタイムアウトしました。」として失敗に記録し、途中までの結果は保存しない。応答の無い要求は接続の時間切れまで返らないので、前の回のスレッドが生きている間は次の回を始めず「前回の読み取りがまだ実行中です。」として記録する。アプリの停止では新しい読み取りを始めず、実行中の 1 回は待たずに捨てる（停止の合計 75 秒は増えない）。
- **読むもの。** データストアの `summary.type`・`summary.accessible`・`host`（マウントしているホストの一覧と `mountInfo`）と、ホストの `name`・`runtime.connectionState` を、1 つの `RetrievePropertiesEx`（1,000 件ごとのページ）で読む。ホストごとの呼び出しにはしない。応答はマウントの数（データストアの数 × 平均のホストの数）に比例する。
- **共有とローカルの食い違い（PR E3）。** LUN の要素は、ホストの側では `ScsiDisk.localDisk`、データストアと LUN の対応（`storage_mapping_sync`）の側では `VmfsVolume.local` で、共有（修飾なし）かローカル（ホストで修飾）かを決める。この回に full で読んだ LUN のうち、開いている対応と判定が食い違うもの（ホストはローカルでデータストアは共有、またはその逆）を、ホストごとの LUN を単位に数え（同じ LUN を 2 台のホストが食い違えて見たら 2）、警告（「共有かローカルかの判定が、データストアの対応と食い違う LUN が、ホストごとに数えて N 個あります（…）。」）に件数だけを残す。ホストの `localDisk` が None（分からない）の LUN は数えない（毎回の警告にしない）。データストアの側の `local` が None のときは、対応の表に要素（None は共有として修飾なし）しか残らないので区別できず、ホストが `localDisk` を真と返す LUN では、full を読むたびに数える（コードを読んで確かめた。実機では起きるか確かめていない）。食い違う LUN は、デバイスからデータストアを引く照会（PR D）で結びつかない。検証用の実機ではローカルの LUN 1 つで一致した。共有の LUN と、食い違いが実際に起きる環境は確かめていない。数えるのは `naa.`・`eui.` の LUN だけ（ほかの接頭辞は両方の側で常に修飾する）。
- **量と時間（測った値。PR E3）。** `scripts/measure_storage_paths.py` が、合成のホスト（LUN 1 つにパス 4 本。LUN の `operational` はパスに合わせ、全部 dead なら `lostCommunication`、一部なら `degraded`。この対応は道具の作りで、実機の ESXi が 1 本だけ落ちたときに何を返すかは確かめていない）を返す読み取りに差し替えて、本体の `sync_storage_paths_once` を回し、段ごとの秒数と行の数（パスと LUN の変化の行は分けて）を JSON で出す（vCenter にはつながない。読み取りの時間は含まない。作業ツリーの `.env` は読まない）。手順: `uv run python scripts/measure_storage_paths.py --hosts 500 --paths 16 100 400 800`（使い捨ての SQLite を一時ディレクトリに作って消す。イベント 20,000 件のうち 1% が PDL・APD。データストアの対応に共有の LUN 全部とホストごとのローカルのデバイス 1 つを入れ、共有とローカルの食い違いの照会も測る）。段は、初めての full、変化の無い light、50 台でパス 1 本ずつが落ちて戻る回、期限の来た full、全ホストの全パスが一斉に落ちる回（ファブリックの障害を模す）、その次の回（再起動の直後として回し、変化の行から要求を作り直す）とその後に要求を読み切るまでの回、一斉に戻る回と読み切るまでの回、半数のホストが消える回、保持期間の削除。下の表は、2026-12-10 に開発機（macOS、SQLite）で、PR E3 のレビューの直しを入れたコードで 1 回流した値である。同じ段でも回によって大きく揺れる（500 × 800 の全パスが落ちる回は、前の回では 81 秒、この回は 29 秒。変化の無い light も同じ回の中で 14〜22 秒）ので、目安として読む:

    | ホスト × パス | 今の値の行 | 初めての full（500 台） | 変化の無い light（500 台） | 保存済みのハッシュの全件の読み込み | PDL・APD のイベントの問い合わせ | 共有とローカルの食い違いの照会 | 全パスが落ちる回（変化の行。うち LUN） | 再起動の直後の回（変化の行から要求を戻す照会） | その後に要求を読む回（1 回 50 台） | 全ホストの full が済むまで | 保持期間の削除 |
    |---|---|---|---|---|---|---|---|---|---|---|---|
    | 500 × 16 | 10,000 | 0.2 秒 | 0.2 秒 | 0.03 秒以内 | 0.01 秒未満 | 0.01 秒未満 | 0.5 秒（8,200 行。うち 200） | 0.3 秒（0.01 秒未満） | 0.2〜0.3 秒 | 10 回 | 0.1 秒（20,200 行） |
    | 500 × 100 | 62,500 | 1.2 秒 | 1.5 秒 | 0.2 秒以内 | 0.01 秒未満 | 0.05 秒以内 | 3.3 秒（51,250 行。うち 1,250） | 1.6 秒（0.03 秒） | 1.4〜1.7 秒 | 10 回 | 1.1 秒（125,200 行） |
    | 500 × 400 | 250,000 | 6.2 秒 | 6.2 秒 | 1.1 秒以内 | 0.05 秒以内 | 0.5 秒以内 | 22 秒（205,000 行。うち 5,000） | 12 秒（0.2 秒） | 6.3〜9.9 秒 | 10 回 | 6.8 秒（500,200 行） |
    | 500 × 800 | 500,000 | 21 秒 | 22 秒 | 2.4 秒以内 | 0.04 秒以内 | 0.8 秒以内 | **29 秒**（保存 28 秒。410,000 行。うち 10,000） | 14 秒（0.3 秒） | 13〜25 秒 | 10 回 | 14 秒（1,000,200 行） |

    - **全パスが落ちる回。** 500 台の light の変化（パスの変化の行 40 万行）はその回に全部記録し、full は上限の 50 台だけ読んだ（LUN の変化の行は、読んだ 50 台分の 1 万行）。上限を入れる前のコードでは、同じ段（full 500 台と light の変化 450 台を同じ回に保存）が 121 秒（保存 117 秒）、入れた後の前の回が 81 秒（保存 76 秒）、この回が 29 秒（保存 28 秒）だった。読み取りの時間（vCenter の応答）は含まない。読み取りは時間切れ（既定 300 秒）で打ち切られ、そのあとに保存するので、合わせて間隔を超えるかは測っていない（読み取りは 50 台に 1 台 1〜3 秒の仮定で 50〜150 秒）。
    - **再起動の直後の回。** プロセスの中の記録を消して回すと、変化の行から、変化のあとに full を読めていない 450 台を要求に戻し、上限の 50 台と期限の来た 43 台の合わせて 93 台を読んだ。戻すための照会（`_unread_changes`）は 500 × 800 で 0.3 秒だった（`full_interval` の内の変化の行の 41 万行を引く）。
    - **全ホストの full が済むまで。** 落ちた回から、残りの 450 台を 1 回 50 台ずつ読み（途中の 1 回は期限の来た full が 43 台重なり、93 台を読んだ）、どの規模でも 10 回目（落ちた回を含む。間隔 5 分で約 45 分後）にまだ読んでいない要求が 0 台になった。再起動を挟んでも回数は同じだった。最後に読まれたホストの LUN の状態（`operational` など）は、その分（最長で約 45 分）遅れて記録される。パスの状態は落ちた回の light で全ホスト分を記録する。一斉に戻る回も同じく 10 回だった（戻る回は窓の中の 2 回目なので、見送りは 0 台）。
    - **ばたつく回。** パス 1 本ずつが落ちて戻る 50 台は、落ちる回・戻る回とも 50 台の full を読んだ（窓の中の 2 回まで）。合成の LUN は縮退（`degraded`）になって戻るので、1 回にパスと LUN の変化の行が 50 行ずつ出た（LUN の行は道具の作りによる値）。
    - **共有とローカルの食い違いの照会。** 合成のデータでは判定が一致するので、食い違いは 0 個だった（数える経路の重さだけを測った）。初めての full（500 台の LUN）で、500 × 800 で 0.8 秒以内。
    - **変化の無い回の重さ。** 時間の大半は保存（`persist_storage_paths`）で、変化の無い light の回でも、読めたパスの行の `verified_at` を全部書き換えるため、パスの本数に比例する（この PR では変えない）。半数のホストが消える回（250 台分の行を消す）は、残りの light を含めて 0.2〜12 秒（規模に比例）。保持期間の削除の秒数は、測る道具の 1 回の `DELETE` で、アプリの定期削除の経路ではない。
- **変化の行の量の目安（PR E3。行の上限は設けない）。** 測った値（LUN の行は、LUN の状態をパスに合わせる合成のデータでの値。実機で LUN の状態がどう変わるかは確かめていない）: パス 1 本が落ちて戻ると、パスの行が 2 行（落ちる回と戻る回に 1 行ずつ）と、その LUN が縮退して戻る行が 2 行。50 台で 1 本ずつなら 1 回にパス 50 行と LUN 50 行。全ホストの全パスが一斉に落ちて戻ると、落ちる回と戻る回にそれぞれ全パスの本数（500 × 800 で 40 万行）と、full を読んだホストの LUN の数（全ホスト分で 500 × 200 = 10 万行。full は数回に分かれる）で、1 回の障害で合わせて約 100 万行（パス 80 万行と LUN 20 万行。保持期間の削除で消した 1,000,200 行と合う）。掛け算で出した値（1 日を通しては流していない）: ジョブは既定で 1 日 288 回なので、パス 1 本が回ごとに変わり続けると 1 本あたり 1 日 288 行（その LUN の行も同じ数）、30 日で 8,640 行。50 台で 1 本ずつなら 1 日 14,400 行（LUN の行を含めると 28,800 行）。行を間引かないのは、一斉の障害の行が障害の記録そのもので、間引くと「どのパスが同じ時刻に落ちたか」が失われるため（2026-12-10 の決定）。行の量は `INVENTORY_STATE_RETENTION_DAYS`（既定 30 日）で調整する。障害の多い大きな環境で DB が大きくなるときは、この日数を短くする（すべての種類の状態の変化に同じ日数が効く）。
- **量と時間（測っていない値）。** PostgreSQL での時間。vCenter からの読み取りの時間（light・full の応答の大きさと秒数。見積もりは下の「ホストの多い環境」）。パスの名前が実機の形（FC の WWN・iSCSI の IQN で長い）のときの行の大きさ。LUN 1 つあたりのパスが 4 本でない構成。1 日を通した変化の行の数（上は 1 回の行数からの計算）。
- **値。** `{"datastore_type", "mounted", "accessible", "inaccessible_reason", "access_mode", "mount_failed_reason", "vmknic_active"}`。返らない項目（古い版）は null。列挙に無い値（後の版で足された理由など）はそのまま残し、制御文字を除いて 64 文字で切る。変化の行は `vmknic_active` 以外の 6 つの項目が変わったときだけ作る（`vmknic_active` は今の値だけを新しくする。検証用の実機では、届いている NFS でも偽だった）。TCP の接続の数・VMkernel のポートの名前・マウントのパス・データストアの名前・NFS のサーバーとパスは保存しない。
- **持ち越しと消え方。** 接続していないホスト（接続の状態を読めなかったホストを含む）は、そのホストの値をすべて前のまま残す。読めなかったデータストア（パスが missingSet に入った）と `mountInfo` の無いマウントは、その要素だけを前のまま残し（API では `carried_over`）、警告（「マウントの状態を読めなかったデータストアが N 件あり、前回の値を引き継ぎました。」など）を残す。データストアをホストから外す・データストアを消すと、そのマウントの行を消し、変化の行（`kind = removed`）を書く。vCenter から消えたホストの行は、ほかの状態と同じく消すだけにする。マウントの一覧に出たのにホストの応答に無いホスト（応答の不整合）は、前回の値を残し、台数を警告に残す。ホストは返ったのにデータストアが 0 件の応答（権限の欠けなど）は、前回の行があれば 1 回目はすべて前のまま残して警告（「ホストは返りましたがデータストアが 0 件でした。…」）を残し、2 回続いたら記録する（すべてのマウントが `removed` になる）。ホストが 0 台の応答は、記録が残っていれば失敗（「状態の読み取り結果を受け取れませんでした。」）にして今の値を消さない。vCenter の `instanceUuid` が変わったら、`storage.mount` の行だけを消してやり直す。
- **失敗の記録。** `mount_last_failure_at`・`mount_last_error` だけに残り、文言は例外の型の名前と定型句だけ。インベントリの同期の記録（`inventory_sync_states`）は変えない。収集の状態は `GET /api/inventory/status` の `mount_enabled`・`mount_interval_seconds` と、vCenter ごとの `mount_*` で確認できる。`mount_object_count` は、その回に値を書いたマウントの数で、切断中のホストのマウントは数えない（データストアが 0 件の応答を持ち越した回は前回の数のまま）。
- **ログ。** 成功した回は `storage mount sync vcenter_id=… hosts=… disconnected=… datastores=… unreadable=… inaccessible=… mounts=…`（INFO。`inaccessible` は `summary.accessible` が偽のデータストアの数）、失敗した回は `storage mount sync failed vcenter_id=…: <型の名前>: <定型句>`（WARNING）。名前は出さない。
- **権限。** データストアとホストを参照できる読み取り権限（System.View・System.Read）で足り、インベントリの収集と同じ権限で読める。見える範囲は登録したアカウントの権限に従う。
- **行数の目安。** 今の値はマウント 1 つにつき 1 行（ホスト 100 台 × データストア 20 で 2,000 行）。変化の行は到達が変わったときだけ増える。変化の履歴は `INVENTORY_STATE_RETENTION_DAYS` で消える。
- **実機での確かめ。** アプリのコードの経路で 1 回だけ読んで保存し、件数だけを出すには、アプリの `.env` があるチェックアウトで次を実行する（`<vCenter 名>` は登録名）。アプリを止めるか、試験用の DB で流す（vCenter ごとのロックはプロセスの中だけなので、動いているアプリの定期のジョブと同時に保存すると、片方が失敗として記録されることがある）。

    ```bash
    uv run python - '<vCenter 名>' <<'PY'
    import asyncio, sys
    from sqlalchemy import select
    from vcenter_event_assistant.db.models import VCenter
    from vcenter_event_assistant.db.session import session_scope
    from vcenter_event_assistant.services.storage_mounts import sync_storage_mounts_once
    from vcenter_event_assistant.settings import get_settings
    from vcenter_event_assistant.settings_binding import bind_settings

    async def main() -> None:
        settings = get_settings()
        bind_settings(settings)
        async with session_scope(settings=settings) as session:
            vcenter = await session.scalar(select(VCenter).where(VCenter.name == sys.argv[1]))
        if vcenter is None:
            raise SystemExit("登録された vCenter が見つかりません。")
        print(await sync_storage_mounts_once(settings, vcenter))

    asyncio.run(main())
    PY
    ```

#### データストアと LUN の対応と NFS の接続先の記録

データストア（VMFS）とエクステントのデバイス（LUN）の対応を履歴つきで記録し、NFS のデータストアの接続先を状態として記録する（Issue #562 の PR C。[計画書の 2.3・2.9](../plans/2026-12-08-storage-paths.md)）。対応は新しい表 `inventory_datastore_devices`（開いた時刻 `valid_from` と閉じた時刻 `valid_to`）に、NFS の接続先は状態の表に、キー `storage.nfs`（`moid` はデータストア、要素なし）で入る。収集の状態は `inventory_storage_sync_states` の `mapping_*` の列に入る。PDL のときにデバイスからデータストアをたどる照会（計画書の PR D）の土台で、対応そのものを返す API はまだ無い。

- **設定。** `STORAGE_MAPPING_ENABLED`（既定 `true`）で切り替え、`STORAGE_MAPPING_INTERVAL_SECONDS`（既定 3600、最小 300）で間隔を、`STORAGE_MAPPING_RETENTION_DAYS`（既定 30、最小 1）で閉じた対応を残す日数を変える。動作には `SCHEDULER_ENABLED` と `INVENTORY_SYNC_ENABLED` も必要（マウントの状態の `STORAGE_MOUNT_ENABLED` とは独立）。無効にしている間は読み取りも保存もせず、記録をそのまま残す。
- **ジョブ。** `storage_mapping_sync`（600 秒の同期ともマウントのジョブとも別のジョブ）。読み取りはジョブ専用のスレッドで、vCenter ごとのロックを持たずに行い、保存のトランザクションのときだけロックを取る。マウントのジョブと同じ時刻に走っても、接続と読み取りは別々なので互いを待たない。vCenter ごとに、1 時間（間隔）に 1 組のログインとログアウトが増える。読み取りの上限と HTTP のタイムアウトは `min(INVENTORY_SYNC_TIMEOUT_SECONDS, STORAGE_MAPPING_INTERVAL_SECONDS)`。時間切れ・前の回が実行中・アプリの停止の扱いはマウントのジョブと同じ。
- **読むもの。** データストアの `name`・`summary.type`・`summary.accessible`・`info`・`host` を、1 つの `RetrievePropertiesEx` で読む。VMFS は `info.vmfs.extent[].diskName` と `info.vmfs.local` から対応を、NFS は `info.nas` から接続先を作る。vVol・vSAN などは対象にしない。
- **NFS の接続先を保存する。** `storage.nfs` の値には、NFS のサーバーの名前（`remote_host`。NFS 4.1 は複数の名前 `remote_host_names` も）とエクスポートのパス（`remote_path`）をそのまま入れる（計画書 8.3 の N3）。ほかに `type`・`security_type`・`protocol_endpoint`・同じサーバーをまとめる鍵 `server_key` を入れる。NFS の利用者名（`userName`）は保存しない。値が 4,096 バイトを超えたら、パスと複数の名前を省いた要約にする。接続先は viewer 以上の `GET /api/inventory/entity-states`・`GET /api/inventory/entity-state-changes` に `key=storage.nfs` を付けて読める（`key` を省くと返さない）。チャット・ダイジェスト（LLM）と調査資料の出力には渡さない。
- **持ち越しと閉じ方。** 対応は、観測に無くなった対応だけを閉じる。読めなかったデータストア（パスが missingSet に入った）、届かないデータストア（`summary.accessible` が偽）、`info.vmfs` の無い VMFS、マウントしているホストが分からずローカルの形のデバイスの要素を作れなかった VMFS は、対応を閉じずに持ち越し、警告（「対応を読めなかったか届かないデータストアが N 件あり、前回の対応を引き継ぎました。」）を残す。APD や PDL の最中に対応が閉じると、その時点の照会ができなくなるためである。データストアが vCenter から消えたら、その対応を閉じ、`storage.nfs` の行を消す。前回の対応があるのに VMFS が 0 件（データストアが 0 件を含む）、または前回の接続先があるのにデータストアが 0 件の応答（権限の欠けなど）は、1 回目はすべて持ち越して警告を残し、2 回続いたら記録する。vCenter の `instanceUuid` が変わったら、開いている対応をすべて閉じ、`storage.nfs` の行を消してやり直す。
- **警告に残すもの。** 形の違うデバイス ID（区画の番号つき・既知でない接頭辞）の件数、空のデバイス ID の件数、マウントしているホストが無く要素を作れないエクステントの件数、接続先を読めなかった NFS の件数。
- **失敗の記録。** `mapping_last_failure_at`・`mapping_last_error` だけに残り、文言は例外の型の名前と定型句だけ。収集の状態は `GET /api/inventory/status` の `mapping_enabled`・`mapping_interval_seconds` と、vCenter ごとの `mapping_*` で確認できる。`mapping_object_count` は開いている対応の行の数。
- **ログ。** 成功した回は `storage mapping sync vcenter_id=… datastores=… vmfs=… nfs=… carried=… devices=…`（INFO）、失敗した回は `storage mapping sync failed vcenter_id=…: <型の名前>: <定型句>`（WARNING）。データストアの名前・デバイス ID・NFS の接続先は出さない。
- **権限。** データストアを参照できる読み取り権限（System.View・System.Read）で足り、インベントリの収集と同じ権限で読める。見える範囲は登録したアカウントの権限に従う。
- **行数の目安。** 共有の LUN はデータストアのエクステント 1 つにつき 1 行、ローカルの形のデバイス（`t10.`・`mpx.` など）はマウントしているホストごとに 1 行。行は対応が変わったときだけ増え、閉じた行は保持期間を過ぎたら定期削除（`purge_metrics`）で消える。
- **PDL の照会（PR D）。** 記録した対応から、デバイス ID と時刻で、その時点にデバイスが載っていたデータストアと、それを使う VM を引ける（`GET /api/inventory/storage/device-lookup`。[API の仕様](../development/backend.md)）。記録を始める前の時刻と、`STORAGE_MAPPING_RETENTION_DAYS` より前の時刻は `not_recorded` になる（閉じた対応が消えているため）。保持期間を延ばすと、さかのぼれる期間も延びる。対応の変化は最大で `STORAGE_MAPPING_INTERVAL_SECONDS`（既定 3600 秒）遅れて記録され、検知の時刻は vCenter の時計である。遅れは両側に出る: データストアの構成を変えた直後の時刻では前の対応が返ることがあり、検知の直前に作った・エクステントを足したデバイスは `unknown_device` になることがある。ジョブが止まっている・失敗し続けている時刻（最後の成功から間隔の 2 倍を超えた時刻）は `stale` になる。
- **影響範囲の LUN（PR G）。** タイムラインの影響範囲の欄で、データストア・ホスト・VM が起点のときに、その時点で載っている LUN を出す（`GET /api/inventory/impact` の `luns`。[API の仕様](../development/backend.md)）。PDL の照会と同じく、記録を始める前・保持期間より前の時刻は「記録されていません」、ジョブが止まっている時刻は「その後の変化は反映していません」と出る。
- **実機での確かめ。** アプリのコードの経路で 1 回だけ読んで保存し、件数だけを出すには、アプリの `.env` があるチェックアウトで次を実行する。アプリを止めるか、試験用の DB で流す（vCenter ごとのロックはプロセスの中だけなので、動いているアプリの定期のジョブと同時に保存すると、片方が失敗として記録されることがある）。出すのは件数と、`storage.nfs` の値の項目の名前だけで、名前・デバイス ID・接続先は出さない。

    ```bash
    uv run python - '<vCenter 名>' <<'PY'
    import asyncio, sys
    from sqlalchemy import select
    from vcenter_event_assistant.db.models import VCenter
    from vcenter_event_assistant.db.session import session_scope
    from vcenter_event_assistant.services.storage_mapping import mapping_summary, sync_storage_mapping_once
    from vcenter_event_assistant.settings import get_settings
    from vcenter_event_assistant.settings_binding import bind_settings

    async def main() -> None:
        settings = get_settings()
        bind_settings(settings)
        async with session_scope(settings=settings) as session:
            vcenter = await session.scalar(select(VCenter).where(VCenter.name == sys.argv[1]))
        if vcenter is None:
            raise SystemExit("登録された vCenter が見つかりません。")
        print(await sync_storage_mapping_once(settings, vcenter))
        async with session_scope(settings=settings) as session:
            print(await mapping_summary(session, vcenter.id))

    asyncio.run(main())
    PY
    ```

#### LUN とパスの今の値と変化の記録

ホストごとに、LUN（SCSI のディスク）とパスの状態を読み、今の値と変化を記録する（Issue #562 の PR E2a。[計画書の 2.5](../plans/2026-12-08-storage-paths.md)）。今の値と変化は状態の表に、キー `storage.path`（`moid` はホスト、要素はパスの名前）と `storage.lun`（`moid` はホスト、要素はデバイス ID）で入る。収集の状態は `inventory_storage_sync_states` の `paths_*` の列に入る。**既定で無効**で、記録した値を返す API と画面は後続の PR（計画書の F2）で足す。

- **設定。** `STORAGE_PATHS_ENABLED`（既定 `false`）で切り替える。動くのは `SCHEDULER_ENABLED`・`INVENTORY_SYNC_ENABLED`・`STORAGE_PATHS_ENABLED` がすべて `true` のとき（マウント・対応のジョブとは独立）。`STORAGE_PATHS_INTERVAL_SECONDS`（既定 300、最小 60）でジョブの間隔を、`STORAGE_PATHS_FULL_INTERVAL_SECONDS`（既定 3600、最小 300）でホストごとに読み直す間隔を変える。無効にしている間は読み取りも保存もせず、記録をそのまま残す。
- **読み方。** ジョブは間隔ごとに、ホストの一覧（`name`・`runtime.connectionState`・`runtime.inMaintenanceMode`）を 1 つの要求で読み、初めてのホストと、最後に読んでから `STORAGE_PATHS_FULL_INTERVAL_SECONDS` を過ぎたホストだけ、`config.storageDevice.scsiLun`・`multipathInfo` を 1 台ずつ読む（full。アダプタの一覧 `hostBusAdapter` は使わないので読まない）。時期の判定にはジョブの間隔の半分の余裕を持たせるので、各ホストは full の間隔に最も近いジョブの回で読まれる（既定ではちょうど 60 分ごと）。full を読んだことのある読めるホストの `config.multipathState` を 20 台ずつ読む（light。PR E2b。下の「light」）。1 回の読み取りは次の順に進む（レビューの S1 で改めた）。(a) 初めてのホスト・期限の来たホスト・前の回から持ち越した full の要求と PDL・APD のイベントのホスト・読めないことが続くホスト（読み直しの間隔が過ぎたもの）の full（E2a の並びと時間の上限・余裕・再試行の規則のまま）、(b) 残りの時間の半分までで light（(a) に並んだホストは除く）、(c) この回の light が頼んだ full（残りの時間）。(a) は light より前に済むので、light の 1 要求が HTTP のタイムアウトまで返らなくても、(a) の full は飢えない。(b) の半分の上限は新しい要求を始めないだけで、始まった要求は止められないため、(c) を始められない回もある。そのときは要求を持ち越し、次の回の (a) で、light より前に読む（要求は 1 回分待つだけ）。light で読めたパスの状態は、ジョブの間隔（既定 5 分）の細かさで記録に出る。時間の上限で次の回に回ったホストと、読めないことが続くホスト（下の「ジョブ」）は、さらに遅れる。接続していないホストとメンテナンスモードのホストは読まず、値をそのまま残す。
- **ジョブ。** `storage_paths_sync`。読み取りはジョブ専用のスレッドで、保存のときだけ vCenter ごとのロックを取る（マウントのジョブと同じ）。vCenter ごとに、間隔ごとに 1 組のログインとログアウトが増える。読み取りの上限と HTTP のタイムアウトは `min(INVENTORY_SYNC_TIMEOUT_SECONDS, STORAGE_PATHS_INTERVAL_SECONDS)`。1 台の要求は途中で止められないので、新しいホストの要求は上限の `min(60 秒, 上限の半分)` 前までにだけ始める。間に合わなかったホストは次の回に読み、読めたホストの分は保存する。最後の 1 台の要求が上限を過ぎても返らないときは、それまでに読めたホストの分を保存し、返らなかった 1 台を失敗に数える。前の回が実行中・アプリの停止の扱いはマウントのジョブと同じ（停止の合計 75 秒は増えない）。
- **light（PR E2b）。** light はパスの名前と状態だけを返す（LUN・アダプタは返らない）。名前が保存済みの `storage.path` と一致するパスの `state` を、その回のうちに記録する（変化の行もその時点で作り、`changed_after` は前の値の時刻）。`lun`・`adapter` は今の値を保ち、`storage.lun` は前の値を引き継ぎ、light に返らなかったパスは消さない（消えたことの判定は full だけが行う）。light が状態の変化を見て頼んだ full を同じ回の (c) で読めたときも、light の観測を先に記録してから full を当てる。full が同じ状態を読んでも、変化の行は二重にならない。full が別の状態を読んだら（たとえば light で `dead`、full で `active` に戻っていた）、2 行が時刻の順に残る（light の行の `observed_at` は light を読み終えた時刻、full の行は full を読み終えた時刻）。(a) で full を読むホストは light を読まない。**パスの行の `verified_at` が light で新しくなったときは、パスの `state` だけを確かめた**ことを表す（`lun`・`adapter` と LUN の新しさは、`storage.lun` の行の `verified_at` と `paths_full_read_at` で見る）。次のホストは full を読み直す（この回の (c)。始められなければ次の回の (a)。読めないことが続くホストは、要求があっても読み直しの間隔に従う）。
  - light で状態が変わったホスト。ただし、light の状態の変化で同じホストに頼む full は、最短の間隔の窓（`STORAGE_PATHS_FULL_INTERVAL_SECONDS` の 4 分の 1 と `STORAGE_PATHS_INTERVAL_SECONDS` の大きいほう。既定 15 分）の中で 2 回までにする（PR E3）。1 回落ちて戻っただけなら、落ちた回と戻った回の両方で full を読むので、LUN の状態（`operational` など）は遅れない。3 回目からの変化は窓が明けるまで full を見送り、窓が明けた最初の回に 1 回だけ full を読んで、最後の状態の LUN を確かめる（見送ったまま状態が落ち着いても、full の間隔まで LUN を読まないままにはしない）。パスの変化の行は light で毎回記録する（抑えない）。窓が明けた見送りも要求の上限（下）の内で読むので、上限が埋まっていれば、さらに後の回になる（並びは見送った時刻の古い順。待つあいだに再び変わっても、古いほうの時刻で並べる）。見送った台数は警告（「light で状態が変わったが、最短の間隔の内に 2 回頼んでいたため full を見送ったホストが N 台あります（変化は記録しました。間隔が明けたら full を 1 回読みます。要求の上限で、さらに後の回になることがあります）。」）に残す。窓はホストごとで、ほかのホストの要求は遅らせない。名前の食い違いと PDL・APD のイベントの要求は、窓に関わらず頼む（上限の内で読む。イベントの並びは下）。頼んだ時刻（ホストごとに 2 つまで）・見送り・持ち越しの要求はプロセスの中だけに持つ。再起動の直後の最初の回は、保存済みの `storage.path` の変化の行のうち、最後の full の読み始めより読み取りの時間の上限を超えて後のものがあるホスト（light で変化を記録したあと full を読めていないホスト）を要求に戻すので、見送りと持ち越しの LUN の読み直しは消えない（窓は空から始まる）。プロセスの中の記録は保存が通った回にだけ進めるので、その最初の回が失敗しても（DB のエラーなど）、次の回にもう一度起こし直す。保存が失敗した回も、要求・見送り・窓の回数・再試行の記録は進まず、次の回に同じホストをもう一度読む。
  - **要求で読む full の上限（PR E3）。** light・イベントの要求と、窓が明けた見送りで読む full は、1 回に合わせて 50 台まで（設定ではない固定の値）。前の回から持ち越した要求を要求の古い順に先に読み、その回の light の要求は残りの台数まで読む。超えた分は次の回に持ち越し、台数を警告（「light で頼んだ full のうち、まだ読んでいないホストが N 台あります（要求で読む full は 1 回に 50 台までで、残りは次の回に回します）。」）に残す。初めてのホスト・期限の来たホストには掛けない。PDL・APD のイベントのホストは障害の合図なので、要求の中で先頭に、イベントの時刻（アプリの時刻で頭打ち）の古い順に並べ、持ち越しの要求より先に読む（持ち越しが上限を埋め続けても押し出されない）。イベントのホストも上限の内で読み、50 台を超える（全ホストの APD など）ときは古い順に次の回へ回す。full を読めばそのホストの合図は消える（最後の full の後のイベントだけを数える）ので列は進み、持ち越しの要求も読む。イベントが毎回新しく出続けるホストが 50 台以上あり続けると、light の持ち越しの要求は full の期限まで読まれない（期限の full は上限の外で読むので、そこで LUN を読む。受け入れる）。一斉の障害でも、パスの変化はその回の light で全部記録し、LUN の読み直しだけが数回に分かれる（回数は下の「量と時間」）。50 台の根拠（SQLite、500 × 800、全パスが一斉に落ちた回の保存）: 上限の前は full 500 台（期限の 50 台と要求の 450 台）と light の変化 450 台で 117 秒、上限の後は full 50 台と light の変化 500 台で 76 秒だった（どちらも測った値。117 秒は light の 36 万行の変化の記録を含む）。差から、full の保存は 1 台あたり約 0.1 秒（引き算で出した値で、light の台数も 50 台違うので目安。レビューの直しの後の回では、期限の来た full 450 台と light 50 台の保存が 11.6 秒で、1 台あたり約 0.03 秒だった。上限の前の 117 秒とこの回の 28 秒の差なら約 0.22 秒で、回による揺れを含めて 1 台あたり約 0.03〜0.2 秒の幅がある。どの値でも要求の 50 台の保存は約 2〜11 秒）。要求の 50 台なら、full の保存は約 5 秒、読み取りは 1 台 1〜3 秒の仮定（測っていない）で 50〜150 秒で、時間切れ（既定 300 秒）の内に収まる見積もりである。ただし、この見積もりは要求の 50 台だけのもので、初めてのホスト・期限の来たホストの full は上限の外で同じ回に重なる。
  - light の名前の一覧と保存済みの名前が食い違うホスト（light にだけある名前、light に無い名前）。行は作らず・消さず、full を正とする。full のあとも同じ食い違いが残るホストは、次からは要求せず（full の間隔で読み直す）、台数を警告（「light とパスの名前の一覧が full のあとも食い違うホストが N 台あり、full の間隔で読み直します（両方にあるパスの状態だけを light で記録します）。」）に残す。食い違いの中身が変わったら、もう一度だけ要求する。記録しない LUN（CD-ROM など）のパスは、light の側から除いて比べる。
  - 最後の full より後に、PDL・APD のイベント（障害パターン `pdl`・`apd-timeout`・`apd-repeated` の種類で、ホストを指すもの）が保存されたホスト。イベントの収集には手を入れず、保存済みのイベントの表を `STORAGE_PATHS_FULL_INTERVAL_SECONDS` の分だけさかのぼって読む。イベントの時刻は vCenter・ESXi の時計なので、時計がずれていると、ずれの分だけ full を続けて要求する。今より先（ジョブの間隔の半分を超える）の時刻のイベントは数えない（時計が進んでいるときに毎回 full になるのを防ぐ）。
  light の要求と食い違いの記録はプロセスの中だけに持ち（回数は持たない）、full を読めたとき・ホストが消えた・読めない状態になったとき・vCenter が入れ替わったときに外す。light の読み取りの失敗（要求の失敗・missingSet・時間切れで返らなかった要求）は full の時期と読み直しの間隔には影響させず、台数を警告（「light の読み取りに失敗したホストが N 台ありました（full の時期と読み直しには影響させず、次の回の light の後ろに回します）。」）に残す。light の並びは、ホストごとに最後にパスの状態を読めた時刻（light か full）の古い順で、まだ読んでいないホストが先になる。失敗したホストは最後に失敗した時刻を覚え、次の回の light の後ろに（時刻の古い順に）回す。続けて 3 台失敗した打ち切りや light の時間の上限で要求しなかったホストは、失敗に数えず、台数を警告（「light を読まなかったホストが N 台あり（打ち切り・時間の上限）、次の回に先に読みます。」）に残す。読んだ時刻が進まないので、次の回は前の回に読めたホストより先に読む。1 回に一部のホストしか読めない規模でも、回を重ねれば全ホストを順に読む（たとえば 1 回に 20 台なら、60 台を 3 回で 1 回ずつ）。記録はホストごとに 1 つで、消えた・読めないホストと入れ替わった vCenter の分は外す。時間切れの回も、読めた full・light と、読めなかった台数を保存して警告に残す（ホストの一覧を読めていれば成功として記録する。E2a と同じ）。light の途中で時間切れになっても、読めた light で変化を記録したホストは full の要求を持ち越す。削除・無効にした vCenter の記録は、ジョブの回ごとに外す。比べるために、毎回 vCenter の保存済みの `storage.path` の要素とハッシュを全部読む（ホスト 100 台 × パス 80 本で 8,000 行）。
- **読めないホストの後回し。** full に失敗したホストと、下の「持ち越し」のホストは、初めてのホスト・期限の来たホストのすべてより後ろに並べ、続けての回数に応じて読み直しの間隔を延ばす（ジョブの間隔から倍ずつ、既定で 5・10・20・40・60 分。上限は full の間隔）。読めたとき・インベントリから消えたときに記録を外す。毎回失敗するホストがあっても、健全なホストは期限どおりに読まれる（3 台続けて失敗したら、その回の残りは次の回に回す）。記録はプロセスの中だけに持つので、アプリを再起動した後の最初の回は、失敗の続くホストも「初めてのホスト」として先に並び、その回の健全なホストの読み直しが 1 回分遅れることがある。light の記録（記録しない LUN のパスの名前を含む）もプロセスの中だけなので、再起動の直後は、記録しない LUN（CD-ROM など）のパスが `multipathState` に出る環境では、全ホストが名前の食い違いになり full を 1 回ずつ要求しうる（実機の `multipathState` にそのパスが出るかは確かめていない）。
- **成功と失敗の記録の分け方。** ホストの一覧を読めた回は、full が 1 台も読めなくても（続けての失敗・時間切れ）成功として記録し（`paths_last_success_at` を進める）、読めた分・消えたホストの掃除・時期を保存する。一覧を読めない回（接続の失敗など）だけを失敗（`paths_last_error`）にする。
- **値。** `storage.path` は `{"state", "lun", "adapter"}`（`state` はパスの状態 `active`・`standby`・`dead` など、`lun` は LUN の要素、`adapter` は `vmhba1` などのアダプタ名）。変化の行は `state` が変わったときだけ作る（`adapter` などは今の値だけを新しくする）。`storage.lun` は `{"lun_type", "operational", "policy", "path_count"}` で、どれかが変わったら変化の行を作る。disk 以外の LUN（CD-ROM など）は記録しない。パスや LUN が消えたら `kind = removed` の行を書き、1 回に 20 件を超えて消えたとき（rescan など）は要約の行 1 件にする。
- **パスの名前をそのまま保存する。** パスの名前には、IQN・WWN・ターゲットのアドレスが入る。LLM（チャット・ダイジェスト）・調査資料の出力・通知には渡さない（`tests/test_storage_nfs_not_exported.py` が参照の無いことを確かめる）。ログと警告は件数だけ。
- **持ち越しと消え方。** `config.storageDevice` を読めなかったホスト（missingSet）、`scsiLun` が返ったのに `multipathInfo` が返らなかったホスト、前の行があるのに LUN が 0 件で返ったホストは、前の値を残し（すべてのパスを `removed` にしない）、上の後回しの規則で読み直し、台数を警告（「LUN とパスの情報が返らなかったホストが N 台あり、前回の値を引き継ぎました（間隔を延ばして読み直します）。」）に残す。前の行が無いホストの LUN 0 件は、0 件として記録する（警告にしない）。名前の無いパスは記録せず、数だけを数える（LUN の `path_count` には含める）。vCenter から消えたホストの行は、このジョブが変化の行なしで消す。ホストが 0 台の応答で記録が残っていれば、失敗（「状態の読み取り結果を受け取れませんでした。」）にして消さない。vCenter の `instanceUuid` が変わったら、`storage.path`・`storage.lun` の行を消してやり直す。
- **警告に残すもの。** 比べたパス（または LUN）が 20 以上で、半分以上が変わった回（「ストレージのパスの状態が、比べた N 本のパスのうち M 本で変わりました。」。ファブリックの障害では意図して出る）、上の持ち越し、その回の full の失敗の台数、light の失敗の台数と読まなかった台数、full のあとも名前が食い違うホストの台数、最短の間隔の窓の中で full を見送ったホストの台数、要求で読む full の上限で次に回した台数（まだ読んでいない要求の台数）、共有かローカルかの判定がデータストアの対応と食い違う LUN の数（下の「共有とローカルの食い違い」）、読めないことが続いているホストの台数（「full を読めていないホストが N 台あり、間隔を延ばして読み直します。」。読めるまで毎回残る）、時間の上限などで読めずに次に回した台数。
- **失敗の記録。** `paths_last_failure_at`・`paths_last_error` だけに残り、文言は例外の型の名前と定型句だけ。収集の状態は `GET /api/inventory/status` の `paths_enabled`・`paths_interval_seconds`・`paths_full_interval_seconds` と、vCenter ごとの `paths_*`（`paths_object_count` は保存しているパスの行の数）で確認できる。
- **ログ。** 成功した回は `storage paths sync vcenter_id=… hosts=… due=… read=… carried=… failed=… retrying=… luns=… paths=… complete=… light=… light_failed=… light_skipped=… light_changed=… mismatched=… event_hosts=… requested=… throttled=…`（INFO。`retrying` は読めないことが続いているホストの数、`light_changed` は light で状態を記録して変化のあったホスト、`mismatched` は full のあとも名前が食い違い要求しなかったホスト、`event_hosts` は PDL・APD のイベントで要求したホスト、`requested` はまだ full を読めていない要求の数、`throttled` は最短の間隔の窓の中で full を見送ったホスト）、失敗した回は `storage paths sync failed vcenter_id=…: <型の名前>: <定型句>`（WARNING）。名前・パスの名前・デバイス ID は出さない。
- **権限。** ホストの `config.storageDevice`（`scsiLun`・`multipathInfo`）を読むので、ホストの構成を参照できる読み取り権限（System.View・System.Read）が要る。インベントリの収集と同じアカウントで読める想定だが、実機では確かめていない。見える範囲は登録したアカウントの権限に従う。
- **量の目安（測っていない推測）。** 今の値は、パス 1 本につき 1 行と LUN 1 つにつき 1 行（ホスト 100 台 × LUN 20 × パス 4 本で、パス 8,000 行と LUN 2,000 行）。変化の行は、full の間隔ごとに、状態の変わったパスにつき最大 1 行と、大量に消えたときの要約の行だけ増える（行の上限は設けない。上の「変化の行の量の目安」）。full の 1 台分の応答は、LUN とパスの数に比例する（1 台で数十 KB〜数百 KB の見込み）。変化の履歴は `INVENTORY_STATE_RETENTION_DAYS` で消える。
- **ホストの多い環境（初めてのホスト・期限の来たホストの台数の上限は設けない。要求で読む full だけは上の 50 台まで）。** 1 回に新しい要求を始められるのは、既定で上限 300 秒の 60 秒前までの約 240 秒である。最初の回は全ホストの時期が同じになるので、ホストの多い環境では full が数回に分かれ、以後もその束が毎時くり返す。測ったのは、検証用の実機でホスト 1 台を読んだ 1 回が約 5 秒（ログイン・ホストの一覧・ログアウトを含む）だけで、以下の 1 台あたり 1〜3 秒は測っていない仮定である。ホスト 100 台なら 100〜300 秒で、1〜2 回（5〜10 分）で 1 周する。500 台なら 500〜1,500 秒で、3〜7 回（15〜35 分）で 1 周し、どちらも full の間隔（60 分）に収まる。1 台あたり 10 秒かかる環境では、500 台の 1 周が約 21 回（約 105 分）になり、各ホストの full の間隔はその分延びる。上限を設けない理由: 要求はホスト 1 台ずつ順に送るので、vCenter にかかるのは常に 1 つの要求で、束になっても同時の負荷は増えない。1 回あたりの台数に上限（たとえば 20 台）を設けると、1 時間に読めるのは 240 台までになり、500 台では 1 周が約 125 分に延びる（full の間隔を守れない）。1 周が full の間隔を超える環境では、`STORAGE_PATHS_FULL_INTERVAL_SECONDS` を 1 周の時間より長くする。
- **実機での確かめ。** アプリのコードの経路で 1 回だけ読んで保存し、件数と分布だけを出すには、アプリの `.env` があるチェックアウトで次を実行する。`sync_storage_paths_once` は `STORAGE_PATHS_ENABLED` を見ない（呼べば読む）。アプリを止めるか、試験用の DB で流す。出すのはホストの台数（読めないことが続く台数 `retrying_hosts` を含む）、LUN とパスの数（名前の無いパスの数 `unnamed_paths` を含む）、パスの状態の分布、パスの名前の形（`runtime`〔`vmhbaN:C:T:L`〕、`fc`・`iqn`・`sas`・`naa` などの接頭辞、`other`）の分布だけで、名前そのものは出さない。

    ```bash
    uv run python - '<vCenter 名>' <<'PY'
    import asyncio, sys
    from sqlalchemy import select
    from vcenter_event_assistant.db.models import VCenter
    from vcenter_event_assistant.db.session import session_scope
    from vcenter_event_assistant.services.storage_paths import sync_storage_paths_once
    from vcenter_event_assistant.settings import get_settings
    from vcenter_event_assistant.settings_binding import bind_settings

    async def main() -> None:
        settings = get_settings()
        bind_settings(settings)
        async with session_scope(settings=settings) as session:
            vcenter = await session.scalar(select(VCenter).where(VCenter.name == sys.argv[1]))
        if vcenter is None:
            raise SystemExit("登録された vCenter が見つかりません。")
        print(await sync_storage_paths_once(settings, vcenter))

    asyncio.run(main())
    PY
    ```

- **有効にする前に前提を確かめる手順（PR E2b）。** light は「`config.multipathState` のパスの名前が、full（`multipathInfo`）のパスの名前と同じ」ことを前提にする。環境ごとに、有効にする前に `compare_light_and_full` で確かめる。1 台のホストの light と full を読み比べ、件数だけを返す（名前・moid・デバイス ID は出さない。保存はしない）。上と同じ準備で、`print(...)` の行を次に替える（`host_moid=` でホストを指定できる。省くと最初の読めるホスト）。

    ```python
    from vcenter_event_assistant.services.storage_paths import compare_light_and_full
    print(await asyncio.to_thread(compare_light_and_full, vcenter, settings))
    ```

    合格の条件: `light == "ok"` かつ `full == "ok"`、`light_only == 0` かつ `full_only == 0`、`light_unnamed == 0`。`state_differs` は読み取りの間に状態が変わったときだけ 0 でない。`full_non_disk_paths` は参考の値（full の側の、記録しない LUN のパスの数。ジョブはこれらのパスを比べない）。満たさない環境では、ジョブは名前の食い違うホストに full を 1 回要求した後は full の間隔で読む（両方にある名前の状態だけを light で記録する）。確かめたのは検証用の実機のホスト 1 台・パス 1 本の環境だけで、マルチパス・FC・iSCSI では確かめていない。

#### PDL・APD のイベントを実機で確認する

構成の読み取りを調べる `scripts/probe_inventory_config.py` と同じく、アプリの `.env` があるチェックアウトをカレントディレクトリにして実行する。`<worktree>` はスクリプトを含む作業ツリーのパス。

```bash
uv run --project <worktree> python <worktree>/scripts/probe_event_types.py '<vCenter 名>' --days 30
```

登録済みの vCenter を対象に、PDL 2 種別と比較用の APD 3 種別のカタログ、`QueryEvents` の直近の結果（既定 30 日）、アプリの DB に残る対象種別の全期間の行を読み取る。`QueryEvents` は種別ごとに実行し、1000 件に達した範囲を最大 5 段まで二分する。上限に達し続ける場合、1 種別につき最大 63 回問い合わせる。出力に上限に達した範囲が残った場合は、`--days` を小さくして再実行する。vCenter のイベントの読み取りには `QueryEvents` を使い、DB は読み取り専用で開く。カタログで見つかった兄弟 ID は ID 順に最大 10 種別を同じ方法で問い合わせ、件数と同じホストの最も近い PDL との時刻差を表示する。

出力には種別ごとの件数、相対時刻、引数のキー・型・値の形、本文の型（上位 5 件）、DB に保存された対象の役割と種別が含まれる。PDL は vCenter と DB のそれぞれで、同じホスト・デバイスの中から時刻差が小さい順に 1 対 1 で組にする。組の窓は scsi イベントごとに、同じホスト・デバイスで直前と直後の異なる scsi 発生時刻までの間隔を求め、短い間隔の半分と 60 秒のうち短いほうを使う。前後に別の発生時刻がなければ 60 秒とする。同時刻の重複は別に数える。最も近い相手の分布は、両種別から同じホスト・デバイスの場合とホストだけが同じ場合をそれぞれ表示する。符号付きの差は psastor の時刻から scsi の時刻を引いた値。同じホストで 1 秒以内に別デバイスが出た箇所は起点の時刻ごとに数える。

カタログは VMware の定型文と種別 ID を表示する。実際のイベント本文は、種別の定型文とツールで許可した英単語、記号、空白を残し、引用符内の値、数値、その他の語をプレースホルダーにする。`Affected datastores (if any):` に続く名前の一覧は行末までまとめて伏せる。カタログに種別がない場合はツールの許可語だけを使うため、本文の型の大部分が `{値}` になることがある。ホスト・データストア・デバイス・対象 ID のサンプルには実行ごとのハッシュを使う。登録名、接続先、引数の生の値は伏せ、許可語以外の収集した値や識別子の形が本文の型に残る行は省略する。収集できなかった名称が許可語と同じ場合は区別できないため、**Issue に貼る前に出力を目で確かめ、環境固有の情報が残っている行があれば取り除く。**

#### ストレージのパス・LUN・データストアを実機で確認する

Issue #562 の計画（[計画書の 4 章](../plans/2026-12-08-storage-paths.md#4-確かめ方と道具pr-b)）の値の形を確かめる、読み取り専用の道具。ほかの道具と同じく、アプリの `.env` があるチェックアウトをカレントディレクトリにして実行する。

```bash
uv run --project <worktree> python <worktree>/scripts/probe_storage_paths.py '<vCenter 名>' [--once] [--show-ids] [--reads 3] [--interval-seconds 300]
```

- 接続中のホストを 1 台ずつ、パスの状態（`config.multipathState`）と、LUN・マルチパス・HBA（`config.storageDevice` の 3 つ）を別の要求で読み、データストアの `summary`・`info`・`host` を 1 つの要求で読む。vCenter にも DB にも書き込まない。既定では 300 秒おきに 3 回読み（約 10 分）、回の間のパスの状態・LUN の状態・データストアとマウントの到達の変化を数える。`--once` は 1 回だけ読む。
- 最初にパスを 1 つずつ確かめ、vCenter が受け付けなかったパス（`InvalidProperty` など）は `path <型> <パス> <例外の型>` を出して外し、残りを読む。権限などほかの失敗では止まる。
- 出力は件数・列挙の値・デバイス ID の接頭辞（`naa.` など）・大きさ・時間・例外の型だけで、ホスト名・moid・データストアの名前・パスの名前・NFS のサーバーとパス・WWN・IQN は出さない。列挙に無い値は `other` に数える。`--show-ids` を付けたときだけ、デバイス ID（既知の接頭辞で始まる値だけ。合わない値は `id=other` に数える）を出す。
- 大きさ（`json_bytes`）は、読んだ値を JSON にした長さで、**SOAP の通信量ではない**（XML の応答はこれより大きくなる）。

### 3.4 DB障害（接続失敗/遅い/ディスク）

症状:

- API が `5xx` になりやすい
- ログにDB接続エラーが出る

確認:

- `DATABASE_URL` が正しいか（ホスト/ポート/ユーザー/DB名）
- SQLite ファイル運用なら、ディスク空きとファイル権限を確認する
- PostgreSQL 運用なら、接続数・ディスク・インデックス肥大の兆候を確認する
- 保持期間設定（イベント・メトリクス・通知履歴・ダイジェスト・インシデント・スナップショット）と実データ増加が整合しているか

対処の例:

- DBを復旧させ、接続情報を修正する
- ディスク拡張や不要データ削除（運用ポリシーに従う）

### 3.5 ダイジェストが失敗する/期待と違う

症状:

- ダイジェスト一覧に `status=error` が増える
- 手動実行後も本文が空、または期待した要約が無い

重要な挙動:

- `POST {BASE_URL}/api/digests/run` は **HTTP が成功しても**、保存レコードが `status=error` になり得る（`src/vcenter_event_assistant/services/digest_run.py`）
- レスポンス（`DigestRead`）の `status` / `error_message` / `body_markdown` を必ず確認する（`src/vcenter_event_assistant/api/schemas/legacy.py`）

確認:

- `GET {BASE_URL}/api/digests` で最新の `status` を確認する
- `error_message` が `digest template:` で始まる場合はテンプレート側の問題を疑う
- LLM 要約が期待どおりでない場合は `LLM_DIGEST_*` と `LLM_DIGEST_API_KEY` の有無を確認する
  - `LLM_DIGEST_API_KEY` が空の場合、LLM 呼び出しは行われず、テンプレート本文がそのまま保存される（`src/vcenter_event_assistant/services/digest_llm.py`）
  - LLM 呼び出しに失敗した場合、`status` は `ok_llm_failed`（テンプレート本文は保存済み）となり、`error_message` に省略理由が入る。旧データは `status=ok` のまま `error_message` のみが入っている場合がある

対処の例:

- テンプレートパス/構文エラーを修正する
- LLM 側の疎通・モデル名・タイムアウトを修正する

### 3.6 チャットが使えない/失敗する

症状:

- UI からチャットが送信できない
- 応答が空、またはエラー表示になる

確認:

- `POST {BASE_URL}/api/chat` が `503` になっていないか（LLM未設定時は `503` になり得る: `src/vcenter_event_assistant/api/routes/chat.py`）
- `LLM_DIGEST_API_KEY` / `LLM_CHAT_API_KEY`、または Copilot CLI セッション認証が要件を満たすか
- 200 応答でも `error` フィールドに失敗理由が載る場合がある（LLM失敗など）

追加の切り分け:

- 期間が逆転していないか（`from` は `to` より前である必要がある）
- トークン上限や匿名化設定の影響を疑う場合は `docs/development/development.md` のチャット節を参照する

### 3.7 メール通知が届かない

症状:

- アラートが発火しているはずだがメールが来ない

確認:

- ログに次が出ていないか（`src/vcenter_event_assistant/services/alerting/notification/email_channel.py`）
  - `SMTP_HOST is not set. Skipping email notification.`
  - `ALERT_EMAIL_TO is not set. Skipping email notification.`
  - `Failed to send email notification: ...`（`certificate verify failed` を含むときは、SMTP サーバの証明書を検証できていない。`SMTP_CA_BUNDLE` を設定する）
- `alert evaluation job failed` が出ていないか（`src/vcenter_event_assistant/jobs/scheduler.py`）

対処の例:

- 通知履歴で配送状態・エラー・試行回数・次回時刻を確認する。配送待ちが増える場合はスケジューラの有効化と配送ジョブログも確認する。
- SMTP 接続先・認証情報・TLS設定を正し、再起動する。再送待ちの通知は期限内なら自動再送される。登録済みの宛先は変更されない。
- 未送信／描画失敗／期限超過は自動再送されない。受信が必須の場合は履歴を確認し、運用者が別経路で内容を伝達する。手動再送APIは未提供。

## 4. 運用設定チェックリスト

日次/週次点検で、少なくとも次を確認します。

- DB: `DATABASE_URL`
- API 待受: `UVICORN_HOST`, `UVICORN_PORT`（ポート未設定時は `8000`）
- 停止のとき、処理中の要求を待つ上限: `UVICORN_GRACEFUL_SHUTDOWN_SECONDS`（既定 40 秒）。詳細は「アプリの停止」を参照する
- スケジューラ有効化: `SCHEDULER_ENABLED`
- インベントリ収集は `INVENTORY_SYNC_ENABLED`（既定 `true`）で切り替える。`INVENTORY_SYNC_INTERVAL_SECONDS`（既定 600 秒、下限 60 秒）で収集間隔を、`INVENTORY_SYNC_TIMEOUT_SECONDS`（既定 300 秒）で vCenter ごとの読み取りを待つ上限を設定する。
- APScheduler の `misfire_grace_time`: interval ジョブは各間隔の半分、cron ダイジェストは 3600 秒（`jobs/scheduler.py`）。イベントループ停止後の取りこぼし軽減用
- イベントとインベントリの関係の保持期間は `EVENT_RETENTION_DAYS`（既定 7 日、下限 1 日）で設定する。メトリクスは `METRIC_RETENTION_DAYS` で設定する。`ALERT_HISTORY_RETENTION_DAYS`、`ALARM_HISTORY_RETENTION_DAYS`（閉じたアラームの区間）、`DETECTION_RECORD_RETENTION_DAYS`（障害パターンの検知の記録、既定 90 日）、`COLLECTOR_RUN_RETENTION_DAYS`（収集の実行の履歴、既定 30 日）、`DIGEST_RETENTION_DAYS`、`INCIDENT_RETENTION_DAYS`、`INCIDENT_TIMELINE_SNAPSHOT_RETENTION_DAYS` は `0` でそれぞれの削除を無効にする。`INCIDENT_TIMELINE_SNAPSHOT_RESULT_RETENTION_DAYS` は保存結果だけの保持期間を設定し、`0` で保存結果の削除を無効にする。詳細は「インシデントの保持期間」と「スナップショットの保存結果の保持期間」を参照する。
  - タイムラインのスナップショットは、保存時点の結果（JSON）も残す。結果は、元のイベント・ログ・メトリクスの保持期間を過ぎても、`INCIDENT_TIMELINE_SNAPSHOT_RETENTION_DAYS`（既定 90 日）のあいだは残る。先に結果だけを消したいときは、`INCIDENT_TIMELINE_SNAPSHOT_RESULT_RETENTION_DAYS` を設定する。紐付いたスナップショットは行と保存結果の両方が削除の対象外になる。保存する結果は 1 件あたり最大 8 MiB で、超えると保存せず 413 を返す。
  - SQLite は、削除した行の領域をファイルサイズへ戻さない（空いた領域は次の書き込みで再利用される）。ファイルを縮めるには `VACUUM` が要る。
- ダイジェスト: `DIGEST_*`
- LLM とトレース: `LLM_*`, `LANGSMITH_*`
- ログ出力: `LOG_LEVEL`, `APP_LOG_FILE`, `UVICORN_LOG_FILE`
- 認証: `VEA_AUTH_ENABLED`（既定 `true`、本番では無効にできない）、`VEA_SESSION_*`、`VEA_LOGIN_*`、`VEA_BOOTSTRAP_ADMIN_PASSWORD` が残っていないこと（起動時に警告）
- プラグイン管理: `VEA_PLUGIN_MANAGEMENT_ENABLED`（既定 `false`）、`VEA_PLUGIN_ALLOW_INDEX_INSTALL`（既定 `false`）、`VEA_PLUGIN_DIR`
- 診断の設定: `VEA_DIAGNOSTICS_ENABLED`（既定 `false`、`VEA_AUTH_ENABLED=true` が必須）
- コレクタワーカーのログ: `VEA_COLLECTOR_WORKER_LOG_LEVEL`（未設定時は `LOG_LEVEL` を継承）
- SSH の接続先: `VEA_SSH_ALLOWED_PORTS`（許可するポートのカンマ区切り。既定は空で制限しない）。接続先の名前は、ホスト鍵の取得と収集の直前に名前解決し、ループバック・リンクローカル（メタデータ）・マルチキャスト・予約済み・未指定のアドレスに解決されると接続しない（RFC1918 は許可）
- 外へ接続して確かめる API の rate limit: `RATE_LIMIT_PROBE_PER_MINUTE`（既定 20 回/分、クライアントの IP ごと）。SSH のホスト鍵の取得・セットアップのアクション・ESXi の一覧・vCenter の接続テストが対象。診断のホスト鍵の取得と ESXi の一覧も同じ枠で数える
- チャット・プレビュー・インシデントタイムラインの集計と、調査資料の生成の上限
  - rate limit: `/api/chat` は `RATE_LIMIT_CHAT_PER_MINUTE`（既定 10 回/分）。`/api/chat/preview` と、タイムライン画面の `/api/incident-timeline/view` は、どちらもその 2 倍（既定 20 回/分）。いずれもクライアントの IP ごとで、超えると 429。3 つは別々に数える。スナップショットの手動保存（`POST /api/incident-timeline/snapshots/manual`）と、今の表示や保存した結果の出力（`POST /api/incident-timeline/export`、`GET /api/incident-timeline/snapshots/manual/{id}/export`）と、インシデントの調査資料の出力（`GET /api/incidents/{id}/export`）は `/view` と同じ枠で数える
  - 同時実行数: `CONTEXT_AGGREGATION_CONCURRENCY`（全体、既定 4）と `CONTEXT_AGGREGATION_CONCURRENCY_PER_USER`（利用者ごと、既定 1）。空きがなければ待たずに 503（`Retry-After` 付き）を返す。画面には「時間をおいて再度お試しください」と出る
    - タイムライン画面は、期間が直近 N 時間のあいだ「設定 → 一般」の自動更新の間隔（既定 5 分）で `/view` を呼ぶ（Issue #547）。タイムラインのタブを開いている利用者 1 人につき、間隔ごとに 1 本の集計が増える。調査の途中（行を開いているなど）も、新しい出来事を数えるために同じだけ集計する。画面は書き出し中・スナップショットの保存中・ダイアログを開いている間は送らず、自動の要求が 503 になったら再試行せずに次の間隔に回すので、利用者の操作（更新・書き出し・保存・チャット）とは取り合いにくい。ただし逆向き、つまり自動の集計が走っている最中に利用者が書き出し・保存・ログのパターンの集計を始めると、その要求が 503 になることがある（書き出しと保存は 503 を再試行しない。少し待ってからやり直す）。それでも、タイムラインを開いた利用者が多いときは全体の枠（`CONTEXT_AGGREGATION_CONCURRENCY`）が埋まりやすくなる。足りないときは全体の枠を上げるか、利用者に自動更新の間隔を延ばしてもらう
    - 認証が無効（`VEA_AUTH_ENABLED=false`）のときは、利用者ごとの枠を全員で 1 つ共有する（利用者の識別が全員同じになるため）。既定の 1 では、誰かのタイムラインの自動更新と別の人の更新・書き出し・チャットの集計が重なると 503 になる
  - インシデントの調査資料の出力（`GET /api/incidents/{id}/export`）は、上の集計の枠を使わず、出力だけの枠（プロセスごとに 2 本、設定は無い）で数える。空きが無ければ待たずに 503（`Retry-After: 5`）を返し、画面は 1 回だけ待って再試行する。上限いっぱいのインシデントでは、ZIP の生成 1 本でおよそ 100 MB のメモリを 1 秒ほど使う。複数のワーカーで動かすと、全体の上限は「2 × ワーカー数」になる。経過の自動の記録には件数の上限が無いので、出力の大きさにも上限は無い
  - イベントの集計行数: `CONTEXT_AGGREGATION_MAX_ROWS`（既定 100,000）。行数はおよそ「時間バケット数（最大 48 程度）× イベント種別数」で、超えると 422（vCenter を指定して絞り込むよう案内する）。メトリクスはカテゴリごとの上位 15 台を DB で選ぶので、この上限の対象ではない
  - vCenter を指定しないメトリクスの問い合わせ（チャット・プレビューの集計、ダッシュボードとダイジェストの上位ホスト、アラート評価の最新サンプル、タイムライン画面の超過区間）は、登録済みの vCenter の id を並べて絞る。SQLite が既存の索引 `ix_metric_samples_vcenter_metric_sampled_value` を vCenter ごとの範囲走査に使えるようにするため（統計が無いと指標の索引を選び、期間に関係なくその指標の全サンプルを読む）。新しい SQLite（3.51.0 以降で確認）は、統計が無いとこの索引ではなく UNIQUE 制約の自動索引 `sqlite_autoindex_metric_samples_1` を選ぶので、SQLite のときは `INDEXED BY` でこの索引に固定する。索引が無いと、問い合わせは遅くなるのではなく `no such index` のエラーになる（索引はマイグレーションで作られるので、マイグレーションを流していれば起きない。手で索引を消さないこと）。このコードのまま、索引を作るマイグレーション `f3a4b5c6d7e8` より前に downgrade すると、メトリクスの問い合わせが `no such index` のエラーになる。所要時間の目安（実測。SQLite、統計なし、200 ホスト・vCenter 2 つ・指標 8 種・5 分間隔・7 日で約 323 万行）は、チャットの集計（CPU とメモリ）が 6 時間 0.14 秒・24 時間 0.4 秒・7 日 6.6 秒（以前は期間に関係なく 22〜25 秒）、上位ホスト（24 時間）が 0.14 秒（以前は 11 秒）、アラート評価の最新サンプルが 1 ルールあたり 0.01 秒以下（以前は 11 秒）。PostgreSQL にはこの索引が無く、計画も所要時間も変わらない（同じデータでチャットの集計の 7 日が約 1.9 秒）
  - グラフ画面が使うメトリクスの一覧 API（`GET /api/metrics`）も、vCenter を指定しない（画面の既定「全て」）ときは、SQLite で上の 4 か所と同じく登録済みの vCenter の id を並べて絞る（Issue #324）。以前は期間に関係なくその指標の全サンプルを読んでいた。所要時間の目安（実測。SQLite、統計なし、200 ホスト・vCenter 2 つ・指標 8 種・5 分間隔・7 日で約 323 万行。期間ありは limit 10000、期間なしは limit 500。5 回の中央値）は、24 時間が件数 9.6 秒 → 0.27 秒・一覧 10.0 秒 → 0.35 秒、7 日が件数 9.8 秒 → 1.7 秒・一覧 11.1 秒 → 0.63 秒、期間なしが件数 0.25 秒 → 1.7 秒・一覧 10.5 秒 → 4.8 ms。期間なしの件数だけは遅くなる（細い `metric_key` だけの索引の代わりに、幅の広い索引で同じ行数を読むため）が、件数と一覧の合計では約 10.8 秒が約 1.75 秒になる。PostgreSQL では、この API に限って id を並べない（問い合わせは今までのまま）。PostgreSQL 16（同じ約 323 万行、ANALYZE 済み）で並べた場合と並べない場合を比べると、6 ケースのうち 5 ケースは計画も所要時間も変わらず、期間なしの件数だけが 9.9 ms から 125.8 ms に遅くなった（`metric_key` の索引だけでは数えられなくなり、表を読むため）。並べない場合の所要時間は、24 時間が件数 24 ms・一覧 17 ms、7 日が件数 127 ms・一覧 18 ms、期間なしが件数 10 ms・一覧 1.5 ms
  - タイムライン画面の API（`POST /api/incident-timeline/view`）は、同じ `CONTEXT_AGGREGATION_MAX_ROWS` を種別ごとの行数に当てる。対象は、`min_score` 以上のイベント、通知履歴、メトリクスの超過区間（区間の数。サンプル数ではない）、重大度が error 以上のログ。イベントか通知履歴が超えると、要求全体が 422 になる。エラーログかメトリクスの超過区間が超えたときは、422 にせず、その種別の行だけを一覧とハイライトから省き、応答の `omitted_sources` で伝える（ログの俯瞰の件数 `log_error` は返す。メトリクスの俯瞰 `metric_breach` は数えられないので 0 になる）。メトリクスの超過区間は CPU・メモリだけで、ディスク・ネットワークの指標は KB/s なので % の閾値を当てない。error 以上のログを期間で絞るために、式の索引 `ix_log_records_severity_norm_effective`（`lower(trim(severity))`, `effective_at`）と、vCenter を指定したとき用の `ix_log_records_vcenter_severity_norm_effective`（`vcenter_id`, `lower(trim(severity))`, `effective_at`）を使う
  - タイムライン画面のメトリクスの超過区間は、区間を作る前に、期間内の閾値以上のサンプルの数（CPU とメモリの合計。vCenter・対象で絞った後の数）を `TIMELINE_METRIC_BREACH_SAMPLE_LIMIT`（既定 40,000）+ 1 件で打ち切って数える。上限を超えたら区間を作らず、メトリクスだけを省いて返す（応答の `omitted_sources` は `{source: "metric", reason: "too_many_rows"}`。画面は「しきい値を上げるか、期間を短くするか、対象を絞ってください」と知らせる）。区間を作る時間は閾値以上のサンプルの数に比例するので、この上限が所要時間の上限になる。既定値は、SQLite で 7 日・200 ホストのとき、上限ぎりぎりでも 5 秒程度に収まる値。上げると省かれにくくなる代わりに、上限に近い要求ほど遅くなる（SQLite では 1 万件あたり 0.4 秒ほど延びる。7 日・200 ホストで 4.7 万件 2.5〜4.2 秒、13.8 万件 6.4〜7.6 秒）。PostgreSQL では上げても速い
  - アラームの手掛かり（`POST /api/incident-timeline/alarm-clues`）は、クラスタとデータセンターに付いたアラームで配下のホストと VM のイベントも含める（Issue #573）。配下のイベントは `ALARM_CLUES_MEMBER_EVENT_LIMIT`（既定 2,000）件まで、スコアの高い順に含める。超えた分は省き、総数を数える問い合わせが 1 本増える。上げると、配下の新しい種別や件数の取りこぼしが減る代わりに、一覧の問い合わせと応答が大きくなり、画面の描画も重くなる。窓（1 時間 30 分以下）か直前の同じ長さの期間の vCenter のイベントが 50,000 件（定数。設定は無い）を超えるときは、配下を含めない。所要時間の目安（実測。SQLite、4 クラスタ・200 ホスト、全体 10 万件・30 万件、5 回の最良）は、窓の中 1,000 件でどの問い合わせも 3 ミリ秒以下、10,000 件で一覧 22〜24 ミリ秒・総数 15〜16 ミリ秒・直前の期間 26〜27 ミリ秒・構成変更 9 ミリ秒、全体 30 万件・窓の中 5 万件で一覧 88 ミリ秒・総数 72 ミリ秒・直前の期間 121 ミリ秒・構成変更 42 ミリ秒。PostgreSQL は未計測（CI で実行計画の形だけを確かめている）
  - 所要時間の目安（実測。200 ホスト、5 分間隔、指標 6 種、7 日で約 243 万行。メトリクスの処理 1 回の時間で、数え上げと区間の問い合わせの合計。幅は vCenter の指定の有無・対象の絞り込みと、ディスクのキャッシュの状態による）。SQLite は、vCenter・指標・時刻・値・moid・名前の索引 `ix_metric_samples_vcenter_metric_sampled_value` を使う（SQLite だけに作る）

    | 期間・データ | SQLite | PostgreSQL 16 |
    |---|---|---|
    | 1 時間 | 0.1 秒以下 | 0.1 秒以下 |
    | 24 時間 | 0.2〜1 秒 | 0.1〜0.3 秒 |
    | 7 日、各ホストが 1 日 1 時間だけ超過（閾値以上のサンプル 1.7 万件） | 1.2〜2.2 秒 | 0.5〜0.8 秒 |
    | 7 日、上限ぎりぎり（約 3.9 万件。超過が続く形と、1 サンプルおきに超過して区間が 2.4 万に分かれる形） | 1.6〜3.7 秒 | 0.6〜1.4 秒 |
    | 7 日、上限を超える（全ホストのメモリが 7 日間ずっと超過、約 42 万件）→ メトリクスを省く | 0.1 秒（対象で絞ると 0.6 秒） | 0.02〜0.4 秒（初回の対象の絞り込みで 1.3 秒） |

    上限を設ける前は、最後の行のデータで区間を作るのに SQLite で 27〜35 秒、PostgreSQL で 3.4 秒かかった。ホストの数が多い、または超過が多い環境では PostgreSQL が向く（同じ上限ぎりぎりのデータで、SQLite の 1.6〜3.7 秒に対して 0.6〜1.4 秒）。PostgreSQL で 7 日の要求のとき、超過が少ないと数え上げが表を順に読む（約 243 万行で 0.2〜0.5 秒。表の大きさに比例する）。SQLite の値は、統計（`ANALYZE`）の有無で大きく変わらない（アプリは `ANALYZE` を実行しない。統計が無くても、上のとおり `INDEXED BY` で索引を固定するので、新しい SQLite でも同じ索引を使う）。メモリの使用率が常に閾値を超える環境では、画面の条件のメモリの閾値（`metric_threshold_memory_pct`、既定 85%）を実情に合わせて上げると、省かれずに開ける。PostgreSQL では、区間の問い合わせの前にトランザクションの中だけ JIT を切る（行数の見積もりが大きく外れ、JIT のコンパイルが実行より長くかかるため）
  - 利用者ごとの同時実行数は、チャット・プレビュー・インシデントタイムラインで共有する。同じ利用者が別のタブでタイムラインを生成している間にチャットを送ると、片方が 503 になる。困る場合は `CONTEXT_AGGREGATION_CONCURRENCY_PER_USER` を 2 にする
  - 集計の要求を途中で取り消すと枠はすぐ返るが、SQLite では実行中のクエリが最後まで走る。取り消しを繰り返すと、一時的に上限より多くの集計が DB で走ることがある（PostgreSQL ではクエリも取り消される）
  - 調査資料の生成も集計と同じ同時実行の枠を使う。生成の途中で要求を取り消しても、スレッドでの生成が終わってから枠を返す。出力に成功すると、出典・形式・バイト数をアプリの info ログに残す
  - 上限はどれもプロセスごとに数える。複数のワーカーで動かすと、全体の上限は「上限 × ワーカー数」になる。リバースプロキシの後ろでは rate limit のキー（クライアントの IP）が全員同じになり、1 つの枠を共有する。認証を無効にしている場合、同時実行数は全員が 1 人の利用者として数えられる
- コレクタワーカーの環境変数: `VEA_PLUGIN_WORKER_ENV_PASSTHROUGH`（プラグインが独自の環境変数を読むときだけ）、`VEA_PROCESS_NON_DUMPABLE`（既定 `true`、Linux のみ）。詳細は `docs/operations/collector-plugins.md` の「脅威モデル」

### アプリの停止

SIGTERM・SIGINT（Ctrl+C）・SIGHUP（端末を閉じたとき）のどれでも、次の順で止まる。

1. 新しい接続の受け付けをやめ、処理中の HTTP の要求を最大 `UVICORN_GRACEFUL_SHUTDOWN_SECONDS`（既定 40 秒）待つ。過ぎた要求は取り消し、`uvicorn.error` に `timeout graceful shutdown exceeded` を記録する。
2. 診断と定期ジョブの終わりを待ち（どちらも 10 秒待ち、終わらなければ取り消す）、あわせて実行中のプラグインのインストールを止める（ローカルの形、つまり `VEA_PLUGIN_SERVICE_SOCKET_DIR` を設定していないときだけ。分離の形では uv はインストーラのサービスで動く）。インストールは、ディレクトリの置き換えに入っていれば記録まで待つ（最大 10 秒）。
3. プラグインのワーカーを止める（並べて止め、最大約 15 秒）。

注意:

- 既定の 40 秒は、同梱 Compose の停止猶予（`stop_grace_period: 75s`）から 2 と 3 の最悪（約 30 秒）と余裕を引いた値。値を上げるときは停止猶予も合わせて延ばす。猶予を過ぎると SIGKILL され、2 と 3 は実行されない。
- 診断の実行は要求とは別のタスクで動くので、1 で要求を取り消しても続き、2 の待ちの間に終わる。実行は最大約 55 秒かかるので、停止の合図から 50 秒以内に終わらない実行（合図の約 5 秒前より後に始まったもの）だけが取り消され、`aborted` と記録される。
- 端末で起動したアプリは、端末を閉じると後始末をしてから止まる。止めたくないときは `nohup` で起動する（SIGHUP を無視して起動したアプリは、無視のまま動く）。systemd の `ExecReload=kill -HUP $MAINPID` のように SIGHUP を再読み込みに使う設定とは合わない。
- 1 で処理中の要求を待つ間に 2 回目の Ctrl+C を押すと、2 と 3 を飛ばして強制終了する。このときインストール中の uv などの子プロセスが残ることがある。2 が始まった後の Ctrl+C は効かない。
- スレッドで動く処理（vCenter の接続の試験など）は、要求を取り消しても止まらない（Issue #366）。Ctrl+C で止めたときは、プロセスの終わりにこのスレッドを最大 300 秒待つことがある。
- 途中で止まったインストールは、次の起動で `failed`（`installation was interrupted`）になる。同じ版や新しい版の入れ直しが止まった場合、前の版のディレクトリが残って動いていても、行は `failed` になる。入れ直すか、アンインストールして整える。同じ DB を 2 つのアプリで共有すると、もう一方で動いているインストールも失敗に戻すので、共有しない。

## 4.1 プラグイン管理を有効化する場合

`VEA_PLUGIN_MANAGEMENT_ENABLED=true` にすると、`/api/plugins` の変更系 API（設定変更・リロード・
インストール・アンインストール）が開きます。**これは実質的に任意コード実行を許す操作です。**
これらの API は admin ロールだけが呼べます。有効化する場合は次を必ず満たしてください。

- admin ロールは信頼できる利用者だけに付与する（`vcenter-event-assistant-admin list-users` で定期的に確認する）
- `VEA_PLUGIN_ALLOW_INDEX_INSTALL` は原則 `false` のままにし、アップロード経路のみを使う
  （`true` にすると実行時に外部インデックスから取得するため、サプライチェーンリスクが増える）
- インデックスは `VEA_PLUGIN_INDEX_URL` で指定する。`UV_INDEX_URL` などの uv の環境変数はインストーラに渡さない。URL かプロキシの環境変数に資格情報を含めると、wheel だけを入れる（`--no-build`）。そのときアップロードした sdist は、インデックスを使わずに入れる（依存は解決されない）
- 本番ではアプリを `exec` で起動する（`uv run` を使わず `exec .venv/bin/vcenter-event-assistant` で起動する。`exec` を付けずに対話シェルから実行すると、シェルが親として残る。Docker イメージはそうなっている）。同じユーザーの親プロセスが秘密の環境変数（資格情報を含むプロキシやインデックスの URL も）を持ったまま残ると、プラグインから読める。動き続けるプロセス管理ツールは exec では解決しないので、別のユーザー（root の systemd など）で動かすか、秘密を持たせない。この警告は変数の名前で判定する目安で、すべての秘密を見つけられるわけではない（判定の条件は [コレクタプラグイン](collector-plugins.md) の「脅威モデル」）。起動時に `the parent process ... keeps secret environment variables` の WARNING が出たら起動方法を見直す
- 公式 Compose はプラグイン系の処理を別 UID で動かす。既存 Compose の更新と、Docker なしの Linux で同じ分離を有効にする手順は [脅威モデル](collector-plugins.md#脅威モデル) を参照する。分離を設定していない単体起動では、インストール中のインデックスやプロキシの資格情報が同じ UID のワーカーから見える
- `VEA_PLUGIN_DIR` を永続ボリュームに割り当てる（コンテナ入れ替えでインストール済みプラグインが消えないようにする）
- 本番で有効化すると起動時に WARNING が出ます（`security_startup.py`）。ログで有効化を検知できます。

運用手順:

1. **Settings > プラグイン**でパッケージ（`.whl` / `.tar.gz`）をアップロードする
2. 状態が「インストール済み」になるまで待つ（失敗時は同画面にエラーが出る）
3. 対象プラグインを有効化し、必要なら実行間隔・タイムアウトを設定する
4. **変更を反映**を押す（アプリの再起動は不要。レジストリ世代が 1 つ進む）
5. `collector_run_states` またはプラグイン画面の実行状況で、収集が成功していることを確認する

ロールバック: 対象プラグインを無効化して**変更を反映**、または削除して**変更を反映**。
外部プラグインは専用ワーカープロセスで動くため、ハングしても `timeout_seconds` でワーカーが
kill され、アプリ本体は停止しません。

### 4.1.1 プラグインの失敗を調べる

プラグイン画面および `GET /api/plugins/collectors` の `error_message` は、既定では
**例外の型名と定型句だけ**です（例外文言は認証情報やサーバの応答本文を含みうるため）。
`ImportError` 系・entry point 不明・`NotImplementedError`・バッチと manifest の検証エラーの
ように、メッセージが import 機構かワーカー自身からしか生成されない型に限り、メッセージも
表示されます。`KeyError` のようにメッセージがデータそのものになる型は対象外です。

**完全な情報はコレクタワーカープロセスの stderr にあります。** 公式 Compose では
`docker compose logs plugin-worker` で確認できます。分離を設定していない単体起動では
アプリのログに含まれます。行頭が
`[collector-worker <pid>]` になっているものがワーカー由来です。

詳細を出したいときは `VEA_COLLECTOR_WORKER_LOG_LEVEL=DEBUG` にします。アプリ全体の
`LOG_LEVEL` は変えずに、外部プラグインのログだけを詳細化できます。

よくある失敗:

| `error_message` | 意味 | 対処 |
|---|---|---|
| `ModuleNotFoundError: No module named '...'` | プラグインの依存が入っていない | アップロード導入は `--no-index --no-deps` で実行されるため依存が解決されない。インデックス経由での導入を許可するか、依存を同梱したパッケージを作り直す |
| `load failed: ...` | entry point の読み込みに失敗 | ワーカーの stderr にトレースバックが出ている |
| `TimeoutError: collector execution failed` | `timeout_seconds` 超過でワーカーを kill | 実行間隔とタイムアウトを見直す。ワーカーは次回実行で作り直される |
| `BatchValidationError: ...` | バッチ検証で拒否。違反した規則がそのまま表示される | プラグイン側の修正が必要。条件の一覧は `docs/development/collector-plugin-authoring.md` の「バッチが拒否される条件」 |

## 4.2 認証を導入したバージョンへの更新

0.2.0 から、認証が既定で有効になります（`VEA_AUTH_ENABLED=true`）。項目 6〜9 も 0.2.0 の変更です（変更の一覧は [CHANGELOG](../../CHANGELOG.md)）。更新前に次を準備してください。

1. 初期 admin を用意する（手順は下の「4.2.1 初回起動時の admin の指定」）。本番（`APP_ENV=production`）では admin がいないと起動を止めます
2. HTTPS で配信している場合、`APP_ENV=production` でなければ `VEA_SESSION_COOKIE_SECURE=true` を設定する
3. `curl` などで API を直接呼んでいるスクリプトは、ログインが必要になるため動かなくなります。ログイン API でセッション Cookie を取得して使ってください。POST / PUT / PATCH / DELETE（ログイン自体を含む）には `X-Requested-With: XMLHttpRequest` ヘッダが必要です

   ```bash
   curl -c cookies.txt -H 'Content-Type: application/json' -H 'X-Requested-With: XMLHttpRequest' \
     -d '{"username":"admin","password":"..."}' http://localhost:8000/api/auth/login
   curl -b cookies.txt http://localhost:8000/api/events
   ```

4. リバースプロキシで行っていた認証は、二重になるため外してもかまいません（TLS 終端とネットワーク制限は引き続きプロキシで行う）
5. ログインできたら `VEA_BOOTSTRAP_ADMIN_PASSWORD` を `.env` から削除する
6. アラートメールの STARTTLS で、SMTP サーバの証明書を検証するようになりました。自己署名や社内 CA の証明書の SMTP では、`SMTP_CA_BUNDLE` に CA バンドルを指定してください（検証用の環境なら `SMTP_TLS_VERIFY=false`）。指定しないとメールが届かなくなります。指定したファイルがないと起動しないので、Docker ではファイルをコンテナにマウントし、コンテナの中のパスを指定してください（詳細は「E) SMTP/メール通知」）
7. プラグインのワーカーには、許可した環境変数しか渡さなくなりました。プラグインが独自の環境変数（機密値など）を読む場合は、その名前を `VEA_PLUGIN_WORKER_ENV_PASSTHROUGH` にカンマ区切りで書いてください。インデックスからのインストールでは、`UV_INDEX_URL` などの uv の環境変数は効かなくなったので、`VEA_PLUGIN_INDEX_URL` で指定してください（詳細は `docs/operations/collector-plugins.md` の「脅威モデル」と「動的インストール」）
8. Docker イメージで、アプリのコードと `.venv`（`/app`）を root の所有にし、実行ユーザー（`appuser`）からは書き込めなくしました（プラグインに本体を書き換えさせないため）。DB とプラグインの既定の置き場所（`/app/data`）は `/data` へのシンボリックリンクになり、実体は `/data` に置かれます。compose のテンプレートで動かしている場合も、`docker run` で `/app/data` にボリュームをマウントしている場合も、そのまま動きます（マウントはリンクをたどって `/data` に入ります）。`/app` の下に他のファイルを書き込む構成にしている場合は、`/data` に移してください
9. SSH の接続先（リモートログの収集）は、ホスト鍵の取得と収集の直前に名前解決し、ループバック・リンクローカル（メタデータ）・マルチキャスト・予約済み・未指定のアドレスに解決される名前には接続しなくなりました（RFC1918 のプライベートな IP は今までどおり接続できます）。また、SSH のホスト鍵の取得・セットアップのアクション・ESXi の一覧・vCenter の接続テストに rate limit（`RATE_LIMIT_PROBE_PER_MINUTE`、既定 20 回/分）がかかります。同梱のリモートログのプラグインは 0.3.0（plugin-api 1.5 以降が必要）になりました。別にインストールしている場合は、両方を更新してください

ログインの失敗・ロックアウト・ユーザー変更は、ロガー `vcenter_event_assistant.audit` に `AUDIT event=...` の形式で出力されます。

### 4.2.1 初回起動時の admin の指定

更新前の DB にはユーザーがいないため、更新後の最初の起動で admin を 1 人作ります。方法は次のどちらかです。

**方法 A: 環境変数で指定する（推奨）**

更新後のアプリを起動する前に、`.env` に次の 2 行を追加します。Docker Compose も `env_file` で同じ `.env` を読みます。

```dotenv
VEA_BOOTSTRAP_ADMIN_USERNAME=admin
VEA_BOOTSTRAP_ADMIN_PASSWORD=ここに12文字以上のパスワード
```

- パスワードは `VEA_PASSWORD_MIN_LENGTH`（既定 12）文字以上にします。短いと起動時にエラーで停止します
- 2 つのうち片方だけを設定した場合も、起動時にエラーで停止します
- `.env` を使わずにシェルで一時的に渡してもかまいません（例: `VEA_BOOTSTRAP_ADMIN_USERNAME=admin VEA_BOOTSTRAP_ADMIN_PASSWORD='...' uv run vcenter-event-assistant`）。シェル履歴に残る点に注意してください
- 起動ログに `Created initial admin user 'admin'` と出れば作成済みです。ブラウザでその名前とパスワードでログインします
- ログインできたら `VEA_BOOTSTRAP_ADMIN_PASSWORD` の行を `.env` から削除します（ユーザーがいる状態で残っていると、起動のたびに警告が出ます）。作成されるのはユーザーが 0 人のときだけなので、あとから値を変えてもパスワードは変わりません

**方法 B: CLI で作る**

アプリを更新したあと、パスワードを対話で入力して作ります。本番（`APP_ENV=production`）は admin がいないと起動しないため、本番では方法 A を使うか、起動前に CLI を実行してください（CLI は起動時と同じく DB を最新のスキーマへ更新してから作成します）。

```bash
uv run vcenter-event-assistant-admin create-user admin --role admin
```

Docker Compose の場合:

```bash
docker compose run --rm app vcenter-event-assistant-admin create-user admin --role admin
```

パスワードを対話入力できない環境では `--password-stdin` を付け、標準入力の 1 行目から渡します。

**パスワードを忘れたとき**

`vcenter-event-assistant-admin reset-password <ユーザー名>` で再設定します（ロックも解除されます）。`VEA_BOOTSTRAP_ADMIN_PASSWORD` を変えても既存ユーザーのパスワードは変わりません。

## 4.3 診断を有効化する場合

`VEA_DIAGNOSTICS_ENABLED=true` にすると、admin が `/api/diagnostics` で診断用の SSH 鍵と接続先、ESXi・vCenter の対象、追加コマンドの雛形を管理し、インシデントに対して診断を実行できます。認証を無効にする設定と併用すると、アプリは起動を拒否します。機能が無効のとき、診断設定と実行の API は 404 を返します。

診断とログ収集には別々の SSH アカウントと鍵を用意してください。移行前の SSH 鍵と接続先はログ収集用として引き継ぎます。診断用の SSH 鍵と接続先は、用途の列を持たない版へダウングレードすると削除されます。診断用の秘密鍵の保存にも `VEA_SECRET_KEY` が必要です。追加コマンドが読み取り専用かどうかは本体では確かめません。

設定の変更は `diagnostics.command.*`、`diagnostics.target.*`、`diagnostics.ssh.*` の監査ログに残ります。監査ロガーは `LOG_LEVEL` にかかわらず INFO で記録し、SSH 秘密鍵は記録しません。

### SSH アカウントとワーカー

ESXi では診断用アカウントに Administrator ロールと Shell Access が必要です。アカウントは必要なホストにだけ作り、使わないときは Shell Access を外してください。送信元（分離モードではワーカー）からの SSH は、ネットワークで必要な宛先に絞ってください。対象の登録時には、ESXi の moid と SSH 接続先が同じホストを指すか運用側で確かめてください。

アプリはプレビューの指紋を照合し、診断ワーカーは雛形と引数を再検証します。本体が侵害された場合、復号済みの鍵を任意のコマンドに使えるため、組み込み一覧やワーカーの再検証は権限の境界になりません。鍵と known_hosts はワーカーでファイルに書かず、メモリで扱います。Linux ではワーカーが `PR_SET_DUMPABLE` の適用を報告したあとに、アプリが秘密鍵を送ります。分離モードで要求を中継するワーカーサービスにも起動時に適用し、適用できない場合は警告を記録します。ワーカーとワーカーサービスは同じ UID を共有するため、信頼できるプラグインだけを導入してください。

### 上限・保存・停止

- 実行枠は接続先ごとに 1 件、アプリ全体で 2 件です。実行 API は IP ごとに `RATE_LIMIT_DIAGNOSTICS_PER_MINUTE`（既定 10 回/分）で制限します。プレビューはこの枠を使いません。
- ワーカーの起動と停止を含む実行に 45 秒、保存にさらに 10 秒の上限があります。プロキシには約 55 秒の応答を待てるよう余裕を持たせてください。要求が切断されてもタスクは実行と保存を続けます。
- app サービスの停止猶予は Compose で 75 秒です。処理中の要求を最大 `UVICORN_GRACEFUL_SHUTDOWN_SECONDS`（既定 40 秒）待ち、そのあと lifespan 終了時に残るタスクを 10 秒待ってから取り消し、ワーカーを止めます（「アプリの停止」を参照）。
- 保存はインシデントごとに 100 件で、1 件あたり標準出力は 64 KiB、標準エラーは 16 KiB まで保存します。どちらも UTF-8 に変換する前のバイト数です。出力中の NUL は、PostgreSQL でも保存できるよう置換文字（U+FFFD）に変換します。出力には IP アドレスなどが含まれることがあり、viewer も閲覧できます。結果はインシデントとともに削除されます。解決後の診断で保持期間は延びません。

### 実行の監査

実行を `diagnostics.run.started` と `finished`、実行前の拒否を `rejected`、保存できなかった結果を `discarded`、停止時に取り消した実行を `aborted` で記録します。保存の時間切れは `save_timeout`、書き込みや commit の失敗は `save_failed` と記録します。出力は記録せず、バイト数と切り詰めの有無を記録します。強制終了で実行が途切れると `started` だけが残る場合があります。インシデントは削除できるため、実行の監査には監査ログを参照してください。

## 5. 変更管理（実務向け最小）

### 5.1 変更タイプ

- 設定値変更（`.env`）
- スケジューラ関連変更（周期・有効/無効）
- LLM 関連変更（プロバイダ、キー、モデル、匿名化）
- プラグイン変更（インストール・有効/無効・実行間隔）

### 5.2 変更前チェック

- 変更対象の現行値を記録する（ロールバック用）
- 影響範囲を確認する
  - API 応答
  - 定期ジョブ
  - ログ出力
- 影響時間帯を調整する（収集やダイジェスト実行タイミングを回避）

### 5.3 変更実施後チェック

- `GET /health` が正常
- `GET /api/config` が正常
- ジョブログに異常がない
  - `event poll failed`
  - `perf poll failed`
  - `alert evaluation job failed`
  - `daily digest job failed`
  - `weekly digest job failed`
  - `monthly digest job failed`
  - `collector worker timed out`
  - `collector plugin discovery failed`
  - `plugin installation job failed`
- 変更対象のAPIを1つ以上実行し、期待どおりか確認

### 5.4 索引を足すマイグレーションの所要時間

アプリの更新で索引を足すマイグレーションが入ると、起動時の自動マイグレーション（`VEA_DB_AUTO_MIGRATE`）が索引を作り終えるまで、アプリは起動しない。索引の作成中は、その表への書き込み（収集の取り込み）も止まる。表が大きい環境では、更新の時間帯を収集の少ない時間に寄せる。複数のプロセスが同時に起動したときは、マイグレーションの完了をロックで待つ（`VEA_DB_MIGRATION_LOCK_TIMEOUT_SECS`、既定 300 秒）。索引の作成がこれより長くかかる環境では、値を延ばすか、1 つのプロセスで先にマイグレーションを済ませる。

実測の目安（開発機。ディスクや同時の負荷で変わる）:

- `e2f3a4b5c6d7`（`log_records` の式の索引）: PostgreSQL 16 で 300 万行 3.3 秒、605 万行 5.0 秒
- `f3a4b5c6d7e8`（タイムライン用の索引 2 つ）:
  - `log_records` の vCenter 付きの式の索引: PostgreSQL 16 で 605 万行 5.9 秒、SQLite で 30 万行 2.9 秒
  - `metric_samples` の vCenter・指標・時刻・値・moid・名前の索引（SQLite だけ）: SQLite で 243 万行 25〜34 秒
- `c572e1a7d0b4`（`event_entities` の関連する対象の部分索引、Issue #572）: SQLite で 30 万行 0.4〜0.6 秒。PostgreSQL は未計測
- `g562a1b2c3d4`（`inventory_entity_states` と `inventory_entity_state_changes` の要素の索引、Issue #562 の PR F1a）: SQLite でそれぞれ 12.8 万行 0.11 秒と 0.14 秒。PostgreSQL は未計測。どちらの表も、すべての状態のキー（VM・ホストの状態とマウント）の行が対象で、今の値の行はマウントが最も多い（データストア 2,000 × ホスト 64 で約 13 万行）。PostgreSQL では `CONCURRENTLY` を使わない通常の作成で、作成中はその表への書き込みが待つが、マイグレーションは起動時にジョブより先に流れるので、待つのは起動だけである。ただし、古い版のプロセスを動かしたまま新しい版に入れ替える配置では、索引の作成中は古い版の書き込み（状態とマウントの記録）が待つ

`b1c2d3e4f5a6`（ログの型の列・索引と台帳）を開発機で計測した。SQLite は 100 の出どころを持つログを使用した。PostgreSQL 16 は Docker 上で、605 万行（`log_records` 4.2 GB）を使用した。

| 処理 | SQLite（30 万行） | PostgreSQL 16（605 万行） |
| --- | ---: | --- |
| 索引 `(vcenter_id, pattern_key, effective_at)` の作成 | 0.32 秒 | 9.5 秒 |
| 出どころの集計（`DISTINCT`） | 0.11 秒（開始行の作成を含む） | 2.8 秒 |
| 移行全体 | 0.46 秒 | 15.1 秒 |

移行全体の時間にバックアップは含まない。

SQLite での埋め戻しは 50,000 行で 14.53 秒、キーが付いた 5,000 行の追いつきは 0.08 秒だった。
伏せ方だけを 1 万行に適用する時間は 0.56 秒だった。
PostgreSQL 16 での埋め戻しは 1 回 50,000 行で 20.9〜21.8 秒だった。605 万行では 121 回、5 分おきの実行で約 10 時間かかる。
追いつきは、キーが付いた 5,000 行で 0.03 秒、新しい行が無い場合は 0.01 秒だった。

データを書き換えるマイグレーションも、終わるまでアプリは起動しない:

- `b5c6d7e8f9a0`（指標名 `host.disk.usage_pct` を `host.disk.usage_kbps` に付け替える）: `metric_samples` のうち、この指標の行だけを UPDATE する。所要時間は計測していない。行数は `SELECT count(*) FROM metric_samples WHERE metric_key = 'host.disk.usage_pct'` で確かめられる

### 5.5 ロールバック手順（最小）

1. `.env` を変更前の値に戻す
2. アプリケーションプロセスを再起動する
3. `GET /health` を再確認する
4. ジョブログの異常が収束したことを確認する

ログの型を付ける前のコードが稼働を続けている間に取り込んだログには、型のキーが入らない。
移行済みの DB で新しいコードを稼働させると、定期ジョブが追いついて型を付ける。
旧版のプロセスを起動し直す場合、そのコードが移行後のリビジョンを認識できなければ起動時の確認で止まる。
型の移行を直前の版（`a0b1c2d3e4f5`）までダウングレードすると、ログ本文は残り、型のキーと台帳は消える。
再度アップグレードしたときは、保持されているログから台帳を作り直す。

## 6. 関連ドキュメント

- バックエンド全体入口: `docs/development/backend.md`
- システム全体像: `docs/features/architecture.md`
- 開発者向け詳細: `docs/development/development.md`（チャット/LLM の挙動や環境変数の詳細）
