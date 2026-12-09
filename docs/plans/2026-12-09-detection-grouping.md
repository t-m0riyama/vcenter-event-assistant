# 検知とアラームを、インベントリの関係でまとめる

最終更新: 2026-12-09（改訂 3。PR #618 の Codex の指摘 2 件〔保存済みの古い結果の既定値、通知済みのメンバーの記録〕を反映した。改訂 2 では、8 章の 10 の論点の決定を 8.1 に記録した。改訂 1 では、初版〔8caafd90〕への Opus のレビューの指摘を反映した。実装の状況: PR B1 は PR #621、PR B2 は PR #626、PR C は実装済み）

[障害調査の機能追加の提案レポート](../reports/troubleshooting-features/report.md)（以下「提案レポート」）の提案 TSF-13（[Issue #573](https://github.com/t-m0riyama/vcenter-event-assistant/issues/573)）の計画である。追跡は Issue #579、進める順は [UX 改善と機能追加の進め方](2026-12-08-ux-and-feature-roadmap.md)（以下「ロードマップ」）の第 5 波にある。ロードマップは、本書の前に Issue #562（[ストレージのパスと LUN の状態](2026-12-08-storage-paths.md)、以下「ストレージの計画書」）を置き、「デバイス ID を、まとめるときの共通の対象として使えるため」としている（ロードマップ 64 行）。

本書の用語は [既知の障害パターン](2026-11-23-event-patterns.md)（以下「パターンの計画書」）と [影響範囲マップ](2026-11-23-impact-map.md) に合わせる。vCenter の管理対象を一意に指す ID（`host-10` のような値）を **moid**、障害パターンの判定の結果 1 件を **検知**、対象どうしの親子や利用の関係を **関係** と呼ぶ。本書で新しく使う言葉は次の 2 つである。

- **まとまり**: 同じパターンの複数の検知を、共通する対象（クラスタ・ストレージデバイス）で 1 つにしたもの。
- **共通の対象**: まとまりの鍵になる対象。クラスタの moid か、ストレージデバイスの ID（以下 **デバイス ID**）である。

コードの場所は、バックエンドを `src/vcenter_event_assistant/` から、画面を `frontend/src/` から、プラグイン API を `packages/plugin-api/src/vcenter_event_assistant_plugin_api/` から書く。行番号は、本書を書いた時点の origin/main（41b10412）のものである。

## 進捗

| PR | 内容 | 依存 | 状態 |
|---|---|---|---|
| A | 本書 | なし | PR #618。8 章の論点は決定済み（8.1） |
| B1 | まとめる処理の骨組みと、PDL のデバイス ID によるまとめ。タイムラインの API の新しい項目 `detected_pattern_rows` と、パターンのカードのまとまりの表示 | A の決定 | 実装済み |
| B2 | クラスタによるまとめ（関係の読み取り、観測の時刻、`stale`、候補のデータストア） | B1 | 実装済み |
| C | APD の本文からのデバイス ID の取り出しと、それによるまとめ | B1 | 実装済み |
| D | 調査資料の出力・インシデントへの追加・手掛かりの行の強調・概要の「対処が必要なもの」を、まとまりの単位にする | B1（クラスタのまとまりも扱うなら B2） | 未着手 |
| E | アラームの手掛かりに配下の対象のイベントを含める（API と画面の印） | A の決定。B〜D と独立 | 未着手 |
| F | 通知をまとまりの単位にする（ルールごとの選択。ルールの画面と取り込みの検証を含む） | B2 と C | 未着手 |
| G | まとまりにデータストア名を添え、ローカルと分かったデバイスをデバイスのまとめから外す | B1 と、Issue #562 の PR C（対応の表） | 未着手 |

各 PR は単独でマージでき、テストが通る状態にする。新しい API の項目は、それを使う画面と同じ PR に入れる（使われない API だけの PR を作らない）。B1〜D は、今の項目 `detected_patterns` を変えず、新しい項目を足すだけにする（3.7）。そのため、どの PR の時点でも、調査資料の出力・インシデントへの追加・手掛かりの行の強調は今のまま動く。Issue #562 に依存するのは G だけで、B1〜F は Issue #562 を待たずに進められる。E は B〜D とも独立しているので、先に進めてもよい。

見積もりの行数（テストと文書を含む概算）は、B1 が約 650、B2 が約 450、C が約 200、D が約 500、E が約 650、F が約 800、G が約 300 である。

## Context

提案レポートの TSF-13（406-429 行）と Issue #573 の本文は、次の 2 つの不便を挙げている。

1. 障害パターンの検知は、vCenter と対象の moid ごとに出る。共有データストアで APD が起きると、そのデータストアを使うホストの数だけ検知になる。ホストが 16 台なら 16 件である。タイムラインの「検知した障害パターン」は 20 件で切られる（`services/incident_timeline_view.py:152`）ので、ほかのパターンの検知が押し出される。通知も、ホストの数だけ送られる。
2. アラームの手掛かりは、アラームの対象と同じ moid のイベントだけを集める。クラスタに付いたアラームでは、配下のホストや VM のイベントが入らない。

Issue #573 の受け入れ条件の案は次の 3 つである。

- 同じデータストアを共有する複数のホストの APD の検知が、1 つのまとまりとして返る
- まとまりから、含まれるホストごとの検知をたどれる
- クラスタに付いたアラームの手掛かりに、配下のホストのイベントが含まれる

Issue #573 にコメントは無い（2026-12-09 に `gh issue view 573 --comments` で確かめた）。

### 受け入れ条件と PR の対応

| 受け入れ条件 | 満たす PR | 前提と限界 |
|---|---|---|
| 1. 同じデータストアを共有するホストの APD が 1 つのまとまりになる | 同じクラスタのホストなら B2。クラスタをまたぐなら C | B2 でまとまるのは「同じクラスタ」であり、**どのデータストアかは示せない**（3.2）。条件の「同じデータストア」を「同じクラスタ」と読み替えることになる（8 章の 2）。クラスタをまたぐまとめは、APD の本文にデバイス ID が入る場合だけ動く。本文の形は確かめていない（11 章） |
| 2. まとまりから、ホストごとの検知をたどれる | B1（PDL）、B2（クラスタ） | — |
| 3. クラスタに付いたアラームの手掛かりに、配下のホストのイベントが入る | E | ホストのイベントの子の表に `computeResource` の役割が付くことが前提。`esx.problem.*` の EventEx に付くかは確かめていない（11 章） |

## 1. 前提（コードで確かめたこと）

### 1.1 検知の単位とパターンの対象

- **検知の単位:** `detect_pattern`（`services/event_patterns/detection.py:43-71`）は、イベントを `(vcenter_id, entity_moid)` でまとめてから判定する（48 行）。`subject="device"` のパターン（PDL だけ）は、これにデバイス ID（小文字）を足す（49-51 行）。デバイス ID が取れないイベントは、イベントごとに別の鍵になる。1 件の検知（`PatternDetection`、30-40 行）は、パターン・vCenter・対象の moid・名前・種別・最初と最後の時刻・使ったイベントの ID・デバイス ID を持つ。
- **パターンの対象:** 組み込みの 8 つのパターン（`services/event_patterns/definitions.py:46-145`）のうち、`ha-failover` だけが対象をクラスタにする（`_CLUSTER`、42 行。112 行）。ほかの 7 つはホストである（`_HOST`、41 行）。

| パターン | 対象 | 種類 | 時間幅（`within_minutes`） | まとめに使う共通の対象（本書の案） |
|---|---|---|---|---|
| `host-conn-flapping` | ホスト | repeat | 60 分 | クラスタ |
| `host-reconnect-failed` | ホスト | sequence | 30 分 | クラスタ |
| `apd-timeout` | ホスト | sequence | 10 分 | 共有のデバイス ID（取れたとき）、無ければクラスタ |
| `apd-repeated` | ホスト | repeat | 60 分 | 同上 |
| `nic-link-flapping` | ホスト | repeat | 30 分 | クラスタ |
| `ha-failover` | クラスタ | sequence | 30 分 | まとめない（すでにクラスタ単位） |
| `vmotion-failures` | ホスト | repeat | 60 分 | クラスタ |
| `pdl` | ホスト（＋デバイス） | occurrence | 5 分（`collapse_seconds` も 300 秒） | 共有のデバイス ID（取れたとき）、無ければクラスタ |

- **デバイス ID の取り出し:** `storage_device_id`（`device_ids.py:27-50`）は、本文から ID を取り出し、取れないときだけ引数を見る。
  - 本文の定型文（PDL の「Device … has been removed or is permanently inaccessible」）の枝（56-59 行）は、`DEVICE_ID_PATTERN` に合う値なら接頭辞を問わず返す。`t10.`・`vml.`・`mpx.` も返る。
  - 本文の一般の枝（10-12 行、61-77 行）は、`naa.`・`eui.`・`mpx.` の ID がちょうど 1 つあれば返す（`t10.` は連結の判定にだけ使い、返さない。74-76 行）。
  - 引数の枝は PDL の 2 種別だけで（17-24 行）、`naa|eui|t10|mpx|vml` の形の値を返す（8 行）。コメントに「APD の種別の {1} は『デバイスまたはファイルシステム』なので含めない」とある（20 行）。
  - したがって、**返る ID には、ホストをまたいで同じ名前になりうるローカルのデバイスの名前（`mpx.*` など）が含まれる**。ストレージの計画書 2.2 は、ローカルのデバイス（`mpx.*` など）はどのホストでも同じ名前になりえるとし、`naa.`・`eui.` でも `VmfsVolume.local` が真ならローカルとして扱う、としている。
- **本文を読むパターン:** 問い合わせは、`subject` を持つパターンのときだけ本文と引数の列を読む（`services/event_patterns/query.py:48-49`）。今は APD の本文を読んでいない。
- **対象で絞った問い合わせ:** moid を渡すと、検知の対象の moid（子の表の `entity_moid`）で絞る（`query.py:67-68`）。クラスタの moid で絞ると、対象がホストのパターンは問い合わせの段階で 0 件になる。名前で絞ったときは、判定したあとで名前で落とす（`services/incident_timeline_view.py:1373-1374`）。
- **行数の上限:** パターンごとに 10,000 行（`query.py:16`）。超えたパターンは判定せず `omitted` に入る（98-100 行）。
- **並び:** `sort_detections_for_display`（`query.py:113-124`）は、レベルの高い順、`last_utc` の新しい順（123 行）に並べる。タイムラインと概要で同じ順にする。

### 1.2 検知を使う場所

| 場所 | 呼び方 | 件数の上限 |
|---|---|---|
| タイムライン（`highlights.detected_patterns`） | `_collect_detected_patterns`（`services/incident_timeline_view.py:1368-1398`）。`_build_in_slot` から呼ぶ（1063 行） | 20 件（`_DETECTED_PATTERNS_LIMIT`、152 行）。1 件の `event_ids` も 20 件まで（153 行）。総数は `detected_patterns_total` |
| 概要の「対処が必要なもの」 | `detected_patterns_last_24h`（`services/dashboard_attention.py:130-160`）。直近 24 時間、60 秒だけ覚える（31-33 行）。API は `GET /api/dashboard/detected-patterns`（`api/routes/dashboard.py:104-133`） | 3 件（`ATTENTION_ROWS_LIMIT`、30 行）と総数 |
| 通知（`event_pattern` のルール） | `evaluate_event_pattern_rule`（`services/alerting/alert_eval_event_pattern.py:67-156`） | なし |
| 調査資料の出力 | `highlights.detected_patterns` を Markdown にする（`services/incident_timeline_export.py:265-286`） | タイムラインと同じ |
| インシデントへの追加（カード） | カードの `event_ids` の先頭 20 件を、イベントとして追加する（`panels/timeline/timelineEvidence.ts:21-33` の `timelineCardLinkSource`、`TimelineIncidentButtons.tsx:24-38`） | 20 件 |
| インシデントへの追加（根拠の欄） | `detected_patterns` と構成変更のカードを候補にする（`panels/timeline/TimelineEvidenceSection.tsx:21`） | タイムラインと同じ |
| 手掛かりの行の強調 | 検知と同じ moid・期間の行を選ぶ（`panels/timeline/clueRows.ts:125-136` の `patternRowsInScope`・`needsPatternEventTypes`）。パターンの定義を読むかの判定に使う（`TimelinePanel.tsx:566-569`）。手掛かりのリンク（`clueLinks.ts:125`） | — |
| 画面 | タイムラインのカード `DetectedPatternItem`（`panels/timeline/TimelineHighlights.tsx:178-240`）、残りの件数（74 行）、要約（`panels/timeline/clueSummary.ts:15-19`）、時系列の手掛かり（`clueTimeline.ts:24-32`）、概要（`panels/summary/AttentionSection.tsx`） | — |

- ダイジェスト（`services/digest/`）とチャット（`services/chat/`）は、検知を使っていない（2026-12-09 に `event_pattern`・`detected_pattern`・`BUILTIN_PATTERNS` を `src` で検索して確かめた）。
- 保存済みの結果（スナップショット）は、応答の JSON を保存して読み直す。新しい項目に既定値があれば、古い JSON も読める。

### 1.3 通知の状態の鍵

- **鍵の形:** `event_pattern_context_key`（`services/alerting/alert_eval_common.py:39-41`）が `{vcenter_id}:{entity_moid}:{pattern_id}` を作る。分けるときは最初と最後の `:` で分ける（44-53 行）。
- **発火と再通知:** 同じ鍵の検知のうち、最後の時刻が最も新しいものを使う（`alert_eval_event_pattern.py:99-110`）。状態が無ければ通知し、あれば `fired_at` より新しく、クールダウンを過ぎていれば通知する。クールダウン中に伸びた分は `fired_at` に吸収する（111-126 行）。
- **解消:** 判定したパターンで、範囲の中にその鍵の検知が無くなったら、通知せずに解消する（128-138 行）。
- **評価の範囲:** 直近 `alert_event_eval_lookback_hours` 時間（既定 1 時間、`settings.py:605-613`）である（`alert_eval_event_pattern.py:89`）。
- **通知の本文:** パターン・対象・vCenter・期間・件数・説明。PDL では、範囲の中で検知したデバイスを 10 件まで並べる（36-64 行）。
- **鍵、または鍵から取り出した moid を使う場所:**

| 場所 | 使い方 |
|---|---|
| `alert_eval_event_pattern.py:131` | 解消の判定でパターンを取り出す |
| `services/alerting/alert_entity_resolution.py:253` | 鍵の `(vCenter, moid)` で、`event_entities` の最新の行から名前を引く |
| `services/alert_history_read.py:65-82`（`_target`） | 鍵から `vcenter_id`・`entity_moid`・名前を作る。通知履歴の応答に加え、インシデントの写しの `IncidentAlert.entity_moid`・`entity_name`（`services/incidents.py:344-357`）と、概要の発火中のアラートの行（`services/dashboard_attention.py:78`）が使う |
| 画面 | 概要の発火中の行と、インシデントの詳細は、`entity_moid` をタイムラインのリンクの `entityMoid` に渡す（`panels/summary/AttentionSection.tsx:280`、`panels/incidents/IncidentDetails.tsx:432`） |
| `services/diagnostics/procedures.py:144` | インシデントの写しから対応手順の候補を出す。パターンの対象がホストなら、鍵の moid をホストとして使う（148-152 行） |
| `services/incident_timeline_view.py:1807-1810` | タイムラインのアラートの行。`ref["entity_moid"]` に鍵の moid を入れる（1810 行） |
| `services/incident_timeline_view.py:1709-1725` | 対象で絞ったタイムラインは、`BUILTIN_PATTERNS` から作った鍵の完全一致の `IN` で引く |
| `services/incident_timeline_view.py:1728-1732` | vCenter だけで絞ったタイムラインは、`startswith(f"{vcenter_id}:")` で引く |
| 通知のテンプレート | `templates/alert_firing.txt.j2` は、件名（1 行目）と `Resource:`（7 行目）に `context_key` をそのまま出す。`alert_resolved.txt.j2`・`alert_stale.txt.j2` と、利用者のテンプレート（`alert_template_firing_path` など）も同じ変数を使う |
| `services/alerting/alert_eval.py:158-163` | 手動の解消の本文に「Alert manually resolved for event pattern: {context_key}」と出す |

- **インシデントの写し:** `IncidentAlert`（`db/models.py:1142-1162`）は、通知履歴の `context_key` と、そのときの `entity_moid`・`entity_name` を写す。写したあとで鍵の形を変えても、古い写しは古い形のまま残る。
- **対象の詳細画面の計画:** [対象の詳細画面](2026-12-08-entity-detail.md) の PR C は、タイムラインの鍵の組み立てを `entity_alert_keys(vcenter_id, moid)` に切り出す予定である（同書 307 行）。ホストの鍵だけを前提にしている。

### 1.4 インベントリの関係

- **関係の種類:** 集めるのは `vm_host`・`vm_datastore`・`vm_network`・`host_cluster`・`host_datastore`・`host_network` の 6 つである（`collectors/inventory.py:15-26`）。`host_cluster` は、ホストの親が `ClusterComputeResource` のときだけ作る（22 行）。スタンドアロンのホストには、クラスタの関係が無い。
- **集める対象:** VM・ホスト・クラスタ・データストア・ネットワークだけで（`collectors/inventory.py:27-46`）、データセンター・フォルダ・リソースプールは集めていない。影響範囲は、これらの種別を `unsupported_type` にする（[影響範囲マップ](2026-11-23-impact-map.md) 196 行）。
- **同期の間隔と時点:** 既定 600 秒（`settings.py:57`）。関係は観測の時刻で開き、閉じる（`services/inventory.py:215-300`）。切断中のホストのデータストアとネットワークの関係は、閉じずに持ち越す（`collectors/inventory.py:108-114`、`services/inventory.py` の `carry_over`）。
- **時点の引き方:** 影響範囲は `valid_from <= at` かつ `valid_to` が空か `at` より後、で引く（`services/inventory_impact.py:133-149`）。観測の前後の時刻（110-130 行）と `stale` の判定（70-91 行。観測の間隔の 2 倍を超えたら `stale`）もある。
- **索引:** `ix_inventory_relations_child`（`vcenter_id, child_moid, kind, valid_from`）と `ix_inventory_relations_parent`（`db/models.py:174-187`）。
- **保持期間:** 閉じた関係は `valid_to` が `event_retention_days`（既定 7 日、`settings.py:108-111`）より前なら消す（`services/inventory.py:1112-1121`）。観測の時刻（`InventorySyncRun`）も同じ日数で消す（同 1125-1127 行）。イベントも同じ日数で消える（`services/ingestion.py:306-317`）。どちらも保持期間のジョブ `purge_retention` の同じトランザクションで、関係、イベントの順に消す（`jobs/scheduler.py:140-155`）。境目の時刻はそれぞれの関数で `now` から求めるので、数ミリ秒の差はあり得る。そのため、**DB に残っているイベントから出た検知なら、その時点の関係も残っている**（時点 t のイベントが残る ⇔ t ≥ 削除の境目。時点 t に開いていた関係は `valid_to > t` なので消えていない）。例外は、関係の同期が最初に成功する前の時点である。
  - ただし、境目の直後の時点では、「その時点より前の最後の観測」が消えていることがある。そのときは観測の時刻が分からず、`stale` と出うる（3.5）。

### 1.5 アラームの手掛かり

- **API:** `POST /api/incident-timeline/alarm-clues`（`api/routes/incident_timeline.py:184-191`）。`build_alarm_clues`（`services/incident_timeline_view.py:1104-1185`）は、アラームの区間の `vcenter_id`・`entity_moid`・`entity_name` を `_Scope` に入れ、窓を `[発生の 1 時間前, min(発生の 30 分後, いま))` にする（1091-1101 行、127-128 行）。窓の長さは 1 時間 30 分以下である。返すのは最初の兆候・新しいイベントの種別・構成変更である。行数が `context_aggregation_max_rows` を超えると 422 にする（1183-1185 行）。
- **収集の流れ:** `_gather_entries`（928-965 行）が、種別ごとに収集し、構成変更を補い（`_collect_config_change_events`）、新しい種別を判定する。新しい種別は、「直前の同じ長さの期間に 1 件でもあった種別」と比べて決める（`_event_types_seen_in_previous_period`、1653-1670 行）。イベントの一覧は `notable_score >= min_score` で絞る（1546 行）。
- **新しい種別の項目:** `IncidentTimelineNewEventType`（`api/schemas/incident_timeline_view.py:213-217`）は、`event_type`・`count`・`first_seen_utc`・`max_score` だけを持つ。代表のイベントの項目は無い。
- **対象の照合:** moid で絞るときの条件は `_entity_moid_match`（`services/incident_timeline_view.py:1422-1468`）である。主な対象の一致と、子の表 `event_entities` の一致（Issue #572、PR #590）を `UNION ALL` にした `events.id IN (...)` 1 つにする。子の表の枝は、所属の役割 `computeResource`・`datacenter`（`MEMBERSHIP_ENTITY_ROLES`、`db/models.py:406`）を除いた部分索引で引き、SQLite には `indexed_by` で索引を明示する（1466-1467 行）。
  - 所属の役割を除く理由は、モデルのコメントにある。「vCenter の基底の Event は、ホストと VM のほぼすべてのイベントに、所属するクラスタ（computeResource）とデータセンター（datacenter）を付ける（plugin-api の vmware.event_entities）。これを数えると、クラスタやデータセンターで絞った結果が vCenter 全体のイベントになり、一覧の上限も超える」（`db/models.py:400-405`）。
  - したがって今は、クラスタに付いたアラームの手掛かりに、配下のホストと VM のイベントは入らない。主な対象がクラスタのイベントだけが入る。
  - 一覧の行には、主な対象として一致したか（`primary`）、関連する対象として一致したか（`related`）を付ける（`EntityMatch`、217 行。`_event_list_columns`、1497-1505 行）。
- **子の表を引く問い合わせの形の経験:** `_entity_moid_match` のコメント（1422-1446 行）に、PR #590 で試した結果が残っている。
  - 「`主な対象の条件 OR id IN (子の表)` の形にすると、PostgreSQL は OR の中の副問い合わせを索引の BitmapOr に入れられず、vCenter の期間内のイベントをすべて読む（10 万件で変更前の約 10 倍になった）」
  - 「相関のある EXISTS は行ごとに子の表を引き、JOIN は子の行の数だけイベントが重なる」
  - 「子の表の枝には期間の条件が無いので、id の数は保持期間の全体で数える」
- **子の表の索引:** `uq_event_entities_event_id_role_position`（`event_id, role, position`）、`ix_event_entities_vcenter_id_entity_moid`、部分索引 `ix_event_entities_related_moid`（`db/models.py:415-429`）。子の表に時刻の列は無い。時刻の列を足す提案は Issue #594 である。
- **所属の役割の出どころ:** `event_entities()`（`vmware.py:329-388`）は、イベントのプロパティを順に見て、`EntityEventArgument` の形の値（`datacenter`・`computeResource`・`host`・`vm` など）を、プロパティ名を役割にして行にする（343-368 行）。ESXi が出す `esx.problem.*` の EventEx に `computeResource` と `datacenter` が入るかは、確かめていない。主な対象がクラスタのイベントにも、`computeResource` の行としてそのクラスタが付きうる。
- **ホストとみなす規則:** パターンの問い合わせは、子の表の種別が `HostSystem` か、種別が NULL で moid が `host-` で始まる `object` の行をホストとみなす（`query.py:27-37`）。`objectType` の無い EventEx のためである。
- **アラームの対象の種別:** アラームの収集は、`triggeredAlarmState` の `entity` の `_wsdlName` をそのまま `entity_type` にする（`collectors/alarms.py:181-214`）。種別を限っていない。

### 1.6 Issue #562 の状態

ストレージの計画書は、PR A（計画書）がレビュー中で、PR B〜G は未着手である（同書 14-24 行）。本書に関わる決定と記述は次のとおりである。

- PR C: データストアと VMFS の LUN の対応 `inventory_datastore_devices`（履歴つき、同書 2.3）。要素（`device_element`）は、共有の LUN なら小文字のデバイス ID、ローカルの LUN なら `{host_moid}/{デバイス ID}` である（同書 2.2）。PR D: デバイス ID から、時点を指定してデータストアと VM をたどる照会。ホストを渡すと、修飾なしと修飾つきの 2 つの要素を候補にする（同書 2.4）。
- 決定 8「APD の対象: 今回は付けない（Issue #573 と合わせて決める）」（同書 449 行）。
- 決定 12「LUN を影響範囲マップの関係に入れる」（同書 453 行）。PR G を範囲に含める。
- 範囲外: 「『LUN の関係で、TSF-13 のまとめる処理をする』こと。TSF-13（Issue #573）は、本書の C と D の成果（デバイス ID の対応と時点の照会）を使う」（同書 471 行）。
- 確かめていないこと: 「APD のイベントの本文に、デバイス ID が入るか（テストのフィクスチャに、APD の本文の例がない）」（同書 501 行）。

## 2. 既存の計画書が範囲外・リスクとした箇所

| 計画書 | 書いてあること（引用） | 本書での扱い |
|---|---|---|
| パターンの計画書 9 章（365 行） | 「データストアの障害が全ホストに及ぶ: ホストごとに検知が出て、上限の 20 件を埋め得る。総数を返すので、切れたことは分かる。データストアでまとめるのは、10 案の『案 1』（影響範囲マップ）のあとにする。」 | 3 章でまとめる。まとまりを 1 行と数える新しい一覧で 20 件に切る（3.7） |
| パターンの計画書 10 章（379 行） | 「クラスタやデータストアの構成でまとめること（10 案の『案 1』のあと）」 | 3 章。データストアは、関係だけでは決めない（3.2） |
| パターンの計画書 9 章（369 行） | 「`ha-failover` は、障害ホストと再起動した VM を、同じクラスタであることだけで結ぶ」 | 変えない。`ha-failover` はまとめの対象にしない |
| PDL の計画書 4 章（172 行） | 「共有のデータストアの PDL: 同じ LUN を使う全ホストで検知が出て、上限の 20 件を埋め得る」 | 共有のデバイス ID でまとめる（3.2、B1）。Issue #562 を待たない |
| 影響範囲マップ 8 章（343 行） | 「『案 5』の障害パターンを、クラスタやデータストアの関係でまとめること（例: HA の障害ホストに載っていた VM で結ぶ、データストアの障害を 1 件にまとめる）。障害パターンの検知から影響範囲を開くこと。」 | クラスタとデバイスでまとめる（3 章）。HA の VM で結ぶことと、検知から影響範囲を開くことは範囲外のまま（9 章） |
| アラームの帯の計画書 7 章（229 行） | 「クラスタやデータセンターのアラームで、子のホストや VM まで含めて手掛かりを計算すること。今の `entity_moid` の絞り込みは子を含まないので、これらのアラームでは手掛かりが薄くなることがある。」 | 5 章。手掛かりの API だけで、所属の役割を使う |
| ストレージの計画書 8.1 の決定 8（449 行） | 「APD の対象: 今回は付けない（Issue #573 と合わせて決める）」 | APD の検知の単位は変えず、まとめるときだけ本文のデバイス ID を使う案を推す（3.3、8 章の 5） |
| ストレージの計画書 2.7（269 行） | 「TSF-13（Issue #573）が LUN を共通の対象として使うときに、G を検討する。」 | 本書は LUN の関係を使わない。デバイス ID は検知のイベントから取る。Issue #562 の PR C の表は、データストア名を添えることと、ローカルのデバイスを見分けることに使う（PR G） |

## 3. 設計: 検知をまとめる（提案 1）

### 3.1 方針

- 検知の判定（`detect_pattern`）は変えない。判定した検知の一覧を、あとから **まとめる関数** に通す。今の検知の一覧（`detected_patterns`）と総数は、そのまま残す。
- まとめる関数は純粋な関数にし、関係の読み取りは別の関数で 1 回にまとめる。
- 結果は保存しない。問い合わせのたびに計算する（3.8）。検知の保存は Issue #574（TSF-14）で扱う。

### 3.2 共通の対象の決め方

候補を 3 つ比べた。

| 案 | 内容 | まとめすぎる場面 | まとめなさすぎる場面 |
|---|---|---|---|
| (a) パターンごとに層を定義に持つ | ストレージのパターンはデバイス、それ以外はクラスタ | 同じクラスタで、別々の理由で同じパターンが同時に出た（例: 2 台のホストが別のスイッチの障害で NIC のリンクが不安定）。クラスタは物理スイッチと一致しない | 原因がクラスタをまたぐ（例: vCenter 側のネットワークの障害で、複数のクラスタのホストが切断）。クラスタごとに別のまとまりになる |
| (b) 検知に含まれるホストが共有する対象のうち、最も狭いものを選ぶ | 共有するデータストアのうち、マウントするホストの数が最も少ないもの、など | クラスタの中のホストは多くのデータストアを共有する。最も狭いものが原因とは限らず、関係のない名前を「原因」として示す。ISO の置き場のような全ホスト共通のデータストアがあると、別々の障害が 1 つになる | 原因のデータストアをマウントしていないホストがあると、共有する対象が無くなる |
| (c) イベントから取れる共有のデバイス ID を使い、無ければクラスタに落とす | PDL の本文のデバイス ID。APD の本文にも入っていれば使う | ローカルのデバイスの名前（`mpx.*` など）でまとめると、別々のホストの別々のディスクが 1 つになる。共有と言い切れる接頭辞に限る（下記） | 本文から ID が取れないと、クラスタに落ちる。クラスタをまたぐ同じ LUN の APD は、別のまとまりになる |

**推す案は、(a) を骨組みにし、ストレージのパターンでは (c) を使うことである。(b) は採らない（8 章の 1）。**

- 理由: どのデータストアが原因かは、関係だけでは決まらない（ホストが共有するデータストアは多い）。(b) は、根拠の無い名前を原因として見せる。誤った原因を示すより、「同じクラスタで同時に出た」という事実だけを示すほうが、調査を誤らせない。
- パターンの定義に、まとめる層を持たせる。`EventPattern` に `group_by: Literal["cluster", "device_or_cluster"] | None` を足す（`ha-failover` は `None`）。値は 1.1 の表の右の列のとおりである。
- **デバイスでまとめてよい ID（設計で決める）:**
  - 接頭辞が `naa.` か `eui.`（大小文字を区別しない）の ID だけを、デバイスでのまとめに使う。NAA と EUI-64 は、規格の上では世界で一意の識別子であり、別のホストで同じ値が見えれば同じデバイスである見込みが高い（実機で確かめてはいない）。
  - `mpx.`・`t10.`・`vml.` などの ID は、ホストをまたいで同じ名前になりうる（ストレージの計画書 2.2）ので、デバイスでのまとめに使わず、クラスタに落とす。
  - `naa.`・`eui.` でも、Issue #562 の PR C の対応の表で、その時点にローカル（ホストで修飾した要素）として記録されているものは、PR G 以降でデバイスのまとめから外し、クラスタに落とす（3.9）。
  - 1 件の検知に使ったイベントから取れる ID（小文字）が、ちょうど 1 つのときに使う。PDL は、検知がすでにデバイスごとなので（`PatternDetection.device_id`）、それを使う。APD は PR C で本文を読む（3.3）。取れない・2 つ以上・上の接頭辞でない、のどれかなら、クラスタに落とす。
- **APD の検知の単位は変えない。** APD に `subject="device"` を付けると、検知の数・鍵・通知が変わる（ストレージの計画書の決定 8 の論点）。まとめるときだけデバイス ID を使い、検知の単位はホストのままにする案を推す（8 章の 5）。

**Issue #562 の前と後で、できること:**

| | Issue #562 の PR C の前 | 後（PR G） |
|---|---|---|
| PDL（本文に `naa.`・`eui.` の ID がある） | デバイス ID でまとめる。クラスタをまたいでもまとまる。見出しはデバイス ID | 同じ。その時点のデータストア名を添える。対応の表でローカルと分かった ID は外す |
| PDL（`mpx.` などの ID、または ID が無い） | クラスタでまとめる | 同じ |
| APD（本文に `naa.`・`eui.` の ID がある場合。PR C の後） | PDL と同じ | PDL と同じ |
| APD（本文にデバイス ID が無い場合） | クラスタでまとめる | **変わらない。** PR C の表は「デバイス ID → データストア」の対応であり、デバイス ID が無い検知には使えない。ホストごとの LUN のパスの状態（ストレージの計画書の PR E）から、同じ時刻にパスを失ったデバイスを探せば絞れる見込みはあるが、本書の範囲外とする（9 章） |
| クラスタのパターン（切断など） | クラスタでまとめる | 同じ |

### 3.3 APD のデバイス ID（PR C）

- 問い合わせは、`group_by == "device_or_cluster"` のパターンでも本文と引数の列を読む（`query.py:48-49` の条件を広げる）。読む行は APD の種別の行だけで、パターンごとの行数の上限（10,000 行）は変わらない。
- 検知のイベントから、`storage_device_id(message, event_type=..., arguments=...)` で ID を取り出す。APD の種別は `STORAGE_DEVICE_ARGUMENT_KEYS` に無いので、本文の一般の枝だけを見る（`device_ids.py:41`）。引数のキーは足さない（「デバイスまたはファイルシステム」のため、20 行）。
- ファイルシステムの UUID のような値は `naa.` などの形でないので、取り出されない。そのときはクラスタに落ちる。
- 応答の検知の `device_id` は今どおり PDL だけに出す。APD のデバイス ID は、まとまりの共通の対象として出す。

### 3.4 時間の窓

- **つなぎ方（上限つきの連鎖）:** 同じパターン・同じ vCenter・同じ共通の対象の検知を、`first_utc` の順に並べる。次の 2 つを両方満たすとき、同じまとまりにつなぐ（8 章の 3）。
  1. 次の検知の `first_utc` が、まとまりの中で最も新しい `first_utc` から、パターンの時間幅（`within_minutes`）以内である。
  2. 次の検知の `first_utc` が、まとまりの最初のメンバーの `first_utc` から、時間幅の 3 倍以内である。
- **開始の時刻で比べる理由:** repeat の検知は、1 台でも長く伸びる（切断の繰り返しが何時間も続く、など）。`last_utc` で隙間を測ると、1 台の長い検知が、後から別の理由で出た別のホストの検知を吸収する。開始の時刻どうしで比べ、さらに全体の幅に上限を付けると、まとまりは「同じ頃に始まった検知」に限られる。
- **伸びる場合:** ホストが順に落ちる場合は、上の 2 つを満たす限り伸びる。上限（時間幅の 3 倍）を超えて始まった検知は、新しいまとまりになる。3 倍は「順に落ちる」障害を収める見込みの値で、実機では確かめていない。
- **`pdl` の時間幅:** `within_minutes`（5 分）を使う。`collapse_seconds`（300 秒）は同じホストの中で同じ障害のイベントを 1 回と数える幅であり、ホストどうしのずれとは意味が違う。今はどちらも 5 分で、値は同じである。
- **時間幅を使う理由:** 新しい数を増やしすぎずに済む。パターンの時間幅は「1 つの障害の並びが収まる長さ」として決めた値であり、別のホストの同じ障害の開始のずれも、その長さに収まる見込みである。ただし実機では確かめていない。

### 3.5 判定に使う関係の時刻

- 各検知について、**その検知の `first_utc` の時点の関係** を履歴から引く（`_related_moids` と同じ条件、`services/inventory_impact.py:143-149`）。今の関係は使わない。障害の後にホストが外された・移されたとき、今の関係では障害の時点の所属が分からないためである。メンバーごとに `first_utc` が違えば、メンバーごとにその時点の関係を使う。
- ホストのクラスタは `host_cluster` から引く。`host_datastore` は、候補のデータストアを出すとき（3.6、8 章の 4）だけ読む。
- 観測の時刻: vCenter ごとに、まとめの対象の検知の `min first_utc` より前の最後の観測 1 件から、`max first_utc` までの観測（`InventorySyncRun.observed_at`）を読む。各メンバーについて「`first_utc` 以前の最後の観測」を求め、まとまりにはメンバーのうち最も古いもの（`relations_observed_at`）と状態（`relations_status`）を持たせる。状態は影響範囲と同じ規則（`services/inventory_impact.py:70-91`）で、観測の間隔の 2 倍を超えて離れていたら `stale` にする。保持期間の境目の直後の検知では、前の観測が消えていて `stale` と出うる（1.4）。そのときは注記で「保持期間の境目のため観測の時刻が分かりません」と区別する。一部のメンバーだけが分からないときは、分かったメンバーのうち最も古い観測を時刻にし、分からない台数（`relations_unobserved_hosts`）を添える。
- 関係の同期が最初に成功する前の時点（`InventorySyncState.first_success_at` より前）の検知は、クラスタが分からないので、まとめずに単独のまま返す。デバイス ID でまとめる検知は、関係を使わないので、この制約を受けない。
- 保存済みの結果（スナップショット）は、保存した時点で計算した値を持つので、後で関係が消えても変わらない。
- vMotion: VM の移動は、ホストのまとめに関係しない。ホストのクラスタの移動はまれで、600 秒の同期の間に移ったホストは、前のクラスタとして扱われることがある。観測の時刻を添えるので、利用者はずれの可能性を判断できる。

### 3.6 まとめの条件と範囲

- **最小の台数:** **相異なるホストが 2 台以上**（検知の数ではない）。同じホストの検知が 2 件あっても、まとまりにしない。`host_count` も相異なるホストの数にする。
- **vCenter をまたがない:** 共通の対象の鍵は `(vcenter_id, 種類, 値)` にする。同じデバイス ID が複数の vCenter に見えても、別のまとまりにする（ストレージの計画書 2.2 の 4 と同じ規則）。
- **スタンドアロンのホスト:** クラスタの関係が無いので、クラスタでのまとめには入らない。デバイス ID でのまとめには入る。
- **パターンをまたがない:** `apd-timeout` と `apd-repeated` が同じ障害で両方当たっても、パターンごとに別のまとまりにする（パターンの計画書 9 章の 368 行と同じ考え）。
- **`ha-failover`:** まとめない（すでにクラスタ単位）。
- **対象で絞ったタイムライン:** moid で絞ると、問い合わせの段階でその moid の検知だけになる（1.1）。ホストで絞れば 1 台なのでまとまらない。クラスタで絞ると、ホストのパターンは 0 件になる（今と同じ。クラスタで絞ったときにホストのパターンを出すことは範囲外、9 章）。名前で絞ったときは、名前で落としたあとの検知をまとめる。
- **候補のデータストア（クラスタに落ちたストレージのまとまり）:** メンバーごとに `first_utc` の時点の `host_datastore` を引き、その積集合を求める。通常のクラスタでは、積集合はほぼすべての共有データストアになり、情報にならない。そのため、**積集合が 3 件以下のときだけ名前を出し、4 件以上なら件数だけを出す**（8 章の 4 で「出さない」も選べる）。原因とは書かず、「候補」と明記する。

### 3.7 API の応答

**互換の方針:** 今の項目 `detected_patterns`・`detected_patterns_total`・`omitted_patterns` は、中身も並びも変えない。調査資料の出力・インシデントへの追加・手掛かりの行の強調・時系列の手掛かり・手掛かりのリンクは、PR D まで今の項目を使い続け、今のまま動く。まとまりは新しい項目で返し、パターンのカードだけがそれを使う。

**新しい項目（`IncidentTimelineHighlights`）:**

- `detected_pattern_rows`: 単独の検知とまとまりを 1 行ずつ並べた一覧。20 件まで。1 行は次のどちらかである。
  - `kind: "detection"`: `detection`（今の `IncidentTimelineDetectedPattern` と同じ形）。
  - `kind: "group"`: `group`（次の項目）。
- `detected_pattern_rows_total`: 単独の検知とまとまりの数の合計。カードの「残り n 件」は、これと `detected_pattern_rows` の長さの差で出す（`TimelineHighlights.tsx:74`、`clueSummary.ts:16` を直す）。

**まとまり（`group`）の項目:** まとまり全体の値を持ち、代表の行は流用しない。

- `group_id`、`pattern_id`・`title`・`description`・`level`、`vcenter_id`・`vcenter_name`
- `scope`: `{kind: "cluster" | "device", moid, name, device_id}`
- `host_count`（相異なるホストの数）、`first_utc`（メンバーの最小）、`last_utc`（メンバーの最大）、`event_count`（メンバーの合計）
- `members`: メンバーの検知（今の形）。最大 50 件、`members_total` を添える
- `candidate_datastores`（クラスタに落ちたストレージのまとまりだけ）: `{total, items[≤3]}`（4 件以上なら `items` は空）
- `relations_observed_at`、`relations_status`、`relations_unobserved_hosts`（デバイスでまとめたときは `None`）

**並び:** 行は、レベルの高い順、行の `last_utc`（まとまりならメンバーの最大）の新しい順に並べる。同順位は、パターン・vCenter・共通の対象（単独なら対象の moid とデバイス）・行の `first_utc` の順で決める。まとまりは同じパターンのメンバーだけなので、レベルはパターンのレベルそのものである。これで、続いているまとまりは最新の時刻で並び、20 件の枠から押し出されない。

**ID:** `group_id` は、`{vcenter_id}:{pattern_id}:{scope_kind}:{scope_value}:{first_utc の UNIX 秒}` を SHA-256 にした先頭 16 桁（16 進）とする。応答の中で行と手掛かりを結ぶためだけの値で、保存しない。期間を広げる・自動更新でより前の検知が入ると、`first_utc` が変わり ID も変わる。画面で開閉や選択の状態を持つときは、`(vcenter_id, pattern_id, scope.kind, scope の値)` に、同じ組のまとまりの中での `first_utc` の古い順の番号を添えたものを鍵にする（連鎖の上限で同じデバイスのまとまりが 2 つに分かれても見分けるため）。React の key にも同じ鍵を使い、自動更新で `first_utc` が変わってもカードを作り直さない（中のボタンの焦点を保つ）。

**既定値:** 新しい項目（`detected_pattern_rows`・`detected_pattern_rows_total`）は、省略可能で既定値を `None` にする（空の配列・0 にはしない）。保存済みの古い結果（手動のスナップショットなど）は、`_result_for_response`（`api/routes/incident_timeline.py`）が `IncidentTimelineViewResponse.model_validate` で読み直して返す。既定値を空の配列にすると、古い結果でも「行が 0 件」として返り、画面は保存済みの検知を隠してしまう（PR #618 の Codex の指摘）。`None`（項目が無かった）と空の配列（まとめた結果が 0 件）を区別し、画面の zod は `null` と省略の両方を受けて、そのときだけ今の `detected_patterns` からカードを作る（今の表示）。テストは、新しい項目の無い保存済みの JSON を、スナップショットの API で読み、カードに検知が出るところまでを通しで確かめる。

**まとまりから検知をたどる:** `members` から、ホストごとの検知（moid・期間・件数・イベント ID の先頭 20 件）を見られる。受け入れ条件の 2 つ目を満たす。

### 3.8 計算する場所と量

- **計算する場所:** `services/event_patterns/grouping.py` を新しく作る。
  - `read_group_relations(session, detections)`（B2）: まとめの対象のパターンのホストについて、vCenter ごとに 1 回、`host_cluster`（と、要るときだけ `host_datastore`）の関係を、`[min first_utc, max first_utc]` に重なるものだけ読む（`ix_inventory_relations_child` で引ける）。観測の時刻も 3.5 のとおり読む。
  - `group_detections(detections, relations) -> list[DetectionRow]`: 純粋な関数。B1 では関係を渡さず、デバイスでのまとめだけを行う。
  - 呼び出し元（タイムライン、のちに概要と通知）が、必要なときに呼ぶ。
- **量の見積もり（未計測）:** 関係の行は「まとめの対象のホストの数 ×（1 ＋ 候補を出すときはデータストアの数）× 期間内の変化」である。64 台 × 100 データストアでも 6,400 行程度で、1 回の問い合わせで済む見込みである。まとめる処理は検知の数の `O(n log n)` である。検知の数は、パターンごとの行数の上限（10,000 行）から、多くても数千件である。`group_by` のパターンの検知が 2 件未満なら、関係を読まない。
- **保存しない理由:** 検知そのものを保存していない（Issue #574 の範囲）。まとまりだけを保存すると、検知と食い違う。

### 3.9 PR G: Issue #562 の対応の表を引く

- まとまりの候補になった `naa.`・`eui.` のデバイス ID について、メンバーごとに `first_utc` の時点の `inventory_datastore_devices` を引く。要素の候補は、ストレージの計画書 2.4 と同じく、修飾なしの ID（小文字）と `{メンバーのホストの moid}/{ID}` の 2 つにする。
  - 修飾なしの要素に当たったメンバー: 共有のデバイスとして、そのままデバイスでまとめる。当たったデータストア名（10 件まで）を添える。
  - 修飾つきの要素に当たったメンバー: そのホストのローカルのデバイスなので、デバイスでのまとめから外し、クラスタに落とす。
  - どちらにも当たらない（対応の記録が無い・記録の前）: 今のまま（接頭辞の規則で）デバイスでまとめ、データストア名は出さない。
- 対応の表の記録の始まり（`mapping_first_success_at`）より前の時点は、「記録が無い」と同じに扱う。

### 3.10 画面と出力

| 場所 | 見せ方 | PR |
|---|---|---|
| タイムラインのパターンのカード | `detected_pattern_rows` で描く。まとまりは 1 枚のカードにする。見出しはパターン名、対象は「クラスタ cl01 のホスト 16 台」か「デバイス naa.xxx のホスト 16 台」。期間・件数の合計・関係の時刻（`stale` なら注記）・候補のデータストア（3.6）を出す。「ホストごとの検知」を折りたたみで出し、各メンバーは今の `DetectedPatternItem` で描く（ホストごとの「インシデントに追加」「ここを起点にする」は今のまま使える）。まとまりの見出しには「ここを起点にする」（まとまりの `first_utc`）だけを付ける | B1（デバイス）、B2（クラスタ） |
| 調査資料の出力 | まとまりを 1 行にし、その下にホストを 20 台まで並べる | D |
| インシデントへの追加 | まとまりのカードの見出しにも追加の操作を付け、メンバーごとの最初のイベント（ホスト 20 台まで）を追加する。残りは「先頭の 20 台分を追加します」と添える。根拠の欄（`TimelineEvidenceSection.tsx`）の候補もまとまりにする | D |
| 手掛かりの行の強調 | まとまりは、メンバーの moid と期間の和で行を選ぶ（`clueRows.ts` の `patternRowsInScope` をまとまりに広げる）。`needsPatternEventTypes` と `TimelinePanel.tsx:566-569`、`clueLinks.ts`・`clueTimeline.ts` も行の一覧に切り替える | D |
| 概要の「対処が必要なもの」 | 1 行を「パターン名 — クラスタ名（ホスト 16 台）」にする。API の行に、まとまりの要約（共通の対象・台数・まとまりの最初と最後の時刻）を足し、`AttentionSection.tsx` で出す | D |
| ダイジェスト・チャット | 検知を使っていない（1.2）。範囲外 | — |

- B1・B2 の間、まとまりのメンバーで、今の `detected_patterns` の 20 件に入らなかったものは、手掛かりのリンク（`clueActions.find`）が見つからず、行の強調の操作が出ない。`clueActions.find` は検知を識別子の組（パターン・vCenter・moid・デバイス・時刻・先頭イベント）で引くので、20 件に入る検知は、単独のカードでもまとまりのメンバーのカードでも手掛かりのリンクが付く。一覧の行からメンバーのカードへ戻るときは、畳んだ「ホストごとの検知」を開いてから移る。カードの表示と、ホストごとのインシデントへの追加は動く。D でまとまりの単位に切り替えて解消する。
- 最初の PR は、タイムラインのカードと、そのための API の項目までにする（B1）。まとまりの見え方を画面で確かめてから、ほかの場所に広げるためである。

## 4. 設計: 通知への影響

### 4.1 案の比較

| 案 | 内容 | 長所 | 短所 |
|---|---|---|---|
| 1 | 画面と API だけまとめ、通知は今のまま | 既存のルール・状態・写しに影響しない | 「ホストの数だけ通知」が残る（提案レポートの見込みの一部を満たさない） |
| 2 | すべての `event_pattern` のルールで、通知をまとまりの単位にする | 設定が要らない | 既存の利用者の通知が、予告なく変わる。発火中の状態の移行が要る |
| 3 | ルールごとに選べるようにする（設定 `grouping: "host" | "shared"`、既定 `host`） | 既存のルールは変わらない。必要な利用者だけが切り替える | 設定と画面が増える。鍵を読む箇所（1.3 の表）の対応が要る |
| 4 | 新しいルールの種類（例: `event_pattern_group`）を足す | 鍵の空間が分かれ、`rule_type == "event_pattern"` で分岐している既存の箇所が影響を受けない | ルールの種類が増え、画面・取り込み・通知履歴・タイムラインの分岐を種類ごとに足す。パターンの選択とクールダウンの画面が重複する |

**推す案は 3 である（8 章の 6）。** PR B1〜D では案 1 の状態（通知は変えない）でマージし、PR F で案 3 を足す。案 4 でも、鍵を読む箇所（1.3 の表）は新しい種類の分岐として同じ数だけ直す必要があり、分岐の差は小さいので採らない。

### 4.2 案 3 の詳細（PR F）

- **順序:** F は B2 と C の後にする。C の前に F を入れると、APD の鍵が C のマージで `@cluster/…` から `@device/…` に変わる。下の引き継ぎの規則で通知し直しは防げるが、変わる回数を減らす。G でローカルと分かった ID がクラスタに落ちるときも、同じ規則で引き継ぐ。
- **鍵:** `grouping: "shared"` のルールでは、**相異なるホストが 2 台以上のまとまり** の鍵の真ん中を共通の対象にする。`{vcenter_id}:@cluster/{cluster_moid}:{pattern_id}`、`{vcenter_id}:@device/{device_id}:{pattern_id}`。1 台だけの検知と、共通の対象が決まらない検知は、今のホストの鍵のままにする。
  - 初版は「1 台でも共通の対象の鍵にする」としたが、改める。1 台だけのアラートが、ホストで絞ったタイムラインと対象の詳細画面（Issue #553）から消える。繰り返すホストが 1 台あるだけで、クラスタの鍵が発火中のままになる。下の引き継ぎの規則があれば、2 台目が出た・消えたときの鍵の入れ替わりで通知し直しは起きないので、1 台のときはホストの鍵にする。
  - `parse_event_pattern_context_key` は今のまま、真ん中を文字列として返す（`:` を含むデバイス ID でも、最後の `:` で分けるので崩れない）。真ん中が `@cluster/`・`@device/` で始まるかを判定する `parse_event_pattern_scope()` を足す。
  - `@` で始まる moid: 今の vCenter の moid の形（`host-10`、`domain-c7` など）には出ない見込みだが、確かめていない。`@` で始まる moid の行は、パターンの材料から除き、警告をログに残す（`query.py` の条件に足す。`grouping` の値に関係なく）。
- **引き継ぎの規則（鍵が変わるときの共通の規則）:** 評価のたびに、各検知について「その検知が取りうる鍵」（ホストの鍵、クラスタの鍵、デバイスの鍵）を求める。新しい鍵の状態を作るとき、その鍵のメンバーの検知がすべて、同じルールの発火中の別の鍵で**そのホストについて**通知済みなら、通知せずに発火中として作る。1 件でも通知済みでないメンバーがあれば通知する。古い鍵の発火中の状態は、範囲の中にその鍵の検知が無くなるので、今の規則で通知せずに解消される。
  - **通知済みのメンバーの記録:** `AlertState`（`db/models.py:937-947`）は、今は鍵・`fired_at`・`last_notified_at` しか持たず、どのホストについて通知したかを持たない。鍵が合うことと `fired_at` だけで判定すると、遅れて届いた別のホストの検知（例: クラスタの鍵がホスト A・B で 10:10 に発火しているとき、10:05 に終わるホスト C の検知が後から届く）を、通知済みとして黙って吸収してしまう（PR #618 の Codex の指摘）。そこで、`AlertState` に、通知した時点のメンバー（ホストの moid と、その検知の `last_utc`）を JSON の列で記録する（列を足す移行が要る。`shared` を使わないルールでは、ホスト 1 台の一覧になる）。「通知済み」は、「別の鍵の状態の記録に、そのホストがあり、記録の `last_utc` がメンバーの検知の `last_utc` 以上」のときだけとする。記録の無い古い状態（移行の前に発火したもの）は、鍵の真ん中がホストの moid ならそのホスト 1 台を通知済みとみなし、それ以外は通知済みとみなさない（通知し直す側に倒す）。
  - この規則を、次のすべてに当てる。
  - ルールを `host` から `shared` に、または逆に変えたとき。
  - まとまりが 1 台 → 2 台（ホストの鍵 → 共通の対象の鍵）、2 台 → 1 台（逆）になったとき。
  - 共通の対象が `@cluster` から `@device` に、または逆に変わったとき（C のマージ、G のローカルの判定）。
  - 鍵は文字列のままで、鍵のための移行は行わない。移行は、上の通知済みのメンバーの列を足す 1 つだけである（PR F）。
- **解消:** 今と同じ。範囲の中に、その鍵の検知が 1 件も無くなったら、通知せずに解消する。メンバーの一部の検知が範囲から外れても、ほかのメンバーが残っていれば発火中のままである。
- **ホストが後から加わったとき:** 今の規則（クールダウンを過ぎていれば再通知、クールダウン中は吸収）に従う（8 章の 7）。本文の台数は、そのときの範囲のメンバーで数える。ただし、「新しい出来事があるか」の判定は、まとまりの `last_utc` だけでは行わない。今の評価は、検知の `last_utc` が状態の `fired_at` 以下なら何もしない（`alert_eval_event_pattern.py`）。遅れて届いた別のホストの検知は、まとまりの最大の `last_utc` を進めないことがある（A・B が 10:10 まで通知済みのところへ、10:05 に終わる C の検知が後から届く）。この早い打ち切りの前に、通知済みのメンバーの記録（上）と比べ、記録に無いホスト、または記録より新しい `last_utc` のホストが 1 台でもあれば「新しい出来事あり」として、クールダウンの判定へ進める（PR #618 の Codex の指摘）。通知したら、記録を今のメンバーで書き直す。
- **鍵を読む箇所の扱い（1.3 の表）:**

| 場所 | `@cluster/…`・`@device/…` の鍵での扱い |
|---|---|
| 解消の判定 | 変更なし（パターンを取り出すだけ） |
| 対象名の解決（`alert_entity_resolution.py:253`） | クラスタは `inventory_objects` から名前を引く。デバイスは ID をそのまま名前にする |
| `_target`（`alert_history_read.py:65-82`） | `entity_moid` に `@…` を入れない（`None` にする）。新しい項目 `scope_kind`・`scope_value`・`scope_name` を返す。クラスタのときは `entity_moid` にクラスタの moid を入れてよい（タイムラインをクラスタで絞れる）が、ホストのパターンは 0 件になるので、リンクには moid を渡さない |
| インシデントの写し（`incidents.py:344-357`） | `entity_moid` は `_target` に従う（`@…` を写さない）。`entity_name` には「クラスタ cl01（ホスト 16 台）」のような表記を入れる。`context_key` はそのまま写す |
| 概要の発火中の行・インシデントの詳細の画面（`AttentionSection.tsx:280`、`IncidentDetails.tsx:432`） | `entity_moid` が `None` なので、リンクは vCenter と時刻だけになる（今の `vcenter_id` が無いときと同じ分岐）。表示名は `scope_name` |
| 対応手順の候補（`procedures.py:144`） | 共通の対象の鍵では、ホストを鍵から取らない（写しのイベントからだけ取る）。古い写しの鍵（ホストの鍵）は今どおり読む。新旧の鍵が混ざっても動くことをテストにする |
| タイムラインのアラートの行（`incident_timeline_view.py:1807-1810`） | `ref["entity_moid"]` に `@…` を入れない。`ref` に `scope_kind`・`scope_value` を足し、詳細の文に「対象: クラスタ cl01」を出す |
| 対象で絞ったタイムライン（`incident_timeline_view.py:1709-1725`） | ホストで絞ったとき、そのホストのクラスタの鍵は含めない（今の完全一致の `IN` のまま）。クラスタで絞ったときは、`{vc}:@cluster/{moid}:{pattern}` の鍵を `IN` に足す。対象の詳細画面の `entity_alert_keys()`（1.3）にも同じ規則を入れるよう、同書の PR C と合わせる |
| vCenter だけで絞ったタイムライン（1728-1732 行） | `startswith(f"{vc}:")` は、新しい鍵も `{vc}:` で始まるので、そのまま動く（コードを読んで確かめた） |
| 通知のテンプレート | 件名と `Resource:` に出す `context_key` は、変数を変えると利用者のテンプレートが壊れるので、そのまま残す。新しい変数 `resource_label`（「クラスタ cl01（ホスト 16 台）」「デバイス naa.xxx（ホスト 3 台）」、ホストの鍵なら今の対象名と moid）を足し、組み込みのテンプレート（firing・resolved・stale）の件名と `Resource:` はこれに替える。利用者のテンプレートは今の変数のまま動き、`resource_label` を使いたければ書き換える。利用者ガイドに書く |
| 手動の解消の本文（`alert_eval.py:158-163`） | `context_key` に加えて `resource_label` を出す |

- **通知の本文（details）:** 1 行目に「対象: クラスタ cl01（ホスト 16 台）」か「対象: デバイス naa.xxx（ホスト 16 台）」。ホストの名前を 10 台まで並べ、残りは「ほか n 台」。関係の時刻（観測の時刻）を添える。
- **評価の範囲の違い:** 通知は直近 1 時間（既定）だけを評価するので、通知の台数と、タイムラインで長い期間を見たときの台数は一致しないことがある。本文に「直近 n 時間の検知」と書く。
- **画面と検証:** ルールの画面（`AlertRulesPanel.tsx`）の選択欄、下書き（`alertRuleDrafts.ts`）、取り込みの検証（`alertRulesImportErrors.ts`）、作成・更新・取り込みの API の検証を同じ PR に入れる。知らない値は 422 にする。
- **既存の利用者への影響:** 既定が `host` なので、何もしなければ変わらない。利用者ガイド（`docs/userguide/alerts.md`）に、切り替えたときの振る舞い（引き継ぎ、対象で絞ったタイムラインにまとまりの通知が出ないこと、テンプレートの新しい変数）を書く。

## 5. 設計: アラームの手掛かりに配下の対象を含める（提案 2）

### 5.1 配下の決め方

| 案 | 内容 | 長所 | 短所 |
|---|---|---|---|
| (i) イベントの所属の役割 | イベントの子の表の `computeResource`・`datacenter` の行で、その対象に属するイベントを拾う | イベントの時点の所属を vCenter が付けている。600 秒の同期のずれも、vMotion のずれも無い。データセンターも扱える | 所属の役割が付かないイベント（付くかを確かめていない `esx.problem.*` の EventEx など）は拾えない。子の表の索引に時刻が無い（5.4） |
| (ii) インベントリの関係をたどる | その時点の `host_cluster` でホストを、`vm_host` で VM を求め、その moid のイベントを拾う | 関係の時点を明示できる。所属の役割が付かないイベントも、主な対象の moid で拾える | データセンター・フォルダ・リソースプールは関係を集めていない（1.4）。クラスタの VM は数千になり得て、`IN` が大きくなる。600 秒のずれがある |

**推す案は (i) である（8 章の 8）。** ただし、`esx.problem.*` の EventEx に所属の役割が付くかは確かめていない。付かないと分かったら、クラスタに限って (ii) でホストの moid を足すかを決め直す（10 章）。

対象の種別ごとの扱い:

| アラームの対象 | 配下として含めるもの |
|---|---|
| `ClusterComputeResource` | 子の表に `role = 'computeResource'` でそのクラスタを持つイベント。ホストだけか VM も含めるかは 8 章の 9 |
| `Datacenter` | 子の表に `role = 'datacenter'` でそのデータセンターを持つイベント。同上 |
| `ComputeResource`（スタンドアロン） | クラスタと同じ（`computeResource`）。`ComputeResource` の moid が `computeResource` の役割に入るかは確かめていない |
| `Folder`・`ResourcePool` ほか | 含めない。応答で「配下を含めていません」と示す（所属の役割も関係も無い） |

- **「ホストだけ」の判定:** イベントの主な対象（`events.entity_type`・`events.entity_moid`）が、`HostSystem` か、種別が NULL で moid が `host-` で始まるもの（`query.py:27-37` と同じ規則）。`objectType` の無い EventEx を落とさないためである。
- ログは含めない。ログはホスト名で照合し（`build_alarm_clues` の `entity`、1.5）、配下のホスト名を求めるには関係が要るためである（9 章）。

### 5.2 重複の除き方と印（設計で決める）

- 主な対象の問い合わせ（今のまま。主な対象と関連する対象）と、配下の問い合わせで、同じイベントが両方に出ることがある（主な対象がクラスタのイベントにも `computeResource` が付きうる）。
- イベントの id で重複を除き、`entity_match` は `primary` → `related` → `member` の優先で 1 つに決める。
- `EntityMatch`（`services/incident_timeline_view.py:217`）に `"member"` を足す。応答の先頭に `member_scope: "cluster" | "datacenter" | null` と `member_entity_types: "hosts" | "hosts_and_vms" | null` を付け、画面で「配下のホストのイベントを含みます」「配下を含めていません」と出す。

### 5.3 最初の兆候・新しい種別・構成変更・上限

- **最初の兆候:** 推す案は、**今の `first_signal` はアラームの対象（`primary`・`related`）のイベントだけで決め、配下のイベントからは別の項目 `member_first_signal`（`entity_match: "member"`）を返して、画面で「配下で最初の兆候」として別に出す** ことである（8 章の 10）。配下には無関係な VM やホストのイベントが多く、まとめて最初の兆候を選ぶと、アラームと関係のないイベントになりやすいためである。
- **新しい種別:** アラームの対象のイベントと配下のイベントを合わせて判定する。比べる先（直前の同じ長さの期間、`_event_types_seen_in_previous_period`）にも配下を含める。含めないと、配下のイベントの種別がほぼすべて「新しい」になる。直前の期間も 1 時間 30 分以下の固定の窓なので、5.4 と同じ形の問い合わせ（`GROUP BY event_type`）を、もう 1 つの窓に流す。
  - 印: `IncidentTimelineNewEventType` には代表のイベントの項目が無い（1.5）。新しい項目 `member_count`（その種別のうち配下のイベントの件数）を足す。`count == member_count` なら「配下のイベントだけ」と画面で示す。
  - 切り詰め: 配下のイベントを上限（次項）で切ったときは、新しい種別の `count` と `member_count` が実際より少なく出る。応答の `member_events_truncated` を見て、画面で「件数は切り詰めた範囲のもの」と添える。比べる先の問い合わせは `GROUP BY` で上限を付けないので、「新しいか」の判定は切り詰めの影響を受けない。
- **構成変更のカード:** 配下のイベントのうち構成変更（`config_change_kind` を持つもの）も、カード（`_config_change_cards`、968-982 行）に含める。クラスタのアラームの直前に、配下のホストの構成を変えたことは手掛かりになるためである。構成変更の補い（`_collect_config_change_events`）にも、同じ配下の条件を入れる。
- **上限:** 配下のイベントは、窓の中で最大 2,000 件にする（新しい設定 `alarm_clues_member_event_limit`、既定 2,000）。超えたら、`notable_score` の高い順、同じなら時刻の早い順に 2,000 件を残し、`member_events_truncated: true` と、窓の中の配下のイベントの総数を返す。アラームの対象そのもののイベントは切らない。今の `context_aggregation_max_rows` を超えたときの 422 は、アラームの対象のイベントだけで判定する。

### 5.4 SQL の形と負荷

- **採らない形:** `_entity_moid_match` の `UNION ALL` に、所属の役割の枝を足す形。子の表の枝には期間の条件が無いので、**そのクラスタの保持期間の全イベント**（所属の役割はほぼ全イベントに付く）を読む。部分索引からも外れる。1.5 の理由で、`OR id IN (...)` の形も採らない。
- **推す形:** PR #590 が退けたのと **同じ相関の EXISTS** である。ただし、外側の行が `events` の `(vcenter_id, occurred_at)` の索引で 1 時間 30 分以下の窓に抑えられるので、子の表を引く回数は「窓の中の vCenter のイベントの数」で上限が決まる。PR #590 のときは期間が任意（保持期間の全体まで）で、引く回数が期間に比例した点が違う。

```sql
SELECT ... FROM events INDEXED BY ix_events_vcenter_id_occurred_at  -- SQLite だけ（索引名は実装で確かめる）
WHERE events.vcenter_id = :vc
  AND events.occurred_at >= :ft AND events.occurred_at < :tt
  AND events.notable_score >= :min_score
  AND EXISTS (
    SELECT 1 FROM event_entities m
    WHERE m.event_id = events.id AND m.role = :member_role
      AND m.vcenter_id = :vc AND m.entity_moid = :moid
  )
  [AND (events.entity_type = 'HostSystem'
        OR (events.entity_type IS NULL AND substr(events.entity_moid, 1, 5) = 'host-'))  -- ホストだけのとき]
ORDER BY events.notable_score DESC, events.occurred_at, events.id
LIMIT :member_limit + 1
```

- `notable_score >= :min_score` は、今の一覧（1546 行）と揃える。
- SQLite は統計が無いと別の索引を選ぶことがあるので、今の前例（`query.py:53-54`、`incident_timeline_view.py:1466-1467`）と同じく `indexed_by` で外側の索引を明示する。子の表の側は `uq_event_entities_event_id_role_position` の先頭 2 列（`event_id, role`）で引ける。
- **PostgreSQL の見積もり（未計測）:** 外側を `(vcenter_id, occurred_at)` の Index Scan で読み、各行で子の表を Index Scan する Nested Loop（または Semi Join）になる見込みである。窓の中のイベントが 10,000 件なら、子の表の索引の参照が 10,000 回で、数十ミリ秒の桁と見込む。計画が Hash Semi Join になり、子の表の `(vcenter_id, entity_moid)` で所属の行を全部読む形を選ぶと、保持期間の全体を読む。その場合は実装で計画を確かめ、必要なら書き方を変える。
- **窓を読む問い合わせの数:** 配下のために窓を読む問い合わせは、最大 4 本になる。(1) 窓の中の件数の事前の数え（下記）、(2) 配下のイベントの一覧、(3) 直前の期間の種別（`GROUP BY`）、(4) 構成変更の補い。いずれも主な対象の問い合わせとは別の 1 本にし、`OR` でつながない。
- **打ち切り:** 窓の中の vCenter のイベントが多すぎる場合（例: 1 時間 30 分で 10 万件）は、(1) で窓の中の件数を先に数え、上限（例: 50,000 件）を超えたら配下を含めず、`member_events_truncated` と「件数が多いため配下を含めていません」を返す。
- **計測（PR E）:** イベント 10 万件・30 万件、窓の中のイベント 1,000 件・10,000 件の条件で、上の 4 本の問い合わせの SQLite と PostgreSQL の実行計画と時間を測り、PR の説明に記録する。
- 代わりの形: Issue #594（子の表に時刻の列と、`(vcenter_id, entity_moid, occurred_at)` の索引を足す）が入れば、子の表から窓で引ける。ただし Issue #594 の部分索引は所属の役割を除く案なので、そのままでは使えない。所属の役割を含む索引が要る。

## 6. PR の分け方

### PR A: 本書

本書を足す。ロードマップは利用者が別に直す。

### PR B1: まとめる処理の骨組みとデバイスのまとめ（約 650 行）

- `EventPattern.group_by` を足し、組み込みのパターンに値を入れる（1.1 の表）。定義の検証のテストを直す。
- `services/event_patterns/grouping.py` の純粋な関数（3.4、3.6、3.7）。共通の対象は PDL の `naa.`・`eui.` のデバイス ID だけ。関係は読まない。
- `_collect_detected_patterns` で、`detected_pattern_rows`・`detected_pattern_rows_total` を足す。`detected_patterns` は変えない。
- 画面: zod（`api/schemas/incidentTimelineView.ts`）、パターンのカードを行の一覧で描くこと、まとまりのカード、残りの件数（`TimelineHighlights.tsx:74`）、要約（`clueSummary.ts`）。
- 開発用のデータ: モックのインベントリのホスト 2 台に同時の PDL（同じ `naa.` のデバイス ID）と、1 台に `mpx.` のデバイス ID の PDL を足す（`dev/mock_mode_seed.py`）。モックのインベントリのホストは 2 台なので 3 台にはしない。画面写真用の種（`dev/screenshot_e2e_seed.py`）には足さない（`docs/images` の概要とタイムラインの画面写真と食い違わないようにするため。撮り直すときに足す）。
- 文書: `docs/userguide/timeline.md`、`docs/development/backend.md`、CHANGELOG。

### PR B2: クラスタのまとめ（約 450 行）

- `read_group_relations`（3.5、3.8）、クラスタでのまとめ、観測の時刻と `stale`、候補のデータストア（8 章の 4 の決定に従う）、カードの表示。
- 開発用のデータ: クラスタ 1 つのホスト 3 台に、同時の切断の繰り返しを足す。
  - 実装では、モックのインベントリのクラスタのホストが 2 台なので、2 台目に 1 台目と同じ時刻の切断の繰り返しを足し、2 台でまとめた（B1 の PDL と同じ理由で 3 台にはしない）。画面写真用の種には足さない。
  - 関係の読み取りは `services/event_patterns/group_relations.py`。問い合わせは、同期の状態に 1 回と、vCenter ごとに関係 1 回・観測の時刻 1 回、候補のデータストアを出すときだけ vCenter ごとにもう 1 回。検知とホストの数では増えない（`tests/services/test_event_pattern_group_relations.py` で、10 件と 960 件・ホスト 320 台・データストア 40 件の問い合わせの数が同じことを確かめる）。
  - 関係の時刻は、メンバーの `first_utc` 以前の最後の観測が無い（保持期間の境目）メンバーがいれば `stale` とし、その台数を `relations_unobserved_hosts` に入れる。時刻は分かったメンバーのうち最も古い観測で、全メンバーが分からなければ `None`（レビューの指摘で、1 台でも欠けると時刻を出さない形から改めた）。観測に問題が無い（`ok`）ときの所属の行は、カードの「説明」の中に置く。候補のデータストアは、返す 20 行に入ったまとまりについてだけ読む。

### PR C: APD のデバイス ID（約 200 行）

- 3.3 のとおり。B1 の後（B2 の前でもよい）。
  - 実装では、検知（`PatternDetection`）に、まとめるときだけ使う `group_device_id` を足した（`detection.py`）。応答の検知の `device_id` は PDL だけのまま。まとまりの `scope.device_id` には、代表のメンバーの元の表記を出す。
  - 「使ったイベントから取れる ID がちょうど 1 つ」は、ID の無い本文を数えず、取れた ID（小文字で比べる）が 1 種類のとき、と読んだ（開始の本文にだけ ID があり、タイムアウトの本文に無くても使う）。ただし、ID が 2 つ以上あって決められない本文が 1 つでもあれば、ほかの本文に ID が 1 つあっても使わず、クラスタに落とす（10 章の「デバイス ID の誤結合」の側に倒す）。この読み方は実装の判断で、変えるときは `detection.py` の `_group_device_id` だけを直す。

### PR D: 出力・追加・強調・概要（約 500 行）

- 調査資料の出力（`incident_timeline_export.py:265-286`）、インシデントへの追加（`timelineEvidence.ts`、`TimelineEvidenceSection.tsx`）、手掛かりの行の強調とリンク（`clueRows.ts`、`clueLinks.ts`、`clueTimeline.ts`、`TimelinePanel.tsx:566-569`）を、行の一覧に切り替える。
- 概要: `detected_patterns_last_24h` でまとめてから 3 件に切る。`DashboardDetectedPatternRow` にまとまりの要約を足し、`AttentionSection.tsx` で出す。

### PR E: アラームの手掛かりの配下（約 650 行）

- 5 章のとおり。`build_alarm_clues` と `_Scope`、応答の `member_scope`・`member_entity_types`・`member_first_signal`・`member_events_truncated`・`entity_match`・新しい種別の `member_count`、画面の表示（手掛かりの対象アラームの欄、`panels/timeline/`）。
- B〜D と独立。Issue #562 にも依存しない。

### PR F: 通知のまとめ（約 800 行）

- 4.2 のとおり。ルールの設定・検証・画面・取り込み、鍵を読む箇所の対応、引き継ぎの規則、テンプレートの変数、本文、利用者ガイド。B2 と C の後。

### PR G: データストア名とローカルのデバイス（約 300 行）

- Issue #562 の PR C（`inventory_datastore_devices`）の後。3.9 のとおり。表示と通知の本文と調査資料にデータストア名を出す。
- Issue #562 の PR G（LUN の関係を影響範囲マップに入れる）が入っていれば、まとまりのカードから影響範囲を開くリンクを足すかを、そのときに決める（本書の範囲外、9 章）。

**順序:** B1 → B2 → C → D → F → G。C は B2 より先でもよい。E はいつでもよい。Issue #562 が遅れても、B1〜F は進められる。

## 7. 各 PR のテスト

- **PR B1**
  - 純粋な関数: 同じ `naa.` のデバイスの PDL が 3 台で同時に出ると 1 つのまとまりになる。クラスタをまたいでもまとまる。`mpx.`・`t10.`・`vml.` の ID はまとまらない。同じホストの 2 件だけではまとまらない（相異なるホストで数える）。`host_count` は相異なるホストの数。連鎖: 開始の差が時間幅ちょうどならつながり、1 秒超えたらつながらない。最初のメンバーから時間幅の 3 倍を超えて始まった検知は新しいまとまり。1 台の長い repeat の検知が、後から始まった別のホストの検知を吸収しない。別のパターン・別の vCenter は別。
  - 並び: 続いているまとまり（最初の時刻は古いが最後の時刻が新しい）が、まとまりの `last_utc` で並び、20 件の枠に入る。16 台の PDL と、ほかのパターン 10 件があるとき、`detected_pattern_rows` にほかのパターンが入る。`detected_pattern_rows_total` と残りの件数。
  - 互換: `detected_patterns` の中身と並びが今と同じ（既存のテストがそのまま通る）。新しい項目の無い保存済みの JSON を読める（バックエンドと画面の両方）。調査資料の出力とインシデントへの追加が今のまま動く。
  - 画面: vitest（まとまりのカード、折りたたみのホスト、メンバーごとの操作）。画面写真を PR に添え、明暗の両テーマで確かめる。
- **PR B2**
  - 同じクラスタの 3 台の切断の繰り返しが 1 つのまとまりになる。別のクラスタは別。スタンドアロンのホストはクラスタでまとまらない。
  - 関係の時点: 障害の後にクラスタを移ったホストが、障害の時点のクラスタでまとまる。メンバーごとに `first_utc` の時点の関係を使う。同期の最初の成功より前の検知は単独のまま。観測が離れていると `stale`。保持期間の境目の注記。
  - 候補のデータストア: 積集合が 3 件以下なら名前、4 件以上なら件数だけ。
  - SQLite と PostgreSQL で関係の読み取りが通る（`tests/services/test_aggregation_dialects.py` に倣う）。
- **PR C**: APD の本文に `naa.` の ID が 1 つある・2 つある・無い・`mpx.` だけ・ファイルシステムの UUID だけ、の 5 通り。同じデバイスのクラスタをまたぐ APD がまとまる。
- **PR D**: 調査資料の Markdown がまとまりを 1 行にする。インシデントへの追加がホスト 20 台分になり、注記が出る。行の強調がメンバーの行を選ぶ。概要の 3 件がまとまりを 1 件と数える。
- **PR E**: クラスタのアラームで、配下のホストのイベントが `member_first_signal` と新しい種別に入り、`entity_match: "member"` と `member_count` が付く。`first_signal` は主な対象だけで決まる。主な対象と配下の両方に出るイベントが 1 件になり、`primary` が優先される。ホストだけのときに、`objectType` の無い EventEx（種別が NULL で `host-` の moid）が入る。フォルダでは含めず、注記が出る。上限を超えたときの切り詰めと印。窓の外の配下のイベントは入らない。別の vCenter の同じ moid は入らない。`min_score` より低い配下のイベントは一覧に入らない。SQLite と PostgreSQL の両方で通り、計測を PR に記録する。
- **PR F**: `host` のルールは今と同じ（既存のテストがそのまま通る）。`shared` で 16 台が 1 件の通知になる。1 台だけならホストの鍵。引き継ぎ: ルールの切り替え、1 台 → 2 台 → 1 台、`@cluster` → `@device`、のそれぞれで、通知済みなら通知しない・新しいホストがあれば通知する。後から加わったホストは、クールダウン中は吸収、後なら再通知。`@` で始まる moid が材料から除かれ、警告が出る。鍵を読む箇所（1.3 の表のすべて）。テンプレートの `resource_label` と、`context_key` を使う利用者のテンプレートが今のまま動くこと。知らない `grouping` の値が 422。

## 8. 利用者に決めてもらうこと

設計で決めてよいもの（ローカルのデバイスの扱い、行の並び、重複の除き方、上限の値の細部、1 台のときの鍵、最初の PR の範囲）は本文で決めた。ここには、利用者の使い方や受け入れ条件の解釈に関わるものだけを挙げる。

| # | 論点（説明） | 選択肢 | 推す案と理由 | 選ぶと何が変わるか |
|---|---|---|---|---|
| 1 | 共通の対象の決め方。複数のホストの検知を「同じ原因」として 1 つにまとめるとき、何を共通の対象にするか | (a)＋(c): パターンごとに層を決め、ストレージはイベントの共有のデバイス ID、無ければクラスタ ／ (b): ホストが共有するデータストアのうち最も狭いものを選ぶ ／ クラスタだけ（デバイスも使わない） | **(a)＋(c)**。どのデータストアが原因かは関係だけでは決まらず、(b) は根拠の無い名前を原因として見せる。デバイス ID が取れればクラスタをまたいでまとめ、取れなければ「同じクラスタ」という事実だけを示す | (b) を選ぶと、データストアの名前でまとまるが、名前が原因と違うことがある。クラスタだけにすると、同じ LUN の障害でもクラスタごとに分かれる |
| 2 | 受け入れ条件 1 の読み替え。APD の本文にデバイス ID が無いと、まとまりは「同じクラスタ」で、「同じデータストア」を示せない | 読み替えを受け入れる（同じクラスタのまとまりで条件 1 を満たしたとする） ／ 受け入れない（データストアを示せるまで条件 1 は未達とし、Issue #562 の PR E のパスの状態で原因のデバイスを推定する作業を範囲に足す） | **受け入れる**。原因の層がホストより下にあることは、同じクラスタで同時という事実で示せる。推定を足すと、パスの状態の記録（未着手）を待つことになる | 受け入れないと、Issue #573 の完了が Issue #562 の PR E と、推定の設計に依存する |
| 3 | 時間の窓。別のホストの同じパターンの検知を、どこまで離れていても同じまとまりとみなすか | 上限つきの連鎖（開始の差が時間幅以内で、最初のメンバーから時間幅の 3 倍以内） ／ 上限なしの連鎖 ／ 固定の 10 分で連鎖 ／ 期間が重なるときだけ | **上限つきの連鎖**。順に落ちるホストをまとめつつ、長く続く 1 台の検知が、後から別の理由で出たホストを吸収しない。数はパターンの時間幅から決まる | 上限なしだと、長い障害の間に出た無関係な検知もまとまる。重なるときだけだと、数分ずれて始まった同じ障害が分かれる |
| 4 | 候補のデータストア。クラスタでまとめたストレージのまとまりに、全メンバーがマウントしているデータストアを「候補」として添えるか | 3 件以下なら名前、4 件以上なら件数だけ ／ 常に名前を 10 件まで ／ 出さない | **3 件以下なら名前、4 件以上なら件数だけ**。通常のクラスタでは全共有データストアが並び、情報にならない。少数に絞れたときだけ手掛かりになる | 常に出すと、原因と無関係な名前が並び、読み違えを招く。出さないと、少数に絞れた場合の手掛かりを捨てる |
| 5 | APD の検知の単位（ストレージの計画書の決定 8 を、ここで決める） | 検知はホストのまま、まとめるときだけ本文のデバイス ID を使う ／ APD をデバイスごとの検知にする（`subject="device"`） ／ デバイス ID を使わない | **検知はホストのまま、まとめるときだけ使う**。検知の数・通知の鍵・既存の通知の状態を変えずに、同じ LUN の APD をまとめられる | デバイスごとの検知にすると、1 台のホストで複数の LUN が APD になったとき検知が増え、既存の APD のルールの鍵が変わる |
| 6 | 通知の扱い。今はホストごとに通知する。まとまりで 1 件にするか | ルールごとに選ぶ（既定はホストごと） ／ 今のまま（画面と API だけまとめる） ／ すべてのルールでまとめる ／ 新しいルールの種類を足す | **ルールごとに選ぶ（既定はホストごと）**。既存の利用者の通知を変えず、必要な人だけが切り替えられる | 今のままだと、16 台の障害で 16 件の通知が続く。すべてでまとめると、既存の利用者の通知が予告なく変わる |
| 7 | まとまりにホストが後から加わったときの通知（まとめるルールのとき） | 今と同じ（クールダウンを過ぎていれば再通知） ／ 台数が増えたら、クールダウン中でもすぐ再通知 | **今と同じ**。障害が広がる間に通知が増えすぎない。台数は次の通知の本文に出る | 今と同じにすると、同じクラスタの別のホストが**無関係な理由で**同じパターンになっても、クールダウン中は吸収され、すぐには通知されない。すぐ再通知にすると、順に落ちるホストの数だけ通知が増える |
| 8 | アラームの手掛かりで、配下の対象を何で決めるか | イベントに付いた所属（クラスタ・データセンター） ／ インベントリの関係をたどる | **イベントに付いた所属**。イベントが起きた時点の所属で、同期のずれが無く、データセンターも扱える。関係はデータセンターを集めていない。ただし、ESXi が出す一部のイベントに所属が付くかは確かめていない | 関係をたどると、データセンターのアラームでは配下を含められず、クラスタの VM が多いと問い合わせが重くなる |
| 9 | 配下に VM を含めるか（クラスタとデータセンターで一貫させる） | クラスタはホストと VM、データセンターはホストだけ ／ どちらもホストだけ ／ どちらもホストと VM（上限で切る） | **クラスタはホストと VM、データセンターはホストだけ**。クラスタの VM の障害（HA の再起動など）はクラスタのアラームの手掛かりになる。データセンターの VM は数千台になり、上限に達して手掛かりが VM の雑音で埋まる | どちらもホストだけだと、クラスタのアラームで VM のイベントが見えない。どちらも VM を含めると、データセンターのアラームで切り詰めが常に起きる |
| 10 | 手掛かりの「最初の兆候」に配下のイベントを使うか | アラームの対象だけで決め、配下は「配下で最初の兆候」として別に出す ／ まとめて 1 つの最初の兆候にする ／ 配下は最初の兆候に使わない（新しい種別と構成変更だけ） | **アラームの対象だけで決め、配下は別に出す**。配下には無関係なイベントが多く、まとめると最初の兆候がアラームと関係のないものになりやすい。別に出せば、配下で先に起きたことも見える | まとめると、最初の兆候が配下の VM のイベントになることがある。使わないと、配下のホストで先に起きた兆候が見えない |

### 8.1 決まったこと（2026-12-09、利用者の決定）

10 の論点は、すべて推す案のとおりに決まった。本文は、推す案を前提に書いてあるので、改訂は要らない。

| # | 論点 | 決定 |
|---|---|---|
| 1 | 共通の対象の決め方 | (a)＋(c)。パターンごとに層を決め、ストレージはイベントの共有のデバイス ID、無ければクラスタ。原因のデータストアは名指ししない |
| 2 | 受け入れ条件 1 の読み替え | 受け入れる。同じクラスタのまとまりで、条件 1 を満たしたとする |
| 3 | 時間の窓 | 上限つきの連鎖（開始の差が時間幅以内で、最初のメンバーから時間幅の 3 倍以内） |
| 4 | 候補のデータストア | 3 件以下なら名前、4 件以上なら件数だけ |
| 5 | APD の検知の単位 | 検知はホストのまま、まとめるときだけ本文のデバイス ID を使う（ストレージの計画書の決定 8 は、これで決まった） |
| 6 | 通知の扱い | ルールごとに選ぶ（既定はホストごと） |
| 7 | ホストが後から加わったときの通知 | 今と同じ（クールダウンを過ぎていれば再通知） |
| 8 | 配下の決め方 | イベントに付いた所属（クラスタ・データセンター） |
| 9 | 配下に VM を含めるか | クラスタはホストと VM、データセンターはホストだけ |
| 10 | 手掛かりの「最初の兆候」 | アラームの対象だけで決め、配下の分は別に出す |

## 9. 範囲外

- 検知とまとまりの保存、再発の把握（Issue #574）。
- HA のフェイルオーバーで、障害ホストに載っていた VM で結ぶこと（影響範囲マップ 8 章の 343 行。パターンの計画書 10 章の 376 行の「段ごとに同じ対象の役割を変えること」も同じく範囲外のまま）。
- 障害パターンの検知から影響範囲を開くこと（影響範囲マップ 8 章）。Issue #562 の PR G の後に検討する。
- APD の本文にデバイス ID が無いとき、ホストごとの LUN のパスの状態（ストレージの計画書の PR E）から原因のデバイスを推定すること（8 章の 2 で「受け入れない」を選んだ場合は範囲に入る）。
- クラスタで絞ったタイムラインで、配下のホストのパターンの検知を出すこと。
- アラームの手掛かりで、配下のホストのログ・メトリクスを含めること。フォルダ・リソースプールの配下。
- タイムライン本体（`/view`）の対象の絞り込みで、所属の役割を使うこと（Issue #572 が意図して除いた）。
- ホストで絞ったタイムラインと対象の詳細画面に、そのホストを含むまとまりの通知（クラスタの鍵）を出すこと。
- ダイジェスト・チャットへのまとまりの受け渡し（今は検知そのものを渡していない）。渡すときは moid を含むので、LLM への匿名化（PR #356）を通す。
- 管理者がまとめる層を設定で変えること。

## 10. リスク

- **クラスタでのまとめの誤り:** NIC のリンクの不安定はクラスタと物理スイッチが一致しないので、まとめすぎることがある。切断はクラスタをまたぐ原因（vCenter 側）で、まとめなさすぎることがある。どちらも「同じクラスタで同時」という事実を示すだけで、原因とは書かない。
- **デバイス ID の誤結合:** `naa.`・`eui.` に限っても、実機でローカルのディスクが同じ ID を見せる例があれば、別々のホストのディスクが 1 つにまとまる。G で対応の表を使えば、ローカルと記録された ID は外せる。G の前は、接頭辞の規則だけが頼りである。
- **候補のデータストアを原因と読み違える:** 画面と通知で「候補」と明記し、4 件以上は件数だけにする。
- **関係の時点のずれ:** 600 秒の同期の間にクラスタを移ったホストは、前のクラスタとして扱われることがある。観測の時刻を添える。
- **鍵の入れ替わり（PR F）:** 共通の対象や台数が変わると鍵が変わる。引き継ぎの規則で、通知済みのメンバーだけなら通知し直さない。規則の誤りは、通知の重複か見落としになるので、テストで組み合わせを網羅する。
- **無関係な検知の吸収（PR F）:** まとめるルールでは、同じクラスタで同じパターンの検知は 1 つの鍵になる。クールダウン中に、同じクラスタの別のホストが別の理由で同じパターンになっても、`fired_at` に吸収されて通知されない（クールダウンの後の再通知で台数として現れる）。ホストごとの通知が要る利用者は、ルールを `host` のままにする。
- **対象で絞ったタイムラインからまとまりの通知が消える（PR F）:** ホストで絞ったとき、クラスタの鍵は出さない。利用者ガイドに書く。
- **利用者のテンプレート（PR F）:** `context_key` を件名に使う利用者のテンプレートでは、まとまりの通知の件名に `@cluster/…` がそのまま出る。新しい変数への書き換えを利用者ガイドで案内する。
- **手掛かりの配下の問い合わせの重さ（PR E）:** 窓の中の vCenter のイベントが多いと重い。PostgreSQL が窓で駆動しない計画を選ぶと、保持期間の全体を読む。件数を先に数えて打ち切り、計画を PR E で確かめる。
- **所属の役割が付かないイベント:** `esx.problem.*` の EventEx に `computeResource` が入らないと、クラスタのアラームの手掛かりに APD などが入らない。そのときは関係をたどる案（5.1 の (ii)）を、クラスタに限って足すかを決め直す。
- **計算の重さ:** タイムラインと概要と通知の評価のたびに、関係を 1 回読む。概要は 60 秒覚える。`group_by` のパターンの検知が 2 件未満なら関係を読まない。

## 11. 確かめていないこと

- APD のイベントの本文に、デバイス ID が入るか（ストレージの計画書 501 行と同じ。テストのフィクスチャに APD の本文の例が無い）。
- `naa.`・`eui.` の ID が、実機で別々のホストのローカルのディスクに同じ値で出ることが無いか。
- `esx.problem.*` の EventEx（APD・PDL・NIC）に、子の表の `computeResource`・`datacenter` の行が付くか。主な対象がクラスタのイベントに `computeResource` の行が付くか。
- vCenter のアラームの区間で、`triggeredAlarmState` の対象が実際にどの種別になるか（クラスタ・データセンター・フォルダのアラームがどれだけあるか）。アラームの定義の場所ではなく、発火した対象が入るかも含めて、実機では確かめていない。
- `ComputeResource`（スタンドアロン）の moid が、イベントの `computeResource` の役割に入るか。
- 別のホストの同じ障害の開始のずれが、パターンの時間幅と、その 3 倍の上限に収まるか。
- 窓で駆動する EXISTS（5.4）の、SQLite と PostgreSQL での実行計画と時間。外側の索引の名前（実装で確かめる）。
- 関係の読み取り（3.8）の時間。
- vCenter の moid に `@` が出ないこと。
- Issue #562 の PR C の対応の表の形（同書は改訂中で、決定 12・17 の反映が残っている）。PR G は、その形が決まってから細部を決める。
