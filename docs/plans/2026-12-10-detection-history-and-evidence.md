# 検知の記録・発火時の材料の保存・調査資料の追加（Issue #574・Issue #577・Issue #578）

最終更新: 2026-12-10（レビューの指摘と、利用者の決定を反映）

本書は、次の 3 件を 1 つの計画にまとめる。3 件は、保存した結果を次が使う順に並ぶ（[ロードマップ](2026-12-08-ux-and-feature-roadmap.md) の 69 行）。

- [Issue #574](https://github.com/t-m0riyama/vcenter-event-assistant/issues/574)（TSF-14）: 障害パターンの検知の結果を保存し、同じパターンと対象の再発を数える。
- [Issue #577](https://github.com/t-m0riyama/vcenter-event-assistant/issues/577)（TSF-17）: アラートが発火した時点の調査の材料を、自動で保存する。
- [Issue #578](https://github.com/t-m0riyama/vcenter-event-assistant/issues/578)（TSF-18）: 調査資料に、影響範囲・原因 VM・アラームの区間・診断の結果を加える。

用語。

- **検知**: 障害パターンの判定が返す 1 件（`PatternDetection`）。対象はホスト（`ha-failover` はクラスタ）で、デバイスを主語にするパターンはデバイス ID も持つ。
- **まとまり**: Issue #573 で作った、複数のホストの検知をクラスタかデバイスで 1 件にしたもの（`DetectionGroup`）。
- **検知の記録**: 本書で新しく作る表の 1 行。検知かまとまりの、始まりから終わりまでの 1 回分。
- **発火時の材料**: 本書で新しく作る表の 1 行。自動のスナップショット 1 件に付き、発火の前後のタイムラインの結果（スナップショットの `result_payload`）と、影響範囲・アラーム・タスク・対象の状態（材料の表の `evidence_payload`）を持つ。
- **調査資料**: タイムラインの出力（案 10、`services/incident_timeline_export.py`）と、インシデント単位の出力（Issue #548、`services/incident_export.py`）の 2 つを指す。区別するときは「タイムラインの出力」「インシデントの出力」と書く。

コードの場所は `src/vcenter_event_assistant/` を起点に書く。行番号は origin/main のコミット 5106c544 のものである。

## 進捗

| PR | 内容 | 状態 |
|----|------|------|
| — | 本計画書 | 作成。レビューの指摘と利用者の決定を反映済み |
| A | 検知の記録の表と、記録のジョブ（Issue #574） | PR #657（マージ済み） |
| B | 過去の回数を返す API（Issue #574） | PR #668（マージ済み） |
| C1 | 過去の回数の画面: タイムラインのカード（Issue #574） | PR #673（マージ済み） |
| C2 | 過去の回数の画面: 対象の詳細画面の過去の検知の一覧（Issue #574） | PR #677（マージ済み） |
| G1 | タイムラインの結果と出力に 3 つを足す: サービス・スキーマ・出力（Issue #578） | PR #671（マージ済み）。マイグレーションなし |
| G2 | 同: 画面（Issue #578） | PR #674（マージ済み）。マイグレーションなし |
| D | 発火時の材料の表と、軽い行の作成（Issue #577） | PR #678（マージ済み）。マイグレーションあり（`a577d1b2c3d4`、親は `a555c1b2c3d4`）。決めたことは 7 章の PR D |
| E1a | 発火時の材料を集めるジョブの 1 段目と期限（Issue #577） | PR #680（マージ済み）。マイグレーションなし。決めたことは 7 章の PR E1a |
| E1b | 2 段目（タイムライン）と紐付けの条件（Issue #577） | PR #681（マージ済み）。マイグレーションあり（`a577e1b2c3d4`、親は `a577d1b2c3d4`）。決めたことは 7 章の PR E1b |
| E1c | `capture_evidence` の受け付け（Issue #577） | PR #683（マージ済み）。マイグレーション `a577f1b2c3d4`（レビューで足した。行にルールの種類と作成の時刻を写す）。決めたことは 7 章の PR E1c |
| E2 | 自動の行の出力と報告書（Issue #577） | PR #684（マージ済み）。マイグレーションなし。決めたことは 7 章の PR E2 |
| F1・F2a | 発火時の材料: ルールの設定の画面と、材料を読む API（Issue #577） | PR #686・PR #688（ともにマージ済み）。決めたことは 7 章の PR F |
| F2b-1 | 発火時の材料の画面: タイムラインのスナップショットの一覧の印と材料の区画（Issue #577） | PR #693（マージ済み）。マイグレーションなし。決めたことは 7 章の PR F |
| F2b-2 | 同: 通知履歴の入口と、インシデントへの材料の紐付け（Issue #577） | PR #700（マージ済み）。マイグレーションなし。決めたことは 7 章の「F2b-2 で決めたこと」 |
| H | インシデントの出力に診断の結果を選んで入れる（Issue #578） | PR #676（マージ済み。5.4 の「H で決めたこと」） |

Issue #574・#577・#578 は、上の PR ですべて完了した（2026-12-22）。残した画面の作業は Issue #695 で追う。

## Context

3 件の Issue にコメントは無い（2026-12-10 に `gh issue view` で確かめた）。受け入れ条件と、本書の節・PR の対応は次のとおり。

| Issue | 受け入れ条件（Issue の本文から） | 節 | PR |
|------|------|------|------|
| Issue #574 | 検知が、元のイベントの保持期間を過ぎた後も参照できる | 3.1・3.2 | A |
| Issue #574 | 検知の結果に、同じパターンと対象の過去の回数と直近の日時が含まれる | 3.5・3.6 | B・C |
| Issue #574 | 同じ検知が評価のたびに重複して保存されない | 3.3 | A |
| Issue #574 | 保持期間（アラームの区間と同じ 90 日を提案） | 3.7 | A |
| Issue #577 | 対象に設定したアラートが発火すると、その時点の材料が保存される | 4.1〜4.6 | D・E1 |
| Issue #577 | 元のイベントの保持期間を過ぎた後も参照できる | 4.2・4.7 | E1・F |
| Issue #577 | 後から作ったインシデントに紐付けられる | 4.8 | E1・F |
| Issue #577 | 同じアラートが繰り返し発火しても、保存する回数に上限がある | 4.5 | D |
| Issue #577 | 下書きは作らない | 4.10 | — |
| Issue #578 | 対象を絞った調査資料に、その対象の影響範囲が含まれる | 5.1・5.2 | G1・G2 |
| Issue #578 | 期間に重なるアラームの区間が資料に含まれる | 5.1・5.2 | G1・G2 |
| Issue #578 | インシデントに紐付いた診断の実行の結果を、資料に含めるかを選べる | 5.4 | H |
| Issue #578 | 8 MiB の上限の扱いを決める | 5.3 | G1・H |
| Issue #578 | スナップショットの結果に 4 つを保存する変更 | 5.1（診断の結果だけはスナップショットに入れない） | G1 |

Issue の本文から読み替えたところが 2 つある（8.1 に決定として書いた）。

- Issue #577 の本文は、材料を保存する対象を「重大度の高いアラート」と書く。本書は、ルールごとのチェックで選ぶ形にした（既定はオフ）。
- Issue #578 の本文の「調査資料」は、タイムラインの出力（`services/incident_timeline_export.py`）を指す。診断の結果は、タイムラインの出力ではなくインシデントの出力に入れる。

## 1. 前提（コードで確かめたこと）

### 1.1 障害パターンの検知は保存していない

- 判定は `services/event_patterns/detection.py` の `detect_pattern`（68-97 行）。イベントを `(vcenter_id, entity_moid)` でまとめ、主語がデバイスのパターンはデバイス ID も足す。種類は occurrence（100-111 行、`collapse_seconds` で近い出来事を 1 件にする）・repeat（114-139 行）・sequence（142-168 行）。
- `PatternDetection`（30-45 行）は、パターン・vCenter・moid・名前・種類・`first_utc`・`last_utc`・`event_ids`（イベントの ID の組）・`device_id`・`group_device_id` を持つ。イベントの時刻は持たない。
- 問い合わせは `services/event_patterns/query.py` の `query_event_patterns`（98-123 行）。パターンごとに、窓の始まりから `within_minutes` 前（`occurred_at >= from - within_minutes`、72 行）から読む。10,000 行（`PATTERN_ROW_LIMIT`、24 行）の上限は、パターンごとに、vCenter を絞らなければ全 vCenter を合わせて数え、超えたパターンは判定せず `omitted` に入れる（110-115 行）。返すのは `last_utc >= from` の検知（122 行）。
- まとまりを作るには、先に `read_group_relations_safely`（`services/event_patterns/group_relations.py:316`）でクラスタとデバイスの関係を読み、`group_detections` に渡す。呼び出し元は、タイムライン（`services/incident_timeline_view.py:1796`）、アラートの評価（`services/alerting/alert_eval_event_pattern.py:469`）、概要（`services/dashboard_attention.py:173`）の 3 か所。
- タイムライン（`_collect_detected_patterns`、1785-1815 行）は検知を 20 件（179 行）、まとまりのメンバーを 50 件（`_DETECTED_PATTERN_GROUP_MEMBERS_LIMIT`、181 行）まで出す。どの呼び出し元も、結果を表に残さない。
- 元のイベントの保持は `event_retention_days`（既定 7 日、`settings.py:124`）。過ぎるとイベントが消え、検知も作れなくなる。
- `events.id` は整数の連番で、`event_ids` はこの値の組である。`events` の表（`db/models.py:476` 〜）に、取り込んだ時刻の列は無い。

### 1.2 アラートの評価は、ルールごとに判定し直す

- `services/alerting/alert_eval.py` の `AlertEvaluator.evaluate_all`（85-124 行）が、有効なルールをそれぞれのセッションで評価する。間隔は `alert_eval_interval_seconds`（既定 60 秒、`settings.py:610`）。ジョブは `jobs/scheduler.py` の 505-512 行で登録し、`_BASE_JOB_OPTIONS` は `coalesce=True`・`max_instances=1`。
- 障害パターンのルールは `evaluate_event_pattern_rule`（`alert_eval_event_pattern.py:371-451`）。ルールごとに `query_event_patterns(now - alert_event_eval_lookback_hours, now)`（395-401 行）を呼ぶ。窓の既定は 1 時間（`settings.py:631-639`）。読むのはルールが選んだパターンだけで、選ばなければ組み込みの 8 パターン全部（388-390 行）。障害パターンのルールが n 件あると、毎分の問い合わせは最大 8n 本になる。
- まとまりの通知（`grouping: shared`）は `_evaluate_shared`（454-509 行）で、単位ごとの状態は `alert_event_pattern_units`（`db/models.py:1070-1091`）に残す。通知の鍵は `{vc}:@cluster/{moid}:{pattern}`・`{vc}:@device/{id}:{pattern}`（[detection-grouping](2026-12-09-detection-grouping.md) の 4.2）。
- ルールのクールダウンの既定は 10 分（`api/schemas/alerts.py:63`）。

### 1.3 発火で作る自動のスナップショット

- `services/alerting/notification_outbox.py` の `enqueue_notification`（147-243 行）は、評価と同じトランザクションで `AlertHistory` と outbox の行を作る。
  - 本番の動き（`mock_mode` でない）で、`SMTP_HOST` か `ALERT_EMAIL_TO` が無いときは、その場で `save_snapshot` を呼んで返る（169-181 行）。
  - 通知の本文の組み立てに失敗したときは、通知履歴を failed にして返る。スナップショットは作らない（204-214 行）。
  - outbox の通知には `snapshot_lookback_hours` を入れる（237 行）。
- 配信の `_deliver_one`（280-387 行）は、初回の試行で、別のトランザクションで `save_snapshot` を呼んでから SMTP に進む（309-323 行）。配信は `_delivery_lock` で直列。間隔は 10 秒、1 回 20 件（`settings.py:613-614`）。
- `save_snapshot`（75-101 行）は firing だけを対象にし、`session.begin_nested()` の中で `persist_alert_rule_firing_snapshot` を呼ぶ。例外はログに残して握りつぶす。
- `services/incident_timeline_snapshot.py` の `persist_alert_rule_firing_snapshot`（49-107 行）は、`snapshot_kind="auto"` の行を作る。
  - 期間は `fired_at - alert_snapshot_lookback_hours` から通知の時刻まで（`build_alert_rule_snapshot_build_request`、33-46 行）。前の幅の既定は 2 時間で、1〜168（`settings.py:625-630`）。
  - 根拠（`trigger_evidence`）は `trigger_type`・`rule_id`・`rule_name`・`context_key`・`state`・`fired_at_utc`・`details`。
  - **結果（`result_payload`）と表示の要求（`view_request_payload`）は保存しない。**
  - kind・from・to・timestamp・`trigger_id` が同じ行があれば作らない。`trigger_id` は `alert_rule_{rule_id}_{slug}` で、128 文字を超えるとハッシュで切る（24-30 行）。
- 表は `IncidentTimelineManualSnapshot`（`db/models.py:1160-1182`）。vCenter・通知履歴への外部キーは無い。通知履歴 `AlertHistory`（1094-1137 行）も vCenter への外部キーを持たない。

### 1.4 スナップショットの API・紐付け・出力

- `api/routes/incident_timeline.py`:
  - 結果の上限は 8 MiB（`MAX_SNAPSHOT_RESULT_BYTES`、61-65 行）。詳細の文字は 2,000 文字で切る（`_truncate_details_for_storage`、68-81 行）。
  - 手動の保存 `post_manual_snapshot`（233-297 行）は `view_request` を受け取り、**サーバーが** `build_incident_timeline_view` で集計し直して保存する。超えると 413。`view_request_payload` に要求を残す。
  - 一覧の `get_manual_snapshots`（300-323 行）は `result_payload` だけを読まずに `has_result` を返す。
  - 保存したスナップショットの出力 `_generate_saved_export`（360 行〜）は `result = _result_for_response(row) if row.snapshot_kind == "manual" else None` で、**自動の行は結果があっても 409 `snapshot_result_missing` になる。**
  - スナップショットを消す API は無い（`router.delete` が無い）。保持期間の削除だけで消える。
- 画面の `frontend/src/hooks/useTimelineSnapshots.ts`（130-147 行）は、保存した結果を出すときに `view_request` を表示の条件に使い、無ければ期間と vCenter だけの条件にする。`TimelineSnapshotSection.tsx` は、`has_result` が真の行にだけ出力の操作を出す（110 行）。
- インシデントとの紐付けは `IncidentSnapshot`（`db/models.py:1358-1373`、スナップショットを消すと CASCADE で消える）。API は `POST /api/incidents/{id}/snapshots`（`api/routes/incidents.py:338-343`、operator 以上）と、作成時の `snapshot_ids`（229-262 行）。どちらも `reference_snapshot`（`services/incidents.py:417-426`）を通り、**`result_payload` が NULL の行は `no_result` で断る。**
- インシデントの詳細 `read_incident_detail` は、スナップショットの大きな列を列ごとに defer して読む（`services/incidents.py:216-227`）。

### 1.5 保持期間の削除

- `jobs/scheduler.py` の `purge_retention`（152-211 行）が、`purge_interval_hours`（既定 6、`settings.py:119`）ごとに表ごとの削除を順に呼ぶ。PostgreSQL では advisory lock（`PURGE_RETENTION_LOCK_KEY`）で直列にする。通知履歴は、スナップショットより先に消す。
- `services/ingestion.py`:
  - 通知履歴は `notified_at` で 90 日（334-344 行、`settings.py:139`）。
  - アラームの区間は閉じたものを `ended_at` で 90 日（347-359 行、`settings.py:144`）。
  - スナップショットは `created_at` で 90 日、インシデントに紐付いていないものだけ（`_SNAPSHOT_IS_UNLINKED`、388-405 行、`settings.py:167`）。
  - 結果だけを早く消す設定もある（408-429 行、`incident_timeline_snapshot_result_retention_days`、既定 0 = 消さない、`settings.py:175`）。条件は `result_payload IS NOT NULL` で、`null()` で SQL の NULL にする（JSON の null を入れないため）。
- ほかの既定: ログ 7 日（129 行）、ログのパターン 90 日（130 行）、メトリクス 7 日（134 行）、状態の変化 30 日（`inventory_state_retention_days`、90 行）、ストレージの対応 30 日（102 行）、インシデント 90 日（162 行）。
- SQLite は `PRAGMA foreign_keys=ON`（`db/session.py:22-36`）。vCenter を消す API（`api/routes/vcenters.py:135-144`）は `session.delete(vc)` で、外部キーの CASCADE に頼る。

### 1.6 タイムラインの集計の枠と例外

- `services/incident_timeline_view.py` の `timeline_aggregation_slot`（860-880 行）は、全体の同時数（`context_aggregation_concurrency`、既定 4）と所有者ごとの数（既定 1）で枠を取る。空きが無ければ 503。行の上限は `context_aggregation_max_rows`（既定 100,000、`settings.py:307-335`）で、超えると 422。枠はプロセスの中だけで効く。
- `build_incident_timeline_view(session, body, *, owner_key)`（883 行〜）が結果を作る。要求は `IncidentTimelineViewRequest`（`api/schemas/incident_timeline_view.py:49-98`、項目の既定 500・上限 1,000）。失敗は `HTTPException`（503・422・400）で返す。

### 1.7 調査資料の出力

- タイムラインの出力 `generate_investigation_export`（`services/incident_timeline_export.py:761-811`）は、report.md・items.csv・overview.csv・result.json・conditions.json の ZIP を作る。今の表示の出力だけ、`_json(...)` の長さが 8 MiB を超えると `ExportResultTooLarge` で 413（782-784 行）。報告書の見出しは 条件・メモ・概要・ハイライト・注目すべき出来事（`_report`、608-646 行）。
- インシデントの出力 `generate_incident_export`（`services/incident_export.py:315-340`）は、Markdown か ZIP（report.md・incident.json・events.csv・alerts.csv・logs.csv）。
  - 表は 100 件まで（`TABLE_LIMIT`、37 行）。**バイト数の上限は無い。**
  - 診断の実行は `DIAGNOSTIC_RUN_FIELDS`（45-57 行）の項目だけを書き、出力（stdout・stderr）・コマンドライン・接続先は入れない。
  - スナップショットの節は「スナップショットの結果は入れていません」と書く（`_snapshots`、203-218 行）。
  - API は `GET /api/incidents/{id}/export`（`api/routes/incidents.py:191-220`）で、**viewer 以上**。同時に作る数は `incident_export_slot`（`api/investigation_export.py:47`）で抑え、タイムラインの集計の枠は取らない。
- 診断の実行の結果（`IncidentDiagnosticRun`、`db/models.py:1226-1256`）は stdout 64 KiB・stderr 16 KiB まで（[diagnostics](2026-11-25-diagnostics.md) の 331 行）、1 件のインシデントに 100 件まで（同 189 行）。**viewer は今も、`GET /api/incidents/{id}/diagnostic-runs/{run_id}`（`api/routes/incidents.py:164-175`）で stdout と stderr を読める。**

### 1.8 足す 3 つの材料の読み方

- 影響範囲: `services/inventory_impact.py` の `get_inventory_impact(session, settings, *, vcenter_id, moid, at, from_time, to_time)`（445-489 行）。1 グループ 200 件まで（`_LIMIT`、34 行）。LUN のグループは API のルート（`api/routes/inventory.py:81-118`）で `add_impact_luns` が足し、「LLM と調査資料の出力に渡らないように」本体からは読まない。
- 原因 VM: `services/top_vms.py` の `get_top_vms`。API は `GET /api/inventory/top-vms`（`api/routes/inventory.py:121-142`、既定 5 台・上限 20 台）。ホストが対象のときだけ意味がある。
- アラームの区間: `GET /api/alarms/history`（`api/routes/alarms.py` の 278 行〜）。重なりの条件は `triggered_at < to` かつ `last_seen_at >= from`。1 ページずつ返す。読み方はルートの関数の中にしか無く、サービスの関数は無かった。PR G1 で、観測の状態の判定と区間の 1 件の作り方を `services/alarm_intervals.py`、型を `api/schemas/alarms.py` に移し、ルートとタイムラインの結果で共有した（pyVmomi を読む `services/alarms.py` は経由しない）。
- 実行中のタスク: `VCenterTaskSnapshot`（`db/models.py:132-146`）。vCenter ごとに最新の一覧だけを持つ（`items`・`truncated`・`dropped_count`、500 件まで）。過去の時点の一覧は残らない。
- 対象の状態: Issue #564・Issue #561 の状態（`GET /api/inventory/entity-states`、`api/routes/inventory.py:178-210`。要素はキーごとに 1,000 件まで）と、Issue #562 のストレージのマウント・パス。状態の変化は 30 日、ストレージの対応は 30 日で消える。

### 1.9 画面の場所

- 通知履歴: `frontend/src/panels/alerts/AlertHistoryPanel.tsx`。列は 日時・ルール名・レベル・状態・対象・結果・操作（328-334 行）。操作の列（393-421 行）に、解消・「タイムラインで見る」（`TimelineLink`）・インシデントの操作（`AlertIncidentActions`）・削除がある。1 ページは 200 件まで（`api/routes/alerts.py:236-238`）。
- タイムラインの検知のカード: `frontend/src/panels/timeline/TimelineHighlights.tsx` の `DetectedPatternItem`（195 行〜）と、まとまりの `DetectedPatternGroupItem`（341 行〜）。カードには、題・レベル・対象・vCenter・件数・デバイス・時刻・「説明」の開閉がある（228-244 行）。
- 対象の詳細画面: `frontend/src/panels/entity/entitySections.tsx` の `ENTITY_SECTIONS`（85-113 行）。区画は アラームとアラート・直近のイベントと構成の差分・主なメトリクス・関係する対象・紐付いている過去のインシデント・現在の状態 の順。moid だけで引ける区画は `historySection`（いつも出す）。

### 1.10 マイグレーションと停止

- 先頭は `alembic/versions/a573a1b2c3d4_add_alert_event_pattern_units.py`（親は `g553a1b2c3d4`）（計画を書いた時点。PR D の着手のときの先頭は Issue #555 の `a555c1b2c3d4` で、PR D の `a577d1b2c3d4` はそれを親にした）。テスト `tests/test_db_session_migrations.py` は、適用後の版が `get_alembic_head()` と一致することを見る。`get_alembic_head`（`db/alembic_runner.py:33-44`）は、先頭が 1 つでなければ `RuntimeError` を出す。
- 既存の表への列の追加は `op.batch_alter_table` を使う前例がある（`alembic/versions/f562a1b2c3d4_add_inventory_datastore_devices.py:36-43`）。この前例が足した列は外部キーを持たない。
- 本書の新しい表は、どれも `op.create_table` で作る。既存の表は変えない（4.1 の理由）。
- 停止のとき、定期ジョブの終わりは 10 秒待ち、その後は取り消して 5 秒待つ（`jobs/scheduler.py:339-344`）。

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
| [diagnostics](2026-11-25-diagnostics.md) | 10 章（509-520 行）・11 章（529 行） | 出力（IP・WWN・利用者名を含みうる）は、チャットにも案 10 の出力にも入れない。インシデントの出力にも入れない | 既定は入れないまま、選んだときだけインシデントの出力に入れる（5.4、8.1 の (e)・(k)） |
| [incident-records](2026-11-25-incident-records.md) | 429 行（範囲外） | アラートの発火でインシデントを自動で作ること | 本書でも作らない。材料の保存まで（4.10） |

## 3. Issue #574: 検知の記録

### 3.1 何を記録するか

- 記録の単位は「検知の単位」と「まとまり」の 2 種類にする。検知の単位はホスト（`ha-failover` はクラスタ）ごとの検知で、デバイスが主語のパターンはデバイス ID も鍵に入れる。まとまりは Issue #573 の `group_detections` の結果で、クラスタかデバイスが鍵になる。
- 両方を残すのは、対象の詳細画面（ホスト）では単位の回数を、タイムラインのまとまりのカードではまとまりの回数を出すためである。まとまりだけを残すと、ホストごとの回数が出せない（detection-grouping の 3.8 の懸念）。
- 記録は「1 回分の続き」を 1 行にする。同じ鍵の検知が、前の行と時間の幅の中で重なれば、同じ行を延ばす（3.3）。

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
| `event_count` | 整数 | 1 回分に数えたイベントの数（目安。3.3） |
| `max_event_id` | 整数 | 数えたイベントの ID の最大（3.3） |
| `samples` | JSON | 根拠のイベントの見本。最初の 5 件と最後の 5 件の、ID・時刻・種別・対象の moid と名前の写し。**本文の抜粋は入れない**（8.1 の (o)） |
| `member_moids` | JSON、NULL 可 | まとまりだけ。台数を数えるための、見たホストの moid の全部（500 台まで、moid の順） |
| `member_overflow` | 真偽、既定 false | まとまりだけ。`member_moids` が 500 台の上限に達し、それ以上のホストを数えていないことの印 |
| `members` | JSON、NULL 可 | まとまりだけ。表示用の見本（moid と名前、20 台まで） |
| `created_at`・`updated_at` | 時刻 | |

- 一意の制約: `(vcenter_id, pattern_id, unit_kind, subject_key, device_key, first_utc)`。SQLite も PostgreSQL も、一意の制約は NULL どうしを別の値として扱う。鍵の列に NULL を入れないよう、`device_key` は `''` を番兵にし、`subject_key` は NOT NULL にする。
- 索引: `(vcenter_id, subject_key, last_utc)`（対象の詳細画面）、`(pattern_id, last_utc)`（一覧）、`(last_utc)`（保持期間の削除）。
- まとまりのメンバーは、数えるためのものと表示のためのものを分ける。
  - `DetectionGroup.members` は、まとまりに入ったホストの検知を全部持つ（`services/event_patterns/grouping.py:53-60`）。
  - 行を延ばすたびに、今の回のメンバーの moid を `member_moids` と和集合にする。台数は `member_moids` の数。
  - 和集合が 500 台を超えたら、500 台で止めて `member_overflow` を真にする。台数の表示は「500 台以上」にする。
  - 表示用の見本 `members` は、先に入っていたものを残し、20 台に満たなければ新しいホストを足す。
  - 見本だけで和集合を取ると、見本に入らなかった既存のホストと新しいホストを区別できず、台数が正しく数えられない。そのため数えるための moid は全部持つ。
- 1 行の大きさの見積もり（測っていない）: 見本 10 件 × 約 150 バイト + 列で、約 2 KB。まとまりは、表示の見本 20 台（約 1 KB）と、数えるための moid（1 台 約 15 バイト、500 台で約 7.5 KB）を足して、最大約 11 KB。

記録の進み具合を覚える表 `event_pattern_record_cursors` も作る（3.4 の窓の広げ方）。

| 列 | 説明 |
|----|------|
| `vcenter_id` | 主キー、`vcenters.id` への外部キー、`ondelete="CASCADE"` |
| `last_event_id` | 処理し終えた `events.id` の最大 |
| `recorded_since` | この vCenter の記録を始めた時刻（3.6 の表示に使う） |
| `updated_at` | |

### 3.3 重複を防ぐ規則と、続いている検知の更新

記録のジョブ（3.4）は、毎回、窓の中の検知をすべて読み直す。同じ検知を重ねて記録しないよう、次の規則で行を更新する。

1. 1 回の中の検知を、鍵ごとに `first_utc` の昇順に処理する。
2. 鍵 `(vcenter_id, pattern_id, unit_kind, subject_key, device_key)` が同じ行のうち、新しい検知と重なる行を探す。重なりの条件は両側で見る: `row.first_utc - 幅 <= new.last_utc` かつ `new.first_utc <= row.last_utc + 幅`。幅は、occurrence は `collapse_seconds`、repeat と sequence は `within_minutes`。同じ回で作った行も探す対象にする。
3. 重なる行があれば、同じ 1 回分とみなして延ばす。`first_utc` は `min`、`last_utc` は `max` にする。`first_utc` は一意の制約の列だが、衝突しなければ更新できる。重なる行が 2 つ以上あれば（間を埋める検知が来たとき）、古い行に合わせて新しい行を消す。
4. 件数は、検知の `event_ids` のうち `max_event_id` より大きい ID の数を足し、`max_event_id` を更新する。遅れて届いたイベントも、ID が新しければ 1 回だけ数える。ID の割り当ての順と確定の順がずれると取りこぼしうるので、件数は目安として表示する。その回に読んだ範囲が行の範囲（前後にパターンの幅）を覆うときは、行にまとまった検知の `event_ids` の和集合の数まで件数を上げる（下げない）。先に取り込み済みで、どの検知にも入っていなかったイベントが後から検知に入ったときも数えるため（PR #657 の指摘）。覆わないとき・並びの起点が入れ替わったときの限界は運用ガイドに書く。
5. 重なる行が無ければ、新しい行を作る。
6. 根拠の見本は、最初の 5 件を保ち、最後の 5 件を入れ替える。

- 規則 3 の「延ばす」は一意の制約では表せない。正しさは、記録のジョブを同時に 1 つしか動かさないことで保つ。APScheduler の `max_instances=1` と、PostgreSQL の advisory lock（新しい鍵。`purge_retention` と同じ作り）である。
- 一意の制約は、規則 5 の挿入が重なったときの安全網にする。PostgreSQL では一意の違反でトランザクション全体が中断するので、鍵ごとに `begin_nested` で書き、違反した鍵だけを戻して次の回に回す。
- 問い合わせは窓の始まりから `within_minutes` 前まで読む（1.1）。組み込みのパターンの `within_minutes` は最大 60 分（`services/event_patterns/definitions.py` の 59・93・132 行）。窓を 2 時間（3.4）にしたうえで、さらに 3.4 の窓の広げ方で遅れて届いたイベントを拾う。
- 限界:
  - 窓の外に始まった続きの repeat は、読む範囲の中で閾値に届かないと延びないことがある。
  - APD は、回によってデバイスのまとまり（`group_device_id`）とクラスタのまとまりを行き来しうる（`services/event_patterns/grouping.py` の `_device_bucket_key`）。そのとき、まとまりの回数は 2 つの鍵に分かれる（3.5 の回数は、今の鍵の側だけを数え、少なく出る）。単位（ホスト）の回数は分かれない。

### 3.4 記録のジョブ

- 新しいジョブ `record_event_pattern_detections` を `jobs/scheduler.py` に足す。間隔は 300 秒（設定 `detection_record_interval_seconds`、0 で止める）。窓は `[now - 2 時間, now]`（設定 `detection_record_window_minutes`、既定 120）。60 分以下にしたときは起動時に警告する。
- **vCenter ごとに問い合わせる。** 10,000 行の上限は全 vCenter を合わせて数えるので（1.1）、騒がしい vCenter が 1 つあると、そのパターンが全 vCenter で記録されなくなる。vCenter ごとに `query_event_patterns(..., vcenter_id=…)` を呼べば、`omitted` はその vCenter だけになる。
- **窓の広げ方（遅れて届いたイベント）:** `events` には取り込んだ時刻の列が無い（1.1）。vCenter との接続が切れた後の追いつきでは、窓より古い `occurred_at` のイベントが入り、窓の中に入らない。そこで vCenter ごとに、処理し終えた `events.id` の最大（`event_pattern_record_cursors.last_event_id`）を覚える。次の回は、それより大きい ID のイベントの最も古い `occurred_at` まで窓の始まりを下げる。下げる上限は `now - event_retention_days`。回の終わりに、読んだ時点の `events.id` の最大を書く。
- 1 回の流れ（vCenter ごと）:
  1. 窓を決める（上の広げ方）。
  2. `query_event_patterns(window, vcenter_id=…)`。
  3. `read_group_relations_safely` でクラスタとデバイスの関係を読み、`group_detections` に渡す（1.1。渡さないとクラスタのまとまりが 1 件も作られない）。
  4. 3.3 の規則で、鍵ごとに `begin_nested` で書く。
  5. カーソルを進めて確定する。
- `omitted` になったパターンは、その回は記録しない。警告をログに残す。カーソルは進める（進めないと、同じ窓を読み続けて止まる）。
- 負荷と、アラートの評価との二重の計算:
  - 評価は、障害パターンのルールが n 件のとき、毎分最大 8n 本の問い合わせを読む（1.2）。窓は 1 時間。
  - 記録は、5 分ごとに vCenter の数 × 8 本。窓は普段は 2 時間。vCenter が 1 つなら、ルールが 1 件でもあれば、記録の読みは評価より少ない。
  - 評価が記録の表を読む案は採らない（8.1 の (h)）。評価の遅れが最大 5 分（記録の間隔）増え、通知の時期が変わるからである。評価は今のまま毎分判定し、記録は独立に動かす。
  - ルールが 1 件も無くても記録する（Issue #574 の「ルールが無くても定期的に評価」）。

### 3.5 過去の回数と直近の日時を返す API

- タイムラインの応答の検知（`_detected_pattern_item`、`services/incident_timeline_view.py:1702-1719`）とまとまりに、省略できる項目 `history` を足す。中身は `{status, reason, count, last_first_utc, last_last_utc, recorded_since, window_days}`。既定は None にして、保存済みの結果も読めるようにする。
  - `status` は `recorded` か `not_recorded`。`not_recorded` のとき `count` は None で、0 回（初めて）とは読まない。
  - `reason` は `not_recorded` の理由: `disabled`（`DETECTION_RECORD_INTERVAL_SECONDS=0`）、`no_cursor`（この vCenter の記録がまだ無い）、`stale`（カーソルの `updated_at` が、間隔の 3 倍と 15 分の長いほうより古い。ジョブが動いていない。プロセスの `SCHEDULER_ENABLED` は見ず、DB の事実で決める）、`before_recorded_since`（検知が `recorded_since` より前に始まった）。
  - `recorded_since` は、カーソルの `recorded_since` と、保持期間の始まりの遅いほう。カーソルの `recorded_since` は、それより後に終わった検知をすべて記録したと言える確かな下限そのもの（読む側は窓を引かない。PR #668 の Codex の指摘で改めた。前は「回の時刻」を保存して読む側で窓を引いていたが、窓を行数の上限で省いた回の時刻から窓を引くと、省いた窓そのものを記録したと告げてしまう）。最初の回は窓を読むので窓の始まり。記録のジョブは、前の回の続きを読めない回に、カーソルの `recorded_since` を進める。窓を行数の上限で省いた回はその回の時刻、ほかの穴（窓は読めた）は窓の始まりにする。最初の回で窓を省いたときもその回の時刻にする。記録の始まりの下限の規則は `services/event_patterns/record_bound.py` の `recording_lower_bound` に集め、記録のジョブ（最初の回・穴の回）・記録の削除・読む側が通す（PR #668 の 3 回目の指摘）。範囲を作る・作り直す回は、イベントが残っている始まり（`EVENT_RETENTION_DAYS` の始まりと、イベントの削除のジョブが `ingestion_state` に残した締め切りの遅いほう）に問い合わせの幅 60 分を足した時刻まで切り上げる。窓がイベントの保持期間より長いと、消えたイベントの期間を記録したと告げるため。保持期間を後から延ばしたときに設定の値からは消した期間が分からないので、締め切りを残す（列は足さず、既存の vCenter ごとの状態の表を使う。種類 `event-purge:cutoff` はプラグインの ID に使えない `:` を含む）。穴の判定も同じ始まりと比べ、イベントを読み終えてから決める（読んでいる間に削除が確定しても締め切りが見える）。読む側と記録の削除はイベントの保持期間を見ない（記録はイベントより長く残す）。記録の削除のジョブは、消す前に各カーソルの `recorded_since` を削除の締め切りまで進める（PR #668 の 2 回目の指摘。保持期間を後から延ばす・0 にすると、読む側の保持期間の始まりが消した過去に戻るため。消した行が 0 件でも進め、後ろには戻さない。カーソルを先に更新して、記録のジョブと同じ順でロックを取る）。記録のジョブの穴の回も、記録の始まりを後ろに戻さない（窓は最大 7 日で、記録の保持期間より長くなりうる）。PR A のジョブが main で書いた行（最初の回の時刻が入っている）は、そのまま確かな下限として読むと、窓の分だけ遅い（安全側の）下限になるだけなので、読み替えない（リリース前の機能）。読めないのは、前の回がイベントの保持期間の下限より前（止めていた間のイベントが消えうる）、遅れて届いた範囲を保持期間の下限で切った、遅れて届いた範囲かいつもの窓を行数の上限で省いた回である。いつもの窓で省いたのはそのパターンだけだが、カーソルは vCenter ごとなので全体を進める（安全側。列は足さない）。保持期間の中の空きは、前の回より新しい ID のイベントを遅れて届いた範囲で読むので、進めない。
  - `recorded_since` より前に終わった行は、表に残っていても数えない（間に読めなかった範囲がありうるため）。
  - `window_days` は記録の保持期間（日）。0（消さない）なら None。
- 数えるのは、同じ鍵の記録のうち、今の検知と重ならない行の数と、そのうち最も新しい行の時刻。重ならない条件は `row.last_utc < 今の検知の first_utc - 幅` にする（同じ回の前半を、過去の 1 回と数えないため）。
- まとまりのメンバー（最大 50 件）には `history` を入れない。メンバーのホストごとの回数は、対象の詳細画面で見る。
- まとまりの回数は、同じ共通の対象で **2 台以上のまとまりとして記録された回数**である。同じクラスタで 1 台だけ起きた過去の回は、まとまりの回数に入らない（ホストの回数には入る）。
- `recorded_since` は記録のジョブ（アプリの時計）の時刻で、検知の `first_utc` は vCenter の時計の時刻である。2 つの時計がずれると、境界の近くの検知の `before_recorded_since` の判定もずれる。
- 引き方: 表示する検知 20 件とまとまりの鍵をまとめて 1 本で引く（N+1 にしない）。鍵は最大 40 個ほどになる。
- 一覧の API `GET /api/event-patterns/history?vcenter_id=&entity_moid=&pattern=&from=&to=&cursor=`（viewer 以上）を、既存の `api/routes/event_patterns.py` に足す。対象の詳細画面が使う。並びは `last_utc` の新しい順、1 ページ 50 件。`entity_moid` を渡したときは、`unit_kind=entity` の行だけを返す。まとまりは見本が 20 台までで、漏れるからである。
- 一覧はキーセット（`last_utc`・`id`）でページを送る。ページを送る間に行が延びる（`last_utc` が新しくなる）と、その行はどちらのページにも出ないことがある。
- 一覧の `vcenter_id` だけの並べ替えは、`(vcenter_id, last_utc, id)` の索引が無いので一時の木で並べる。行は vCenter ごとに保持期間（既定 90 日）の分だけで、検知は 1 日に多くない想定なので、索引は足さない。
- 通知の本文（`details`）に過去の回数は書かない（8.1 の (g)）。

### 3.6 画面

- **タイムラインの検知のカード**（`DetectedPatternItem`・`DetectedPatternGroupItem`）: 件数の行（234-238 行の「対象・vCenter・N 件」）の下に 1 行を足す。
  - `history.count > 0` のとき: 「記録の開始（YYYY-MM-DD）以降 N 回（直近 YYYY-MM-DD HH:mm）」。
  - 0 件のとき: 「記録の開始（YYYY-MM-DD）以降で初めて」。
  - 開始日は `recorded_since` と、保持期間の始まり（`now - 90 日`）の遅いほう。機能を入れてから 90 日の間や、ジョブを止めていた期間、`omitted` の回に「初めて」と言い切らないためである。
  - `history` が None（保存済みの古い結果）なら出さない。
  - `status` が `not_recorded` のときは、回数を出さず「記録していないため過去の回数は分かりません」を出す。`reason` で文を分ける（`disabled`: 記録を止めている、`no_cursor`: 記録がまだ無い、`stale`: 記録のジョブが動いていない、`before_recorded_since`: 記録の開始より前に始まった検知）。「初めて」とは書かない。
  - **PR C への申し送り:** まとまりのカードの文言は「まとまりとして N 回」にし、まとまりの回数がホストの回数と違うことが分かるようにする。メンバーのホストの回数を添える（メンバーには `history` が無いので、対象の詳細画面の一覧か、検知の行の `history` から引く）。一覧のページを送る間に行が延びると漏れるので、画面は条件を変えたときや再読み込みで先頭から読み直す。
- **対象の詳細画面**: `ENTITY_SECTIONS` の「直近のイベントと構成の差分」の次に、区画「過去の障害パターンの検知」を足す。`historySection`（いつも出す）。表の列は パターン・始まり〜終わり・件数（目安）・デバイス。行から、その期間のタイムラインを開くリンクを付ける。区画の説明の文に「イベントは 7 日で消えます。記録は 90 日残ります」と書く（日数は設定から出す）。
- 全体の一覧の画面は作らない（9 章）。

### 3.7 保持期間

- 設定 `detection_record_retention_days`、既定 90（8.1 の (a)）。0 で消さない。`last_utc` で消す。
- `services/ingestion.py` に `purge_old_detection_records` を足し、`purge_retention` のアラームの区間の次に呼ぶ。
- 増え方の見積もり（測っていない）: 記録は検知が起きたときだけ増える。1 日 100 回分の検知（ホスト 50 台の環境で、各ホストが 1 日 2 回）で 90 日に 9,000 行、約 18 MB。

### 3.8 匿名化と名前の変更

- 数えるのは moid（とデバイス ID）。名前を変えても回数は続く。
- 表示の名前は、今のインベントリの名前を先に使い、無ければ `name_snapshot`、それも無ければ moid にする（原因 VM の計画書と同じ順。8.1 の (j)）。
- `samples` に本文を入れないので、イベントの本文（IP や利用者名を含みうる）は 7 日を超えて残らない。
- 記録を LLM に渡す経路は作らない（9 章）。渡すときは moid を含むので、PR #356 の匿名化を通す。

### 3.9 vCenter の削除

- `vcenter_id` の外部キーを CASCADE にし、vCenter を消すと記録とカーソルも消える。ほかの収集の表（アラームの区間など）と同じである。

## 4. Issue #577: 発火時の材料

### 4.1 方針

- 今の自動のスナップショットの行は今のまま作る。材料と収集の状態は、**新しい表 `alert_evidence_captures`** に置く。スナップショットの表には列を足さない。
- 新しい表にする理由:
  - 既存の表に外部キーつきの列を足すと、SQLite では `batch_alter_table` が表を作り直す。外部キーが有効な接続（1.5）で元の表を消すと、`incident_snapshots` の CASCADE で紐付けが消えるおそれがある（レビューの指摘。alembic の内部は本書では読んでいない）。`create_table` なら、`ON DELETE` つきの外部キーを SQLite でもそのまま作れる。
  - スナップショットの一覧（1.4）とインシデントの詳細（1.4）は、スナップショットの表だけを読む。材料（最大 8 MiB）を別の表に置けば、どちらも材料を読まない。defer を足す必要が無い。
- 発火の経路では軽い行（材料は空、状態は pending）だけを作る。重い集計は、別のジョブでする。これで「材料の収集が失敗しても通知は出る」を構造で保つ。

### 4.2 保存する材料と大きさ

| 材料 | 置き場所 | 中身 | 1 件の上限 |
|------|------|------|------|
| 前後のタイムラインの結果 | スナップショットの `result_payload`（今の手動の結果と同じ形） | `build_incident_timeline_view` の結果。対象は通知の対象（4.6）に絞る | 8 MiB と 2,000 文字の切り詰め（1.4 と同じ） |
| 影響範囲 | 同（5.1 の `impact`） | `get_inventory_impact` の結果。LUN のグループは入れない | 1 グループ 200 件 |
| 原因 VM | 同（5.1 の `top_vms`） | 対象がホストのとき、上位 5 台 | 5 台 |
| アラームの区間 | 同（5.1 の `alarm_intervals`） | 期間に重なる区間 | 200 件（5.3） |
| 実行中のタスク | 材料の表の `evidence_payload` | 対象の vCenter の最新の一覧（収集の時刻も） | 500 件 |
| 対象の状態 | `evidence_payload` | Issue #564・Issue #561 の現在の状態と、期間の状態の変化。Issue #562 のマウントとパス（パスの記録が有効なときだけ） | 状態は要素がキーごとに 1,000 件、変化は 500 件、マウントとパスは 500 件 |
| 検知の記録 | `evidence_payload` | 障害パターンのルールのとき、その鍵の記録の ID と過去の回数（3.5） | 1 件 |
| 時刻 | `evidence_payload` | 発火の時刻（`fired_at`）と、集めた時刻（`captured_at`） | — |

- 影響範囲・原因 VM・アラームの区間は、Issue #578 で手動の結果にも入れる 3 つと同じ形にし、作る関数を共通にする（5.5）。
- 実行中のタスクと対象の状態は「今の値」しか残らない（1.8）。発火の直後に集めないと、後からは取れない。遅れて集めたときは、画面に 2 つの時刻を並べて出す（4.8）。
- 1 件の大きさの見積もり（測っていない）: タイムラインの結果は、項目 500 件で約 1〜2 MB（上限 8 MiB）。`evidence_payload` は、タスク 500 件 × 約 1 KB で約 0.5 MB、状態は約 0.5 MB で、合わせて約 1 MB が普通の最大。`evidence_payload` にも 8 MiB の上限を置き、超えたら対象の状態から先に外し、外したことを `evidence_payload.omitted` に書く。
- DB の増え方の最悪: 1 件 9 MiB × 回数の上限（4.5、ルールと鍵ごとに 1 日 3 回）× 対象のルールの数。対象のルールが 5 件、鍵が各 10 個で毎日上限まで発火すると、1 日 150 件 × 9 MiB で約 1.3 GB、90 日で約 120 GB になる。全体の上限（設定 `alert_evidence_max_per_day`、既定 50 件）をかけた後の最悪は、材料の残る `failed` の行も上限に数える（4.5）ので、1 日 50 件 × 9 MiB で約 450 MB、90 日で約 40 GB である。1 件が 2 MB なら、上限まで発火し続けても 90 日で約 9 GB になる。

### 4.3 表の形と、保存の時点

新しい表 `alert_evidence_captures`。`op.create_table` で作る。

| 列 | 説明 |
|----|------|
| `id` | UUID |
| `snapshot_id` | `incident_timeline_manual_snapshots.id` への外部キー、`ondelete="CASCADE"`、一意。スナップショットが消えると消える |
| `alert_history_id` | `alert_history.id` への外部キー、`ondelete="SET NULL"`、NULL 可 |
| `rule_id`・`context_key` | 4.5 の数え方のため。外部キーは付けない（ルールを消しても行は残す） |
| `capture_status` | `pending`・`partial`・`complete`・`failed`・`skipped` |
| `fired_at` | 発火の時刻 |
| `capture_due_at` | タイムラインを集める時刻（`fired_at + 30 分`。8.1 の (d)） |
| `deadline_at` | 集め終える期限（`fired_at + 6 時間`） |
| `capture_attempts` | 失敗した回数 |
| `capture_error` | `failed` と `skipped` の理由の要約（500 文字まで）。`pending`・`partial` では途中の失敗の文が入りうるが、`complete` の行では必ず NULL（PR E1b） |
| `requested_from`・`requested_to` | 2 段目で求めた期間（PR E1b で追加、NULL 可）。`complete` の行だけに入る。スナップショットの期間（実際に集めた期間）との食い違いで、狭めたことが分かる |
| `evidence_payload` | JSON、NULL 可（4.2） |
| `created_at`・`updated_at` | |

- 索引: `alert_history_id`（4.8 の通知履歴からの引き当て）、`(rule_id, context_key, created_at)`（4.5 の数え方）、`(capture_status, capture_due_at)`（ジョブ）。
- `alert_history_id` を SET NULL にするのは、`purge_retention` が通知履歴（90 日）をスナップショットより先に消すからである。CASCADE だと、インシデントに紐付いた材料まで消える。外部キーを付けないと、ルールの削除で通知履歴が DB の CASCADE で消えたとき NULL にできず、ID の使い回しで別の通知を指しうる。SET NULL なら、通知履歴が消えても材料と、インシデントとの紐付けは残る。通知履歴の要点はスナップショットの `trigger_evidence` に写っている。
- 流れ:
  1. **発火の経路（今の 2 か所）**: `enqueue_notification`（SMTP が未設定のとき）と `_deliver_one` の初回が、今と同じく `save_snapshot` を呼ぶ。対象のルール（4.6）なら、同じ `begin_nested` の中でスナップショットの行に続けて材料の行を `pending` で作る（上限を超えていれば `skipped`、4.5）。スナップショットの行には、通知の対象で絞った `view_request_payload` と、それに合わせた `build_request_payload` も保存する（今の自動の行は保存していない。1.3）。ここでは集計しない。失敗しても通知の登録と配信は続く（今と同じ）。
  2. **1 段目（すぐ集めるもの）**: 新しいジョブ `capture_alert_evidence`（60 秒ごと）が、`pending` の行を古い順に 5 件まで読み、影響範囲・アラームの区間・実行中のタスク・対象の状態・検知の記録を集めて `evidence_payload` に書き、`partial` にする。行ごとに確定する。
  3. **2 段目（後で集めるもの）**: `capture_due_at` を過ぎた `partial` の行を 1 回に **1 件だけ** 取り、タイムラインの結果を集めてスナップショットの `result_payload` に書き、`complete` にする。スナップショットの `to_time` は `max(元の to_time, capture_due_at)` にし、`view_request_payload` と `build_request_payload` の終わりも合わせる（期間を縮めないため）。
  4. **期限**: `deadline_at`（発火から 6 時間）を過ぎた `pending`・`partial` の行は `failed`（理由は期限切れ）にする。集め終えた部分は残す。期限の前なら、遅れても集める（捨てない）。
  5. **失敗の分け方**（`build_incident_timeline_view` は `HTTPException` を投げる。1.6）:
     - 503（集計の枠が空いていない）: 回数を増やさず、次の回に回す。
     - 422（行数の上限）: 期間の始まりを発火の 30 分前に寄せて 1 段だけ狭めて集め直し、それでも超えたら `failed` にする（PR E1b）。400 は、すぐ `failed` にする。
     - 結果が 8 MiB を超えたとき（5.3 で足した節を外しても超えるとき）: 結果は保存せず、`failed`（理由は大きさ）にする。`evidence_payload` は残す。
     - そのほかの例外: `capture_error` に書き、`capture_attempts` を増やす。3 回で `failed`。
- ジョブは評価のトランザクションの外、配信とも別のジョブで動く。配信の `_delivery_lock` も取らない。だから材料の収集が遅くても、通知は遅れない。
- 停止との関係（1.10）: 行ごとに確定するので、取り消されたら、その行は確定前の状態のまま残る。取り消しでは回数を増やさず、次の起動で拾う。重い集計（2 段目）は 1 回の実行で 1 件だけにし、10 秒の待ちを超えにくくする。
- タイムラインの集計の枠: ジョブは所有者の鍵 `system:alert-evidence` で、1 つだけ枠を取る。全体の枠（既定 4）を利用者と取り合わないよう、2 段目は 1 回に 1 件にする。
- 本書のジョブは、1 つのプロセスで動かすことを前提にする。集計の枠はプロセスの中だけで効き（1.6）、今の評価のジョブも複数のプロセスを前提にしていない。
- 2 段にする理由: 発火の時点では、後ろの幅のイベントがまだ無い。今の自動の行も、期間の終わりは通知の時刻である（1.3）。一方、実行中のタスクと状態は今の値しか無いので、待つと失われる。

### 4.4 評価の負荷

- 評価そのものは変えない。発火の経路で増えるのは、軽い行の 1 回の挿入だけ。
- ジョブは 60 秒ごとに、1 段目を最大 5 件（それぞれ数本の軽い問い合わせ）、2 段目を最大 1 件。2 段目の 1 件は、手動でタイムラインを開くのと同じ重さである。全体の上限の 50 件がまとめて発火すると、1 段目は最後の 1 件まで約 10 分かかる。そのずれは、集めた時刻として画面に出る（4.8）。

### 4.5 繰り返しの発火の上限

- 今の重複の判定（kind・from・to・timestamp・`trigger_id`）は、発火のたびに timestamp が変わるので上限にならない（1.3）。
- 新しい規則: 同じルールと `context_key` の材料は、24 時間の窓で 3 件まで（設定 `alert_evidence_max_per_key_per_day`）。全体は 24 時間で 50 件まで（`alert_evidence_max_per_day`）。超えた発火は、材料の行を `skipped`（理由は上限）で作る（発火があったことは残す）。
- 数えるのは、材料が残る行と、これから材料が入る行。具体的には、`pending`・`partial`・`complete` の行と、`evidence_payload` か結果（スナップショットの `result_payload`）が残る `failed` の行。数えないのは `skipped` と、材料も結果も空の `failed` だけ。
  - 1 段目が成功して 2 段目が恒久的に失敗した行は、`failed` でも数 MiB の材料を持つ。これを数えないと、繰り返しの発火で大きな材料が上限を超えて溜まる。
  - `skipped` を数えないのは、クールダウン（既定 10 分、1.2）ごとに発火し続けるアラートで、24 時間の窓が常に 3 件以上になり、二度と集まらなくなるからである。
  - 材料の空の `failed` を数えないのは、すぐ失敗する行（422 など）が上限を食い、成功しうる発火まで止めないためである。
- 数える鍵は、材料の表の `(rule_id, context_key, created_at)`。`trigger_evidence` の JSON の中は、SQLite と PostgreSQL で書き方が分かれるので引かない。`trigger_id` は鍵が長いとハッシュで切るので（1.3）、使わない。
- 1 つのプロセスなら競合しない。評価は `max_instances=1` でルールを順に処理し、配信は `_delivery_lock` で直列で、SMTP の有無で経路は片方だけだからである。複数のプロセスで動かすと、数えてから入れるまでの間に競合して、上限を少し超えうる（軟らかい上限）。

### 4.6 対象のアラートの絞り方

- ルールの `config` に `capture_evidence`（真偽）を足す。ルールの編集の画面に「発火時の調査の材料を保存する」のチェックを足す。
- 新しいルールも既存のルールも、既定はオフ（8.1 の (b)）。利用者が選んだルールだけ集める。Issue #577 の本文の「重大度の高いアラート」を、ルールごとに選ぶ形に読み替えた。
- PR D を単独でマージしても `pending` の行が溜まらないよう、PR D の間は、ルールの API が `capture_evidence` を受け付けない（422）。受け付けるのは、集めるジョブが入る PR E1 からにする（**PR E1c で受け付けた**。決めたことは 7 章の PR E1c）。
- 材料の対象は通知の対象である。
  - `metric_threshold` は指標の対象（`services/alert_history_read.py` の `_target`、77-107 行）。
  - `event_pattern` は、ホストの鍵もまとまりの鍵（`@cluster/…`・`@device/…`）も、タイムラインは vCenter だけで絞り、moid では絞らない（**PR D で改めた**。元は「ホストの鍵はそのホスト」）。moid で絞ると、検知に使ったイベントが一覧に出ないことがある（`ha-failover` の対象はクラスタで、ホストの moid で絞ると HA のイベントが消える。event-patterns の計画書の 248・298 行）。通知履歴の「タイムラインで見る」も同じ理由で、障害パターンの行は moid を渡さない（`AlertHistoryPanel.tsx`）。影響範囲（PR E1）は、ホストの鍵のときそのホスト、まとまりの鍵がクラスタのときそのクラスタのまま。
  - 対象が解けない行は、タイムラインは対象で絞らず、影響範囲は集めない。

### 4.7 保持期間

- 今のスナップショットの規則のまま、`created_at` で 90 日、インシデントに紐付いたものは消さない（1.5）。材料の行は、スナップショットが消えると CASCADE で消える。新しい設定は作らない（8.1 の (c)）。
- `incident_timeline_snapshot_result_retention_days` が 0 でないときは、`purge_old_incident_timeline_snapshot_results` に、材料の表の `evidence_payload` を `null()` で SQL の NULL にする UPDATE を足す。条件は、スナップショットが紐付いておらず古いこと、`evidence_payload IS NOT NULL`。`capture_status` は変えない。画面は「`complete` で材料が空」を「材料は保持期間で消えました」と出す。
- スナップショットと通知履歴は vCenter への外部キーを持たない（1.3）。vCenter を消しても材料は残る。今の自動の行と同じ扱いである。

### 4.8 通知履歴から開く画面と、インシデントへの紐付け

- **紐付けの条件**（PR E1）: `reference_snapshot`（1.4）を、「結果か材料のどちらかがあれば紐付けられる」に変える。具体的には、`result_payload` があるか、材料の行が `pending`・`partial`・`complete` か、`evidence_payload` があれば受け付ける。集めている途中の行も先に紐付けられ、紐付いた行は保持期間で消えない（1.5 の規則のまま）。材料の無い `skipped` の行と、今ある結果の無い自動の行は、今と同じく `no_result`。
- **API**（PR F）: 通知履歴の一覧の行に `evidence_snapshot_id` と `evidence_status` を足す。1 ページ（最大 200 件）の ID で 1 本の問い合わせで引く。スナップショットの一覧の項目に `capture_status` を、詳細に `evidence`（`evidence_payload` と 2 つの時刻）を足す。どちらも材料の表を別に引く。
- **通知履歴**（`AlertHistoryPanel.tsx`）: 操作の列の「タイムラインで見る」の次に、「発火時の材料」のボタンを足す。
  - 材料の行が無い行には出さない。
  - `pending`・`partial` のときは「集めています」と出して押せなくする。
  - `skipped`・`failed` のときは理由を title に出す。`failed` でも集めた部分があれば押せる。
  - 押すと、タイムラインのタブを、そのスナップショットを選んだ状態で開く（`TimelineSnapshotSection` の選択と同じ）。保存した `view_request_payload` で、通知の対象に絞った表示になる（4.3）。
- **スナップショットの区画**（`TimelineSnapshotSection.tsx`）: 自動の行に「材料あり」「集めています」などの印を足す。行を選んだときに、`evidence_payload` の実行中のタスクと対象の状態を、結果の下に「発火時の状態」として出す。今の値として引き直さない。見出しの横に「発火 HH:mm・集めた時刻 HH:mm」を並べて出す。
- **紐付け**: 既存の `POST /api/incidents/{id}/snapshots` と、インシデントの作成の `snapshot_ids` を使う。通知履歴の「インシデントを作る」（`AlertIncidentActions`）は、材料の行があればその ID を `snapshot_ids` に入れる。

### 4.9 出力（PR E2）

- `_generate_saved_export`（1.4）の `snapshot_kind == "manual"` の条件を外し、自動の行も結果があれば出力できるようにする。結果が無い行は今と同じく 409。
- 自動の行の報告書には、「条件」の節の下に「アラートの根拠」の節を足し、`trigger_evidence` のルール名・鍵・発火の時刻・詳細を書く（investigation-export の 7 章の約束）。セルは無害化の規則（200 文字、コードスパン）に従う。
- `evidence_payload` は ZIP に `evidence.json` として入れる。報告書には件数と 2 つの時刻だけを書く。

### 4.10 範囲の線引きと限界

- インシデントの下書きは作らない。インシデントは人が作る（incident-records の 429 行）。
- 通知の本文の組み立てに失敗すると、スナップショットも材料も作らない（1.3。今と同じ）。

## 5. Issue #578: 調査資料の追加

### 5.1 タイムラインの結果に足す 3 つ

`IncidentTimelineViewResponse`（`api/schemas/incident_timeline_view.py:499-519`）に、省略できる項目を足す。既定は None にし、保存済みの結果も読めるようにする。None の項目は直列化で外す（PR G1 のレビューで決めた。null の 4 つの欄だけで約 84 バイト増え、この PR の前に通った要求が 413 になっていたため）。

| 項目 | 入れる条件 | 中身 |
|------|------|------|
| `impact` | 要求で対象を moid（`entity_moid`）で絞ったとき。名前の部分一致（`entity`）だけで絞ったときは入れない | `get_inventory_impact` の結果（対象の時点は、起点、最初の兆候、期間の始まりの順。画面の既定 `defaultImpactTime` にそろえた。PR G1 で「期間の終わり」から直した）。期間中の関係の変化も入る。LUN のグループは入れない |
| `top_vms` | moid で絞った対象がホストのとき | `get_top_vms` の上位 5 台と、ホストの指標の最大値 |
| `alarm_intervals` | いつも（vCenter と moid で絞ったときはその対象だけ） | 期間に重なるアラームの区間。重大を先、発生の新しい順。読んだ範囲の vCenter ごとのアラームの観測の状態（`observations`）も入れる（PR G1 のレビューで足した。区間が 0 件のときに「無かった」と読ませないため） |

- 4 つ目の診断の結果は、スナップショット（期間の単位）ではなくインシデントに属するので、タイムラインの結果には入れない。インシデントの出力に入れる（5.4）。
- 集めるのは、タイムラインを開いたときではなく、サーバーが保存と出力をするときだけ（8.1 の (m)）。
  - 手動の保存（`post_manual_snapshot`）は、サーバーが集計し直して保存する（1.4）。この経路と、タイムラインの出力（`POST /export`）と、発火時の材料（4.3）の経路でだけ、内部の引数で 3 つを集める。
  - 画面からの要求（`IncidentTimelineViewRequest`）には項目を足さない。`view_request_payload` にも残さない。残すと、開き直したときの自動更新が毎回重くなる。

### 5.2 画面と報告書

- タイムラインの出力の報告書（`_report`）の「ハイライト」の次に、節「影響範囲」「原因の候補の VM」「期間のアラーム」を足す。表は 20 行まで、超えたら「全 N 件のうち 20 件。全件は result.json」と書く（インシデントの出力の `TABLE_LIMIT` の書き方に合わせる）。
- 保存したスナップショットを開いたとき、結果に `alarm_intervals` があればそれを「保存した時点の区間」として出す。無い古い結果は、今の動き（表から引き直し、「別途取得」と出す。alarm-history の 249 行）のまま。影響範囲と原因 VM も同じ分け方にする（`TimelineImpactSection.tsx`・`TimelineTopVmsSection.tsx`）。

### 5.3 8 MiB の上限

- 足す 3 つに、節ごとの件数の上限を置く。影響範囲は 1 グループ 200 件（今の上限）、原因 VM は 5 台、アラームの区間は 200 件。切ったら、節に `total` と `truncated` を入れ、画面と報告書に「全 N 件のうち M 件」と出す。
- 判定は、各経路の最後の判定と同じ数え方で測る。保存は `_json_utf8_size`（`api/routes/incident_timeline.py:84-85`）、今の表示の出力は `_json(...)` の長さ（`services/incident_timeline_export.py:782-784`）。今の表示の出力の判定は ZIP のときだけで、Markdown と保存した結果の出力には判定が無い。PR G1 もこの分け方を変えず、Markdown の今の表示では 3 つをすべて入れる（報告書の表は 20 行まで）。
- 先に、足す前の結果だけで判定する。超えていれば今と同じ扱い（手動の保存は 413、今の表示の出力は 413）。超えていなければ、影響範囲 → 原因 VM → アラームの区間の順に、足しても上限に収まる節だけを足す。足せなかった節は `omitted_sections` に名前を入れ、報告書の該当の節に「大きさの上限のため入れていません」と書く。`omitted_sections` の数バイトも含めて測る。名前さえ入らないとき（数十バイトの帯）は、足す前の結果をそのまま保存する。`omitted_sections` の欄が無い保存はこの機能の前の保存と区別できないので、報告書は「この機能の前の保存、または大きさの上限のため入れていません」と書く。こうすると、今まで通った要求は通り続ける（足す前の結果は、この PR の前と同じバイト数）。
- 発火時の材料の `evidence_payload` も同じ考えで 8 MiB に収める（4.2）。

### 5.4 診断の結果を含めるかを選ぶ

- 入れる先は、インシデントの出力（`GET /api/incidents/{id}/export`）にする（8.1 の (k)。Issue #578 の本文の「調査資料」からの読み替え）。診断の実行はインシデントに属し、タイムラインの出力は期間の単位だからである。
- 問い合わせの引数 `include_diagnostic_output`（真偽、既定 false。8.1 の (e)）を足す。既定は今のまま（出力・コマンドライン・接続先は入れない）。真のときだけ、実行ごとの stdout と stderr を入れる。
  - Markdown: 診断の節の各実行の下に、コードブロックで先頭 4 KiB ずつ。切ったら「先頭 4 KiB。全文は ZIP の diagnostics/」と書く。
  - ZIP: `diagnostics/{実行の番号}-stdout.txt`・`-stderr.txt` を全文（保存した分。保存は受け取った先頭 64 KiB・16 KiB）。
  - 全体の上限: 出力の合計を 4 MiB までにする。100 件 × 80 KiB で約 7.8 MiB になりうるので、新しい順に入れ、超えた分は「上限のため入れていません」と一覧に書く。
- 権限: インシデントの出力の今の権限（viewer 以上、1.7）と同じにし、新しい権限の分岐は作らない（8.1 の (l)）。viewer は今も、診断の結果の API で stdout と stderr を読めるからである（1.7）。
- 画面: インシデントの詳細の「調査資料を出力」の操作の横に、チェック「診断の出力を含める（IP・WWN・利用者名を含むことがあります）」を足す。既定はオフ。
- これは診断の計画書の 10 章の決定（出力は資料に入れない）を変える。既定はオフで、選んだときだけ入れる。チャット（LLM）には今も渡さない。

#### H で決めたこと（2026-12-11、PR H の実装）

- **出力の読み方:** 詳細を読む関数（`read_incident_detail`）は今のまま stdout と stderr を読まない（defer）。引数が真のときだけ、ルートで実行の ID・stdout・stderr を別に読み、生成の関数に渡す。詳細の API の型（`DiagnosticRunRead`）には出力を足さないので、詳細の API・LLM の材料の分類は変わらない。
- **4 MiB の測り方と順:** 実行ごとの stdout と stderr の UTF-8 のバイト数の和で測る。`started_at` の新しい順（同じなら ID の大きい順）に、収まる実行だけを入れる。入らない実行は飛ばし、そのあとの小さな古い実行は収まれば入れる（5.3 の「足しても上限に収まる節だけを足す」と同じ考え）。1 件の中で stdout だけ入れることはしない。報告書と ZIP で、入れる実行は同じにする。
- **報告書の形:** 診断の節の表は今のまま（古い順）。表の後に、実行ごとに `### 実行 ID n: 時刻 表題（ホスト）` の小見出しを置き、標準出力と標準エラーの順にバイト数とコードブロック（先頭 4 KiB を文字の境目で切る）を書く。表の行の下には置けないため、小見出しにした。
- **切ったことの書き方:** 4 KiB で切ったときは「先頭 4 KiB。全文は ZIP の diagnostics/n-stdout.txt にあります。」（Markdown で出したときは「ZIP で出力したときの」）。保存のときに切り詰めた出力（`stdout_truncated`・`stderr_truncated`）は「全文」と呼ばず「保存した分」とし、「保存のときに、受け取った出力の先頭 64 KiB（16 KiB）だけを残したため、それより後の出力は残っていません。」と書く（レビューで直した。保存の上限は受け取ったバイト数に当て、読めない UTF-8 を置き換えると保存した文字列は少し超えうるため、「64 KiB まで」とは書かない）。上限で入れなかった実行は、節の冒頭に件数を書き、その実行の小見出しの下に「出力の合計の上限のため、この実行の出力は入れていません。画面の診断の結果で確かめてください。」と書く。
- **0 バイト:** 「記録された出力は 0 バイトです。」と書き、「なし」「異常なし」と読める文にしない。実行の前に終わった行（`executed` が偽）には「コマンドを実行する前に終わりました。」を添える。0 バイトの出力は ZIP にファイルを作らない。
- **ZIP の JSON:** `incident.json` の `incident.diagnostic_runs` は今の列のまま。引数が真のときだけ、最上位に `diagnostic_output`（`limit_bytes` と、実行ごとの `id`・`included`・`stdout_bytes`・`stderr_bytes`・`stdout_truncated`・`stderr_truncated`）を足す。本文は入れない。
- **報告書の冒頭:** 引数が真で、入れた出力が 1 件以上あるときだけ「診断の出力（IP・WWN・利用者名を含むことがあります）が入っています。」を足す（レビューで直した）。真でも入れた出力が無いときは、実行があれば「診断の出力を含める指定で出力しましたが、入れた出力はありません（理由は「診断の実行」の節にあります）。」、実行が無ければ「診断の出力を含める指定で出力しましたが、診断の実行が無いため、入れた出力はありません。」と書く。「異常なし」と読める文にしない。
- **読む量（レビューで検討し、今の形のまま）:** 大きさだけを先に DB で数えて入れる実行の本文だけを読む形にはしない。実行は 1 インシデント 100 件まで、1 件は受け取った先頭 64 KiB と 16 KiB までなので、全件でも約 8 MiB（保存結果の上限と同じ桁）である。DB の側で UTF-8 のバイト数を同じ値で安く取れない（PostgreSQL の `octet_length` は DB の文字コードのバイト数で、SQLite は `length(CAST(… AS BLOB))` と書き分けが要る）。値がずれると、上限の判断と報告書のバイト数・ZIP の中身が食い違う。理由は `api/routes/incidents.py` の `_diagnostic_outputs` にも書いた。
- **監査とログ:** 近い経路（インシデントの出力、診断の結果の API）はどちらも監査の記録を書いていないので、足さない。出力の 1 行のログ（`run_export`）に `diagnostic_output=included|excluded` だけを足し、名前・出力は書かない。
- **画面:** チェックは、インシデントの詳細の上の出力の操作のまとまりの中（ボタンの後ろ）に置き、スナップショットの行の出力には付けない。診断の実行が 0 件でも出す（出しても結果の節は「なし」のまま）。出力のあいだは変えられない。別のインシデントを開くとオフに戻る。チェックは選んだときの出力の対象に結び付けて持ち、詳細の部品を作り直さなくても（親の `key` に頼らなくても）対象が替わればオフに戻る（同じインシデントに戻ってもオフ）。ほかのタブへ移ると（`visible` が偽になると）オフに戻す（レビューで足した）。チェックを入れたときだけ `include_diagnostic_output=true` を付け、オフのときは引数を付けない。
- **引数の値:** FastAPI の真偽の読み方に従う（`true`・`false`・`1`・`0` など）。読めない値は 422。

### 5.5 Issue #577 の材料との共通化

- 影響範囲・原因 VM・アラームの区間を集める関数を、新しいサービス `services/timeline_context.py` の `collect_timeline_context` に置いた（PR G1）。入力は `(session, settings, vcenter_id, entity_moid, at, from, to)`（対象の種類は影響範囲と原因 VM の関数が自分で引くので受け取らない。影響範囲の時点 `at` を受け取る）、出力は 5.1 の 3 項目（区間は 200 件で切り、`total`・`truncated` 付き）。5.3 の大きさの判定は `fit_timeline_context` で、経路ごとの測り方を渡す。
- 手動の保存・出力（Issue #578）と、発火時の材料（Issue #577 の PR E1）の両方がこれを呼ぶ。PR G1 を PR D より先にすると、PR E1 は呼ぶだけになる（7 章の順）。

## 6. テスト

テストは SQLite で書く。CI の PostgreSQL のジョブ（`.github/workflows/ci.yml` の `auth-postgres`、237 行〜）は今 `tests/test_auth_postgres.py` だけを流す。PR A と PR D で、次の 4 つを新しいテストのファイル（例 `tests/test_detection_history_postgres.py`）に書き、同じジョブで流す（8.1 の (n)）。1 つ目は SQLite には無い仕組みで、残りの 3 つは SQLite のテストに加えて PostgreSQL でも流す。

- 記録のジョブが advisory lock を取れないとき、その回を飛ばす（PR A）。
- 一意の制約の衝突で、その鍵だけが戻り、ほかの鍵は書かれる（PR A。鍵ごとの `begin_nested`）。
- 通知履歴を消したときの `alert_history_id` の SET NULL（PR D）。
- 4.5 の数え方の問い合わせ（PR D）。

PR ごとの主なテスト。

- **重複しない保存（PR A）**: 同じ窓を 2 回記録しても行は 1 つで件数も同じ。窓をずらして続きの検知を記録すると、同じ行が延び、件数は増えたイベントの分だけ増える。前より早い時刻の検知で `first_utc` が下がる。幅より離れた検知は別の行になる。重ならない古い検知が、最も新しい行に吸い込まれない。1 回の中に同じ鍵の検知が 2 つあるとき（repeat の複数の一致）の扱い。`device_key` が空の行と、デバイスのある行が別に数えられる。まとまり（cluster・device）と単位が別に記録され、クラスタのまとまりが関係から作られる。`member_moids` の和集合で台数が正しく増え、見本に入らなかった既存のホストを新しいホストと数えない。500 台を超えると `member_overflow` が真になる。
- **窓の広げ方（PR A）**: 窓より古い `occurred_at` で新しい ID のイベントを入れると、次の回に記録される。広げる下限がイベントの保持期間で止まる。`omitted` の回でもカーソルが進む。vCenter ごとに問い合わせ、1 つの vCenter の `omitted` がほかに及ばない。
- **保持期間（PR A・D）**: `last_utc` が 90 日より前の記録が消え、新しいものは残る。0 で消えない。vCenter を消すと記録とカーソルも消える。通知履歴を消しても、材料の行と `IncidentSnapshot` の紐付けが残り、`alert_history_id` は NULL になる。インシデントに紐付いた材料は 90 日を過ぎても残る。マイグレーションの前後で、紐付けの入った DB の `incident_snapshots` の件数が変わらない。
- **過去の回数（PR B）**: タイムラインの検知とまとまりに `history` が付き、今の検知と重なる記録と同じ回の前半は数えない。鍵を 1 本の問い合わせで引く（問い合わせの数を数える）。`history` の無い保存済みの JSON が読める。一覧の API の並び、ページ、viewer の権限。
- **失敗しても通知が出る（PR D・E1）**: 材料の収集が例外を出しても、outbox の行が作られ、配信され、通知履歴に残る。SMTP が未設定の経路と、配信の初回の経路の両方で確かめる。軽い行の作成が失敗しても通知は出る。
- **上限（PR D・E1）**: 同じルールと鍵の 4 回目の発火が `skipped` になる。`skipped` と、材料も結果も空の `failed` は数えない。`evidence_payload` が残る `failed`（2 段目の失敗）は数え、その後の発火が `skipped` になる。24 時間たてばまた集まる。全体の上限も同じ数え方。PR D の間、ルールの API が `capture_evidence` を 422 で断る（PR E1c からは受け付ける）。
- **2 段の収集（PR E1）**: `pending` → `partial` → `complete` の移り。`capture_due_at` の前はタイムラインを集めない。503 では回数を増やさず次の回に回す。422・400 はすぐ `failed`。3 回の失敗で `failed`、集めた部分は残る。6 時間の期限で `failed`（期限切れ）。8 MiB を超えた結果は保存せず `failed`、材料は残る。`to_time` が縮まない。`view_request_payload` が対象で絞られている。2 段目が 1 回に 1 件。対象のルールでなければ行を作らない。
- **紐付け（PR E1）**: `pending`・`partial`・材料のある `failed` の行をインシデントに紐付けられる。材料の無い `skipped` の行は `no_result`。
- **出力（PR E2）**: 自動の行の結果を出力でき、報告書にアラートの根拠の節が出る。ZIP に `evidence.json` が入る。結果の無い自動の行は 409。
- **8 MiB（PR G1）**: 足した節の件数の上限と `total`。大きな影響範囲で、足せない節が `omitted_sections` に入り、報告書に注記が出る。足す前の結果で通っていた要求が、今と同じく保存・出力できる（退行しない）。足す前に超える要求は、今と同じ 413。`entity` だけで絞ったときは `impact` が入らない。`view_request_payload` に 3 つを集める指定が残らない。
- **診断の結果（PR H）**: 既定では出力が入らない（今のテストのまま）。真で、Markdown に先頭 4 KiB、ZIP に全文が入る。合計 4 MiB の上限と注記。viewer も真にできる。
- **画面（PR C・G2・F・H）**: Vitest で、カードの 1 行（初めて・N 回・None、記録の開始日）、詳細画面の区画、通知履歴のボタンの状態ごとの出し分け、2 つの時刻、チェックの既定。E2E は通知履歴から材料を開く流れを 1 本足す。

## 7. PR の分け方

- 1 つの PR はコードとテストで 1,000 行ほどまで。各 PR は単独でマージでき、テストが通る。
- 順:
  - A → B → C（Issue #574）。
  - G1 → G2（Issue #578 の 3 つ）。
  - G1 → D → E1 → E2 → F（Issue #577）。
  - H（Issue #578 の診断）は独立で、いつでも出せる。
- ロードマップの順（Issue #574 → Issue #577 → Issue #578）と違い、G1 を D より前に置く。5.5 の共通の関数を先に作るためである。
- マイグレーションは PR A（2 つの表）と PR D（1 つの表）にある。どちらも `op.create_table` だけで、既存の表は変えない。並行する Issue #555 も足す予定なので、**親（`down_revision`）は着手のときに、その時点の先頭に付け替える**。今の先頭は `a573a1b2c3d4`（1.10）（計画を書いた時点。PR D は `a555c1b2c3d4` を親にした）。
- PR D を単独でマージしても `pending` の行は作られない。ルールの API が `capture_evidence` を受け付けるのは PR E1 からである（4.6。PR E1c で受け付けた）。

| PR | 内容 | 目安の行数 | マイグレーション |
|----|------|------|------|
| A | 検知の記録の表と、記録のジョブ（窓の広げ方を含む） | 約 1,000 | あり |
| B | 過去の回数を返す API | 約 600 | なし |
| C | 過去の回数の画面 | 約 600 | なし |
| G1 | 3 つを集めるサービス・スキーマ・保存と出力 | 約 750 | なし |
| G2 | 3 つの画面の出し分け | 約 450 | なし |
| D | 発火時の材料の表と、軽い行の作成・上限 | 約 700 | あり |
| E1a | 材料を集めるジョブの 1 段目と期限 | 約 900 | なし |
| E1b | 2 段目・紐付けの条件 | 約 1,000 | あり |
| E1c | `capture_evidence` の受け付け | 約 400（見込み） | なし |
| E2 | 自動の行の出力・報告書・`evidence.json` | 約 400 | なし |
| F | 発火時の材料の画面と API の項目 | 約 800 | なし |
| H | インシデントの出力に診断の結果を選んで入れる | 約 500 | なし |

### PR A: 検知の記録の表と、記録のジョブ（約 1,000 行）

- 触るファイル: `db/models.py`、`alembic/versions/`（新規。記録の表とカーソルの表）、`services/event_patterns/history.py`（新規。3.3 の規則と 3.4 の窓）、`jobs/scheduler.py`（ジョブと削除の呼び出し）、`services/ingestion.py`（`purge_old_detection_records`）、`settings.py`（間隔・窓・保持の 3 つ）、`docs/operations/`（設定の説明）、テスト、PostgreSQL のテスト、`.github/workflows/ci.yml`（PostgreSQL のジョブにファイルを足す）。
- 窓の広げ方（3.4）は、カーソルの表（列 4 つ）と、窓の始まりを下げる 1 本の問い合わせで、テストを含め約 150 行の見込み。PR A の 1,000 行に収まるので入れる。着手して超えそうなら、窓の広げ方を PR A2 に分け、その間は 10 章のリスクに書いた取りこぼしが残る。
- 主なテスト: 6 章の「重複しない保存」「窓の広げ方」「保持期間」の記録の分と、PostgreSQL の 2 つ。

### PR B: 過去の回数を返す API（約 600 行）

- 触るファイル: `services/incident_timeline_view.py`（`_detected_pattern_item` とまとまりに `history`）、`api/schemas/incident_timeline_view.py`、既存の `api/routes/event_patterns.py`（一覧の API）、`services/event_patterns/history.py`（読み取り）、テスト。
- 主なテスト: 6 章の「過去の回数」。

### PR C: 過去の回数の画面（約 600 行）

- 実装では、テストと文書を含めると 1,000 行を超える見込みのため、C1（タイムラインのカード）と C2（対象の詳細画面の一覧）に分けた。
  - C1: zod の `history`（キーの無い保存済みの結果も読む）、カードの 1 行（単独の検知・まとまり・メンバー）、保存した値の印、Vitest と E2E、利用者ガイド・画面内の使い方・CHANGELOG。
  - C2: 一覧の API のクライアントと zod、`EntityDetectionHistorySection`（読み込み中・失敗・0 件・`not_recorded`・続き・先頭から読み直す）、行からその時刻のタイムラインを開くリンク、カードから対象の詳細画面の一覧を開く入口（パターンで絞るなら `entityDetailHash` に引数を足す）。
- C1 の決定:
  - 文言: 1 行の頭に「過去の検知:」と付け、ほかのメタの行と見分ける。見えている行の記録の始まりは日付だけ、前回は月日と時刻にし（1366・1280px で 1 行に収める）、日時の全体は行の title と「説明」の中に置く。回数は目安なので、2 回以上は「約 N 回」、1 回は「1 回（目安。前回 …）」、0 回は「記録の始まり（日付）以降の記録では初めて」と書く。
  - 記録の始まりは画面で計算し直さず、サーバーの `recorded_since`（保持期間と合わせた値）をそのまま使う。
  - 「初めて」は `status=recorded` かつ `count=0` のときだけ。記録していないときは「回数は不明（理由）」と短く書き、まとまりのカードでも 1366px で 1 行に収める（レビューの C1-a）。知らない `status`・`reason` や回数の無い応答は「回数は不明（記録していない）」にする（zod は `status`・`reason` を文字列で受ける）。
  - 前回の日時は今年でないときだけ年を付ける。保存した結果は行の頭を「過去の検知（保存した時点）:」にし、行末のかっこと重ねない。
  - メンバーの回数は、同じ応答の `detected_patterns`（上位 20 件）から、パターン・vCenter・対象・デバイス・始まり・終わりの一致で引く。引けないメンバーには何も出さない。
  - 目安であることと、原因が同じとは限らないことは、カードの「説明」の中に書く（カードの高さを 1 段落分に抑えるため）。
  - 調査資料の出力（Markdown）・コピーの文・インシデントに追加の要約には入れない（3.5 のとおり。画面の文の組み立ては `selectionSummary` などを変えていない）。
- C2 の決定:
  - 区画は「直近のイベントと構成の差分」の次に、対象の種類によらず出す。画面の期間では絞らない（記録は保持期間の 90 日分を引く）。
  - 続きはカーソルで読み足し、続きを読んだ後に「先頭から読み直す」を出す。続きを読んだ後はパネルの自動の読み直しを止める（読み足した行を消さない）。続きの失敗は読んだ行を残して理由を出す。
  - `not_recorded` の理由ごとの文は表の上に出し、0 件を「無い」と言い切らない。知らない理由は「記録していないため、一覧がすべてとは限りません。」にする。壊れた応答は zod で弾き、一覧の失敗と同じく理由と再試行を出す。
  - 行のタイムラインのリンクは、その回の始まりの 30 分前から終わりの 30 分後までを固定の期間にし、始まりを起点、対象を moid で絞る。
  - カードの入口は、単独の検知とホストごとの検知のカードの「過去の検知: …」の行そのもの（行全体をリンクにする。行を増やさないのでカードの高さは変わらない。レビューで「説明」の中のリンクから改めた。操作の行に置くと 1366px でも折り返し、カードが 52px 高くなったため）。`not_recorded` の行もリンクにする（止める前の記録が残っていることがある）。名前は見えている文にホスト名を添える（「…（esx-01 の過去の検知の一覧を開く）」）。`entityDetailHash` の `pattern` で絞る（まとまりの行はリンクにしない。一覧が対象で引くのは検知の単位だけのため）。期間を変えても `pattern` は残す。`pattern` があるときは、読み込んだ後に区画を画面に入れ、区画の見出しに焦点を置く（条件ごとに 1 回）。URL の `pattern` はパターンの ID の形（英小文字・数字・ハイフンの 64 文字まで）だけ読む。
  - 区画の下にイベントの保持期間（App の設定）と記録の保持期間（応答の `window_days`）を書く。
  - 続きを読んだ後の読み直しの停止は、続きを読み足した一覧（または読み足している途中）を出している間だけ効かせる。条件が変わって 1 ページ目に戻ったら止めない（同じ条件に戻っても止めない）。止めている間は、そのことと「先頭から読み直す」で再開することを注記に書く。新しい 1 ページ目が届いたら、読み込み中の古い続きは捨てる。
  - 絞ったパターンを API が知らない（422）ときは、再試行ではなく「このパターンは知らない ID です（ID）。すべてのパターンを表示してください。」と **すべてのパターンを表示** を出す。絞って 0 件のときは、パターンの一覧（`GET /api/event-patterns`）から題を引く（引けなければ ID）。
  - 終わりが始まりと同じ日（設定のタイムゾーン）なら、終わりは時刻だけにする。タイムラインのリンクの名前には始まりの日時を入れる（「その時刻のタイムライン（日時 から）」）。続きで読み足した件数は `role="status"` で読み上げる。0 件の記録の始まりは、カードと同じ日付の形にする。

- 触るファイル: `frontend/src/panels/timeline/TimelineHighlights.tsx`、`frontend/src/panels/entity/entitySections.tsx`、新しい区画 `frontend/src/panels/entity/EntityDetectionHistorySection.tsx`、API の型、Vitest。
- 主なテスト: カードの 1 行の出し分け、区画の表とページ、明暗のテーマ。

### PR G1: 3 つを集めるサービス・スキーマ・保存と出力（約 750 行）

- 触るファイル: `services/timeline_context.py`（新規。5.5）、`api/schemas/incident_timeline_view.py`（応答の 3 項目）、`services/incident_timeline_view.py`（内部の引数）、`api/routes/incident_timeline.py`（手動の保存と出力で集める、5.3 の判定）、`services/incident_timeline_export.py`（報告書の節）、テスト。
- 主なテスト: 6 章の「8 MiB」。

### PR G2: 3 つの画面の出し分け（約 450 行）

- 触るファイル: `TimelineSnapshotSection.tsx`・`TimelineImpactSection.tsx`・`TimelineTopVmsSection.tsx`・`AlarmClueCards.tsx` まわり（保存した値と引き直しの出し分け、「全 N 件のうち M 件」と外した節の表示）、Vitest。
- 実装で決めたこと（PR G2）。
  - 出し分けは `panels/timeline/timelineSavedContext.ts` の 1 か所で決める。`omitted_sections` の欄が無い保存（この機能の前、または外した節の名前さえ入らなかった保存）は、今までどおり現在の記録から引き直し、「この機能の前の保存、または大きさの上限のため、保存した結果に入っていません。」と添える。欄があれば引き直さない（名前が入っていれば「大きさの上限のため入れていません。」）。
  - 実際に触ったのは `TimelinePanel.tsx`・`TimelineImpactSection.tsx`・`TimelineTopVmsSection.tsx`・`alarms/AlarmHistory.tsx`。`TimelineSnapshotSection.tsx`・`AlarmClueCards.tsx` は変えていない（アラームの手掛かりは保存した結果を開いている間は選べないので、出し分けが要らない）。
  - 影響範囲と負荷の高い VM は、今の部品から描く部分だけを切り出して共有し、保存した値の部品（`SavedImpactSection`・`SavedTopVmsSection`）を足した。保存した影響範囲は時点を切り替えられない。マウントの変化とパスと LUN の変化は保存していないので出さない。
  - 負荷の高い VM が無く、影響範囲の対象がホスト以外と分かっているときは、今の表示と同じく欄を出さない。種類が分からない（影響範囲が無い・外した）ときは「対象の種類が分からないため入れていません。」と出す。
  - 期間のアラームは、保存した区間を今の 1 ページ目と同じ形にして、表・グラフの横棒・見出しの件数で共有する（現在の記録は読まない）。重大と警告の件数は保存した区間から数える。保存した区間は上限で切れていても「さらに表示」は出さず、「全 N 件のうち M 件を保存しています」と書く。切れているとき、グラフの上のボタンの件数は `total` を使い、見出しの重大・警告は保存した分から数えて「（保存した M 件から数えています。全 N 件）」と添える（重大を先に並べて切るので、切れた分は警告であることが多く、添えないと「警告 0 件」が無かったと読めるため）。
  - 期間のアラームが無く、外した節にも名前が無いときは、報告書と同じく「入れていません。」とだけ書く（理由が分からない）。
  - レビューで決めたこと。区間があり観測していない vCenter があれば、報告書と同じ「アラームの観測（保存の時点）: …。観測していない間の区間は入っていません。」を出す。観測の状態は vCenter が 1 つなら報告書と同じ 1 文、2 つ以上なら vCenter ごとの箇条書きにする。件数は `max(total, items の件数)` で読む。切れているときの重大のバッジは「保存した M 件のうち重大 n 件」、見出しは「保存の時点・保存した M 件のうち警告 n 件（全 N 件）」にする（上の「保存した M 件から数えています」から改めた）。値が無いときの見出しは「保存した結果に入っていません」だけにする。区画の注記は節ごとの値の有無に依らない「保存した結果を開いています。構成の差分は、現在取得できる記録を参照しています。」にする。保存した影響範囲には「マウントとパスの変化は保存していません。」と、保存した値の最後の収集の時刻を添える。
  - 区間が 0 件の文は報告書と同じ「記録された区間はありません（アラームの観測（保存の時点）: …）。」にし、観測していない vCenter があれば「観測していないため、アラームが無かったとは言えません。」を添える。「この期間に発生していたアラームはありません」は保存した区間では出さない。
  - 新しい値は LLM の下書き・チャットへ渡す項目に入れない（渡す項目は変えていない）。

### PR D: 発火時の材料の表と、軽い行の作成・上限（約 700 行）

- 触るファイル: `db/models.py`（新しい表）、`alembic/versions/`（新規、`create_table`）、`services/incident_timeline_snapshot.py`（材料の行・上限・`view_request_payload` の保存）、`services/alerting/notification_outbox.py`（`alert_history_id` を渡す）、ルールの `config` の検証（`capture_evidence` を 422 で断る）、`settings.py`（2 つの上限・後ろの幅・期限）、`services/ingestion.py`（`evidence_payload` の削除）、テスト、PostgreSQL のテスト。
- 主なテスト: 6 章の「失敗しても通知が出る」（軽い行の分）「上限」「保持期間」の材料の分と、PostgreSQL の 2 つ。
- **PR D で決めたこと**（計画に無かったもの）:
  - **計画書と違えたこと**: `event_pattern` のタイムラインは moid で絞らない（4.6 を改めた。理由は 4.6）。PR D は API から届かないので、PR E1 の前なら戻せる。
  - `metric_threshold` の対象は vCenter と moid だけで絞り、名前（`entity`）は入れない（名前を引く問い合わせを発火の経路に足さない）。moid が `IncidentTimelineViewRequest` の上限（256 文字）を超えるときは vCenter だけで絞る。そのほかの種類（`event_score` など）と鍵を読めない行は絞らない。
  - `view_request_payload` の期間は、スナップショットの行と同じ（発火の `lookback` 時間前から通知の時刻まで）。`anchor` は発火の時刻。`build_request_payload` には `vcenter_id` だけを合わせる。後ろの幅（30 分）まで延ばすのは PR E1 の 2 段目（4.3 の 3）。
  - `capture_evidence` は値が `true` そのもののときだけ集める。API は `false` も含めて、キーがあれば 422 にする（PR E1 までに保存した値が残らないように。PR E1c で外した）。読み込み（import）と変更（PATCH、版が合うとき）も同じ。
  - 材料の行は `save_snapshot` の外側のセーブポイントの中で、スナップショットを flush した後に、内側のセーブポイントで作る。内側の失敗（上限の数え方の問い合わせを含む）はログに残して戻し、スナップショット・通知履歴・配信は続ける。ルールの `config` は別のセーブポイントで読み、読めない（ルールが消えた・失敗）ときは材料を集めず、スナップショットは今までどおり作る。材料の対象の計算と表示の条件（`view_request_payload`）の構築で例外が出たときも、材料を集めないだけにし、スナップショットは今までと同じ形で作る（レビューで直した）。材料の行の flush は `without_values` で包み、失敗のログは例外の型と制約の名前だけにする（traceback を出さない。`context_key` は「Alert snapshot failed」と同じ水準で残す）。材料を集めないルールでは、増えるのはこの読み取り 1 本だけで、スナップショットの行は今までと同じ（`view_request_payload` は入れない）。
  - 時刻の列は `UtcAwareDateTime`（DDL は `DateTime(timezone=True)` と同じ）。上限は `created_at` を 24 時間の窓で比べ、SQLite では文字列として比べるので、UTC にそろえて保存する必要がある。PR A の表は比べ方が違う（時刻の範囲の重なりを ID と組み合わせて読む）ので、既存の形のまま。
  - `capture_status` に CHECK 制約（`ck_alert_evidence_captures_status`）を付けた。`snapshot_id` の一意は名前つき（`uq_alert_evidence_captures_snapshot_id`）。ORM の関係（relationship）は付けず、消すときの SET NULL と CASCADE は DB の外部キーに任せる。
  - `skipped` の理由（`capture_error`）は「上限: 同じルールと対象の材料は 24 時間に N 件まで」「上限: 材料は全体で 24 時間に N 件まで」。先にルールと鍵の上限を見る。
  - 期限の設定の名前は `alert_evidence_deadline_hours`（既定 6、1〜48）。`alert_evidence_after_minutes`（既定 30、1〜360）より長くないと起動しない。上限は `alert_evidence_max_per_key_per_day`（3、1〜100）と `alert_evidence_max_per_day`（50、1〜1000）。
  - 材料の行の `created_at` は、通知の経路の今の時刻（`enqueue_notification` と `_deliver_one` の `now`）。
  - 保存結果の保持期間で材料を消す UPDATE は、`purge_old_incident_timeline_snapshot_results` の戻り値（件数）に入れない（スナップショットの結果の件数のまま）。

### PR E1: 材料を集めるジョブと、紐付けの条件（約 900 行）

- **2026-12-11 に E1a と E1b に分けた**（1 つでは 1,000 行を超える見込みのため）。E1a はジョブ・期限・1 段目、E1b は 2 段目・紐付けの条件・`capture_evidence` の受け付け（最後に足す）。E1a の間もルールの API は `capture_evidence` を 422 で断るので、行は作られず、ジョブは空振りする。

- 触るファイル: `services/alert_evidence.py`（新規。2 段の収集・期限・失敗の分け方）、`jobs/scheduler.py`、`services/timeline_context.py` を呼ぶ、`services/incidents.py`（`reference_snapshot` の条件）、ルールの `config` の検証（`capture_evidence` を受け付ける）、テスト。
- 主なテスト: 6 章の「2 段の収集」「失敗しても通知が出る」（収集の分）「紐付け」。
- **PR D のレビューの申し送り:** PR D の間はルールの API が `config.capture_evidence` を作成・変更・読み込みのどれでも 422 で断る。DB に直接 `capture_evidence` を入れたルールがあると、画面の編集（`config` を全部送る PATCH）も 422 になる。PR D では有効にする経路が無いので実害は無いが、`capture_evidence` を受け付ける PR（E1、または F）で、この 422 を外して解消する（PR E1c で解消した）。受け付けるときは、既定オフ・権限・監査・楽観ロックを既存のルールの編集にそろえる。

### PR E1a: 材料を集めるジョブの 1 段目と期限

- 触ったファイル: `services/alert_evidence.py`（新規）、`services/running_tasks.py`（新規。ルートから観測を移した）、`api/routes/running_tasks.py`、`services/timeline_context.py`（区間の読み取りを `read_alarm_intervals` として公開）、`jobs/scheduler.py`（`collect_alert_evidence`、60 秒ごと）、テスト（`tests/test_alert_evidence_job.py`、`tests/test_scheduler_job_options.py`、`tests/test_storage_nfs_not_exported.py` の一覧）。
- **PR E1a で決めたこと**:
  - **計画書と違えたこと 1（集める場所）**: 影響範囲・原因 VM・アラームの区間を、1 段目で `evidence_payload` の 3 つの節 `impact`・`top_vms`・`alarm_intervals` にも残す（4.2 の表は結果だけに置いていた。4.3 の 2 は 1 段目で集めるとしていた）。障害パターンと `event_score` の行は vCenter だけか絞らずにタイムラインを集めるので、2 段目が行数の上限（422）に当たりやすく、結果だけに置くと失われるため。影響範囲の時点は発火の時刻、区間の期間はスナップショットの期間。2 段目でも結果に入れるかは E1b で決める。
  - **3 つの節に分けた（レビューで直した）**: 1 つの `context` の節では、対象が無いときにも「集めた」になり、`event_score` では全 vCenter の区間を読んでいた。節ごとに `collected`・`not_collected`（理由）・`failed` を持たせる。影響範囲は vCenter と対象が要る。原因 VM は対象がホストのときだけ（在庫に無い・ホストでないは「ホストのときだけ」）。区間は vCenter が分からないときは集めない（理由は「vCenter が分からない」）。vCenter が分かり対象が無いときは、その vCenter の区間だけ。vCenter が消えたときはどの節も「vCenter が見つかりません」。
  - **計画書と違えたこと 2（パスと LUN）**: Issue #562 のマウントの状態は残すが、LUN とパス（IQN・WWN・デバイス ID）と NFS の接続先は集めない。材料は PR E2 で調査資料の出力に入り、Issue #562 の線引き（`tests/test_storage_nfs_not_exported.py`）でこれらは出力に渡さないため。状態の変化も `ENTITY_STATE_RULES` のキーだけ（ストレージのキーは入らない）。
  - **計画書と違えたこと 3（検知の記録）**: 1 件ではなく、同じ鍵（vCenter・パターン・単位の種類・対象）の記録のうち発火の時刻までに始まったものを、新しい順に 20 件までと総数、vCenter の記録の状態（3.5 の `recording`・`recorded_since`・理由）で残す。通知の鍵にはデバイスの ID が無いので、デバイスを問わずに引く（デバイスが主語のパターンでは別のデバイスの記録も入る。行に `device_key` を残す）。記録のジョブは 5 分ごとなので、今の 1 回分はまだ記録されていないことがある。過去の回数（3.5 の幅で数える）は画面（PR F）で記録から数える。
  - **計画書と違えたこと 4（状態の変化の件数）**: 状態の変化は API の 1 ページ（200 件）までにし、`total` と `next_cursor` を残す（4.2 は 500 件）。
  - **材料の対象**（`evidence_subject`）: `metric_threshold` はタイムラインと同じ対象。`event_pattern` は鍵から決め、ホストの鍵はそのホスト、`@cluster/` はそのクラスタ、`@device/` は対象を決めない（4.6）。ほかの種類とルールが消えた行は、スナップショットの vCenter だけ。
  - **節ごとの状態**: `evidence_payload` の節（`running_tasks`・`entity_states`・`state_changes`・`storage`・`impact`・`top_vms`・`alarm_intervals`・`detection_records`）は、それぞれ `{"status": "collected", "data": ...}`・`{"status": "not_collected", "reason": ...}`・`{"status": "failed", "reason": ...}` のどれか。集めていない理由（vCenter が分からない、対象を 1 つに決められない、vCenter が消えた、障害パターンでない、ホストかデータストアでない、対象の種類が分からない（在庫に無い）、ホストでない、大きさの上限）を書き、「何も無かった」と読ませない。実行中のタスクは vCenter の観測の状態（`stale` など）も残す。最上位に `schema_version`（1）・`fired_at`・`captured_at`（行ごとに取る）・`late`（`capture_due_at` を過ぎて集めたときの `delay_seconds`、それ以外は null）・`omitted`。実行中のタスクと今の状態は集めた時点の値なので、節に `as_of`（集めた時刻）を書く。
  - **状態の変化の切り方**: 200 件を超えたら、画面の API と同じく新しい側の 200 件を残し、`order: newest_first` と `truncated: true` を書く（発火の時刻に近い側を残す案は、API の並びを逆にする問い合わせが要るので採らない。切れたことと向きは材料に残る）。
  - **検知の記録の状態が無いとき**: `recording` を null にし、理由（記録が始まっていない可能性）を書く。どの場合も「今の 1 回分はまだ記録されていないことがある」の注記を付ける。
  - **大きさ**: 手動の保存と同じ測り方（`json.dumps(..., ensure_ascii=False)` の UTF-8 のバイト数）で 8 MiB に収め、超えたら 状態の変化 → マウント → 今の状態 → 検知の記録 → 影響範囲 → 原因 VM → アラームの区間 → 実行中のタスク の順に節を外し、`omitted` に名前を書く。全部外しても超えるなら材料を保存せず（`partial` には進める）、`evidence_payload` に小さな印 `{"schema_version": 1, "too_large": true, "omitted": [全部の節]}` を残す（PR #680 のレビューで直した。最初は `capture_error` に注記を書いていたが、`capture_error` は `failed`・`skipped` の理由だけに使い、`complete` で消えるため。NULL だと保持期間の掃除で消した行と見分けられない）。印には集めた節が無いので `has_material` は False で、上限に数えず、期限切れ・失敗の文も「材料なし」の側になる（そのとき印は NULL にする）。
  - **1 回の実行**: 先に期限切れを閉じる（先に読み、当たる行があるときだけ UPDATE する。0 行の UPDATE でも SQLite は書き込みのロックを取るため、空の回は SELECT だけで終える。レビューで直した）。`pending` を `created_at` の古い順に 5 件まで、行ごとに時間の予算（30 秒）を確かめて集める。節ごとに短い読み取りのセッションで集め、書き込みは最後に別の短いセッションで 1 回だけにする（集計のあいだ SQLite の書き込みのロックを持たない）。書き込みは状態が `pending` のままのときだけ（`partial` にする）。時間の予算は行の前にだけ確かめ、行の途中では止めない。集計の数は書き込みの行数で数える（先に閉じられた行は数えない）。
  - **失敗**: 節の失敗はその節だけ（`failed` と例外の型の名前）で、行は `partial` に進む。ただし集めた節が 1 つも無く、失敗した節があるときは行の失敗にする（レビューで直した。材料の無い `partial` を作らない）。行の失敗（読み取り・書き込み）は SQL の `capture_attempts + 1` で数えて `pending` のまま次の回に回し、3 回で `failed`。数えるのは `pending` の行だけ。取り消し（停止）と一時的な DB の失敗（SQLite の `database is locked`、PostgreSQL の SQLSTATE `40001`・`40P01`・`55P03`）はそのまま次の回に回し、回数を増やさない。
    - **節の読み取りの一時的な失敗**（PR #680 の Codex の指摘で直した）: 節の失敗に変える前に `is_transient` で見分け、節に `transient: true` の印を付けて（文は今までどおり型の名前だけ）判断まで運ぶ。一時的な失敗の節が 1 つでもあれば、その回は保存せず、数えずに次の回へ回す（取り直す機会を捨てない）。ただし `capture_due_at` を過ぎてもロックが続くなら、集められた節だけで `partial` に進める（一時的な失敗の節は `failed` と印のまま。2 段目を止めないため）。回数ではなく時刻で区切るのは、続いた回数を数える列が無く、`capture_due_at` の後は 2 段目が待っているためである。集めた節が 1 つも無いうちは（一時的でない失敗の節が混ざっていても）進めず数えず、期限（`deadline_at`）まで取り直す。期限まで続けば、期限切れ（材料なし）になる。一時的な失敗の節が無く、集めた節も無いときだけ、今までどおり行の失敗として数える。書き込みの失敗は値を落とす前に一時的かを見分ける（`without_values` で作り直した文は型の名前だけで、ロックかを読めないため）。PostgreSQL の分け方は方言の写し方を読んで決めたもので、PostgreSQL では流していない。`capture_error` は決まった文と例外の型の名前だけ（「1 段目の収集に失敗しました（型）。」）。
  - **期限**: `deadline_at` を過ぎた `pending`・`partial` を `failed` にする。文は状態ではなく `evidence_payload` に `collected` の節があるかで分ける（レビューで直した）。ある行は「期限切れ: 期限までにタイムラインを集められませんでした。1 段目の材料は残しています。」で材料を残す。無い行は「期限切れ: 期限までに材料を集められませんでした。この行に材料はありません（何も無かったという意味ではありません）。」で、理由だけの材料は SQL の NULL にする（PR D の `count_alert_evidence_captures` は `evidence_payload` が残る `failed` を数えるので、実質の空を上限に数えない）。E1a には 2 段目が無いので、`partial` の行は期限で `failed` になる（API が断るので行は作られない）。
  - **ログ**: 行の ID・ルールの ID・節の名前・例外の型の名前とその連鎖（`__cause__`・`__context__`）の型の名前だけを書く（`RuntimeError<-OSError` の形）。鍵（vCenter の UUID と moid）・対象の名前・SQL のパラメータは書かない。書き込みは `without_values` で包む。
  - **import**: サービスはルートを import しない（レビューで直した）。実行中のタスクの観測（ルートの `_observations`）を `services/running_tasks.py` の `running_task_observations` に移し、ルートはそれを使う（ルートの振る舞いは変えない）。アラームの観測の状態はもとから `services/alarm_intervals.py` にあり、ルートの `_status` は別名だった。`services.alert_evidence` は状態の表を読むので、`tests/test_storage_nfs_not_exported.py` の `READERS` に入れ、守る側の入口（通知・出力・LLM など）から import で届かないことを固定した。`notification_outbox` はこのモジュールを import しない。
- **E1b への申し送り**:
  - 2 段目の 422（行数の上限）: 期間を 1 段だけ狭めて（例: 発火の前 30 分から `capture_due_at` まで）集め直し、それでも超えたら `failed`（理由に「行数の上限」と、1 段目の材料は残していることを書く）にする案を推す。狭めたときは両方の期間を残す。E1b の着手のときに決める。
  - `event_score` の鍵は `event_type` だけなので、上限（4.5）は vCenter と対象をまたいで分け合う。
  - 2 段目でスナップショットの `to_time` を延ばすと、自動の行の重複の判定（from・to・timestamp・`trigger_id`）の鍵が変わる。同じ発火で `save_snapshot` をもう一度呼んでも 1 件のままになることをテストで確かめる。
  - `capture_evidence` を受け付けるのは E1c にする（E1b から分けた。既定オフ・admin 限定・監査・楽観ロックは今のルールの編集のまま）。
  - 2 段目は `evidence_payload` を上書きしない（1 段目の材料と `schema_version` をそのまま残し、タイムラインの結果はスナップショットの `result_payload` に置く）。
  - 2 段目の書き込みも、0 行の UPDATE を出さない（対象の行を先に読む）。一時的な DB の失敗は数えない。
  - サービスはルートを import しない（`api.routes.incident_timeline` の `_storage_payload` などは、使うならサービスに移す）。

### PR E1b: 2 段目（タイムライン）と紐付けの条件

- **2026-12-11 に E1b と E1c に分けた**（求めた期間の列のマイグレーションを足して 1,000 行に近づいたため）。E1b は 2 段目・紐付けの条件・マイグレーション、E1c は `capture_evidence` の受け付け（既定オフ・admin 限定・監査・楽観ロック、設定の全体の PATCH と出力・読み込みでの扱い）。E1b の間もルールの API は `capture_evidence` を 422 で断るので、行は作られない（テストは DB に直接ルールを入れる）。
- 触ったファイル: `services/alert_evidence.py`（2 段目）、`services/incident_timeline_storage.py`（新規。保存の形 `storage_payload`・大きさ `json_utf8_size`・上限 `MAX_SNAPSHOT_RESULT_BYTES` をルートから移した）、`api/routes/incident_timeline.py`（移した関数を使う。振る舞いは変えない）、`services/incident_timeline_snapshot.py`（重複の判定）、`services/incidents.py`（`reference_snapshot`）、`db/models.py`・`alembic/versions/a577e1b2c3d4_add_alert_evidence_requested_window.py`（`requested_from`・`requested_to`）、`jobs/scheduler.py`（ログに `second_stage`）、テスト（`tests/test_alert_evidence_timeline.py`、`tests/test_alert_evidence_end_to_end.py`、`tests/test_db_session_migrations.py`）、`.github/workflows/ci.yml`（PostgreSQL の手順に端から端までのテストを足す）。
- **PR E1b で決めたこと**:
  - **2 段目は `evidence_payload` に書かない**。1 段目の材料・`omitted`・`schema_version` はそのまま残す。タイムラインの結果はスナップショットの `result_payload` に、手動の保存と同じ形・同じ切り詰め・同じ 8 MiB の判定で置く（`fit_timeline_context` で節を外して収める）。影響範囲・原因 VM・アラームの区間は、結果にも入る（手動の保存と同じ集計なので）。
  - **期間**: 求めた期間は `[元の from, max(元の to, capture_due_at)]`（縮めない）。スナップショットの `from_time`・`to_time`・`view_request_payload`・`build_request_payload` は、**実際に集めた期間**にそろえる（狭めたときに、画面と報告書が「求めた期間の全部を見た」と読まないように）。求めた期間は材料の行の `requested_from`・`requested_to` に置く。
  - **422（行数の上限）**: 始まりを `max(元の from, fired_at - 30 分)` に寄せて 1 段だけ狭め、集め直す。狭められない（始まりが既に 30 分前より後）か、狭めても 422 なら `failed`。狭めたかどうかは、`requested_from` とスナップショットの `from_time` の食い違いで決まる。文や印は持たせない（E2 と F が、この食い違いから文を作る）。
  - **`capture_error` は `failed` と `skipped` の理由だけ**。`complete` にするときは NULL にする（途中の失敗の文も消す）。テストで固定した。
  - **失敗の文は材料の有無で分ける**: 集めた節（`collected`）が 1 つでもある行は「…。1 段目の材料は残しています。」、無い行は「…。この行に材料はありません（何も無かったという意味ではありません）。」とし、材料の無い行の `evidence_payload` は SQL の NULL にする（上限に数えない。期限切れと同じ）。3 回目の失敗で `failed` にするときも同じ。**`failed` は「材料が無い」という意味ではない**: 2 段目の失敗では、1 段目の材料が残っていることが多い。
  - **失敗の分け方**: 503 は回数を増やさない（`busy`）。行数の上限・大きさ・条件の不正はすぐ `failed`（回数は増やさない）。一時的な DB の失敗（E1a と同じ見分け方）は回数を増やさない。そのほかは回数を増やし、3 回で `failed`。取り消しはそのまま伝える。
  - **書き込み**: 状態を条件にした UPDATE（`partial` のときだけ）で `complete` にし、1 行動いたときだけ、同じトランザクションでスナップショットを書く。集めている間に期限切れで閉じられたら、スナップショットに触らない。書き込みは `_write` を通す（値を落とす前にロックを見分ける）。対象の行は先に読むので、空の回は読み取りだけで終わる。
  - **重複の判定**: 材料の行がある自動の行は、期間で比べない（`timestamp_utc` と `trigger_id` だけ）。2 段目で期間を変えた後に同じ発火で `save_snapshot` を呼んでも 1 件のまま（端から端までのテストで確かめた）。
  - **紐付けの条件（4.8）**: 結果があるか、材料の行が `pending`・`partial`・`complete` か、`evidence_payload` が残っていれば紐付けられる。材料の無い `failed`・`skipped` と、結果の無い自動の行は今までどおり `no_result`。
  - **通知を待たせない**: 配信は材料のジョブを呼ばない。材料のジョブが落ちても、評価と配信は続く（端から端までのテストで確かめた。テストはジョブの関数 `collect_alert_evidence` を通す）。
  - **2 段目を動かす時刻（レビューで決めた）**: `capture_due_at` の直後ではなく、取り込みの遅れの分だけ待つ。選び出しは `capture_due_at + 余裕 <= now`。余裕は `max(EVENT_POLL_INTERVAL_SECONDS, PERF_SAMPLE_INTERVAL_SECONDS) + 60 秒`（既定で 360 秒）で、`Settings.alert_evidence_second_stage_margin_seconds` の 1 か所で計算する。期間の終わりは `capture_due_at` のまま（余裕の分は延ばさない）。起動時に `ALERT_EVIDENCE_AFTER_MINUTES × 60 + 余裕 < ALERT_EVIDENCE_DEADLINE_HOURS × 3600` を確かめ、満たさなければ起動しない（既定の間隔では、期限 6 時間に対して後ろの幅は 353 分まで）。
  - **期間は秒にそろえる（レビューで決めた）**: 発火の時刻には秒未満が付くので、2 段目の期間（求めた期間・狭めた期間）は秒に切り捨てる。スナップショットの 4 つの欄（`from_time`・`to_time`・`view_request_payload`・`build_request_payload`）・`requested_from`・`requested_to`・結果の `from_utc`・`to_utc` が一致する。
  - **1 段目が大きすぎた印（レビューで決めた。E1a のブランチで直した）**: 全部の節を外しても大きすぎた 1 段目は、`evidence_payload` に `{"schema_version": 1, "too_large": true, "omitted": [全部の節]}` を残す。`complete` でも残る。`has_material` は False なので、2 段目が失敗したときは「材料なし」の文にし、印は NULL にする。
  - **自動のスナップショットの結果を LLM に渡さない（レビューで決めた）**: 材料の行のあるスナップショットは、インシデントに紐付いていても、インシデントの LLM の材料（`saved_results`）に入れない（9 章の「材料を LLM に渡すことは範囲外」と、Issue #555 の「迷えば渡さない」）。`services/incident_llm_preview.py` の `read_copies` で除き、結果のあったものの数だけをプレビューの応答の `excluded_alert_evidence_results` に返す（名前は出さない。`unreadable_saved_results` と同じ流儀）。渡すかは別に決める。目印のテスト（`tests/test_incident_llm_preview_canaries.py`）で、自動の行の結果と材料の目印が、送る構造・対応表・`refs`・`input_summary` に出ないことを確かめた。
  - **1 段目の 3 回目の文**: 2 段目と同じく `failure_text` にそろえた（「失敗: 1 段目の収集に失敗しました（型）。この行に材料はありません（…）。」）。途中（`pending`）の文は今までどおり。
  - **先頭の行で詰まること（事実として書く）**: 2 段目は 1 回に 1 件で、`capture_due_at` の古い順に選ぶ。503（集計の枠）と一時的な DB の失敗は数えないので、その行は次の回も先頭で選ばれ、後ろの行は待つ。ただし、どちらの原因も行ごとではなく全体のもの（枠の取り合い・DB のロック）なので、先頭を飛ばしても後ろの行も同じ理由で失敗しやすい。数える失敗は 3 回で `failed` になって外れるので、永く詰まるのは全体の原因が続く間だけで、期限（6 時間）で必ず外れる。列を足さずに後ろへ回す形（`updated_at` を書く）は、ロックの最中に書き込みが要るので採らなかった。
- **後続への申し送り（レビューで明記）**:
  - (a) **E1c**: 設定の全体の PATCH（画面が `config` を全部送る）・エクスポート・インポートで、`capture_evidence` が黙って外れない・付かないこと。テストで固定する（E1c で固定した）。
  - (b) **LLM**: 上の「自動のスナップショットの結果を LLM に渡さない」は、Issue #555 の側で渡すかを決めるまでの扱い。
  - (c) **E2・F**: 狭めたかの判定は、`as_utc` を通した `requested_from` とスナップショットの `from_time` で比べる（結果の `from_utc` とは比べない）。秒にそろえてあるので、等しければ狭めていない。
  - (d) **F・E2**: 詳細の API は、2 段目の後は自動の行にも `result` を返す（F で画面を確かめる）。調査資料の出力は、自動の行には今も 409（E2 で変える）。
  - (e) **F**: `pending` のうちにインシデントに紐付けて、後で材料の無い `failed` になった行は、空の紐付けが残る。F で「集めきれなかった」と見せる。

### PR E1c: `capture_evidence` の受け付け

- 触ったファイル: `api/schemas/alerts.py`（`validate_alert_rule_config`）、`api/routes/alerts.py`（作成・変更・読み込みと監査）、テスト（`tests/test_alert_evidence_rules_api.py`・`tests/test_alert_evidence_api_flow.py`・`tests/test_alerts_api.py`）、文書。フロントは触らない（画面は F）。
- **PR E1c で決めたこと**:
  - **受け付ける種類**: 3 種類（`event_score`・`metric_threshold`・`event_pattern`）のどれでも受け付ける。どれも今の発火の経路で材料の行ができる（API で作った各種類のルールで `pending` の行ができることをテストで確かめた）。`event_score` はタイムラインを対象で絞らない（4.6 の「対象が解けない行」と同じ）。材料を集められない種類は今は無い。足すときは、その種類で `true` を 422 にする（黙って受けて何も集めない、にはしない）。
  - **値**: 真偽だけ。`"true"`・`1`・`null` などは 422。`false` は送ったとおり保存する（出力にもそのまま出る）。権限は admin だけ（今のルールの編集と同じ）。楽観ロック（`revision`）も今のまま。
  - **変更（PATCH）で黙って外れない・付かない**: 今の画面（`AlertRulesPanel.tsx` の `handleSaveEdit`）は、設定を変えたときだけ `{...rule.config, 変えた項目}` を送り、ほかの項目だけの変更では `config` を送らない。画面のスキーマは `config` を `z.record` で受けるので、知らない欄も保つ。だから今の画面では外れない。そのうえで、欄を知らないほかのクライアント（古い出力から組んだスクリプトなど）に備え、API の側でも、`capture_evidence` を含まない `config` では今の値を保つ。外すのは明示の `false` だけ。今の値は更新文の中で読む（更新前に読むと SQLite の同時更新で書き込み待ちと競合する、という今のルートの方針のまま）。オフのルールに欄の無い `config` を送っても付かない。
  - **出力・読み込み**: 出力（画面の `buildAlertRulesExportPayload`）は `config` をそのまま書くので、`true`・`false`・欄なしが往復で保たれる。読み込みはファイルを正とする置き換えのままにし、欄の無い古い形はオフにする（上書きしたルールも外れる）。外れた数は監査に残す。前後を比べるため、読み込みは書く前に名前のルールの `config` を読む。SQLite は BEGIN を手で出していない（pysqlite の既定で、最初の書き込みの前に BEGIN を出す）ので、この読み取りは書き込みのトランザクションを持ち上げる形にならない。
  - **監査**: イベント `alert_rule.capture_evidence`。作成・変更は `capture_evidence` を送ったとき、確定の後に `operation`・`rule_id`・`enabled`（送った値）を残す。今の画面は設定を変えると欄も送るので、切り替えていない編集でも残る（送った値の記録であり、切り替えの記録ではない。更新前に読まないため見分けない）。読み込みは、ファイルにある名前のルールの前後を比べ、切り替わった数（`enabled`・`disabled`）を残す。名前と `config` のほかの値は書かない。断った変更（409・422）は残さない。
  - **無効に戻した後**: 新しい行は作らない（発火の経路が毎回ルールの設定を読む）。集めている途中の行は最後まで集める（ジョブはルールの設定を読まない。ルールを消しても同じ）。途中で止めると、1 段目だけの行が期限まで残り、かえって分かりにくいため。
  - **上限**: PR D の上限（ルールと鍵ごと・全体）は、API で有効にしたルールにも効く（テストで確かめた）。
  - **漏れ**: `evidence_payload` を返す API はまだ無い（E2・F）。ルール・通知履歴・スナップショットの一覧と詳細の応答、監査、ログに材料の目印が出ないことをテストで確かめた。
  - **レビューで直したこと（2026-12-11）**:
    - **ルールの ID の使い回し**: SQLite の `alert_rules` は `AUTOINCREMENT` でないため、最大の ID のルールを消して作り直すと同じ ID になり、消したルールの行が新しいルールの上限に数えられ、途中の行は新しいルールの種類で集められていた。`sqlite_autoincrement` を付ける表の作り直しは採らなかった（起動時の移行はアプリのエンジンで `PRAGMA foreign_keys=ON` のまま動き、`DROP TABLE alert_rules` の暗黙の DELETE が、ルールを `ON DELETE CASCADE` で参照する通知の状態・履歴・送信待ちを消すため）。代わりに、行を作るときにルールの種類と作成の時刻を行に写し（列 `rule_type`・`rule_created_at`、移行 `a577f1b2c3d4` で既存の行は今のルールから埋める）、ジョブは行の種類で集め、ルールと鍵ごとの上限は ID と作成の時刻の組で数える。通知の状態・履歴・スナップショットの `trigger_id` などは今も ID だけで結ぶので、使い回しの根は残る（この PR の外）。
    - **全体の上限の 0**: `ALERT_EVIDENCE_MAX_PER_DAY=0` を受け付け、0 のときは行を作らない（`skipped` も作らない）。集めている途中の行は最後まで集める。すべてを止める手段として運用ガイドに書いた。
    - **保つ式**: 欄の無い `config` の変更で保つのは、保存した値が JSON の真偽の `true` のときだけにした（`StoredCaptureEvidence`。SQLite は `json_type(...) = 'true'`、PostgreSQL は `json_typeof(...) = 'boolean'` を先に見る）。`as_boolean()` では SQLite が数値の 1 を保ち、PostgreSQL は文字列を真偽に読み替えて 500 になっていた。
    - **読み込みの応答と削除の監査**: 読み込みの応答に切り替わった数（`capture_evidence_enabled`・`capture_evidence_disabled`）を足した（画面での表示は F）。材料を集める設定のルールを消したとき（削除の API と、読み込みの消す指定）も、`operation=delete` と数だけを監査に残す。
  - **文書**: 画面が無い間（F まで）は、利用者ガイドと運用ガイドに有効にする手順を書かない。運用ガイドには、既定はオフであること・集めるもの・集めないもの（LUN・パス・NFS の接続先）・LLM に渡さないこと・保持期間・大きさの目安・監査を書いた。backend.md と CHANGELOG には「API で有効にできる。画面は次の PR」と書いた。

### PR E2: 自動の行の出力・報告書・`evidence.json`（約 400 行）

- 触るファイル: `api/routes/incident_timeline.py`（409 の条件）、`services/incident_timeline_export.py`（アラートの根拠の節と `evidence.json`）、テスト。
- 主なテスト: 6 章の「出力」。
- **E2 で決めたこと（2026-12-11）:**
  - **インシデントの出力にも入れた**（4.9 には無かった）。結果の無い自動の行（`pending`・`partial`・材料だけ残る `failed`）はタイムラインの出力では 409 のままなので、材料を出せる経路はインシデントの出力になる。紐付けた自動の行ごとに根拠と材料を報告書に書き、ZIP の `evidence/<ID>.json` に入れる。ファイルの合計は 8 MiB まで（新しい発火から順。入れなかった ID は報告書と `incident.json` の `alert_evidence`）。インシデントの出力には、タイムラインの結果（`result_payload`）は今までどおり入れない（1 件で 8 MiB までありうる。結果はタイムラインの出力で出す）。
  - **書式は 1 つのモジュール**（`services/alert_evidence_report.py`）にまとめ、2 つの出力が使う。集める側（`services/alert_evidence`）を import しない（状態の表を読むモジュールのため）。節の名前は書式の側に持ち、集める側の `SECTIONS` と同じことをテストで確かめる。
  - **報告書の文**は 4.9 の「件数と 2 つの時刻だけ」に加えて、状態・理由・失敗・外した節・遅れ・0 件のときの観測の状態・上限で切った件数・検知の記録の注記・期間を狭めたことを書く（「何も無かった」と読ませないため）。`requested_from` の無い行は「狭めたかは分かりません」とする。
  - 材料の行の無い自動の行（PR D より前など）も、結果があれば出力し、根拠だけを書く。
  - 材料を返す読み出しの API は足していない（F で画面に合わせて足す）。
- **E2 のレビューの直し（2026-12-11）:**
  - 期間: `requested_from` は 2 段目を終えたときだけ書かれるので、狭めたかを比べるのは `complete` の行だけにした。2 段目の前の行は「タイムライン（2 段目）はまだ集めていません」と書き、スナップショットの期間を「1 段目の材料の期間」として分けて書く。`failed`・`skipped` は「タイムラインは集めていません」（行数の上限で集められなかった失敗はその文）。`requested_from` の無い `complete` の行（PR E1b より前）だけを「狭めたかは分かりません」とする。`evidence.json` に `timeline_collected` を足した（偽の行の `narrowed` は null）。
  - 形式の版（`schema_version`）が 1 でない材料は、節の要約を書かずに材料のファイルを見るよう書く。
  - 0 件の但し書き: 影響範囲は ok でないとき、負荷の高い VM は VM が 0 件のとき、検知の記録は記録の始まり（`recorded_since`。無ければ無いと書く）からの数であることを書く。
  - やり直し中の行（`pending`・`partial`）の直近の失敗、`complete` の行で材料や結果が今は残っていないことを書く。
  - インシデントの出力: 材料の行の無い自動のスナップショットもアラートの根拠を書く。並びは紐付けた順。材料は軽い列を先に読み、新しい発火から 1 件ずつ材料を読んで、報告書の行と入れるファイルだけを残す（全件の材料を同時に持たない。大きさは DB では測らない。診断の出力と同じ理由）。`complete` の行に、タイムラインはスナップショットの出力で出せることを添える。
  - 検知の記録の行の `device_key`（デバイス ID）は、材料のファイルに入る（報告書には数だけ）。
  - **F（F2）への申し送り:** `skipped` の行は、どの出力にも理由が出ない（タイムラインの出力は結果が無いので 409、インシデントの出力は紐付けられない）。画面で理由を見せる。

### PR F: 発火時の材料の画面と API の項目（約 800 行）

- 触るファイル: 通知履歴の API（`evidence_snapshot_id`・`evidence_status`）、スナップショットの一覧と詳細の API（`capture_status`・`evidence`）、`frontend/src/panels/alerts/AlertHistoryPanel.tsx`、`AlertIncidentActions`（`snapshot_ids`）、`TimelineSnapshotSection.tsx`（印・「発火時の状態」・2 つの時刻）、ルールの編集の画面（チェック）、Vitest、E2E 1 本。
- 主なテスト: 6 章の「画面」の材料の分。利用者ガイドの画面写真が変わる箇所は、この PR で撮り直す。
- **F を 2 つに分けた（2026-12-11）**: 画面とテストで 1,000 行を超える見込みのため、F1（ルールの設定の画面: チェック、読み込みの結果の表示）と F2（材料を読む API と、材料の表示）に分ける。
- **F1 で決めたこと（2026-12-11）:**
  - チェックは追加のフォームと行の編集の両方に置く。既定はオフで、入れたときだけ `capture_evidence: true` を送る（追加）。編集では、チェックを変えたときだけ `true` / `false` を送る（外したときの `false` は、E1c のとおり欄の無い `config` では今の値が保たれるため）。ほかの項目だけを変えた保存では、`config` から `capture_evidence` を消して送る（今の値はサーバーが保つ。今の値を写して送ると、触っていない変更が監査の記録 `alert_rule.capture_evidence` に残るため。レビューの指摘で直した）。外して戻したときも変えていないとみなす。知らないキーは残す。チェックが入っているかは、値が JSON の `true` そのもののときだけ（サーバーが集める条件と同じ）。
  - 説明は「通知のまとめ方」と同じく畳んだ `<details>` に置き、チェックの説明（`aria-describedby`）として読み上げる。数（前後の幅・上限・残る期間）は `GET /api/config` に足した `alert_evidence` から入れる。読めない古いサーバーでは数を書かない。上限は直前の 24 時間で数えるので、「1 日」ではなく「24 時間」と書く。
  - 残る期間は、行の保持（`retention_days` = スナップショットの保持）と中身の保持（`result_retention_days` = `INCIDENT_TIMELINE_SNAPSHOT_RESULT_RETENTION_DAYS`。紐付いていない材料の `evidence_payload` も消す）の組み合わせで書く。中身の保持が行の保持より短いときだけ「中身は N 日で消え、保存したことと状態だけが残ります」の形にし、両方 0 なら「保持期間で削除しません」。インシデントに紐付けたものはどちらの削除からも外れる（`_SNAPSHOT_IS_UNLINKED`）が、紐付けはインシデントの削除（`INCIDENT_RETENTION_DAYS` を含む）で `CASCADE` で消えるので、「インシデントを消すまで残ります」と書く。`result_retention_days` はレビューの指摘で足した（無い古いサーバーでは 0 とみなす）。
  - 調査資料の出力（ZIP）に入ることは、説明に「対象の名前や状態が含まれます」と書き、畳んだ説明の外（チェックのすぐ下）にも「LLM には渡しませんが、調査資料の出力には入ります。」を常に 1 行出す（チェックの説明の先頭にも結ぶ）。
  - 全体の停止（`max_per_day` が 0）は、チェックを入れたルールがあるときだけ一覧の見出しの下に出す（追加のフォームの一部に見えないよう、レビューの指摘で見出しの上から動かした）。文は「新しい発火の材料は保存しません（集めている途中の材料は最後まで集めます）」。行の印は「材料を保存（全体で停止中）」にし、編集の欄にも「今は保存しません」と出す。止まっているときは説明に上限の数（0 件まで）を書かない。
  - 読み込みの結果は `role="status"` の 1 文（「N 件のルールで入りました、M 件のルールで外れました」）。外れたときは、ファイルで `true` になっていないルールは保存しない設定になることと、戻し方（行を開いてチェックを入れ直し、保存する）を添える。ファイルを選んだ時点で前の文を消す（読めないファイルや確認の取り消しで送らないときも残さない）。読み込みの共通の道具に、応答を画面に渡す `onImportResult` を足した（一覧の読み直しの前に呼ぶ）。
  - 画面の写真（`docs/images/settings-alerts.png`）は撮り直していない（依頼のとおり）。
  - **後に回したこと（レビューの指摘から）**: 「ファイルに含まれないルールを削除」で材料を保存するルールを消したことを画面に出すこと。上書きのインポートの前に、外れるルールの数を確認で出すこと。`.check` のチェックの当たりの大きさ（21.8px。アプリ全体の既存の問題）。Issue の起票は依頼者が行う。
- **F2 を 2 つに分けた（2026-12-11）**: F2a（材料を読む API と、通知履歴・スナップショットの一覧の項目）と F2b（画面）。
- **F2a で決めたこと（2026-12-11）:**
  - **材料は別の API で返す**（4.8 と違えた）: `GET /api/incident-timeline/snapshots/manual/{snapshot_id}/evidence`。4.8 は詳細に `evidence` を足すとしていたが、画面（`useTimelineSnapshots`）は結果の無い行（`pending`・`partial`・`failed`）の詳細を読まない。材料が要るのはその行で、結果のある行では 8 MiB までの結果と一緒に読むことになる。
  - **画面の文は報告書と同じ書式で作る**: API が `evidence_lines` の行を返し、画面はそれを出す（E2 の報告書と画面で文を二重に持たない）。表にするのは実行中のタスクと対象の今の状態（今の値しか残らない 2 つ）だけで、ほかの節は行だけ。テストで、インシデントの報告書の行と同じことを確かめる。
  - 通知履歴には `evidence_snapshot_id`・`evidence_status` に加えて、理由（`evidence_reason`）と、材料の行が残っているか（`evidence_saved`）・紐付けられるか（`evidence_linkable`）を足した。スナップショットの一覧と詳細にも理由・残っているか・紐付けられるか（`capture_error`・`evidence_saved`・`linkable`）を足した（`skipped` の理由を画面で見せるため。E2 の申し送り）。
  - **レビューで直したこと（2026-12-11）**: 最初は残っているかを `evidence_has_material`・`has_evidence` と呼び、材料を読む API の `has_material` も `evidence_payload IS NOT NULL` にしていた。E1a〜E2 の `has_material`（集めた節が 1 つでもあるか）と意味が違うため、材料を読む API の `has_material` を E2 の定義に合わせ、一覧と通知履歴の欄は `evidence_saved` に改めた（大きすぎた印や、どの節も集めていない行でも true。「材料あり」の意味では使わず、開いて確かめられる、の意味）。紐付けられるかは画面で組み立てず、紐付け（`reference_snapshot`）と同じ関数（`services/snapshot_links.py`）でサーバーが返す。材料を読む API は、詳細と同じ読み方（`session.get`）でタイムラインの結果（`result_payload`）まで読んでいたので、材料の行から読み、行が無いときだけスナップショットの ID を引いて 404 を分けるようにした。知らない形式の文の「全体は 調査資料の出力（ZIP） を見て」の余分な空白も外した（ファイルの名前のときは空白を残す）。
- **F2b で決めたこと（2026-12-11）:**
  - **F2b は 2 つに分けた（2026-12-12）**: F2b-1 はタイムラインのスナップショットの一覧の印と材料の区画（一覧から開く・閉じる・読み直す）、F2b-2 は通知履歴の「発火時の材料」の入口（区画へ移って戻る）とインシデントへの材料の紐付け。下の決定のうち通知履歴に関わるものは F2b-2 で入る。
  - **押せない理由は 2 段で出す**: 通知履歴のボタンは、材料の行が残っている（`evidence_saved`）ときだけ押せる（開いて確かめられる、の意味。集めている途中でも 1 段目が残っていれば押せる）。押せない行は、ボタンの横に短い理由（「集めています」「集めていません」「集めきれませんでした」「材料は残っていません」）を状態から文字で出し（`ButtonWithDisabledReason`。title だけではキーボードと画面の読み上げで届かない）、`evidence_reason` の全文は 4.8 のとおり title に出す。理由は `pending`・`partial` でもやり直し中の失敗が入るので、理由の有無で失敗と読まない。`failed` の理由は長い（約 60 字）ので、操作の列には出さない。
  - **ボタンは viewer にも出す**: 材料を読む API は viewer 以上なので、「解消」やインシデントの操作（operator 以上）とは違い、権限で隠さない。
  - **インシデントへの紐付けは、作成と追加の両方**（4.8 は作成だけ）: 作成は本文の `snapshot_ids` に入れ、追加は通知を送った後に `POST /api/incidents/{id}/snapshots` を 2 本目として送る。結果は通知と材料で分けて書く。2 本目が失敗しても通知は紐付いているので、投げずに結果の文に書く。材料を送るのは、サーバが紐付けと同じ関数で返す `evidence_linkable` が true の行だけ（画面で状態から組み立てない。`no_result` を出さないため）。
  - **スナップショットの一覧のインシデントのボタンを、紐付けの条件（PR E1）にそろえた**: 今までは結果のある行だけだった。サーバの `linkable` で出す（返さない古いサーバでは今までどおり結果のある行だけ）。出力の操作は今までどおり結果のある行だけ（結果が無ければ 409）。
  - **材料の区画は折りたたみの外**: 通知履歴から開いたとき、スナップショットの区画は閉じたままなので、見出しの直下に置く。読むのは、一覧の項目に `capture_status` がある行と、一覧に無い行（一覧を読む前・21 件目以降・インシデントから開いた）だけ。材料の行の無い 404（`snapshot_evidence_missing`）は何も出さない。
  - **表の値は集めた時点で書く**: 対象の状態の期限までの日数などは、節の `as_of` を「今」として数える（今の時刻で数えると、発火の時点の値が今の日数に見える）。表の見出しに「（時刻 の値。今の値ではありません）」と書く。
  - **一覧の印は状態で決める（F2a のレビューの後）**: 「材料あり」は出さない。`evidence_saved` は大きすぎた印や、どの節も集めていない行でも true なので、`complete` で残っている行は「集め終えました」、消えた行は「材料は残っていません」とし、集めた節があるかは開いた区画（`has_material` と報告書の文）で読む。`failed` は残っていても「集めきれませんでした」。
  - **F2b のレビューの後に変えたこと**（上の決定のうち、ここと食い違うものはこちらが新しい）:
    - 通知履歴のボタンは `evidence_snapshot_id` があればいつでも押せる（押せない理由の 2 段はやめた）。材料が無いことは開いた区画の文に任せ、行を高くしない。`evidence_reason` は title ではなく、ボタンの下に見える文字で出して `aria-describedby` で結ぶ。`pending`・`partial` の理由は「前の試みの失敗: …（やり直しています）」と書く。
    - 区画の見出しの時刻の行（「発火 …・集めた時刻 …」、`captured_at` が無ければ「まだ集めていません」）はやめた。状態にかかわらず「まだ集めていません」と出て報告書の行と食い違ったため。時刻はサーバーの行（「発火の時刻」「材料を集めた時刻」）に任せ、表の見出し・タスクの開始・状態の値・持ち越しの注記・読んだ時刻は、報告書と同じ書き方（`formatReportTime`、`YYYY/MM/DD HH:MM:SS +09:00`）にそろえた。
    - 対象の状態の表は、持ち越した値の行に「前回の値（…最後に確かめた時刻）」を添える（対象の詳細の表と同じ部品）。実行中のタスクは 100 行まで出し、残りは押して出す。
    - 区画は、一覧の `capture_status`・`evidence_saved` が変わったとき・開き直したとき・「読み直す」で読み直し、読んだ時刻を出す。読めないときは、材料の行が無い・スナップショットが無い（コードの無い 404）・通信かサーバーの失敗を分けて書く。材料の行が無い 404 は、一覧から選んだときは何も出さず、通知履歴から開いたときはそうと書く。
    - 通知履歴から開いたときは区画へ移って見出しにフォーカスを置き、「通知履歴に戻る」で通知履歴のその行のボタンへ戻す（行が消えていれば一覧の表）。一覧から開いたときは「閉じる」でその行へ戻す（一覧を畳んでいれば区画の見出し）。区画の見出しには、どのスナップショットの材料かを添える（条件を変えても持ち主が分かる）。
    - 一覧の「集め終えました」は「収集は終わりました」にし、中立の色にした（材料があるとは言わない）。ほかの印は注意の色のまま。
    - 紐付けを受け付けない行は、結果の文に「発火時の材料は紐付けませんでした」と書く。材料の `no_result` は材料に合った文で書く。通知が紐付かず材料だけが紐付いたときも、1 件紐付いたと数える（作成と追加で同じ）。
  - **F2b の 2 回目のレビューの後に変えたこと（2026-12-12）**: スナップショットを開く頼みは、一覧の行・インシデントのどちらからも TimelinePanel の 1 つの入口（`openSnapshot`、開くたびに回数を進める）を通す。閉じた区画はその回数で覚え、どこから開き直してもまた出す。開いたときのフォーカスは、どの経路でも読み込みの注記か保存結果の知らせへ移す（知らせの文が前と同じでも）。「読み直す」は読み込み中も「読み込み中…」として残して `aria-disabled` にし（`disabled` にするとフォーカスが body に落ちる）、区画に `aria-busy` を付ける。「ほか N 件を表示」の後は、新しく出た最初の行（`tabIndex=-1`）へフォーカスを移す。
  - **PR #693 の Codex のレビューの後に変えたこと（2026-12-12）**: 開く頼みの回数を材料の読み直しの鍵に入れ、開き直すたびに今の材料を読み直す（区画を閉じずに同じ行を押し直したときも）。一覧の行は読み込んだときの状態のままで、収集が終わっても鍵が変わらず、区画が「まだ集めています」の古い応答を出し続けていた。一覧の行の印は詳細の応答では書き換えない（書き換えると鍵が 2 度変わり、材料を 2 度読む）。区画は材料の応答を信じ、一覧の印は一覧を読み直したときに新しくなる。取り直しの最中に閉じる・別の行を開くと鍵が変わり、古い要求は取り消す。
  - **F2b-2 で決めたこと（2026-12-22）**:
    - 開く頼みに、通知の行の ID（`alertId`）を足した。`openSnapshot` の入口は同じで、この ID があるときだけ、区画が見出しへフォーカスを移し、「閉じる」の代わりに「通知履歴に戻る」を出す。戻ると区画は閉じる。一覧の行やインシデントから開き直すと ID は無くなり、今までどおりになる。
    - 通知履歴から開いた区画は、選択中のスナップショットではなく、頼まれたスナップショットを出す。詳細を読めないと選択は元へ戻るので、選択に従うと、もう無いスナップショットを開いたときに、区画も戻る操作も消えるため。
    - 通知履歴から開いたときは、後から届く読み込みの注記・保存結果の知らせはフォーカスを奪わない。区画はタイムラインの下の方にあり、上の欄の読み込みで押し流されるので、開いたときに見出しを画面の上（固定の見出しの下）へ出し、利用者が何か操作するまでその位置を保つ（レビューで直した。最初は画面の外へ出たときだけ戻していて、見出しだけが下端に見えて材料と戻る操作が隠れた）。
    - 戻った直後に一覧を取り直すので、その応答で行が消えたときも一覧の表へフォーカスを移す。一覧が空で表が無ければ、一覧の容器へ移す。
    - 紐付けの結果は「通知: …。発火時の材料: …」と書く。材料の行の無い通知の文は今までと同じ。通知の要求が失敗したら材料は送らない。通知の応答を待つ間に画面が外れたときも送らない。
    - 送信中にダイアログだけが閉じられたとき（ブラウザは 2 回目の Esc を取り消させない）は、診断の実行と同じくダイアログを出し直し、材料まで送って結果を見せる。同じダイアログを使う、まとめて追加とほかの証跡の追加も同じになる。
    - 理由を見える文字で出すので、理由のある行は高くなる（1366px 幅の実測で、理由が 50 字ほどの行 232px、理由なし 131px、材料なし 96px）。そのままにする。
  - **後に回したこと**: 保持期間で材料が消えた `failed` の行は「集めきれませんでした」と出て、消えたことは書かない（消えたのか初めから無かったのかを API が分けていない）。

### PR H: インシデントの出力に診断の結果を選んで入れる（約 500 行）

- 触るファイル: `services/incident_export.py`、`api/routes/incidents.py`（引数）、インシデントの詳細画面の出力の操作、`docs/plans/2026-11-25-diagnostics.md`（10 章に決定の変更を追記）、テスト。
- 主なテスト: 6 章の「診断の結果」。

## 8. 決まったこと・残っていること

### 8.1 決まったこと（2026-12-10）

利用者が決めたこと。

| # | 論点 | 決定 |
|---|------|------|
| (a) | Issue #574 の記録の保持期間 | 90 日（`detection_record_retention_days`、0 で消さない） |
| (b) | Issue #577 の対象のアラート | ルールごとのチェックで選ぶ。新しいルールも既存のルールも既定はオフ。Issue #577 の本文の「重大度の高いアラート」からの読み替え |
| (c) | Issue #577 の材料の保持期間 | 2026-12-22、利用者の決定: スナップショットと同じ 90 日。インシデントに紐付けたものは残す。新しい設定は足さない |
| (d) | 前後の時間の幅 | 前は今の `alert_snapshot_lookback_hours`（2 時間）のまま。後ろは 30 分（設定 `alert_evidence_after_minutes`） |
| (e) | 診断の結果を資料に含める既定 | 既定は含めない。選んだときだけ含める |

依頼者が設計として決めたこと。

| # | 論点 | 決定 |
|---|------|------|
| 材料の置き場所 | 既存の表に列を足すか、新しい表か | 新しい表 `alert_evidence_captures`（4.1・4.3） |
| 紐付けの条件 | 結果の無い自動の行を紐付けられるか | 結果か材料のどちらかがあれば紐付けられる。`pending`・`partial` も受け付ける（4.8、PR E1） |
| 材料の期限 | 集め終える期限と、遅れて集めた状態の扱い | 発火から 6 時間で `failed`（期限切れ）。期限の前なら遅れても集め、発火の時刻と集めた時刻を両方出す（4.3・4.8） |
| (f) | 繰り返しの発火の上限 | ルールと鍵ごとに 24 時間で 3 件、全体で 24 時間 50 件。数えないのは `skipped` と、材料も結果も空の `failed` だけ（4.5） |
| (g) | 通知の本文に過去の回数を書くか | 書かない |
| (h) | 評価が記録の表を読むか | 読まない（独立に動かす）。読むと通知が最大 5 分遅れる |
| (i) | 記録のジョブの間隔と窓 | 300 秒・2 時間。窓は 3.4 の方法で広げる |
| (j) | 名前の写しを持つか | moid で数え、写しも持つ |
| (k) | 診断の結果を入れる出力 | インシデントの出力。Issue #578 の本文の「調査資料」（タイムラインの出力）からの読み替え |
| (l) | 診断の出力を選べるロール | インシデントの出力の今の権限と同じ（viewer 以上）。viewer は今も診断の結果の API で出力を読める（1.7）。新しい権限の分岐は作らない。チェックは既定オフ |
| (m) | 結果に 3 つを集める時点 | サーバーの保存と出力のときだけ（5.1） |
| (n) | PostgreSQL でしか確かめられないテスト | CI の `auth-postgres` のジョブに新しいテストのファイルを足す（6 章） |
| (o) | `samples` に本文を入れるか | 入れない。ID・時刻・種別・対象の moid と名前の写しだけ。イベントが消えた後も「何がいつ起きたか」は残り、自由な本文は 7 日を超えて残さない |
| 窓の広げ方 | 遅れて届いたイベントを拾うか | 拾う。PR A に入れる（3.4・7 章） |

### 8.2 残っていること

なし（最後の (c) は 2026-12-22 に決まり、8.1 へ移した）。

## 9. 範囲外

- 検知の記録の全体の一覧の画面（パターンごとの回数の集計、グラフ）。対象の詳細画面の区画とタイムラインのカードだけにする。
- 記録や材料を、チャット（LLM）やダイジェストに渡すこと。Issue #555 の計画で扱う。
- インシデントの自動作成と下書き（4.10）。
- 過去にさかのぼった記録（機能を入れる前のイベントからの記録）。窓の広げ方は、カーソルを置いた後に入ったイベントだけを拾う。
- 実行中のタスクを、手動の保存とタイムラインの出力に入れること。発火時の材料だけに入れる。
- 原因 VM の、VM の指標の時系列を保存すること。上位 5 台の最大値だけを入れる。
- 影響範囲の LUN のグループを資料に入れること（今の方針のまま、本体からは読まない）。
- 元のイベント・メトリクス・ログの保持期間の既定を変えること（Issue #579 で登録しなかったもの）。
- 複数のプロセスで動かすこと（4.3・4.5）。

## 10. リスク

- **記録の取りこぼし**: 窓の外に始まった続きの repeat は、読む範囲の中で閾値に届かないと延びない（3.3）。窓を長くすると問い合わせが重くなる。窓の広げ方を PR A2 に分けた場合は、その間、接続が切れた後に遅れて入ったイベントが記録されない。
- **10,000 行の上限**: イベントの多い vCenter では、パターンが `omitted` になり、その回は記録されない。窓を広げた回ほど起きやすい。警告のログで気づけるようにする。
- **件数の目安**: ID の割り当てと確定の順がずれると、件数を取りこぼしうる（3.3）。
- **容量**: 材料は 1 件で最大約 9 MiB。上限（4.5）と既定オフ（4.6）で抑えるが、対象のルールを増やすと増える。運用の文書に見積もりを書く。
- **集計の枠の取り合い**: 材料のジョブが枠を 1 つ使う間、利用者のタイムラインが 503 になる場面が増えうる。2 段目を 1 回 1 件で抑える。
- **発火時の状態のずれ**: 発火がまとまると、1 段目が発火から数分遅れる（4.4）。時刻を並べて出すことで、利用者が判断できるようにする。

## 11. 確かめたこと・確かめていないこと

確かめたこと（2026-12-10、origin/main 5106c544 のコード）。

- 1 章の各項目。主なもの:
  - 自動の行が出力で 409 になる条件（1.4）。
  - 結果の無い行の紐付けが `no_result` になること（1.4）。
  - 手動の保存がサーバーで集計し直すこと（1.4）。
  - インシデントの出力にバイト数の上限が無く、viewer 以上で使えること（1.7）。
  - viewer が診断の出力を API で読めること（1.7）。
  - 10,000 行の上限を全 vCenter で数えること（1.1）。
  - まとまりの前に関係を読むこと（1.1）。
  - `events` に取り込んだ時刻の列が無いこと（1.1）。
  - 本文の組み立てに失敗するとスナップショットを作らないこと（1.3）。
  - `within_minutes` の最大が 60 分であること（3.3）。
  - CI の PostgreSQL のジョブが流すテスト（6 章）。
- 3 件の Issue にコメントが無いこと。
- レビュー（2026-12-10）の指摘のうち、本書のコードの事実に関わるものは、上のとおりコードで確かめた。

確かめていないこと。

- alembic の `batch_alter_table` が SQLite で表を作り直す動きと、そのときの CASCADE（4.1）。本書は新しい表を `create_table` で作るので、この動きに頼らない。
- 見積もりの数字（3.2・3.7・4.2 の行の大きさ、タイムラインの結果の大きさ、PR A の窓の広げ方の行数）は、実際のデータで測っていない。PR A と PR E1 で、テストのデータから測って本書を直す。
- 記録のジョブと材料のジョブを足したときの、実際の DB の負荷（PostgreSQL・SQLite とも）。
- 同じ vCenter のイベントを 2 つの書き手が並んで書く経路があるか（3.3 の件数の目安）。
- 実機の vCenter での動き。本書の作成ではつないでいない。
