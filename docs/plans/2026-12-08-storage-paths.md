# ストレージのパスと LUN の状態を取得する

最終更新: 2026-12-08（初版。実機の確認はまだしていません）

障害調査の機能追加の提案（[report.md](../reports/troubleshooting-features/report.md)、以下「レポート」）の TSF-02 にあたります。Issue #562 の計画書です。ESXi ホストのストレージのパス（経路）と LUN（論理ユニット）の状態を定期的に読み、パスが切れて冗長性が下がった状態と、APD・PDL のときに影響を受けるデータストアと VM を、今の仕組みでたどれるようにします。

本書では、vCenter の管理対象を一意に指す ID（`vm-42` のような値）を **moid** と呼びます。ストレージデバイスの ID（`naa.` などで始まる値）を **デバイス ID** と呼び、ESXi の正規の名前（canonical name、`naa.*`）をこれに使います。コードの場所は、バックエンドを `src/vcenter_event_assistant/` から、テストを `tests/` から書きます。行番号は、本書を書いた時点の origin/main（ac3aac3c）のものです。

確かめ方は 3 段階です。

1. **pyVmomi の型の定義**（`.venv` の `pyVmomi/_typeinfo_vim.py`）で、項目の名前と型を確かめた。この章の型は、ここから写したものです。
2. **vcsim**（`/usr/local/bin/vcsim`、サーバーの表示は「VMware vCenter Server 6.5.0 build-5973321 (govmomi simulator)」）で、値が返るかを `govc object.collect` で確かめた。結果は 1 章に書きました。
3. **実機**は、まだ確かめていません。実機で値が取れるか、値の一覧（パスの状態の文字列など）、件数の大きさは、2 章の確かめ方で確かめるまで分かりません。

## 進捗

| PR | 内容 | 状態 |
|---|---|---|
| A | 本書 | このブランチ（`t-m0riyama/plan-tsf-02-storage-paths`）で作成 |
| B | 読み取りと正規化（純関数）、テスト、実機の確認の道具 | 未着手 |
| C | 保存（#564 の決定に従う）、定期の取得、変更の記録、モック | 未着手 |
| D | LUN の関係（データストアと LUN の対応）、影響範囲マップへの接続 | 未着手 |
| E | API（ホストごとの一覧、LUN の詳細、変更の履歴） | 未着手 |
| F | タイムラインの欄、利用者ガイド、画面の最小限の表示 | 未着手 |

各 PR は単独でマージでき、テストが通る状態にします。Issue #564 で保存先を決めるまで、PR C 以降は始めません。

## Context

現在、ストレージのパスの状態は集めていません。

- パスが切れて冗長性が下がっても、vCenter のイベントが出れば記録されます。ただし、どの LUN で、いまパスがいくつ残っているかは、イベントからは分かりません。
- SSH 診断の `esxi.paths`（`esxcli storage core path list`）で手動で確かめられますが（`services/diagnostics/catalog.py:220-225`）、定期的には取っていません。
- PDL の障害パターンは、イベントの本文からデバイス ID を取り出します（`device_ids.py`）。しかし、影響範囲がたどる関係は、VM・ホスト・クラスタ・データストア・ネットワークの間だけで（`services/inventory_impact.py:46-67`、`api/schemas/inventory.py:19`）、デバイス ID とデータストアの対応を持ちません。そのため、PDL を検知しても、どのデータストアと VM が影響を受けるかは自動では出ません。

決めたこと（レポートと Issue #562 から）:
- 提案は 2 つです。ホストの LUN とパスの状態を定期的に保存すること（提案 1）と、データストアを構成するデバイスの対応を保存し、影響範囲の関係に加えること（提案 2）。
- 対応を取れるのは VMFS のデータストアだけです。NFS、vVol、vSAN のデータストアは対象にしません（Issue #562）。
- 規模は大です。見込まれる改善は大です（レポート 1 章）。

本書で新しく決めることは、次の 3 つです。
- 取得の間隔と、イベントを受けたときに読み直す方法
- デバイス ID を、既存の関係の仕組みにどう載せるか
- パスの状態の変化を、タイムラインとアラートのどちらに出すか

## 1. 前提（調べて分かったこと）

### 1.1 読む vSphere のプロパティ（pyVmomi の型の定義）

ホストの `config.storageDevice`（型 `vim.host.StorageDeviceInfo`、`_typeinfo_vim.py` の 2139 行）には、次の項目があります。

