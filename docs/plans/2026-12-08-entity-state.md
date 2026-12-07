# 現在の状態を取得して記録する（VM とホストの状態）

最終更新: 2026-12-08（計画の初版です。実装は未着手です）

[障害調査の機能追加の提案レポート](../reports/troubleshooting-features/report.md)（以下「提案レポート」）の提案 TSF-04（[Issue #564](https://github.com/t-m0riyama/vcenter-event-assistant/issues/564)）の計画です。VM のスナップショット、VMware Tools の状態、ゲスト OS のハートビート、ホストの起動時刻とメンテナンスモードを、定期的に読んで保存します。

同じ仕組みを使う #561（ハードウェアのヘルス）、#562（ストレージのパス）、#565（時刻ずれ・証明書・ライセンス）も、保存先を本書の 2 章で決めます。Issue #579 の「着手の前に決めること」の 1 にあたります。

コードの場所は、バックエンドを `src/vcenter_event_assistant/` から、テストを `tests/` から書きます。行番号は、本書を書いた時点の origin/main（ac3aac3c）のものです。pyVmomi の型は、`uv sync` で入れた `.venv` の定義（`.venv/lib/python3.12/site-packages/pyVmomi/_typeinfo_vim.py`）で確かめました。値の中身は、まだ実機でも vcsim でも確かめていません（13 章）。

## 進捗

| PR | 内容 | 状態 |
|---|---|---|
| A | 本書 | 作成中です（PR の作成は利用者の判断です） |
| B | 現在の状態と変化の表、保持期間、収集の状態の列、マイグレーション、テスト | 未着手 |
| C | 読み取り（6 つのキー）、正規化、モック、確かめの道具 | 未着手 |
| D | API（対象の状態、要注意の VM の一覧、変化の一覧、収集の状態） | 未着手 |
| E | スナップショットの大きさ（`layoutEx`） | 未着手（D の後） |

各 PR は単独でマージでき、テストが通る状態にします。B → C → D の順に進め、E は C の後に行います。

## Context

現在、VM とホストについて保存しているのは、名前、関係、一部の構成だけです。

- 関係の読み取りは、VM の `runtime.host`・`datastore`・`network` などだけを読みます（`collectors/inventory.py:27-41` の `_PROPERTIES`）。
- 構成の読み取りは、ホストの `connectionState` と ESXi の構成、VM の `connectionState`・テンプレートの判定・`config.changeVersion` を読みます（`collectors/inventory_config.py:36-40`・`96-105`）。ホストの接続の状態は読んでいますが、保存していません。
- スナップショットの作成と削除は、イベントとタスクとして残ります。ただし、イベントの保持期間は既定で 7 日です（`settings.py:91-96`）。8 日より前に作られたスナップショットは、イベントからは見つけられません。
- ホストの再起動は、定期的に集めた情報からは分かりません。切断と再接続のイベントで推測するしかありません。

提案レポートの見込みは、3 つの場面です。古いスナップショットを持つ VM を一覧にする。ホストが無応答になった後、起動時刻から再起動の有無と時刻を知る。ゲスト OS が応答しなくなった VM を見つける。障害調査の UX 改善（Issue #553）の詳細画面にも、現在の状態として表示できます。

## 1. 前提（コードで確かめたこと）

### 同期の流れ

- `sync_inventory`（`services/inventory.py:429`）が、有効な vCenter を順に処理します（`_sync_enabled_vcenters`、`services/inventory.py:440`）。
- 読み取りは専用のデーモンスレッドで行います（`read_vcenter_inventory`、`services/inventory.py:115`）。関係の読み取り（`collectors/inventory.py:63` の `read_inventory`）の後に、`after_relations` で構成の読み取りを続けます（`services/inventory.py:330` 以降の `read()` の中の `publish`）。
- 関係と構成は、別々の `Future` で結果を返します。構成が失敗しても、関係の記録は残ります（同じ箇所）。
- 同時に動くスレッドは `_WORKER_COUNT`（2、`services/inventory.py:54`）までです。締め切りは `inventory_sync_timeout_seconds`（既定 300）の 8 割です（`services/inventory.py:56`）。
- 間隔は `inventory_sync_interval_seconds`（既定 600、`settings.py:57`）です。スケジューラーの `inventory_sync` ジョブが呼びます（`jobs/scheduler.py:421-428`）。

### 既存の構成の記録

- 今の値の表は `InventoryConfigState`（`db/models.py:252`）です。`(vcenter_id, moid, category)` で一意の行に、正規化した値（JSON）、値のハッシュ、`change_version`、`verified_at` を持ちます。
- 差分の表は `InventoryConfigDiff`（`db/models.py:271`）です。`element`・`attribute`・`old_value`・`new_value`・`changed_after`・`observed_at` を持ちます。
- 差分の読み取り（`services/inventory_config_diffs.py:129` の `read_config_diffs`、`:200` の `get_inventory_config_diffs`）は、`vcenter_id` と `moid` で絞るだけで、種類（`category`）では絞りません。種類の表示名は `_CATEGORY_LABELS`（`:27-34`）にあります。
- タイムラインのカードへの差分の添付（`services/incident_timeline_view.py:1326-1333`）も、`vcenter_id`・`moid` と時刻だけで絞ります。
- 大量の変化の警告（`services/inventory_config.py:240-254`）は、種類ごとに、比べた行が 20 以上あり、半分以上が変わったときに出ます。
- 保持期間の削除は `purge_old_inventory`（`services/inventory.py:528`）が行います。構成の差分は `inventory_config_retention_days`（既定 30、`settings.py:75`）で消えます。関係と管理対象は `event_retention_days` で消えます（`services/inventory.py:531-540`）。
- 構成の読み取りは `inventory_config_enabled`（既定は真、`settings.py:74`）で止められます。

### 読み取りの仕組み

- 構成の段 2（VM の詳細）は、`config.changeVersion` が変わった VM だけを読みます（`collectors/inventory_config.py:212` の `select_vm_details`）。電源・Tools・ハートビートの変化が `changeVersion` に出るかは、確かめていません。このため、本書の状態は段 2 の仕組みを使わず、毎回すべての VM とホストを読みます（3 章）。
- プロパティは `property_spec(kind, paths)` で作ります（`collectors/property_specs.py:19`）。`pathSet` は必ず list にします（PR #399 の注意。`property_specs.py` の冒頭に理由があります）。
- 直列化のテストには `tests/collectors/conftest.py:45` の `serialize_retrieve_call` を使います。
- 確かめの道具は `scripts/probe_inventory_config.py` にあり、テストは `tests/test_probe_inventory_config.py` にあります。本書の道具も同じ形にします。
- 模擬の構成は `mocks/mock_inventory.py:102` の `mock_inventory_config` にあります。

### pyVmomi の型（`.venv` の定義で確かめました）

| パス | 型 | 補足 |
|---|---|---|
| VM の `runtime.powerState` | `vim.VirtualMachine.PowerState` | 必須。電源の状態 |
| VM の `snapshot` | `vim.vm.SnapshotInfo` | 任意。`rootSnapshotList`（`vim.vm.SnapshotTree[]`）を再帰でたどる |
| `vim.vm.SnapshotTree` の `createTime`・`childSnapshotList` | 日時・再帰の配列 | `name`・`description` は保存しない（3 章） |
| VM の `guest.toolsRunningStatus` | 文字列（列挙の定義は `guestToolsNotRunning`・`guestToolsRunning`・`guestToolsExecutingScripts`） | |
| VM の `guest.toolsVersionStatus2` | 文字列 | 列挙の定義ではなく文字列。`guestToolsNotInstalled` などの値は、実機で一覧を確かめます |
| VM の `summary.quickStats.guestHeartbeatStatus` | `vim.ManagedEntity.Status`（`gray`・`green`・`yellow`・`red`） | `summary` の部分型を経由するパス |
| VM の `layoutEx` | `vim.vm.FileLayoutEx`（任意） | `file[].size`（long）、`snapshot[].key`・`dataKey`・`memoryKey`、`disk[].chain[].fileKey` を持つ（E の PR で使います） |
| ホストの `runtime.bootTime` | `vmodl.DateTime`（任意） | 切断中は None になりえます |
| ホストの `runtime.inMaintenanceMode` | 真偽 | |
| ホストの `runtime.connectionState` | `vim.HostSystem.ConnectionState` | 既に読んでいます（`collectors/inventory_config.py:36-40`） |

型の定義にあることを確かめただけです。次の値は、まだ確かめていません。

- `gray` が何を表すか。電源が切れた VM で、ハートビートがどの値で返るか。
- `guestToolsNotInstalled` のときに、`guestToolsNotRunning` が返るか。
- `bootTime` が再起動以外で変わるか。
- スナップショットが無い VM で、`snapshot` が `propSet` に無いか、None か。
- 電源を入れた直後と、Tools を更新した直後に、どの値が返るか。

### プラグイン API の現状

- 状態の種類を外部のプラグインに出す口はありません。`DataKind` は `Literal["event", "metric", "log"]` です（`packages/plugin-api/src/vcenter_event_assistant_plugin_api/__init__.py:32`）。
- `CollectionBatch` は既定値のあるフィールドだけで作られています。後から足した `event_range` も任意のフィールドです（`__init__.py:167-175`）。
- 版は `PLUGIN_API_VERSION = 1` です（`__init__.py:31`）。ホストは版の一致を見ます（`packages/plugin-api/src/vcenter_event_assistant_plugin_api/validation.py:102`）。`data_kinds` は既知の 3 つだけを受け付けます（`validation.py:130`）。
- 任意のフィールドを足して版を上げなかった先例は、`packages/plugin-api/CHANGELOG.md:94` にあります。

## 2. 決めること

### 2.1 現在の状態の保存先（#561・#562・#564・#565 に共通）

案は 2 つあります。

- **案 A: 構成の記録の表に種類を加えます。** `inventory_config_states` に `vm_state`・`host_state` などの種類を加え、変化は `inventory_config_diffs` に入れます。
- **案 B: 新しい表を 2 つ作ります。** 今の値の表 `inventory_entity_states` と、変化の表 `inventory_entity_state_changes` です。読み取りのスレッド、接続、値のハッシュ（`collectors/config_values.py:33`）、正規化の版、再設定の規則は共有します。新しく書くのは保存と差分の部分です。

| 観点 | 案 A | 案 B |
|---|---|---|
| 変更の量 | 小さいです。表の数は増えず、種類と持ち越しの規則を足します | 中くらいです。表 2 つ、移行 1 つ、保存の関数（見込みで 300 行前後） |
| 再利用 | 保存・再設定・持ち越し・時刻の意味をそのまま使えます | 共有の部品を取り出して使います。再設定の規則は写します |
| 構成の差分への混入 | 種類で絞る処理を、差分の一覧・カードへの添付・出力の 3 か所以上に足す必要があります（1 章の `services/inventory_config_diffs.py:129` と `services/incident_timeline_view.py:1326-1333`）。漏れると、電源や Tools の変化が「構成の差分」の欄とカードに出ます | 混入しません。構成の差分の欄とカードは今のままです |
| 警告 | 種類ごとの割合で判定するため、VM の電源を一斉に切ると、Tools とハートビートの変化で「大量の変化」の警告が誤って出ます | 警告を別に持てます |
| 有効・無効 | 構成の読み取りと同じ `inventory_config_enabled` で止まります。構成を止めると状態も止まります | 状態専用の有効フラグを持てます |
| 保持期間 | `inventory_config_retention_days`（30 日）と同じになります | 状態専用に決められます（例: 再起動の履歴を長く残す。Issue #577 と合わせる） |
| 移行 | 列を足すだけで済みます | 表 2 つを作ります |

**推す案は B です。** 理由は次の 3 つです。

1. 構成の差分の読み取りは、種類で絞らずに対象の moid で引いています（1 章）。状態を同じ表に入れると、利用者が「構成」と見ている欄に、ハートビートの変化が混ざります。絞り込みを後から足すと、絞り忘れが起きえます。
2. 変化の性質が違います。構成は、利用者が変えた値を記録します。状態は、電源や Tools のように、運用の中で頻繁に変わる値を含みます。警告の判定、保持期間、有効フラグを別々に決められるほうが、運用の判断がしやすくなります。
3. 共有する部品は多いです。読み取りの仕組み、値のハッシュ、正規化の版、接続の失敗の記録、再設定の規則は、表が別でも使えます。増えるのは保存と差分の部分だけで、見込みでは構成の保存（`services/inventory_config.py` の 254 行）より小さくなります。

案 A を選ぶなら、構成の差分の欄に状態の変化も出してよい、と決めることになります。その場合でも、種類で絞る処理は 3 か所に足す必要があります。

### 2.2 状態を出力する種類をプラグイン API に加えるか

**本書では加えません。** 理由は次のとおりです。

- #561・#562・#564・#565 は、どれも組み込みの pyVmomi の読み取りで取れます。外部のプラグインを通す必要がありません。
- 種類を足すには、`DataKind` を広げ、ホストの検証（`validation.py:130`）も広げる必要があります。新しいホストは新しい種類を受けられますが、古いホストは、その種類を宣言したプラグインを拒みます。そのため、ホストを先にリリースし、プラグインを後から宣言する順になります。
- 版は `PLUGIN_API_VERSION = 1` のままにできる見込みです。任意のフィールドの追加は版を上げずに行われた先例があります（`CHANGELOG.md:94`）。ただし、その先例は `CollectionBatch` へのフィールドの追加です。`DataKind` の拡張が版の一致の検証（`validation.py:102`）に影響しないかは、実装のときにテストで確かめます。
- 外部のプラグインが状態を出す必要が出たら、別の計画として扱います。今回は範囲外にします。

### 2.3 そのほかに利用者が決めること

1. **変化の履歴の保持期間。** 本書は既定を 30 日とし、設定名を `inventory_state_retention_days` にすることを提案します。再起動の履歴を、Issue #577 の材料と合わせてさらに長くするかは、後で決めます。
2. **状態の有効フラグを別にするか。** 本書は `inventory_state_enabled`（既定は真）を別に持つことを提案します。構成の読み取りを止めても、状態の読み取りは続けられます。
3. **ちらつきの扱い。** ハートビートや Tools の状態が、観測のたびに一時的に変わると、変化の行が増えます。本書は、1 回の観測で変わったら記録する案（簡単）と、連続して 2 回の観測で同じ値になったら確定する案（ちらつきを抑える）を挙げます。どちらにするかは、実機で 2 回読んだ結果を見て決めます（9 章）。
4. **ホストの起動時刻の許容差。** `bootTime` が観測のたびに秒の単位で動くかどうかは、未確認です。動くなら、差が許容差より小さいときは変化にしないようにします。案は 60 秒です。
5. **画面に出すかどうか。** 本書は画面を増やしません。API と、既存の収集の状態の欄（設定の vCenter の一覧）に、状態の読み取りの状態だけを出します。対象ごとの表示は #553 の詳細画面で行います。
6. **スナップショットの大きさを取るかどうか。** 取る場合は E の PR で、今の値だけを保存します（8 章）。
7. **電源が切れた VM の値。** 電源が切れている間の Tools とハートビートを、そのまま記録するか（本書の案）、持ち越すか。

## 3. 読むプロパティと保存する値

### 3.1 キーと値

状態は、対象ごと・キーごとに 1 行の今の値を持ちます。キーは、関連する属性をまとめた名前にします。

| キー | 対象 | 元の属性 | 値（JSON） | 持ち越し |
|---|---|---|---|---|
| `vm.power` | VM | `runtime.powerState` | `{"power_state": "poweredOn"}` | 接続していない VM だけ持ち越す |
| `vm.tools` | VM | `guest.toolsRunningStatus`・`guest.toolsVersionStatus2` | `{"running": "...", "version": "..."}` | 接続していない VM だけ持ち越す |
| `vm.heartbeat` | VM | `summary.quickStats.guestHeartbeatStatus` | `{"status": "green"}`。電源が切れている VM は `{"status": null, "reason": "powered_off"}` | 接続していない VM だけ持ち越す |
| `vm.snapshots` | VM | `snapshot.rootSnapshotList` | `{"count": 2, "oldest_created_at": "2026-11-01T01:00:00Z"}` | 接続していない VM だけ持ち越す |
| `host.boot` | ホスト | `runtime.bootTime` | `{"boot_time": "2026-12-01T03:00:00Z"}` | 切断中のホストは持ち越す |
| `host.maintenance` | ホスト | `runtime.inMaintenanceMode` | `{"in_maintenance": false}` | 切断中のホストは持ち越す |

- キーを分けるのは、変化の行を小さくするためです。ハートビートのちらつきが、Tools のバージョンの行を巻き込まないようにします。
- スナップショットの名前と説明は、保存しません。数と最も古い作成日時だけにします。名前には業務の情報が入りえるためです。
- 時刻は、UTC の ISO 8601 の文字列にし、秒の単位にそろえます。
- `vm.snapshots` の `count` は、`rootSnapshotList` を再帰でたどって数えます。`oldest_created_at` は、すべてのノードの `createTime` の最小値です。
- VM のテンプレートは除きます（関係の読み取りと同じです。`collectors/inventory.py` の `summary.config.template` の判定）。

### 3.2 読み方

- **独立した読み取りにします。** 関係の読み取り（`collectors/inventory.py:63`）には足さず、構成の読み取りの後に、同じスレッドで 3 つ目の `RetrievePropertiesEx` として行います。理由は、どれか 1 つのパスが拒まれたときに、関係の同期まで止めないためです。1 章の「段 1 のパス」の経験（`configurationEx` が `InvalidProperty` になった）から、新しいパスの失敗は起きえます。
- **毎回すべてを読みます。** `changeVersion` による絞り込みは使いません。電源・Tools・ハートビートの変化が `changeVersion` に出るかは確かめていないためです。VM 1 台あたりの量は構成の段 1 より小さい見込みですが、未測定です（7 章）。
- **締め切りは既存の仕組みを使います。** 構成と同じ締め切り（`services/inventory.py:56`）を使います。状態の読み取りが締め切りを過ぎたら、状態の失敗として記録し、関係と構成の記録は残します。
- **パス。** `property_spec` で作り、`pathSet` は list にします。`summary.quickStats.guestHeartbeatStatus` は部分型を経由するため、`InvalidProperty` になるかを実機で確かめます（9 章）。失敗したら、このキーだけを外して読み直すのではなく、状態の読み取りの失敗にします。構成の「パスの代わり」のような仕組みは、まずは作りません。
- **直列化。** 要求の全体を `serialize_retrieve_call`（`tests/collectors/conftest.py:45`）で直列化し、テストで確かめます（PR #399 の注意）。
- **スナップショットの走査。** `rootSnapshotList` は再帰でたどり、深さに上限を置きます（循環は無い想定ですが、防御として 64 段までにします）。

### 3.3 正規化と比べ方

- 値は、辞書・文字列・数値・真偽・None だけにします。列挙は文字列にします。
- 比べるのは、値の JSON から作る `value_hash` です（`collectors/config_values.py:33` の方法）。ハッシュが同じなら、値は変えません。
- **持ち越し:** 接続していない対象は、そのキーの値と `verified_at` を変えません（構成と同じです）。電源が切れている VM は持ち越しません。電源が切れていることは、読めている値だからです。
- **再起動:** `host.boot` の値が、前の値より新しくなったとき、変化の行に `kind = reboot` を付けます。再起動の時刻は、新しい `boot_time` を使います。観測の間の時刻ではなく、再起動の時刻そのものです。切断の間に再起動しても、再接続の後の最初の読み取りで分かります。
- **変化の幅:** 構成と同じ意味にします。`changed_after` は前の値の `verified_at`、`observed_at` は今回の観測の時刻です。
- **名前の写し:** 変化の行には、`entity_name` と `entity_type` を写します。`inventory_objects` は 7 日で消えるため、結合に頼りません（`db/models.py:147`）。
- **vCenter の入れ替わり:** `state_instance_uuid` が変わったら、その vCenter の今の値をすべて消して、やり直します。構成の `persist_inventory_config` の `reset`（`services/inventory_config.py:65`）と同じ規則です。

### 3.4 変化の見せ方

| キー | 変化の例 | 表示（API と将来の画面） |
|---|---|---|
| `vm.power` | `poweredOn` → `poweredOff` | 電源の変化（イベントとも重なります） |
| `vm.tools` | `guestToolsRunning` → `guestToolsNotRunning` | Tools の状態の変化 |
| `vm.heartbeat` | `green` → `red` | ハートビートの変化 |
| `vm.snapshots` | `count` 1 → 2 | スナップショットの数の変化 |
| `host.boot` | 切断の後に `boot_time` が新しくなった | 「再起動」（時刻つき） |
| `host.maintenance` | `false` → `true` | メンテナンスモードの変化 |

## 4. 保存の形（PR B）

### 4.1 表

**`inventory_entity_states`**（今の値）

- `id`、`vcenter_id`（FK → vcenters、`ondelete="CASCADE"`）、`moid`（256）、`entity_type`（256）、`entity_name`（1024）
- `key`（64）、`format`（Integer。正規化の版）、`value`（JSON）、`value_hash`（64）
- `verified_at`（今の値が有効だったと最後に確かめた時刻。構成と同じ意味）
- 一意: `(vcenter_id, moid, key)`
- 観測で変わったら行を更新します。見えなくなった対象の行は消します（構成と同じです）。

**`inventory_entity_state_changes`**（変化）

- `id`、`vcenter_id`（FK → vcenters、`ondelete="CASCADE"`）、`moid`（256）、`entity_type`（256）、`entity_name`（1024）
- `key`（64）、`kind`（32。`change` または `reboot`）
- `old_value`・`new_value`（JSON、NULL 可）、`occurred_at`（NULL 可。再起動の時刻）
- `changed_after`・`observed_at`（構成と同じ意味）。CHECK: `changed_after <= observed_at`
- 索引: `(vcenter_id, moid, observed_at)`、`(observed_at)`（保持期間の削除）

**`inventory_sync_states` に列を足します**（構成の列と同じ形です）

- `state_instance_uuid`、`state_first_success_at`、`state_last_started_at`、`state_last_success_at`、`state_last_failure_at`、`state_last_error`（Text）、`state_last_warning`（Text）、`state_last_warning_at`、`state_object_count`

マイグレーションは `alembic/versions/` に置きます。現在の head は `5b6c7d8e9f0a`（`5b6c7d8e9f0a_add_event_collection_coverage.py`。`uv run alembic heads` で確かめました）です。実装のときに、`origin/main` で head を確かめ直します。

### 4.2 保持期間

- 設定 `inventory_state_retention_days`（既定 30、下限 1）を、`settings.py:74-75` の構成の設定の隣に足します。
- `purge_old_inventory`（`services/inventory.py:528`）に、`observed_at` が保持期間より前の変化の行を消す処理を足します。
- 今の値の表は、時刻では消しません。対象が見えなくなったときと、vCenter の削除（CASCADE）で消えます。

### 4.3 収集の状態

- 失敗は、構成と同じく別のトランザクションで `state_last_failure_at` と `state_last_error` に残します（`services/inventory.py:284` の `_record_failure` の形）。
- 大量の変化（1 回の観測で 20 以上の変化かつ半分以上）は、警告として `state_last_warning` に残します。判定は構成とは別に、状態の列で行います。

## 5. 読み取りと保存の流れ（PR C）

1. **読み取り（スレッド）:** 構成の読み取りの後に、`collectors/entity_state.py`（新規）で読みます。VM とホストの 6 つのキーの元の属性だけを読みます。模擬のモードでは、`mocks/mock_inventory.py` に、同じ形の値を返す関数を足します（`mock_inventory_config` と同じ作りです）。
2. **正規化（純粋な関数）:** 属性を `getattr` で読み、3 章の規則で値にします。テストでは偽のオブジェクトで値を与えます。
3. **保存（別のトランザクション）:** 3 章の規則で、今の値の行と変化の行を作ります。`verified_at` は `max(今回の読み始め, 前の verified_at)` にします（構成と同じです）。
4. **失敗:** 読み取り・締め切り・保存の失敗は、4.3 の列に残します。関係と構成の記録は変えません。

## 6. API と画面（PR D）

### API

- `GET /api/inventory/entity-states?vcenter_id=…&entity_moid=…`（viewer 以上）。対象の今の値を返します。`vcenter_id` と `entity_moid` は必須にし、長さの上限は既存の API（`min_length=1`・`max_length=256`）に合わせます。
- `GET /api/inventory/entity-state-changes?vcenter_id=…&entity_moid=…&from=…&to=…`（viewer 以上）。変化の幅が期間と重なる行を、新しい順に最大 200 件と総数で返します。再起動の行（`kind = reboot`）を含みます。
- `GET /api/inventory/attention/vms?vcenter_id=…&reason=…`（viewer 以上）。次の VM の一覧を返します。
  - `tools_not_running`: 電源が入っていて、`running` が `guestToolsNotRunning`。
  - `tools_not_installed`: 電源が入っていて、`version` が `guestToolsNotInstalled`。Tools が無いことは、動いていないことと分けて返します。
  - `heartbeat_red`: 電源が入っていて、ハートビートが `red`。
  - 電源が切れた VM は、どの理由にも入れません。電源が切れていれば、Tools が動いていないのは当然だからです。
  - 各項目に `verified_at` と、持ち越しの有無を返します。古い値に基づく一覧だと分かるようにするためです。
- 収集の状態は、既存の `GET /api/inventory/status`（`api/routes/inventory.py:129`）の vCenter ごとの項目に `state_*` の列を足します（構成の列と同じ形）。
- 状態の値は、LLM に渡しません（構成の差分と同じ扱いです）。

### 画面

- 本書では、新しい画面を作りません。設定の vCenter の一覧の収集の状態に、状態の読み取りの最後の成功と失敗を出す程度にとどめます（構成の読み取りの状態と並べます）。
- 対象ごとの表示は、#553 の詳細画面で行います。その画面は、この API を使います。
- 画面を作るときは、利用者ガイドの文書（`docs/userguide/`）と、画面の確かめ（`docs/development/frontend.md`）に従います。

## 7. 負荷の見積もりと測り方

- **見積もりは未測定です。** 1 台の VM で、`vm.power`・`vm.tools`・`vm.heartbeat` はそれぞれ数十バイトです。`vm.snapshots` はスナップショットの数に比例します。ホストは 2 キーだけなので小さいです。
- **比べる対象:** 構成の段 1 は、登録済みの vCenter（ホスト 1 台・VM 21 台）で約 13 KB、0.17 秒でした（`docs/plans/2026-11-26-config-snapshots.md` の 2 章「確かめた結果（実機）」）。状態の読み取りも同じ桁になる見込みですが、実機の値で確かめます。
- **保存の量:** 今の値は、VM 1 台あたり最大 4 行、ホスト 1 台あたり 2 行です。変化の行は、変わった分だけ増えます。
- **締め切り:** 同じスレッドで、構成の後に行います。締め切りは `inventory_sync_timeout_seconds` の 8 割（240 秒）です（`services/inventory.py:56`）。構成の段 2 が時間を使うと、状態の読み取りの時間が足りなくなりえます。その場合は次の観測に回し、失敗として記録します。
- **測り方:** 道具（9 章の `scripts/probe_entity_state.py`）が、要求の大きさ（バイト）、時間、件数を出します。実機は、利用者が登録済みの vCenter で実行します。vcsim で規模を変える方法は未確認で、PR C で確かめます。
- **判断の基準:** 状態の読み取りの時間が、構成の読み取りと同じ桁で、締め切りの 8 割に収まることです。収まらなければ、読み取りの間隔を分けるか、キーを減らすかを決めます。

## 8. スナップショットの大きさ（PR E）

- 大きさは `layoutEx` から求めます。`layoutEx` は任意の型で、VM のすべてのファイル（ディスク、ログ、構成のファイル）を含みます。VM 1 台あたりの量が大きく、VM が多い環境では負荷になります。
- 読むのは、スナップショットを持つ VM だけにします。`snapshot` が空でない VM だけを対象にします。
- 大きさの求め方は未確認です。案は、`snapshot[].dataKey`・`memoryKey` と `disk[].chain[].fileKey` で、そのスナップショットに属するファイルを選び、`file[].size` を合計する方法です。ただし、親のディスクをどこまで含めるかは、実機で確かめます。`file[].uniqueSize`（version 8 以降、任意）が使えるかも未確認です。
- 保存は、今の値だけにします。大きさは差分ディスクの成長で毎回変わるため、変化の履歴にすると行が増えます。
- 読む頻度は、スナップショットの数が変わったとき、または一定の間隔（案は 1 日）ごとにします。
- PR E は、C と D の後に、別の PR にします。Issue #564 の提案どおり、数と作成日時だけなら負荷は小さいため、大きさは分けて評価します。

## 9. 確かめ方

### 自動のテスト

- **PR B:** 次を確かめます。どのテストも、その守りを外すと落ちることを確かめます。
  - 同じ値のとき、行が増えず、変化の行も無いこと。
  - 電源が切れた VM の `vm.heartbeat` が持ち越されず、`reason = powered_off` の値になること。
  - 接続していない VM と、切断中のホストのキーが持ち越され、`verified_at` が動かないこと。
  - 再接続の後、前の `verified_at` が `changed_after` になること。
  - `host.boot` が新しくなると、`kind = reboot` の行が `occurred_at` つきで入ること。
  - `instance_uuid` が変わると、今の値が消えて、変化が出ないこと。
  - 保持期間の削除と、CHECK 制約。
  - 移行（`tests/test_db_session_migrations.py` の書き方に合わせます）。
  - PostgreSQL のテストは、名前に `postgres` を入れます（`.github/workflows/ci.yml:265-275` の `-k postgres` で選ばれます）。
- **PR C:** 正規化を偽のオブジェクトで確かめます。`serialize_retrieve_call`（`tests/collectors/conftest.py:45`）で、新しい要求が直列化できることを確かめます。モックの値が、正規化の規則を通ることを確かめます。
- **PR D:** API の応答（`tests/test_inventory_api.py` の書き方に合わせます）、権限（`tests/test_route_policy.py`）、要注意の VM の一覧の条件（電源が切れた VM が入らないこと）を確かめます。
- **PR E:** `layoutEx` の偽の値から、スナップショットの大きさが期待どおり求まることを確かめます。

### vcsim

- 電源が切れた VM、スナップショットを 2 件持つ VM、Tools が入っていない VM を作り、PR C の読み取りが値を返すことを確かめます。作り方は未確認で、PR C で決めます。
- vcsim の値が、実機と同じとは限りません。vcsim で確かめられるのは、値が返ることと、型が合うことです。

### 実機（利用者が実行する道具）

`scripts/probe_entity_state.py` を足します（`scripts/probe_inventory_config.py` と同じ形です）。登録済みの vCenter の名前を引数に取り、本体の DB から接続情報を読み、状態の読み取りだけを行います。DB にも vCenter にも書き込みません。利用者が実行して出力を貼ります。Claude は実機に接続しません。vCenter Lookup Bridge は使いません（`no-vlb-dependency` の方針）。

道具が出すもの:

- キーごとに、パスが受け付けられたか、失敗した例外の型（`InvalidProperty` など）。
- パスごとに、`propSet` にあった件数、`missingSet` に入った件数、どちらにも無かった件数、空だった件数。
- 電源の状態ごとの、ハートビートと Tools の値の件数。
- `toolsVersionStatus2` の値の種類と件数。
- 再起動の確かめ: 間隔を空けて 2 回読み（既定 300 秒）、`bootTime` が変わった件数と、差の大きさ。
- 2 回の読み取りの間の、変化の件数（ちらつきの確かめ）。
- 要求の大きさ（バイト）と時間。

出さないもの: 対象の名前、moid、スナップショットの名前、ホスト名です。出すのは、パス、キー、件数、大きさ、時間、例外の型だけにします。

## 10. PR の分け方

| PR | 内容 | 目安の行数 | 担当 | 依存 |
|---|---|---|---|---|
| A | 本書 | 本書だけ | Claude | なし |
| B | 表 2 つ、移行、保存、保持期間、収集の状態の列、テスト | 500〜600 | Claude（状態の設計の PR） | A と 2 章の決定 |
| C | 読み取り、正規化、モック、確かめの道具、テスト | 500〜600 | 単純な実装は Sol、読み取りの規則は Claude が確かめる | B |
| D | API、権限、テスト、CHANGELOG | 300〜400 | Sol | B（C の後でもよい） |
| E | `layoutEx` の大きさ、今の値の保存、テスト | 300〜400 | 実機の確かめの後に決める | C |

- 各 PR の後に、レビューは Opus 5.5 のサブエージェントで行います。
- 画面の作業は、この計画の範囲外です（#553）。
- PR C は、読み取りと道具に分けてもかまいません。

## 11. 範囲外（後続）

- #561（ハードウェアのヘルス）・#562（ストレージのパス）・#565（時刻ずれ・証明書・ライセンス）の読み取りです。それぞれの計画で、本書の表を使います。
- プラグイン API に状態の種類を加えること（2.2）。
- 対象ごとの詳細画面（#553）。
- 状態を LLM に渡すこと（#555 と #557 の範囲）。
- イベントの無い状態の変化を、タイムラインのハイライトに出すこと。
- 電源の変化を、イベントの代わりに使うこと。イベントは今のまま残します。
- 状態の変化の通知（アラート）。#576 の範囲です。

## 12. リスク

- **ちらつき:** ハートビートの値が一時的に変わると、変化の行が増えます。2.3 の 3 で決めます。
- **ホストの起動時刻の揺れ:** `bootTime` が再起動以外で動くと、偽の「再起動」が出ます。許容差と実機の確かめで抑えます（2.3 の 4）。
- **電源が切れた VM の値:** `gray` の意味と、電源が切れた VM のハートビートの返し方は未確認です。誤ると「ハートビートが赤」の一覧が偽りになります。
- **Tools のアップグレード:** Tools の一斉の更新で、`version` が多くの VM で一度に変わります。大量の変化の警告で知らせます（4.3）。
- **権限による欠損:** 権限で一部の値が読めないときは、`propSet` に無いか、`missingSet` に入ります。持ち越すため、古い値が残ります。
- **moid の変更:** VM の登録し直しや Linked Mode の移動では moid が変わり、初めての値として扱われます（構成と同じです）。
- **個人の情報:** スナップショットの名前と説明は保存しません。ホスト名と VM 名は、関係と同じ扱いになります。
- **正規化の規則の変更:** 後で規則を変えたら、`format` を上げて、差分を出さないようにします（構成と同じです）。
- **締め切り:** 構成の段 2 と状態の読み取りが、同じスレッドの締め切りを分け合います。大きな環境では、状態の読み取りが次の観測に回ります。

## 13. 確かめていないこと

本書の作成時点で、次は確かめていません。

- 実機と vcsim での、6 つのパスの受け付け（`InvalidProperty` の有無を含みます）。
- 電源が切れた VM のハートビートと Tools の値。
- `bootTime` の揺れ。
- `toolsVersionStatus2` の値の一覧。
- スナップショットが無い VM で、`snapshot` が `propSet` に無いか、None か。
- `layoutEx` からのスナップショットの大きさの求め方。
- 負荷の数値（7 章の見積もりは未測定です）。
- `DataKind` の拡張が、版の検証に影響しないこと（2.2）。
- 提案レポートの判定（「できる」「一部」「できない」）の根拠は、本書の作成では確かめ直していません。
