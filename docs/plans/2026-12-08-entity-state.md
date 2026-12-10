# 現在の状態を取得して記録する（VM とホストの状態）

最終更新: 2026-12-09（3.8 に Issue #565 の時刻と NTP を追記）。2026-12-08（計画の改訂 3。Codex のレビューの指摘（持ち越しの判定の時刻、電源が切れた VM の古いスナップショット、項目ごとの変化の幅）を反映。PR B〜E は実装済み）

[障害調査の機能追加の提案レポート](../reports/troubleshooting-features/report.md)（以下「提案レポート」）の提案 TSF-04（[Issue #564](https://github.com/t-m0riyama/vcenter-event-assistant/issues/564)）の計画である。VM のスナップショット、VMware Tools の状態、ゲスト OS のハートビート、ホストの起動時刻・接続の状態・メンテナンスモードを、定期的に読んで保存する。

同じ仕組みを使う Issue #561（ハードウェアのヘルス）、Issue #562（ストレージのパス）、Issue #565（時刻ずれ・証明書・ライセンス）の保存先も、本書の 2 章で決める。Issue #579 の「着手の前に決めること」の 1 にあたる。

コードの場所は、バックエンドを `src/vcenter_event_assistant/` から、テストを `tests/` から書く。行番号は、本書を書いた時点の origin/main（ac3aac3c）のものである。pyVmomi の型は、`uv sync` で入れた `.venv` の定義（`.venv/lib/python3.12/site-packages/pyVmomi/_typeinfo_vim.py`）で確かめた。値の中身は、まだ実機でも vcsim でも確かめていない（13 章）。

## 進捗

| PR | 内容 | 状態 |
|---|---|---|
| A | 本書（改訂 3） | レビュー中 |
| B | 実機の確かめの道具（`scripts/probe_entity_state.py` とテスト）。表と保存には触れない | 実装済み（PR #598）。検証用の vCenter で流し、結果を 9 章に追記した。2.4 の 6 は決定済み |
| C | 状態の表（`inventory_entity_states`・`inventory_entity_state_changes`）、移行、保存、保持期間、収集の状態の列、テスト | 実装済み。模擬（`mocks/mock_inventory.py`）と、正規化の規則のテスト（`reason = powered_off`、missingSet）は D に回した |
| D | 読み取り（関係の直後）、締め切りの取り分、正規化、スレッドの配線、有効フラグの分岐、モック、テスト | 実装済み |
| E | API（対象の状態、要注意の VM、変化の一覧、収集の状態）、文書、CHANGELOG | 実装済み |
| F | スナップショットの大きさ（`layoutEx`） | 未着手（任意。E の後、実機の確かめの後） |
| Issue #561 | ハードウェアの状態とセンサー、ホストとデータストアの `overallStatus`（3.7）。ロードマップの第 4 波の PR 6 | 実装済み（移行なし、画面なし） |
| Issue #565 の 1 | ホストの時刻の差と NTP の設定（3.8）、要注意のホストの API | 実装済み（移行なし、画面なし）。実機の確かめは利用者 |
| Issue #565 の 2 | 証明書とライセンスの期限（3.9）、期限の一覧の API | 実装済み（移行なし、画面なし）。実機の確かめは利用者 |

各 PR は単独でマージでき、テストが通る状態にする。B を最初に置くのは、2.3 の決定に実機の値が要るためである。道具を先に出して結果を見てから、表と保存の形を決める（`docs/development/backend-internals.md:92` の「新しいパスは、読み取り専用の確認の道具で実機を確かめてからマージする」に従う）。PDL の計画（`docs/plans/2026-11-27-pdl-pattern.md`）と同じ順序である。

## Context

現在、VM とホストについて保存しているのは、名前、関係、一部の構成だけである。

- 関係の読み取りは、VM の `runtime.host`・`datastore`・`network` などだけを読む（`collectors/inventory.py:27-41` の `_PROPERTIES`）。
- 構成の読み取りは、ホストの `connectionState` と ESXi の構成、VM の `connectionState`・テンプレートの判定・`config.changeVersion` を読む（`collectors/inventory_config.py:36-40`・`96-105`）。ホストの接続の状態は読んでいるが、保存していない。
- スナップショットの作成と削除は、イベントとタスクとして残る。ただし、イベントの保持期間は既定で 7 日である（`settings.py:91-95`）。8 日より前に作られたスナップショットは、イベントからは見つけられない。
- ホストの再起動は、定期的に集めた情報からは分からない。切断と再接続のイベントで推測するしかない。

提案レポートの見込みは 3 つの場面である。古いスナップショットを持つ VM を一覧にする。ホストが無応答になった後、起動時刻から再起動の有無と時刻を知る。ゲスト OS が応答しなくなった VM を見つける。Issue #553 の詳細画面にも、現在の状態として表示できる。

## 1. 前提（コードで確かめたこと）

### 同期の流れ

- `sync_inventory`（`services/inventory.py:429`）が、有効な vCenter を順に処理する（`_sync_enabled_vcenters`、`services/inventory.py:440`）。
- 読み取りは専用のデーモンスレッドで行う（`read_vcenter_inventory`、`services/inventory.py:115`）。`read()` の中で、締め切りを 1 回だけ決める（`services/inventory.py:354-358`。`inventory_sync_timeout_seconds` の 8 割）。関係の読み取り（`collectors/inventory.py:63`）の後に、`publish`（`services/inventory.py:360` 付近）が構成の読み取りを続ける。
- `publish` は、構成が無効なら戻る（`services/inventory.py:364`）。`_sync_enabled_vcenters` も、構成が無効なら次の vCenter へ進む（`services/inventory.py:498`）。このため、構成を止めると、その中に置いた処理は動かない。
- 関係と構成は、別々の `Future` で結果を返す。構成が失敗しても、関係の記録は残る。
- `_reads` は構成の `Future` を持ち、その `thread` 属性で、スレッドが生きているかを見る（`services/inventory.py:64` の `_reads` の定義と、`:63-65` の `_ConfigFuture` の `thread` 属性）。同時に動くスレッドは `_WORKER_COUNT`（2、`services/inventory.py:54`）までである。
- 間隔は `inventory_sync_interval_seconds`（既定 600、`settings.py:57`）である。スケジューラーの `inventory_sync` ジョブが呼ぶ（`jobs/scheduler.py:421-428`）。

### 段 2 が締め切りを使い切る仕組み

- 段 2（VM の詳細）は、締め切りまで VM の詳細を読み続ける（`collectors/inventory_config.py:184-190` の `read_vm_details` の締め切りの判定）。
- 初回の同期では、比べる元の値が無いので、すべての VM が段 2 の対象になる（`select_vm_details`、`collectors/inventory_config.py:212-232`）。
- 毎晩スナップショットを作るバックアップ製品の環境では、多くの VM の `config.changeVersion` が変わる。構成の計画書（`docs/plans/2026-11-26-config-snapshots.md` の 9 章）も、この場面を書いている。
- したがって、構成の読み取りの後ろに状態の読み取りを置くと、スナップショットを見つけたいまさにその夜に、残り時間が 0 で失敗する。状態の読み取りは構成の前に置く（3.2）。

### 既存の構成の記録

- 今の値の表は `InventoryConfigState`（`db/models.py:252`）である。`(vcenter_id, moid, category)` で一意で、正規化した値（JSON）、値のハッシュ、`change_version`、`verified_at` を持つ。
- 差分の表は `InventoryConfigDiff`（`db/models.py:271`）である。`element`・`element_label`・`attribute`（文字列）、`old_value`・`new_value`（Text）、`truncated`、`changed_after`・`observed_at` を持つ。種類と項目の名前は、表示のための辞書（`services/inventory_config_diffs.py:27-34` の `_CATEGORY_LABELS` と `:35` の `_ATTRIBUTE_LABELS`）で付ける。
- 差分の一覧（`services/inventory_config_diffs.py:129` の `read_config_diffs`）は、`matching`（`:136-142`）で `target`・`changed_after`・`observed_at` だけを絞る。種類では絞らない。差分の API（`:200` の `get_inventory_config_diffs`）も、カードへの添付（`services/incident_timeline_view.py:1326-1333`）も、出力（`services/incident_timeline_export.py` の `change.diffs` を写す部分）も、この関数を通る。
- 差分の API の `status`（`ok`・`not_recorded`・`disabled`）と `recorded_since` は、`InventorySyncState.config_first_success_at` と `config_last_success_at` から作る（`services/inventory_config_diffs.py:211-228`）。
- 保存は `persist_inventory_config`（`services/inventory_config.py:53`）が行う。vm_config 専用の分岐を持つ（`:44` と `:97-114`）。`reset` は、vCenter の行を種類を問わず全部消す（`:63-66`）。
- 新しく作られた行は、変化を作らない（`services/inventory_config.py:123-138`。`old is None` のとき `new_rows` に入れるだけ）。
- 大量の変化の警告は、種類ごとに、比べた行が 20 以上あり、半分以上が変わったときに出る（`services/inventory_config.py:240-254`）。
- 保持期間の削除は `purge_old_inventory`（`services/inventory.py:528`）が行う。構成の差分は、`inventory_config_retention_days`（既定 30、`settings.py:75`）で消える（`:541-546`）。関係と管理対象は `event_retention_days` で消える（`:531-540`）。
- 状態の失敗の記録は `_record_failure`（`services/inventory.py:284`）が行う。今は関係と構成の 2 通りだけを分けている（`:299-326` 付近）。読み取りの例外と、利用者へ出す文言は `_READ_ERRORS`（`services/inventory.py:88-97`）にある。
- 構成の読み取りは `inventory_config_enabled`（既定は真、`settings.py:74`）で止められる。

### 読み取りの仕組み

- プロパティは `property_spec(kind, paths)` で作る（`collectors/property_specs.py:19`）。`pathSet` は必ず list にする（PR #399 の注意）。
- 直列化のテストには `tests/collectors/conftest.py:45` の `serialize_retrieve_call` を使う。
- `PropertyRow.get` は、propSet に無いときも、missingSet に入ったときも None を返す（`collectors/inventory_config.py:84-87`）。そのため、状態の正規化では `row.missing` を先に見て、2 つを区別する。
- 確かめの道具は `scripts/probe_inventory_config.py` にあり、テストは `tests/test_probe_inventory_config.py` にある。本書の道具も同じ形にする。
- 模擬の構成は `mocks/mock_inventory.py:102` の `mock_inventory_config` にある。

### pyVmomi の型（`.venv` の定義で確かめた）

| パス | 型 | 補足 |
|---|---|---|
| VM の `runtime.powerState` | `vim.VirtualMachine.PowerState` | 必須（任意ではない） |
| VM の `snapshot` | `vim.vm.SnapshotInfo`（任意） | `rootSnapshotList`（`vim.vm.SnapshotTree[]`）を再帰でたどる |
| `vim.vm.SnapshotTree` の `createTime`・`childSnapshotList` | 日時・再帰の配列 | `name`・`description` は保存しない（3 章） |
| VM の `guest.toolsRunningStatus` | 文字列（`guestToolsNotRunning`・`guestToolsRunning`・`guestToolsExecutingScripts`） | `guest` が未設定のときの返り方は未確認 |
| VM の `guest.toolsVersionStatus2` | 文字列 | 値の一覧は列挙 `vim.vm.GuestInfo.ToolsVersionStatus` の 8 つ（`guestToolsNotInstalled`・`guestToolsNeedUpgrade`・`guestToolsCurrent`・`guestToolsUnmanaged`・`guestToolsTooOld`・`guestToolsSupportedOld`・`guestToolsSupportedNew`・`guestToolsTooNew`）。実機では分布だけを確かめる |
| VM の `guestHeartbeatStatus` | `vim.ManagedEntity.Status`（任意） | VM の最上位のプロパティ（`_typeinfo_vim.py` の `vim.VirtualMachine` の定義）。`summary.quickStats.guestHeartbeatStatus` と同じ型だが、部分型を経由しないため、こちらを使う |
| VM の `layoutEx` | `vim.vm.FileLayoutEx`（任意） | `file[].size`、`snapshot[].key`・`dataKey`・`memoryKey`、`snapshot[].disk[].chain[].fileKey`、`disk[].chain[].fileKey` を持つ（F の PR で使う） |
| ホストの `runtime.bootTime` | `vmodl.DateTime`（任意） | 切断中は None になりうる |
| ホストの `runtime.inMaintenanceMode` | 真偽（必須） | |
| ホストの `runtime.connectionState` | `vim.HostSystem.ConnectionState`（必須） | 既に読んでいるが、保存していない（Issue #564 の本文が保存を求めている） |
| VM の `name`・`summary.config.template`・`runtime.connectionState` | 既存の読み取りと同じ | 持ち越しの判定、テンプレートの除外、名前の写しに使う（3.2 で読む一覧に入れる） |

型の定義にあることを確かめただけである。次の値は、まだ確かめていない。

- `gray` が何を表すか。電源が切れた VM のハートビートがどの値で返るか。
- 入れ子のパスの親が未設定のとき（例: `guest` が無いときの `guest.toolsRunningStatus`）、そのパスが propSet に無いか、None か。
- スナップショットが無い VM で、`snapshot` が propSet に無いか、None か。
- `bootTime` が再起動以外で変わるか。

### プラグイン API の現状

- 状態の種類を外部のプラグインに出す口は無い。`DataKind` は `Literal["event", "metric", "log"]` である（`packages/plugin-api/src/vcenter_event_assistant_plugin_api/__init__.py:32`）。
- 版は `PLUGIN_API_VERSION = 1` である（`__init__.py:31`）。ホストは版の一致を `api_version` で比べる（`validation.py:102`）。`data_kinds` は既知の 3 つだけを受け付ける（`validation.py:130`）。
- 先例がある。CHANGELOG の 1.3.0（`packages/plugin-api/CHANGELOG.md:92`）は、版を上げずに `DataKind="log"` と `CollectionBatch.logs` を足している。

## 2. 決めること

### 2.1 現在の状態の保存先（Issue #561・Issue #562・Issue #564・Issue #565 に共通）

案は 2 つである。

- **案 A: 構成の記録の表に種類を加える。** `inventory_config_states` に `vm_state`・`host_state` などの種類を加え、変化は `inventory_config_diffs` に入れる。
- **案 B: 新しい表を 2 つ作る。** 今の値の表 `inventory_entity_states` と、変化の表 `inventory_entity_state_changes` を作る。読み取りのスレッド、接続、値のハッシュ（`collectors/config_values.py:33`）、正規化の版の考え方は共有する。保存と差分の部分を新しく書く。

前版の「差分の一覧は 3 か所以上に絞り込みが要る」は、誤りだった。差分の API・カードへの添付・出力は、すべて `read_config_diffs`（`services/inventory_config_diffs.py:129`）を通る。種類の条件を `matching`（`:136-142`）に 1 つ足せば、3 つの経路を覆える。保持期間も、`purge_old_inventory`（`services/inventory.py:541-546`）に種類の条件を足せば分けられる。

| 観点 | 案 A | 案 B |
|---|---|---|
| 変更の量 | 小さい。表は増えない。種類の絞り込み（`matching` の 1 行）、保持期間の条件、`persist_inventory_config` の分岐の追加で済む | 大きい。表 2 つ、移行 1 つ、保存の関数、状態専用の失敗の記録、例外の型、API の経路（下の 1 の一覧） |
| 差分の表の形 | 合わない（下の 1） | 合う。状態の表の形を、後続の Issue の形に合わせて決められる |
| 記録の始まりと status | 構成と共有する。状態の読み取りの失敗や有効フラグが、構成の `status`（`disabled`・`not_recorded`）に混ざる（下の 2） | 状態の `status` と `recorded_since` を別に持つ |
| 保存の処理 | 構成専用の作りに、状態を載せる。`reset` は vCenter の行を種類を問わず消す（`services/inventory_config.py:63-66`）。状態の行を別の時刻で保存すると、互いの行を消し合う（下の 3） | 状態専用の保存の関数を持つ。`reset` の範囲が状態の表だけになる |
| 警告 | 同じ。種類ごとの割合の判定に、電源の変化で一斉に変わる値が入る（2.3 の 11） | 同じ（判定の内容は別に決める） |
| 有効・無効 | 読み取りの有効フラグは別に持てる。ただし、保存の分岐は構成と共有する | 有効フラグを別に持てる |
| 保持期間 | 種類の条件を足して別に決められる | 状態専用に決められる |

**推す案は B のままである。** ただし、理由は前版と変わる。次の 3 つが本当の理由である。

1. **差分の表の形が状態に合わない。** `inventory_config_diffs` は、`element`・`element_label`・`attribute`・Text の値・`truncated` を持つ（`db/models.py:271-291`）。構成の差分の値は `diff_config`（`collectors/config_values.py:329`）が作る形である。状態には、`kind = reboot`（再起動）、`occurred_at`（ホストの時計での再起動の時刻）、要素の削除と追加の対、値の大きさの上限の規則が要る。これを同じ表に入れると、構成の差分の意味が変わる。後続の Issue #561（センサー）と Issue #562（LUN）の要素の扱いも、構成の要素（ディスクや NIC の `key`）とは違う。
2. **記録の始まりと status を共有してしまう。** 差分の API の `status` と `recorded_since` は、構成の `config_first_success_at` と `config_last_success_at` から作る（`services/inventory_config_diffs.py:211-228`）。状態を同じ表に入れると、状態の読み取りが一度も成功していなくても構成の `status` が `ok` になるか、逆に、状態の有効フラグを切ると構成の `status` が `disabled` になる。状態には、構成とは別の記録の始まりが要る。
3. **保存の処理が構成専用である。** `persist_inventory_config` は vm_config 専用の分岐を持つ（`services/inventory_config.py:44` と `:97-114`）。`reset` は vCenter の行を種類を問わず全部消す（`:63-66`）。状態を同じ関数に載せると、構成の再設定が状態の行を消し、状態の再設定が構成の行を消す。案 A で保存を分けるなら、結局、状態専用の保存の関数が要る。

案 B の欠点も明記する。次の作業が増える。

- 3 つ目の `Future` と、それを待つ関数（`_read_with_timeout` の拡張）
- `_record_failure` の状態の分岐（`services/inventory.py:284-326`）と、状態専用の列
- 新しい例外の型（状態の読み取りのタイムアウトと、結果が返らないこと）と、`_READ_ERRORS`（`services/inventory.py:88-97`）への追加
- `tests/test_collection_error_records.py` の一覧と、`frontend/src/utils/collectionErrorMessage.ts` の文言
- 変化の一覧の期間の境界の処理、`status` と `recorded_since`、API のスキーマ
- 設定の vCenter の一覧の収集の状態の表示（画面）
- 模擬のモード（`mocks/mock_inventory.py`）

行数の見込みは、PR ごとに 10 章に書く。案 A の変更は、この大部分を省ける。ただし、上の 1〜3 の問題を解くために、結局は分岐と専用の保存が要る。

### 2.2 状態を出力する種類をプラグイン API に加えるか（利用者が決める）

**推奨は、今回は加えないことである。** 理由は次のとおりである。

- Issue #561・Issue #562・Issue #564・Issue #565 は、どれも組み込みの pyVmomi の読み取りで取れる。外部のプラグインを通す必要がない。
- `DataKind` を広げると、ホストを先にリリースし、プラグインを後から宣言する順になる。古いホストは、新しい種類を宣言したプラグインを `data_kinds` の検証（`validation.py:130`）で拒む。
- 先例（CHANGELOG 1.3.0）のとおり、版を上げずに広げることはできる見込みである。ただし、`DataKind` を広げた場合の検証への影響は、実装のときにテストで確かめる。
- Issue #579 は、これを「決めること」にしている。本書は推奨を示すだけで、決定は利用者が行う。

**別の案:** `DataKind` に `"state"` を加える。外部のプラグインが状態を出せるようになる。ただし、今の 4 つの Issue の範囲では必要がない。

### 2.3 利用者が決めること

各項目に、選択肢と推奨を付ける。決めるべき時期も書く。「B の後」は、実機の確かめ（PR B）の結果を見てから決めることを表す。

1. **保存先:** 案 B（推奨）か、案 A か（2.1）。
2. **プラグイン API に状態の種類を加えるか:** 加えない（推奨）か、`DataKind` に `"state"` を加えるか（2.2）。
3. **変化の履歴の保持期間:** 30 日（推奨。`inventory_state_retention_days`）か、別の日数か。Issue #577 の材料と合わせて長くするかは後で決める。
4. **状態の有効フラグ:** 構成とは別の `inventory_state_enabled`（既定は真。推奨）か、構成の有効フラグと共有するか。
5. **締め切りの取り分:** 状態の読み取りに、締め切り（`inventory_sync_timeout_seconds` の 8 割の 240 秒）のうち何秒を与えるか。推奨は、状態の読み取りに 60 秒（全体の 300 秒の 2 割）を与え、構成は残りを使うことである。状態が時間切れになったら、状態の失敗として記録し、関係と構成は残す。
6. **ちらつき（ハートビートや Tools の一時的な変化）:** 1 回の観測で変わったら記録する（簡単）か、2 回連続で同じ値になったら確定する（推奨は、実機の結果を見てから）か。2 回確定にする場合は、保留中の値を持つ列が要る。
7. **ホストの起動時刻の許容差:** 差が 60 秒未満の揺れを変化にしない（推奨）か、許容差を置かず、秒の単位で比べるか。許容差を置くと、比べ方はハッシュではなく差の計算になる（3.3）。実機で 2 回読んだ結果で決める。
8. **電源が切れた VM のハートビートと Tools:** 電源が切れていることを表す値（`reason = powered_off`）で記録する（推奨）か、持ち越すか、None にするか。電源を切ると、`vm.power`・`vm.tools`・`vm.heartbeat` の 3 キーが同時に変わる。
9. **`vm.power` の変化を履歴に残すか:** 残す（推奨。対象の欄で、電源の変化を見られる）か、残さないか（イベントと重なる）。Issue #564 の提案にはないキーである。
10. **ホストの接続の状態（`host.connection`）:** 今の値だけを保存する（推奨）か、保存しないか。履歴は、切断と再接続のイベントで分かる。Issue #564 は保存を求めている。このキーだけは、切断中も持ち越さない（読めた値そのものが接続の状態だから）。
11. **毎晩のスナップショット（バックアップ製品）:** スナップショットの数の変化を履歴に残す（推奨は残す。夜ごとに 2 行ずつ増える）か、作成日時が一定より古いものだけを「古いスナップショット」として数えるか。後者なら、`vm.snapshots` に `old_count`（一定の日数より古い数）を加える案がある。
12. **警告の数え方:** キーごとに、そのキーの比べた行に対する割合で数える（推奨）か、電源の変化と同じ観測で変わった Tools とハートビートを数えないか。前者では、VM を一斉に電源オフにすると、Tools とハートビートの警告が出る。それは意図した表示だと説明する。
13. **画面:** 設定の vCenter の一覧の収集の状態に、状態の最後の成功と失敗を出す（推奨）か、画面を変えないか。対象ごとの表示は Issue #553 で行う。
14. **要素が見えなくなったときの扱い:** 要素の行を消し、履歴に残すキーでは「削除」の変化を作る（推奨）か、履歴に残さず行だけ消すか（3.5）。
15. **値の大きさの上限:** 上限はキーごとに決める（3.5）。既定は 1,024 バイトで、`storage.lun`（Issue #562）は 16 KB とする（推奨）か、全キーで同じ値にするか。どちらの場合も、今の値の JSON は切り詰めない（切り詰めると JSON として読めなくなる）。上限を超えたら、キーごとに決めた要約の値に置き換え、`truncated` を真にする。切り詰めるのは、変化の行の `old_value`・`new_value`（Text）だけである（構成の差分の 1,024 文字と同じ）。
16. **警告と失敗に関する規則:** 新しく作られた行は変化を作らない（構成と同じ。確定した規則として扱う）。
17. **保持期間をキーの種類ごとに分けるか:** `inventory_state_retention_days` の 1 つで全キーを消す（推奨。既定 30 日）か、キーの種類ごとに保持期間を設定できるようにするか（例: `storage.lun` の変化の行だけ別の日数）。後者は、`purge_old_inventory` の削除をキーごとに分け、設定を増やす。Issue #562 の計画書の 8 章の 11 は、この決定に従う。

### 2.4 決まったこと（2026-12-08、利用者の決定）

2.3 の 17 項目は、次のとおり決まった。6 と 7 は、実機の確かめ（PR B）の結果で確かめ直す。

| 項目 | 決定 |
|---|---|
| 1 保存先 | 案 B。新しい表を 2 つ作る（`inventory_entity_states`・`inventory_entity_state_changes`） |
| 2 プラグイン API | 今回は `DataKind` に状態の種類を加えない |
| 3 保持期間 | 変化の履歴は既定 30 日（`inventory_state_retention_days`） |
| 4 有効フラグ | 構成とは別の `inventory_state_enabled`（既定は真） |
| 5 締め切りの取り分 | 状態の読み取りに、全体の 2 割（既定の 300 秒なら 60 秒）。PR B で足りなければ見直す。取り分はページの間の打ち切りに使う。読み終えた結果は、取り分を超えても全体の締め切りの内なら保存して警告を残す（PR D のレビューで変更） |
| 6 ちらつき | **1 回の観測で変わったら記録する**（実機の結果を見て、2026-12-08 に決定。9 章の「実機の確かめの結果」）。保留中の値の列は持たない。運用で履歴がちらつきで埋まると分かったら、後から 2 回確定を足す |
| 7 起動時刻の許容差 | 差が 60 秒未満は変化にしない。PR B で揺れの大きさを確かめ、足りなければ見直す |
| 8 電源が切れた VM | ハートビートと Tools は、電源が切れていることを表す値（`reason = powered_off`）で記録する |
| 9 `vm.power` の履歴 | 残す |
| 10 `host.connection` | 今の値だけを保存する（履歴には残さない。切断中も持ち越さない） |
| 11 スナップショット | 数の変化を履歴に残す（`old_count` は加えない） |
| 12 警告の数え方 | キーごとに、比べた行に対する割合で数える。一斉の電源オフで Tools とハートビートの警告が出るのは、意図した表示として説明する |
| 13 画面 | 設定の vCenter の一覧の収集の状態に、状態の最後の成功と失敗を出す |
| 14 要素が見えなくなったとき | 行を消し、履歴に残すキーでは「削除」の変化を作る |
| 15 値の大きさの上限 | キーごとに決める。既定 1,024 バイト、`storage.lun` は 16 KB |
| 16 新しく作られた行 | 変化を作らない |
| 17 保持期間の単位 | `inventory_state_retention_days` の 1 つで全キーを消す |

## 3. 読むプロパティと保存する値

### 3.1 キーと値

状態は、対象ごと・キーごと・要素ごとに 1 行の今の値を持つ。要素（`element`）は、キーの中で同じ対象の複数の部品を区別する ID である。VM とホストのキーは、要素を持たない（`element` は空文字）。要素は Issue #561（センサー）と Issue #562（LUN）で使う（3.5）。

| キー | 対象 | 元の属性 | 値（JSON） | 履歴 | 持ち越し（接続していない場合） |
|---|---|---|---|---|---|
| `vm.power` | VM | `runtime.powerState` | `{"power_state": "poweredOn"}` | 残す（2.3 の 9） | 持ち越す（VM が接続していない場合） |
| `vm.tools` | VM | `guest.toolsRunningStatus`・`guest.toolsVersionStatus2` | `{"running": "guestToolsRunning", "version": "guestToolsCurrent", "reason": null}`。読めない欄は null で `reason = "not_reported"`、電源が切れた VM は `running` が null で `reason = "powered_off"` | 残す | 持ち越す |
| `vm.heartbeat` | VM | `guestHeartbeatStatus` | `{"status": "green", "reason": null}`。読めなければ `{"status": null, "reason": "not_reported"}`、電源が切れた VM は 2.3 の 8 の値（`{"status": null, "reason": "powered_off"}`） | 残す（2.3 の 6） | 持ち越す |
| `vm.snapshots` | VM | `snapshot.rootSnapshotList` | `{"count": 2, "oldest_created_at": "2026-11-01T01:00:00Z"}` | 残す（2.3 の 11） | 持ち越す |
| `host.boot` | ホスト | `runtime.bootTime` | `{"boot_time": "2026-12-01T03:00:00Z"}` | 残す（再起動の行を作る） | 持ち越す |
| `host.maintenance` | ホスト | `runtime.inMaintenanceMode` | `{"in_maintenance": false}` | 残す | 持ち越す |
| `host.connection` | ホスト | `runtime.connectionState` | `{"connection_state": "connected"}` | 今の値だけ（2.3 の 10） | 持ち越さない |

- `vm.tools` と `vm.heartbeat` の値には `reason` のキーを常に入れる（理由が無ければ null）。「読めない」は値の欄を null にし、`reason` で表す（値の欄に `not_reported` の文字列を入れない。PR D のレビューで変更）。
- キーを分けるのは、変化の行を小さくするためである。ハートビートのちらつきが、Tools のバージョンの行を巻き込まないようにする。
- スナップショットの名前と説明は、保存しない。名前には業務の情報が入りうるためである。
- 時刻は、UTC の ISO 8601 の文字列にし、秒の単位にそろえる。`PropertyRow` の値は datetime のまま渡される。既存の `_scalar`（`collectors/config_values.py:37-44`）は datetime を扱えず TypeError になるため、状態の正規化では、日時を文字列にする処理を先に置く。
- `vm.snapshots` の `count` は、`rootSnapshotList` を再帰でたどって数える。深さの上限は 64 段とする（循環の防御）。`oldest_created_at` は、すべてのノードの `createTime` の最小値である。
- VM のテンプレートは除く（`collectors/inventory.py` の `summary.config.template` の判定と同じ）。
- 1 つの VM の電源を切ると、`vm.power`・`vm.tools`・`vm.heartbeat` が同じ観測で変わる。警告の数え方は 2.3 の 12 で決める。

### 3.2 読み方と置き場所

- **置き場所は、関係の読み取りの直後、構成の読み取りの前である。** 同じスレッドで、3 つ目の `RetrievePropertiesEx` を行う。構成の段 2 の締め切りの使い切りを避けるため（1 章）、構成より前に置く。
- **締め切りの取り分。** 状態の読み取りは、締め切りの一部（2.3 の 5 の既定は 60 秒）を与えられる。構成の締め切り（`services/inventory.py:354-358` の `deadline`）は、今までどおり `read()` の始めに決める。構成の締め切りは、状態の読み取りが使った時間を含めた絶対時刻のままにする。状態が時間切れになったら、状態の失敗として記録し、構成は残りの時間で読む。
- **有効フラグの分岐。** 今の `publish`（`services/inventory.py:360-364`）は、構成が無効なら戻る。この分岐の前に、状態の読み取りを行う。状態が有効なら、構成が無効でも状態は読む。`_sync_enabled_vcenters` の `continue`（`services/inventory.py:498`）も、構成と状態の両方が無効のときだけ飛ばす形に変える。
- **Future と待ち合わせ。** 状態の `Future` は、構成の `_ConfigFuture` と同じ形で作る。`_reads` は、スレッドを持つ `Future` を 1 つ持つ。どちらの `Future` がスレッドを持つかは、実装のときに決める（`_reads` の枠は、スレッドが生きている間は空けない）。待ち合わせは、関係を保存した後に行う（`_read_with_timeout` の残り時間の計算を、状態の分も含める）。
- **読むプロパティ。** 状態の読み取りは、次のパスを読む。
  - VM: `name`・`summary.config.template`・`runtime.connectionState`・`runtime.powerState`・`guest.toolsRunningStatus`・`guest.toolsVersionStatus2`・`guestHeartbeatStatus`・`snapshot`
  - ホスト: `name`・`runtime.connectionState`・`runtime.bootTime`・`runtime.inMaintenanceMode`
  - `name`・`runtime.connectionState`・`summary.config.template` は、持ち越しの判定、テンプレートの除外、名前の写しに必要である。構成の読み取りは別の要求なので、そこで読んだ値は使えない。
- **毎回すべてを読む。** `changeVersion` による絞り込みは使わない。電源・Tools・ハートビートの変化が `changeVersion` に出るかは確かめていない。
- **パスの失敗。** どれか 1 つのパスが `InvalidProperty` で拒まれたら、状態の読み取りの失敗として記録する。関係と構成は残す。失敗した要求の中のどのパスかは、実機の道具（9 章）で分かるようにする。
- **直列化。** 要求の全体を `serialize_retrieve_call`（`tests/collectors/conftest.py:45`）で直列化し、テストで確かめる（PR #399 の注意）。
- **`missingSet` を見る。** `PropertyRow.get` は、propSet に無いときも missingSet に入ったときも None を返す（`collectors/inventory_config.py:84-87`）。状態の正規化は、`row.missing` を先に見て区別する（3.3 の表）。

### 3.3 propSet に無い・missingSet に入った・None の扱い

`snapshot` や `guestHeartbeatStatus` は任意のプロパティで、propSet に無いことがある。一方、権限などで読めなかったものは missingSet に入る。両者を同じに扱うと、スナップショットを全部消した VM の数が 1 のまま残る。以下をキーごとに区別する。

| キー | propSet に無い（未設定） | missingSet に入った（読めなかった） | None（値が空） |
|---|---|---|---|
| `vm.power` | 持ち越す（必須のはずなので、読めなかったとみなす） | 持ち越す | 持ち越す |
| `vm.tools` | 接続していれば、無い欄を null にし `reason = not_reported` として記録する。接続していなければ持ち越す | 持ち越す（電源が切れた VM は下の行） | 欄を null にし `reason = not_reported` として記録する |
| `vm.heartbeat` | 電源が切れていれば `reason = powered_off`。電源が入っていれば `status` を null にし `reason = not_reported` として記録する | 持ち越す（電源が切れた VM は下の行） | `status` を null にし `reason = not_reported` として記録する |
| `vm.tools`・`vm.heartbeat`（電源が切れた VM） | `reason = powered_off` として記録する（Tools の版は無ければ null） | 持ち越さない。値は読まなくても決まるので `reason = powered_off` として記録する。Tools の版が missingSet なら版は null にする（PR D のレビューで追加） | `reason = powered_off` として記録する（Tools の版は null） |
| `vm.snapshots` | 接続していれば、`{"count": 0, "oldest_created_at": null}` として記録する（1 から 0 への変化が出る）。接続していなければ持ち越す | 持ち越す | `count = 0` として記録する |
| `host.boot` | 接続していれば持ち越し、件数を道具で確かめる（未確認） | 持ち越す | 持ち越す |
| `host.maintenance` | 持ち越す（必須のはずなので） | 持ち越す | 持ち越す |
| `host.connection` | 持ち越さない（必須のはずなので、未設定は読めなかったとみなし、警告を残す） | 警告を残す | 警告を残す |

- `vm.snapshots` の「未設定は 0 件」は、道具で確かめてから固定する。propSet に無いのが「スナップショットが無い」のか「読めなかった」のかは、実機の道具（9 章）で、スナップショットを作る前後の値を見て判定する。
- 入れ子のパス（`guest.toolsRunningStatus`）の親（`guest`）が未設定のとき、パスが propSet に無いか None かは未確認である。道具の出力に、パスごとの「propSet に無い」「missingSet に入った」「None」の件数を入れる。
- 持ち越しは、構成と同じく `verified_at` を動かさない。持ち越したキーの変化は、再び読めた回に `changed_after` として前の `verified_at` を使う。

### 3.4 比べ方と変化の規則

- 値は、辞書・文字列・数値・真偽・None だけにする。列挙は文字列にする。
- 比べるのは、値の JSON から作る `value_hash`（`collectors/config_values.py:33` の方法）である。ハッシュが同じなら、値も `verified_at` も変えない（`verified_at` だけは、観測のたびに進める）。
- 履歴に残すキーで、値が変わったら、変化の行を作る。`old_value` と `new_value` は、既定では値の JSON の文字列である。キーごとに、変化の行に書く内容を決めてよい（3.5）。例えば `storage.lun` は、値の全体ではなく、変わった項目だけを書く（Issue #562 の計画書の 2.5）。
- **再起動:** `host.boot` の値が前の値より新しくなったとき、`kind = reboot` の行を作る。`occurred_at` は、新しい `boot_time` である。ホストの時計の時刻であり、アプリの時計（`changed_after`・`observed_at`）とは別の時計なので、表示の幅とは別に扱う（3.6）。
- **変化の幅:** 構成と同じ意味にする。`changed_after` は前の値の `verified_at`、`observed_at` は今回の観測の時刻である。ただし、値の一部の項目を、ほかの項目より少ない頻度でしか確かめないキーでは、その項目の変化の `changed_after` を、その項目を最後に確かめた時刻にする（`storage.lun` の `operational`・`policy`・`lun_type` は `full_verified_at`。Issue #562 の計画書の 2.5）。行の `verified_at` は、確かめていない項目の新しさを表さないためである。
- **名前の写し:** 変化の行には、`entity_name` と `entity_type` を写す。`inventory_objects` は、削除の処理（`services/inventory.py:535-537`。削除の印の付いた行だけ）で消えるため、結合に頼らない。
- **vCenter の入れ替わり:** `state_instance_uuid` が変わったら、その vCenter の今の値を、この状態の表だけ消して、やり直す。構成の表は消さない（2.1 の 3）。消すのは、本書のジョブが書くキー（3.1 の 7 つ）の行だけである。同じ表に書くほかのジョブ（Issue #562 の `storage.lun` など）の行は消さない。ほかのジョブは、自分の収集の状態の `instance_uuid` で、自分のキーの行だけを消す（3.5 の「消す処理の範囲」）。
- **初回の同期と、新しい VM:** 行が無いときは、変化を作らず、行だけ作る（構成と同じ）。C の PR のテストで、この両方を確かめる。

### 3.5 要素（`element`）と、キーごとの規則

一意のキーは `(vcenter_id, moid, key, element)` とする。`element` は 512 文字までの文字列で、要素が無いキーは空文字にする。

キーごとに、履歴を残すか、比べ方、持ち越し、値の大きさの上限、変化の行に書く内容、保持期間（2.3 の 17 で分ける場合）を決める。

| キー | 要素 | 履歴 | 比べ方 | 値の上限 | 変化の行の内容 |
|---|---|---|---|---|---|
| `vm.power` | なし | 残す | ハッシュ | 1,024 バイト | 値の全体 |
| `vm.tools` | なし | 残す | ハッシュ | 1,024 バイト | 値の全体 |
| `vm.heartbeat` | なし | 残す（2.3 の 6） | ハッシュ（確定のための保留は 2.3 の 6 次第） | 1,024 バイト | 値の全体 |
| `vm.snapshots` | なし | 残す（2.3 の 11） | ハッシュ | 1,024 バイト | 値の全体 |
| `host.boot` | なし | 残す（再起動の行） | 秒の単位の差（2.3 の 7 次第） | 1,024 バイト | 値の全体 |
| `host.maintenance` | なし | 残す | ハッシュ | 1,024 バイト | 値の全体 |
| `host.connection` | なし | 残さない（今の値の行だけ） | 今の値だけ | 1,024 バイト | （行を作らない） |
| `host.sensor`・`host.hardware_status`（Issue #561。3.7） | `id:{id}` か `{sensorType}/{name}`、ハードウェアは `{memory\|cpu\|storage}/{name}` | 状態の変化だけ残す | 状態（`health`・`status`）だけのハッシュ。読み値は今の値だけを毎回新しくする | 1,024 バイト | 値の全体（変わった瞬間の読み値を含む）。消えた要素が 20 件を超えたら要約の行 1 つ |
| `host.overall_status`・`datastore.overall_status`・`host.sensors`（Issue #561。3.7） | なし | 全体の状態は残す。`host.sensors` は今の値だけ | ハッシュ | 1,024 バイト | 値の全体 |
| `storage.lun`（Issue #562） | Issue #562 の計画書の 2.2 の規則。共有の LUN はデバイス ID を小文字にした値、ローカルの LUN はホストの moid で修飾した値（`{host_moid}/{デバイス ID}`）、要約の行は `{host_moid}/*` | パス・`operational`・`policy` の変化を残す | ハッシュ | 16 KB。超えたら `paths` を省いた要約に置き換える | 変わった項目だけ（Issue #562 の計画書の 2.5）。パスの変化と、全体の読み取りでだけ確かめる項目の変化は、`changed_after` が違うので別の行にする。要約の行（`kind = summary`）とばたつきの印を含む |
| Issue #565 時刻・証明書・ライセンス（案） | ホストの時刻は要素なし。ライセンスは、ライセンスのキーの SHA-256 の先頭 32 文字（キーそのものは保存しない） | 期限の変化は残す。時刻のずれは今の値だけ | 期限はハッシュ。時刻のずれは今の値だけ | 1,024 バイト | 値の全体 |

- **要素の長さ。** 要素が 512 文字を超えるときは、SHA-256 の 16 進の先頭 32 文字に置き換え、元の値は今の値の JSON に入れる。どのキーも同じ規則にする。
- **要素が見えなくなったとき。** 対象（ホスト）は見えているのに、要素が観測から消えたら、その要素の今の値の行を消す。履歴に残すキーでは、「削除」の変化を作る（`kind = removed`、`old_value` だけを持つ行）。持ち越し（対象が接続していない）の場合は、消さない。要素の一覧を確かめられる観測は、キーごとに決める（`storage.lun` は、パスの状態だけを読む軽い読み取りでは要素を消さず、全体の読み取りでだけ消す）。2.3 の 14 で、削除の変化を作るかを決める。
- **消す処理の範囲。** 保存の関数は、呼び出し元のジョブが書くキーの集合だけを対象にする。再設定（`instance_uuid` の変化。3.4）、要素の消去、対象の消去（観測に無い moid の行の削除）のどれも、そのキーの集合の外の行には触れない。本書のジョブ（3.1 の 7 キー）と Issue #562 のジョブ（`storage.lun`）は、同じ表に書くが、互いの行を消さない。`services/inventory_config.py:192-195` のように、観測に無い moid の行を種類を問わず消す形にはしない。
- **vCenter 単位の対象。** 時刻やライセンスは、vCenter のどの管理対象にも属さない。`moid` には `ServiceInstance` を使う。今の消す規則（見えない対象を消す）は、`ServiceInstance` を対象にしない。`ServiceInstance` の行は、vCenter が削除されるか、キーが読めなくなったときだけ消す。
- **値の大きさの上限。** 上限はキーごとに決める（上の表と 2.3 の 15）。今の値の JSON は切り詰めない。上限を超えたら、キーごとに決めた要約の値に置き換え、`truncated` を真にする。変化の行の `old_value`・`new_value`（Text）だけは、1,024 文字で切り詰めて `truncated` を真にする（構成の差分と同じ）。センサーや LUN を 1 行 1 要素にするのは、上限を超えないためである。1 つのホストの全センサーを 1 行の JSON にすると、上限を常に超える。
- **行数の見込み。** 要素を持つキーは、ホストごとに数十から数百行になりうる（Issue #561）。上限と保持期間の見込みは、C の PR で測る（7 章）。

### 3.6 時計の扱い

- `changed_after`・`observed_at`・`verified_at` は、アプリの時計である。`occurred_at`（再起動の時刻）は、ホストの時計である。
- 期間の検索は、幅（`changed_after`・`observed_at`）だけを見る。再起動の行の `occurred_at` が幅の外にあっても、表示では `occurred_at` を見せ、幅の内側に入るかは別に扱う。ホストの時計がずれていると、両者は食い違う。
- 規則が決まっていない場合は、次のとおりにする（C の PR のテストで確かめる）。
  - 新しい `boot_time` が、前の値より古くなった（時計の補正など）: 再起動とは扱わず、値だけを入れ替える。警告を残す。
  - 接続中なのに `boot_time` が None だった: 持ち越す（3.3 の表）。
  - 許容差の内側の揺れ: 値を更新せず、`verified_at` だけを進める（2.3 の 7 で決めた場合）。

### 3.7 ハードウェアの状態とセンサー（Issue #561）

ロードマップの第 4 波の PR 6 で実装した。表は本書の 2 つの表をそのまま使い、移行は足していない。画面は作っていない（タイムライン・対象ごとの表示・通知は範囲外）。レビュー（コミット 9445dbf5 への指摘）で直した点は、各項に書き込んだ（制御文字・並べてからの番号・列挙値に無い種類・要素の急な減り・追加の読み取りの分離・読む順・API の絞り込み）。

#### キーと値

| キー | 対象 | 元の属性 | 要素 | 値（JSON） | 履歴 |
|---|---|---|---|---|---|
| `host.overall_status` | ホスト | `overallStatus` | なし | `{"status": "green"}`（`gray`・`green`・`yellow`・`red`） | 残す |
| `datastore.overall_status` | データストア | `overallStatus` | なし | `{"status": "green"}` | 残す |
| `host.sensors` | ホスト | `runtime.healthSystemRuntime` の要約 | なし | `{"available": true, "runtime": true, "numeric_sensors": 90, "hardware_elements": 2, "dropped": 0, "non_hardware_sensors": 0}`。`numeric_sensors`・`hardware_elements` は、それぞれ `systemHealthInfo`・`hardwareStatusInfo` が無いと null。`numeric_sensors` は応答の数値のセンサーの全数（除外した分を含む）、`non_hardware_sensors` はそのうちハードウェアでない種類として要素にしなかった数。要素の急な減りを持ち越した回だけ `"held": ["host.sensor"]` が付く（下の「要素の急な減り」） | 残さない（今の値だけ） |
| `host.sensor` | ホスト | `systemHealthInfo.numericSensorInfo[]` | 下の規則 | `{"name": "CPU1 Temp", "type": "temperature", "health": "green", "reading": 4500, "unit_modifier": -2, "base_units": "Degrees C", "rate_units": null}` | 状態の変化だけ |
| `host.hardware_status` | ホスト | `hardwareStatusInfo` の `memoryStatusInfo`・`cpuStatusInfo`・`storageStatusInfo` | `{memory\|cpu\|storage}/{name}` | `{"category": "cpu", "name": "CPU 1", "status": "green"}` | 状態の変化だけ |

- **状態はキーだけを保存する。** `healthState`・`status` は `ElementDescription` で、`key` を小文字にして入れる（`unknown`・`green`・`yellow`・`red`。ハードウェアの列挙 `HostHardwareElementStatus` は先頭が大文字なので小文字にそろえる）。`label`・`summary` は vCenter の言語で変わるため保存しない。
- **読み値は生のまま。** `currentReading`（long）と `unitModifier`（10 の冪）をそのまま入れ、掛け算はしない（丸めの差で値が揺れないようにする）。`timeStamp`（毎回変わる）は入れない。
- **シリアル番号。** `fru`（`HostFru`。`serialNumber`・`partNumber` を持つ）は読んでも保存しない。ハードウェアの `operationalInfo`（ベンダーの任意の文字列）も保存しない。名前は、利用者が部品を見分ける手がかりなので、そのまま（200 文字まで）保存する。名前にシリアル番号が埋まっている場合は、そのまま残る。ID の無いセンサーで名前が変われば（部品の交換など）、古い要素は `removed`（20 件を超えれば要約の行）として記録され、新しい要素は今の値の行が増えるだけで変化の行は作らない（3.4 の初めての要素と同じ）。道具（9 章）は、シリアル番号らしい名前の件数（`serial_like_names`）だけを出す。
- **数値のメトリクスにはしない。** 読み値は今の値だけで、履歴（時系列）は持たない。
- **制御文字。** 名前・種類・ID・単位・状態のキーなど、保存するすべての文字列から C0 の制御文字（`\x00`〜`\x1f`）と DEL（`\x7f`）を除いてから 200 文字で切る（`_cut`）。PostgreSQL の文字列（`element` の varchar）は NUL を持てず、1 つのセンサーのために状態の保存のトランザクションが毎回失敗するためである。
- **ハードウェアではない種類（2026-12-08 に決定）。** 外すのは、ハードウェアでないと分かっている種類だけにする（除外リスト `NON_HARDWARE_SENSOR_TYPES`。今は `Software Components`。前後の空白を除き、大文字と小文字を区別せずに比べる）。外したセンサーは要素にせず、`host.sensors` の `non_hardware_sensors` に件数だけを残し、`available` の判定にも数えない（ソフトウェアの部品だけを返すホストは「情報が無い」）。それ以外の種類は、pyVmomi の列挙値（`vim.host.NumericSensorInfo.SensorType` の 13 個: `fan`・`power`・`temperature`・`voltage`・`other`・`processor`・`memory`・`storage`・`systemBoard`・`battery`・`bios`・`cable`・`watchdog`）に無いものも要素として記録する。種類の文字列は、ほかの文字列と同じく制御文字を除いて 200 文字で切ったうえでそのまま保存し、要素の ID（`{sensorType}/{name}`）にも使う。
  - 理由: vcsim（govmomi の模擬。値は実機の記録から作られている）は、センサーの種類を `system`・`Processors`・`Software Components` で返す（2 台で 2・8・170 件）。どれも列挙値に無いので、列挙値に無い種類をすべて外すと 1 件も記録されない。実機のハードウェアのセンサーを取りこぼす危険の方が大きいため、外す向きを逆にした（レビューの当初の案から変更）。
  - 残る確かめ: 実機のハードウェアで種類の文字列を確かめられていない。除外リストは、実機の道具（`--sensors`）の出力を見て足す。道具は、種類を列挙値の値・`unlisted`（列挙値に無いが記録する）・`excluded`（除外リストに当たる）に分けて数え、`type_groups enum=… unlisted=… excluded=…` の行に合計を出す（列挙値に無い種類の値そのものは出さない）。

#### 要素の ID の規則

- センサーは、ESXi が `id`（vSphere API 7.0 の version11 から。任意）を返せば `id:{id}`、無ければ `{sensorType}/{name}`。`id`・`sensorType`・`name` は、それぞれ 200 文字で切ってからつなぐ（要素は最大で約 400 文字。512 文字の上限（3.5）の内側）。
- ハードウェアは `{memory|cpu|storage}/{name}`（`name` は 200 文字で切る）。
- **重複。** 同じ ID が 2 つ以上あれば、2 つ目から `#2`・`#3` を付ける（付けた後の ID がすでにあれば番号を進める）。応答の順は観測ごとに変わりうるので、番号を付ける前に並べる。並べる鍵は、センサーは要素の ID、`sensorNumber`（あれば）、`baseUnits`、`rateUnits`、`unitModifier`、状態（最後）、ハードウェアは要素の ID、状態。鍵がすべて同じ要素は、比べる値（状態）も同じなので、入れ替わっても変化の行はできない。付けた件数は警告にせず、ログ（INFO の `host sensors numbered duplicates=N`）だけに出す（同じ名前のセンサーは実機でも普通にあるため）。
- **上限。** キーごとに 1 ホストあたり 1,000 要素まで（`MAX_ELEMENTS_PER_KEY`）。上と同じく並べてから切るので、残る要素は応答の順で変わらない。超えた分は記録せず、`host.sensors` の `dropped` と警告に件数を出す。
- pyVmomi の型は `.venv` の定義（`_typeinfo_vim.py`）で確かめた。`NumericSensorInfo.id` は version11、`sensorNumber` は 8.0.0.1 から。SOAP の直列化は既定の版（2.5）だと `id` を落とすため、テストは 8.0.3 の版で直列化し直した型を使う（`tests/collectors/test_entity_state_sensors.py`）。

#### 比べ方と変化の行

- `host.sensor` は `health`、`host.hardware_status` は `status` だけでハッシュを作る（`StateKeyRule.hash_fields`）。読み値だけが変わった回は、変化の行を作らず、今の値（`value`）を新しくする（`refresh_value`）。この行は `verified_at` だけを進める UPDATE の代わりに、値も書く UPDATE（1 回の executemany）に入れるので、更新する行の数は増えない。
- 状態が変わったときの変化の行には、値の全体を書く（読み値を含む）。上の表の旧案（3.5 の「状態だけ」）から変えた。変わった瞬間の温度や回転数は調査の手がかりになり、行の数は状態の変化の回数だけで増えないためである。
- **一斉の消滅。** 対象のホストは見えているのに、1 回の観測で消えた要素が 20 件（`SENSOR_REMOVAL_SUMMARY_OVER`）を超えたら、要素ごとの `removed` の行の代わりに、要約の行を 1 つ作る（`kind = summary`、`element` は空、`new_value = {"removed": N}`、`changed_after` は消えた行の `verified_at` の最小）。今の値の行は消す。
- 読み値の変化は、大量の変化の警告（3.4。比べた件数の半分以上が変わった）にも数えない。
- **要素の急な減り（応答の欠け）。** 保存の前に（`hold_sudden_drops`）、ホストごと・キーごと（`host.sensor` と `host.hardware_status`）に、今の値の行の数と観測の要素の数を比べる。前回が 10 件以上（`DROP_GUARD_MIN_ELEMENTS`）で、観測が前回の半分未満（`観測 × 2 < 前回`）なら、1 回目はそのキーを持ち越し（行を消さず、変化の行も作らない）、`host.sensors` の値に `"held": [キー]` の印を残して警告を出す（「センサーやハードウェアの状態の要素が前回の半分未満に減ったホストが N 台あり、今回は前回の値を引き継ぎました（次の回も同じなら記録します）。」）。印のあるキーが次の回も半分未満なら、そのまま記録する。「2 回続けて」は、そのキーを観測できた回の続きで判定する（間にセンサーを読めずに持ち越した回が挟まっても、印は消えずに残る）（消えた要素は `removed`、20 件を超えれば要約の行）。元の数に戻れば印は消え、変化の行は作らない（200 → 15 → 200 で変化の行は 0、200 → 15 → 15 で 2 回目に 185 件の要約の行）。印は既存の列（`host.sensors` の値）に置き、移行は足していない。vCenter の作り直し（`state_instance_uuid` が変わった回）は、前回の件数と比べない。
- **`host.sensors` の比べ方。** 取得の要約は、取得できたか（`available`・`runtime`）だけでハッシュを作り（`hash_fields`）、件数と `held` は比べずに値を毎回書き直す（`refresh_value`）。`held` の付け外しや件数の揺れを変化に数えると、20 台以上が同時に持ち越す回と回復の回に大量の変化の警告（3.4）が出るためである。履歴を残さないキーなので、行は増えない。
- **値が上限を超えたとき。** 多バイトの名前や単位で 1,024 バイトを超えたら、`host.sensor` は `{"truncated": true, "name": 先頭 64 文字, "type", "health"}`、`host.hardware_status` は `{"truncated": true, "name": 先頭 64 文字, "category", "status"}` の要約にする（`StateKeyRule.summarize`）。大きさだけの要約（3.5）にすると、今の値から状態が消えるためである。

#### 情報が無いホスト（受け入れ条件 3）

- 物理マシンでも、`runtime.healthSystemRuntime` は返るが数値のセンサーが 0 件で `hardwareStatusInfo` が無いホストがある（検証用の vCenter で観測。理由は確かめていない）。この経路は実運用で普通に起こるものとして扱う。
- そのようなホストは、`host.sensors` に `available: false` の要約を記録し、成功として扱う（警告も出さない）。`host.sensor`・`host.hardware_status` は持ち越す。
- **一時的な 0 件。** 前の回に要素があったホストが 0 件を返したときも持ち越す（行を消さない）。応答の揺れで全要素の削除と再登場の行が出ないようにするためである。弱点として、ずっと 0 件のままのホストでは古い要素が残る。API では、`verified_at` が古いので `carried_over = true` になる。
- `runtime.healthSystemRuntime` が None、または missingSet に入ったホストも同じく持ち越す（None は `available: false, runtime: false` の要約を記録する。missingSet は要約も持ち越す）。
- 切断中のホストは、ほかのキーと同じく 3 キーとも持ち越す。

#### 読み方と時間

- `overallStatus` は、VM とホストの状態と同じ要求で読む（ホストの `HOST_STATE_PATHS` の末尾と、データストアの `name`・`overallStatus`）。ContainerView は複数の型を 1 回の要求で読めるので、データストアを足しても要求の数は増えない。
- **追加の読み取り。** センサーは大きいので、基本の観測（VM・ホスト・データストアの状態）とは別の「追加の読み取り」（`HostStateRead`。センサーは `HostSensorRead`）にする。読み取りのスレッドは、基本の観測を読み終えたらすぐに保存の側へ渡し（`state_future`）、構成を読んでから、追加の読み取りを 1 つずつ読む。結果は読み取りごとの別の `Future` で、保存の側は基本の観測を待った後に、全体の期限（`expires`、読み始めから T）までの残りの時間だけ待って合わせる（`apply_host_read`）。間に合わなければそのキーを持ち越して警告を残す（「ホストのセンサーの読み取りが時間内に終わらなかったため、前回の値を引き継ぎました。」）。スレッドは公開した観測を書き換えず、ホストごとの値（`HostPatch`）と警告だけを返す。合わせる側は、すべてのホストを確かめてから書き換える（途中で失敗しても半分だけ合わせた観測を残さない）。
- **要求の形。** 基本の観測で接続中だったホストの moid を明示した `ObjectSpec` を、20 台ずつ（`SENSOR_PAGE_SIZE`、`maxObjects = 20`）の要求に分けて `runtime.healthSystemRuntime` を読む（ContainerView は使わない）。応答は要求ごとに正規化し、pyVmomi の値を持ち続けない。関係の読み取りの後に消えたホストは要求ごと `ManagedObjectNotFound` になる（vcsim で確かめた）ので、そのホストを外して同じ要求をやり直す（応答に無かったホストと同じく持ち越す）。ほかの例外になった要求は、1 台ずつ読み直して失敗したホストを絞り込み、次の要求へ進む（1 台の異常で、その vCenter のセンサーをすべて読めなくしない。2 回目のレビューの 1）。1 台ずつの読み直しが続けて 3 台失敗したら（`HOST_READ_MAX_CONSECUTIVE_FAILURES`）、接続そのものの失敗とみなして打ち切る（すべての要求が同じ失敗になるときに、読み直しで時間を使い切らない）。
- **状態の保存が待つもの。** 保存の側は、基本の観測を受け取った後、追加の読み取り（構成の後に読む）を期限まで待ってから状態を保存する。そのため、状態の保存は構成とセンサーの読み取りが終わるか期限になるまで待ち、構成が止まった回は、状態の反映が最大で同期の締め切り（T）まで遅れる。全体の所要時間は変わらず、期限を過ぎても保存そのものは打ち切らないので、期限では基本の観測は失われない（センサーは持ち越しと警告。試験 `test_vm_states_are_saved_when_config_and_sensors_run_up_to_the_deadline`）。2026-12-08 にこの形で受け入れた。
  - **停止の取り消し。** 追加の読み取りを待つ間にアプリの停止で取り消されたら、受け取り済みの基本の観測を、4 秒（`_CANCEL_SAVE_SECONDS`。スケジューラが取り消した後に待つ 5 秒の内）に限って `asyncio.shield` で保存してから、取り消しを伝える（追加の読み取りのキーは持ち越し、警告「停止のため、追加の読み取り（センサーなど）を待たずに保存しました。前回の値を引き継ぎました。」）。間に合わなければ保存も取り消して捨てる。停止の合計の時間の決まり（75 秒）は変わらない。基本の観測を受け取る前の取り消しでは、何も保存しない。
  - **接続中のホストが無い回。** 追加の読み取りの対象が無ければ、構成を読む前に結果を空で埋め、保存の側は構成を待たずに状態を保存する（読んでいないセンサーの時間切れの警告も出さない）。
  - **規則の確かめ。** 合わせる前に、追加の読み取りの値がホストのキーの規則（`ENTITY_STATE_RULES` のキーがあり、ホストに当てはまり、要素を持つキーは要素が空でなく、持たないキーは空）に合うかを確かめる（`_check_host_read`）。合わなければその読み取りだけを飛ばして警告にし、基本の観測は保存する。
- **時間の割り振り（T は `INVENTORY_SYNC_TIMEOUT_SECONDS`、既定 300 秒）。** 関係 → 状態（取り分 0.2T、構成の締め切り 0.8T の内）→ 構成（締め切り 0.8T。使える時間は `0.8T − 関係 − 状態` で、センサーでは減らない）→ 追加の読み取り（読み始めから 0.2T まで、かつ 0.95T まで。`_HOST_READ_FRACTION`・`_HOST_READ_END_FRACTION`。Issue #565 で、0.95T までの残りをまだ読んでいない読み取りの数で割った時間も上限に加えた。3.8 の「時間の割り振り」）→ 保存の側の待ちは 1.0T まで。構成が無効なら、追加の読み取りは状態の直後に読む。要求の前とページの間で上限を見て、過ぎていれば読むのをやめ、残りのホストは持ち越して警告を残す（「センサーの読み取りが上限の時間を超えたため、N 台のホストは前回の値を引き継ぎました（次の回はこれらのホストから読みます）。」）。
- **読む順。** 前回センサーを読めた時刻（`host.sensors` の行の `verified_at`。読めなかった回は持ち越すので進まない）の古いホストから読み、一度も読めていないホストを先にする（`sensor_read_times`）。上限で読み切れなかったホストは次の回の先頭になり、毎回同じホストが読み残されることはない。状態は既存の列に置き、移行は足していない。時刻を読めなかったときは moid の順で読む。
  - **失敗したホスト。** 1 台ずつ読み直しても失敗したホスト（`HostReadOutcome.failed`）は、プロセスの中（`services/inventory.py` の `_host_read_failures`、vCenter と読み取りの名前ごと）に試した時刻を覚え、次の回はその時刻を読めた時刻の代わりに使って後に回す（失敗したホストが毎回先頭を塞いで、ほかのホストを飢えさせない）。読めたら忘れる。`host.sensors` の行は持ち越すので `verified_at` は進まない。次の回、覚えているホスト（`HostSensorRead.suspect`）は、ほかのホストの要求の後に、失敗の古い順に 1 台ずつ読む（壊れたホストが健全なホストと同じ要求に入り、毎回まとめて失敗しないようにする）。suspect がいる回は、健全なホストの読み取りを上限までの残りの時間の 3/4 で止め、残りの 1/4 以上（`HOST_READ_SUSPECT_SHARE` = 0.25）を suspect に使う。健全なホストを読み切れなかった回でも suspect は読む（接続そのものの失敗で打ち切った回だけ読まない）。健全なホストが毎回上限を使い切る環境でも suspect は古い順に回って読み直され、suspect が多くても健全なホストは 3/4 の時間を使える。さらに、最後に失敗してから 1 時間（`HOST_READ_SUSPECT_TTL`）が過ぎたホストは忘れて普通の読む順に戻す（取り分の中で読み直せない回が続いても、一時的な失敗のホストをいつまでも後回しにしない。失敗し続けるホストは時刻が新しくなり続けるので後回しのまま）。要求が失敗した時点で上限を過ぎていて 1 台ずつ読み直せなかったホストも、その要求で試したホストとして覚える（応答が遅れてから失敗する場合に、同じ要求が毎回先頭に来ないようにする）。プロセスのメモリだけなので、再起動の後の最初の回は、失敗したホストを一度だけほかのホストと同じ要求で試し、失敗すればまた後に回る。
- **失敗。** センサーの要求が例外になっても、状態の観測は失敗にしない。1 台ずつ読み直しても失敗したホストは持ち越して警告を残す（「センサーを読めなかったホストが N 台あり（SystemError）、前回の値を引き継ぎました（次の回は後に回します）。」）。続けて失敗して打ち切ったときは、読めたホストの値は残し、試していないホストのセンサーの 3 キーを持ち越し、警告に例外の型の名前を残す（「ホストのセンサーを読めませんでした（InvalidProperty）。N 台のホストは前回の値を引き継ぎました。」）。正規化が例外になったホストは、そのホストだけを持ち越す（「センサーの値を正規化できなかったホストが N 台あり、前回の値を引き継ぎました。」）。
- **Issue #565 への形。** （時刻と NTP は 3.8 で実装した。時間の割り振りは 3.8 の規則に変わり、追加の読み取りはセンサー → 時刻の順になった。証明書とライセンスの一覧は 11 章のとおり別の API にする。）ホストの時刻・証明書・ライセンスは、ホストごとの呼び出しが要る。同じ `HostStateRead`（`name`・`label`・`keys`、`read(content, hosts, *, deadline) -> HostReadOutcome`）のクラスを足し、そのキーを `HOST_EXTRA_KEYS`（基本の観測が接続中のホストで持ち越すキー）に加え、`services/inventory.py` の `_host_reads` に並べる。真偽の引数は足さない。
- **測った数字（vcsim）。** 100 台のホスト（各 90 センサー、ID 無し）で、状態の要求は 0.02〜0.04 秒、センサーの要求は 0.55 秒（5 ページ）。読んだ値を JSON にした大きさは約 4.6 MB（1 台あたり約 46 KB）。正規化した値は 1 要素あたり最大 207 バイト。実機の数字は道具（`--sensors`）で測る（9 章）。
- 読み取りの記録のログ: 基本の観測は `inventory state read`（データストアの台数を足した）、追加の読み取りは `inventory host read vcenter_id=… read=sensors elapsed_seconds=… limit_seconds=… hosts=… read_hosts=… elements=…`。

#### 大きさ・行数・保存の時間

- 値の上限は 1,024 バイト（3.5）のまま。名前と単位を 200 文字で切るので、ASCII なら上限の内側に収まる。超えたときは既存の規則（要約の値に置き換え `truncated`）に従う。
- **行数の見込み。** 1 台あたり、要素の無い 5 キーと、センサーの数とハードウェアの数。100 台 × 200 センサーで約 20,500 行（値は 1 行 200〜300 バイト、合わせて約 5 MB）。上限は 1 台あたり 2,005 行。変化の行は状態の変化の回数だけ。
- **SQLite の保存の時間（`persist_entity_states` を直接呼び、100 台 × 200 センサー。読み値を書く場合 3 回・書かない場合 2 回流した値）。** 初回の作成 0.28 秒。変化の無い回 0.41 秒（読み値を書かない場合 0.37 秒）。全センサーの読み値が変わった回 0.40 秒（読み値を書かない場合 0.38 秒）。状態が 1% 変わった回（変化の行 200）0.44 秒。読み値を毎回書く負荷は約 1 割で、同期の間隔（既定 10 分）に比べて小さいため、**読み値は毎回書く**。何回かに 1 回だけ書く設定は足していない。PostgreSQL の保存のテストは CI（data-postgres）で流す想定で、手元では流していない。時間も測っていない。

#### API

- 対象の今の状態（`GET /api/inventory/entity-states`）に、5 キーのラベルを足した（`ホストの全体の状態`・`センサーの取得結果`・`センサー`・`ハードウェアの状態`・`データストアの全体の状態`）。データストアの moid も渡せる。
- 任意の `key` を足した。`key` を渡さないときは要素の無いキーだけを返し、要素を持つキー（`host.sensor`・`host.hardware_status`）は `key` で指定したときだけ返す（ホストごとに数百の要素があるため）。規則に無いキーは 422。要素はキーごとに 1,000 までなので、ページには分けない。
- 変化の一覧（`GET /api/inventory/entity-state-changes`）にも任意の `key` を足した（同じく規則に無いキーは 422）。渡さなければ `host.sensor` などの変化と要約の行（`kind = summary`）も含めて返す。
- 「緑でないセンサーの一覧」の API は足していない（画面と一緒に、後続で決める）。
- `state_object_count`（収集の状態）は、今までどおり VM とホストの台数だけを数える（画面の「VM とホスト N 件」と合わせる）。

#### 設定

- `INVENTORY_STATE_SENSORS_ENABLED`（既定 `true`）。`false` にすると、センサーの要求（追加の読み取り）を出さず、3 キーを持ち越す（`overallStatus` は読む）。状態の記録そのもの（`INVENTORY_STATE_ENABLED`）が無効なら、センサーも読まない。

#### モックと画面写真の種

- モック（`mocks/mock_inventory.py`）は、1 台目のホストだけにセンサー 3 つとハードウェアの状態 2 つを持たせ、ほかのホストは情報が無い要約にする。画面写真用ではない vCenter では、1 台目のファンが奇数の枠で黄になる（状態の変化が 1 つ出る）。データストアは緑。
- 画面写真の種（`dev/screenshot_e2e_seed.py`）は、55 分前の観測で 1 台目のファンを黄にし、今の観測で緑に戻す変化を 1 つ入れる。

### 3.8 ホストの時刻の差と NTP の設定（Issue #565 の 1 つ目の PR）

Issue #565（TSF-05）のうち、ホストと vCenter の時刻の差と NTP の設定を実装した。証明書とライセンスの期限は 2 つ目の PR に回す（11 章）。表は本書の 2 つの表をそのまま使い、移行は足していない。画面は作っていない。

#### キーと値

| キー | 対象 | 元 | 要素 | 値（JSON） | 履歴 |
|---|---|---|---|---|---|
| `host.time` | ホスト | `HostDateTimeSystem.QueryDateTime()` と `ServiceInstance.CurrentTime()` | なし | `{"skew_seconds": 0.06, "round_trip_seconds": 0.05, "uncertainty_seconds": 0.03, "exceeds": false, "threshold_seconds": 30}` | `exceeds` の変化だけ |
| `host.ntp` | ホスト | `config.dateTimeInfo`（`ntpConfig.server`・`systemClockProtocol`）と `config.service.service` の `ntpd`・`ptpd` | なし | `{"protocol": "ntp", "servers": ["ntp1.example.com"], "server_count": 1, "running": true, "policy": "on", "ptp_running": null}` | 値の全体の変化 |

- **差の向き。** `skew_seconds` は「ホストの時刻 − vCenter の時刻」。正ならホストが進んでいる。秒の小数 2 桁に丸める（往復・不確かさも同じ。`-0.0` は `0.0` にする。実機で `-0.0` を観測したため）。超えたか（`exceeds`）は丸める前の差の絶対値で決める（`abs(skew) > しきい値`）。
- **しきい値。** `INVENTORY_STATE_TIME_SKEW_SECONDS`（既定 30 秒、1〜86,400）。読んだときのしきい値を値（`threshold_seconds`）に残す。要注意の判定は記録した `exceeds` で行うので、設定を変えても、次にそのホストの時刻を読むまで判定は変わらない（履歴と一覧が食い違わないようにするため）。
- **比べ方。** `host.time` は `exceeds` だけでハッシュを作り（`hash_fields`）、差の数値は変化の行を作らずに毎回書き直す（`refresh_value`）。差は毎回少し揺れるので、数値を比べると毎回変化の行ができるためである。`host.ntp` は値の全体を比べる。サーバー・動作のほか、`policy`・`protocol`・`ptp_running` が変わっても変化の行ができる（依頼の「サーバーと動作」より広い。どれも設定の変更で、頻度は低いため）。
- **時刻帯。** ホストの時刻は時刻帯つきで返る（実機の vCenter 8.0.3）。時刻帯の無い値は UTC とみなし（`as_utc`）、ログ（INFO の `host time without timezone read as UTC hosts=N`）だけに件数を出す。ほかの時刻帯は UTC に直して比べる。
- **NTP のサーバー。** 報告の順のまま、制御文字を除いて 200 文字で切り（`_cut`）、空の名前は数えない。16 件（`MAX_NTP_SERVERS`）まで記録し、`server_count` は上限を超えても数える。値が 1,024 バイトを超えたら、サーバーの一覧だけを落とした要約（`servers: null`、件数・動作・方針・方式を残す）にする。
- **不明とサーバー無しの区別。** `config.dateTimeInfo` が応答に無い（vcsim）ときは、`servers`・`server_count`・`protocol` を null（不明）にする。`ntpConfig` が無いときは `servers: []`（サーバー無し）。`ntpd` のサービスが無いときは `running`・`policy` を null。`config.dateTimeInfo` か `config.service` が missingSet に入ったら、`host.ntp` を持ち越す。
- **PTP。** `systemClockProtocol`（vSphere 7.0 から）と `ptpd` のサービスの動作を `getattr` で読む。PTP で合わせているホストは、NTP のサーバーが空でもサービスが止まっていても要注意にしない（下の「API」）。`ptpConfig` の中身は読んでいない。

#### 時刻の測り方（往復の補正）

1. 前段: 接続中のホストの `configManager.dateTimeSystem`・`config.dateTimeInfo`・`config.service` を、センサーと同じ 20 台ずつの要求（`read_host_pages`）で読み、NTP を正規化する。
2. 後段: ページの初めに vCenter の時刻（`CurrentTime`）を 1 回読み、単調時計で前後を測って基準にする（往復の中点 `mid`、往復の半分 `half`）。続いてページのホストごとに `QueryDateTime` を呼び、前後の単調時計 `t0`・`t1` を測る。
3. ホストの往復の中点の vCenter の時刻を `基準の時刻 + (ホストの中点 − 基準の中点)` で推定し、ホストの時刻との差を取る（`measure_skew`）。ホストが時刻を読んだのは往復のどこかなので、不確かさは `ホストの往復の半分 + 基準の往復の半分`。
4. 基準はページごと（20 台ごと）に読み直し、同じページの中でも基準から 10 秒（`REFERENCE_MAX_AGE_SECONDS`）がたったら読み直す。手元の単調時計と vCenter の時計の進み方の差を、長い読み取りで積み上げないためである。読み直しに失敗したら、そのページの残りのホストは時刻を持ち越す。

`QueryDateTime` は vCenter がホストに問い合わせる呼び出しなので、PropertyCollector でまとめられず、1 台 1 回になる（実機の vCenter 8.0.3・ホスト 1 台で、差 0.06 秒・往復 0.05 秒。利用者が確かめた）。権限は `QueryDateTime` が System.Read、`CurrentTime` が System.View。

#### 信用できない回の扱い（持ち越す）

次の回は、`host.time` に値を入れずに持ち越す（`patch.keys` に入れない）。`host.ntp` は読めていれば値にする。

- しきい値に近い: `|差の絶対値 − しきい値| ≤ max(不確かさ, 0.005 秒)`（超えたかを決められない）。0.005 秒は丸め（小数 2 桁）の半分で、丸めた表示（例: 30.0）と `exceeds`（例: 30.004 秒で真）が食い違わないようにする。

往復が長いだけでは捨てない。初めは `不確かさ × 2 > しきい値 / 2` の回も捨てていたが、しきい値を小さくした設定（1 秒など）では全ホストが毎回持ち越しになるうえ、差がしきい値から十分遠い回（往復 16 秒で差 300 秒など）まで捨てていた。超えたかの判定は帯の条件で守れるので、帯の条件だけにした（レビューで変更）。往復が長い回の差は、記録した `uncertainty_seconds` の分だけ不確かである。

「不明」の値（`exceeds: null`）を記録する案もあったが、持ち越しにした。理由: (1) 不明の値を書くと、超えた → 不明 → 超えた の揺れが変化の行になる。(2) 持ち越しなら `verified_at` が進まないので、API で `carried_over = true` になり、前回の値が古いことは伝わる。(3) 前回読めた時刻が古いままなので、次の回は先に読まれる。警告（「時刻の差がしきい値に近く、往復の時間による誤差の内にあるため、しきい値を超えたかを決められなかったホストが N 台あり、前回の値を引き継ぎました。」）を残す。弱点: 差がしきい値のちょうど近くに居続けるホストは、毎回この警告が出て値が更新されない。

#### 失敗と時間

- **1 台の失敗。** `QueryDateTime` の例外（`NoPermission`・`ManagedObjectNotFound`・ほか）は、そのホストを `failed` にして次のホストへ進む（「ホストの時刻を読めなかったホストが N 台あり（NoPermission）、前回の値を引き継ぎました（次の回は後に回します）。」）。続けて 3 台失敗したら打ち切り（`HOST_READ_MAX_CONSECUTIVE_FAILURES`）、残りのホストの時刻を持ち越す。前段の要求の失敗はセンサーと同じ扱い（1 台ずつ読み直し、失敗したホストは `failed`）。
- **vCenter の時刻の失敗。** `CurrentTime` が失敗したら、それ以降のホストの時刻は問い合わせずに持ち越す（「vCenter の時刻を読めなかったため（NoPermission）、N 台のホストの時刻の差は前回の値を引き継ぎました。」）。NTP は読む。
- **時刻の窓口が無いホスト。** `configManager.dateTimeSystem` が無いホストは時刻を持ち越して警告を残す。
- **遅いホスト。** 1 台の問い合わせが 5 秒（`SLOW_HOST_SECONDS`）を超えたホストは、値は使い、`HostReadOutcome.deferred` に入れる。保存の側は `failed` と同じく覚え（`_host_read_failures`）、次の回は後に 1 台ずつ読む。遅いホストが毎回先頭でほかのホストを待たせないようにするためである。
- **上限の時間。** 問い合わせの前ごとに上限を見て、過ぎていれば残りのホストを持ち越す（「ホストの時刻の読み取りが上限の時間を超えたため、N 台のホストは前回の値を引き継ぎました（次の回はこれらのホストから読みます）。」）。
- **止められない呼び出し。** 問い合わせの途中では止められない。応答の無い `QueryDateTime` は、接続のソケットの時間切れ（T）まで返らない。その間に期限（T）が来ると、保存の側は時刻の読み取りを待たずに打ち切り、その回は `host.time` と `host.ntp` の両方を持ち越す（「ホストの時刻と NTP の設定の読み取りが時間内に終わらなかったため、前回の値を引き継ぎました。」）。時刻は追加の読み取りの最後に読むので、巻き添えになるのは時刻だけで、センサーはその前に読み終えている（レビューで順を変えた）。ソケットの時間切れで例外が返れば、そのホストは `failed` になり、読み取りのスレッドが失敗を覚える。次の回の読む順を決める前に返っていれば、次の回は suspect として後に回る。読み取りのスレッドは最悪で T の約 1.95 倍まで生き残り、それが同期の間隔を超えると、次の回は「前回の読み取りがまだ実行中です。」（`InventoryReadStillRunning`）として失敗に記録される。実機で起こるかは確かめていない（13 章）。
- **読む順。** センサーと同じ。前回 `host.time` を読めた時刻（`verified_at`。`read_times(session, vcenter_id, "host.time")`）の古いホストから読み、前回失敗・遅かったホスト（`suspect`）は最後に 1 台ずつ、失敗の古い順に読む。センサーの失敗の記憶とは読み取りの名前（`time`・`sensors`）で分ける。
- **suspect の取り分（Issue #561 の `HOST_READ_SUSPECT_SHARE`・`HOST_READ_SUSPECT_TTL` を時刻にも当てる）。** suspect があるときは、健全なホストの段の期限を、上限までの残りの 3/4 にする。時刻の読み取りは前段のページを受け取るたびにそのページのホストへ問い合わせるので、この期限は前段の要求と、ホストごとの問い合わせの前の確かめの両方に効く。残りの 1/4 以上で suspect を 1 台ずつ（要求ごとに vCenter の時刻を読み直して）読む。健全なホストを読み切れなかった回でも suspect は読む（健全なホストの段の「上限超え」の印は suspect の段で戻す）。続けて 3 台の失敗（`_TimePages.time_error`）・前段の接続の失敗（`result.error`）・vCenter の時刻の失敗（`server_error`）のときは読まない（vCenter の時刻の失敗のときは、suspect も「vCenter の時刻を読めなかったため」の件数に入れる）。続けての失敗の数は suspect の段の前に 0 に戻す（健全な段の最後の 2 台の失敗と suspect の 1 台目の失敗で打ち切らない）。suspect を健全なホストに混ぜないのは、遅いホスト（5 秒超）と失敗したホストが、健全なホストの時間を食わないようにするため。最後に失敗・遅かった時刻から 1 時間が過ぎたホストは忘れて普通の順に戻す（読み取りの名前ごと）。失敗の記憶を消すのは、`host.time` を記録できたホストだけ（`forget_key`）。NTP だけ読めた回（持ち越し・vCenter の時刻の失敗など）に忘れると、`host.time` の `verified_at` が進んでいないので次の回に健全な段の先頭に来て、ほかのホストを待たせるためである（レビューで変更）。テストは `tests/collectors/test_entity_state_time.py` の `test_suspects_get_a_share_of_the_limit_even_when_healthy_hosts_use_it_up`・`test_many_suspects_rotate_oldest_first_without_starving_healthy_hosts`。

#### 時間の割り振り（時刻を飢えさせない）

- 追加の読み取りは、センサー → 時刻の順に読む（`_host_reads`）。時刻の `QueryDateTime` は途中で止められないので、最後に置いて、止まったときの巻き添えを時刻だけにする。初めは「軽い方を先に」と時刻を先にしていたが、レビューで変えた。
- 1 つの読み取りの上限は、`min(読み始め + 0.2T, 読み始め + (0.95T までの残り) ÷ まだ読んでいない読み取りの数, 0.95T)`。前の読み取り（センサー）は残りの半分までしか使えず、後の読み取り（時刻）は前が使い残した分を使える。既定（T = 300 秒）で関係・状態・構成に 30 秒かかった回は、センサーの上限は `min(60, 255 ÷ 2)` = 60 秒。センサーが 60 秒を使い切っても、時刻の上限は `min(60, 195)` = 60 秒で、時刻は 0.2T を使える。構成が締め切り（0.8T = 240 秒）まで使った回は、センサーは `min(60, 45 ÷ 2)` = 22.5 秒、時刻は残りの 22.5 秒以上になる。（この 2 つの数は 3.8 の時点の、読み取りが 2 つのときのもの。3.9 で証明書と期限の 2 つを間に足したので、既定では 4 つで割る。30 秒かかった回はどれも 60 秒、締め切りまで使った回はセンサーが 45 ÷ 4 = 11.25 秒になる）
- 対象のホストは読み取りごとに `connected_hosts(base, read.keys)`（そのキーを持ち越しにしている接続中のホスト）。
- ホストが多いとき: 1 台あたり往復 0.05 秒（実機の 1 台の値）なら、60 秒で約 1,000 台が上限の目安。この数は、前段の要求（20 台ごとの `RetrievePropertiesEx`）、ページごと・10 秒ごとの基準（`CurrentTime`）、suspect が居る回の取り分（健全なホストは上限の残りの 3/4 まで）を引いていないので、実際にはこれより少ない。読み切れない分は持ち越し、次の回の先頭になる。往復が長い環境では 1 回に読める台数が減り、全台を読むのに数回かかる。

#### API

- 対象の今の状態に、2 キーのラベル（`ホストの時刻の差`・`NTP の設定`）を足した。`key=host.time` で絞れる。
- `GET /api/inventory/attention/hosts`（viewer 以上）を足した。形・ページ（名前・moid の順に 200 件、カーソル）・権限・`counts` は `attention/vms` と同じ。応答は `time_skew_seconds`（今の設定）、`counts`、`items`（`reasons`・`skew_seconds`・`threshold_seconds`・`time_exceeds`・`ntp_protocol`・`ntp_servers`・`ntp_server_count`・`ntp_running`・`ntp_policy`・`ptp_running`・`verified_at`（2 キーの古い方）・`carried_over`）、`total`、`next_cursor` と、収集の状態の列。
- 理由（`HostAttentionReason`）は 3 つ。並びは列挙の順。
  - `time_skew`: 記録した `host.time` の `exceeds` が真。
  - `ntp_no_servers`: サーバーが無い（`servers` が `[]`、または `server_count` が 0）。
  - `ntp_not_running`: サーバーがあり（`servers` が空でない、または `server_count` が 1 以上）、`running` が false。
  - サーバーの有無は一覧と件数のどちらかで決める。値が 1,024 バイトを超えて要約（`servers: null`）になっても件数は残るので、理由は消えない（60 文字台の名前が 16 件で要約になる。レビューで変更）。一覧も件数も null（不明）のときだけ、どちらの理由も付けない（vcsim の形）。
  - NTP の 2 つは、PTP で合わせているホスト（`protocol` が `ptp` か `ptp_running` が真）には付けない。
- 列挙は後から足せる（センサーなど）。足したら `counts` のキーが増える。証明書とライセンスの期限は vCenter 単位の対象なので、この一覧には入れず別の API にする（11 章）。
- **NTP のサーバーの名前の扱い。** 構成の差分のポートグループ名や MAC と同じく、viewer 以上の API には返し、LLM には渡さない。2026-12-09 の時点で、状態の値と変化の行を読むのは API（`services/entity_state_views.py`）だけで、チャット・ダイジェスト・調査資料・インシデントの経路は読んでいない（`src/` を検索して確かめた）。道具（`--time`）はサーバーの名前を出さない。（注記 2026-12-10: 利用者が、Issue #555 の生成に限り匿名化して送ると決めた。チャットとダイジェストには引き続き渡さない。扱いは [llm-investigation-summary](2026-12-08-llm-investigation-summary.md) の 2.4.1・3.4）

#### 設定

- `INVENTORY_STATE_TIME_ENABLED`（既定 `true`）。`false` にすると、時刻と NTP の要求を出さず、2 キーを持ち越す。状態の記録そのもの（`INVENTORY_STATE_ENABLED`）が無効なら読まない。
- `INVENTORY_STATE_TIME_SKEW_SECONDS`（既定 30、1〜86,400）。上限の 86,400（1 日）は依頼に無く、誤設定を防ぐために足した。

#### vcsim で確かめたこと・確かめられないこと

- `CurrentTime` は時刻帯つきで返る。`configManager.dateTimeSystem` は、すべてのホストで同じ moid（`dateTimeSystem`）を返す（そのため、ホストと窓口の対応はホストの moid の側で持つ）。`QueryDateTime` は `ManagedObjectNotFound` になる。
- `config.dateTimeInfo` は応答に無い（missingSet にも無い）。`config.service` は `ntpd`（`running: false`、`policy: off`）を返す。
- そのため、vcsim の同期では `host.ntp`（サーバーは不明、`running: false`）だけが記録され、`host.time` は記録されず、時刻の失敗の警告が出る（`tests/services/test_entity_state_vcsim.py`）。時刻の差の計算そのもの・往復の補正・遅いホスト・上限の時間は、偽の時計の試験（`tests/collectors/test_entity_state_time.py`）でしか確かめていない。

#### 実機で確かめること

- `--time` の道具（9 章）で、差の分布・往復の最大・NTP サーバーの数と動作の分布・かかった時間を見る（`uv run python scripts/probe_entity_state.py <vCenter の名前> --once --time`）。
- 確かめる点: 往復が補正の前提（往復の中点で読んでいる）に合う大きさか、`systemClockProtocol` と `ptpd` の返り方、`dateTimeInfo` の返り方（実機では返るはず）、ホストが多いときの 1 台あたりの時間、権限が足りないアカウントでの例外の型。

### 3.9 証明書とライセンスの期限（Issue #565 の 2 つ目の PR）

Issue #565（TSF-05）の残りの、ホストの証明書・ライセンスの割り当て・vCenter の TLS の証明書の期限を実装した。表は本書の 2 つの表をそのまま使い、移行は足していない。画面は作っていない。

#### vCenter 単位の対象

- ライセンスと vCenter の証明書は、moid と `entity_type` がどちらも `ServiceInstance` の対象に付ける（定数 `VCENTER_MOID`・`VCENTER_ENTITY_TYPE`、`services/entity_state.py`）。vCenter ごとに 1 つで、関係の表（`inventory_objects`）には無い。`entity_name` は登録した vCenter の名前（`_save_entity_states` が `ensure_vcenter_entity(states, vcenter.name)` で入れる）。
- 基本の観測（`normalize_entity_states`）は、応答が空でも必ず `ServiceInstance` を全キー（`VCENTER_KEYS`）の持ち越しで足す。保存の関数（`persist_entity_states`）も、観測に無ければ持ち越しで足す（`ensure_vcenter_entity`）。`entities` に無い対象の行は「見えなくなった対象」として消えるので、読み取りを無効にした回・停止のときの保存・ほかの経路の保存でも、vCenter のキーの行を消さないためである。
- `state_object_count`（画面の「VM とホスト N 件」）には数えない（`COUNTED_ENTITY_TYPES` のまま）。

#### キーと値

| キー | 対象 | 元 | 要素 | 値（JSON） | 履歴 |
|---|---|---|---|---|---|
| `host.certificate` | ホスト | `configManager.certificateManager` の `certificateInfo`（`notAfter`・`status`） | なし | `{"not_after": "2027-01-01T00:00:00Z", "status": "good"}` | 値の全体の変化 |
| `vcenter.license` | `ServiceInstance` | `LicenseAssignmentManager.QueryAssignedLicenses()` | 割り当て先の `entityId` | `{"license_name": "Evaluation Mode", "edition_key": "eval", "evaluation": true, "target": "host", "entity_name": "esx01", "expires_at": "2027-01-01T00:00:00Z", "expiration": "date"}` | `entity_name` を除く項目の変化 |
| `vcenter.licenses` | `ServiceInstance` | 同上の要約 | なし | `{"assignments": 6, "dated": 1, "evaluation": 1, "unreadable": 0, "skipped": 0, "dropped": 0, "unassigned": 0}` | なし（毎回書き直す） |
| `vcenter.certificate` | `ServiceInstance` | 今の接続の相手の TLS の証明書（DER の `notAfter`） | なし | `{"not_after": "2031-06-30T00:00:00Z", "source": "tls_peer"}` | 値の全体の変化 |

- **残りの日数は保存しない。** 値は期限の時刻（`not_after`・`expires_at`）だけで、`days_left` は API の要求のたびに今の時刻と比べて出す（下の「期限の判定」）。3.8 の `host.time` は、読んだときのしきい値で決めた `exceeds` を値に残し、要注意の判定もその値で行う。期限は時刻そのものが値なので、判定を応答の時に行っても履歴と一覧が食い違わない。設定（`INVENTORY_STATE_EXPIRY_WARN_DAYS`）を変えるとすぐに一覧が変わり、変化の行はできない。日が進むだけで値が変わらないので、毎日の変化の行もできない。
- **証明書の `status`。** vCenter が判定した `CertificateStatus`（`unknown`・`good`・`expiring`・`expiringShortly`・`expirationImminent`・`expired`）を文字列のまま残す（`_cut`）。vCenter のしきい値（vpxd.cert.threshold）で決まるので、本書の判定（日数）とは別の値として返す。`subject`・`issuer` はホスト名や組織名を含むので保存しない。
- **ライセンスの値。** 残すのはライセンスの名前・`editionKey`・評価版か（`editionKey` が "eval" を含む。大文字小文字は無視）・割り当て先の種類（`target`）と表示名・期限だけ。ライセンスキー（`licenseKey`）・ラベル（`labels`）・ほかの `properties` の値は読んでも保存しない（正規化の関数がそもそも値に入れない）。未割り当てのライセンスの数（`unassigned`）は、`LicenseManager.licenses` のキーと割り当てのキーをメモリの中だけで比べて数え、キーは捨てる。
- **要素は割り当て先。** ロードマップ（`2026-12-08-ux-and-feature-roadmap.md` の第 4 波の PR）は「キーの SHA-256 の先頭 32 文字を要素にする」としていたが、要素を割り当て先の `entityId` に改めた。期限は割り当てから読み、1 つの対象に 1 つの割り当てなので要素が一意に決まり、キーから作った値（ハッシュを含む）を何も保存せずに済むためである。同じライセンスを複数の対象に割り当てると、行は対象ごとにできる。
- **割り当て先（`target`）。** `entityId` が vCenter の `instanceUuid` なら `vcenter`、関係の観測で `HostSystem` なら `host`、`ClusterComputeResource` なら `cluster`（vSAN）、ほかは `other`。vcsim で、vCenter は `instanceUuid`、ホストは moid、vSAN のクラスタはクラスタの moid を返すことを確かめた。
- **期限の読み方（`license_expiration`）。** 割り当ての `assignedLicense.properties` と割り当ての `properties` から、キーが `expirationDate` の値を探す。datetime はそのまま、文字列は ISO 8601 として読み、時刻帯の無い値は UTC とみなす。見つからなければ `expiration: "none"`（期限の無いライセンス）、見つかったが読めない（ほかの型・範囲外）なら `"unreadable"`、読めたら `"date"`（複数あれば最も早い時刻）。`expirationDate` が無く `expirationHours`・`expirationMinutes` だけがあるときも `"unreadable"` にする（期限はあるが、いつからの時間かが分からない。「期限なし」にすると取りこぼすため。レビュー B）。`unreadable` は要約の `unreadable` に数え、「期限を読めなかったライセンスの割り当てが N 件」の警告に乗る。実機では 3 つが並んで返るので、`expirationDate` があればそれを使う。`properties` が None・反復できない・キーの無い項目は飛ばす。評価版・永久・期限切れ・未割り当ての区別は、`evaluation`・`expiration`・API の `state`・`unassigned` の組で表す。
- **件数の上限。** 割り当ては 5,000 件（`MAX_LICENSE_ASSIGNMENTS`。1 vCenter のホストの上限 2,500 台にクラスタと vCenter の余裕）まで。`entityId` で並べ、同じ `entityId` の 2 つ目からは `#2` を付け、上限を超えた分は `dropped` に数えて警告に残す。`entityId` が無い割り当ては `skipped` に数える。値が 1,024 バイトを超えたら、名前を先頭だけにした要約にする（期限の項目は残す）。

#### 読み方

- **ホストの証明書（`HostCertificateRead`）。** `certificateInfo` は HostSystem ではなく `vim.host.CertificateManager` のプロパティなので、20 台ずつのページごとに 2 つの要求にする。前段で `configManager.certificateManager` を `read_host_pages` で読み、後段でそのページの窓口の moid を明示した要求（`_read_host_chunk(kind=vim.host.CertificateManager)`、pathSet は list）で `certificateInfo` を読む。後段の要求が失敗したら前段の 1 台ずつの読み直しで絞り込む（センサーと同じ決まり）。複数のホストが同じ窓口を返したら、どのホストの証明書か決められないので割り当てず、警告に残す（vcsim はホストごとに別の窓口を返した）。`certificateInfo` は Certificate.Manage の権限が要り、読み取り専用のロールでは missingSet になる見込みで、そのときは持ち越して権限の名前を警告に出す。読む順・suspect の取り分・失敗の記憶はセンサーと同じ（名前は `certificate`、順のキーは `host.certificate`）。
- **vCenter 単位の読み取り（`VCenterRead`、`scope = "vcenter"`）。** vCenter ごとに 1 回で、ホストの台数に依らない。ライセンスの読み取りの実際の呼び出しは 3 つで、`licenseManager.licenseAssignmentManager` の読み取り、`QueryAssignedLicenses()`（System.View）、未割り当ての数のための `licenseManager.licenses` の読み取りである。どれも 1 回の SOAP の呼び出しで、途中で止められない（締め切りは呼ぶ前にだけ確かめる）。あわせて TLS の証明書を読む（下）。接続中のホストが 0 台でも読む（基本の観測の `ServiceInstance` がキーを持ち越していれば読む）。関係の観測の moid と種類（`{moid: entity_type}`）を渡して割り当て先の種類を決める。結果は `HostReadOutcome`（patch は `ServiceInstance` の 1 つ）で返し、保存の側で `apply_vcenter_read` が合わせる。
  - ライセンスの失敗は警告にしてライセンスのキーを持ち越し、証明書は読めていれば値にする（逆も同じ）。割り当てが 0 件で返った回は、要約（`vcenter.licenses`）を書き、`vcenter.license` は要素の無いまま観測したことにする。保存の側（`hold_sudden_drops` の `ZERO_GUARDED_KEYS`）が、前回 1 件以上あったなら 1 回目だけ前回の値を持ち越し、要約の値に印（`held: ["vcenter.license"]`）を残して警告を出す。次の回も 0 件なら記録を消す（removed の行。要素が 10 件を超えれば要約の行）。センサーの「急な減りは 1 回持ち越す」と同じ考え方で、権限で絞られた応答の一時的な欠けでは行を消さず、本当に 0 件になったら古い行を残し続けない（レビュー E）。間に読めなかった回（要約も持ち越し）が挟まっても印は残り、割り当てが戻った回は要約を書き直すので印は消える。印は要約のハッシュ（`assignments` だけ）に入らないので、変化には数えない。
  - 値の型が規則に合わない（vCenter の読み取りがホストのキーを返したなど）ときは、その読み取りだけを外して警告にする（`_check_host_read(outcome, "ServiceInstance")`）。基本の観測と構成は巻き添えにしない。
- **時間の割り振り。** 追加の読み取りは、センサー → 証明書 → vCenter → 時刻の順（`_host_reads`）。`QueryAssignedLicenses` も途中で止められないが、vCenter ごとに 1 回なので、ホストごとに N 回呼ぶ時刻より前に置く。上限は 3.8 と同じ `min(読み始め + 0.2T, 読み始め + 残り ÷ まだ読んでいない数, 0.95T)` で、4 つになると前の 3 つは残りの 4 分の 1・3 分の 1・2 分の 1 になる（`test_four_host_read_limits_still_split_the_rest_equally`）。上限を過ぎてから vCenter の読み取りの番が来たら、呼び出さずに持ち越す。

#### vCenter の証明書

- 今の接続の相手の証明書を、pyVmomi の接続の溜め（`SoapStubAdapter.pool`）にあるソケットの `getpeercert(binary_form=True)` で DER として読み、`cryptography` で `notAfter` を取る（`tls_not_after`）。新しい接続は張らない。検証を無効にした接続でも DER は返る（`getpeercert()` は空の辞書になる。vcsim で確かめた）。読めなければ持ち越して「TLS」を含む警告を残す。
- TLS を終端する逆プロキシや負荷分散装置を通してつないでいると、読んだ証明書は vCenter のものではなく、その装置の証明書になる（`source: "tls_peer"` は「接続の相手」の意味で、vCenter のものだとは保証しない）。運用ガイドにも書いた。
- **後続。** vCenter の証明書管理の REST（`/api/vcenter/certificate-management/vcenter/tls` など）は REST のセッションの認証が要り、Issue #566 の REST の認証に依存するので、この PR では使っていない。machine SSL 以外の証明書（STS の署名の証明書、信頼された root、solution user）も後続にする。

#### 期限の判定（`expiry_state`、`services/entity_state_views.py`）

- 日数は `(期限 − 今) // 24 時間`（暦日ではない。時刻帯に依らない）。切れる前の最後の 24 時間は 0、切れた直後から -1。
- `今 > 期限` なら `expired`（`notAfter` の時刻ちょうどまでは有効）。`期限 − 今 ≤ days 日` なら `expiring`。それより先は一覧に出さない。
- **一覧に入れるかに vCenter の `status` は使わない（設計上の決定）。** 期限（`notAfter`）があるホストの証明書は、期限と `days` だけで決める。vCenter の `expiring` は vCenter のしきい値（既定で 240 日前から）で決まり、本書の警告の日数とは別の基準なので、vCenter が `expiring` と言っていても残りが `days` より長ければ一覧に出ない。`status` は項目の `certificate_status` として返すだけである。
- **例外: `notAfter` が無く、`status` が `expired`・`expiring` のホストの証明書は一覧に出す。** 期限が無いからと捨てると取りこぼすため（レビュー）。期限は不明として `expires_at`・`days_left` を null にし、`state` は vCenter の判定（`expired`・`expiring`）を使う。`days` に依らず出し、期限のある項目より前に並べる。`status` がほか（`good`・`unknown`・`expiringShortly` など）で `notAfter` が無いものは出さない。
- 「今」は `utcnow` で、テストで差し替える（`fixed_now`）。境界（ちょうど 30 日・30 日と 1 秒・ちょうど期限・1 秒後・24 時間後・うるう年・時刻帯）は `test_expiry_state_boundaries` で確かめた。

#### API

`GET /api/inventory/attention/expirations`（viewer 以上）。

- 引数: `vcenter_id`（省略ですべての vCenter。無ければ 404、形が違えば 422）、`days`（1〜3,650。省略で `INVENTORY_STATE_EXPIRY_WARN_DAYS`）、`kind`（`host_certificate`・`license`・`vcenter_certificate`）、`cursor`。
- 応答: `warn_days`（判定に使った日数）、`expiry_enabled`、`evaluated_at`（判定の時刻）、`counts`（種類ごと）と `state_counts`（`expiring`・`expired`）はどちらも `kind` で絞る前（`vcenter_id`・`days` は当てた後。`attention/hosts` の `counts` と同じ流儀。レビュー F）、`items`、`total`（`kind` で絞った後の件数）、`next_cursor`、`vcenters`（vCenter ごとの収集の状態。名前の順）。
- 項目: `kind`・`state`・`vcenter_id`・`vcenter_name`・`entity_moid`・`entity_type`・`entity_name`（`ServiceInstance` は vCenter の名前）・`element`（ライセンスは割り当て先の `entityId`）・`expires_at`・`days_left`・`certificate_status`・`license_name`・`edition_key`・`evaluation`・`assignee_kind`・`assignee_name`・`verified_at`・`carried_over`。
- 並びは期限の近い順（期限が不明な項目が先。同じ時刻は種類・vCenter・moid・要素の順）、200 件ずつ。カーソルは 5 つの文字列（期限の時刻を含む）で、読めない・時刻として読めないものは 422。
- 期限の無い（`none`）・読めない（`unreadable`）ライセンスは返さない。期限の無い証明書（`not_after` が null）も、上の例外（ホストの証明書で `status` が `expired`・`expiring`）のほかは返さない。
- `element` には割り当て先の `entityId` がそのまま入る。vCenter 自身の割り当てでは vCenter の `instanceUuid` で、viewer 以上に返る（`backend.md` にも書いた）。
- 収集を無効にしている間も、記録した値で判定して返す（`expiry_enabled: false`）。

#### 設定と権限

- `INVENTORY_STATE_EXPIRY_ENABLED`（既定 `true`）。`false` にすると 3 つの読み取り（証明書・ライセンス・TLS）をせず、キーを持ち越す（行は残る）。
- `INVENTORY_STATE_EXPIRY_WARN_DAYS`（既定 30、1〜3,650）。判定は応答の時なので、変えた値はすぐに効く。
- 権限: ホストの証明書は Certificate.Manage（無ければ持ち越して警告）、ライセンスは System.View（Global.Licenses は不要の見込み。実機で確かめる）。

#### 保存しない・出さないもの

- ライセンスキー・ラベル・`properties` の値・証明書の `subject`・`issuer` は保存しない。テスト（`test_license_assignments_are_normalized_per_entity_without_the_key`・`test_expirations_never_return_license_keys_from_persisted_rows`）で、秘密の文字列を詰めた応答から作った値・保存した行・API の応答に含まれないことを確かめた。
- 道具（`--expirations`）は台数・日数の分布・`status` の分布（既知の列挙値だけ）・件数・`properties` のキーの名前・時間だけを出す（`test_expiration_summary_prints_counts_and_key_names_only` で、秘密の文字列が出ないことを確かめた）。評価版の判定を確かめるための集計（`license_property_profile`。レビュー C）も、`editionKey` と `properties` の値そのものは出さず、件数・型の名前・どちらの側にあるかだけを出す（`test_expiration_summary_prints_the_evaluation_profile_without_values`）。
- ライセンスの読み取りの失敗のログは、例外の型の名前だけを残す（fault の本文にキーが入り得るため。`test_vcenter_read_failure_with_the_key_in_the_fault_does_not_log_the_key`）。
- vcsim の試験では、生の `QueryAssignedLicenses` と `LicenseManager.licenses` のキー（vcsim は 1 種類で、形は `XXXXX-XXXXX-XXXXX-XXXXX-XXXXX`）を先に取り出し（陽性の対照）、保存した値・要素・ハッシュ・変化の行のどこにも無いことを、区切りを外した形も含めて確かめる（レビュー D）。

#### vcsim で確かめたこと・確かめられないこと

- ホストごとに別の `CertificateManager` を返し、`certificateInfo` は `notAfter`（2084 年）・`status: unknown`。同期で `host.certificate` が記録される（`tests/services/test_entity_state_vcsim.py`）。
- `QueryAssignedLicenses` は 6 件（vCenter 1・ホスト・vSAN のクラスタ 1）を返し、すべて `Evaluation Mode`（`eval`）。`properties` は `feature`・`ProductName`・`ProductVersion` で、`expirationDate` は無い（期限の読み取りは単体の試験だけで確かめた）。
- TLS の DER は接続の溜めから読める。
- 確かめられないこと（vcsim では）: 実機の `certificateInfo` の権限の返り方、`expirationDate` の型（datetime か文字列か）とどちらの `properties` に入るか、評価版の残りの日数の表し方（`expirationHours` などの別のキー）、永久ライセンスの返り方、負荷分散装置の前の TLS。
- **実機で分かったこと（2026-12-09、検証用の vCenter、ホスト 1 台。利用者が道具で確かめた）。** 割り当ては 2 件（`target` は `host` 1・`vcenter` 1）で、2 件とも期限があり（`dated=2`、最短の残りは 27 日）、`evaluation=0`（`editionKey` が `eval` と一致するものは無い）。`unassigned=0`。`properties` のキーは `CostUnit,Evaluation,FileVersion,Localized,ProductName,ProductVersion,disallowedHostEditions,entityCost,expirationDate,expirationHours,expirationMinutes,feature,inUseFeatures` で、`expirationDate`・`expirationHours`・`expirationMinutes` が並んで返る。ホストの証明書は 1 台で読め（`status=good`、残り 1,792 日）、vCenter の TLS の証明書も読めた（残り 698 日）。
  - 期限があるのに `evaluation=0` だったので、道具に `editionKey` の分布と `Evaluation` の値の型を出すようにして流し直した。結果は `edition eval=0 other=2 contains_eval=2`（2 件とも、`editionKey` は "eval" と一致しないが "eval" を含む）、`Evaluation` は 2 件とも割り当ての側にあり、型は `vim.LicenseManager.EvaluationInfo`（真偽ではない）だった。これを受けて、評価版の判定を「`editionKey` が "eval" と一致」から「"eval" を含む」に改めた（`is_evaluation_edition`）。`Evaluation` の中身は読んでいない。評価版でないライセンスの `editionKey` と `Evaluation` の返り方は、実機では確かめられていない。

#### 実機で確かめること

- `uv run python scripts/probe_entity_state.py <vCenter の名前> --once --expirations` で、証明書の残りの日数の分布・`status` の分布・割り当ての件数・期限のある件数・`properties` のキーの名前・時間を見る。
- 確かめる点: 読み取り専用のロールで `certificateInfo` が missingSet になるか、`properties` に `expirationDate` があるか（無ければ別のキーを読むよう直す）、評価版の割り当て先が `host`・`vcenter` と出るか、TLS の期限がブラウザで見える vCenter の証明書の期限と合うか。

## 4. 保存の形（PR C）

PR C は、B（道具）の結果と 2.3 の決定の後に行う。以下は、2.3 の既定（推奨）を前提にした案である。

### 4.1 表

**`inventory_entity_states`**（今の値）

- `id`、`vcenter_id`（FK → vcenters、`ondelete="CASCADE"`）、`moid`（256）、`entity_type`（256）、`entity_name`（1024）
- `key`（64）、`element`（512。要素が無ければ空文字）、`format`（Integer。正規化の版）、`value`（JSON）、`value_hash`（64）、`truncated`（Boolean）
- `verified_at`（今の値が有効だったと最後に確かめた時刻）
- 一意制約: `uq_inventory_entity_states_entity`（`vcenter_id`・`moid`・`key`・`element`）。既存の命名（`uq_inventory_config_states_entity`）に合わせる
- 観測で変わったら行を更新する。見えなくなった要素・対象の行は消す（3.5 の規則）

**`inventory_entity_state_changes`**（変化）

- `id`、`vcenter_id`（FK → vcenters、`ondelete="CASCADE"`）、`moid`（256）、`entity_type`（256）、`entity_name`（1024）
- `key`（64）、`element`（512）、`kind`（32。`change`・`reboot`・`removed`・`summary`）。`summary` は、1 回の観測や 1 時間で書く行の上限を超えた分をまとめた行である（Issue #562 の計画書の 2.5）。ばたつきの印（`flapping`）は列にせず、`new_value` の JSON の中に入れる
- `old_value`・`new_value`（Text。JSON の文字列）、`truncated`（Boolean）、`occurred_at`（NULL 可。再起動の時刻、ホストの時計）
- `changed_after`・`observed_at`（構成と同じ意味）
- CHECK 制約: `ck_inventory_entity_state_changes_period`（`changed_after <= observed_at`）
- 索引: `ix_inventory_entity_state_changes_entity`（`vcenter_id`・`moid`・`observed_at`）、`ix_inventory_entity_state_changes_observed`（`observed_at`。保持期間の削除）

値の形を JSON にするか、Text にするかは、既存の差分の表（Text）と合わせるかで決める。本書の案は JSON（`value` は `JSON` 型）とする。理由は、キーごとに値の形が違い、既存の差分の表の `element`・`attribute` の形に当てはまらないためである。ただし、構成の差分の表が Text であるため、状態の表だけ JSON にすると、API の読み方が二通りになる。この点は C の PR で、既存の `read_config_diffs` の読み方に合わせるかを決める。

**`inventory_sync_states` に列を足す**（構成の列と同じ形）

- `state_instance_uuid`、`state_first_success_at`、`state_last_started_at`、`state_last_success_at`、`state_last_failure_at`、`state_last_error`（Text）、`state_last_warning`（Text）、`state_last_warning_at`、`state_object_count`
- 時刻の意味は構成の列と同じにする。`state_last_started_at` は、最後に**成功した**観測の読み始めの時刻で、成功の保存のときだけ書く（構成の `config_last_started_at` が `services/inventory_config.py:235` の成功の保存だけで書かれ、失敗の記録 `services/inventory.py:305-312` では書かれないのと同じ）。`state_last_success_at` は、その観測の完了の時刻である（`services/inventory_config.py:229-236` と同じ）。持ち越しの判定（6 章）は `state_last_started_at` と比べる。
- `state_*` の列は、本書の VM とホストのジョブ専用である。Issue #562 のジョブは、独自の表 `inventory_storage_sync_states` を使う（Issue #562 の計画書の 2.1）。別の間隔で動くジョブが同じ列を書くと、互いの成功と失敗を上書きするためである。

マイグレーションは `alembic/versions/` に置く。現在の head は `5b6c7d8e9f0a`（`5b6c7d8e9f0a_add_event_collection_coverage.py`。`uv run alembic heads` で確かめた）である。実装のときに、`origin/main` で head を確かめ直す。

### 4.2 保持期間

- 設定 `inventory_state_retention_days`（既定 30、下限 1）を、`settings.py:74-75` の構成の設定の隣に足す。
- `purge_old_inventory`（`services/inventory.py:528`）に、`observed_at` が保持期間より前の変化の行を消す処理を足す。構成の差分の削除（`:541-546`）と同じ形にし、状態の表だけを対象にする。
- キーの種類ごとに保持期間を分けるかは、2.3 の 17 で決める。分けない場合は、Issue #562 の `storage.lun` の変化の行も、この設定に従う。
- 今の値の表は、時刻では消さない。対象が見えなくなったとき、要素が消えたとき、vCenter の削除（CASCADE）で消える。

### 4.3 収集の状態と警告

- 状態の失敗は、状態専用の列（`state_last_failure_at`・`state_last_error`）に残す。構成の列とは別にする。
- 警告は、2.3 の 12 の決定に従って数える。警告の文言は `state_last_warning` に残す。要素を持つキーでは、比べた要素に対する割合で数える（Issue #562 の `storage.lun` は LUN ごと。警告は `inventory_storage_sync_states` に残す）。
- 失敗の文言は、`_READ_ERRORS`（`services/inventory.py:88-97`）に状態の例外の型を足して作る。`tests/test_collection_error_records.py` と `frontend/src/utils/collectionErrorMessage.ts` の文言も合わせて書き直す。

## 5. 読み取りと保存の流れ（PR D）

1. **読み取り（スレッド）:** 関係の読み取り（`collectors/inventory.py:63`）の直後に、`collectors/entity_state.py`（新規）で、3.2 のパスを読む。締め切りは、状態の取り分（2.3 の 5）を使う。
2. **正規化（純粋な関数）:** 3.3 の表に従い、`row.missing` を先に見て、属性を値にする。テストでは偽のオブジェクトで値を与える。
3. **構成の読み取り:** 状態の読み取りの後、従来どおり構成を読む。構成が無効でも、状態が有効なら状態は読む。
4. **保存（別のトランザクション）:** 4 章の表に、3.4 と 3.5 の規則で書く。`verified_at` は `max(今回の読み始め, 前の verified_at)` にする。
5. **失敗:** 読み取り・締め切り・保存の失敗は、4.3 の列に残す。関係と構成の記録は変えない。
6. **模擬のモード:** `mocks/mock_inventory.py` に、同じ形の値を返す関数を足す（`mock_inventory_config`（`:102`）と同じ作り）。

## 6. API と画面（PR E）

### API

- `GET /api/inventory/entity-states?vcenter_id=…&entity_moid=…`（viewer 以上）。対象の今の値を、要素ごとに返す。`vcenter_id` と `entity_moid` は必須で、長さの上限は既存の API（`min_length=1`・`max_length=256`）に合わせる。
- `GET /api/inventory/entity-state-changes?vcenter_id=…&entity_moid=…&from=…&to=…&cursor=…`（viewer 以上）。変化の幅が期間と重なる行を、新しい順に返す。応答は、1 ページの件数（最大 200）、総数、続きを取るためのカーソルを持つ。再起動の行（`kind = reboot`）を含む。
- 応答には、構成の差分の API と同じ `status`（`ok`・`not_recorded`・`disabled`）、`recorded_since`、`first_success_at` を返す。状態の表の記録の始まりから作る（4 章）。これがないと、記録を始める前の期間に再起動の行が無いことを、「再起動していない」と読み違える。
- `GET /api/inventory/attention/vms?vcenter_id=…&reason=…&cursor=…`（viewer 以上）。次の VM の一覧を、件数の上限と総数つきで返す。
  - `tools_not_running`: 電源が入っていて、`running` が `guestToolsNotRunning`、かつ `version` が `guestToolsNotInstalled` ではない。Tools が入っていない VM は、次の理由に分けて、重ねて入れない。
  - `tools_not_installed`: 電源が入っていて、`version` が `guestToolsNotInstalled`。
  - `heartbeat_red`: 電源が入っていて、ハートビートが `red`。
  - `snapshot_old`（Issue #564 の場面 1 のための理由。計画の時点の名前は `snapshot_count_over` だったが、条件が数ではなく日数なので、実装で名前を改めた）: 一定の日数より古いスナップショットを持つ VM。電源の状態を問わない（電源が切れた VM も含める）。スナップショットは、電源が切れていてもデータストアの容量を使い続けるためである。日数は設定 `INVENTORY_STATE_SNAPSHOT_AGE_DAYS`（既定 7、最小 1）で決める。受け入れ条件には無いが、PR E で範囲に入れた。
  - 電源が切れた VM は、Tools とハートビートの理由（`tools_not_running`・`tools_not_installed`・`heartbeat_red`）に入れない。電源が入っていることを条件にするのは、この 3 つの理由だけである。
  - 中の `suspended` の扱いは未確認である。道具で件数を確かめ、C の PR で決める。
  - 各項目に、`verified_at` と、持ち越しの有無（`carried_over`）を返す。持ち越しは `verified_at < state_last_started_at` で判定する。`state_last_started_at` は、最後に成功した観測の読み始めの時刻である（4.1）。`state_last_success_at`（観測の完了の時刻）と比べてはならない。読み直したばかりの行でも `verified_at`（読み始めの時刻、5 章の 4）は完了の時刻より前になり、持ち越しと誤判定するためである。
- 収集の状態は、既存の `GET /api/inventory/status`（`api/routes/inventory.py:129`）の vCenter ごとの項目に `state_*` の列を足す。
- 状態の値は、LLM に渡さない（構成の差分と同じ扱い）。（注記 2026-12-10: 利用者が、Issue #555 の生成に限り匿名化して送ると決めた。チャットとダイジェストには引き続き渡さない。扱いは [llm-investigation-summary](2026-12-08-llm-investigation-summary.md) の 2.4.1・3.4）

### 画面

- 本書では、画面の変更を最小にする。設定の vCenter の一覧の収集の状態に、状態の最後の成功と失敗を出す（2.3 の 13）。
- 画面を変える場合は、E の PR に入れる。`docs/development/frontend.md` の確かめに従い、画面写真と文書（`docs/userguide/`）を更新する。
- 対象ごとの表示は、Issue #553 の詳細画面で行う。その画面は、この API を使う。

## 7. 負荷の見積もりと測り方

- **見積もりは未測定である。** 1 台の VM で、`vm.power`・`vm.tools`・`vm.heartbeat` はそれぞれ数十バイトである。`vm.snapshots` はスナップショットの数に比例する。ホストは 2 キーだけなので小さい。
- **比べる対象:** 構成の段 1 は、登録済みの vCenter（ホスト 1 台・VM 21 台）で約 13 KB、0.17 秒だった（`docs/plans/2026-11-26-config-snapshots.md` の 2 章「確かめた結果（実機）」）。状態の読み取りも同じ桁になる見込みだが、実機で確かめる。
- **保存の量:** 今の値は、VM 1 台あたり最大 4 行（要素の無いキー）、ホスト 1 台あたり 3 行である。要素を持つキー（Issue #561・Issue #562）は、要素の数に比例する。
- **締め切り:** 状態は、構成より前に、締め切りの取り分（既定 60 秒）の中で読む。構成の段 2 が時間を使い切っても、状態は影響を受けない。逆に、状態がページの間で取り分を超えたら、状態の失敗として記録する。読み終えた結果は、取り分を超えても全体の締め切りの内なら保存して警告を残す（2.4 の 5）。構成に使える時間は、状態の読み取りにかかった時間だけ減る。状態の要求が応答しないまま止まると、その回の構成も時間切れになる。
- **測り方:** B の道具（9 章）が、要求の大きさ（バイト）、時間、件数を出す。実機は、Claude が検証用の vCenter で実行する（9 章）。vcsim で規模を変える方法は未確認で、B の PR で確かめる。
- **判断の基準:** 状態の読み取りの時間が、取り分の内に収まること。収まらなければ、読み取りの間隔を分けるか、キーを減らすかを決める。

## 8. スナップショットの大きさ（PR F）

- 大きさは `layoutEx` から求める。`layoutEx` は任意の型で、VM のすべてのファイル（ディスク、ログ、構成のファイル）を含む。VM 1 台あたりの量が大きく、VM が多い環境では負荷になる。
- 読むのは、スナップショットを持つ VM だけにする。`snapshot` が空でない VM だけを対象にする。
- 大きさの求め方は未確認である。案は、`layoutEx.snapshot[].disk[].chain[].fileKey`（スナップショットに属する連鎖）と `snapshot[].dataKey`・`memoryKey` で、そのスナップショットに属するファイルを選び、`file[].size` を合計する方法である。親のディスクをどこまで含めるかは、実機で確かめる。`file[].uniqueSize`（version 8 以降、任意）が使えるかも未確認である。
- 保存は、今の値だけにする。大きさは差分ディスクの成長で毎回変わるため、変化の履歴にすると行が増える。
- 読む頻度は、スナップショットの数が変わったとき、または一定の間隔（案は 1 日）ごとにする。
- F の PR は、E の後に、別の PR にする。Issue #564 の提案どおり、数と作成日時だけなら負荷は小さいため、大きさは分けて評価する。

## 9. 確かめ方

### 実機の確かめの道具（PR B。最初の実装の PR）

`scripts/probe_entity_state.py` を、表と保存より先に入れる。`scripts/probe_inventory_config.py` と同じ形にする。登録済みの vCenter の名前を引数に取り、本体の DB から接続情報を読み、3.2 のパスを読むだけである。DB にも vCenter にも書き込まない。道具は、読み取りの関数に依存しない（表と保存がなくても動く）。パスの一覧と `property_spec` だけを共有する。

Claude が、本体の作業ツリーの `.env` と DB から接続情報を読み、アプリのコードの経路で検証用の vCenter に直接つないで流す（2026-12-08、利用者の決定。当初は「利用者が実行して出力を貼る」としていた）。どの vCenter が検証用かは、登録の名前の一覧から利用者が選ぶ。vCenter Lookup Bridge は使わない（`no-vlb-dependency` の方針）。

道具が出すもの:

- パスごとに、受け付けられたか、失敗した例外の型（`InvalidProperty` など）。
- パスごとに、propSet にあった件数、missingSet に入った件数、どちらにも無かった件数、None だった件数、空の配列だった件数。
- 入れ子のパス（`guest.toolsRunningStatus`）について、親が未設定のときの返り方の件数。
- 電源の状態ごとの、ハートビートと Tools の値の件数（値の種類と件数だけ）。
- `toolsVersionStatus2` の値の分布。
- `snapshot` について、スナップショットの有無と件数（件数だけ）。利用者が、道具の実行の前後にスナップショットを 1 つ作って消し、その前後の件数を出す。これで「未設定は 0 件」の規則を確かめる。
- `bootTime` の確かめ: 間隔を空けて N 回読み（`--reads`、既定 3 回・最小 2 回。間隔は既定 300 秒なので、既定で約 10 分かかる）、隣どうしで変わった件数と、差の大きさ（秒）。値どうしの変化と、返り方の変化（値と None の入れ替わりなど）は分けて数える。差の秒数は、すべての隣どうしと、最初と最後の差を出す。
- 隣どうしの読み取りの間の、ハートビートと Tools（動作・版）の変化の件数と、変わった後に次の回で元の値に戻った（A→B→A）件数。キーごと、電源の変化の有無ごとに分ける（ちらつきの確かめ。2 回だけの読みでは戻りを見分けられない）。
- 要求の大きさ（読んだ値を JSON にした大きさの目安）と時間。

出さないもの: 対象の名前、moid、スナップショットの名前、ホスト名である。出すのは、パス、キー、件数、大きさ、時間、例外の型だけにする。

道具の結果で決めること（2.3）:

- 2.3 の 6（ちらつき）、7（ホストの起動時刻の許容差）、8（電源が切れた VM の値）、11（毎晩のスナップショット）。
- 3.3 の表の「未設定は 0 件」を採るかどうか。
- 3.2 の `guestHeartbeatStatus` が、どのパスでも読めるか。

### 自動のテスト

テストは、次のとおり PR ごとに分ける。どのテストも、その守りを外すと落ちることを確かめる。

- **PR B（道具）:** 道具の出力の形、パスの一覧が本体と同じであること、出さないものが出ないこと（名前と moid を含む出力を作らない）。
- **PR C（表と保存）:**
  - 同じ値のとき、行は増えず、変化の行も無い。
  - 最後のスナップショットを消すと、`count` が 1 から 0 になり、変化の行が入る（3.3）。
  - `missingSet` に入ったキーは持ち越され、`verified_at` が動かない。
  - 電源が切れた VM の `vm.heartbeat` が、`reason = powered_off` の値になる。
  - 切断中のホストの `host.boot` が持ち越され、再接続の後に `changed_after` が持ち越しの前の `verified_at` になる。
  - `host.boot` が新しくなると、`kind = reboot` の行が `occurred_at` つきで入る。
  - `instance_uuid` が変わると、本書のキーの今の値だけが消え、構成の表と、ほかのキー（`storage.lun` を模した行）は消えない。
  - 対象や要素の消去が、呼び出し元のキーの集合の外の行に触れない。
  - 要素が見えなくなると、今の値の行が消え、履歴に残すキーでは `removed` の行が入る。
  - キーの上限を超える値は、要約の値に置き換わり、`truncated` が真になる（今の値は切り詰めない）。変化の行の Text は、1,024 文字で切り詰める。
  - 512 文字を超える要素が、SHA-256 の先頭 32 文字に置き換わる。
  - 初回の同期と新しい VM では、変化の行を作らない。
  - 保持期間の削除と、CHECK 制約。
  - 移行（`tests/test_db_session_migrations.py` の書き方に合わせる）。
  - PostgreSQL のテストは、名前に `postgres` を入れる。さらに、新しいテストのファイルを `.github/workflows/ci.yml` の該当の手順（`ci.yml:264-275`）に載せる。`tests/test_ci_postgres_local.py` が、載せ忘れを確かめる。
- **PR D（読み取り）:** 正規化を偽のオブジェクトで確かめる。要求の直列化（`serialize_retrieve_call`、`tests/collectors/conftest.py:45`）。締め切りの取り分（状態が時間切れでも、構成と関係が残る。構成が時間切れでも、状態は残る）。構成が無効でも、状態が有効なら読む。両方が無効なら読まない。
- **PR E（API）:** API の応答（`tests/test_inventory_api.py` の書き方に合わせる）、権限（`tests/test_route_policy.py`）、要注意の VM の一覧の条件（電源が切れた VM と、Tools が入っていない VM が重ならないこと）、カーソルと上限。さらに次を確かめる。
  - 電源が切れていて古いスナップショットを持つ VM が `snapshot_old` に入り、Tools とハートビートの理由には入らないこと。
  - 直前の成功した観測で読み直した行が `carried_over = false` になること（`verified_at` は読み始めの時刻で、`state_last_success_at` より前でもよい）。持ち越した行（`verified_at` が `state_last_started_at` より前）が `carried_over = true` になること。
  - 観測が失敗しても `state_last_started_at` が動かず、持ち越しの判定が変わらないこと（PR C の保存のテストで確かめる）。
- **PR F（大きさ）:** `layoutEx` の偽の値から、スナップショットの大きさが期待どおり求まる。

### vcsim

- 電源が切れた VM、スナップショットを 2 件持つ VM、Tools が入っていない VM を作り、PR D の読み取りが値を返すことを確かめる。作り方は未確認で、PR D で決める。
- vcsim の値が、実機と同じとは限らない。vcsim で確かめられるのは、値が返ることと、型が合うことである。

### 実機の確かめの結果（2026-12-08）

PR B の道具を、検証用の vCenter 1 台に対して流した（既定の 3 回・300 秒おき。読みの間の操作はしていない）。環境は、ホスト 1 台、VM 22 台（電源オン 6 台、オフ 16 台、テンプレート 0）である。

| 確かめたこと | 結果 |
|---|---|
| パスの受け付け | VM の 8 パスとホストの 4 パスは、すべて受け付けられた。`InvalidProperty` は無い。`guestHeartbeatStatus` も読めた |
| missingSet・None・空の配列 | どのパスも 0 件 |
| 入れ子のパス | `guest.toolsRunningStatus`・`guest.toolsVersionStatus2`・`guest.guestState` は、電源が切れた VM を含む 22 台すべてで値が返った。親が未設定の形は現れなかった |
| 電源が切れた VM（16 台） | ハートビートは 16 台とも `gray`、Tools の動作は 16 台とも `guestToolsNotRunning`。値が無いのではなく、この値が返る。Tools の版は電源を切っても残る（`guestToolsUnmanaged` 12、`guestToolsSupportedOld` 3、`guestToolsNotInstalled` 1） |
| 電源が入った VM（6 台） | ハートビートは 6 台とも `green`、Tools の動作は 6 台とも `guestToolsRunning` |
| `toolsVersionStatus2` の分布 | `guestToolsUnmanaged` 17、`guestToolsSupportedOld` 3、`guestToolsCurrent` 1、`guestToolsNotInstalled` 1 |
| スナップショット | 有る VM 4 台は値が返り（合計 29、1 台の最大 17）、無い VM 18 台は propSet に無い（None でも missingSet でもない）。木の深さの打ち切りは 0 |
| ホストの `bootTime` | 3 回とも値が返り、10 分の間に変化は 0（差の秒数は出ない） |
| ちらつき | 10 分の間に、ハートビート・Tools の動作・Tools の版の変化は 0、元に戻った件数も 0 |
| 大きさと時間 | VM 22 台で約 18 KB（JSON にした目安）、ホスト 1 台で 157 バイト。1 回の読みは 0.15〜0.18 秒 |

この結果で決まること:

- **3.3 の「未設定は 0 件」を採る。** スナップショットが無い VM の `snapshot` は propSet に無い形で返る。同じ読みで、ほかのパスは 22 台すべて返っているので、「読めなかった」のではない。スナップショットを消した直後の返り方は、操作をしていないので確かめていない。
- **2.4 の 8（電源が切れた VM）は、決定のままでよい。** 電源が切れた VM は `gray`・`guestToolsNotRunning` を返すので、読んだ値のままだと「Tools が止まった」と区別できない。電源の状態を見て `reason = powered_off` を付ける。Tools の版は電源が切れても意味のある値が返るので、そのまま記録する。
- **2.4 の 7（起動時刻の許容差 60 秒）は、決定のままでよい。** ただし、ホスト 1 台・10 分の範囲では揺れは観測されなかったので、60 秒が足りるかの裏付けにはなっていない。

この結果では決めきれないこと:

- **2.4 の 6（ちらつき）。** 電源が入った VM が 6 台、観測が 10 分では、ちらつきが無いとは言えない。観測された範囲では 0 件である。利用者は、この結果を見て「1 回の観測で記録する」と決めた（2.4）。
- 大きな環境での時間と大きさ（7 章）。VM 22 台の値からの外挿になる。
- 権限が足りない対象、切断中のホスト、テンプレートの返り方（環境に無かった）。

### 同期の本体での実機の確かめ（PR D、2026-12-08）

PR D のコードで、検証用の vCenter 1 台（ホスト 1 台、VM 22 台）に対して、インベントリの同期を 2 回流した（間は 150 秒）。保存先は一時の DB で、本体の DB には書いていない。vCenter へは読み取りだけである。

| 確かめたこと | 結果 |
|---|---|
| 今の値の行 | 91 行（VM 22 台 × 4 キー、ホスト 1 台 × 3 キー）。`truncated` は 0 |
| 電源が切れた VM（16 台） | `vm.heartbeat` は `status = null`・`reason = powered_off`。`vm.tools` は `running = null`・`reason = powered_off` で、版は読めた値のまま |
| 電源が入った VM（6 台） | `vm.heartbeat` は `green`、`vm.tools` は `guestToolsRunning`。`reason` は null |
| スナップショット | 無い 18 台は `count = 0`、有る 4 台は 3・4・5・17（合計 29。道具の結果と一致） |
| 1 回目の変化の行 | 0 件（初めて読んだ値は変化を作らない） |
| 2 回目の変化の行 | 0 件（値が揺れて行が増えることは無かった） |
| 収集の状態 | 状態の最初の成功と最後の成功が記録され、失敗と警告は無い。関係と構成の成功も、同じ回に記録された |
| 時間 | 同期の全体（接続、関係、状態、構成、保存）で 5.7〜5.8 秒 |

## 10. PR の分け方

| PR | 内容 | 目安の行数（見込み） | 依存 |
|---|---|---|---|
| A | 本書（改訂 3） | 本書だけ | なし |
| B | 実機の確かめの道具とテスト（表と保存には触れない） | 250〜350 | A |
| （決定） | Claude が道具を検証用の vCenter で流し、結果を本書に追記する。2.4 の 6（ちらつき）を決め、7（起動時刻の許容差）を確かめ直す | 本書の更新 | B |
| C | 表、移行、保存、保持期間、収集の状態の列、テスト | 500〜600 | 決定の後 |
| D | 読み取り（関係の直後）、締め切りの取り分、正規化、有効フラグの分岐、スレッドの配線、模擬、テスト | 500〜600 | C |
| E | API、画面の収集の状態、文書、CHANGELOG、テスト | 400〜500 | D |
| F | `layoutEx` の大きさ、今の値の保存、テスト | 300〜400 | E と実機の確かめ |

- 行数は見込みである。C は、状態専用の保存の関数、状態専用の失敗の記録、`_READ_ERRORS` の追加、模擬の分をまとめて含む。
- B と決定は、表と保存より先に置く。道具の結果が出る前に、表の形を決めない。
- 担当は、利用者がその都度決める。本書では決めない。
- 画面の作業は、E に限る。対象ごとの画面は Issue #553 の範囲である。

## 11. 範囲外（後続）

- Issue #561（ハードウェアのヘルス）は 3.7 で実装した。残りは、センサーの画面・タイムラインへの表示・通知・緑でないセンサーの一覧の API。レビューで後続に回したものは次のとおり。
  - **一斉の unknown への変化（レビュー 1-4）。** BMC の再起動などで多数のセンサーが一度に `unknown` になると、要素ごとに変化の行ができる。先に実機で起こり方を確かめてから、要約の行にするかを決める。
  - **変わらない行の UPDATE の間引き（2 回目のレビューの 10）。** 読み値を毎回書くため、ホスト 100 台 × センサー 200 件で、同期のたびに約 2 万行の UPDATE になる（SQLite で 1.2〜1.6 秒。PostgreSQL は計っていない）。値（読み値を含む）が変わらない行は `verified_at` の更新を何回かに 1 回に間引く案を、実機の行数と保存の時間を見て決める。
  - **画面に出す文字列（2 回目のレビューの 11）。** 種類と名前の文字列からは C0 の制御文字と DEL だけを除いている。C1 の制御文字（`\x80`〜`\x9f`）と双方向の制御文字（U+202A〜U+202E、U+2066〜U+2069 など）は残るので、表示での扱いは画面を作る Issue で決める。
  - **要素ごとの `verified_at` と fillfactor（レビュー 4）。** 読み値を毎回書くので、要素の行の `verified_at` を毎回進めている。進めない形（要約の行の時刻で代える）と、PostgreSQL の更新の多い表の fillfactor は、実機の行数と保存の時間を見て決める。
  - **除外リストの見直し（3.7 のハードウェアではない種類）。** 実機のハードウェアで種類の文字列を確かめられていない。実機の道具の `type_groups`（`unlisted` と `excluded` の件数）を見て、ハードウェアでない種類が `unlisted` に混じっていれば `NON_HARDWARE_SENSOR_TYPES` に足す。
- Issue #565 の 2 つ目の PR（証明書とライセンスの期限）は 3.9 で実装した。2026-12-09 の利用者の決定どおり、一覧は `GET /api/inventory/attention/expirations` に分け、`HostAttentionReason` には足していない。対象は `ServiceInstance`、期限の判定は応答の時にした（3.9）。残りは次のとおり。
  - vCenter の証明書管理の REST（Issue #566 の REST の認証に依存）と、machine SSL 以外の証明書（STS の署名・信頼された root・solution user）。
  - 期限の一覧の画面と、要注意の一覧・タイムラインへの表示。
  - 評価版の判定（`editionKey` が `eval`）を変えるか。実機では期限のある割り当てが `evaluation=0` だったので、道具の新しい行（`edition`・`property_evaluation`）を利用者が実機で流してから決める。
  - 設計上の決定として、一覧に入れるかの判定に vCenter の `status` は使わない（3.9 の「期限の判定」。vCenter が既定で 240 日前から `expiring` と言っていても、残りが警告の日数より長ければ出さない）。例外は `notAfter` の無いホストの証明書で、`status` が `expired`・`expiring` なら期限を不明として出す。画面ではこの 2 つ（期限が不明な項目）を見分けて表示する。
- 期限の通知（アラート）も Issue #576 に渡す。材料: 判定は応答の時に行うので、変化の行は「期限の時刻が変わった（更新した）」「`status` が変わった」ときにしかできず、「期限まで 30 日を切った」という変化の行は無い。通知は `GET /api/inventory/attention/expirations` の結果（`state`・`days_left`）を定期に見て、前回の通知との差で決める形になる。持ち越した値（`carried_over`）・評価版（`evaluation`）・vCenter の証明書の `source`（負荷分散装置の証明書の可能性）は通知の文言で区別する。ライセンスの割り当てが外れると要素の行が消えるだけで期限の一覧からも消えるので、「外れた」ことの通知は変化の行（`vcenter.license` の要素の削除）を見る。割り当てが 0 件で返った回は 1 回だけ持ち越し（要約の `held`）、2 回続いたら削除の行ができるので、「すべて外れた」の通知は 1 回分遅れる。期限が不明な項目（`expires_at` が null、`state` は vCenter の判定）も一覧に出るので、通知の文言で区別する。
- 時刻のずれ・NTP の通知（アラート）は Issue #576 に渡す。材料: `host.time` の変化の行は `exceeds` の変化だけ（超えた・戻った）、`host.ntp` の変化の行は設定の変化。`GET /api/inventory/attention/hosts` の `reasons`。持ち越した回（`carried_over`）は通知の判定から外すか、別に扱う。`INVENTORY_STATE_TIME_SKEW_SECONDS` を変えると、ホストの時刻が変わっていなくても、次の読み取りで `exceeds` が変わったホストに変化の行ができる（通知の材料にするときは、`threshold_seconds` の変化を見分ける）。
- Issue #562（ストレージのパス）・Issue #565（時刻ずれ・証明書・ライセンス）の読み取り。それぞれの計画で、本書の表と要素の規則（3.5）を使う。Issue #562 の計画書（`docs/plans/2026-12-08-storage-paths.md`）の PR E は、本書の PR C（表と保存の関数）の後に始める。本書の PR D（読み取りの配線）には依存しない。
- プラグイン API に状態の種類を加えること（2.2。利用者が決める）。
- 対象ごとの詳細画面（Issue #553）。
- 状態を LLM に渡すこと（Issue #555 と Issue #557 の範囲）。（注記 2026-12-10: 利用者が、Issue #555 の生成に限り匿名化して送ると決めた。チャットとダイジェストには引き続き渡さない。扱いは [llm-investigation-summary](2026-12-08-llm-investigation-summary.md) の 2.4.1・3.4）
- イベントの無い状態の変化を、タイムラインのハイライトに出すこと。
- 電源の変化を、イベントの代わりに使うこと。イベントは今のまま残す。
- 状態の変化の通知（アラート）。Issue #576 の範囲である。

## 12. リスク

- **ちらつき:** ハートビートの値が一時的に変わると、変化の行が増える（2.3 の 6）。
- **ホストの起動時刻の揺れ:** `bootTime` が再起動以外で動くと、偽の「再起動」が出る（2.3 の 7）。
- **電源が切れた VM の値:** `gray` の意味と、電源が切れた VM のハートビートの返し方は未確認である。誤ると、「ハートビートが赤」の一覧が偽りになる。
- **電源の一斉の変化:** 電源を 1 回切ると、3 キーが同時に変わる。警告の数え方で扱う（2.3 の 12）。
- **Tools のアップグレード:** Tools の一斉の更新で、`version` が多くの VM で一度に変わる。キーごとの警告で知らせる。
- **毎晩のスナップショット:** 夜ごとに数の変化が出る（2.3 の 11）。
- **権限による欠損:** 権限で一部の値が読めないときは、missingSet に入る。持ち越すため、古い値が残る。3.3 の表で扱う。
- **moid の変更:** VM の登録し直しや Linked Mode の移動では moid が変わり、初めての値として扱われる（構成と同じ）。
- **個人の情報:** スナップショットの名前と説明は保存しない。ホスト名と VM 名は、関係と同じ扱いになる。ライセンスのキーは保存しない（3.5）。
- **締め切りの取り分:** 状態に取り分を与えると、構成の時間が減る。取り分は 2.3 の 5 で決める。
- **正規化の規則の変更:** 後で規則を変えたら、`format` を上げて、差分を出さないようにする（構成と同じ）。

## 13. 確かめていないこと

本書の改訂の時点で、次は確かめていない。

- 入れ子のパスの親が未設定のときの返り方（実機では、親が未設定の VM が現れなかった。9 章の「実機の確かめの結果」）。
- スナップショットを消した直後の `snapshot` の返り方。
- `bootTime` の揺れ（ホスト 1 台・10 分では 0 だった）と、ちらつきの頻度（電源が入った VM 6 台・10 分では 0 だった）。
- 切断中のホスト、テンプレート、権限が足りない対象の返り方。
- `layoutEx` からのスナップショットの大きさの求め方。
- 実機のホストの時刻と NTP（3.8）。差と往復は 1 台（利用者の確かめ）だけ。ホストが多いときの時間、PTP のホスト、権限が足りないときの例外の型、応答の無い `QueryDateTime` の起こり方は確かめていない。
- 実機の証明書とライセンス（3.9）。2026-12-09 に利用者が検証用の vCenter（ホスト 1 台）で道具を流し、`expirationDate`・`expirationHours`・`expirationMinutes` が並んで返ること、期限のある割り当てが 2 件で `evaluation=0` であることが分かった（3.9 の「実機で分かったこと」）。まだ確かめていないのは、評価版の判定（`editionKey` が `eval`）が実機と合うか（道具の `edition` と `property_evaluation` の行で見る）、`expirationDate` の型とどちらの `properties` に入るか（道具の `property name=… types=… sides=…` の行で見る）、実機の `certificateInfo` の権限（読み取り専用のロールで missingSet になるか）、永久ライセンスの返り方、ホストが多いときの `QueryAssignedLicenses` の時間と件数、`unassigned` の数え方が実機の画面と合うか、TLS を終端する装置の前で読んだ証明書。
- 実機のセンサーの値（3.7）。検証用の vCenter のホストは数値のセンサーが 0 件で `hardwareStatusInfo` も無いため、センサーを返すホストの `id` の有無・名前・件数・読む時間は vcsim でしか確かめていない。道具の `--sensors` で測る。
- 負荷の数値（7 章の見積もりは未測定である）。
- `DataKind` を広げたときの検証への影響（2.2）。CHANGELOG 1.3.0 の先例はあるが、この変更は未確認である。
- 提案レポートの判定（「できる」「一部」「できない」）の根拠は、本書では確かめ直していない。
