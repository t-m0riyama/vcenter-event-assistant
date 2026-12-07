# ストレージのパスと LUN の状態を取得する

最終更新: 2026-12-08（レビューを受けて改訂。実機の確認はまだしていない）

[障害調査の機能追加の提案レポート](../reports/troubleshooting-features/report.md)（以下「提案レポート」）の提案 TSF-02（Issue #562）の計画である。ESXi ホストのストレージのパス（経路）と LUN（論理ユニット）の状態を定期的に読み、次の 2 つを可能にする。

1. パスが切れて冗長性が下がった状態を、ホストと LUN ごとに今の値と変化の履歴として見る。
2. PDL や APD の検知から、影響を受けるデータストアと VM をたどる。

本書では、vCenter の管理対象を一意に指す ID（`vm-42` のような値）を **moid** と呼ぶ。ストレージデバイスを指す ID を **デバイス ID** と呼び、ESXi の正規の名前（`naa.*` などの canonical name）を使う。コードの場所は、バックエンドを `src/vcenter_event_assistant/` から、テストを `tests/` から書く。行番号は、本書を書いた時点の origin/main（ac3aac3c）のものである。

今の状態の保存先は、Issue #564（TSF-04）の計画の案 B に合わせる。新しい表 `inventory_entity_states` と `inventory_entity_state_changes` を使う。構成の記録の表に種類を足す案は採らない（2 章と 7 章）。

## 進捗

| PR | 内容 | 状態 |
|---|---|---|
| A | 本書（Issue #562 の計画） | 改訂中。PR の作成は利用者の判断 |
| B | 実機の確認の道具（読み取り専用。DB には書かない） | 未着手 |
| C | データストアと VMFS の LUN の対応（独立したジョブと独立した表） | 未着手。Issue #564 の決定を待たない。B の結果の後 |
| D | PDL の照会（時点を指定して、デバイスからデータストアと VM をたどる API） | 未着手。C の後 |
| E | LUN とパスの今の値と変化（Issue #564 の表を使う） | 未着手。Issue #564 の PR B と、B の結果の後 |
| F | 変化の一覧の API、タイムラインの区画、利用者ガイド | 未着手。E の後 |
| G | 影響範囲マップへの LUN の関係（任意） | 未着手。利用者の決定（8 章）の後 |

各 PR は単独でマージでき、テストが通る状態にする。B の結果を見てから C 以降の細部を決める。

## Context

現在、ストレージのパスの状態は集めていない。

- パスが切れても、vCenter のイベントが出れば記録される。しかし、どの LUN で、いまパスがいくつ残っているかは、イベントからは分からない。
- SSH 診断の `esxi.paths`（`esxcli storage core path list`）で手動で確かめられるが、定期的には取っていない（`services/diagnostics/catalog.py:220-225`）。このコマンドの説明は、パス 1 本につき約 800 バイトとしている（同 222 行）。
- PDL の障害パターンは、イベントの本文からデバイス ID を取り出す（`device_ids.py`）。しかし、影響範囲がたどる関係は、VM・ホスト・クラスタ・データストア・ネットワークの間だけである（`services/inventory_impact.py:38-67`）。デバイス ID とデータストアの対応を持たないため、どのデータストアと VM が影響を受けるかは自動では出ない。

提案レポートの見込みは、ストレージの障害の 2 つの場面である（レポート 4 章の TSF-02）。

## 1. 前提（型の定義、vcsim、コードで確かめたこと）

### 1.1 型の定義から分かる値と項目

pyVmomi の型の定義（`.venv/lib/python3.12/site-packages/pyVmomi/_typeinfo_vim.py`）から、次を確かめた。

| 項目 | 型と値 | 定義の行 |
|---|---|---|
| `MultipathInfo.Path.pathState` | 文字列。値の列挙は `vim.host.MultipathInfo.PathState`: `standby`・`active`・`disabled`・`dead`・`unknown` | 1944 行（列挙）、1950 行（Path） |
| `MultipathInfo.Path.state` | 文字列（任意、version 5） | 1950 行 |
| `MultipathInfo.Path.isWorkingPath` | 真偽（任意） | 1950 行 |
| `MultipathInfo.Path.name` | 文字列（`vmhba1:C0:T0:L0` の形。vcsim で確認） | 1950 行 |
| `MultipathInfo.LogicalUnit` | `key`・`id`・`lun`（`ScsiLun` へのリンク）・`path[]`・`policy`・`storageArrayTypePolicy`（任意） | 1949 行 |
| `MultipathInfo.LogicalUnitPolicy.policy` | 文字列（`VMW_PSP_FIXED` など。値の列挙は定義にない） | 1945 行 |
| `ScsiLun.lunType` | 列挙 `vim.host.ScsiLun.ScsiLunType`: `disk`・`tape`・`printer`・`processor`・`worm`・`cdrom`・`scanner`・`opticalDevice`・`mediaChanger`・`communications`・`storageArrayController`・`enclosure`・`unknown` | 2094 行 |
| `ScsiLun.operationalState` | 文字列の配列。値の列挙は `vim.host.ScsiLun.State`: `unknownState`・`ok`・`error`・`off`・`quiesced`・`degraded`・`lostCommunication`・`timeout` | 2093 行（項目）、2098 行（列挙） |
| `ScsiLun.canonicalName` | 文字列（任意） | 2093 行 |
| `ScsiDisk.localDisk` | 真偽（任意、version 10）。`ScsiLun` ではなく `ScsiDisk` の項目である | 3754 行 |
| `HostConfigInfo.multipathState` | `vim.host.MultipathStateInfo`（任意、version 5）。その `path[]` は `name` と `pathState`（文字列）だけを持つ | 1951〜1952 行 |
| `vim.host.FileSystemMountInfo.volume` | 宣言型は `vim.host.FileSystemVolume`。VMFS の値は派生型の `vim.host.VmfsVolume` で返る（`uuid`・`extent[]`） | — |
| `vim.host.VmfsDatastoreInfo.vmfs` | `vim.host.VmfsVolume`（任意）。`extent[]` は `vim.host.ScsiDisk.Partition`（`diskName`・`partition`） | — |