| 項目 | 型 | 内容 |
|---|---|---|
| `hostBusAdapter` | `vim.host.HostBusAdapter[]` | HBA（ストレージアダプタ）。`device`（`vmhba1` など）、`model`、`driver`、`status` |
| `scsiLun` | `vim.host.ScsiLun[]` | LUN の一覧。`key`、`uuid`、`canonicalName`（`naa.*` など）、`displayName`、`lunType`（`disk`・`cdrom` など）、`operationalState`（文字列の配列）、`descriptor`、`capabilities` など |
| `scsiTopology` | `vim.host.ScsiTopology` | HBA・ターゲット・LUN の対応（`adapter[].target[].lun[]`）。`scsiLun` を指す |
| `multipathInfo` | `vim.host.MultipathInfo` | マルチパスの情報。`lun[]` が LUN ごとの `key`・`id`・`lun`（`scsiLun` の key を指す）・`path[]`・`policy`・`storageArrayTypePolicy` |
| `plugStoreTopology` | `vim.host.PlugStoreTopology` | PSA のトポロジ。`adapter[]`・`path[]`・`target[]`・`device[]`・`plugin[]` |

`multipathInfo` の内訳（`_typeinfo_vim.py` の 1943〜1950 行）は、次のとおりです。

- `vim.host.MultipathInfo.LogicalUnit`: `key`（string）、`id`（string）、`lun`（`vim.host.ScsiLun` へのリンク）、`path`（`vim.host.MultipathInfo.Path[]`）、`policy`（`vim.host.MultipathInfo.LogicalUnitPolicy`）、`storageArrayTypePolicy`（任意）
- `vim.host.MultipathInfo.Path`: `key`、`name`（`vmhba1:C0:T0:L0` の形）、`pathState`（string、必須）、`state`（string、任意）、`isWorkingPath`（boolean、任意）、`adapter`（HBA へのリンク）、`lun`（`LogicalUnit` へのリンク）、`transport`（任意）
- `vim.host.MultipathInfo.LogicalUnitPolicy`: `policy`（string。`VMW_PSP_FIXED` など）。`FixedLogicalUnitPolicy` はこれを継承し `prefer` を持つ

`pathState` と `state` の値の一覧は、本書では確かめていません（pyVmomi の型は string としか定めていません）。値の集合は、2 章の実機の確認で取ります。

データストアと LUN の対応には、次の項目を使います。

| 項目 | 型 | 内容 |
|---|---|---|
| `config.fileSystemVolume.mountInfo[]`（ホスト） | `vim.host.FileSystemMountInfo[]`（`mountInfo`・`volume`・`vStorageSupport` を持つ。`volume` の宣言型は `vim.host.FileSystemVolume`） | マウントされたボリュームの一覧。VMFS の値は派生型の `vim.host.VmfsVolume` で返り、`uuid`、`extent[]`（`vim.host.ScsiDisk.Partition`、`diskName` と `partition`）を持つ。vcsim でも、VMFS の `volume` に `extent` が返ることを確かめた |
| `info`（Datastore） | `vim.Datastore.Info` の派生の `vim.host.VmfsDatastoreInfo` | VMFS のデータストアでは `vmfs`（`vim.host.VmfsVolume`、任意）を持つ。`url` は `/vmfs/volumes/<uuid>` |

`vim.host.ScsiDisk.Partition` は `diskName`（string）と `partition`（int）を持ちます。`diskName` が LUN のデバイス ID を指すことを、本書では確かめていません（vcsim は `____simulated_volumes_____` を返しました。1.2 を参照）。

### 1.2 vcsim で確かめたこと（2026-12-08、govc で読んだ結果）

vcsim（`HostSystem:host-21`、ホスト `DC0_H0`）で、次を確かめました。

- `config.storageDevice` は値を返しました。HBA が 3、`scsiLun` が 2（`cdrom` 1 と `disk` 1）、`multipathInfo.lun` が 2 で、パスは各 LUN に 1 本の計 2 本、すべて `pathState` が `active` でした。
- `plugStoreTopology` は値を返しました（`adapter` 3・`path` 2・`target` 2・`device` 2・`plugin` 1）。
- `config.fileSystemVolume.mountInfo` には、VMFS の `datastore1` が 1 つあり、`extent` は `[{"diskName": "____simulated_volumes_____", "partition": 8}]` でした。LUN の名前と一致しません。
- 一方、Datastore の一覧にある `LocalDS_0` は `summary.type` が `OTHER` で、`info.vmfs` を持ちません。`datastore1` は Datastore の一覧に出てきません。つまり、vcsim では、ホストのボリュームと Datastore のオブジェクトが一致しません。
- 結論として、**vcsim では、データストアと LUN の対応は確かめられません**。対応のテストは、実機の形を写したフィクスチャ（`naa.*` を持つ `diskName`）による単体テストと、2 章の実機の確認で行います。

サイズ（JSON で測った目安。SOAP の XML は、これより大きくなると見込みます）:

