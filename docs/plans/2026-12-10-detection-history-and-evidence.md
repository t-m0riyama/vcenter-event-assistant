# 検知の記録・発火時の材料の保存・調査資料の追加（Issue #574・Issue #577・Issue #578）

最終更新: 2026-12-10（計画の作成。利用者の決定の前）

本書は、次の 3 件を 1 つの計画にまとめる。3 件は、保存した結果を次が使う順に並ぶ（[ロードマップ](2026-12-08-ux-and-feature-roadmap.md) の 69 行）。

- [Issue #574](https://github.com/t-m0riyama/vcenter-event-assistant/issues/574)（TSF-14）: 障害パターンの検知の結果を保存し、同じパターンと対象の再発を数える。
- [Issue #577](https://github.com/t-m0riyama/vcenter-event-assistant/issues/577)（TSF-17）: アラートが発火した時点の調査の材料を、自動で保存する。
- [Issue #578](https://github.com/t-m0riyama/vcenter-event-assistant/issues/578)（TSF-18）: 調査資料に、影響範囲・原因 VM・アラームの区間・診断の結果を加える。

用語。

- **検知**: 障害パターンの判定が返す 1 件（`PatternDetection`）。対象はホスト（`ha-failover` はクラスタ）で、デバイスを主語にするパターンはデバイス ID も持つ。
- **まとまり**: Issue #573 で作った、複数のホストの検知をクラスタかデバイスで 1 件にしたもの（`DetectionGroup`）。
- **検知の記録**: 本書で新しく作る表の 1 行。検知かまとまりの、始まりから終わりまでの 1 回分。
- **発火時の材料**: 本書で自動のスナップショットに足す、発火の前後のタイムラインの結果と、影響範囲・アラーム・タスク・対象の状態。
- **調査資料**: タイムラインの出力（案 10、`services/incident_timeline_export.py`）と、インシデント単位の出力（Issue #548、`services/incident_export.py`）の 2 つを指す。区別するときは「タイムラインの出力」「インシデントの出力」と書く。

コードの場所は `src/vcenter_event_assistant/` を起点に書く。行番号は origin/main のコミット 5106c544 のものである。

## 進捗

| PR | 内容 | 状態 |
|----|------|------|
| — | 本計画書 | 作成（レビュー待ち） |
| A | 検知の記録の表と、記録のジョブ（Issue #574） | 未着手 |
| B | 過去の回数を返す API（Issue #574） | 未着手 |
| C | 過去の回数の画面（Issue #574） | 未着手 |
| D | 発火時の材料の行と、対象のルールの設定（Issue #577） | 未着手 |
| E | 発火時の材料を集めるジョブ（Issue #577） | 未着手 |
| F | 発火時の材料の画面（Issue #577） | 未着手 |
| G | タイムラインの結果と出力に 3 つを足す（Issue #578） | 未着手 |
| H | インシデントの出力に診断の結果を選んで入れる（Issue #578） | 未着手 |

## Context

3 件の Issue にコメントは無い（2026-12-10 に `gh issue view` で確かめた）。受け入れ条件と、本書の節・PR の対応は次のとおり。

| Issue | 受け入れ条件（Issue の本文から） | 節 | PR |
|------|------|------|------|
| Issue #574 | 検知が、元のイベントの保持期間を過ぎた後も参照できる | 3.1・3.2 | A |
| Issue #574 | 検知の結果に、同じパターンと対象の過去の回数と直近の日時が含まれる | 3.5・3.6 | B・C |
| Issue #574 | 同じ検知が評価のたびに重複して保存されない | 3.3 | A |
| Issue #574 | 保持期間（アラームの区間と同じ 90 日を提案） | 3.7・8 章 (a) | A |
| Issue #577 | 対象に設定したアラートが発火すると、その時点の材料が保存される | 4.1〜4.4 | D・E |
| Issue #577 | 元のイベントの保持期間を過ぎた後も参照できる | 4.2・4.7 | E・F |
| Issue #577 | 後から作ったインシデントに紐付けられる | 4.8 | F |
| Issue #577 | 同じアラートが繰り返し発火しても、保存する回数に上限がある | 4.5 | D |
| Issue #577 | 下書きは作らない | 4.10 | — |
| Issue #578 | 対象を絞った調査資料に、その対象の影響範囲が含まれる | 5.1・5.2 | G |
| Issue #578 | 期間に重なるアラームの区間が資料に含まれる | 5.1・5.2 | G |
| Issue #578 | インシデントに紐付いた診断の実行の結果を、資料に含めるかを選べる | 5.4 | H |
| Issue #578 | 8 MiB の上限の扱いを決める | 5.3 | G・H |
| Issue #578 | スナップショットの結果に 4 つを保存する変更 | 5.1（診断の結果だけはスナップショットに入れない） | G |

## 1. 前提（コードで確かめたこと）

### 1.1 障害パターンの検知は保存していない

- 判定は `services/event_patterns/detection.py` の `detect_pattern`（68-97 行）。イベントを `(vcenter_id, entity_moid)` でまとめ、主語がデバイスのパターンはデバイス ID も足す。種類は occurrence（100-111 行、`collapse_seconds` で近い出来事を 1 件にする）・repeat（114-139 行）・sequence（142-168 行）。
- `PatternDetection`（30-45 行）は、パターン・vCenter・moid・名前・種類・`first_utc`・`last_utc`・`event_ids`（イベントの ID の組）・`device_id`・`group_device_id` を持つ。イベントの時刻は持たない。
- 問い合わせは `services/event_patterns/query.py` の `query_event_patterns`（98-123 行）。パターンごとに `occurred_at >= from - within_minutes` から読み（72 行）、10,000 行（`PATTERN_ROW_LIMIT`、24 行）を超えたパターンは判定せず `omitted` に入れる。返すのは `last_utc >= from` の検知（122 行）。
- 呼び出し元は 2 つある。タイムラインの組み立て（`services/incident_timeline_view.py` の `_collect_detected_patterns`、1785-1815 行。表示は 20 件まで、179 行）と、アラートの評価（下の 1.2）。どちらも結果を表に残さない。
- 元のイベントの保持は `event_retention_days`（既定 7 日、`settings.py:124`）。過ぎるとイベントが消え、検知も作れなくなる。
- `events.id` は整数の連番で、`event_ids` はこの値の組である。

### 1.2 アラートの評価は、ルールごとに判定し直す

- `services/alerting/alert_eval.py` の `AlertEvaluator.evaluate_all`（85-124 行）が、有効なルールをそれぞれのセッションで評価する。間隔は `alert_eval_interval_seconds`（既定 60 秒、`settings.py:610`）。ジョブは `jobs/scheduler.py` の 505-512 行で登録し、`_BASE_JOB_OPTIONS` は `coalesce=True`・`max_instances=1`。
- 障害パターンのルールは `services/alerting/alert_eval_event_pattern.py` の `evaluate_event_pattern_rule`（371-451 行）。ルールごとに `query_event_patterns(now - alert_event_eval_lookback_hours, now)`（395-401 行）を呼ぶ。窓の既定は 1 時間（`settings.py:631-639`）。組み込みの 8 パターンを読むので、障害パターンのルールが n 件あると、毎分 8n 本の問い合わせになる。
- まとまりの通知（`grouping: shared`）は `_evaluate_shared`（454-509 行）で、単位ごとの状態は `alert_event_pattern_units`（`db/models.py:1070-1091`）に残す。通知の鍵は `{vc}:@cluster/{moid}:{pattern}`・`{vc}:@device/{id}:{pattern}`（[detection-grouping](2026-12-09-detection-grouping.md) の 4.2）。

### 1.3 発火で作る自動のスナップショット

- `services/alerting/notification_outbox.py` の `enqueue_notification`（147-243 行）は、評価と同じトランザクションで `AlertHistory` と outbox の行を作る。SMTP が未設定のときは、その場で `save_snapshot` を呼ぶ（169-181 行）。outbox の通知には `snapshot_lookback_hours` を入れる（237 行）。
- 配信の `_deliver_one`（280-387 行）は、初回の試行で、別のトランザクションで `save_snapshot` を呼んでから SMTP に進む（309-323 行）。配信は `_delivery_lock` で直列。間隔は 10 秒、1 回 20 件（`settings.py:613-614`）。
- `save_snapshot`（75-101 行）は firing だけを対象にし、`session.begin_nested()` の中で `persist_alert_rule_firing_snapshot` を呼ぶ。例外はログに残して握りつぶす。
- `services/incident_timeline_snapshot.py` の `persist_alert_rule_firing_snapshot`（49-107 行）は、`snapshot_kind="auto"` の行を作る。期間は `fired_at - alert_snapshot_lookback_hours` から通知の時刻まで（`build_alert_rule_snapshot_build_request`、33-46 行。前の幅の既定は 2 時間、1〜168、`settings.py:625-630`）。根拠（`trigger_evidence`）は `trigger_type`・`rule_id`・`rule_name`・`context_key`・`state`・`fired_at_utc`・`details`。**結果（`result_payload`）は保存しない。** kind・from・to・timestamp・`trigger_id` が同じ行があれば作らない。`trigger_id` は `alert_rule_{rule_id}_{slug}`（24-30 行、128 文字まで）。
- 表は `IncidentTimelineManualSnapshot`（`db/models.py:1160-1182`）。列は id（UUID）・`from_time`・`to_time`・`timestamp_utc`・`operator_note`・`build_request_payload`・`snapshot_kind`・`trigger_id`・`trigger_evidence`・`graph_context`・`view_request_payload`・`result_payload`・`created_at`。vCenter・通知履歴への外部キーは無い。
- 通知履歴 `AlertHistory`（1094-1137 行）も vCenter への外部キーを持たない。`resource_label`（まとまりの表記）を持つ。

### 1.4 スナップショットの API と、自動の行の出力

- `api/routes/incident_timeline.py`: 結果の上限は 8 MiB（`MAX_SNAPSHOT_RESULT_BYTES`、61-65 行）。手動の保存（233-297 行）は、超えると 413。詳細の文字は 2,000 文字で切る（`_truncate_details_for_storage`、68-81 行）。一覧（300-323 行）は `result_payload` を読まずに `has_result` を返す。
- 保存したスナップショットの出力 `_generate_saved_export`（360 行〜）は `result = _result_for_response(row) if row.snapshot_kind == "manual" else None` で、**自動の行は結果があっても 409 `snapshot_result_missing` になる。**
- 画面の `frontend/src/panels/timeline/TimelineSnapshotSection.tsx` は、`has_result` が真の行にだけ出力の操作を出す（110 行）。
- インシデントとの紐付けは `IncidentSnapshot`（`db/models.py:1358-1373`、スナップショットを消すと消える）。API は `POST /api/incidents/{id}/snapshots`（`api/routes/incidents.py:338-343`、operator 以上）と、作成時の `snapshot_ids`（229-262 行）。

### 1.5 保持期間の削除

- `jobs/scheduler.py` の `purge_retention`（152-211 行）が、`purge_interval_hours`（既定 6、`settings.py:119`）ごとに表ごとの削除を順に呼ぶ。PostgreSQL では advisory lock（`PURGE_RETENTION_LOCK_KEY`）で直列にする。通知履歴は、スナップショットより先に消す。
- `services/ingestion.py`: 通知履歴は `notified_at` で 90 日（334-344 行、`settings.py:139`）。アラームの区間は閉じたものを `ended_at` で 90 日（347-359 行、`settings.py:144`）。スナップショットは `created_at` で 90 日、インシデントに紐付いていないものだけ（`_SNAPSHOT_IS_UNLINKED`、388-405 行、`settings.py:167`）。結果だけを早く消す設定もある（408-429 行、`incident_timeline_snapshot_result_retention_days`、既定 0 = 消さない、`settings.py:175`）。
- ほかの既定: ログ 7 日（129 行）、ログのパターン 90 日（130 行）、メトリクス 7 日（134 行）、状態の変化 30 日（`inventory_state_retention_days`、90 行）、ストレージの対応 30 日（102 行）、インシデント 90 日（162 行）。
- SQLite は `PRAGMA foreign_keys=ON`（`db/session.py:22-36`）。vCenter を消す API（`api/routes/vcenters.py:135-144`）は `session.delete(vc)` で、外部キーの CASCADE に頼る。

### 1.6 タイムラインの集計の枠

- `services/incident_timeline_view.py` の `timeline_aggregation_slot`（860-880 行）は、全体の同時数（`context_aggregation_concurrency`、既定 4）と所有者ごとの数（既定 1）で枠を取る。空きが無ければ 503。行の上限は `context_aggregation_max_rows`（既定 100,000、`settings.py:307-335`）。
- `build_incident_timeline_view(session, body, *, owner_key)`（883 行〜）が結果を作る。要求は `IncidentTimelineViewRequest`（`api/schemas/incident_timeline_view.py:49-98`、項目の既定 500・上限 1,000）。

### 1.7 調査資料の出力

- タイムラインの出力 `generate_investigation_export`（`services/incident_timeline_export.py:761-811`）は、report.md・items.csv・overview.csv・result.json・conditions.json の ZIP を作る。今の表示の出力だけ、8 MiB を超えると `ExportResultTooLarge` で 413。報告書の見出しは 条件・メモ・概要・ハイライト・注目すべき出来事（`_report`、608-646 行）。
- インシデントの出力 `generate_incident_export`（`services/incident_export.py:315-340`）は、Markdown か ZIP（report.md・incident.json・events.csv・alerts.csv・logs.csv）。表は 100 件まで（`TABLE_LIMIT`、37 行）。**バイト数の上限は無い。** 診断の実行は `DIAGNOSTIC_RUN_FIELDS`（45-57 行）の項目だけを書き、出力（stdout・stderr）・コマンドライン・接続先は入れない。スナップショットの節は「スナップショットの結果は入れていません」と書く（`_snapshots`、203-218 行）。同時に作る数は `incident_export_slot`（`api/investigation_export.py:47`）で抑え、タイムラインの集計の枠は取らない（`api/routes/incidents.py:191-220`）。
- 診断の実行の結果（`IncidentDiagnosticRun`、`db/models.py:1226-1256`）は stdout 64 KiB・stderr 16 KiB まで（[diagnostics](2026-11-25-diagnostics.md) の 331 行）、1 件のインシデントに 100 件まで（同 189 行）。

### 1.8 足す 3 つの材料の読み方

- 影響範囲: `services/inventory_impact.py` の `get_inventory_impact(session, settings, *, vcenter_id, moid, at, from_time, to_time)`（445-489 行）。1 グループ 200 件まで（`_LIMIT`、34 行）。LUN のグループは API のルート（`api/routes/inventory.py:81-118`）で `add_impact_luns` が足し、「LLM と調査資料の出力に渡らないように」本体からは読まない。
- 原因 VM: `services/top_vms.py` の `get_top_vms`。API は `GET /api/inventory/top-vms`（`api/routes/inventory.py:121-142`、既定 5 台・上限 20 台）。ホストが対象のときだけ意味がある。
- アラームの区間: `GET /api/alarms/history`（`api/routes/alarms.py` の 278 行〜）。重なりの条件は `triggered_at < to` かつ `last_seen_at >= from`。1 ページずつ返す。
- 実行中のタスク: `VCenterTaskSnapshot`（`db/models.py:132-146`）。vCenter ごとに最新の一覧だけを持つ（`items`・`truncated`・`dropped_count`、500 件まで）。過去の時点の一覧は残らない。
- 対象の状態: Issue #564・Issue #561 の状態（`GET /api/inventory/entity-states`、`api/routes/inventory.py:178-210`。要素はキーごとに 1,000 件まで）と、Issue #562 のストレージのマウント・パス。状態の変化は 30 日、ストレージの対応は 30 日で消える。

### 1.9 画面の場所

- 通知履歴: `frontend/src/panels/alerts/AlertHistoryPanel.tsx`。列は 日時・ルール名・レベル・状態・対象・結果・操作（328-334 行）。操作の列（393-421 行）に、解消・「タイムラインで見る」（`TimelineLink`）・インシデントの操作（`AlertIncidentActions`）・削除がある。
- タイムラインの検知のカード: `frontend/src/panels/timeline/TimelineHighlights.tsx` の `DetectedPatternItem`（195 行〜）と、まとまりの `DetectedPatternGroupItem`（341 行〜）。カードには、題・レベル・対象・vCenter・件数・デバイス・時刻・「説明」の開閉がある（228-244 行）。
- 対象の詳細画面: `frontend/src/panels/entity/entitySections.tsx` の `ENTITY_SECTIONS`（85-113 行）。区画は アラームとアラート・直近のイベントと構成の差分・主なメトリクス・関係する対象・紐付いている過去のインシデント・現在の状態 の順。moid だけで引ける区画は `historySection`（いつも出す）。

### 1.10 マイグレーション

- 先頭は `alembic/versions/a573a1b2c3d4_add_alert_event_pattern_units.py`（親は `g553a1b2c3d4`）。テスト `tests/test_db_session_migrations.py` は、適用後の版が `get_alembic_head()` と一致することを見る。`get_alembic_head`（`db/alembic_runner.py:33-44`）は、先頭が 1 つでなければ `RuntimeError` を出す。
- 既存の表への列の追加は `op.batch_alter_table` を使う前例がある（`alembic/versions/f562a1b2c3d4_add_inventory_datastore_devices.py:36-43`）。この前例が足した列は外部キーを持たない。既存の表に外部キーつきの列を足した前例は、今回は見つけていない。

## 2. 既存の計画書が範囲外・後続とした箇所

| 計画書 | 箇所 | 書いてあること | 本書での扱い |
|------|------|------|------|
| [event-patterns](2026-11-23-event-patterns.md) | 367 行 | 判定が重ければ、判定の結果を保存する表を作る（後続） | 3 章で作る |
| 同 | 380 行（範囲外） | 検知の結果を保存する表と、検知の一覧の画面 | 3 章。一覧の画面は対象の詳細画面の区画にし、全体の一覧の画面は作らない（9 章） |
| [detection-grouping](2026-12-09-detection-grouping.md) | 3.1・3.8・9 章 | 結果は保存しない。検知の保存は Issue #574 で扱う。まとまりだけを保存すると検知と食い違う | 検知とまとまりの両方を記録する（3.1） |
| [impact-map](2026-11-23-impact-map.md) | 246・357 行 | 保存したスナップショットを開くと、関係（7 日）が消えていて `not_recorded` になることが多い | 影響範囲を結果に保存する（5.1） |
| [noisy-vms](2026-12-03-noisy-vms.md) | 229・276 行 | 調査資料の出力とスナップショットへの保存は範囲外 | 5.1 で保存する |
| [alarm-history-running-tasks](2026-12-01-alarm-history-running-tasks.md) | 249 行 | 保存したスナップショットを開いたときは、区間を表から引き直し、「別途取得」と分かる表示を付ける | 結果に保存した区間があればそれを出し、無い古い結果だけ今の動きで引き直す（5.2） |
| 同 | 379 行（範囲外） | スナップショット・調査資料にアラームの区間や実行中のタスクを写すこと。写す範囲と大きさの上限を決めてから行う | 5.3 で上限を決める。実行中のタスクは発火時の材料だけに入れる（4.2） |
| [investigation-export](2026-11-24-investigation-export.md) | 7 章（303-310 行） | 影響範囲を資料に含めること。自動のスナップショットにも結果を残すこと（アラートの評価の負荷と合わせて決める）。結果を残したら根拠（`trigger_evidence`）も報告書に書く | 4 章・5 章。根拠は 4.9 で報告書に書く |
| [diagnostics](2026-11-25-diagnostics.md) | 10 章（509-520 行）・11 章（529 行） | 出力（IP・WWN・利用者名を含みうる）は、チャットにも案 10 の出力にも入れない。インシデントの出力にも入れない | 既定は入れないまま、選んだときだけインシデントの出力に入れる（5.4）。決定を変えるので 8 章 (e)・(k) |
| [incident-records](2026-11-25-incident-records.md) | 429 行（範囲外） | アラートの発火でインシデントを自動で作ること | 本書でも作らない。材料の保存まで（4.10） |

## 3. Issue #574: 検知の記録

### 3.1 何を記録するか

- 記録の単位は「検知の単位」と「まとまり」の 2 種類にする。検知の単位はホスト（`ha-failover` はクラスタ）ごとの検知で、デバイスが主語のパターンはデバイス ID も鍵に入れる。まとまりは Issue #573 の `group_detections` の結果で、クラスタかデバイスが鍵になる。
- 両方を残すのは、対象の詳細画面（ホスト）では単位の回数を、タイムラインのまとまりのカードではまとまりの回数を出すためである。まとまりだけを残すと、ホストごとの回数が出せない（detection-grouping の 3.8 の懸念）。
- 記録は「1 回分の続き」を 1 行にする。同じ鍵の検知が、前の行の終わりから時間の幅以内に始まれば、同じ行を延ばす（3.3）。

### 3.2 表の形

新しい表 `event_pattern_detection_records`（名前は実装で変えてよい）。

| 列 | 型 | 説明 |
|----|----|------|
| `id` | 整数の連番 | |
| `vcenter_id` | UUID、`vcenters.id` への外部キー、`ondelete="CASCADE"` | vCenter を消すと記録も消える（3.9） |
| `pattern_id` | 文字列（64） | 組み込みのパターンの ID |
| `unit_kind` | 文字列（16） | `entity`（検知の単位）・`cluster`・`device`（まとまり） |
| `subject_key` | 文字列（256）、NOT NULL | `entity` は moid、`cluster` はクラスタの moid、`device` はデバイス ID（小文字） |
| `device_key` | 文字列（256）、NOT NULL、既定 `''` | `entity` でデバイスが主語のパターンだけデバイス ID。ほかは `''` |
| `entity_type` | 文字列（64）、NULL 可 | `HostSystem`・`ClusterComputeResource` など |
| `name_snapshot` | 文字列（512）、NULL 可 | 記録した時点の対象の名前（3.8） |
| `first_utc`・`last_utc` | 時刻 | 1 回分の始まりと終わり |
| `event_count` | 整数 | 1 回分に数えたイベントの数 |
| `max_event_id` | 整数 | 数えたイベントの ID の最大（3.3 で、次に数えるイベントを決める） |
| `samples` | JSON | 根拠のイベントの見本。最初の 5 件と最後の 5 件の、ID・時刻・種別・本文の抜粋（200 文字）。イベントが消えた後に何が起きたかを示す |
| `members` | JSON、NULL 可 | まとまりだけ。ホストの台数と、moid・名前の見本（20 台まで） |
| `created_at`・`updated_at` | 時刻 | |

- 一意の制約: `(vcenter_id, pattern_id, unit_kind, subject_key, device_key, first_utc)`。SQLite も PostgreSQL も、一意の制約は NULL どうしを別の値として扱う。鍵の列に NULL を入れないよう、`device_key` は `''` を番兵にし、`subject_key` は NOT NULL にする。
- 索引: `(vcenter_id, subject_key, last_utc)`（対象の詳細画面）、`(pattern_id, last_utc)`（一覧）、`(last_utc)`（保持期間の削除）。
- 1 行の大きさの見積もり: 見本 10 件 × 約 300 バイト + 列で、約 4 KB。まとまりは見本の 20 台を足して約 6 KB。

### 3.3 重複を防ぐ規則と、続いている検知の更新

記録のジョブ（3.4）は、毎回、窓の中の検知をすべて読み直す。同じ検知を重ねて記録しないよう、次の規則で行を更新する。

1. 鍵 `(vcenter_id, pattern_id, unit_kind, subject_key, device_key)` が同じで、`last_utc` が最も新しい行を読む。
2. 新しい検知の `first_utc` が、その行の `last_utc + 幅` 以下なら、同じ 1 回分とみなして行を延ばす。幅は、occurrence は `collapse_seconds`、repeat と sequence は `within_minutes`。`last_utc` は大きいほうにする。`first_utc` は変えない（一意の制約の列のため）。
3. 件数は、検知の `event_ids` のうち `max_event_id` より大きい ID の数を足し、`max_event_id` を更新する。イベントの ID は取り込みの順に増えるので、遅れて届いたイベントも 1 回だけ数える。
4. 2 に当たらなければ、新しい行を作る。
5. 根拠の見本は、最初の 5 件を保ち、最後の 5 件を入れ替える。

- 規則 2 の「延ばす」は一意の制約では表せない。正しさは、記録のジョブを同時に 1 つしか動かさないことで保つ。APScheduler の `max_instances=1` と、PostgreSQL の advisory lock（新しい鍵。複数のプロセスで動かすときのため。`purge_retention` と同じ作り）である。一意の制約は、規則 4 の挿入が重なったときの安全網にする（重なったら、その鍵だけ次の回に回す）。
- 限界: 窓より前に始まった続きの検知は、窓の中の部分だけで判定される。repeat で回数の閾値に届かない部分は検知されず、行が延びないことがある。組み込みのパターンの `within_minutes` は最大 60 分（`services/event_patterns/definitions.py` の 59・93・132 行）。窓を 2 時間（3.4）にし、その 2 倍を取ることで減らす。窓を設定で 60 分以下にしたときは、起動時に警告する。

### 3.4 記録のジョブ

- 新しいジョブ `record_event_pattern_detections` を `jobs/scheduler.py` に足す。間隔は 300 秒（設定 `detection_record_interval_seconds`、0 で止める）。窓は `[now - 2 時間, now]`（設定 `detection_record_window_minutes`、既定 120）。
- 1 回の流れ: `query_event_patterns(window)`（全 vCenter、全パターン）→ `group_detections` → 3.3 の規則で書く。1 つのトランザクションで書く。
- 10,000 行を超えて `omitted` になったパターンは、その回は記録しない。警告をログに残す。
- 負荷と、アラートの評価との二重の計算:
  - 評価は、障害パターンのルールが n 件のとき、毎分 8n 本の問い合わせを読む（1.2）。窓は 1 時間。
  - 記録は、5 分ごとに 8 本。窓は 2 時間。ルールが 1 件でもあれば、記録の読みは評価より少ない。
  - 二重の計算を避ける方法として、評価が記録の表を読む案がある。採らない。評価の遅れが最大 5 分（記録の間隔）増え、通知の時期が変わるからである。評価は今のまま毎分判定し、記録は独立に動かす。これは 8 章 (h) で決めてもらう。
  - ルールが 1 件も無くても記録する（Issue #574 の「ルールが無くても定期的に評価」）。

### 3.5 過去の回数と直近の日時を返す API

- タイムラインの応答の検知（`_detected_pattern_item`、`services/incident_timeline_view.py:1702-1719`）とまとまりに、省略できる項目 `history` を足す。中身は `{count, last_first_utc, last_last_utc, window_days}`。数えるのは、同じ鍵の記録のうち、今の検知と重ならない（`last_utc < 今の検知の first_utc`）行の数と、そのうち最も新しい行の時刻。`window_days` は保持期間。既定は None にして、保存済みの結果も読めるようにする。
- 引き方: 表示する 20 件の鍵をまとめて 1 本で引く（N+1 にしない）。
- 一覧の API `GET /api/event-patterns/history?vcenter_id=&entity_moid=&pattern=&from=&to=&cursor=`（viewer 以上）。対象の詳細画面が使う。並びは `last_utc` の新しい順、1 ページ 50 件。`entity_moid` を渡したときは、`unit_kind=entity` の `subject_key` と、その対象を含むまとまり（`members` の見本）ではなく、`entity` の行だけを返す。まとまりは見本が 20 台までで、漏れるからである。
- 通知の本文（`details`）に過去の回数を足すかは 8 章 (g)。推す案は足さない（評価が記録の表を読むことになり、3.4 の独立が崩れるため）。

### 3.6 画面

- **タイムラインの検知のカード**（`DetectedPatternItem`・`DetectedPatternGroupItem`）: 件数の行（234-238 行の「対象・vCenter・N 件」）の下に、`history.count > 0` のときだけ「過去 90 日に N 回（直近 YYYY-MM-DD HH:mm）」の 1 行を足す。0 件なら「過去 90 日で初めて」と出す。`history` が None（保存済みの古い結果）なら出さない。
- **対象の詳細画面**: `ENTITY_SECTIONS` の「直近のイベントと構成の差分」の次に、区画「過去の障害パターンの検知」を足す。`historySection`（いつも出す）。表の列は パターン・始まり〜終わり・件数・デバイス。行から、その期間のタイムラインを開くリンクを付ける（イベントが消えていれば、タイムラインには出ない。区画の説明の文に「イベントは 7 日で消えます。記録は 90 日残ります」と書く。日数は設定から出す）。
- 全体の一覧の画面は作らない（9 章）。

### 3.7 保持期間

- 設定 `detection_record_retention_days`、既定 90（8 章 (a)）。0 で消さない。`last_utc` で消す。
- `services/ingestion.py` に `purge_old_detection_records` を足し、`purge_retention` のアラームの区間の次に呼ぶ。
- 増え方の見積もり: 記録は検知が起きたときだけ増える。1 日 100 回分の検知（ホスト 50 台の環境で、各ホストが 1 日 2 回）で 90 日に 9,000 行、約 36 MB。

### 3.8 匿名化と名前の変更

- 数えるのは moid（とデバイス ID）。名前を変えても回数は続く。
- 表示の名前は、今のインベントリの名前を先に使い、無ければ `name_snapshot`、それも無ければ moid にする（原因 VM の計画書と同じ順）。
- 記録を LLM に渡す経路は作らない（9 章）。渡すときは moid を含むので、PR #356 の匿名化を通す。

### 3.9 vCenter の削除

- `vcenter_id` の外部キーを CASCADE にし、vCenter を消すと記録も消える。ほかの収集の表（アラームの区間など）と同じである。

## 4. Issue #577: 発火時の材料

### 4.1 方針

- 今の自動のスナップショットの行に、材料を足す。新しい表は作らない。インシデントとの紐付け（`IncidentSnapshot`）、保持期間の削除、スナップショットの一覧と出力が、そのまま使えるからである。
- 発火の経路では軽い行（材料は空、状態は pending）だけを作る。重い集計は、別のジョブでする。これで「材料の収集が失敗しても通知は出る」を構造で保つ。

### 4.2 保存する材料と大きさ

| 材料 | 置き場所 | 中身 | 1 件の上限 |
|------|------|------|------|
| 前後のタイムラインの結果 | `result_payload`（今の手動の結果と同じ形） | `build_incident_timeline_view` の結果。対象は通知の対象（4.6）に絞る | 8 MiB と 2,000 文字の切り詰め（1.4 と同じ） |
| 影響範囲 | `result_payload` の中（5.1 の `impact`） | `get_inventory_impact` の結果。LUN のグループは入れない | 1 グループ 200 件 |
| 原因 VM | 同（5.1 の `top_vms`） | 対象がホストのとき、上位 5 台 | 5 台 |
| アラームの区間 | 同（5.1 の `alarm_intervals`） | 期間に重なる区間 | 200 件（5.3） |
| 実行中のタスク | `evidence_payload` | 対象の vCenter の最新の一覧（収集の時刻も） | 500 件 |
| 対象の状態 | `evidence_payload` | Issue #564・Issue #561 の現在の状態と、期間の状態の変化。Issue #562 のマウントとパス（パスの記録が有効なときだけ） | 状態は要素がキーごとに 1,000 件、変化は 500 件、マウントとパスは 500 件 |
| 検知の記録 | `evidence_payload` | 障害パターンのルールのとき、その鍵の記録の ID と過去の回数（3.5） | 1 件 |

- 影響範囲・原因 VM・アラームの区間は、Issue #578 で手動の結果にも入れる 3 つと同じ形にし、作る関数を共通にする（5.5）。
- 実行中のタスクと対象の状態は「今の値」しか残らない（1.8）。発火の直後に集めないと、後からは取れない。
- 1 件の大きさの見積もり: タイムラインの結果は、項目 500 件で約 1〜2 MB（上限 8 MiB）。`evidence_payload` は、タスク 500 件 × 約 1 KB で約 0.5 MB、状態は約 0.5 MB で、合わせて約 1 MB が普通の最大。`evidence_payload` にも 8 MiB の上限を置き、超えたら対象の状態から先に外し、外したことを `evidence_payload.omitted` に書く。
- DB の増え方の最悪: 1 件 9 MiB × 回数の上限（4.5 の推す案で、ルールと鍵ごとに 1 日 3 回）× 対象のルールの数。対象のルールが 5 件、鍵が各 10 個で毎日上限まで発火すると、1 日 150 件 × 9 MiB で約 1.3 GB、90 日で約 120 GB になる。最悪を抑えるため、全体の上限（設定 `alert_evidence_max_per_day`、既定 50 件）を置き、超えた発火は軽い行の状態を `skipped`（理由は上限）にする。上限をかけた後の最悪は、1 日 50 件 × 9 MiB で約 450 MB、90 日で約 40 GB である。1 件の大きさは測っていない（11 章）。1 件が 2 MB なら、上限まで発火し続けても 90 日で約 9 GB になる。

### 4.3 保存の時点と状態

自動のスナップショットの行に、次の列を足す（マイグレーションが要る）。

| 列 | 説明 |
|----|------|
| `alert_history_id` | 通知履歴への外部キー、`ondelete="SET NULL"`、NULL 可 |
| `capture_status` | NULL（材料を集めない行と、手動の行）・`pending`・`partial`・`complete`・`failed`・`skipped` |
| `capture_due_at` | タイムラインを集める時刻（`fired_at + 後ろの幅`） |
| `capture_attempts` | 集めた回数 |
| `capture_error` | 最後の失敗の要約（500 文字まで） |
| `evidence_payload` | JSON、NULL 可（4.2） |
| `rule_id`・`context_key` | 4.5 の数え方のため。外部キーは付けない（ルールを消しても行は残す） |

- `alert_history_id` を CASCADE にしないのは、`purge_retention` が通知履歴（90 日）をスナップショットより先に消すからである。CASCADE だと、インシデントに紐付いた材料まで消える。外部キーを付けないと、消えた通知の ID が残る。SET NULL なら、通知履歴が消えても材料と、インシデントとの紐付けは残る。通知履歴の要点は `trigger_evidence` に写っている。
- 流れ:
  1. **発火の経路（今の 2 か所）**: `enqueue_notification`（SMTP が未設定のとき）と `_deliver_one` の初回が、今と同じく `save_snapshot` を呼ぶ。対象のルール（4.6）なら、行を `capture_status=pending` で作り、`alert_history_id` と `capture_due_at` を入れる。ここでは集計しない。`begin_nested` の中なので、失敗しても通知の登録と配信は続く（今と同じ）。
  2. **すぐに集めるもの**: 新しいジョブ `capture_alert_evidence`（60 秒ごと）が、`pending` の行を古い順に 5 件まで読み、影響範囲・アラームの区間・実行中のタスク・対象の状態・検知の記録を集めて `evidence_payload` に書き、`partial` にする。
  3. **後で集めるもの**: `capture_due_at` を過ぎた `partial` の行について、タイムラインの結果を集めて `result_payload` に書き、`complete` にする。`to_time` は `capture_due_at` に書き換える。
  4. **失敗**: 例外は行ごとに捕まえて `capture_error` に書き、`capture_attempts` を増やす。3 回で `failed` にして止める。`failed` でも、集め終えた部分は残す。
- ジョブは評価のトランザクションの外、配信とも別のジョブで動く。配信の `_delivery_lock` も取らない。だから材料の収集が遅くても、通知は遅れない。
- タイムラインの集計の枠: ジョブは所有者の鍵 `system:alert-evidence` で、1 つだけ枠を取る。空きが無ければ（503 にあたる）、その回は集めずに次の回に回す（`capture_attempts` は増やさない）。全体の枠（既定 4）を利用者と取り合わないよう、1 回に 1 件ずつ集計する。
- 2 段にする理由: 発火の時点では、後ろの幅のイベントがまだ無い。今の自動の行も、期間の終わりは通知の時刻である（1.3）。一方、実行中のタスクと状態は今の値しか無いので、待つと失われる。

### 4.4 評価の負荷

- 評価そのものは変えない。発火の経路で増えるのは、軽い行の 1 回の挿入だけ。
- 集計は 60 秒ごとに最大 5 件。1 件のタイムラインの集計は、手動でタイムラインを開くのと同じ重さである。

### 4.5 繰り返しの発火の上限

- 今の重複の判定（kind・from・to・timestamp・`trigger_id`）は、発火のたびに timestamp が変わるので上限にならない（1.3）。
- 新しい規則: 同じルールと `context_key` の材料は、24 時間の窓で 3 件まで（設定 `alert_evidence_max_per_key_per_day`）。超えた発火は、行を `capture_status=skipped` で作り、`capture_error` に「上限」と書く（発火があったことは残す）。数えるために、スナップショットの行に `rule_id`（整数、NULL 可、外部キーは付けない）と `context_key`（文字列、NULL 可）の列を足し、`(rule_id, context_key, created_at)` で数える。`trigger_evidence` の JSON の中は、SQLite と PostgreSQL で書き方が分かれるので引かない。`trigger_id` は鍵が長いとハッシュで切るので（`services/incident_timeline_snapshot.py:24-30`）、数える鍵には使わない。4.3 の表の列は、この 2 つを足して 8 つになる。
- 全体の上限（4.2 の 50 件/日）も同じ形で数える。
- 数える鍵（ルールと鍵ごとか、ルールだけか）と回数は 8 章 (f)。

### 4.6 対象のアラートの絞り方

- ルールの `config` に `capture_evidence`（真偽）を足す。ルールの編集の画面に「発火時の調査の材料を保存する」のチェックを足す。
- 既定の値は 8 章 (b)。推す案は、新しいルールも既存のルールも「オフ」。利用者が選んだルールだけ集める。オンを既定にすると、上の容量の見積もりが全ルールにかかるからである。
- 材料の対象は通知の対象である。`metric_threshold` は指標の対象（`services/alert_history_read.py` の `_target`、77-107 行）。`event_pattern` のホストの鍵はそのホスト、まとまりの鍵（`@cluster/…`・`@device/…`）は、タイムラインは対象で絞らずにクラスタかデバイスの全体、影響範囲はクラスタのとき、そのクラスタ。対象が解けない行は、タイムラインは対象で絞らず、影響範囲は集めない。

### 4.7 保持期間

- 今のスナップショットの規則のまま、`created_at` で 90 日、インシデントに紐付いたものは消さない（1.5）。新しい設定は作らない（8 章 (c)）。
- `incident_timeline_snapshot_result_retention_days` が 0 でないとき、`result_payload` は早く消える。`evidence_payload` も同じ設定で消す（`purge_old_incident_timeline_snapshot_results` で、2 つの列を NULL にする）。
- スナップショットと通知履歴は vCenter への外部キーを持たない（1.3）。vCenter を消しても材料は残る。今の自動の行と同じ扱いである。

### 4.8 通知履歴から開く画面と、インシデントへの紐付け

- API: 通知履歴の一覧の行に `evidence_snapshot_id` と `evidence_status`（`capture_status`）を足す。1 ページ（最大 200 件）の ID で 1 本の問い合わせで引く。
- **通知履歴**（`AlertHistoryPanel.tsx`）: 操作の列の「タイムラインで見る」の次に、「発火時の材料」のボタンを足す。材料の行が無い行には出さない。`pending`・`partial` のときは「集めています」と出して押せなくする。`skipped`・`failed` のときは理由を title に出す。押すと、タイムラインのタブを、そのスナップショットを選んだ状態で開く（`TimelineSnapshotSection` の選択と同じ）。
- **スナップショットの区画**（`TimelineSnapshotSection.tsx`）: 自動の行に「材料あり」「集めています」などの印を足す。行を選んだときに、`evidence_payload` の実行中のタスクと対象の状態を、結果の下に「発火時の状態」として出す。今の値として引き直さない。
- 紐付け: 既存の `POST /api/incidents/{id}/snapshots` と、インシデントの作成の `snapshot_ids` を使う。通知履歴の「インシデントを作る」（`AlertIncidentActions`）は、材料の行があればその ID を `snapshot_ids` に入れる。紐付けたスナップショットは保持期間で消えない。

### 4.9 出力

- `_generate_saved_export`（1.4）の `snapshot_kind == "manual"` の条件を外し、自動の行も結果があれば出力できるようにする。結果が無い行は今と同じく 409。
- 自動の行の報告書には、「条件」の節の下に「アラートの根拠」の節を足し、`trigger_evidence` のルール名・鍵・発火の時刻・詳細を書く（investigation-export の 7 章の約束）。セルは無害化の規則（200 文字、コードスパン）に従う。
- `evidence_payload` は ZIP に `evidence.json` として入れる。報告書には件数だけを書く。

### 4.10 範囲の線引き

- インシデントの下書きは作らない。インシデントは人が作る（incident-records の 429 行）。

## 5. Issue #578: 調査資料の追加

### 5.1 タイムラインの結果に足す 3 つ

`IncidentTimelineViewResponse`（`api/schemas/incident_timeline_view.py:499-519`）に、省略できる項目を足す。既定は None にし、保存済みの結果も読めるようにする。

| 項目 | 入れる条件 | 中身 |
|------|------|------|
| `impact` | 要求で対象（`entity_moid`）を絞ったとき | `get_inventory_impact` の結果（対象の時点は期間の終わり）。LUN のグループは入れない |
| `top_vms` | 対象がホストのとき | `get_top_vms` の上位 5 台と、ホストの指標の最大値 |
| `alarm_intervals` | いつも（対象を絞ったときはその対象だけ） | 期間に重なるアラームの区間。重大を先、発生の新しい順 |

- 4 つ目の診断の結果は、スナップショット（期間の単位）ではなくインシデントに属するので、タイムラインの結果には入れない。インシデントの出力に入れる（5.4）。
- 集めるのはタイムラインを開いたときではなく、保存するとき（手動の保存と、発火時の材料）と出力するときだけにする。要求に `include_context`（真偽、既定 false）を足し、画面の保存と出力の操作だけが真で送る。タイムラインの自動更新の重さを変えないためである。
- 手動の保存は今、画面が持っている結果を送る（233-297 行）。`include_context` で集めた結果を送るよう、保存の前に 1 回、真で問い合わせる。

### 5.2 画面と報告書

- タイムラインの出力の報告書（`_report`）の「ハイライト」の次に、節「影響範囲」「原因の候補の VM」「期間のアラーム」を足す。表は 20 行まで、超えたら「全 N 件のうち 20 件。全件は result.json」と書く（インシデントの出力の `TABLE_LIMIT` の書き方に合わせる）。
- 保存したスナップショットを開いたとき、結果に `alarm_intervals` があればそれを「保存した時点の区間」として出す。無い古い結果は、今の動き（表から引き直し、「別途取得」と出す。alarm-history の 249 行）のまま。影響範囲と原因 VM も同じ分け方にする（`TimelineImpactSection.tsx`・`TimelineTopVmsSection.tsx`）。

### 5.3 8 MiB の上限

- 足す 3 つに、節ごとの件数の上限を置く。影響範囲は 1 グループ 200 件（今の上限）、原因 VM は 5 台、アラームの区間は 200 件。切ったら、節に `total` と `truncated` を入れ、画面と報告書に「全 N 件のうち M 件」と出す。
- それでも 8 MiB を超えるとき、足した節を外す順は アラームの区間 → 原因 VM → 影響範囲。外したら `omitted_sections` に名前を入れ、報告書の該当の節に「大きさの上限のため入れていません」と書く。
- 足した 3 つを全部外しても超えるときは、今と同じ扱い（手動の保存は 413、今の表示の出力は 413）。つまり、今まで通った要求は通り続ける。テストで確かめる（6 章）。
- 発火時の材料の `evidence_payload` も同じ考えで 8 MiB に収める（4.2）。

### 5.4 診断の結果を含めるかを選ぶ

- 入れる先は、インシデントの出力（`GET /api/incidents/{id}/export`）にする（8 章 (k)）。診断の実行はインシデントに属し、タイムラインの出力は期間の単位だからである。
- 問い合わせの引数 `include_diagnostic_output`（真偽、既定 false）を足す。既定は今のまま（出力・コマンドライン・接続先は入れない）。真のときだけ、実行ごとの stdout と stderr を入れる。
  - Markdown: 診断の節の各実行の下に、コードブロックで先頭 4 KiB ずつ。切ったら「先頭 4 KiB。全文は ZIP の diagnostics/」と書く。
  - ZIP: `diagnostics/{実行の番号}-stdout.txt`・`-stderr.txt` を全文（保存の上限の 64 KiB・16 KiB まで）。
  - 全体の上限: 出力の合計を 4 MiB までにする。100 件 × 80 KiB で約 7.8 MiB になりうるので、新しい順に入れ、超えた分は「上限のため入れていません」と一覧に書く。
- 画面: インシデントの詳細の「調査資料を出力」の操作の横に、チェック「診断の出力を含める（IP・WWN・利用者名を含むことがあります）」を足す。既定はオフ。operator 以上だけに出す（8 章 (l)）。
- これは診断の計画書の 10 章の決定（出力は出力に入れない）を変える。既定 false で、選んだときだけ入れる形にする。チャット（LLM）には今も渡さない。

### 5.5 Issue #577 の材料との共通化

- 影響範囲・原因 VM・アラームの区間を集める関数を、新しいサービス（例 `services/timeline_context.py`）に 1 つ置く。入力は `(session, settings, vcenter_id, entity_moid, entity_type, from, to)`、出力は 5.1 の 3 項目と、5.3 の切り方を当てた結果。
- 手動の保存・出力（Issue #578）と、発火時の材料（Issue #577 の PR E）の両方がこれを呼ぶ。PR G を PR E より先にすると、PR E は呼ぶだけになる（7 章の順）。

## 6. テスト

テストは SQLite で書く。CI の PostgreSQL のジョブ（`.github/workflows/ci.yml` の `auth-postgres`、237 行〜）は今 `tests/test_auth_postgres.py` だけを流す。PostgreSQL で確かめるものは次の 4 つ。1 つ目は SQLite には無い仕組みで、残りの 3 つは SQLite のテストに加えて PostgreSQL でも流す。推す案は、PR A と PR D で、これらを新しいテストのファイル（例 `tests/test_detection_history_postgres.py`）に書き、同じジョブで流すことである（8 章 (n)）。

- 記録のジョブが advisory lock を取れないとき、その回を飛ばす（PR A）。
- 一意の制約の衝突（同じ鍵と `first_utc` の挿入が重なる）で、その鍵だけ次の回に回す（PR A）。
- 通知履歴を消したときの `alert_history_id` の SET NULL（PR D）。
- 4.5 の数え方の問い合わせ（PR D）。

- **重複しない保存（PR A）**: 同じ窓を 2 回記録しても行は 1 つで件数も同じ。窓をずらして続きの検知を記録すると、同じ行が延び、件数は増えたイベントの分だけ増える。幅より離れた検知は別の行になる。遅れて届いたイベント（時刻は古く ID は新しい）を 1 回だけ数える。`device_key` が空の行と、デバイスのある行が別に数えられる。まとまり（cluster・device）と単位が別に記録される。`omitted` のパターンは記録しない。
- **直列（PR A）**: PostgreSQL で、advisory lock を取れないときにその回を飛ばす。
- **保持期間（PR A・D）**: `last_utc` が 90 日より前の記録が消え、新しいものは残る。0 で消えない。vCenter を消すと記録も消える。通知履歴を消しても、材料の行と `IncidentSnapshot` の紐付けが残り、`alert_history_id` は NULL になる。インシデントに紐付いた材料は 90 日を過ぎても残る。
- **過去の回数（PR B）**: タイムラインの検知とまとまりに `history` が付き、今の検知と重なる記録は数えない。20 件の鍵を 1 本の問い合わせで引く（問い合わせの数を数える）。`history` の無い保存済みの JSON が読める。一覧の API の並び、ページ、viewer の権限。
- **失敗しても通知が出る（PR D・E）**: 材料の収集が例外を出しても、outbox の行が作られ、配信され、通知履歴に残る。SMTP が未設定の経路と、配信の初回の経路の両方で確かめる。軽い行の作成が失敗しても通知は出る。
- **2 段の収集（PR E）**: `pending` → `partial` → `complete` の移り。`capture_due_at` の前はタイムラインを集めない。3 回の失敗で `failed`、集めた部分は残る。集計の枠が空いていないときは回数を増やさず次の回に回す。対象のルールでなければ行を `pending` にしない。
- **上限（PR D）**: 同じルールと鍵の 4 回目の発火が `skipped` になる。24 時間を過ぎると、また集める。全体の上限。
- **出力（PR E）**: 自動の行の結果を出力でき、報告書にアラートの根拠の節が出る。結果の無い自動の行は 409。
- **8 MiB（PR G）**: 足した節の件数の上限と `total`。大きな影響範囲で外す順のとおりに外れ、`omitted_sections` と報告書の注記が出る。足した節を外せば収まる要求が、今と同じく保存・出力できる（退行しない）。足した節が無くても超える要求は、今と同じ 413。
- **診断の結果（PR H）**: 既定では出力が入らない（今のテストのまま）。真で、Markdown に先頭 4 KiB、ZIP に全文が入る。合計 4 MiB の上限と注記。viewer は真にできない（403 か無視。PR H で決める）。
- **画面（PR C・F・G・H）**: Vitest で、カードの 1 行（0 回・N 回・None）、詳細画面の区画、通知履歴のボタンの状態ごとの出し分け、チェックの既定。E2E は通知履歴から材料を開く流れを 1 本足す。

## 7. PR の分け方

- 1 つの PR はコードとテストで 1,000 行ほどまで。各 PR は単独でマージでき、テストが通る。
- 順は A → B → C（Issue #574）、G（Issue #578 の共通の関数）→ D → E → F（Issue #577）、H（Issue #578 の診断）。H は A〜G と独立で、いつでも出せる。ロードマップの順（Issue #574 → Issue #577 → Issue #578）と違い、G を D より前に置くのは、5.5 の共通の関数を先に作るためである。
- マイグレーションは PR A と PR D にある。並行する Issue #555 も足す予定なので、**親（`down_revision`）は着手のときに、その時点の先頭に付け替える**。今の先頭は `a573a1b2c3d4`（1.10）。

### PR A: 検知の記録の表と、記録のジョブ（約 900 行）

- 触るファイル: `db/models.py`、`alembic/versions/`（新規）、`services/event_patterns/history.py`（新規。3.3 の規則）、`jobs/scheduler.py`（ジョブと削除の呼び出し）、`services/ingestion.py`（`purge_old_detection_records`）、`settings.py`（間隔・窓・保持の 3 つ）、`docs/operations/`（設定の説明）、テスト。
- マイグレーション: あり（表の作成）。
- 主なテスト: 6 章の「重複しない保存」「直列」「保持期間」の記録の分。

### PR B: 過去の回数を返す API（約 600 行）

- 触るファイル: `services/incident_timeline_view.py`（`_detected_pattern_item` とまとまりに `history`）、`api/schemas/incident_timeline_view.py`、`api/routes/event_patterns.py`（一覧の API。無ければ新規）、`services/event_patterns/history.py`（読み取り）、テスト。
- マイグレーション: なし。
- 主なテスト: 6 章の「過去の回数」。

### PR C: 過去の回数の画面（約 600 行）

- 触るファイル: `frontend/src/panels/timeline/TimelineHighlights.tsx`、`frontend/src/panels/entity/entitySections.tsx`、新しい区画 `frontend/src/panels/entity/EntityDetectionHistorySection.tsx`、API の型、Vitest。
- マイグレーション: なし。
- 主なテスト: カードの 1 行の出し分け、区画の表とページ、明暗のテーマ。

### PR G: タイムラインの結果と出力に 3 つを足す（約 950 行）

- 触るファイル: `services/timeline_context.py`（新規。5.5）、`api/schemas/incident_timeline_view.py`（`include_context` と 3 項目）、`services/incident_timeline_view.py`、`services/incident_timeline_export.py`（節と外す順）、`api/routes/incident_timeline.py`（手動の保存）、画面の `TimelineSnapshotSection.tsx`・`TimelineImpactSection.tsx`・`TimelineTopVmsSection.tsx`・`AlarmClueCards.tsx` まわり（保存した値と引き直しの出し分け）、テスト。
- マイグレーション: なし（結果の JSON に項目を足すだけ）。
- 主なテスト: 6 章の「8 MiB」と、保存した値の表示。
- 行数が 1,000 行を超えそうなら、画面の出し分けを PR G2 に分ける。

### PR D: 発火時の材料の行と、対象のルールの設定（約 700 行）

- 触るファイル: `db/models.py`（スナップショットに 8 列。4.3・4.5）、`alembic/versions/`（新規）、`services/incident_timeline_snapshot.py`（`pending` の行と上限）、`services/alerting/notification_outbox.py`（`alert_history_id` を渡す）、ルールの `config` の検証、`settings.py`（2 つの上限）、`services/ingestion.py`（`evidence_payload` の削除）、テスト。
- マイグレーション: あり（列の追加）。`alert_history_id` は外部キーつきなので、`op.batch_alter_table` で足し、SQLite でも外部キー（SET NULL）が作られることをテストで確かめる（1.10）。索引は 2 つ足す。`alert_history_id`（4.8 の通知履歴からの引き当て）と、`(rule_id, context_key, created_at)`（4.5 の数え方）。
- 主なテスト: 6 章の「失敗しても通知が出る」（軽い行の分）「上限」「保持期間」の材料の分。

### PR E: 発火時の材料を集めるジョブ（約 900 行）

- 触るファイル: `services/alert_evidence.py`（新規。2 段の収集）、`jobs/scheduler.py`、`services/timeline_context.py` を呼ぶ、`api/routes/incident_timeline.py`（409 の条件と `evidence.json`）、`services/incident_timeline_export.py`（アラートの根拠の節）、テスト。
- マイグレーション: なし。
- 主なテスト: 6 章の「2 段の収集」「失敗しても通知が出る」（収集の分）「出力」。

### PR F: 発火時の材料の画面（約 700 行）

- 触るファイル: 通知履歴の API（`evidence_snapshot_id`・`evidence_status`）、`frontend/src/panels/alerts/AlertHistoryPanel.tsx`、`AlertIncidentActions`（`snapshot_ids`）、`TimelineSnapshotSection.tsx`（印と「発火時の状態」）、ルールの編集の画面（チェック）、Vitest、E2E 1 本。
- マイグレーション: なし。
- 主なテスト: 6 章の「画面」の材料の分。利用者ガイドの画面写真が変わる箇所は、この PR で撮り直す。

### PR H: インシデントの出力に診断の結果を選んで入れる（約 500 行）

- 触るファイル: `services/incident_export.py`、`api/routes/incidents.py`（引数と権限）、インシデントの詳細画面の出力の操作、`docs/plans/2026-11-25-diagnostics.md`（10 章に決定の変更を追記）、テスト。
- マイグレーション: なし。
- 主なテスト: 6 章の「診断の結果」。

## 8. 利用者に決めてもらうこと

設計は「推す案」で書いた。決定が推す案と違えば、「選ぶと何が変わるか」の箇所を直す。

| # | 論点 | 選択肢 | 推す案と理由 | 選ぶと何が変わるか |
|---|------|------|------|------|
| (a) | Issue #574 の記録の保持期間 | 30 日・90 日・180 日・無期限（0） | 90 日。Issue の案で、アラームの区間・通知履歴と同じ。見積もりは 90 日で約 36 MB（3.7） | `detection_record_retention_days` の既定だけ |
| (b) | Issue #577 の対象のアラートの範囲と既定 | ① ルールごとのチェック（既定オフ）② ルールごとのチェック（既定は critical のルールだけオン）③ 重大度で一律（critical 以上）④ すべて | ①。容量の最悪（4.2）を利用者が選んだルールだけにかけるため | ② はマイグレーションで既存の critical のルールの `config` を書き換える。③・④ はチェックを作らず、`alert_level` か全件で判定する（4.6） |
| (c) | Issue #577 の材料の保持期間 | ① 今のスナップショットと同じ 90 日（紐付いたものは残す）② 材料だけ別の設定（例 30 日）にする | ①。新しい設定を増やさず、インシデントに紐付けたものは今と同じく残る | ② は `purge_old_incident_timeline_snapshot_results` に、材料の行だけの日数を足す（4.7） |
| (d) | 前後の時間の幅 | 前: 今の `alert_snapshot_lookback_hours`（2 時間）・別の設定。後: 0・15 分・30 分・60 分 | 前は今の 2 時間のまま、後は 30 分（設定 `alert_evidence_after_minutes`）。後ろを待たないと、発火の直後のイベント（HA の再起動など）が入らない | 後ろを 0 にすると 2 段の収集が要らず、PR E が小さくなる（4.3 の 3 が消える） |
| (e) | 診断の結果を資料に含める既定 | ① 既定は含めない、選んだときだけ ② 既定で含める ③ 含めない（今のまま、Issue #578 のこの条件を取り下げる） | ①。出力は IP・WWN・利用者名を含みうる（診断の計画書の 10 章） | ② はチェックの既定と引数の既定が真になる。③ は PR H が無くなる |
| (f) | 繰り返しの発火の上限 | 数える鍵: ルールと鍵ごと・ルールだけ。回数: 24 時間に 1・3・5 件。全体の上限: 50 件/日・無し | ルールと鍵ごとに 24 時間に 3 件、全体 50 件/日。同じ障害の 2 回目以降も少しは残し、最悪の容量を抑える | 設定の既定と、4.5 の数え方 |
| (g) | 通知の本文に過去の回数を書くか | 書く・書かない | 書かない。評価が記録の表を読むことになり、記録の遅れ（最大 5 分）で数が揺れる | 書くなら PR B の後に、評価で記録の表を読む PR を足す |
| (h) | 二重の計算を避けるため、評価が記録の表を読むか | ① 読まない（独立に動かす）② 読む | ①。②は通知の遅れが最大 5 分増える | ② は評価（1.2）を書き換える PR が増え、通知のテストが変わる |
| (i) | 記録のジョブの間隔と窓 | 間隔 60・300・600 秒。窓 1・2・4 時間 | 300 秒・2 時間。窓は組み込みのパターンの時間幅より長く、5 分なら画面の回数の遅れは許せる | 設定の既定だけ |
| (j) | 名前の写しを持つか | ① moid で数え、名前は写しも持つ ② moid だけ | ①。インベントリから消えた対象も名前で読める | ② は `name_snapshot` の列が無くなる |
| (k) | 診断の結果を入れる出力 | ① インシデントの出力 ② タイムラインの出力にインシデントの ID を渡して入れる | ①。診断はインシデントに属し、インシデントの出力は既に診断の節を持つ（1.7） | ② はタイムラインの出力の要求と ZIP の形が変わり、8 MiB の上限を診断と取り合う |
| (l) | 診断の出力を選べるロール | viewer 以上・operator 以上 | operator 以上。出力の中身が機微なため | viewer にするなら権限の分岐が無くなる |
| (m) | 結果に 3 つを集める時点 | ① 保存と出力のときだけ（`include_context`）② タイムラインを開くたび | ①。自動更新の重さを変えない | ② は画面の区画が結果の値を使えるが、集計が毎回重くなる |
| (n) | PostgreSQL でしか確かめられないテストの流し方 | ① CI の `auth-postgres` のジョブに新しいテストのファイルを足す ② SQLite のテストだけにする | ①。advisory lock は SQLite に無い。制約の衝突と外部キーの動きは、PostgreSQL でも確かめたい（6 章） | ② は 6 章の 4 つを確かめない |

## 9. 範囲外

- 検知の記録の全体の一覧の画面（パターンごとの回数の集計、グラフ）。対象の詳細画面の区画とタイムラインのカードだけにする。
- 記録や材料を、チャット（LLM）やダイジェストに渡すこと。Issue #555 の計画で扱う。
- インシデントの自動作成と下書き（4.10）。
- 過去にさかのぼった記録（機能を入れる前のイベントからの記録）。
- 実行中のタスクを、手動の保存とタイムラインの出力に入れること。発火時の材料だけに入れる。
- 原因 VM の、VM の指標の時系列を保存すること。上位 5 台の最大値だけを入れる。
- 影響範囲の LUN のグループを資料に入れること（今の方針のまま、本体からは読まない）。
- 元のイベント・メトリクス・ログの保持期間の既定を変えること（Issue #579 で登録しなかったもの）。

## 10. リスク

- **記録の取りこぼし**: 窓より前に始まった続きの repeat は、窓の中で閾値に届かないと延びない（3.3）。窓を長くすると問い合わせが重くなる。
- **10,000 行の上限**: イベントの多い環境では、パターンが `omitted` になり、その回は記録されない。警告のログで気づけるようにする。
- **容量**: 材料は 1 件で最大約 9 MiB。上限（4.5）と既定オフ（4.6）で抑えるが、対象のルールを増やすと増える。運用の文書に見積もりを書く。
- **集計の枠の取り合い**: 材料のジョブが枠を 1 つ使う間、利用者のタイムラインが 503 になる場面が増えうる。1 回 1 件で抑える。

## 11. 確かめたこと・確かめていないこと

確かめたこと（2026-12-10、origin/main 5106c544 のコード）。

- 1 章の各項目。自動の行が出力で 409 になる条件（1.4）。インシデントの出力にバイト数の上限が無いこと（1.7）。`events.id` が整数で、`event_ids` がその組であること（1.1）。`within_minutes` の最大が 60 分であること（3.3）。CI の PostgreSQL のジョブが流すテスト（6 章）。
- 3 件の Issue にコメントが無いこと。

確かめていないこと。

- 見積もりの数字（3.2・3.7・4.2 の行の大きさ、タイムラインの結果の大きさ）は、実際のデータで測っていない。PR A と PR E で、テストのデータから測って本書を直す。
- 記録のジョブと材料のジョブを足したときの、実際の DB の負荷（PostgreSQL・SQLite とも）。
- 実機の vCenter での動き。本書の作成ではつないでいない。
