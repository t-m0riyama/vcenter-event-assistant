# バックエンドガイド

本ドキュメントは、vCenter Event Assistant のバックエンドを **最短で把握して運用・改修に着手することを目的** としています。対象読者は、開発者と運用担当者の両方です。

## 0. この文書の位置づけ

- [`docs/development/backend.md`](backend.md): バックエンド全体の把握（本ドキュメント）
- [`docs/development/development.md`](development.md): 開発者向け手順（テスト、ツール、LLM詳細など）
- [`docs/operations/backend-operations.md`](../operations/backend-operations.md): 運用（監視、障害対応、変更管理）
- [`docs/development/backend-internals.md`](backend-internals.md): 開発者向けの詳細解説（機能を追加・変更するためのガイドなど）

## 1. 役割と構成

バックエンドは FastAPI を中心に、次を担います。

- `/api` の HTTP API 提供
- vCenter からのイベント・メトリクス・インベントリの収集（pyVmomi）
- 永続化（SQLAlchemy async + PostgreSQL/SQLite）
- 定期ジョブ実行（APScheduler）
- ダイジェストと期間チャットの LLM 連携（任意）

主な実装起点:

- アプリ起動: `src/vcenter_event_assistant/main.py`
- 設定: `src/vcenter_event_assistant/settings.py`
- ジョブ: `src/vcenter_event_assistant/jobs/scheduler.py`
- ルーター: `src/vcenter_event_assistant/api/routes/`
- サービス層: `src/vcenter_event_assistant/services/`

## 2. 主要 API クイックリファレンス

`main.py` で `/api` 配下に各ルーターが登録されています。代表 API は次のとおりです。

### 2.1 システム・設定

- `GET /health`  
  ヘルスチェック（`{"status":"ok"}`）。
- `GET /api/config`  
  保持日数やサンプリング間隔などの公開設定を返します。`alert_evidence` は発火時の材料（Issue #577）の設定（`max_per_day`・`max_per_key_per_day`・`before_hours`・`after_minutes`・`retention_days`・`result_retention_days`）で、ルールの画面の説明と、全体の停止（`max_per_day` が 0）の表示に使います。

### 2.2 vCenter 管理

- `GET /api/vcenters`
- `POST /api/vcenters`
- `GET /api/vcenters/{vcenter_id}`
- `PATCH /api/vcenters/{vcenter_id}`
- `DELETE /api/vcenters/{vcenter_id}`
- `GET /api/vcenters/{vcenter_id}/test`  
  登録済み vCenter への接続テストを実行します。接続できないときは 502 に `X-VEA-Error-Code: vcenter_connection_failed` を付け、`detail` に日本語の理由（接続先と、例外の理由。pyVmomi の fault は `msg` か型名、ユーザー名・パスワードの誤りは日本語の固定の文）を入れます。画面は 5xx の理由を汎用の文言に置き換えますが、この印があるときだけ `detail` を行の下に出します。

### 2.3 イベント・メトリクス

- `GET /api/events`  
  フィルタ付きイベント一覧（`total` を含む）。利用者向けの説明は [events.md](../userguide/events.md)。
  `entity_moid`（1〜256 文字。Issue #553 の対象の詳細画面）を渡すと、その moid を主な対象に持つイベントと、子の表（`event_entities`）で所属以外の役割の関連する対象に持つイベントに絞り、各行に `entity_match`（`primary`・`related`）を付ける。条件はタイムラインと共通の `services/entity_event_filter.py` で作る。moid は vCenter の中でしか一意でないので `vcenter_id` が必須（無ければ 422）。`entity_moid` を渡したときだけ期間を `[from, to)`（タイムラインと同じ）にし、渡さないときは従来どおり終わりを含む（`<= to`）。`entity_contains` と両方を渡すと両方で絞る。任意の `entity`（対象名、1024 文字まで）を `entity_moid` と一緒に渡すと、moid の無い古い行（NULL・空文字）を対象名の完全一致（大文字と小文字を区別しない）で拾う（タイムラインの `entity` と同じ意味で、同じ共通の関数に渡す。画面の「タイムラインの条件を使う」が写す）。`entity_moid` なしの `entity` は 422。並びは `occurred_at` の降順、同じ時刻は `id` の降順。`entity_match` は一覧の行（`EventListRow`）だけが持ち、`entity_moid` を渡さないときは鍵ごと出さない（1 件の取得・コメント更新・ダッシュボードの行は持たない）。`entity_moid` に C0 の制御文字（U+0000〜U+001F）か DEL（U+007F）があれば 422（`api/query_validation.py`。`/api/entities/summary`・`/api/entities/alerts` も同じ）。
- `PATCH /api/events/{event_id}`  
  イベントへのユーザーコメント（運用メモ）更新（利用者向けは上記 events.md）。
  イベント一覧の `items`、コメント更新の応答、ダッシュボードの `top_notable_events` はいずれも、主な対象の `entity_name`、`entity_type`、`entity_moid` を含む。moid が保存されていない場合、`entity_moid` は `null` になる。
- `GET /api/events/event-types`  
  イベント種別一覧。
- `GET /api/events/rate-series`  
  指定イベント種別の時系列件数。
- `GET /api/logs`
  保存済みログのフィルタ付き一覧（`limit` は最大200件、`offset` と `total` あり）。
- `GET /api/logs/export.csv`
  同じフィルタに一致する全ログを1回のHTTPリクエストでCSVダウンロード。`time_zone` はIANAタイムゾーン（省略時UTC、画面からは表示設定のTZを送信）。2,000件ずつ時刻・IDのカーソルで取得し、COUNTや深いOFFSETを使わず送信する。ログの内容など外部から入り得る文字列の列は、`=` `+` `-` `@` タブ・CR・LF と全角の `＝` `＋` `－` `＠` で始まるとき先頭に `'` を付ける（CSV injection 対策。時刻・オフセット・数値の列は対象外）。
  CSVはUTF-8 BOM・CRLF。日時列は選択TZの `YYYY/MM/DD HH:mm:ss`、末尾の `time_zone` と `utc_offset` にTZ名と発生基準時刻 `effective_at` 時点のオフセットを記録する。
  開始後の追加ログを除外し、取得前に削除されたログは許容する。各バッチ取得後にDBセッションを閉じる。途中障害では転送を終了し、部分ファイルが残る場合は再ダウンロードする。
- `GET /api/metrics/keys`  
  メトリクスキー一覧。
- `GET /api/metrics`  
  メトリクス系列（`total` と `X-Total-Count` を返却）。利用者向けの説明は [graph.md](../userguide/graph.md)。
- `GET /api/metrics/baseline`
  グラフに重ねる平常の帯（`vcenter_id`・`entity_moid`・`metric_key`・`from`・`to` が必須、期間は 31 日まで。viewer 以上）。応答は `enabled`・`weeks`・`points`（時間帯ごとの `hour_start`・`low`・`median`・`high`・`weeks`）。指標が `BASELINE_METRIC_KEYS` の対象外のときだけ `aggregated: false` を足す（Issue #553 の PR E。対象のときは項目を出さず、足す前と同じ形。読む側は、無ければ真とみなす）。判定は集計（`services/baseline/rollup.py` の `metric_key_condition`）と同じ規則の `metric_key_is_aggregated` で行う。`aggregated` は判定を伝えるだけで帯の計算は変えないので、対象から外す前の集計が残っていれば `points` は返る。対象の詳細画面の **主なメトリクス** は、`aggregated: false` を「集計していない」、対象で `points` が空なら「記録が数週たまってから出る」と書き分ける。
- `GET /api/dashboard/summary` — 利用者向けの説明は [summary.md](../userguide/summary.md)  
  直近24hの集約サマリー。
- `GET /api/dashboard/attention` — タブの印と、新しいアラートの知らせ（Issue #556）  
  直近 24 時間の要注意イベントの件数と発火中のアラートの件数、通知履歴の発火の行（再通知の間隔の中で知らせなかった `cooldown` の行を除く。`new_fired` も同じ）の最大の id（`latest_fired_history_id`）と行の `occurred_at` の最大（`latest_fired_occurred_at`）、アラームの区間を初めて見た時刻の最大（`latest_alarm_seen_at`、アプリの時計）。任意の `fired_after_id`（0 以上）を渡すと、その id より後の発火の行を `new_fired`（`total` と新しい順の先頭 20 件。対象は通知履歴と同じ方法で解決）で返す。`notified_at` は配信のやり直しで進むので、新しさは id で見る。SQLite は消した最大の id を次の行に使い回す（表に `sqlite_autoincrement` が無い）ため、通知履歴の最新の行を消した後の発火は基準と同じ id になりうる。これを補うため、応答の `latest_fired_occurred_at`（通知履歴の行の `occurred_at` の最大。発火・回復を評価したときのアプリの時計で、配信のやり直しでは動かない）を任意の `fired_after_at` に併せて渡すと、「id は基準以下だが、`occurred_at` が基準より後」の発火の行も加える（2 つの条件は重ならず、それぞれ `ix_alert_history_state` の id の範囲と `ix_alert_history_occurred_at` の範囲で引く）。`new_fired` の行は、`occurred_at`・id の新しい順の先頭 20 件（id の順と時刻の順は入れ替わりうるので、id の側も基準より後の範囲を時刻の順に並べ替えてから選ぶ）。任意の `red_alarms_after` を渡すと、その時刻より後（排他）に初めて見えた、開いている重大の区間を `new_red_alarms`（`total` と先頭 20 件。加えて `marks` に、当てはまる区間の `id` と `first_seen_at` を新しい順に 500 件まで）で返し、`latest_alarm_seen_at` は `last_seen_at` がその時刻より後の区間だけから取る（無ければ `red_alarms_after` そのもの。索引 `ix_vcenter_alarm_intervals_last_seen_at` で引き、表を全件読むのは基準の無い要求だけ）。区間の `first_seen_at` は保存の直前の時刻なので、vCenter の保存が並ぶと基準より前の時刻の区間が後から確定することがある。読む側は基準を少し遡らせて渡し、重複を区間の `id` で除いてよい（`items` に入らなかった区間も `marks` で除ける）。警告から重大に上がった区間は `first_seen_at` が動かないので含まない。`new_fired`・`new_red_alarms` は、同じ応答で返す基準（`latest_fired_history_id`・`latest_fired_occurred_at`〔`fired_after_at` を渡したときだけ〕・`latest_alarm_seen_at`）を先に読み、それ以下に区切る。基準を読んだ後に確定した行は次の問い合わせで返すので、応答の基準を次の要求に渡せば、同じ行を 2 回数えない。基準を渡さなければ `new_fired`・`new_red_alarms` は `null`。画面は全タブで約 60 秒ごとに呼ぶので、重い問い合わせを足さない。viewer 以上。