| 項目 | vcsim での大きさ |
|---|---|
| `config.storageDevice` 全体 | 10,843 バイト（LUN 2、HBA 3） |
| `scsiLun` の 1 件 | 924 バイト（`cdrom`）・1,124 バイト（`disk`） |
| `multipathInfo.lun` の 1 件（パス 1 本） | 約 580 バイト |
| `plugStoreTopology` の `device` の 1 件 | 約 200 バイト、`path` の 1 件 約 280 バイト |
| `config.fileSystemVolume` 全体 | 2,873 バイト |

### 1.3 今の仕組み（コードで確かめたこと）

- **関係の収集:** `collectors/inventory.py` の `read_inventory`（63 行）が、`_PROPERTIES`（27〜46 行）の種別ごとの項目を、ContainerView と `RetrievePropertiesEx` で読みます。`maxObjects=1000` で、`token` が尽きるまで続けます（96〜123 行）。
- **同期の流れ:** `services/inventory.py` の `sync_inventory`（429 行）が、`_sync_enabled_vcenters`（440 行）で有効な vCenter を順に処理します。読み取りは専用のスレッドで `read_vcenter_inventory`（115 行）が行い、`persist_inventory`（152 行）が 1 つのトランザクションで保存します。タイムアウトは `_read_with_timeout`（330 行）で管理します。
- **構成の読み取り:** `collectors/inventory_config.py` の `read_inventory_config`（314 行）が、2 段で読みます（段 1 は全件の概要、段 2 は変わったものだけ）。構成の記録の計画書（`docs/plans/2026-11-26-config-snapshots.md`）の 3 章が、今の値・差分・持ち越し・読み残しの扱いを決めています。
- **間隔の既定:** `settings.py:57` で `inventory_sync_interval_seconds` は 600（下限 60）、`settings.py:58` で `inventory_sync_timeout_seconds` は 300、`settings.py:74-75` で構成の記録は既定で有効、保持は 30 日です。スケジューラは `jobs/scheduler.py:421-427` で `sync_inventory` を登録しています。
- **関係の表:** `db/models.py` の `InventoryObject`（147 行）は moid ごとに種別と名前を持ち、`InventoryRelation`（166 行）は `kind`・`parent_moid`・`child_moid`・`valid_from`・`valid_to` を持ちます。関係の種別（`kind`）は自由な文字列で、`host_datastore` や `vm_datastore` などが使われています（`collectors/inventory.py:17-23`）。
- **影響範囲:** `services/inventory_impact.py` の `_GROUP_PATHS`（46〜67 行）が、種別ごとに、たどる関係の並びを決めています。`Datastore` は `_DATASTORE_GROUPS`（38〜41 行）で、ホストと VM に向かいます。
- **デバイス ID:** `device_ids.py` の `extract_storage_device_id` が、PDL の定型文（6 行の `_PDL_MESSAGE`）と、本文の中の `naa.`・`eui.`・`mpx.`・`t10.` の表記（7〜9 行）からデバイス ID を取り出します。`services/event_patterns/detection.py:45-47` がこれを使い、`(vcenter_id, entity_moid, 0, デバイス ID の小文字)` でまとめます。
- **診断コマンドの引数:** `services/diagnostics/catalog.py:17` の `"device": DEVICE_ID_PATTERN` が、`esxi.device` の引数を同じ規則で制限しています。`esxi.paths`（220〜225 行）と `esxi.device`（227〜233 行）と `esxi.adapters`（236〜239 行）が、SSH で同じ情報を手動で読みます。
- **PropertySpec:** `collectors/property_specs.py:19-24` の `property_spec` が、`pathSet` を必ず list にします（PR #399 の注意）。
- **直列化のテスト:** `tests/collectors/conftest.py:45` の `serialize_retrieve_call` が、要求の全体を `SoapAdapter.Serialize` で直列化します。

## 2. 確かめ方と、実機で決めること

### 2.1 実機で確かめること（読み取り専用の道具、PR B）

登録済みの vCenter で、読み取りだけを行う道具（`scripts/probe_storage_paths.py`。既存の `scripts/probe_event_types.py` と同じ形）を用意し、利用者が実行して出力を貼ります。Claude は実機に接続しません（構成の記録の計画書と同じ方針です）。道具が確かめる項目は次のとおりです。

1. **値が返るか:** `config.storageDevice.scsiLun`・`config.storageDevice.multipathInfo`・`config.storageDevice.plugStoreTopology`・`config.fileSystemVolume.mountInfo`・Datastore の `info` が、`missingSet` に入らずに返るか。`InvalidProperty` で拒まれないか（構成の記録では、部分型のパスが拒まれた実例がありました）。
2. **値の集合:** `pathState`・`state`・`operationalState`・`lunType` の実際の値の一覧。
3. **対応の形:** `config.fileSystemVolume.mountInfo[].volume.extent[].diskName` が、LUN の `canonicalName`（`naa.*`）と同じ値か。VMFS の Datastore の `info.vmfs.extent` が同じ値か。LUN の `id` や `multipathInfo.lun.id` と `canonicalName` の関係。
4. **大きさと時間:** 1 ホストあたりの応答の大きさ（バイト）と、取得の時間。ホストの LUN の数とパスの数を一緒に記録します。
5. **空の配列:** `multipathInfo` が空、`mountInfo` が空、NFS だけのホストなど、項目が 0 件のときに `propSet` から消えるか、空の配列で返るか。