注意: 型の定義の列挙は、値の範囲を示すだけである。実機で実際に出る値は、B の道具で確かめる（4 章）。

### 1.2 vcsim で確かめたこと（2026-12-08、govc）

vcsim は `vcsim -l 127.0.0.1:…` で起動し、`govc object.collect` で読んだ。

- `config.storageDevice.scsiLun` は 2 件（`cdrom` 1、`disk` 1）、`multipathInfo.lun` は 2 件で、パスは各 LUN に 1 本の計 2 本、`pathState` は `active`。
- パスの名前（`vmhba1:C0:T0:L0`）は、`multipathInfo` と `multipathState` のどちらでも同じ形で出る（`multipathState` は null のため、一致の確認は実機で行う）。
- `config.multipathState` は **null** だった。vcsim は、この項目を実装していない。実機で値が取れるかは未確認である。
- `path.adapter`・`LogicalUnit.lun` は、リンクを解決せず、キーの文字列（`key-vim.host.BlockHba-vmhba1` など）で返る。pyVmomi のデシリアライザもリンクを解決しない（`.venv/.../SoapAdapter.py:704` のコメント「The links will not be resolved」）。
- VMFS のボリュームの `extent[].diskName` は `____simulated_volumes_____` で、LUN の名前と一致しない。
- データストアの `LocalDS_0` は種別 `OTHER` で、`info.vmfs` を持たない。`config.fileSystemVolume` の VMFS `datastore1` は、Datastore の一覧に現れない。
- 結論として、**vcsim ではデータストアと LUN の対応を確かめられない**。対応は、実機の値の形を写したフィクスチャによる単体テストと、B の道具で確かめる。

vcsim の JSON での大きさは、`scsiLun` が LUN 1 件あたり約 0.9〜1.1 KB、`multipathInfo` の LUN 1 件（パス 1 本）が約 0.6 KB、パス 1 本が約 0.3 KB だった。ただし、これは JSON の大きさである。SOAP の XML は大きくなる見込みで、esxcli の出力は 1 本あたり約 800 バイトと、`catalog.py:222` の説明にある。見積もりは両方の値の範囲で書く（3 章）。

### 1.3 コードで確かめたこと

- **関係の閉じる処理:** `services/inventory.py:201-221` は、観測に無い開いた関係を、種類を問わずすべて閉じる。`:267-269` は、観測に無い管理対象に `removed_at` を付ける。600 秒の同期とは別のジョブが関係を書くと、同期のたびに閉じられる。
- **構成の保存の削除:** `services/inventory_config.py:192-195` は、観測に無い moid の行を、種類を問わず消す。1 ホストだけの観測でこの関数を流用すると、ほかのホストと VM の行が消える。
- **構成の差分の欄:** 構成の差分は、構成の変更のイベントの定義（`rules/config_changes.py:16` の `CONFIG_CHANGE_DEFINITIONS`）に当たるカードにだけ付く（`services/incident_timeline_view.py` の `_attach_config_diffs`、1300 行付近）。パスの変化のイベントは、この定義に無い。1 枚のカードに付く差分は最大 10 件である（`services/inventory_config_diffs.py:84` の `CARD_DIFF_LIMIT`）。
- **影響範囲の型:** `ImpactRelation` は Literal である（`api/schemas/inventory.py:19`）。画面の zod の列挙（`frontend/src/api/schemas/inventory.ts:23`）と、ラベルの `satisfies`（`frontend/src/panels/timeline/TimelineImpactSection.tsx:9-15`）が、同じ 5 つの値を前提にしている。
- **影響範囲の変化の読み取り:** `services/inventory_impact.py` の `_read_changes`（223 行〜）は、関係の種類で絞らない。上限は 200 件である（`_LIMIT`、32 行）。
- **関係の収集:** `collectors/inventory.py:115-120` は、管理対象への参照（`_wsdlName` と `_moId`）だけを関係にする。`ScsiLun` はデータオブジェクトであり、参照ではない。
- **対象の一意制約:** `db/models.py:149-152` で、`inventory_objects` は `(vcenter_id, moid)` で一意である。
- **警告の数:** `services/inventory.py:271` は、管理対象の数が半分以下に減ると警告を出す。LUN を対象に入れると、この数が大きく変わる。
- **検知のデバイス ID:** `services/event_patterns/detection.py:65` は、本文の表記のまま（大小文字を保ったまま）デバイス ID を入れる。まとめのキーは小文字にする（46 行）。
- **APD の検知:** `services/event_patterns/definitions.py:68-88` の APD のパターンは、`subject` を持たない。デバイスごとにまとめていない。
- **PropertySpec:** `collectors/property_specs.py:19-24` が、`pathSet` を必ず list にする（PR #399 の注意）。

## 2. 設計

### 2.1 保存する場所

