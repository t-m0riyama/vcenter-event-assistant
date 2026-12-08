# ストレージのパスと LUN の状態を取得する

最終更新: 2026-12-09（改訂 5。8.1 の決定のうち推す案と違う 3 つ〔12 影響範囲マップに LUN を入れる、17 NFS も含める、18 道具は Claude が流す〕を本文に反映した。NFS の設計の案〔2.9〕、影響範囲マップの LUN の読み方〔2.7〕、読み取りの載せ方の今のコードとの突き合わせ〔2.5〕を足し、新しい論点を 8.2 に挙げた。PR B の道具を実装した。道具はまだ実機で流していない）

[障害調査の機能追加の提案レポート](../reports/troubleshooting-features/report.md)（以下「提案レポート」）の提案 TSF-02（Issue #562）の計画である。ESXi ホストのストレージのパス（経路）と LUN（論理ユニット）の状態を定期的に読み、次の 2 つを可能にする。

1. パスが切れて冗長性が下がった状態を、ホストと LUN ごとに今の値と変化の履歴として見る。
2. PDL や APD の検知から、影響を受けるデータストアと VM をたどる。

決定 17（8.1）により、NFS のデータストアも対象にする。NFS には LUN もパスも無いので、ホストごとのマウントの状態と、データストアの接続先を記録する（2.9）。vVol・vSAN は対象にしない（vSAN は Issue #568）。

本書では、vCenter の管理対象を一意に指す ID（`vm-42` のような値）を **moid** と呼ぶ。ストレージデバイスを指す ID を **デバイス ID** と呼び、ESXi の正規の名前（`naa.*` などの canonical name）を使う。コードの場所は、バックエンドを `src/vcenter_event_assistant/` から、テストを `tests/` から書く。行番号は、本書を書いた時点の origin/main（ac3aac3c）のものである。改訂 5 で足した参照（1.4、2.5 の「読み取りの載せ方」、2.7、2.9、7 章の追記）の行番号は origin/main（41b10412）のもので、pyVmomi の型の定義の行は、インストール済みの pyVmomi 9.0.0.0 の `_typeinfo_vim.py` のものである（1.1 の行も同じ版で変わっていないことを確かめた）。

今の状態の保存先は、Issue #564（TSF-04）の計画の案 B に合わせる。新しい表 `inventory_entity_states` と `inventory_entity_state_changes` を使う。構成の記録の表に種類を足す案は採らない（2 章と 7 章）。

## 進捗

| PR | 内容 | 状態 |
|---|---|---|
| A | 本書（Issue #562 の計画） | 完了（PR #584、決定の記録は PR #597） |
| B | 実機の確認の道具（読み取り専用。DB には書かない） | 実装中（道具と単体テスト。実機ではまだ流していない） |
| C | データストアと VMFS の LUN の対応（独立したジョブと独立した表）、NFS のデータストアの接続先（2.9） | 未着手。B の結果の後 |
| D | PDL の照会（時点を指定して、デバイスからデータストアと VM をたどる API） | 未着手。C の後 |
| E | LUN とパスの今の値と変化、ホストごとのマウントの状態（Issue #564 の表を使う） | 未着手。B の結果の後（Issue #564 の PR C〔表と保存の関数〕は PR #600 でマージ済み） |
| F | 変化の一覧の API、タイムラインの区画、利用者ガイド | 未着手。E の後 |
| G | 影響範囲マップへの LUN（2.7） | 未着手。C の後（決定 12 で範囲に含めた） |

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
| `MultipathInfo.Path.name` | 文字列。vcsim では `vmhba1:C0:T0:L0` の形だった。実機の形（`vmhba…` か、WWN を含む UID か）は未確認 | 1950 行 |
| `MultipathInfo.Path.adapter` | HBA へのリンク。値はキーの文字列（`key-vim.host.BlockHba-vmhba1` など。1.2） | 1950 行 |
| `MultipathInfo.LogicalUnit` | `key`・`id`・`lun`（`ScsiLun` へのリンク）・`path[]`・`policy`・`storageArrayTypePolicy`（任意） | 1949 行 |
| `MultipathInfo.LogicalUnitPolicy.policy` | 文字列（`VMW_PSP_FIXED` など。値の列挙は定義にない） | 1945 行 |
| `ScsiLun.lunType` | 列挙 `vim.host.ScsiLun.ScsiLunType`: `disk`・`tape`・`printer`・`processor`・`worm`・`cdrom`・`scanner`・`opticalDevice`・`mediaChanger`・`communications`・`storageArrayController`・`enclosure`・`unknown` | 2094 行 |
| `ScsiLun.operationalState` | 文字列の配列。値の列挙は `vim.host.ScsiLun.State`: `unknownState`・`ok`・`error`・`off`・`quiesced`・`degraded`・`lostCommunication`・`timeout` | 2093 行（項目）、2098 行（列挙） |
| `ScsiLun.canonicalName` | 文字列（任意） | 2093 行 |
| `ScsiDisk.localDisk` | 真偽（任意、version 10）。`ScsiLun` ではなく `ScsiDisk` の項目である | 3754 行 |
| `HostConfigInfo.multipathState` | `vim.host.MultipathStateInfo`（任意、version 5）。その `path[]` は `name` と `pathState`（文字列）だけを持つ | 1951〜1952 行 |
| `vim.host.FileSystemMountInfo.volume` | 宣言型は `vim.host.FileSystemVolume`。VMFS の値は派生型の `vim.host.VmfsVolume` で返る（`uuid`・`extent[]`） | 1838 行 |
| `vim.host.VmfsDatastoreInfo.vmfs` | `vim.host.VmfsVolume`（任意）。`extent[]` は `vim.host.ScsiDisk.Partition`（`diskName`・`partition`） | 4397 行 |
| `vim.host.VmfsVolume.local` | 真偽（任意、version 9）。ローカルの VMFS かどうか | 3784 行 |
| `Datastore.host` | `vim.Datastore.HostMount[]`。`key` がマウントしているホスト（`vim.HostSystem` への参照） | 3967 行（Datastore）、3974 行（HostMount） |
| `Datastore.summary.accessible` | 真偽（必須）。データストアに届くか | 3970 行 |

注意: 型の定義の列挙は、値の範囲を示すだけである。実機で実際に出る値は、B の道具で確かめる（4 章）。

### 1.2 vcsim で確かめたこと（2026-12-08、govc）

vcsim は `vcsim -l 127.0.0.1:…` で起動し、`govc object.collect` で読んだ。

- `config.storageDevice.scsiLun` は 2 件（`cdrom` 1、`disk` 1）、`multipathInfo.lun` は 2 件で、パスは各 LUN に 1 本の計 2 本、`pathState` は `active`。
- パスの名前は `vmhba1:C0:T0:L0` の形だった。
- `config.multipathState` は **null** だった。vcsim は、この項目を実装していない。実機で値が取れるか、パスの名前が `multipathInfo` と一致するかは未確認である。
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
- **関係の保持期間:** `purge_old_inventory`（`services/inventory.py:528`）は、閉じた関係と、削除の印の付いた管理対象を `event_retention_days`（既定 7 日）で消す（`:531-537`）。`vm_datastore`・`vm_host` の過去の関係は、7 日より前には残らない。
- **影響範囲の記録の始まり:** `services/inventory_impact.py:316-321` の `recorded_since` は、関係の同期の最初の成功と、イベントの保持期間の始まりの、遅いほうである。
- **模擬のモード:** 関係と構成の同期は、`settings.mock_mode` で模擬の値に分岐する（`services/inventory.py:474`・`:503`）。
- **停止:** アプリの停止では、`shutdown_inventory_reads`（`main.py:214`）が新しい読み取りの受付を閉じる。停止の待ちは、全体で 75 秒に収める方針である（PR #476・PR #482・PR #486）。

### 1.4 NFS とマウントの状態の型の定義（改訂 5）

インストール済みの pyVmomi 9.0.0.0 の型の定義（`_typeinfo_vim.py`）から、次を確かめた。**ここに書いたのは型の定義だけで、実機でどの項目に値が入るかは確かめていない**（4.2 の 12・13 で確かめる）。

| 項目 | 型と値 | 定義の行 |
|---|---|---|
| `vim.host.NasDatastoreInfo.nas` | `vim.host.NasVolume`（任意）。`Datastore.info` が NFS のときの派生型 | 4377 行 |
| `vim.host.NasVolume` | `vim.host.FileSystemVolume`（`type`・`name`・`capacity`）の派生型。`remoteHost`（文字列、必須）・`remotePath`（文字列、必須）・`userName`（任意、version 2）・`remoteHostNames`（文字列の配列、任意、version 10）・`securityType`（任意、version 10）・`protocolEndpoint`（真偽、任意、version 10） | 1953 行（`FileSystemVolume` は 1840 行） |
| `vim.host.FileSystemVolume.FileSystemType` | 列挙: `VMFS`・`NFS`・`NFS41`・`CIFS`・`vsan`・`VFFS`・`VVOL`・`PMEM`・`vsanD`・`OTHER`。NFS の `type` は `NFS` か `NFS41` の見込み（実機では確かめていない） | 1841 行 |
| `vim.host.NasVolume.SecurityType` | 列挙: `AUTH_SYS`・`SEC_KRB5`・`SEC_KRB5I`・`SEC_KRB5P` | 1955 行 |
| `vim.Datastore.HostMount` | `key`（`vim.HostSystem`）と `mountInfo`（`vim.host.MountInfo`、必須） | 3974 行 |
| `vim.host.MountInfo` | `path`（任意）・`accessMode`（必須）・`mounted`（任意、version 7）・`accessible`（任意、version 2）・`inaccessibleReason`（任意、version 8）・`mountFailedReason`（任意、v8_0_0_1）・`vmknicName`・`vmknicActive`・`numTcpConnections`（どれも任意、v8_0_1_0） | 1939 行 |
| `vim.host.MountInfo.AccessMode` | 列挙: `readWrite`・`readOnly` | 1940 行 |
| `vim.host.MountInfo.InaccessibleReason` | 列挙: `AllPathsDown_Start`・`AllPathsDown_Timeout`・`PermanentDeviceLoss` | 1941 行 |
| `vim.host.MountInfo.MountFailedReason` | 列挙: `CONNECT_FAILURE`・`MOUNT_NOT_SUPPORTED`・`NFS_NOT_SUPPORTED`・`MOUNT_DENIED`・`MOUNT_NOT_DIR`・`VOLUME_LIMIT_EXCEEDED`・`CONN_LIMIT_EXCEEDED`・`MOUNT_EXISTS`・`OTHERS` | 1942 行 |
| `vim.Datastore.Summary.type` | 文字列（必須）。値は `FileSystemType` の列挙の文字列の見込み | 3970 行 |

型の定義から分かること:

- `MountInfo` はデータストアの種類によらない型である。`inaccessibleReason` の列挙に APD と PDL があるので、VMFS のデータストアでも、ホストごとに「どの理由で届かないか」を vCenter の見え方で読める見込みである（実機では確かめていない）。2.9 のマウントの状態は、NFS だけでなく VMFS にも当てはめる。
- `vmknicName`・`vmknicActive`・`numTcpConnections` は v8_0_1_0 の項目で、それより古い vCenter・ESXi では返らない見込みである。
- `NasVolume.userName` は Kerberos の利用者名で、環境の名前である。本書では保存も表示もしない。
- `remoteHost`・`remotePath`・`remoteHostNames` は NFS サーバーの名前（または IP アドレス）と輸出のパスで、環境の名前である（保存の扱いは 8.2 の N3）。

