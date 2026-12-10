# 対象（ホスト・VM・データストア・クラスタ・ネットワーク）の詳細画面

最終更新: 2026-12-09（計画の改訂 3。9.1 の決定のうち推す案と違う 2 つ（5 と 13）を本文に反映し、PR B の着手に合わせて今のコード（origin/main 41b10412）で前提を確かめ直した。PR A は PR #587 でマージ済み。PR B の実装で分かったことを 10 章の PR B に書いた。PR B のレビューを受けて 1.8・3 章・4.0・4.1・9 章の 22 を直した）

[障害調査の UX 改善レポート](../reports/ux-troubleshooting/report.md) の未実装の提案 UXP-02（[Issue #553](https://github.com/t-m0riyama/vcenter-event-assistant/issues/553)）の計画である。追跡は [Issue #558](https://github.com/t-m0riyama/vcenter-event-assistant/issues/558)、進める順は [UX 改善と機能追加の進め方](2026-12-08-ux-and-feature-roadmap.md)（PR #581。以下「ロードマップ」）にある。

入口になるのは Issue #543（イベント一覧と概要の対象の列）と Issue #552（横断検索）である。現在の状態の区画は、Issue #564 の計画書（`docs/plans/2026-12-08-entity-state.md`、PR #582）の API を使う。この API と、Issue #561・Issue #565 の状態は、どれも main にマージ済みである（1.11）。

本書は [影響範囲マップ](2026-11-23-impact-map.md) と [タイムラインの障害調査の 4 段](2026-12-04-timeline-investigation-steps.md) の書式に倣う。vCenter の管理対象を指す ID（`host-10` のような値）を **moid**、対象どうしの親子や利用の関係を **関係** と呼ぶ（影響範囲マップと同じ）。コードの場所は、バックエンドを `src/vcenter_event_assistant/` から、画面を `frontend/src/` から、テストを `tests/` から書く。行番号は、特に断らない限り origin/main（93d86f70）のものである。改訂 3 で確かめ直した箇所（1.1・1.4・1.6・1.8・1.11 と、決定 5・13 にかかわる箇所）は、origin/main（41b10412）の行番号にした。その間に Issue #543・#545・#572・#564・#561・#565・#547・#548・#549 が入り、`App.tsx`・`appHashRouting.ts`・タイムライン・イベント一覧・状態の API が変わっている。

## 進捗

| PR | 内容 | 依存 | 状態 |
|---|---|---|---|
| A | 本書 | なし | 完了（PR #587） |
| B | 画面の骨組み（隠しタブ `entity`、URL、見出し、`GET /api/entities/summary`、存在しない vCenter の表示、タイムラインからの入口） | Issue #545（マージ済み） | 完了（PR #620） |
| C | 区画「現在のアラームと発火中のアラート」（`GET /api/entities/alerts`、アラートの鍵の共通関数、`useAlarmRequest` の自動更新の改修） | B | 実装済み（PR は未作成）。期間のアラームの区間（`alarms/history`）も区画に入れたので、要求は 1 回に 3 本（4.2） |
| D | 区画「直近のイベントと構成の差分」（`GET /api/events` の対象の絞り込み） | B、Issue #572（マージ済み） | 実装済み（PR は未作成）。PR C の上に積む。イベント一覧も moid で絞って開けるようにした（10 章の PR D） |
| E | 区画「主なメトリクス」（小さなグラフ、平常の帯、帯の応答に「集計の対象か」を加える） | B | 実装済み（PR は未作成）。PR D の上に積む。`aggregated` は判定を伝えるだけで、帯の計算は変えない（10 章の PR E） |
| F | 区画「関係する対象」と「紐付いている過去のインシデント」（逆引きの API と索引の移行、影響範囲の表示の部品の切り出し） | B | 実装済み（PR は未作成）。PR E の上に積む。影響範囲の区分の表示は `ImpactGroupList` に切り出し、タイムラインの表示は変えない（10 章の PR F） |
| G | 区画「現在の状態」（Issue #564・Issue #561・Issue #565 の API を表示） | B、Issue #564 の API（マージ済み） | 実装済み（PR は未作成）。PR F の上に積む。ホストに割り当てたライセンスは 9 章の 22 の推す案で出し、`entity-states` に `element` の絞り込みを足した（10 章の PR G） |
| H | イベント一覧と概要の入口（対象名のリンク） | B、Issue #543（マージ済み） | 実装済み（PR は未作成）。PR G の上に積む。H で Issue #553 の実装は終わり（入口の残りは 12.1 の後続。10 章の PR H） |

依存の Issue（#545・#543・#572・#564・#561・#565）は、どれも main にマージ済みで、待っているものは無い。

利用者ガイドの画面写真（`docs/images`）は、PR B では撮らない。PR B の画面は見出しだけで、区画がそろってから撮る方が、写真を撮り直す回数が少ないためである。区画のそろう PR（C〜G の最後にマージするもの）で撮る予定だったが、C〜G では撮らなかったので、PR H で撮った（`docs/images/entity-detail.png`。10 章の PR H）。PR のレビュー用の画像（`scripts/pr_screenshots/run.py`）は、PR ごとに撮る。

各 PR は単独でマージでき、テストが通る状態にする。新しい API は、それを使う画面と同じ PR に入れる（使われない API だけの PR を作らない）。画面は PR B のタイムラインの入口から開けるので、C〜G の区画は、マージした時点で利用者に届く。移行を含むのは PR F だけである。

見積もりの行数（テストと文書を含む概算）は、B が約 600、C が約 750、D が約 450、E が約 450、F が約 600、G が約 350、H が約 200 である。

## Context

今、1 つの対象について分かることは、対象で絞ったタイムラインの「絞った対象の影響範囲と変更」（`panels/timeline/TimelinePanel.tsx:1350-1375`）に集まっている。ただし、選んだ期間の中の情報に限られる。その対象が過去にどのインシデントに関わったか、いまアラームが出ているかは、別のタブで調べる。

レポートの提案は、1 つの対象について、現在のアラームと発火中のアラート、直近のイベントと構成変更、主なメトリクスの小さなグラフ（平常の帯つき）、関係する対象、紐付いている過去のインシデントを 1 画面にまとめることである。データはほぼ集まっている。主な作業は、画面と、対象を軸にした読み取りの API である。

本書で「決定」と書くのは、Issue の記録と利用者の決定に残っているものだけである。それ以外は、9 章で利用者に決めてもらう。

- 決定: タブの並び（Issue #545 の決定事項のコメント、2026-12-08）。概要・タイムライン・インシデント・イベント・ログ・グラフ・通知履歴・ダイジェスト・チャット・設定の順である。
- 決定: 本書を作ってから実装に進む（Issue #553 と Issue #558 のコメント、2026-12-08）。
- 決定: 進める順（Issue #558 の 2026-12-07T17:46 のコメント「進める順の決定（2026-12-08）」、ロードマップ）。Issue #553 は第 5 波で、Issue #552（横断検索）と並べる。第 5 波に置くのは、Issue #564・Issue #561・Issue #565 で集める現在の状態を、詳細画面に最初から載せるためである（ロードマップの 46 行）。Issue #543（対象の列）と Issue #572（タイムラインの対象の絞り込みに関連する対象を含める）は第 1 波で、どちらもマージ済みである。
- 決定: スマートフォンの対応は重視しない（Issue #558 の本文）。
- 決定: 9 章の 21 項目は、2026-12-08 にすべて決まった（9.1、PR #597）。推す案と違う 2 つ（5 と 13）は、改訂 3 で本文に反映した。
- 決定済み（2026-12-10、利用者）: 改訂 3 で足した 9 章の 22。推す案 (b)〔ホストに割り当てたライセンスの名前と期限を出す〕で実装。2026-12-10 に利用者が「出す」と決定。出さない設定にする場合は `ENTITY_STATE_READS.host.assignedLicense` を false。

## 1. 前提（コードで確かめたこと）

### 1.1 インベントリと影響範囲

- 管理対象の表 `InventoryObject`（`db/models.py:147-163`）は、vCenter の ID と moid の組で一意である（制約 `uq_inventory_objects_vcenter_moid`）。名前、種別、`first_seen_at`、`removed_at` を持つ。
- 同期のたびに、見えた対象の名前と種別を更新する（`services/inventory.py:256-258`）。見えなくなった対象には `removed_at` を付ける（`services/inventory.py:268-269`）。保持期間（`event_retention_days`、既定 7 日）を過ぎた `removed_at` の対象は消す（`services/inventory.py:528-537`）。
- **vCenter の作り直し:** vCenter の `instance_uuid` が変わると、その vCenter のすべての対象に `removed_at` を付け、関係を閉じる（`services/inventory.py:169-189`）。後の観測で同じ moid が戻ると、同じ行を使い直す（`services/inventory.py:259-266` の注記）。したがって「vCenter の ID と moid の組で同じ対象」は、1 つの vCenter のインスタンスの中でだけ成り立つ。作り直した vCenter の `host-10` は、別の機械のことがある（13 章、9 章の 12）。
- 影響範囲の API `GET /api/inventory/impact`（`api/routes/inventory.py:37-66`）は、`vcenter_id`・`entity_moid`（1〜256 文字）・`at` または `from`/`to` を受け取る。vCenter が無ければ 404 である。
- 種類ごとにたどる関係は `services/inventory_impact.py:46-67` にある。ホストはクラスタ・VM・データストア・ネットワーク、VM はホスト・クラスタ・データストア・ネットワーク、データストアはホストと VM である。1 区分の上限は 200 件（`inventory_impact.py:32`）。
- **クラスタとネットワーク（改訂 3 で確かめた。41b10412）:** インベントリの収集が読む種類は、VM・ホスト・クラスタ・データストア・ネットワークの 5 つである（`collectors/inventory.py:27-46`）。種類の名前（`InventoryObject.entity_type`）は次の 7 つになる。
  - VM は `VirtualMachine`、ホストは `HostSystem`、データストアは `Datastore`、クラスタは `ClusterComputeResource` である。
  - ネットワークは `Network`・`DistributedVirtualPortgroup`・`OpaqueNetwork` の 3 つである（`collectors/inventory.py:14` の `_NETWORK_TYPES`。`vim.Network` を読むと、この 3 つの型が返る）。
  - 関係は、ホストとクラスタ（`host_cluster`）、VM・ホストとデータストア（`vm_datastore`・`host_datastore`）、VM・ホストとネットワーク（`vm_network`・`host_network`）、VM とホスト（`vm_host`）である（`collectors/inventory.py:15-26`）。クラスタから VM へは、ホストを経てたどる。
  - 影響範囲の `_GROUP_PATHS`（`inventory_impact.py:46-67`）は、この 7 つの種類をすべて持つ。クラスタはホストと VM（ホスト経由）、ネットワーク（3 つの型とも）はホストと VM である。したがって、この 7 つは `unsupported_type` にならない。`unsupported_type` になるのは、フォルダ（`group-d1` など）、データセンター、リソースプール、分散スイッチなど、表に無い種類である。
  - テストは `tests/test_inventory_api.py:170-212` の `test_inventory_impact_groups_by_target_type` が、7 つの種類の関係を確かめている。
- 応答の状態 `ImpactStatus` は 6 種類（`api/schemas/inventory.py:11-18`）で、判定は `inventory_impact.py:70-91` にある。種類が表に無ければ `unsupported_type`、記録が無ければ `not_recorded`、対象が無ければ `unknown_target`、その時点で見えていなければ `absent_at_time` である。
- 対象が無いときは、種類を、子の表 `EventEntity` の最新の種別で補う（`inventory_impact.py:94-107`）。名前が無いときは moid を名前にする（`inventory_impact.py:351`）。
- 関係の区分を読むのは、状態が `ok`・`stale`・`absent_at_time` のときだけである（`inventory_impact.py:343-347`）。`at` を今にすると、消えた対象の関係は閉じているので空になる。

### 1.2 アラーム

- 現在のアラームは、vCenter ごとのスナップショット（`VCenterAlarmSnapshot`、`db/models.py:61-75`。`items` は JSON）から読む。区間は `VCenterAlarmInterval`（`db/models.py:78-104`）で、`(vcenter_id, entity_moid)` の索引がある。
- 経路は `/api/alarms` の下にあり、権限は viewer である（`api/routes/alarms.py:29`）。`GET /api/alarms/active` は `vcenter_id` と `entity_moid` を受け取り、`entity_moid` には `vcenter_id` が要る（`alarms.py:168-177`）。絞り込みはスナップショットの JSON の中で行う（`alarms.py:120-122`）。vCenter が無ければ 404 である。1 ページは 50 件で、ページを読む間にスナップショットが変わると 409 になる（`alarms.py` の署名の照合）。
- `GET /api/alarms/history` は期間と任意の `entity_moid` を受け取る（`alarms.py:278-308`）。
- 観測の状態（`disabled`・`pending`・`failed`・`stale`・`ready`）は `VCenterStatus` に出る（`alarms.py:47-53`、判定は `alarms.py:69-80`）。
- **既存の部品がある。** `panels/alarms/AlarmPanels.tsx:110` の `CurrentAlarms({ vcenterId, entityMoid, active, refreshRevision })` と、`panels/alarms/AlarmHistory.tsx:107` の `AlarmHistory` は、対象で絞った表示と自動更新（`panels/alarms/useAlarmRequest.ts:12-15`）を持つ。タイムラインで使っている。
- **ただし、取得のフック `useAlarmRequest` は表示を残したまま取り直せない。**
  - 要求を起こすたびに（内部のタイマー、`refresh`、`refreshRevision` のどれでも）、結果を `data: null, loading: true` に置き換える（`useAlarmRequest.ts:20-22`）。失敗したときも `data: null` にする（28-31 行）。自動更新のたびに表示中のアラームが消え、失敗すると消えたままになる。
  - タイマー（15 行）は、利用者の設定と `path` が null でないことだけを見る。ページの非表示は見ない。`CurrentAlarms` は `active` が偽なら `path` を null にする（`AlarmPanels.tsx:129`）ので、タブが隠れていれば止まる。
  - `CurrentAlarms` は、`data` が変わるたびに「続きを読み込む」で足したページを捨てて 1 ページ目に戻す（`AlarmPanels.tsx:131-146`）。
  - このフックを使うのは 5 か所である。概要の `AlarmSummary`（`AlarmPanels.tsx:89`）と `RunningTaskSummary`（`RunningTasks.tsx:107`）、タイムラインの `CurrentAlarms`（`AlarmPanels.tsx:130`）、`RunningTasks`（`RunningTasks.tsx:200`）、`useAlarmIntervals`（`useAlarmIntervals.ts:43`。`AlarmHistory` が使う）。概要の 2 つは `active` を受け取らず、概要のタブが隠れていても取り直す。
  - **改訂 3 で確かめた（41b10412）:** `useAlarmRequest.ts` は、上の動き（要求のたびに `data: null, loading: true`、失敗で `data: null`、タイマーはページの非表示を見ない）のままである（20-22 行、28-31 行、15 行）。呼ぶ 5 か所も同じで、行は `AlarmPanels.tsx:66,115`、`RunningTasks.tsx:107,208`、`useAlarmIntervals.ts:48` に動いた。Issue #547 で、`useAlarmIntervals` に `keepWhilePeriodAdvances`（`useAlarmIntervals.ts:17,57`）が入った。これは vCenter と対象が同じなら、期間が進んでも前の結果を保つもので、フックの外の層で保っている。`CurrentAlarms` と概要の 2 つには及ばないので、6.1.1 の改修の必要は変わらない。

### 1.3 発火中のアラート

- 今の状態は `AlertState`（`db/models.py:797-815`）に持つ。`state` は `firing`・`resolved`・`stale` で、`context_key` は `String(512)` で索引がある。moid の列は無い。
- 鍵の形（`services/alerting/alert_eval_common.py`）:
  - `metric_threshold`: `{vcenter_id}:{entity_moid}`（20-22 行）。
  - `event_pattern`: `{vcenter_id}:{entity_moid}:{pattern_id}`（39-41 行）。分けるときは最初と最後の `:` で分ける。注記に「対象の moid はコロンを含み得る」とある（44-53 行）。
  - `event_score`: イベント種別だけで、vCenter も対象も持たない（`services/alerting/alert_entity_resolution.py` の冒頭）。
- **タイムラインは完全一致で引いている。** 対象を指定したタイムラインは、metric の鍵の完全一致と、event_pattern の鍵を `BUILTIN_PATTERNS` から作った `IN` で引く。ルールの種類も条件に入れる（`services/incident_timeline_view.py:1609-1622`）。LIKE は使わない。event_pattern のルールが使うパターンは、`BUILTIN_PATTERNS` だけである（`services/alerting/alert_eval_event_pattern.py:83`）。
- 概要の件数とタブの印は、`state = 'firing'` かつ `AlertRule.is_enabled` の行を数える（`api/routes/dashboard.py:53`）。metric のアラートは、データが途切れると `stale` になる（`services/alerting/alert_eval_metric.py:72,115`）。
- 対象ごとに発火中のアラートを読む API は無い。
- `services/sql_like.py` が持つのは、LIKE の特殊文字を逃がす関数と、部分一致・完全一致だけである。前置きの関数は無い。

### 1.4 イベントと対象の絞り込み

- イベント（`EventRecord`、`db/models.py:295-327`）は `entity_moid`・`entity_name`・`entity_type` の列を持つ。索引は `ix_events_vcenter_id_entity_moid`（`db/models.py:301`）である。
- 子の表 `EventEntity`（`db/models.py:329-346`）は、イベントに含まれる対象を役割ごとに持つ。索引は `ix_event_entities_vcenter_id_entity_moid`（`db/models.py:333`）である。
- `GET /api/events`（`api/routes/events.py:108-160`）は、vCenter・期間・スコアの下限と、種別・重大度・メッセージ・運用メモの部分一致で絞る。moid では絞れない。期間の終わりは `occurred_at <= to` である（`events.py:127`）。
- タイムラインの対象の絞り込み（`incident_timeline_view.py:1383-1408` の `_event_filters`）は、今は次のとおりである。
  - 期間は `occurred_at >= from` かつ `occurred_at < to`（1390-1391 行）。
  - moid を指定すると、`EventRecord.entity_moid` の完全一致で絞る。名前も指定したときだけ、moid が空のイベントを名前の完全一致（大文字小文字を区別しない）で補う（1395-1404 行）。名前だけのときは部分一致である（1406 行）。
  - 一覧に出すのは `notable_score >= min_score` の行だけで（1449 行）、既定の `min_score` は 1 である（`routing/timelineHash.ts:43`）。
- **Issue #572 で変わった（マージ済み。41b10412 で確かめた）。** moid で絞るときの条件は `_entity_moid_match`（`incident_timeline_view.py:1422-1469`）である。
  - 主な対象（`events.entity_moid` の一致、名前を指定したときは moid の無い古い行の名前の一致）のイベント id と、子の表 `event_entities` で同じ vCenter と moid を持つイベント id を UNION ALL にし、`events.id IN (...)` 1 つにする。vCenter の指定が無いときは、子の表を使わない。
  - 子の表の枝は、所属の役割（`MEMBERSHIP_ENTITY_ROLES`。`computeResource` と `datacenter`。`db/models.py:406`）の行を除く。部分索引 `ix_event_entities_related_moid` と同じ条件（`RELATED_ENTITY_ROLE_PREDICATE`）で引く。**クラスタで絞っても、VM やホストのイベントの所属（`computeResource`）として出るだけの行は一致しない。** クラスタで一致するのは、クラスタが主な対象のイベント（HA・DRS・クラスタの構成変更など）と、所属以外の役割で出るイベントである。
  - 一覧の各行の印は `entity_match`（`primary` または `related`。型は `EntityMatch`、`incident_timeline_view.py:217`）で、「主な対象の条件が真なら primary、偽なら related」の一方向で決める（`_event_list_columns`、1497-1505 行）。画面の印は `panels/timeline/RelatedEntityMark.tsx` にある。
  - `_event_filters`（1472-1494 行）の期間は、今も `occurred_at >= from` かつ `occurred_at < to` である。

### 1.5 構成の差分

- `GET /api/inventory/config-diffs`（`api/routes/inventory.py:96-127`）は、`vcenter_id`・`entity_moid`・期間を受け取る。期間は両方そろえる必要がある。vCenter が無ければ 404 である。
- タイムラインの区画は `TimelineConfigDiffSection` で表示している（`TimelinePanel.tsx:1366-1372`）。

### 1.6 メトリクスと平常の帯

- 系列は `GET /api/metrics`（`api/routes/metrics.py:123-180`）で、`metric_key` と任意の `vcenter_id`・`entity_moid`・期間で引く。古い順に並べ、既定 2000 件・上限 10000 件で切る（153-157 行）。件数と一覧で 2 つの問い合わせを行う。存在しない vCenter を指定しても、空の 200 を返す（`services/metric_vcenter_filter.py:37-38`）。
- 指標の定義（種類ごと）:
  - ホスト: `host.cpu.usage_pct`・`host.mem.usage_pct`（`plugins/builtin.py:176-183`）、`host.net.*`・`host.disk.*` の 10 件（`builtin.py:184-198`）、`host.cpu.ready_pct`・`host.mem.state`・`host.disk.max_latency_ms`（`collectors/vm_perf.py:28-30,38-40`）。
  - VM: `vm.cpu.ready_pct`・`vm.cpu.costop_pct`・`vm.mem.balloon_bytes`・`vm.mem.swapped_bytes`・`vm.disk.latency_ms`（`vm_perf.py:31-35,41-45`）。
  - データストア: `datastore.space.used_pct`・`datastore.space.used_bytes`（`builtin.py:199-214`）。
  - クラスタとネットワーク: 組み込みの指標は無い（41b10412 の `builtin.py` と `vm_perf.py` の定義は、ホスト・VM・データストアだけである）。プラグインが種類 `ClusterComputeResource` などの指標を定義すれば、`metrics/catalog` に出る。
- 組み込みのコレクタは、既定で有効である（`plugins/registry.py:327-328`、一覧は `builtin.py:330-338`）。データストアの容量は、すべてのデータストアについて保存する（`builtin.py:290-308`）。
- **VM の値はまばらである。** VM の値を記録するのは、負荷が高いと判定したホスト（`vm_perf.py:117-128` の `_is_busy`）の上の VM のうち、値が 0 より大きい上位 `top_n`（既定 5、`vm_perf.py:112`）だけである（`vm_perf.py:287-301,354-371`）。平常時のほとんどの VM には、値が無い。
- **ホストのディスクの遅延 `host.disk.max_latency_ms`（改訂 3 で確かめた。41b10412）:** 組み込みのコレクタ `builtin.vcenter.host_top_vms`（`plugins/builtin.py:313-330`）が記録する。
  - **常時、すべてのホストで記録する。** ホストの行は、負荷が高いかの判定（`_is_busy`）より前に出している（`collectors/vm_perf.py:350-353`）。負荷の判定で絞るのは VM の行だけである（354-371 行）。記録しないのは、ホストが接続中でない、`_HOST_PROPERTIES` の値がそろわない（333 行）、vCenter にカウンタが無い（318-321 行）、`QueryPerf` が失敗した（242-244 行は警告を出して空にする）、窓の中に有効な値（0 以上）が無い（264-266 行）、のどれかのときである。
  - 値は、窓（`window_seconds`、既定 300 秒、`vm_perf.py:113`）の中の、`disk.maxTotalLatency`（集約）と、データストアごとの `datastore.totalReadLatency`・`totalWriteLatency` の**最大値**である（`vm_perf.py:64-70,272-274`）。平均ではない。
  - 収集の間隔は `PERF_SAMPLE_INTERVAL_SECONDS`（既定 300 秒、下限 60 秒。`settings.py:55`、`plugins/registry.py:380-385`）で、ホストの CPU・メモリの使用率と同じである。モックモードでも、すべてのホストに値を出す（`vm_perf.py:398-401`）。
  - 平常の帯の集計の対象である。既定の `BASELINE_METRIC_KEYS` は `host.*`（`settings.py:187-193`）で、前方一致の判定（`services/baseline/rollup.py:249-256`）に入る。
  - なお、同じコレクタの `host.cpu.ready_pct` は、電源の入った VM（テンプレートを除く）が 1 台以上あるホストだけで記録する（vCPU の合計で割るため。`vm_perf.py:269-271,346`）。VM の無いホストでは、値が無い。
- **VM の CPU 使用率とメモリ使用率は収集していない。** VM の性能カウンタ（`vm_perf.py:70-77`）は、ready・costop・vmmemctl・swapped・仮想ディスクの遅延だけである。
- 指標の一覧 `GET /api/metrics/catalog`（`metrics.py:31-38`）は、各指標の `entity_type` を返す。
- 平常の帯 `GET /api/metrics/baseline`（`metrics.py:101-120`）は、`vcenter_id`・`entity_moid`・`metric_key`・期間がすべて必須で、期間は 31 日まで（`services/baseline/band.py:20`）。
- 帯の集計の対象は `BASELINE_METRIC_KEYS` で決まり、既定は `host.*` である（`settings.py:162-168`。判定は `services/baseline/rollup.py:249-256`）。集計そのもの（`baseline_enabled`）は既定で有効である（`settings.py:144-147`）。
- **帯の応答は、集計の対象外と、データ不足を区別しない。** 系列が無いと `enabled=True, points=[]` を返す（`band.py:44-45`）。集計の対象外の指標も、記録を始めて数週に満たない指標も、同じ応答になる。`GET /api/config` が返すのは `baseline_enabled` だけで、`BASELINE_METRIC_KEYS` は返さない（`api/routes/config.py:37`）。
- 画面の帯の取得は `hooks/useMetricBaselineBand.ts:15` で、失敗は黙って帯なしにする。グラフの部品 `MetricsChart`（`panels/metrics/MetricsChart.tsx:68`）は、親から渡す props が多い（`MetricsChart.tsx:38-66`）。

### 1.7 インシデントの写し

- 一覧 `GET /api/incidents`（`api/routes/incidents.py:145-154`）は、`status`（既定は open と monitoring）・`q`・`limit`（1〜200、既定 50）・`offset` を受け取る。並びは `updated_at` の新しい順、同じなら `id` の順である（`services/incidents.py:117`）。対象では絞れない。
- インシデント（`db/models.py:906-928`）の `started_at` は NULL を許す。
- 紐付けたイベントの写し `IncidentEvent`（`db/models.py:980-1008`）は、`vcenter_id` と `entity_moid` を持つ。写すのは `EventRecord` の主な対象だけで、子の表の対象は写さない（`services/incidents.py:282-287`）。
- 紐付けた通知の写し `IncidentAlert`（`db/models.py:1010-1036`）は、`vcenter_id` と `entity_moid` を持つ（どちらも NULL を許す）。対象は `resolve_alert_history_targets` で解決したものである（`services/incidents.py:305-320`）。
- 2 つの写しの `vcenter_id` は、外部キーの無い `Uuid` である（`db/models.py:992,1029`）。vCenter を消しても、写しは残る。
- 紐付けたスナップショット `IncidentSnapshot`（`db/models.py:1037-1054`）は、スナップショットの id だけを持つ。中の対象は、`IncidentTimelineManualSnapshot.result_payload`（JSON）を読まないと分からない。
- 写しの表の索引は `incident_id` だけで、`(vcenter_id, entity_moid)` の索引は無い。

### 1.8 画面の切り替えと URL

- メインタブの id は `routing/appHashRouting.ts:4-15` の `MAIN_TAB_IDS` で、型は `components/main-tab-icons.tsx:8` の `MainTabId` である。`parseAppHash`（`appHashRouting.ts:50-72`）は、先頭の区分がタブの id でなければ概要にする。改訂前の時点（93d86f70）では、`#/entity/...` は概要になっていた（PR B で詳細画面のタブにした）。
- タブとハッシュの同期は `hooks/useAppTabHashSync.ts` が行う。タブを押すと `setTab` が `replaceAppHash` を呼び、履歴を置き換える（`useAppTabHashSync.ts:34-37`、`appHashRouting.ts:83-90`）。`replaceState` では `hashchange` が出ない。
- 一度開いたタブのパネルは、マウントしたまま `hidden` で隠す（`App.tsx:505-514`）。各パネルには `active={tab === t.id}` を渡す。
- **非表示のタブが URL を奪わない仕組み:** URL を書き戻すパネルは、`parseAppHash(location.hash).tab` が自分のタブのときだけ書く（`panels/incidents/IncidentsPanel.tsx:67,80,84`、`hooks/useTimelineViewController.ts:507,539-543`、`routing/timelineHash.ts:113`）。イベントとログの相関リンクは、パスがちょうど `#/events`・`#/logs` のときだけ読む（`routing/correlationRange.ts:3-5`）。
- 概要・イベント・グラフの自動更新は、隠れていても止まらない（`panels/summary/SummaryPanel.tsx:93` の `useIntervalWhenEnabled` は `active` を見ない）。`hooks/useIntervalWhenEnabled.ts` は `enabled` を受け取るだけで、ページの非表示は見ない。
- タブの部品 `MainTabNavigation`（`components/MainTabNavigation.tsx:24-180`）は `nav` の中のボタンで、選択中のタブに `aria-current="page"` を付ける。入りきらないタブは「…」のメニュー（`menuitemradio`）に入る。`activeTab` は必須の `MainTabId` である。
- チャットのタブは、権限が無いときに `visibleMainTabs` から外している（`App.tsx:322`）。タブの id を持ちながら、タブの並びに出さない前例である。
- ヘルプの文は `help/tabHelpContent.ts:14` の `MAIN_TAB_HELP`（`Record<MainTabId, …>`）で、`help/tabHelpContent.test.ts:35-36` が `MAIN_TAB_IDS` のすべてに文があることを確かめる。
- インシデントの詳細は `#/incidents/<id>` で開き、パネルが自分で URL を読み書きする（`routing/incidentHash.ts`、`IncidentsPanel.tsx:48-108`）。
- タイムラインの URL（`routing/timelineHash.ts`）:
  - rolling の期間は 1h・6h・24h だけで（12-16 行）、`buildTimelineHash` はプリセットに無い長さを黙って `1h` にする（176-177 行）。読むときは、知らない `range` を理由つきで既定に戻す（74 行）。
  - 起点が無く、vCenter と moid があると、入口は「対象を絞る」（`target`）になる（`useTimelineViewController.ts:146-149`。テストは `useTimelineViewController.test.tsx:863-878`）。
  - `entity_moid` には UUID の形の `vcenter_id` が要る（`timelineHash.ts:125-135`）。
- 文書のタイトル（`document.title`）をタブごとに変える処理は無い。
- **改訂 3 で確かめた（41b10412）:**
  - `MAIN_TAB_IDS` は `appHashRouting.ts:4-15`、`parseAppHash` は 50-72 行、`replaceAppHash` は 83-90 行で、形は変わっていない。`#/entity/...` は改訂 3 の時点（PR B の前）でも概要になっていた。
  - `App.tsx` は、`visibleMainTabs`（322 行）を、タブの並び（`MainTabNavigation` の `items`、449-456 行）とパネルの描画（505-515 行）の両方に使っている。`entity` は、並びに渡す配列からだけ外し、描画からは外さない。
  - URL のハッシュを書く処理は、次の 6 つである（`location.hash =`・`replaceState`・`pushState` を探した）。どれも自分のタブ（パス）のときだけ書くか、利用者の操作で積む。詳細画面の URL を奪うものは無い。
    - `App.tsx:182`（保存結果をタイムラインで開く操作。利用者の操作で積む）
    - `IncidentsPanel.tsx:80,99,107`（`tab === 'incidents'` のとき、または利用者の操作）
    - `useTimelineViewController.ts`（`isTimelineHash()`、566 行）と `timelineHash.ts:202-204`
    - イベントとログの `createQuietHashWriter`（`routing/quietHash.ts`。`useEventsPanelController.ts:120-122`、`LogsPanel.tsx:165-167` は、パスがちょうど `#/events`・`#/logs` のときだけ書く）、ログの `removeLinkedPattern`（`LogsPanel.tsx:69-82`。パスが `#/logs` のときだけ）
    - `replaceAppHash`（タブを押したとき）
  - グラフの `MetricsPanel` は `active` を受け取らない（`App.tsx:267`）が、ハッシュは書かない。

### 1.9 フロントの部品

- 一覧の状態は `hooks/useListLoad.ts` と `components/ListState.tsx` で作る（frontend.md の「一覧の状態」）。
- 自動更新の間隔は、利用者の設定（`preferences/autoRefreshPreferencesContext`）にある。アラームの部品は、この設定に従う（`useAlarmRequest.ts:12-15`）。ただし表示を残したまま取り直す作りではない（1.2）。Issue #547（UXT-06）も、タイムラインの自動更新を「設定の自動更新に従う」としている。
- 影響範囲の部品 `TimelineImpactSection`（`panels/timeline/TimelineImpactSection.tsx:96-156`）は、そのままでは詳細画面に合わない。
  - props の `period`（`from`・`to`・`defaultAt`・`anchor`）と `timelineFailed`・`onFilterEntity` がタイムラインの前提である（86-104 行）。
  - 時点の選択の「既定（起点・最初の兆候）」と、「タイムラインの読み込み後に影響範囲を取得します」という文言がある（124-152 行）。
  - 関係する対象は「〜で絞る」のボタンで、リンクではない（204-210 行）。新しいタブで開けない。
  - 区分の表示を持つ `ImpactResult` と、状態の文言を作る `statusMessage` は公開していない（59-83、158-251 行）。
- イベント一覧の行は `panels/events/EventsPanel.tsx:226-300` の中に直接書いてあり、部品として切り出していない。対象の列はまだ無い（212-220 行。Issue #543 で足す）。

### 1.10 権限と画面写真

- 権限は、ロール（`viewer`・`operator`・`admin`、`auth/roles.py:9-12`）だけで決まる。対象ごと・vCenter ごとの権限は無い。viewer は、今の読み取りの API で、すべての vCenter のイベント・アラーム・メトリクス・インシデントを読める。詳細画面の API も viewer にすれば、見られる範囲は広がらない。
- 経路の権限の表は `tests/test_route_policy.py:27` の `EXPECTED` で、`test_route_policy.py:202` がスナップショットとして比べる。
- PR の画面写真は、`scripts/pr_screenshots/run.py` が一時の SQLite でモックモードのサーバーを立てて撮る（`docs/development/development.md:447`）。シードの vCenter は `screenshot-e2e-vc`、ホストは `demo-esxi-01` など（`mocks/mock_inventory.py:21-22`）で、名前はデモと分かるものである（`development.md:455`）。`--publish` は、撮った PNG を `origin` の `screenshots/<名前>` ブランチに push する（`development.md:451`）。
- LLM に送る前の匿名化は、外部の LLM に送るペイロードだけが対象である（`development.md:374`）。詳細画面は LLM を呼ばない。Issue #555 の決定（Issue #558 の 2026-12-07T16:16 のコメント）は、生成した文をインシデントと一緒にサーバーに保存し、チャットのタブから参照できるようにする、匿名化で対応できない情報は原則として LLM に渡さない、である。詳細画面から LLM に説明を求める操作（UXP-06、Issue #557）は、その決定に従う（12 章）。

### 1.11 現在の状態（Issue #564・Issue #561・Issue #565。マージ済み）

改訂 3 で、マージ済みのコード（41b10412）で確かめ直した。

- 状態の今の値の表と変化の表は、Issue #564 の計画書の案 B のとおりに入った。キーの規則は `services/entity_state.py:138-217` の `ENTITY_STATE_RULES` にある。
- API（`api/routes/inventory.py`）:
  - `GET /api/inventory/entity-states?vcenter_id=…&entity_moid=…[&key=…]`（146-170 行）: 対象の今の値を、キー・要素ごとに返す。`key` を省くと要素の無いキーだけを返す。要素を持つキー（`host.sensor`・`host.hardware_status`）は、`key` で指定したときだけ返す。知らないキーは 422、vCenter が無ければ 404 である。
  - `GET /api/inventory/entity-state-changes?vcenter_id=…&entity_moid=…&from=…&to=…&cursor=…[&key=…]`（174-217 行）: 変化の行を新しい順に 200 件ずつ返す。行の `kind` は `change`・`reboot`・`removed`・`summary` である。
  - 対象の種類を問わない一覧として、`attention/vms`（220 行）・`attention/hosts`（248 行）・`attention/expirations`（276 行）がある。詳細画面は使わない（概要の「対処が必要なもの」が使う）。
- 応答（`api/schemas/inventory.py:180-234`）:
  - どちらも `status`（`disabled`・`not_recorded`・`ok`）と、収集の記録（`first_success_at`・`last_started_at`・`last_success_at`・`last_failure_at`・`last_error`・`last_warning`・`last_warning_at`）を返す。
  - `recorded_since` を返すのは `entity-state-changes` だけである。`entity-states` は返さない（Issue #564 の計画書の初めの形と違う）。
  - 今の値の各行は `key`・`key_label`・`element`・`value`・`truncated`・`verified_at`・`carried_over` を持つ。**キーの表示名（`key_label`）はサーバーが返す。** 持ち越した値は `carried_over` が真になる。
- キー（対象の種類ごと）:
  - VM: `vm.power`・`vm.tools`・`vm.heartbeat`・`vm.snapshots`
  - ホスト: `host.boot`・`host.maintenance`・`host.connection`、Issue #561 の `host.overall_status`・`host.sensors`・`host.sensor`（要素）・`host.hardware_status`（要素）、Issue #565 の `host.time`・`host.ntp`・`host.certificate`
  - データストア: `datastore.overall_status`
  - vCenter 単位の対象（moid と種類はどちらも `ServiceInstance`、`entity_state.py:128-131`）: `vcenter.license`（要素）・`vcenter.licenses`・`vcenter.certificate`
  - クラスタとネットワーク: キーは無い。
- **ライセンスは、割り当て先の対象ではなく `ServiceInstance` に載る。** ホストとクラスタに割り当てたライセンスも、`ServiceInstance` の `vcenter.license` の要素（要素の名前は割り当て先のホスト・クラスタの moid、または vCenter の `instanceUuid`）として持つ（`collectors/entity_state.py` の `normalize_license_assignments`）。したがって `entity-states?entity_moid=host-10` には、そのホストのライセンスは入らない。vCenter の TLS の証明書（`vcenter.certificate`）も `ServiceInstance` だけが持つ。

## 2. 画面の置き場所と切り替え

### 2.1 案の比較

| 案 | 内容 | 利点 | 欠点 |
|---|---|---|---|
| A | 新しいメインタブ「対象」を並びに足す | 入口が常に見える | 決定済みの 10 タブの並び（Issue #545）が変わる。1366px で全タブを「…」なしで押せる受け入れ条件を崩す。対象の一覧の無い画面がタブになる |
| B1 | 既存のタブの下の画面（`#/timeline/entity/...` や `#/events/entity/...`） | タブの並びは変わらない | `parseTimelineHash` はパスの続きを見ずに、クエリを自分の条件として読む（`timelineHash.ts:111-114`）。`#/timeline/entity/…?range=24h` をタイムラインが自分の URL と取り違え、書き戻す。イベントの下に置くと、タイムラインや横断検索から開いたときに「イベント」のタブが選ばれ、親のパネルの中に下位の画面を作る変更も要る |
| B2 | トップレベルの `#/entity/<vcenter_id>/<moid>`。解析の結果を「タブ」と「対象の画面」の 2 種類に分ける | URL が 1 つで、タブの並びは変わらない | `ParsedAppHash.tab`（必須の `MainTabId`）を使う 6 か所（1.8）と、`MainTabNavigation` の `activeTab` の型を変える。どれか 1 か所を直し忘れると、隠れたパネルが `#/entity` を自分の URL と取り違えるか、概要が裏で動く |
| B3 | B2 と同じ URL で、`entity` を **並びに出さないタブの id** にする（チャットを権限で隠すのと同じ形） | URL は B2 と同じ。1.8 の守り（`tab === 'incidents'` など）がそのまま働く。隠れたパネルは今までどおり `active=false` と `hidden` になる。タブの部品は、どのタブにも `aria-current` を付けない。インシデントの詳細と同じく、パネルが自分の URL を読み書きする | `MainTabId` に id が 1 つ増える。ヘルプの文とアイコンの対応も 1 つ要る。タブを押したときの履歴の扱い（2.3）は、B2 と同じく別に作る |
| C | タイムラインの区画を広げる | 既存の部品を使える | タイムラインは期間を基準にする画面で、過去のインシデントや今のアラームは期間の外になる。Issue #544・Issue #546 はタイムラインを短くする提案で、逆になる |

**B3 に決まった（9.1 の 1）。** 初版で推していた B2 と、URL・見え方は同じである。違いは実装の形で、B3 は既存の守りを変えずに使えるので、変更が小さく、直し忘れによる不具合が起きにくい。

画面が扱う対象の種類は、VM・ホスト・データストア・クラスタ・ネットワークの 5 つである（9.1 の 5。種類の名前は 1.1 の 7 つ）。種類ごとに出す区画は 4 章で決める。

### 2.2 B3 の実装の形

- `MainTabId` と `MAIN_TAB_IDS` に `entity` を足す。`parseAppHash` は `#/entity/...` を `{ tab: 'entity' }` にする（vCenter と moid は返さない）。`buildAppHash('entity')` は呼ばれない形にし、呼ばれたら `#/summary` を返す（URL は詳細画面のパネルが持つため）。
- `App.tsx` の `mainTabs` に詳細画面のパネル（遅延読み込み）を足す。タブの部品へ渡す `items` からだけ `entity` を外し、パネルの描画（`visibleMainTabs` の繰り返し）からは外さない（1.8）。並びは変わらない。
- `MainTabNavigation` は `activeTab = 'entity'` を受け取ると、どのボタンにも `aria-current` を付けず、「…」のメニューにも選択の印を付けない。今の作りのままでこうなる（`MainTabNavigation.tsx:112,122,173`）ことを、テストで固定する。
- 詳細画面のパネル（`panels/entity/EntityDetailPanel.tsx`）は、インシデントのパネルと同じく、URL を自分で読む。`hashchange` で `parseAppHash(...).tab === 'entity'` のときだけ読み直す。表示中だけ（`active` のときだけ）期間の変更を `replaceState` で書き戻す。
- 詳細画面を離れても、パネルはマウントしたまま隠れる（他のタブと同じ）。隠れている間は、自動更新と読み込みを止める（`active` を見る。8.2）。戻ったときは URL の対象を読み直し、前と同じ対象と期間なら、表示を残したまま背景で取り直す。
- `MAIN_TAB_HELP` に詳細画面の文を足す。アイコンは、タブに出さないので要らないが、型のために既定のものを割り当てる。

### 2.3 戻る操作・タブ・フォーカス

- **入口は履歴に積む。** 入口はすべて `<a href="#/entity/…">` にする。押すとハッシュの代入（`pushState` と同じ）になり、ブラウザの戻るで元の画面に戻る。新しいタブでも開ける。
- **詳細画面からタブを押したときも、履歴に積む。** 今の `selectMainTab` は `replaceAppHash` で置き換える（1.8）。置き換えると詳細画面の履歴が消え、戻るで詳細画面に帰れない。そこで、今のタブが `entity` のときだけ、`window.location.hash = buildAppHash(next)` で積む（9 章の 2）。
- **画面の中の「戻る」ボタン:** アプリの中で、詳細画面に入る直前の画面の URL を覚える（`App` の状態。詳細画面への `hashchange` の `oldURL` を使う）。覚えていれば、その URL へ移る。覚えていなければ（URL を直接開いた、新しいタブで開いた）、概要へ移る。`history.length` では判定しない（ほかのサイトの履歴も数えるため）。
- **フォーカス:** 入口から入ったとき、見出し（`h2`、`tabIndex={-1}`）にフォーカスを移す。同じ対象のまま期間を変えたときは移さない。戻るボタンで離れたときは、移った先の画面の見出しにフォーカスを移す（今のタブの切り替えと同じでよい）。
- **スクリーンリーダー:** 見出しは「対象の詳細: <名前>（<種類>）」とし、`main` の中の最初の見出しにする。区画はそれぞれ `section` と見出しを持つ。自動更新で変わった件数は、区画ごとの `aria-live="polite"` で 1 か所だけ知らせる（frontend.md の「固定の操作バーと移動先」の、読み上げの仕組みを 1 つにまとめる規則）。
- **文書のタイトル:** 今のアプリはタブごとにタイトルを変えないので、詳細画面も変えない（変えるなら全タブで変える。範囲外）。

## 3. URL の形

- 形は `#/entity/<vcenter_id>/<moid>?range=<1h|6h|24h>` である。moid は `encodeURIComponent` で囲む。`frontend/src/routing/entityHash.ts` に、`entityDetailHash({ vcenterId, moid, range? })` と、読む関数 `entityFromHash(hash)` を置く（`incidentHash.ts` と同じ形）。
- 期間は、タイムラインと同じプリセット（1h・6h・24h）にし、既定を 24h にする（9.1 の 4）。プリセットの定義は、`timelineHash.ts` の `TIMELINE_ROLLING_PRESETS` をそのまま使い、別に持たない。プリセットをそろえると、「タイムラインで見る」に同じ `range` をそのまま渡せる。固定の期間（from・to）は、初版では持たない。
- `range` を省いた URL は 24h で開き、URL には書き足さない。知らない `range`（`7d` など）は 24h で開き、画面に「期間の指定（7d）は使えないため、直近 24 時間で表示しています」と書く（タイムラインの「理由つきで既定に戻す」と同じ考え方。`timelineHash.ts:74`）。
- タイムラインからの入口（7 章）は、タイムラインの期間がプリセット（rolling）なら同じ `range` を渡し、固定の期間なら `range` を付けない（詳細画面の既定の 24h で開く）。
- vCenter の ID を含める理由: moid は vCenter をまたぐと重なる（`InventoryObject` の一意の制約）。アラートの鍵も、vCenter を含む形を使う（1.3）。
- 末尾の `/`（`#/entity/<vc>/host-10/`。手で書いた URL）は moid に入れない。途中のエンコードしていない `/` は moid の一部のままにする（作る側は moid の `/` を `%2F` にするので、作った URL の往復は変わらない）。`entityHash.test.ts` で固定している。
- 名前は URL に入れない。名前は同期で変わる（1.1）。名前は応答から表示する。古い名前のときに共有した URL も、moid で同じ対象を開く。
- 種類は moid の接頭辞に頼らず、`InventoryObject.entity_type` から決める。無いときは子の表の最新の種別で補う（1.1 の方法）。
- **URL が読めないとき:** vCenter の ID が UUID の形でない、moid が空、moid が 256 文字を超える、のいずれかなら、概要に戻さず、詳細画面に「この URL では対象を開けません」と理由を出す。共有した URL が黙って別の画面になると、Issue #553 の受け入れ条件 2（URL で同じ対象を開ける）を満たしているかが利用者に分からないためである。存在しない vCenter のときは 5.4 のとおりにする。

## 4. 画面の構成

上から次の順に並べる。見出しの下の区画は、それぞれ別に読み込み、別に失敗する。

| 区画 | 内容 | 使う API・部品 | 出す種類 | PR |
|---|---|---|---|---|
| 見出し | 名前、種類、vCenter 名、moid、記録の状態（`ImpactStatus`）、最後の同期、消えた時刻、「タイムラインで見る」「戻る」 | `GET /api/entities/summary`（新規） | すべて | B |
| 現在のアラームと発火中のアラート | 現在の赤・黄のアラーム、発火中のアラート（ルール名、重大度、発火の時刻） | 既存の `CurrentAlarms`、`GET /api/entities/alerts`（新規） | すべて | C |
| 直近のイベントと構成の差分 | 期間内のイベント（時刻、種別、重大度、メッセージ、主・関連の印）、構成の差分 | `GET /api/events` に対象の絞り込みを足す、既存の `TimelineConfigDiffSection` | すべて（構成の差分は VM・ホスト・クラスタだけ。6.3） | D |
| 主なメトリクス | 種類に合う指標の小さなグラフ（ホストは 4 つ、VM は 3 つ、データストアは 1 つ）と平常の帯 | `GET /api/metrics`、`GET /api/metrics/baseline`（「集計の対象か」を足す）、`GET /api/metrics/catalog` | VM・ホスト・データストア | E |
| 関係する対象 | ホストならクラスタ・VM・データストア・ネットワーク、VM ならホスト・クラスタ・データストア・ネットワーク、データストアならホストと VM、クラスタならホストと VM、ネットワークならホストと VM（1 区分 200 件まで）。各項目は、その対象の詳細画面へのリンク | `GET /api/inventory/impact`（`at` は今）、切り出した表示の部品 | すべて | F |
| 紐付いている過去のインシデント | この対象を写したイベント・通知を持つインシデント（件名、状態、開始、最終の更新、一致の数） | `GET /api/entities/incidents`（新規） | すべて | F |
| 現在の状態 | VM なら電源・Tools・ハートビート・スナップショット、ホストなら起動時刻・メンテナンスモード・接続・全体の状態・センサーの取得結果・時刻の差・NTP・証明書、データストアなら全体の状態。期間内の変化（再起動を含む）。ホストのセンサーとハードウェアの状態（要素を持つキー）は `key` を付けた別の問い合わせで読む | Issue #564 の `entity-states`・`entity-state-changes` | VM・ホスト・データストア | G |

### 4.0 クラスタとネットワークで出す区画（決定 5）

- **出す区画:** 見出し、アラームとアラート、イベント、関係する対象、過去のインシデント。クラスタは構成の差分も出す。
  - アラーム: vCenter のアラームは、クラスタやネットワークにも付く。`alarms/active` は moid の一致で絞るので、そのまま使える（1.2）。
  - アラート: event_pattern のアラートは、クラスタを対象にするパターンがある（`services/event_patterns/definitions.py:42` の `_CLUSTER`）。metric のアラートは、クラスタとネットワークの指標が無いので出ない（区画は空になる）。
  - イベント: 子の表の関連する対象として出る（1.4）。クラスタは、所属（`computeResource`）として出るだけの VM・ホストのイベントを含めない。
  - 構成の差分: 構成の記録（`collectors/inventory_config.py:96-105` の `overview_paths`）は、ホスト・VM と、クラスタの HA と DRS の設定を持つ。ネットワークは持たない（データストアも持たない。6.3）。
- **出さない区画: 主なメトリクスと現在の状態。** 区画ごと出さず、要求も送らない。代わりに、見出しの下に 1 行「クラスタとネットワークには、メトリクスと現在の状態の記録がありません（収集していない種類のため）」と書く。
  - 理由: この 2 つは、クラスタとネットワークでは指標もキーも定義が無く（1.6、1.11）、どの期間を選んでも値が無い。区画を出して「ありません」と書くと、VM のメトリクスの「この期間は記録がありません」（記録の条件による一時的な空。6.4）と見分けにくく、利用者が収集の不具合と読み違える。種類として無いことは、区画の空ではなく、見出しの 1 行で 1 度だけ伝える。
  - プラグインがクラスタの指標を定義した場合（1.6）は、PR E の指標の選び方（`metrics/catalog` の `entity_type`）で拾えるが、初版の既定の指標には入れない。
- **入口を出す条件:** 7 章のとおりで、入口によって違う。タイムラインの入口（PR B）は種類を確かめない（影響範囲の応答を読むまで種類を知らないため。範囲外の種類は詳細画面が 5.4 の文で伝える）。イベント一覧と概要の入口（PR H）は、種類の名前が 1.1 の 7 つのどれかで、vCenter と moid がそろうときだけリンクにする。

### 4.1 区画の仕組み

- 区画は「見出し」「出す種類」「表示の部品」の組として、1 つの一覧（`panels/entity/entitySections.tsx`）で定義する。区画の追加は、一覧に 1 行を足すことで済ませる。読み込みは各区画の部品が持つ（区画ごとに失敗を分けるため）。
- 「出す種類」は、関数 `appliesTo({ kind, inInventory })` で書く（PR B のレビューを受けて直した。2026-12-09）。
  - `kind` は種類の区分（`vm`・`host`・`datastore`・`cluster`・`network`。1.1 の 7 つの名前から決める）。構成の記録に無い対象（`unknown_target`・`not_recorded`）では、イベントから補った種類（5.3）を渡す。補えなければ null。
  - `inInventory` は、構成の記録にある対象か（summary の状態が `ok`・`stale`・`absent_at_time` のとき真）。`unknown_target`・`not_recorded` では偽。
  - moid だけで引ける履歴の区画（アラーム・アラート、イベント、過去のインシデント）は `historySection` で、いつも出す。
  - 構成の記録で決まる区画（メトリクス、関係、現在の状態）は `inventorySection(...kinds)` で、`inInventory` が真で、種類が挙げたもののときだけ出す。`not_recorded`・`unknown_target` では、見出しには補った種類（例「ホスト」）を出すが、これらの区画は出さない。メトリクスと現在の状態は、PR B のレビューでの決定である。関係を同じ扱いにするのは提案で（影響範囲の API が構成の記録に無い対象で空を返すため。1.1）、PR F の着手のときに確かめる。
  - 構成の差分（PR D）は、構成の記録（`InventoryObject`）とは別の収集なので、種類だけで決める（`inInventory` を見ない）。これも提案で、PR D の着手のときに確かめる。
- 区画の部品には、vCenter の ID、moid、種類の区分、期間（`from`・`to` と `range`）、`active`、summary の応答を渡す。
  - 期間の `from`・`to` は、パネル（`EntityDetailPanel`）が `useEntityPeriod` で 1 回だけ決め、すべての区画に同じ値を渡す（PR C のレビューで実装）。区画は自分で時刻を読まない（読むと区画どうしで数 ms ずれる）。決め直すのは、対象か `range` が変わったとき、詳細画面が再び見えるようになったとき（詳細画面のタブに戻った、ブラウザのタブが表示に戻った）、自動更新の間隔ごと（見えている間だけ）である。決め直した回数（`refreshRevision`）も渡し、期間を持たない部分（現在のアラーム、発火中のアラート）はこれが変わったら取り直す。期間が進むだけなら区画は作り直さず、取り直しの間は前の結果を残す。
  - 見出しに、区画が読む絶対の期間を「対象の期間: 12/09 00:00 〜 06:00」の形で出す（表示のタイムゾーン。タイムラインと同じ `formatTimelineEndpoints`）。
- 見出しが「ほかの区画を読まない」と決めた場合（5.4 の 404 と `unsupported_type`）は、一覧を描かない。
- 区画が失敗しても、ほかの区画は表示を続ける（アラームの収集が無効でも、イベントは出す）。
- 区画の状態は、読み込み中・成功・失敗・空の 4 つである。読み込み中は「読み込み中」、失敗は区画の中に理由と「再試行」、空は読み込んだ後だけ「ありません」と出す（`useListLoad` の規則）。値が無い項目に 0 を出さない。
- 見出しの件数（発火中のアラート、現在のアラーム、紐付くインシデント）は、見出しの API では返さない。各区画の応答から作る。こうすると、自動更新で区画だけが新しくなって見出しの件数と食い違う、ということが起きない（4.2）。区画の取り直しが失敗して前の結果を出している間は、件数に「（更新失敗・前回値）」を添える（PR C のレビューで実装）。

### 4.2 要求の数と自動更新

画面を開いたときの HTTP の要求は、ホストで次の 22 本である（Issue #561 のセンサーの 2 本と、決定 13 のディスクの遅延の 2 本と、9 章の 22 の割り当てたライセンスの 1 本を含む。ライセンスの 1 本は PR G で足した。読まない設定〔`ENTITY_STATE_READS` の `assignedLicense`〕なら 21 本）。

| 区画 | 要求 |
|---|---|
| 見出し | summary 1 本 |
| アラーム・アラート | `alarms/active` 1 本、`entities/alerts` 1 本、`alarms/history` 1 本（期間のアラームの区間。PR C で足した） |
| イベント・構成の差分 | `events` 1 本、`config-diffs` 1 本（VM・ホスト・クラスタだけ） |
| メトリクス | `catalog` 1 本、`metrics` 4 本（ホスト。それぞれ件数と一覧の 2 つの問い合わせ）、`baseline` 4 本（ホスト） |
| 関係・インシデント | `impact` 1 本、`entities/incidents` 1 本 |
| 現在の状態 | `entity-states` 1 本、`entity-state-changes` 1 本。ホストは、センサーとハードウェアの状態の `entity-states`（`key=host.sensor`・`key=host.hardware_status`）が 2 本と、割り当てたライセンスの `entity-states`（`entity_moid=ServiceInstance&key=vcenter.license&element=<ホストの moid>`）が 1 本増える |

| 種類 | 本数 | 内訳 |
|---|---|---|
| ホスト | 22 | 見出し 1、アラーム 3、イベント 2、メトリクス 9（catalog 1・metrics 4・baseline 4）、関係とインシデント 2、状態 5 |
| VM | 14 | 見出し 1、アラーム 3、イベント 2、メトリクス 4（catalog 1・metrics 3。帯は集計の対象外なので送らない、6.4）、関係とインシデント 2、状態 2 |
| データストア | 11 | 見出し 1、アラーム 3、イベント 1（構成の差分は記録が無いので送らない、6.3）、メトリクス 2（catalog 1・metrics 1。帯は送らない）、関係とインシデント 2、状態 2 |
| クラスタ | 8 | 見出し 1、アラーム 3、イベント 2、関係とインシデント 2 |
| ネットワーク | 7 | 見出し 1、アラーム 3、イベント 1、関係とインシデント 2 |

- クラスタとネットワークは、メトリクスと現在の状態の区画を出さない（4.0）ので、要求も送らない。
- vCenter 名は summary に含めるので、`/api/vcenters` は読まない。影響範囲の判定は、見出し（summary）と関係する対象（impact）で 2 回行う。summary は関係の区分を読まない（5.3）ので、重いのは impact の 1 回だけである。
- 読む順: summary を先に読み、vCenter が存在すると分かってから、ほかの区画を一斉に読む（5.4）。
- **自動更新:** 対象はアラーム・アラートの区画だけにする（1 回に 3 本。PR C で期間のアラームの区間を足したため、当初の 2 本から増えた）。間隔は、利用者の自動更新の設定に従う（1.9。既定 5 分）。ほかの区画は、開いたとき、期間を変えたとき、「再試行」、隠れたタブから戻ったときに読む。
  - 間隔はパネルが数え、期間を進める（4.0 の `useEntityPeriod`）。アラームの 3 つの部品は自分の時計を持たない（`useAlarmRequest` の `autoRefresh: false`、発火中のアラートは `refreshRevision` で取り直す）。区画ごとにばらばらに進めると、区画の窓がずれるためである。自動更新の無い区画も、パネルが期間を進めたら読み直す（後続の PR で区画を足すとき）。
- 平常時の負荷は、開いたときの 7〜21 本と、5 分ごとの 3 本である。重い要求はメトリクス（期間 24h、60 秒の間隔で 1 系列 1440 点まで）で、24h までにする理由は 6.4 に書く。

## 5. API の設計

### 5.1 1 つにまとめるか、区画ごとに分けるか

推す案は、区画ごとに分けることである。

- 区画ごとに失敗を分けられる。アラームは「無効」、メトリクスは「記録が無い」など、区画で状態が違う。
- 既存の API（`alarms/active`、`metrics`、`metrics/baseline`、`inventory/impact`、`inventory/config-diffs`）と既存の部品（`CurrentAlarms`、`TimelineConfigDiffSection`）を使える。`CurrentAlarms` は、取得のフックの改修が要る（6.1.1）。
- 応答の時間が区画で違うので、軽いものから表示できる。

欠点は要求の数で、4.2 のとおりである。まとめる案（1 本で全部返す）は、1 区画の失敗が全体の失敗になり、既存の API の規則（404・422・409）を作り直すことになるので推さない。

### 5.2 追加・変更する API

| 経路 | 役割 | 権限 | PR |
|---|---|---|---|
| `GET /api/entities/summary?vcenter_id=&entity_moid=` | 見出し（5.3） | viewer | B |
| `GET /api/entities/alerts?vcenter_id=&entity_moid=` | 発火中のアラート（6.1） | viewer | C |
| `GET /api/events?…&entity_moid=`（既存に足す） | 直近のイベント（6.2）。`vcenter_id` が必要 | viewer（既存） | D |
| `GET /api/metrics/baseline`（応答に足す） | `aggregated`（集計の対象か）を足す（6.4） | viewer（既存） | E |
| `GET /api/entities/incidents?vcenter_id=&entity_moid=&limit=&offset=` | 紐付いている過去のインシデント（6.6） | viewer | F |

- 対象はパスではなくクエリで渡す。引数の名前は既存の API に合わせて `entity_moid` にし、長さは 1〜256 文字（`api/routes/inventory.py:44`）にする。moid に `/` が入らないことは確かめていない。
- 新しい経路は、それを使う PR で `tests/test_route_policy.py` の表に足す。
- 既存の API は、そのまま使う: `GET /api/alarms/active`、`GET /api/inventory/impact`、`GET /api/inventory/config-diffs`、`GET /api/metrics`、`GET /api/metrics/catalog`、Issue #564 の 2 つの経路。

### 5.3 summary の応答

- `target`: `moid`、`entity_type`、`name`、`removed_at`（無ければ null）
- `vcenter`: `id`、`name`
- `status`: `ImpactStatus` の 6 種類のどれか（`at` は今）
- `last_success_at`、`recorded_since`（インベントリの同期）
- `last_seen_name`: `InventoryObject` が無いとき（保持期間で消えた後、またはまだ収集していないとき）、最新のイベントでのこの対象の名前。無ければ null。`InventoryObject` があるときは null にする
- `target.name` は `InventoryObject.name`、無ければ moid である（影響範囲の応答と同じ）。画面は、`InventoryObject` が無いときは `last_seen_name`、それも無ければ moid を名前として出す

`last_seen_name` は、子の表 `EventEntity`（同じ vCenter と moid、名前のある行のうち、イベントの時刻の新しいもの）から取る。改訂 2 までは「`EventRecord`、無ければ写し」としていたが、次の理由で変えた（改訂 3）。
- クラスタとネットワーク（決定 5）は、ふつうイベントの主な対象ではなく、子の表の関連する対象（役割 `computeResource`・`net` など）として出る。`EventRecord` の主な対象だけでは名前が見つからない。
- 子の表には主な対象の行も入る（`is_primary`）ので、子の表を引けば主な対象の名前も拾える。種類の補い（`_latest_event_type`）と同じ表・同じ索引（`ix_event_entities_vcenter_id_entity_moid`）で引ける。
- 子の表の行が無い古いイベント（古いプラグイン）に備えて、子の表に無ければ `EventRecord` の主な対象の名前で補う（索引 `ix_events_vcenter_id_entity_moid`）。
- **種類と名前は 1 回の問い合わせで取る（PR B のレビューで直した。2026-12-09）。** 子の表と主な対象の列を UNION ALL にし、種類のある行のうち新しい 1 行の種類と名前を取る（`inventory_impact.py` の `_latest_event_identity`）。`resolve_inventory_target` が名前も返し、summary はそれを `last_seen_name` にする。子の表は所属の役割（`MEMBERSHIP_ENTITY_ROLES` = `computeResource`・`datacenter`）を除き、部分索引 `ix_event_entities_related_moid` と同じ条件で引く。所属の行はホストと VM のほぼ全イベントに付くので、クラスタの moid で含めると保持期間の全イベントを読んで並べることになるためである。クラスタ自身のイベント（主な対象の役割が `computeResource`）は、主な対象の列で引ける。そのため、所属としてだけ出るクラスタ（自身のイベントが無い）は、種類も名前も補えない（null）。影響範囲の種類の補いも同じ関数を使うので、主な対象の列だけにある古いイベントでも種類を補うようになった。
- インシデントの写し（`IncidentEvent`）は引かない。`(vcenter_id, entity_moid)` の索引が無く（1.7。PR F で足す）、保持期間を過ぎたイベントの名前は、写しにしか残らない場合に限られるためである。必要なら PR F で、索引を足した後に補いに加える。

対象の解決は、`services/inventory_impact.py` の判定（vCenter の確認、`recorded_since`、対象の行、種類の補い、`_as_of_status`）を関数 `resolve_inventory_target` に切り出し、影響範囲と summary の両方から使う。関係の区分（`_read_group`）は読まない。件数は返さない（4.1）。

### 5.4 存在しない vCenter と対象

| 場合 | summary の応答 | 画面 |
|---|---|---|
| vCenter が登録されていない（消した後を含む） | 404 | 「この vCenter は登録されていません」と出し、ほかの区画は読まない。今の API は、404 を返すもの（`impact`・`config-diffs`・`alarms`）と空の 200 を返すもの（`events`・`metrics`、1.6）に分かれるので、summary で先に止めて食い違いを防ぐ |
| vCenter はあるが、対象の記録が無い（`unknown_target`） | 200 | 「この対象は、構成の記録に見つかりません」と見出しに書き、履歴の区画（イベント、インシデント）は読む |
| 種類が範囲外（`unsupported_type`） | 200 | 「この種類の対象（<種類の名前>）の詳細は出せません」と書き、ほかの区画は読まない。範囲は 1.1 の 7 つの種類で、`unsupported_type` になるのはフォルダ・データセンター・リソースプールなどである（9.1 の 5） |
| インベントリの記録が無い（`not_recorded`） | 200 | 「まだ構成を収集していません」と書く（記録の始まりがあれば添える。`TimelineImpactSection.tsx:68-70` の `not_recorded` の文言に倣う）。ほかの区画は読む |
| URL が読めない | 送らない | 3 章のとおり |

- vCenter を消した後に残るインシデントの写し（1.7）は、初版では詳細画面に出さない案である（9 章の 11）。インシデントのタブからは今までどおり見られる。
- 情報の漏れ: どの区画も viewer の既存の範囲（1.10）を超えない。`event_score` のアラートは vCenter を持たないので、対象の区画には出さない。vCenter の無い旧形式の metric の鍵も出さない（取り違えを避ける。`incident_timeline_view.py:1580-1581` の注記と同じ考え方）。

### 5.5 POST の問い合わせ

詳細画面の API はすべて GET で、`apiGet` で読む。既存の POST の問い合わせ（`POST /api/incident-timeline/view` など）は使わない。使う区画を足すときは `apiQuery` で送る（frontend.md の「通信断の文言」）。読み取りだけなので、通信断の文言は「時間をおいて再度」で構わない。

## 6. 区画ごとの規則

### 6.1 現在のアラームと発火中のアラート（PR C）

- 現在のアラームは、既存の `CurrentAlarms`（1.2）を使う。ただし今のままでは 8.2 の自動更新（表示を残す、失敗で前の表示を残す、ページが隠れたら止める）を満たさないので、PR C で `useAlarmRequest` を改修する（6.1.1）。
- 発火中のアラートは、新しい `GET /api/entities/alerts` で読む。鍵は、前置きの検索ではなく完全一致の `IN` で引く。
  - タイムラインの 1609-1622 行の鍵の組み立てを、共通の関数 `entity_alert_keys(vcenter_id, moid)`（metric の鍵 1 つと、`BUILTIN_PATTERNS` から作った event_pattern の鍵）に切り出す。ルールの種類との組（metric の鍵は `metric_threshold`、event_pattern の鍵は `event_pattern`）も一緒に返し、条件に入れる。
  - タイムラインもこの関数を使う。切り出す前に、タイムラインの今の挙動を固定するテストを書く（frontend.md の「部品の切り出し」と同じ考え方）。
  - main の取り込み（2026-12-10）: Issue #573 の PR #639 が、タイムラインの対象の絞り込みに「その moid をクラスタとするまとまりの鍵」（`{vc}:@cluster/{moid}:{pattern}`）を足し、`@` で始まる moid では障害パターンの鍵を作らないようにした。競合を解くときに、この規則を `entity_alert_keys` に移した（タイムラインと詳細画面の両方に効く。クラスタの詳細画面には、まとまりで通知するルールの発火中のアラートも出る）。
  - 完全一致にすると、moid がコロンを含む場合（1.3）に、`x` の前置き `{vc}:x:` が別の対象 `x:y` の鍵に一致する誤りが起きない。ルールの種類を条件に入れるので、metric の鍵と event_pattern の鍵も取り違えない。`context_key` の索引も使える。
- 条件は `AlertState.state = 'firing'` かつ `AlertRule.is_enabled` とする。概要の件数とタブの印（`dashboard.py:53`）と同じ数え方である。`stale` は出さない（9.1 の 8）。
- クラスタとネットワーク: 鍵の作り方は同じである。metric の鍵は、指標が無いので一致しない。event_pattern の鍵は、クラスタを対象にするパターン（4.0）で一致しうる。
- 応答は、ルール名・ルールの種類・重大度・発火の時刻・通知履歴へのリンクに要る id を返す。並びは発火の新しい順、同じなら `AlertState.id` の順にする。
- 自動更新（4.2）は、`CurrentAlarms` の `refreshRevision` と同じ回数で取り直す。`alarms/active` のページの途中の 409 は、`CurrentAlarms` の今の扱いのままにする。

#### 6.1.1 `useAlarmRequest` の改修（PR C）

- **同じ `path` の取り直し（タイマー、`refresh`、`refreshRevision`）では、前の結果を残す。** 取り直しの間は `data` を残し、`loading` は最初の読み込みのときだけ真にする。取り直し中であることは、別の値 `refreshing` で返す。
- **取り直しの失敗では、前の結果を残す。** `data` は残し、`error` を真にする。部品は、前の結果の上に「更新に失敗しました（<最後に成功した時刻> の結果を表示しています）」と出し、「再試行」を置く。前の結果が無いとき（最初の読み込みの失敗）は、今と同じく「取得失敗」にする。
- **`path` が変わったとき（対象、vCenter、期間の変更）は、今と同じく前の結果を出さない。** 今のフックの「範囲の印を付けた状態」（`useAlarmRequest.ts:6,38`）はそのまま使う。前の範囲の結果が新しい範囲に一瞬出ないことは、既存のテスト（`AlarmPanels.test.tsx:101`）が固定している。
- **ページが隠れている間はタイマーを止める。** `document.visibilityState` が `hidden` の間はタイマーの `enabled` を偽にする。ページが見えるようになったら、最後の取得から間隔を過ぎていれば 1 回だけ取り直す。
- **続きのページ:** 前の結果を残す取り直しでも、`CurrentAlarms` は 1 ページ目の新しい結果に置き換え、足した続きのページは捨てる（今と同じ）。取り直しの後もスナップショットが同じかは、今の API では分からないためである。続きを読み込んでいる利用者には、1 ページ目に戻ったことが分かるよう、件数の表示を 1 ページ目の分に戻す。
- **既存の画面の扱い（9 章の 21）:** 推す案は、5 か所すべての動きを変えることである。理由は次のとおりである。
  - 今の動き（自動更新のたびに消える、失敗で消える）は、frontend.md の「一覧の状態」の規則（自動更新は表示を残し、失敗で前の表示を残す）に反している。直す理由は、詳細画面に限らない。
  - オプションで切り替えると、同じ部品が画面によって違う動きになり、テストの組み合わせも 2 倍になる。
  - 変える場合は、frontend.md の「部品の切り出し」の手順に沿う。最初のコミットで、5 か所の今の挙動のうち残すもの（範囲を変えたときに前の結果を出さない、最初の読み込みの失敗の表示、409 で 1 ページ目からやり直す、設定で自動更新を止めると止まる）を固定するテストを書き、変えずに通す。次のコミットでフックを改修し、意図して変える挙動（取り直しで消えない、失敗で消えない、ページが隠れたら止まる）のテストを足す。
  - 変えない案（オプション）を選んだ場合は、`useAlarmRequest(path, parse, refreshRevision, { keepPreviousOnRefresh: true, pauseWhenHidden: true })` の形にし、`CurrentAlarms` に同じ名前の props を足して、詳細画面だけが真を渡す。既定は偽で、5 か所の動きは変わらない。

### 6.2 直近のイベント（PR D）

- **規則は、Issue #572 の後のタイムラインと同じ関数で作る。** Issue #572 で `_event_filters` に入る「主な対象、または子の表の対象」の条件を、`services/` の共通の関数に切り出し、タイムラインと `GET /api/events` の両方が使う。PR D は Issue #572 のマージの後に作る。
- 一致の印: 応答の各行に `entity_match`（`primary` または `related`）を返す。画面は、関連する対象として一致した行に「関連」の印を付ける（Issue #572 のタイムラインの印と同じ語にする）。関連する対象を含めるかは 9 章の 6 で決める。含めない場合は、共通の関数に「主な対象だけ」の指定を足す。
- **境界:** `entity_moid` を指定したときは、期間を `[from, to)`（タイムラインと同じ）にする。指定しないときの既存の `<= to` は変えない（既存の一覧の挙動を変えないため）。
- **スコアの下限:** 詳細画面の一覧は、タイムラインの既定と同じ `min_score = 1` で読む案である（9 章の 7）。「タイムラインで見る」にも同じ値を渡す。
- **名前の補い:** 詳細画面は moid だけで絞り、名前での補いは行わない案である（9 章の 20）。「タイムラインで見る」も `entity`（名前）を渡さず、`vcenter_id` と `entity_moid` だけを渡す。こうすると、同じ対象・期間・下限で、詳細画面と、そこから開いたタイムライン（Issue #553 の受け入れ条件 3「その対象で絞ったタイムラインを開ける」）は、同じイベントを出す。名前の無いタイムラインの対象の欄の表示は、PR D で確かめる（14 章）。
- インシデントの写しは主な対象しか持たない（1.7）。インシデントの区画だけは、関連する対象として出たイベントでは一致しない。画面にその旨を書く（6.6）。
- **クラスタとネットワーク:** 共通の関数は、子の表の所属の役割（`computeResource`・`datacenter`）を除く（1.4）。クラスタの一覧には、クラスタが主な対象のイベントと、所属以外の役割で出るイベントが出る。クラスタの中の VM・ホストのイベントをすべて出すのではない。区画の説明に「クラスタに属する VM・ホストのイベントは、それぞれの詳細画面で見られます」と書く。ネットワークは、ポートグループの変更などで主な対象として、VM の接続の変更などで関連する対象（役割 `net`）として出る。
- ネットワークとクラスタのイベントは、インシデントの写しには主な対象のときだけ写る（1.7）。関連する対象として出ることが多いので、過去のインシデントの区画（6.6）は空になりやすい。6.6 の注記で伝える。
- Issue #543 は、同じ `list_events` に対象名の部分一致を足す（ロードマップの PR 3）。`entity_moid` の完全一致とは別の引数にし、両方を指定したら両方で絞る。
- 一覧は `useListLoad` と `ListState` で作り、`key` は対象・期間・ページで作る。行の表示は、イベント一覧の行を部品として切り出して使う。切り出しは frontend.md の「部品の切り出し」に従い、先にイベント一覧の挙動を固定するテストを書く。

### 6.3 構成の差分（PR D）

- 既存の `TimelineConfigDiffSection` を使う。期間は区画の期間（from・to の両方）を渡す（1.5）。
- **出す種類（改訂 3）:** 構成の記録（`collectors/inventory_config.py:96-105` の `overview_paths`）は、ホスト・VM・クラスタ（HA・DRS の設定）だけを持つ。データストアとネットワークでは要求を送らず、区画の中に「この種類（データストア・ネットワーク）の構成の差分は記録していません」と書く。改訂 2 まではデータストアでも読む前提だったが、記録が無いので常に空になる。
- 部品の文言にタイムラインの前提があれば、切り出しの手順（6.2 と同じ）で直す。

### 6.4 主なメトリクス（PR E）

- 小さなグラフの部品を新しく作る（`MetricsChart` は親の props が多いため使わない、1.6）。帯は `useMetricBaselineBand` を使う。
- 指標は `metrics/catalog` の `entity_type` で選ぶ。既定は次のとおりである（9.1 の 13）。
  - ホスト: `host.cpu.usage_pct`・`host.mem.usage_pct`・`host.cpu.ready_pct`・`host.disk.max_latency_ms`（4 つ。どれも帯あり）。
  - VM: `vm.cpu.ready_pct`・`vm.mem.balloon_bytes`・`vm.disk.latency_ms`（帯なし）。
  - データストア: `datastore.space.used_pct`（帯なし）。
  - クラスタとネットワーク: 区画を出さない（4.0）。
- **ホストのディスクの遅延（決定 13。1.6 で確かめた）:**
  - `host.disk.max_latency_ms` は、接続中のすべてのホストについて、収集のたびに記録する（負荷の高いホストに限らない）。VM の指標と違い、平常時も値がある。
  - 値は、収集の窓（既定 300 秒）の中の、ホストのディスクの最大遅延と、データストアごとの読み書きの遅延の**最大値**である。グラフの名前は「ディスクの最大遅延（ms）」とし、説明に「収集の窓の中の最大値です。平均ではありません」と書く。
  - 平常の帯の集計の対象である（既定の `BASELINE_METRIC_KEYS` = `host.*`）。帯は、同じ最大値の時間帯ごとの分布になる。
  - 値が無い期間（vCenter にカウンタが無い、取得の失敗）は、ほかの指標と同じく「この期間は記録がありません」と出す。
- `host.cpu.ready_pct` は、電源の入った VM の無いホストでは記録しない（1.6）。値が無い期間は「この期間は記録がありません（電源の入った VM が無いホストでは記録しません）」と出す。
- **VM の区画の説明:** VM の値は、負荷の高いホストの上位 VM のときだけ記録する（1.6）。値が無い期間は「この期間は記録がありません（負荷の高いホストの上位の VM だけを記録します）」と出す。値が無いことを 0 と描かない。VM の CPU・メモリの使用率は、収集が無いので出さない。収集を足すなら別の Issue にする（12 章）。
- **帯の判定:** `GET /api/metrics/baseline` の応答に `aggregated`（その指標が `BASELINE_METRIC_KEYS` の対象か）を足す。判定は `rollup.py:249-256` と同じ規則の Python の関数にする。
  - `aggregated = false`: 「この指標は、平常の帯を集計していません」と出し、帯を取りに行かない（2 回目からは catalog と一緒に覚える）。
  - `aggregated = true` で点が無い: 「平常の帯は、記録が数週たまってから出ます」と出す。
  - 新しい項目は既定値つき（無ければ真とみなす）にし、保存済みの結果と既存の画面の zod が、項目の無い応答を読めることをテストする（backend-internals.md の「保存済みの結果の互換」）。
- **期間を 24h までにする理由:** `GET /api/metrics` は古い順に既定 2000 件で切る（1.6）。性能の間隔が 300 秒で 7 日なら 2016 点になり、最新の 80 分が欠ける。間隔が 60 秒（下限）なら、7 日の 10080 点は上限の 10000 件も超える。24h なら 60 秒の間隔でも 1440 点で収まる。小さなグラフでは `limit` を明示する（`limit = 期間 ÷ 性能の間隔 + 余裕`）。
- 帯の描き方は frontend.md の「時系列のグラフに行を重ねる」に従う。
  - 時間帯の始まりは、API の時刻をそのまま使う（UTC の正時に丸めない）。
  - 値の無い時間帯は、無いまま描き、区間の終わりに値の無い点を置いて切る。
  - 重ねる行は「期間の始まり」から「期間の終わりと今の早い方」までに収める。前の応答を残している間も同じにする。
  - 点を出すかの判定と軸の書式は、元の系列の行から決める（重ねた行だけの時刻で変えない）。
  - 元のデータが空でも、帯は取りに行く（`aggregated = true` のとき）。

### 6.5 関係する対象（PR F）

- `TimelineImpactSection` の中の区分の表示（`ImpactResult` の区分の一覧と `statusMessage`）を、項目の描き方を受け取る部品（`components/ImpactGroupList.tsx`）に切り出す。タイムラインは「〜で絞る」ボタンを、詳細画面はその対象の詳細画面へのリンクを渡す。
- 切り出しは frontend.md の「部品の切り出し」に従う。先にタイムラインの影響範囲の表示（文言、件数、「ほか N 件」、`details` の開閉、消えた対象の印）を固定するテストを書き、切り出した後も変えずに通す。
- 詳細画面は `at` を今にして読む。時点の選択は出さない。
- 消えた対象（`absent_at_time`）では関係が空になる（1.1）。「現在の関係はありません。消える前の関係は、タイムラインで見られます」と書き、消えた時刻の前後で開くタイムラインへのリンクを出す。
- 1 区分 200 件までで、続きは「ほか N 件」と出す（今の表示と同じ）。
- クラスタはホストと VM（ホスト経由）、ネットワークはホストと VM を出す（1.1。`_GROUP_PATHS` のまま）。クラスタの VM とネットワークの VM は 200 件を超えやすいので、「ほか N 件」の後に「すべての VM は、関係するホストの詳細画面で見られます」と添える。

### 6.6 紐付いている過去のインシデント（PR F）

- **引き方:** `IncidentEvent` と `IncidentAlert` を `(vcenter_id, entity_moid)` の完全一致で引き、`incident_id` ごとにまとめてインシデントの件名・状態・開始・最終の更新と結ぶ。各インシデントに、この対象の一致の数（イベントと通知）を返す。
- **範囲:** open・monitoring・resolved のすべてを出す案である（9 章の 15）。既存の一覧の既定（open と monitoring）とは違うので、区画の見出しに「解決済みを含む」と書く。
- **並び:** 既存の一覧と同じく、`updated_at` の新しい順、同じなら `id` の順にする（1.7）。NULL の位置を明示する（backend-internals.md の「上限と切れ目」）。
- **件数とページ:** `limit` は 1〜200（既定 50）、`offset` を受け取り、総数を返す。画面は `useListLoad`・`ListState`・`Pagination` で作る。
- **表示:** `started_at` が NULL なら「—」にする。行は `#/incidents/<id>`（`incidentHash`）へのリンクにする。0 件のときは「紐付けたイベントと通知の中に、この対象はありません」と書き、次の注記を添える。
  - 「イベントの写しは主な対象だけを持つので、関連する対象として出たイベントでは一致しません」
  - 「保存したスナップショットの中の対象は、ここには出ません」（9 章の 9）
- **索引:** `incident_events(vcenter_id, entity_moid)` と `incident_alerts(vcenter_id, entity_moid)` を移行で足す。`incident_alerts.vcenter_id` は NULL を許すが、条件は等号なので NULL の行は一致しない。SQLite と PostgreSQL の両方で移行を通す。移行の置き場所と head は、実装のときに `origin/main` で確かめる。

### 6.7 現在の状態（PR G）

- Issue #564 の 2 つの API（1.11）を使う。今の値の表と、区画の期間の変化の一覧（再起動の行を含む）を出す。
- **範囲（9.1 の 18）:** Issue #564 のキーと、マージ済みの Issue #561・Issue #565 のキーである。PR G の時点のキーは 1.11 の一覧のとおりで、ホストには、センサー・ハードウェアの状態（Issue #561）と、時刻の差・NTP・証明書（Issue #565）が入る。
- 対象はホスト・VM・データストアである。データストアは `datastore.overall_status` だけを持つ。クラスタとネットワークにはキーが無いので、区画を出さない（4.0）。
- ホストのセンサーとハードウェアの状態は、`key` を省いた `entity-states` には入らない。`key=host.sensor` と `key=host.hardware_status` の問い合わせで別に読む（1 キーに数百の要素があるため）。
- **vCenter 全体のライセンスの一覧と vCenter の証明書は出さない。ホストに割り当てたライセンスは、推す案 (b)〔ホストに割り当てたライセンスの名前と期限を出す〕で実装。2026-12-10 に利用者が「出す」と決定。出さない設定にする場合は `ENTITY_STATE_READS.host.assignedLicense` を false。** ライセンスと vCenter の証明書は、どちらも vCenter 単位の対象 `ServiceInstance` のキー（`vcenter.license`・`vcenter.licenses`・`vcenter.certificate`）で、詳細画面の対象ではない（`ServiceInstance` は構成の記録 `InventoryObject` に無く、1.1 の 7 つの種類にも入らないので、入口を出さない）。ホストとクラスタに割り当てたライセンスも、`ServiceInstance` の `vcenter.license` の要素として持つ（1.11）。ホストの詳細には、そのホストの moid と等しい要素の 1 行だけを出す（9 章の 22、10 章の PR G）。制限: 収集は 1 つのホストに 2 つ目の割り当てがあると、その要素を `<moid>#2` と名付けるので、等しいもので絞るこの区画には 2 つ目以降の割り当ては出ない。出さないと決まった場合は、区画に「ホストに割り当てたライセンスは、この画面には出していません。」と書く（改訂 3 までは「ライセンスの期限は、概要の『対処が必要なもの』で確かめられます」としていたが、今の概要の「対処が必要なもの」は `attention/expirations` を読んでいないので、無い場所へ案内しない）。
- 状態の `status` に応じて書き分ける。
  - `disabled`: 「この環境では、状態を収集していません」
  - `not_recorded`: 「まだ状態を収集していません」
  - 記録の始まり（`entity-state-changes` の `recorded_since`）より前の期間に変化が無いことを「変化なし」と書かない。`entity-states` は `recorded_since` を返さないので、今の値の表には始まりを書かない。
- 持ち越した値（`carried_over` が真）には「最後に確かめた時刻」（`verified_at`）を添える。
- キーの表示名は、応答の `key_label` を使う（サーバーが付ける。1.11）。改訂 2 までの「画面の辞書で付ける」は要らなくなった。値の書き方（電源の状態、時刻の差の秒数など）は、キーごとの表示の部品で決め、部品の無いキーは値を JSON の文字列で出す。
- 経路と応答の形は 1.11 のとおりで、マージ済みである。PR G はこの形に合わせる。
- ホストのデータストアのマウント（`storage.mount`、Issue #562 の PR E1）は、`key=storage.mount` の問い合わせで別に読む。状態のジョブとは別のジョブ（300 秒ごと）が書くので、応答の `status`・`last_success_at`（マウントのジョブの収集の状態）で注記し、ほかのキーの `status` と混ぜない。データストアの詳細で「どのホストがマウントしているか」を出すには、要素（データストアの moid）で引く口が要る（Issue #562 の F1 の範囲。今の API はホストの moid で引く）。

## 7. 入口

- **タイムライン（PR B）:** 「絞った対象の影響範囲と変更」の見出し（41b10412 の `TimelinePanel.tsx:1427`）の下の説明の行の、さらに下の 1 行に、「対象の詳細を開く」リンクを置く。影響範囲を出す条件（`showImpact`。URL の誤りが無く、期間が正しく、vCenter と moid がそろう。`TimelinePanel.tsx:492`）と同じときだけ出す。種類は確かめない。タイムラインは種類を影響範囲の応答を読むまで知らず、種類が範囲外なら詳細画面が 5.4 の文で伝えるためである。期間は 3 章のとおり渡す。
- **イベント一覧と概要の要注意イベント（PR H）:** Issue #543 で足す「対象」の列で、次の規則にする。
  - 対象名がある行は、名前を表示する。対象名が無い行は「—」にする（Issue #543 の受け入れ条件）。
  - 名前をリンクにするのは、`vcenter_id` と `entity_moid` があり、`entity_type` が範囲の 7 つの種類（9.1 の 5。`VirtualMachine`・`HostSystem`・`Datastore`・`ClusterComputeResource`・`Network`・`DistributedVirtualPortgroup`・`OpaqueNetwork`）のどれかのときだけである。moid が無い行や、範囲外の種類（フォルダ、`group-d1`、データセンター、リソースプールなど）の行は、名前を文字だけで出す。種類の判定は、PR B の `entityHash.ts` の `entityKindOf`（種類の名前から区分を返す。範囲外は null）を使い、画面ごとに一覧を持たない。
  - 押し先は 9 章の 3 で決める。行の「タイムライン」のリンクは残す。
- **横断検索（Issue #552。PR #623 でマージ済み）:** 対象の候補は、Enter でタイムライン、行の右端の「詳細」・Shift+Enter・候補の下の「<対象名> の詳細を開く」のリンクで詳細画面を開く（`frontend/src/routing/searchTargets.ts` が `entityDetailHash` で作る）。本書の PR では足さず、PR #623 が足した。詳細画面の「戻る」（ブラウザの戻るも）は、検索を開いたときの画面へ帰り、イベント一覧・ログの条件・絞り込み・ページを残す（PR H のレビューの `isReturnFromEntity()`）。検索で選んだ URL は、詳細画面に入る前の一覧と同じでも取り込む（PR H の main の取り込みで直した。10 章の PR H）。
- **詳細画面の中:** 関係する対象（6.5）は、その対象の詳細画面へのリンクにする。
- 入口はすべて `entityDetailHash` で作る。

## 8. 状態の設計

### 8.1 選択と URL

- 開いている対象と期間は、URL のハッシュだけで決める。グローバルな状態は増やさない。例外は、2.3 の「入る直前の画面の URL」だけである。
- 期間を変えたら、表示中だけ `replaceState` で URL に書く（2.2）。
- 区画の開閉は URL に入れない。

### 8.2 自動更新

- 対象は、アラーム・アラートの区画だけである（4.2）。
- 間隔は、利用者の自動更新の設定に従う（1.9）。設定で止めていれば止まる。
- 詳細画面のタブが隠れているとき（`active` が偽）と、ページが隠れているとき（`document.visibilityState === 'hidden'`）は止める。時計は `useEntityPeriod` の 1 つだけで、この 2 つが偽の間は動かさない。再び見えるようになったら、その描画で期間を進め、全区画が 1 回だけ読み直す（4.0）。
- 自動更新は表示を残したまま取り直す。発火中のアラートの区画は `useListLoad` の `background` で、現在のアラームの区画は改修した `useAlarmRequest`（6.1.1）で行う。

### 8.3 読み込みと失敗

- 区画ごとに、読み込み中・成功・失敗・空を持つ。失敗は区画の中に理由と「再試行」を出し、画面の上の帯は使わない（frontend.md の「一覧の状態」）。
- 対象や期間を変えたら、古い要求は取り消し、遅れて届いた応答は捨てる。区画ごとに、要求した対象・期間の鍵と、応答の鍵が一致するときだけ表示に入れる（frontend.md の「終わってから状態を変える処理」）。関係する対象のリンクで別の対象へ移ったときも同じである。

### 8.4 空の表示

| 場合 | 文言 |
|---|---|
| 対象の記録が無い（`unknown_target`） | 「この対象は、構成の記録に見つかりません」。履歴の区画は出す |
| 消えた対象（`absent_at_time`） | 「現在の一覧にありません（<消えた時刻> に見えなくなりました）」。履歴は見せる（9 章の 10） |
| アラームの収集が無効 | 区画の中で「この環境では、アラームを収集していません」（`CurrentAlarms` の今の文言） |
| 帯の集計の対象外 | 「この指標は、平常の帯を集計していません」（6.4） |
| クラスタとネットワーク | 見出しの下に「クラスタとネットワークには、メトリクスと現在の状態の記録がありません（収集していない種類のため）」（4.0） |
| 構成の差分の記録が無い種類 | 「この種類（データストア・ネットワーク）の構成の差分は記録していません」（6.3） |
| VM の値が無い | 6.4 の文言 |
| 状態の収集が無効・未収集 | 6.7 の文言 |

## 9. 利用者に決めてもらうこと

| 番号 | 決めること | 選択肢 | 推す案 |
|---|---|---|---|
| 1 | 画面の置き場所 | A（新しいタブ）、B1（既存のタブの下）、B2（トップレベル、解析の型を分ける）、B3（トップレベル、並びに出さないタブの id）、C（タイムラインの区画） | B3（2.1） |
| 2 | 戻る操作 | (a) 詳細画面からタブを押したら履歴に積み、画面の「戻る」は入る直前の画面へ（無ければ概要）、(b) 今のタブの規則のまま置き換える | (a)（2.3） |
| 3 | 対象名の押し先（Issue #543） | 詳細画面、タイムライン | 詳細画面。行の「タイムライン」は残す |
| 4 | 期間の選択肢と既定 | (a) 1h・6h・24h（タイムラインと同じ）、(b) (a) に 7 日を足す | (a)、既定は 24h。(b) は、タイムラインへ渡すときに固定の期間へ直す処理と、メトリクスの件数の上限への対処（6.4）が要る |
| 5 | 対象の種類と、入口を出す条件 | (a) ホスト・VM・データストアの 3 種で、その種類のときだけリンクを出す、(b) クラスタとネットワークも含める | (a)。影響範囲の表（`inventory_impact.py:46-67`）はクラスタとネットワークも持つので、後から足せる |
| 6 | イベントに関連する対象を含めるか（Issue #572 の後） | 含める（主・関連の印つき）、主な対象だけ | 含める。タイムラインと同じ結果にする |
| 7 | イベントのスコアの下限 | (a) タイムラインの既定と同じ 1 にし、タイムラインへのリンクにも渡す、(b) すべてのイベントを出す（タイムラインへは 0 を渡す） | (a) |
| 8 | 発火中のアラートの範囲 | (a) `firing` だけ、(b) `stale` も出す（区別して） | (a)。概要の件数とそろう。無効なルールの行は、どちらでも出さない |
| 9 | スナップショットの中の対象 | (a) 写しだけで引き、画面に注記する、(b) 紐付けのときに moid の一覧を新しい列に保存する | (a)（6.6）。(b) は写しの形と保持の方針に関わる |
| 10 | 消えた対象の表示 | 履歴を見せる、履歴も隠す | 履歴を見せ、「現在の一覧にない」と書く |
| 11 | 存在しない vCenter（消した後を含む）の表示 | (a) 「登録されていません」と出し、インシデントの写しも出さない、(b) 写しだけは出す | (a)（5.4） |
| 12 | vCenter の作り直しで moid が別の対象を指す場合 | (a) 初版はリスクとして書くだけ、(b) 作り直しの時刻を記録する列を足し、それより前の履歴に注記する | (a)。(b) は Issue #564 の計画書が持つ vCenter の作り直しの扱いと合わせて後で決める |
| 13 | 種類ごとの既定の指標 | 6.4 の案、別の組 | 6.4 の案 |
| 14 | VM とデータストアの平常の帯 | `BASELINE_METRIC_KEYS` に `vm.*`・`datastore.*` を足す、足さない | 足さない。VM の値はまばらで帯の意味が薄く、集計の負荷は実環境で測っていない |
| 15 | 過去のインシデントの範囲 | 解決済みを含む、open と monitoring だけ | 解決済みを含む |
| 16 | 関係する対象を押したときの行き先 | その対象の詳細画面、タイムラインで絞る | 詳細画面。タイムラインはその画面から開く |
| 17 | 自動更新 | (a) 利用者の自動更新の設定に従い、アラーム・アラートの区画だけ、(b) 全区画 | (a)（8.2） |
| 18 | 現在の状態の区画の範囲 | (a) Issue #564 のキーと、PR G の時点でマージ済みの Issue #561・Issue #565 のキー、(b) Issue #564 のキーだけ | (a)。後から入るキーは、その Issue の PR が辞書に名前を足す |
| 19 | 画面写真 | デモのシードで撮り、実環境の名前を PR に載せない、ほかの方法 | デモのシード（1.10 の既存の運用。規則として書かれた文書は見つけていない） |
| 20 | イベントの名前の補い | (a) 補わない（moid だけ）、(b) タイムラインと同じく名前で補い、タイムラインにも名前を渡す | (a)（6.2）。名前で補うと、同名の別の対象のイベントを拾うことがある |
| 21 | `useAlarmRequest` を使う既存の画面（概要の 2 つ、タイムラインの 3 つ）の自動更新の動き | (a) すべて変える（取り直しで消えない、失敗で前の結果を残す、ページが隠れたら止まる）、(b) オプションにして詳細画面だけで使う | (a)（6.1.1）。今の動きは frontend.md の「一覧の状態」の規則に反している |
| 22 | ホスト・クラスタに割り当てたライセンスを、その対象の詳細画面に出すか（改訂 3 で足した。推す案 (b) で実装。2026-12-10 に利用者が「出す」と決定） | (a) 出さない。期限は概要の「対処が必要なもの」で見る、(b) PR G で `ServiceInstance` の `vcenter.license` を `key=vcenter.license` で読み、要素の名前がこの moid の行だけを出す | (b) のうちホストだけ（9.1 の 22。2026-12-09 に改めた。改訂 3 の時点の推す案は (a)） |

### 9.1 決まったこと（2026-12-08、利用者の決定）

上の 21 項目は、次のとおり決まった。**5 と 13 は、推す案と違う決定である。** この 2 つは、改訂 3（2026-12-09）で本文に反映した。決定 5 は 1.1・2 章・3 章・4 章（4.0 を新設）・5.3・5.4・6 章・7 章・10 章・12 章、決定 13 は 1.6・4 章・6.4 である。22 は改訂 3 で足した項目で、まだ決まっていない。

| 番号 | 決定 |
|---|---|
| 1 画面の置き場所 | B3（トップレベル、並びに出さないタブの id） |
| 2 戻る操作 | (a) タブを押したら履歴に積み、画面の「戻る」は入る直前の画面へ（無ければ概要） |
| 3 対象名の押し先 | 詳細画面。行の「タイムライン」は残す |
| 4 期間 | (a) 1h・6h・24h、既定は 24h |
| 5 対象の種類 | **(b) クラスタとネットワークも含める**（推す案は 3 種）。改訂 3 で、出す区画（メトリクスと現在の状態は区画ごと出さず、見出しの下の 1 行で伝える）と入口の条件（1.1 の 7 つの種類）を決めた（4.0、7 章） |
| 6 関連する対象 | イベントに含める（主・関連の印つき） |
| 7 スコアの下限 | (a) 1。タイムラインへのリンクにも渡す |
| 8 発火中のアラート | (a) `firing` だけ |
| 9 スナップショットの中の対象 | (a) 写しだけで引き、画面に注記する |
| 10 消えた対象 | 履歴を見せ、「現在の一覧にない」と書く |
| 11 存在しない vCenter | (a) 「登録されていません」と出し、インシデントの写しも出さない |
| 12 moid が別の対象を指す場合 | (a) 初版はリスクとして書くだけ |
| 13 既定の指標 | **6.4 の案に、ホストのディスク（ストレージ）の遅延を足す**（推す案は 6.4 の案のまま）。ホストは 4 つになる。キーは `host.disk.max_latency_ms`。改訂 3 で、接続中のすべてのホストで常時記録すること（負荷の高いホストに限らない）と、平常の帯の対象（`host.*`）であることを確かめた（1.6、6.4） |
| 14 VM とデータストアの平常の帯 | 足さない |
| 15 過去のインシデント | 解決済みを含む |
| 16 関係する対象の行き先 | その対象の詳細画面 |
| 17 自動更新 | (a) 利用者の設定に従い、アラーム・アラートの区画だけ |
| 18 現在の状態の範囲 | (a) Issue #564 のキーと、PR G の時点でマージ済みの Issue #561・Issue #565 のキー |
| 19 画面写真 | デモのシードで撮る |
| 20 イベントの名前の補い | (a) 補わない（moid だけ） |
| 21 `useAlarmRequest` の既存の画面 | (a) すべて変える |
| 22 割り当てたライセンス | **推す案 (b)〔ホストに割り当てたライセンスの名前と期限を出す〕で実装。2026-12-10 に利用者が「出す」と決定。出さない設定にする場合は `ENTITY_STATE_READS.host.assignedLicense` を false。** 推す案: PR G で、ホストの詳細画面の「現在の状態」に、そのホストに割り当てられたライセンスの期限を出す（`vcenter.license` の要素のうち、要素の名前がそのホストの moid のもの）。ライセンスの名前は出すが、キーは保存していないので出さない。vCenter の証明書は対象外。クラスタの割り当ては出さない（クラスタは現在の状態の区画を出さない。4.0）。要素で引く API を足すか、要求の重さを測ってから決める（6.7） |

## 10. PR の分け方

### PR A: 本書

- 本書を足す。ロードマップの進捗は変えない。

### PR B: 画面の骨組み

- 隠しタブ `entity`（2.2）、`entityHash.ts`、`App.tsx` の切り替え（遅延読み込み）、タブを押したときの履歴（2.3）、戻るボタン、フォーカス。
- `GET /api/entities/summary`（5.3）と見出しの区画、5.4 の表示、URL が読めないときの表示。対象の種類は 5 つ（1.1 の 7 つの名前）である。
- 区画の一覧（4.1 の `entitySections.tsx`）の型と、描く仕組み。PR B の時点では、区画の行は無い（見出しだけ）。種類の区分を返す `entityKindOf` は `entityHash.ts` に置き、PR H と横断検索（Issue #552）も使う。
- タイムラインの「対象の詳細を開く」リンク（7 章）。これで画面に入れる。
- `MAIN_TAB_HELP` の文、`tests/test_route_policy.py`、利用者ガイドの一節、CHANGELOG。画面写真は撮らない（進捗の表の下の注）。
- Issue #545（タブの並び）はマージ済みで、その後の origin/main からブランチを切る。
- テスト:
  - `appHashRouting`: `#/entity/<id>/<moid>` が `entity` になる。タブの部品の `items` に `entity` が無い。
  - `MainTabNavigation`: `activeTab = 'entity'` のとき、どのボタンにも `aria-current` が無く、「…」のメニューにも選択の印が無い。
  - 詳細画面の表示中に、タイムライン・インシデント・イベント・ログのパネルが URL を書き換えない（それぞれのパネルを一度開いてから詳細画面へ移る）。
  - 詳細画面からタブを押すと履歴に積まれ、ブラウザの戻るで詳細画面に戻る。戻るボタンは、入る直前の画面へ、無ければ概要へ移る。
  - 入口から入ると見出しにフォーカスが移る。期間を変えても移らない。
  - 隠れている間は読み込まず、戻ったら読み直す。対象を変えた直後に前の対象の応答が届いても、表示しない。
  - `entityHash`: moid の `encodeURIComponent` と往復。
  - summary の応答（6 種類の状態、404、消えた対象の `last_seen_name`）。権限（viewer で 200。認証が有効な設定で、匿名なら 401）。
- 既存のテストの直し: `MAIN_TAB_IDS` に `entity` を足すと、全タブを回す次のテストに影響が出る、と見ていた。実装してみると、どれも直す必要が無かった（タブの部品へ渡す `items` を `TAB_ROW_IDS` で絞るので、並びと数は変わらない）。`tabHelpContent.test.ts` は、`entity` の文と利用者ガイドの目印（`docs/userguide/entity-detail.md`）を足して通した。
  - `frontend/src/App.main-tabs.test.tsx`（タブの並びと数）
  - `frontend/src/help/tabHelpContent.test.ts`（全タブにヘルプの文があること）
  - `frontend/e2e/tab-navigation.spec.ts`（タブを順に押す操作）
- 実装で決めたこと（PR B）:
  - タブの並びに出すタブは `appHashRouting.ts` の `TAB_ROW_IDS`（`MAIN_TAB_IDS` から `entity` を除いたもの）で表す。
  - 「対象の詳細を開く」は、影響範囲の区画の説明の行（`p.hint`）の中ではなく、その下の 1 行に置いた。説明の文を 1 つの要素のまま保つため（既存のテストが文で引いている）。区画の高さは 33〜35px 増える（11 章の計測）。
  - 画面の「戻る」の行き先は、詳細画面への `hashchange` の `oldURL` が、詳細画面でない画面のときに覚え直す。ブラウザの戻るで詳細画面に入り直したとき（タイムライン → 詳細 → イベントのタブ → ブラウザの戻る）は、直前の画面（イベント）が行き先になる。詳細画面の中で別の対象へ移ったときは覚え直さない。
  - URL の `#/entity`（vCenter も moid も無い）も詳細画面で開き、「この URL では対象を開けません」と出す。
  - 表示に戻ったときの読み直しは `hashchange` だけで行う（詳細画面に入るときは必ず URL が変わるため）。見出しの読み込みは `useListLoad` を使い、隠れている間は要求を出さない。戻ったときは表示を残したまま取り直す。
  - summary の読み込みの失敗（404 以外）は、見出しの区画の中に理由と「再試行」を出す。
- E2E: `frontend/e2e/entity-detail.spec.ts` を新しく作る（`timeline-navigation.spec.ts` の書き方に倣う）。タイムラインから入る、URL を新しいタブで開く、戻る、タブを押して戻る。

### PR C: アラームとアラート

- `entity_alert_keys` の切り出し（6.1）と、タイムラインの挙動を固定するテスト。
- `useAlarmRequest` の改修（6.1.1）。9 章の 21 が (a) なら、先に 5 か所の残す挙動を固定するテストを書くコミットを置く。
- `GET /api/entities/alerts`、`CurrentAlarms` の組み込み、自動更新（8.2）、見出しの件数。
- 行数の見込みは約 750（API と鍵の切り出しで約 450、フックの改修と 5 か所のテストで約 300）。9 章の 21 が (b) なら約 600。
- テスト:
  - `firing` だけを返し、`resolved` と `stale` は返さない（9 章の 8 が (a) のとき）。無効なルールの行を返さない。
  - metric と event_pattern の両方を返し、`event_score` と旧形式の鍵は返さない。
  - moid `x` で引いたとき、moid `x:y` の event_pattern の鍵と metric の鍵を含めない。
  - タイムラインのアラートの結果が、切り出しの前後で変わらない。
  - 自動更新で表示を残す。隠れているとき・ページが隠れているときに止まる。自動更新の失敗で前の表示を残す。
  - `useAlarmRequest`（`useAlarmRequest.test.tsx` を新しく作る）:
    - 同じ `path` の取り直し（タイマー、`refresh`、`refreshRevision`）の間、`data` を残し、`loading` は偽、`refreshing` は真。
    - 取り直しの失敗で `data` を残し、`error` が真。最初の読み込みの失敗では `data` が null。
    - `path` を変えた直後に、前の範囲の結果を返さない。遅れて届いた前の範囲の応答を捨てる。
    - `document.visibilityState` が `hidden` の間はタイマーで要求しない。見えるようになり、間隔を過ぎていれば 1 回だけ要求する。
    - 設定で自動更新を止めると要求しない（今と同じ）。
  - `CurrentAlarms`: 取り直しの間と失敗の後も一覧が消えず、失敗の文言と「再試行」が出る。続きを読み込んだ後の取り直しで 1 ページ目に戻る。409 で 1 ページ目からやり直す（`AlarmPanels.test.tsx:111` のまま通る）。
  - 9 章の 21 が (a) のとき: 概要の `AlarmSummary`・`RunningTaskSummary`、タイムラインの `RunningTasks`・`AlarmHistory` で、取り直しの間と失敗の後に前の表示が残る。既存のテスト（`AlarmPanels.test.tsx`、`RunningTasks.test.tsx`、`AlarmHistory.test.tsx`、`useAlarmIntervals.test.tsx`）は、改修の前のコミットで残す挙動を固定し、改修の後も変えずに通す。
  - 9 章の 21 が (b) のとき: オプションを渡さない 5 か所の動きが変わらない（既存のテストがそのまま通る）。
  - 権限（viewer で 200）。
- 実装で本書と変えたこと（PR C）:
  - 区画に、期間のアラームの区間（既存の `AlarmHistory`）も入れた。要求は 1 回に 3 本になる（4.2 の表を直した）。
  - アラームの取得の失敗の文には `role="alert"` を付けない。タイムラインでは失敗の帯と重なり、読み上げが二重になるため。
  - タイムラインでも、帯の取り直しの失敗では前の候補と表示を残し、「更新に失敗しました（時刻 の結果を表示しています）。」を出す（9 章の 21 の (a) の結果。タイムラインの 2 つのテストの期待を変えた）。
  - 区画の期間は、区画を作ったときの時刻で決める。詳細画面は、対象か期間が変わると区画を作り直す。
  - 応答に `AlertState` の ID を入れない。通知履歴の画面は ID で絞れないので、行から開く先はタイムラインだけにした。

### PR D: イベントと構成の差分

- Issue #572 はマージ済みである。
- 対象の絞り込みの共通の関数（6.2。切り出す元は `_entity_moid_match` と `_event_list_columns`、1.4）、`GET /api/events` の `entity_moid` と `entity_match`、イベントの行の部品の切り出し、`TimelineConfigDiffSection` の組み込み、「タイムラインで見る」。
- テスト:
  - 同じ fixture で、詳細画面の一覧とタイムラインの一覧（同じ対象・期間・`min_score`）が同じイベントを返す。境界ちょうど（`occurred_at = to`）のイベントが両方に出ない。
  - 関連する対象として一致した行に `related` が付く。
  - `entity_moid` に `vcenter_id` が無いと 422。`entity_moid` を指定しないときの既存の一覧（`<= to`）は変わらない。
  - イベント一覧の行の切り出しの前後で、イベント一覧の表示が変わらない。
  - 「タイムラインで見る」の URL が `vcenter_id`・`entity_moid`・期間・`min_score` を持ち、名前を持たない（期間は区画と同じ固定の `from`・`to`。下の「実装で本書と変えたこと」）。
  - SQLite と PostgreSQL の両方（PostgreSQL のテストは名前に `postgres` を入れ、ファイルを `.github/workflows/ci.yml` の手順に載せる。`tests/test_ci_postgres_local.py` が載せ忘れを確かめる）。
- 実装で本書と変えたこと（PR D）:
  - 共通の関数は `services/entity_event_filter.py`（`entity_event_match`・`primary_entity_match`・`entity_match_column`）。タイムラインの `_entity_moid_match`・`_event_list_columns` は、これを呼ぶ薄い包みとして残した（既存のテストが名前で使うため）。
  - 多い種類は、サーバーで数えず、画面が新しい 50 件から数える。全体の件数が 50 を超えると「（全 N 件のうち、新しい M 件の内訳）」と書く。レビューの後に、この形（新しい 50 件から数え、超えたら注記）のままにすると決めた。サーバーで種類ごとの件数を返す案は後続にする（12.1）。
  - 4 章の表と実装の列の差: 表の「メッセージ」の列は出していない（区画の幅に収まらず、行を開く操作も置かないため。全文はタイムラインかイベント一覧で見る）。表に無い「対象」（名前か moid と「関連」の印）、「スコア」、「操作」（その時刻の前後をタイムラインで開く）の列を足した。重大度と時刻・種別は表のとおり。
  - イベント一覧の行の部品は切り出さず、区画の中に短い行（時刻・種別・対象と「関連」の印・重大度・スコア・タイムラインへのリンク）を作った。一覧の行は列と操作が多く、区画には入りきらないため。そのため「切り出しの前後で一覧が変わらない」のテストは無い。
  - 「すべて見る」は、タイムラインとイベント一覧の 2 つにした。イベント一覧のリンク（`#/events?...`）にも `entity_moid` を足し、一覧は「対象を moid X で絞っています」と「対象の絞り込みを外す」を出す。vCenter を変える、moid の無いリンクで開くと外れる。タイムラインの条件を写すと、タイムラインが vCenter と moid で絞っていればその moid で絞る（レビューで直した。PR D で一覧も moid で絞れるようになったので、名前の部分一致に置き換えない。このときは終わりを 1ms 前にしない）。タイムラインに対象名もあれば名前も写し、moid の無い古いイベントを名前の完全一致で拾う（PR #632 の Codex の指摘で直した。名前を写さないと、タイムラインが名前で拾う古いイベントが一覧から黙って抜けるのに「タイムラインと同じ」と知らせていた）。`GET /api/events` に `entity`（タイムラインの `entity` と同じ意味。`entity_moid` と一緒のときだけ）を足し、一覧の URL にも `entity` を書く。この名前は部分一致の欄（`entity_contains`）とは別で、moid の絞り込みと一緒に入り、一緒に外れる。詳細画面の区画と「イベント一覧ですべて見る」は名前を持たない（9 章の 20）ので、今のまま moid だけで読む。名前だけのタイムラインなら外れる。外しても URL は書き換えない（既存の相関リンクと同じ流儀。再読み込みすると、リンクの moid の絞り込みに戻る）。絞っている間の CSV も同じ moid で取る。
  - 2 つの「すべて見る」は、区画と同じ窓（パネルが決めた `from`・`to`）を開く。タイムラインのリンクも固定の期間（`from`・`to`）で開き、`range` は渡さない（レビューで直した。直近 N 時間で開くと押した時刻までの窓になり、区画と行がずれるため）。見出しの「タイムラインで見る」は、これまでどおり直近 N 時間（`range`）で開く。
  - `entity_moid`（`/api/events`・`/api/entities/alerts`・`/api/entities/summary`）の C0 の制御文字と DEL は 422 にした。検証は `api/query_validation.py` の `reject_control_characters` と、型 `EntityMoidQuery`・`OptionalEntityMoidQuery` にまとめた（ほかの API の検証も、ここに寄せられる）。
  - `entity_match` は、一覧の行だけの派生モデル `EventListRow` に移した。moid で絞らないときは鍵ごと出さない（行の形は PR D の前と同じ）。1 件の取得・メモの更新・概要の `top_notable_events`（`EventRead`）は持たない。
  - タイムラインのリンクの `min_score=1` は、既定と同じでも URL に書く（`buildTimelineHash` は既定の値を省くため）。
  - `GET /api/events` は、同じ時刻の行を id の降順で並べるようにした（ページの境目で行が重なったり抜けたりしないため）。
  - `TimelineConfigDiffSection` に見出しの段（`headingLevel`）を足し、詳細画面では h4 にした。部品の再試行のボタンは足していない。
  - 区画の一覧にページ送りは無い。新しい 10 件と「すべて見る」の 2 つのリンクにした（`key` は対象と期間だけ）。
  - 名前を渡さず moid だけで開いたタイムラインの対象の欄（14 章に残していた点）は、既存のテスト（`TimelinePanel.test.tsx` の「名前の無い対象のリンクで開き…」）で確かめられていた。名前の欄は空で、その下に「moid で一致（moid）」と「指定を外す」が出て、条件の要約には moid が出る。
  - `entity_moid` に `vcenter_id` が無いときの 422 の `detail` は日本語（「対象の moid（entity_moid）で絞るときは、vCenter（vcenter_id）も指定してください。」）にした（Issue #503 に合わせた）。

### PR E: 主なメトリクス

- 小さなグラフの部品、指標の選び方、`GET /api/metrics/baseline` の `aggregated`、VM の説明（6.4）。
- テスト:
  - 帯の時刻は API の値をそのまま使う。値の無い時間帯は無いまま描く。重ねる行は期間の終わりと今の早い方までに収める。元のデータが空でも帯を取りに行く。
  - `aggregated = false` の指標では帯を取りに行かず、文言を出す。項目の無い応答（保存済みの結果、既存の画面）を読める。
  - VM の値が無い期間に、0 を描かず文言を出す。
  - `limit` が期間と性能の間隔から決まる。
- 実装で本書と変えたこと（PR E）:
  - 帯は `useMetricBaselineBand` を使わず、区画の中で読む（グラフの値と帯を 1 つの `useListLoad` で読む）。このフックは中断（`AbortSignal`）と表示中かどうかの判定を持たず、失敗・無効・点が無いのをすべて「帯なし」（`null`）にまとめるので、6.4 の 4 つの文言を書き分けられないため。帯を行に重ねる処理は、グラフのタブと同じ `mergeBaselineIntoRows` を使う（6.4 の描き方の規則〔API の時刻のまま、値の無い時間帯は切る、期間の終わりと今の早い方まで〕は、この関数の既存のテスト `metricBaselineBand.test.ts` が確かめている）。
  - 帯を読めなかったときは、黙って帯なしにせず「平常の帯を読み込めませんでした。」と書く（グラフはそのまま出す）。設定で無効なときは「平常の帯は、設定で無効になっています。」と書く（6.4 に無い文言）。
  - `aggregated` は、集計の対象外の指標でも帯の計算を止めない（対象から外す前の集計が残っていれば `points` を返す）。グラフのタブの帯（`useMetricBaselineBand` → `MetricsChart`）の表示を変えないためで、`tests/test_metric_baseline_api.py` の「外す前の集計が残っていれば帯を返す」と、画面の `useMetricBaselineBand.test.ts` で固定した。対象のときの応答は項目を出さず、足す前と同じ形（同じテストで固定）。タイムラインの帯（`services/baseline/compare.py`）は `band.py` を通らないので影響しない。集計の条件の関数は `_metric_key_condition` から `metric_key_condition`（列を渡せる）に名前を変えただけで、作る SQL は同じ（`tests/test_baseline_settings.py` で、Python の判定と SQL の条件が同じキーを選ぶことを確かめる）。
  - `aggregated: false` で帯の点も無いと分かった指標は、画面のモジュールの中で覚え、同じ画面を開き直しても帯を読まない（6.4 の「2 回目からは覚える」。カタログとは別に、vCenter・moid・指標・期間の種類（`range`）の組で覚える。設定を変えたら画面を読み直すまで覚えたまま。PR #637 のレビューで、指標のキーだけで覚えていたのを直した。外す前の帯が残っているかは対象と期間で違い、キーだけでは別のホストや長い期間で残っている帯まで読まなくなるため。同じ対象・同じ期間の種類で、パネルが期間を進めた読み直し・開き直しでは読まない。別の対象・別の期間の種類に移ると、初回は 1 本読む）。初回はその指標の帯を 1 本読む。`aggregated: false` でも外す前の帯（`points`）が残っている指標は覚えず、毎回読んで帯を出し、「この指標は、平常の帯を集計していません。灰色の帯は集計の対象から外す前の範囲で、更新されません。」と書く（覚えると、読み直しで帯が消えて文言が変わるため。レビューの指摘）。
  - 指標は、カタログに無いか、`entity_type` が種類（`HostSystem`・`VirtualMachine`・`Datastore`）に合わないものを読まない。種類に合う既定の指標が 1 つも無ければ「この種類の主な指標は、収集の定義にありません。」と書く。
  - 性能の間隔は、App が既に読んでいる `/api/config` の `perf_sample_interval_seconds` をパネル経由で区画に渡す（区画で読み直さない）。読む前は下限の 60 秒とみなして `limit` を決める（間隔を大きく見積もると、古い順に切られて新しい点が欠けるため）。`limit` は「期間 ÷ 間隔 + 1 割 + 10」で、上限 10000。
  - 値の線は、点の間が間隔の 2.5 倍より開いたところで切る（値の無い行を挟む）。前後に値の無い点だけ点で描く。
  - グラフのタブへのリンクは置いていない。グラフのタブには、対象と期間を URL で渡す口が無いため（後続、12.1）。
  - 区画の初回の要求は、ホストで 9 本（catalog 1・metrics 4・baseline 4）、VM で 4 本、データストアで 2 本（4.2 のとおり）。単体のテストと E2E で数を確かめる。
  - 指標の線には、系列の点と収集の間を切る `v: null` の行だけを渡す（`metricLineRows`）。帯を重ねるために足した帯だけの行（`v` が無い）が点の間に挟まると、線は `connectNulls={false}` なので収集が続いていても切れていた（PR #637 のレビュー）。帯と中央値は帯を重ねた行で描く。グラフのタブの VM の線（系列ごとの行を `data` に渡す）と同じ流儀で、グラフのタブは変えていない。
  - グラフの名前と単位は、区画で手書きせず `metrics/metricLabels.ts`（グラフのタブ・タイムラインの名前の正本）から引く。そのため `host.disk.max_latency_ms` の名前は 6.4 の「ディスクの最大遅延（ms）」ではなく、正本の「ディスク遅延（ms）」にした（最大値であることは、グラフの下の「収集の窓の中の最大値です。平均ではありません。」で伝える）。
  - 区画の取得は `panels/entity/useEntitySectionLoad.ts`（`useListLoad` に、パネルが期間を決め直したときの読み直しを足したもの）で行う。詳細画面に戻った描画では、条件の鍵の変化と期間の決め直しが重なる。前は鍵の変化による読み込みと、期間の決め直しによる強制の読み直しが両方走り、区画ごと・指標ごとに要求が 2 本出ていた。同じ描画で鍵も変わったときは、鍵の変化による 1 回だけにする。PR C のアラーム（発火中のアラート）と PR D のイベントの区画も同じフックに替え、戻ったときの要求の数をテストで固定した。

### PR F: 関係する対象と過去のインシデント

- `ImpactGroupList` の切り出しと、タイムラインの挙動を固定するテスト（6.5）。
- `GET /api/entities/incidents`、索引の移行（6.6）。
- テスト:
  - 写しが無いとき、0 件の文言と注記、件名・状態・開始（NULL は「—」）の表示、解決済みを含む、並び、`limit` と `offset`、総数。
  - 移行: SQLite と PostgreSQL の両方で索引ができ、閉じた後に開き直せる（影響範囲マップの PR B と同じ書き方）。PostgreSQL の移行のテストを CI の手順に載せる。
  - 関係する対象のリンクで別の対象へ移り、前の対象の応答を表示しない。
- 実装で本書と変えたこと（PR F）:
  - 影響範囲は `at`・`from`・`to` を付けずに読む（API の既定で今の時点になる。summary と同じ読み方）。そのため「期間中の変化」は出さない（タイムラインだけに残す）。区分の表示・文言・「ほか N 件」・消えた対象の印は `ImpactGroupList` が持ち、区画は項目ごとのリンクだけを渡す（応答の形に依る処理を区画に置かない）。
  - **LUN の区分（レビューで直した。2026-12-09）:** 当初「Issue #562 の PR G（PR #634）が LUN の区分を足しても、区画は変えずに済む」と書いたが誤り。PR #634 の LUN は `groups` ではなく別の欄 `luns` で返り、タイムラインの `TimelineImpactSection` が自分で描く。詳細画面に LUN を出すには、区画が `luns` を読んで区分を作り、`ImpactGroupList` に渡す必要がある。そのため `ImpactGroupList` に、区分の後に同じグリッドの中で最後に描く口 `extraGroups` を足し、区分が 0 件でもこれがあればグリッドを出すようにした。折りたたみの数 `INLINE_ITEM_LIMIT` も書き出し、LUN の区分も同じ数で折りたたむ。詳細画面に LUN を出すかは、今は決めない（出さない）。PR #634 をマージした後、タイムラインの LUN の区分をこの口に移すかとあわせて決める。
  - **main の取り込み（2026-12-10）:** PR #634・PR #636 で main の `TimelineImpactSection` が LUN のまとまり（`LunGroup`）とマウントの変化（`TimelineMountChanges`）を足したので、競合を解くときに、タイムラインの LUN を `extraGroups` に渡す形にした（区分の表示は `ImpactGroupList`、LUN の判断と描き方は `TimelineImpactSection` に残す）。マウントの変化の欄は、読み込み中と結果とで同じ位置（2 番目の子）に置く main の形を保ち、時点を選び直しても閉じない。詳細画面の関係の区画には LUN を出さない（上の決定のまま）。
  - **記録が古いときの文言（レビューで直した。2026-12-09）:** 詳細画面は時点を渡さずに今の関係を読むので、`stale` でタイムラインの「この時点の前後は…」を出すと、無い時点を指してしまう。`ImpactGroupList` に状態ごとの文言の差し替え（`statusMessages`）を足し、詳細画面は「構成の記録が古いため、最後の同期（…）の後の関係の変化は反映していません。」を渡す（見出しの「最後の同期」と同じ `last_success_at` と言葉にそろえる）。タイムラインの文言は変えない。
  - 消えた対象は、影響範囲の `absent_at_time` ではなく、summary の `removed_at` で判定し、影響範囲を読まない（初回の要求が 1 本減る）。文言は「現在の関係はありません（この対象は今の一覧にありません）。消える前の関係は、タイムラインの影響範囲で、時点に「期間の始まり」を選ぶと見られます。」で、`removed_at` の前後で開くタイムラインへのリンクを添える。
  - **見出しの読み直し（レビューで直した。2026-12-09）:** `removed_at` は見出しの summary から来るので、見出しを読み直さないと、開いている間に対象が一覧に戻っても注記のまま、消えても関係を出したままになる。見出しも `useEntitySectionLoad` で、パネルが期間を進めたとき（自動更新の間隔ごと・ページが見えるようになったとき）に表示を残したまま読み直す。期間の種類だけを変えたときは対象が同じなので読み直さない（対象と期間の種類が変わらずに `revision` が進んだときだけ数える）。詳細画面のタブから戻ったときは、今までどおり条件の変化で 1 本だけ読む（二重にしない）。読み直しに失敗したら、前の見出しを残して失敗と再試行を出す。見出しの要求は、自動更新ごとに 1 本、ページが見えるようになったときに 1 本増える（初回の本数は変わらない）。自動更新では関係の区画も同時に読み直すので、対象が消えた回は影響範囲を 1 本読み、次の回から読まない。
  - 「すべての VM は、関係するホストの詳細画面で見られます。」は、クラスタとネットワークで、VM の区分に続きがあるときだけ出す。
  - `GET /api/entities/incidents` は、既存の一覧（`GET /api/incidents`）と同じ項目に、この対象の一致の数（`entity_event_count`・`entity_alert_count`）を足して返す。一致の数は、viewer が既に読めるインシデントの詳細（イベントと通知の写しの `vcenter_id`・`entity_moid`）から数えられる値で、新しい情報は出さない。権限は既存の一覧と同じ viewer。存在しない vCenter は 404、moid は `api/query_validation.py` で確かめる。既存の一覧の応答の形と既定の状態（open と monitoring）は変えない（`tests/test_entities_api.py` で固定）。
  - 見出しの事実に「紐付くインシデント」（総数）を足した（アラーム・アラートの件数と同じく、区画が数を知らせる）。
  - **インシデントのページの補正（レビューで直した。2026-12-09）:** 読み直しでインシデントが減り、今のページが総数の外になったら、最後のページへ戻す（インシデントの一覧 `IncidentsPanel` と同じ補正。補正後の取得を待ってから出す）。総数が 1 以上なら、ページに行が無くても「この対象はありません」と出さない。
  - **インシデントの表の折り返し（レビューで直した。2026-12-09）:** 状態・開始・最終の更新の列だけ折り返さない（件名と一致の数は折り返す）。明暗・4 つの横幅で前後を計測し、はみ出しと横スクロールは増えない。768 幅では日時の列が広がり、件名の列が狭くなる（1024 幅以上は前後で同じ寸法）。
  - **一致の数の vCenter の絞り込み（レビューで足した。2026-12-09）:** 同じインシデントに、別の vCenter の同じ moid の写しがあっても一致の数に入れないことを、`tests/test_entities_api.py` で固定した。
  - 影響範囲の区分の CSS は、詳細画面がタイムラインの CSS を読まないことがあるので、`components/ImpactGroupList.css` に同じ値で置いた（タイムラインでは古いクラス名と両方が当たる。計測で、タイムラインの影響範囲の寸法は前後で同じ）。
  - 関係とインシデントの区画も、パネルが期間を進めたとき（`refreshRevision`）に読み直す（PR D・PR E の区画と同じ。8.2 の自動更新の対象はアラームのままで、間隔で読むのはパネルの時計だけ）。読み直しに失敗したら、前の結果を残して失敗を出す。読み直しは PR E のレビューで作った `useEntitySectionLoad` を使い、タブから戻ったときの要求は各 1 本（テストで固定）。
  - 移行（`g553a1b2c3d4`）の親は、作った時点の `origin/main` の head（`f562a1b2c3d4`）だった。Issue #562 の PR #634・#640 で main に移行（`g562a1b2c3d4`・`h562a1b2c3d4`）が先に入ったので、main を取り込んだときに親を `h562a1b2c3d4` に付け替えた（2026-12-10）。付け替えを忘れて head が 2 つになると、既存の SQLite のテスト（`get_alembic_head` と起動の移行を使うもの。CI の通常の pytest で流れる）が落ちるので、気づける（レビューで確かめた。2026-12-09）。
  - 区画の初回の要求は、関係 1 本とインシデント 1 本（消えた対象ではインシデントだけ）。ホストでは PR F の時点で 17 本で、PR G の状態の 4 本を足すと 4.2 の 21 本になる（E2E で 17 本を確かめる）。

### PR G: 現在の状態

- Issue #564 の API はマージ済みである。
- 区画の表示（6.7）。範囲は 9.1 の 18 のとおりで、Issue #564 のキーに、Issue #561（全体の状態、センサー、ハードウェアの状態）と Issue #565（時刻の差、NTP、ホストの証明書）のキーを加える。vCenter の証明書は `ServiceInstance` のキーなので出さない。ホストに割り当てたライセンスは、推す案 (b)〔ホストに割り当てたライセンスの名前と期限を出す〕で実装。2026-12-10 に利用者が「出す」と決定。出さない設定にする場合は `ENTITY_STATE_READS.host.assignedLicense` を false（6.7）。
- テスト: `ok`・`disabled`・`not_recorded` の表示、持ち越した値（`carried_over`）の注記、再起動の行、`key_label` で名前を出す、表示の部品の無いキーの生の値を出さない（レビューで変えた。下の箇条）、クラスタとネットワークで区画も要求も出ない、ホストで時刻の差・NTP・証明書が出る。
- 実装で本書と変えたこと・決めたこと（PR G）:
  - **割り当てたライセンス（9 章の 22）:** 推す案（ホストだけ、名前と期限。エディションのキーは出さない）で実装した。読むかは `frontend/src/panels/entity/entityStates.ts` の表 `ENTITY_STATE_READS` の `assignedLicense` の 1 か所で決め、偽にすると要求を送らず「ホストに割り当てたライセンスは、この画面には出していません。」と出す。VM とデータストアは偽。
  - **要素で引く口:** `key=vcenter.license` だけで読むと、vCenter のすべてのホスト・クラスタの割り当てを返す（ほかのホストの名前を詳細画面に運ぶことになる）。`GET /api/inventory/entity-states` に `element`（`key` と一緒のときだけ。1〜512 文字、制御文字は 422）を足し、`entity_moid=ServiceInstance&key=vcenter.license&element=<ホストの moid>` で 1 行だけを読む。権限は既存と同じ viewer。キーごとに返す範囲は変えず、`key` だけで返す行の部分集合になることを、センサー・マウント・NFS の接続先のキーでテストに固定した（`tests/test_entity_state_api.py`）。`element` を渡さないときは SQL に要素の条件が無いこと（応答・索引の使い方が変わらない）、渡したときは一意の制約の 4 列をすべて指定することも固定した。NFS の守りのテスト（`tests/test_storage_nfs_not_exported.py`）の許可の一覧は変えていない。LLM・調査資料の出力・通知には何も渡さない。
  - **要求の数:** ホスト 5 本（今の値・変化・センサー・ハードウェア・ライセンス）、VM とデータストア 2 本。4.2 の表はライセンスの 1 本を足して 22 本にした。区画の読み直しは `useEntitySectionLoad` で、自動更新ごとにホスト 5 本（タブから戻ったときも 5 本で、二重にしない）。PR F のレビューで足した見出しの読み直しは区画を作り直さないので、状態の区画の要求の数と持ち越しの表示は変わらない（読み直しの間も前の表を出す。`EntityDetailPanel.test.tsx` で固定）。
  - **書き分け:** `disabled` は「この環境では、状態を収集していません。」（前の値があれば「値は最後に収集した … のものです。」を添える）、`not_recorded` は「まだ状態を収集していません。」、最後の収集の失敗（`last_failure_at` が `last_success_at` より後）は「最後の状態の収集（…）は失敗しました。値は最後に成功した収集（…）のものです。」、行ごとの持ち越しは「前回の値（今回は読めませんでした。最後に確かめた時刻: …）」。センサーとハードウェアの状態が 0 件のときは「センサーの記録はありません。」とだけ書き、理由を推測しない。
  - 印（バッジ）は、全体の状態・ハートビート（正常・警告・異常・不明）、接続中でない接続（要確認）、しきい値を超えた時刻の差、期限の切れた証明書とライセンス（期限切れ）に付ける。印と同じ文は重ねて書かない。NTP のサーバーの名前は出さず件数だけにした。
  - 区画は一覧の最後（4 章の表の順）に置いた。表は共通の `.table` を使い、区画の CSS はトークンだけで書いた。明暗・4 つの横幅（1920・1366・1024・768）で、区画を足す前と後を計測し、ほかの区画の寸法・はみ出し・押せる部品は前後で同じ、横スクロールとはみ出しは 0、区画の文字と地の最小のコントラストは明 5.72・暗 6.56 だった。
- レビュー（Opus）で直したこと（PR G）:
  - **変化の一覧の読み直し:** 条件の鍵から期間を外し（`EntityEventSection` と同じ）、パネルが期間を進めても一覧を残したまま新しい期間で読み直す。読み直しが失敗しても前の一覧を残す。期間の種類を変えたときは、パネルが区画を作り直す（鍵 `[vc, moid, range]`）。
  - **生の値を出さない:** 変化の行の切り詰めた値（API は JSON の文字列のまま返す）は、JSON として読めれば部品で書き（NTP は件数だけ）、読めない・汎用の要約（`{truncated, bytes, hash}`）なら「（値が大きいため省略）」と書く。表示の部品の無いキーは、生の値（名前やアドレスが入りうる）を出さず「（この画面では値を出していません）」と書く。センサーとハードウェアの状態の変化は健全性で書く（名前は行の見出しに付く）。要約の行（`summary`）は消えた要素の数を書く。
  - **書き分けの揃え:** 最後の収集の失敗の判定は、収集の失敗の表示と同じ `getCollectionFailureState(...) === 'current'`（ミリ秒より細かい差も見る）にした。`disabled` でも保存した今の値・センサーとハードウェア・変化を出し、変化の一覧には「状態の収集を止めているので、止めた後の変化は記録していません。」を添える。`not_recorded` は変化の小見出しの下に「まだ状態を収集していないので、変化の記録はありません。」と書く。センサーの `runtime` が偽のときは「vCenter がホストの健全性の情報を返しませんでした。」とだけ書く。
  - **読まないとき:** 表に無い種類（クラスタなど）は何も読まない（ほかの種類の読み方を借りない）。今の一覧から消えた対象（`removed_at`）は状態を読まず、「現在の状態はありません（この対象は今の一覧にありません）。」の 1 行だけを出す（関係の区画と同じ）。
  - **要求ごとに独立:** 今の値の要求が失敗しても、読めたライセンスの行は出す。
  - **変化の一覧の長さ:** 新しい 20 件を出し、残りは `<details>`（要約に「古い変化 n 件」）に折りたたむ。200 件の上限を超えた分は「ほか n 件」と書く。
  - **要素の持ち越し（Codex のレビュー、PR #641）:** センサーとハードウェアの状態の要素が持ち越し（`carried_over`）で返ったときも、今の値の行と同じく、正常でない要素の表の行ごとに「前回の値（…最後に確かめた時刻: …）」を添え、内訳の下に「うち n 件は前回の値です（…最も古いものを最後に確かめた時刻: …）」を出す（正常な要素だけが持ち越しで表に行が無いときも、内訳の側で分かる）。区画のほかの出し方（今の値・ライセンス）は、もともと行ごとに持ち越しを書いている。変化の行は持ち越しを持たない。
  - **ライセンスの要素の名前の重複:** 1.11・6.7 の制限（2 つ目の割り当ては `<moid>#2`）を、`ENTITY_STATE_READS` のコメントにも書いた。

### PR H: イベント一覧と概要の入口

- Issue #543 はマージ済みである。9.1 の 3 と 5 の決定に従う。
- テスト: 対象名の押し先、7 つの種類（ネットワークの 3 つの型を含む）でリンクが出る、moid の無い行と範囲外の種類（フォルダ、データセンター）の行で詳細へのリンクが出ない（名前は出る）、名前の無い行は「—」。
- E2E: イベント一覧から入る。
- 実装で本書と変えたこと・決めたこと（PR H）:
  - **押し先（9.1 の 3）:** 対象名は詳細画面を開く。期間は渡さず、詳細画面の既定（直近 24 時間）で開く。タイムラインは行の「タイムライン」（イベント一覧は行の右端、概要は操作の列）から開く。1 つの名前に 2 つのリンクを重ねない。
  - **部品は 1 つ:** 判定とリンクは共通の `frontend/src/events/EventEntityCell.tsx` の中だけで行い、イベント一覧と概要は呼び出しの 1 行（使わなくなった `timeZone` を渡さない）だけを変えた。リンクの名前は「<対象名> の詳細を開く」、vCenter 名を添えるときは「<対象名>（vCenter「<名前>」）の詳細を開く」。
  - **リンクにしない行:** moid・vCenter・範囲の種類のどれかが欠ける行は、名前を文字だけで出す（7 章。2 段までに抑え、全体は title で見せるのはリンクと同じ）。以前は名前からタイムラインを開けたが、その行でも行の「タイムライン」は残る。
  - **見た目:** リンクは今までと同じ `timeline-link` の見た目で、行の高さ・列の幅は変わらない（11 章の計測）。
  - **利用者ガイドの画面写真:** 区画のそろう PR（C〜G）では撮らなかったので、H で詳細画面の写真を撮った（進捗の表の下の注）。
- レビュー（Opus）で直したこと（PR H）:
  - **詳細画面との往復で一覧の条件を消さない:** 条件つきの URL（`#/events?from=…&vcenter_id=…`）で入ったイベント一覧で絞り込みやページを変え、対象名から詳細画面へ移って「戻る」（ブラウザの戻るも）で帰ると、URL の条件を相関リンクとして取り込み直し、ページが 1 に戻って足した絞り込みが消えていた。`createQuietHashWriter` に `isReturnFromEntity()` を足し、この画面から詳細画面へ移ったときの URL を覚えて、詳細画面から同じ URL へ戻ったときは取り込まない（詳細画面の中で対象を移ってからでも同じ）。詳細画面のリンクで別の条件の URL に来たとき、ほかのタブを経て同じ URL のリンクで来たときは、今までどおり取り込む。限界: 詳細画面のリンクの URL が、入る前の URL とたまたま同じなら、戻ったものとして取り込まない。
  - **横断検索との往復（main の取り込みで確かめた。2026-12-10）:** 条件・絞り込み・ページを変えた一覧から、横断検索で詳細画面を開いて「戻る」と、一覧の条件・絞り込み・ページは残る（E2E で確かめた）。一方、種別の候補で開いた一覧（`#/events?event_type=…`）で絞り込みを足し、詳細画面へ移ってから検索で同じ種別を選ぶと、URL が入る前と同じなので戻りと見なし、「選び直したら種別だけに戻す」（PR #623 の挙動）が効かなかった。`quietHash.ts` に `markExplicitNavigation()` を足し、App の `navigateFromSearch` が URL を書き換えた後に印を付ける。印の付いた URL への移動は、入る前と同じでも取り込む。印は、ほかの URL へ移った hashchange で消す（同じ hashchange を受けるイベントとログのどちらが先に読んでも、同じ答えにするため）。テストは `EventsPanel.test.tsx` と E2E（`entity-detail.spec.ts` の「横断検索で詳細画面を開いて戻っても…」）。限界（詳細画面の中のリンクが、入る前の URL とたまたま同じなら取り込まない）は残る。
  - 同じ仕組みで URL の条件を取り込む画面を洗った。ログは今は一覧から詳細画面へのリンクが無いが、ほかの入口（横断検索など）からの往復に備えて同じ直しを入れた。タイムラインは自分の条件を URL に書くので戻ると同じ条件になり（E2E で確かめ済み）、インシデントは URL の id だけを読み、概要・通知履歴は URL の変化（hashchange）で条件を取り込まない。

## 11. テストと E2E、画面の計測

- バックエンドとフロントエンドのテストは、10 章の PR ごとのとおりである。
- E2E（`frontend/e2e/entity-detail.spec.ts`）は、PR B で作り、PR ごとに足す。区画が 1 つ失敗しても、ほかが表示されること（テスト用に API を失敗させる）は PR C で足す。
- 画面の計測（画面を変える PR ごと）: 明暗の両方と、1920・1366・1024・768px の 4 つの横幅で、変更前後を比べる。PR B の結果（明暗とも同じ値）: タイムラインの影響範囲の区画は、高さが 1920・1366 で 463→498px、1024 で 486→520px、768 で 444→477px（「対象の詳細を開く」の 1 行）、見出しの位置は変わらない。詳細画面の見出しの区画（長いホスト名）は 1920・1366 で 161px、1024 で 206px、768 で 224px。どの幅でもページの横スクロールとはみ出しは無い。「戻る」は 64×44px（768 で 62×44px）、期間の選択は 114×44px、文字のリンク（「タイムラインで見る」「対象の詳細を開く」）は 44px の例外（frontend.md）。改訂 2 までは 1440・1024・768・390px としていたが、スマートフォンは対象外（Issue #558）なので 390px を外し、ほかの PR の計測（frontend.md の 1366×768 の計測など）とそろえた（改訂 3）。
  - 操作部品の大きさ（44px 以上。`frontend/src/styles/touchTarget.test.ts`）。開いた状態（`details`）でもブラウザで確かめる。
  - ボタンの寸法、入れ物からのはみ出し、ページの横スクロールとその原因の要素。計測の雛形は `scripts/pr_screenshots/scenarios/button_variants.mjs` を参考にする。
  - 文字と地の色の対比（色を変えたときだけ）。
- PR の画像: `scripts/pr_screenshots/run.py` で、デモのシードを使って撮る（9 章の 19）。シードに、詳細画面の各区画が埋まる対象（アラーム、アラート、イベント、インシデントの写し）が無ければ、その区画の PR で足す。利用者ガイドの画面写真は PR H で撮った（進捗の表の下の注）。
- 文書: `docs/userguide/`（対象の詳細画面の節）、`docs/development/frontend.md`（区画の追加の手順）、`docs/development/backend.md`（新しい API）、`docs/features/features_list.md`、CHANGELOG。

## 12. 範囲外

- 詳細画面からの書き込み（アラームの確認、インシデントへの紐付け）。初版は読み取りだけである。
- 対象の関係の図（グラフの絵）。
- LLM による対象の説明（UXP-04、UXP-06）。UXP-06（Issue #557）は Issue #555 の決定（1.10）に従う。Issue #564 の状態の値は、LLM に渡さない（Issue #564 の計画書の 6 章）。
- 対象ごと・vCenter ごとの権限（今はロールだけである）。
- クラスタとネットワークのメトリクスと現在の状態（収集が無い。4.0）。
- VM の CPU・メモリの使用率の収集（6.4）。
- 現在の状態の収集そのもの（Issue #564・Issue #561・Issue #562・Issue #565 の PR で行う）。
- 文書のタイトルをタブごとに変えること（2.3）。
- スマートフォンの対応（重視しない方針）。

### 12.1 後続

- PR H の後にマージされた PR の入口（2026-12-10 に main を取り込んだ時点）:
  - 横断検索（Issue #552、PR #623）はマージ済みで、対象の候補から詳細画面を開く。入口の一覧（7 章）へ足した。
  - 検知のまとまり（Issue #573、PR #633・PR #635・PR #639）はマージ済み。概要の「対処が必要なもの」とタイムラインの手掛かり（影響の大きい対象など）の対象名から詳細画面を開くかは、まだ決めていない（後続。今はどちらもタイムラインを開く）。対象のアラートの鍵には、まとまりの鍵（その moid をクラスタとする `{vc}:@cluster/{moid}:{pattern}`）を含めた（10 章の PR C）。
  - 影響範囲の LUN とマウント（Issue #562、PR #634・PR #636・PR #640・PR #643）はマージ済み。影響範囲の対象の行から詳細画面を開くか、詳細画面の関係の区画に LUN を出すかは、まだ決めていない（後続。タイムラインの LUN は `ImpactGroupList` の `extraGroups` に移した。10 章の PR F）。
- 同じ名前で行き先の違うリンクが並ぶ場合（フォルダ違いの同名の VM など）は、リンクの名前に moid や場所を足して見分けることはしない（PR H のレビューで、対応しないと決めた。vCenter 名は 2 台以上のときに添える）。
- 「多い種類」を、サーバーで種類ごとに数えて返す（今は画面が新しい 50 件から数え、超えたら注記する。PR D のレビューで後続にすると決めた）。
- 主なメトリクスの区画から、同じ対象と期間でグラフのタブを開く（グラフのタブに、対象と期間を URL で受ける口を足す必要がある。PR E では置いていない）。
- データストアの詳細の「マウントしているホスト」（PR G では出さない）。今の `storage.mount` はホストの moid で引くので、データストアから引くには、要素（データストアの moid）で全ホストを横断して引く口が要る（Issue #562 の F1 の範囲）。未マージの PR #634・PR #636 に依らないよう、PR G では足さなかった。
- 概要の「対処が必要なもの」に、証明書とライセンスの期限（`attention/expirations`）を出す。API はあるが、今の画面は読んでいない（PR G で、ライセンスを出さない設定の注記をこの欄へ案内しない文言にした）。

## 13. リスク

- **Issue #572 の遅れ:** PR D は Issue #572 の共通の関数を前提にする。Issue #572 の形が本書の想定（主・関連の印）と違えば、6.2 を直す。
- **Issue #564 の API の変更:** Issue #564 の計画書は改訂中で、経路と応答の形が変わりうる（1.11）。PR G で合わせる。
- **vCenter の作り直し:** 作り直した vCenter では、同じ moid が別の対象を指すことがある（1.1）。そのとき詳細画面は、前の対象のイベントやインシデントを混ぜて出す（9 章の 12）。
- **逆引きの索引の移行:** インシデントの写しが多い環境では、移行に時間がかかる可能性がある（件数は測っていない）。
- **アラームの部品の改修:** `useAlarmRequest` は概要とタイムラインの 5 か所で使う（1.2）。9 章の 21 で (a) を選ぶと、既存の画面の自動更新の見え方も変わる。残す挙動を先にテストで固定して、意図しない変化を防ぐ（6.1.1）。
- **要求の数:** 開いたときに 6〜20 本の要求を送る（4.2）。環境が重いときは、一度に読む量が増える。自動更新は 2 本に絞っている。
- **関係の件数:** 1 区分 200 件までで、ホスト・クラスタ・ネットワークの VM は件数が多くなることがある。初版は 200 件の表示と「ほか N 件」にする。
- **クラスタのイベントの見え方:** クラスタの一覧は所属の役割を除くので、クラスタの中の VM・ホストの障害は出ない（6.2）。利用者がクラスタの詳細だけを見て「何も起きていない」と読み違えないよう、区画の説明で伝える。
- **VM のメトリクス:** VM の値は負荷の高いホストの上位 5 VM だけなので、多くの VM でグラフが空になる（6.4）。利用者が「収集の不具合」と読み違えないよう、文言で説明する。
- **名前の補いをしない影響:** moid の無い古いイベントは、詳細画面にもタイムラインへのリンクにも出ない（9 章の 20）。

## 14. 確かめていないこと

- PostgreSQL の実行計画（逆引きの索引、`context_key` の `IN`）。実機の vCenter での件数と応答時間。
- moid に実際にコロンや `/` が入る対象の種類（コードの注記で「入り得る」とあるだけである）。
- 名前があって moid の無いイベントが、今の収集でどれだけあるか（9 章の 20 の影響の大きさ）。
- ネットワークの 3 つの型（とくに `OpaqueNetwork`）が、実機の vCenter のイベントの子の表に、どの役割で入るか。
- クラスタのアラームの件数と、event_pattern のアラートがクラスタで実際に発火するか（定義を読んだだけである）。
- ブラウザでの実際の動き。本書の 1 章は、コードを読んで確かめたもので、E2E は動かしていない。
- 帯の応答（`MetricBaselineResponse`）が保存済みのスナップショットの JSON に入るか（6.4 の互換のテストの範囲を決めるため。PR E で確かめる）。