| データ | 場所 | 理由 |
|---|---|---|
| データストアと VMFS の LUN の対応（履歴つき） | 独自の表 `inventory_datastore_devices` | 関係の表（`inventory_relations`）と対象の表（`inventory_objects`）は、600 秒の同期に閉じられる（1.3）。LUN を入れると、同期で閉じられ、対象の数の警告も誤って出る（重-2、中-9） |
| LUN とパスの今の値 | Issue #564 の表 `inventory_entity_states`（キー `storage.lun`、要素 = デバイス ID） | Issue #564 の案 B に合わせる。要素の列を Issue #564 の PR B で足すことを求める（7 章） |
| LUN とパスの変化 | Issue #564 の表 `inventory_entity_state_changes` | 同上。変化の行は、変わった項目だけを書く |
| 収集の状態（データストアの対応と、パスの読み取り） | 独自の表 `inventory_storage_sync_states` | `inventory_sync_states` の列を共有すると、600 秒の同期と互いに上書きする（中-5）。ジョブごとに状態を分ける |

LUN を関係の表と対象の表に入れる案は採らない。理由は次のとおりである。

- 関係の閉じる処理は、種類で絞れない（1.3）。LUN の関係だけを守るには、閉じる処理を書き換える必要があり、既存の影響範囲の挙動を変えてしまう。
- 対象の一意キーは `(vcenter_id, moid)` である。ローカルのデバイス（`mpx.*` など）は、どのホストでも同じ名前になりえる（重-3）。対象として一意にすると、ホストをまたいで誤って結ばれる。
- 関係の読み取りの上限（`maxObjects=1000`、`collectors/inventory.py:94`）は件数であり、バイト数ではない。LUN を関係に加えると、1 ページの大きさを制御できない。

### 2.2 デバイスの同一性（要素の決め方）

LUN ごとに、要素（element）を次のように決める。

1. **共有の LUN:** `lunType` が `disk` で、`ScsiDisk.localDisk` が偽、かつ `canonicalName` がある。要素は `canonicalName` の値をそのまま使う。比べるときは小文字にする（検知のまとめと同じ規則）。
2. **ローカルの LUN、または `canonicalName` が無い LUN:** 要素は `{host_moid}/{canonicalName または ScsiLun.key}` とする。ホストの moid で修飾し、ほかのホストと結ばれないようにする。
3. **`cdrom` などの disk 以外:** 対象にしない。
4. **vCenter をまたぐ照合はしない。** 同じ `naa.*` が複数の vCenter に見えても、`vcenter_id` が違えば別の要素である。

要素の長さは、`naa.*` が 128 文字まで（`device_ids.py:5` の `DEVICE_ID_PATTERN`）、ホストの修飾を含めると 256 文字を超えうる。Issue #564 の表の要素の列は 512 文字以上が要る（7 章）。

`localDisk` と `canonicalName` の両方が実機で値を返すかは未確認である。B の道具で、値の分布（共有・ローカル・無し）を数える。

### 2.3 データストアと LUN の対応（PR C）

**読み方:**
- `Datastore` の `info`（オブジェクト全体）を読む。`info.vmfs.extent` のような派生型を経由するパスは、`configurationEx` の経験（`InvalidProperty` で拒まれた）から、拒まれるおそれがあるため避ける。
- 型が `VmfsDatastoreInfo`（`_wsdlName` で判定）のものだけを対象にする。NFS などは対象にしない（Issue #562 のとおり）。
- `vmfs.extent[].diskName` を、2.2 の要素の規則で要素にする。`diskName` と `canonicalName` が同じ形かは未確認である（B の道具で確かめる。違えば、末尾の区画の番号などを除く規則を決める）。
- 読み取りは、Datastore だけの ContainerView で行う。関係の収集とは別の要求にする。

**表 `inventory_datastore_devices`:**
- `id`、`vcenter_id`（FK、`ondelete="CASCADE"`）、`datastore_moid`（256）、`datastore_name`（1024）、`device_element`（512）、`disk_name`（1024。読んだ生の値）、`valid_from`、`valid_to`（NULL 可）、`observed_at`
- 一意: 開いている行（`valid_to IS NULL`）について `(vcenter_id, datastore_moid, device_element)`
- 索引: `(vcenter_id, device_element, valid_from)`（D の照会）、`(observed_at)`（保持期間の削除）
- CHECK: `valid_to IS NULL OR valid_to >= valid_from`

**更新:**
- 観測のたびに、開いている行のうち観測に無いものだけを閉じる。閉じる処理は、この表だけを対象にする（関係の閉じる処理と分ける）。
- 読み取りが失敗したデータストアは、閉じずに持ち越す（関係の持ち越しと同じ考え方）。
- `instance_uuid` が変わったら、この表の行をすべて閉じて、やり直す。

**間隔:** 既定 3600 秒（データストアの割り当ては頻繁に変わらないため）。設定名は `storage_mapping_interval_seconds`（下限 300）とする。

**収集の状態:** `inventory_storage_sync_states` に `mapping_first_success_at`・`mapping_last_started_at`・`mapping_last_success_at`・`mapping_last_failure_at`・`mapping_last_error`・`mapping_object_count` を持つ。`mapping_first_success_at` は、D の照会の「記録を始めた時刻」になる（中-6）。

**スレッド:** このジョブは、関係の同期の枠（`services/inventory.py:54` の `_WORKER_COUNT` と `_reads`）を使わない。ジョブごとに、読み取りの枠（同時に 1 つ）と、ロックを持つ（中-8）。

**保持:** 閉じた行は、`valid_to` が保持期間より前のものを消す。保持期間は、PDL の照会が遡る期間（イベントの既定 7 日）以上にする。既定 30 日を提案する（8 章）。

### 2.4 PDL の照会（PR D）