コードで確かめたこと（41b10412）:

- NFS のデータストアからホストと VM へは、今の影響範囲でたどれる。`services/inventory_impact.py:38-41` の `_DATASTORE_GROUPS` が、`host_datastore` と `vm_datastore` の関係でホストと VM を返す。データストアは管理対象（`vim.Datastore`）なので、関係の収集（`collectors/inventory.py`）の対象である。

## 2. 設計

### 2.1 保存する場所

| データ | 場所 | 理由 |
|---|---|---|
| データストアと VMFS の LUN の対応（履歴つき） | 独自の表 `inventory_datastore_devices` | 関係の表（`inventory_relations`）と対象の表（`inventory_objects`）は、600 秒の同期に閉じられる（1.3）。LUN を入れると、同期で閉じられ、対象の数の警告も誤って出る |
| LUN とパスの今の値 | Issue #564 の表 `inventory_entity_states`（キー `storage.lun`、要素 = 2.2 の要素） | Issue #564 の案 B に合わせる。要素の列とキーごとの規則は、Issue #564 の PR C（表と保存の関数）で入る（7 章） |
| LUN とパスの変化 | Issue #564 の表 `inventory_entity_state_changes` | 同上。変化の行は、変わった項目だけを書く（Issue #564 の計画で、キーごとに書く内容を決めてよいことにした） |
| 収集の状態（データストアの対応と、パスの読み取り） | 独自の表 `inventory_storage_sync_states` | `inventory_sync_states` の列を共有すると、600 秒の同期と互いに上書きする。Issue #564 の計画は、`state_*` の列を VM とホストのジョブ専用とし、本書の独自の表を認めている |
| ホストごとのマウントの状態（VMFS と NFS。改訂 5） | Issue #564 の表（キー `storage.mount`、`moid` はホスト、要素はデータストアの moid） | 2.9。今の値と変化は、LUN とパスと同じ表と同じ規則で持つ |
| NFS のデータストアの接続先（改訂 5） | Issue #564 の表（キー `storage.nfs`、`moid` はデータストア、要素なし） | 2.9。保存する項目は 8.2 の N3 で決める |

LUN を関係の表と対象の表に入れる案は採らない。理由は次のとおりである。

- 関係の閉じる処理は、種類で絞れない（1.3）。LUN の関係だけを守るには、閉じる処理を書き換える必要があり、既存の影響範囲の挙動を変えてしまう。
- 対象の一意キーは `(vcenter_id, moid)` である。ローカルのデバイス（`mpx.*` など）は、どのホストでも同じ名前になりえる。対象として一意にすると、ホストをまたいで誤って結ばれる。
- 関係の読み取りの上限（`maxObjects=1000`、`collectors/inventory.py:94`）は件数であり、バイト数ではない。LUN を関係に加えると、1 ページの大きさを制御できない。

### 2.2 デバイスの同一性（要素の決め方）

LUN ごとに、要素（element）を次のように決める。要素は、**保存するときに小文字にそろえる**（検知のまとめと同じ規則。索引で引けるようにするため）。

1. **共有の LUN:** 次のどちらかに当たるもの。
   - ホストの読み取り（2.5）: `lunType` が `disk` で、`ScsiDisk.localDisk` が偽、かつ `canonicalName` がある。`localDisk` が返らない（None）ときは、`canonicalName` の接頭辞が `naa.` か `eui.` なら共有とみなす。
   - データストアの読み取り（2.3）: `VmfsVolume.local` が偽か None で、`diskName` の接頭辞が `naa.` か `eui.`。
   - 要素は、デバイス ID（`canonicalName` または `diskName` の区画を除いた値）を小文字にしたものである。
2. **ローカルの LUN、または `canonicalName` が無い LUN:** 要素は `{host_moid}/{canonicalName または ScsiLun.key}` とする。ホストの moid で修飾し、ほかのホストと結ばれないようにする。
   - データストアの読み取りでは、`VmfsVolume.local` が真のデータストアを、`Datastore.host[]` のマウントしているホストで修飾する。マウントしているホストが 1 台でないときは、対応を記録せず、件数を警告に残す（ローカルの VMFS は 1 台のはずだが、実機で確かめていない）。
   - `local` が None で、接頭辞が `mpx.`・`t10.` のときも、ローカルとして扱う。
3. **`cdrom` などの disk 以外:** 対象にしない（8 章の 5）。
4. **vCenter をまたぐ照合はしない。** 同じ `naa.*` が複数の vCenter に見えても、`vcenter_id` が違えば別の要素である。

要素の長さは、デバイス ID が 128 文字まで（`device_ids.py:5` の `DEVICE_ID_PATTERN`）、ホストの moid が 256 文字までなので、修飾を含めても 512 文字に収まる。Issue #564 の表の要素の列（512 文字）を使う。万一 512 文字を超える値は、SHA-256 の 16 進の先頭 32 文字に置き換え、元の値は今の値の JSON の `device` に入れる（Issue #564 の計画の 3.5 と同じ規則）。

ホストの読み取りとデータストアの読み取りで、同じ規則から同じ要素が出ることを、C と E の単体テストで確かめる。`localDisk` と `VmfsVolume.local` が実機で一致するかは未確認で、B の道具で確かめる（4.2 の 4）。

### 2.3 データストアと LUN の対応（PR C）

**読み方:**
- `Datastore` の `info`（オブジェクト全体）、`host`（マウントしているホストの一覧）、`summary.accessible`、`name` を読む。`info.vmfs.extent` のような派生型を経由するパスは、`configurationEx` の経験（`InvalidProperty` で拒まれた）から、拒まれるおそれがあるため避ける。
- LUN との対応（この表）は、型が `VmfsDatastoreInfo`（`isinstance(info, vim.host.VmfsDatastoreInfo)` で判定）のものだけを対象にする。NFS（`NasDatastoreInfo`）には LUN が無いので、この表には行を書かず、同じ読み取りの `info.nas` から接続先（`storage.nfs`）を記録する（2.9。決定 17）。vVol・vSAN などは対象にしない。
- `vmfs.extent[].diskName` と `vmfs.local` を、2.2 の要素の規則で要素にする。`diskName` と `canonicalName` が同じ形かは未確認である（B の道具で確かめる。違えば、末尾の区画の番号などを除く規則を決める）。
- 読み取りは、Datastore だけの ContainerView で行う。関係の収集とは別の要求にする。読むパスは `collectors/storage_paths.py` の `DATASTORE_PATHS`（`name`・`summary.type`・`summary.accessible`・`info`・`host`）で、PR B の道具と共有する。

**表 `inventory_datastore_devices`:**
- `id`、`vcenter_id`（FK、`ondelete="CASCADE"`）、`datastore_moid`（256）、`datastore_name`（1024）、`device_element`（512）、`disk_name`（1024。読んだ生の値）、`valid_from`、`valid_to`（NULL 可）、`observed_at`
- 一意: 開いている行（`valid_to IS NULL`）について `(vcenter_id, datastore_moid, device_element)`
- 索引: `(vcenter_id, device_element, valid_from)`（D の照会）、`(observed_at)`（保持期間の削除）
- CHECK: `valid_to IS NULL OR valid_to >= valid_from`

**更新:**
- 観測のたびに、開いている行のうち観測に無いものだけを閉じる。閉じる処理は、この表だけを対象にする（関係の閉じる処理と分ける）。
- 次のデータストアは、閉じずに持ち越す。
  - 読み取りが失敗したもの（`missingSet` に入った）。
  - `summary.accessible` が偽のもの、または `info.vmfs` が無い VMFS のもの。APD や PDL の最中に対応が閉じると、まさにその時点の照会ができなくなるためである。届かないときに `info.vmfs` が欠けるかは未確認である（4.2 の 10）。
- データストアそのものが観測から消えたときだけ、そのデータストアの行を閉じる。
- `instance_uuid` が変わったら、この表の行をすべて閉じて、やり直す。

**間隔:** 既定 3600 秒（設定 `storage_mapping_interval_seconds`、下限 300）を推す（8 章の 3）。

**有効フラグ:** 設定 `storage_mapping_enabled` を持つ。既定は 8 章の 14 で決める。

**収集の状態:** `inventory_storage_sync_states` に `mapping_instance_uuid`・`mapping_first_success_at`・`mapping_last_started_at`・`mapping_last_success_at`・`mapping_last_failure_at`・`mapping_last_error`・`mapping_last_warning`・`mapping_object_count` を持つ。`mapping_first_success_at` は、D の照会の「データストアの記録を始めた時刻」になる。

**スレッドと停止:** このジョブは、関係の同期の枠（`services/inventory.py:54` の `_WORKER_COUNT` と `_reads`）を使わない。ジョブごとに、読み取りの枠（同時に 1 つ）とロックを持つ。アプリの停止では、`shutdown_inventory_reads` と同じ時点で新しい読み取りの受付を閉じ、停止の待ちの合計（75 秒）を増やさない。

**模擬のモード:** `settings.mock_mode` では、`mocks/mock_inventory.py` の模擬のデータストアに対応する、模擬の対応を返す（共有の LUN とローカルの LUN を 1 つずつ含む）。

**保持:** 閉じた行は、`valid_to` が保持期間より前のものを消す。保持期間の既定は 8 章の 11 で決める。ただし、VM までたどれるのは関係の保持期間（既定 7 日）の内だけである（2.4）。

### 2.4 PDL の照会（PR D）

- API: `GET /api/inventory/storage/device-lookup?vcenter_id=…&device_id=…&at=…&host_moid=…`（viewer 以上）。
  - `device_id`: 検知のデバイス ID（`detection.py:65` の表記のまま）。ローカルのデバイスの要素は `/` を含むため、経路の引数ではなく、問い合わせの引数で受け取る。
  - `host_moid`: 検知のホスト。任意。
  - サーバーは、`device_id` を小文字にし、要素の候補を作る。接頭辞で共有かローカルかを決めつけない。2.2 では、接頭辞が `naa.`・`eui.` でも、`VmfsVolume.local` が真ならホストで修飾して保存するためである。
    - `host_moid` があるとき: 修飾なしのデバイス ID と、`{host_moid}/{デバイス ID}` の 2 つを候補にし、保存済みの対応から両方を引く。どちらに当たったかで、共有かローカルかが決まる。
    - `host_moid` が無いとき: 修飾なしのデバイス ID だけを候補にする。当たらず、そのデバイス ID が修飾つきの要素（`*/{デバイス ID}`）として保存されているなら、`unknown_device` ではなく `host_required` を返す（ホストを渡せば引けることを示す）。この確認は末尾一致の検索になり索引を使えないが、ホストを渡さない照会のときだけ行い、表の行はデータストアの extent の数（数千行まで）なので許容する。
  - 2 つの候補が両方当たることは、2.2 の規則では起きない（同じ時点で、同じデバイスが共有とローカルの両方に判定されることはない）。万一両方当たったら、両方の結果を返し、警告をログに残す。
  - `at`: 時点。PDL の検知の最初の時刻を渡す。
  - VM の絞り方の既定は 8 章の 7 で決める（推す案は、`host_moid` を渡したら、そのホストの VM に絞る）。
