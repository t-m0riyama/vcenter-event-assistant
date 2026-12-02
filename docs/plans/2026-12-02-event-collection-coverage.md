# イベントの収集の成否の記録（平常時との比較）

最終更新: 2026-12-02（PR C のマージで完了）

[Issue #443](https://github.com/t-m0riyama/vcenter-event-assistant/issues/443) の計画書。[平常時との比較](2026-12-02-baseline-comparison.md)（10 案の「案 6」）の後続で、イベントの取り込みが成功した範囲をコレクタごとに記録し、収集に失敗した時間帯をイベント種別の比較から除く。

用語は平常時との比較の計画書に合わせる。`DIGEST_DISPLAY_TIMEZONE` での正時から 1 時間を **時間帯** と呼ぶ。コレクタが取りこぼさずにイベントを取った時刻の範囲を **取りきった範囲** と呼ぶ。コードの場所はバックエンドを `src/vcenter_event_assistant/` から書く。本書は main（a7af524）を基に書いた。

## 進捗

| PR | 内容 | 状態 |
|---|---|---|
| A | 本書、plugin-api 1.8.0（取りきった範囲）、組み込みのイベントとタスクのコレクタ、ワーカーとの受け渡し | マージ済み [PR #445](https://github.com/t-m0riyama/vcenter-event-assistant/pull/445) |
| B | 範囲と時間帯の記録（表 2 つ、移行、取り込み、集計のジョブ） | マージ済み [PR #446](https://github.com/t-m0riyama/vcenter-event-assistant/pull/446) |
| C | 週の選び方、Issue #439 のテストの見直し、プラグイン作者向けの案内、平常時との比較の計画書の更新 | マージ済み [PR #447](https://github.com/t-m0riyama/vcenter-event-assistant/pull/447) |

各 PR は単独でマージでき、テストが通る状態にする。A → B → C の順に進める。

## Context

平常時との比較のイベント種別は、`hourly_coverage` がある週を使い、種別の集計行がない週を 0 件として扱う。coverage は、その時間帯にイベント（どのコレクタのものでも）かメトリクスが 1 件以上あれば付く（`services/baseline/rollup.py` の `_refresh_coverage`）。そのため、メトリクスは届いたがイベントのコレクタだけが失敗した時間帯も、0 件の週として帯に入り、平常の帯が下がる（Issue #439 で整理。平常時との比較の計画書の 7 章）。

一時的な失敗は、復旧後の取り直しと数え直しで直る。次の場合は直らない。

- 失敗が `freeze_boundary`（既定 6 日 18 時間）を越えて続いた（`tests/test_baseline_rollup.py` の `test_events_backfilled_after_a_long_failure_leave_the_hour_at_zero`）。
- 溜まった分を、コレクタの `timeout_seconds` の中で取りきれない。
- 1 回の取得の上限（`max_pages`）に当たった。
- カーソルが無い、または読めない。

利用者の決定（2026-12-02）:

- **週の選び方**: 今の時間帯に記録のあるコレクタが、過去の週でもすべて取りきれていれば、その週を使う。`hourly_event_counts` の形（コレクタを区別しない）は変えない。tasks だけが失敗した週は、events の種別の比較からも除かれる。
- **記録を始める前の時間帯**: 今の `hourly_coverage` の判定に戻る。展開した直後も比較は途切れない。

## 1. 前提（コードで確かめたこと）

- イベントのコレクタは `builtin.vcenter.events`・`builtin.vcenter.tasks`・外部のイベントプラグインで、それぞれ別のカーソルを持つ（`ingestion_state`）。events と tasks の既定の間隔は 120 秒。
- 取り込みは `plugins/runtime.py` の `run_collector_for_vcenter` → `_persist_batch`。カーソルは成功したときだけ、データと同じトランザクションで保存する。失敗中はカーソルが進まず、次に成功した回は前回のカーソルの続き（1 秒戻した時刻）から取る。
- plugin-api の `EventCollector.collect` は、`since = cursor.window_start(...)` から取り、カーソルを取ったイベントの最大時刻へ進める。空のバッチでは前回のカーソルを保つ（初回は今の時刻）。
- 取得関数（`collectors/events.py`・`collectors/tasks.py`）は `[since, 取得の時刻]` を読む。`since` が None なら 1 日前から読む。100 ページ × 500 件で打ち切る。
- **読む順**: vSphere API の説明では、`ReadNextEvents` は読んだ後に位置を次の新しいページへ進める。vcsim（`TZ=UTC vcsim`）で 1,300 件のイベントと数件のタスクを入れて確かめると、イベント・タスクとも古い順に読み、ページをまたいでもキーと時刻が増えた。実機では確かめていない。
- 外部プラグインのワーカーは、プラグインのパスを `sys.path` の末尾に足し、配布物を `--no-deps` で入れる（`plugins/worker.py`・`plugins/installer.py`）。外部プラグインは、常にアプリが同梱する plugin-api で動く。
- 平常時との比較の時間帯は `services/baseline/hours.py` の `hour_starts` で地方時の正時に区切る（30 分・45 分ずれる地域、夏時間の 2 回ある時刻を含む）。

## 2. 取りきった範囲を伝える（PR A、plugin-api 1.8.0）

後方互換の追加なので、`PLUGIN_API_VERSION` は 1 のまま、パッケージを 1.8.0 にする。

- `CollectedRange(start, end)` を足す。半開区間 `[start, end)` で、「この範囲のイベントを取りこぼさずに取った」を表す。
- `CollectionBatch.event_range: CollectedRange | None = None` を足す。None は「範囲を主張しない」で、記録に関わらない。
- **主張は明示的に選んだときだけ**: `EventCollector.claims_event_range: ClassVar[bool] = False`。外部プラグインは同梱の plugin-api で動くので、既定で主張すると、作者が何もしなくても主張が始まる。失敗を空の結果として返すプラグインや、上限で切っても主張してしまうプラグイン（例のプラグインがそうである）では誤りになる。
- `EventCollector.collect`:
  - 取得の前に `captured_at = now_utc()` を取り、`since = cursor.window_start(previous, now=captured_at)` とする。
  - 取りきれた回は `[since, max(captured_at, max_seen))` を主張する。取得側の終わりは `captured_at` より後なので、この主張は正しい。取得中に起きたイベントでカーソルが `captured_at` を越えても、範囲を終わりまで延ばすので、次の回の始まりと途切れない。
  - `since` が None なら主張しない（取得側の範囲が分からない）。
  - カーソルは `advance(..., now=captured_at)` で進める（主張しない場合も）。空の初回でカーソルを取得の後の時刻にすると、取得の終わりからその時刻までのイベントを飛ばすため。
- 任意のフック `fetch_window(si, context, *, since) -> FetchedEvents(events, complete=True, covered_until=None)` を足す。
  - 既定は `fetch` を包み、取りきれたものとして扱う。
  - 上限で切った回は `complete=False` にし、古い順に読む情報源なら `covered_until` に読めた最大時刻を渡す。同じ時刻のイベントが切れ目の後に残りうるので、その時刻は含めない。`covered_until` が None なら主張しない。どちらでもカーソルは進む。
- `validation.check_batch`: 範囲の誤り（タイムゾーンが無い、`start > end`、`data_kinds` に event が無い）は warning にする。範囲のせいでバッチを拒むと、カーソルが保存されず、そのコレクタのイベントが取り込まれなくなるため。アプリは `usable_event_range()` で、誤りのある範囲だけを捨てる。
- 組み込みの events と tasks:
  - `claims_event_range = True`、`cursor = TimestampCursor(default_lookback=timedelta(days=1))`。今の「1 日前から取る」動きのまま、`since` が None にならない。
  - `fetch_window` を上書きする。取得関数は `fetch_event_window_blocking`・`fetch_task_window_blocking` で読み残したかを返す（既存の `fetch_*_from_connection_blocking` はそのまま）。
  - タスクは完了時刻で絞るが、並びはキュー（開始）の順かもしれない。後に始まって先に完了したタスクが切れ目の後に残りうるので、タスクの上限で切った回は範囲を主張しない。
  - 上限まで読んだら、もう 1 件読んで、ちょうど上限で読みきった回を読み残しと取り違えない（`collectors/paging.py` の `read_pages`）。
- ワーカーとの受け渡し（`plugins/wire.py`）: `event_range` を JSON の任意のキーにする。キーが無い、または読めない範囲は捨て、バッチは落とさない。
- PR A のアプリは範囲を受け取っても使わない（受け渡しと検証を通るだけ）。

## 3. 範囲と時間帯の記録（PR B）

### 範囲は、続いた範囲の履歴で持つ（取り込みの時点）

1 回の範囲は数分しかないので、続いている範囲を延ばしていく。範囲は履歴として残し、集計のジョブより先に範囲が置き換わっても記録を失わないようにする。

- 表 `event_collection_spans`: 主キー `(vcenter_id, collector_id, span_start)`、列 `span_end`・`claimed_end`。`vcenter_id` は CASCADE。半開区間 `[span_start, span_end)`。
  - `span_end` は今の時刻で丸めた終わり、`claimed_end` はコレクタが主張した丸める前の終わり。主張の終わりはイベントの時刻（vCenter の時計）まで延びるので、vCenter の時計がアプリより進んでいると、次の回の始まり（`max_seen − 1 秒`）が `span_end` を越える。続いているかを `span_end` で判定すると、範囲が取り込みのたびに途切れ、どの時間帯も丸ごと含まれなくなる。
- `_persist_batch` で、`usable_event_range()` が範囲を返し、manifest の `data_kinds` に event があるときに書く。
  - データとカーソルと同じトランザクションで、イベントの挿入より前に処理する。PostgreSQL では、(vCenter, コレクタ) ごとのアドバイザリロック（`pg_advisory_xact_lock`）を取ってから最新の行（`span_start` が最大）を読み、同じコレクタの 2 本を直列にする。行がまだ無いときは行のロックでは直列にできず、2 つのインスタンスが凍結の境界で切った別々の始まりの行を入れてしまうため。
- **続いている**（最新の行があり `start <= claimed_end`）: `claimed_end = max(claimed_end, end)`、`span_end = max(span_end, min(claimed_end, now))`。
- **それ以外**（行が無い、または途切れた）: 新しい行を入れる。
  - `span_start = max(start, freeze_boundary("event", now))`、`span_end = min(end, now)`。丸めた後に空なら、その回の範囲は捨てる。カーソルが古い静かなコレクタ（tasks は最後にタスクが完了した時刻のまま）でも、数え直せない古い時間帯を主張しない。そうしないと、展開直後に過去の週が除かれて「ならし中」に落ちる。
  - 念のため、挿入は `ON CONFLICT DO UPDATE` で `span_end`・`claimed_end` の遅いほうを残す（ロックの無い SQLite で、主キーの衝突でバッチを落とさない）。
- event の印を付ける時間帯:
  - 続いている: `[max(old span_end, freeze_boundary), new span_end)` が触れる時間帯だけ。時間帯を丸ごと含むかが変わりうるのはここだけである。静かなコレクタで毎回何百もの時間帯に印を付けないため。
  - 新しい行: `[span_start, end)` が触れる時間帯。
  - `hour_starts` で求め、同じトランザクションの印とまとめて 1 回の `upsert_dirty_hours` にする。
- 失敗した回とタイムアウトの回は何も書かない。次に成功した回は古いカーソルから始まり、その始まりは `claimed_end` 以下なので、範囲は続く。

### 時間帯ごとの記録は、集計のジョブで件数と同じトランザクションに書く

- 表 `hourly_event_coverage`: 主キー `(vcenter_id, collector_id, hour_start)`、列 `complete`（bool）、索引 `hour_start`。`vcenter_id` は CASCADE。
- `_recount_events` の最後で、その時間帯に重なる範囲の行をコレクタごとに読み、upsert する。`complete` は 1 つの範囲が時間帯を丸ごと含むか（続いた範囲は 1 行にまとまるので、1 つの範囲で判定すればよい）。競合したときは `complete = complete OR excluded.complete`。行は消さない。
- `freeze_boundary` より古い時間帯は印が捨てられ、行が書かれない。長い失敗の後に取り直した時間帯は、「0 件」ではなく「除外」になる。取り込みの時点で行を書くと、この場合が「収集済みで 0 件」のまま残る。
- `complete = false` の行は、今の（進行中の）時間帯の判定に使う。
- `hourly_coverage` はそのまま残し、記録を始める前の時間帯の判定に使う。
- `_delete_all_rollups` に `HourlyEventCoverage` を足す。範囲の履歴は UTC の事実なので残し、数え直す時間帯の行をそこから作り直す。
- `purge_old_baseline` に `HourlyEventCoverage` を足し、範囲は `span_end < cutoff` の行を消す（コレクタごとに最も古い行は残す。4 章、PR C）。

## 4. 週の選び方（PR C、`services/baseline/compare.py`）

各 k の週の範囲について、`hourly_event_coverage` の行（k ≥ 1 は `complete = true` だけ）、コレクタごとの記録の始まり `recorded_since[(vc, c)] = min(span_start)`、`hourly_coverage` を読む。

- **今の時間帯 h**: `C(vc, h)` = h に行のあるコレクタ（`complete` は問わない）。h を今の単位に入れる条件は、`hourly_coverage` があるか `C` が空でないこと。
- **k 週前の時間帯 p**（`plan.shifted[k]` の対応で求める。UTC で 7 日引かない）:
  - `required = {c ∈ C(vc, h) : recorded_since[c] <= p}`。範囲が p より後に始まったコレクタは求めないので、記録が途中から始まった時間帯は元の判定へ戻る。
  - `required` が空でない: すべての c で p に `complete` の行があれば使える。
  - `required` が空: `hourly_coverage` が p にあれば使える（展開した直後、後から足したプラグイン、範囲を主張しないプラグイン）。
- **単位**（24 時間を超える期間では複数の時間帯）: 単位の中で過去と対応の付く今の時間帯のすべてで満たした週だけ使う（今と同じ AND）。夏時間の終わりで今の 2 つの時間帯が同じ p に対応する場合は、両方の `C` で判定する。
- **後から足したコレクタの種別は除かない**（PR C のレビューを受けた利用者の決定、2026-12-02）: 当初は、種別を出したコレクタを生データ `event_records` から引き、`recorded_since > p` ならその種別ではその週を除く計画だった。しかしこれでは、前から動いていて記録だけを今始めたコレクタ（展開した直後の組み込みの events。カーソルがあるので記録の始まりは展開の時刻になる）と、後から足したコレクタを区別できない。展開の直後から `BASELINE_WEEKS` 週の間、組み込みの種別の帯が作れず、状態は ok のまま一覧が空になる。また、生データ（保持 7 日）が消えた古い期間を見ると除外が効かず、見る日によって帯が変わる。そこで除外はやめ、記録を始める前の週は種別にかかわらず `hourly_coverage` で選ぶ。後から足したコレクタの種別は、Issue #443 の前と同じく、最初の数週は収集していなかった週の 0 件と比べうる（5 章）。
- 今は無効にしたコレクタや、今まさに失敗しているコレクタは `C` に入らないので求めない。その種別は今 0 件なので「多い」にならない。
- **記録の始まりを掃除で動かさない**（PR B のレビューより）: 掃除は `span_end < cutoff` の範囲を消すので、途切れた古い範囲が消えると `recorded_since = min(span_start)` が後ろへ動き、長い切れ目の時間帯が「記録の前」として `hourly_coverage` の判定に戻って 0 件扱いになる。PR C で、掃除はコレクタごとに最も古い範囲の行を残すようにした（1 コレクタに 1 行）。タイムゾーンの変更で作り直すときは、`hourly_coverage` も件数も凍結の境界より前が消えるので、記録の有無にかかわらずその週は使えず、食い違わない。

## 5. 範囲外

- `services/ingestion.py` の `ingest_events_for_vcenter`（レジストリを作る前の手動の取り込み）は、範囲を記録しない。
- 保存済みの判定の結果（スナップショット・調査資料・インシデント記録）は更新しない。
- 見分けられない取りこぼし。どれも範囲は取りきったと主張する。
  - vCenter の DB への書き込みが遅れ、`max_seen − 1 秒` より古いイベントが後から現れた（今のカーソルでも取りこぼす）。
  - vCenter を作り直した、またはバックアップから戻した。
  - 止めていたコレクタを再び有効にしたとき、その期間のイベントが vCenter から消えていた。
  - 実機の `ReadNextEvents` が新しい順に読む場合（vcsim と API の説明では古い順）。
  - vCenter の時計がアプリより遅れている場合。範囲の終わり（アプリの時計）までのイベントが、後から現れうる。多くは後の回の読み直し（1 秒の重なり）と数え直しで埋まる。
  - vCenter の時計がアプリより進んでいる場合。範囲は `claimed_end` で続く（3 章）が、時間帯の境目ではイベントの時刻とアプリの時刻がずれた分だけ、`complete` が早く、または遅く付く。
  - `createdTime` の無いイベントは取得の後の時刻になるので、上限で切った回の `covered_until` が読み残した側まで延びる。
- 後から足したコレクタの種別を、そのコレクタが記録を始める前の週と比べないこと（4 章）。最初の数週は、収集していなかった週の 0 件と比べて「多い」と出うる。直すには、種別とコレクタの対応と、前から動いていたコレクタかを保持の長い表に持つ必要がある。
- `hourly_coverage` を消すこと（記録が保持期間の分たまった後の後続）。

## 6. テスト

- **PR A**: 既定では主張しない／主張するコレクタの範囲／`since` が None／`default_lookback`／取得中のイベントで範囲が延びる／上限で切った回の `covered_until`／空の初回のカーソル／範囲の誤りは warning／ちょうど上限で読みきった回／ワーカー越しの往復とキーの無い JSON。
- **PR B**: 正時をまたぐ 2 回で範囲が続く／失敗を挟んでも続く／途切れると新しい行が入り古い行は残る／カーソルが 3 週前でも `freeze_boundary` で切る／続いている空の回の印は増えた分の時間帯だけ／範囲の無いバッチ・誤りのある範囲・丸めて空になる範囲では書かない／`complete` の上がり方／範囲が置き換わった後の数え直し／`BASELINE_ENABLED=false` からの復帰／タイムゾーンの変更／掃除／Asia/Kolkata・Asia/Kathmandu／夏時間の両方の向き。
- **PR C**: 記録の後の週でメトリクスだけの時間帯を除く／tasks だけ記録の無い週を除く／記録の前の週は `hourly_coverage`／カーソルの古いコレクタを展開した直後も「ならし中」にならない／記録を始めて間もないコレクタ（展開の直後・後から足したもの）の種別も記録の前の週を使う／記録の始まりがちょうど過去の時間帯の始まり／今は記録の無いコレクタ／進行中の時間帯／24 時間を超える期間で記録の前後が混ざる／夏時間をまたぐ 7 日と 2 回ある 01:00。Issue #439 のテストの見直し。
- 変異の確認: `required` の条件を外す、`complete` を見なくする、`span_start` を切り詰めない、続いている回で範囲全体に印を付ける、のそれぞれで、対応するテストが落ちること。

## 7. リスク

- **長い期間ほど週が消えやすい**: 24 時間を超える期間は単位の中のすべての時間帯で取りきれている必要があるので、小さな欠けで週が消え、「ならし中」が増えうる。
- **tasks の失敗で events の比較も消える**: 利用者の決定どおり。tasks の権限が無いなど失敗が続く環境では、tasks は今の時間帯の `C` に入らないので求めない。
- **実機の読む順**: 新しい順に読む vCenter では、上限で切った回の主張が誤る（カーソルも同じ前提で、すでに取りこぼす）。