- API: `GET /api/inventory/storage/devices/{device_element}?vcenter_id=…&at=…&host_moid=…`（viewer 以上）。
  - `device_element`: デバイス ID。照合は小文字で行う（検知の表記は大小文字を保つため、`detection.py:65`）。
  - `at`: 時点。PDL の検知の最初の時刻を渡す。
  - `host_moid`: 任意。検知のホストを渡すと、そのホストの VM に絞る。PDL はホストごとの事象なので、既定は絞る（中-7）。省くと、そのデバイスのデータストアを使うすべての VM を返す。
- 応答:
  - `recorded_status`: `ok`・`not_recorded`（`at` が `mapping_first_success_at` より前）・`unknown_device`（その時点で対応が無い）。
  - `datastores`: `at` の時点で、要素を持つデータストア（`valid_from <= at` かつ `valid_to` が空または `at` より後）。
  - `vms`: その時点で、上のデータストアを使う VM（既存の `vm_datastore` の時点の判定、`services/inventory_impact.py:110-130` の `_surrounding_observations` の考え方）。`host_moid` を渡したときは、同じホストの VM だけ。
  - 応答に、「どのホストがこのデバイスを見ているか」は含めない。それは E の後に分かる（2.5）。
- 対応手順: `services/diagnostics/procedures.py` の PDL の手順に、デバイス ID の指定に続けて、この照会の結果を使う手順を足すのは F の作業とする。

### 2.5 LUN とパスの今の値と変化（PR E）

**読み方（1 つの読み取りの経路）:** `collectors/storage_paths.py`（新規）に、読み取りの関数を 2 つ置く。どちらも `property_spec` で要求を作る。

- **軽い読み取り（light）:** ホストの `config.multipathState` だけを読む。パスの名前と状態の組だけを含む（1.1）。
- **全体の読み取り（full）:** ホスト 1 台の `config.storageDevice.scsiLun`・`config.storageDevice.multipathInfo`・`config.storageDevice.hostBusAdapter` を読む。`plugStoreTopology` と `scsiTopology` は読まない（大きく、この計画では使わない）。

**予定（1 つのジョブ）:**
1. 300 秒ごと（設定 `storage_paths_interval_seconds`、下限 60）に、接続しているすべてのホストに light を読む。
2. 次のどれかに当たるホストだけ、full を 1 台ずつ読む。
   - 軽い読み取りに、保存済みのパスの名前と違う名前が出た（パスの追加や削除）。
   - 最後の full が 3600 秒より前（LUN と対応の付け直し）。
   - 初めてのホスト。
3. full は 1 台ずつ、間隔を空けて読む。1 回の応答の大きさが、そのホストの分だけになるように、同時には 1 台だけ読む。

**値（要素ごと、ホストごと）:** キー `storage.lun`、要素は 2.2 の要素。値（JSON）は次の形にする。

```
{"lun_type": "disk", "operational": ["ok"], "policy": "VMW_PSP_FIXED",
 "paths": {"vmhba1:C0:T0:L0": {"state": "active", "adapter": "vmhba1"}},
 "counts": {"active": 1, "standby": 0, "dead": 0, "disabled": 0, "unknown": 0}}
```

- `adapter` は、パスの名前の先頭（`vmhba1`）から取る。リンクを解決しない（1.2）。`hostBusAdapter` は、アダプタの一覧の確認に使うだけにする。
- `state` は `pathState` を使う。`MultipathInfo.Path.state` と `isWorkingPath` は記録しない（B の道具で値が違わなければ、後で決める）。
- `counts` は、5 つの列挙の値（1.1）ごとに数える。列挙にない値は `other` に数える。
- `operational` は `operationalState` をそのまま入れる。
- `transport`（WWN・IQN などの接続先の識別子）は保存しない。調査に必要な分は、デバイス ID と、パスの名前で足りる。これらを LLM や調査資料に渡す場合の扱いは、Issue #555・Issue #557 の計画で決める（8 章の 15 と 9 章）。

**パスの名前から要素への対応:** full の読み取りで、`multipathInfo.lun[]` の `path[].name` と、`lun`（`ScsiLun` のキー）から `scsiLun` の項目を引き、要素を決める。この対応を、次の light の読み取りで使う。light のパスの名前が対応に無ければ、full の読み取りを要求する（2.5 の 2）。

**変化の記録:**
- 要素の `paths` の状態が変わったら、変化の行を 1 件書く。
- 変化の行は、変わったパスだけを持つ: `changes: [{"path": "vmhba1:C0:T0:L0", "from": "active", "to": "dead"}]`。`counts` の前後の値も入れる。全体の値は入れない（中-5 の指摘）。
- `changed_after` は前の値の `verified_at`、`observed_at` は今回の観測の時刻（構成の記録と同じ意味）。

**ばたつきの扱い（重-6）:**
- 変化の行は、1 回の観測で 1 ホストあたり最大 50 件とする。超えた分は、1 件の要約の行にする（要素は `{host_moid}/*`、`changes` に `{"omitted": n}`）。
- 1 つのパスが 1 時間に 3 回以上変わったら、変化の行に `flapping: true` を付ける。行の数は増やさない。
- 2 回の観測で同じ状態が続いたときだけ確定する方法は、確定までの遅れ（最長で 300 秒）と引き換えになる。採るかは利用者が決める（8 章）。
- 300 秒より短いばたつきは、観測では見えない。イベントに任せる。

**持ち越し:** 接続していないホストは、今の値と `verified_at` を変えない（構成の記録と同じ規則）。