- 応答:
  - `datastore_status`: `ok`・`not_recorded`（`at` が `mapping_first_success_at` より前）・`unknown_device`（その時点で対応が無い）・`host_required`（ローカルとして保存されたデバイスで、`host_moid` が無い）。
  - `vm_status`: `ok`・`not_recorded`。`at` が、影響範囲と同じ記録の始まり（関係の同期の最初の成功と、イベントの保持期間の始まりの遅いほう。`services/inventory_impact.py:316-321`）より前なら `not_recorded` にする。データストアは分かっても、7 日より前の VM は関係が消えているため、「VM なし」と読み違えないようにする。
  - `datastores`: `at` の時点で、要素を持つデータストア（`valid_from <= at` かつ `valid_to` が空または `at` より後）。
  - `vms`: その時点で、上のデータストアを使う VM。時点の判定は、影響範囲の `_related_moids`（`services/inventory_impact.py:133`）と同じ条件（`valid_from <= at` かつ `valid_to` が空か `at` より後）で行う。絞る場合は、同じ時点の `vm_host` で、そのホストの VM だけにする。
  - 応答に、「どのホストがこのデバイスを見ているか」は含めない。それは E の後に分かる（2.5）。
- 対応手順: `services/diagnostics/procedures.py` の PDL の手順（57 行〜）に、この照会の結果を使う手順を足すのは F の作業とする。

### 2.5 LUN とパスの今の値と変化（PR E）

**読み方（1 つの読み取りの経路）:** `collectors/storage_paths.py` に、読み取りの関数を 2 つ置く。どちらも `property_spec` で要求を作る。PR B で、このモジュールにパスの一覧（`HOST_LIGHT_PATHS`・`HOST_FULL_PATHS`・`DATASTORE_PATHS`）と、full の正規化（`read_luns`。`multipathInfo.lun[]` と `scsiLun` を `LogicalUnit.lun` のキーで結ぶ）、値の形（`lun_value`）、要約（`fit_lun_value`）を置いた。道具が実機で確かめたものと、E が読むものを同じにするためである。要素の規則（2.2）は、B の結果を見てから C・E で置く。

- **軽い読み取り（light）:** ホストの `config.multipathState` だけを読む。パスの名前と状態の組だけを含む（1.1）。
- **全体の読み取り（full）:** ホスト 1 台の `config.storageDevice.scsiLun`・`config.storageDevice.multipathInfo`・`config.storageDevice.hostBusAdapter` を読む。`plugStoreTopology` と `scsiTopology` は読まない（大きく、この計画では使わない）。

**読み取りの載せ方（改訂 5。Issue #561・Issue #565 で入った仕組みとの突き合わせ）:**

- Issue #561・Issue #565 で、600 秒の同期の中に「追加の読み取り」（`HostStateRead`、`collectors/entity_state.py:635`）が入った。基本の観測の後に、接続中のホストごとに読み、結果（`HostReadOutcome`）を `apply_host_read`（同 675 行）で基本の観測に合わせる。並びと時間の取り分は `services/inventory.py:983` の `_host_reads` が決める。
- 本書の light は 300 秒ごと（決定 2）で、600 秒の同期より短い。したがって、light を追加の読み取りとして同期に載せることはできない。本書は、2.3 と同じく独立したジョブとする（今までの設計のまま）。`apply_host_read` は、基本の観測が接続中のホストでキーを持ち越しにしておく前提の関数なので、E は使わない。E の観測は、自分のキー（`storage.lun`・`storage.mount`）だけを持つ `EntityStateObservation` を作り、保存の関数に自分のキーの規則だけを渡す（7 章の 4）。
- 仕組みは次を使い回す。
  - **ページの読み取り:** `read_host_pages`（同 715 行）。light は 20 台ずつ（`SENSOR_PAGE_SIZE`）、full は `page_size=1` で 1 台ずつ読む。消えたホストの `ManagedObjectNotFound` の除外、失敗した要求の 1 台ずつの読み直し、続けて 3 台失敗したら打ち切る規則は、そのまま使える。PR B の道具も、この関数で 1 台ずつ読む。
  - **失敗したホストの後回し:** センサーと同じく、失敗したホスト（`HostReadOutcome.failed` に当たるもの）を、vCenter と読み取りの名前ごとに覚え（`services/inventory.py:108` の `_host_read_failures`）、次の回の full は健全なホストの後に、残りの時間の 1/4 以上（`HOST_READ_SUSPECT_SHARE`、`collectors/entity_state.py:959`）で 1 台ずつ読む。1 時間（`HOST_READ_SUSPECT_TTL`、`services/inventory.py:111`）で忘れる。今は `_read_order` などが `services/inventory.py` の内部の関数なので、E で共通の場所に出すか、同じ規則を E のジョブに置く（E の PR で決める）。
- **止められない呼び出し:** light も full も `RetrievePropertiesEx` で、ページの間でだけ止められる。full の 1 台分は 1 回の要求で、途中では止められない。応答が来ないときは、接続の時間切れ（`connect_vcenter` の `httpConnectionTimeout`、`collectors/connection.py:138-139`。道具と同期は `inventory_sync_timeout_seconds`、既定 300 秒を渡している）まで返らない。Issue #565 の `QueryDateTime` と違い、同期のスレッドとは別のジョブなので、止まっても巻き添えになるのはこのジョブの次の回だけである。停止の待ち（合計 75 秒）は増やさない。停止のときは新しい読み取りを始めず、実行中の 1 回は待たずに捨てる案を推す（2.3 の「スレッドと停止」に合わせた推測で、捨てたときに読み取りのスレッドがどう終わるかは E の PR で確かめる）。E のジョブに渡す接続の時間切れを、300 秒より短くするか（light の間隔を超えないようにするか）は、E の PR で決める。

**予定（1 つのジョブ）:** 間隔の既定は 8 章の 2 と 3 で決める。以下は推す案である。
1. light の間隔（既定 300 秒、設定 `storage_paths_interval_seconds`、下限 60）ごとに、接続しているすべてのホストに light を読む。同じ間隔で、データストアの `summary.accessible` と `host` を 1 つの要求で読み、ホストごとのマウントの状態（`storage.mount`）を記録する（2.9。改訂 5 の推す案で、8.2 の N1）。
2. 次のどれかに当たるホストだけ、full を 1 台ずつ読む。
   - light に、保存済みのパスの名前と違う名前が出た（パスの追加や削除）。
   - light で、そのホストのどれかのパスの状態が変わった（`operational` と `policy` を、パスの変化と同じ時点で読み直すため）。
   - PDL・APD のイベント（`definitions.py` の PDL と APD の種別）が、そのホストに届いた（8 章の 13）。
   - 最後の full が、full の間隔（既定 3600 秒、設定 `storage_paths_full_interval_seconds`）より前。
   - 初めてのホスト。
3. full は同時に 1 台だけ読む。1 回の応答の大きさは、そのホストの分だけになる。

**値（要素ごと、ホストごと）:** キー `storage.lun`、`moid` はホスト、要素は 2.2 の要素。値（JSON）は次の形にする。

```
{"lun_type": "disk", "operational": ["ok"], "policy": "VMW_PSP_FIXED",
 "paths": {"vmhba1:C0:T0:L0": {"state": "active", "adapter": "vmhba1"}},
 "counts": {"active": 1, "standby": 0, "dead": 0, "disabled": 0, "unknown": 0},
 "full_verified_at": "2026-12-08T01:00:00Z"}
```

- `adapter` は、full の読み取りで、`path.adapter` のキーの文字列の末尾（`key-vim.host.BlockHba-vmhba1` の `vmhba1`）から取る。パスの名前の形（1.1）には頼らない。リンクは解決しない（1.2）。`hostBusAdapter` は、アダプタの一覧の確認に使うだけにする。
- `state` は `pathState` を使う。`MultipathInfo.Path.state` と `isWorkingPath` は記録しない（B の道具で値が違わなければ、後で決める）。
- `counts` は、5 つの列挙の値（1.1）ごとに数える。列挙にない値は `other` に数える。
- `operational` は `operationalState` をそのまま入れる。`policy` を記録するかは 8 章の 6 で決める。
- `full_verified_at` は、`operational`・`policy`・`lun_type` を最後に full で確かめた時刻である。行の `verified_at` は light でも進むため、2 つの項目の新しさを分けて持つ。API は両方を返す。
- `transport`（WWN・IQN などの接続先の識別子）は保存しない。調査に必要な分は、デバイス ID と、パスの名前で足りる。これらを LLM や調査資料に渡す場合の扱いは、Issue #555・Issue #557 の計画で決める（9 章）。
- 値の大きさの上限は、Issue #564 の計画のキーごとの上限（`storage.lun` は 16 KB）に従う。保存の関数は、キーごとの上限（`StateKeyRule.max_value_bytes`）と要約の関数（`StateKeyRule.summarize`）を持つ（`services/entity_state.py:71-91`）。`storage.lun` の規則はまだ `ENTITY_STATE_RULES`（同 138 行）に無いので、E で足す。超えたら、次の順で小さくする（切り詰めない。7 章の 5）。要約の段は `collectors/storage_paths.py` の `fit_lun_value` に置いた。
  1. **要約 1:** `paths` を省き、`paths_omitted: true` と、パスの名前の一覧 `path_names`（並べ替えた配列）と `counts` を残す。パスごとの状態とアダプタは捨てるが、light が使う名前と要素の対応は残る。
  2. **要約 2:** 要約 1 でも上限を超えたら、`path_names` も省き、`path_names_omitted: true` と `counts` だけにする。ESXi の構成の上限は 1 LUN あたり 32 本とされ（未確認）、名前が UID の形で 200 バイトでも約 6.4 KB なので、要約 2 は通常は起きない見込みである。起きた件数は警告に残し、B の道具でも名前の長さの最大を測る（4.2 の 7）。

**パスの名前から要素への対応:** full の読み取りで、`multipathInfo.lun[]` の `path[].name` と、`lun`（`ScsiLun` のキー）から `scsiLun` の項目を引き、要素を決める。light の読み取りでは、保存済みの今の値の `paths` のキー、または要約 1 の `path_names` から、パスの名前と要素の対応を作る。アプリを再起動しても、全ホストの full を待たずに light を使える。

- **要約 1 の LUN の light:** パスごとの前の状態を持たないので、light の結果から `counts` を数え直し、前の `counts` と比べる。違えば、パスの群の変化の行（`counts` だけを持つ）を書き、full を要求する（状態の変化による full。2.5 の 2）。同じなら、full を要求しない。
- **未知の名前による full の要求:** light の名前が対応に無ければ full を要求する。ただし、full の直後に、light の名前のうち対応に無いもの（要約 2 の LUN のパスなど）の集合のハッシュと件数を、`inventory_storage_sync_states` の `paths_unmapped`（ホストごと、JSON）に記録する。次からの light は、対応に無い名前の集合が、この記録と同じなら full を要求しない。違うとき（パスの追加や名前の変化）だけ要求する。これで、対応を作れない LUN があっても、light のたびに full が走ることはない。
- 対応に無い名前のパスの状態の変化は、light では記録できない。full の間隔と、PDL・APD のイベントによる full（2.5 の 2）でだけ分かる。その件数を `paths_last_warning` に残し、API の収集の状態で返す。

