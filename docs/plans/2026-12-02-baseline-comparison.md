# 平常時との比較

最終更新: 2026-12-02（Issue #439 で、イベントの収集だけが失敗した時間帯の扱いを 2・3・6・7 章に追記）

[障害調査を楽にする機能 10 案](2026-11-22-troubleshooting-ideas.md)（以下「10 案」）の「案 6」にあたる。イベント種別の件数・ホストのメトリクス・エラーログの件数を 1 時間単位で集計して長く残し、同じ曜日・同じ時間帯の過去と比べて、平常から外れているものをタイムラインとグラフで目立たせる。

本書では、vCenter の管理対象を一意に指す ID（`host-10` のような値）を **moid** と呼ぶ。`DIGEST_DISPLAY_TIMEZONE` での正時（1 時間の始まり）から 1 時間を **時間帯** と呼び、過去の同じ曜日・同じ時間帯の値から作る範囲を **平常の帯** と呼ぶ。コードの場所はバックエンドを `src/vcenter_event_assistant/` から書く。行番号は、本書を書いた時点の main（293a62d）のものである。

## 進捗

| PR | 内容 | 状態 |
|---|---|---|
| A | 本書、10 案の更新 | マージ済み [PR #436](https://github.com/t-m0riyama/vcenter-event-assistant/pull/436) |
| B | 集計の表、移行、集計のジョブ、追いつき、保持、設定、`/api/config`、`.env.example`、テスト | マージ済み [PR #437](https://github.com/t-m0riyama/vcenter-event-assistant/pull/437) |
| C | 平常の判定、タイムラインの `highlights` の項目、調査資料の出力、グラフの帯の API、テスト | マージ済み [PR #438](https://github.com/t-m0riyama/vcenter-event-assistant/pull/438) |
| D | タイムラインのカード、グラフの帯、モックとシード、利用者ガイド・画面写真 | マージ済み [PR #440](https://github.com/t-m0riyama/vcenter-event-assistant/pull/440) |

各 PR は単独でマージでき、テストが通る状態にする。B → C → D の順に進める。

## Context

障害の調査では、「この件数や値は普段どおりなのか」をすぐに判断したい。今は次のとおりで、できない。

- イベント・メトリクス・ログの生データは 7 日で消える（`settings.py:86-105` の `*_retention_days`）。先週より前と比べる材料が残らない。
- 1 時間単位の集計表も、平常時と比べる処理もない。時間で区切った集計は、どれも生データをその場で数えている（`services/sql_time.py`、`api/routes/dashboard.py`、`services/incident_timeline_view.py`）。
- 過去と比べる仕組みとして近いのは、タイムラインの「初めて出たイベント種別」（直前の同じ長さの期間と比べる、`services/incident_timeline_view.py:1375`）と、ログのパターンの初出（案 8）だけである。どちらも「出たか出ないか」しか見ない。

決めたこと（利用者の決定、2026-12-02）:

- **比べる対象**: イベント種別の件数、ホストのメトリクス、エラーログの件数。
- **出す場所**: タイムラインの「調査の手掛かり」と、グラフの平常の帯。ダッシュボードには出さない。
- **平常の範囲**: 既定は直近 4 週の同じ曜日・同じ時間帯。環境変数で変えられるようにする。
- **曜日と時刻の基準**: `DIGEST_DISPLAY_TIMEZONE`。

## 1. 前提（コードで確かめたこと）

### 生データ

- **イベント**（`events`、`db/models.py:295`）: `occurred_at`・`event_type`・`notable_score` などを持つ。索引 `(vcenter_id, occurred_at)` がある。`notable_score` は、スコアの規則を変えると保存済みの行も書き換わる（`services/event_scores.py:28-55`）。タイムラインの「注目」は要求ごとの `min_score` で決まる（`services/incident_timeline_view.py:1256,1271`）。
- **メトリクス**（`metric_samples`、`db/models.py:463`）: 系列は `(vcenter_id, entity_moid, metric_key)` で決まる。NIC・ディスクの系列は `<ホストの moid>:<インスタンス>` の複合 moid を使う（`packages/plugin-api/src/vcenter_event_assistant_plugin_api/limits.py:113`）。既定の間隔は 300 秒（`settings.py:55`）で、各点は 20 秒の実時間サンプルの最新 1 つである（`collectors/host_perf_counters.py:185,219-223`）。
  - ホストの指標（`plugins/builtin.py:128-166`）は `host.cpu.usage_pct`・`host.mem.usage_pct`、NIC の `host.net.*_kbps` と `host.net.*_total`（20 秒間の合計）、ディスクの `host.disk.*_kbps` である。データストアの `datastore.space.*` もある。
- **ログ**（`log_records`、`db/models.py:349`）: 時刻は `effective_at`（`occurred_at` がなければ `collected_at`、`plugins/runtime.py:283`）。重大度の正規化した式に索引がある（`db/models.py:422-435`）。タイムラインの「エラーログ」はエラー以上（`services/incident_timeline_view.py:131-151`）。

### 遅れて届く行

- イベントの最初の取得は 1 日前から取る（`collectors/events.py:72-75`）。止まっていた後は、前回の位置から過去の分をまとめて取る。
- プラグインのコレクタは、過去の時刻の行も書ける（`plugins/runtime.py:247-283`）。
- 3 つの表には、挿入時刻の列がない。どれも自動採番の `id` を持つが、PostgreSQL では採番の順とコミットの順が一致しないので、`id` の到達点では取りこぼす（採番の古い行が後からコミットされる）。
- 生データを書くのは次の 4 か所で、どれも 1 つのトランザクションの中で書く。
  - イベント: `persist_events`（`services/ingestion.py:113`）。組み込みとプラグインの両方が通る。
  - メトリクス: `ingest_metrics_for_vcenter`（`services/ingestion.py:247`）と、プラグインの取り込み（`plugins/runtime.py:248`）。
  - ログ: プラグインの取り込み（`plugins/runtime.py:276`）。

### 時間の区切り

- `services/sql_time.py` は、UTC の epoch 秒で固定幅に区切る式だけを持つ。曜日や地方時の時刻を SQL で取り出す処理はない。
- 地方時を扱うのは、ダイジェストの期間（`services/digest/digest_window.py`、`digest_timezone.py`）だけである。

### 保持とジョブ

- 掃除は `jobs/scheduler.py:129` の `purge_retention` が、1 つのトランザクションで表ごとに行う。PostgreSQL では advisory lock を取る（:133-140）。間隔は `purge_interval_hours`（既定 6）。
- 独立したジョブは、`_job_options_for_interval`（:76-95）で `coalesce`・`max_instances=1` を付けて登録する。アラームのジョブは `next_run_time` で起動時にすぐ動く（:358）。

### タイムラインの手掛かり

- `highlights` の項目は `list | None`（None は判定していない）と、`*_total`・上限の印を持つ（`api/schemas/incident_timeline_view.py:279-294`）。保存したスナップショットは読み込み時に検証し直す（`api/routes/incident_timeline.py:144-150`）。保存できる結果の大きさには上限がある（`MAX_SNAPSHOT_RESULT_BYTES`、:292）。
- 手掛かりは、調査資料の出力（`services/incident_timeline_export.py:314-409`）とフロントの zod スキーマ（`frontend/src/api/schemas/incidentTimelineView.ts:178`）にも出る。
- タイムラインの期間は最大 90 日で（`api/schemas/incident_timeline_view.py:44-45`）、対象で絞り込める。

### グラフ

- `host.*`・`datastore.*` の指標は、系列が 1 本でも、いつも対象ごとに線を引く host モードで描く（`frontend/src/metrics/knownMetricKeys.ts:39-45`、`buildMetricsChartModel.ts:139-157`）。
- グラフのタブは `entity_moid` を送らない（`frontend/src/hooks/useMetricDataFetch.ts:108-113`）。API は受け付ける（`api/routes/metrics.py:102`）。系列の dataKey は整形済みで、moid に戻せない。

## 2. 集計の表と集計のジョブ（PR B）

### 考え方

- 生データから時間帯ごとの集計を作り、生データより長く残す。比べるのは集計どうしにする。
- 時間帯は `DIGEST_DISPLAY_TIMEZONE` の正時にそろえ、その時刻を UTC で `hour_start` に保存する。15 分刻みのオフセット（ネパールの +5:45 など）にも夏時間にも対応できる。夏時間で 30 分だけずれる地域（オーストラリアのロード・ハウ島）は範囲外とする。
- 生データを書くトランザクションの中で、その行が属する時間帯に「数え直しが要る」印を付ける。集計のジョブは印の付いた時間帯だけを数え直す。印はデータと一緒にコミットされるので、コミットの順によらず取りこぼさない。
- 「0 件」と「収集していなかった」を区別する。0 件の時間帯には書き込みがなく印も付かないので、集計行の有無では区別できない。データごとに次の目印を使う。
  - **イベント**: その時間帯に、vCenter からイベントかメトリクスを 1 件以上集めたこと（`hourly_coverage`）。メトリクスは 5 分ごとに必ず届くので、イベントが 0 件の時間帯もこれで「収集していた」と分かる。ただし、メトリクスや別のコレクタのイベントが届いていれば coverage は付くので、イベントのコレクタ（の一部）が失敗した時間帯は、0 件や少ない件数と区別できない（7 章の「イベントの収集だけが失敗した時間帯」）。
  - **ログ**: そのホストのログ（警告未満を含む）が 1 件以上あること。ログは常に流れているので、全件の集計行がない時間帯は「届いていない」とみなす。
  - **メトリクス**: その系列の集計行があること。

### 表

新しい表には、すべて `vcenters` への外部キーを `ondelete="CASCADE"` で付ける。

| 表 | キー | 値 |
|---|---|---|
| `metric_series` | `id`。一意キーは `(vcenter_id, entity_moid, metric_key)` | `entity_type`、`entity_name`（最新）、`name_hour`（名前を取った時間帯。遅れて届いた古い時間帯の名前で上書きしない） |
| `hourly_metric_stats` | `(series_id, hour_start)` | `sample_count`、`value_sum`、`value_min`、`value_max` |
| `hourly_event_counts` | `(vcenter_id, hour_start, event_type)` | `event_count` |
| `hourly_log_counts` | `(vcenter_id, hour_start, host)` | `log_count`（全件）、`warning_count`、`error_count` |
| `hourly_coverage` | `(vcenter_id, hour_start)` | その時間帯に、vCenter からイベントかメトリクスを 1 件以上集めたこと。イベントかメトリクスの時間帯を数え直したときに書く。イベントの収集の成否は表さない（7 章） |
| `baseline_dirty_hours` | `(vcenter_id, source, hour_start)` | `version`（印を付けるたびに 1 増える）、`marked_at`。数え直しが要る時間帯の印 |
| `baseline_rollup_state` | 1 行 | `timezone`（集計に使ったタイムゾーン名）、`started_at` |

- 注目イベントの件数は持たない。スコアは規則を変えると書き換わり、生データが消えた後の集計は直せないため。
- メトリクスは、既定で `host.*` の指標のうち、`entity_type` が `HostSystem` のものだけを集計する。NIC・ディスクの複合 moid も含む。データストアの容量には曜日や時間帯の波がないので入れない。
- `host.net.*_total` は 20 秒間の合計の最新値なので、`value_sum` は 1 時間の合計ではない。比較には `value_max` を使う。
- 対象の名前は、生データが消えた後も表示できるように `metric_series.entity_name` に持つ。
- イベントとメトリクスの時刻は、保存する前に UTC に揃える。SQLite は時刻を UTC に直さずに書くので、UTC 以外のオフセットの時刻を渡すプラグインがあると、印の時間帯と行の位置がずれるため。
- ログは、警告未満の行も `log_count` に数える。その時間帯にホストのログが届いていたかを、集計行の有無で判断するため（3 章）。

### 集計のジョブ

- `rollup_hourly` は 10 分ごとに動く。初回は起動時に動く（`next_run_time`）。動かすのは `scheduler_enabled` と `BASELINE_ENABLED` がどちらも真のときだけ。PostgreSQL では、掃除と同じく advisory lock を取る。
- **印の付け方**: 1 章の 4 か所で、生データを書くのと同じトランザクションの中で、書いた行の `(vcenter_id, source, hour_start)` を `baseline_dirty_hours` に upsert する（`ON CONFLICT DO UPDATE SET version = version + 1, marked_at = 今`）。
  - `DO NOTHING` にはしない。`DO UPDATE` は既存の印の行をロックし `version` を進めるので、集計のジョブは、書き込み中のトランザクションがコミットするまで印を消せず、コミットの後は `version` の違いで新しい書き込みに気づける。
  - デッドロックを避けるため、1 つのトランザクションで複数の時間帯に印を付けるときは、キーの順に並べて upsert する。
  - 印の行は、同じ vCenter・同じ種類の書き込みどうしでだけ取り合う。どの書き込みも短いトランザクションなので、待ちは小さい。
  - 1 つのトランザクションで種類の違う印を付けるとき（プラグインの取り込み）は、まとめて 1 回で付ける。種類ごとに付けると、最初の追いつきのように全部の印をキーの順に付ける処理と、ロックの順が逆になる。
  - `BASELINE_ENABLED=false` の間も印は付ける。止めていた間の時間帯を、再び有効にしたときに数え直すため。印は時間帯ごとに 1 行なので、保持期間の分しか増えない。
- **数え直す時間帯**: 印の付いた時間帯だけ。印ごとに、次の 3 つを 1 つのトランザクションで行う。
  1. 印の `version` を読む。
  2. その時間帯を数え直す（集計行を消して入れ直す）。
  3. `version` が 1 で読んだ値のままのときだけ印を消し（`DELETE ... WHERE version = 読んだ値`）、コミットする。
  - 途中でプロセスが止まっても、トランザクションごと取り消されるので、印は残り、次の回（再起動後を含む）で数え直される。
  - 2 の最中に別の書き込みがコミットしていれば、その書き込みが `version` を進めているので、3 で印は消えず、次の回で数え直される。PostgreSQL では、書き込み中のトランザクションが印の行をロックしているあいだ、3 の `DELETE` はそのコミットを待ち、条件を新しい行で評価し直す。
- **数え直し方**:
  - `(vcenter_id, hour_start)` ごとに、集計行を消してから入れ直す。消えたキーも正しく消すため。
  - 時刻の計算は Python（zoneinfo）で行う。集計そのものは、時間帯ごとに範囲の条件（`ts >= h AND ts < h + 1 時間`）で `GROUP BY` を DB で実行する。SQL に方言ごとの時刻の式が要らず、既存の索引が使える。
  - ログは、`severity_rank_sql` と索引と同じ `lower(trim(severity))` の式で数える。
  - 時間帯ごとにコミットし、SQLite の書き込みを長く握らない。
- **確定**: 生データが掃除で消え始める時間帯は、数え直さない。境界は、データの種類ごとに「今 − 保持日数 + `purge_interval_hours`」とする。境界より古い時間帯の印は、数え直さずに消す。
- **最初の追いつき**: `baseline_rollup_state` がないときは、生データが残っている範囲（既定は 7 日）のすべての時間帯に印を付ける。シードやモックで生データを直接入れたときも、この経路で集計される。作れる過去は最大 1 週なので、比較が働き出すのは運用を始めて約 2 週後になる。このことを利用者ガイドに書く。
- **タイムゾーンの変更**: `baseline_rollup_state.timezone` と比べる。オフセットの 1 時間未満の端数が変わったときは、時間帯の区切りがずれる。集計と印を消し、最初の追いつきからやり直す（ならし期間に戻る）。端数が同じなら、そのまま続ける。

### 設定と保持期間

`DatabaseSettingsMixin`（`settings.py`）の、ほかの `*_retention_days` の隣に置く。

| 環境変数 | 既定 | 意味 |
|---|---|---|
| `BASELINE_ENABLED` | `true` | 集計と判定を行う |
| `BASELINE_WEEKS` | `4` | 平常の帯を作る週の数（2〜13） |
| `BASELINE_RETENTION_DAYS` | `BASELINE_WEEKS × 7 + 30` | 集計を残す日数。`BASELINE_WEEKS × 7 + 7` 以上でなければ起動時にエラーにする |
| `BASELINE_METRIC_KEYS` | `host.*` | 集計する指標。カンマ区切りで、末尾の `*` は前方一致 |

- 掃除は `purge_retention` に足す。`BASELINE_ENABLED=false` でも掃除は続ける。
- 集計の行がなくなった `metric_series` も掃除で消す。PostgreSQL では、数え直し中の系列（行がロックされている）は飛ばす。
- `BASELINE_WEEKS` を後から増やしても、すでに消えた集計は戻らない。利用者ガイドに書く。
- `/api/config`（`api/schemas/config.py`）から `baseline_enabled` と `baseline_weeks` を返し、画面に「直近 N 週」と書けるようにする。

### 量の見積もり

作成時に動いている環境（vCenter 1 台、ホスト 1 台）の DB を、読み取り専用で数えた結果は次のとおりである。

| データ | 生データ | 集計の単位 | 既定の保持（58 日）での集計の行数 |
|---|---|---|---|
| メトリクス | 約 9 日で 32,840 行、系列 18（うちホストの指標 12） | 系列 × 時間帯 | 12 × 24 × 58 ≒ 1.7 万行 |
| イベント | 約 9 日で 44,735 行、37 種別 | 時間帯 × 種別の組（実測で 1 日約 70） | 約 4,000 行 |
| ログ | 約 9 日で 142 万行、ホスト 1 | 時間帯 × ホスト | 約 1,400 行 |

- この環境では、集計の表は生データに比べて無視できる大きさである。
- PR B の実装で、この DB のコピーに移行をかけ、集計のジョブを流した。最初の追いつき（978 の時間帯）は 7.2 秒、2 回目は印がなく 0 秒だった。集計の合計は、同じ範囲の生データの件数（ログ 1,069,845 件、イベント 33,421 件）と一致した。
- 大きな環境では、メトリクスが最も増える。行数は「ホストの系列数 × 24 × 保持日数」で、系列数は NIC とディスク（SAN では LUN ごと）の数で大きく変わる。導入する環境では、`SELECT count(DISTINCT entity_moid || '|' || metric_key) FROM metric_samples WHERE metric_key LIKE 'host.%'` で系列数を数えて見積もる。
  - 既定（300 秒間隔、保持 58 日）では、集計の行数は 7 日分の生メトリクスの行数の約 0.7 倍になる（58 / 7 / 12）。
  - SQLite では、1 行と索引で 250〜350 バイトとして見積もる。
  - 多いときは `BASELINE_METRIC_KEYS` で指標を絞る。

### モック

- モックモードと画面写真のシード（`dev/mock_mode_seed.py`、`dev/screenshot_e2e_seed.py`）では、過去の週の集計行と `hourly_coverage` を直接入れる。入れないと、2 週の間「ならし中」しか出ない。PR B ではモックの集計が動くことまで、平常の判定が出る形のシードは PR D で作る。

### テスト

- 時間帯の区切り: 夏時間（存在しない時刻・2 回ある時刻）、15 分刻みのオフセット、タイムゾーンの変更。
- 4 か所の書き込みで印が付くこと。過去の時刻の行が遅れて届いても数え直されること。数え直しの最中にコミットされた書き込みで印が残り、次の回で数え直されること。数え直しが途中で失敗したとき、印が残ること。消えたキーが入れ直しで消えること。
- 確定の境界より古い時間帯を数え直さないこと。
- `hourly_coverage` の記録。保持と掃除。vCenter を消したときの連鎖削除。
- `BASELINE_RETENTION_DAYS` の検査。ジョブの登録条件。
- PostgreSQL は `VEA_TEST_POSTGRES_URL` を付けて手動で流す。

## 3. 平常の判定と API（PR C）

### 平常の帯の作り方

- 今の期間の値も、過去の週の値も、1 時間単位の集計の表から読む。期間は時間帯の単位に広げる。生データと集計を混ぜると、期間の端の時間帯で比べる範囲がそろわず、生データの保持（7 日）より古い期間も比べられないため。集計のジョブは 10 分ごとなので、今の時間帯の値は最大 10 分ほど遅れる。まだ始まっていない時間帯は除く。
- 比べる時間帯の地方時から k 週（k = 1..`BASELINE_WEEKS`）を引き、タイムゾーンを付け直す。夏時間で存在しない時刻になった週は飛ばし、2 回ある時刻は `fold=0`（1 回目）を使う。夏時間の終わりの日は、今の 2 つの 01:00 の時間帯が、どちらも過去の週の同じ 01:00 と対応する。時間帯の単位に広げた 7 日の期間では、1 週前にずらした範囲が今の期間と 1 時間重なるので、重なる時間帯は過去の値に使わない。
- 使える週の決め方はデータで分ける。
  - **イベント種別**: `hourly_coverage` がある週を使い、その種別の集計行がない週は 0 とする（イベントのコレクタ（の一部）が失敗した週も、0 または少なめの値になる。7 章）。期間全体で比べるとき（24 時間を超える期間）は、今の期間で集計のある時間帯が、その週ですべて集計されていることを求める。一部の時間帯だけ集計された週は合計が小さくなり、「多い」と誤って出るため。種別は vCenter 全体で数えるので、初めて出た種別は 0 の週と比べてよい（ただし `new_event_types` に出るので除く）。
  - **エラーログ**: そのホストの集計行（`log_count` が 1 以上）がある週だけを使う。期間全体で比べるときは、今の期間で集計行のある時間帯（その週と対応の付くものだけ）の数以上に、その週にも集計行がある週を使う。エラーが 0 件でもログが届いていればその週は 0 として使い、ログが届いていない週は使わない。後から足したホストや、ログの収集が止まっていた週を 0 で埋めないため。
  - **メトリクス**: その系列の集計行がある週だけを使う。0 で埋めない。後から足したホストや NIC が、過去 0 の帯と比べられて外れと出たり、欠けた週で帯の最小が 0 に下がって「少ない」を見落としたりしないため。
- 帯は、使えた週の値の最小・中央値・最大と、週の数を持つ。
- 使える週が 2 つ未満なら「ならし中」（`warming_up`）とする。
- **状態の決め方**（`baseline_status`）:
  - `disabled`: `BASELINE_ENABLED=false`。
  - `window_too_long`: 期間が 7 日を超える。
  - `out_of_range`: 期間の最初の時間帯の 2 週前（UTC で 14 日前。地方時でずらすと夏時間で存在しない時刻になることがあるため）が、集計の保持期間（`now - BASELINE_RETENTION_DAYS`）より古い。
  - `warming_up`: 今の期間に集計のある vCenter のどれも、イベント種別の比較に使える週が 2 つ未満（24 時間以内は、時間帯ごとの週の数の最大で見る）。
  - それ以外は `ok`。今の期間に集計が 1 つも無いときも `ok` で、一覧は空になる。
  - 一覧（`unusual_*`）は `ok` のときだけ埋め、ほかの状態では None のままにする。系列やホストごとに週が足りないものは、状態を変えずに一覧から黙って除く。

### 外れの判定

しきい値はコードの定数にする（`services/baseline/judge.py`）。

- **件数（イベント種別・エラーログ）**: 次の 2 つをどちらも満たすとき「平常より多い」とする。
  - 件数が帯の最大を超える。
  - 件数が `max(MIN_COUNT, 2 × 中央値, 中央値 + MIN_DELTA)` 以上である。過去がほとんど 0 の種別で、1 件で騒がないため。`MIN_COUNT = 5`、`MIN_DELTA = 5`。
- 「初めて出たイベント種別」（`new_event_types`）に出ている種別は除き、重複させない。
- まだ終わっていない時間帯は、件数が少なく見えるので、「多い」だけを判定する。
- **メトリクス**: 時間帯の平均（`_total` は最大）を帯と比べる。期間全体で比べるときは、期間の平均（値の合計 ÷ サンプル数の合計。`_total` は最大）を使う。余裕の幅は指標の接尾辞で決め、ほかの接尾辞の指標は判定しない。
  - `_pct`: 帯の最大より 10 ポイント（`PCT_MARGIN`）を超えて大きいとき。
  - `_kbps`: 帯の最大の 2 倍（`KBPS_RATIO`）を超え、かつ 1000 kbps（`KBPS_MIN_DELTA`）以上大きいとき。帯の最小の半分を下回り、かつ 1000 kbps 以上小さいときは「平常より少ない」とする。「少ない」を出すのは `_kbps` だけにする（通信が止まったことを見つけるため）。終わっていない時間帯（集計のジョブの遅れの 10 分を含む）では「少ない」を判定しない。
  - `_total`: 件数と同じ形で、下限を `TOTAL_MIN_COUNT = 10`・`TOTAL_MIN_DELTA = 10` にする。
- 今の期間に値のあるメトリクスの系列が 2000（`MAX_METRIC_SERIES`）を超えたら、メトリクスの判定を省き、`unusual_metrics_omitted` を真にする。24 時間の期間では「系列数 × 25 時間帯 × (週の数 + 1)」行を読むため。過去の週は、今の期間に値のある系列だけを読む。多い環境は `BASELINE_METRIC_KEYS` で絞る。
- 一覧は外れの大きい順（帯の端からの差 ÷ 端の値）に並べ、10 件までにする。`*_total` は打ち切る前の件数。

### タイムラインの期間との関係

- **24 時間以内**: 時間帯ごとに比べ、外れの大きい時間帯を出す。
- **24 時間を超え 7 日以内**: 期間の合計（メトリクスは平均）を、k 週前にずらした同じ期間の値（`BASELINE_WEEKS` 個）と比べる。時間帯ごとの帯は足し合わせない。
- **7 日を超える**: 比べる過去が期間そのものと重なるので判定しない（`window_too_long`）。
- 比べる過去が集計の保持期間より古いときは判定しない（`out_of_range`）。
- **対象で絞った表示**: メトリクスは `entity_moid = X` または `X:` で始まる系列に限る。moid が無く名前だけで絞ったときは、系列の `entity_name` の部分一致（大文字小文字を区別しない）で絞る。エラーログは、タイムラインのエラーログと同じくホスト名で絞る（moid があれば名前の完全一致、無ければ部分一致）。イベント種別は対象を持たないので、「vCenter 全体」と明記して出す。
- **vCenter を選んでいないとき**: vCenter ごとに判定し、各項目に vCenter を入れる。

### タイムラインの API

`highlights`（`api/schemas/incident_timeline_view.py`）に次を足す。どれも既定は None とし、古いスナップショットは「未判定」と表示する。

| 項目 | 内容 |
|---|---|
| `baseline_status` | `ok`・`warming_up`・`disabled`・`window_too_long`・`out_of_range` |
| `baseline_weeks` | 判定に使った週の数の設定値 |
| `unusual_event_types` / `_total` | 種別、vCenter、件数、帯、外れの大きい時間帯 |
| `unusual_metrics` / `_total` | vCenter、moid、`entity_name`、指標、値、帯、向き（多い・少ない）、時間帯 |
| `unusual_metrics_omitted` | 系列が多すぎて、メトリクスの判定を省いたか |
| `unusual_log_hosts` / `_total` | vCenter、ホスト、エラー件数、帯、時間帯 |

- 一覧の件数には上限を付け、保存できる結果の大きさを超えないようにする。
- 組み立ては `services/incident_timeline_view.py` から、新しく作る `services/baseline/` を呼ぶ。
- 調査資料の出力（`services/incident_timeline_export.py`）と、フロントの zod スキーマにも足す。

### グラフの帯の API

- `GET /api/metrics/baseline?vcenter_id=&entity_moid=&metric_key=&from=&to=`。`vcenter_id` と `entity_moid` は必須にする（moid は vCenter をまたぐと一意でないため）。
- 期間の時間帯ごとに `{hour_start, low, median, high, weeks}` を返す。帯を作れない時間帯は含めない。時間帯の値はタイムラインの判定と同じく平均（`_total` は最大）。
- 期間は 31 日まで。`BASELINE_ENABLED=false` のときは `enabled: false` と空の一覧を返す。

### テスト

- 帯の作り方（夏時間、coverage のない週、0 件の週）とならし中。後から足したホスト・NIC が、メトリクスでもログでも「ならし中」になり、0 で埋められないこと。
- 判定のしきい値（過去がほとんど 0 の種別、途中の時間帯、`_kbps` の少ない方向）。
- 期間の長さごとの判定と状態。対象での絞り込み。
- 古いスナップショットの読み込み（None）。調査資料の出力。

## 4. 画面（PR D）

### タイムライン

- `frontend/src/panels/timeline/TimelineHighlights.tsx` の要約の行（:330-342）に「平常より多い種別 N 件」「平常から外れた指標 N 件」「エラーログが多いホスト N 件」を足す。ならし中などの状態も、「未判定」と同じように短く書く。
- カードを 3 つ足す。形は「初めて出たログ」（`NewLogPatternsCard`）に合わせ、件数・値と平常の帯（「平常 2〜5 件（直近 4 週）」のように）を並べる。
- リンクはイベントとログ（既存の `correlationHash`）だけにする。イベントには種別で絞る引数を足す。グラフへのリンクは範囲外とする（6 章）。

### グラフ

- 帯は、host モードで表示中の系列がちょうど 1 本（凡例で他を隠した場合を含む）で、vCenter を 1 つ選んでいるときだけ出す。
- `MetricChartSeriesLine` に `vcenterId` と `moid` を足し、帯の API を呼べるようにする。
- 帯は既存の行に、時間帯ごとに `band: [low, high]` と `median` として書き込む。Recharts の範囲の `Area` と点線の `Line` を `type="stepAfter"` で描く。
- 凡例での表示の切り替え（`metricsChartSeriesVisibility.ts`）、ツールチップ（配列の値）、`buildMetricsChartSeriesIdentityKey` も直す。
- 生データは 7 日で消えるので、それより古い期間では帯だけが出る。このことを利用者ガイドに書く。

### 文書と画面写真

- 利用者ガイドの `docs/userguide/timeline.md`・`graph.md` と README を更新する。設定の表は `.env.example` と合わせる。
- 画面写真は `capture-ui-screenshots` のスキルで撮る。シードに、平常の帯と外れが出る集計行を入れる。

## 5. 確認方法

- バックエンド: `uv run pytest`、`uv run ruff check`、`uv run mypy`。
- フロント: `rtk vitest run`、`rtk tsc -b`、`rtk npm run lint`、`rtk npm run build`。
- 実機: vCenter Lookup Bridge は使わない。SQLite のコピーに対して、アプリのコード（`get_settings` と `bind_settings`）で集計のジョブを流し、行数・所要時間・DB の増え方を確かめる。vCenter への書き込みはしない。
- 画面: デモ用のシードで、タイムラインのカードとグラフの帯を明るい・暗いテーマの両方で確かめる。

## 6. 範囲外（後続）

- ダッシュボードへの表示。
- グラフへのリンク（タイムラインのカードから、その指標のグラフを開く）。
- 曜日を区別しない「毎日の同じ時間帯」との比較。
- VM のメトリクス（案 4 で集めるようになったら、`BASELINE_METRIC_KEYS` で足せるようにする）。
- 平常から外れたことでアラートを出すこと。
- イベントの収集の成否を記録し、収集に失敗した時間帯を比較から除くこと（7 章の「イベントの収集だけが失敗した時間帯」、後続の [Issue #443](https://github.com/t-m0riyama/vcenter-event-assistant/issues/443)）。

## 7. リスク

- **ならし期間が長い**: 比べられるようになるまで約 2 週かかる。画面で「ならし中」とはっきり出し、利用者ガイドに書く。
- **外れの判定が騒がしい**: 2〜4 個の値の帯は不安定である。しきい値は控えめにし、実機で外れの数を見て調整する。
- **大きな環境で集計が重い**: 時間帯ごとに範囲の条件で数え、時間帯ごとにコミットする。実機で所要時間を測り、遅ければ `BASELINE_METRIC_KEYS` での絞り込みを案内する。
- **書き込みが重くなる**: 生データを書くたびに印の upsert が 1 つ増える。時間帯ごとに 1 行なので、件数の多いログでも 1 回のトランザクションで数行にとどまる。実機で取り込みの所要時間を印の有無で比べる。
- **タイムゾーンの変更**: 区切りがずれる変更ではならし期間からやり直すので、変更直後は比べられない。
- **イベントの収集だけが失敗した時間帯**（Issue #439 で整理）: `hourly_coverage` はイベント（どのコレクタのものでも）かメトリクスが 1 件以上あれば付く。メトリクスが届き、イベントの収集だけが失敗した時間帯は、イベント 0 件の週として帯に入り、平常の帯が下がる。
  - **直る場合**: 定期の取り込み（`services/ingest_runner.py` の `run_registered_collector` → `plugins/runtime.py` の `run_collector_for_vcenter` → `plugins/builtin.py` の `EventsCollector`）は、成功したときだけカーソルを保存する（`_persist_batch` で、データと同じトランザクション）。失敗中はカーソルが進まず、復旧するとその続きから取り直し、取り直したイベントの時間帯に印を付けて数え直す。一時的な失敗は後から直る（`tests/test_baseline_rollup.py` の `test_events_backfilled_after_a_short_failure_fill_a_metrics_only_hour`）。
  - **直らない場合**:
    - 失敗が長く続いた: 取り直したイベントのうち、`freeze_boundary`（イベントの保持日数 − `PURGE_INTERVAL_HOURS`）より古い時間帯は印を捨て、数え直さない。既定では、復旧後に集計のジョブが動くまでに、その時間帯の始まりから 6 日 18 時間を過ぎているとこうなる。一方、メトリクスで付いた coverage は `BASELINE_RETENTION_DAYS`（既定 58 日）残り、その時間帯は最大 `BASELINE_WEEKS` 週の比較に 0 件として入る（`test_events_backfilled_after_a_long_failure_leave_the_hour_at_zero`）。
    - 復旧の前に、その期間のイベントが vCenter から消えた。
    - 溜まった分を取りきれない: 取り込みはコレクタの `timeout_seconds`（既定 300 秒）の中で動く。復旧後の 1 回の取得がこれを超えると、カーソルが保存されず、毎回同じ時刻から取り直す。範囲が伸び続けるので取りきれないまま、そのうち上の「長く続いた」になる。
    - 1 回の取得の上限（`max_pages` = 100 ページ × 500 件）に当たった: 新しく作った collector の `ReadNextEvents` が古い順に読むなら、カーソルは読めた中で最新の時刻まで進み、次の回で続きを読むので遅れるだけで済む。新しい順に読むなら古い分を取りこぼす。どちらかはまだ確かめていない。
    - カーソルが無い、または読めない: 組み込みのコレクタ（events・tasks）は 1 日前からしか取らないので、それより前の空白は戻らない。外部のプラグインは、それぞれの既定による。
    - 保存済みの結果: 判定の結果はスナップショット（`result_payload`）、調査資料の出力ファイル、インシデント記録に写した要点に残り、数え直しても更新されない。
  - イベントのコレクタは 1 つではない（`builtin.vcenter.tasks` や外部のイベントプラグインは、それぞれ別のカーソルを持つ）。`_recount_events` はコレクタを区別せずに数えるので、あるコレクタだけが失敗しても coverage は付く。
  - **直す案**（後続）: イベントの取り込みが成功した範囲を、コレクタごと・時間帯ごとに記録する表（例: `hourly_event_coverage`）を足し、`usable_event_weeks` はそれで週を選ぶ。
    - 成功した範囲の終わりは `fetch_events_from_connection_blocking` の `end`（取得の終わりの時刻）で、今は呼び出し側に返していない。カーソルは取ったイベントの最大時刻で、範囲の終わりではない。`max_pages` に当たった回は `end` まで取れていないので、読めた最大時刻まで（古い順に読むことを確かめたうえで）を成功とする。外部のプラグインにも成功した範囲を返してもらうので、plugin-api の拡張が要る。
    - 複数のコレクタの記録をどう組み合わせて週を選ぶか（すべて成功した週だけ使うか）、途中で無効にしたコレクタや後から足したプラグインをどう扱うかを決める。種別の件数はコレクタをまたいで合算している。
    - 外部のプラグインが「空の結果ならカーソルを現在時刻へ進める」規則を持ち、失敗を空の結果として返すと、失敗した範囲を飛ばす。成功の範囲を記録するときは、この場合も考える。
    - 時間帯は `hour_starts` で地方時の正時に区切る。範囲の端で一部しか取れていない時間帯は、収集したとはみなさない。タイムゾーンを変えたときは `_delete_all_rollups` で消し、古い行は `purge_old_baseline` で掃除し、vCenter を消したら連鎖削除する。