道具は、ホストを 1 台ずつ読み、結果を表にして出します。読み取りの要求の出し方は、本体のコードと同じ経路（`property_spec` と `connect_vcenter`）を通します。

### 2.2 vcsim で確かめられること

- 1.2 のとおり、`config.storageDevice`・`multipathInfo`・`plugStoreTopology` は vcsim で値が返り、`pathState` は `active` です。
- 本体のコードの経路（`property_spec` → `RetrievePropertiesEx`）で、vcsim に対して読み取りが通ることを、テストで確かめます（`tests/collectors/test_storage_paths_vcsim.py`、`shutil.which("vcsim")` で skip。`tests/collectors/test_running_tasks_vcsim.py` と同じ作り）。
- vcsim で確かめられないこと: 障害時の `pathState` の値（`dead` など）、`operationalState` の値、VMFS と LUN の対応。これらは vcsim では作れないので、フィクスチャと実機で確かめます。

### 2.3 直列化のテスト（PR #399 の注意）

- `pathSet` は必ず list にします。タプルを渡すと、pyVmomi が要求を組み立てられず、実機でだけ失敗します（構成の記録の計画書の 2 章、PR #399）。
- `tests/collectors/test_storage_paths.py` で、ホストと Datastore の要求を `serialize_retrieve_call` で直列化し、`pathSet` が list であることと、要求全体が直列化できることを確かめます。偽の PropertyCollector だけで済ませると、この誤りは見つかりません。

## 3. 取得の設計

### 3.1 読むもの

ホストごとに、次の 3 項目を読みます。

- `config.storageDevice.scsiLun`
- `config.storageDevice.multipathInfo`
- `config.fileSystemVolume.mountInfo`（VMFS の対応を取るため）

`plugStoreTopology` は既定では読みません。`multipathInfo` のパスに、アダプタ（HBA）へのリンクがあるためです。PSA のプラグイン名（`plugin`）が必要になったら、後から足します。

`scsiTopology` も既定では読みません。HBA と LUN の対応は `multipathInfo` で取れます。

Datastore は、関係の収集（`collectors/inventory.py`）で、名前だけを読んでいます。対応の取得のために、VMFS の Datastore だけ `info` を読みます（D の PR）。

### 3.2 読み取りの量の見積もり

LUN の数を L、ホストの数を H、LUN ごとのパスの数を P とします。読み取りは、ホストごとに、LUN の数に比例します。

1 ホストの応答の大きさ（JSON で測った目安を基にした見積もり）:
- `scsiLun`: LUN 1 件あたり約 1 KB → 約 L KB
- `multipathInfo`: LUN 1 件あたり約 0.6 KB と、パス 1 本あたり約 0.3 KB → 約 0.6L + 0.3LP KB
- `mountInfo`: 数 KB

例: L = 1,000、P = 4 のとき、1 ホストは約 3〜4 MB、H = 100 のときは、1 周で約 300〜400 MB になります。共有の LUN は、どのホストの `scsiLun` にも現れるため、同じ内容が H 回読まれます。この見積もりは、JSON の大きさから推定した値で、実機の値ではありません。実機の大きさは 2.1 の道具で測ります。

**大きな環境での対策の案:**
- `scsiLun` の中には `descriptor`・`capabilities` などの大きな項目がありますが、本書の pathSet では、配列の中の項目だけを選べるかを確かめていません。そのため、`scsiLun` は配列ごと読む前提で書きます（2.1 の道具で、選べるかを確かめます）。
- 同じクラスタのホストは、同じ LUN を見るので、`scsiLun` の内容が似ています。まず、ホストごとの `multipathInfo` だけを毎回読み、`scsiLun` は LUN の集合が変わったときだけ読む、という分け方を検討します。この分け方は、2.1 の道具で実機の大きさを測ってから決めます。

### 3.3 取得の間隔