**変化の記録:**
- 項目を 2 つの群に分け、群ごとに変化の行を書く（`kind = change`）。
  - **パスの群**（`paths`・`counts`）: light と full のどちらでも確かめる。`changed_after` は前の値の `verified_at`。
  - **全体の読み取りだけの群**（`operational`・`policy`・`lun_type`）: full でだけ確かめる。`changed_after` は前の値の `full_verified_at`。light の観測は、これらの項目を確かめずに `verified_at` を進めるので、`verified_at` を使うと、変化が起きえた区間の一部（前の full から直前の light まで）を誤って除いてしまうためである。
  - 1 回の full で両方の群が変わったら、`changed_after` が違うので、行を 2 件に分ける。`observed_at` は、どちらも今回の観測の時刻である。
- 変化の行の `old_value` と `new_value` には、その群の変わった項目だけを書く（Issue #564 の計画で、`storage.lun` のキーの規則として決める）。例: `old_value` = `{"paths": {"vmhba1:C0:T0:L0": "active"}, "counts": {...}}`、`new_value` = `{"paths": {"vmhba1:C0:T0:L0": "dead"}, "counts": {...}}`。
- `observed_at` は今回の観測の時刻（構成の記録と同じ意味）。
- 要素（LUN）が、接続しているホストの full の観測から消えたら、今の値の行を消し、`kind = removed` の行を書く（Issue #564 の計画の 3.5 の規則）。light だけの観測では、要素を消さない。

**ばたつきの扱い:** 上限としきい値は 8 章の 4 で決める。以下は推す案である。
- **1 回の観測の上限:** 変化の行は、1 回の観測で 1 ホストあたり最大 50 件とする。超えた分は、1 件の要約の行にする（`kind = summary`、要素は `{host_moid}/*`、`new_value` に `{"omitted": n}`）。
- **時間の方向の上限:** 1 つのパスが、ばたつきの窓（既定 1 時間）の中で 3 回以上変わったら、そのパスを「ばたつき中」にする。ばたつき中に入った時点で、`new_value` に `{"flapping": "start"}` を含む行を 1 件書く。ばたつき中の変化は行にせず、回数だけを数える。窓の間、変化が無くなったら、`{"flapping": "end", "changes": n}` の行を 1 件書いて、ばたつき中を抜ける。
- **1 時間あたりの上限:** 1 ホストあたり、1 時間に書く変化の行を最大 200 件とする。超えた分は、その時間の終わりに 1 件の要約の行にする。
- **数える値の置き場所:** パスごとの直近の変化の時刻（窓の中の分だけ）と、ばたつき中の回数は、`inventory_storage_sync_states` の `paths_flap_state`（ホストごと、JSON）に持つ。変化の表を検索しない。
- 2 回の観測で同じ状態が続いたときだけ確定する方法は、確定までの遅れと引き換えになる（8 章の 4）。
- light の間隔より短いばたつきは、観測では見えない。イベントに任せる。

**持ち越し:** 接続していないホストは、今の値と `verified_at` を変えない（構成の記録と同じ規則）。

**vCenter の入れ替わり:** `paths_instance_uuid` が変わったら、`storage.lun` のキーの今の値だけを消して、やり直す。ほかのキーの行は消さない（Issue #564 の計画の、保存の関数が対象にするのは自分のキーの集合に限る、という規則による）。

**有効フラグ:** 設定 `storage_paths_enabled` を持つ。既定は 8 章の 14 で決める。構成の読み取りのフラグ（`inventory_config_enabled`）とは独立にする。

**収集の状態:** `inventory_storage_sync_states` の `paths_instance_uuid`・`paths_first_success_at`・`paths_last_started_at`・`paths_last_success_at`・`paths_last_failure_at`・`paths_last_error`・`paths_last_warning`・`paths_last_warning_at`・`paths_full_read_at`（ホストごと、JSON）・`paths_flap_state`（ホストごと、JSON）・`paths_unmapped`（ホストごと、JSON。対応に無い名前の集合のハッシュと件数）を持つ。時刻の意味は、Issue #564 の計画の 4.1 と同じにする。`*_last_started_at` は最後に成功した観測の読み始めの時刻（成功のときだけ書く）、`*_last_success_at` はその観測の完了の時刻である。持ち越しを判定するときは、行の `verified_at`（読み始めの時刻）を `*_last_started_at` と比べ、`*_last_success_at` とは比べない（2.3 の `mapping_*` も同じ）。

**警告:** 1 回の観測で、比べた要素が 20 以上あり、半分以上が変わったら、`paths_last_warning` に残す（Issue #564 の計画の数え方と同じ）。ファブリックの障害では、要素で数えても警告が出る。これは意図した表示とし、文言を「ストレージのパスの状態が、比べた N 個の LUN のうち M 個で変わった」とする。

**スレッドと停止、模擬のモード:** 2.3 と同じである。ジョブ専用の読み取りの枠とロックを持ち、停止の待ちの合計を増やさない。`settings.mock_mode` では、模擬のホストに、共有の LUN 2 つ（パス 2 本ずつ）とローカルの LUN 1 つを返す。

**保持:** 変化の行の保持期間は、Issue #564 の計画の、キーの種類ごとの保持期間に従う（8 章の 11）。今の値は時刻では消さず、対象や要素が見えなくなったときと CASCADE で消す。

### 2.6 変化の見せ方（PR F）

- 構成の差分の欄とカードには出さない。構成の変更のイベントのカードは、パスの変化を扱えないため（1.3）。
- 新しい API: `GET /api/inventory/storage/path-changes?vcenter_id=…&host_moid=…&from=…&to=…`（viewer 以上）。変化の行を新しい順（`observed_at` の降順、同じ時刻は `id` の降順）に最大 200 件と総数で返す。`paths_first_success_at` より前の期間は、「記録を始めていない」と返す。
- タイムライン: `TimelineImpactSection` の中に、ホストで絞ったときだけ「ストレージのパスの変化」の区画を足す。最大 50 件とし、総数を出す。構成の差分の欄とは別の区画にする。要約の行とばたつきの行は、それと分かる文言で出す。
- 調査資料の出力には、F の後の別の作業として扱う。本書では含めない。

### 2.7 影響範囲マップへの LUN（PR G。決定 12 で範囲に含めた）

決定 12 により、影響範囲マップで LUN を見せる。ただし、2.1 で「LUN を関係の表（`inventory_relations`）と対象の表（`inventory_objects`）に入れる案は採らない」とした理由（同期で閉じられる、一意キーが `(vcenter_id, moid)`、関係のページの大きさを件数でしか抑えられない）は変わらない。そこで、**影響範囲の API が、独自の表 `inventory_datastore_devices`（2.3）から LUN を読んで、グループの 1 つとして返す**形にする。関係の表と対象の表には何も書かない。

**読み方（`services/inventory_impact.py` に足す）:**

- 今のグループは、`_GROUP_PATHS`（46〜67 行。データストアが起点の段は 38〜41 行の `_DATASTORE_GROUPS`）の関係の段（`RelationStep`）を `_related_moids`（133 行）でつないで、時点 `at` に開いていた関係の相手の moid を選び、`_read_group`（173 行）で `inventory_objects` と結んで名前を付ける。LUN は関係の段ではないので、`_read_group` とは別の関数（仮に `_read_lun_group`）にする。
- `_read_lun_group` は、起点からデータストアの moid の集合を選び、それを `inventory_datastore_devices` の、時点 `at` に開いていた行（`valid_from <= at` かつ `valid_to` が空か `at` より後。`_related_moids` と同じ条件）と結んで、要素（`device_element`）を重複なく返す。
  - データストアが起点: そのデータストアの moid だけ。
  - ホストが起点: `_related_moids(… , ("host_datastore", "parent"))` でデータストアを選ぶ。ローカルの LUN（要素が `{host_moid}/…`）は、そのホストで修飾されたものだけを返す（ほかのホストのローカルの LUN を混ぜない）。
  - VM が起点: `_related_moids(… , ("vm_datastore", "parent"))` でデータストアを選ぶ。
  - クラスタとネットワークが起点のときは、LUN のグループを返さない。
- 上限と並びは今のグループと同じ（`_LIMIT` = 200 件、総数は `count() over ()`）。並びは要素の文字列の順にする。
- `ImpactRelation` に `luns` を足す。バックエンドの Literal（`api/schemas/inventory.py:19`）、画面の zod（`frontend/src/api/schemas/inventory.ts:23`）、ラベル（`TimelineImpactSection.tsx:9-15`）を同じ PR で直す。

**変化の一覧:** `_read_changes`（223 行）は、起点に接する関係の開閉を、`union_all` で時刻の順に並べている。データストアが起点のときに、`inventory_datastore_devices` の行の開閉（`valid_from`・`valid_to`）を、種類 `datastore_lun` として同じ `union_all` に足す案を推す。対応の変化は、extent の追加と削除、データストアの作り直しのときだけで少ない見込みなので、関係の変化と同じ上限 200 件に入れる。ホストと VM が起点のときは、LUN の変化は足さない（データストアの変化として出る）。

**API・画面で決める必要があること（8.2 の G1〜G3）:**

- **G1 LUN の項目の形:** `InventoryImpactItem` は `InventoryTarget`（`moid`・`entity_type`・`name`）に `removed` を足した形で、`moid` は管理対象の moid を前提にしている。LUN は管理対象ではない。推す案は、`moid` に要素（デバイス ID、ローカルなら `{host_moid}/{デバイス ID}`）、`entity_type` に管理対象と重ならない値（例: `StorageDevice`）、`name` にデバイス ID を入れ、画面は対象の詳細へのリンクにしない、である。項目の型を分ける案（`device_id` の欄を持つ別の型）もある。
- **G2 記録の始まり:** 影響範囲の `recorded_since`（318〜322 行）は、関係の同期の最初の成功（と、イベントの保持期間の始まりの遅い方）で決まる。データストアの対応の記録の始まりは `mapping_first_success_at`（2.3）で、別の時刻である。推す案は、LUN のグループに、記録を始める前の時点かを示す欄（例: グループごとの `recorded_since`）を足し、対応の記録の前の時点では「LUN なし」と読み違えないようにする、である。
- **G3 変化の一覧の上限:** 上の推す案（同じ上限 200 件）で足りるかは、対応の変化の頻度による。変化の多い環境が分かったら、種類での絞り込みの引数を足す。

D の照会（デバイスからデータストアと VM）と G（データストア・ホスト・VM から LUN）は、向きが逆の読み方で、同じ表 `inventory_datastore_devices` を使う。

### 2.8 プラグイン API

- 本書では、プラグイン API（`packages/plugin-api`）を変えない。`PLUGIN_API_VERSION = 1` のままである（`packages/plugin-api/src/vcenter_event_assistant_plugin_api/__init__.py:31`）。
- 理由は Issue #564 の計画の 2.2 と同じである。`DataKind` は `event`・`metric`・`log` だけで、状態の種類を外部のプラグインに出す口はない（`__init__.py:32`）。状態を外部に出す必要が出たら、別の計画で扱う。

### 2.9 NFS のデータストア（改訂 5。決定 17）

**ここに書くのは設計の案である。** 型の定義（1.4）だけを根拠にしており、実機で値が入るかは 4.2 の 12〜14 で確かめる。結果で変わる箇所は 4.3 に書いた。

**LUN の代わりに何を要素にするか:** NFS には LUN もパスも無い。障害調査で知りたいのは「どのホストから、どのデータストアに届かなくなったか」と「同じ NFS サーバーを使うデータストアはどれか」である。そこで、次の 2 つを記録する。

