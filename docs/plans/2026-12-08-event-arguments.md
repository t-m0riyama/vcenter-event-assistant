# イベントの引数と fault の保存

最終更新: 2026-12-08

Issue #570（障害調査の機能追加の提案 TSF-10）の計画と記録である。コードの場所は `src/vcenter_event_assistant/` から、plugin-api は `packages/plugin-api/src/vcenter_event_assistant_plugin_api/` から書く。

## 1. 背景

イベントから保存していたのは、種別、整形した本文、重大度、ユーザー、対象、キー、チェーンの ID だけだった（`collectors/events.py` の `normalize_event`）。`EventEx` の引数（`arguments`）と fault は保存していなかった。そのため PDL の検知は、デバイス ID を本文から正規表現で取り出していた（`device_ids.py`）。本文の書式が変わると取り出しに失敗し、デバイスごとに分けられない。タスクの失敗の理由も、本文の文字列としてしか残らなかった。

## 2. 設計の要点

- **列:** `events` に次の 3 列を足す（移行 `6c7d8e9f0a1b`、SQLite と PostgreSQL の両方）。列を足すだけにし、表を作り直さない（SQLite で `events` を作り直すと、`event_entities` が CASCADE で消える）。保存済みの行は NULL のままで、後から補完しない。
  - `arguments`（JSON）: 引数のキーと値の辞書。引数の無いイベントは NULL。
  - `arguments_truncated`（真偽）: 上限で切った・捨てたら真。引数が無ければ NULL。切ったことを辞書の中の特別なキーで表すと、実際のキーとぶつかるおそれがあるため、別の列にした。
  - `fault_type`（文字列 256）: fault の型の名前（`vim.fault.InvalidState` など）。Issue は「JSON の列」としていたが、fault の型で集計するときに SQLite と PostgreSQL で同じ書き方で `GROUP BY` できるよう、文字列の列にした。
- **値の直し方:** `vmware.event_arguments()` が、pyVmomi の値を JSON にできるスカラーに直す。管理対象の参照は moid の文字列（`_moId` 以外の属性を読むと vCenter への通信が起きるため読まない）、日時は ISO 8601、配列は要素を直した JSON の文字列、そのほかの入れ子の値は `str()` にする。NaN と無限大は PostgreSQL の JSON が拒むので文字列にする。SOAP の XML を往復させた実際の型（`string[]` の配列、pyVmomi の日時）で直列化できることをテストで確かめる（PR #399 の教訓）。
- **fault の対象:** 手元の pyVmomi の定義では、`MethodFault` を値に持つ属性は、`EventEx` と `Migration*Event`（8 種別）の `fault`、失敗のイベント（`VmFailedToPowerOnEvent` など 23 種別）の `reason` だった。`reason` が文字列のイベント（`HostShutdownEvent` など）もあるので、属性の名前ではなく、`MethodFault` の値を持つ最初の属性を使う。`TaskEvent.info.error` のような入れ子の fault は読まない（イベントを作った時点では空のことが多い）。
- **上限:** plugin-api の `limits` に 1 か所でまとめる（`limits.fit_event_arguments()`）。アプリは保存のときにも同じ関数を通し、プラグインの値が JSON にできなくても行の挿入を失敗させない。同じキーが 2 回あれば最初の値を残す。

  | 定数 | 値 | 超えたとき |
  |---|---|---|
  | `MAX_EVENT_ARGUMENTS` | 32 個 | 33 個目から後ろを捨てる |
  | `MAX_EVENT_ARGUMENT_KEY` | 128 文字 | キーの末尾を切り `…` を付ける |
  | `MAX_EVENT_ARGUMENT_VALUE` | 1,024 文字 | 文字列の値の末尾を切り `…` を付ける |
  | `MAX_EVENT_ARGUMENTS_BYTES` | 4,096 バイト | 超える引数から後ろを捨てる。数え方は JSON 列の保存形式（UTF-8、`ensure_ascii=False`）と同じ |
  | `MAX_FAULT_TYPE` | 256 文字 | NULL にする（切った型の名前は集計を誤らせる） |