**収集の状態:** `inventory_storage_sync_states` の `paths_first_success_at`・`paths_last_started_at`・`paths_last_success_at`・`paths_last_failure_at`・`paths_last_error`・`paths_last_warning`・`paths_full_read_at`（ホストごと、JSON）を持つ。

**保持:** 変化の行の保持期間は 30 日（設定 `storage_paths_retention_days`、既定 30）。今の値は時刻では消さず、対象が見えなくなったときと CASCADE で消す。

### 2.6 変化の見せ方（PR F）

- 構成の差分の欄とカードには出さない。構成の変更のイベントのカードは、パスの変化を扱えないため（1.3）。
- 新しい API: `GET /api/inventory/storage/path-changes?vcenter_id=…&host_moid=…&from=…&to=…`（viewer 以上）。変化の行を新しい順に最大 200 件と総数で返す。`paths_first_success_at` より前の期間は、「記録を始めていない」と返す。
- タイムライン: `TimelineImpactSection` の中に、ホストで絞ったときだけ「ストレージのパスの変化」の区画を足す。最大 50 件とし、総数を出す。構成の差分の欄とは別の区画にする（重-4）。
- 調査資料の出力には、F の後の別の作業として扱う。本書では含めない。

### 2.7 影響範囲マップへの LUN の関係（PR G、任意）

- `ImpactRelation` に `luns` を足すには、バックエンドの Literal（`api/schemas/inventory.py:19`）、画面の zod（`frontend/src/api/schemas/inventory.ts:23`）、ラベル（`TimelineImpactSection.tsx:9-15`）、変化の一覧（`_read_changes`）を、同じ PR で直す必要がある（重-5）。
- 既存の影響範囲は、LUN の関係を使わなくても、D の照会で「デバイスからデータストアと VM まで」をたどれる。したがって G は必須ではない。TSF-13（Issue #573）が LUN を共通の対象として使うときに、G を検討する。
- G を採るなら、`_read_changes` に種類の絞り込みを足し、上限 200 件を超えた分の扱いを決める。

### 2.8 プラグイン API

- 本書では、プラグイン API（`packages/plugin-api`）を変えない。`PLUGIN_API_VERSION = 1` のままである（`packages/plugin-api/src/vcenter_event_assistant_plugin_api/__init__.py:31`）。
- 理由は Issue #564 の計画の 2.2 と同じである。`DataKind` は `event`・`metric`・`log` だけで、状態の種類を外部のプラグインに出す口はない（`__init__.py:32`）。状態を外部に出す必要が出たら、別の計画で扱う。

## 3. 読み取りの量と間隔

### 3.1 見積もり（未測定）

LUN の数を L、ホストの数を H、LUN ごとのパスの数を P とする。値の範囲は、JSON の大きさ（1.2）と、esxcli の 1 本 800 バイト（`catalog.py:222`）から取った。

| 読み取り | 1 ホストの応答 | H = 100、L = 1,000、P = 4 のとき |
|---|---|---|
| light（`multipathState`） | パス 1 本あたり数十バイト（XML で約 80 バイトと仮定） | 1 ホスト約 0.3 MB、全体で 1 周（300 秒）約 30 MB |
| full（`scsiLun`・`multipathInfo`・`hostBusAdapter`） | L × 約 1.6 KB ＋ L × P × 0.3〜0.8 KB | 1 ホスト約 3〜5 MB（XML はこれより大きい）。全ホストを毎周読むと約 300〜500 MB |

- full を全ホストに毎周読む案は採らない。2.5 のとおり、full は 3600 秒ごとに 1 台ずつ読む（100 台なら、約 36 秒ごとに 1 台）。
- light が常に使えるなら、全体の量は 1 周 30 MB 程度に収まる見込みである。ただし、`multipathState` が実機で値を返すかが前提になる（8 章の 1）。
- 応答は 1 台ずつ処理し、ピークの記憶量は 1 台分の応答に抑える。

### 3.2 読み取りの代替

`WaitForUpdatesEx`（変化したプロパティだけを受け取る方式）は、量を大きく減らせる可能性がある。しかし、本書では採らない。実機で、変化の通知が LUN のパスの状態に対して出るかを確かめていないためである。B の道具に確かめる項目として含め、採るかは B の結果を見て決める（8 章の 3）。

### 3.3 保存の量

- 今の値: 要素（LUN）ごとに 1 行。L = 1,000、H = 100 なら、最大 10 万行（LUN が全ホストで共有されていれば、要素は vCenter あたり約 1,000 個で、行はホストごとに 1 行）。
- 1 行の値は、パス数に比例する。P = 4 なら約 0.5 KB と見積もる。
- 変化の行は、変わった LUN の数に比例する。上限（ホストごと 50 件）で抑える。

## 4. 確かめ方と道具（PR B）

### 4.1 道具

`scripts/probe_storage_paths.py` を足す。既存の `scripts/probe_inventory_config.py` と同じ形にする。登録済みの vCenter の名前を引数に取り、本体の DB から接続情報を読み、読み取りだけを行う。DB にも vCenter にも書き込まない。利用者が実行し、出力を貼る。Claude は実機に接続しない。vCenter Lookup Bridge は使わない（`no-vlb-dependency` の方針）。

道具の出力には、デバイス ID（`naa.*`）、ホストの名前、moid、スナップショットの名前は出さない。出すのは、件数、値の種類（列挙の値）、接頭辞（`naa.` など）、大きさ、時間、例外の型だけにする。`--show-ids` を付けたときだけ、デバイス ID を出す（利用者が必要と判断したときに限る）。

### 4.2 確かめる項目

