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
- `purge_llm_previews`（期限切れの LLM のプレビューの一時保存の削除。60 秒ごと、起動直後にも 1 回。[下記](#llm-のプレビューの一時保存の削除)）
- `collect_alert_evidence`（アラートの発火時の材料を集める。60 秒ごと。[発火時の材料](#発火時の材料の行)）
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

#### LLM のプレビューの一時保存の削除

インシデントの LLM の文（Issue #555）は、送る前のプレビューを表 `incident_llm_previews` に一時保存する。行には匿名化の対応表（トークンと元の名前）が入るため、期限を過ぎた行を消す。画面は、タイムラインの **LLM で要約** の「送る内容を確かめる」（[利用者ガイド](../userguide/timeline.md#llm-で要約する)）。

- 期限は作ってから 15 分。期限を過ぎた行は生成に使えない。期限と間隔は固定で、環境変数は無い。
- `purge_llm_previews` が 60 秒ごとに、全利用者の期限切れの行を消す。起動直後にも 1 回動く。アプリが動いている間は、期限からおおむね 1 分で消える（ほかの書き込みのロックを待つと遅れ、失敗した回は次の回で消える）。同時に動くのは 1 つまで。
- 消すのは行で、元の名前の文字列は、SQLite のファイルの空き領域と、起動時の移行の前のバックアップ（停止中に残った期限切れの行も含む）には残りうる。PostgreSQL では VACUUM まで残る。SQLite の `secure_delete` は使わない。同じ名前は、インベントリやイベントなどほかの表にもともと平文で入っていて新しい露出にならず、`secure_delete` は全表の削除を重くするため。
- アプリの停止では、ほかの定期ジョブと同じく 10 秒待ち、終わらなければ取り消す。取り消された回の削除はロールバックされ、次に起動したときの最初の実行で消える。
- `SCHEDULER_ENABLED=false` ではこのジョブも動かない。その構成では、プレビューの作成と生成の要求が、先に期限切れの行を消してコミットする。次の要求が来るまでは行が残る。要求の先頭の削除が失敗しても要求は失敗にせず、`could not purge expired llm previews; continuing error_type=...` の警告を残す（期限切れの行は生成に使われない）。
- アプリが止まっている間は、どちらも動かないので行が残る。
- ログ: 消したときは `purged expired llm previews count=...`、失敗したときは `llm preview purge failed`。
- インシデントを消すと（admin の削除、`INCIDENT_RETENTION_DAYS` による削除）、そのインシデントのプレビューと、生成した文（`incident_llm_texts`）も一緒に消える。

#### インシデントの LLM の生成

`POST /api/incidents/{id}/llm-texts`（Issue #555 の PR D2b）は、プレビューの一時保存を 1 回だけ使って LLM に送り、生成した文を保存する。`INCIDENT_LLM_SUMMARY_ENABLED`（既定 `true`）を `false` にすると使えない。何を送るか、無効にする方法は [4.4](#44-インシデントの-llm-の要約既定で有効) にある。

- 費用と負荷の上限: 同じ利用者の生成は、1 つのプロセスで同時に 1 件まで。レート制限はチャットと同じ枠（60 秒）を分け合う。全体の同時実行と、1 日の件数の上限は無い。複数のワーカーで動かすと、利用者ごとの同時実行の上限はワーカーの数の倍になる。
- 保存の上限（1 インシデント 200 件）は、LLM を呼ぶ前と保存の時点の 2 回確かめる。上限まで残り 1 件のときに別々の利用者が同時に生成すると、LLM は 2 回呼ばれ、後から保存する側は 409（`incident_llm_text_limit_after_generate`）になって文は保存されない（LLM を呼ぶ前に断るときの符号は `incident_llm_text_limit`）。
- 時間切れはチャットの LLM の `timeout_seconds` と同じ。利用者が画面を閉じても LLM への要求は止めず、返った文を保存する。アプリの停止で取り消された生成は何も保存せず、監査に `incident.llm_text.generate_failed`（`reason=cancelled`）が残る。
- 想定外の失敗（保存の時点の DB の失敗など）は 500（`incident_llm_generate_error`）になり、ログと監査には例外の型の名前だけが残る。
- 経過への写し（PR F1）: 生成した文を経過へ写すと、監査に `incident.llm_text.copy`（インシデント・文・経過の行の ID。本文は残さない）が残る。どの文から写したかは、この監査でだけたどれる。
- 生成した文を admin が削除しても、経過に写した行は残る。内容を消すときは、経過の行も admin が削除する（本文が空になり、行は残る）。要約欄に写した文は、要約を編集して消す。
- 写しを使った後でアプリを前の版に戻すときは、先に [5.5 の手順](#55-ロールバック手順最小) で経過の種類を直す。
- copilot_cli: 生成が終わると、CLI のセッションを切断したうえで `delete_session` でセッションのデータの削除を要求する（SDK の説明では、切断だけではディスクのセッションのデータが残る）。削除に失敗したときは `could not delete copilot cli session data error_type=...` の警告を残し、CLI の保存先に匿名化した材料と出力が残ることがある。本物の CLI で削除されることは確かめていない。また、SDK はクライアントを閉じるとき CLI のプロセスの終了を同期で最大 5 秒待つので、その間はアプリのほかの処理が止まる（生成の取り消しのときも同じ）。

### 2.4 設定依存の監視ポイント

- 収集周期:
  - `EVENT_POLL_INTERVAL_SECONDS`（組み込みのイベントと完了したタスクの収集間隔。既定 120 秒）
  - `PERF_SAMPLE_INTERVAL_SECONDS`
- アラート評価周期:
  - `ALERT_EVAL_INTERVAL_SECONDS`
  - `METRIC_STALENESS_WINDOW_SECONDS`（メトリクスのアラートの鮮度上限。未設定時は収集の間隔の 3 倍。収集の間隔以下にすると、次の点が届くまで `stale` になり、発火と行き来するので、起動時に WARNING を出す。収集が数秒遅れることもあるので、間隔より十分長くする）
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
- DB のドライバのロガー（`aiosqlite`・`asyncpg` は INFO、`sqlalchemy.engine` は WARNING）は、`LOG_LEVEL` にかかわらず固定する。`DEBUG` でも、実行した SQL とそのパラメータ（LLM の対応表の原文や生成した文の本文を含む）はログに出ない。コレクタワーカーのログの構成も同じ。
- LLM のクライアントのロガー（`openai`・`httpx`・`httpcore`・`urllib3`・`langsmith`・`langchain`・`langchain_core`・`langchain_openai`・`langchain_google_genai`・`google_genai`・`google`・`copilot`）も、`LOG_LEVEL` にかかわらず INFO に固定する。`DEBUG` でも、チャットとインシデントの LLM の生成で送る要求と応答の本文（匿名化した材料と指示の文、LLM の出力）はログに出ない。`httpx` の INFO は要求の行（方法・URL・状態）だけを出す。Webhook の送信中だけは、`httpx`・`httpcore` の行をすべて捨てる（URL にトークンが入るため。同時に動くほかの要求の行は残る）。環境変数 `OPENAI_LOG` は設定しない（openai のライブラリは、これを `debug` にすると import の時点で自分のロガーを DEBUG にする）。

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
- `baseline alerts not judged: rollups kept changing …` の WARNING（平常との比較のアラートを、3 回以上続けて判定できていない。[3.9](#39-平常との比較のアラートが判定できない)）
- `alert evidence run failed`（発火時の材料のジョブの 1 回全体の失敗。`error=` は例外の型の名前と、その連鎖の型の名前）
- `Alert evidence first stage failed`（材料の行 1 件の 1 段目の失敗。3 回で行を失敗にする。`database is locked` などの一時的な失敗は回数に数えない）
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

- 同じパターン・対象（デバイスが主語のパターンはデバイスも）で時間の重なる検知は、同じ行を延ばす。窓を読み直しても行と件数は増えない。件数は次のように決めるので、目安である。
  - その回に読んだ範囲（窓の始まりの 4 時間前から今まで。遅れて届いた範囲を読んだ回はその範囲も）が、行の範囲の前後にパターンの幅（occurrence は `collapse_seconds`、ほかは `within_minutes`）を足した範囲を覆うときは、その回に行にまとまった検知のイベントの ID の数まで件数を上げる（下げない）。前の回に取り込み済みで、どの検知にも入っていなかったイベント（閾値に届く前の繰り返し、相手の無い並びの起点）が、後から届いたイベントで検知に入ったときも数える。
  - 覆わないとき（行が窓の始まりの 4 時間前より前、またはイベントの保持期間より前から続くとき）は、前の回より新しいイベントの ID の数を足す。前の回より古い ID のイベントが後から検知に入っても数えず、件数が少なく出る。まとまりに新しく加わったホストは、そのホストの検知のイベントをすべて数える。ただし、数えるための moid が 500 台に達した（`member_overflow`）まとまりは新しく加わったかが分からないため、前の回より古い ID のイベントを数えない。
  - 並び（sequence）は、遅れて届いた前の起点で、それまで検知にあったイベントが外れることがある。件数は下げないので、外れたイベントも数えたまま残り、件数が多く出ることがある。まとまりの行も、ある回の組み方で外れたホストのイベントを数えたまま残す。
- 行には、根拠のイベントの見本（時刻の順の最初の 5 件と最後の 5 件の ID・時刻・種別・対象の moid と名前）を入れる。**イベントの本文は入れない。** まとまりの行は、数えるためのホストの moid（500 台まで）と、表示の見本（20 台まで）を持つ。
- vCenter ごとに問い合わせる。1 つの vCenter でパターンの読む行が上限（10,000 行）を超えると、その回のそのパターンは記録せず、警告をログに残す。
- 複数のホストのまとまりは、窓の端をまたいでも記録できるよう、窓の前に 4 時間（組み込みのパターンの最大の時間幅 60 分の 4 倍）広げた範囲を別に読んで作る。窓より前で閉じるまとまりは書かない。ホストごとの行は窓に掛かる検知だけから作るが、検知は同じ広げた読みのものを使う（行の範囲を覆う読みとして件数を合わせるため）。このため、毎回の問い合わせは窓（既定 2 時間）に加えて、窓の始まりの 4 時間前から今までの計 6 時間を読む（パターンごとに読む行の上限は同じ）。広げた範囲だけが行数の上限を超えたパターンは、窓の検知だけでまとめ、警告をログに残す。
- 処理し終えたイベントの ID を vCenter ごとに `event_pattern_record_cursors` に覚える。接続が切れた後の追いつきで、パターンの手順の種別のイベントが窓より古い時刻で入ったときは、次の回にその時刻から窓の始まりまでを別に読む（`EVENT_RETENTION_DAYS` より前は読まない）。前の回に記録したほかのホストの検知とまとまりを作れるよう、この範囲は前後に 4 時間広げて読む。この範囲が行数の上限を超えると、その範囲の検知は記録せず、範囲の時刻を警告に残す。カーソルは進めるので、その範囲は次の回から読まない（いつもの窓の検知は記録する）。この回は記録の始まりを進める（下の「読めない範囲があった回」）。
- 最初の回（カーソルが無い）は、窓（既定 2 時間）だけを読む。登録の直後に過去のイベントを取り込んだ vCenter では、最初の回がカーソルを作るまでに取り込んだ分は読まないことがあり、それより後に取り込んだ古い時刻のイベントは次の回に読む。記録の始まり（窓の始まり。最初の回で窓を行数の上限で省いたときはその回の時刻）は `recorded_since` に残る。
- 鍵の書き込みを一意の違反で戻した回は、カーソルを進めない（次の回に同じ範囲を読み直す）。
- イベントの ID が戻ったとき（SQLite ではイベントの表が空になると ID を使い回す。その vCenter のイベントが全部消えたときも同じに見える）は、カーソルより最大の ID が小さいことで見分け、警告をログに残して、その回は保持期間の範囲で読み直す。今の最大の ID より大きい ID で数えた記録の行は、数えた位置を 0 に戻す。表が空になった後、次の回までに前の最大の ID を超えるほどイベントが入ると、ID が戻ったと分からない。そのとき、使い回された ID のうちカーソル以下で窓より古い時刻のイベントは記録しない（窓の中のものは記録する）。
- PostgreSQL では、イベントの ID は確定の順と一致しない。記録の回が読む時点で確定していない小さい ID をカーソルが越えると、そのイベントが窓より古い時刻のときは読まない（窓の中なら次の回に読む）。
- **読めない範囲があった回は、記録の始まりを進める。** 次の回は、前の回より新しい ID のイベントを遅れて届いた範囲として読むので、保持期間の中でジョブが止まっていた間の検知は後から記録できる。読めないのは次の回で、そのときカーソルの `recorded_since` を、窓を行数の上限で省いた回はその回の時刻に、ほかは窓の始まりに進め、警告をログに残す。
  - 前の回が、イベントの保持期間（`EVENT_RETENTION_DAYS`）の始まりより前（止めていた間のイベントが削除で消えうる）。
  - 遅れて届いた範囲を、イベントの保持期間の始まりで切った。
  - 遅れて届いた範囲か、いつもの窓を、行数の上限で省いた。いつもの窓で省いたのはそのパターンだけだが、カーソルは vCenter ごとなので、その vCenter の全パターンの記録の始まりを進める。
- 過去の回数（タイムラインの `history`、一覧の API の `status`）は、記録の始まり（カーソルの `recorded_since` と、`DETECTION_RECORD_RETENTION_DAYS` の始まりの遅いほう）より後だけを数える。カーソルの `recorded_since` は、それより後に終わった検知をすべて記録したと言える確かな下限で、最初の回は窓の始まり、読めない範囲があった回は窓の始まり（窓を行数の上限で省いた回はその回の時刻）。それより前に終わった行は、表に残っていても数えない（間に読めなかった範囲がありうるため）。上の穴で記録の始まりが進むと、それまでの回数は数えなくなり、回数が 0 から数え直しになる。
- `not_recorded` は「記録していないため回数が分からない」で、0 回（初めて）ではない。理由（`reason`）は次の 4 つ。
  - `disabled`: `DETECTION_RECORD_INTERVAL_SECONDS=0` で記録を止めている。
  - `no_cursor`: その vCenter の記録の回がまだ無い。
  - `stale`: カーソルの最後の回（`updated_at`）が、`DETECTION_RECORD_INTERVAL_SECONDS` の 3 倍と 15 分の長いほうより前。ジョブが動いていない（`SCHEDULER_ENABLED=false` のプロセスだけが動いている、ジョブが失敗し続けている、など）。プロセスの設定ではなく DB の事実で決める。鍵の書き込みを一意の違反で戻した回も `updated_at` は進むので、その回は `stale` にならない。
  - `before_recorded_since`: 今の検知が記録の始まりより前に始まった。記録の始まりはアプリの時計、検知の時刻は vCenter の時計なので、2 つの時計がずれると境界の近くの判定もずれる。
- まとまりの回数は、同じクラスタかデバイスで 2 台以上のまとまりとして記録された回数で、1 台だけで起きた回は入らない（ホストの回数には入る）。APD は、回によってデバイスのまとまりとクラスタのまとまりを行き来しうるので、まとまりの回数は今の鍵の側だけを数え、少なく出ることがある。
- 1 行の大きさ（JSON の列、テストのデータで測った値）: 検知の単位は約 1.3 KB、30 台のまとまりは約 2.5 KB。500 台のまとまりは moid の一覧が約 6.5 KB 増える。見本と表示の見本の名前は 256 文字で切る（`name_snapshot` は 512 文字）。最悪の例（500 台のまとまりで、名前がすべて 1,024 文字）は、JSON の列と名前で約 17 KB、名前が日本語（1 文字 3 バイト）なら約 32 KB である。
- PostgreSQL では advisory lock で、記録のジョブを同時に 1 つだけ動かす。vCenter を消すと、その記録とカーソルも消える。
- **記録の始まりの決め方。** 記録の始まり（それより後に終わった検知はすべて記録した、という下限）は、次の遅いほうで決める（コードは `services/event_patterns/record_bound.py` の 1 か所）。
  - その回が読めた範囲の始まり（窓を読めた回は窓の始まり、窓を行数の上限で省いた回はその回の時刻）。
  - 記録の保持期間の始まり（`DETECTION_RECORD_RETENTION_DAYS`。0 は無し）。
  - 元のイベントから範囲を作る・作り直す回（最初の回と穴の回）だけ、**イベントが残っている始まり + 60 分**。イベントが残っている始まりは、`EVENT_RETENTION_DAYS` の始まりと、イベントの削除のジョブが実際に使った締め切り（`ingestion_state` の種類 `event-purge:cutoff` に vCenter ごとに残す）の遅いほう。60 分は、問い合わせが範囲の前に読む幅（パターンの `within_minutes` の最大）で、締め切りの直後に終わる検知は、締め切りより前の手順が消えて作れないため。
  - 今の値（後ろへは戻さない）。
  - 読む側と記録の削除は、イベントの保持期間を見ない（記録の行はイベントより長く残すので、見ると過去の回数がイベントの保持期間までしか数えられない）。
- **記録の削除と記録の始まり。** 削除のジョブは、`DETECTION_RECORD_RETENTION_DAYS` を過ぎた行（終わりが締め切りより前）を消す前に、各 vCenter のカーソルの `recorded_since` を締め切りまで進める（消した行が 0 件でも進める。締め切りより前に終わった行は消す対象なので）。今の値が締め切りより後なら動かさない。記録のジョブも、穴の回に記録の始まりを後ろへは戻さない。
- **設定を変えたとき**（変えた後に、過去の回数として「記録した」と告げる範囲に、記録していない検知が残らないか）:
  - `DETECTION_RECORD_RETENTION_DAYS` を延ばす・0（消さない）にする: 消した過去は戻らない。記録の始まりは、それまでの削除の締め切りのまま（延ばした分は、その後に記録した分から数える）。
  - `DETECTION_RECORD_RETENTION_DAYS` を縮める: 次の削除までも、読む側が保持期間の始まりとの遅いほうを告げる。
  - `DETECTION_RECORD_WINDOW_MINUTES` を変える: 変えた後の回から効く。記録の始まりは時刻で保存しているので、過去の範囲は変わらない。窓を狭くしても、前の回より新しい ID のイベントは遅れて届いた範囲として読む。窓を `EVENT_RETENTION_DAYS` より長くしても、最初の回と穴の回は、イベントが残っている始まり + 60 分より前を記録したと告げない（窓の前の部分は、残っているイベントだけで作った検知を書くが、回数の範囲には入れない）。
  - `DETECTION_RECORD_INTERVAL_SECONDS` を 0 にして止める: 止めている間は `not_recorded`（`disabled`）。再開すると、イベントの保持期間の中の分は遅れて届いた範囲として読み、それより長く止めていたときは記録の始まりを進める。削除のジョブは止めている間も動き、記録の始まりを進める。
  - `EVENT_RETENTION_DAYS` を縮める: 記録の前にイベントが消えうるのは、前の回がイベントの残っている始まり + 60 分より前のときと、遅れて届いたイベントがそれより古いときで、どちらも穴として記録の始まりを進める（判定は変えた後の値と、削除のジョブの締め切りの遅いほうで行う）。
  - `EVENT_RETENTION_DAYS` を延ばす: すでに消したイベントは戻らない。削除のジョブが残した締め切りを使うので、延ばした後の回も、消した期間を記録したとは告げない。`EVENT_RETENTION_DAYS` は 1 以上で、0（消さない）は無い。
  - まとめる幅（パターンの時間幅とまとまりの幅）と行数の上限（10,000 行）は設定ではなくコードの値。コードで変えたときは、変えた後の回から効き、過去の行は作り直さない（前の幅で 1 回分とした行はそのまま数える）。

**収集の実行の履歴**

`collector_run_states` は、収集処理と vCenter の組ごとに最新の 1 件だけを持ち、次の実行で上書きする。経過を後から確かめられるよう、実行 1 回ごとの履歴を `collector_runs` に 1 行ずつ残す（Issue #571）。組み込みの収集処理も外部プラグインも、同じ実行の処理（`plugins/runtime.py` の `run_collector_for_vcenter`）で記録する。

| 列 | 内容 |
|---|---|
| `collector_id`, `collector_version`, `vcenter_id` | 収集処理とその版、vCenter。vCenter を削除すると行も消える |
| `started_at`, `finished_at` | 開始と終了の時刻（アプリの時計、UTC）。`started_at` は最新の 1 件の `last_started_at` と同じ値 |
| `status` | `ok` か `failed`。無効な収集処理と、前の回がまだ動いていて飛ばした回は、実行していないので残さない。アプリの停止などで取り消された（`CancelledError`）回も記録しない |
| `events_inserted`, `metrics_inserted`, `logs_inserted` | 取り込んだ件数（重複で捨てた行は数えない） |
| `truncated` | 1 回の上限（イベントとタスクは 100 ページ × 500 件）に達して読み残した回。リモートログの収集では、1 回・1 種類あたりの割り当てを使い切って読み残した回。続きは次の回に読む。**`builtin.vcenter.host_top_vms` では意味が違い**、対象の VM を上限で絞った回と、時間の予算で VM の読み取りを打ち切った回に立つ。上限を超えた VM は次の回にも読まない（[VM の性能値の常時の取得](#vm-の性能値の常時の取得)） |
| `error_type` | 失敗した回の例外の型の名前。外部プラグインはプラグイン側の型の名前（またはワーカーの定型句）、タイムアウトは `TimeoutError` |
| `error_message` | 最新の 1 件の `error_message` と同じ要約。秘密の値を含みうる例外の文言は載せない（「4.1.1 プラグインの失敗を調べる」） |

履歴の書き込みは、収集のデータとは別のトランザクションで行う。書き込みに失敗しても、取り込んだデータ・カーソル・最新の 1 件はそのまま残り、`failed to record collector run history` の行がアプリのログに出る（履歴が 1 行欠ける）。

アプリの停止などで実行の途中に取り消された回は、履歴にも最新の 1 件にも結果が残らない（最新の 1 件は `running` のまま、次の実行で上書きされる）。

履歴は `GET /api/plugins/collectors/runs` で、イベントを取りこぼさずに取った範囲（`event_collection_spans`）は `GET /api/plugins/collectors/event-spans` で、期間を指定して読める（[バックエンドガイド](../development/backend.md#25-収集ダイジェストチャット)）。

開始から `COLLECTOR_RUN_RETENTION_DAYS`（既定 30、0 で削除しない）日を過ぎた行は、定期の削除（`PURGE_INTERVAL_HOURS` ごと）で消す。最新の 1 件（`collector_run_states`）は消さない。行は収集処理 1 つ・vCenter 1 台につき実行 1 回で 1 行増える。既定の間隔では、組み込みの収集処理だけで vCenter 1 台あたり 1 日約 2,600 行（イベントとタスクが 120 秒ごとに各 720 行、4 つのメトリクスの収集処理が 300 秒ごとに各 288 行）、30 日で約 7.8 万行になる。外部プラグインを足すと、その間隔の分だけ増える。`EVENT_POLL_INTERVAL_SECONDS` を下限の 10 秒にすると、イベントとタスクだけで 1 日 17,280 行になる。行が多い環境では、この値を短くする。

#### データストアごとの遅延の収集

`builtin.vcenter.host_top_vms` は、ホストの性能カウンタの値から、データストアごとの遅延を作る（Issue #563。既定で有効。**実機では未確認**）。見方と止める設定は [プラグインのガイド](../userguide/plugins.md#62-データストアごとの遅延)。

- 追加の要求は、収集の最後に送る 1 つ（データストアの名前と `summary.url`）だけで、性能カウンタの問い合わせは増えない。ホストの遅延の値が 1 つも無い回は送らない。
- この要求は 30 秒、その後の切断は 5 秒で必ず終わらせる。コレクタの上限（`timeout_seconds`、既定 300 秒）までの残りが少ないときは、切断の 5 秒と余裕の 2 秒を引いた残りまでに縮め、残りが無ければ要求を送らない（上限を 7 秒以下にすると、データストアの行はできない）。どの場合も、その回のデータストアの行が無いだけで、ホストと VM の行は残り、実行の結果は `ok` になる。
- **接続と、ホストと VM の読み取りそのものが上限を超えた回は、今までどおり失敗になり、すべての行を失う。**
- **ホスト名の問い合わせ（DNS）だけは途中で止められない。** 接続を開き直すので、名前で登録した vCenter では、収集のたびに問い合わせが 1〜2 回増える。
- 接続を開き直した後もログインが続くことは、実機で未確認である（vcsim では続く）。続かない環境では、データストアの行ができず、収集のたびに vCenter にセッションが残りうる（vCenter の側の時間切れで消える）。下の `read failed` が続くときは、この機能を止める。

| ログ | 意味 |
|---|---|
| `datastore latency vcenter_id=… instances=5 matched=3 unmatched=1 ambiguous=1` | 対応を取れずに捨てた値がある。`unmatched` は合うデータストアの無い数、`ambiguous` は同じ識別子のデータストアが 2 つ以上ある数。両方が 0 に戻った回は INFO で 1 回出る |
| `datastore latency read failed vcenter_id=… error=…` | データストアの要求が失敗した（例外の型の名前だけ）。戻った回は INFO の `read recovered` |
| `datastore latency read skipped vcenter_id=…: no time left before the collector timeout` | コレクタの上限までの残りが無く、データストアを読まなかった。続くときは `timeout_seconds` を延ばす。VM の常時の取得が有効なときは、末尾が `collector timeout or the end of the read budget` になり、時間の予算（`read_budget_seconds`）が尽きた回にも出る |
| `collector disconnect timed out plugin_id=… vcenter_id=… limit_seconds=5.0` | 切断が上限で切れた。vCenter にセッションが残りうる。起きた回ごとに出る |
| `collector disconnect failed plugin_id=… vcenter_id=… error=…` | 上限つきの切断を始められなかったか、片付けに失敗した（例外の型の名前だけ）。起きた回ごとに出る |

**すぐに失敗したログアウト（接続の切断、503、壊れた応答）は、どのログにも出ない**（pyVmomi が例外を捨てるため。以前からの動き）。`collector disconnect` の 2 つが出ていなくても、セッションが残ることはある。

`datastore latency` で始まる WARNING は、内容が変わったときと、同じまま 24 時間たったときだけ出す（アプリの再起動と設定の再読み込みの後は、もう 1 回出る）。URL・識別子・名前は出さない。

#### VM の性能値の常時の取得

`builtin.vcenter.host_top_vms` の `vm_metrics_enabled`（既定 `false`。**実機では未確認**）を有効にすると、電源の入った VM の 4 つの指標を毎回記録する（Issue #563）。設定と DB の大きさの目安は [プラグインのガイド](../userguide/plugins.md#63-vm-の性能値の常時の取得)。無効のときは、vCenter への要求も記録も変わらない。

- 対象の VM が載るホストごとに、VM 50 台までの性能カウンタの問い合わせを送る。高負荷のホストでは、同じ問い合わせで上位の VM の記録も兼ねる。1 つの問い合わせが失敗しても、ほかの組は残る。毎回失敗する VM が 1 台あると、同じ組の最大 49 台も毎回読めない。
- VM の読み取りは、`read_budget_seconds`（既定 240 秒）の終わりと、コレクタの上限から切断の 5 秒・余裕の 2 秒を引いた時刻の、早い方までに終わらせる。データストアの遅延を読む回は、そのための 30 秒（残りが 60 秒より短いときは、残りの半分）をさらに引く。応答が返らない問い合わせも、その時刻に切る。切断も 5 秒で終わらせる。**接続と、ホストの読み取りには時間切れが無い**。
- **収集の同時実行の枠（`INGESTION_CONCURRENCY`、既定 3）は、イベントとタスクを含むすべての収集処理と、すべての vCenter で共有する。** 応答の遅い vCenter では、この収集が枠の 1 つを、既定の予算と切断を合わせて最大約 245 秒使い（接続に時間がかかれば、その分も足される）、枠が埋まっている間はほかの収集が待つ。
- VM を読む前にも接続を開き直すので、名前で登録した vCenter では DNS の問い合わせがさらに 1〜2 回増える。開き直した後にログインが続かない環境では、高負荷のホストの上位を含む VM の行がすべて無くなる（実機では未確認。vcsim では続く）。下の `QueryPerf failed` で `failed` と `queries` が同じ数のまま続くときは、この機能を止める。

| ログ | 意味と対処 |
|---|---|
| `VM metrics limited vcenter_id=… eligible=350 limit=200 unknown=0` | 対象の VM が上限を超え、350 台のうち 200 台に絞った。**残りは次の回にも読まない。** 必要なら `vm_metrics_limit` を上げる |
| `VM metrics targets unknown vcenter_id=… eligible=150 limit=200 unknown=3` | 電源の状態かテンプレートかを読めず、対象にしなかった VM がある。収集のアカウントの権限を確かめる。この数だけでは `truncated` は立たない |
| `VM metrics stopped by the time budget vcenter_id=… read=150 skipped=50` | 時間の予算で打ち切った。毎回続くと、同じ VM が読めないままになる。上限を下げるか、`read_budget_seconds` と `timeout_seconds` を延ばす |
| `VM metrics QueryPerf failed vcenter_id=… failed=1 queries=8 error=…` | 失敗した問い合わせの数と、例外の型の名前。この失敗では `truncated` は立たない |

どれも、始まった回と、続いたまま 24 時間たったときだけ WARNING で出し、直った回に INFO で 1 回出す。台数が変わっただけでは出し直さない（`QueryPerf failed` だけは、失敗した数か例外の型が変わったときにも出す）。VM を 1 台も読まなかった回は、読み取りが直ったとはみなさない。VM とホストの名前・moid は出さない。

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

`INCIDENT_TIMELINE_SNAPSHOT_RESULT_RETENTION_DAYS` が 0 でないときは、同じ条件（紐付いていない・作成時刻が古い）の自動のスナップショットに付いた発火時の材料（表 `alert_evidence_captures` の `evidence_payload`、Issue #577）も同じジョブで消す。材料の行と収集の状態は残す。

<a id="発火時の材料の行"></a>

**発火時の材料（Issue #577）:**

アラートのルールごとに、発火の時点の材料（前後のタイムライン・実行中のタスク・対象の状態など）を残す機能。ルールごとの設定で、新しいルールも既存のルールも既定はオフ（設定 → アラートのルールのチェック「発火の時点の材料を保存する」。admin だけ。利用者ガイドの alerts.md §4）。対象のルールが無いあいだ、集めるジョブ `collect_alert_evidence`（60 秒ごと）は読み取りの問い合わせ 2 本だけで終わる（書き込みのトランザクションは始めない）。

| 設定 | 既定 | 説明 |
|------|------|------|
| `ALERT_EVIDENCE_MAX_PER_KEY_PER_DAY` | 3 | 同じルールと対象の材料を 24 時間の窓で何件まで集めるか（1〜100）。超えた発火は材料の行を `skipped`（理由は上限）で作る |
| `ALERT_EVIDENCE_MAX_PER_DAY` | 50 | 全体の材料を 24 時間の窓で何件まで集めるか（0〜1000）。0 は新しい材料の行を作らない（`skipped` の行も作らない）。集めている途中の行は最後まで集める |
| `ALERT_EVIDENCE_AFTER_MINUTES` | 30 | 発火の後ろの幅（分、1〜360）。この時刻を過ぎてからタイムラインを集める |
| `ALERT_EVIDENCE_DEADLINE_HOURS` | 6 | 発火からこの時間（1〜48）を過ぎても集め終えない材料は失敗（期限切れ）にする。`ALERT_EVIDENCE_AFTER_MINUTES` に取り込みの間隔の分（下の 2 段目の待ち）を足した時間より長くする（短いと起動しない。既定の間隔では、6 時間に対して `ALERT_EVIDENCE_AFTER_MINUTES` は 353 分まで） |

- 集め方は 2 段。発火の直後に実行中のタスク・状態などを集め（1 段目）、`ALERT_EVIDENCE_AFTER_MINUTES` を過ぎ、さらに取り込みの間隔の分（`EVENT_POLL_INTERVAL_SECONDS` と `PERF_SAMPLE_INTERVAL_SECONDS` の大きいほう + 60 秒。既定で 6 分）待ってから、前後のタイムラインを 1 回に 1 件だけ集める（2 段目。期間の終わりは `ALERT_EVIDENCE_AFTER_MINUTES` の時刻のまま。手動でタイムラインを開くのと同じ重さで、集計の枠を 1 つ使う）。タイムラインが行数の上限に当たると、期間の始まりを発火の 30 分前に寄せて 1 度だけ集め直す。
- 状態が `failed` でも、材料が無いとは限らない（2 段目の失敗では 1 段目の材料が残っていることが多い）。失敗の理由の文に、材料を残しているかを書く。
- 移行 `a577e1b2c3d4` は `alert_evidence_captures` に NULL 可の列を 2 つ（`requested_from`・`requested_to`、2 段目で求めた期間）足すだけで、既存の行は書き換えない。
- 移行 `a577f1b2c3d4` は `alert_evidence_captures` に NULL 可の列を 2 つ（`rule_type`・`rule_created_at`、行を作った時点のルールの種類と作成の時刻）足し、既にある行は今のルールの値で埋める（ルールが消えた行は NULL のまま）。表は作り直さない。SQLite ではルールを消して作り直すと同じ ID が使われることがあるため、ジョブは行に写した種類で集め、上限は ID と作成の時刻の組で数える（消したルールの行は、新しいルールの上限に数えない）。
- 上限に数えるのは、集めている途中か集め終えた行と、材料か結果が残る失敗の行。上限で外した行（`skipped`）と、材料も結果も空の失敗の行は数えない。複数のプロセスで動かすと、上限を少し超えうる。
- 集めるもの: 前後のタイムライン（自動のスナップショットの結果）、実行中のタスク、対象の今の状態と状態の変化、データストアのマウントの状態、影響範囲、原因 VM（対象がホストのとき）、アラームの区間、障害パターンの検知の記録。集めないもの: LUN・パスの状態、NFS の接続先（サーバーとパス）。
- 種類が `event_score`（イベントのスコア）のルールは、前後のタイムラインだけを集める。タイムラインは対象で絞らず、全 vCenter の分になる。1 段目の材料（実行中のタスク・状態など）は集めないが、発火ごとに全体の上限を 1 件使う。`config.key_by` が `entity` のルールは、通知の対象（分からなければ vCenter）に絞って、1 段目の材料も集める。
- 材料と、材料の行のある自動のスナップショットの結果は、インシデントの LLM の要約に渡さない（インシデントに紐付けても渡さない）。
- 材料は調査資料の出力に入る（タイムラインのスナップショットの出力の `evidence.json`、インシデントの出力の `evidence/`。viewer 以上が出力できる）。出力したファイルは外へ渡りうるので、材料に入る対象の名前・状態・検知の記録のデバイス ID なども、外に渡す前の確認の対象になる。LUN・パス・NFS の接続先は集めないので入らない。
- 監査ログ（イベント `alert_rule.capture_evidence`）に残るもの: 作成と変更で `capture_evidence` を送ったとき（値が変わらなくても残る。`operation=create` / `update`、ルールの ID と送った値）、読み込みで切り替わったルールがあるとき（`operation=import`、`enabled=` と `disabled=` の数）、材料を集める設定のルールを消したとき（`operation=delete`。削除の API ではルールの ID と `deleted=1`、読み込みの消す指定では `deleted=` の数だけ）。ルールの名前と `config` のほかの値は書かない。読み込みの応答にも、切り替わった数（`capture_evidence_enabled`・`capture_evidence_disabled`）が入る。
- 無効に戻すと新しい材料は作らず、集めている途中のものは最後まで集める。止め方:
  - すべてを止める: `ALERT_EVIDENCE_MAX_PER_DAY=0` にして再起動する。
  - ルールごとに止める: 設定 → アラートで、印「材料を保存」の付いた行を開き、チェックを外して保存する。API では、`GET /api/alerts/rules` の応答で `config.capture_evidence` が `true` のルールを探し、そのルールの `config` に `"capture_evidence": false` を入れて `PATCH /api/alerts/rules/{id}` で送る（admin。`revision` も送る）。
- ジョブのログの読み方:
  - `alert evidence run expired= first_stage= failed= second_stage=`: 何かを処理した回だけ出る。`expired` は期限切れで失敗にした行の数、`first_stage` は 1 段目を集め終えた行の数、`failed` は 1 段目で失敗した行の数（一時的な失敗で次の回にやり直す分も含む）、`second_stage` は 2 段目の 1 件の結果（`complete`・`failed`・`busy`（集計の枠の空き待ち）・`retry`（次の回にやり直す）・`gone`（先に閉じられた）、動かさなかった回は `None`）。
  - `alert evidence run failed error=`: 1 回全体の失敗。`error=` は例外の型の名前の連鎖。続くときは DB の状態を確かめる。
- 材料の行は自動のスナップショットと同じ保持期間（`INCIDENT_TIMELINE_SNAPSHOT_RETENTION_DAYS`、既定 90 日）で消え、インシデントに紐付いたものは残る。通知履歴が先に消えても材料は残る（通知履歴への参照だけが外れる）。
- 大きさの見積もり（実測ではない）: 材料の上限は 1 件 8 MiB だが、タイムラインの結果を含めて 1 件 0.5〜1 MB 程度を見込む。全体の上限（既定 50 件/日）まで毎日集め、保持期間を 90 日にすると、最悪で 2〜4.5 GB 程度になる。ディスクの見積もりでは、上限と保持期間をこの目安で掛け合わせる。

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
- 通知の規則で知らせなかった行は `channel=none`, `success=null`, `delivery_status=skipped` で、`notify_reason` に理由が入る。Webhook にだけ伝えた行（`webhook_only`）は、Webhook の配送の結果が入る。
- SMTP または宛先未設定は `channel=none`, `success=null`, `delivery_status=skipped`（未送信）。再送対象にしない。Webhook も通知先にあるルールでは、Webhook には送り、履歴は 2 つの配送のまとめ（`channel=multiple`）になる。既存の待機通知も配送時に設定が未完備なら未送信で終了する。
- テンプレート描画エラーは失敗履歴を残し、再送しない。スナップショット保存失敗はメール配送を止めずログに残す。メール未設定でも自動スナップショットの保存を試みる。
- 件名・本文のテンプレートは `ALERT_TEMPLATE_FIRING_PATH`・`ALERT_TEMPLATE_RESOLVED_PATH`・`ALERT_TEMPLATE_STALE_PATH` で差し替えられる（1 行目が件名）。組み込みのテンプレートは、件名と `Resource:` に変数 `resource_label` を使う。ホストごとに通知するルール（既定）では `resource_label` は `context_key` と同じ値なので、出力は前の版と変わらない。障害パターンのルールで **通知のまとめ方** を「まとめて通知」（`config.grouping: "shared"`）にすると、2 台以上のまとまりの `context_key` が `{vcenter_id}:@cluster/{クラスタの moid}:{パターン}`・`{vcenter_id}:@device/{デバイス ID}:{パターン}` になり、`resource_label` は「クラスタ cl01（ホスト 16 台）」「デバイス naa.xxx（ホスト 3 台）」のような表記になる。差し替えたテンプレートは `context_key` のまま動くが、件名を読みやすくするなら `resource_label` に書き換える。`stale` の組み込みのテンプレートは、理由を変数 `stale_reason` で出す。今のルールではいつも `metric data is outdated` で、文面は前の版と変わらない。
- イベントの対象の moid が `@` で始まる行は、障害パターンの判定に使わず、`Skipped … event rows whose moid starts with '@'` の警告をログに出す（通知の鍵の印と取り違えないため。今の vCenter の moid の形には出ない見込み）。警告は、同じ vCenter・moid・パターンの組ごとに、プロセスを起動してから 1 回だけ出す（評価や画面を開くたびには繰り返さない。覚える組は 1,024 までで、超えたら覚え直すので、同じ組をもう一度警告することがある）。
- 障害パターンのルールの **通知のまとめ方** を切り替えたとき（ホストごと ⇔ まとめて通知）は、送り直さない。まとめて通知するルールは、ホストごとの通知の状態を表 `alert_event_pattern_units` に持ち、ホストごとに通知するルールと同じ規則で、通知するかどうかと時期を決める（まとめる設定は、通知するかどうかと時期をホストごとの判定のまま変えず、同じデバイス ID かクラスタの 2 台以上で検知したまとまりの中のホストを、まとまりの通知で知らせる（同じ評価で通知するホストは、まとまりごとに 1 通））。切り替えたときは、ホストの鍵の状態とこの表の間で状態（発火の時刻・最後の通知の時刻・手動の解消）を写すので、再通知間隔もそのまま続く。
- `alert_states` の行（通知履歴・概要に出る鍵）は、ホストごとの状態から写す。台数やまとまりの形が変わったときは行が付け替わるだけで、前の行は回復のメールなしで解消する（Webhook に知らせていれば、Webhook にだけ伝える。F)）。手動で解消した行は、その行のホストをすべて解消にし、ホストは新しい検知が来るまで解消のまま。
- `naa.`・`eui.` のデバイスがローカルか共有かは、データストアと LUN の対応の記録（`storage_mapping_sync` のジョブ、表 `inventory_datastore_devices`）の、検知の始まりの時刻の行で決める（Issue #573 の PR G）。ホストで修飾した要素だけに当たればローカルとしてクラスタでまとめ、修飾なしの要素だけに当たれば共有としてデバイスでまとめる。記録が無い・記録を始める前（`mapping_first_success_at` と、今 − `STORAGE_MAPPING_RETENTION_DAYS` の遅いほうより前）・両方に当たる、のどれかなら接頭辞だけで決める。ジョブを止めた・失敗が続く場合も、その時点で開いている行を使い、カードには「対応の記録が止まっていたため、古い可能性があります」と添える（最後の成功から `STORAGE_MAPPING_INTERVAL_SECONDS` の 2 倍を超えた時点の検知）。対応の表やクラスタの関係の読み取りが失敗しても、通知・タイムライン・概要は止まらない（対応の表は接頭辞だけ、関係はクラスタでまとめずに続け、警告のログに例外の型の名前だけを残す）。分類が変わってもまとまりの行が付け替わるだけで、通知するかどうかと時期はホストごとの判定のままなので、記録が欠けても通知は抜けない。データストアの名前はタイムラインのカードにだけ出し、通知・調査資料の出力には入れない。評価のたびに、ジョブの状態を全 vCenter で 1 回、対応の表を vCenter ごとに 1 回（デバイスの要素 500 件ごとに 1 回）読む。読むのは、同じパターン・vCenter のストレージの検知のホストが 2 台以上ある（デバイス ID の無い APD のホストも数える）ときで、`naa.`・`eui.` のデバイスについてだけ引く。通知と概要はデータストアの名前を読まず、名前を読むのはタイムラインの画面だけ。
- まとめて通知する鍵の通知を登録したときの表記（台数つき）は `alert_history.resource_label` に残り、通知履歴・インシデントへの写し・タイムラインはこれを出す。概要の発火中の行は、状態の `alert_states.resource_label`（今のメンバーの表記）を出す（配信のやり直しで時刻が進んだ前の発火の通知や、解消の通知の表記は当たらない）。ホストごとの通知の行と、この列を足す前の行は空（NULL）で、今までの表示のまま。
- SMTP受理後の切断、または送信後の結果保存失敗では重複メールが起こり得る。固定 Message-ID は追跡用であり、重複排除を保証しない。
- 回復・ルール無効化後も確定済みの発火通知は配送する。履歴／ルールの削除は待機中通知も削除するが、送信開始済みメールは取り消せない。
- 再送はアラート状態や event_score の cooldown を更新しない。旧バージョンの失敗履歴は自動再送しない。
- イベントスコア型と障害パターン型の評価が手動の解消と重なると、そのルールの評価を丸ごと戻し、次の評価（既定 60 秒後）でやり直す。ログに `alert state changed during evaluation; deferred rule_id=...`（INFO）が出る。**限界:** 評価の範囲（`ALERT_EVENT_EVAL_LOOKBACK_HOURS`、既定 1 時間）から出る直前（最も古い側）の約 60 秒にあり、まだ数えていないイベント（取り込みが遅れたものなど）は、やり直すまでに範囲から出て、知らせられないことがある。

監視:

- 通知履歴の `delivery_status` は `pending`（配送待ち）、`retrying`（再送待ち）、`succeeded`、`failed`、`skipped`。再送しても1通知1行を更新する。通知先ごとの結果は `GET /api/alerts/history` の `deliveries` にある。`failed` のうち、再送の期限を過ぎて打ち切ったものは `deadline_exceeded` が true。
- `success` は配送待ち・未送信で null、再送待ち・最終失敗で false、成功で true。`attempt_count`、`last_attempt_at`、`next_attempt_at` を確認する。旧履歴の試行回数は不明（null）。
- `notified_at` は配送待ちでは登録時刻、試行後は最新試行時刻。待機通知は保持期間パージから除外する。
- `alert delivery complete queued=... oldest_age_seconds=... succeeded=... retrying=... failed=... skipped=...` で残件数・最古の待機時間・サイクル内結果を確認する。`failed > 0` は、打ち切りか、再送しない失敗の調査対象。
- `Alert delivery failed history_id=...; continuing batch` は配送途中のDB等の異常。後続の配送を続行し、残った送信予定は再試行する。
- `alert notification delivery job failed` と `alert evaluation job failed` はジョブ全体の異常。SMTP未設定の警告も、メール必須運用では監視する。
- 本文・宛先は未配送の間DBに保存される。配送終了時にoutbox（`alert_delivery_outbox`）を削除し、本文を含まない結果履歴と、通知先ごとの配送の結果（`alert_deliveries`。本文と宛先は含まない）は従来の保持期間で管理する。

#### F) Webhook

アラートを Webhook に送る設定（Issue #576）。**2 つがそろったルールだけが送る。** 送り先を `ALERT_WEBHOOKS` に書いて再起動し、ルールの通知先（`notify_targets`）に `webhook:名前` を入れる。通知先は、設定 → アラートのルールの **通知先** で選ぶ（admin だけ）。API（`PATCH /api/alerts/rules/{id}`）と、JSON の読み込みでも入れられる。設定にある名前は `GET /api/alerts/webhooks` で分かる（URL と鍵は返さない）。

| `notify_targets` | 送り先 |
|---|---|
| `null`（既定） | メールだけ |
| `["email", "webhook:ops"]` | 両方。片方の設定の誤りや失敗は、もう片方を止めない（下のテンプレートの誤りを除く） |
| `["webhook:ops"]` | Webhook だけ。**発火のメールは届かない**（下の「前に知らせた先」） |
| `[]` | 新しい発火はどこにも送らない（下の「前に知らせた先」）。通知履歴（未送信）と、発火のときの自動のスナップショットは残る |

- **上げる前に、保存済みの通知先を確かめる。** 0.2.0 の後の開発中の版で保存した `notify_targets` は、この版に上げた時点から効く。`GET /api/alerts/rules` で、`notify_targets` が `null` でなく `email` を含まないルールを探し、メールを受け取り続けるなら `null` に戻すか `email` を足す。0.2.0 から直接上げるときは、保存された値が無いので要らない。
- `email` を含まないルールがあると、起動のときに `Alert rules whose notify_targets do not include email: webhook_only=… empty=…` の警告を 1 行出す（件数だけ。無効のルールも数える）。意図した設定なら、そのままでよい。
- `ALERT_WEBHOOKS` に無い名前の分は送らず、通知履歴に「送り先 … が ALERT_WEBHOOKS にありません」と残す（未送信。メールへは切り替えない）。
- **前に知らせた先。** 通知先を変えても、`stale`・回復・手動の解消は、発火を知らせた先へ送る。前にメールで知らせたアラートの **データ古い**・回復・手動の解消のメールは、`email` を外した後（`[]` を含む）でも届くことがある。
- **テンプレートの誤りは、Webhook も止める。** `ALERT_TEMPLATE_*_PATH` のテンプレートを描画できないと、件名と本文を共有するので、`include_details: false` の送り先も含めて、その通知の全部が `failed` になる（再送しない）。
- 今の種類のルール（メトリクス・種別ごとのイベントスコア・障害パターン）には、件数の上限が無い。100 台が一度に発火して戻れば、発火と回復で 200 件を送る。
- **メールに無い通知が Webhook には届く。** 条件に当たる新しい発生を確かめられなくなった・ルールの対象から外れた・障害パターンのまとめ先が変わった、のどれかで画面のアラートが閉じるとき、メールは今までどおり送らず、Webhook にだけ `resolved` を送る（受け側に開いたまま残さないため）。JSON の `reason` は順に `quiet`・`out_of_scope`・`moved` で、回復は `recovered`、手での解消は `manual`。`moved` の `resolved` と `firing` は、**対になるとは限らない**（片方だけのことも、まとめ先の `firing` が `reason` の無い普通の発火のこともある）。受け側では、アラートごとに `alert_uid` で開閉する。同じ `alert_uid` では、受け取った `resolved`・`firing` のうち最も大きい `sequence` より小さいものは捨てる（遅れて届いた古い通知。`stale` の番号は比べない）。通知履歴の理由は「メールには送らず、Webhook だけに伝えます」。

| 環境変数 | 内容 |
|---|---|
| `ALERT_WEBHOOKS` | 送り先の一覧（JSON の配列、10 件まで） |
| `ALERT_WEBHOOK_CA_BUNDLE` | 社内の CA の証明書（PEM）のパス。OS 既定の信頼ストアに**追加で**使う（`SMTP_CA_BUNDLE` は、既定の代わりに使う）。読み込めなければ起動しない。Docker でのマウントのしかたは `SMTP_CA_BUNDLE` と同じ |
| `ALERT_WEBHOOK_ALLOW_LOOPBACK` | `true` で、同じホスト（`127.0.0.1`・`::1`）へ送れる。手元の確認用で、`APP_ENV=production` では起動しない |
| `APP_PUBLIC_URL` | 利用者のブラウザから見たこのアプリの URL（例 `https://vea.example.com`）。本文に通知履歴の画面へのリンクを入れる。未設定ならリンクを省く |

`ALERT_WEBHOOKS` の 1 件の項目:

| 項目 | 必須 | 内容 |
|---|---|---|
| `name` | ○ | 送り先の名前。英数字で始まる 64 文字までの英数字・`.`・`_`・`-`。画面・ログ・起動の誤りの文に出るので、秘密の値を書かない |
| `url` | ○ | 送り先。`https://` で始める（`http://` は `APP_ENV` が `production` でないときだけ） |
| `format` | | `json`（既定）・`teams`・`slack`（下の「Teams と Slack」） |
| `secret` | | 署名の鍵。`json` だけ |
| `authorization` | | `Authorization` ヘッダーの値（例 `Bearer …`）。`json` だけ |
| `include_details` | | 既定は `false` で、対象・vCenter・イベントの本文を送らない。`true` で、メールと同じ件名・本文と対象を足す。メトリクス、種別ごとのイベントスコア、障害パターンのホストごとの通知では、`true` でも JSON の `resource` と `vcenter` は null（障害パターンのまとまりの通知では `vcenter` だけ null）。対象は `subject` と `text` から読む |

```dotenv
ALERT_WEBHOOKS='[{"name":"ops","url":"https://hooks.example.com/alerts","secret":"change-me"}]'
APP_PUBLIC_URL=https://vea.example.com
```

- `.env` では、全体を `'` で囲んで 1 行で書く。変えたらアプリを再起動する（Docker Compose ではコンテナを作り直す）。URL と鍵を含むので、`.env` は `SMTP_PASSWORD` と同じように守る。
- 値の中の `${名前}` は、`.env` を読むときに環境変数の値へ置き換わる。URL や鍵に `${` を含めない。
- **送れない宛先。** 送る直前に名前を解決し、1 つでも次に当たれば送らない: クラウドの事業者のメタデータなどのアドレスとして知られているもの（`169.254.169.254`・`fd00:ec2::254`・`100.100.100.200`・`168.63.129.16`・`192.0.0.192`・`fd20:ce::254`。どの事業者のものかは、公式の文書では確かめていない）、リンクローカル、マルチキャスト、未指定、予約、ループバック。社内のプライベートのアドレスには送れる。NAT64 のアドレス（`64:ff9b::/96`）も断るので、DNS64 だけの環境からは社外へ送れない。URL に IP か `localhost` を直接書いたときは、起動のときに断る。
- **本番では `APP_ENV=production` を必ず設定する。** 未設定は `development` とみなし、`http://` の送り先と `ALERT_WEBHOOK_ALLOW_LOOPBACK=true` が通る。このどちらかがあると、起動のときに `Webhook settings that APP_ENV=production rejects are in use` の警告を 1 行出す（送り先の名前だけを書く）。
- **直接の接続だけ。** `HTTPS_PROXY` などのプロキシの環境変数は使わない。リダイレクトは追わない。証明書の検証は切れない。
- **署名の検証（受け側）。** `secret` を設定した送り先には、`X-VEA-Timestamp`（送る直前の UNIX 秒）と `X-VEA-Signature`（`v1=` と、`時刻 + "." + 本文` の HMAC-SHA256 の 16 進）を付ける。受け側は、本文を JSON として読む前のバイト列で計算し、時刻が 5 分より古いものも断る。同じ通知の送り直しでは、本文は同じで、時刻と署名だけが変わる。重なりは `delivery_id` で見分ける。

  ```python
  import hashlib, hmac, re, time

  def verify(secret: str, timestamp: str, signature: str, body: bytes) -> bool:
      # ヘッダーが無いときは "" を渡す。壊れた値でも例外にせず、False を返す。
      if not re.fullmatch(r"[0-9]{1,12}", timestamp) or abs(time.time() - int(timestamp)) > 300:
          return False
      expected = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
      return hmac.compare_digest(f"v1={expected}".encode(), signature.encode("utf-8", "replace"))
  ```

**Teams と Slack**（2026-12-26 に公式の文書で確かめた。実際の投稿では確かめていない）:

- **Teams** は、Workflows の「When a Teams webhook request is received」で受ける。Teams のチャネルのメニューの「Workflows」で、Webhook を受けてチャネルに投稿するテンプレートから作り、出てきた URL を `url` に書く。認証は「Anyone」（だれでも）にする。ほかの認証は、期限のあるトークンが要るので使えない。作り方は [Microsoft の文書](https://learn.microsoft.com/en-us/microsoftteams/platform/webhooks-and-connectors/how-to/add-incoming-webhook)。旧来の Incoming Webhook（Office 365 コネクタ）は 2026 年 5 月に終わったので、その URL は使えない。
- **Slack** は、Slack アプリの Incoming Webhooks で URL を作る。作り方は [Slack の文書](https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks)。
- **`secret` と `authorization` は使えない。** どちらかがあると起動しない。URL を知っていれば誰でも投稿できるので、URL を鍵と同じように守る。
- **Teams で `succeeded` でも、投稿されたとは限らない。** Workflows が受け付けた所までしか分からない。投稿の失敗は、Power Automate の実行の履歴で確かめる。流れは、90 日間使われない・失敗が 14 日続くなどで止まることがあり、持ち主が組織を離れると管理する人がいなくなる。共同の所有者を足しておく。
- **頻度。** 製品の上限に合わせ、Slack は 1 秒に 1 件、Teams は 5 分に 20 件までにする。一度に多く出ると、Teams では 20 件ごとに約 5 分遅れる。送り先の名前ごとに数えるので、同じチャンネルや、同じ持ち主の流れを、2 つの名前で使わない。
- **同じ投稿が 2 回出ることがある。** 届いたのに応答を受け取れなかったときは、もう一度送る。チャットは、同じ通知や古い通知を番号で捨てない。投稿の「照合用」の通知の番号が同じなら、同じ通知である。
- `format` は、その送り先の送信待ちが無いときに変える。前の形の本文が、そのまま送られるため。

配送のジョブ `deliver_alert_webhooks`:

- メールのジョブとは別に動き、互いを待たせない。間隔・1 回の件数・再送の間隔・打ち切りは、メールと同じ設定（`ALERT_DELIVERY_*`・`ALERT_RETRY_*`）を使う。件数の枠は送り先ごと。
- 送り先どうしは同時に、1 つの送り先には古い順に 1 件ずつ送る。接続の失敗・時間切れ（1 件 10 秒）・408・429・5xx は再送し、その回はその送り先の残りを送らない。ほかの 4xx と 3xx は、すぐ `failed` で終わる（設定を直しても、終わった分は送り直さない）。
- 再送になる失敗の後は、`ALERT_RETRY_INITIAL_SECONDS`（既定 60 秒）の間、その送り先のほかの通知も送らない。429・503 の応答に `Retry-After` があれば、長いほうを待つ（`ALERT_RETRY_MAX_SECONDS` まで）。待ちはアプリの中に持ち、再起動で忘れる。相手を長く止めるときは、`ALERT_WEBHOOKS` から外す（送信待ちは `skipped` で終わる）。
- 遅い送り先は、1 回に 30 秒で区切る（始めた 1 件は終わらせるので、最長で約 40 秒。DB の処理が詰まっていないとき）。その間は次の回が始まらないので、**ほかの送り先の新しい通知もその分だけ遅れ**、`maximum number of running instances reached` の警告が出る。Slack は 1 秒に 1 件なので、20 件たまると正常でも約 20 秒かかり、同じことが起きる。メールは遅れない。
- 同じアラートのより新しい発火か回復をすでに届けていれば、古い通知の再送は省く（`skipped`、理由「追い越された」）。新しい側の履歴を消すと、省けない。
- `ALERT_WEBHOOKS` から消した（名前を変えた）送り先の、送信待ちの通知は `skipped` で終わる。送信待ちが残っている間は、名前を変えない。大文字と小文字も区別する。
- **限界: Webhook だけに送るルールでは、自動のスナップショットと発火時の材料が遅れるか、作られないことがある。** 通知先に `email` が無いか SMTP が未設定で、Webhook が送信待ちのとき、どちらも最初の送信を試みるときに作る。受け側が止まっているか、頻度の上限で待っていると、2 件目からは試みるまで作られず、再送の期限（`ALERT_RETRY_TTL_SECONDS`）を過ぎた分は作られない。材料は、発火から `ALERT_EVIDENCE_DEADLINE_HOURS`（既定 6 時間）を過ぎると失敗になる。確実に残したいルールでは、SMTP を設定し、通知先に `email` を入れる。
- 本文は登録したときのまま送る。`include_details` を `false` に変えても、送信待ちの分には効かない。
- アプリの停止は、送信中の Webhook を待たずに取り消す。送信待ちは残り、起動した後、再送の時刻（60 秒〜1 時間後）に送り直す。受け側に届いた後に取り消されたときや、応答を受け取れなかったときは、同じ通知が 2 回届く（`delivery_id` が同じ）。
- `webhook delivery complete destinations=… seconds=… succeeded=… retrying=… failed=… skipped=…` を、結果が 1 件以上あった回だけ出す。Teams の 5 分の枠が埋まっている間は `Webhook target waits for its rate limit: destination=…` を出す。送り先ごとの失敗は `Webhook not delivered: destination=… result=… reason=…`、DB などの異常は `Webhook delivery failed …`、ジョブ全体の異常は `alert webhook delivery job failed`。

**起動の誤りの文に、`input_value=…` と `input_type=…` は出ない。** 秘密の値がログに残らないよう、どの設定の誤りでも pydantic の文から除いた。項目の名前と理由は今までどおり出る（例: `smtp_port` と `Input should be a valid integer`）ので、値は `.env` で確かめる。アプリ自身の文が書く値（`LOG_LEVEL` の誤りの値、CA のファイルのパス）は、今までどおり出る。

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
- **分散スイッチの構成（Issue #567。既定で無効。実機では未確認）:** `INVENTORY_CONFIG_DVS_ENABLED`（既定 `false`）を `true` にして再起動すると、分散スイッチ（MTU、アップリンクの名前、ポートの既定の値）と分散ポートグループ（VLAN、チーミング、セキュリティ、遮断）の構成を読み、差分を記録する。`SCHEDULER_ENABLED`・`INVENTORY_SYNC_ENABLED`・`INVENTORY_CONFIG_ENABLED` も必要。`false` に戻すと要求を送らず、記録した値は残す。
  - 同期の一番最後に、別の要求で読んで別に保存する。失敗しても、その回のほかの構成と状態の記録とその成否は変わらない。例外は次の回で、vCenter のホスト名の問い合わせ（DNS）が返らないと、次の回の収集が「前回の読み取りがまだ実行中です。」で失敗することがある。上限は `INVENTORY_SYNC_TIMEOUT_SECONDS` の 1 割（既定 30 秒）。
  - 分散ポートグループが 1 つも見えず、記録も無い vCenter には、要求を送らない。往復は、読む回だけ 3 回増える（対象が 1,000 を超えると、1,000 ごとにさらに 1 回）。
  - 値を読めなかった対象は前回の値を残し、件数を警告に残す。1 つも読めなければ失敗にする。前回あった分散スイッチか分散ポートグループが 1 つも返らないと、1 回目は記録を残して失敗にし、2 回続いたら消す。
  - **実機で確かめるまで有効にしない。** 値の返り方と権限を実機で確かめておらず、有効にするのは後の版にする。画面では、差分は [タイムラインの「構成の差分」](../userguide/timeline.md#分散スイッチと分散ポートグループ) と分散ポートグループの対象の詳細に（読み方が未確認であることも添える）、収集の状態と失敗の内容は **設定 → vCenter** の「[分散スイッチの読み取り](../userguide/summary.md#分散スイッチの読み取りの状態)」に出る。
  - PR D1b-1 の版（PR #771）で有効にした間に保存した調査資料と発火時の材料には、種類と項目が内部の名前（`dvs_portgroup`・`vlan`・`inherited` など）のまま残り、後の版でも直らない。
  - 収集の状態は `GET /api/inventory/status` の `dvs_enabled` と、vCenter ごとの `config_dvs_*`。`config_dvs_has_targets` が `false` の vCenter は、分散ポートグループが見えず記録も無いので読んでいない（前に残った失敗は返さない）。vCenter を作り直した後は、次に読めるまで、前の vCenter の成功の時刻と警告を返さない。
  - 対象ごとの記録の状態は `GET /api/inventory/config-diffs` の `source`・`status`・`disabled_by`・`last_failure_at`（[API の説明](../development/backend.md)）。
  - 成否は `inventory_sync_states` の `config_dvs_*` の列に残る（列には、上の API が返さない失敗も残る）。読み取りのログは `inventory tail read vcenter_id=… read=config_dvs …`（INFO）、失敗は `inventory config_dvs sync failed`（WARNING）。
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
  - **センサーのアラート（`rule_type` が `entity_state` の条件 `sensor`。Issue #576）は、実機で確かめていない。** 検証用の vCenter ではセンサーが 0 件で返るためで、その理由は分かっていない。確かめたのは、作ったデータ・模擬の同期・vcsim の値だけである。
    - 情報を返さないホストは判定できず、知らせない。使う前に、対象の詳細の「センサー」か下の道具で、値が返ることを確かめる。
    - 状態の分からない（`unknown`）センサーがあるホストでは、赤が消えても回復を知らせず、`stale`（データ古い）のまま残る。直ったかどうかは、対象の詳細で確かめる。
    - `INVENTORY_STATE_SENSORS_ENABLED=false` にすると、発火中のセンサーのアラートは、次の評価で通知なしで解消される。
    - 読み残し（`read_hosts` が `hosts` より少ない）が続き、ホストの番が同期の間隔の 3 倍（既定 30 分）以内に回ってこないと、発火中のアラートが `stale`（データ古い）になる。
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
- **物理 NIC のリンクの状態と速度（Issue #567。既定で無効。実機では未確認）:** 接続中のホストの物理 NIC ごとに、リンクの有無・速度・二重を読み、`host.pnic` に記録する。どれかが変わると、前後の値を持つ変化の行を 1 行作る。手で決めた速度と最大の速度は、今の値だけを毎回新しくする。読めるのは `GET /api/inventory/entity-states`・`entity-state-changes` に `key=host.pnic` を渡したときだけである。画面では、対象の詳細（ホスト）の [物理 NIC のリンク](../userguide/entity-detail.md#物理-nic-のリンク) と、**設定 → vCenter** の「物理 NIC の読み取り」に出る。
  - `INVENTORY_STATE_PNIC_ENABLED`（既定 `false`）を `true` にして再起動すると読む。`SCHEDULER_ENABLED`・`INVENTORY_SYNC_ENABLED`・`INVENTORY_STATE_ENABLED` も必要。`false` に戻すと要求を送らず、記録した値は残す。
  - **実機で確かめていないので、値が正しいとは限らない。** 速度の値が無い NIC をリンクなしと読むのは推測である。有効にする前に、[確認の道具](#分散スイッチと物理-nic-の値を実機で確認する) で値の返り方を見る。有効にしたら、vSphere Client の表示と見比べる。
  - **ほかの記録には影響しない。** 同期の一番最後に、別の要求で読んで別に保存する。どう失敗しても、その回の VM・ホスト・データストアの状態、センサー、証明書、ライセンス、時刻、構成の記録とその成否は変わらない。例外は次の回で、vCenter のホスト名の問い合わせ（DNS）が返らないと、読み取りを上限で止められず、次の回の収集が「前回の読み取りがまだ実行中です。」で失敗することがある。使うのはほかの読み取りが使い残した時間だけで、上限は `INVENTORY_SYNC_TIMEOUT_SECONDS` の 1 割（既定 30 秒）。その分、同期は長くなりうる。
  - 往復は、接続中のホスト 100 台ごとに 1 回増える。読めないホストがあると、組を半分ずつに分けて読み直すので、さらに 55 回まで増える（どのホストも読めない環境では 5 回でやめる）。読めないホストが 5 台ほどを超えると、読み直しの上限で、読めるはずのホストも毎回前回の値のままになる。
  - 読めなかったホストは前回の値を引き継ぎ、警告（「物理 NIC を読めなかったホストが N 台あり、前回の値を引き継ぎました（理由の型の名前）。」。値が返らなかったホストの理由は「値なし」）を残す。1 台も読めなければ失敗にする（「物理 NIC の値を 1 台も読めませんでした。」「物理 NIC の読み取りの時間が足りませんでした。」など）。
  - 収集の状態は `GET /api/inventory/status` の `pnic_enabled` と、vCenter ごとの `state_pnic_*`。読み取りのログは `inventory tail read vcenter_id=… read=state_pnic elapsed_seconds=… limit_seconds=…`（INFO）。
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

#### 分散スイッチと物理 NIC の値を実機で確認する

Issue #567 の分散スイッチの構成と物理 NIC のリンクの記録を有効にする前に、パスと値の返り方・大きさ・時間を確かめる、読み取り専用の道具（[計画書の 3.1・3.4・8 章](../plans/2026-12-31-dvs-config-and-nic-link-speed.md)）。**本番や共用の vCenter で流すのは、その vCenter の管理者と利用者の許可を得てからにする。** ほかの道具と同じく、アプリの `.env` があるチェックアウトをカレントディレクトリにして実行する。

```bash
uv run --project <worktree> python <worktree>/scripts/probe_entity_state.py '<vCenter 名>' --pnic [--once] [--reads 2] [--interval-seconds 300]
uv run --project <worktree> python <worktree>/scripts/probe_inventory_config.py '<vCenter 名>' --dvs [--interval-seconds 300]
```

- **接続と設定:** 登録済みの vCenter の接続先と認証情報を、アプリの DB から読み取り専用で読み、アプリと同じ経路（プロキシ・CA・証明書の検証の設定を含む）でつなぐ。`INVENTORY_STATE_PNIC_ENABLED` と `INVENTORY_CONFIG_DVS_ENABLED` は `false` のままでよい。vCenter にも DB にも書き込まない。
- 読み取りと正規化はアプリのコードを呼び、同期と同じ上限（`INVENTORY_SYNC_TIMEOUT_SECONDS` の 1 割）で切る。既定では 300 秒おいて 2 回読み、変わった項目の名前と件数を出す。`--pnic` は、`--sensors` などとは一緒に使えない。
- **出力に出ないもの:** 名前（vCenter・ホスト・分散スイッチ・ポートグループ・アップリンク・装置名）、moid、VLAN の番号、IP アドレス、MAC アドレス。出すのは件数・型と項目の名前・リンクの速度・大きさ・時間・vCenter の版だけで、失敗も例外の型の名前だけを出す。出力はそのまま渡せる。ただし、引数の間違いのエラーには、渡した引数がそのまま出る（空白を含む vCenter 名は引用符で囲む）。
- **行の頭の番号**は計画書の章と項目である。`[8-2]` は 8 章の 2、`[3.4-6]` は 3.4 の 6 で使う変化の数、`[5.1-1]` は後続の Issue の案の 1。8 章の 10〜14 は、この道具では確かめられない。
- 結果は 1 つ読むごとに出すので、Ctrl-C（終了コード 130）で止めても、そこまでの分は残る。`--dvs` は、時間切れ・接続の失敗・ログインの切れ（`NotAuthenticated`）が起きると、残りの読み取りを送らずに止め、送らなかった数を `skipped_reads=` に出す。最初の `app_read` が時間切れになると大きさは測れない。測るには、この道具を流すときだけ `INVENTORY_SYNC_TIMEOUT_SECONDS` を長くする（vCenter の負担が増える）。

最初の「判定の材料」の見方は次のとおり。ここが期待どおりでも、まだ有効にしない（計画書 6.1 の、有効にした同期での確かめが残る）。

| 行 | 見ること |
|---|---|
| `app_read … app_sync=` | `ok` なら、アプリの同期でも成功になる読み取り。`fail` は、読み取りの失敗か、対象が見えたのに値を 1 つも読めなかった回 |
| `path … ok` | パスが受け付けられた。拒まれると、`ok` の代わりに例外の型の名前（`vmodl.query.InvalidProperty` など）が出る。`unverified objects=0` は、対象が 0 件で確かめられていない |
| `app_read dvs`・`app_read dvs_portgroup` | `recorded` がアプリの記録する対象の数（項目が空でも数える）、`carried` が値を読めなかった数（うち `unknown_type` は知らない型） |
| `normalized <種類> <項目>` | 項目ごとの、継承している（`inherited`）・値が返らない（`none`）・値がある（`value`）数。`vlan` や `teaming_policy` がすべて `none` なら、値を読めていないので有効にしない。すべて `inherited` なら、上書きした値の返り方は確かめられていない |
| `app_would_read` | 分散ポートグループが見え、アプリが読みに行くか。`no` なら、有効にしても（前の記録が無ければ）読まない |
| `app_read … read= unread=`・`returned`・`nics` | 物理 NIC を読めたホストの数、返り方、リンクの有無ごとの NIC の数。`up` と `down` の数を vSphere Client と見比べる |
| `app_read seconds= limit_seconds=` | 上限に収まるか。`--pnic` は、要求の数と、最も長い要求の秒数も出す |
| `size` | 1 つあたりの大きさ。読んだ値を JSON にした長さで、SOAP の通信量ではない |
| `session_after_reconnect` | `kept` なら、接続を開き直しても同じログインが続いている。`lost` はログインが切れた、`unknown` は確かめられなかった |
| `missing_set` | 値を返せないと vCenter が答えた対象の数と、理由の型の名前（権限の不足なら `NoPermission`）。権限が無くて見えない対象は、どの数にも入らない |

「内訳」には、狭いパスが通るか、VLAN の型、継承の印の組み合わせ（`whole` が全体、`item_mark` が項目の印。`-` は印が無い）、セキュリティの 2 つの入れ物の食い違い、`linkSpeed` の返り方などが並ぶ。集計に失敗した行は `unknown` と型の名前になる。

- **応答に欠けた必須の値は、0 や「継承していない」と見分けられない。** pyVmomi が、欠けた数値に 0 を、欠けた印に `false` を入れるためである。0 だった VLAN の番号・MTU・リンクの速度の数を `zero_or_missing` に出す。`item_mark=false` は、上書きしている場合と、印が応答に欠けていた場合の両方を含む。
- **終了コード:** `app_sync=fail`、途中での中止、2 回目の読み取りの失敗、接続の失敗は 1（読めた分の結果は出る）。分散スイッチや接続中のホストが 0 件で、読み取りに失敗が無ければ、その旨を出して 0 で終わる。

#### データストアの遅延の対応を実機で確認する

Issue #563 のデータストアごとの遅延で、性能カウンタのインスタンスとデータストアの URL の対応が取れるかを確かめる、読み取り専用の道具（[計画書の 3.2・3.3・8 章](../plans/2027-01-01-datastore-latency-and-vm-perf.md)）。**本番や共用の vCenter で流すのは、その vCenter の管理者と利用者の許可を得てからにする。** ほかの道具と同じく、アプリの `.env` があるチェックアウトをカレントディレクトリにして実行する。

```bash
uv run --project <worktree> python <worktree>/scripts/probe_perf.py '<vCenter 名>' --datastores
```

- **接続と要求:** 登録済みの vCenter の接続先と認証情報を、アプリの DB から読み取り専用で読み、アプリと同じ経路でつなぐ。vCenter にも DB にも書き込まない。1 回だけ読む。ホストの属性と QueryPerf、データストアの要求は、アプリのコレクタ（`builtin.vcenter.host_top_vms`、既定の設定）と同じものを送る。VM の QueryPerf は送らない。このほかに、種別と 2 つの URL を 1 つずつ読む。データストアの要求からは接続を開き直し、1 つ 30 秒、ログアウトは 5 秒で切る。**ホストの読み取り（属性・カウンタの定義・QueryPerf）には、この上限が無い。** 応答の届かない時間が `INVENTORY_SYNC_TIMEOUT_SECONDS`（既定 300 秒）続くと、その要求が時間切れになって止まる。少しずつ届き続ける応答は切れず、ホストの数だけ延びうる。
- **出力に出ないもの:** 名前（vCenter・ホスト・データストア）、moid、URL、識別子（UUID など）。失敗も例外の型の名前だけを出すので、出力はそのまま渡せる。ただし、引数の間違いのエラーには、渡した引数がそのまま出る（空白を含む vCenter 名は引用符で囲む）。
- **形（`…_shape`）** は、文字と数字をすべて `x` に、区切り（`-` `_` `.` `:` `/` `%` `+` と空白）のほかの記号を `?` に置き換えたもの。残るのは区切りの位置・長さ・英字の大文字小文字の別（`letters`）だけで、元の値には戻せない。
- 結果は 1 段読むごとに出す（ホストの分は、全ホストを読み終えてからまとめて出る）。判定までの読み取りで、時間切れ・接続の失敗・ログインの切れか、ホストの属性やカウンタの定義の失敗が起きると、`== 中止 <例外の型> stage=<段階>` を出し、残りの性能値とデータストアの読み取りを送らずに止める（ログインの確認とログアウトは送る）。判定の後に読む `summary.url` と `info.url` の失敗は、判定と終了コードを変えない。Ctrl-C の終了コードは 130。

| 行 | 見ること |
|---|---|
| `verdict= vmfs= nfs=` | **受け入れ条件 1 の判定。** 両方が `yes` なら `ok`。種別ごとの値は下の表 |
| `vcenter version=` | vCenter の版と API の版。結果を計画書に書くときに使う |
| `hosts visible= queried= …` | 見えたホスト、値を問い合わせたホスト、切断中で読まないホスト（`disconnected`）、切断中ではないが属性を読めないホスト（`unreadable`。権限の不足など）、問い合わせが失敗したホスト（`failed`）の数。`interval_failed` は、値の間隔を聞けず、アプリと同じく 20 秒とみなして続けた数 |
| `instances counter=` | 読み書きのカウンタごとの、インスタンスの数（`distinct`）と、そのうち有効な値があった数（`valid` = `positive` + `zero`）、-1 だけだった数（`only_minus_one`）、サンプルが無い数（`no_sample`）。`defined` は vCenter にカウンタの定義があるか、`series` は返った系列の数（ホストごとに数える）、`aggregate` はそのうち対応に使わない集約の値（空か `*`）の数 |
| `datastore_read`・`session_after_reconnect`・`logout` | 接続を開き直した後も、データストアの要求とログアウトが通り、同じログインが続いたか（`kept`）。`seconds` は所要時間 |
| `path … ok` | パスが受け付けられたか。拒まれると例外の型の名前が出る |
| `match scope=with_value` | アプリのログと同じ数え方の、対応が取れた・取れない・重なった数。`scope=all` は、値の無いインスタンスも含めた数 |
| `match type=` | 種別ごとの、データストアの側から数えた内訳。`no_value` は識別子は合うが有効な値が無い数、`no_instance` は合うインスタンスが無い数。`read` と `write` は、対応が取れたもののうち、読み取りと書き込みの有効な値があった数 |
| `match source=info.url` | `summary.url` の代わりに `info.url` から識別子を取り出したときの、対応の数。`summary.url` が拒まれるか合わないときに、`info.url` に選び直せるかを見る |
| `url type=` | `summary.url` と `info.url` が読めた数、2 つが同じだった数、最後の区切りが同じだった数 |
| `url_shape`・`identifier_shape`・`instance_shape` | URL の全体、URL の最後の区切り、インスタンスの形。`slashes` は URL の `/` の数。形は 100 文字で切り、`length` は元の長さ |
| `unmatched_instance difference= near_type=` | 対応の取れないインスタンスが何と近いかと、近かったデータストアの種別。`name`・`moid`・`info_url`（それぞれと一致する）、`url_part`（URL の最後ではない区切りと一致する）、`case`（大文字小文字だけが違う）、`separators`（区切りも違う）、`part`（片方がもう片方を含む）、`part_without_separators`（区切りを除くと含む）、`none`。含むかは、8 文字以上のときだけ見る |

| 種別の判定 | 意味 |
|---|---|
| `yes` | 対応が取れたデータストアがあり、読み取りと書き込みの両方に値があり、疑わしいものが無い |
| `no`・`partial` | 識別子の重なり、URL なし、合うインスタンスなし（対応の取れないインスタンスが残るとき）のデータストアがある。`partial` は、対応が取れたものもある |
| `no_read`・`no_write`・`no_value` | 読み取り、書き込み、その両方の有効な値が 1 つも返らない |
| `none` | その種別（`NFS` は NFS 3。NFS 4.1 は `NFS41`）が 1 つも見えない |
| `unread` | データストアか種別を読めず、判定できない。ほかの行の `unread` も、0 件ではなく、読めなかったという意味 |

- **終了コード:** `verdict` が `ok` か `unverified` なら 0、`failed`（読めないデータストアかホストが 1 つでもある）・`not_matched`・`no_value`（`no_read` と `no_write` を含む）・`session_not_kept` なら 1。`session_not_kept` は、対応に問題は無いが `session_after_reconnect` が `kept` でない場合。ログインが続かないと、アプリはデータストアの値を保存できず、セッションも vCenter に残りうる。途中での中止、接続とログアウトの失敗も 1。VMFS と NFS の片方が `none` で、対応の取れないインスタンスが残るときは、見えないデータストアの値かもしれないので、もう片方が `yes` でも `not_matched` にする。両方が `yes` なら、ほかの種別の分が残っても `ok` にする（数は `unmatched_instances` に出る）。使っていない VMFS や NFS と、対応の取れない vSAN などのインスタンスが同時にあると、どちらの分か見分けられず、`partial` か `no`（`not_matched`）になりうる。`match type=` の行で、対応の取れない種別を確かめる。**`unverified` は、接続中のホストか、VMFS か NFS の片方または両方が無く、その分を確かめられていないという意味で、0 でも受け入れ条件 1 を満たしたことにはならない。**
- vCenter が見せないデータストア（権限の不足など）は、どの数にも入らない。データストアの数を、vSphere Client と見比べる。

#### VM の性能値を実機で確認する

Issue #563 の VM の性能値の常時の取得で、4 つの指標（CPU Ready・バルーン・スワップ・ディスクの遅延）が電源の入ったどの VM でも返るかと、1 回の問い合わせの VM の数ごとの時間を確かめる、読み取り専用の道具（[計画書の 3.2・3.3・8 章](../plans/2027-01-01-datastore-latency-and-vm-perf.md)）。許可、実行するフォルダ、出力に出ないもの、Ctrl-C の扱いは、上の「データストアの遅延の対応を実機で確認する」と同じ。`--datastores` とは一緒に指定できない（続けて流すときは、1 つずつ結果を見てから流す）。

**少ない台数から流す。** 各段で、`verdict` が `failed` や中止でないことと、`q` の行の時間（`ms`）に無理が無いことを見てから、次へ進む。**段の間は、収集の間隔（既定 5 分）以上空ける。** 組の大きさの比較（`--compare`）は、4 つの指標が返ることを確かめた後に、最後に 1 回だけ流す。

```bash
uv run --project <worktree> python <worktree>/scripts/probe_perf.py '<vCenter 名>' --vms 10
uv run --project <worktree> python <worktree>/scripts/probe_perf.py '<vCenter 名>' --vms 50
uv run --project <worktree> python <worktree>/scripts/probe_perf.py '<vCenter 名>' --vms 200
uv run --project <worktree> python <worktree>/scripts/probe_perf.py '<vCenter 名>' --vms 200 --compare
```

- **アプリの収集と重ねない。** 道具は、アプリの収集の同時実行の枠（`INGESTION_CONCURRENCY`）の外で動くので、枠は負荷を抑えてくれない。収集が終わった直後に流す。
- **N** は、アプリの設定 `vm_metrics_limit` と同じ意味の上限（1〜2000、省くと 10）。アプリと同じ順（moid の末尾の数の小さい順）で選ぶ。アプリの設定は読まず、変えもしない。**N を対象の VM の数より小さくすると、`truncated=yes` になる。** これは上限で絞ったかだけを示す。アプリの実行の履歴に `truncated` が残ることは、アプリで収集して確かめる。
- **権限が無くて見えない VM は、どの数にも入らない。** `verdict` にも現れないので、`eligible` を、vSphere Client で見た、電源の入った・テンプレートでない VM の数と見比べる。
- **要求:** ホストと VM の属性、カウンタの定義、対象が載るホストごとの値の間隔、VM の QueryPerf、ログインの確認、ログアウト。QueryPerf は、高負荷でないホストの VM にアプリが送るものと同じで、**ホストごとに分かれる**。高負荷のホストでアプリが読む、対象の外の VM と Co-Stop は読まない。
- **QueryPerf の数:** アプリと同じ 50 台までの組で、対象を最大 80 回で読む。`--compare` を付けると、判定を出した後に、10 台と 200 台までの組を、VM の多い順に最大 10 回ずつ足す（合計で最大 100 回）。50 台の組と同じになる組は送らない。50 台を超える組を測れるのは、1 台のホストに対象が 51 台以上載るときだけである。同じ VM を続けて読むので、後の組ほど速く出ることがある。**値の間隔の問い合わせ（対象が載るホストごとに 1 回）は、この数に入らず、上限も無い。**
- **時間の上限:** 属性を読み始めてから 210 秒（アプリの既定の予算 240 秒から、データストアの分の 30 秒を引いたもの）で、`--compare` の分も含めて VM の読み取りを切る。**属性・カウンタの定義・間隔の読み取りには、この上限が無い**（上の節のホストの読み取りと同じ）。
- **途中でやめるとき:** 時間の上限、接続の失敗やログインの切れ、3 回続けての失敗で、その大きさの残りの問い合わせを送らない（`stopped`）。1 回だけの失敗（読んでいる間に消えた VM など）は数えて、ほかの組を続ける。`--compare` は、50 台の組に失敗があるか、ログインが続かなければ送らず、10 台の組に 1 つでも失敗があれば 200 台の組を送らない。属性・カウンタの定義・間隔の読み取りが失敗したときは、判定を出さずに `== 中止 <例外の型> stage=<段階>` で止める（間隔は、時間切れ・接続の失敗・ログインの切れのときだけ）。

| 行 | 見ること |
|---|---|
| `verdict=` | **受け入れ条件 2 の材料。** 50 台までの組だけで決め、`--compare` の結果では変わらない。値は下の表。`confirmed` は、4 つの指標（ディスクは読み取りと書き込みの両方）が返った VM の数。`stopped` は、やめた理由 |
| `compare= largest_query_vms=` | 比べた大きさごとの結果。`ok`（全部読めた）、`failed`（失敗か時間の上限）、`skipped`（前に失敗があるので送らない）、`no_group`（50 台の組と違う組ができない）、`not_requested`（`--compare` なし）。`largest_query_vms` は、**読めた問い合わせの中で一番多かった VM の数。** 50 台や 200 台の時間を測れたかは、`ok` ではなくここで見る |
| `vms visible= …` | 見えた VM（電源の切れたものも含む）、電源が入っていてテンプレートでない VM（`eligible`）、そのどちらかを読めず対象かが分からない VM（`unknown`）、選んだ VM（`selected`）、上限で絞ったか（`truncated`）。`seconds` は属性の読み取りの時間 |
| `selected_vms …` | 選んだ VM のうち、読みに行く VM（`readable`）、載るホストが分からない（`no_host`）、切断中のホストに載る（`disconnected_host`）、ホストが見えないか属性を読めない（`unreadable_host`）数。`no_vcpu` は、vCPU の数を読めず CPU Ready を計算できない数で、ほかの数と重なる。`hosts` は問い合わせるホストの数 |
| `intervals` | 値の間隔の問い合わせ。失敗しても、アプリと同じく 20 秒とみなして続ける |
| `q size= vms= ms=` | **問い合わせ 1 回ごとの行で、終わるたびに出る。** `vms` はその問い合わせに入った VM の数、`ms` は時間（ミリ秒）、`json_bytes` は応答を JSON にした大きさ（目安。通信量ではない）。`reconnect=yes` は接続を開き直した回で、その時間を含む。`result` は `ok`、例外の型の名前、時間の上限で切れた `budget` |
| `query size=` | 組の大きさごとの、問い合わせの予定（`planned`）、回数の上限で予定に入れなかった問い合わせ（`capped_queries`）、送った・読めた・失敗した・送らなかった数。`stopped` は、やめた理由（`budget` は時間の上限、`failures` は 3 回続けての失敗、ほかは例外の型の名前、`-` はやめていない） |
| `query_ms size= vms=` | 読めた問い合わせの時間を、実際の VM の数ごとにまとめたもの。失敗した回は入らない |
| `vm_read` | `seconds` は属性の読み取りから 50 台の組を読み終えるまでの時間。`unread_vms` は、`readable` のうち読めなかった VM の数 |
| `metrics vms=` | 50 台の組で読めた VM のうち、アプリが 4 つ（`of4`）・3 つ（`of3`）…の指標を行にできる数。ディスクの遅延は、読み取りと書き込みの片方だけでも 1 つと数える。`all_but_disk` は、ディスクのほかの 3 つが揃った数（4 つ揃った VM も含む）、`absent` は、応答に入っていなかった VM の数 |
| `counter name=` | カウンタごとの、値が取れた VM（`value` = `positive` + `zero`）と、取れなかった VM（`missing`）の数。**`zero` は、0 という値が取れた数で、`missing` には入らない。** 取れなかった理由は、vCPU の数が無い（`no_vcpu`）、アプリが使わないインスタンスにだけ値がある（`unused_instance`）、-1 だけ（`only_minus_one`）、系列はあるがサンプルが無い（`no_sample`）、系列が無い（`no_series`）。`defined` は vCenter にカウンタの定義があるか |
| `session_after_reconnect` | 接続を開き直した後も、同じログインが続いたか（`kept`） |

| `verdict` | 終了コード | 意味 |
|---|---|---|
| `ok` | 0 | 選んだ VM の**全部**で 4 つの指標が返り、失敗した問い合わせが無く、ログインが続いた。確かめたのは選んだ台数までで、残りの VM は含まない |
| `unverified` | 0 | 読める VM が無い。または、切断中のホストに載る VM や、回数の上限で読まなかった VM がある。**0 でも、受け入れ条件 2 を満たしたことにはならない** |
| `failed` | 1 | 50 台の組に、失敗したか、途中でやめて送らなかった問い合わせがある。または `unknown`・`no_host`・`unreadable_host` が 1 台でもある（ホストが 1 台も見えず、VM だけが見えるときを含む） |
| `no_value` | 1 | どの VM でも値が返らないカウンタがある。vcsim では、バルーンとディスクの遅延のサンプルが無いので、必ずこれになる |
| `partial` | 1 | カウンタの一部が返らない VM がある。**仮想ディスクの無い VM では、ディスクの遅延が返らないのが正常**である。`all_but_disk` が `vms` と同じなら、足りないのはディスクの遅延だけなので、`missing` の数を、仮想ディスクの無い VM の数と見比べる |
| `session_not_kept` | 1 | `ok` か `unverified` になるところだが、`session_after_reconnect` が `kept` でない。**値を全部確かめられたとは限らない**ので、`confirmed` と `selected` も見る。アプリでは VM の行が無くなるか、セッションが vCenter に残りうる |

途中での中止、接続とログアウトの失敗も 1。N の範囲の間違いなど、引数の誤りは 2 で、接続しない。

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

### 3.8 メトリクスのアラートがなかなか発火しない/解消しない

症状:

- グラフではしきい値を超えているのに発火しない。または、下回ったのに解消しない

確認:

- `GET /api/alerts/rules` で、ルールの `config` の `for_minutes`（発火までの時間）と `resolve_minutes`（解消までの時間）を見る。待っている途中であることは、画面にもログにも出ない
- その対象の点が途切れていないか。続いた時間は保存した点から測り、普段の間隔の 3 倍（または鮮度上限の長いほう）を超える欠けがあると、欠けの後から測り直す
- `METRIC_RETENTION_DAYS` を後から短くしていないか。指定の時間より短い期間の点しか残らないと、条件を満たせない。保存のときの検証は、後から変えた設定では働かない
- 収集の間隔を延ばした直後は、新しい間隔の点が約 15 個たまるまで（30 分おきなら約 7.5 時間）、点が続いているとみなされないことがある
- 点の間隔が鮮度上限より長い指標（30 分おきのプラグインの指標など）では、解消を待つ間も、点が途切れるたびに `stale` になる（起動時の警告は全体の収集の間隔とだけ比べるので、出ない）。`stale` の通知は 1 回だけで、次に届くのは解消か、もう一度の発火の通知

対処の例:

- 待たずに知らせたいルールは、`for_minutes` を短くするか外す（API の説明は [バックエンド開発ガイドの 2.4](../development/backend.md#24-ルールガイドアラート)）
- 時間の条件のために、ルールを保存・読み込みできないとき（名前・レベル・有効だけの変更は通る）。原因は 2 つある:
  - **使えない値が残っている**（前の版は知らない項目を断らなかった）。設定 → アラートの一覧の条件に「時間の条件に使えない値あり」と出る。しきい値などを変えて保存しようとすると、画面は送信の前に止め、その欄へ移る。行を開き、理由の出ている **発火までの時間（分）**・**解消までの時間（分）** を空にするか、0〜1440 の整数に直して保存する。メトリクス以外の種類のルールには欄も印も無いが、しきい値・再通知間隔などを変えて保存するとキーが外れる
  - **保存の後に `METRIC_RETENTION_DAYS` を短くした**。一覧にも、行を開いただけでも、理由は出ない。しきい値などを変えて保存すると 422 になり、そのとき初めて、長すぎる欄の下に保存できる長さが出る。その長さ以下に直して保存する
- 画面を使わないとき（API の `PATCH`・読み込みが 422 になり、`detail` に `for_minutes` か `resolve_minutes` が出る）は、API でキーを外す:
  1. `GET /api/alerts/rules` で、そのルールの `id`・`revision`・`config` を控える
  2. `config` から `for_minutes`・`resolve_minutes` を除き、残りの項目をすべて入れて `PATCH /api/alerts/rules/{id}` を admin で送る（`config` は丸ごと置き換わる）。例: `{"revision": "<控えた値>", "config": {"metric_key": "host.cpu.usage_pct", "threshold": 90}}`
- 書き出したファイルに使えない値のルールが 1 件でもあると、読み込みは全体が 422 になり、どのルールも変わらない。ファイルのそのルールの `config` からキーを消して、読み込み直す

### 3.9 平常との比較のアラートが判定できない

症状:

- `baseline alerts not judged: rollups kept changing rule_id=… consecutive=…` が出る（INFO。同じルールで 3 回続くと WARNING）

意味:

- 平常時との比較の集計（10 分ごと）と、アラートの評価が重なり、判定に使う値が読む間に変わり続けた。その回は、平常との比較のルール（`baseline_unusual`）を発火も解消もさせず、次の評価のジョブでやり直す。ほかの種類のルールには影響しない
- 評価は、集計が終わるのを、最大 30 秒（`ALERT_EVAL_INTERVAL_SECONDS` の半分のほうが短ければ、そちら）待つ。その分、評価のジョブが延びる

対処の例:

- INFO がときどき出るだけなら、対処は要らない
- WARNING が続くときは、発火が遅れ続けている。`ALERT_EVAL_INTERVAL_SECONDS` が集計と同じ 600 の倍数なら、毎回重なりやすいので、既定の 60 などに変える。アプリの再起動でも、集計と評価の時刻がずれることがある
- 集計そのものが長いときは、DB の負荷を確かめる（[3.4](#34-db障害接続失敗遅いディスク)）

## 4. 運用設定チェックリスト

日次/週次点検で、少なくとも次を確認します。

- DB: `DATABASE_URL`
- API 待受: `UVICORN_HOST`, `UVICORN_PORT`（ポート未設定時は `8000`）
- 停止のとき、処理中の要求を待つ上限: `UVICORN_GRACEFUL_SHUTDOWN_SECONDS`（既定 40 秒）。詳細は「アプリの停止」を参照する
- スケジューラ有効化: `SCHEDULER_ENABLED`
- インベントリ収集は `INVENTORY_SYNC_ENABLED`（既定 `true`）で切り替える。`INVENTORY_SYNC_INTERVAL_SECONDS`（既定 600 秒、下限 60 秒）で収集間隔を、`INVENTORY_SYNC_TIMEOUT_SECONDS`（既定 300 秒）で vCenter ごとの読み取りを待つ上限を設定する。
- APScheduler の `misfire_grace_time`: interval ジョブは各間隔の半分、cron ダイジェストは 3600 秒（`jobs/scheduler.py`）。イベントループ停止後の取りこぼし軽減用
- イベントとインベントリの関係の保持期間は `EVENT_RETENTION_DAYS`（既定 7 日、下限 1 日）で設定する。メトリクスは `METRIC_RETENTION_DAYS` で設定する。`ALERT_HISTORY_RETENTION_DAYS`、`ALARM_HISTORY_RETENTION_DAYS`（閉じたアラームの区間）、`DETECTION_RECORD_RETENTION_DAYS`（障害パターンの検知の記録、既定 90 日）、`COLLECTOR_RUN_RETENTION_DAYS`（収集の実行の履歴、既定 30 日）、`DIGEST_RETENTION_DAYS`、`INCIDENT_RETENTION_DAYS`、`INCIDENT_TIMELINE_SNAPSHOT_RETENTION_DAYS` は `0` でそれぞれの削除を無効にする。`ALERT_HISTORY_RETENTION_DAYS` は、対象を列に持つアラートの、発火していない古い状態の行の削除にも使う（今の 3 種類のルールの行は消さない。`0` ならどちらも消さない）。`INCIDENT_TIMELINE_SNAPSHOT_RESULT_RETENTION_DAYS` は保存結果だけの保持期間を設定し、`0` で保存結果の削除を無効にする。詳細は「インシデントの保持期間」と「スナップショットの保存結果の保持期間」を参照する。
  - タイムラインのスナップショットは、保存時点の結果（JSON）も残す。結果は、元のイベント・ログ・メトリクスの保持期間を過ぎても、`INCIDENT_TIMELINE_SNAPSHOT_RETENTION_DAYS`（既定 90 日）のあいだは残る。先に結果だけを消したいときは、`INCIDENT_TIMELINE_SNAPSHOT_RESULT_RETENTION_DAYS` を設定する。紐付いたスナップショットは行と保存結果の両方が削除の対象外になる。保存する結果は 1 件あたり最大 8 MiB で、超えると保存せず 413 を返す。保存する結果には、期間のアラームの区間（200 件まで）と、対象を moid で絞ったときの影響範囲（関係ごとに 200 件まで）・原因の候補の VM（指標ごとに 5 台）も入る（Issue #578）。これらを足すと 8 MiB を超えるときは、413 にせず、入りきらない節だけを外して保存する（足す前の結果で超えるときは今までどおり 413）。影響範囲の関係（既定 7 日）が消えた後も、保存した結果では影響範囲を確かめられる。
  - SQLite は、削除した行の領域をファイルサイズへ戻さない（空いた領域は次の書き込みで再利用される）。ファイルを縮めるには `VACUUM` が要る。
- ダイジェスト: `DIGEST_*`
- LLM とトレース: `LLM_*`, `LANGSMITH_*`
- インシデントの LLM の要約: `INCIDENT_LLM_SUMMARY_ENABLED`（既定 `true`）。LLM を設定した環境では、operator 以上がインシデントの情報の一部と、その期間のタイムラインの手掛かりを LLM に送れる。[4.4](#44-インシデントの-llm-の要約既定で有効)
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

## 4.4 インシデントの LLM の要約（既定で有効）

**この機能のある版に更新した時点から、operator 以上の操作で、インシデントの情報の一部と、その期間のタイムラインの手掛かり（紐付けていない対象の出来事も含む）を、匿名化して外部の LLM に送れるようになる**（Issue #555）。`INCIDENT_LLM_SUMMARY_ENABLED` の既定が `true` のためである。送るのは、利用者がタイムラインの **LLM で要約** で送る内容を確かめて **LLM に送る** を押したときだけで、自動では送らない（定期ジョブも送らない）。送る先での保存や利用の扱いは、LLM の提供元の規約で確かめる。

### 無効にする

`.env` に `INCIDENT_LLM_SUMMARY_ENABLED=false` を書き、アプリを再起動する。更新した直後から使わせないときは、更新の前に書いておく。

- **Docker Compose では、コンテナを作り直す（`docker compose up -d`。使っている Compose ファイルを `-f` で指定する）。`docker compose restart` では反映されない。** 同梱の Compose は `.env` を `env_file` でコンテナの環境変数にしていて、`restart` は環境変数の変更を反映しないためである（[Docker の説明](https://docs.docker.com/reference/cli/docker/compose/restart/)）。
- 反映したら、`GET /api/config` の `incident_llm_summary_enabled` が `false` であることを確かめる。

- 無効にすると、送る内容の確認と生成の API は 404 になり、画面に操作が出ない。
- 無効にしても、保存済みの文は読めて、要約欄と経過に写せる。消すときは、admin がインシデントの詳細から 1 件ずつ削除する。

### 使える環境

次の 3 つがそろうと使える。`GET /api/config` の `incident_llm_summary_available` で確かめられる。

- `INCIDENT_LLM_SUMMARY_ENABLED` が真（既定）。
- チャットの LLM が使える。**チャット用の設定が無く、ダイジェスト用にだけ LLM を設定した環境でも送れる。** 鍵は `LLM_CHAT_API_KEY` を使い、空なら `LLM_DIGEST_API_KEY` を使う。プロバイダ・接続先・モデル・時間切れも、`LLM_CHAT_*` に無い項目は 1 つずつ `LLM_DIGEST_*` の値になる。`LLM_CHAT_PROVIDER=copilot_cli` で `LLM_COPILOT_CLI_SESSION_AUTH=true` のときは、鍵が無くても使える。
- `LLM_ANONYMIZATION_ENABLED` が真（既定）。偽のときは送れない（409）。

`VEA_AUTH_ENABLED=false` の環境では全員が admin の扱いになるので、画面を開ける人は誰でも送れる。モックモード（`MOCK_MODE`）では、外部の LLM を呼ばず固定の文を返す。

### 送る範囲

紐付けた記録だけでなく、**インシデントの期間のタイムラインの手掛かりも送る。手掛かりには、紐付けていないホスト・VM・利用者の記号や、イベントの種別も入る。** 期間は、開始（無ければ最も古い記録）から解決（無ければ今）までで、90 日で切る。手掛かりを集める範囲は、利用者が選ぶ「対象の範囲」で変わる。

| 対象の範囲 | 手掛かりを集める範囲 |
|---|---|
| 対象を絞らない（既定） | 紐付けたイベント・通知・ログの多い順に、vCenter 3 台まで。その vCenter の期間の全体 |
| 同じく、vCenter の分かる記録が 1 件も紐付いていないとき | **すべての vCenter**（3 台の上限は当たらない）。画面にその注記は出ない |
| 紐付いた対象に絞る | 紐付けたイベントと通知の対象 5 つまで（vCenter は 3 台まで）。その対象に関係する出来事の、別の対象の記号が入ることもある |

紐付けた記録（イベント 50 件、通知とログは 20 件ずつなどの上限まで）は、どちらの範囲でも送る。実際に送る内容は、送る前に画面で全部を見られる。

### 送るもの、送らないもの

- 名前は記号（トークン）に置き換えて送る: 対象・ホスト・vCenter・データストアの名前、moid、デバイス ID、人の名前、診断の接続先と引数の値、追加した診断コマンドの名前。
- そのまま送る: 時刻、件数、状態、重大度、メトリクスの種類と値・しきい値・平常時の幅、障害パターンの名前、紐付けの記録の定型の文、診断の製品の種別、**イベントの種別**（プラグインや他社の製品が入れた文字列も含む）など。
- 送らない: 件名、要約、経過のメモの本文、経過に写した LLM の文の本文、保存した要約の文、イベントとログの本文、イベントの運用メモと引数、診断の出力とコマンドライン、利用者が付けたアラートルールの名前、構成変更の前後の値、アラートの発火時の材料など。
- 欄ごとの一覧は [利用者ガイド](../userguide/incidents.md#llm-に送る情報送らない情報)、正本は `services/llm/incident_llm_material.py` の分類表（`TABLE_FIELDS`・`TIMELINE_FIELDS`）にある。表に無い欄は送らず、欄が増えたらテストが落ちる。

### LangSmith

`LANGSMITH_TRACING_ENABLED=true` で `LANGSMITH_API_KEY` を設定した環境では、LLM に送る内容が **LangSmith にも送られる**。送られるものには、次のものがある。

- 指示の文、匿名化した材料、LLM の応答（元の名前に戻す前）
- 実行の種類（`incident_summary`）、プロバイダ、モデル、**LLM の接続先の URL**（社内のホスト名が入ることがある）
- **失敗したときの、LLM の提供元のエラーの本文と応答ヘッダー、サーバーのファイルのパスを含むトレースバック**
- ライブラリが付ける実行環境の情報（OS・Python・ライブラリの版、git の版、名前が `LANGSMITH_`・`LANGCHAIN_` で始まる環境変数の値など。名前に key・secret・token を含む変数は除かれる）

LLM と LangSmith の API キー、元の名前との対応表、名前を戻した後の文は送らない。

**`LANGSMITH_TRACING_ENABLED=false` でも、アプリのプロセスの環境変数に LangSmith の標準の変数があると、同じ内容が送られる。** `LANGSMITH_TRACING`・`LANGSMITH_TRACING_V2`・`LANGCHAIN_TRACING`・`LANGCHAIN_TRACING_V2` のどれかが `true` のときである（ライブラリが直接読む）。モックモードでも送られる。送らせないときは、これらを設定しない。Docker Compose では `.env` に書いた変数がプロセスの環境変数になるので、`.env` にも書かない。`copilot_cli` は LangChain を通らないので、どちらの設定でもこのトレースは付かない。

### 回数と大きさの制限

**1 日の件数の上限と、費用の上限は無い。** ある制限は次のとおり。必要なら、LLM の提供元の側で上限を設定する。

**1 回押しただけで、提供元へ複数回送ることがある。** 接続の失敗や混雑（429）、提供元の 5xx のとき、LLM のライブラリが時間切れの中で自動で送り直す。送る回数は、最初の 1 回を含めて、`openai_compatible` で 3 回まで、`gemini` で 6 回まで（同梱の版の既定。設定は無い）。`copilot_cli` での送り直しは確かめていない。

| 制限 | 値 |
|---|---|
| 同時の実行 | 同じ利用者は 1 件（プロセスごと）。全体の上限は無い |
| 1 分あたりの回数 | チャットと同じ枠を分け合う。`RATE_LIMIT_CHAT_PER_MINUTE`（既定 10 回/分、クライアントの IP ごと、プロセスごと） |
| 1 回に送る大きさ | 材料の見積もりが `LLM_CHAT_MAX_INPUT_TOKENS`（既定 32,000 トークン）まで。別に決まった指示の文が付く |
| 1 回の時間 | チャットの LLM の時間切れ（`LLM_CHAT_TIMEOUT_SECONDS`、無ければ `LLM_DIGEST_TIMEOUT_SECONDS`） |
| 保存する文 | 1 つのインシデントに 200 件。達すると、古い文を消すまで送れない |

生成して保存できたときは、監査ログの `incident.llm_text.generate` に、利用者・インシデントの ID・プロバイダ・モデルが残る。断ったときと失敗したときは `incident.llm_text.generate_failed` に理由（`reason`）が残る。こちらには、LLM に送る前に断った要求（実行中、期限切れ、件数の上限など）も、送った後の失敗も入る。生成の処理に入る前に断った要求は、どちらにも残らない: 機能が無効（404）、LLM が未設定（503）、匿名化が無効（409）、未ログインと権限の不足（401・403）、回数の枠の超過（429）、本文の形の誤り（422）。どちらにも、送った内容と生成した文は記録しない。

### 前の版に戻すとき

経過に写した LLM の文があるまま前の版に戻すと、そのインシデントの詳細を開けなくなる。戻す前に [5.5 の手順](#55-ロールバック手順最小) を行う。リリース済みの 0.2.0 に戻すには、その SQL だけでは足りず、更新の前のバックアップの復元か、スキーマのダウングレードも要る（5.5）。`INCIDENT_LLM_SUMMARY_ENABLED=false` にするだけなら、この手順は要らない。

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
- `a576b1c2d3e4`（`alert_states`・`alert_history` の列の追加と索引 3 つ、Issue #576 の PR B1a）: SQLite で `alert_history` 20 万行のとき、列の追加を含めて 0.33 秒。PostgreSQL は未計測
- `a576c1d2e3f4`（`incident_alerts` の列の追加 2 つ。索引は足さない、Issue #576 の PR B1c）: `incident_alerts` 20 万行のとき、SQLite で 0.02 秒、PostgreSQL 16 で 0.04 秒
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
- `a576e2b3c4d5`（`alert_history` の列の追加 1 つと、まだ試みていない送信待ちを除く全部の行の UPDATE、Issue #576 の PR E1b）: `alert_history` 20 万行のとき、SQLite で 0.4 秒、PostgreSQL 16 で 1.9 秒
- `a576e3a4b5c6`（`alert_rules` の列の追加 1 つと、`alert_states` の `open_targets` が空の行の UPDATE、Issue #576 の PR E3a）: `alert_states` 20 万行のとき、SQLite で 1〜3 秒、PostgreSQL 16 で 5〜16 秒（ほかの処理で負荷の高い開発機での幅）

### 5.5 ロールバック手順（最小）

1. `.env` を変更前の値に戻す
2. アプリケーションプロセスを再起動する
3. `GET /health` を再確認する
4. ジョブログの異常が収束したことを確認する

**経過へ写した LLM の文があるとき（Issue #555 の PR F1）:** PR F1 より前の版は、経過の種類 `llm` を読めない。`llm` の行が 1 件でもあるインシデントは、前の版では詳細・調査資料の出力・編集が 500 になる（一覧は開ける）。移行を伴わないので、スキーマのリビジョンが同じ版（PR F1 の直前など）に戻すときは、起動時の確認では止まらない。前の版に戻す前に、アプリを止め、DB のバックアップを取ってから、次の SQL を流す。

```sql
SELECT count(*) FROM incident_entries WHERE kind = 'llm';
UPDATE incident_entries SET kind = 'note' WHERE kind = 'llm';
```

本文・書いた人・時刻は残り、普通のメモになる。「LLM の文（写し）」の印は失われ、新しい版に戻しても元に戻らない（どの行だったかは、監査 `incident.llm_text.copy` の `entry_id` でだけたどれる）。

**この SQL だけで戻せるのは、スキーマのリビジョンが同じ版までである。** リリース済みの 0.2.0 の後には移行が多数あり、0.2.0 は知らないリビジョンの DB では起動を止める。0.2.0 に戻すには、更新の前に取った DB のバックアップを復元するか（更新の後のデータは失われる）、新しい版のコードで DB を 0.2.0 のリビジョンまでダウングレードしてから入れ替える（0.2.0 の後に足した表と列のデータは失われる）。SQLite では起動時の移行の前に自動でバックアップを作るが、PostgreSQL では作らないので、更新の前に取っておく。複数台で動かす環境で新旧の版が混ざっている間も、旧版の側は同じく 500 になる。

**アラートの配送の表（`a576e1b2c3d4`、Issue #576 の PR E1a）:** 送信待ちのアラートメールを、新しい表（`alert_deliveries`・`alert_delivery_outbox`）に移し、古い表（`alert_notification_outbox`）を消す。

- **更新の前に、アプリを止めて DB のバックアップを取る。** SQLite のファイルは起動時の移行が自動で退避するが、PostgreSQL は退避しない。取り方は [開発ガイドの「既存 DB を新バージョンに上げる前」](../development/development.md#既存-db-を新バージョンに上げる前バックアップ必須)。古い版のプロセスを動かしたまま更新しない（古い版は、消えた表に書こうとしてアラートの評価に失敗する）。
- 送信待ちのメールは、試行の回数・次の時刻・期限を保って、更新の後に続きから送る。途中で移行が止まったときは、もう一度起動すればよい。
- **前の版に戻すとき**は、アプリを止めてバックアップを取り、新しい版のコードで `uv run alembic downgrade a576c1d2e3f4` を流してから入れ替える。送信待ちのメールは古い表に戻り、前の版が続きから送る。失われるもの:
  - 通知先ごとの配送の結果と、アラートの対応付けの ID（`alert_states.alert_uid`）。もう一度更新すると、ID は新しい値になる。通知履歴の行は残る。
  - メールのほかの通知先への送信待ち（この版では作られない）。それだけが残っていた履歴は、「失敗」（理由「版を戻したため」）になる。
- 更新の前のバックアップを復元すると、更新の後のデータがすべて失われる。バックアップを取った時点で送信待ちだったメールは、その後に送っていても、期限（既定 24 時間）の内ならもう一度送る。
- 続く移行 `a576e2b3c4d5`（PR E1b）は、`alert_history` に列 `snapshot_claimed_at` を 1 つ足し、まだ試みていない送信待ちを除く全部の行に値を入れる。戻すときは、上の `downgrade` がこの列も消す。失われる通知やスナップショットは無い。
- 続く移行 `a576e3a4b5c6`（PR E3a）は、`alert_rules` に列 `notify_targets` を足し、`alert_states.open_targets`（発火を知らせた先）の空の行に値を入れる。戻すときは、上の `downgrade` がこの列も消す。失われるもの:
  - **ルールに保存した通知先（`notify_targets`）。** もう一度更新すると、どのルールも未設定（メールだけ）になる。残すなら、戻す前に、設定 → アラートの **エクスポート** で書き出す。ルールのほかの設定・状態・履歴・送信待ちのメールは残る。

ログの型を付ける前のコードが稼働を続けている間に取り込んだログには、型のキーが入らない。
移行済みの DB で新しいコードを稼働させると、定期ジョブが追いついて型を付ける。
旧版のプロセスを起動し直す場合、そのコードが移行後のリビジョンを認識できなければ起動時の確認で止まる。
型の移行を直前の版（`a0b1c2d3e4f5`）までダウングレードすると、ログ本文は残り、型のキーと台帳は消える。
再度アップグレードしたときは、保持されているログから台帳を作り直す。

## 6. 関連ドキュメント

- バックエンド全体入口: `docs/development/backend.md`
- システム全体像: `docs/features/architecture.md`
- 開発者向け詳細: `docs/development/development.md`（チャット/LLM の挙動や環境変数の詳細）