| 記録 | キーと行 | 値の形（案） | 読む場所 |
|---|---|---|---|
| ホストごとのマウントの状態 | `storage.mount`。`moid` はホスト、要素はデータストアの moid | `{"datastore_type": "NFS41", "mounted": true, "accessible": false, "inaccessible_reason": "AllPathsDown_Start", "access_mode": "readWrite", "mount_failed_reason": null, "vmknic_active": true}` | `Datastore.host[].mountInfo`（1.4） |
| データストアの接続先 | `storage.nfs`。`moid` はデータストア、要素なし（空文字） | `{"type": "NFS41", "security_type": "SEC_KRB5", "protocol_endpoint": false, "remote_host_names_count": 2}` ＋ N3 で決める接続先の項目 | `Datastore.info.nas`（1.4） |

- **パスに当たるもの:** ホスト × データストアのマウントを、パスに当たるものとして扱う。VMFS の「LUN のパスが切れた」に当たるのが、NFS では「そのホストのマウントが `accessible = false` になった」である。NFS 4.1 の複数のサーバーのアドレス（`remoteHostNames`、セッションのトランキング）は、アドレスごとの状態が型に無い（1.4）。したがって、アドレスごとの到達は記録できない。数（`remote_host_names_count`）だけを持つ。
- **`storage.mount` は VMFS にも当てはめる:** `MountInfo` は種類によらない型で、`inaccessibleReason` に `PermanentDeviceLoss` と APD がある（1.4）。VMFS のデータストアでも、ホストごとの到達と理由を、LUN のパスとは別の見え方（vCenter のデータストアの見え方）で記録できる。行の数はホスト × マウントの数で、`storage.lun` より少ない見込みである。`datastore_type` は、画面と照会で NFS と VMFS を分けるために持つ。
- **比べ方:** `storage.mount` は値の全体を比べる。`numTcpConnections`（TCP の接続の数）は、平常時にも変わる見込みのため、値に入れない案を推す（8.2 の N2）。入れる場合も、保存の規則の `hash_fields`（比べる項目だけからハッシュを作る）と `refresh_value`（比べない項目を変化の行を作らずに新しくする）で、比べずに今の値だけを持てる（`services/entity_state.py:71-91`。センサーの読み値と同じ使い方）。`vmknicName` は環境の名前（VMkernel のポートの名前）なので保存しない。`vmknic_active` だけを持つ。
- **読む間隔とジョブ:** `storage.mount` は、E のジョブが light と同じ間隔（300 秒）で、Datastore の `summary.accessible` と `host` を 1 つの要求で読んで記録する案を推す（8.2 の N1）。データストアの数を D とすると、応答はマウントの数（D × 平均のホストの数）に比例し、`host` の 1 件は数百バイトの見込みである（測っていない。4.2 の 8 と 13 で測る）。`storage.nfs` は、C のジョブがデータストアの対応と同じ読み取り（3600 秒、2.3）で記録する。
- **持ち越しと消え方:** データストアの読み取りが失敗したら、`storage.mount`・`storage.nfs` の行は持ち越す（閉じない）。`Datastore.host` からマウントが消えたら（データストアをホストから外した）、`storage.mount` の要素を消し、`kind = removed` の行を書く（Issue #564 の 3.5）。ホストが接続していないときは、そのホストの `storage.mount` は持ち越す（vCenter の見え方が古い可能性があるため）。
- **値の上限:** `storage.mount` と `storage.nfs` の値は小さいので、既定の上限（1,024 バイト）に収まる見込みで、要約は要らない。N3 で接続先を保存する場合、`remotePath` の長さは測っていないので、4.2 の 12 で最大の長さを測る。

**PDL・APD との関係:**

- NFS には SCSI の PDL は無い。D の照会（デバイス ID からデータストアと VM）は、NFS には当てはまらない。
- NFS の障害は、データストアを起点にたどる。データストアからホストと VM へは、今の影響範囲（`_DATASTORE_GROUPS`、1.4）でたどれる。`storage.mount` の変化（どのホストで、いつ `accessible` が偽になったか）を、タイムラインの区画（F）に出す。
- NFS の切断のイベント（`esx.problem.vmfs.nfs.server.disconnect` など）が、本文にデータストアやサーバーの名前を持つかは確かめていない（11 章）。NFS の APD（ESXi が NFS にも APD の扱いを持つこと）と、`inaccessibleReason = AllPathsDown_*` が NFS のマウントで出るかも確かめていない。
- 同じ NFS サーバーを使うデータストアをまとめる（サーバーの障害の影響範囲）には、接続先（`remoteHost`）が要る。保存しない場合は、この見せ方はできない（8.2 の N3）。

**範囲に入れないもの:** NFS のデータストアの影響範囲マップの LUN の欄（2.7）には何も出さない（NFS には LUN が無い）。NFS サーバーを影響範囲のグループにすることは、N3 の決定の後に別に考える（9 章）。

## 3. 読み取りの量と間隔

### 3.1 見積もり（未測定）

LUN の数を L、ホストの数を H、LUN ごとのパスの数を P とする。値の範囲は、JSON の大きさ（1.2）と、esxcli の 1 本 800 バイト（`catalog.py:222`）から取った。

| 読み取り | 1 ホストの応答 | H = 100、L = 1,000、P = 4 のとき |
|---|---|---|
| light（`multipathState`） | パス 1 本あたり数十バイト（XML で約 80 バイトと仮定。名前が UID の形なら約 200 バイト） | 1 ホスト約 0.3〜0.8 MB、全体で 1 周約 30〜80 MB |
| full（`scsiLun`・`multipathInfo`・`hostBusAdapter`） | L × 約 1.6 KB ＋ L × P × 0.3〜0.8 KB | 1 ホスト約 3〜5 MB（XML はこれより大きい）。全ホストを毎周読むと約 300〜500 MB |

- full を全ホストに毎周読む案は採らない。2.5 のとおり、full は変化があったホストと、full の間隔を過ぎたホストだけを、1 台ずつ読む（既定 3600 秒なら、100 台で約 36 秒ごとに 1 台）。
- ファブリックの障害では、多くのホストで同時に full の条件が成り立つ。full は 1 台ずつ順に読むため、全ホストの `operational` がそろうまで、最長で（H × 1 台の時間）かかる。この間も light の変化は記録する。
- light が常に使えるなら、全体の量は 1 周数十 MB に収まる見込みである。ただし、`multipathState` が実機で値を返すかが前提になる（8 章の 1）。
- 応答は 1 台ずつ処理し、ピークの記憶量は 1 台分の応答に抑える。

### 3.2 読み取りの代替

`WaitForUpdatesEx`（変化したプロパティだけを受け取る方式）は、量を大きく減らせる可能性がある。しかし、本書では採らない。実機で、変化の通知が LUN のパスの状態に対して出るかを確かめていないためである。B の道具に確かめる項目として含め、採るかは B の結果を見て決める（8 章の 1）。

### 3.3 保存の量

- 今の値: 要素（LUN）ごと・ホストごとに 1 行。L = 1,000、H = 100 なら、最大 10 万行（LUN が全ホストで共有されていれば、要素は vCenter あたり約 1,000 個で、行はホストごとに 1 行）。
- 1 行の値は、パス数に比例する。P = 4 なら約 0.5 KB と見積もる。
- 変化の行は、変わった LUN の数に比例する。1 回の観測の上限（ホストごと 50 件）、ばたつきの扱い、1 時間あたりの上限（ホストごと 200 件）で抑える。ホスト 100 台が 30 日ばたつき続けても、最大で約 100 × 200 × 24 × 30 = 1,440 万行が上限になる（既定の場合）。

## 4. 確かめ方と道具（PR B）

### 4.1 道具

`scripts/probe_storage_paths.py` を足した（PR B）。既存の `scripts/probe_entity_state.py`・`scripts/probe_inventory_config.py` と同じ形にした。登録済みの vCenter の名前を引数に取り、本体の DB から接続情報を読み（`scripts/_probe_vcenter.py` の `_find_vcenter` と `connect`。`bind_settings` を呼ぶ）、読み取りだけを行う。DB にも vCenter にも書き込まない。

**実行するのは Claude である（決定 18）。** Claude が、アプリのコードの経路（上の関数、`read_host_pages`、`read_overview`）で検証用の vCenter に直接つないで流す。接続先は、登録済みの vCenter の名前から読む。vCenter Lookup Bridge は使わない（`no-vlb-dependency` の方針）。

```
uv run python scripts/probe_storage_paths.py <vCenter 名> [--once] [--show-ids] [--reads N] [--interval-seconds S]
```

- 既定では 300 秒おきに 3 回読む（約 10 分）。`--once` は 1 回だけ読み、差を比べない。`--reads` は 2 以上、`--interval-seconds` は 0 以上。
- 最初にパスを 1 つずつ確かめる。ホストのパスは接続中の 1 台（moid の順で最初）で、Datastore のパスは全件で読む。`InvalidProperty`・`InvalidType` で拒まれたパスは、`path <型> <パス> <例外の型>` を出して外し、残りで続ける。それ以外の例外（権限など）は止める。読めるパスが 1 つも無ければ止める。
- ホストは接続中のものを 1 台ずつ（`read_host_pages` の `page_size=1`）、light と full を別の要求で読み、要求ごとの時間と、応答を JSON にした大きさを測る。応答は 1 台ずつ集計し、集計の小さな値だけを残す。
- 4.2 の 11（`WaitForUpdatesEx`）は実装していない。

道具の出力には、デバイス ID（`naa.*`）、ホストの名前、moid、データストアの名前、パスの名前、NFS のリモートのホスト名とパス、WWN、IQN は出さない。出すのは、件数、値の種類（列挙の値）、接頭辞（`naa.` など）、大きさ、時間、例外の型だけにする。列挙に無い値は `other` に数える。`--show-ids` を付けたときだけ、デバイス ID（`canonicalName` と、一致しなかった extent の `diskName`。`device_ids.DEVICE_ID_PATTERN` に合う値だけ）を出す（8 章の 16）。

### 4.2 確かめる項目

道具は、各項目を `readN …` の行で出す（N は何回目の読み取りか）。項目と出力の行の対応は、道具のテスト（`tests/test_probe_storage_paths.py`）の期待値を正とする。