- インベントリの同期（既定 600 秒）と同じ間隔にすると、パスが切れてから最長で 10 分は、表に反映されません（レポートの指摘）。
- 推す案: ストレージのパスだけを読む独立のジョブにし、既定の間隔を **300 秒** にします。下限は設定で 60 秒とします（`inventory_sync_interval_seconds` と同じ作り）。読む対象は、ホストごとの `multipathInfo` だけなので、負荷は関係の同期よりずっと小さくなると見込みます（実機で測ります）。
- イベントを受けたときの読み直し（任意、PR F 以降）: ストレージのパスに関するイベント（種別の名前は実機で確かめてから決めます）が届いたホストだけ、すぐに読み直す。イベントの種別名は、本書では確かめていません。

### 3.4 変更があったときだけ保存する

- ホストごとに、正規化した値（3.5 の項目）の `value_hash` を前回と比べ、変わったときだけ差分を記録します。構成の記録と同じ仕組みです（`docs/plans/2026-11-26-config-snapshots.md` の 3 章）。
- 変わらなかったホストは、`verified_at`（その値を確かめた時刻）だけを更新します。

## 4. 保存の形

### 4.1 保存先は Issue #564 の決定に従う

Issue #564（TSF-04）は、「現在の状態と変更の履歴」を保存する仕組みの、最初の提案です。保存先は次の 2 つの案のどちらかになります（レポート 5 章 1 の論点）。

- **案 X（構成の記録の表に種類を足す）:** `inventory_config_states` と `inventory_config_diffs` に、種類 `storage_paths` を足す。保持期間、持ち越し、読み残しの仕組みを流用できる。
- **案 Y（新しい表を作る）:** LUN とパスの専用の表を作る。項目の形を合わせやすいが、保持と削除の仕組みを作り直す。

本書では、どちらの案でも必要な項目を、次の 4.2 で定めます。案の選択は利用者の決定事項です（7 章）。

### 4.2 必要な項目

LUN ごとに、次の項目が要ります。

| 項目 | 内容 | 出どころ |
|---|---|---|
| ホストの moid | どのホストの見え方か | 観測の対象 |
| デバイスの正規の名前（`naa.*`） | デバイス ID。LUN を指す | `scsiLun.canonicalName` |
| LUN の表示名 | 画面で表示する | `scsiLun.displayName` |
| LUN の種類 | `disk` か `cdrom` など。対象を絞る | `scsiLun.lunType` |
| LUN の動作の状態 | `ok` など | `scsiLun.operationalState` |
| パスの数 | 全体 | `multipathInfo.lun[].path` の数 |
| 状態ごとのパスの数 | `active`・`standby`・`dead` など | `path.pathState` の数え上げ |
| パスの一覧（状態、名前、アダプタ） | 切れたパスの特定 | `path.name`・`path.pathState`・`path.adapter` |
| アダプタ（HBA） | 切れたパスが使うアダプタ | `hostBusAdapter.device`（`vmhba*`） |
| ターゲット | パスの名前（`vmhba1:C0:T0:L0` の `T0`） | `path.name` |
| マルチパスのポリシー | `VMW_PSP_FIXED` など | `multipathInfo.lun[].policy.policy` |
| データストアとの対応 | 3 章の対応（5 章） | `mountInfo` と Datastore の `info` |

### 4.3 パスの状態を比べる単位

- 比べる値は、LUN ごとに、「パスの数」「状態ごとのパスの数」「マルチパスのポリシー」「LUN の動作の状態」の 4 つを基本にします。
- 切れたパスの一覧（名前とアダプタ）は、状態の変化を見分けるために残します。ただし、差分の記録の単位は LUN ごとの要約にします。パスの名前は、再起動やスキャンで変わることがあるためです（実機で確かめます）。
- パスが 1 本でも状態を変えたら、その LUN の差分を 1 件記録します（差分の中に、変わった前後の値を書きます）。

### 4.4 量の見積もり

- 保存する現在の値は、ホストごとに LUN の数だけの要素を持ちます。LUN 1,000、H = 100 のとき、ホストの 1 行は数百 KB になる見込みです（JSON の大きさの推定）。
- 差分は、変わった LUN ごとに 1 件です。
- これらも、2.1 の道具の結果で確かめます。

## 5. デバイス ID とデータストア・ホストの対応

### 5.1 対応の取り方

- **データストアと LUN:** VMFS のデータストアは、1 つ以上の extent（LUN の区画）から成ります。対応は、次のどちらかで取ります（どちらを使うかは実機で決めます）。
  - 案 a: ホストの `config.fileSystemVolume.mountInfo` の `volume`（VMFS）の `extent[].diskName` と `uuid`。ホストごとに読むので、追加の読み取りはありません。ただし、Datastore と結ぶには、`uuid` と Datastore の `info.vmfs.uuid`（または `url`）を照らす必要があります。
  - 案 b: Datastore の `info`（VMFS の場合は `info.vmfs.extent`、`info.vmfs.uuid`）を読む。データストアの数だけの読み取りで、結びつけは直接できます。