- **plugin-api:** `EventInput` に省略できる `arguments`（キーと値の組のタプル）と `fault_type` を足し、1.9.0 にした。`PLUGIN_API_VERSION` は 1 のまま。組み込みの収集処理も `EventInput` を通して渡す。ワーカーとの受け渡し（`plugins/wire.py`）は、項目の無い JSON（古い版のワーカー）を空として読み、組でないものを捨てる。検証は、組でない引数、文字列でないキー、JSON のスカラーでない値、長すぎる `fault_type` を warning にする。数と長さの上限はアプリが切って記録するので warning にしない。`examples/` は変えずにテストが通る。
- **デバイス ID:** `device_ids.storage_device_id()` は、引数に ID の規則に合う値があればそれを使い、なければ本文から取り出す。引数を読むのは PDL の 2 種別のキー `1` だけである（`STORAGE_DEVICE_ARGUMENT_KEYS`）。根拠は、vCenter 8 のカタログの書式「`Device {1} has been removed or is permanently inaccessible. ...`」（Issue #398 の実機の記録、[PDL の計画書](2026-11-27-pdl-pattern.md) の 1 章）である。実際のイベントは実機で 0 件で、引数の中身は確かめていない。APD の `{1}` は「デバイスまたはファイルシステム」なので含めない。`device` などのキーは根拠が無いので読まない。
- **API:** `GET /api/events/{event_id}`（viewer 以上）を足し、1 件の詳細にだけ `arguments`・`arguments_truncated`・`fault_type` を出す。一覧（`GET /api/events`）とコメントの更新の応答（`EventRead`）には出さない。画面はまだ使わない。
- **LLM への経路:** ダイジェスト、チャット、タイムライン（調査資料とスナップショットの元）には引数を渡さない。匿名化の方針が Issue #555 で決まるためである。`tests/test_event_argument_storage.py` で、引数に入れた値がダイジェストの文脈とタイムラインの応答に出ないことを確かめる。ただし PDL の検知のデバイス ID は、これまでどおりタイムラインと調査資料に出る（本文から取れる値と同じ種類の値である）。

## 3. 計測（イベント 1 件あたりの大きさ）

2026-12-08 に、`events` だけを作った空の DB へ同じ形の行を 2,000 件入れ、引数の有無で 1 件あたりの大きさを比べた。本文は PDL の英語の本文（約 150 文字）、対象はホスト 1 台である。SQLite は `VACUUM` の後に `dbstat` で `events` の表のページを数えた。PostgreSQL 16 は `VACUUM FULL` の後に `pg_column_size(行)` と `pg_table_size` を見た。

| 場合 | 引数の JSON | SQLite の表 / 件 | 増分 | PostgreSQL の行 / 件 | 増分 |
|---|---|---|---|---|---|
| 引数も fault も無い | — | 374.8 B | — | 352 B | — |
| PDL（引数 2 つ） | 71 B | 458.8 B | +84 B | 425 B | +73 B |
| 失敗のイベント（fault の型だけ） | — | 411.6 B | +37 B | 389 B | +37 B |
| EventEx（引数 6 つ） | 142 B | 514.0 B | +139 B | 499 B | +147 B |
| 上限まで（値 1,024 文字が 3 つ） | 3,105 B | 4,108.3 B | +3,734 B | 3,462 B | +3,110 B |

- 代表的な引数（2〜6 つ）では、1 件あたり 70〜150 バイト増える。引数が無いイベント（`EventEx` 以外の多く）は増えない。
- 上限の行は値を乱数の 16 進にして測った。同じ文字の繰り返しでは、PostgreSQL が値を圧縮し、増分は数十バイトになった。
- 4,096 バイトの上限では、値 1,024 文字の引数が 3 つで、4 つ目は全体の上限で捨てられる。

## 4. 後続

- 画面で引数と fault の型を見せるか（今回は API だけ）。
- 障害パターンの条件に引数を使うこと（Issue の「今後のパターンの追加」）。
- ダイジェスト・チャット・調査資料に引数を渡すか（Issue #555 の匿名化の方針の後）。
- `ExtendedEvent` の `data`（キーと値の組、値は文字列）は同じ形だが、今回は保存しない。
- PDL のほかの種別（`.noopens` など）と APD で、引数のどのキーに何が入るかは、実機のイベントで確かめてから足す。