1. **受け付け:** `config.multipathState`・`config.storageDevice.scsiLun`・`config.storageDevice.multipathInfo`・`config.storageDevice.hostBusAdapter`・Datastore の `info`・`host`・`summary.accessible`・`summary.type` が、`InvalidProperty` で拒まれないか。拒まれたときの例外の型。
2. **欠けた値:** パスごとに、`propSet` にあった件数、`missingSet` に入った件数、どちらにも無かった件数。空の配列で返るか、`propSet` から消えるか。
3. **値の種類:** `pathState` の実際の値（1.1 の列挙と比べ、列挙に無い値があるか）。`operationalState` の値。`lunType` の値。
4. **共有とローカル:** `localDisk` の真偽と None の件数、`canonicalName` の有無と接頭辞の件数。`VmfsVolume.local` の真偽と None の件数。`local` が真のデータストアの、マウントしているホストの台数。`localDisk` と `local` が同じ LUN で一致する件数。
5. **対応:** `info.vmfs.extent[].diskName` が、同じホストの `canonicalName` と一致する件数。一致しない場合は、形の違い（区画の番号の有無など）の件数。
6. **light と full の一致:** `multipathState` のパスの名前の集合が、`multipathInfo` のパスの名前の集合と一致するか。
7. **パスの名前の形:** `vmhba…:C…:T…:L…` の形の件数と、それ以外（UID の形など）の件数。名前の長さの最大と中央値。
8. **大きさと時間:** 各読み取りの応答を JSON にした長さ（SOAP の大きさとは違う。SOAP の大きさは、通信の計測で別に測る）と、時間。1 回の読み取りごとに、ホストの間の最小・中央値・最大・合計を出し、`--reads` の回数（既定 3）だけ繰り返して回ごとの値を比べる（改訂 5 で、ホストごとに 5 回読む案から変えた。1 台に続けて 5 回の full を送らないため）。LUN ごとの値（2.5 の形）の JSON の大きさの分布と、要約の段（`fit_lun_value`）ごとの件数。
9. **変化の確かめ:** light の間隔を空けて 2 回以上読み、パスの状態が変わった件数と、変わり方（`active->dead` など、列挙の値だけ）。LUN の `operational`、データストアの `summary.accessible`、マウントの `accessible` が変わった件数（ばたつきの見込みを得るため）。
10. **データストアの読み取り:** `info` を読んだ Datastore の件数、VMFS と NFS などの内訳（`summary.type` と `info` の型）。`summary.accessible` が偽のデータストアの件数と、そのときに `info.vmfs` があったか。
11. **`WaitForUpdatesEx`:** パスの状態のプロパティで、更新の通知が出るか。**道具には入れておらず、確かめていない。** パスを 1 本止められる環境で、別に確かめる。止められなければ未確認のままにする（3.2 のとおり、本書は採らない）。
12. **NFS の接続先（改訂 5）:** `info` が `NasDatastoreInfo` の件数と、`nas` の有無。`nas.type`（`NFS`・`NFS41`）、`remoteHostNames` の数（0・1・2・3 以上）、`securityType`、`protocolEndpoint` の内訳。サーバーの数と、1 つのサーバーを使うデータストアの最大の数（サーバーの名前は出さない）。（未実装: `remotePath` の長さの最大。N3 で保存すると決めたら道具に足す。）
13. **マウントの状態（改訂 5）:** VMFS と NFS ごとに、`mounted`・`accessible`・`inaccessibleReason` の組の件数、`accessMode`・`mountFailedReason` の組の件数、`vmknicName` の有無と `vmknicActive` の組の件数（NFS）、`numTcpConnections` の分布と値の無い件数。`summary.accessible` が偽のデータストアで、マウントの `accessible` も偽の件数。
14. **`Datastore.host` の大きさ（改訂 5）:** データストアの読み取り全体の時間と大きさ（`readN datastores seconds=… bytes=…`）。300 秒ごとに読んでよい量かを、2.9 の N1 の判断に使う。

### 4.3 結果で決める分岐

| 確かめた結果 | 決めること |
|---|---|
| `multipathState` が値を返す | light を使う（2.5） |
| `multipathState` が null か、拒まれる | 8 章の 1 の選択肢から選び直す |
| パスの名前が UID の形で長い | light の見積もりを直す。値の大きさの上限（16 KB）に収まるかを、4.2 の 8 で確かめる |
| `diskName` が `canonicalName` と一致する | 2.3 の対応を、そのまま使う |
| `diskName` が一致しない | 形の違いの規則を決める（例: 末尾の区画の番号を除く）。規則は C の PR で単体テストにする |
| `pathState` に列挙に無い値がある | 値の列挙を広げる。未知の値は `other` に数える |
| `localDisk` や `local` が返らない | 2.2 の接頭辞による代わりの規則を使う |
| `localDisk` と `local` が食い違う | 2.2 の規則を見直す（どちらを優先するか） |
| `info` が拒まれる | Datastore の種類（`summary.type`）を読んで、VMFS の対象を絞る 2 段の読み取りにする |
| 届かないデータストアで `info.vmfs` が欠ける | 2.3 の持ち越しの規則のとおり（閉じない） |
| NFS のデータストアで `info.nas` が欠ける、または `NasDatastoreInfo` 以外で返る | `summary.type`（`NFS`・`NFS41`）で NFS と判定し、`storage.nfs` は持ち越す（2.9） |
| `MountInfo.accessible`・`inaccessibleReason` が返らない（古い版など） | `storage.mount` は `mounted` とデータストアの `summary.accessible` だけで記録し、理由は `null` にする |
| `vmknicActive`・`numTcpConnections` が返らない | 値の項目を `null` にする（v8_0_1_0 より古い ESXi の見込み。1.4） |
| `numTcpConnections` が読みのたびに変わる | 2.9 の推す案のとおり値に入れない（N2）。変わらなければ、入れるかを改めて決める |
| `Datastore.host` の読み取りが大きい（300 秒ごとに読むと light と同じ桁を超える） | `storage.mount` を C のジョブの間隔（3600 秒）に移す（N1 の別の案） |

## 5. PR の分け方と順序

| PR | 内容 | 目安の行数 | 依存 |
|---|---|---|---|
| A | 本書 | 本書だけ | なし |
| B | 実機の確認の道具（4 章。NFS とマウントの項目を含む）、共有のモジュール `collectors/storage_paths.py`（パスの一覧と full の正規化）、単体テスト | 1,300〜1,500（道具とテストが大きくなった） | A |
| C | データストアと LUN の対応（2.3）と NFS の接続先（`storage.nfs`、2.9）: 読み取り、表、収集の状態、保持、模擬のモード、停止、テスト、マイグレーション | 650〜750 | B の結果（`diskName` と要素の規則）、N3 の決定 |
| D | PDL の照会の API（2.4）、テスト、利用者ガイドの一文 | 350〜450 | C |
| E | 軽い読み取りと全体の読み取り（2.5）、ホストごとのマウントの状態（`storage.mount`、2.9）、変化の記録、ばたつきの扱い、模擬のモード、停止、テスト。Issue #564 の表を使う | 700〜800 | B の結果、N1・N2 の決定（Issue #564 の PR C は PR #600 でマージ済み） |
| F | 変化の一覧の API（2.6。マウントの変化を含む）、タイムラインの区画、画面、利用者ガイド、画面写真 | 450〜550 | E |
| G | 影響範囲マップへの LUN（2.7）: 影響範囲の API が `inventory_datastore_devices` から LUN のグループと変化を返す、`ImpactRelation` の `luns`、画面、テスト | 400〜500 | C、G1〜G3 の決定 |

- B を最初にするのは、実機の値の形で C 以降の規則が変わるためである。
- C は、Issue #564 の決定を待たずに進められる。D と G は C の後に進められる（D と G は互いに依存しない）。D で、PDL の受け入れ条件（デバイスからデータストアと VM まで）を、E より先に満たせる。
- E は、Issue #564 の保存の関数（PR #600 でマージ済み）だけを使う。Issue #564 の読み取りの配線（Issue #564 の PR D）には依存しない。`storage.lun`・`storage.mount` の規則は E で `ENTITY_STATE_RULES` とは別の規則の集合として足し、`storage.nfs` の規則は C で足す（7 章の 11）。

### 各 PR のテスト

- **B:** 道具の出力に、デバイス ID・名前・moid・NFS のリモートのホスト名とパス・WWN・IQN が含まれないこと（`--show-ids` を付けたときはデバイス ID だけ）。出力の件数と分布を、フィクスチャで確かめる。`serialize_retrieve_call`（`tests/collectors/conftest.py:45`）で、道具の要求が直列化でき、`pathSet` が list であること、ホストのパスを読む要求のホストが 1 台であることを確かめる（PR #399 の注意）。拒まれたパスがあっても残りを読むこと、ほかの例外では止まること。共有のモジュールの単体テスト（`tests/collectors/test_storage_paths.py`）で、full の正規化、値の形、要約の 2 段を確かめる。
- **C:**
  - `diskName` の規則（一致、区画の番号の付いた形、空）。
  - 要素の決め方（共有、`local` が真でホスト 1 台、`local` が真でホストが 1 台でない、`local` が None で接頭辞による判定、`cdrom` の除外、小文字にそろえる）。ホストの読み取りの規則と同じ要素が出ること（E と共通のフィクスチャ）。
  - 開いた行と閉じた行（観測に無いものだけ閉じる。関係の表には書かない）。
  - 読み取りの失敗、`summary.accessible` が偽、`info.vmfs` が無い場合の持ち越し（閉じない）。
  - `instance_uuid` が変わったら、やり直す。
  - 要求の直列化、`pathSet` が list であること。
  - 模擬のモードで、模擬の対応が入ること。停止の後に、新しい読み取りを始めないこと。
  - vcsim では、データストアの対応は、読み取りが通ることだけを確かめる（対応は確かめられない、1.2）。
  - PostgreSQL の名前には `postgres` を入れ、新しいテストのファイルを `.github/workflows/ci.yml` の該当の手順に載せる（`tests/test_ci_postgres_local.py` が載せ忘れを確かめる）。
- **D:** 時点の判定（`at` の前後、`valid_to` の境界）、`datastore_status` と `vm_status` の組み合わせ（データストアは `ok` で VM は `not_recorded` の場合を含む）、`unknown_device`、ローカルの形のデバイス ID と `host_moid` からの要素の組み立て、`naa.` の接頭辞でも `local` が真で修飾つきで保存された対応を `host_moid` つきで引けること、同じ対応を `host_moid` なしで引くと `host_required` になること、`host_moid` による VM の絞り込み、デバイス ID の大文字と小文字の違い、権限（`tests/test_route_policy.py` の書き方）。
- **E:**
  - light と full の対応（保存済みの `paths` のキーから名前と要素を引く。未知の名前で full を要求する）。
  - 16 KB を超えた LUN が要約 1 になり、`path_names` から対応を作れること。状態が変わらなければ、light を何回読んでも full を要求しないこと。light で `counts` が変わったら、変化の行を書いて full を要求すること。
  - 要約 2 の LUN（対応を作れない名前がある）を持つホストで、full の後の light が full を要求しないこと。対応に無い名前の集合が変わったときだけ、full を要求すること。
  - パスの状態の変化で full を要求し、`full_verified_at` が進むこと。light だけでは `full_verified_at` が進まないこと。
  - `adapter` を `path.adapter` のキーの文字列の末尾から取ること。
  - 変化の行（変わった項目だけを持つ、`changed_after` と `observed_at` の関係）。
  - full → light → light → full の順で、2 回目の full で `operational` だけが変わったとき、変化の行の `changed_after` が直前の light の `verified_at` ではなく、1 回目の full の `full_verified_at` になること。
  - 1 回の full でパスと `operational` が両方変わったとき、行が 2 件に分かれ、パスの行は前の `verified_at`、`operational` の行は前の `full_verified_at` を `changed_after` に持つこと。
  - 1 回の観測の上限（50 件を超えると `summary` の行になる）、ばたつき中の開始と終了の行、1 時間あたりの上限。
  - 接続していないホストの持ち越し。light だけの観測で要素を消さないこと。
  - `paths_instance_uuid` が変わったら、`storage.lun` の行だけが消え、ほかのキーの行は残ること。
  - 値の大きさの上限を超えたら、`paths` を省いた要約に置き換わること（切り詰めない）。
  - 要素の長さ（512 文字）。
  - 時刻の意味（構成の記録と同じ）。
  - 模擬のモードと停止。
  - 収集の失敗の型を足す場合は、`tests/test_collection_error_records.py` と、画面の `frontend/src/utils/collectionErrorMessage.ts` の文言を同じ PR で直す。