- `GET /api/dashboard/firing-alerts` — 概要の「対処が必要なもの」（[summary.md](../userguide/summary.md#3-対処が必要なもの)）  
  発火中のアラートの件数（有効なルールの分）・有効なルールの件数と、レベルの高い順・新しい順の先頭 3 件（対象はアラートの通知履歴と同じ方法で解決）。viewer 以上。
- `GET /api/dashboard/detected-patterns` — 同上  
  直近 24 時間に検知した組み込みの障害パターンの件数と先頭 3 件、判定を省いたパターン、パターン数。先頭 3 件は、タイムラインと同じ規則で検知をまとめてから切る（Issue #573 の PR D）。まとまりの行は、今の項目（`entity_moid` など）に代表のメンバー〔先頭〕の値を入れ、`group`（`scope_kind`〔`device` か `cluster`〕・`scope_moid`・`scope_name`・`device_id`・`host_count`・`first_utc`・`last_utc`・`event_count`）を添える。単独の検知の行と古いサーバーの応答では `group` は `null`。`total` は今のまま検知の数で、まとまりを 1 件と数えた数は `rows_total`（古い応答では `null`。画面は `rows_total ?? total` で数える）。判定は 60 秒の間プロセスの中で使い回し、使い回しが切れたときに要求が重なっても判定は 1 回にまとめる（例外は覚えない）。viewer 以上。

### 2.4 ルール・ガイド・アラート

- `GET/POST/PATCH/DELETE /api/event-score-rules`
- `POST /api/event-score-rules/import`
- `GET/POST/PATCH/DELETE /api/event-type-guides`
- `POST /api/event-type-guides/import`
- `GET /api/event-patterns`
  組み込みの障害パターンの一覧。viewer 以上で参照できる。各定義は `id`、`title`、`description`、`level`、`kind`（`repeat`、`sequence`、`occurrence`）、`steps`（段ごとの `event_types`）、`within_minutes`、`min_count`（`repeat` 以外は `null`）、`subject`（`device` または `null`）を持つ。
- `GET /api/event-patterns/history`（検知の記録の一覧。Issue #574 の PR B）
  viewer 以上。`vcenter_id` は必須（未登録は 404）。`entity_moid`（そのホストの検知の単位の行 `unit_kind=entity` だけ。まとまりは表示の見本が 20 台までで漏れるため返さない）、`pattern`（組み込みの ID。無い ID は 422）、`from`・`to`（1 回分との重なりで絞る。`from` が `to` より後なら 422）、`cursor`（前の応答の `next_cursor`。読めなければ 422）で絞る。終わりの時刻（`last_utc`）の新しい順、同じなら `id` の新しい順に 50 件ずつ返す。各行は `id`、`pattern_id`、`title`、`level`、`unit_kind`（`entity`・`cluster`・`device`）、`subject_key`、`device_id`（デバイスが主語のパターンの単位の行だけ、小文字）、`entity_type`、`name`（今のインベントリの名前、無ければ記録した時点の名前、それも無ければ `subject_key`）、`first_utc`、`last_utc`、`event_count`（目安。行が記録のジョブの読む範囲〔窓の始まりの 4 時間前から〕やイベントの保持期間より前から続くときは、後から検知に入った古い ID のイベントを数えず少なく出る。並び〔sequence〕の起点が遅れて入れ替わったときや、まとまりの組み方でホストが外れたときは、外れたイベントを数えたまま残り多く出る。条件の詳細は `docs/operations/backend-operations.md` の検知の記録の件数の項）、`host_count`（まとまりだけ。500 台まで）、`host_overflow` を持つ。応答の `status` は、記録のジョブを止めている（`DETECTION_RECORD_INTERVAL_SECONDS=0`）、この vCenter の記録がまだ無い、カーソルの最後の回（`updated_at`）が `DETECTION_RECORD_INTERVAL_SECONDS` の 3 倍と 15 分（`history.py` の `STALE_INTERVAL_FACTOR`・`STALE_MIN`）の長いほうより前（ジョブが動いていない。`SCHEDULER_ENABLED` は見ず DB の事実で決める。一意の違反で戻した回も `updated_at` は進む）ときに `not_recorded`、ほかは `recorded`。`reason` は `not_recorded` の理由で、順に `disabled`・`no_cursor`・`stale`（`recorded` なら `null`）。`recorded_since` は回数を数えられる範囲の始まりで、カーソルの `recorded_since`（最初の回か、読めない範囲があって進めた回の、窓の始まり）と、保持期間の始まり（今 − `DETECTION_RECORD_RETENTION_DAYS`）の遅いほう。`pattern` で絞ったときは、そのパターンの始まり（`event_pattern_starts.started_at`）との遅いほうで、そのパターンを今の条件でまだ記録していなければ `not_recorded`・`no_cursor`・`null` になる。絞らないときは、始まりが `recorded_since` より遅いパターンを `later_starts`（`pattern_id`・`title`・`recorded_since`。まだ記録していなければ `null`）に、ID の順で返す。記録のジョブは、前の回がイベントの保持期間より前か、遅れて届いた範囲を保持期間で切った回に、カーソルの `recorded_since` を窓の始まりに進める。行数の上限で省いた回は、省いたパターンの始まりだけを進める。`window_days` は保持期間の日数（0 なら `null`）。キーセットで送るので、ページを送る間に行が延びる（`last_utc` が新しくなる）と、その行はどちらのページにも出ないことがある（画面は条件を変えたときや再読み込みで先頭から読み直す）。カーソルは、形が読めないもののほか、`id` が 1〜2^31−1 の外のもの、UTC に直せない時刻のものも 422 にする（`from`・`to` も同じ）。
- `GET/POST/PATCH/DELETE /api/alerts/rules`
- `POST /api/alerts/rules/import`
- `GET /api/alerts/webhooks`（通知先に選べる Webhook の名前と形。viewer 以上。URL と鍵は返さない）
- `GET /api/alerts/history`（通知先ごとの結果は、行の `deliveries`。[配送の表](#対象と通知の規則の列)）
- `POST /api/alerts/history/bulk-delete`（管理者。本文 `{"ids":[...]}`、最大 200 件。存在しない ID は無視し、削除件数を返す）
- `DELETE /api/alerts/history/{history_id}`（管理者）
- `POST /api/alerts/states/resolve`（イベントスコア型・障害パターン型。対象を列に持つ行で、評価との重なりに 3 回続けて負けたら `409` と `X-VEA-Error-Code: alert_state_changed`）

通知履歴の `entity_moid` は、`metric_threshold` の `context_key` が `{vcenter_id}:{entity_moid}` 形式のときに入る。対象名を解決できない場合も返す。旧形式のキーや、イベントの種別だけを鍵にする `event_score` の通知では `null` になる。対象を列に持つ通知は、種類によらず列の値になる（[対象と通知の規則の列](#対象と通知の規則の列)）。

`event_pattern` の通知履歴とタイムラインのアラート行は、`context_key` から `vcenter_id` と `entity_moid` を取り出す。対象名は、組ごとに `events.occurred_at DESC, events.id DESC` で最新の `event_entities` の行からまとめて引く。保持期間などで名前を引けないときは `null` になる。

`event_pattern` の `context_key` の真ん中が `@cluster/{クラスタの moid}`・`@device/{デバイス ID}`（Issue #573 の PR F の、まとまりで通知するルールの鍵。`parse_event_pattern_scope()`）のときは、次のように読む。真ん中が `@` で始まるほかの値（知らない印・値の無いもの）は、対象もまとまりも持たない鍵として扱う。

- 通知履歴（`GET /api/alerts/history`）と概要の発火中の行（`GET /api/dashboard/firing-alerts`）: `entity_moid`・`entity_name` は `null`（行のリンクは vCenter と時刻だけで開く）。`scope_kind`（`cluster`・`device`）・`scope_value`（クラスタの moid かデバイス ID）・`scope_name`（「クラスタ cl01」「デバイス naa.xxx」。クラスタの名前は `inventory_objects` から引き、引けなければ moid）を返す。ほかの行では 3 つとも `null`（古いサーバーの応答には無い）。
- インシデントへの通知の写し: `entity_moid` は `null`、`entity_name` に `scope_name` を写す。`context_key` はそのまま写す。
- タイムラインのアラート行: `ref.entity_moid` は `null`、`ref.scope_kind`・`ref.scope_value` を入れ、`detail` の対象を「対象: クラスタ cl01」にする（調査資料の `items.csv` には `scope_*` の列を足さない。対象は `detail` に出る）。対象の moid で絞ったときは、ホストの鍵に加えて、その moid をクラスタとする鍵（`{vc}:@cluster/{moid}:{pattern}`）も当てる。ホストで絞ったとき、そのホストのクラスタの鍵は当てない。`@` で始まる moid で絞ったときは、障害パターンのアラートを当てない。
- 対応手順の候補: 共通の対象の鍵からはホストを取らない（写しのイベントからだけ取る）。
- 通知のテンプレート: 変数 `resource_label` を足し、組み込みのテンプレートの件名と `Resource:` に使う。ホストの鍵とほかの種別では `context_key` と同じ値。共通の対象の鍵では、評価が `extra_context` に渡した値（台数つき）を使う。渡されないとき（手動の解消）は、同じルールと鍵の行の `alert_states.resource_label`（今のメンバーの表記）を使い、それも無ければ `scope_name` と同じ表記を引いて `extra_context` に足す。手動の解消の本文は、共通の対象の鍵のときだけ末尾に ` (クラスタ cl01)` の形で表記を添える（ホストの鍵では前の版と同じ文）。

障害パターンの判定（`event_patterns/query.py`）は、moid が `@` で始まる `event_entities` の行を材料から除き、WARNING を出す（ルールの設定に関係なく）。

通知を登録したときの表記は `alert_history.resource_label`（NULL を許す Text）に残す。共通の対象の鍵の通知と、対象を列に持つ通知（下）だけが値を持ち、ホストの鍵とほかの種別、列を足す前の行は NULL。共通の対象の鍵の行では、通知履歴・インシデントへの写し・タイムラインの行が、値があれば `scope_name`・対象の文にそれを使う（対象を列に持つ行の表記は `target_label`。次の項の「読む側」）。概要の発火中の行は、行の `alert_states.resource_label`（今のメンバーの表記）を使う（下）。

対象を列に持つ通知（次の項）の表記も、同じ `extra_context` の `resource_label`、`alert_states.resource_label`、`alert_history.resource_label` の経路で渡す。

#### 対象と通知の規則の列

イベントのスコアの対象ごとの鍵・状態のアラート・平常との比較（Issue #576 の ②③④）のために、移行 `a576b1c2d3e4` で足した列。**全部を使うのは、対象ごとの `event_score` のルール（`config.key_by: "entity"`。PR B2b）と、[状態のアラート](#状態のアラートentity_state)（`entity_state`。PR C1b）、[平常との比較のアラート](#平常との比較のアラートbaseline_unusual)（`baseline_unusual`。PR D1）だけ。** ほかの種類（`metric_threshold`・種別ごとの `event_score`・`event_pattern`）が書くのは、`registered_at`・`alert_uid`・`snapshot_claimed_at` ・`open_targets`・`notify_seq` と、障害パターンで Webhook にだけ伝えたときの `notify_reason` だけ（残りは NULL のまま）。使い方の正本は、計画書 [`2026-12-22-alert-conditions-and-webhook.md`](../plans/2026-12-22-alert-conditions-and-webhook.md) の 2.2 と 2.6。

| 表 | 列 | 意味 |
|---|---|---|
| `alert_states`・`alert_history` | `vcenter_id`・`entity_moid`・`entity_name`・`condition`・`stage` | 対象と、イベントの種別か条件の ID、段。`vcenter_id` に外部キーは無い（vCenter を消しても履歴に残る）。`vcenter_id` が NULL の行は、対象を `context_key` から読む |
| `alert_states` | `last_judged_at`・`candidate_since` | 最後に判定できた時刻と、逆の判定が初めて出た時刻 |
| `alert_states` | `open_targets` | 発火を知らせて、まだ回復を知らせていない通知先。NULL は「分からない」、`[]` は「どこにも開いていない」 |
| `alert_states` | `notify_seq` | 行の版 |
| `alert_states` | `alert_uid` | 受け側が発火と回復を対応付ける ID（移行 `a576e1b2c3d4`）。どの種類でも、最初に配送を登録したときに 1 回だけ入れる。それまでは NULL |
| `alert_history` | `registered_at` | 通知を登録した時刻。どの種類でも登録のときに入れ、配信のやり直しでは変えない。列を足す前の行は NULL |
| `alert_history` | `notify_reason` | 知らせなかった理由など。NULL は普通の通知 |
| `alert_history` | `snapshot_claimed_at` | 自動のスナップショットと材料を作る番を取った時刻（移行 `a576e2b3c4d5`）。どの種類でも、最初の試行の開始か、送らずに作る登録のときに 1 回だけ入れる。それまでは NULL で、この版で登録した `notify_reason` のある通知でも NULL のまま。移行の前に終わった行には、理由があっても値が入っている。API には出さない |

- **鍵:** `alert_eval_common.entity_condition_context_key()` で作る。形は `{vcenter_id}:{moid}:{条件}` で、moid と条件の中の `%` を `%25` に、`:` を `%3A` に替える。512 文字を超えたら、vCenter の ID より後ろの全体を `%h` と SHA-256 の 16 進に替える。元に戻せないので鍵は分解せず、対象は列から読む（`parse_metric_context_key`・`parse_event_pattern_context_key` に渡さない）。今の 3 種類の鍵は変えていない。
- **配送に渡す経路:** 評価が `AlertState` の行の列に値を入れれば、`AlertEvaluationDeps.queue_notify()` と手動の解消が `PendingAlertNotification` に写し、`enqueue_notification()` が `alert_history` の列・描画の変数・送信待ちの JSON に入れる。JSON と描画の変数には、値のある項目だけを入れる。読み戻す `pending_from_outbox()` は `payload.get` を使う（更新の前に作った送信待ちの行と、今の種類の行にはキーが無い）。
- **読む側:** `vcenter_id` が NULL でない行は、種類によらず対象を列から読み、鍵を分解しない。NULL の行は上の鍵の規則のまま。
  - 通知履歴・概要の発火中の行・新着の行: `vcenter_id`・`entity_moid`・`entity_name` に列の値を入れる（`scope_*` は `null`）。`target_label`（通知に出した表記 = `resource_label`）を足す。新着の行には `condition` も、通知履歴と概要には `condition`・`stage` も、`GET /api/entities/alerts` には `condition`・`stage` だけを足す。値の無い行ではキーごと省くので、今の種類の応答は変わらない。
  - 対象の絞り込み（`GET /api/entities/alerts` とタイムラインの moid の指定）: `entity_alert_keys.entity_alert_row_condition()`。列の完全一致か、`vcenter_id` が NULL の行の鍵の完全一致。
  - タイムラインの vCenter の絞り込み: 列の一致か、`vcenter_id` が NULL の行の今の規則（種別だけの `event_score` は残す）。行の `detail` は「イベント種別: … / 対象: …」（`event_score` と `baseline_unusual` 以外は「条件: …」）。`ref.event_type` は LLM の材料にそのまま渡るので、`event_score` の `condition` だけを入れ、鍵と条件の ID は入れない。`entity_type` は列に無いので、moid が `host-` で始まる行だけ `HostSystem` にし、ほかは null。
  - 発火時の材料: 列の vCenter と moid でタイムラインを絞る（moid が無ければ vCenter だけ）。状態と影響範囲も同じ対象で集める。
  - インシデントへの写し: 列の値を写す。moid も名前も無い通知だけ、`entity_name` に表記を写す（1,024 文字まで。画面はこれをタイムラインの絞り込みに使わない）。`condition`・`stage` は、同じ名前の列（移行 `a576c1d2e3f4`、NULL 可。過去の写しは埋めない）に写す。
    - 今の種類の写しも、鍵から取り出した `vcenter_id` を持つ。写しでは `vcenter_id` ではなく `condition` の有無で見分ける。`vcenter_id` だけで条件と名前の無い通知は、鍵が出ないよう、moid を `entity_name` に写す。
    - `condition` のある写しは、インシデントの詳細と調査資料の報告書で「対象 / 条件」と出す（対象は `entity_name`、無ければ `entity_moid`。報告書は 2 つを別々に 200 文字で切る）。`stage` は画面にも報告書にも出さない。
    - `GET /api/incidents/{id}` の `alerts` と `incident.json` では、値の無い欄をキーごと省く。`alerts.csv` は、条件か段のある写しが 1 件でもあるときだけ、`entity_name` の後に `condition`・`stage` の列を足す。
    - LLM の材料には、どちらも送らない（`TABLE_FIELDS` の `N`）。
  - 自動スナップショット: `operator_note` は「自動スナップショット: ルール名 (表記 / 条件)」。`trigger_evidence` に `target_label`（通知に出した表記。無ければ名前、moid の順）と `condition` を、値のあるものだけ足す。調査資料の「アラートの根拠」の「対象の鍵」は、この 2 つがあれば鍵の代わりに出す。`trigger_id` と `trigger_evidence.context_key` は鍵のまま（重複の判定と、元の行との照合に使う）。障害パターンの共通の対象の鍵は表記を持つが、`vcenter_id` と `condition` の列が NULL なので、メモも根拠も鍵のまま。
  - `GET /api/entities/alerts` の `enabled_rule_count` は、`metric_threshold`・`event_pattern` ・`entity_state` と、`key_by` が `entity` の `event_score` を数える。`baseline_unusual` は対象を持たないので数えない。
  - 知らせなかった行（`notify_reason` のある行）: タイムラインの `detail` の末尾に理由を書く（LLM の材料には `detail` を送らない）。発火なら兆候（`is_signal`）に数える。ただし `webhook_only` は数えない（まとめ先が変わっただけで、新しく起きたことではない）。「影響の大きい対象」（`top_entities`）にも、`webhook_only` の行は解消も含めて数えない。概要の新着（`latest_fired_history_id`・`new_fired`）からは `cooldown` と `webhook_only` を除く。
  - `GET /api/alerts/history` の `resolves_silently`: 解消できる行のうち、`open_targets` が `[]`（発火をどこにも知らせていない）のときだけ `true` で入る。解消の確認の文が使う。
- **通知の規則:** `services/alerting/notify_rules.py`（Issue #576 の PR B2a）。上限と間隔（`register_firings()`）を使うのは、対象ごとの `event_score`・状態のアラート・平常との比較の評価だけ。版の比較は、すべての種類の評価と手動の解消が使う（PR E3a）。
  - 状態の行は `write_state()` だけで変える。読んだ `notify_seq` のままの行だけを変えて版を 1 進め、負けたら `AlertStateChanged` を出す。評価は、この例外を `session_scope` の外まで出してルールの評価を丸ごと戻す。手動の解消は `retry_if_changed()` で、毎回新しいセッションで読み直す（最初を含めて 3 回まで）。やり直すたびに `AlertEvaluationDeps` も作り直す（使い回すと、戻した通知がキューに残り、次に登録される）。属性への代入は、id だけを条件に flush され、版の比較をすり抜けるので使わない。
  - メトリクス・種別ごとの `event_score`・障害パターンの評価は、行の属性に代入してから `write_assigned()` で書く。変わった列だけを、`write_state()` と同じ条件で書く。**代入を始めてから呼ぶまでに、問い合わせ・flush・`begin_nested()` をしない**（どれも flush し、版の比較をすり抜ける）。障害パターンの単位（`alert_event_pattern_units`）は、行の後に書く。手動の解消も同じ順で、逆にすると PostgreSQL でデッドロックする。単位だけが変わったときは、その単位を引く行の鍵を `touched` に渡して版を進める。
  - 障害パターンの `open_targets` と、Webhook にだけ伝える変化は、`_Openings` が評価の前後の差から 1 度に決める。行を変える前に作り、発火中の単位を別の鍵の行へ写すたびに `move()` を呼び（経路を足したら、これも足す）、最後に `settle()` を呼ぶ。途中で登録すると、同じ評価で移した行を再通知・解消したときに、発火が 2 件届くか、受け側の知らない鍵の解消が届く。
  - `register_firings()` は、1 回の評価の発火を 1 度に受ける。順は、再通知の間隔、上限（1 ルール 10 分で 20 件。`registered_at` で数える）。省いた行は `notify_reason` を付けて履歴にだけ残し（`firing` のままの再通知は残さない）、件数を最後に送る 1 通の本文と `extra_context` の `omitted_count` に入れる。`load_details` を渡すと、送ると決まった分の本文だけを読む。
  - 送る先は、発火が `rule_targets()`（設定に無い名前も含む。配送を `skipped` で残すため）、回復と `stale` が `open_targets`。今の種類は、行に代入する前に `mark_notified()`（発火）か `known_targets()`（回復）で決める。`queue_notify()` の `targets` は省けない。
  - `register_closing()` は回復と `stale`、`close_silently()` は通知なしの解消（`reason` は `quiet`・`out_of_scope`）。Webhook にだけ伝える通知は `queue_webhook_only()` で登録する。`opened_targets()`・`closing_targets()`・`silent_close_targets()`・`move_targets()` は `open_targets` の計算だけをする。移行 `a576e3a4b5c6` の後は、どの種類も値を入れて行を作る（NULL の行は無い）。残っていれば、`known_targets()` が移行と同じ規則で読む。
  - `close_target_rows()`（PR C1c）は、対象を列に持たない種類（`metric_threshold`・`event_pattern`・種別ごとの `event_score`）の評価が、状態の行を読んだ直後に呼ぶ。`vcenter_id` のある、解消していない行（`firing`・`stale`・`pending`）は、読み込みで種類を変えたか `key_by` を戻したルールに残ったものなので、知らせずに閉じる。行は評価が元から全部読むので、問い合わせは増えない。種類を変える道は読み込みの上書きだけ（`PATCH` は `rule_type` を受け取らない）。
  - `notify_reason` のある通知は、`enqueue_notification()` が `delivery_status = "skipped"` の履歴だけを作り、送信待ち・スナップショット・材料は作らない。`webhook_only` だけは配送と送信待ちを作る（スナップショットと材料は作らない）。`GET /api/alerts/history` は、値のある行だけに `notify_reason` を返す。
- **配送の表**（Issue #576 の PR E1a、移行 `a576e1b2c3d4`。計画書の 2.5）: `enqueue_notification()` が、`PendingAlertNotification.targets` の名前ごとに作る（PR E3b）。
  - 1 つの通知先の問題は、ほかを止めない。SMTP・宛先の未設定と、設定に無い Webhook の名前は、その配送だけ `skipped`。メールのヘッダーと Webhook の本文の失敗は、その配送だけ `failed`。件名と本文（`NotificationRenderer`）の失敗だけが、送れる配送の全部を `failed` にする。
  - Webhook の本文は、登録のときの `format`・`include_details` で作って保存する。送信待ちの `notification` は、どの通知先でも同じ形。
  - 通知先が空（`[]`）のルールは、配送の無い履歴を `skipped` で作る。登録で送信待ちが 1 つも残らず、未送信（`skipped`）があれば、発火の自動スナップショットを登録のときに作る（全部が `failed` なら作らない）。
  - `alert_deliveries`: 履歴 1 行に、通知先ごとに 1 行。結果が決まった後も残り、履歴を消すと消える。`channel` は `email`・`webhook`、`destination` は通知先の名前（メールは `email`。宛先や URL は入れない）、`status` は履歴の `delivery_status` と同じ値。`webhook_only` のほかの `notify_reason` のある履歴、通知先が空のルールの履歴、表を作る前に終わった履歴には無い。
  - `alert_delivery_outbox`: 送信待ち（主キーは `delivery_id`。クラスは `AlertNotificationOutbox`）。件名・本文・宛先・送信待ちの JSON を持ち、結果が決まったら消す。
  - `is_mock` は登録したときのモードで決め、後で変えない。モックかどうかは、履歴の `channel` ではなくこの列で判定する。
  - 再送・期限切れ・結果は配送の行に書き、履歴の列には、同じ履歴の配送の全部から計算したまとめを入れる（PR E1b。`_write_history()`）。配送が 1 つならその値のまま、2 つ以上なら `channel` は `multiple` で、計算は計画書 2.5 の表のとおり。履歴の `delivery_status`・`attempt_count` などを直接書かない。
  - 配送を書くトランザクションは、`_load_delivery()`（履歴の行の錠を取ってから読む）→ 配送の行を変える → `_update_history()`（配送を全部読み直して、まとめを書く）の順にする。錠より前に履歴や配送を読まない。履歴の削除も履歴から先に錠を取るので、逆の順にするとデッドロックする。
  - 自動のスナップショットと発火時の材料は、`_claim_snapshot()` が真を返した処理（`alert_history.snapshot_claimed_at` を NULL から変えた処理）だけが作る。錠を取った後に読んだ値で決め、まとめと同じ 1 回の UPDATE で書く。
  - 配送を書くトランザクションの中で、履歴の行を 2 回 UPDATE しない。PostgreSQL では 2 回目に外部キーの確認が走ってルールの行の錠を取り、ルールの削除とデッドロックする。
  - 保持期間の削除（`purge_old_alert_history()`）は、まとめが終わった値でも、送信待ちの行が残る履歴を消さない。
  - `alert_uid`・`sequence` は、登録したときの `alert_states` の `alert_uid` と `notify_seq`。API には出さない。
  - `GET /api/alerts/history` の行の `deliveries`（PR E4）は、`read_history_deliveries()` がページの ID で 1 本だけ引く。返すのは `channel`・`destination`・`status`・`deadline_exceeded`・`attempt_count`・`next_attempt_at`・`error_message`。`AlertDeliveryRead` に URL・鍵・宛先を足さない。
  - `deadline_exceeded` は、再送の期限で打ち切ったか。列は無く、`notification_outbox.deadline_exceeded()` が、同じファイルの `_expired_reason()` の書いた理由（配送 1 つの分）で決める。回数では決められない（1 回も試みずに期限が来ることも、1 回目で再送しない失敗になることもある）。履歴のまとめの `error_message` は通知先の名前が先に付くので、読む側で文を調べない。
- **ルールの通知先**（PR E3a、移行 `a576e3a4b5c6`）: `alert_rules.notify_targets`。`email` と `webhook:名前` の一覧で、NULL はメールだけ、`[]` は「送らない」。読むのは `notify_rules.rule_targets()` だけで、ここで `webhook:` を外す（`open_targets` と配送の `destination` には付けない）。
  - `GET /api/alerts/webhooks`（ルールの一覧と同じ、読むだけの権限）は、設定にある送り先の `name` と `format` だけを返す。`AlertWebhookRead` に URL・`secret`・`authorization` を足さない。
  - メールを含まないルールの数は、起動のときに `warn_rules_without_email()` が 1 行で警告する。
  - `PATCH` と読み込みは、欄を送らなければ今の値を保ち、null なら既定に戻す（`model_fields_set` で見分ける）。形の誤りと 20 件を超えるものは 422。`ALERT_WEBHOOKS` に無い名前は断らずに保存し、読み込みの応答の `unknown_notify_targets` に入れる。
  - 監査はイベント `alert_rule.notify_targets`。作成と変更は送った値（null は `default`、`[]` は `none`）、読み込みは変わったルールの数。
- **Webhook の部品**（Issue #576 の PR E2a。計画書 2.5 の「E2a で決めたこと」。設定は [運用ガイドの F)](../operations/backend-operations.md#f-webhook)）: `services/alerting/notification/` の `webhook_*.py`。呼ぶのは、下の配送のジョブと、起動のときの設定の検証だけ。
  - 設定の読み取りは `load_webhook_targets()`、本文は `build_webhook_body()`、送信は `WebhookChannel.send()`。送信は例外を出さず、`succeeded`・`retry`・`failed` を返す。
  - Teams・Slack の本文（PR E2c）は `webhook_chat.py`。`build_webhook_body()` に送り先の `format` を渡す。ルール名・対象・イベントの本文は、Teams では `TextRun`、Slack では `plain_text`（`& < >` は実体参照）だけに入れる。`TextBlock`・`FactSet`・`mrkdwn` に入れると、全員への呼びかけやリンクとして働く。確かめた公式の文書は、計画書 2.5 の「Teams と Slack の形」。
  - URL・`secret`・`authorization` は `SecretStr` で持つ。例外の文・ログ・画面には、送り先の名前、応答の番号、例外の型、固定の文だけを書く。値を持つ例外を連鎖させない。
  - 秘密の値を含む URL へ httpx で送るときは、クライアントを作る前から閉じた後までを `http_client_logs_hidden()` で囲む。`httpx`・`httpcore` の記録を捨てるフィルターは、`logging_config.py` の全部のハンドラに付ける（ロガーに付けると、子のロガーの記録に効かない）。
  - vCenter への接続と共通のアドレスの判定は `services/address_checks.py`。プライベートのアドレスを許すかなどの条件は、使う側に置く。
- **Webhook の配送のジョブ**（Issue #576 の PR E2b。計画書 2.5 の「E2b で決めたこと」）: `services/alerting/webhook_outbox.py` の `deliver_webhooks()`。メールのジョブ（`deliver_notifications()`）とは、錠も件数の枠も別で、`channel` が `webhook` の行だけを取る。
  - 試行の開始（期限切れ・スナップショットを含む）は `start_attempt()`、結果は `record_result()` で、メールと共通。通知先の種類ごとに違うのは送り方だけ。この 2 つの外で配送の行を書かない。
  - 送り先の名前ごとに 1 列（タスク）を作り、列の中は 1 件ずつ送る。DB の処理は、列どうしで 1 つずつにする（`_Job._database`）。HTTP を待つ間は、DB のセッションも、この錠も持たない。
  - 追い越しの判定（`_overtaken()`）は、開始のトランザクションで、履歴の錠を取った後、行を変える前に行う。`alert_uid` に索引が無いので、履歴の `context_key` の索引から引く。
  - 送り先ごとの待ち（`_holds`）と、送った時刻（`_sent_at`。頻度の上限 `_PACES` に使う）は、プロセスの中に持つ。間隔を空ける待ち（`_Job._ready()`）は、試行の開始の前に、`_Job._database` を持たずに行う。どちらもモジュールの値なので、テストでは毎回空にする。
  - 停止で取り消すのは HTTP の送信だけにし、DB の処理は途中で取り消さない（SQLite で読み取りの錠が残り、ほかのジョブの確定が失敗する）。ジョブの本体は別のタスクで流し、取り消しを受けた側（`deliver_webhooks()`）は `_Job.stop()` で送信だけを取り消して、終わりを待つ。停止のときに待たずに取り消すジョブは、`jobs/scheduler.py` の `_CANCELLED_AT_SHUTDOWN` に書く。DB の処理を途中で切るジョブは入れない。
- **古い状態の行の削除:** 保持期間のジョブの `purge_old_alert_states()`。`vcenter_id` が NULL でなく、`resolved`・`stale`・`pending` で、行の時刻（`fired_at`・`resolved_at`・`last_notified_at`・`last_judged_at`・`candidate_since`）がどれも `ALERT_HISTORY_RETENTION_DAYS` より古いものを消す。評価の窓（`ALERT_EVENT_EVAL_LOOKBACK_HOURS`）のほうが長ければ、窓を使う。0 なら消さない。
- **`stale` の理由:** テンプレートの変数 `stale_reason`。渡さなければ `metric data is outdated`。メトリクスでない種類は `extra_context` で渡す。

#### 状態のアラート（`entity_state`）

記録したホストの状態と、証明書・ライセンスの期限で発火するルール（Issue #576 の PR C1b・C2・C4。画面での名前は「状態と期限」）。設計の正本は [計画書](../plans/2026-12-22-alert-conditions-and-webhook.md) の 2.3。評価は `services/alerting/alert_eval_entity_state.py`、記録の読み取りと判定は `services/entity_state_alert_source.py`。

- **設定:** `config.conditions` に、条件の ID を 1 つ以上並べる（重複は保存のときに除く）。使えるのは `time_skew`（`host.time` の `exceeds`）、`ntp_no_servers`・`ntp_not_running`（`host.ntp`）、`mount_inaccessible`（`storage.mount`）、`sensor`（`host.sensors`・`host.sensor`・`host.hardware_status`）、`host_certificate`（`host.certificate`）、`vcenter_certificate`（`vcenter.certificate`）、`license`（`vcenter.license`）。期限の 3 つには、何日前から知らせるかを `config.expiry_days`（1〜3,650。省略は `INVENTORY_STATE_EXPIRY_WARN_DAYS`）で決められる。例: `{"conditions": ["time_skew", "license"], "expiry_days": 60}`。センサーは、どの重さから知らせるかを `config.sensor_level`（`red` か `yellow`。省略は `red`）で決める
- **422 になるもの:** `conditions` が無い・空・文字列の配列でない、評価できない ID、`conditions`・`capture_evidence`・`expiry_days`・`sensor_level` のほかの項目、範囲の外か整数でない `expiry_days`、`red` と `yellow` のほかの `sensor_level`、期限の条件が無いルールの `expiry_days`、センサーの条件が無いルールの `sensor_level`、ほかの種類のルールに付けた `conditions`・`expiry_days`・`sensor_level`。
- **行:** 対象と条件の組ごとに 1 行。期限のほかは、対象はホスト。vCenter の証明書と、vCenter に割り当てたライセンスの行は `entity_moid`・`entity_name` が NULL で、表記は vCenter の名前。ライセンスの鍵は `{vcenter_id}:ServiceInstance:license:{割り当て先の ID}`。`alert_states.state` に `pending`（1 回目の観測。通知も履歴も無い）が増える。発火中を数える場所は `firing` だけを見るので、出ない。
- **移り方:** 発火も解消も、2 回続けた観測（同期の読み始めの時刻が進んだもの）で同じ判定になってから行う。1 回目の時刻は `candidate_since` に入れ、判定が戻ったら消す。不明では、消しも進めもしない。`stale` から `firing` へは知らせずに戻し、同じ発火の中で再び `stale` になっても知らせない（`notify_rules.stale_already_notified`。メトリクスと共通）。
- **期限の移り方:** `judge_expiry()` が評価の時刻で決め、日付を読めれば 1 回の観測で発火・解消する。2 回続けた観測（`pending`・`candidate_since`）が要るのは、`notAfter` が無く vCenter の `status` だけで該当にしたとき（発火と段の変化）と、ライセンスの解消と段の戻り（同じ割り当て先に不明のライセンスが残る回は、段の戻りの 1 回目に数えない）。段の変化の 1 回目の `candidate_since` は観測の時刻の 1 マイクロ秒後にし、解消の 1 回目と見分ける（`_is_stage_candidate()`）。`alert_states.stage` に `expiring`（近い）か `expired`（切れた）を入れ、進んだら `fired_at` を今にしてもう一度知らせる（`FiringCandidate` の `kind="stage"`）。戻ったときは知らせずに書き換え、回復を知らせて解消したら NULL にする（通知なしの解消では最後の段が残る）。`stage` は API の応答と調査資料に入るが、スナップショットの `trigger_evidence` には入れない（`details` の本文で分かる）。
- **ライセンスの単位:** 割り当て先ごとに 1 件。同じ割り当て先の複数のライセンス（要素の `#2`）は 1 つにまとめ、どれかが該当すれば該当とする。`#2` は名前の順番で、同じライセンスの印ではないので、鍵に使わない。
- **ライセンスの割り当てが外れたとき:** 要約の `vcenter.licenses` があり、`dropped` と `skipped` が 0 のときだけ、行の無い割り当てを外れたとみなして閉じる。それ以外は不明（`Conditions.unread_licenses`）。
- **センサー:** ホストごとに 1 件。`judge_sensors()` が、今回読めた要素の数だけで決める。重さ以上の要素が 1 つでもあれば該当で、`stage` に最も重い状態（`yellow` か `red`）を入れる。非該当にするのは、要約の `available` が真で `dropped` が 0、読めた要素が 1 つ以上、分からない要素が 0 のときだけ。`unknown`・知らない語・型違い・持ち越した要素は「分からない」に数える。センサーが 0 件のホストは不明で、行を作らない。
  - 発火・解消・段の変化は、どれも 2 回続けた観測で決める。黄から赤へ進んだら、もう一度知らせる。解消の 1 回目を、赤への 1 回目には数えない。持ち越した要素か記録しなかった要素がある回は、段の戻りの 1 回目に数えない（`partly_unknown`。`unknown` の要素だけなら数える）が、進みは決める。
  - `unknown` の要素が残るホストは解消できず `stale` になる。`stale` の間に、読めた範囲に該当が無い観測（`ConditionState.absent`）があれば `stage` を NULL にし、次の該当を段の進み（`kind="stage"`）として知らせる。
  - `sensor_level` を `yellow` から `red` に変えると、段が `yellow` の行は、赤でなければ通知なしで解消する（`_is_below_level()`）。`pending` は赤でも閉じて、1 回目から数え直す。
  - **同期の記録・要約・要素の数を 1 つの問い合わせで読む**（`_sensor_hosts()`）。`host.sensor` と `host.hardware_status` は別々に持ち越されるので、分けると、読む間に次の回が保存されたとき、持ち越した赤を次の回の観測とみなす。状態は SQL の中で文字列のまま数える（数や真偽に変換すると、型の違う値が 1 つあるだけで PostgreSQL の問い合わせが失敗する）。
  - vCenter の入れ替わりで記録をやり直した後、どちらかのキーの行が 1 件も無ければ、非該当を回復の証拠にしない（マウントと同じ `recorded_since`）。
  - 返すのは数と、決まった種類（pyVmomi の `vim.host.NumericSensorInfo.SensorType` の列挙値と、ハードウェアの状態の `memory`・`cpu`・`storage`）だけ。名前と ID は返さず、ほかの種類は「ほかの種類」にまとめる。
- **不明:** 値を読めない、持ち越した値（`verified_at` が最後の同期の始まりより前）、古い値、vCenter 全体でマウントの行が 0 件のとき。`last_judged_at`（最後に判定できた**観測**の時刻）とアプリの起動の新しいほうから、観測の間隔の 3 倍（間隔が評価の 600 秒より短ければ 600 秒の 3 倍。既定 30 分）続いたら `stale` にして知らせる。`pending` には期限が無い（付けると、時々しか読めないホストが発火しなくなる）。
- **回復の証拠にしないマウントの 0 件:** 行の無いホストは、`candidate_since` より後に**成功した**同期で残っていると確かめるまで解消しない（`inventory_sync_states.last_started_at` は失敗でも進むので、`last_success_at` と比べる）。`mount_first_success_at` が `last_judged_at` より新しい（vCenter の入れ替わりで記録をやり直した）ときは、行が 0 件か、最後の読み取りに警告があれば、不明とみなす（`firing` と `stale` の行だけ）。
- **対象から外れた行:** `read_host_conditions()` が返さない組を、知らせずに解消する。vCenter の削除・無効、記録を止める設定（`INVENTORY_SYNC_ENABLED`・`INVENTORY_STATE_ENABLED`・`INVENTORY_STATE_TIME_ENABLED`・`INVENTORY_STATE_EXPIRY_ENABLED`・`INVENTORY_STATE_SENSORS_ENABLED`・`STORAGE_MOUNT_ENABLED`）、条件から外した、ホストが消えた、ライセンスの割り当てが外れた、のどれか。判定より先に行う。
- **評価の間隔:** ルールごとに 600 秒おき。ルールの版が変わったときと、前の回が失敗したときは、次の評価のジョブで評価する。終わるたびに INFO のログ `entity state alerts evaluated rule_id=… units=… firings=… resolutions=… elapsed_ms=…` を出す。
- **LLM に送らないもの:** 条件の ID、段、本文。種類の値 `entity_state` は、ほかの種類と同じく、種類の欄（`rule_type`・`ref.alert_rule_type`）でだけ送る（2026-12-25 の決定）。
- **手動の解消はできない**（`MANUALLY_RESOLVABLE_RULE_TYPES` に入れない）。条件が続くかぎり、また発火するため。
- **守り:** アラートのモジュールは状態の表を直接読まない。`tests/test_storage_nfs_not_exported.py` の `VETTED_READERS` が、読み取りのモジュールに届いてよい入口を固定する。NTP のサーバー名・データストア名・ライセンスの要素の ID と `editionKey`・センサーの名前と ID は、読み取りのモジュールから返さない。ライセンスの名前は通知の本文だけに書く。

#### 平常との比較のアラート（`baseline_unusual`）

平常より多いイベントの種別で発火するルール（Issue #576 の PR D1）。設計の正本は [計画書](../plans/2026-12-22-alert-conditions-and-webhook.md) の 2.4。評価は `services/alerting/alert_eval_baseline_unusual.py`、判定は `services/baseline/compare.py` の `read_unusual_event_types()`。

- **設定:** `config.exclude_event_types`（除く種別。空でない文字列の配列で、200 件まで、1 件 512 文字まで。前後の空白と重複は保存のときに除く。省略は除かない）と `capture_evidence` だけ。ほかの項目と、ほかの種類のルールに付けた `exclude_event_types` は 422。DB に使えない値が残っていれば、WARNING を出し、使える分だけを使う。
- **行:** vCenter と種別の組ごとに 1 行。鍵は `{vcenter_id}::{種別}`、`condition` は種別、`resource_label` は vCenter の名前。`entity_moid`・`entity_name`・`stage` は NULL。
- **判定:** 今の時間帯と 1 つ前の時間帯を、タイムラインと同じ式で比べ、一覧の上限（`LIST_LIMIT`）で切らずに全部返す。ちょうど正時のときは、終わったばかりの 2 つを見る。
  - 該当（`found`）は、どちらかの時間帯で多い種別。非該当は、`found` に無く、`UnusualEventTypes.is_usual()` が真の種別。それ以外は判定できない。
  - `is_usual()` が真になるのは、**2 つの時間帯のどちらも**使える過去の週が 2 週以上あり（`comparable`）、**その種別を出したコレクタの全部**が、今の時間帯を取り始めていて、1 つ前の時間帯を取りきっている（`covering`。`hourly_event_coverage`）とき。`hourly_coverage` はメトリクスだけでも付くので、これだけではイベントが届いていない時間帯を 0 件と読む。コレクタは `collectors_of_types()` で `events` から調べ、無効にした・外したものは除く（`_interval_of()`）。行ごとに、最後に判定できた時刻の 2 時間前より後にイベントのあるものだけに絞る。範囲を伝えないコレクタは、今の時間帯の始まりから「収集の間隔 + 集計の間隔（10 分）」が過ぎてから、0 件を信じる。
  - **0 件の週**は、その種別を直近の 2 時間帯に出したコレクタの全部が、その時間帯を取りきった記録のあるときだけ使う（タイムラインは、記録を始める前の週を `hourly_coverage` の有無だけで使う）。使える週が 2 週に満たない種別は `undecided` に入れ、判定できないものとして扱う。
  - **判定に使う値の全部を、2 回続けて同じに読めたときだけ判定する**（`_read_once()`）。間に集計のジョブが確定すると、古い記録と新しい件数を組み合わせて、誤って発火・解消する。判定に使う値を増やすときは、`_read_once()` が返す組にも足す。
  - 変わっていれば、トランザクションの外で待って読み直す（`_judge()`。0.5 秒から倍、合計は、読み取りも含めて 30 秒か `ALERT_EVAL_INTERVAL_SECONDS` の半分まで）。だめなら、対象から外れた行だけを閉じ、評価の時刻を進めず、`baseline alerts not judged: rollups kept changing rule_id=… consecutive=…` を INFO（3 回目から WARNING）で出す。ほかのルールを待たせないよう、`evaluate_all()` はこの種類を最後に評価する。
- **移り方:** 該当で発火して知らせ、続く間は `last_judged_at` だけを進める。非該当では `close_silently()` で知らせずに解消する。判定できない間は変えず、`last_judged_at` とアプリの起動の新しいほうから 2 時間続いたら、知らせずに解消する。該当でも、`last_judged_at` から 2 時間以上あいていれば、知らせずに閉じて、新しい発火として知らせる。間隔が 1 時間を超えるコレクタの種別では、どちらの 2 時間にも、その間隔を足す。`pending` と `stale` は使わない。
- **対象から外れた行**は、判定より先に知らせずに閉じる。vCenter の削除・無効、`BASELINE_ENABLED=false`、除いた種別、種類を変えたルールに残った行。自分の行かどうかは、鍵を作り直して比べ、`last_judged_at` があることも見る（moid の無い、対象ごとの `event_score` の行は、鍵が同じ文字列になる）。
- **評価の間隔:** ルールごとに 600 秒おき（集計の間隔と同じ）。版が変わったときと失敗したときの扱いは、状態のアラートと同じ。判定は `AlertEvaluationDeps.shared` に置き、1 回の `evaluate_all()` の中でルールの間で使い回す。終わるたびに INFO のログ `baseline alerts evaluated rule_id=… unusual=… firings=… resolutions=… elapsed_ms=…` を出す。
- **LLM に送るもの・送らないもの:** 種類の値 `baseline_unusual` は、ほかの種類と同じく、種類の欄（`rule_type`・`ref.alert_rule_type`）でだけ送る（2026-12-25 の利用者の決定）。種別（`condition`）、件数、平常の幅、本文は送らない。
- **手動の解消はできない。**

#### まとまりで通知するルール（`grouping`）

`event_pattern` のルールの `config.grouping` は `host`（省略時）か `shared`。ほかの値と文字列でない値、ほかの種類のルールに付けた `grouping` は、作成・変更・取り込み（`validate_alert_rule_config`）で 422 にする。保存済みのルールに知らない値があれば、評価はそのルールを飛ばして WARNING を出す。

`shared` の評価（`alert_eval_event_pattern.py`）は、検知を `group_detections()` でまとめ、相異なるホストが 2 台以上のまとまりを `{vc}:@cluster/{moid}:{pattern}`・`{vc}:@device/{id}:{pattern}`（デバイス ID は小文字）の鍵にする。同じ鍵になるまとまりは 1 つの鍵のメンバーとして合わせる。1 台だけの検知と共通の対象が決まらない検知は、ホストの鍵のまま。

まとめる設定は、通知するかどうかと時期をホストごとの判定のまま変えず、同じデバイス ID かクラスタの 2 台以上で検知したまとまりの中のホストを、まとまりの通知で知らせる（同じ評価で通知するホストは、まとまりごとに 1 通。その評価で通知するホストが 1 台でも、まとまりの中のホストなら、まとまりの件名と本文で送る）（計画書 `docs/plans/2026-12-09-detection-grouping.md` の F2 の決定 3・4）。

- 単位: （ルール, パターン, ホスト）。状態は表 `alert_event_pattern_units`（`context_key` はホストの鍵、`state`・`fired_at`・`resolved_at`・`last_notified_at` は `alert_states` と同じ意味、`group_key` は最後に写した行の鍵。ルールを消すと消える）に持つ。
- いつ送るか: 単位ごとに、`host` のルールのホストの鍵と同じ判定（`_judge`。状態なし → 通知、発火中で新しい検知 → クールダウン中は吸収・過ぎていれば通知、解消済みで新しい検知 → 通知、範囲に検知が無い → 通知せずに解消）をする。関数は `host` のルールと共有する。入力は評価の始めの状態だけで、同じ評価のほかの単位の結果を読まない。
- 何通にするか: 「通知」と判定した単位を、写す鍵（まとまりの鍵か、まとまらない単位はホストの鍵）ごとに束ね、鍵ごとに 1 通送る。ホストが複数のまとまりに入るときは、その単位の最も新しい検知の鍵（同じ時刻なら鍵の文字列の大きいほう）に写す。通知の判定は 1 つの鍵にだけ写すが、本文と表記のメンバーは、その鍵の今の検知のホストの全体なので、同じ評価の 2 通の両方の本文に出ることがある。本文のホストの一覧は 10 台までで、その評価で通知と判定したホストを先に並べる（10 台を超える分は「ほか n 台」に含める）。PDL のクラスタのまとまりのデバイスの行は、ホストで修飾される（共通でない）デバイスを「ローカルのデバイス n 件」にまとめる。まとまらない単位の本文は `host` のルールと同じ。
- 行: `alert_states` の行は単位から写す。写した単位に発火中が 1 つでもあれば発火中（`fired_at`・`last_notified_at` は発火中の単位の最大、`resource_label` は今のメンバーの表記）、無ければ解消。発火中の行の `fired_at` は減らさない（単位が抜けても、概要の発火中の行の並び〔`fired_at` の新しい順〕が戻らないようにするため）。単位を写さなくなった行は通知せずに解消する。鍵の入れ替わり（ルールの切り替え、1 台と 2 台以上の間、クラスタとデバイスの間、まとまりが割れる）は行の付け替えだけで、送らない。手動で解消した行に、解消していない発火中の単位が移ってくると、行は通知せずに発火中になる。
- 手動の解消（`AlertEvaluator.resolve_event_alert_manually`）: 行に写した発火中の単位をすべて解消する。守りとして、行の鍵と同じホストの鍵の単位も拾う。解消の通知の表記は行の今の表記。単位は新しい検知が無いかぎり解消のまま。
- ルールの切り替え: `host` → `shared` は、単位の無いホストの鍵の行から単位を起こし、`group_key` は元のホストの鍵にする（行の上限〔`PATTERN_ROW_LIMIT`〕で打ち切ったパターンは検知が無く鍵を割り当て直さないので、元の行が発火中のまま残る。その行の手動の解消が単位に届くようにするため）。`shared` → `host` は、`host` の評価の始めに単位からホストの鍵の行を書き直して単位を消し、発火中のまとまりの行を通知せずに解消する（打ち切ったパターンでも、まとまりの行とホストの鍵の行の両方が発火中のまま残らない）。どちらも送り直さない。
- テスト（`tests/services/alerting/test_event_pattern_grouping_eval.py`）: 同じ入力を `host` のルールにも流し、評価ごとに、`shared` が通知と判定した単位の集合が `host` が通知した鍵の集合と一致すること（E1）などを確かめる。発火中の単位は発火中の行に写り、発火中の行には写した発火中の単位がある（E5）。乱数の筋書きは、行の上限を小さく差し替えた打ち切りとルールの切り替えを混ぜる。本数は `VEA_GROUPING_SCENARIOS`（既定 300）、始まりの種は `VEA_GROUPING_SEED`。

概要の発火中の行（`GET /api/dashboard/firing-alerts`）は、共通の対象の鍵では行の `alert_states.resource_label`（評価のたびに今のメンバーで書く表記）を出す。通知履歴の行を時刻で選ばないのは、配信のやり直しで `notified_at` が進んだ前の発火の行や、解消の通知の行が当たるため。

アラートルールは `alert_level`（`critical` / `error` / `warning`）を持ち、メール通知の件名・本文および `alert_history` の各行に、通知時点のレベルが記録される。既存 DB はマイグレーションで `warning` を既定とする。イベント行の `severity`（VMware 由来）とは別の運用重大度である。

アラートルールの一覧・作成・更新レスポンスには、不透明な UUID の `revision` が入る。`PATCH /api/alerts/rules/{id}` の JSON 本文には、編集の基準にしたルールから取得した `revision` を含める。欠落や形式違反は `422`、更新対象が削除済みなら `404` を返す。版が古い場合は `409` と `X-VEA-Error-Code: alert_rule_stale` を返すので、最新の内容を読み直して変更を確認する。名前の重複も `409` になる。`config` を送ると種類に応じて検証し、設定全体を置き換える。

ルール保存とインポートの上書き時には新しい版を発行する。エクスポート／インポートでは従来の JSON 形式を使う。

#### 定期アラート評価（トラブルシュート）

利用者向けの説明（画面操作・メールの読み方・FAQ）は [alerts.md](../userguide/alerts.md) を参照する。要注目スコアとスコアルールの設定は [score-rules.md](../userguide/score-rules.md) を参照する。

- バックグラウンドジョブ `evaluate_alerts` は `ALERT_EVAL_INTERVAL_SECONDS`（既定 60 秒）ごとに動く。ログの `executed successfully` は **例外がなかったこと** を示し、必ずしも発火したとは限らない。
- **有効な AlertRule が 1 件以上**必要（設定 → アラート、有効チェック ON）。
- `metric_threshold` ルールの `config.metric_key` は、DB に保存されるキーと **完全一致** させる（CPU 利用率の例: `host.cpu.usage_pct`）。`GET /api/metrics/keys` またはグラフタブのキー一覧を参照する。UI 旧既定の `cpu.usage.average` ではサンプルにヒットしない。
- `metric_threshold` の `AlertState.context_key` は **`{vcenter_id}:{entity_moid}`** 形式（vCenter 間の MoRef 衝突を避ける）。鮮度上限（`METRIC_STALENESS_WINDOW_SECONDS`、未設定時は `PERF_SAMPLE_INTERVAL_SECONDS * 3`）を超えたサンプルは評価対象外。`firing` 中に鮮度切れすると **`stale`** へ遷移し、初回のみ通知する。
- **`metric_threshold` の続いた時間の条件**（Issue #576 の PR A1。設計は [計画書](../plans/2026-12-22-alert-conditions-and-webhook.md) の 2.1）
  - `config.for_minutes` は、しきい値以上がこの分だけ続いたら発火する条件、`config.resolve_minutes` は、しきい値未満がこの分だけ続いたら解消する条件。どちらも任意で、0〜1440 の整数。省略と 0 は条件なし（1 点で発火・解消）。例: `{"metric_key": "host.cpu.usage_pct", "threshold": 90, "for_minutes": 10, "resolve_minutes": 10}`
  - 次は 422。範囲の外や整数でない値、ほかの種類のルールに付けたとき、読む範囲（長いほうの時間 ＋ 鮮度上限と収集の間隔の 3 倍の長いほう）が `METRIC_RETENTION_DAYS` を超えるとき。`PATCH` は `config` を置き換えるので、送らなければ条件は外れる。読み込みはファイルのとおりに置き換える。
  - 続いた時間は状態に持たず、評価のたびに `metric_samples` から測る（再起動で測り直しにならない）。最新の点からさかのぼり、同じ側の点が続く最初の点から**最新の点まで**を長さとする。隣り合う点の間が「鮮度上限」と「普段の間隔の 3 倍」の長いほうを超えたら、そこで切れる。普段の間隔は、新しい 20 点の間隔の短いほうから 4 分の 1 の値。
  - 収集の揺れのため、収集の間隔の 1 割（既定 30 秒）までの不足を許す。`for_minutes` が収集の間隔より短くても、2 点以上が要る。
  - `stale` からは、しきい値以上の点が 1 つ届けば発火に戻して通知する。未満の点が届いて `resolve_minutes` に足りないときは、通知せずに `firing` に戻して解消を待つ。
  - 点の間隔が鮮度上限より長い系列（30 分おきのプラグインの指標など）では、解消を待つ間、点が届いてから鮮度上限を過ぎるたびに `stale` になり、次の点で `firing` に戻る。`stale` の間は概要の発火中に出ない。通知は 1 回だけで、発火の通知をはさまない 2 回目からの `stale` は知らせない（通知履歴の最後の行で判定する）。そのため、`firing` に戻った後にしきい値以上へ戻っても、続いて収集が止まっても、新しい通知は出ない。
  - `fired_at` は発火と判定したときの最新の点の時刻。超え始めの時刻と続いた時間は通知の本文（`details`）に書く。始まりが読んだ範囲に無いときは「少なくとも N 分」とする。
  - 計算は `services/alerting/metric_run.py`、読み取りは `services/alerting/alert_eval_metric.py`。時間の条件で結果が変わる系列だけを、まとめてさかのぼって読む。
- 発火の確認は **通知履歴**（`GET /api/alerts/history`、画面の「通知履歴」タブ）。評価で状態と通知履歴・永続送信予定を同時に保存し、別の配送ジョブが送信・再送する。メールは `SMTP_HOST` と `ALERT_EMAIL_TO` が設定されているときのみ送信される（未設定時は `channel=none`, `success=null` として履歴に記録される）。
- 評価完了時に INFO ログ `alert evaluation complete rules_enabled=N firings=M resolutions=R` が出る。`firings=0` が続く場合は閾値・キー・収集データを見直す。
- 既に `firing` 状態の metric ルールは、条件が続いても **新規通知は出ない**（エンティティごとの状態更新のみ）。回復後に再度閾値超えで firing する。
- **`event_score` ルール**（利用者向けの挙動の正本は [alerts.md](../userguide/alerts.md)。本節は実装・トラブルシュート用の補足）
  - 判定はイベント一覧と同じ DB 列 `notable_score >= config.threshold` かつ `occurred_at >= now - ALERT_EVENT_EVAL_LOOKBACK_HOURS`（**全ルール共通**。ルール `config` に lookback はない）。
  - ウィンドウは `.env` の `ALERT_EVENT_EVAL_LOOKBACK_HOURS`（1〜168、既定 1）。**アプリ再起動**で反映。`ALERT_SNAPSHOT_LOOKBACK_HOURS`（スナップショット用・既定 2）とは別。
  - `config` は `threshold`（必須・0〜100）、`cooldown_minutes`（任意、既定 10）、`key_by`（任意。`event_type` が既定、`entity` は下の「対象ごとの評価」）。`key_by` のほかの値と、ほかの種類のルールに付けた `key_by` は 422。前の版で保存した使えない値が残っていれば、WARNING を出して種別ごとに評価する。JSON インポートで `threshold` が文字列でも評価側で数値化する。レガシー `min_notable_score` は `threshold` として読む。
  - 状態は **`event_type`（イベント種別）ごと** の `AlertState` を持ち、通知の Resource / `context_key` は **イベント種別名** である。`cooldown_minutes` は **同一種別へのメール再送の最短間隔（再通知間隔）のみ** に用いる。`last_notified_at` 等と組み合わせ、**間隔未満の再送を抑止** する。
  - **沈黙やウィンドウの切れ目だけで `resolved`（自動回復）にはしない**。種別ごとの `event_score` は **自動 resolve をしない**（通知履歴画面の解消ボタンで手動 resolve する）。対象ごとのルールだけは、窓から消えたら知らせずに解消する。
  - `AlertState.fired_at` は **最後に数えたイベントの `occurred_at`** である。発火・再通知のときと、間隔の中で知らせずに数えたときに進め、発火中は戻さない（しきい値の変更などで最新のイベントが外れても同じ）。手動の解消では変えない。`resolved` の行は、`fired_at` より新しいイベントがあるときだけ発火に戻し、`cooldown_minutes` は見ない（Issue #698）。解消の時刻（`resolved_at`）と比べないのは、vCenter とアプリの時計のずれに左右され、最後に数えたイベントより新しく、解消の直前に起きて直後に取り込んだイベントを見落とすため。
  - **限界:** 発火するのは、最後に数えたイベントの時刻より新しいイベントが来たときだけ。それ以前の時刻（同じ時刻を含む）のイベントが後から取り込まれても（別の vCenter の収集が遅れて追いついた、時計が遅れている、など。鍵に vCenter を含まない）発火しない。未来の時刻のイベントを数えると、その時刻を過ぎるまで同じ種別は発火しない。
  - 評価は、行の状態が読んだときのままのときだけ書く（条件つきの UPDATE）。読んだ後に手動の解消が確定していれば、その鍵の通知も `fired_at` も進めず、次の評価に回す。ログは `event_score state changed during evaluation; deferred`（INFO）。
  - **対象ごとの評価（`key_by: "entity"`。Issue #576 の PR B2b）** は `services/alerting/alert_eval_event_score_entity.py`。鍵は `entity_condition_context_key(vCenter, 主な対象の moid, 種別)`。moid が NULL か空のイベントは、vCenter と種別の単位にし、名前は入れない。設計は計画書の 2.2 と 2.6。
    - 読み取り: 単位ごとの最新の時刻を SQL で集計する。行は、解消していないものと、窓の中の鍵のものだけを読む。本文は、送る行の分だけを id で読む。集計の `notable_score + 0` と、種別から始まる `GROUP BY` は、SQLite に時刻の索引を使わせるため（外すと保持期間の全部のイベントをたどる）。
    - 順: 窓から消えた行と、種別ごとの行（`vcenter_id` が NULL）を `close_silently()` で閉じてから、最後に数えたイベント（`fired_at`）より新しいイベントのある鍵を `register_firings()` に渡す。種別ごとに戻したルールでは、種別ごとの評価が、対象を列に持つ発火中の行を閉じる。
    - 評価が読んだ後に手動の解消が確定していれば、そのルールの評価を丸ごと戻し、次の評価でやり直す。ログは `alert state changed during evaluation; deferred rule_id=…`（INFO）。
    - 時計は `notification_outbox.utc_now()`（種別ごとの評価は `datetime.now`）。
  - ログに `Error evaluating rule` や `invalid config` が出ていないか確認する。

- **`event_pattern` ルール**
  - `config` は `{"pattern_ids": ["host-conn-flapping"], "cooldown_minutes": 10}` の形。ID の空配列は将来追加されるものを含む全パターンを選ぶ。作成・PATCH・インポートは未知の ID を 422 で拒否する。
  - `alert_event_eval_lookback_hours` の評価期間にパターンの時間幅を足して材料を読み、評価期間内のイベントを使った検知を対象にする。状態のキーは `{vcenter_id}:{entity_moid}:{pattern_id}`。最初と最後のコロンで分ける。
  - `fired_at` は最後に通知または吸収した検知の `last_utc`。発火中は `last_notified_at` から再通知間隔を過ぎ、検知がさらに伸びたときだけ再通知する。解消後は `fired_at` より新しい検知で発火する。
  - 検知が評価期間から外れたときやパターンの選択を外したときは、通知せずに解消する。上限超過・未知の ID で判定を見送ったパターンには警告を記録し、状態を維持する。手動解消は回復通知を登録する。
  - 自動スナップショットの `trigger_id` が 128 文字を超える場合は、先頭 111 文字と `_` に、元の `context_key` の SHA-256 の先頭 16 桁をつなぐ。

### 2.5 収集・ダイジェスト・チャット

利用者向けの説明（本文の読み方・画面操作・FAQ）は [digests.md](../userguide/digests.md) を参照する。

- `POST /api/ingest/run`  
  有効な全 vCenter に対して手動インジェストを実行。
- `GET /api/plugins/collectors/runs?from=&to=`（閲覧者以上）  
  収集の実行の履歴（Issue #571）。期間 `[from, to]` に重なる実行（`started_at <= to` かつ `finished_at >= from`、どちらも両端を含む）を、`started_at` と `id` の新しい順に返す。期間の少し前に始まり、期間の中で失敗した実行も含む。ただし、期間の始まりより 25 時間（設定できるタイムアウトの上限 1 日に 1 時間を足した長さ）以上前に始まった実行は返さない。`collector_id`・`vcenter_id` で絞れる。`limit`（既定 50、最大 200）・`offset` で分け、`total` に件数を返す。各行は結果（`ok`・`failed`）、取り込んだ件数、読み残しの印（`truncated`。`builtin.vcenter.host_top_vms` では、上限で対象の VM を絞った回と、時間の予算で打ち切った回）、例外の型の名前（`error_type`）と要約（`error`）を持つ。保持は `COLLECTOR_RUN_RETENTION_DAYS`（既定 30 日）。
- `GET /api/plugins/collectors/event-spans?from=&to=`（閲覧者以上）  
  イベントを取りこぼさずに取った範囲（`event_collection_spans`、Issue #443）。範囲は半開区間 `[span_start, span_end)` で、期間 `[from, to]` に重なるもの（`span_start <= to` かつ `span_end > from`）を、`span_start` の新しい順、同じ始まりはコレクタの ID のバイト順に返す。絞り込みとページ分けは実行の履歴と同じ。
- `GET /api/digests`
- `GET /api/digests/{digest_id}`
- `POST /api/digests/run`  
  ダイジェストを手動生成。
- `POST /api/chat`
- `POST /api/chat/preview`  
  期間コンテキスト付きチャットとプレビュー。利用者向けの説明は [chat.md](../userguide/chat.md) を参照する。要求の `anonymize_entity_names`（省略でき、既定は空。最大 20 件）に入れた名前は、匿名化が有効なとき、期間の集計に出なくても対象の名前（区分 `entity`）として匿名化に登録する（Issue #557）。置き換えるのは、会話の本文などで綴りが一致した箇所だけである（大文字と小文字は区別する）。本文に現れない名前は何も変えない。各要素は前後の空白を除いて 2〜1024 文字で、2 文字未満の名前（置換の対象にならない）と、匿名化のトークンの形（`__LM_ENTITY_001__` のような `__LM_…__`）を含む名前（応答を元に戻す置換が連鎖する）は `422` で断る。匿名化が無効なら使わない。

### 2.6 タイムライン

`POST /api/incident-timeline/view` は、期間内の出来事とハイライトを返す。対象の絞り込みに使う要求の項目は次のとおり。

- `entity_moid` は省略できる。前後の空白を除いたあとの上限は 256 文字で、空なら未指定として扱う。指定する場合は `vcenter_id` が必要で、無ければ `422` を返す。
- `entity` は省略でき、上限は 1024 文字。moid を指定しないときは名前の部分一致に使う。moid を指定したときは、moid の無いイベントと、対応の無いホストのログの名前の完全一致に使う。いずれも大文字と小文字を区別しない。

ログの行の `ref.log_host`（集めたホストの、接続先の表記）と `ref.log_kind`（ログの種類）は、ログの行だけに入り、ほかの行では `null` になる（Issue #569）。この項目より前に保存した結果には無い。調査資料の `items.csv` の列には足さない。

ログのホストの対応（[2.11](#211-ログのホストの対応)）は、要求ごとに 1 度だけ読み、絞り込みと行の形に使う（Issue #569 の PR C1b）。

| 要求の対象 | 当てるログ |
|---|---|
| なし | すべて |
| `entity` だけ | ホストの表記の部分一致。対応は使わない |
| `entity_moid` だけ | その moid に結んだ表記。無ければ集計しない |
| `entity_moid` と `entity` | その moid に結んだ表記と、**対応の無い**表記のうち `entity` と完全に一致するもの |

- 使う対応は、状態が `ok`・`unverified`・`host_missing` のもの。`ambiguous`・`vcenter_log`・`instance_changed` の対応と、別の moid の対応がある表記は、名前が `entity` と同じでも拾わない。`unverified`（収集の設定の一部を読めない）を `ok` と同じに使うのは、利用者の決定（2026-12-29）。
- プラグインの一覧がまだ無いとき（起動の途中など）も `unverified` と同じに扱い、500 にしない。このときは、接続先から決まる `ambiguous` と、`product` による `vcenter_log` を見分けられない。
- ログの行・件数の推移（`log_error`）・`new_log_patterns`・`unusual_log_hosts` は、同じ条件（`LogHostFilter`）を使う。`unusual_log_hosts` は表記ごとに数え、同じ moid に結んだ表記を足し合わせない。
- 照合は表記の `host_key`（小文字にした値）で行う。SQLite の `lower()` は ASCII だけを、PostgreSQL の `lower()` はロケールに従って小文字にするので、対応の表記に出てくる ASCII 以外の文字は、大文字を SQL の `replace()` で置き換えてから比べる。置き換えるのは 1 つの表記につき 32 種の文字まで（`_MAX_FOLDED_LETTERS`）で、超えた分は大文字の綴りを拾わない。語末のシグマ（`ς`）のように前後の文字で小文字が変わる文字は、拾えないか、別の表記を拾うことがある（`ασ` と `ΑΣ` を別の moid に結ぶと、片方で絞ったときに、もう片方の行が出る）。`İ` は、PostgreSQL でだけ同じことが起きうる。
- 使う対応のある行は、`ref.entity_moid` に moid、`entity_name` にインベントリの今の名前（見えなければ、確定したときの名前）、`entity_type` に `HostSystem` を入れる。`title`（「ホストの表記 ログの種類」）と、行をまとめる単位は変えない。ほかの行は、`entity_name` が表記、`entity_type` が `host` のまま。
- 対応はあるが使わない（`ambiguous`・`vcenter_log`・`instance_changed`）行には、`ref.log_link_unused` に真を入れる。ほかの行では `null`。`top_entities` は、この行を同名の moid の対象に合算せず、名前だけの対象として数える。画面の照合（`clueRows.ts`）も同じに扱う。`items.csv` と LLM の材料には入れない。
- 応答の `log_scope` は、ログをどう絞ったかを表す。手掛かり（`/alarm-clues`）の応答にも入る。

  | 値 | 意味 |
  |---|---|
  | `all` | 対象で絞っていない |
  | `linked` | 対応で絞った（名前の一致を併せて使った場合を含む） |
  | `name` | 名前だけで絞った |
  | `none` | 当てるホストが無く、ログを集計していない。moid だけで対応が無いときと、`entity` と同じ表記に使えない対応か別の moid の対応があり、ほかに当てる表記が無いとき |
  | `null` | `sources` に `log` が無いか、この項目より前に保存した結果 |

- 調査資料の Markdown は、`linked` のときだけ条件に「ログの絞り込み」の行を足す。LLM の材料には `log_scope` を入れない。

`highlights.top_entities` の各要素の `entity_moid` は、vCenter と moid で数えた対象に入る。名前だけで数えた対象では `null` になる。手動スナップショットの `view_request` にも `entity_moid` を保存できる。

要求の `sources` に `event` が入ると、ハイライトに障害パターンの判定結果を返す。

- `detected_patterns` は最大 20 件。各検知は `pattern_id`、`title`、`description`、`level`、`vcenter_id`、`vcenter_name`、`entity_moid`、`entity_name`、`entity_type`、`first_utc`、`last_utc`、`event_count`、`event_ids`、`subject`、`device_id` を持つ。レベル、`last_utc` の新しい順、パターン ID、vCenter ID、moid、デバイス ID（不明が先）、`first_utc` の古い順、先頭イベントの ID の順に並ぶ。各 `event_ids` は時刻順の先頭 20 件を返す。保存済みの検知に `subject` や `device_id` が無ければ `null` になる。
- `detected_patterns_total` は上限で切る前の件数。
- `detected_pattern_rows` は、検知を共通の対象でまとめた行の一覧で、最大 20 行（Issue #573）。各行は `kind` が `detection`（`detection` に `detected_patterns` と同じ形の検知を 1 件）か `group`（`group` にまとまり）である。まとまりは、同じ vCenter・同じパターンで、共通の対象を持つ 2 台以上のホスト（moid で数える）の検知を束ねる。PDL のデバイス ID が `naa.` か `eui.` で始まる（大文字と小文字を区別しない）ときは、デバイスでまとめる（クラスタをまたいでもまとまる）。APD（`apd-timeout`・`apd-repeated`）も、検知に使ったイベントの本文から取れたデバイス ID（小文字で比べる）がちょうど 1 つで、`naa.` か `eui.` で始まるときは、同じくデバイスでまとめる（ほかのデバイス〔`naa`・`eui`・`t10`・`mpx`・`vml`〕を名指しする本文〔共有の ID と同じ本文に併記したものを含む〕、ID が 2 つ以上ある本文、ファイルシステムの UUID を名指しする本文〔「Device or filesystem with identifier …」〕が 1 つでもあれば使わない。APD は本文だけを読み、引数は読まない）。本文の ID でデバイスのまとまりに入れなかった APD（相手のホストがいない）は、ID が無い APD と同じくクラスタでまとめる候補に戻す。PDL は、相手がいなくてもクラスタに落とさない。APD の検知の単位はホストのままで、検知の `device_id` は今どおり PDL だけに出す（APD のデバイス ID は、まとまりの `scope.device_id` にだけ出る）。`group_by` が `cluster` のパターン（切断・再接続の失敗・NIC のリンク・vMotion の失敗）と、ストレージのパターン（APD・PDL）でデバイス ID が取れない検知（`mpx.`・`t10.`・`vml.` などホストに閉じたデバイスを含む）は、検知ごとの `first_utc` の時点で、インベントリの関係 `host_cluster` からホストのクラスタを引き、同じクラスタでまとめる。クラスタの関係が無いホスト（スタンドアロン）、インベントリの同期の最初の成功より前の検知は、単独の検知のまま返す。`ha-failover` はまとめない。関係は、同期の状態に 1 回と、vCenter ごとに関係 1 回・観測の時刻 1 回で読み、検知とホストの数では問い合わせが増えない（`services/event_patterns/group_relations.py`）。クラスタでまとまりうる検知が無ければ読まない。まとまりは開始の時刻の順に、前のメンバーの開始からパターンの時間幅以内、かつ最初のメンバーの開始から時間幅の 3 倍以内に始まった検知をつなぐ。まとまりは `group_id`（vCenter・パターン・対象・最初の時刻から作る 16 桁の ID）、`pattern_id`、`title`、`description`、`level`、`vcenter_id`、`vcenter_name`、`scope`（`kind` が `device` なら `device_id`。まとめる鍵は小文字だが、`device_id` は代表のメンバー〔`members` の先頭〕の元の大小文字で返す。`kind` が `cluster` なら、クラスタの `moid` と `name`〔インベントリに無ければ `null`〕）、`host_count`、`first_utc`、`last_utc`、`event_count`（全メンバーの件数の合計）、`members`（今の検知の並びで最大 50 件）、`members_total` を持つ。クラスタでまとめたときは、さらに `relations_observed_at`（前の観測が分かったメンバーの、`first_utc` 以前の最後の観測のうち最も古い時刻。全メンバーの観測が保持期間の境目で消えていれば `null`）、`relations_status`（`ok` か `stale`。メンバーの `first_utc` から直前の観測までの間が同期の間隔の 2 倍を超えたメンバーがいるか、観測の時刻が分からないメンバーがいれば `stale`）、`relations_unobserved_hosts`（観測の時刻が分からないホストの数）を持つ。クラスタでまとめたストレージのまとまりは、`candidate_datastores`（`{total, items}`。全メンバーが `first_utc` の時点でマウントしていたデータストアの数と、3 件以下のときだけ `{moid, name}` の一覧。4 件以上なら `items` は空）も持つ。原因ではなく候補である。どれもデバイスでまとめたときと、PR B1 で保存した結果では `null` である。`naa.`・`eui.` のデバイスがローカルか共有かは、データストアと LUN の対応の表（`inventory_datastore_devices`）の、メンバーの `first_utc` の時点で開いている行で決める（Issue #573 の PR G。記録の始まりは、対応のジョブの最初の成功 `mapping_first_success_at` と、今 − `STORAGE_MAPPING_RETENTION_DAYS` の遅いほうで、PDL の照会の `datastores_recorded_since` と同じ）。要素の候補は、修飾なしのデバイス ID（区画の番号を外し小文字）と `{ホストの moid}/{デバイス ID}` で、後者だけに当たればローカルとしてデバイスのまとめから外し、クラスタでまとめる候補にする。前者だけに当たれば共有で、デバイスのまとまりは `device_datastores`（`{total, items, stale}`。全メンバーの `first_utc` の時点でそのデバイスが載っていたデータストアの数と、名前の小文字の順に 10 件までの `{moid, name}`。名前は対応の行、無ければインベントリの名前、無ければ moid〔どれも今の名前〕。`stale` は、メンバーのどれかの `first_utc` が対応のジョブの最後の成功＋ `STORAGE_MAPPING_INTERVAL_SECONDS` の 2 倍より後〔PDL の照会の `stale` と同じ判定〕。前の結果では無く、`false` として読む）を持つ。対応の表とクラスタの関係は、それぞれセーブポイントの中で読み、例外なら対応の表は接頭辞の規則、関係はクラスタでまとめないとして応答を返す（警告のログには型の名前だけ）。ジョブの状態は全 vCenter で 1 回、対応の表は vCenter ごとに要素 500 件ずつ読む。両方に当たる・どちらにも当たらない・記録の前なら、接頭辞の規則のままで `device_datastores` は `null`。クラスタのまとまりと前の結果でも `null`。`device_datastores` は画面に出し、調査資料の出力（Markdown と ZIP の `result.json`）では外し、通知・チャット・ダイジェストには入れない。LLM には Issue #555 の生成の材料（`services/llm/incident_llm_material.py`）でだけ、名前を匿名化して渡す（2026-12-10 の利用者の決定）。行は検知と同じ規則で、まとまりはレベルと `last_utc`（最後のメンバーの時刻）で並び、同じなら先頭のメンバーの順に従う。そのため、`detected_patterns` の 20 件に入る検知は、どれも 20 行のうちのどこかにある。
- 検知（`detected_patterns` と、`detected_pattern_rows` の `detection`）とまとまり（`group`）は、過去の回数 `history` を持つ（Issue #574 の PR B）。まとまりのメンバーには付けない（`null`）。`history` の無い保存済みの結果も読める（`null`）。`history` は `status`（`recorded`・`not_recorded`）、`reason`（`not_recorded` の理由。一覧の API の 3 つに、今の検知が `recorded_since` より前に始まった `before_recorded_since` を足した 4 つ）、`count`、`last_first_utc`、`last_last_utc`、`recorded_since`、`window_days` を持つ。数えるのは、検知の記録（`event_pattern_detection_records`）のうち、同じ鍵（vCenter・パターン・単位の種類・対象・デバイス。記録のジョブと同じ `services/event_patterns/history.py` の `entity_key`・`group_key`）で、`recorded_since` 以後に終わり、`last_utc` が今の検知の `first_utc` − 幅（occurrence は `collapse_seconds`、ほかは `within_minutes`）より前の行の数と、そのうち最も新しい行の始まりと終わり。今の 1 回分（同じ回の前半を含む）は数えない。`recorded_since` より前に終わった行は、表に残っていても数えない（間に読めなかった範囲がありうるため）。まとまりの回数は、同じ共通の対象で 2 台以上のまとまりとして記録された回数で、1 台だけで起きた回は入らない（ホストの回数には入る）。APD は回によってデバイスとクラスタのまとまりを行き来しうるので、まとまりの回数は今の鍵の側だけを数える。`recorded_since` はアプリの時計、検知の `first_utc` は vCenter の時計なので、ずれると境界の近くの `before_recorded_since` の判定もずれる。記録のジョブを止めている、vCenter の記録がまだ無い、そのパターンを今の条件でまだ記録していない、ジョブが動いていない（一覧の API と同じ基準）、今の検知が `recorded_since` より前に始まったときは `status` が `not_recorded` で `count` は `null`（0 回と読まない）。`recorded_since` と `window_days` は一覧の API と同じ。返す検知とまとまりの鍵をまとめて、記録の表を 1 本の問い合わせで読む。保存したスナップショットの結果には保存した時点の値が残り、ZIP の `result.json` にも入る。Markdown の出力と通知の本文には書かない。
- `detected_pattern_rows_total` は上限で切る前の行の数。まとまりは 1 行と数える。
- 2 つの項目は、`sources` に `event` が無いときと、まとめる処理が入る前に保存した結果では `null` になる。画面は `null` のとき `detected_patterns` から 1 件ずつのカードを作る。`detected_patterns` とその件数は変えていない。調査資料の出力（`services/incident_timeline_export.py`）は、`detected_pattern_rows` があれば、まとまりを 1 行にし、その下に相異なるホストを 20 台まで（ホストごとに最初のメンバー）並べ、総数は `detected_pattern_rows_total` で書く。`null` なら `detected_patterns` を 1 件ずつ書く。画面のインシデントへの追加・根拠の候補・行の強調・時刻の順の一覧も、行の一覧を使う（Issue #573 の PR D）。
- `omitted_patterns` は対象の子表との結合が 10,000 行を超え、判定を省いたパターンの ID。

保存済みの結果にこれらの項目が無ければ、件数は 0、一覧は空配列になる（`detected_pattern_rows` とその件数だけは `null`）。

判定は各パターンの時間幅だけ期間の起点より前からイベントを読み、期間内のイベントを含む検知を返す。`absence` だけは、起点が期間の終わりより前で、期限（起点に時間幅を足した時刻）が期間の始まり以後なら返し、期間の後も時間幅だけ（今の時刻まで）読む。起点の 1 つ前のイベントが期間の前にあれば、1 件だけ追って、続きの起点を新しい検知にしない。収集の範囲（`event_collection_spans`）は、イベントより先に読む（`services/event_patterns/query.py`）。対象の絞り込みは子表の `entity_moid` を使い、名前だけが指定された場合は判定後に `entity_name` に部分一致を当てる。`min_score` に関わらず判定する。

`highlights.config_changes` の各カードは、グループに含まれる対象の構成差分を `diffs` に、上限適用前の件数を `diffs_total` に返す。イベントと観測の時計のずれを見込み、`changed_after < last_utc + 2 分` かつ `observed_at > first_utc - 2 分` の差分を最大 10 件返す。10 件目が装置の入れ替わりの削除行なら、対の追加行も返す。

カードに vCenter または対象の moid が無い場合、その vCenter で構成収集が成功していない場合、カードの `last_utc` が `recorded_since` より前の場合、または差分の項目を持たない保存済み結果では `diffs` は `null`、`diffs_total` は 0 になる。判定した結果が 0 件なら `diffs` は空配列になる。構成収集を無効にしても保存済みの差分は添付される。

#### アラームを基準にした手掛かり

`POST /api/incident-timeline/alarm-clues`（viewer 以上）は、アラーム区間 1 件の対象と発生の前後に絞った手掛かりを返す。タイムラインで対象アラームを選んだときに、期間全体の「自動で見つけた手掛かり」の代わりに出す。

- 要求は `alarm_interval_id`（必須）と、本体の読み込みから引き継ぐ `min_score`・`sources`・`metric_threshold_cpu_pct`・`metric_threshold_memory_pct`。ほかの項目は 422 になる。
- 窓と対象はサーバーがアラーム区間から決める。対象はその区間の `vcenter_id` と `entity_moid` で、`/view` と同じく区間の対象名（`entity_name`）も組で使う。moid の無いイベントは対象名で拾う。ログは `/view` と同じ条件（ホストの対応と、対応の無い表記の対象名との完全一致）で絞り、`log_scope` を返す。
- 窓は `[発生の 1 時間前, min(発生の 30 分後, いま))` で、秒に切り捨てる。発生がいまより 1 時間以上先（時計のずれ）のときは、発生の 30 分後までにする。
- 応答（`IncidentTimelineAlarmClues`）は、対象と窓（`anchor_utc` は発生時刻）、`first_signal`、`new_event_types`、構成変更（`config_changes`・`config_changes_total`・`config_change_counts`・`config_changes_truncated`）、`omitted_sources` を持つ。構成変更は窓の始まりから発生まで（発生を含む）で、`sources` に `event` が無いときは `config_changes` が `null` になる。新しい種別は、窓の直前の同じ長さの期間と比べる。
- 平常との比較、障害パターン、初出のログパターン、影響の大きい対象、件数の推移は計算しない。件数の推移のためのイベントとログの時間帯ごとの GROUP BY（条件に合う全行を読む）も走らせない。
- 同時実行の枠は、本体の集計（`/view`・資料の出力）と別の利用者キー（`<利用者キー>:alarm-clues`）で数え、利用者ごとに 1 本までにする。全体の上限（`CONTEXT_AGGREGATION_CONCURRENCY`）は共有する。空きが無ければ 503（`Retry-After` 付き）、行数が `CONTEXT_AGGREGATION_MAX_ROWS` を超えたら 422、区間が無ければ 404 を返す。全体の上限を共有するので、手掛かりの要求が全体の枠を使い切ると、ほかの利用者の `/view` は 503 になりうる。422 の文言は、窓も対象も利用者が変えられないので、期間や vCenter の指定を案内しない。
- 配下の対象（Issue #573 の PR E。計画書 `docs/plans/2026-12-09-detection-grouping.md` の 5 章）: アラームの対象の種類が `ClusterComputeResource`・`ComputeResource` ならホストと VM（`entity_type` が `HostSystem`・`VirtualMachine`、または NULL で moid が `host-`・`vm-` で始まるもの）、`Datacenter` ならホストだけ（`entity_type` が `HostSystem`、または NULL で moid が `host-` で始まるもの）のイベントを、子の表 `event_entities` の所属の行（役割 `computeResource`・`datacenter`）で拾う。ほかの種類と、`sources` に `event` が無いときは含めない。ログは配下を含めない。
  - 応答の `member_scope`（`cluster`・`datacenter`）・`member_entity_types`（`hosts_and_vms`・`hosts`）・`member_first_signal`（`entity_match` が `member`）・`member_events_truncated`・`member_events_total`・`member_omitted_reason`（`too_many_events`）・`member_config_changes_truncated` と、新しい種別の `member_count`。`first_signal` はアラームの対象のイベントだけで決める。新しい種別は対象と配下を合わせて判定し、比べる先にも配下を含める。構成変更のカードにも配下の構成変更を入れる。配下の構成変更の補いを `CONFIG_CHANGE_MAX_ROWS` で切ったときは、切った時刻を配下の項目にだけ当て、`member_config_changes_truncated` を立てる（`config_changes_truncated` はアラームの対象の分のまま）。
  - 主な対象がアラームの対象そのもののイベントは、所属の行があっても配下に数えない（`primary` として 1 件）。アラームの対象として拾った id（`primary`・`related`）も配下に重ねない。
  - 問い合わせは、外側を `ix_events_vcenter_id_occurred_at` の窓（SQLite は `INDEXED BY`）で読み、子の表を相関のスカラー副問い合わせ（`(SELECT 1 ... LIMIT 1) IS NOT NULL`。`uq_event_entities_event_id_role_position` の `event_id, role`）で、窓の中のイベントごとに引く。`EXISTS` にしないのは、PostgreSQL が準結合に引き上げ、計画によっては Hash Semi Join で子の表のそのクラスタの所属の行を保持期間の全体ぶん読むため。スカラー副問い合わせは結合に引き上げられないので、計画は統計に依らず SubPlan になる（CI の PostgreSQL のテストが `EXPLAIN (FORMAT JSON)` で形を確かめ、計画をログに出す）。列だけの条件を先に、副問い合わせを最後に置く（呼び出し側のスコア・種別の条件も副問い合わせより前。SQLite は書いた順に評価する）。アラームの対象の問い合わせと `OR` でつながない。窓と直前の同じ長さの期間の vCenter のイベントを、それぞれ上限 + 1 件まで（`LIMIT` の副問い合わせで）先に数え、どちらかが `ALARM_CLUES_MEMBER_SCAN_LIMIT`（50,000）を超えたら配下を含めず、`member_omitted_reason: too_many_events` と `member_events_truncated: true` を返す。
  - 配下の一覧は `ALARM_CLUES_MEMBER_EVENT_LIMIT`（既定 2,000）件で、`notable_score` の高い順・時刻の早い順に切る。切ったときは条件に合う総数をもう 1 本の問い合わせで数えて `member_events_total` に入れる。422 の判定（`CONTEXT_AGGREGATION_MAX_ROWS`）はアラームの対象のイベントだけで行う。
  - 窓を読む問い合わせは、事前の数え・一覧・直前の期間の種別・構成変更の補いの 4 本で、一覧を上限で切ったときだけ総数の 1 本が加わる。
  - SQLite の計測（4 クラスタ・200 ホストに均等。所属の行と主な対象の行をイベントごとに持ち、直前の同じ長さの期間にも窓と同じ数のイベントを置く。5 回の最良）: 全体 10 万件・30 万件で窓の中 1,000 件なら、どの問い合わせも 3 ミリ秒以下。窓の中 10,000 件なら、一覧 22〜24 ミリ秒、総数 15〜16 ミリ秒、直前の期間 26〜27 ミリ秒、構成変更 9 ミリ秒、事前の数え（窓と直前の期間の 2 つ）4〜5 ミリ秒。全体 30 万件・窓の中 5 万件（打ち切りの直前）でも、一覧 88 ミリ秒、総数 72 ミリ秒、直前の期間 121 ミリ秒、構成変更 42 ミリ秒、事前の数え 15 ミリ秒。SQLite の計画は `EXISTS` のときと同じ（外側は窓の索引、子の表は `CORRELATED SCALAR SUBQUERY` で自動索引の `event_id=? AND role=?`）。同じ DB・同じプロセスで `EXISTS` の形（種類の絞り込み無し）と交互に測ると、4 本とも 1〜8% 遅い（種類の絞り込みの分）。PostgreSQL の時間は未計測。

#### 調査資料の出力

どちらの API も viewer 以上で使える。

- `GET /api/incident-timeline/snapshots/manual/{id}/export` は保存した結果を出力する。スナップショットが無ければ 404、結果が無いか現在のスキーマで読めなければ 409（`X-VEA-Error-Code: snapshot_result_missing`）を返す。自動の行（発火で作った行）も結果があれば出力し、アラートの根拠と発火時の材料を入れる（6.3 の「出力（PR E2）」）。
- `POST /api/incident-timeline/export` は `/view` と同じ本文を受け付け、同じ条件で集計し直す。集計の 400・422・503 はそのまま返す。詳細は 2,000 文字で切って印を付ける。ZIP に入れる結果の JSON が 8 MiB を超えると 413 を返す。
- 手動の保存（`POST /api/incident-timeline/snapshots/manual` の `view_request`）と今の表示の出力では、サーバーが結果に `impact`（moid で絞ったときの影響範囲。LUN のグループは入れない。時点は起点、最初の兆候、期間の始まりの順）・`top_vms`（対象がホストのとき、指標ごとに上位 5 台とホストの最大値）・`alarm_intervals`（期間に重なるアラームの区間。vCenter と moid で絞ったときはその対象だけ。重大を先・発生の新しい順に 200 件まで、`total`・`truncated` と、読んだ範囲の vCenter ごとのアラームの観測の状態 `observations` 付き）を足す（Issue #578）。4 つの欄は値が無いとき直列化で外す（`/view` の応答と集めていない結果は、この機能の前と同じ形・同じバイト数）。集める指定は `view_request_payload` に残さない。8 MiB の判定は、まず足す前の結果で行い（超えれば今と同じ 413）、収まれば影響範囲 → 原因 VM → アラームの区間の順に、上限に収まる節だけを足す。足せなかった節は `omitted_sections` に名前を入れる（名前の分のバイトも含めて測る）。`omitted_sections` は、空の配列なら 3 つとも入れた結果、名前があればその節を大きさの上限で外した結果である。欄が無い結果は、3 つを集めていない結果（`/view` と、この機能の前の保存）か、外した節の名前さえ上限に収まらなかった保存（数十バイトの帯。足す前の結果をそのまま保存する）で、保存した結果ではこの 2 つを区別できない。3 つは LLM の材料・チャット・ダイジェスト・通知には渡さない。
- クエリの `format` は `md` または `zip`。任意の `time_zone` は IANA タイムゾーン名で、既定は UTC、上限は 128 文字。不正な指定には 422 を返す。応答には `Content-Disposition: attachment` と `Cache-Control: no-store` が付く。
- 報告書の節は、条件・（保存した結果では）メモ・概要・ハイライト・影響範囲・原因の候補の VM・期間のアラーム・注目すべき出来事の順。足した 3 つの節の表は 20 行までで、超えたら「全 N 件のうち 20 件。全件は result.json」と書く。節が無い理由も書く。`omitted_sections` の欄が無い保存した結果は「この機能の前の保存、または大きさの上限のため入れていません」、今の表示の出力は「大きさの上限のため入れていません」（今の表示は必ず集めるので）。ほかに「対象を vCenter と moid で絞っていない」「登録されていない vCenter」「対象がホストではない」（影響範囲の対象の種類がホスト以外と分かるときだけ）「対象の種類が分からない」（在庫に無い moid・影響範囲を外した結果・保存した条件を読めない結果）を書き分ける。区間が 0 件のときは「記録された区間はありません（アラームの観測（保存の時点）: …）」と書き、観測が `ready` でない vCenter があれば「アラームが無かったとは言えません」と添える。対象名だけで絞ったときは、節の先頭に画面と同じ「アラームは対象では絞っていません」を書く。0 件や空のグループを「なし」とだけ書かない。
- Markdown は注目すべき出来事を最大 100 件載せる。ZIP には `report.md`、表示範囲の `items.csv`、件数の推移の `overview.csv`、`result.json`、`conditions.json` が入る。CSV は UTF-8 の BOM 付きで、時刻ごとに UTC からのずれを別の列に持つ。

保存した結果を読み出すとき、DB から受け取った `result_payload` の JSON の解析はイベントループ上で行う。解析後のスキーマ検証と資料の生成は別スレッドで行う。

報告書は GFM（GitHub・GitLab）と CommonMark 向け。Jira のウィキ記法や Redmine の Textile に貼るときはコードブロックに入れるか、ファイルを添付する。貼り付け先の文字数上限を超える場合も添付する。資料には vCenter・ホスト・VM の名前や moid、イベントとログの内容などが含まれるため、外部に渡す前に中身を確認する。出力したファイルはアプリの保持期間を過ぎても残る。

### 2.7 インベントリ

各 API は viewer 以上で参照できる。

- `GET /api/inventory/impact` は `vcenter_id` と `entity_moid` が必須。任意の `at` は UTC にそろえる。現在時刻と `last_success_at` の遅い方を上限とし、省略時はその上限を使う。指定値が上限を超える場合も、その時刻に丸める。関係は `valid_from <= at < valid_to` の区間で有効で、`valid_to` が空なら開いたままとみなす。
- 応答の `target` は `moid`、`entity_type`、`name` を持つ。対象の種別は収集した値を優先し、収集した値が無ければ同じ vCenter と moid の最新のイベント対象の種別を使う。名前は現在の収集値を使い、空なら moid を返す。
- 未登録の vCenter は 404。ほかの結果は `status` に、優先順に `unsupported_type`、`not_recorded`、`unknown_target`、`absent_at_time`、`stale`、`ok` を返す。`recorded_since` は最初の成功と保持期限の遅い方で、成功が無いときは `null`。`observed_before` は `at` 以前、`observed_after` は `at` より後の最も近い観測を示す。前の観測が無いか、前の観測から設定間隔の 2 倍を超える場合は `stale` になる。
- `groups` の `relation` は起点から見た相手を示す。ホストは `cluster`、`vms`、`datastores`、`networks`、VM は `hosts`、`cluster`、`datastores`、`networks` を返す。クラスタとデータストア、ネットワークは `hosts`、`vms` を返す。VM のクラスタとクラスタの VM は同じ `at` のホスト関係を経由する。各グループの `items` はASCII の英字を小文字にした表示名、表示名、moid の順で最大 200 件、`total` は上限を適用する前の件数。`removed` は現在の観測で見えないことを示す。`stale` と `absent_at_time` でも一覧を返す。
- `from` と `to` を両方指定すると `changes` を返す。片方だけを指定した場合と、`from` が `to` より後の場合は 422 を返す。対象と直接結ばれた関係のうち、`max(from, recorded_since) < 時刻 <= to` の変化を時刻順に最大 200 件返す。ちょうど `from` の時刻の変化は期間外とし、ちょうど `to` の時刻の変化は期間内とする。`items` の各要素は `kind`、相手の `other`、観測時刻の `at`、`action`（`opened` または `closed`）を持つ。`total` は上限を適用する前の件数。記録を始めた時点の構成は期間の起点として扱う。
- 起点がデータストア・ホスト・VM で、`status` が `ok`・`stale`・`absent_at_time` のときは、記録したデータストアと LUN の対応から、`at` の時点で載っている LUN を `luns` で返す（Issue #562 の PR G、[計画書](../plans/2026-12-08-storage-paths.md) の 2.7）。ほかのときと、対応のジョブが無効（`storage_mapping_enabled` が偽）で一度も成功していないときは、欄ごと返さない。`groups` には入れない（古い画面の型は `relation` の値を固定しているため）。
  - `luns` は `status`（`ok`・`stale`・`not_recorded`）、`recorded_since`、`last_success_at`（対応のジョブの最後の成功）、`items`、`total` を持つ。`recorded_since` は、影響範囲の `recorded_since` と、対応の記録の始まり（対応のジョブの最初の成功と対応の保持期間の始まりの遅いほう。PDL の照会の `datastores_recorded_since` と同じ）の遅いほう。それより前の時点、またはジョブが有効で一度も成功していないときは `not_recorded` で、`items` は空。`at` が `last_success_at` ＋ `STORAGE_MAPPING_INTERVAL_SECONDS` の 2 倍より後なら `stale`（`items` は返す）。
  - `items` の各要素は `element`（保存した要素）、`device_id`、`host_moid`、`host_name`。ホストで区別するデバイス（ホストで修飾した要素。`naa.`・`eui.` でローカルでないもの以外のすべてで、ローカルのデバイスとは限らない）だけ `host_moid` と `host_name` が入り、名前が記録に無ければ `host_name` は moid。データストアが起点ならどのホストで修飾した要素も、ホストが起点なら修飾なしの要素とそのホストで修飾した要素だけ、VM が起点なら修飾なしの要素と `at` の時点で VM が動いていたホストで修飾した要素だけを含める。共有のデータストアが `t10.` などの LUN に載っていると、データストアが起点の一覧には、マウントしているホストの数だけ同じ LUN が並ぶ（`total` もその数）。要素の文字列の順で最大 200 件、`total` は上限を適用する前の件数（同じ要素は一度だけ数える）。
  - 起点がデータストアで `changes` を返すときは、対応の行の開始と終了を `kind` = `datastore_lun` として同じ一覧に入れる。`other` は `moid` が要素、`entity_type` が `StorageDevice`、`name` がデバイス ID（ホストで修飾した要素なら「デバイス ID（ホストの名前）」）。期間は `max(from, luns.recorded_since) < 時刻 <= to`。関係の変化と合わせて時刻順に並べ（同じ時刻は関係を先に）、最大 200 件、`total` は合わせた件数。
  - LUN のグループと LUN の変化は、LLM と調査資料の出力に渡さない。
- `GET /api/entities/summary`（Issue #553 の対象の詳細画面の見出し）は `vcenter_id` と `entity_moid`（1〜256 文字）が必須。対象の解決（種別の補い・`status` の判定・`recorded_since`）は、`at` を省いた `GET /api/inventory/impact` と同じ関数で行う。応答は `target`（`moid`・`entity_type`・`name`・`removed_at`）、`vcenter`（`id`・`name`）、`status`（影響範囲と同じ 6 種類）、`last_success_at`、`recorded_since`、`last_seen_name` で、関係の区分と件数は返さない。`last_seen_name` は、インベントリの行が無い対象のときだけ、同じ vCenter と moid のイベントのうち種類のある最新の行の名前を返す（種別の補いと同じ 1 回の問い合わせで、子の表 `event_entities` と `events` の主な対象の列を合わせて新しい順に引く。子の表は所属の役割 `computeResource`・`datacenter` の行を除く。ほぼ全イベントに付くので、クラスタの moid で含めると全件を読むことになるため。クラスタ自身のイベントは主な対象の列で引ける）。インベントリの行があれば `null`。未登録の vCenter は 404。
- `GET /api/entities/alerts`（Issue #553 の対象の詳細画面の「発火中のアラート」、viewer 以上）は `vcenter_id` と `entity_moid`（1〜256 文字）が必須。発火中（`state = 'firing'`）で有効なルールのアラートのうち、対象の鍵に完全一致する行を `fired_at` の新しい順（同じ時刻は `AlertState` の ID 順）に返す。鍵は `services/alerting/entity_alert_keys.py` の `entity_alert_keys` で作り、指標のしきい値は `{vcenter_id}:{moid}`、障害パターンは組み込みのパターンごとの `{vcenter_id}:{moid}:{pattern_id}` と、その moid をクラスタとするまとまりの鍵 `{vcenter_id}:@cluster/{moid}:{pattern_id}`（Issue #573。`@` で始まる moid では障害パターンの鍵を作らない）で、ルールの種類と組にして比べる（moid `x` で `x:y` の鍵を拾わない。種別ごとの `event_score` と旧形式の鍵は返さない。対象を列に持つ行は、列の完全一致で引く）。タイムラインの対象のアラートも同じ関数を使う。応答は `enabled_rule_count`（対象の鍵を持ちうるルール〔`metric_threshold`・`event_pattern`・`key_by` が `entity` の `event_score`〕の有効なものの数。種別ごとの `event_score` は数えない。0 なら確かめていないと分かる）と `items`（`rule_id`・`rule_name`・`rule_type`・`alert_level`・`context_key`・`fired_at`）。対象がインベントリに無くても鍵で引く。未登録の vCenter は 404。
- `GET /api/entities/incidents`（Issue #553 の対象の詳細画面の「紐付いている過去のインシデント」、viewer 以上。`GET /api/incidents` と同じ権限）は `vcenter_id` と `entity_moid`（1〜256 文字、`api/query_validation.py`）が必須で、`limit`（1〜200、既定 50）と `offset`（0 以上）を受け取る。インシデントに紐付けたイベントの写し（`incident_events`）か通知の写し（`incident_alerts`）に、`(vcenter_id, entity_moid)` が完全一致する行を持つインシデントを、状態を問わず（open・monitoring・resolved）返す。並びは `GET /api/incidents` と同じ `updated_at` の新しい順、同じなら ID の順で、条件は件数と一覧の両方に当てる（同じ `services/incidents.py` の `list_incidents` に `entity` を渡す）。応答は `items` と `total`。`items` の各項目は `GET /api/incidents` の項目と同じ鍵に、この対象に一致した写しの数 `entity_event_count`・`entity_alert_count` を足したもの（インシデントの詳細で viewer が既に読める写しの対象から数えられる値）。`GET /api/incidents` の応答の形と既定の状態は変えない。`incident_alerts.vcenter_id` は NULL を許すが、条件は等号なので NULL の行は一致しない。未登録の vCenter は 404。索引 `ix_incident_events_entity`・`ix_incident_alerts_entity`（どちらも `(vcenter_id, entity_moid)`）を移行 `g553a1b2c3d4` で足した（既にあれば作らない）。
- `GET /api/inventory/config-diffs` は `vcenter_id` と `entity_moid` が必須。任意の `from` と `to` は UTC にそろえ、両方を省略すると、現在時刻から構成差分の保持期間を引いた時刻から、現在時刻と `last_success_at`（分散スイッチと分散ポートグループでは、分散スイッチの記録の最後の成功）の遅い方までを使う。片方だけの指定や `from > to` は 422、未登録の vCenter は 404 を返す。
  - `source` は、`status` と 4 つの時刻（`first_success_at`・`recorded_since`・`last_success_at`・`last_failure_at`）がどの記録のものかを表す。分散スイッチと分散ポートグループは `dvs`（`config_dvs_*`。Issue #567）、ほかの対象と種類の分からない対象は `config`（`config_*`）。
  - `status` は `disabled`・`not_recorded`（一度も読めていない）・`ok` のいずれかで、無効でも保存済みの差分は返す。`last_failure_at` が `last_success_at` より新しければ、読めておらず前回の値のままである。`disabled_by` は無効にしている設定の名前（`INVENTORY_CONFIG_DVS_ENABLED` など）で、vCenter の接続なら `vcenter`。接続を見るのは `dvs` だけで、ほかの対象の判定は接続によらない。
  - 対象の種類と名前は、関係の記録、今の構成の値、最新の差分の順に引く。見えなくなった対象の、関係の記録の行も使う。どれにも無ければ `entity_type` は `null`。
  - 分散ポートグループの値のうち、分散スイッチの既定に従っている項目は「DVS の既定に従う」という文で返す（DB の値は `inherited`）。
- 差分は `changed_after < to` かつ `observed_at > from` を満たすものを、観測時刻と ID の降順で最大 200 件返す。切れ目に装置の入れ替わりがある場合は対の行も返す。`total` は上限を適用する前の件数。
- 応答の `first_success_at` は、`source` の記録で構成を最初に観測できた時刻（記録をやり直したときはその時刻）。`recorded_since` はその時刻と保持期限の遅い方。`last_success_at` は直近の構成観測の成功時刻。各項目には対象の `vcenter_id`、`entity_moid`、観測時の `entity_name`、種類と項目の表示名、観測区間、変更前後の JSON 値が入る。以前に保存したカードの差分では、対象の識別子と名前は `null` になる。カードは差分を添えた時点の `diffs_first_success_at` と、添えた差分に複数の対象が含まれるかを示す `diffs_multiple_targets` も持つ。`old_value` と `new_value` の JSON の `null` は、要素の追加・削除の行（`attribute` が `null`）ではその側に要素が無いことを、項目の差分の行ではその側の値が未設定であることを表す。値の切り詰めがある行では、`truncated` が真になり前後の値が文字列で返る。装置の交換は観測した項目から見分けられない場合がある。
- `GET /api/inventory/storage/device-lookup`（PDL の照会。Issue #562 の PR D、[計画書](../plans/2026-12-08-storage-paths.md) の 2.4）は `vcenter_id`、`device_id`、`at` が必須で、`host_moid`（1〜256 文字）は任意。viewer 以上で、未登録の vCenter は 404。`device_id` は検知と同じ形（`device_ids.py` の `DEVICE_ID_PATTERN`。英数字で始まり、英数字・`.`・`_`・`:`・`-` の 128 文字まで）でなければ 422 にする。`/` を含む値を受けると別のホストの修飾つきの要素に当たるためで、`host_moid` も `/` を含めば 422。サービスの関数 `lookup_storage_device` も同じ検証をし、合わなければ ValueError を投げる。`device_id` は検知のデバイス ID のまま渡し、サーバーが保存と同じ規則（`disk_device` で末尾の区画の番号 `:数字` を外し、小文字にする）でならす（応答の `device_id`）。対応の表 `inventory_datastore_devices` から、修飾なしのデバイス ID と、`host_moid` があれば `{host_moid}/{デバイス ID}` を引き、`valid_from <= at` かつ `valid_to` が空か `at` より後の行を、デバイスが載っているデータストアとして `datastores` に返す（`moid`、`name`〔対応の表の名前、無ければインベントリの名前〕、`scope`〔修飾なしに当たれば `shared`、修飾つきなら `local`〕、`valid_from`、`valid_to`）。両方に当たったら両方を返し、警告を残す（vCenter の ID と件数だけ）。`datastore_status` は `ok`、`stale`、`not_recorded`（`at` が `datastores_recorded_since` より前。対応のジョブが一度も成功していないときも）、`unknown_device`（その時点で対応が無い）、`host_required`（`host_moid` が無く、そのデバイスがその時点でホストで修飾した要素〔`*/{デバイス ID}`。512 文字を超えてハッシュにした要素は当たらない〕としてだけ記録されている）。`stale` は、`at` が対応のジョブの最後の成功 `datastores_last_success_at`（`mapping_last_success_at`）＋ `STORAGE_MAPPING_INTERVAL_SECONDS` の 2 倍より後（最後の成功が無いときも）で、ジョブが止まっているか失敗し続けているため確かでない状態である。`ok` と `unknown_device` のどちらになるはずだった場合も `stale` にし、その時点の開いた行があれば `datastores` に返す（影響範囲の `stale` と同じ考え方）。`datastores_recorded_since` は `mapping_first_success_at` と、今 − `STORAGE_MAPPING_RETENTION_DAYS` の遅いほう（閉じた対応は保持期間で消えるため）。`vms` は、その時点で上のデータストアを使う VM（関係 `vm_datastore`）で、`host_moid` を渡したら同じ時点の `vm_host` でそのホストの VM に絞る。`vms` は `datastore_status` が `ok` か `stale` のときだけ意味を持つ（ほかの状態ではデータストアが無いので常に空）。影響範囲の一覧と同じ並べ方（照合順序を固定し、小文字の名前・名前・moid）で最大 200 件（`items` の `moid`・`name`、`total` は切る前の数）。`vm_status` は `ok`、`stale`、`not_recorded` で、`at` が `vms_recorded_since`（影響範囲の `recorded_since` と同じ。関係の同期の最初の成功とイベントの保持期間の始まりの遅いほう）より前なら `not_recorded` で、`vms` は空。データストアが分かってもイベントの保持期間（既定 7 日）より前の VM は分からないので、「VM なし」と読み違えないために分ける。`stale` は影響範囲と同じ基準で、`at` 以前の最後の関係の観測から `INVENTORY_SYNC_INTERVAL_SECONDS` の 2 倍を超えている（関係の同期が止まっていた）ときで、`vms` はその時点の記録のまま返す。応答に、どのホストがデバイスを見ているかは含めない（PR E2 の後）。結果（データストアの名前を含む）は LLM と調査資料の出力に渡さない。時刻のずれ: `at`（検知の時刻）は vCenter のイベントの時計で、`valid_from`・`valid_to` はアプリが読み始めた時刻である。対応の変化は最大で `STORAGE_MAPPING_INTERVAL_SECONDS`（既定 3600 秒）遅れて記録される。遅れは両側に出る: データストアの構成を変えた直後の時刻では前の対応が返ることがあり、検知の直前に作った・エクステントを足したデバイスは `unknown_device` になることがある。
- `GET /api/inventory/top-vms` は `vcenter_id`、`host_moid`、`from`、`to` が必須。時刻を UTC にそろえ、半開区間 `[from, to)` を集計する。`from > to` は 422、`from = to` は空の期間として扱う。`limit` は指標ごとに 1〜20 件で、既定は 5。期間の長さに上限はなく、取得できる範囲は関係とメトリクスの保持期間で実質的に決まる。
- 未登録の vCenter は 404。応答の `host_moid` は指定した値で、同じ vCenter の `inventory_objects` に `HostSystem` として登録されているときに `is_host` が真になる。対象の行が無いか種別が異なる場合は `is_host: false` と空の `host_peaks`、`metrics` を返す。
- `metrics` は `metric_key` 順で、組み込みコレクタが定義する VM の 5 指標を対象にする。VM が指定ホストに所属していた区間内の、値が 0 より大きい点だけを使い（0 の点は順位にも `points` にも入れず、0 の点しか無い指標は返さない）、各指標の `vms` に `vm_moid`、`name`、`peak_value`、`peak_at_utc`、`points` を返す。VM は最大値の降順、同点は moid 順で並べる。同じ最大値が複数あれば UTC で最初の時刻を返す。名前はインベントリの名前を優先する。空なら集計対象の全指標から、その VM の空でない `entity_name` のバイト順で最後の名前を選び、それも無ければ moid を返す。
- `host_peaks` は `host.cpu.usage_pct`、`host.mem.state`、`host.cpu.ready_pct`、`host.disk.max_latency_ms` のうち、期間内に行があるキーごとに `metric_key`、`peak_value`、`peak_at_utc` を返す。同じ最大値が複数あれば UTC で最初の時刻を返す。
- `GET /api/inventory/status` は収集の設定 `enabled`、`config_enabled`、`interval_seconds`、`timeout_seconds` と、`vcenters` を返す。`enabled` はスケジューラと収集の設定が両方有効なときに真になる。各行には `vcenter_id`、`vcenter_name`、`is_enabled`、収集の日時、直近成功時の件数、`last_error` と `last_warning` が入る。状態の行が無い vCenter も表示され、収集状態の各項目は `null` になる。`config_enabled` はスケジューラ、インベントリ収集、構成収集がすべて有効なときに真になり、各 vCenter の `config_*` 項目に構成の収集状態を返す。`state_enabled` はスケジューラ、インベントリ収集、状態の読み取り（`INVENTORY_STATE_ENABLED`）がすべて有効なときに真になり、各 vCenter の `state_*` 項目（`state_first_success_at`・`state_last_started_at`・`state_last_success_at`・`state_last_failure_at`・`state_last_error`・`state_last_warning`・`state_last_warning_at`・`state_object_count`）に VM とホストの状態の収集状態を返す。`state_object_count` は VM とホストの台数で、データストアは数えない。`pnic_enabled` は `state_enabled` の条件に加えて `INVENTORY_STATE_PNIC_ENABLED`（既定 `false`）が有効なときに真になり、各 vCenter の `state_pnic_*` 項目（`state_*` と同じ 8 つ）に物理 NIC のリンクの収集状態を返す（Issue #567）。`state_pnic_object_count` は、その回に値を書いた物理 NIC の数（前回の値のままのホストの分は数えない）。`dvs_enabled` は `config_enabled` の条件に加えて `INVENTORY_CONFIG_DVS_ENABLED`（既定 `false`）が有効なときに真になり、各 vCenter の `config_dvs_*` 項目（`state_*` と同じ 8 つと `config_dvs_has_targets`）に分散スイッチの構成の収集状態を返す（Issue #567）。`config_dvs_has_targets` が `false` なら、分散ポートグループが見えず記録も無いので読んでおらず、失敗の 2 つの項目は `null` になる（関係を一度も読めていなければ `null`）。`mount_enabled` はスケジューラ、インベントリ収集、マウントの状態の記録（`STORAGE_MOUNT_ENABLED`）がすべて有効なときに真になり、`mount_interval_seconds` はその間隔。各 vCenter の `mount_*` 項目（`mount_first_success_at`・`mount_last_started_at`・`mount_last_success_at`・`mount_last_failure_at`・`mount_last_error`・`mount_last_warning`・`mount_last_warning_at`・`mount_object_count`）に、ホストごとのマウントの状態のジョブ（Issue #562 の PR E1）の収集状態を返す（表 `inventory_storage_sync_states`）。`mount_object_count` は、その回に値を書いたマウントの数（ホストとデータストアの組。切断中などでキーごとに持ち越したホストのマウントは数えない。データストアが 0 件の応答を持ち越した回は前回の数のまま）。`mapping_enabled` はスケジューラ、インベントリ収集、対応の記録（`STORAGE_MAPPING_ENABLED`）がすべて有効なときに真になり、`mapping_interval_seconds` はその間隔。各 vCenter の `mapping_*` 項目（`mapping_first_success_at`・`mapping_last_started_at`・`mapping_last_success_at`・`mapping_last_failure_at`・`mapping_last_error`・`mapping_last_warning`・`mapping_last_warning_at`・`mapping_object_count`）に、データストアと LUN の対応・NFS の接続先のジョブ（Issue #562 の PR C）の収集状態を返す（同じ表 `inventory_storage_sync_states`）。`mapping_object_count` は開いている対応の行の数（0 件の応答を持ち越した回は前回の数のまま）。`paths_enabled` はスケジューラ、インベントリ収集、LUN とパスの記録（`STORAGE_PATHS_ENABLED`。既定で無効）がすべて有効なときに真になり、`paths_interval_seconds` はジョブの間隔、`paths_full_interval_seconds` はホストごとの full の間隔。各 vCenter の `paths_*` 項目（`paths_first_success_at`・`paths_last_started_at`・`paths_last_success_at`・`paths_last_failure_at`・`paths_last_error`・`paths_last_warning`・`paths_last_warning_at`・`paths_object_count`）に、LUN とパスのジョブ（Issue #562 の PR E2a）の収集状態を返す（同じ表 `inventory_storage_sync_states`）。`paths_object_count` は保存している `storage.path` の行の数。`storage.path`・`storage.lun` の値は `entity-states`・`entity-state-changes` では返さない（`key` に渡すと 422）。画面はホストごとの `GET /api/inventory/storage/paths`（viewer 以上。Issue #562 の PR F2）で読む。パスの名前は `vmhbaN:CN:TN:LN` の形だけ、アダプターは `vmhbaN` の形だけ、デバイス ID は接頭辞と形が合うものだけを返し、ほかは返さずに数える（`hidden_path_names`・`hidden_change_names`・`hidden_luns`・`hidden_change_devices`）。
- VM とホストの状態（Issue #564）の 3 つの API は、どれも `vcenter_id` が必須で、未登録の vCenter は 404 を返す。`key` を省いたときに返すのは VM とホストの状態のジョブのキー（`vm.power`・`vm.tools`・`vm.heartbeat`・`vm.snapshots`・`host.boot`・`host.maintenance`・`host.connection`、Issue #561 で足した `host.overall_status`・`host.sensors`・`host.sensor`・`host.hardware_status`・`datastore.overall_status`）だけである。マウントのジョブのキー `storage.mount` は、`key=storage.mount` を渡したときだけ返し、そのときの `status` と時刻はマウントのジョブの収集の状態から作る（下の値の形を参照）。対応のジョブのキー `storage.nfs`（PR C）も同じく `key=storage.nfs` を渡したときだけ返し、`status` と時刻は対応のジョブの収集の状態（`mapping_*`）から作る。物理 NIC のリンクのキー `host.pnic`（Issue #567）も `key=host.pnic` を渡したときだけ返し、`status` と時刻は `state_pnic_*` から作る（vCenter を作り直した後は、次に読めるまで `not_recorded` で、前の vCenter の値を返さない）。応答には共通して `status`（`disabled`・`not_recorded`・`ok`。`disabled` は、設定で状態の読み取りを止めているか、その vCenter の接続を無効にしていて、収集が動いていないことを表す。無効でも保存済みの値を返す）、`first_success_at`（状態を最初に観測できた時刻）、`last_started_at`（最後に成功した観測の読み始め。`host.pnic` は、接続中のホストが 0 台で要求を送らなかった回も進む）、`last_success_at`、`last_failure_at`、`last_error`、`last_warning`、`last_warning_at` が入る。失敗中かどうかは、画面の収集の状態と同じく、最後の失敗が最後の成功より新しいか（成功が無いか）で判断する。状態の読み取りを無効にしていた間は `verified_at` も `last_started_at` も進まないので、`carried_over` だけでなく `status` と `last_success_at` も見る。カーソルは、形が読めないもののほか、行の id が 1〜2^31−1 の外のもの、時刻が範囲を外れるものも 422 にする。
- `GET /api/inventory/entity-states` は `entity_moid`（1〜256 文字。VM・ホスト・データストア）が必須。対象の今の値を、キーの決まった順（電源・Tools・ハートビート・スナップショット、ホストは起動時刻・メンテナンスモード・接続の状態・全体の状態・センサーの取得結果・センサー・ハードウェアの状態、データストアは全体の状態）で返し、同じキーの中は `element` の順に並べる。`key` を省くと要素の無いキーだけを返し、要素を持つキー（`host.sensor`・`host.hardware_status`）は返さない。任意の `key`（1〜64 文字）を渡すと、そのキーの行だけを返す（規則に無いキーは 422）。任意の `element`（1〜512 文字。C0 の制御文字と DEL は 422）を `key` と一緒に渡すと、そのキーのうち要素の名前が一致する行だけを返す（`key` 無しの `element` は 422）。キーごとに返す範囲は変えず、`key` だけで返す行の部分集合になる（Issue #553 の PR G。ホストの詳細画面が `ServiceInstance` の `vcenter.license` から、そのホストの割り当てだけを読む）。`element` を渡さないときの SQL と応答は今までと同じ。要素はキーごとに 1 ホストあたり 1,000 までなので、ページには分けない。各項目は `key`、表示名の `key_label`、`element`（要素の無いキーは空文字。センサーは `id:{id}` か `{sensorType}/{name}`、ハードウェアの状態は `{memory|cpu|storage}/{name}`）、値の `value`（JSON）、`truncated`、`verified_at`、`carried_over` を持つ。`carried_over` は `verified_at < last_started_at`、つまり最後に成功した観測で読めずに前の値を持ち越した値で真になる。`target` は影響範囲と同じくインベントリの行を優先し、無ければ状態の行か変化の行に写した名前を使う。Issue #561 のキーの値の形は次のとおり（ラベルは保存せず、状態は `ElementDescription.key` を小文字にしたもの）。
  - `host.overall_status`・`datastore.overall_status`（全体の状態）: `{"status": "green"}`。
  - `host.sensors`（センサーの取得結果）: `{"available": bool, "runtime": bool, "numeric_sensors": int|null, "hardware_elements": int|null, "dropped": int, "non_hardware_sensors": int}`。`available` が偽なら、そのホストはセンサーの情報を返さなかった（物理マシンでも起こる）。`numeric_sensors` は応答の数値のセンサーの全数、`non_hardware_sensors` はそのうちハードウェアでない種類（除外リスト。今は `Software Components`）として要素にしなかった数（`numeric_sensors` に含む）。センサーの `type` は vCenter が返した文字列で、pyVmomi の列挙値に無いもの（`Processors` など）もある。要素の急な減りを 1 回持ち越した回だけ `"held": ["host.sensor"]` のようなキーの一覧が付く。
  - `host.sensor`（センサー）: `{"name", "type", "health", "reading", "unit_modifier", "base_units", "rate_units"}`。`reading` は `currentReading` の生の整数で、実際の値は `reading × 10^unit_modifier`。読み値は観測のたびに新しくなるが、変化の行は `health` が変わったときだけ作る。
  - `host.hardware_status`（ハードウェアの状態）: `{"category": "memory"|"cpu"|"storage", "name", "status"}`。
  - 値が 1,024 バイトを超えた `host.sensor`・`host.hardware_status` は、`truncated` が真で、値は `{"truncated": true, "name"（先頭 64 文字）, "type", "health"}`（ハードウェアは `"category", "status"`）の要約になる。
  - `host.time`（ホストの時刻の差。Issue #565）: `{"skew_seconds": float, "round_trip_seconds": float, "uncertainty_seconds": float, "exceeds": bool, "threshold_seconds": int}`。`skew_seconds` は「ホスト − vCenter」（正ならホストが進んでいる）で、往復の中点で補正し、不確かさは往復の半分の和。`exceeds` は読んだときのしきい値（`threshold_seconds`）を超えたか。数値は小数 2 桁（`-0.0` は出さない）で毎回新しくなるが、変化の行は `exceeds` が変わったときだけ作る。差がしきい値から `max(uncertainty_seconds, 0.005)` 秒の内の回は、超えたかを決められないので記録せず前回の値を持ち越す（`carried_over`）。往復が長いだけでは捨てず、差がしきい値から十分遠ければ記録する。
  - `host.ntp`（NTP の設定）: `{"protocol": "ntp"|"ptp"|null, "servers": [str]|null, "server_count": int|null, "running": bool|null, "policy": str|null, "ptp_running": bool|null}`。`servers` は 16 件まで（`server_count` は全数）。`null` は不明（`config.dateTimeInfo` を返さない、`ntpd` のサービスが無い）で、`[]`（サーバー無し）と区別する。値が 1,024 バイトを超えると `servers` を null にした要約（`truncated` が真）になる。サーバーの名前は構成の差分と同じく viewer 以上の API にだけ返し、LLM には渡さない。
  - `storage.mount`（データストアのマウント。Issue #562 の PR E1）: 対象はホスト、`element` はデータストアの moid。値は `{"datastore_type": str|null, "mounted": bool|null, "accessible": bool|null, "inaccessible_reason": str|null, "access_mode": str|null, "mount_failed_reason": str|null, "vmknic_active": bool|null}`。文字列は vCenter の列挙の値（列挙に無い値もそのまま、64 文字まで）。変化の行は `vmknic_active` 以外が変わったときだけ作り、マウントが外れたら `kind = removed` の行を作る。このキーは別のジョブ（300 秒ごと）が書くので、`key=storage.mount` を渡したときだけ返し（`key` を省いた一覧と変化には入らない）、`status` と時刻はマウントのジョブの収集状態（`mount_*`。無効は `STORAGE_MOUNT_ENABLED` などで判定）から作る。`carried_over` は `verified_at < mount_last_started_at`。
  - `host.pnic`（物理 NIC のリンク。Issue #567 の PR C1b。**既定で無効。実機では未確認**）: 要素は装置名（`vmnic0` など）。値は `{"link": "up"|"down", "speed_mb": int|null, "duplex": bool|null, "configured_speed_mb": int|null, "configured_duplex": bool|null, "max_speed_mb": int|null}`。速度は Mbps。`down` なら `speed_mb` と `duplex` は null。`configured_*` は手で決めた値で、null は自動。変化の行は `link`・`speed_mb`・`duplex` が変わったときだけ作り、ほかの 3 つは今の値だけを毎回新しくする。装置が無くなると `removed` になる。
  - `storage.nfs`（NFS の接続先。Issue #562 の PR C）: 対象はデータストア（`entity_type = Datastore`）、要素なし。値は `{"type": "NFS"|"NFS41"|null, "security_type": str|null, "protocol_endpoint": bool|null, "remote_host": str|null, "remote_path": str|null, "remote_host_names": [str]|null, "remote_host_names_count": int, "server_key": str|null}`。接続先（`remote_host`・`remote_path`・`remote_host_names`）はそのまま保存して返す（計画書 8.3 の N3。`remote_host` は 255 文字、名前は 16 件まで、制御文字は除く）。`server_key` は同じ NFS サーバーをまとめる鍵（`nfs_server_key`。小文字にそろえる）。`userName` は保存しない。値が 4,096 バイトを超えたら `truncated` が真で、`remote_path` と `remote_host_names` を省いた要約（`remote_path_omitted: true`）になる。3600 秒ごとの別のジョブが書くので、`key=storage.nfs` を渡したときだけ返し、`status` と時刻は `mapping_*`（無効は `STORAGE_MAPPING_ENABLED` などで判定）から作る。LLM（チャット・ダイジェスト）と調査資料の出力には渡さない（`tests/test_storage_nfs_not_exported.py` が参照の無いことを確かめる）。
  - 画面の zod のスキーマ（`frontend/src/api/schemas/inventory.ts`）は `value` を任意の JSON として受けるので、形を足しても変えなくてよい。
- `GET /api/inventory/entity-state-changes` は `entity_moid` が必須。任意の `key`（1〜64 文字）でキーを絞れる（規則に無いキーは 422。省くと VM とホストの状態のジョブの全キーで、`host.pnic`・`storage.mount`・`storage.nfs` は含まない）。任意の `from` と `to` の扱い（両方の省略、片方だけ・`from > to` の 422、`from = to` の 200）は構成の差分と同じで、両方を省略すると、現在時刻から `INVENTORY_STATE_RETENTION_DAYS` を引いた時刻から、現在時刻と `last_success_at` の遅い方までを使う。`changed_after < to` かつ `observed_at > from` の変化を、観測時刻と ID の降順で 200 件ずつ返し、続きがあれば `next_cursor` を返す（次の要求の `cursor` に渡す。読めないカーソルは 422）。`total` はページに分ける前の件数。`recorded_since` は `first_success_at` と保持期限の遅い方。各項目は `kind`（`change`・`reboot`・`removed`・`summary`。センサーとハードウェアの状態で 1 回に 20 件を超える要素が消えたときは、`element` が空で `new_value = {"removed": 件数}` の `summary` の行 1 つにまとめる）、変更前後の JSON 値（切り詰めた行は `truncated` が真で文字列）、再起動の時刻 `occurred_at`（ホストの時計。期間の判定には使わない）、観測区間を持つ。
- `GET /api/inventory/attention/vms` は任意の `reason`（`tools_not_running`・`tools_not_installed`・`heartbeat_red`・`snapshot_old`）で絞る。VM ごとに 1 行で、`reasons`、電源・Tools・ハートビート・スナップショットの値、4 つのキーのうち最も古い `verified_at`、どれかのキーが持ち越しなら真の `carried_over` を返す。並びは名前と moid の順で、200 件ずつ `next_cursor` で続きを取る。`counts` は `reason` で絞る前の理由ごとの VM の数、`total` は絞った後の件数。`snapshot_age_days` は判定に使った日数。条件は次のとおり（値は JSON の中にあるため、vCenter の VM の行を読んでアプリの側で判定する）。
  - `tools_not_installed`: 電源が入っていて（`vm.power` が `poweredOn`）、Tools の版が `guestToolsNotInstalled`。
  - `tools_not_running`: 電源が入っていて、Tools の動作が `guestToolsNotRunning`（Tools が入っていない VM は前の理由だけにする）。
  - `heartbeat_red`: 電源が入っていて、ハートビートが `red`。`yellow`・`gray`・報告なし（`null`）は含めない。
  - `snapshot_old`: 電源の状態を問わず、最も古いスナップショットの作成日時が `INVENTORY_STATE_SNAPSHOT_AGE_DAYS` 日より前。
  - 電源の判定は `reason`（`powered_off`）ではなく `vm.power` で行う。一時停止（`suspended`）の VM はハートビートが `gray` のまま記録されるが、Tools とハートビートの理由には入らない。電源の行が無い VM も入らない。
- `GET /api/inventory/storage/mounts`（Issue #562 の PR F1a、[計画書](../plans/2026-12-08-storage-paths.md) の 2.6）は、ホストごとのマウントの状態（`storage.mount`）を、ホスト（`host_moid`）かデータストア（`datastore_moid`）のどちらか 1 つで引く（viewer 以上。両方・どちらも無しは 422、`from` と `to` は両方か無しで `from` が `to` より後なら 422、未登録の vCenter は 404）。moid は 1〜256 文字で、制御文字を含めば 422（`api/query_validation.py`）。応答は収集の状態（`status`・`first_success_at` などマウントのジョブの `mount_*`）、`target`、`recorded_since`、今の状態 `mounts`（`host_moid`・`host_name`・`datastore_moid`・`datastore_name`・`datastore_type`・`mounted`・`accessible`・`inaccessible_reason`・`verified_at`・`carried_over`。ホストが起点ならデータストアの名前の順、データストアが起点ならホストの名前の順に 200 件まで、`mounts_total`）、期間に変化の幅が重なる変化 `changes`（`kind`・`old_value`・`new_value`・`truncated`・`changed_after`・`observed_at` など。新しい順に 200 件まで、`changes_total`）。期間の扱いと `recorded_since` は `entity-state-changes` と同じ。データストアの名前は関係の記録（`inventory_objects`）から 1 回で引き、無ければ moid。要素で引くために索引 `ix_inventory_entity_states_key_element`・`ix_inventory_entity_state_changes_key_element`（`vcenter_id, key, element`。変化の表は `observed_at` も）を使う。問い合わせの数は件数で増えない。結果は LLM・調査資料の出力・通知に渡さない。
- `GET /api/inventory/attention/hosts`（Issue #565）は、要注意のホストを `attention/vms` と同じ形（`status` と収集の状態の列、`counts`、`items`、`total`、`next_cursor`。名前と moid の順に 200 件ずつ。読めないカーソル・規則に無い `reason` は 422、無い vCenter は 404、viewer 以上）で返す。`time_skew_seconds` は今の設定（`INVENTORY_STATE_TIME_SKEW_SECONDS`）。各項目は `reasons`、`skew_seconds`・`threshold_seconds`・`time_exceeds`（`host.time`。読めていなければ null）、`ntp_protocol`・`ntp_servers`・`ntp_server_count`・`ntp_running`・`ntp_policy`・`ptp_running`（`host.ntp`）、2 キーのうち古い `verified_at`、どちらかが持ち越しなら真の `carried_over`（届かないマウントがあれば、その行の `verified_at` と持ち越しも合わせる）、届かないマウントの数 `inaccessible_mount_count`（既定 0。データストアの名前と NFS の接続先は返さない）。任意の `reason` は次の 4 つ（並びもこの順。センサーなどの理由は後で足せる。証明書とライセンスの期限は vCenter 単位の別の一覧にする）。
  - `time_skew`: 記録した `host.time` の `exceeds` が真。判定は読んだときのしきい値で決めた値で行い、設定を変えても次の読み取りまで変わらない。
  - `ntp_no_servers`: `host.ntp` の `servers` が `[]`、または `server_count` が 0。
  - `ntp_not_running`: サーバーがあり（`servers` が空でない、または `server_count` が 1 以上）、`running` が false。
  - 値が要約（`servers: null`）になっても `server_count` で判定する。`servers` も `server_count` も null（不明）のときは、どちらの理由も付けない。
  - NTP の 2 つは、PTP で合わせているホスト（`protocol` が `ptp`、または `ptp_running` が真）には付けない。
  - 時刻と NTP の判定は `services/entity_state_judgement.py`（Issue #576 の PR C1a）。該当・非該当・不明を分けて返し、一覧は「該当」だけを使う。「不明」は状態のアラート（計画書の 2.3。まだ使うルールは無い）のためにある。
  - `mount_inaccessible`（Issue #562 の PR F1a）: `storage.mount` の値で `mounted` が真かつ `accessible` が偽の行（ホストからマウントしているが届かないデータストア）が 1 つ以上ある。マウントの記録の状態が `disabled`（ジョブが無効か、vCenter の接続が無効）のときは付けない（古い値で要注意にしないため）。持ち越しは、その行の `verified_at` が `mount_last_started_at` より前か。JSON の値で絞り込み（SQLite は `JSON_EXTRACT`、PostgreSQL は `->>` を真偽値に変換）、届かない行だけを受け取る（判定は DB の中で、マウントの行のすべてに対して行う）。問い合わせはジョブが有効のときだけ 2 つ増える（マウントの記録と、届かない行）。
- `GET /api/inventory/attention/expirations`（Issue #565 の 2 つ目）は、ホストの証明書（`host.certificate`）・ライセンスの割り当て（`vcenter.license`）・vCenter の TLS の証明書（`vcenter.certificate`）のうち、期限まで `days` 日以内か切れたものを、期限の近い順に 200 件ずつ返す（viewer 以上）。`vcenter_id` を省くとすべての vCenter（無い vCenter は 404）。`days`（1〜3,650）を省くと `INVENTORY_STATE_EXPIRY_WARN_DAYS`。`kind`（`host_certificate`・`license`・`vcenter_certificate`）で絞れる。読めないカーソル・範囲外の `days`・規則に無い `kind` は 422。
  - 判定は要求の時刻で行う（保存した値ではない）。`days_left` は `(期限 − 今)` を 24 時間で切り捨てた日数で、切れた後は負。`今 > 期限` なら `state = expired`、`期限 − 今 ≤ days 日` なら `expiring`。一覧に入れるかの判定に vCenter の `status` は使わない（vCenter が `expiring` と言っていても、残りが `days` より長ければ出ない）。
  - 例外として、`not_after` の無いホストの証明書で、vCenter の `status` が `expired`・`expiring` のものは、期限を不明として返す（`expires_at` と `days_left` は null、`state` は vCenter の判定）。`days` に依らず返し、期限のある項目より前に並べる。
  - 応答は `warn_days`・`expiry_enabled`・`evaluated_at`・`counts`（種類ごと）・`state_counts`（`expiring`・`expired`。どちらも `kind` で絞る前で、`vcenter_id`・`days` は当てた後）・`items`・`total`（`kind` で絞った後の件数）・`next_cursor`・`vcenters`（vCenter ごとの `status` と収集の状態の列）。
  - 各項目は `kind`・`state`・`vcenter_id`・`vcenter_name`・`entity_moid`（ライセンスと vCenter の証明書は `ServiceInstance`）・`entity_type`・`entity_name`・`element`（ライセンスは割り当て先の `entityId`。vCenter 自身の割り当てでは vCenter の `instanceUuid` がそのまま入り、viewer 以上に返る）・`expires_at`・`days_left`・`certificate_status`（ホストの証明書の、vCenter が判定した `status`）・`license_name`・`edition_key`・`evaluation`・`assignee_kind`（`vcenter`・`host`・`cluster`・`other`）・`assignee_name`・`verified_at`・`carried_over`。
  - 期限の無いライセンス・期限を読めなかったライセンス（`expirationDate` が無く `expirationHours`・`expirationMinutes` だけのものを含む）・`not_after` の無い証明書（上の例外を除く）は返さない。ライセンスキーは保存も返却もしない。
  - 対象の今の状態（`GET /api/inventory/entity-states`）では、`moid=ServiceInstance` でライセンスと vCenter の証明書の行（`vcenter.licenses` の要約を含む）も読める。

影響範囲は、収集アカウントで見えた範囲を示す。時刻は関係の変化を観測した時点を表す。管理対象が一時的に見えなくなり、その後また見えた場合は、見えなかった期間を管理対象の状態からは判定できない。

### 2.8 インシデントのログの紐付け

インシデントの API 全体の仕様は [インシデント記録の計画書](../plans/2026-11-25-incident-records.md) の 3 章にある。ログの紐付け（Issue #548）は、イベントの紐付けと同じ形で足した。

- `POST /api/incidents/{id}/logs`（operator 以上）は、本文 `{"items": [{"id": <ログの id>, "occurred_at": "..."}]}` を受ける。1 回に 100 件まで、101 件以上と未知の項目は 422 を返す。`occurred_at` には、ログの一覧（`GET /api/logs`）が返す `effective_at` の文字列を、`Date` を通さずにそのまま送る。`occurred_at` の代わりに `occurred_from` と `occurred_to`（両端を含む）を送ってもよい。どちらも無い項目は 422 を返す。
- 応答は `{"results": [{"id", "result", "link_id"}], "added": n}`。`result` は `added`・`already_linked`・`not_found`・`limit_exceeded` のどれかで、`link_id` は `added` と `already_linked` のときだけ入る。ログの行が無い（保持期間で消えた、vCenter を消した）とき、または時刻が合わないときは `not_found` になる。すでに紐付いたログは `already_linked` で、同じ行を二重には写さない。重複の判定は、ログの id ではなく元の行の位置（vCenter・コレクタ・ソース・ログの種類・ファイルの世代・バイト位置）で行う。
- 1 件のインシデントに紐付けられるログは 500 件まで。インシデントが無いか、id が UUID として読めなければ 404。解決済みのインシデントにも紐付けられる（イベントと同じ）。
- `DELETE /api/incidents/{id}/logs/{link_id}`（operator 以上）は紐付けと写しを消して 204 を返す。`link_id` がそのインシデントの紐付けでなければ 404。
- 紐付けと解除は、経過に自動の記録（`kind: "link"`、「ログ 2 件を追加しました。」「ログ 1 件の紐付けを外しました。」）を残す。
- `POST /api/incidents` は任意の `logs`（同じ形、100 件まで）も受け、応答の `link_results.logs` に ID ごとの結果を返す。
- `GET /api/incidents/{id}` は `logs` に写しの一覧を、ログの `effective_at` の古い順に返す。各項目は `log_id`、元の行の位置（`vcenter_id`・`collector_id`・`source_id`・`log_kind`・`file_generation`・`byte_offset`）、写した時点の `vcenter_name`・`host`・`severity`・`occurred_at`（ログに書かれた時刻。無ければ `null`）・`collected_at`・`effective_at`・`message`、`message_truncated`、`added_by`・`added_at`、`source_exists`（元の行がまだあるか）を持つ。`message` は 2,000 文字で切り、切ったときは `message_truncated` が真になる。
- `GET /api/incidents` の各項目は `log_count` を持つ。

### 2.9 インシデントの調査資料の出力

経路と中身の理由の正本は [インシデント記録の計画書](../plans/2026-11-25-incident-records.md) の 11 章（Issue #548）。形式と無害化は、タイムラインの調査資料（2.6 の `/api/incident-timeline/export`）と同じ。

- `GET /api/incidents/{id}/export?format=md|zip&time_zone=<IANA 名>`（viewer 以上）。`format` は必須で `md` か `zip`、`time_zone` は既定 `UTC`・128 文字まで。どちらかが不正なら 422（`time_zone` の不正は `detail` に理由の文字列）。インシデントが無い、または id が UUID として読めなければ 404。未ログインは 401。
- 応答は `text/markdown; charset=utf-8` か `application/zip`。`Content-Disposition: attachment; filename="incident-<YYYYmmdd-HHMMSS>-<ID の先頭 8 文字>.md"`（`.zip`）、`Cache-Control: no-store`。ファイル名の時刻は `time_zone` での出力の時刻で、件名は使わない。
- `report.md` の見出しは、表題と出典（件名・ID・状態・重大度・担当・開始・作成・最終更新・解決・出力の時刻と、上限付きの要約である旨の注記）、概要（件数）、要約、経過、紐付けたイベント、紐付けた通知、紐付けたログ、紐付けたスナップショット、診断の実行の順。0 件の節は「なし」と書く。概要の経過の件数は「メモ n 件、LLM の文の写し m 件、削除した行 k 件」と分けて数え（削除した行は、メモと写しの数にも入る）、経過の節では `kind: "llm"` の行の種類を「LLM の文（写し）」と書く（Issue #555 の PR F1）。イベント・通知・ログの表は古い順の先頭 100 件まで、1 セル 200 文字まで。時刻は `2026/11/01 01:50:00 -04:00` のように時刻ごとに UTC からのずれを付ける。
- ZIP は `report.md`、`incident.json`（`{"exported_at", "time_zone", "incident"}`。`incident` は `GET /api/incidents/{id}` と同じ形で、`diagnostic_runs` は `id`・`command_ref`・`command_title`・`product`・`host_name`・`status`・`exit_status`・`error_code`・`started_at`・`finished_at`・`run_by` だけ）、`events.csv`・`alerts.csv`・`logs.csv`（全件。UTF-8 の BOM、時刻の列ごとに `<列名>_utc_offset`、`time_zone` 列、文字列の列に数式の無害化）。
- 診断の実行は、報告書の表に実行の時刻・コマンドの表題・ホスト名・結果・終了コード・エラーの区分（`error_code`）を出す。`incident.json` には、上の `diagnostic_runs` の列が入る。どちらにも、診断の出力・コマンドライン・引数・接続先は入れない。
- スナップショットの結果は入れない。出力した人の名前は入れない（記録の中の作った人・紐付けた人などの名前は入る）。
- 同時に作る数は、インシデントの出力だけの枠（プロセスごとに 2 つ）で抑える。空きが無ければ、詳細を読む前に 503 と `Retry-After: 5` を返す。タイムラインの集計の枠とは別に数えるので、タイムラインの自動更新や 2.6 の出力が動いていても 503 にはならない。
- レート制限はタイムラインの出力と同じ `incident_timeline_view` の枠で数える（429）。
- 紐付けたログは、インシデント単位の調査資料の出力に含める。出力は Issue #548 の次の PR で作る（計画書の 10 章）。

### 2.10 横断検索

ヘッダーの検索欄（Issue #552）が使う。実装は `services/global_search.py`。

- `GET /api/search?q=<語>&limit=<1〜20>`（viewer 以上。未ログインは 401）。`q` は前後の空白（全角の空白を含む）を除いて 2 文字以上、除く前で 100 文字まで（文字数はコードポイントで数える。画面も同じ数え方で、サロゲートペアの 1 文字を 2 文字と数えない）。外れたら 422。前後の空白を除いた語に制御文字（C0 の `\x00`〜`\x1f` と DEL）を含むときも 422（PostgreSQL は NUL を含む文字列を受け付けず、500 になるため。間に挟んだタブや改行も断る）。`limit` は種類ごとの上限で既定 8。
- `entity_types=<種類>`（複数可。`entity_types=HostSystem&entity_types=VirtualMachine`）を渡すと、対象をその種類だけから探す。上限と `total` もその種類で数え、種別とインシデントは変えない。受け付けるのは下の 7 つの種類だけで、ほかは 422。渡さないときは 7 つの種類から探す。症状から調査を始めるダイアログ（Issue #554）が、症状の対象の種類で候補を探すために使う（絞らずに探すと、上位を別の種類が埋めて、対象が候補に出ないことがある）。
- 応答は `{"query", "entities", "event_types", "incidents"}`。`query` は空白を除いた語。3 つの種類はどれも `{"items": [...], "total": n}` で、`total` は上限で切る前の件数。
  - `entities`: 構成の記録（`inventory_objects`）のうち、対象の詳細画面とタイムラインで扱う 7 つの種類（`VirtualMachine`・`HostSystem`・`Datastore`・`ClusterComputeResource`・`Network`・`DistributedVirtualPortgroup`・`OpaqueNetwork`）。名前の部分一致か moid の完全一致で探す。各項目は `vcenter_id`・`vcenter_name`・`moid`・`entity_type`・`name`（空なら moid）・`removed_at`（見えなくなった対象は時刻、今ある対象は null）。すべての vCenter から返し、同じ名前は vCenter の名前で並べる。
  - `event_types`: 種別ガイド（`event_type_guides`）と、保存済みのイベントに出た種別。種別の名前か、ガイドの `general_meaning` の部分一致。各項目は `event_type`・`description`（ガイドの `general_meaning`。無ければ null）。保存済みの種別は、種別の索引を飛ばして読む（loose index scan。イベントの行数によらず、種別の数だけ索引を引く）。読む種別は 5,000 までで、超えた分は候補に出ない。
  - `incidents`: 件名の部分一致。解決済みを含むすべての状態。各項目は `id`・`title`・`status`・`updated_at`。
- 大文字と小文字は区別しない。`%`・`_`・`\` は文字として扱う。SQLite では ASCII 以外の文字（全角の英字など）の大文字と小文字を区別する（PostgreSQL は区別しない）。種別だけは Python で比べるので、どちらの DB でも区別しない。
- 並びはどの種類も「完全一致 → 前方一致 → 部分一致」で、種別ではその後に「説明だけが一致」を置く。同じ順位では、対象は今ある対象を先にして名前（大文字と小文字を区別しない順、次に区別する順）・vCenter の名前・moid、種別は名前、インシデントは未解決（`open`・`monitoring`）を先にして件名・id の順。文字列の並びは DB の照合順序に頼らない（PostgreSQL は `COLLATE "C"`、SQLite は `BINARY`）。
- 権限はロールだけで決まる。viewer は、ここで返すものをすべて既存の API（`/api/entities/summary`・`/api/incidents/{id}`・`/api/event-type-guides`・`/api/events/event-types`）で読める。
- 計測（Issue #552 の PR。イベント 50 万件・種別 300・構成の記録 5 万件・インシデント 2,000 件、1 回の要求の中央値）: PostgreSQL 16 で 32〜37ms、SQLite で 55〜140ms（多く一致する語ほど遅い）。種別の読み取りだけなら PostgreSQL 1.8ms・SQLite 1.5ms（`GROUP BY` で部分一致を数えると SQLite で約 170ms）。

### 2.11 ログのホストの対応

ログのホストの表記（`log_records.host`。SSH の接続先の FQDN・短い名前・IP）を、インベントリの ESXi ホストの moid に結ぶ（Issue #569）。正本は [計画書](../plans/2026-12-29-log-kinds-and-host-moid.md) の 2.3。どの API も admin だけが使え、プラグイン管理（`VEA_PLUGIN_MANAGEMENT_ENABLED`）が無効でも使える。画面は「設定 → プラグイン」の **ログのホストの対応**（`frontend/src/panels/settings/LogHostLinks.tsx`）。実装は `services/log_host_links.py`、表は `log_host_links`（移行 `a569b1c2d3e4`）。タイムラインと平常比較が、対応をどう使うかは [2.6](#26-タイムライン) に書いた。

- `GET /api/log-hosts` は、ホストの表記の一覧に、今の対応・対応の状態・候補を付けて返す。
  - 応答: `settings_readable`（真偽）・`unreadable_collectors`（設定を読めない収集の ID）・`vcenters`。`vcenters` は登録したすべての vCenter を名前の順に並べ、`vcenter_id`・`vcenter_name`・`inventory_synced`・`inventory_hosts`（今見えている ESXi ホストの `host_moid`・`host_name`）・`hosts`・`hosts_total` を持つ。
  - `hosts` の 1 件: `host`・`link`（`PUT` の応答と同じ形。無ければ null）・`link_status`（`link` が無ければ null）・`ambiguous`（ポート違いの重なり。真なら対応を付けられない）・`candidates`（`host_moid`・`host_name`・`match`）。
  - 並べる表記は、適用済みの設定の接続先・`hourly_log_counts` のホスト・すでにある対応の、どれかにあるもの。`log_records` は読まない。大文字と小文字だけ違う表記は、`host_key`（Python の `lower()`）で 1 つにまとめる。SQL の `lower()` は、SQLite が ASCII しか小文字にしないので使わない。vCenter のログの表記は、対応があるときだけ出す。
  - 並びは、直す行（`ambiguous`・`vcenter_log`・`instance_changed`・`host_missing` の対応と、対応の無い `ambiguous` の表記）、対応の無い表記、使える対応の順で、その中は表記の順。過去のログ（`hourly_log_counts`）にだけある表記は、vCenter ごとに 500 件まで（`MAX_LOG_ONLY_HOSTS`）。省く前の数は `hosts_total`。省いた表記を見る手段は無い。設定の接続先と、対応のある表記は省かない。設定の接続先の表記は検査しないで出すので、制御文字を含むか 512 文字を超える表記は、一覧に出ても `PUT` が 422 で拒む。
  - 候補は、次の段を順に見て、最初に当たった段のものをすべて返す。確定はしない。比べるときだけ、大文字と小文字・末尾のドット・IP の書き方をそろえる。

    | `match` | 条件 |
    |---|---|
    | `inventory_host` | 接続先の設定で選んだホスト（書式の `x-vea-widget: esxi-host` の項目）が、インベントリの名前と同じ |
    | `name` | 表記がインベントリの名前と同じ |
    | `short_name` | 片方が FQDN、もう片方が短い名前で、最初のラベルが同じ。利用者の確認が要る |

  - `link_status` は、当たるもののうち表の上のものを返す。

    | 状態 | 条件 |
    |---|---|
    | `ambiguous` | 設定に、同じ vCenter・同じ表記で、ポートの違う接続先が 2 つ以上あり、ESXi の接続先が混ざる |
    | `vcenter_log` | 付けた後で、vCenter のログの表記になった（`log_host_is_vcenter` と同じ条件） |
    | `instance_changed` | 確定したときと今の vCenter の `instance_uuid` が、どちらもあって違う |
    | `host_missing` | moid が、その vCenter に今見えている `HostSystem` ではない |
    | `unverified` | 上のどれにも当たらないが、`settings_readable` が偽 |
    | `ok` | どれにも当たらない |

- `PUT /api/log-hosts/links` は、本文 `{"vcenter_id", "host", "host_moid", "revision"}` を受ける（未知の項目は 422）。`revision` を省くと対応を作って 201、付けると付け替えて 200 を返す。応答は `id`・`vcenter_id`・`host`・`host_moid`・`host_name`（確定したときのインベントリの名前）・`revision`・作成と更新の人と時刻。
  - 対応は、vCenter と、小文字にした表記の組で 1 つ。大文字と小文字だけ違う表記は同じ対応で、末尾のドットや IP の書き方はそろえない。1 つの moid に、別の表記をいくつ結んでもよい。無効にした vCenter にも付けられる（過去のログが残っているため）。
  - 同じ moid で付け替えると、名前と、保存した vCenter の `instance_uuid` が今の値になる（vCenter を作り直した後の確定し直し）。
- `DELETE /api/log-hosts/links/{id}?revision=<revision>` は対応を消して 204 を返す。
- 失敗は `X-VEA-Error-Code` で見分ける。

  | 状態 | 符号 | 理由 |
  |---|---|---|
  | 404 | `vcenter_not_found` | vCenter が登録されていない |
  | 404 | `log_host_link_not_found` | 付け替える・消す対応が無い |
  | 409 | `log_host_link_exists` | `revision` を省いたが、対応がすでにある（同時の作成を含む） |
  | 409 | `log_host_link_stale` | `revision` が古い |
  | 422 | `log_host_inventory_not_synced` | vCenter のインベントリが一度も同期していない |
  | 422 | `log_host_not_found` | moid が、その vCenter に今見えている `HostSystem` ではない |
  | 422 | `log_host_ambiguous` | 適用済みの収集の設定に、同じ vCenter・同じ表記で、ポートの違う接続先が 2 つ以上あり、ESXi の接続先が混ざる |
  | 422 | `log_host_is_vcenter` | vCenter のログの表記（登録のホストと同じか、`product` が `vcenter` の接続先がある）。接続先がすべて `vcenter` なら、ポートが違ってもこちらを返す |

- 適用済みの収集の設定は、メモリ上のプラグインの一覧と `ssh_connections` から読む（`configured_log_sources`）。無効にした収集の設定も数える。次の設定は読めない。その間は接続先が数えられず、ポート違いの重なり（`log_host_ambiguous`）と、`product` が `vcenter` の接続先を検出できない。
  - 検出に失敗したプラグイン
  - 入っていないプラグインの設定。TOML の表は、空でない `config` があるときだけ数える。画面で保存した設定は、値の中に接続先らしいもの（ログ用の `ssh_connections` の ID か、`host` を持つオブジェクト）があるときだけ数える
  - 読み込みに失敗した設定のファイル
  - 環境変数の名前が重なって起動しないプラグイン
  - 収集の間隔かタイムアウトの値に誤りがあるか、`config` が表でないプラグイン
  - 値が壊れていて捨てた接続先: 形の違う `vcenter_id`、数でない `port`、見つからない（か、ログ用でない）`ssh_connection_id`、ホストの無い項目、配列でない `sources`、オブジェクトでない要素。同じ設定のほかの接続先は読む
- 上の設定が 1 つでもある間と、プラグインの一覧がまだ無い間は、`GET` が `settings_readable` を偽にし、`ok` の代わりに `unverified` を返す（`configuration` は設定のファイル、`discovery` は検出の失敗を表す ID）。SSH の接続先を宣言していないプラグインの失敗は数えない。使わなくなったプラグインの接続先が残っていると、偽のままになる。TOML なら、そのプラグインの表を消して再読み込みする。画面で保存した設定は、消す API が無い。プラグインを入れ直すか、DB の `collector_plugin_settings` の行を消す。`PUT` は、読めない設定があっても、読めた分だけで検査する。
- 変更は、確定してから監査ログに `log_host_link.created`・`log_host_link.updated`・`log_host_link.deleted` として残す。

## 3. 設定の要点（環境変数）

設定は `settings.py` の `Settings` に集約されています。主な運用項目は次のとおりです。

- DB:
  - `DATABASE_URL`
- 収集・保持:
  - `EVENT_POLL_INTERVAL_SECONDS`（`builtin.vcenter.events` と `builtin.vcenter.tasks` の既定の収集間隔。既定 120 秒）
  - `PERF_SAMPLE_INTERVAL_SECONDS`
  - `INVENTORY_SYNC_ENABLED`, `INVENTORY_SYNC_INTERVAL_SECONDS`, `INVENTORY_SYNC_TIMEOUT_SECONDS`
  - `EVENT_RETENTION_DAYS`
  - `METRIC_RETENTION_DAYS`
  - `COLLECTOR_RUN_RETENTION_DAYS`（収集の実行の履歴 `collector_runs` の保持。既定 30 日、0 で削除しない）
  - `DETECTION_RECORD_RETENTION_DAYS`（障害パターンの検知の記録 `event_pattern_detection_records` の保持。既定 90 日、0 で削除しない）、`DETECTION_RECORD_INTERVAL_SECONDS`（記録のジョブの間隔。0 で止める）、`DETECTION_RECORD_WINDOW_MINUTES`（毎回読み直す窓）
- ジョブ:
  - `SCHEDULER_ENABLED`
  - `ALERT_EVAL_INTERVAL_SECONDS`
  - Webhook（Issue #576）: `ALERT_WEBHOOKS`, `ALERT_WEBHOOK_CA_BUNDLE`, `ALERT_WEBHOOK_ALLOW_LOOPBACK`, `APP_PUBLIC_URL`
  - 発火時の材料（Issue #577。6.3）: `ALERT_EVIDENCE_MAX_PER_KEY_PER_DAY`（既定 3、1〜100）、`ALERT_EVIDENCE_MAX_PER_DAY`（既定 50、1〜1000）、`ALERT_EVIDENCE_AFTER_MINUTES`（既定 30、1〜360）、`ALERT_EVIDENCE_DEADLINE_HOURS`（既定 6、1〜48）。`AFTER_MINUTES` × 60 秒に 2 段目の余裕（`EVENT_POLL_INTERVAL_SECONDS` と `PERF_SAMPLE_INTERVAL_SECONDS` の大きいほう + 60 秒）を足した値が、`DEADLINE_HOURS` × 3600 秒より短くないと起動で断る
  - `DIGEST_DAILY_*`, `DIGEST_WEEKLY_*`, `DIGEST_MONTHLY_*`
  - **非推奨（v0.3.0 削除予定）**: `DIGEST_SCHEDULER_ENABLED`, `DIGEST_CRON` — 日次ダイジェスト向けレガシー名。実効値は `effective_digest_daily_*` で新設定と合成される。移行先は `DIGEST_DAILY_ENABLED` / `DIGEST_DAILY_CRON`。レガシーが有効なとき起動ログに WARNING が出る。
- デモ・開発:
  - `MOCK_MODE` — 外部サービスなしで動作（使い方は [mock-mode.md](../userguide/mock-mode.md)）
- ネットワーク・ログ:
  - `CORS_ORIGINS`
  - `VCENTER_HTTP_PROXY`
  - `LOG_LEVEL`, `APP_LOG_FILE`, `UVICORN_LOG_FILE`
- LLM:
  - `LLM_DIGEST_*`
  - `LLM_CHAT_*`
  - `LLM_ANONYMIZATION_ENABLED`
  - `INCIDENT_LLM_SUMMARY_ENABLED`（既定 `true`。インシデントの LLM の要約。6.2）
  - `LANGSMITH_*`

値の既定やバリデーションは `settings.py` を一次情報として確認してください。

## 4. 起動と実行の最短手順

前提: Python 3.12+ / `uv` / `.env` 用意済み。

```bash
uv sync --all-groups
uv run vcenter-event-assistant
```

フロント開発を併用する場合は、別端末で `frontend` の Vite 開発サーバーを起動し、`/api` はプロキシ経由でバックエンドへ接続します。詳細は `docs/operations/getting-started.md` を参照してください。

## 5. 運用チェックポイント（最小）

- 起動確認: `GET /health` が `ok`
- 定期ジョブ有効化: `SCHEDULER_ENABLED` が想定どおりか
- 収集確認: `POST /api/ingest/run` で投入件数が増えるか
- 保持ポリシー: `EVENT_RETENTION_DAYS` / `METRIC_RETENTION_DAYS` が運用要件に合うか
- vCenter 接続: `/api/vcenters/{id}/test` の疎通結果
- LLM:
  - 未設定時の挙動（ダイジェスト/チャット）を事前に確認
  - 匿名化有効時（`LLM_ANONYMIZATION_ENABLED=true`）の運用要件を確認

## 6. 実装追跡マップ

バックエンドの主要責務と実装パス:

- 起動・ルーター登録: `src/vcenter_event_assistant/main.py`
- API スキーマ: `src/vcenter_event_assistant/api/schemas/`
- DB モデル: `src/vcenter_event_assistant/db/models.py`
- セッション管理: `src/vcenter_event_assistant/db/session.py`
- ジョブ実行: `src/vcenter_event_assistant/jobs/scheduler.py`
- 収集処理: `src/vcenter_event_assistant/services/ingestion.py`
- チャット処理: `src/vcenter_event_assistant/services/chat_llm.py`
- ダイジェスト処理: `src/vcenter_event_assistant/services/digest_run.py`

### 6.1 インベントリの収集と保存

本体の定期ジョブ `inventory_sync` は、有効な vCenter ごとに、VM、ホスト、クラスタ、データストア、ポートグループを観測する。`collectors/inventory.py` は ContainerView と PropertyCollector を使い、DB セッションの外で属性をページ単位で読む。`services/inventory.py` は読み終えた時刻を UTC で記録し、次の表を一つのトランザクションで更新する。

- `inventory_objects` は vCenter と moid ごとに、最新の名前・種別、最初に見えた時刻、見えなくなった時刻を持つ。名前は vCenter が返すエスケープ済みの値を使う。
- `inventory_relations` は、VM → ホスト、ホスト → クラスタ、VM とホスト → データストアおよびポートグループの履歴を持つ。`valid_from` は開いた観測の時刻、`valid_to` は閉じた観測の時刻で、開いた行は `NULL` とする。
- `inventory_sync_runs` は成功した観測の時刻を持つ。
- `inventory_sync_states` は vCenter ごとの最初と最後の成功、最後の開始と失敗、警告、直近の成功時の件数、`instance_uuid` を持つ。

観測時刻は前回の成功時刻を下限とする。接続先の `instance_uuid` が変わったら、開いている関係を閉じて記録をやり直す。通常の観測では差分だけを開閉し、管理対象も変化した行だけ更新する。テンプレートの VM は収集対象から外す。属性の読み取りに失敗した関係と、未接続の VM・ホストのデータストアおよびネットワークの関係は、両端が見える間は持ち越す。書き込みに失敗した観測はロールバックし、失敗の状態を別のトランザクションで記録する。vCenter を削除すると関連する 4 表の行も消える。

関係が変わった時刻と記録の時刻には、収集間隔と読み取り時間の分だけずれがあり得る。ファイルベースの復元で `instance_uuid` も戻る場合は、同じ接続先として収集を続ける。

影響範囲と収集状態のルートは `api/routes/inventory.py` にあり、応答の形は `api/schemas/inventory.py` で定義する。`services/inventory_impact.py` は指定時刻の関係と前後の観測を読み、影響範囲の状態、一覧、期間内の変化を組み立てる。

### 6.2 インシデントの LLM の文と、プレビューの一時保存

Issue #555 の PR C1 で、表 2 つ（移行 `a555c1b2c3d4`）と、期限切れの一時保存を消すジョブを足した。PR C2 で、生成した文の一覧・1 件・削除の API と、保存の関数を足した。PR D1 で、プレビューの API と設定を足した。PR D2b で、生成の API を足した。PR F1 で、生成した文を経過へ写す API を足した。正本は [計画書](../plans/2026-12-08-llm-investigation-summary.md) の 4 章・5.1・5.1.1・5.2・5.4・5.5 である。

- **`incident_llm_texts`（`IncidentLlmText`）:** 1 回の生成につき 1 行。`sqlite_autoincrement` で ID を使い回さない。索引は `(incident_id, generated_at)` と `(generated_at, id)`（チャットのタブの一覧のページ送り）。`incident_id` だけの索引は、前者が先頭の列で兼ねるので作らない。
- **`incident_llm_previews`（`IncidentLlmPreview`）:** `(owner_key, incident_id)` の一意の制約 `uq_incident_llm_previews_owner_incident` で、利用者とインシデントの組ごとに 1 行。`owner_key` は `principal_owner_key` の値（`String(512)`）。索引は `incident_id` と `expires_at`。`input_summary` はプレビューで作る「何をもとに作ったか」の要約で、生成のときに `incident_llm_texts` へそのまま写す。欄は、区画ごとの件数（`sections`）、匿名化の区分ごとの件数、外した区画の数（`omitted_sections`）、トークンの上限で切り詰めた件数（`token_trimmed`）、写しだけで作ったか（`copies_only`）、読めなかった保存の結果の数（`unreadable_saved_results`）、期間を切ったか（`period_clipped`）、外した vCenter と対象の数（`vcenters_dropped`・`targets_dropped`）。名前と本文は入れない。
- **時刻の列:** 2 つの表の時刻の列は `UtcAwareDateTime`（`db/utc_datetime.py`）で、保存と条件の値を UTC にそろえ、読み出しも UTC の tz 付きで返す。SQLite は tz 付きの値をその地域の壁時計の時刻のまま tz の無い文字列で保存して比べるため、日本時間の値を入れると 9 時間ずれる。tz の無い値は `ValueError`（`StatementError` に包まれる）で断る。DDL は `DateTime(timezone=True)` のまま。ほかの表には広げていない。
- **共通:** `kind`（`investigation_summary`・`incident_summary_draft`・`report_draft`）と `target_scope`（`all`・`linked`）に検査制約を付ける。値の一覧は `db/models.py` の `INCIDENT_LLM_KINDS`・`INCIDENT_LLM_TARGET_SCOPES`。`incident_id` は `ON DELETE CASCADE` で、インシデントの削除（admin の削除、`purge_old_incidents`）で一緒に消える。
- **JSON の列:** 必須の JSON の列（`body`・`evidence`・`input_summary`・`payload`・`reverse_map`・`refs`）は `JSON(none_as_null=True)` にした。既定の `JSON` は Python の `None` を JSON の `null` として保存し、NOT NULL を素通りするため。`None` を渡すと `IntegrityError` になる。
- **期限切れの削除:** `services/incident_llm_previews.py` に、期限 `PREVIEW_TTL`（15 分）、間隔 `PREVIEW_PURGE_INTERVAL_SECONDS`（60 秒）、`purge_expired_llm_previews(session, now=...)`（`expires_at <= now` を全利用者の分だけ消す。コミットは呼び出し元）と、`purge_expired_llm_previews_committed()`（専用の短いセッションで消してコミットする。SAVEPOINT は使わない）を置く。後者は、プレビューと生成の要求で、その要求のセッションが書き込みを始める前に呼ぶ（書き込みのセッションの中で呼ぶと、ファイルの SQLite では書き込みのロックを 30 秒待って失敗する）。失敗しても例外の型の名前だけを警告に残して 0 を返し、要求を落とさない。`CancelledError` はそのまま伝える。`now` は tz 付きの値だけを受け付ける（tz の無い値は `ValueError`）。
- **消した行の名残:** 消すのは行で、原文は SQLite のファイルの空き領域と起動時の移行の前のバックアップに残りうる（PostgreSQL では VACUUM まで）。`secure_delete` は使わない（同じ原文はほかの表にもともと平文で入っていて、全表の削除を重くするため）。
- **ジョブ:** `jobs/scheduler.py` の `purge_llm_previews` を、`purge_retention` とは別に 60 秒ごと・起動直後に登録する（`max_instances=1`、`coalesce`）。停止で取り消されると削除はロールバックされ、次の実行で消える。`SCHEDULER_ENABLED=false` ではジョブが動かないので、要求のたびの削除に頼る。
- **API（PR C2）:** `api/routes/incident_llm_texts.py`。どれも `/api` の下。
  - `GET /incidents/{id}/llm-texts`（viewer）: インシデントの文の要点を新しい順（`generated_at`、同じなら `id` の降順）に、保存の上限の 200 件まで返す（`{"items": [...]}`）。要点は `id`・`incident_id`・`kind`・`target_scope`・`period_from`・`period_to`・`generated_by`・`generated_at`・`input_sha256`。インシデントが無ければ 404。
  - `GET /incidents/{id}/llm-texts/{text_id}`（viewer）: 1 件。要点に `body`・`evidence`・`provider`・`model`・`estimated_input_tokens`・`output_chars` を足して返す。ほかのインシデントの文の id、無い id、整数の範囲の外の id は 404。
  - `DELETE /incidents/{id}/llm-texts/{text_id}`（admin）: 行ごと消して 204。インシデントの行をロックしてから消し、確定してから監査 `incident.llm_text.delete`（`username`・`user_id`・`ip`・`incident_id`・`text_id`・`kind`）を残す。本文・根拠・件名・生成した人の名前は記録しない。404 のときは記録しない。インシデントの `updated_at` と `revision` は変えない（生成と同じ）。
  - `GET /incident-llm-texts?cursor=&limit=`（operator。チャットのタブ）: インシデントをまたいで要点を新しい順に返し、`incident_title` と `incident_status` を足す（`{"items": [...], "next_cursor": ...}`）。`limit` は 1〜100（既定 50）。カーソルは前のページの最後の行の `(generated_at, id)` を URL に使える base64 の JSON にしたもので、索引 `ix_incident_llm_texts_generated_at_id` で引く。続きの条件は行の値の比べ方 `(generated_at, id) < (時刻, id)`（`tuple_`）で書く。`or_` で分けて書くと SQLite が索引を範囲で引かず全体を読む。読めないカーソル（壊れた base64・JSON、型の違い、真偽、int4 の外の id、読めない時刻、UTC に直すと範囲を外れる時刻、512 字を超える値）は 422。送っている間に足された行（より新しい時刻）は続きのページに出ず、消された行は飛ばす。
  - `input_summary` は、どの応答にも出さない。`input_sha256`（送った材料の正規化した JSON の SHA-256。材料そのものではない）は要点に入れる（PR E2a-0）。生成の応答が届かなかったとき、画面が送ったプレビューの指紋と同じ文だけを探すため。
- **保存（PR C2）:** `services/incident_llm_texts.py` の `save_llm_text(session, row)`。生成の処理（PR D2b）だけが呼ぶ。`lock_incident` でインシデントの行をロックしてから件数を数え、`MAX_LLM_TEXTS_PER_INCIDENT`（200）に達していれば `LlmTextLimitReached`（符号 `incident_llm_text_limit`）、インシデントが無ければ `IncidentNotFound` を送出する（生成の処理は、保存の時点の上限を符号 `incident_llm_text_limit_after_generate` にして返す）。最初の文が書き込みなので、並行の保存は PostgreSQL では行のロック、SQLite では書き込みのロックで直列になり、SAVEPOINT は使わない。生成の前のロックしない確かめには `count_llm_texts` を使う。`flush` は `db/redacted_errors.py` の `without_values` で包む。DB に拒まれたときは、同じ種類の例外を、元の例外の型の名前と制約の名前だけの文で作り直し、連鎖を切って送出する。PostgreSQL は違反の文の `DETAIL` に行の値を入れるので、`exc.hide_parameters = True` だけでは本文・根拠・入力の指紋が残る。
- **プレビュー（PR D1）:** `POST /incidents/{id}/llm-texts/preview`（operator）。本文は `kind` と `target_scope`（`all`・`linked`。既定 `all`。ほかの欄は 422）。`INCIDENT_LLM_SUMMARY_ENABLED` が偽なら 404、LLM が未設定なら 503（`X-VEA-Error-Code: llm_not_configured`。PR E2a-0）、`LLM_ANONYMIZATION_ENABLED` が偽なら 409（`llm_anonymization_disabled`）を返す（`require_llm_summary`）。認証のセッションを確定させてから `services/incident_llm_preview.py` の `create_preview` を呼ぶ。`create_preview` は、期限切れの一時保存を消して確定させ（失敗しても続ける）、短いセッションでインシデントの写しを読み、期間（開始、無ければ最も古い写し、から、解決、無ければ今まで。90 日で切る）と区画（`all` は vCenter ごとに 3 つまで、`linked` は vCenter と moid の組ごとに 5 つまで）を決め、区画ごとに `build_incident_timeline_view` を呼び、`services/llm/incident_llm_material.py` の分類表で送る構造を組む。`LLM_CHAT_MAX_INPUT_TOKENS` を超えるときは区画を後ろから外し、別の短いセッションで一時保存の行を upsert する（`without_values` で包む）。応答の `payload` は保存した値と同じで、`input_sha256` は `canonical_payload_json` の SHA-256。`token_map` はトークンと原文の組（画面だけに出す）。応答の選んだ・選ばなかった vCenter（`vcenters`・`vcenters_dropped`）は `all` のときだけ、対象（`targets`・`targets_dropped`）と対象を特定できない写しの数（`unidentified_copies`）は `linked` のときだけ返し、もう一方は空と 0 にする（範囲で変わるのはタイムラインの区画だけで、写しはどちらでも材料に入る）。応答の `server_time` は応答を作ったときのサーバーの時刻で、画面は `expires_at` との差で残り時間を数える（端末の時計のずれを除く。`Date` の見出しは秒の精度で、手前のプロキシが付け直すことがあるので使わない。PR E2a-0）。区画が行数の上限（422）なら省いて `omitted_sections` に出し、混雑（503）は全体を 503 にする。集計の枠の取り合いの 503 には `X-VEA-Error-Code: aggregation_busy` と `Retry-After` が付き（`incident_timeline_view.py` の `timeline_aggregation_slot`。`/view`・資料の出力・ログのパターン・アラームの手掛かりの 503 も同じ。PR E2a-0）、LLM が未設定の 503（`llm_not_configured`）と見分けられる。画面はこの符号の 503 だけ、プレビューの作成を 1 回やり直す（PR E2b）。期間が決まらなければ 409（`incident_llm_period_unknown`）、`linked` で対象が無ければ 409（`incident_llm_no_targets`）。外部へは送らない。写しの数が同じ vCenter・対象は名前の順に並べる。1 の確かめは依存関係で、本文の検査より前に行う。書き込みの前にインシデントが消されたら 404。タイムラインの表示と同じレート制限の枠（`incident_timeline_view`）で数える。`LOG_LEVEL` にかかわらず、DB のドライバのロガーは SQL とパラメータを出さない（`logging_config.py` の `DB_DRIVER_LOGGERS`）。
- **生成（PR D2b）:** `POST /incidents/{id}/llm-texts`（operator）。本文は `preview_id`（UUID）と `input_sha256`（小文字の 16 進 64 桁）だけで、ほかのキーは 422。確かめる順と 404・503・409（`llm_anonymization_disabled`）はプレビューと同じ（`_llm_summary_gate`）。処理は `services/incident_llm_generate.py` の `generate_llm_text`。
  1. 期限切れの一時保存を消して確定させる（失敗しても続ける）。
  2. 同じ利用者（`principal_owner_key`）の生成は、このプロセスで同時に 1 件まで（`MAX_CONCURRENT_PER_OWNER`）。超えたら待たずに 429。プロセスの中で数えるので、複数のワーカーでは利用者ごとの上限がワーカーの数の倍になる。全体の同時実行と 1 日の件数の上限は無い（計画書 8.3）。
  3. 読むだけの短いセッションで、保存の上限と入力の上限を確かめる（消費しない）。続けて、条件（id・インシデント・利用者・期限・`input_sha256`）を付けた `DELETE ... RETURNING` で一時保存を 1 回だけ取り出して確定させる。送る材料は消した行から返った値だけで、正規化した JSON のハッシュが `input_sha256` と一致することを送る直前に確かめる。並行の要求は、PostgreSQL では行のロック、SQLite では書き込みのロックで直列になり、後の側は 409 になる。
  4. LLM を呼ぶ間は DB のセッションもトランザクションも持たない（ルートは認証のセッションを先に確定させる）。時間切れはチャットのプロファイルの `timeout_seconds`（`GET /config` の `incident_llm_summary_timeout_seconds`）。copilot_cli では、終わったらセッションのデータを `delete_session` で消す。
  5. 出力を検証して元の名前に戻し（`services/llm/incident_llm_output.py`）、短いセッションで `save_llm_text` で保存する。確定してから監査 `incident.llm_text.generate`（`username`・`user_id`・`ip`・`incident_id`・`kind`・`target_scope`・`input_sha256`・`sections`・`provider`・`model`・`sentences`）。断ったときと失敗したときは `incident.llm_text.generate_failed`（`reason` は符号か例外の型の名前、取り消しは `cancelled`）。
  - 成功は 201 で、1 件の取得の形に `dropped_sentences`（出力の項目のうち保存しなかった数。根拠の誤り・名残・空・重複・区画の上限を超えた分。保存はしない）を足して返す。
  - 断る・失敗の応答は、`FAILURE_MESSAGES` の決まった文と `X-VEA-Error-Code` の符号だけ: 409 `preview_expired`（期限切れ・使用済み・ほかの利用者やインシデントのプレビュー・`input_sha256` の食い違い）、409 `incident_llm_text_limit`（保存の上限の 200 件。LLM を呼ぶ前で、一時保存は消費していないので、古い文を消せば同じプレビューで送れる）、409 `incident_llm_text_limit_after_generate`（保存の時点で上限に達した。一時保存を消費して LLM も呼んだ後なので、プレビューから作り直す。PR E2a-0 で前と分けた）、409 `incident_llm_input_too_large`（プレビューの後に `LLM_CHAT_MAX_INPUT_TOKENS` を下げた）、429 `incident_llm_generate_busy`（同じ利用者の生成が実行中）、504 `incident_llm_timeout`、502 `incident_llm_failed`（LLM の呼び出しの失敗）、502 `incident_llm_invalid_output`（読めない出力）、422 `incident_llm_no_grounded_text`（根拠の行を示せる文が無い。「問題が無かった」という意味ではない）、404 `incident_gone`（生成の間にインシデントが削除された）、500 `incident_llm_generate_error`（想定外の失敗。保存の時点の DB の失敗など）。LLM を呼んだ後の失敗では一時保存は戻らないので、プレビューからやり直す。
  - 利用者が切断しても LLM への要求は止めず、返った文を保存する（`asyncio.shield`）。アプリの停止で取り消されたときは何も保存せず、監査は `reason=cancelled`。
  - レート制限はチャットと同じ枠（`chat`、60 秒）を分け合う（`main.py` の `_RATE_LIMITED_PATTERNS`）。
  - ログ・監査・例外の文・応答に、材料・対応表・LLM の出力・API キーを出さない。例外は型の名前だけを残す。`LOG_LEVEL` にかかわらず、LLM のクライアントのロガー（`openai`・`httpx`・`httpcore`・`urllib3`・`langsmith`・`langchain`・`langchain_core`・`langchain_openai`・`langchain_google_genai`・`google_genai`・`google`・`copilot`）は INFO に固定する（`logging_config.py` の `LLM_CLIENT_LOGGERS`）。openai のライブラリは DEBUG で要求の本文を出すため。
- **経過への写し（PR F1）:** 既存の `POST /incidents/{id}/entries`（operator）の本文に、任意の `llm_text_id`（整数）を足した。
  - 指定すると、同じインシデントの文があることを確かめ、`kind: "llm"` の行として保存する。省くか `null` なら、今までどおり `kind: "note"`。印はサーバーが付け、`llm_text_id` を添えない限り付かない。id は JSON の整数だけを受け、`true`・`"1"`・`1.0` は 422。`body` は利用者が編集した後の文で、そのまま保存する（生成した文との一致は確かめない）。上限の 4,000 字を超えると 422 で、切らない。
  - 文が無い、削除済み、ほかのインシデントの文、整数の範囲の外の id は 404（`X-VEA-Error-Code: incident_llm_text_not_found`）。インシデントが無いときの 404 には符号を付けない。
  - 件数の上限（1,000 件。409 `incident_entry_limit`）は、`note` と `llm` を合わせて数える（`services/incidents.py` の `NOTE_KINDS`）。同じ文を何度写しても、そのたびに 1 行できる。
  - 行には元の文の id を残さず、応答にも出さない。どの文から写したかは、確定の後に残す監査 `incident.llm_text.copy`（`username`・`user_id`・`ip`・`incident_id`・`text_id`・`entry_id`・`kind`。本文は記録しない）でだけたどれる。元の文を削除しても、写した行は残る。
  - DB への書き込みの失敗（500）では、例外の文とログに本文を出さない（`without_values`。普通のメモも同じ）。
  - 写しの本文は、もう一度 LLM に送らない。生成の材料には、メモと同じく、行の種類・時刻・書いた人のトークンだけが入る。
  - `INCIDENT_LLM_SUMMARY_ENABLED` に関係なく使える（保存済みの文を写すだけで、LLM を呼ばない）。
  - 要約欄への写しには専用の API が無い。画面が文を入力欄に入れ、既存の `PATCH /incidents/{id}` で保存する。
- **設定（PR D1、既定は PR F3 で真にした）:** `INCIDENT_LLM_SUMMARY_ENABLED`（既定 `true`）。`false` にするとプレビューと生成が 404 になり、保存した文の一覧・1 件・削除・経過への写しは使える。LLM の設定はチャットのプロファイルを使うので、`LLM_DIGEST_*` だけを設定した環境でも使える（`services/llm/llm_profile.py`）。運用での影響は [運用ガイドの 4.4](../operations/backend-operations.md#44-インシデントの-llm-の要約既定で有効)。`GET /config` に `incident_llm_summary_enabled`・`incident_llm_summary_available`（有効・LLM が設定済み・匿名化が有効）・`incident_llm_summary_timeout_seconds`（チャットのプロファイルの時間切れ）を足した。
- **カーソル:** `encode_cursor`・`decode_cursor`・`InvalidCursor` は `services/page_cursor.py` に移した（対象の状態の API のモジュールからも同じものを import する）。状態の表を読むモジュールを import しないためである。
- **テスト:** `tests/test_incident_llm_preview_canaries.py`（本物の組み立てで目印が送る構造に出ないこと、送る文字列の形、DB のドライバのログ）、`tests/test_incident_llm_preview_api.py`（プレビューの権限・断る応答・区画・期間・一時保存・並行・削除の失敗・送る値と画面の値の一致）、`tests/test_incident_llm_previews_purge.py`（期限の境界、0 件、多数、取り消し、制約、連鎖の削除）、`tests/test_scheduler_job_options.py`（登録と間隔）、`tests/test_db_session_migrations.py` の `test_incident_llm_tables_migration_round_trip`（移行の上げ下げ。形は `__table__` から作って比べる。PostgreSQL でも CI の auth-postgres で流れる）。`tests/test_incident_llm_texts_api.py`（ロールごとの権限、一覧の並びとページ送り、壊れたカーソル、上限の境界と並行、削除と監査、連鎖の削除、経過への写し。並行の保存と写しは SQLite と PostgreSQL）。`tests/test_incident_llm_generate_api.py`（生成の送るもの・保存・1 回だけの消費と割り込みと行のロック・断る応答・失敗・切断・同時実行・すべてのロガーと監査に材料と出力が出ないこと）、`tests/test_incident_llm_generate_real_client.py`（127.0.0.1 の偽の OpenAI 互換サーバーで本物のクライアントの経路を通し、DEBUG のロガーのレベルでもログに材料と出力が出ないこと）。`tests/test_storage_nfs_not_exported.py` で、通知・調査資料の出力・チャット・ダイジェストなどの守る側の入口から、この 2 つのモジュールに import で届かないことを固定する。

### 6.3 アラートの発火時の材料の行

Issue #577 の PR D で、表 `alert_evidence_captures`（`AlertEvidenceCapture`、移行 `a577d1b2c3d4`）と、発火のときに軽い行を作る処理を足した。材料を集めるジョブは後続の PR E1 で足す。正本は [計画書](../plans/2026-12-10-detection-history-and-evidence.md) の 4 章と、PR D の「PR D で決めたこと」である。

- **有効にする条件:** ルールの `config.capture_evidence` が `True` そのもののときだけ（既定はオフ）。PR E1c から、ルールの API（作成・変更・読み込み）で有効にできる。設定の画面は次の PR（F）で足す。
- **受け付け（PR E1c）:** `api/schemas/alerts.py` の `validate_alert_rule_config` と `api/routes/alerts.py`。
  - **値:** 3 種類のルールのどれでも真偽だけを受け付ける（どれも今の経路で材料を集められる。種別ごとの `event_score` はタイムラインを対象で絞らない）。`"true"`・`1`・`null` などは 422（集めるのは `True` そのものだけなので、黙って無効にしない）。`false` は送ったとおり保存する。権限は今のルールの編集と同じ admin だけ。
  - **変更（PATCH）:** `config` は今までどおり置き換えだが、`capture_evidence` を含まない `config` では今の値を保つ（`config_update_value`。外すのは明示の `false` だけ）。今の値は更新文の中で読む（更新前に読まない）。保つのは保存した値が JSON の真偽の `true` のときだけで、式は `StoredCaptureEvidence` が方言ごとに組む（SQLite は `json_type(config, '$.capture_evidence') = 'true'`、PostgreSQL は `json_typeof` で真偽かを先に見る。数値の 1・文字列は保たない）。種類ごとの正規化（障害パターンの重複の除去）の `case` と重ねる。今の画面は設定を変えたときだけ `{...rule.config, 変えた項目}` を送るので、もともと外れない。楽観ロック（`revision`）は今のまま。
  - **読み込み（import）:** ファイルを正とする置き換えのまま。欄の無い古い形はオフ（上書きしたルールも外れる）。出力（画面の `buildAlertRulesExportPayload`）は `config` をそのまま書くので、往復で保たれる。
  - **監査:** イベント `alert_rule.capture_evidence`。作成・変更は `capture_evidence` を送ったときに、確定の後で `operation`・`rule_id`・`enabled`（送った値）を残す（今の画面はルールの設定を変えると `capture_evidence` も送るので、切り替えていなくても残る）。読み込みは、ファイルにある名前のルールの前後を比べ、切り替わった数（`enabled`・`disabled`）を残し、応答にも `capture_evidence_enabled`・`capture_evidence_disabled` として返す。材料を集める設定のルールを消したとき（削除の API と、読み込みの消す指定）は `operation=delete` と数（`deleted`）を残す。名前と `config` のほかの値は書かない。
  - **無効に戻した後:** 発火の経路が毎回ルールの設定を読むので、新しい行は作らない。集めている途中の行は最後まで集める（ジョブはルールの設定を読まない。ルールを消しても同じ）。`ALERT_EVIDENCE_MAX_PER_DAY=0` では、発火の経路がルールを読まずに行を作らない。
  - **ルールの写し（移行 `a577f1b2c3d4`）:** 行を作るときに、ルールの種類と作成の時刻を `rule_type`・`rule_created_at` に写す。ジョブは行の `rule_type` で集め（ルールの表を読まない）、ルールと鍵ごとの上限は `rule_id` と `rule_created_at` の組で数える。SQLite の `alert_rules` は `AUTOINCREMENT` でなく、消して作り直すと同じ ID になるため。表の作り直しで `AUTOINCREMENT` を付けなかったのは、起動時の移行が `PRAGMA foreign_keys=ON` のまま動き、`DROP TABLE` がルールを参照する表を連鎖で消すため。
- **表:** 自動のスナップショット 1 件につき 1 行（`uq_alert_evidence_captures_snapshot_id`）。`snapshot_id` は `ON DELETE CASCADE`（スナップショットの保持期間の削除で一緒に消える。インシデントに紐付いたスナップショットは消えないので、材料も残る）、`alert_history_id` は `ON DELETE SET NULL`（通知履歴を消しても材料とインシデントの紐付けは残る）。ORM の relationship は持たない。`capture_status` は `pending`・`partial`・`complete`・`failed`・`skipped` で、検査制約 `ck_alert_evidence_captures_status` を付ける。時刻の列は `UtcAwareDateTime`、`evidence_payload` は `JSON(none_as_null=True)`。索引は `alert_history_id`、`(rule_id, context_key, created_at)`（上限の数え方）、`(capture_status, capture_due_at)`（後続のジョブ）。
- **作る処理:** `services/alerting/notification_outbox.py` の `save_snapshot`。外側のセーブポイントでスナップショットを書いて flush し、材料の行は内側のセーブポイントで作る。材料の行の flush は `db/redacted_errors.py` の `without_values` で包み、失敗はログに例外の型と制約の名前だけを書く（traceback を出さない。SQLAlchemy の文の `[parameters: ...]` に鍵と時刻が入るため）。材料の対象の計算（`alert_evidence_target`）と表示の条件（`IncidentTimelineViewRequest`）の失敗も、材料を集めないだけにして、スナップショット（今までと同じ形）と通知は止めない。
- **対象（計画書 4.6）:** `services/incident_timeline_snapshot.py` の `alert_evidence_target`。`metric_threshold` は指標の対象の vCenter と moid、`event_pattern` は vCenter だけ、ほかは絞らない。スナップショットの `view_request_payload` に、スナップショットと同じ期間・対象・`anchor_time`（発火の時刻）を保存する。
- **上限（計画書 4.5）:** `add_alert_evidence_capture`。作った時刻から 24 時間に、同じルールと鍵で `ALERT_EVIDENCE_MAX_PER_KEY_PER_DAY` 件、全体で `ALERT_EVIDENCE_MAX_PER_DAY` 件まで。超えたら `skipped` の行と理由を残す。数えるのは `pending`・`partial`・`complete` と、材料か保存結果が残る `failed`。
- **集めるジョブ（PR E1a）:** `jobs/scheduler.py` の `collect_alert_evidence`（60 秒ごと、`max_instances=1`）が `services/alert_evidence.py` の `capture_alert_evidence` を呼ぶ。2 段目（タイムラインの結果）は PR E1b で足した。
  - **1 回の実行:** 先に `deadline_at` を過ぎた `pending`・`partial` を読み、当たる行があるときだけ `failed` にする（0 行の UPDATE でも SQLite は書き込みのロックを取るので、空の回は読むだけで終える）。それから `pending` を古い順に 5 件まで集めて `partial` にし、予算が残っていれば、`capture_due_at` + 余裕を過ぎた `partial` を 1 件だけ 2 段目に回す。余裕は `Settings.alert_evidence_second_stage_margin_seconds`（イベントと指標の取り込みの間隔の大きいほう + 60 秒、既定 360 秒）で、後ろの幅のイベントと指標が取り込まれてから集めるためのもの（期間の終わりは `capture_due_at` のまま）。
  - **時間の予算（30 秒）:** 行に取りかかる前にだけ確かめる。行の途中では止めないので、最後の行が予算を越えて続くことがある（1 行は節ごとの短い読み取りと 1 回の書き込み）。予算を越えたら残りの行は次の回に回す。
  - **節:** `running_tasks`（実行中のタスク）・`entity_states`（今の状態）・`state_changes`（状態の変化）・`storage`（マウントの状態だけ。LUN とパスと NFS の接続先は集めない）・`impact`（影響範囲。対象の時点は発火の時刻）・`top_vms`（原因 VM。対象がホストのときだけ）・`alarm_intervals`（アラームの区間。vCenter が分からないときは集めない）・`detection_records`（障害パターンの検知の記録）。節ごとに `collected`・`not_collected`（理由）・`failed`（型の名前）を持つ。vCenter が消えた・対象の種類が分からない（在庫に無い）などは `not_collected` に理由を書く。
  - **今の値:** `running_tasks` と `entity_states` は集めた時点の値なので、`as_of` に集めた時刻を書く。`captured_at` は行ごとに取り、`capture_due_at` を過ぎて集めたときは `late.delay_seconds`（発火からの遅れ）を書く。`schema_version`（今は 1）を最上位に持つ。
  - **状態の変化:** 期間の始まりから集めた時刻までを、画面の API と同じ 1 ページ（新しい順、200 件）だけ読む。切れたときは `truncated` を true にし、`order` に `newest_first` と書く（発火の時刻に近い側を残すのではなく、新しい側を残す）。
  - **検知の記録:** 記録の状態が無いときは理由を書き、記録のジョブ（5 分ごと）のため今の 1 回分がまだ記録されていないことがある、という注記を付ける。
  - **失敗:** 節の失敗はその節だけにとどめる。ただし集めた節が 1 つも無く、失敗した節があるときは、行の失敗として数え（`pending` のまま）、3 回で `failed` にする。数えるのは SQL の `capture_attempts + 1` で、`pending` の行だけ。`database is locked` などの一時的な DB の失敗と、取り消しは数えない。節の読み取りの一時的な失敗は、節に `transient: true` を付けて運び、1 つでもあればその回は保存せず数えずに次の回へ回す。`capture_due_at` を過ぎても続くなら、集めた節があればそれだけで `partial` に進める。集めた節が無いうちは期限まで取り直す。
  - **大きさ:** 8 MiB を超えたら、状態の節から外して `omitted` に名前を書く（実行中のタスクを最後まで残す）。全部外しても超えるなら材料を保存せず、`evidence_payload` に印 `{"schema_version": 1, "too_large": true, "omitted": [全部の節]}` を残す（NULL と見分けるため。`has_material` は False なので上限に数えない。`capture_error` は使わない）。
  - **材料の有無:** `capture_status` が `failed` でも材料が無いとは限らない。有無は `evidence_payload` と節の状態で見る。期限切れのとき、集めた節が残る行は「1 段目の材料は残しています」の文にし、集めた節が無い行は材料（理由だけ）を消して別の文にする（上限に数えない）。
  - **ログ:** 行の ID・ルールの ID・例外の型の名前とその連鎖の型の名前だけを書く。書き込みは `_write` で包む（`without_values` と同じく値を落とすが、その前に一時的な失敗かを見分け、`TransientDatabaseError` にする。作り直した後の文は型の名前だけで、ロックかどうかを読めないため）。一時的と見なすのは、SQLite の `database is locked`・`database is busy` と、PostgreSQL の SQLSTATE `40001`・`40P01`・`55P03`（asyncpg の方言は `DBAPIError` に写し、`orig.sqlstate` に残す）。
  - **2 段目（PR E1b）:** タイムラインを所有者の鍵 `system:alert-evidence` で集め、手動の保存と同じ形・切り詰め・8 MiB の判定（`services/incident_timeline_storage.py`）でスナップショットの `result_payload` に置き、行を `complete` にする。`evidence_payload` には書かない。求めた期間は `[元の from, max(元の to, capture_due_at)]`（秒に切り捨てる。発火の時刻の秒未満で、狭めたかどうかを誤らないため）で、行の `requested_from`・`requested_to`（移行 `a577e1b2c3d4`）に置く。スナップショットの期間・`view_request_payload`・`build_request_payload` は実際に集めた期間にそろえる。行数の上限（422）なら始まりを発火の 30 分前に寄せて 1 段だけ狭め、それでも超えたら `failed`。狭めたかどうかは `requested_from` とスナップショットの `from_time` の食い違いで決まる（文は持たない）。503 と一時的な DB の失敗は数えない。行数の上限・大きさ・条件の不正はすぐ `failed`、そのほかは数えて 3 回で `failed`。状態を条件にした UPDATE で 1 行動いたときだけスナップショットを書く。
  - **`capture_error`:** `failed` と `skipped` の理由だけに使う。`complete` の行では必ず NULL（途中の失敗の文も、`complete` にするときに消す。1 段目が大きすぎたことは `evidence_payload` の印 `too_large` に残る。材料の有無は `evidence_payload` で見る）。3 回目の失敗の文は、1 段目も 2 段目も `failure_text`（材料の有無の文）にそろえる。`failed` の文は材料の有無で分け、材料の無い行は `evidence_payload` を NULL にする。
  - **紐付け:** `services/incidents.py` の `reference_snapshot` は、結果があるか、材料の行が `pending`・`partial`・`complete` か、`evidence_payload` が残っていれば受け付ける。
  - **重複の判定:** 材料の行がある自動の行は、期間で比べない（2 段目で期間が変わるため）。
  - **LLM:** 材料の行のある自動のスナップショットは、インシデントに紐付いていても、インシデントの LLM の材料に入れない（`services/incident_llm_preview.py` の `read_copies`）。結果のあったものの数だけを、プレビューの応答の `excluded_alert_evidence_results` に返す。
  - **出力（PR E2）:** 書式は `services/alert_evidence_report.py`。状態の表を読むモジュール（`services/alert_evidence` など）を import しない（`tests/test_storage_nfs_not_exported.py` の守る側の入口。LLM・チャット・ダイジェスト・通知から届かないことも固定する）。材料の行はルートで読み（`read_evidence_sources`）、値に移してから出力のスレッドに渡す。権限は今の出力と同じ viewer 以上。
    - **タイムラインの出力:** 自動の行も結果があれば出力する。結果の無い行は、材料があっても今までどおり 409（材料はインシデントの出力で出す）。報告書の「条件」の下に「アラートの根拠」（`trigger_evidence` のルール名・鍵〔対象を列に持つ通知では表記と条件〕・状態・発火の時刻・詳細。200 文字でコードスパン）と「発火時の材料」を書き、ZIP に `evidence.json`（行の状態・理由・時刻・求めた期間と集めた期間・`narrowed`・`evidence_payload` そのまま）を入れる。材料の行の無い自動の行は、根拠だけを書く。`evidence_payload` は保存の時点で 8 MiB までなので、ここでは切らない。
    - **インシデントの出力:** 紐付けた自動の行ごとに、報告書の「紐付けたスナップショット」の下に根拠と材料を書き、ZIP の `evidence/<スナップショットの ID>.json` に入れる。ファイルの合計は 8 MiB（`EVIDENCE_LIMIT`）までで、新しい発火から順に入れ、入れなかった ID を報告書と `incident.json` の `alert_evidence`（ID・状態・入れたか・バイト数）に書く。タイムラインの結果は今までどおり入れない。
    - **報告書の文:** 件数と時刻と状態だけを書く。行の状態ごとに文を分ける（`pending` は「まだ材料はありません」、`partial` は「タイムラインはまだ集めています」、`failed` は理由と材料の有無、`skipped` は理由）。`evidence_payload` が NULL（保持期間の掃除）・大きすぎた印・外した節（`omitted`）・節の `not_collected`（理由）・`failed`・`transient`・`late` の遅れ・上限で切った件数（状態の変化は新しい順）・0 件のときの観測や収集の状態・検知の記録の注記を、どれも「何も無かった」と読ませない文にする。実行中のタスクと今の状態は、集めた時点（`as_of`）の値として、発火の時刻と並べて書く。期間は `requested_from` とスナップショットの `from_time` を UTC で比べ、狭めたときは求めた期間と集めた期間の両方を書く。`requested_from` が無い行は「狭めたかは分かりません」と書く。
  - **画面の API（PR F2a）:** どれも viewer 以上で、材料そのもの（`evidence_payload`）は材料を読む API だけが返す。
    - **通知履歴**（`GET /api/alerts/history`）: 行に `evidence_snapshot_id`・`evidence_status`・`evidence_reason`（材料の行の `capture_error`）・`evidence_saved`・`evidence_linkable` を足す。ページの通知の ID で材料の行を 1 本の問い合わせで引き、材料とタイムラインの結果は読まない（残っているかは SQL の `IS NOT NULL`）。通知に結び付いた材料の行が無い行（再通知・回復の行、材料を保存しない設定の発火）は null・false。
    - **スナップショットの一覧と詳細**（`GET /api/incident-timeline/snapshots/manual`・`.../{snapshot_id}`）: 項目に `capture_status`・`capture_error`・`evidence_saved`・`linkable` を足す。一覧はページの ID で 1 本（件数によらず問い合わせの本数は同じ）。
    - **欄の意味:** `evidence_saved` は、保存した材料の行（`evidence_payload`）が残っているか。大きすぎた印（`too_large`）や、どの節も集めていない行でも true なので、「材料がある」の意味では使わない（開いて確かめられる、の意味）。材料があるか（集めた節が 1 つでもあるか。報告書と同じ定義）は、材料を読む API の `has_material` だけが返す。`linkable`・`evidence_linkable` はインシデントに紐付けられるかで、紐付け（`reference_snapshot`）と同じ関数（`services/snapshot_links.py` の `snapshot_linkable`）で決める。結果があるか、材料の行が `pending`・`partial`・`complete` なら true、`failed` は材料の行が残っているときだけ true、`skipped` は false。理由（`capture_error`・`evidence_reason`）は `pending`・`partial` でもやり直し中の直近の失敗が入るので、理由があることを失敗と読まない。
    - **材料を読む**（`GET /api/incident-timeline/snapshots/manual/{snapshot_id}/evidence?time_zone=`）: 材料の行が無ければ 404（`X-VEA-Error-Code: snapshot_evidence_missing`）、`time_zone` が不正なら 422。`lines` は報告書の「発火時の材料」と同じ書式の行（`evidence_lines`。`time_zone` で書き、材料の全体の置き場所は「調査資料の出力（ZIP）」と書く）。形式の約束: 各行は Markdown の箇条書きの 1 行（先頭が `- `）で、値はコードスパンで囲む。画面は安全化した GFM の部品で描き、HTML として挿入しない。表にする `running_tasks`・`entity_states` の節だけを値で返し、形式の版を知らない材料ではどちらも null。ほかに状態・理由・発火と集めた時刻・`timeline_collected`・`narrowed`・`has_result`・`has_material`。結果の無い行（集めている途中・失敗・上限で外した行）も読める。材料の行から読み、タイムラインの結果（`result_payload`）は読まない（行が無いときだけ、スナップショットの ID を引いて 404 を分ける）。材料（`evidence_payload`）は保存の時点で 8 MiB までで、画面は開くたびにこれを丸ごと読む（行と表の節を作るため。応答には表の 2 つの節と行だけを返す）。計画書 4.8 は詳細に足すとしていたが、画面は結果の無い行の詳細を読まず、結果のある行では大きい結果と一緒に読むことになるので、別の API にした。
    - **LLM:** 書式のモジュールは LLM・チャット・ダイジェスト・通知の入口から import で届かない（`tests/test_storage_nfs_not_exported.py`）。画面の API はルートからだけ呼ぶ。
  - **層:** サービスはルートを import しない。実行中のタスクの観測は `services/running_tasks.py`、アラームの区間の読み取りは `services/timeline_context.py` の `read_alarm_intervals` にあり、ルートもこれを使う。
- **保持期間:** スナップショットの保存結果の削除（`purge_old_incident_timeline_snapshot_results`）が、同じ条件の材料の `evidence_payload` も SQL の NULL にする（行と状態は残す）。
- **テスト:** `tests/test_alert_evidence_capture.py`、`tests/test_alert_evidence_job.py`（ジョブ）、`tests/test_alert_evidence_timeline.py`（2 段目と紐付け）、`tests/test_alert_evidence_end_to_end.py`（発火から `complete` まで。SQLite と PostgreSQL）、`tests/test_alert_evidence_job_postgres.py`、`tests/test_alert_evidence_postgres.py`（SET NULL と数え方。PostgreSQL は CI の auth-postgres で流れる）、`tests/test_alert_evidence_rules_api.py`（受け付け・保持・出力と読み込み・監査。SQLite と PostgreSQL）、`tests/test_alert_evidence_api_flow.py`（API で作ったルールの発火から `complete` まで、無効に戻した後、上限、応答とログに材料が出ないこと）、`tests/test_alert_evidence_export.py`（報告書の文を状態と節ごとに、タイムラインとインシデントの出力、合計の上限）、`tests/test_alert_evidence_view_api.py`（画面の API。欄の値、`linkable` と紐付けの一致、問い合わせの本数と読む列。SQLite と PostgreSQL）、`tests/test_incident_llm_preview_canaries.py` の `test_results_of_alert_evidence_snapshots_are_not_sent`（出力に入る材料が LLM の材料に届かないこと）、`tests/test_alerts_api.py` の `test_config_update_keeping_capture_evidence_compiles_for_each_dialect`、`tests/test_db_session_migrations.py` の `test_alert_evidence_captures_migration_round_trip` と `test_alert_evidence_requested_window_migration_round_trip`。

## 7. 関連ドキュメント

- 全体アーキテクチャ: `docs/features/architecture.md`
- 利用開始: `docs/operations/getting-started.md`
- 内部実装ガイド（API層中心）: `docs/development/backend-internals.md`
- 合成イベントで収集を検証する手順は [vcsim へのイベント投稿](backend-internals.md#vcsim-へのイベント投稿)を参照。
- 開発者向けメモ: `docs/development/development.md`
- チャット機能（利用者向け）: `docs/userguide/chat.md` — 概要・補助: `docs/features/chat.md`
- 現状実装の整理: `docs/plans/2026-03-21-vcenter-event-assistant-as-built.md`
