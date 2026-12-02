# 発生中のアラームの履歴と実行中のタスク

最終更新: 2026-12-02（PR B の実装、実機の確認結果を 2 章に反映）

[障害調査を楽にする機能 10 案](2026-11-22-troubleshooting-ideas.md)（以下「10 案」）の「案 3b」の残りにあたる。案 3b の最初の版（コミット 4372207「feat: show current vCenter alarms」）では、重大・警告のアラームの**現在値**を 2 分ごとに取り、ダッシュボードとタイムラインに出すところまでを作った。本書では、そのとき後続に回した次の 2 つを扱う。

1. **アラームの履歴**: 各アラームが発生していた区間（いつからいつまで）を残し、タイムラインで過去の期間を選んだときに、その期間に発生していたアラームを見られるようにする。
2. **実行中のタスク**: いま実行中・待ち行列にあるタスクを、アラームと同じく現在値として取り、長く動いているものを目立たせる。

本書では、vCenter の管理対象を一意に指す ID（`host-10` のような値）を **moid** と呼ぶ。`triggeredAlarmState` の 1 件（あるアラームがある対象で発生している状態）を **発生中のアラーム**、その 1 件が続いていた期間を **区間** と呼ぶ。コードの場所はバックエンドを `src/vcenter_event_assistant/` から書く。行番号は、本書を書いた時点の main（53989a7）のものである。

## 進捗