- **C（NFS）:** `NasDatastoreInfo` から `storage.nfs` を作ること、`nas` が無いときと読み取りの失敗の持ち越し、`userName` と `vmknicName` を保存しないこと、N3 の決定に従った接続先の項目。
- **E（マウント）:** `storage.mount` の要素がデータストアの moid であること、マウントが消えたら `removed` の行を書くこと、データストアの読み取りの失敗と接続していないホストの持ち越し、`numTcpConnections` が変わっても変化の行を書かないこと（N2 の推す案の場合）。
- **G:** 起点ごと（データストア・ホスト・VM、クラスタとネットワークは LUN のグループなし）の LUN のグループ、時点の境界（`valid_from`・`valid_to`）、ホストが起点のときにほかのホストのローカルの LUN を混ぜないこと、上限と総数、`datastore_lun` の変化、記録を始める前の時点の扱い（G2）、画面のラベルと zod。
- **F:** API の応答（新しい順、上限と総数）、`paths_first_success_at` より前の期間の扱い、タイムラインの区画が構成の差分の欄と混ざらないこと、要約の行とばたつきの行の表示、画面の確かめ（`docs/development/frontend.md`）。

## 6. 負荷の測り方

- 道具（B）で、ホストごとに light と full の時間と大きさを測る。
- 本番の light と full は、1 周の時間を記録する（`paths_last_success_at` の差）。1 周が、light の間隔の半分を超えたら、間隔を延ばすか、full の頻度を下げる。
- メモリは、full の 1 台分の応答が、ホストの数に関係なく一定に収まることを、テストで確かめる（同時に読むのは 1 台だけ）。
- 大きな環境（LUN 1,000 以上）の測定は、検証環境が無いため、実機の 1 台の値からの外挿とする。外挿の結果は、見積もりとして明記する（8 章の 9）。

## 7. Issue #564 の計画に求めること（突き合わせの結果）

本書の PR E が使う表について、Issue #564 の計画（`docs/plans/2026-12-08-entity-state.md`）の改訂 2 に、次を入れた。両方の計画書で同じ内容になっていることを、改訂 2 の時点で突き合わせた。

| 項目 | 決めたこと | Issue #564 の計画の場所 |
|---|---|---|
| 1. 要素の列 | `element`（512 文字）。一意キーは `(vcenter_id, moid, key, element)`。Issue #562 の要素は本書の 2.2 の規則（ホストの修飾つき、要約は `{host_moid}/*`）。512 文字を超える値は SHA-256 の先頭 32 文字 | 3.5、4.1 |
| 2. キーごとの規則 | キーごとに、履歴を残すか、比べ方、持ち越し、値の上限、変化の行に書く内容、保持期間を決める | 3.5 |
| 3. 要素の消え方 | 対象が見えていて要素が消えたら、今の値の行を消し、`kind = removed` の行を書く。Issue #562 では、full の観測でだけ要素を消す（本書の 2.5） | 3.5 |
| 4. 消す処理の範囲 | 保存の関数は、呼び出し元のジョブが書くキーの集合だけを対象にする。再設定（`instance_uuid`）、要素の消去、対象の消去のすべてに当てはまる | 3.4、3.5、4.1 |
| 5. 値の上限 | キーごとに決める。既定は 1,024 バイト、`storage.lun` は 16 KB。今の値は切り詰めず、キーごとの要約に置き換える。切り詰めるのは変化の行の Text だけ | 3.5、2.3 の 15 |
| 6. 変化の行の形 | キーごとに、変化の行に書く内容を決めてよい。`storage.lun` は変わった項目だけ。一部の項目を少ない頻度でしか確かめないキーでは、その項目の `changed_after` を、その項目を最後に確かめた時刻にする（`storage.lun` の全体の読み取りだけの群は `full_verified_at`。群ごとに行を分ける） | 3.4、3.5 |
| 7. 要約とばたつき | `kind` に `summary` を加える。ばたつきの印は値の JSON の中に入れる（列は足さない） | 4.1 |
| 8. 収集の状態 | `inventory_sync_states` の `state_*` は VM とホストのジョブ専用。Issue #562 は独自の表 `inventory_storage_sync_states` を使う | 4.1、4.3 |
| 9. 警告の判定 | キーごとに、比べた行（`storage.lun` では要素）に対する割合で数える。ストレージの障害では警告が出るが、意図した表示とする | 2.3 の 12、4.3 |
| 10. 保持期間 | キーの種類ごとに保持期間を設定できるかは、Issue #564 の 2.3 の 17 で利用者が決める。決まるまでは、`storage.lun` も `inventory_state_retention_days` に従う | 2.3 の 17、4.2 |
| 11. 規則の置き場所（改訂 5、41b10412 で確かめた） | Issue #564 の保存の関数 `apply_entity_states`（`services/entity_state.py:339`）は、規則の集合（`rules`）を引数に取り、その集合のキーの行だけを対象にする（同 353 行）。今の `ENTITY_STATE_RULES`（同 138 行）には `storage.*` の規則は無く、モジュールの説明（6 行）も `storage.lun` の行に触れないと書いている。したがって、E は `storage.lun`・`storage.mount` の規則の集合を、C は `storage.nfs` の規則を自分で持ち、`ENTITY_STATE_RULES` には足さない（VM とホストのジョブが Issue #562 のキーを消さないため）。Issue #564 の計画の変更は要らない | 本書の 2.5・2.9 |

## 8. 利用者に決めてもらうこと

| 論点 | 選択肢 | 推す案 |
|---|---|---|
| 1. パスの状態の読み取り方 | `multipathState`（light）を間隔ごとに読み、変化があったホストだけ full を読む ／ full を全ホストに間隔ごとに読む ／ full を長い間隔で読み、パスの変化は `WaitForUpdatesEx` で受ける | `multipathState` が実機で値を返すときは light。返らないときは B の結果（量と `WaitForUpdatesEx` の通知）で選び直す |
| 2. light の間隔 | 300 秒（設定 `storage_paths_interval_seconds`、下限 60） ／ 600 秒（インベントリの同期と同じ） ／ 別の値 | 300 秒。量が見積もりより大きければ延ばす（6 章） |
| 3. full とデータストアの対応の間隔 | full: 3600 秒（`storage_paths_full_interval_seconds`）、対応: 3600 秒（`storage_mapping_interval_seconds`、下限 300） ／ 別の値 | どちらも 3600 秒。full は、変化・イベント・新しい名前のときにも読む（2.5） |
| 4. ばたつきの抑え方 | (a) 即時に記録し、1 回の観測の上限（1 ホスト 50 件）、ばたつき中の開始と終了だけの記録（1 時間に 3 回でばたつき中）、1 時間あたりの上限（1 ホスト 200 件）で抑える ／ (b) 2 回の観測で同じ状態が続いたときだけ確定する ／ 上限としきい値を別の値にする | (a)。確定の遅れ（最長で light の間隔 1 回分）を避けるため |
| 5. ローカルのデバイス（`mpx.*`・`t10.*`・`localDisk`）と `cdrom` | ホストの修飾つきで記録する ／ 記録しない | ホストの修飾つきで記録する（障害調査でローカルの VMFS も見たい場合がある）。`cdrom` は記録しない |
| 6. マルチパスのポリシー | LUN の項目として記録する ／ 記録しない | 記録する（LUN ごとの 1 項目で小さい。構成の差分としては扱わない） |
| 7. PDL の照会の VM の絞り方 | `host_moid` を渡したら、そのホストの VM に絞る（省いたらデータストアのすべての VM） ／ 常にデータストアのすべての VM を返す | 渡したら絞る。PDL はホストごとの事象のため |
| 8. APD に対象を付けるか | APD のパターンに `subject="device"` を付ける ／ 付けない（APD のデバイスは、パスの変化の一覧から探す） | 付けない。APD の本文にデバイス ID が入るかは未確認（11 章）。TSF-13 と合わせて決める |
| 9. 大きな環境の受け入れ条件（「LUN 1,000 超」） | 検証環境を用意する ／ 実機 1 台の値からの外挿で受け入れとする | 外挿で受け入れとし、外挿の前提を計画書に書く |
| 10. 保存先（Issue #564） | 案 B（新しい表 2 つ、要素の列を足す） ／ 案 A（構成の記録の表に種類を足す） | 案 B。案 A は、構成の差分の欄への混入（1.3）と、警告の誤判定のため採らない |
| 11. 保持期間（変化の行とデータストアの対応） | 30 日 ／ 別の値。変化の行は、Issue #564 の 2.3 の 17 の決定（キーごとに分けるか）に従う | どちらも 30 日。ただし、VM までたどれるのは関係の保持期間（既定 7 日）の内だけである（2.4） |
| 12. LUN を影響範囲マップの関係に入れるか（PR G） | 入れる（画面・API・変化の一覧の変更を伴う） ／ 入れない（D の照会だけ） | 入れない。TSF-13 が必要としたときに G を検討する |
| 13. イベントで full を読み直すか | PDL・APD のイベントが届いたホストの full を、すぐに読む ／ 読み直さない（間隔だけ） ／ パスの冗長性のイベントでも読む | PDL・APD のイベントで読む。冗長性のイベントは、種別の名前を実機で確かめてから加える（11 章） |
| 14. 有効フラグと既定値 | `storage_mapping_enabled` と `storage_paths_enabled` を、既定で有効にする ／ 既定で無効にし、利用者が有効にする ／ 対応だけ既定で有効にする | 対応（`storage_mapping_enabled`）は既定で有効（1 時間に 1 回で軽い）。パス（`storage_paths_enabled`）は、B の結果で量が見積もりに収まれば既定で有効、収まらなければ既定で無効 |
| 15. PDL の照会の画面 | 照会 API だけ ／ タイムラインの PDL のカードから開く | API だけを先に作る（PR D）。画面は F で扱う |
| 16. 道具の出力のデバイス ID | 出さない ／ `--show-ids` で出せる | 既定で出さず、`--show-ids` を付けたときだけ出す |
| 17. 対象のデータストア | VMFS だけ ／ NFS などを含む | VMFS だけ（Issue #562 のとおり） |
| 18. 道具の実行 | 利用者が実行し、出力を貼る ／ 別の方法 | 利用者が実行する。Claude は実機に接続しない（構成の記録の計画書と同じ方針） |

### 8.1 決まったこと（2026-12-08、利用者の決定）

上の 18 の論点は、次のとおり決まった。**12・17・18 は、推す案と違う決定である。** 改訂 5（2026-12-09）で、この 3 つを本文に反映した（12 は 2.7・5 章、17 は 1.4・2.9・4.2 の 12〜14・9 章、18 は 4.1）。反映で新しく出た論点は 8.2 にまとめた。