- 推す案は **案 b** です。データストアは H より少なく、読む量が小さいからです。`info` の大きさは、2.1 の道具で測ります。
- **vcsim では確かめられません**（1.2）。対応のテストは、`naa.*` を持つフィクスチャで行います。

### 5.2 デバイス ID を関係の表でどう持つか（推す案）

- LUN を、インベントリの対象（`InventoryObject`）として、**デバイス ID（`naa.*`）を moid の代わりに使って**登録します。LUN には vCenter の moid がないためです。
- 種別は `ScsiLun` とし、名前は `displayName` を使います。
- 関係の種別を 2 つ足します（`collectors/inventory.py` の `_RELATION_PROPERTIES` に項目を足し、`services/inventory_impact.py` の `_GROUP_PATHS` にたどり方を足す）。
  - `host_lun`: ホスト → LUN（ホストが見ている LUN）
  - `datastore_lun`: データストア → LUN（VMFS の extent）
- 影響範囲: `Datastore` の `_GROUP_PATHS` に `luns` を足し、LUN からは `datastore_lun` と `host_lun` でたどります。`ScsiLun` の `_GROUP_PATHS` は、ホストのエントリを持つ必要があるため、`_as_of_status` の `unsupported_type` の判定を見直します（既存の判定は `_GROUP_PATHS` にない種別を `unsupported_type` とするため）。
- 関係の有効期間（`valid_from`・`valid_to`）は、今の関係の仕組みがそのまま使えます。

### 5.3 PDL と APD の検知での使い方

- PDL の検知は、`device_id`（デバイス ID）を持っています（`services/event_patterns/detection.py:65`）。デバイス ID を LUN の `naa.*` と照らすと、次の順で、影響を受けるデータストアと VM をたどれます。
  1. デバイス ID → LUN（`ScsiLun` の対象）
  2. LUN → データストア（`datastore_lun`）
  3. データストア → VM（既存の `vm_datastore`）
- 1 のデバイス ID が、LUN の一覧に無いときは、「デバイスを特定できません」と同じ扱いにします（PDL の計画書の 2 章の規則）。
- APD の検知は、デバイス ID を持たないため、ホストの LUN の一覧から「パスが切れた LUN」を探す形になります（この 1 件の機能は、TSF-13 の提案と合わせて決めます）。

### 5.4 Issue #573（TSF-13）への渡し方

- Issue #573 は「同じパターンの検知を、同じデータストアか、同じデバイスを共有するホストでまとめる」ことを提案しています。本書の LUN の対象（5.2）と関係が、まとめるための共通の対象になります。
- 渡すもの: デバイス ID（`naa.*`）を共通の対象として使えること、データストアと LUN の関係（`datastore_lun`）、ホストと LUN の関係（`host_lun`）。
- TSF-13 は、PR D（本書）の後に始めます。レポートの 5 章の順序（TSF-02 → TSF-13）と合います。
- 検知のまとめ（TSF-13）の判定自体は、本書の範囲外です。

## 6. パスの状態の変化の扱い

### 6.1 タイムラインに出す

- パスの状態が変わったら、構成の差分と同じように、変更の履歴として残します（4 章）。
- タイムラインの構成の差分の欄（`services/inventory_config_diffs.py`、`IncidentTimelineConfigDiff` の変換は 107 行）に、LUN の差分を出すことを推します。新しい欄は作りません。
- 対象の絞り込みは、ホストの moid と、LUN のデバイス ID で行えるようにします（TSF-12 の「関連する対象」と合わせます）。

### 6.2 アラートの条件にする

- 「パスが 1 本でも切れたら通知」のような条件は、アラートの条件の追加（Issue #576、TSF-16）の範囲にします。本書の PR には含めません。
- 理由: アラートの条件と通知先は、#576 で一度に決めるほうが、ほかのアラートと揃えやすいからです。
- 本書の PR では、差分が記録されることまでを行います。

## 7. API と画面（最小限）

### 7.1 API（PR E）

`api/routes/inventory.py` の `prefix="/inventory"`（33 行）に、次を足します。

- `GET /api/inventory/storage-paths?vcenter_id=…&host_moid=…`（viewer 以上、`RequireViewer`）: ホストごとの LUN の一覧と、パスの要約（LUN ごとのパスの数、状態ごとのパスの数、ポリシー、データストア）を返す。現在の値だけを返す。
- `GET /api/inventory/storage-paths/history?vcenter_id=…&device_id=…&from=…&to=…`: LUN ごとの変更の履歴。`config-diffs`（95 行）と同じ形にする。

### 7.2 画面（PR F、最小限）

- 対象の詳細画面は、Issue #553 の範囲です。本書では、タイムラインのホストの影響範囲の欄（`TimelineImpactSection.tsx`）に、LUN の一覧（パスの数と切れたパスの数）を 1 つの表で出すところまでにします。
- 対象の詳細の画面に載せる作業は、Issue #553 の完了後に行います。