1. **受け付け:** `config.multipathState`・`config.storageDevice.scsiLun`・`config.storageDevice.multipathInfo`・`config.storageDevice.hostBusAdapter`・Datastore の `info` が、`InvalidProperty` で拒まれないか。拒まれたときの例外の型。
2. **欠けた値:** パスごとに、`propSet` にあった件数、`missingSet` に入った件数、どちらにも無かった件数。空の配列で返るか、`propSet` から消えるか。
3. **値の種類:** `pathState` の実際の値（1.1 の列挙と比べ、列挙に無い値があるか）。`operationalState` の値。`lunType` の値。
4. **共有とローカル:** `localDisk` の真偽の件数、`canonicalName` の有無と接頭辞の件数。
5. **対応:** `info.vmfs.extent[].diskName` が、同じホストの `canonicalName` と一致する件数。一致しない場合は、形の違い（区画の番号の有無など）の件数。
6. **light と full の一致:** `multipathState` のパスの名前の集合が、`multipathInfo` のパスの名前の集合と一致するか。
7. **大きさと時間:** 各読み取りの応答を JSON にした長さ（SOAP の大きさとは違う。SOAP の大きさは、通信の計測で別に測る）と、時間。ホストごとに 5 回読んで、中央値を取る。
8. **変化の確かめ:** 300 秒の間隔を空けて 2 回読み、パスの状態が変わった件数（ばたつきの見込みを得るため）。
9. **データストアの読み取り:** `info` を読んだ Datastore の件数、VMFS と NFS などの内訳。

### 4.3 結果で決める分岐

| 確かめた結果 | 決めること |
|---|---|
| `multipathState` が値を返す | light を 300 秒の読み取りに使う（2.5） |
| `multipathState` が null か、拒まれる | full を全ホストに 300 秒ごとに読む案に切り替えるか、full を 3600 秒ごとにして、パスの状態を別の手段（`WaitForUpdatesEx` など）で得るか（8 章の 2） |
| `diskName` が `canonicalName` と一致する | 2.3 の対応を、そのまま使う |
| `diskName` が一致しない | 形の違いの規則を決める（例: 末尾の区画の番号を除く）。規則は C の PR で単体テストにする |
| `pathState` に列挙に無い値がある | 値の列挙を広げる。未知の値は `other` に数える |
| `localDisk` が返らない | ローカルの判定を `canonicalName` の接頭辞（`mpx.`・`t10.` など）で代用するか決める |
| `info` が拒まれる | Datastore の種類（`summary.type`）を読んで、VMFS の対象を絞る 2 段の読み取りにする |

## 5. PR の分け方と順序

| PR | 内容 | 目安の行数 | 依存 |
|---|---|---|---|
| A | 本書 | 本書だけ | なし |
| B | 実機の確認の道具（4 章）と、道具の出力の単体テスト | 300〜400 | A |
| C | データストアと LUN の対応（2.3）: 読み取り、表、収集の状態、保持、テスト、マイグレーション | 500〜600 | B の結果（`diskName` と要素の規則）。Issue #564 の決定は不要 |
| D | PDL の照会の API（2.4）、テスト、利用者ガイドの一文 | 350〜450 | C |
| E | 軽い読み取りと全体の読み取り（2.5）、変化の記録、ばたつきの扱い、テスト。Issue #564 の表を使う | 550〜600 | B の結果、Issue #564 の PR B（要素の列、一意キー、消す処理の範囲） |
| F | 変化の一覧の API（2.6）、タイムラインの区画、画面、利用者ガイド、画面写真 | 450〜550 | E |
| G | 影響範囲マップへの LUN の関係（2.7、任意） | 400〜500 | C、利用者の決定（8 章の 6） |

- B を最初にするのは、実機の値の形で C 以降の規則が変わるためである（レビューの指摘に従い、道具を先の PR に分けた）。
- C は、Issue #564 の決定を待たずに進められる。D は C の後にすぐ進められるので、PDL の受け入れ条件（デバイスからデータストアと VM まで）を、E より先に満たせる。
- E は、Issue #564 の PR B が入ってから始める。

### 各 PR のテスト

- **B:** 道具の出力に、デバイス ID・名前・moid が含まれないこと。出力の件数と分布を、フィクスチャで確かめる。`serialize_retrieve_call`（`tests/collectors/conftest.py:45`）で、道具の要求が直列化できることを確かめる（PR #399 の注意）。
- **C:**
  - `diskName` の規則（一致、区画の番号の付いた形、空）。
  - 要素の決め方（共有、ローカル、`canonicalName` の無い LUN、`cdrom` の除外）。
  - 開いた行と閉じた行（観測に無いものだけ閉じる。関係の表には書かない）。
  - 読み取りの失敗（持ち越し。閉じない）。
  - `instance_uuid` が変わったら、やり直す。
  - 要求の直列化、`pathSet` が list であること。
  - vcsim では、データストアの対応は、読み取りが通ることだけを確かめる（対応は確かめられない、1.2）。
  - PostgreSQL の名前には `postgres` を入れる（`.github/workflows/ci.yml` の `-k postgres` の規則）。
- **D:** 時点の判定（`at` の前後、`valid_to` の境界）、`not_recorded`・`unknown_device` の応答、`host_moid` による VM の絞り込み、デバイス ID の大文字と小文字の違い、権限（`tests/test_route_policy.py` の書き方）。
- **E:**
  - light と full の対応（名前から要素を引く。未知の名前で full を要求する）。
  - 変化の行（変わったパスだけを持つ、`changed_after` と `observed_at` の関係）。
  - ばたつきの上限（1 回の観測で 50 件を超えると要約の行になる）と `flapping` の付与。
  - 接続していないホストの持ち越し。
  - 要素の長さ（512 文字）。
  - 時刻の意味（構成の記録と同じ）。
  - 収集の失敗の型を足す場合は、`tests/test_collection_error_records.py` と、画面の `frontend/src/utils/collectionErrorMessage.ts` の文言を同じ PR で直す。
