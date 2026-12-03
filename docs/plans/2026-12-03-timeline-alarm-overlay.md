# タイムラインのアラームの帯・項目の印・手掛かりの対象アラーム

最終更新: 2026-12-03（全 PR がマージ済みで完了）

タイムラインの件数の俯瞰グラフに、vCenter のアラームの発生期間と、時系列リストの目立つ項目を重ねて示す。あわせて、アラームが複数あるときに、「調査の手掛かり」の対象とするアラームを選べるようにする。

本書では、`GET /api/alarms/history` が返す 1 件（アラームが鳴っていた 1 つの期間）を **アラーム区間** と呼ぶ。件数の俯瞰グラフ（`TimelineOverviewChart`）を **俯瞰グラフ** と呼ぶ。コードの場所は、フロントを `frontend/src/` から、バックエンドを `src/vcenter_event_assistant/` から書く。行番号は、本書を書いた時点の main（229d7ac）のものである。

## 進捗

| PR | 内容 | 状態 |
|---|---|---|
| A | 本書、アラーム区間の取得の持ち上げ、俯瞰グラフのアラームの帯、利用者ガイド | マージ済み [PR #456](https://github.com/t-m0riyama/vcenter-event-assistant/pull/456) |
| B | 時系列リストの目立つ項目の印、利用者ガイド | マージ済み [PR #458](https://github.com/t-m0riyama/vcenter-event-assistant/pull/458) |
| C1 | 手掛かり専用の API（`POST /api/incident-timeline/alarm-clues`）、テスト | マージ済み [PR #459](https://github.com/t-m0riyama/vcenter-event-assistant/pull/459) |
| C2 | 手掛かりの対象アラームの選択（画面）、利用者ガイド・画面写真 | マージ済み [PR #460](https://github.com/t-m0riyama/vcenter-event-assistant/pull/460) |

各 PR は単独でマージでき、テストが通る状態にする。A → B → C1 → C2 の順に進める。B と C2 の実装は Codex（GPT-6.x Sol）に任せてよい。C1 はサービスの切り出しを含むので Claude が実装する。計画と各 PR の実装後のレビューは、Claude Opus のサブエージェントで行う。

## Context

タイムラインには、次の 3 つの不便がある。

- アラーム区間は「期間中のアラーム」の表（`panels/alarms/AlarmHistory.tsx`）にしかない。俯瞰グラフの山と見比べられない。
- 時系列リストの項目が、俯瞰グラフのどこに当たるのか分からない。
- 「調査の手掛かり」（`panels/timeline/TimelineHighlights.tsx`）は、期間全体・条件全体で計算している。アラームが複数あるとき、特定のアラームに絞った手掛かりを見られない。

決めたこと（利用者の決定、2026-12-03）:

- **アラームの帯**: 俯瞰グラフの下に、アラーム 1 件を 1 行にした横棒（ガント風）を並べる。行数には上限を設け、残りは「ほか n 件」にまとめる。背景を塗る案は、区間が重なると見分けにくいので採らない。
- **項目の印**: 時系列リストのうち、目立つ項目（重大・エラーの行と構成変更）だけを、種類ごとの行に点で打つ。点を押すと、リストのその行へ移る。全件は打たない。
- **手掛かりの対象アラーム**: 対象アラームを選んだら、手掛かりだけをそのアラーム基準にする。リストとグラフは今の条件のままにする。計算は、手掛かり専用の軽い API を新しく作って行う。

退けた案: フロントから `POST /api/incident-timeline/view` を、アラームから組んだ条件でもう 1 回呼び、`highlights` だけを使う案。計画のレビューで、次の問題が分かった。

- 集計の枠を本体と取り合う。同じ利用者が同時に集計できるのは既定で 1 本で、超えると待たずに 503 になる（`settings.py:275-283`、`services/incident_timeline_view.py:791-806`）。クライアントの `postIncidentTimelineView` は `signal` を渡さないので、中断もできない。
- 重い。`item_limit` は返す行を減らすだけで、平常との比較や障害パターンの照合まで丸ごと走る（`services/incident_timeline_view.py:909-972`）。
- 手掛かりのカードは、本体の期間や対象をプロップで受けている（`TimelinePanel.tsx:464-480`）。`highlights` だけを差し替えると、リンクが本体の期間を指すなど、表示が食い違う。

## 1. 前提（コードで確かめたこと）

### 俯瞰グラフ

- recharts で描いている（`panels/timeline/TimelineOverviewChart.tsx`）。横軸はバケットの開始時刻の文字列による**カテゴリ軸**である（L250-256）。時刻をグラフに載せるには、`bucketStartContaining()`（`panels/timeline/timelineModel.ts:95-107`）でバケットに合わせる。この関数は、期間の外の時刻には null を返す。
- 下に、メトリクスの超過を示す高さ 40px の 2 つ目の `ComposedChart` がある（L313-364）。押す・ドラッグする操作（`pointerHandlers`）を上のグラフと共有していて、押すと期間がそのバケットに絞られる（L324）。
- 幅は ResizeObserver で測っている。テストでは 640px になる。

### アラーム区間

- `GET /api/alarms/history`（`api/routes/alarms.py:278`）が返す。引数は `from`・`to`・`vcenter_id`・`entity_moid`（`vcenter_id` が必要）・`severity`・`cursor`。重なりの条件は `triggered_at < to AND last_seen_at >= from` である。並びは `max_severity` の重い順、次に `triggered_at` の新しい順（L261-262）。1 ページ 50 件で、`red_count`・`yellow_count` は 1 ページ目にだけ付く。
- 型は `AlarmHistory.tsx:9-36` の中の zod スキーマで、`api/schemas` には無い。状態（`state`）は `open`・`open_unknown`・`cleared`・`unknown` の 4 つである。`unknown` の終わりは、表で「`last_seen_at` 〜 `ended_at` の間」と出している（L47-54）。
- 取得は `AlarmHistory` の中で閉じていて（`useAlarmRequest`、5 分ごとに取り直す）、俯瞰グラフにも手掛かりにも渡っていない。範囲（`alarmScope`）は、最後に読み込んだ条件から作る（`TimelinePanel.tsx:196-202`）。本体の読み込みが終わるまでは要求しない（L194）。対象を名前の文字列だけで絞っているときは、アラームは対象で絞られない（moid だけを渡すため）。
- タイムラインの `alert` 種別は、アプリの通知ルールの履歴で、vCenter のアラームとは別物である。

### 時系列リスト

- `POST /api/incident-timeline/view` の `items` を出している（`panels/timeline/TimelineItemList.tsx`）。行の DOM の ID は `timeline-item-<id>` で、`revealItem`（`TimelinePanel.tsx:247`）がその行までスクロールしてフォーカスを移す。
- 種別は `event`・`alert`・`metric`・`log` の 4 つである。タスクは `event` として、構成変更は `config_change_kind` を持つ `event` として来る。
- 行数が `item_limit` を超えると、起点に近い行が残る（`select_within_limit(..., anchor)`、`services/incident_timeline_view.py:930`）。

### 調査の手掛かり

- `/view` の応答の `highlights` を出している。カードは、最初の兆候・影響の大きい対象・新しいイベントの種別・検出した障害パターン・構成変更・初出のログパターン・平常との比較である。
- 見出しは `<details>` の `<summary>` の中にある（`TimelineHighlights.tsx:350-361`）。
- 起点（`anchor`）が効くのは、構成変更を切る位置と、残す行の選び方だけである。対象アラームという考えは無い。

## 2. アラームの帯（PR A）

### 取得の持ち上げ

- `AlarmHistory.tsx` の zod スキーマを `api/schemas/alarmHistory.ts` に移す。
- 新しいフック `panels/alarms/useAlarmIntervals.ts` を作る。`alarmScope` の 1 ページ目を `useAlarmRequest` で取る。本体の読み込みが終わるまで要求しない作りは保つ。読み直しの間は前のデータを返し続け、帯がちらつかないようにする。
- `AlarmHistory` は、1 ページ目のデータと `path`・`error`・`loading` をプロップで受け取る。「さらに表示」の 2 ページ目以降だけを自分で取る。同じ要求を二重に出さない。

### 描き方

recharts の 2 つ目のグラフにはせず、**俯瞰グラフの描画域に位置を合わせた HTML の行**として描く。理由は次の 2 つである。

- カテゴリ軸のツールチップはバケットごとに出る。どの行に触れているかを区別できず、アラームごとの説明を出せない。
- 超過の帯と同じ作りにすると、押したときに期間の絞り込みになってしまう。

作り:

- 描画域の左右の端は、グラフの余白と軸の幅の定数から出す。定数は俯瞰グラフと共有して、ずれないようにする。幅は既存の ResizeObserver の値を使う。
- 各行の見出し（アラーム名と対象名）は、行の上に小さく置く。左の軸の幅は変えない。長いものは省略し、全文は説明に出す。
- 区間はボタンにする。説明（`title` かツールチップ）で、発生・終了・状態・重大度を出す。キーボードでも押せるようにする。PR A では押しても説明が出るだけで、PR C2 で対象アラームの選択につなぐ。

### 区間の描き分け

区間の端は、バケットに合わせる。期間より前に始まる区間と後に終わる区間は、最初・最後のバケットに寄せ、端が欠けていることを形で示す。この処理は純粋な関数 `alarmLaneSegments()` にして、単体で確かめる。

| 状態 | 塗る範囲 | 斜線の範囲 |
|---|---|---|
| `cleared` | `triggered_at` 〜 `ended_at` | なし |
| `open` | `triggered_at` 〜 表示の終わり | なし |
| `open_unknown` | `triggered_at` 〜 `last_seen_at` | `last_seen_at` 〜 表示の終わり |
| `unknown` | `triggered_at` 〜 `last_seen_at` | `last_seen_at` 〜 `ended_at` |

- 色は `max_severity` で決める。API の並び順と同じ基準にするためである。`last_severity` は説明に出す。
- 色は `variables.css` のトークンから、彩度を落とした色を使う。原色は使わない。明暗の両テーマで確かめる。
- 欠け（`gap_count`）は描かない。

### 行の数と注記

- 上限は 6 行で、API の並び順（重いものが先）に並べる。残りは「ほか n 件」とし、n は `red_count + yellow_count − 表示した行数` で出す。押すと、畳まれた「期間中のアラーム」の `<details>` を開いて、そこへ移る。
- 対象を名前の文字列だけで絞っているときは、「アラームは対象名では絞っていません」と添える。
- 保存済みの結果を表示しているときは、表と同じく「現在の記録から取得」と添える。

### テストと文書

- `alarmLaneSegments()` の単体テスト（期間の前後へのはみ出し、4 つの状態、1 バケットだけの区間）。
- `TimelineOverviewChart.test.tsx`（帯の行、ほか n 件、注記）、`AlarmHistory.test.tsx`（1 ページ目をプロップで受ける形に書き直す）、`TimelinePanel.test.tsx`（`/api/alarms/history` のモックは L284 と L2533。グラフ全体を数える L1971・L3594・L3605・L3621 への影響を確かめる）。
- 利用者ガイド `docs/userguide/timeline.md` の「件数の俯瞰」と「期間中のアラーム」。

## 3. 項目の印（PR B）

- 対象は `items` のうち、`level` が `critical` か `error` の行と、`config_change_kind` を持つ行である。
- 行は種類ごとに分ける。イベント／構成変更／通知（`alert`）／ログの 4 行で、項目が無い行は出さない。描き方は PR A と同じ HTML の行にする。
  - 構成変更は「構成変更」の行にだけ出し、「イベント」の行には重ねない。
  - メトリクスは、既存の超過の帯があるので打たない。
- 同じバケットに複数あるときは、件数付きの 1 点にまとめる。押すと、そのバケットの中で一番新しい項目へ `revealItem` で移る。
- 印の形と色は、`timelineLabels.ts` の `LEVEL_BADGE_CLASS` と合わせる。
- リストが打ち切られているときは、「起点の近くの n 件だけを表示しています」と添える。
- 純粋な関数 `buildItemMarkers()` を `timelineModel.ts` に置き、`timelineModel.test.ts` で確かめる。

## 4. 手掛かり専用の API（PR C1）

### API

`POST /api/incident-timeline/alarm-clues`（閲覧者以上）。

要求:

| 項目 | 内容 |
|---|---|
| `alarm_interval_id` | アラーム区間の ID |
| `sources`・`min_score`・`metric_threshold_cpu_pct`・`metric_threshold_memory_pct` | 本体の読み込みに使った値を引き継ぐ |

窓と対象は、サーバーが決める。クライアントには組ませない。

- `VCenterAlarmInterval` を引き、その `vcenter_id` と `entity_moid` を対象にする。
- 窓は `[triggered_at − 1 時間, min(triggered_at + 30 分, いま))` とする。
- 起点は `triggered_at` とする。

応答 `IncidentTimelineAlarmClues`:

- 対象（vCenter・moid・対象名・アラーム名）と窓（`from_utc`・`to_utc`・`anchor_utc`）
- 最初の兆候
- 新しいイベントの種別
- 窓の中の構成変更のまとめ（差分付き）
- `omitted_sources`

### 作り

`_build_in_slot`（`services/incident_timeline_view.py:861-989`）の次の部分を小さな関数に切り出し、`/view` とこの API で共有する。`/view` の振る舞いは変えない。

- 収集（`_COLLECTORS`・`_Scope`）とまとめ（`merge_consecutive`）、`first_signal`
- 新しい種別（`summarize_event_types`・`_event_types_seen_in_previous_period`・`pick_new_event_types`）
- 構成変更（`_collect_config_change_events`・`_summarize_config_changes`・`_attach_config_diffs`）
- 本文の後引き（`_event_messages`・`_log_messages`）

次のものは重いので計算しない。

- 平常との比較
- 障害パターンの照合
- 初出のログパターン
- 影響の大きい対象（窓の対象がアラームの対象 1 つなので、意味が無い）
- 件数の俯瞰

### 枠

- `aggregation_slot` を、本体とは別の利用者キー（`f"{owner_key}:alarm-clues"`）で、利用者ごと 1 本として使う。これで本体の `/view` や資料の出力と取り合わない。全体の上限（`context_aggregation_concurrency`）は共有する。
- 空きが無ければ 503 にする。行数が `context_aggregation_max_rows` を超えたら 422 にする。
- アラーム区間が無いときは 404 にする。vCenter の権限は、既存の API の流儀に従う。

### テスト

窓の切り方、対象の moid で絞れること、重い処理を呼ばないこと、別キーの枠で本体と並んで動くこと、404・422・503。

## 5. 手掛かりの対象アラームの選択（PR C2）

### 選択欄

- 「調査の手掛かり」の `<details>` の本文の先頭に置く。`<summary>` の中に置くと、押すたびに開閉してしまう。
- 選択肢は「期間全体」（既定）と、各アラーム（`アラーム名 — 対象名 — 発生時刻`）である。
- アラームが 1 件以上あり、保存済みの結果を表示していないときだけ出す。
- PR A の帯を押しても選べる。

### 取得

新しいフック `useAlarmClues` にまとめる。

- `apiPost` に `AbortSignal` を渡す。アラームを替えたときや条件を変えたときは中断する。
- 鍵は、`alarm_interval_id` と、本体の `loadedRequest` の種別・しきい値・最小スコアにする。アラームのオブジェクトを鍵にすると、5 分ごとの自動更新のたびに取り直してしまうからである。
- 結果は鍵ごとに覚えておき、同じアラームに戻ったときは要求しない。
- 本体の読み込み中は要求しない。503 のときは再試行せず、「混み合っています」と再読み込みのボタンを出す。
- 選んだアラームが 1 ページ目から消えたとき、本体の条件が変わったときは「期間全体」に戻す。
- 要求に送るのは `alarm_interval_id` と、`loadedRequest` の `min_score`・`sources`・`metric_threshold_cpu_pct`・`metric_threshold_memory_pct` の 4 項目だけにする。要求は未知の項目を 422 にするので、`loadedRequest` を展開して送ると `metric_threshold_disk_pct` などで落ちる（PR C1 のレビューで判明）。
- 発生から 30 分たっていないアラームは、窓の終わりが「いま」で決まるので、結果が時間とともに変わる。応答の `to_utc` が `anchor_utc + 30 分` より前の結果は覚えておかない（同じアラームに戻ったら取り直す）。

### 表示

- アラームを選んでいる間は、期間全体のカードの代わりに `AlarmClueCards` を出す。上に「対象: アラーム名（対象名）の発生 14:02 の 1 時間前〜30 分後」と書く。
- 最初の兆候・新しい種別・構成変更のカードは、`TimelineHighlights.tsx` の部品を、期間と対象をプロップで渡せる形にして使い回す。リンクは窓の期間とアラームの対象で組み、本体の `period` を使わない。
- 最初の兆候の行は、本体のリストに同じ ID があるときだけ「リストで見る」を出す。無いときは「ここを起点にする」を出す。
- 調査資料の出力とスナップショットは、これまでどおり期間全体の手掛かりを使う。

### テスト

`TimelinePanel.test.tsx` で、手掛かり用の呼び出しによって `harness.calls` の番号がずれる箇所を直す。中断、結果を覚えておく動き、自動更新で取り直さないことを確かめる。

## 6. 確認方法

- フロント: `cd frontend && rtk vitest run src/panels/timeline src/panels/alarms src/hooks/useTimelineViewController.test.tsx`、`rtk tsc -b`、`rtk npm run build`、lint。
- バックエンド: `uv run pytest`、ruff、mypy。
- 画面: アラームが複数あるタイムラインを開き、明暗の両テーマで次を確かめる。
  - 帯が区間と合っている
  - 期間の前後にはみ出す区間の端が示されている
  - `open_unknown`・`unknown` の斜線
  - 「ほか n 件」から表へ移れる
  - 印を押すとリストの行へ移る
  - 対象アラームを替えると手掛かりだけが変わり、リストとグラフは変わらない
  - 対象アラームを選んだ直後に起点を変えても、本体が 503 にならない

## 7. 範囲外

- アラーム区間の欠け（`gap_count`）の描画。
- 対象アラームの選択を URL に残すこと。
- クラスタやデータセンターのアラームで、子のホストや VM まで含めて手掛かりを計算すること。今の `entity_moid` の絞り込みは子を含まないので、これらのアラームでは手掛かりが薄くなることがある。

## 8. リスク

- 帯と印の位置が、俯瞰グラフのバケットとずれるおそれがある。余白と軸の幅の定数を共有し、テストで位置を確かめる。
- 手掛かり専用の API は別の枠を使うので、利用者 1 人あたりの同時の集計が最大 2 本になる。窓は 90 分に限り、重い処理を外して負荷を抑える。