## 8. プラグインの API

- 本書は、プラグインの API（`packages/plugin-api`）を変えません。`PLUGIN_API_VERSION` は 1 のままです（`packages/plugin-api` の `__init__.py` の `PLUGIN_API_VERSION = 1`）。
- 理由: プラグインが出力できるのは、イベント・メトリクス・ログの 3 種類だけです（`DataKind`、`__init__.py:32`）。状態の種類をプラグインに出すかどうかは、Issue #564 で決める範囲です（レポート 5 章 1）。
- 本書の変更は、プラグインに見えない組み込みの収集だけです。

## 9. PR の分け方と順序

| PR | 内容 | 目安の行数 | 依存 |
|---|---|---|---|
| A | 本書（この PR） | 約 300（計画書） | なし |
| B | 読み取りと正規化（純関数）、要求の組み立て、直列化のテスト、実機の確認の道具（`scripts/probe_storage_paths.py`）、vcsim の読み取りのテスト | 400〜500 | #564 の決定の前でもよい（読み取りだけ） |
| C | 保存（4 章の項目）、定期の取得（3.3）、変更の記録、保持期間、モック、テスト | 500〜600 | #564 の決定、B の実機の結果 |
| D | VMFS の対応（5.1）、LUN の対象と関係（5.2）、影響範囲の `_GROUP_PATHS` と `_as_of_status`、PDL の検知からの照会 | 400〜500 | C |
| E | API（7.1）、テスト | 400〜500 | C、D（対応の API は D の後） |
| F | タイムラインの欄（6.1）、画面の最小限（7.2）、利用者ガイド、画面写真 | 400〜500 | E |

- 順序は A → B → C → D → E → F です。B の実機の結果で、C の保存の形と大きさを決めます。
- TSF-13（Issue #573）は D の後に始めます。
- TSF-10（Issue #570、イベントの引数の保存）が先に入ると、PDL のデバイス ID を引数から取れる見込みがあります。ただし、引数に値があるかは実機で確かめていません。TSF-02 はこれに依存しません。

### 各 PR のテスト

- **B:** 正規化の純関数の単体テスト（`multipathInfo` と `scsiLun` の結合、パスの数え上げ、空の配列、`missingSet`・`propSet` の欠けた場合）。直列化のテスト（`serialize_retrieve_call`、`pathSet` が list であること）。vcsim の読み取り（`test_storage_paths_vcsim.py`、vcsim がないときは skip）。
- **C:** 変更の検知（`value_hash` の比較、変わったときだけ差分、変わらないときは `verified_at` だけ）。持ち越し（接続していないホスト、`missingSet`）と読み残しの扱い。保持期間の削除。モックとシードが同じ定義を使うこと（構成の記録と同じ方針）。
- **D:** フィクスチャ（`naa.*` を持つ `diskName`、`uuid` の対応）による対応の単体テスト。`ScsiLun` の関係の有効期間。PDL の検知からのデバイス ID の照会（デバイス ID が LUN の一覧に無いとき）。デバイス ID の大文字と小文字の違い（`naa.` の表記は、PDL の検知では小文字で比べる）。
- **E:** API の応答の形、`RequireViewer`、`vcenter_id` の範囲、履歴の期間の境界。
- **F:** 画面の表示（`frontend/` の既存のテストと、`docs/development/frontend.md` の確かめる観点）。

## 10. 負荷の測り方

- **実機（PR B の道具）:** ホストごとに、読み取りの時間（秒）、応答の大きさ（バイト）、LUN の数、パスの数を記録する。登録済みの vCenter で、1 台ずつ、5 回読んで中央値を取る。
- **大きな環境の見積もり:** 実機で測れる規模（ホスト 1 台）から、LUN とホストの数で外挿する。外挿の結果は、「見積もり」と明記して書きます。
- **vcsim:** 大きな環境の負荷は vcsim では測れません（LUN が 2 個しかないため）。vcsim では、読み取りの経路が通ることと、正規化の処理の計算量を確かめるだけにします。
- **判断の基準:** 1 周の読み取りが、取得の間隔（既定 300 秒）の半分を超えるときは、間隔を延ばすか、`scsiLun` の読み取りの頻度を下げる（3.2 の対策）。

## 11. リスク