- **F:** API の応答（新しい順、上限と総数）、`paths_first_success_at` より前の期間の扱い、タイムラインの区画が構成の差分の欄と混ざらないこと、画面の確かめ（`docs/development/frontend.md`）。

## 6. 負荷の測り方

- 道具（B）で、ホストごとに light と full の時間と大きさを測る。
- 本番の light と full は、1 周の時間を記録する（`paths_last_success_at` の差）。1 周が、取得の間隔（既定 300 秒）の半分を超えたら、間隔を延ばすか、full の頻度を下げる。
- メモリは、full の 1 台分の応答が、ホストの数に関係なく一定に収まることを、テストで確かめる（同時に読むのは 1 台だけ）。
- 大きな環境（LUN 1,000 以上）の測定は、検証環境が無いため、実機の 1 台の値からの外挿とする。外挿の結果は、見積もりとして明記する（8 章の 9）。

## 7. Issue #564 の計画に求めること

本書の PR E が使う表について、Issue #564 の計画（`docs/plans/2026-12-08-entity-state.md` の 4 章）に、次を求める。Issue #564 の計画は今改訂中であるため、この節は、その改訂に入れてもらう要望として書く。

1. **要素の列:** `inventory_entity_states` と `inventory_entity_state_changes` に、`element`（512 文字以上）を足す。一意キーは `(vcenter_id, moid, key, element)` にする。ホストの moid を含む要素（2.2 の 2）が入るためである。
2. **キーごとの規則:** キーの種類（例: `storage.lun`）ごとに、変化の行を残すか、比べ方（値のハッシュか、要素の中の項目か）、持ち越しの規則を決める。
3. **要素の消え方:** 要素が見えなくなったときの規則を、キーの種類ごとに決める。LUN が消えたときは、今の値の行を消す。変化の行は保持期間に任せる。
4. **消す処理の範囲:** 今の値と変化の行を消す処理と、観測の閉じる処理は、そのキーの種類を書くジョブだけが対象にする。関係の閉じる処理（`services/inventory.py:201-221` の形）と同じ範囲にしない。
5. **大きさの上限:** 1 つの要素の値は 16 KB を上限にし、超えたら要約の行にする。ホスト単位で 1 キーの値を置く形は採らない。
6. **変化の行の形:** 変化の行は、要素ごとに変わった項目だけを `old` と `new` に書けるようにする（全体の値を書かない）。
7. **ばたつきの上限:** 1 回の観測で、ホストごとに書く変化の行の数の上限（既定 50）と、超えた分の要約の行を持てるようにする。要約の行の要素は、`{host_moid}/*` の形を許す。
8. **収集の状態:** `inventory_sync_states` の `state_*` の列は、VM とホストのジョブが使う。ストレージのジョブは、本書の `inventory_storage_sync_states` を使う。Issue #564 は、ジョブごとに状態の表を分けるか、この分け方を認めるかを決める。
9. **警告の判定:** 大量の変化の警告は、要素の数で判定する（LUN を 1 つの要素として数える）。ホストごとの行の数で判定すると、ストレージの障害のたびに警告が出る。
10. **保持期間:** 変化の行の保持期間は、キーの種類ごとに設定できるようにする（既定 30 日）。

## 8. 利用者に決めてもらうこと

| 論点 | 選択肢 | 推す案 |
|---|---|---|
| 1. パスの状態の読み取り | `multipathState`（light）を 300 秒ごとに読む ／ full を全ホストに読む | `multipathState` が実機で値を返すときは light。返らないときの扱いは B の結果で決める |
| 2. `multipathState` が返らない場合 | full を 300 秒ごとに全ホストに読む ／ full を 3600 秒ごとに読み、パスの変化は `WaitForUpdatesEx` で受ける | B の結果を見て決める。量が多いなら後者 |
| 3. パスの変化の通知 | ポーリングだけ ／ `WaitForUpdatesEx` を使う | ポーリング。`WaitForUpdatesEx` は B で確かめてから |
| 4. ばたつきの確定 | 変化を即時に記録する ／ 2 回の観測で同じ状態が続いたときだけ確定する | 即時に記録し、1 ホスト 50 件の上限と `flapping` の印で抑える（確定の遅れを避けるため） |
| 5. ローカルのデバイス（`mpx.*`・`t10.*`・`localDisk`）と `cdrom` | ホストの修飾つきで記録する ／ 記録しない | ホストの修飾つきで記録する（障害調査でローカルの VMFS も見たい場合がある）。`cdrom` は記録しない |
| 6. LUN を影響範囲マップの関係に入れるか（PR G） | 入れる（画面・API・変化の一覧の変更を伴う） ／ 入れない（D の照会だけ） | 入れない。TSF-13 が必要としたときに G を検討する |
| 7. PDL の照会の画面 | 照会 API だけ ／ タイムラインの PDL のカードから開く | API だけを先に作る（PR D）。画面は F で扱う |
| 8. APD に対象を付けるか | APD のパターンに `subject="device"` を付ける ／ 付けない（APD のデバイスは、パスの変化の一覧から探す） | 付けない。APD の本文にデバイス ID が入るかは未確認（11 章）。TSF-13 と合わせて決める |
| 9. 大きな環境の受け入れ条件（「LUN 1,000 超」） | 検証環境を用意する ／ 実機 1 台の値からの外挿で受け入れとする | 外挿で受け入れとし、外挿の前提を計画書に書く |
| 10. 保存先（Issue #564） | 案 B（新しい表 2 つ、要素の列を足す） ／ 案 A（構成の記録の表に種類を足す） | 案 B。案 A は、構成の差分の欄への混入（1.3）と、警告の誤判定のため採らない |
| 11. 変化の行とデータストアの対応の保持期間 | 30 日 ／ 別の値 | 30 日（PDL の照会は、イベントの既定 7 日より長く遡れるようにする） |
| 12. 対象のデータストア | VMFS だけ ／ NFS などを含む | VMFS だけ（Issue #562 のとおり） |
| 13. 道具の実行 | 利用者が実行し、出力を貼る ／ 別の方法 | 利用者が実行する。Claude は実機に接続しない（構成の記録の計画書と同じ方針） |
| 14. 状態の有効フラグ | 状態専用のフラグ（`storage_paths_enabled`）を持つ ／ 構成の読み取りのフラグに従う | 状態専用のフラグを持つ（構成を止めても、パスの監視は続けられるように） |
| 15. 道具の出力のデバイス ID | 出さない ／ `--show-ids` で出せる | 既定で出さず、`--show-ids` を付けたときだけ出す |