| PR | 内容 | 状態 |
|---|---|---|
| A | 本書、10 案と利用者ガイドの更新 | マージ済み [PR #430](https://github.com/t-m0riyama/vcenter-event-assistant/pull/430) |
| B | アラームの区間の保存（表、移行、差分の記録、保持期間、モック、テスト、`.env.example`） | マージ済み [PR #431](https://github.com/t-m0riyama/vcenter-event-assistant/pull/431) |
| C | 区間の API と画面（タイムラインの「期間中のアラーム」）、利用者ガイド・画面写真の更新 | マージ済み [PR #432](https://github.com/t-m0riyama/vcenter-event-assistant/pull/432) |
| D | 実行中のタスクの収集と保存、API、`.env.example` | マージ済み [PR #433](https://github.com/t-m0riyama/vcenter-event-assistant/pull/433) |
| E | 実行中のタスクの画面（ダッシュボード、タイムライン、長時間の強調）、利用者ガイド・画面写真の更新 | マージ済み [PR #434](https://github.com/t-m0riyama/vcenter-event-assistant/pull/434) |

各 PR は単独でマージでき、テストが通る状態にする。B → C、D → E の順は守る。C と D は並べて進めてよい。

## Context

障害の調査では、「その時刻にどのアラームが出ていたか」と「その時刻に何の操作が動いていたか」を知りたい。今は次のとおりで、どちらも足りない。

- **アラーム**: タイムラインで過去の期間を選んでも、出るのは**今**のアラームだけである（`frontend/src/panels/alarms/AlarmPanels.tsx` の「表示期間に関係なく現在の状態を表示します」）。状態の変化は `AlarmStatusChangedEvent` としてイベントに入るが、変化の瞬間しか残らない。そのため「障害の時点で出ていて、今は消えた」アラームや「ずっと前から出ていたアラーム」は、イベント一覧から読み取りにくい。
- **タスク**: 案 3a（[完了したタスク](2026-11-24-task-results.md)）で、成功・失敗・キャンセルで終わったタスクはイベントとして入るようになった。しかし、障害の時点で**止まっている**タスク（終わらない vMotion やスナップショットの統合など）は、終わるまで何も見えない。

決めたこと（利用者の決定、2026-12-01）:

- 両方を扱う。アラームの履歴を先に作り、実行中のタスクは後にする。
- 「履歴」は、取得結果の差分から**発生〜解消の区間**を独自の表に残すことを指す。インシデント・スナップショット・調査資料の出力にアラームを写すことは、本書では扱わない（7 章）。
- 実行中のタスクは、アラームと同じくダッシュボードとタイムラインの「現在」の欄に出し、一定時間を超えて動いているものを目立たせる。
- 案 3b の最初の版で挙げた実機の確認（件数・対象・確認状態の一致、0 件の環境、2 分以内の一巡と vCenter どうしの独立性、収集アカウントの権限）は、すべて済んでいる。

## 1. 前提（コードで確かめたこと）

### 現在値の収集

- 取得は `collectors/alarms.py` が行う。子プロセス（`python -m vcenter_event_assistant.collectors.alarms`）を起こし、30 秒の期限で `rootFolder.triggeredAlarmState` を読む（`read_alarms_with_deadline`、211 行目）。SmartConnect の版の確認にソケットのタイムアウトが効かないため、子プロセスごと止められる形にしている。
- `_read`（98 行目）は、重大（`red`）と警告（`yellow`）だけを残す。1 件ごとに `alarm_key`（`state.key`）、アラームと対象の moid・名前・種別、`severity`、`triggered_at`（`state.time`）、`acknowledged` を持つ。プロパティが欠けた応答は失敗として扱う。
- 保存は `services/alarms.py` が行う。vCenter ごとに 1 行の `VCenterAlarmSnapshot`（`db/models.py:61`）に、最新の一覧（`items` の JSON）と、`generation`・`attempt_id`・`lease_until`・`last_success_at`・`last_failure_at`・`instance_uuid`・`snapshot_id` を持つ。
  - `claim_alarm_read`（53 行目）がリースを取り、同時に読むのは全体で 2 つまで（`_CAPACITY`）にする。
  - `store_alarm_result`（101 行目）は、`attempt_id`・`generation`・リースの期限がそろうときだけ書く。失敗のときは前回の一覧を残し、`last_failure_at` だけを更新する。ただし vCenter の `instance_uuid` が変わっていた場合は一覧を空にする。
  - `invalidate_snapshot`（36 行目）は `generation` を 1 増やし、一覧を空にする。接続先・認証情報・有効無効が変わったときに `api/routes/vcenters.py:123-130` から呼ばれる。
- 間隔は 120 秒（`ALARM_INTERVAL_SECONDS`）、`VEA_ALARMS_ENABLED`（既定は有効）で止められる（`jobs/scheduler.py:343-352`）。
- 画面の状態は `api/routes/alarms.py` の `_status`（64 行目）が決める。`disabled`・`pending`・`failed`・`stale`（最終成功から 240 秒を超えた）・`ready` の 5 つである。
- モックモードでは、空の一覧を返すだけである（`collectors/alarms.py:177-178`）。

### 保持期間

- 掃除は `jobs/scheduler.py` の `purge_retention`（128 行目）が、表ごとの `purge_old_*` を順に呼ぶ。保持期間は `settings.py` の `DatabaseSettingsMixin` にあり、通知履歴・インシデント・スナップショットは 90 日、0 で削除を止める形である。
- `VCenterAlarmSnapshot` は現在値だけなので、掃除の対象になっていない。

### タスク（pyVmomi 9.0.0.0 の型で確かめた結果）

- `vim.TaskManager` と `vim.ManagedEntity` は、どちらも `recentTask`（`vim.Task` の配列）を持つ。
- `vim.TaskFilterSpec` は `time`・`state`・`entity`・`userName` などを持ち、`time` は省略できる。`vim.TaskInfo.State` には `queued`・`running`・`success`・`error` がある。
- `vim.TaskInfo` は、案 3a の項目に加えて `progress`（0〜100）、`cancelable`、`description`（`LocalizableMessage`）、`parentTaskKey`・`rootTaskKey` を持つ。
- 案 3a の `collectors/tasks.py` に、操作名を決める `_operation` と、理由を `user`・`schedule (...)`・`alarm (...)`・`system` にする `_reason_label` がある。これを使い回すと、実行中のタスクと、完了後に入る `task.<結果>.<操作>` のイベントで、操作名がそろう。

`recentTask` の範囲と、`TaskHistoryCollector` で実行中のタスクが取れるかは、型だけでは決まらない。5 章で、PR D の最初に確かめる手順として書く。

## 2. アラームの区間の保存（PR B）

### 区間の考え方

2 分ごとの取得結果を前回と比べ、**現れたアラームは区間を開き、消えたアラームは区間を閉じる**。

- **開いている区間は、`(vcenter_id, instance_uuid, alarm_key)` ごとに 1 つまで**とする。`alarm_key` はアラームと対象の組で決まる。開いている区間があれば、`state.time` が変わっても同じ区間を続ける。重要度が変わると `state.time` も変わるためである（次節の実機の結果）。
- 重要度が変わったときは、同じ区間のまま `max_severity` を上げ、`last_severity` を書き換える。重要度ごとに区間を分けると、タイムラインでの行が細切れになるからである。
- 区間の始まり（`triggered_at`）は、区間を開いたときの `state.time` にし、その後は変えない。最新の `state.time` は `last_triggered_at` に残す。最初の版を入れる前から出ていたアラームも、vCenter の発生時刻で残る。ただし、アプリが最初に見たときにすでに重大へ上がっていたアラームは、警告になった時刻が `triggeredAlarmState` から消えているので、重大になった時刻が始まりになる。アプリが最初に見た時刻は `first_seen_at` に別に残す。
- 区間が閉じたあとに同じ `alarm_key` が現れたら、原則として新しい区間を開く。例外は次々節の「開き直し」である。
- 区間の終わりは、正確には分からない。最後に見えた時刻（`last_seen_at`）と、消えていると分かった取得の時刻（`ended_at`）の間のどこかである。両方を保存し、画面では「`last_seen_at` 〜 `ended_at` の間に解消」と出せるようにする。

### `triggered_at` の動きを先に確かめる

最初の案では、区間の鍵を `(vcenter_id, instance_uuid, alarm_key, triggered_at)` にしていた。これは次の 2 つを前提にしていたので、`scripts/probe_alarm_states.py` で実機（vCenter 8、`vcenter8-01`）の `triggeredAlarmState` を 1 分ごとに記録して確かめた。

1. 警告から重大に変わっても、`state.time` は変わらない。
2. 一度消えて再び出ると、`state.time` は必ず変わる。

**性質 1 は成り立たなかった**（2026-12-01、UTC）。ホストの「Host CPU usage」（`alarm-3`、`alarm_key` は `3.12`）で次のとおりだった。

| 記録した時刻 | 状態 | `state.time` |
|---|---|---|
| 15:12:33 | 警告で現れた | 15:12:15.17 |
| 15:13:33 | 重大に変わった（`key` は同じ） | 15:12:35.18 に変わった |
| 15:21:33 | 一覧から消えた | — |
| 15:35:33 | 重大で再び現れた（1 分の間に警告を経たかは見えない） | 15:34:55.60（前回と違う） |
| 15:43:33 | 警告に下がった（`key` は同じ） | 15:43:15.75 に変わった |

重要度が上がっても下がっても、`state.time` はその変化の時刻に書き換わり、前の時刻は残らない。そこで、区間を `state.time` で見分けるのをやめ、前節のとおり「開いている区間は `alarm_key` ごとに 1 つまで」とした（利用者の決定、2026-12-01）。区間は分けたまま画面でつなげる案は、API・画面・件数の数え方のすべてにつなげる処理が要るので採らなかった。

**性質 2 は成り立った。** 一度消えたアラームが再び現れたとき、`state.time` は新しい時刻になった（上の表の 15:35:33）。そのため、次節の「開き直し」は、解消と再発生を 1 つの区間にまとめてしまうことはなく、取得の途切れや `invalidate_snapshot` で閉じた区間をつなげるときにだけ働く。

### 閉じた区間の開き直し

今回の一覧にあるアラームに開いている区間が無く、同じ `(vcenter_id, instance_uuid, alarm_key)` の閉じた区間のうち最も新しいものの `last_triggered_at` が今回の `state.time` と同じなら、新しい区間を開かずに、その区間を**開き直す**（`ended_at` と `end_reason` を空に戻し、`last_seen_at` と `gap_count` を進める）。`end_reason` は問わない。`state.time` が同じなら、vCenter の側では同じ発生が続いていたとみなせるからである。

- `unknown` の開き直しは、ほぼ必ず起きる。パスワードの変更や、無効から有効に戻したときは `invalidate_snapshot` を通って区間が `unknown` で閉じるが、次の取得では同じアラームが同じ `state.time` のまま返るからである。
- `cleared` の開き直しは、一時的な欠落のときに起きる。性質 2 が成り立つので、本当の再発生では `state.time` が変わり、開き直しにはならない。
- 開き直すと、閉じていた間の記録は区間の上では消える。`last_seen_at` と次に見えた時刻の間が空くので、取得が途切れていたことは `first_seen_at`・`last_seen_at` からは読み取れない。そこで `gap_count`（開き直した回数）を区間に持たせ、1 以上なら画面の状態の列に「途中で取得が途切れた」と添える。

開き直しは、閉じた区間を探して `UPDATE ... WHERE id = :id AND ended_at IS NOT NULL RETURNING id` で行い、1 行も更新されなかったとき（保持期間の掃除で消えていた場合など）は新しい区間を開く。同じ vCenter の区間を書くのは、リースを持つ取得か `invalidate_snapshot` だけで、どちらも先に現在値の行を UPDATE してロックを取る（「更新の手順」）ので、探してから書くまでの間に別の書き込みが割り込むことはない。保持期間の掃除（`purge_retention`）はこのロックを取らずに閉じた古い区間を消すので、90 日を超えて閉じていた区間を同じ取得で 2 件以上開き直すとき（長く無効だった vCenter を有効に戻した直後など）に掃除が重なると、PostgreSQL でデッドロックになり得る。その場合も取得が失敗して 2 分後にやり直されるだけで、記録は壊れないので許容する。

### 解消と「不明」を分ける

差分を取ってよいのは、**同じ vCenter・同じ `instance_uuid`・同じ `generation` の、成功した取得どうし**だけである。そうでない場合に「消えた＝解消」とすると、誤った記録になる。

| 起きたこと | 開いている区間の扱い |
|---|---|
| 成功し、開いている区間のアラームが今回の一覧に無い | `end_reason='cleared'` で閉じる。`ended_at` は今回の取得時刻 |
| 取得に失敗した、または期限切れ | 何もしない。区間は開いたまま、`last_seen_at` は進まない |
| 成功したが、開いている区間の `instance_uuid` が今回と違う（vCenter の入れ替え） | その区間を `end_reason='unknown'` で閉じる。今回の一覧から新しく区間を開く |
| `invalidate_snapshot`（接続先や認証情報の変更、無効化） | その vCenter の開いている区間を、すべて `end_reason='unknown'` で閉じる。同じトランザクションで行う |
| vCenter の削除 | 外部キーの `ON DELETE CASCADE` で区間も消える（現在値の表と同じ） |

`unknown` で閉じるときの `ended_at` は、どの場合も `last_seen_at` と同じ値にする（それより後の状態は分からないため）。比べる `instance_uuid` は**区間の側**の値である。現在値の行の `instance_uuid` は、失敗の分岐で先に書き換わることがある（`services/alarms.py:123-131`）ので使わない。

`_read` は gray と green を捨てる（`collectors/alarms.py:129-131`）。そのため、重大・警告から gray・green に下がっただけでも、一覧から消えて `cleared` と記録される。本書ではこれを「重大・警告としては解消した」と扱い、画面の説明文にも書く（gray・green の記録は 7 章で範囲外にした）。

`VEA_ALARMS_ENABLED=false` やスケジューラの停止で収集が止まっている間は、区間が開いたままになる。vCenter の無効化は `is_enabled` の変更として `invalidate_snapshot` を通るので、上の表のとおり `unknown` で閉じる。画面では、開いている区間でも `last_seen_at` が古いものは「状態不明（最終確認 …）」と出す（4 章）。

失敗が長く続いたあとで成功した場合も、上の規則で足りる。そのとき同じ鍵のアラームがあれば区間は続き、無ければ `last_seen_at` 〜今回の取得時刻の間に解消した、と記録される。間が長いことは、画面で 2 つの時刻を並べれば分かる。

### 表

新しい表 `vcenter_alarm_intervals` を足す。

| 列 | 型 | 内容 |
|---|---|---|
| `id` | UUID | 主キー |
| `vcenter_id` | UUID | `vcenters.id` への外部キー、`ON DELETE CASCADE` |
| `instance_uuid` | 文字列（256） | 取得したときの vCenter の `instance_uuid` |
| `alarm_key` | 文字列（256） | `state.key` |
| `alarm_moid`・`alarm_name` | 文字列 | 最後に見えた値。名前は、区間を開くときに取れなければ空にし、その後の取得で取れなかったときは前の値を残す（障害の最中に名前の取得だけが失敗しても、表示を空にしないため） |
| `entity_moid`・`entity_type`・`entity_name` | 文字列 | 同上 |
| `triggered_at` | 時刻 | 区間を開いたときの `state.time`。区間の始まりで、その後は変えない |
| `last_triggered_at` | 時刻 | 最後に見えた `state.time`。重要度が変わると進む。開き直しの判定に使う |
| `first_seen_at`・`last_seen_at` | 時刻 | アプリが最初・最後に見た取得の時刻 |
| `ended_at` | 時刻、空可 | 閉じたときの時刻。開いている間は空 |
| `end_reason` | 文字列、空可 | `cleared` か `unknown` |
| `gap_count` | 整数 | 閉じた区間を開き直した回数（「閉じた区間の開き直し」） |
| `max_severity`・`last_severity` | 文字列 | `red` か `yellow` |
| `acknowledged` | 真偽、空可 | 最後に見えた値 |

制約と索引:

- 部分一意索引 `(vcenter_id, instance_uuid, alarm_key) WHERE ended_at IS NULL`。開いている区間が `alarm_key` ごとに 1 つまでであることを DB でも守る。PostgreSQL と SQLite のどちらも部分索引を作れる（SQLAlchemy の `Index(..., postgresql_where=..., sqlite_where=...)`）。
- 開き直しの候補を引くための索引 `(vcenter_id, instance_uuid, alarm_key, ended_at)`。
- 期間で引くための索引 `(vcenter_id, triggered_at)` と `(vcenter_id, last_seen_at)`（3 章の重なりの条件に使う）。
- 開いている区間と保持期間の掃除のための索引 `(vcenter_id, ended_at)`。
- 対象で絞るための索引 `(vcenter_id, entity_moid)`。

移行は、その時点の Alembic の head に 1 本足す。既存の行は作らない（最初の取得で、今出ているアラームの区間が開く）。

### 更新の手順

`store_alarm_result`（`services/alarms.py:101`）の中で、現在値の更新と**同じトランザクション**で区間を書く。

ロックの順序は、`store_alarm_result` と `invalidate_snapshot` のどちらでも**現在値の行を先に UPDATE し、区間を後に書く**にそろえる。逆にすると、PostgreSQL で invalidate が区間を閉じる文を先に流したとき、取得側がまだコミットしていない新しい区間を見落として開いたまま残る。順序がそろわなければデッドロックにもなる。

1. 現在値の `UPDATE` に `RETURNING` を付け、行が更新されたかを確かめる。更新されなかった（リースを失った、`generation` が変わった）ときは、区間に触れない。
2. 失敗のときは、区間に触れない。`instance_uuid` が前回と違う失敗（`store_alarm_result` の `failed_instance` の分岐）でも、閉じるのは次に成功したときにする。失敗した応答からは、前の vCenter のアラームが本当に消えたかは分からないからである。
3. 成功のときは、その vCenter の開いている区間を読み、今回の一覧と鍵で突き合わせる。
   - 両方にある（`alarm_key` で突き合わせる。`state.time` は比べない）: `last_seen_at`・`last_triggered_at`・名前・`last_severity`・`max_severity`・`acknowledged` を更新する。
   - 開いている区間だけにある: 同じ `instance_uuid` なら `cleared` で、違えば `unknown` で閉じる。閉じる処理は、次の「今回だけにある」より先に行う（vCenter の入れ替えで閉じた区間と同じ `alarm_key` の新しい区間が、部分一意索引に当たらないようにするため）。
   - 今回だけにある: 「閉じた区間の開き直し」の条件に合えば開き直し、合わなければ区間を開く（`first_seen_at = last_seen_at = 取得時刻`、`triggered_at = last_triggered_at = state.time`）。
4. `invalidate_snapshot` には、今の UPDATE（`services/alarms.py:36-50`）の**後に**、開いている区間を `unknown` で閉じる処理を足す。

時刻の突き合わせは Python の側で UTC にそろえて行う。SQLite では `DateTime(timezone=True)` の列がタイムゾーンなしで返り（既存のコードは `as_utc` で直している）、`items` の `triggered_at` は ISO の文字列である（`collectors/alarms.py:163`）。開き直しの判定は `last_triggered_at` と `state.time` の一致で行うので、書き込む時刻も UTC にそろえる。

PostgreSQL と SQLite の両方で動くよう、書き込みは今の `store_alarm_result` と同じく SQLAlchemy の式で書き、方言ごとの分岐は最小にする。

### 設定と保持期間

- `ALARM_HISTORY_RETENTION_DAYS`（既定 90、0 で削除しない）を `DatabaseSettingsMixin` に足す。通知履歴・インシデントと同じ 90 日にそろえる。イベントの 7 日より長く残すのは、7 日を過ぎた障害でも「何が出ていたか」を見られるようにするためである。
- 削除するのは、`ended_at` が保持期間より前の、閉じた区間だけである。開いている区間は消さない。
- `services/ingestion.py` に `purge_old_alarm_intervals` を足し、`purge_retention` から呼ぶ。

### 量の見積もり

区間は「アラームの発生 1 回につき 1 行」で増える。取得のたびには増えない。発生と解消を繰り返すアラームがあると増えるが、取得の間隔が 2 分なので、1 つのアラームでも 1 日に最大 360 行である。100 個のアラームが 2 分ごとに出たり消えたりする最悪の場合でも 1 日 3.6 万行、90 日で 324 万行になる。この最悪の場合を README の運用の注意に書き、保持期間を短くすれば減らせることを添える。区間を間引く仕組みは作らない。

### モック

モックモードの空の一覧を、時刻から決まる数件のアラームに替える。

- 常に出ているもの（重大 1 件・警告 1 件）と、10 分ごとに出たり消えたりするもの（警告 1 件）を用意する。出たり消えたりするものは、再び出るたびに `state.time` を変える。
- 出ている間に警告から重大に上がり、また警告に下がるもの（1 件）も用意し、変わった時刻で `state.time` を書き換える（実機で見た動き）。
- 名前と moid は、モックのインベントリ（`mocks/mock_inventory.py`）の対象に合わせる。画面写真に使う `SCREENSHOT_HOSTS`（`host-9001` など）に合わせる。
- モックが空の一覧を返す前提のテスト（`tests/test_alarm_collector.py:104-112` の `test_empty_and_mock`）を直す。
- 画面写真の e2e は `SCHEDULER_ENABLED=false` でバックエンドを起動する（`frontend/playwright.config.ts:72`）ので、アラームの取得は動かず、モックを替えても「現在のアラーム」の欄の画面写真（`frontend/e2e/screenshots.spec.ts:303-312`）は変わらない。PR B では画面写真を撮り直さない。

モックモードで手で起動すれば、開いた区間と閉じた区間の両方が画面で見える。ただし e2e の画面写真では取得が動かないので、PR C で「期間中のアラーム」の欄を撮るときは、e2e の準備で区間の行を DB に入れるか、時刻を固定したモックの取得を流す手当てが要る（PR C で決める）。

### テスト

- 差分の規則（2 章の表の各行）を、`store_alarm_result` と `invalidate_snapshot` を直接呼んで確かめる。特に「取得失敗の後に成功してもアラームが残っていれば区間は続く」「`instance_uuid` が変わると `unknown` で閉じる」「リースを失った書き込みは区間に触れない」を固定する。
- 重要度が変わって（上がる場合と下がる場合の両方）`state.time` が変わっても区間が分かれず、`triggered_at` は変わらずに `last_triggered_at` と `max_severity` が進むことを確かめる（実機で見た警告→重大の動きをそのまま使う）。
- 解消のあと、`state.time` が変わって再び現れると、別の区間になることを確かめる。
- 「invalidate → 再取得（同じ `state.time`）→ 同じ行が開き直り、`gap_count` が 1 になる」「`cleared` の後に同じ `state.time` で現れると開き直る」を確かめる。
- vCenter の入れ替え（`instance_uuid` が変わる）で、古い区間を閉じてから同じ `alarm_key` の新しい区間を開き、部分一意索引に当たらないことを確かめる。
- 保持期間で、閉じた古い区間だけが消え、開いている区間が残ることを確かめる。
- `.env.example` の保持期間の並び（108-126 行）に `ALARM_HISTORY_RETENTION_DAYS` を足す。
- PostgreSQL と SQLite の両方で通す（今の `tests/test_vcenter_alarms.py` と同じ扱い）。

## 3. 区間の API（PR C）

`api/routes/alarms.py` に、viewer 以上が使える `GET /api/alarms/history` を足す。

| 引数 | 内容 |
|---|---|
| `from`・`to` | 必須。期間（UTC）。最大 90 日にする（タイムラインの `API_RANGE_MAX_SPAN_MS`、`frontend/src/datetime/apiRangeLimit.ts:4` とそろえる） |
| `vcenter_id` | 省略可 |
| `entity_moid` | 省略可。指定するときは `vcenter_id` も要る（`/active` と同じ） |
| `severity` | 省略可。`red` か `yellow`。`max_severity` で絞る |
| `cursor` | ページの続き |

- 返すのは、期間と重なる区間である。条件は `triggered_at < to` かつ `last_seen_at >= from` とする。解消した時刻の上限（`ended_at`）ではなく下限（`last_seen_at`）で比べるのは、確かに出ていたと言える区間だけを返すためである。開いている区間も同じ条件で絞る。取得が続いている区間は `last_seen_at` が今に近いので落ちず、収集が止まって開いたまま残った区間は、最後に見えた時刻より後の期間には出ない。
- 並び順は、重大を先に、次に `triggered_at` の新しい順、最後に `id` にする。1 ページ 50 件、カーソルは並び順の鍵をすべて含む `(max_severity, triggered_at, id)` にする。
- ページを読む間に `max_severity` が警告から重大に上がると、その区間は飛ばされることがある。期間中の一覧は調査の手掛かりで、取りこぼしは「更新」で解消できるので、これは許容し、API の説明に書く（`/active` のように 409 にはしない。2 分ごとに取得が進むたびに続きが読めなくなるため）。
- 区間ごとに、`state` を `open`（開いていて、vCenter の状態が `ready`）・`open_unknown`（開いているが、取得が途切れている）・`cleared`・`unknown` のどれかで返す。`open` と `open_unknown` は、`/active` と同じ `_status` で決める。
- 期間に重なる区間の数を、重大と警告に分けて返す（1 ページ目だけ）。

## 4. 区間の画面（PR C）

### タイムライン

今の「現在のアラーム」の欄はそのまま残し、その下に「**期間中のアラーム**」の欄を足す。表示期間と、vCenter・対象の絞り込みに従う。

- 見出しの横に「重大 N 件・警告 M 件」を出す。重大が 1 件以上なら、今の欄と同じ `badge--critical` を付ける。
- 一覧の列は、vCenter、重要度（最大）、アラーム、対象、発生、解消、状態、とする。
  - 解消の列は `cleared` なら「`last_seen_at` 〜 `ended_at` の間」と出す。2 つの差が取得の間隔の 2 倍以下なら、`ended_at` だけを出す。
  - 状態の列は「発生中」「状態不明（最終確認 …）」「解消」「不明（接続先の変更など）」とする。
  - 表示期間より前に発生していたものは、発生の列に「期間より前」と添える。
- 説明文に「アプリが 2 分ごとに取得した結果から作った区間です。収集を始める前の状態と、収集が止まっていた間の変化は分かりません。」と書く。
- 欄は今の欄と同じく `details` で畳む。表示期間に「今」が含まれる場合は、現在の欄と内容が重なるが、両方出す（今の欄は取得状態を、期間中の欄は経過を見るためのもの）。

### 画面の構成との関係

[タイムラインの導線と表示優先度の改善プラン](2026-11-29-timeline-ui-navigation.md)は、時点の違う情報（現在のアラーム、選択期間の出来事、保存時点の結果、別途取得する情報）を取り違えないこと、時系列リストまでのスクロールを減らすことを求めている。本書の欄もこれに従う。

- 「期間中のアラーム」は、初期表示では畳み、見出しの件数だけで伝える。時系列リストより前に大きな表を出さない。
- 見出しに「選択期間」であることを出し、「現在のアラーム」と見分けられるようにする。
- 保存したスナップショットの結果を開いたときは、区間は保存されていないので、表示時に区間の表から引き直す。影響範囲や構成の差分と同じく「別途取得」と分かる表示を付ける。区間が保持期間を過ぎて消えていれば、その旨を出す。
- 欄を置く位置は、PR C を作る時点の `TimelinePanel.tsx` の並びに合わせ、上の計画と食い違う場合は利用者に確かめる。

### イベントの一覧とのつながり

区間の行から、同じ対象・同じ時刻の前後でタイムラインを開くリンクを付ける。今のタイムラインの条件（`buildTimelineHash`）を使う。

### 確認

[frontend.md](../development/frontend.md) の確かめる観点に従い、明暗両テーマ、狭い幅、0 件、取得失敗、ページの続きを確かめる。PR にはモックモードのスクリーンショットを付ける。

## 5. 実行中のタスクの収集（PR D）

### 取り方を先に確かめる

型だけでは次の 2 点が決まらない。PR D の最初に、vcsim と実機の両方で確かめ、結果を本書の 5 章に書き足してから実装する。

1. **`TaskManager.recentTask`** に、収集アカウントのセッションが起こしていないタスク（他の利用者やシステムが起こした実行中のタスク）が入るか。入るなら、`recentTask` の `vim.Task` の `info` を PropertyCollector の 1 回の `RetrievePropertiesEx` で読める。
2. **`TaskHistoryCollector`** に `state=[queued, running]` だけを渡し（`time` は省く）、何日も前から止まっているタスクも取れるか。

1 が使えるなら 1 を、使えなければ 2 を採る。2 を採る場合は、`time` で絞ると古くから止まっているタスクを取りこぼすので、`time` は付けない。どちらも使えなければ、`ManagedEntity.recentTask` を全対象から読む形を検討し、本書を直してから進める。

**確かめた結果（2026-12-02、UTC、実機 vCenter 8 の `vcenter8-01`）。** 収集アカウントのセッションから読み取りだけで、2 つの方法を 30 秒ごとに約 20 分読み比べた。利用者が vSphere Client（別のセッション）から VM のクローンを起こした。

| 項目 | `TaskManager.recentTask` | `TaskHistoryCollector`（`state=[queued, running]`、`time` なし） |
|---|---|---|
| 別のセッションが起こした実行中のタスク | 見える（`task-310`、`VirtualMachine.clone`、`vm-76`） | 見える |
| 状態・操作・対象・待ち始めと開始の時刻・理由（`TaskReasonUser`） | 取れる | 取れる |
| `progress` | 取れる（41% → 84%） | 取れない（常に空） |
| 21 分を超えて動いているタスク | 残り続ける | 残り続ける |
| 完了したタスク | 完了から約 10 分は `success` などの状態で残る（`VirtualMachine.reconfigure` の 2 件が 17:23 ごろ完了し、17:33 には消えた） | 出ない |

この結果から **1（`recentTask`）を採る**。別のセッションのタスクが見え、6 章で画面に出す進み具合が取れるからである。読み方は、`recentTask` の `vim.Task` の `info` を、`property_spec()` で作った 1 回の `RetrievePropertiesEx` で読む形にする。

- `recentTask` には完了したタスクも約 10 分残るので、`info.state` が `queued` か `running` のものだけを残す。完了したタスクは案 3a のイベントで扱う。クローンも、完了の直後（17:47）は `state=success`・`progress` が空で残り、17:57 には `recentTask` から消えた。vSphere Client の「最近のタスク」から消えたのと同じころである。
- クローンには子タスクが無く、`parentTaskKey`・`rootTaskKey` は空だった。子タスクを持つ操作での形は確かめていない。
- 何日も前から止まっているタスクが `recentTask` に残り続けるかは、確かめていない（21 分までは残った）。残らないと分かった場合は、`TaskHistoryCollector` で補う形を検討する。

### 収集の場所

アラームと**同じ子プロセス・同じ接続**で読む。

- 2 分ごとに接続を 2 回張らずに済む。vCenter のセッション数と、子プロセスの数・時間の上限（同時に 2 つ、30 秒）をそのまま使える。
- 子プロセスの応答を `{"alarms": ..., "tasks": ...}` にし、それぞれに成功か失敗を持たせる。**片方の失敗でもう片方を失敗にしない。** タスクの取得に失敗しても、アラームの現在値と区間は通常どおり更新する。
- リース・`generation`・`instance_uuid` は、今の `VCenterAlarmSnapshot` の行をそのまま使う（vCenter ごとの取得の単位として扱う）。
- 今の子プロセスは最後に JSON を 1 回だけ書き（`collectors/alarms.py:287`）、親は期限で子を止めると応答をすべて捨てる（`collectors/alarms.py:249-262`）。このままでは、タスクの読み取りが遅いだけで、読み終えたアラームの結果まで失われる。そこで次のようにする。
  - アラームを先に読み、結果を 1 行目に書いて flush する。タスクの結果は 2 行目に書く。
  - 親は行ごとに読み、期限が来たら、読めたアラームの結果だけを使い、タスクは失敗として扱う。
  - 子プロセスの中でも、タスクの読み取りには「残り時間から余裕を引いた期限」を持たせ、超えたらタスクだけ失敗の行を書いて終わる。
- 実機でアラームとタスクを合わせて 30 秒に収まることを確かめる。収まらない場合に期限を延ばすときは、子プロセスの期限（`services/alarms.py:27`、30 秒）、watchdog（`collectors/alarms.py:273`、35 秒）、リース（`services/alarms.py:28`、60 秒）の 3 つを合わせて直す。

### 設定

`VEA_RUNNING_TASKS_ENABLED`（既定は有効）を足す。ジョブは `VEA_ALARMS_ENABLED` と `VEA_RUNNING_TASKS_ENABLED` のどちらかが有効なら動き、子プロセスは有効な方だけを読む。片方だけ止めたいとき（アラームは見たいが、タスクは件数が多くて重い、など）に使う。

- ジョブの登録の条件（`jobs/scheduler.py:343`）と、アラームの状態を `disabled` にする条件（`api/routes/alarms.py:104`）を、それぞれの設定で見るように分ける。
- アラームを読まなかった取得では、`store_alarm_result` は現在値の一覧と区間に触れない。読まなかった結果を「0 件で成功」と扱うと、すべての区間が `cleared` で閉じてしまう。リースの解放と `last_attempt_at` だけは今までどおり更新する。
- タスクの結果は、現在値の行のリースの条件付き UPDATE が当たったとき（`RETURNING`）だけ、同じトランザクションで書く。失敗の経路でも UPDATE は走る（`services/alarms.py:132,145`）ので、その結果を見てから書く。
- `vcenter_task_snapshots` の行は、`claim_alarm_read` の中で、vCenter の行のロック（`services/alarms.py:57-62`）を持ったまま、**現在値の行とは別に**有無を確かめて作る。現在値の行を作る分岐（78-83 行の `if existing is None`）に入れるだけでは足りない。アラームをすでに収集している環境では現在値の行がもうあるので、この分岐を通らず、タスクの行が作られないからである。同じロックの中で作るので、書き込みに upsert は要らない。移行で既存の vCenter の行を埋めることはしない（最初の取得で作られる）。テストに「現在値の行が既にある vCenter でも、最初の取得でタスクの行ができて結果が保存される」を足す。
- 環境変数の名前は既存に合わせる。収集の切り替えは `VEA_ALARMS_ENABLED` にそろえて `VEA_` を付け、保持期間は既存の `*_RETENTION_DAYS` にそろえて付けない。

### 保存

新しい表 `vcenter_task_snapshots` を足し、vCenter ごとに 1 行で、最新の一覧と状態を持つ。

| 列 | 内容 |
|---|---|
| `vcenter_id` | 主キー、`vcenters.id` への外部キー、`ON DELETE CASCADE` |
| `instance_uuid` | 取得したときの vCenter |
| `last_success_at`・`last_failure_at` | タスクの取得の成否。アラームとは別に持つ |
| `snapshot_id` | 一覧の指紋（`progress` を除く）。最初の案ではカーソルの検証に使う予定だったが、カーソルを keyset にしたので API は読まない。一覧が変わったかを後で見分けるために残す |
| `truncated`・`dropped_count` | 上限で捨てたかと、捨てた件数 |
| `items` | JSON の一覧（下の表） |

`items` の 1 件:

| 項目 | 元 |
|---|---|
| `task_key` | `info.key`（`task-123`） |
| `operation` | `collectors/tasks.py` の `_operation` |
| `state` | `queued` か `running` |
| `entity_moid`・`entity_type`・`entity_name` | `info.entity`・`info.entityName` |
| `queued_at`・`started_at` | `queueTime`・`startTime` |
| `progress` | `progress`（無ければ空） |
| `cancelable` | `cancelable` |
| `reason`・`user_name` | `_reason_label` と、`TaskReasonUser` の `userName` |
| `parent_task_key`・`root_task_key` | 子タスクを親にまとめて見せるため |

- 実行中のタスクは履歴に残さない。終わったタスクは、案 3a のコレクタが `task.<結果>.<操作>` のイベントとして取り込むので、二重に記録しない。
- 件数の上限は 500 件とする。超えたときは、開始（待ち行列のものは待ち始め）が古い順に 500 件を残す。長く止まっているタスクがこの機能で最も見せたいものなので、古いものを優先して残す。閾値に依らないので、閾値を変えても残す対象はずれない。捨てたときは `truncated` と `dropped_count` を書き、画面に出す。
- `invalidate_snapshot` で、この表の一覧も空にする。

### API

- `GET /api/tasks/running/summary`: vCenter ごとの状態、実行中・待ち行列の件数、長時間の件数。
- `GET /api/tasks/running`: 一覧。`vcenter_id`・`entity_moid` で絞れる。`task-123` のようなタスクのキーは vCenter ごとの番号で、別の vCenter に同じキーがあり得る（完了したタスクのイベントも `uq_event_collector_vmware_key`、`db/models.py:229` で vCenter ごとに識別している）。そのため、タスクを指す鍵には必ず `vcenter_id` を含める。
  - 親ごとのまとまりの鍵は `(vcenter_id, root_task_key)`（`root_task_key` が無ければ自分の `task_key`）にする。
  - 並び順は、長時間のものを含むまとまりを先に、次にまとまりの中で最も古い開始の順にする。まとまりの中は開始の古い順に並べる。
  - ページはまとまりの境で切り、親と子が別のページに分かれないようにする。
  - カーソルは keyset にする。1 ページ目の判定の時刻と、最後に返したまとまりの並びの鍵 `(長時間を含まない, 最古の開始, vcenter_id, 根のキー)` を持ち、2 ページ目以降は同じ時刻で長時間を判定して、その鍵より後のまとまりから返す。位置のタスクが終わっても 409 にはしない。壊れた・改ざんしたカーソルは 422 にする（最初の案は `(vcenter_id, task_key)` で位置を示し、消えたら 409 だったが、実行中のタスクは頻繁に終わるので改めた）。
  - テストに「別々の vCenter に同じ `task_key` と `root_task_key` があるとき、まとまりが混ざらず、ページの続きも取り違えない」を足す。

状態（`disabled`・`pending`・`failed`・`stale`・`ready`）の決め方は、アラームの `_status` と同じにする。

### 長時間の判定

- `VEA_RUNNING_TASK_LONG_MINUTES`（既定 30）を足す。`running` で `started_at` からこの時間を超えたもの、`queued` で `queued_at` から 10 分を超えたものを「長時間」とする。待ち行列の 10 分は固定にする。待ちが 10 分続くのは閾値に関係なく異常なので、設定を増やさない。
- 新しい環境変数（`VEA_RUNNING_TASKS_ENABLED`・`VEA_RUNNING_TASK_LONG_MINUTES`）を `.env.example` に足す。
- 判定は API の応答のときに行い、保存しない。閾値を変えてもすぐ反映される。
- 30 分にするのは、通常の vMotion や電源操作は数分で終わり、30 分を超えるものは調査の対象になりやすいからである。大きな VM のクローンやスナップショットの統合では超えることがあるので、運用の文書（`docs/operations/backend-operations.md`）に、閾値を環境に合わせて変えられることを書く。実機で確かめたクローン（約 25 分）も、この閾値に近い長さだった。
- 進み具合（`progress`）が止まっているかの判定は、前回の値との比較が要るので本書では扱わない（7 章）。

### モック

モックモードでは、実行中 2 件（うち 1 件は長時間）と待ち行列 1 件を返す。

## 6. 実行中のタスクの画面（PR E）

- **ダッシュボード**: 今の「現在のアラーム」の下に「実行中のタスク」を足す。vCenter ごとに実行中・待ち行列・長時間の件数を出し、タイムラインへのリンクを付ける。
- **タイムライン**: 「現在のアラーム」の欄の下に「実行中のタスク」の欄を足す。vCenter と対象の絞り込みに従う。
  - 列は、vCenter、操作、対象、状態、開始（または待ち始め）、経過、進み具合、理由、とする。
  - 長時間のものは、経過の列にバッジを付ける。色は原色を避け、彩度を落とした濃い色と白い文字にして、明暗両テーマで確かめる。
  - 子タスクは、親の行の下に字下げして出す。
  - 説明文に「完了したタスクは、イベント（task.*）として一覧に入ります。」と書き、案 3a の行との関係を示す。
- 確認は 4 章と同じ観点で行い、PR にスクリーンショットを付ける。
- 経過はブラウザの時刻で、長時間（`is_long`）はサーバーの時刻（1 ページ目の `as_of`）で決まる。前回値（failed・stale）の vCenter の行は、API の並びでは長時間を含むまとまりとして先頭に来ることがあるが、画面ではバッジを出さず、経過も最終取得の時点で数え、取得状態の表の長時間の件数も「—」にする（API は変えない）。
- e2e は収集を止めて起動するので、画面写真では実行中のタスクは「収集無効」になる。一覧の見た目は Vitest で確かめる。

## 7. 範囲外（後続）

- インシデント・タイムラインのスナップショット・調査資料の出力に、アラームの区間や実行中のタスクを写すこと。案 7・案 10 の側で、写す範囲と大きさの上限を決めてから行う。
- 案 5（[既知の障害パターン](2026-11-23-event-patterns.md)）の判定に、アラームの区間や長時間のタスクを使うこと。
- 実行中のタスクの進み具合が止まっていることの検知、実行中のタスクの履歴。
- アラームの区間を `AlarmStatusChangedEvent` と突き合わせ、解消の時刻を正確にすること。
- 重大・警告以外（`gray`・`green`）の記録。

## 8. 確認方法

- PR B: 2 章の「`triggered_at` の動きを先に確かめる」の結果を本書に書く。2 章のテスト。モックモードで起動し、10 分以上動かして区間が開閉することを DB で確かめる。実機で、既知のアラームを確認済みにする・解消させる操作をして、区間が閉じることを確かめる。
- PR C: API のテスト（期間の重なりの条件、`open_unknown` の判定、重要度の境をまたぐページ、`entity_moid` の絞り込み、90 日の上限）。`tests/test_route_policy.py` の権限の一覧に `/api/alarms/history` を足す。画面のテスト（Vitest）。モックモードのスクリーンショット。
- PR D: 5 章の「取り方を先に確かめる」の結果を本書に書く。vcsim でタスクを動かして取得を確かめるテスト。片方の失敗がもう片方に波及しないテスト（タスクの読み取りが期限を超えても、アラームの結果は保存される、を含む）。アラームを無効にしてタスクだけを読んだとき、区間が閉じないテスト。`tests/test_route_policy.py` に `/api/tasks/running*` を足す。実機で、長く動くタスク（大きめの VM のクローンなど）を起こし、一覧に出ることと、取得が 30 秒に収まることを確かめる。
- PR E: 画面のテストとスクリーンショット。

## 9. リスク

- **区間の誤った解消**: 2 章の規則（同じ `instance_uuid`・同じ `generation` の成功どうしだけで差分を取る）を外すと、接続の変更や取得の失敗のたびに「解消」が記録される。テストで固定する。
- **区間の行の増え方**: 出たり消えたりを繰り返すアラームが多い環境では、2 章の見積もりのとおり行が増える。保持期間で調整できるようにした。
- **タスクの取り方**: 5 章の確認で、どちらの取り方も使えないと分かる可能性がある。その場合は PR D の前に本書を直す。
- **取得時間**: タスクを同じ子プロセスで読むので、アラームだけのときより時間がかかる。30 秒を超える環境では、アラームまで取れなくなる。PR D の実機確認で時間を測り、足りなければ期限を分けるか、タスクを別の子プロセスにする。
- **権限**: タスクの一覧は、収集アカウントから見える範囲に限られる。画面の説明文に、アラームと同じ注意を書く。