| 論点 | 決定 |
|---|---|
| 1 読み取り方 | `multipathState`（light）を間隔ごとに読み、変化があったホストだけ full を読む。実機で値が返らないときは B の結果で選び直す |
| 2 light の間隔 | 300 秒 |
| 3 full と対応の間隔 | どちらも 3600 秒 |
| 4 ばたつき | (a) 即時に記録し、上限で抑える |
| 5 ローカルのデバイス | ホストの修飾つきで記録する。`cdrom` は記録しない |
| 6 マルチパスのポリシー | 記録する |
| 7 PDL の照会の VM | `host_moid` を渡したら、そのホストの VM に絞る |
| 8 APD の対象 | 今回は付けない（Issue #573 と合わせて決める） |
| 9 大きな環境の受け入れ条件 | 実機 1 台の値からの外挿で受け入れとし、前提を計画書に書く |
| 10 保存先 | 案 B（Issue #564 の決定と同じ） |
| 11 保持期間 | 変化の行もデータストアの対応も 30 日（変化の行は `inventory_state_retention_days` の 1 つで消す） |
| 12 影響範囲マップ | **LUN を影響範囲マップの関係に入れる**（推す案は「入れない」）。PR G を範囲に含める。画面・API・変化の一覧の変更を伴う |
| 13 イベントでの読み直し | PDL・APD のイベントが届いたホストの full を読む。冗長性のイベントは、種別の名前を実機で確かめてから加える |
| 14 有効フラグの既定 | 対応は既定で有効。パスは、B の結果で量が見積もりに収まれば既定で有効、収まらなければ既定で無効 |
| 15 照会の画面 | API を先に作る（PR D）。画面は F で扱う |
| 16 道具のデバイス ID | 既定で出さず、`--show-ids` を付けたときだけ出す |
| 17 対象のデータストア | **NFS も含める**（推す案は「VMFS だけ」）。NFS で読むプロパティと値の形、パスに当たるものの扱いは未設計で、改訂で決める。vSAN は Issue #568 で扱う |
| 18 道具の実行 | **Claude が、アプリのコードの経路で検証用の vCenter に直接つないで流す**（推す案は「利用者が実行する」）。vCenter Lookup Bridge は使わない。接続先は登録済みの vCenter の名前から読む（PR B の着手のときに決まった）。出力に名前・moid・デバイス ID を出さない方針（8 章の 16）は変えない |

### 8.2 改訂 5 で出た論点（未決）

決定 12・17 を本文に反映するときに、次の論点が出た。どれも、関わる PR（C・E・G）の着手の前に決めればよい。

| 論点 | 選択肢 | 推す案 |
|---|---|---|
| N1. マウントの状態（`storage.mount`）を読む間隔 | E のジョブで light と同じ 300 秒 ／ C のジョブで対応と同じ 3600 秒 | 300 秒（E）。NFS の切断は LUN のパスの変化と同じく時刻が大事で、3600 秒では区間がぼやけるため。B の結果で `Datastore.host` の読み取りが大きければ 3600 秒に移す（4.3） |
| N2. NFS の TCP の接続の数（`numTcpConnections`） | 値に入れない ／ 入れて比べない（`hash_fields`） ／ 入れて比べる | 入れない。平常時も変わる見込みで、障害の判断には `accessible` と理由で足りるため。B の結果で値が安定していれば見直す |
| N3. NFS のリモートのホストとパスを保存するか | (a) `remoteHost`・`remotePath`・`remoteHostNames` をそのまま `storage.nfs` に保存する ／ (b) 保存しない（種類・数・セキュリティの方式だけ） ／ (c) 照合用のハッシュだけを保存する | (a)。同じ NFS サーバーを使うデータストアをまとめること（サーバーの障害の影響範囲）は、名前が無いとできない。データストアやホストの名前はすでに DB に保存しており、同じ扱い（画面と API の権限の内側で見せ、LLM には渡さない。渡すときは Issue #555・Issue #557 で匿名化を決める）にする。`userName`（Kerberos の利用者名）は保存しない。道具の出力には出さない（4.1） |
| G1. 影響範囲の LUN の項目の形 | `InventoryImpactItem` に要素を入れる（`entity_type` を `StorageDevice` など） ／ LUN 専用の項目の型を分ける | 前者（2.7）。画面の変更が少なく、項目の並びと総数の扱いを今のグループと同じにできる |
| G2. LUN のグループの記録の始まり | グループごとの `recorded_since` を足す ／ 足さない（全体の `recorded_since` だけ） | 足す（2.7）。データストアの対応の記録の始まりは関係の同期と別の時刻で、記録の前の時点を「LUN なし」と読み違えないため |
| G3. 変化の一覧の LUN の変化 | データストアが起点のときに `datastore_lun` の変化を同じ一覧（上限 200 件）に入れる ／ 入れない | 入れる（2.7）。変化の多い環境が分かったら、種類での絞り込みを足す |
| E1. 失敗したホストの後回しの仕組み | `services/inventory.py` の内部の関数（`_read_order` など）を共通の場所に出して使う ／ E のジョブに同じ規則を置く | E の PR の実装で決める（大きな設計の変更ではないため、決定は E の PR の説明に書く）。2.5 の「読み取りの載せ方」 |

## 9. 範囲外（後続）

- アラートの条件（「パスが切れたら通知」）と通知先。Issue #576（TSF-16）の範囲である。本書の PR には含めない。
- 対象の詳細画面での LUN の表示。Issue #553 の範囲である。
- vVol・vSAN のデータストア。対象外である。vSAN の障害は Issue #568（TSF-08）で扱う。NFS は決定 17 で対象に入れた（2.9）。
- NFS サーバーを影響範囲マップのグループにすること、NFS サーバーのアドレスごとの到達（2.9）。2.9 の N3 の決定の後に、別に考える。
- マルチパスのポリシーを変えたときの、構成の差分の扱い。構成の記録の計画書の 8 章で範囲外にした。本書は、ポリシーを LUN の項目として記録するだけである（8 章の 6）。
- NVMe の名前空間（`nvmeTopology`）と、PSA のプラグイン（`plugStoreTopology`）。対象外である。
- プラグイン API への公開（2.8）。
- LLM への受け渡しと匿名化。`services/llm/llm_anonymization.py` の `_MOID_PATTERN`（40〜43 行）は `naa.*` に当たらない。今は、影響範囲も構成の差分も LLM に渡していないため（`services/chat`・`services/llm`・`services/digest` に参照がない）、すぐには問題にならない。Issue #555 と Issue #557 で渡すときに、デバイス ID・WWN・IQN・表示名・NFS の接続先（2.9 の N3 で保存する場合）の扱いを決める。
- 調査資料の出力への変化の追加（F の後の別の作業）。
- 「LUN の関係で、TSF-13 のまとめる処理をする」こと。TSF-13（Issue #573）は、本書の C と D の成果（デバイス ID の対応と時点の照会）を使う。

## 10. リスク

- **`multipathState` が実機で使えない:** full の読み取りの頻度が上がり、量が増える（3.1）。8 章の 1 で選び直す。
- **`diskName` と `canonicalName` の形が違う:** データストアと LUN の対応が取れない。B の結果で規則を決める（4.3）。
- **共有とローカルの判定の食い違い:** ホストの読み取り（`localDisk`）とデータストアの読み取り（`local`）で判定が違うと、PDL の照会の要素が合わない。B の道具で一致を確かめる（4.2 の 4）。
- **パスの名前の変化:** 再スキャンで、パスの名前が変わりえる。名前から要素を引けないときは full を読む（2.5）。
- **ばたつき:** 1 つのポートが不安定なとき、変化の行が増える。1 回の観測の上限、ばたつき中の扱い、1 時間あたりの上限で抑える（2.5）。
- **`operational` の遅れ:** light では `operational` が分からない。パスの変化やイベントで full を読むが、ファブリックの障害では full が順番待ちになる（3.1）。
- **共有の LUN の複数の見え方:** 同じ LUN が複数のホストから見えるため、障害が 1 件でも、要素ごとに複数の変化が出る。影響範囲を数えるときは、要素で数える（TSF-13 で扱う）。
- **PDL の照会の時点:** 検知の時刻（イベントの vCenter の時計）と、観測の時刻（アプリの時計）がずれる。照会は、検知の時刻を基準にし、ずれの幅は説明に書く。
- **関係の保持期間:** 7 日より前の時点では、データストアは分かっても VM は分からない（2.4 の `vm_status`）。
- **Issue #564 の計画の変更:** 要素の列などの決定が遅れると、E が始められない。C と D は、Issue #564 の決定を待たずに進められる。
- **権限による欠損:** 権限で値が読めないと、`propSet` に無いか、`missingSet` に入る。持ち越しにより、古い値が残る。
- **vcsim と実機の違い:** vcsim は、`multipathState` を返さず、VMFS の対応も再現しない（1.2）。
- **NFS の項目が版で欠ける（改訂 5）:** `MountInfo` の項目は版ごとに足されており（1.4）、古い ESXi では理由や vmknic の項目が返らない。4.3 のとおり `null` で記録する。
- **NFS の接続先の扱い（改訂 5）:** N3 で接続先を保存すると、DB に NFS サーバーの名前と輸出のパスが入る。LLM に渡す処理（Issue #555・Issue #557）で、匿名化の対象に加え忘れるおそれがある。9 章の LLM の項目に、NFS の接続先を加える。
- **影響範囲の API の変更（改訂 5）:** G は、今の応答の型（`ImpactRelation`）と画面の zod を同じ PR で変える。片方だけ変えると、画面が応答の検証で落ちる。
- **マウントの読み取りの量（改訂 5）:** `Datastore.host` を 300 秒ごとに読む量は測っていない（4.2 の 14）。大きければ N1 を見直す。

## 11. 確かめていないこと

- 実機で、`multipathState` が値を返すか。返る場合に、パスの名前が `multipathInfo` と一致するか。
- 実機のパスの名前の形（`vmhba…` か UID か）。
- 実機で、各読み取りが拒まれないか（`InvalidProperty` の有無を含む）。
- 実機の `pathState` の実際の値と、障害時の値（`dead` などがどの場面で出るか）。
- 実機の `operationalState` と `lunType` の実際の値。
- 実機の `localDisk`・`VmfsVolume.local`・`canonicalName` の有無と、`localDisk` と `local` の一致。
- 実機の `vmfs.extent[].diskName` が、`canonicalName` と同じ形か。
- 届かないデータストアで、`info.vmfs` が欠けるか。
- 実機の応答の大きさ（SOAP）と時間。
- 実機で、項目が 0 件のときに `propSet` から消えるか、空の配列で返るか。
- 実機で、`WaitForUpdatesEx` でパスの状態の変化が通知されるか。
- APD のイベントの本文に、デバイス ID が入るか（テストのフィクスチャに、APD の本文の例がない）。
- パスの冗長性が落ちたときのイベントの種別名（`esx.problem.storage.redundancy.lost` などが候補だが、リポジトリに定義がなく、確かめていない）。
- 大きな環境（LUN 1,000 以上）の負荷。
- 提案レポートの判定（「できる」「一部」「できない」）の根拠は、本書の作成では確かめ直していない。
- 実機で、`Datastore.summary.type` の NFS の値（`NFS`・`NFS41`）と、`info` が `NasDatastoreInfo` で返るか（改訂 5）。
- 実機の `MountInfo` の各項目（`accessible`・`inaccessibleReason`・`mountFailedReason`・`vmknicActive`・`numTcpConnections`）が返るか。NFS のマウントで `inaccessibleReason = AllPathsDown_*` が出るか（改訂 5）。
- NFS の切断のイベント（`esx.problem.vmfs.nfs.server.disconnect` など）の本文に、データストアやサーバーの名前が入るか（改訂 5）。
- `numTcpConnections` が平常時に変わるか（N2 の推す案の前提。改訂 5）。
- `Datastore.host` の読み取りの大きさと時間（改訂 5）。
- PR B の道具は、vcsim でも実機でもまだ流していない（単体テストのフィクスチャでだけ確かめた）。