- **値が取れない（`InvalidProperty` や `missingSet`）:** 構成の記録では、部分型のパスが拒まれた実例があります。本書のパスは `config.storageDevice.*` の 1 段の項目なので、拒まれる見込みは低いと考えますが、確かめていません（2.1 の 1）。
- **デバイス ID と LUN の対応が合わない:** VMFS の `extent.diskName` が、`canonicalName` と同じ形でないおそれがあります。vcsim の値（`____simulated_volumes_____`）は、対応が取れないことを示しています。実機で確かめるまで、対応は「分かったときだけ」とし、分からないときは対応なしとします。
- **大きさ:** `scsiLun` の配列ごとの読み取りで、大きな環境の応答が大きくなります（3.2）。
- **パスの名前の変化:** 再スキャンで、パスの名前（`vmhba1:C0:T0:L0`）が変わることがあります。パスの一覧は、名前ではなく、LUN と状態の要約で比べます（4.3）。
- **共有の LUN:** 同じ LUN を、複数のホストが見ます。ホストごとの変化が、同じ障害の複数の記録になります。TSF-13 で、まとめる処理を扱います。
- **実機の状態の値:** `pathState` の値の一覧（`dead` などの文字列）は、本書では確かめていません。障害時の値が想定と違うと、状態の数え上げが誤ります（2.1 の 2）。
- **vcsim と実機の違い:** vcsim は、障害時の状態、VMFS と LUN の対応、大きさを再現しません。

## 12. 範囲外（後続）

- アラートの条件（「パスが切れたら通知」）と通知先: Issue #576（TSF-16）で決めます。
- 対象の詳細画面での LUN の表示: Issue #553 の範囲です。
- NFS、vVol、vSAN のデータストアの対応: 対象外です（Issue #562）。vSAN の障害は TSF-08 で扱います。
- マルチパスのポリシーを変えたときの、構成の差分の扱い: 構成の記録の計画書の 8 章で範囲外にしました。本書は、ポリシーを LUN の項目として記録するだけにします。
- NVMe の名前空間（`nvmeTopology`）: 対象外です。本書は `scsiLun` だけを扱います。
- PSA のプラグイン（`plugStoreTopology.plugin`）: 必要になったら後から足します（3.1）。
- プラグインの API への公開: 3 章と 8 章のとおり、#564 の決定に従います。
- イベントを受けてホストを読み直す仕組み: 3.3 の任意の項目です。種別の名前を実機で確かめてから、別の PR で決めます。

## 13. 利用者に決めてもらうこと

| 論点 | 選択肢 | 推す案 |
|---|---|---|
| 1. 保存先（Issue #564） | 案 X: 構成の記録の表に種類を足す。案 Y: 新しい表を作る | 案 X。保持、持ち越し、読み残しの仕組みを流用できるため。ただし、LUN の数が多いと 1 行が大きくなるので、実機の大きさを見てから決める（#564 の決定に従う） |
| 2. 取得の間隔 | 600 秒（インベントリと同じ）／ 300 秒（独立のジョブ）／ イベントで読み直す | 300 秒の独立のジョブ。イベントで読み直す仕組みは、後の PR で |
| 3. パスの状態の変化の出し方 | タイムラインの差分の欄に出す ／ アラートの条件にする | 差分の欄に出す。アラートは #576 で決める |
| 4. データストアと LUN の対応の取り方 | 案 a（ホストの `mountInfo`）／ 案 b（Datastore の `info`） | 案 b。データストアの数だけの読み取りで済むため |
| 5. LUN を対象として登録する形 | デバイス ID を moid の代わりに使う（種別 `ScsiLun`）／ 別の表を作る | デバイス ID を使う。既存の関係の表と影響範囲の仕組みを流用できるため（5.2） |
| 6. マルチパスのポリシーを記録するか | 記録する ／ 記録しない | 記録する。構成の記録では範囲外にしたが、LUN ごとの 1 項目なので負荷は小さい見込み（実機で確かめる） |
| 7. 対象のデータストアの種類 | VMFS だけ ／ NFS も含める | VMFS だけ（Issue #562 のとおり）。NFS は LUN を持たないため |
| 8. 変更の履歴の保持期間 | 構成の記録と同じ 30 日 ／ 別の値 | 30 日（`inventory_config_retention_days` と同じ） |
| 9. 実機で道具を実行するか | 利用者が実行して出力を貼る ／ 別の方法 | 利用者が実行する。Claude は実機に接続しない（構成の記録と同じ方針） |

## 14. 確かめられなかったこと

- 実機で、パスの状態・LUN の動作の状態の値が取れること（2.1 の 1、2）。
- 実機で、VMFS の extent の `diskName` が LUN のデバイス ID と同じ形であること（2.1 の 3）。
- 実機の応答の大きさと、取得の時間（2.1 の 4）。
- 実機で、項目が 0 件のときの扱い（2.1 の 5）。
- 障害時のパスの状態の値（`dead` など）と、イベントの種別名。
- vcsim で、障害時の状態や、VMFS と LUN の対応を再現すること（できません、1.2）。
- 大きな環境（LUN 1,000 以上）の負荷。