## 9. 範囲外（後続）

- アラートの条件（「パスが切れたら通知」）と通知先。Issue #576（TSF-16）の範囲である。本書の PR には含めない。
- 対象の詳細画面での LUN の表示。Issue #553 の範囲である。
- NFS・vVol・vSAN のデータストアの対応。Issue #562 のとおり対象外である。vSAN の障害は TSF-08 で扱う。
- マルチパスのポリシーを変えたときの、構成の差分の扱い。構成の記録の計画書の 8 章で範囲外にした。本書は、ポリシーを LUN の項目として記録するだけである。
- NVMe の名前空間（`nvmeTopology`）と、PSA のプラグイン（`plugStoreTopology`）。対象外である。
- プラグイン API への公開（2.8）。
- LLM への受け渡しと匿名化。`services/llm/llm_anonymization.py` の `_MOID_PATTERN`（40〜43 行）は `naa.*` に当たらない。今は、影響範囲も構成の差分も LLM に渡していないため（`services/chat`・`services/llm`・`services/digest` に参照がない）、すぐには問題にならない。Issue #555 と Issue #557 で渡すときに、デバイス ID・WWN・IQN・表示名の扱いを決める。
- 調査資料の出力への変化の追加（F の後の別の作業）。
- 「LUN の関係で、TSF-13 のまとめる処理をする」こと。TSF-13（Issue #573）は、本書の C と D の成果（デバイス ID の対応と時点の照会）を使う。

## 10. リスク

- **`multipathState` が実機で使えない:** full の読み取りの頻度が上がり、量が増える（3.1）。8 章の 2 で決める。
- **`diskName` と `canonicalName` の形が違う:** データストアと LUN の対応が取れない。B の結果で規則を決める（4.3）。
- **パスの名前の変化:** 再スキャンで、パスの名前が変わりえる。名前から要素を引けないときは full を読む（2.5）。
- **ばたつき:** 1 つのポートが不安定なとき、変化の行が増える。上限と `flapping` で抑える（2.5）。確定の遅れを避けるため、即時記録とした。
- **共有の LUN の複数の見え方:** 同じ LUN が複数のホストから見えるため、障害が 1 件でも、要素ごとに複数の変化が出る。影響範囲を数えるときは、要素で数える（TSF-13 で扱う）。
- **PDL の照会の時点:** 検知の時刻（イベントの vCenter の時計）と、観測の時刻（アプリの時計）がずれる。照会は、検知の時刻を基準にし、ずれの幅は説明に書く。
- **Issue #564 の計画の変更:** 要素の列などの決定が遅れると、E が始められない。C と D は、Issue #564 の決定を待たずに進められる。
- **権限による欠損:** 権限で値が読めないと、`propSet` に無いか、`missingSet` に入る。持ち越しにより、古い値が残る。
- **vcsim と実機の違い:** vcsim は、`multipathState` を返さず、VMFS の対応も再現しない（1.2）。

## 11. 確かめていないこと

- 実機で、`multipathState` が値を返すか。返る場合に、パスの名前が `multipathInfo` と一致するか。
- 実機で、6 つの読み取りが拒まれないか（`InvalidProperty` の有無を含む）。
- 実機の `pathState` の実際の値と、障害時の値（`dead` などがどの場面で出るか）。
- 実機の `operationalState` と `lunType` の実際の値。
- 実機の `localDisk` と `canonicalName` の有無。
- 実機の `vmfs.extent[].diskName` が、`canonicalName` と同じ形か。
- 実機の応答の大きさ（SOAP）と時間。
- 実機で、項目が 0 件のときに `propSet` から消えるか、空の配列で返るか。
- 実機で、`WaitForUpdatesEx` でパスの状態の変化が通知されるか。
- APD のイベントの本文に、デバイス ID が入るか（テストのフィクスチャに、APD の本文の例がない）。
- パスの冗長性が落ちたときのイベントの種別名（`esx.problem.storage.redundancy.lost` などが候補だが、リポジトリに定義がなく、確かめていない）。
- 大きな環境（LUN 1,000 以上）の負荷。
- 提案レポートの判定（「できる」「一部」「できない」）の根拠は、本書の作成では確かめ直していない。
