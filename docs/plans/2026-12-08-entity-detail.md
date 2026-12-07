# 対象（ホスト・VM・データストア）の詳細画面

最終更新: 2026-12-08（計画の初版。未着手）

[障害調査の UX 改善レポート](../reports/ux-troubleshooting/report.md) の未実装の提案 UXP-02 を、計画にします。追跡は [Issue #558](https://github.com/t-m0riyama/vcenter-event-assistant/issues/558)、本体は [Issue #553](https://github.com/t-m0riyama/vcenter-event-assistant/issues/553) です。入口になるのは [Issue #543](https://github.com/t-m0riyama/vcenter-event-assistant/issues/543)（イベント一覧の対象の列）と [Issue #552](https://github.com/t-m0riyama/vcenter-event-assistant/issues/552)（横断検索）です。現在の状態を後から載せる先は [Issue #564](https://github.com/t-m0riyama/vcenter-event-assistant/issues/564)（VM とホストの状態）などです。

本書は [影響範囲マップ](2026-11-23-impact-map.md) と [タイムラインの障害調査の 4 段](2026-12-04-timeline-investigation-steps.md) の書式に倣います。用語は、影響範囲マップの **moid**（vCenter の管理対象を一意に指す ID。`host-10` のような値）と **関係** に合わせます。コードの行番号は、本書を書いた時点の origin/main（ac3aac3c）のものです。

## 進捗

| PR | 内容 | 見積もりの行数 | 状態 |
|---|---|---|---|
| A | 本書 | 約 400 | 計画（本 PR） |
| B | 対象の概要と状態の API、イベントの対象での絞り込み、発火中のアラートの読み取り | 約 450 | 未着手 |
| C | 画面の骨組み（URL、画面の枠、見出し、失敗と空の表示、戻る操作） | 約 500 | 未着手 |
| D | 区画 1（現在のアラームと発火中のアラート、自動更新）と区画 2（直近のイベントと構成変更） | 約 580 | 未着手 |
| E | 区画 3（主なメトリクスの小さなグラフ、平常の帯つき） | 約 450 | 未着手 |
| F | 区画 4（関係する対象と、紐付いている過去のインシデント）。インデックスの移行を含む | 約 550 | 未着手 |
| G | 入口の付け替え（イベント一覧の対象名、タイムラインの見出し。横断検索は #552 の PR で行う） | 約 250 | 未着手 |

見積もりは、テストと文書を含めた差分の概算です。各 PR は単独でマージでき、テストが通る状態にします。移行を含むのは PR F だけです。

## Context

現在、1 つの対象について分かることは、対象で絞ったタイムラインの「絞った対象の影響範囲と変更」（`frontend/src/panels/timeline/TimelinePanel.tsx:1354-1359`）に集まっています。ただし、選んだ期間の中の情報に限られます。その対象が過去にどのインシデントに関わったか、いまアラームが出ているかは、別のタブで調べる必要があります。

レポートの提案は、1 つの対象について、現在のアラームと発火中のアラート、直近のイベントと構成変更、主なメトリクスの小さなグラフ（平常の帯つき）、関係する対象、紐付いている過去のインシデントを 1 画面にまとめることです。データはほぼ集まっています。主な作業は画面と、対象を軸にした読み取りの API の追加です。

本書で「決定」と書くのは、Issue の記録や利用者の決定に残っているものだけです。それ以外は、利用者に決めてもらう案です（9 章）。

- 決定: タブの並び（Issue #545 の決定事項のコメント、2026-12-08）。概要・タイムライン・インシデント・イベント・ログ・グラフ・通知履歴・ダイジェスト・チャット・設定の順です。
- 決定: 本書を先に作ってから実装に進むこと（Issue #553 と #558 のコメント、2026-12-08）。
- レポートの提案（4 章の順序）: UXP-02 は UXP-01（横断検索）と同じ段に置かれ、横断検索を先に作り、検索結果から開く画面として詳細画面を足します。これは提案であり、決定ではありません。
- 未決定: 画面の置き場所、戻り先、入口の対象名の押し先、期間の扱い、対象の種類の範囲、インシデントの探し方、画面写真の扱い（9 章）。

## 1. 前提（コードで確かめたこと）

### 1.1 インベントリの表と影響範囲

- インベントリの対象（`InventoryObject`）は、vCenter と moid の組で一意です（`src/vcenter_event_assistant/db/models.py:147-163`、制約 `uq_inventory_objects_vcenter_moid`）。名前、種別、`first_seen_at`、`removed_at` を持ちます。
- 同期のたびに、見えた対象の名前を更新します（`src/vcenter_event_assistant/services/inventory.py:256-257`）。見えなくなった対象には `removed_at` を付けます（`inventory.py:187-189`）。保持期間を過ぎた `removed_at` の対象は削除します（`inventory.py:528-536`）。
- 関係（`InventoryRelation`、`models.py:166`）は、子・親・種類・有効な期間（`valid_from`、`valid_to`）を持つ変化の履歴です。
- 影響範囲の API `GET /api/inventory/impact` は、`vcenter_id`、`entity_moid`、`at` または `from`/`to` を受け取ります（`src/vcenter_event_assistant/api/routes/inventory.py:37-66`）。
- 種類ごとにたどる関係が決まっています（`src/vcenter_event_assistant/services/inventory_impact.py:46-67`）。たどる結果は 1 区分につき最大 200 件です（`inventory_impact.py:32`）。
- 応答の状態は `ImpactStatus` の 6 種類です（`src/vcenter_event_assistant/api/schemas/inventory.py:11-18`）。判定は `inventory_impact.py:70-91` にあり、対象が無ければ `unknown_target`、消えた後は `absent_at_time` になります。
- 対象が無いときは、種類を最新のイベントから補います（`inventory_impact.py:94-107`）。名前が無いときは moid を名前にします（`inventory_impact.py:351`）。

### 1.2 アラーム

- 現在のアラームは、vCenter ごとのスナップショット（`VCenterAlarmSnapshot`、`models.py:61-75`。`items` は JSON）から読みます。区間は `VCenterAlarmInterval`（`models.py:78`）で、`entity_moid` の索引（`ix_vcenter_alarm_intervals_entity`、`models.py:104`）があります。
- `GET /api/alarms/active` は `vcenter_id` と `entity_moid` を受け取ります。`entity_moid` を付けるときは `vcenter_id` が必要です（`src/vcenter_event_assistant/api/routes/alarms.py:168-177`）。絞り込みはスナップショットの JSON の中で行います（`alarms.py:120-122`）。
- `GET /api/alarms/history` は期間（`from`・`to`）と、任意の `entity_moid` を受け取ります（`alarms.py:278-308`）。区間の履歴に使えます。
- 観測の状態（`disabled`・`pending`・`failed`・`stale`・`ready`）は `VCenterStatus` に出ます（`alarms.py:47-66`、判定は `alarms.py:69`）。詳細画面でも、見出しの近くに出します。

### 1.3 発火中のアラート

- アラートの状態は `AlertState`（`models.py:797-815`）に持ちます。`context_key` は `String(512)` で索引があります（`models.py:808`）。moid の列は無く、キーの形で対象が分かります。
  - `metric_threshold`: `{vcenter_id}:{entity_moid}`（`src/vcenter_event_assistant/services/alerting/alert_eval_common.py:20-22`）。
  - `event_pattern`: `{vcenter_id}:{entity_moid}:{pattern_id}`（`alert_eval_common.py:39-41`）。
  - `event_score`: イベント種別だけで、vCenter も対象も持ちません（`alert_entity_resolution.py` の冒頭の説明）。
- したがって、対象の発火中のアラートは、`state = 'firing'` と、`context_key` の完全一致（metric）と前置き（`{vcenter_id}:{moid}:`、event_pattern）で引けます。前置きの検索は、既存の `services/sql_like.py` の仕組みで、ワイルドカードの文字を逃がします。
- 確かめていない: 前置きの検索が索引を使うかは、PostgreSQL の実行計画を見ていません。
- 対象ごとに発火中のアラートを読む API は、今はありません。通知履歴の `GET /api/alerts/history`（`src/vcenter_event_assistant/api/routes/alerts.py`）も、対象での絞り込みを持ちません。

### 1.4 イベントと対象の絞り込み

- イベント（`EventRecord`、`models.py:295-327`）は `entity_moid`・`entity_name`・`entity_type` の列を持ちます。索引は `ix_events_vcenter_id_entity_moid`（`models.py:301`）です。
- 子表 `EventEntity`（`models.py:329-346`）は、イベントに含まれる対象を役割ごとに持ちます。索引は `ix_event_entities_vcenter_id_entity_moid`（`models.py:333`）です。
- `GET /api/events` は `vcenter_id` で絞れますが、moid では絞れません。条件は `event_type_contains`・`severity_contains`・`message_contains`・`comment_contains`・`min_score`・期間だけです（`src/vcenter_event_assistant/api/routes/events.py:109-120`）。
- タイムラインの対象の絞り込みは、`EventRecord.entity_moid` の列だけで判定しています（`src/vcenter_event_assistant/services/incident_timeline_view.py:1395-1398`）。moid が空のイベントだけ、対象名の完全一致で補います。対象名だけで絞るときは部分一致です（`incident_timeline_view.py:1407`）。
- そこで、詳細画面の「直近のイベント」も同じ規則にします。`GET /api/events` に足す `entity_moid` は、`vcenter_id` と `EventRecord.entity_moid` の完全一致で絞ります。名前による補いは入れません（moid の無い古いイベントは、詳細画面には出ません。これは 9 章で確かめます）。
- 同じ規則を使うので、詳細画面の「直近のイベント」と、そこから開くタイムラインは、同じイベントを出します（受け入れ条件 3）。
- 子表（`EventEntity`）の副次の対象は、この絞り込みに入りません。インシデントの写し（1.7）も、主な対象だけを写すので、規則がそろいます。

### 1.5 構成の差分と構成変更

- 構成の差分は `GET /api/inventory/config-diffs`（`src/vcenter_event_assistant/api/routes/inventory.py:96-127`）で、`vcenter_id`・`entity_moid`・期間を受け取ります。期間は両方そろえる必要があります。
- 構成変更のイベントは、イベントの一覧にそのまま出ます。種別での区別は、確かめていません。

### 1.6 メトリクスと平常の帯

- メトリクスの系列は `GET /api/metrics`（`src/vcenter_event_assistant/api/routes/metrics.py:123-132`）で、`metric_key` と任意の `entity_moid` で引けます。既定の件数は 2000、上限は 10000 です。索引は `ix_metric_samples_vcenter_entity_metric_sampled`（`src/vcenter_event_assistant/db/models.py:474` 付近）です。
- 指標の定義は、種類（`entity_type`）ごとに次のとおりです。
  - ホスト（`HostSystem`）: `host.cpu.usage_pct`・`host.mem.usage_pct`（`src/vcenter_event_assistant/plugins/builtin.py:176-182`）、`host.net.*`・`host.disk.*` の 10 件（`builtin.py:184-198`）、`host.cpu.ready_pct`・`host.mem.state`・`host.disk.max_latency_ms`（`src/vcenter_event_assistant/collectors/vm_perf.py:28-30`、`vm_perf.py:38-40`）。
  - VM（`VirtualMachine`）: `vm.cpu.ready_pct`・`vm.cpu.costop_pct`・`vm.mem.balloon_bytes`・`vm.mem.swapped_bytes`・`vm.disk.latency_ms`（`vm_perf.py:31-36`、`vm_perf.py:41-45`）。**VM の CPU 使用率とメモリ使用率の指標は、定義に見つかりませんでした**（確かめた範囲は指標の定義の一覧だけで、性能カウンタの一覧は見ていません）。
  - データストア（`Datastore`）: `datastore.space.used_pct`・`datastore.space.used_bytes`（`builtin.py:199-214`）。
- 種類に合う指標の一覧は `GET /api/metrics/catalog`（`metrics.py:33-39`）で、各指標に `entity_type` があります。
- 平常の帯は `GET /api/metrics/baseline`（`metrics.py:101-120`）で、`vcenter_id`・`entity_moid`・`metric_key`・期間をすべて必須にしています。期間の上限は `MAX_BAND_SPAN` です。
- **平常の帯の集計は、既定では `host.*` だけです。** 集計の対象は `BASELINE_METRIC_KEYS` で決まり、既定は `host.*` です（`src/vcenter_event_assistant/settings.py:162-168`）。集計の絞り込みは `services/baseline/rollup.py:249-256` にあります。VM とデータストアの指標の帯は、既定の設定では値が無く、帯は空になります（`services/baseline/band.py:38-50` は、系列が無いと空の時間帯を返します）。
- したがって、VM とデータストアで平常の帯を出すには、`BASELINE_METRIC_KEYS` に `vm.*`・`datastore.*` を足す必要があります。集計の負荷が増えるので、利用者に決めてもらいます（9 章）。
- フロントの平常の帯は `useMetricBaselineBand`（`frontend/src/hooks/useMetricBaselineBand.ts:15`）で取得できます。取得に失敗したときは帯なしにする設計なので、詳細画面でも同じにできます。
- グラフの部品 `MetricsChart`（`frontend/src/panels/metrics/MetricsChart.tsx:68`）は、親の制御のための props が多い（`MetricsChart.tsx:38-66`）ため、詳細画面では流用しません。小さな専用の部品を作り、`useMetricBaselineBand` と描画の補助だけを使います（8 章）。

### 1.7 インシデントの写し（moid があるか）

- インシデントの一覧 `GET /api/incidents`（`src/vcenter_event_assistant/api/routes/incidents.py:146-151`）は、`status`・`limit`・`offset` だけを受け取ります。対象では絞れません。
- 紐付けたイベントの写し `IncidentEvent`（`models.py:980-1008`）は、`vcenter_id` と `entity_moid` を持ちます。紐付けるときに `EventRecord.entity_moid` をそのまま写します（`src/vcenter_event_assistant/services/incidents.py:284`）。主な対象だけを写し、副次の対象は写しません。
- 紐付けた通知の写し `IncidentAlert`（`models.py:1010-1036`）は、`vcenter_id` と `entity_moid` を持ちます（どちらも NULL を許します）。写す元は `services/incidents.py:320` です。
- 紐付けたスナップショット `IncidentSnapshot`（`models.py:1037-1053`）は、保存済みのスナップショットの id だけを持ち、moid は持ちません。中身は `IncidentTimelineManualSnapshot.result_payload`（JSON、`models.py:881-905`）にあります。
- 索引の状態: `IncidentEvent` と `IncidentAlert` は `incident_id` の索引だけで、`(vcenter_id, entity_moid)` の索引は無いので、移行で足す必要があります（PR F）。
- まとめると、moid で逆引きできるのは、紐付けたイベントと通知の写しです。スナップショットの中の対象は、JSON を読まないと分からず、索引も効きません。

### 1.8 フロントの現在の入口と部品

- タイムラインの「タイムラインで見る」リンクは `TimelineLink`（`frontend/src/components/TimelineLink.tsx:12`）で、`timelineEntryHash`（`frontend/src/routing/timelineHash.ts:224`）を使います。この関数は起点の時刻（`at`）が必須です。対象だけで開くには、条件の全体を受け取る `buildTimelineHash`（`timelineHash.ts:172`）を使います。`entityMoid` と `vcenterId` を条件に入れて組めます（`timelineHash.ts:34`）。
- メインタブは `frontend/src/routing/appHashRouting.ts:4-14` の `MAIN_TAB_IDS` で決まります。`parseAppHash`（`appHashRouting.ts:50`）は、先頭の区分がタブの id でなければ概要へ戻します。したがって、`#/entity/...` は今のままでは概要になります。
- インシデントの詳細は、タブの下の下位の画面として `#/incidents/<id>` で開きます（`frontend/src/routing/incidentHash.ts:3`、`incidentHash` は `incidentHash.ts:13`、`frontend/src/panels/incidents/IncidentsPanel.tsx:48,71,84`）。この前例があります。
- 一覧の状態は `useListLoad`（`frontend/src/hooks/useListLoad.ts:9,69`）と `ListState` で作ります。API の呼び出しは、読み取りなら `apiGet`、条件が長い問い合わせなら `apiQuery`（`frontend/src/api.ts:446-457`）を使います。
- イベント一覧の対象名は `entity_name` で表示し、行の「タイムライン」リンクを持ちます（`frontend/src/panels/events/EventsPanel.tsx:267-269`）。対象名は、リンクになっていません。
- 対象の影響範囲の部品 `TimelineImpactSection`（`frontend/src/panels/timeline/TimelineImpactSection.tsx:96`）は、`getInventoryImpact`（`frontend/src/api/inventory.ts:13`）を使います。関係する対象の区画は、この部品の表示を参考にします（props は確かめていません）。

### 1.9 権限と画面写真の扱い

- 権限は、ロール（`viewer`・`operator`・`admin`、`src/vcenter_event_assistant/auth/roles.py:9-12`）だけで決まります。対象ごとの権限はありません。したがって、viewer が見られる範囲は、viewer が今の API で見られるものすべてです。
- 新しい読み取りの API は、すべて `RequireViewer` にします。経路の権限の表（`tests/test_route_policy.py:27` の `EXPECTED`）と、そのスナップショットの検査（`test_route_policy.py:202`）を、新しい経路に合わせて更新します。
- **画面写真の扱い。** 既存の決まりは次の 2 つです。
  - 撮るデータはデモです。PR の画面写真は、`scripts/pr_screenshots/run.py` が一時の SQLite でモックモードのサーバーを立てて撮ります（`docs/development/development.md:447`）。シードの vCenter の名前は `screenshot-e2e-vc` で（`src/vcenter_event_assistant/mocks/mock_inventory.py:21`）、デモの名前の例は「デモ: イベントスコア」です（`src/vcenter_event_assistant/dev/screenshot_e2e_seed.py:219`）。開発者向けの文書には「名前はすべてデモと分かるものです」と書かれています（`development.md:455`）。
  - `--publish` は、撮った PNG を `origin` の `screenshots/<名前>` ブランチに push し、PR に貼る画像の Markdown を出します（`development.md:451`、`scripts/pr_screenshots/run.py:19`）。つまり、画像は PR から見えるリポジトリに置かれます。
- したがって、詳細画面の PR の画像も、デモのシードで撮ります。実環境の vCenter 名や、実在のホスト名を含む画面は、PR の画像に出しません。これは既存の運用を当てはめた案です（規則として明記された文書は見つけていません。9 章の 9）。
- 匿名化: LLM に送る前の匿名化は、外部 LLM に送るペイロードだけが対象です（`docs/development/development.md:374`）。詳細画面は LLM を呼ばないので、規則は変わりません。詳細画面から LLM に説明を求める操作（UXP-06）は、Issue #555 の決定（送る項目、生成した文はブラウザの sessionStorage に保存しサーバーには保存しない）に従います。

### 1.10 確かめていないこと

- Issue #558 の本文とコメント、Issue #553 のコメントは読みました。#558 のコメントには、画面写真の匿名化の決まりは書かれていません。
- Issue #561 の本文は、冒頭だけ読みました。Issue #564 は冒頭と末尾を読みました。
- 実機の vCenter での件数と応答の時間は測っていません（レポートの 5 章と同じ限界です）。
- PostgreSQL の実行計画（逆引きの索引、発火中のアラートの前置きの検索）は確かめていません。
- VM の CPU・メモリの使用率の指標が、性能カウンタの中に無いかどうかは確かめていません。
- タイムラインの URL（`buildTimelineHash`）で対象だけを指定したときに、タイムラインの画面が同じ対象を絞って読むことは、E2E で確かめていません（PR G で確かめます）。
- `TimelineImpactSection` の props を、詳細画面の区画に流用できるかは確かめていません。

## 2. 画面の置き場所

3 つの案を比べます。推すのは B2 です。

| 案 | 内容 | 利点 | 欠点 |
|---|---|---|---|
| A | 新しいメインタブ「対象」を足す | 入口が常に見える | 決定済みの 10 タブの並び（Issue #545）が変わります。1366px で、すべてのタブを「…」を開かずに押せるという #545 の受け入れ条件を崩します。対象の一覧が無い画面をタブにすると、役割が合いません |
| B1 | 呼び出し元のタブの下の下位の画面（`#/events/entity/...`） | インシデントの前例と同じ形で、タブの並びは変わりません | 入口がイベント・タイムライン・横断検索で違い、同じ画面がタブの数だけ経路を持ちます。タイムラインの `#/timeline?...` の形とも衝突しやすくなります |
| B2 | トップレベルの `#/entity/<vcenter_id>/<moid>` の画面（タブを選ばない） | 入口が 1 つで、どの経路からも同じ URL です。タブの並びは変わりません | `parseAppHash` の変更が要ります（`appHashRouting.ts:50`）。タブの強調が無い画面になります。戻り先を決める必要があります |
| C | タイムラインの「絞った対象の影響範囲と変更」の区画を広げる | 既存の部品を使えます | タイムラインは期間を基準にする画面なので、過去のインシデントや現在のアラームは期間の外になります。タイムラインは長くなります（UXT-03・UXT-05 は、逆に長さを減らす提案です） |

推すのは B2 です。理由は次のとおりです。

- 入口が 3 つ（イベント一覧、タイムライン、横断検索）あり、どれも同じ URL で開けることが、Issue #553 の受け入れ条件 1 と 2 に合います。
- タブを増やさないので、決定済みの並び（#545）を変えません。
- インシデントの詳細（`#/incidents/<id>`）と違い、対象はどのタブからも開きます。タブの下に置くと、どのタブの下かで URL が変わります。

B2 の実装の形は次のとおりです。`parseAppHash` で `entity` の区分を認めますが、`MAIN_TAB_IDS` には入れません。`App.tsx` は、解析の結果が対象の画面のときに、タブの代わりに詳細画面を表示します（`App.tsx:219` の `mainTabs` は変えません）。読み込みは、他のパネルと同じく遅延読み込みにします（`App.tsx` の `lazy` の書き方に倣います）。

戻り先は、利用者に決めてもらいます（9 章の 2）。推す案は、履歴に戻る、履歴が無いときは概要に戻る、です。

## 3. URL の形

- 形: `#/entity/<vcenter_id>/<moid>`。moid は `encodeURIComponent` で囲みます。期間は `?range=1h|24h|7d` のように、クエリで持ちます（タイムラインの `range=` と同じ名前にします）。
- vCenter の ID を含める理由: moid は vCenter ごとに一意で、vCenter をまたぐと重なります（`InventoryObject` の一意の制約、`models.py:147-163`）。アラートの解決でも、vCenter を含むキーを使っています。
- 共有: 同じ vCenter ID と moid で、同じ対象が開きます。期間は `range` で持ちます。`fixed`（from・to）は、最初の版では作りません（rolling だけ）。
- 名前は URL に入れません。名前は変わります（`inventory.py:256-257` で、見えた名前に更新されます）。名前は応答から表示します。
- 種類は、moid の接頭辞に頼らず、`InventoryObject.entity_type` から決めます。無いときは最新のイベントの種別です（`inventory_impact.py:94-107` の方法）。
- 対象が消えたとき（`absent_at_time`・`unknown_target`）: 画面は、現在の一覧にないことを見出しに書きます。履歴（イベント、アラートの区間、インシデントの写し）は、残っているものを見せます。`removed_at` を見出しに出します。保持期間を過ぎて `InventoryObject` が消えた後は、イベントの `entity_name` を最後の名前として使います（`EventRecord.entity_name`、`models.py:305` 付近）。
- 名前が変わった後も、moid の URL は同じ対象を開きます。古い名前で作った共有 URL も、そのまま開けます。
- moid だけがあり名前が無いときは、moid を名前として表示します。入口が moid を持たないとき（イベントの `entity_moid` が NULL）は、詳細画面への入口を出しません。

## 4. 画面の構成

上から次の順に並べます。見出しの下の区画は、それぞれ別に読み込み、別に失敗します。

| 区画 | 内容 | 使う既存の API・部品 | 新しく要るもの |
|---|---|---|---|
| 見出し | 名前、種類、vCenter 名、moid、状態（記録の状態、最後の同期、消えた時刻） | `GET /api/inventory/impact`（`at` を今にして、`target`・`status`・`last_success_at`）。vCenter 名は `GET /api/vcenters` | 見出し用の概要（B）。件数（発火中のアラート、紐付くインシデント）を 1 回で返す |
| 現在のアラームと発火中のアラート | 赤・黄の現在のアラーム、発火中のアラート（ルール名、重大度、発火の時刻） | `GET /api/alarms/active`（`vcenter_id`・`entity_moid`、`alarms.py:168`）、`GET /api/alarms/history` | 発火中のアラートの読み取り（B） |
| 直近のイベントと構成変更 | 期間内のイベント（重大度、種別、時刻、メッセージ）、構成の差分 | イベント一覧の列の部品（`EventsPanel`）、`GET /api/inventory/config-diffs` | `GET /api/events` の `entity_moid`（B） |
| 主なメトリクス | 種類に合う指標の小さなグラフ（3 つまで）と、平常の帯 | `GET /api/metrics`（`entity_moid` つき）、`GET /api/metrics/baseline`、`GET /api/metrics/catalog`、`useMetricBaselineBand` | 小さなグラフの部品（E） |
| 関係する対象 | ホストの場合は VM・データストア、VM の場合はホストとデータストア、データストアの場合はホストと VM（1 区分 200 件まで） | `GET /api/inventory/impact`（`groups`）。表示は `TimelineImpactSection` を参考にする | 表示の部品（F） |
| 紐付いている過去のインシデント | この対象を写したイベント・通知を持つインシデントの一覧（件名、状態、開始、更新） | 一覧の表示は `ListState` と `useListLoad` | 逆引きの API と索引（F）。6 章 |
| 現在の状態（後から載せる枠） | 例: スナップショットの数、VM Tools の状態、起動時刻（Issue #564） | 枠の仕組みだけ（4.1） | 区画ごとの API（#564 の PR で足す） |

### 4.1 後から区画を足せる構成

- 区画は「見出し」「読み込みの API」「表示の部品」の組として、1 つの一覧で定義します。区画の追加は、その一覧に 1 行を足すことで済むようにします。
- 区画が失敗しても、ほかの区画は表示を続けます（アラームが無効な環境でも、イベントは出します）。
- 区画の状態は、読み込み中・成功・失敗・空の 4 つを持ちます。読み込み中は「読み込み中」、失敗は理由と「再試行」を出します。空は読み込んだ後にだけ「ありません」と出します（取得の前に「0 件」と出しません。`useListLoad` の規則と同じです。`frontend/src/hooks/useListLoad.ts:9-12`）。
- Issue #564 の状態は、区画の中で「未収集」と出せる形にします。値が無いときに、0 や空を出しません。

## 5. API の設計

### 5.1 1 つにまとめるか、区画ごとに分けるか

推すのは、区画ごとに分けることです。理由は次のとおりです。

- 区画ごとに失敗を分けられます。アラームは「無効」、メトリクスは「保存されていない」など、区画で状態が違います。1 つにまとめると、1 区画の失敗が画面全体の失敗になります。
- 既存の API（`/alarms/active`、`/metrics`、`/inventory/impact`、`/events`）を、そのまま使えます。
- 区画ごとに応答の時間が違います（メトリクスの読み取りは重い）。区画ごとに読めば、軽いものから表示できます。

ただし、見出しの概要だけは 1 回で読みます。見出しは、どの区画の状態にも依らないからです。

### 5.2 追加する API（案）

| 経路 | 役割 | 権限 | 備考 |
|---|---|---|---|
| `GET /api/entities/summary?vcenter_id=&moid=` | 見出し。識別（名前、種類、vCenter 名）、`ImpactStatus`、最後の同期、件数（発火中のアラート、紐付くインシデント） | viewer | 新規。`inventory_impact.py` の対象の解決を流用します |
| `GET /api/entities/alerts?vcenter_id=&moid=` | 発火中のアラート | viewer | 新規。`context_key` の完全一致と前置き（1.3） |
| `GET /api/entities/incidents?vcenter_id=&moid=&limit=&offset=` | 紐付いている過去のインシデント | viewer | 新規。6 章。`limit` は 1〜200（既存の一覧と同じ） |
| `GET /api/events?...&entity_moid=`（既存に足す） | 直近のイベント | viewer | `vcenter_id` が必要です。規則は 1.4 のとおり、`EventRecord.entity_moid` の完全一致です |

既存の API はそのまま使います: `GET /api/alarms/active`、`GET /api/alarms/history`、`GET /api/inventory/impact`、`GET /api/inventory/config-diffs`、`GET /api/metrics`、`GET /api/metrics/baseline`、`GET /api/metrics/catalog`、`GET /api/vcenters`。

- 経路は、対象をパスではなくクエリで渡します。moid に `/` が入らないことを保証できないためです（`host-10`、`vm-123`、`datastore-45`、`group-d1` の形を見ましたが、全種類の形は確かめていません）。
- `entity_moid` の長さの上限は、既存の検査に合わせて 256 文字です（`src/vcenter_event_assistant/api/routes/inventory.py:44`）。
- 新しい経路は、`tests/test_route_policy.py` の表に足します（1.9）。

### 5.3 応答の形（概要の例）

`GET /api/entities/summary` は、次の形を返す案です。

- `target`: `moid`、`entity_type`、`name`、`vcenter_id`、`vcenter_name`、`removed_at`（無ければ null）
- `status`: `ImpactStatus` の 6 種類のどれか（`inventory.py:11-18`）
- `last_success_at`、`recorded_since`
- `counts`: `firing_alerts`、`incidents`、`active_alarms`（アラームの区画が無効のときは null）
- `state`: 空のオブジェクト（Issue #564 の枠。今は値を入れません）

### 5.4 POST の問い合わせ（`apiQuery` の扱い）

- 詳細画面が使う API は、すべて GET です。したがって、この画面では `apiQuery` を使いません。読み取りには `apiGet` を使います。
- ただし、区画が既存の POST の問い合わせを再利用するときは、必ず `apiQuery` を使います（frontend.md の規則。`frontend/src/api.ts:446-457`）。例は `POST /api/incident-timeline/view`（`src/vcenter_event_assistant/api/routes/incident_timeline.py:175`）と `POST /api/incident-timeline/alarm-clues`（`incident_timeline.py:186`）です。詳細画面の初版は、この 2 つを使いません。
- 通信断の文言は、読み取りだけなので「時間をおいて再度」で構いません（frontend.md の「通信断の文言」）。

## 6. 紐付いている過去のインシデントの引き方

### 6.1 今の写しで分かること

- `IncidentEvent.entity_moid` で、紐付けたイベントの主な対象を引けます。
- `IncidentAlert.entity_moid` と `vcenter_id` で、紐付けた通知の対象を引けます。
- `IncidentSnapshot` は moid を持ちません。手動のスナップショットの中の対象は、JSON を読まないと分かりません。

### 6.2 必要な変更

- 索引: `incident_events(vcenter_id, entity_moid)` と `incident_alerts(vcenter_id, entity_moid)` を足します。SQLite と PostgreSQL の両方で、移行を通します。移行の書き方は既存の移行に倣います（場所と書き方は、PR F の実装のときに確かめます）。
- 逆引き: 2 つの写しを、`incident_id` ごとにまとめ、インシデントの件名と状態を結びます。並びは、インシデントの更新が新しい順で、同じなら `incident_id` の順です。上限は 200 件で、総数も返します。
- 権限: 読み取りだけなので viewer です。

### 6.3 スナップショットの中の対象（決めること）

- 案 (a): 初版は、イベントと通知の写しだけで引きます。画面に「保存したスナップショットの中の対象は、ここには出ません」と書きます。移行は要りません。
- 案 (b): 紐付けのときに、スナップショットの対象の moid の一覧を新しい列（JSON）に保存します。既存の行は、結果の JSON から後から埋めます。件数が多いと重いので、移行の中では埋めず、別の作業にします。

推すのは (a) です。(b) は、写しの形を変えるので、インシデントの保持期間と写しの方針に関わります。利用者に決めてもらいます（9 章の 6）。

### 6.4 表示

- 件名、状態（open・monitoring・resolved）、開始、最終の更新、この対象の一致の数（イベントと通知）を出します。
- 行は `#/incidents/<id>` に入ります（既存の `incidentHash`、`frontend/src/routing/incidentHash.ts:13`）。
- 0 件のときは、「紐付いたイベントと通知の中に、この対象はありません」と書きます。

## 7. 入口

- イベント一覧（`EventsPanel.tsx:267-269`）: 対象名を、詳細画面へのリンクにします。行の「タイムライン」リンクは残します。対象名が無い行と、moid の無い行は「—」にします（Issue #543 の受け入れ条件）。
- タイムライン: 「絞った対象の影響範囲と変更」の見出し（`TimelinePanel.tsx:1354`）の近くに、「対象の詳細を開く」リンクを置きます。vCenter と moid が両方そろっているときだけ出します。
- 横断検索（#552）: 検索の結果から、詳細画面を開けるようにします。#552 の PR で、`entityDetailHash` を使います。本書の PR では、横断検索を扱いません。
- 関数: 入口は 1 つの関数で作ります。`frontend/src/routing/entityHash.ts` に、`entityDetailHash({ vcenterId, moid, range? })` を置きます（`incidentHash.ts` と同じ形です）。

### 7.1 対象名の押し先（利用者に決めてもらう）

Issue #543 の本文は、対象名を「タイムラインを開くリンク」にする予定を書いています（#543 の受け入れ条件 2）。詳細画面ができたときに、対象名の押し先を決める必要があります。

- 案 (a): 対象名は詳細画面にし、行の「タイムライン」は今のまま残します。推す案です。詳細画面の中の「タイムラインで見る」から、対象で絞ったタイムラインへ行けます（受け入れ条件 3）。
- 案 (b): 対象名はタイムラインにし、詳細画面へは行の操作ボタンから行きます。#543 の本文のとおりです。

## 8. 状態の設計

### 8.1 選択と URL

- 開いている対象は、URL のハッシュだけで決めます。グローバルな状態は増やしません。
- 期間は `range` のクエリで持ちます（`1h`・`24h`・`7d`、既定は `24h`）。タイムラインと同じ rolling の考え方にします。共有した URL は、開いた時点の直近の期間を見せます。
- 区画の開閉（イベントや構成の差分を開く）は、URL に入れません。

### 8.2 自動更新

- 自動更新は、アラームとアラートの区画だけにします。既定の間隔は利用者に決めてもらいます（9 章の 8）。UXT-06 の自動更新の決定と揃えます（UXT-06 の決定は確かめていません）。
- 自動更新は、表示を残したまま取り直します（`useListLoad` の `background` の考え方）。
- タブを隠しているとき、または区画が無効のときは止めます。既存の `frontend/src/hooks/useIntervalWhenEnabled.ts` を使います。

### 8.3 読み込みと失敗

- 区画ごとに、読み込み中・成功・失敗・空を持ちます。失敗は区画の中に理由と「再試行」を出します。画面の上の帯は使いません（`docs/development/frontend.md` の「一覧の状態」）。
- 一覧（直近のイベント、インシデント）は `useListLoad` と `ListState` を使います。条件の文字列 `key` は、対象と期間で作ります。
- 同じ条件で古い応答が後から届いても、新しい条件の表示を上書きしないようにします（`useListLoad` の規則）。
- 読み取りだけなので、通信断の文言は「時間をおいて再度」で構いません（`docs/development/frontend.md` の「通信断の文言」）。

### 8.4 空の表示

- 対象が無いとき（`unknown_target`）: 「この対象は、記録に見つかりません」と書き、履歴の区画を出します。
- 記録が無いとき（`not_recorded`）: 「この期間は、構成の記録がありません」と書きます。
- 区画が無効のとき（アラームの収集が無効）: 区画の中で「この環境では、アラームを収集していません」と書きます。
- 指標の帯が無いとき（`BASELINE_METRIC_KEYS` の対象外）: 「この指標は、平常の帯を集計していません」と書きます。

### 8.5 グラフの帯

- 平常の帯の時刻は、API が返す時刻をそのまま使います（UTC の正時に丸めません）。
- 値の無い時間帯は、無いまま描きます。区間の終わりには、値の無い点を置いて切ります（frontend.md の「時系列のグラフに行を重ねる」）。
- 空のデータ（生データの保持期間より古い期間）でも、帯は取りに行きます。

## 9. 利用者に決めてもらうこと

| 番号 | 決めること | 選択肢 | 推す案 |
|---|---|---|---|
| 1 | 画面の置き場所 | A（新しいタブ）、B1（タブの下）、B2（トップレベル）、C（タイムラインの区画） | B2（2 章） |
| 2 | 戻り先 | 履歴で戻る、概要に戻る | 履歴で戻る。履歴が無いときは概要 |
| 3 | 対象名の押し先（#543） | 詳細画面、タイムライン | 詳細画面（7.1） |
| 4 | 期間の扱い | rolling のみ、固定の期間も持つ | rolling のみ（1h・24h・7d） |
| 5 | 対象の種類 | ホスト・VM・データストアの 3 種、クラスタとネットワークも含める | 3 種。影響範囲の種類の表（`inventory_impact.py:46-67`）は、クラスタとネットワークも持つので、後続で足せます |
| 6 | スナップショットの中の対象 | (a) 写しだけで引く、(b) 紐付けのときに moid を保存する | (a)（6.3） |
| 7 | 消えた対象の表示 | 履歴を見せる、履歴も隠す | 履歴を見せ、「現在の一覧にない」と書く |
| 8 | 自動更新の間隔 | 利用者の選択、固定 | UXT-06 の決定に合わせる（未確認） |
| 9 | 画面写真と、VM・データストアの平常の帯 | (a) 写真はデモのシードで撮る、実名の画面は PR に載せない。(b) 平常の帯の集計に `vm.*`・`datastore.*` を足す、足さない | (a) は 1.9 の既存の運用。(b) は、集計の負荷が増えるので、実環境の件数を見てから決める。初版は `host.*` の帯だけにし、VM とデータストアの区画では「この指標は、平常の帯を集計していません」と出す |

## 10. PR の分け方

### PR A: 本書

- 本書を足します。
- 他の計画書の進捗は変えません。本書は独立の計画です。

### PR B: API

- 経路: `GET /api/entities/summary`、`GET /api/entities/alerts`、`GET /api/events` の `entity_moid`。
- 発火中のアラートの読み取り: `context_key` の完全一致（metric）と前置き（event_pattern）。前置きは `services/sql_like.py` の仕組みで、ワイルドカードの文字を逃がします。
- イベントの `entity_moid` の絞り込みは、タイムラインと同じ規則（`EventRecord.entity_moid` の完全一致、1.4）にします。
- テスト:
  - 対象の状態（`ok`・`stale`・`absent_at_time`・`unknown_target`・`not_recorded`・`unsupported_type`）の応答。既存の `tests/test_inventory_api.py` の書き方に倣います。
  - 発火中のアラートは `firing` だけを返し、`resolved` は返しません。metric と event_pattern の両方を確かめます。`event_score` は対象に出ません。
  - 前置きの検索で、ほかの対象を含めません（moid が前置きだけ同じもの、例: `host-1` と `host-10`）。
  - `entity_moid` の絞り込みは、`vcenter_id` が無いと 422 になります。
  - イベントの絞り込みが、タイムラインの `entity_moid` の結果と同じイベントを返すこと（同じ fixture で比べます）。
  - 権限: viewer で 200、匿名で 401（`tests/test_route_policy.py` の表を更新します）。
  - SQLite と PostgreSQL の両方で（既存の方言のテストの書き方に倣います）。
- CI: テスト名に `entity` を含め、PostgreSQL の step（`.github/workflows/ci.yml`）の `-k` の選択に入るかを確かめます。
- 文書: `docs/development/backend.md`、CHANGELOG。

### PR C: 画面の骨組み

- `parseAppHash` の変更（`entity` の区分を認める）、`entityHash.ts`、`App.tsx` での表示の切り替え（遅延読み込み）。
- 見出しの区画（`summary` の API を使う）、戻り先、失敗と空の表示。
- テスト:
  - `appHashRouting` の解析: `#/entity/<id>/<moid>` が対象の画面になり、タブは変わりません（`MAIN_TAB_IDS` に入りません）。不正な ID は概要に戻ります。
  - `entityHash`: moid の `encodeURIComponent` と、往復で同じ値に戻ること。
  - 見出しの状態の表示（読み込み中、失敗、消えた対象）。
- E2E: `frontend/e2e/entity-detail.spec.ts` を新規に作ります。`timeline-navigation.spec.ts` の書き方に倣います。

### PR D: 区画 1 と区画 2

- 区画 1（現在のアラームと発火中のアラート）と、自動更新（8.2）。
- 区画 2（直近のイベントと構成変更）。`ListState` と `useListLoad` を使い、`key` は対象と期間で作ります。構成の差分（`/api/inventory/config-diffs`）の表示も含めます（期間は両方そろえます。1.5）。
- テスト:
  - 自動更新で表示を残すこと、区画が無効のときの文言、失敗の再試行。
  - 一覧の状態の 3 つの規則（古い応答を捨てる、失敗で同じ条件の一覧を残す、ページの補正）は、既存の `useListLoad.test.ts` で確かめられているので、ここでは表示だけを見ます。

### PR E: 区画 3（主なメトリクス）

- 小さなグラフの部品を新しく作ります。`MetricsChart` は使いません（1.6）。平常の帯は `useMetricBaselineBand` を使います。
- 指標は、`metrics/catalog` の `entity_type` で選びます。既定は次のとおりです。
  - ホスト: `host.cpu.usage_pct`・`host.mem.usage_pct`（平常の帯あり）。
  - VM: `vm.cpu.ready_pct`・`vm.mem.balloon_bytes`（平常の帯は既定では無し）。VM の使用率の指標は、定義が見つからなかったので、ここでは使いません（1.6）。
  - データストア: `datastore.space.used_pct`（平常の帯は既定では無し）。
- 帯が無い指標は、「この指標は、平常の帯を集計していません」と出します（8.4）。
- テスト: 平常の帯の時刻は API の値をそのまま使うこと、値の無い時間帯は無いまま描くこと、空のデータでも帯を取りに行くこと（frontend.md の規則）。

### PR F: 区画 4（関係する対象と過去のインシデント）

- 関係する対象: `groups` の表示（`TimelineImpactSection` の部品を参考にし、流用できるかを確かめます）。
- 過去のインシデント: 逆引きの API（`GET /api/entities/incidents`）と、移行（索引）。
- 移行のテスト: SQLite と PostgreSQL の両方で、索引が作られ、閉じた後に開き直せること（影響範囲マップの PR B と同じ書き方）。
- CI: PostgreSQL の移行の step に、この移行のテストを足します。
- テスト: 写しが無いとき、0 件の文言、件名と状態の表示、一覧の上限 200 件。

### PR G: 入口の付け替え

- イベント一覧の対象名（`EventsPanel.tsx:267`）、タイムラインの見出しの近くのリンク（`TimelinePanel.tsx:1354`）。
- 7.1 の決定に従います。
- 横断検索（#552）は、その PR で `entityDetailHash` を使います。本 PR には含めません。
- テスト: 対象名の押し先、moid の無い行で詳細への入口が出ないこと、詳細から「タイムラインで見る」で対象の絞り込みが入ること。

## 11. テストと E2E、画面の計測

- バックエンド: 上の PR ごとのテスト。権限の表（`tests/test_route_policy.py`）は PR B で更新します。
- フロントエンド: vitest（`routing`、区画の表示、`entityDetailHash`）。E2E は `frontend/e2e/entity-detail.spec.ts` にまとめ、次を確かめます。
  - 入口から開くこと（イベント一覧の対象名、タイムラインの見出し）。
  - URL を新しいタブで開くと、同じ対象が開くこと。
  - 戻る操作。
  - 区画が 1 つ失敗しても、ほかは表示されること（テスト用の API の失敗を作ります）。
- 画面の計測（画面を変える PR ごと）: 明暗の両方と、次の 4 つの横幅で、変更前後を比べます。横幅は 1440・1024・768・390px です。これは、2026-12-06 に利用者が出した計測の指示（利用者のメモ style-change-layout-check）に従います。
  - 操作部品の大きさ（44px 以上。`frontend/src/styles/touchTarget.test.ts`）。
  - ボタンの寸法、入れ物からのはみ出し、ページの横スクロールと、その原因の要素。計測の雛形は `scripts/pr_screenshots/scenarios/button_variants.mjs` を参考にします。
  - 文字と地の色の対比（色を変えたときだけ）。
- PR の画像: `scripts/pr_screenshots/run.py` で、デモのシードを使って撮ります（9 章の 9）。
- 利用者向けの文書: `docs/userguide/`（対象の詳細画面の節）、`docs/development/frontend.md`（区画の追加の手順）、`docs/features/features_list.md`、CHANGELOG。

## 12. 範囲外

- 詳細画面からの書き込み（アラームの確認、インシデントへの紐付け）は、後続にします。初版は読み取りだけです。
- 対象の関係の図（グラフの絵）。
- LLM による対象の説明（UXP-04、UXP-06）。UXP-06 は、Issue #555 の決定（送る項目、sessionStorage に保存）に従います。
- 対象ごとの権限（現在はロールだけです）。
- クラスタとネットワークの詳細（9 章の 5）。
- 現在の状態の収集（Issue #564 の VM とホストの状態、#562 のストレージのパスと LUN、#565 の時刻ずれと期限）。詳細画面の枠（4.1）は用意しますが、値の収集は各 Issue の PR で行います。
- スマートフォンの対応（重視しない方針です）。

## 13. リスク

- 逆引きの索引の追加は、インシデントの件数が多い環境で移行に時間がかかる可能性があります（件数は測っていません）。
- 発火中のアラートの前置きの検索は、`context_key` の索引が前置きで効くかを、PostgreSQL で確かめる必要があります（1.3）。
- `inventory/impact` の応答は、1 区分 200 件までですが、ホストの VM は件数が多くなることがあります。初版は 200 件の表示にし、続きは後で決めます。
- 区画ごとに読むと、1 つの画面で API の要求が 5〜6 本になります。環境が重いときは、一度に読む量が増えます。取得は、画面を開いたときと自動更新だけにします。
- 平常の帯の既定は `host.*` だけです（1.6）。VM とデータストアの帯を出すには、集計の対象を増やす必要があり、その負荷は実環境で測っていません。
- 「タイムラインで見る」の URL を対象だけで組むと、期間が既定と違う場合があります。既存のタイムラインの規則（期間は rolling の既定）に合わせます。

## 14. 確かめられなかったこと

- Issue #561 の本文は冒頭だけ、Issue #564 は冒頭と末尾だけを読みました。#558 と #553 の本文とコメントは読めました。
- 実機の vCenter での件数、応答時間、索引の効き（PostgreSQL の実行計画）。
- `TimelineImpactSection` の props を、詳細画面の区画に流用できるかどうか。
- VM の CPU・メモリの使用率の指標が、性能カウンタの中に無いかどうか（1.6）。
- タイムラインの URL（`buildTimelineHash`）で対象だけを指定したときの、実際の読み込み（PR G で確かめます）。
- 既定の収集で、VM とデータストアの指標が実際に保存されているかどうか（指標の定義は見ましたが、収集の有効・無効は確かめていません）。
- Issue #545 の決定に従ってタブを並べ替える PR が、いつ入るか。本書は並びの決定を前提にします。現在の並びは `App.tsx:222-300` で、決定の前のままです。
