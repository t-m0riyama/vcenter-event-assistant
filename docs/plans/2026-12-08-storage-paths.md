# ストレージのパスと LUN の状態を取得する

最終更新: 2026-12-09（改訂 6。PR B の道具を検証用の実機〔vCenter 8.0.3、ホスト 1 台〕で流した結果を 1.5 に書き、4.3 を「この環境で決まったもの」と「決まらないもの」に分けた。8.2 の論点の決定と、決定 14 の変更〔LUN とパスの記録は既定で無効〕を 8.3 に記録した。レビューの指摘により、要素の規則を 1 つにし〔2.2〕、`storage.lun` の保存の形を今の保存の関数と突き合わせて案を並べ〔2.5〕、保存のときのロックを明記し〔2.3・2.5〕、PR の分け方を小さく早く届く順に組み直した〔5 章〕。改訂 5 は、決定 12・17・18 の反映と NFS の設計の案〔2.9〕）

[障害調査の機能追加の提案レポート](../reports/troubleshooting-features/report.md)（以下「提案レポート」）の提案 TSF-02（Issue #562）の計画である。ESXi ホストのストレージのパス（経路）と LUN（論理ユニット）の状態を定期的に読み、次の 2 つを可能にする。

1. パスが切れて冗長性が下がった状態を、ホストと LUN ごとに今の値と変化の履歴として見る。
2. PDL や APD の検知から、影響を受けるデータストアと VM をたどる。

決定 17（8.1）により、NFS のデータストアも対象にする。NFS には LUN もパスも無いので、ホストごとのマウントの状態と、データストアの接続先を記録する（2.9）。vVol・vSAN は対象にしない（vSAN は Issue #568）。

本書では、vCenter の管理対象を一意に指す ID（`vm-42` のような値）を **moid** と呼ぶ。ストレージデバイスを指す ID を **デバイス ID** と呼び、ESXi の正規の名前（`naa.*` などの canonical name）を使う。コードの場所は、バックエンドを `src/vcenter_event_assistant/` から、テストを `tests/` から書く。行番号は、本書を書いた時点の origin/main（ac3aac3c）のものである。改訂 5 で足した参照（1.4、2.5 の「読み取りの載せ方」、2.7、2.9、7 章の追記）の行番号は origin/main（41b10412）のもので、pyVmomi の型の定義の行は、インストール済みの pyVmomi 9.0.0.0 の `_typeinfo_vim.py` のものである（1.1 の行も同じ版で変わっていないことを確かめた）。改訂 6 で足した参照（2.3 と 2.5 のロック、2.5 の保存の形）の行番号は ede57dc1（origin/main の b01fe053 を取り込んだもの）のものである。

PR B の道具は、検証用の実機（vCenter 8.0.3、ホスト 1 台）で流した（1.5）。その環境で確かめられたのは、LUN 1 つ・パス 1 本・データストア 3 つ（VMFS 1、NFS 2）である。共有の LUN、複数のパス、量は確かめられないので、LUN とパスの記録は既定で無効にする（8.3 の決定 14）。

今の状態の保存先は、Issue #564（TSF-04）の計画の案 B に合わせる。新しい表 `inventory_entity_states` と `inventory_entity_state_changes` を使う。構成の記録の表に種類を足す案は採らない（2 章と 7 章）。

## 進捗

改訂 6 で、小さく早く届く順に組み直した（5 章）。

| PR | 内容 | 状態 |
|---|---|---|
| A | 本書（Issue #562 の計画） | 完了（PR #584、決定の記録は PR #597） |
| B | 実機の確認の道具（読み取り専用。DB には書かない）と、共有のモジュール | 完了（PR #619）。実機の確認の結果は 1.5 |
| E1 | ホストごとのマウントの状態（`storage.mount`、2.9）。今の保存の関数で作れる。既定で有効 | 完了（PR #622）。収集の状態の列は `mount_*`、持ち越しは要素ごと。差は PR の説明に書く |
| C | データストアと LUN の対応（表 `inventory_datastore_devices`）と NFS の接続先（`storage.nfs`）。既定で有効 | 完了（PR #627）。保持の索引は `valid_to`、0 件の持ち越しは `mapping_empty_held`。差は 2.3 の「実装での決定」 |
| D | PDL の照会（時点を指定して、デバイスからデータストアと VM をたどる API） | 完了（PR #629）。API だけで、画面は F。差は 2.4 の「実装での決定」 |
| G | 影響範囲マップへの LUN（2.7） | 完了（PR #634。応答は `groups` ではなく別の欄 `luns`、読むのは影響範囲の API のルート。差は 2.7 の「実装での決定」） |
| E2a | LUN とパスの full だけ（`storage.path`・`storage.lun`、案 C）、収集の状態の `paths_*`、設定 `storage_paths_enabled`（既定で無効）。light の間隔で動き、時期の来たホストだけを full で読む | 完了（PR #640）。差は 2.5 の末尾の「実装での決定（PR E2a）」 |
| E2b | light の読み取り（`config.multipathState`）、名前と状態の変化・PDL・APD のイベントによる full | 完了（PR #643）。差は 2.5 の末尾の「実装での決定（PR E2b）」 |
| E3 | 量と時間の測定、ばたつくホストの full の要求の抑え、`localDisk` と `local` の食い違いの警告（2.5 の「実装での決定（PR E3）」） | 完了（PR #645） |
| E3b | 変化の行の上限（1 回の観測あたり、1 時間あたり、ばたつき中の開始と終了の行、`paths_flap_state`） | 見送り（2026-12-10 の決定。理由と再検討の条件は 2.5 の「ばたつきの扱い」） |
| F1a | 届かないマウントを要注意のホストの理由に足す、設定の画面にマウントと対応の記録の状態、マウントの照会の API（`/storage/mounts`）、タイムラインの区画「マウントの変化」 | 完了（PR #636。差は 2.6 の「実装での決定（PR F1a）」） |
| F1b | PDL の照会（D）の画面 | PR #647（差は 2.6 の「実装での決定（PR F1b）」） |
| F2 | LUN とパスの変化（影響範囲の別の欄。2.6 の「実装での決定（PR F2）」）、`paths_first_success_at` より前の期間、要約の行、`storage_paths_enabled` が無効のときの見え方、利用者ガイド | この PR（差は 2.6 の「実装での決定（PR F2）」） |

**Issue #562 の完了:** この PR（F2）と PR #647（F1b）のマージで（E3 は PR #645 でマージ済み）、本書の実装が完了する。残りは次の後続で扱う。

- E3b（ばたつきの見送りの状態を保存して画面に出す）は作らない（2026-12-10 の決定。F2 はばたつきの行を出さない）。
- データストア側の `local` が None のときの警告（2.3 の共有とローカルの判定）。
- 概要の要注意の区画からの PDL の照会の入口（F1b の決定）。
- 設定の画面の「ストレージの記録」に、LUN とパスの記録の行を足す（今はマウントと対応の 2 行だけ。LUN とパスの記録の状態は、API の応答とタイムラインの欄の注記で分かる）。
- 実機で確かめていないこと: 大きな環境での LUN とパスの量（10 章）、名前の形が `vmhbaN:CN:TN:LN` でないパス（iSCSI・FC）の画面の見え方、共有の LUN での共有とローカルの判定、ばたつきと上限の動き（E3）。

各 PR は単独でマージでき、テストが通る状態にする。使われない API だけの PR にはしない。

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
| `MultipathInfo.Path.name` | 文字列。vcsim では `vmhba1:C0:T0:L0` の形だった。検証用の実機（1.5）でも `vmhba…:C…:T…:L…` の形（長さ 15）だった。ただし、その環境のパスは PCIe の 1 本だけで、FC・iSCSI のパスで UID の形になるかは確かめていない | 1950 行 |
| `MultipathInfo.Path.adapter` | HBA へのリンク。値はキーの文字列（`key-vim.host.BlockHba-vmhba1` など。1.2） | 1950 行 |
| `MultipathInfo.LogicalUnit` | `key`・`id`・`lun`（`ScsiLun` へのリンク）・`path[]`・`policy`・`storageArrayTypePolicy`（任意） | 1949 行 |
| `MultipathInfo.LogicalUnitPolicy.policy` | 文字列（値の列挙は定義にない）。検証用の実機（1.5）では `FIXED`（`VMW_PSP_` の接頭辞なし）だった。`storageArrayTypePolicy` は返らなかった（`satp=absent`） | 1945 行 |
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

注意: 型の定義の列挙は、値の範囲を示すだけである。検証用の実機で出た値は 1.5 に書いた。障害時の値は確かめていない。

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

インストール済みの pyVmomi 9.0.0.0 の型の定義（`_typeinfo_vim.py`）から、次を確かめた。ここに書いたのは型の定義である。検証用の実機で返った値は 1.5 に書いた（`type=NFS` のデータストア 2 つだけで、`NFS41` と、届かないときの値は確かめていない）。

| 項目 | 型と値 | 定義の行 |
|---|---|---|
| `vim.host.NasDatastoreInfo.nas` | `vim.host.NasVolume`（任意）。`Datastore.info` が NFS のときの派生型 | 4377 行 |
| `vim.host.NasVolume` | `vim.host.FileSystemVolume`（`type`・`name`・`capacity`）の派生型。`remoteHost`（文字列、必須）・`remotePath`（文字列、必須）・`userName`（任意、version 2）・`remoteHostNames`（文字列の配列、任意、version 10）・`securityType`（任意、version 10）・`protocolEndpoint`（真偽、任意、version 10） | 1953 行（`FileSystemVolume` は 1840 行） |
| `vim.host.FileSystemVolume.FileSystemType` | 列挙: `VMFS`・`NFS`・`NFS41`・`CIFS`・`vsan`・`VFFS`・`VVOL`・`PMEM`・`vsanD`・`OTHER`。検証用の実機（1.5）の NFS のデータストア 2 つは、どちらも `NFS` だった。`NFS41` は確かめていない | 1841 行 |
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
- `remoteHost`・`remotePath`・`remoteHostNames` は NFS サーバーの名前（または IP アドレス）と輸出のパスで、環境の名前である（保存の扱いは 8.3 の N3 で決めた。そのまま保存する）。

コードで確かめたこと（41b10412）:

- NFS のデータストアからホストと VM へは、今の影響範囲でたどれる。`services/inventory_impact.py:38-41` の `_DATASTORE_GROUPS` が、`host_datastore` と `vm_datastore` の関係でホストと VM を返す。データストアは管理対象（`vim.Datastore`）なので、関係の収集（`collectors/inventory.py`）の対象である。

### 1.5 検証用の実機で確かめたこと（2026-12-09、改訂 6）

PR B の道具（`scripts/probe_storage_paths.py`、9aec25d6）を、検証用の vCenter（8.0.3、ホスト 1 台）で流した。`--once` を 1 回と、既定の 3 回（300 秒おき）を 1 回である。出力に、名前・ID・アドレスの形の文字列は 0 件だった。**ここには観測した事実だけを書く。値がそうなった理由は確かめていない。**

| 項目 | 観測した値 |
|---|---|
| 受け付け（4.2 の 1・2） | 9 つのパス（`config.multipathState`、`config.storageDevice.scsiLun`・`multipathInfo`・`hostBusAdapter`、Datastore の `name`・`summary.type`・`summary.accessible`・`info`・`host`）は、どれも拒まれず値が返った（propSet にあり、missingSet は 0） |
| データストア（4.2 の 10・14） | 3 つ（VMFS 1、NFS 2）。読み取りは 0.14 秒、JSON にした長さ 4,155 |
| VMFS（4.2 の 4・5） | `local=true`、マウントしているホスト 1、エクステント 1。エクステントは `match=exact local_agreement=agree` |
| NFS（4.2 の 12） | `type=NFS`、`info=nas`、`remote_host_names=1`、`security_type=none`（値が返らなかった）、`protocol_endpoint=false`。サーバー 1 つに 2 つのデータストア |
| マウント（4.2 の 13） | 3 つとも `mounted=true accessible=true inaccessible_reason=none access_mode=readWrite mount_failed_reason=none`。NFS は `vmknic_name=present vmknic_active=false`、`tcp_connections` は 1（3 回とも同じ）。VMFS は vmknic なし、`tcp_connections` は None |
| ホストの読み取り（4.2 の 8） | light 0.046〜0.052 秒・JSON にした長さ 251。full 0.048〜0.074 秒・JSON にした長さ 4,606 |
| LUN（4.2 の 3・4） | 1 つ。`type=disk local_disk=true canonical_name=t10.`、`operational=ok`、`policy=FIXED`、`satp=absent`、パス 1 本 |
| パス（4.2 の 3・6・7） | full・light とも `active`。`state_field=same is_working_path=true`。名前の形は `runtime`（長さ 15）。`adapter_key=parsed hba=matched`、`transport=vim.host.PcieTargetTransport`。HBA は `vim.host.PcieHba`。light と full のパスの名前の集合は一致した |
| LUN の値（4.2 の 8） | 243 バイト（`summary0`） |
| 3 回の比べ（4.2 の 9） | パスの状態・LUN の `operational`・データストアの到達・マウントの到達の変化は、どれも 0 件 |

**この環境で確かめられないこと:** 共有の LUN、複数のパス、複数のホスト、FC・iSCSI、UID の形のパスの名前、NFS 4.1、パスやマウントが切れたときの値、届かないときに `info.vmfs` が欠けるか、`remotePath` の長さ、SOAP の通信量。

- `vmknic_active` は偽のまま、マウントは `accessible=true` だった。したがって `vmknic_active` は、到達の指標としては使えない（2.9）。
- LUN 1 つ・パス 1 本の値からは、LUN 1,000・パス 4 本の環境の量を外挿できない（8.3 の決定 9 の見直し）。

## 2. 設計

### 2.1 保存する場所

| データ | 場所 | 理由 |
|---|---|---|
| データストアと VMFS の LUN の対応（履歴つき） | 独自の表 `inventory_datastore_devices` | 関係の表（`inventory_relations`）と対象の表（`inventory_objects`）は、600 秒の同期に閉じられる（1.3）。LUN を入れると、同期で閉じられ、対象の数の警告も誤って出る |
| LUN とパスの今の値 | Issue #564 の表 `inventory_entity_states`（キー `storage.lun`、要素 = 2.2 の要素） | Issue #564 の案 B に合わせる。要素の列とキーごとの規則は、Issue #564 の PR C（表と保存の関数）で入る（7 章） |
| LUN とパスの変化 | Issue #564 の表 `inventory_entity_state_changes` | 同上。変化の行は、変わった項目だけを書く（Issue #564 の計画で、キーごとに書く内容を決めてよいことにした） |
| 収集の状態（データストアの対応と、パスの読み取り） | 独自の表 `inventory_storage_sync_states` | `inventory_sync_states` の列を共有すると、600 秒の同期と互いに上書きする。Issue #564 の計画は、`state_*` の列を VM とホストのジョブ専用とし、本書の独自の表を認めている |
| ホストごとのマウントの状態（VMFS と NFS。改訂 5） | Issue #564 の表（キー `storage.mount`、`moid` はホスト、要素はデータストアの moid） | 2.9。今の値と変化は、LUN とパスと同じ表と同じ規則で持つ |
| NFS のデータストアの接続先（改訂 5） | Issue #564 の表（キー `storage.nfs`、`moid` はデータストア、要素なし） | 2.9。接続先をそのまま保存する（8.3 の N3） |

LUN を関係の表と対象の表に入れる案は採らない。理由は次のとおりである。

- 関係の閉じる処理は、種類で絞れない（1.3）。LUN の関係だけを守るには、閉じる処理を書き換える必要があり、既存の影響範囲の挙動を変えてしまう。
- 対象の一意キーは `(vcenter_id, moid)` である。ローカルのデバイス（`mpx.*` など）は、どのホストでも同じ名前になりえる。対象として一意にすると、ホストをまたいで誤って結ばれる。
- 関係の読み取りの上限（`maxObjects=1000`、`collectors/inventory.py:94`）は件数であり、バイト数ではない。LUN を関係に加えると、1 ページの大きさを制御できない。

### 2.2 デバイスの同一性（要素の決め方）

LUN ごとに、要素（element）を次のように決める。要素は、**保存するときに小文字にそろえる**（検知のまとめと同じ規則。索引で引けるようにするため）。

**改訂 6 で、ホスト側とデータストア側に同じ 1 つの規則を当てる形に改めた。** 改訂 5 までの規則は、`local` が偽の `t10.`・`mpx.` のデバイスを、ホスト側では修飾なしにし、データストア側ではどの規則にも当てなかった（レビューの指摘）。規則は `collectors/storage_paths.py` の `device_element` に置き、C・E・道具が同じ関数を使う。Issue #573 の計画書（`docs/plans/2026-12-09-detection-grouping.md`）の 3.2 の「デバイスでまとめてよい ID」とそろえた。

1. **修飾なしの要素（共有とみなす）:** デバイス ID の接頭辞が `naa.` か `eui.`（大小文字を区別しない）で、かつ `local` が真でないもの（偽か None）。要素は、デバイス ID を小文字にしたものである。
   - `local` は、ホスト側（2.5）では `ScsiDisk.localDisk`、データストア側（2.3）では `VmfsVolume.local` である。
   - デバイス ID は、ホスト側では `canonicalName`、データストア側では `diskName` である。検証用の実機では、両者は同じ形だった（1.5、`match=exact`）。区画の番号の付いた形は確かめていない。
2. **ホストで修飾した要素:** 1 に当たらないもの、すべて。`naa.`・`eui.` 以外の接頭辞（`t10.`・`mpx.`・`vml.` など）は、`local` の値によらず修飾する。要素は `{host_moid}/{小文字のデバイス ID}` とする。`canonicalName` が無い LUN は `{host_moid}/{ScsiLun.key}` とする。
   - データストア側では、マウントしているホスト（`Datastore.host[]`）で修飾する。修飾が要るエクステントのデータストアを、2 台以上のホストがマウントしているときは、ホストごとに要素を作る（修飾した要素はホストごとに別のものなので、ほかのホストと結ばれない）。検証用の実機の `local=true` の VMFS は、マウントしているホストが 1 台だった（1.5）。
3. **`cdrom` などの disk 以外:** 対象にしない（8 章の 5）。
4. **vCenter をまたぐ照合はしない。** 同じ `naa.*` が複数の vCenter に見えても、`vcenter_id` が違えば別の要素である。

要素の長さは、デバイス ID が 128 文字まで（`device_ids.py:5` の `DEVICE_ID_PATTERN`）、ホストの moid が 256 文字までなので、修飾を含めても 512 文字に収まる。Issue #564 の表の要素の列（512 文字）を使う。万一 512 文字を超える値は、SHA-256 の 16 進の先頭 32 文字に置き換え、元の値は今の値の JSON の `device` に入れる（Issue #564 の計画の 3.5 と同じ規則）。

ホストの読み取りとデータストアの読み取りで、同じ規則から同じ要素が出ることを、`device_element` の単体テスト（`tests/collectors/test_storage_paths.py`）と、C と E の単体テストで確かめる。道具は、エクステントごとに両側の要素が一致するか（`element=agree`）を出す。検証用の実機では、`localDisk` と `VmfsVolume.local` は一致した（1.5。ローカルの LUN 1 つだけ）。共有の LUN での一致は確かめていない。

### 2.3 データストアと LUN の対応（PR C）

**読み方:**
- `Datastore` の `info`（オブジェクト全体）、`host`（マウントしているホストの一覧）、`summary.accessible`、`name` を読む。`info.vmfs.extent` のような派生型を経由するパスは、`configurationEx` の経験（`InvalidProperty` で拒まれた）から、拒まれるおそれがあるため避ける。
- LUN との対応（この表）は、型が `VmfsDatastoreInfo`（`isinstance(info, vim.host.VmfsDatastoreInfo)` で判定）のものだけを対象にする。NFS（`NasDatastoreInfo`）には LUN が無いので、この表には行を書かず、同じ読み取りの `info.nas` から接続先（`storage.nfs`）を記録する（2.9。決定 17）。vVol・vSAN などは対象にしない。
- `vmfs.extent[].diskName` と `vmfs.local` を、2.2 の要素の規則（`device_element`）で要素にする。検証用の実機では `diskName` と `canonicalName` は同じ形だった（1.5）。共有の LUN と区画の番号の付いた形は確かめていないので、形が違う値の件数を警告に残す。`diskName` が空のエクステントは対応にしない。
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

**保存のときのロック（改訂 6）:** vCenter の読み取りは、ジョブ専用の枠で、vCenter ごとのロックを持たずに行う。保存のトランザクション（この表と、`storage.nfs` の `apply_entity_states`）のときだけ、600 秒の同期と同じ vCenter ごとのロック（`services/inventory.py:80` の `_locks[vcenter_id]`）を取る。`EntityStateObservation` は「vCenter ごとのロックの内側で呼ぶ」ことを前提にしている（`services/entity_state.py:254`）。600 秒の同期は、読み取りの間もロックを持つ（`services/inventory.py:1029-1030`）ので、保存は同期の終わりを待つ。待つ間に読んだ値が古くならないよう、`verified_at` は読み始めの時刻（`EntityStateObservation.started_at`）にする。

**模擬のモード:** `settings.mock_mode` では、`mocks/mock_inventory.py` の模擬のデータストアに対応する、模擬の対応を返す（共有の LUN とローカルの LUN を 1 つずつ含む）。

**保持:** 閉じた行は、`valid_to` が保持期間より前のものを消す。保持期間の既定は 8 章の 11 で決める。ただし、VM までたどれるのは関係の保持期間（既定 7 日）の内だけである（2.4）。

**実装での決定（PR C）:**
- 保持の削除は `valid_to` で判定するので、索引は `(observed_at)` ではなく `(valid_to)` に置いた。保持期間は設定 `storage_mapping_retention_days`（既定 30、8.1 の 11）で、既存の削除のジョブ（`purge_old_inventory`）が消す。開いた行は時刻では消さない。
- `valid_from`・`valid_to` は読み始めの時刻（`started_at`）。`observed_at` は、観測に残った行を読むたびに読み始めの時刻へ進める。
- 区画の番号の付いた `diskName`（`naa.x:1`）は、番号を外して要素にし、件数を警告に残す。既知でない接頭辞もそのまま要素にし、件数を警告に残す。要素が 512 文字を超えたら SHA-256 の先頭 32 文字にする。
- `cdrom` はデータストアのエクステントには現れない（エクステントはディスク）ので、除外の処理は置いていない。
- ローカルの形の要素（`host/デバイス`）は、マウントしているホストごとに 1 行。マウントしているホストが無いと要素を作れないので、対応にせず件数を警告に残す。
- 0 件の持ち越し: 前回の対応があるのに VMFS のデータストアが 0 件（データストアが 0 件を含む）、または前回の `storage.nfs` があるのにデータストアが 0 件の応答は、1 回目は対応も `storage.nfs` もすべて持ち越して警告を残し、2 回続いたら記録する（印は `mapping_empty_held`。E1 の `mount_empty_held` と同じ）。持ち越した回の `mapping_object_count` は前回のまま。
- `storage.nfs` の対象は、NAS の情報を持つか `summary.type` が `NFS`・`NFS41` のデータストアと、前回 `storage.nfs` を書いたデータストア。値が読めたら記録し、読めたのに NAS でなくなったら行を消し（`cleared`）、それ以外（読めない・`info.nas` が無い）は持ち越す。値が 4,096 バイトを超えたら `remote_path` と `remote_host_names` を省いた要約（`remote_path_omitted: true`）にする。
- `instance_uuid` が変わったら、開いている対応をすべて閉じ、`storage.nfs` の行だけを消してやり直す（`reset=True`。E1 の `mount_instance_uuid` とは共有しない）。
- （レビューで追加）閉じる時刻は、時計が戻っても `valid_from` を下限にする（CHECK で保存が失敗し続けないため。`apply_entity_states` の `max(started_at, verified_at)` と同じ考え方）。
- （レビューで追加）続けて見えた行は `observed_at` を進め、データストアの名前が変わった行だけ `datastore_name` も直す。
- （レビューで追加）`mpx.` も末尾の `:数字` だけを外す（`mpx.vmhba0:C0:T0:L0` は変わらない。E2 の `canonicalName` と同じ形）。moid の無いマウントは飛ばし、件数を `no_host` に数える。修飾の要る要素をホストが無いために作れなかった VMFS は、届いていても対応を閉じずに持ち越す（`MappingDatastore.incomplete`）。
- （レビューで追加）vcsim のテストは `tests/services/test_storage_vcsim.py` に、C の対応の読み取りと E1 のマウントの読み取りを 1 本ずつ置いた（vcsim が無い環境と CI では skip）。vcsim のデータストアはローカルの形で、VMFS のエクステントも NFS も無いので、読み取りが通ること・件数・収集の状態だけを確かめる。
- 600 秒の同期・E1 と共通の部品（専用のスレッドでの読み取り、接続と切断、保存のときのロック、失敗の記録）は `services/storage_jobs.py` に出し、E1 もそれを使うように直した（振る舞いは変えていない）。

### 2.4 PDL の照会（PR D）

- API: `GET /api/inventory/storage/device-lookup?vcenter_id=…&device_id=…&at=…&host_moid=…`（viewer 以上）。
  - `device_id`: 検知のデバイス ID（`detection.py:65` の表記のまま）。検知と同じ形（`device_ids.py` の `DEVICE_ID_PATTERN`。`/` を含まない 128 文字まで）だけを受け付け、合わなければ 422 にする（PR D のレビュー。`/` を含む値を受けると、別のホストの修飾つきの要素に当たるため）。デバイス ID の文字の集合（`.`・`:` を含む）を経路の区切りと混ぜないよう、問い合わせの引数で受け取る。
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
- PR C の実装から引き継ぐこと（PR C のレビュー）:
  - 検知のデバイス ID からも、保存と同じ規則（`collectors/storage_mapping.py` の `disk_device`）で末尾の区画の番号（`:数字`）を外してから候補を作る。保存の側は番号を外した形で持つ。
  - 512 文字を超えてハッシュ（SHA-256 の先頭 32 文字）にした要素は、`*/{デバイス ID}` の末尾一致にかからない。実際のデバイス ID は 512 文字よりずっと短いので、起きない見込みである。
  - 対応の表の `datastore_name` は、LLM に渡すときは匿名化の対象にする（PR D・G で扱う）。今は LLM と調査資料の出力から参照していない（`tests/test_storage_nfs_not_exported.py`）。（注記 2026-12-10: 利用者が、Issue #555 の生成に限り匿名化して送ると決めた。チャットとダイジェストには引き続き渡さない。扱いは [llm-investigation-summary](2026-12-08-llm-investigation-summary.md) の 2.4.2・3.4）
- 実装での決定（PR D）:
  - 照会は `services/storage_mapping.py` の `lookup_storage_device` に置いた（対応の表を読む既存のモジュール。`tests/test_storage_nfs_not_exported.py` の許可の一覧は変えていない）。照会の結果は LLM と調査資料の出力に渡さない（PR D では匿名化を足さない）。（注記 2026-12-10: 利用者が、Issue #555 の生成に限り匿名化して送ると決めた。チャットとダイジェストには引き続き渡さない。扱いは [llm-investigation-summary](2026-12-08-llm-investigation-summary.md) の 2.4.2・3.4）
  - `at` は必須にした（影響範囲のような「省くと今」の丸めはしない）。`device_id` は `DEVICE_ID_PATTERN` の全体一致（1〜128 文字）、`host_moid` は 1〜256 文字で `/` を含まないもの。合わなければ API は 422、サービスの関数は ValueError（PR D のレビュー）。
  - （レビューで追加）`datastore_status` に `stale` を足した。`at` が対応のジョブの最後の成功（`datastores_last_success_at`）＋ `STORAGE_MAPPING_INTERVAL_SECONDS` の 2 倍より後なら、`ok`・`unknown_device` のどちらになるはずでも `stale` にし、行があれば返す。`vm_status` も影響範囲と同じ基準（`at` 以前の最後の関係の観測から同期の間隔の 2 倍を超えたら）で `stale` を返す。VM の並びは影響範囲と同じ並べ方（`name_order`）にした。
  - 候補の要素にも保存と同じ `_fit_element`（512 文字を超えたらハッシュ）を当てる。修飾なしの候補と修飾つきの候補のどちらに当たったかを、データストアごとの `scope`（`shared`・`local`）で返す。
  - **データストアの記録の始まり（計画からの変更）:** `mapping_first_success_at` だけでなく、対応の保持期間の始まり（今 − `storage_mapping_retention_days`）との遅いほうにした。閉じた対応は保持期間で消えるため、それより前の時点を `unknown_device` と言えない。対応のジョブが一度も成功していない（状態の行が無い・`mapping_first_success_at` が空）ときも `not_recorded`。始まりは `datastores_recorded_since` で返す。
  - `host_required` の末尾一致の確認も、`at` の時点で開いていた行だけを見る（前にローカルとして記録していただけのデバイスで、ホストを渡しても引けないのに `host_required` を返さないため）。`_`・`%` はエスケープする（`t10.` の ID は `_` を含む）。
  - VM の記録の始まりは、影響範囲と同じ関数（`services/inventory_impact.py` の `relations_recorded_since`）で決め、`vms_recorded_since` で返す。`vm_status` はデータストアの状態にかかわらず時点で決め、データストアが無ければ VM は空。VM は名前の順に 200 件まで（`total` は切る前の数）。
  - 2 つの候補が両方当たったときの警告は、vCenter の ID と行の数だけを出す（デバイス ID・名前は出さない）。

### 2.5 LUN とパスの今の値と変化（PR E）

**読み方（1 つの読み取りの経路）:** `collectors/storage_paths.py` に、読み取りの関数を 2 つ置く。どちらも `property_spec` で要求を作る。PR B で、このモジュールにパスの一覧（`HOST_LIGHT_PATHS`・`HOST_FULL_PATHS`・`DATASTORE_PATHS`）と、full の正規化（`read_luns`。`multipathInfo.lun[]` と `scsiLun` を `LogicalUnit.lun` のキーで結ぶ）、値の形（`lun_value`）、要約（`fit_lun_value`）を置いた。道具が実機で確かめたものと、E が読むものを同じにするためである。要素の規則（2.2）は、B の結果を見てから C・E で置く。

- **軽い読み取り（light）:** ホストの `config.multipathState` だけを読む。パスの名前と状態の組だけを含む（1.1）。
- **全体の読み取り（full）:** ホスト 1 台の `config.storageDevice.scsiLun`・`config.storageDevice.multipathInfo`・`config.storageDevice.hostBusAdapter` を読む。`plugStoreTopology` と `scsiTopology` は読まない（大きく、この計画では使わない）。

**読み取りの載せ方（改訂 5。Issue #561・Issue #565 で入った仕組みとの突き合わせ）:**

- Issue #561・Issue #565 で、600 秒の同期の中に「追加の読み取り」（`HostStateRead`、`collectors/entity_state.py:635`）が入った。基本の観測の後に、接続中のホストごとに読み、結果（`HostReadOutcome`）を `apply_host_read`（同 675 行）で基本の観測に合わせる。並びと時間の取り分は `services/inventory.py:983` の `_host_reads` が決める。
- 本書の light は 300 秒ごと（決定 2）で、600 秒の同期より短い。したがって、light を追加の読み取りとして同期に載せることはできない。本書は、2.3 と同じく独立したジョブとする（今までの設計のまま）。`apply_host_read` は、基本の観測が接続中のホストでキーを持ち越しにしておく前提の関数なので、E は使わない。E の観測は、自分のキー（`storage.lun`・`storage.mount`）だけを持つ `EntityStateObservation` を作り、保存の関数に自分のキーの規則だけを渡す（7 章の 4）。
- 仕組みは次を使い回す。
  - **ページの読み取り:** `read_host_pages`（同 715 行）。light は 20 台ずつ（`SENSOR_PAGE_SIZE`）、full は `page_size=1` で 1 台ずつ読む。消えたホストの `ManagedObjectNotFound` の除外と、失敗した要求の 1 台ずつの読み直しは、そのまま使える。続けて 3 台失敗したら打ち切る規則（`HOST_READ_MAX_CONSECUTIVE_FAILURES`）は、数える変数が 1 回の呼び出しの中にある（`collectors/entity_state.py:741`）ので、全ホストを 1 回の呼び出しで渡すときだけ効く。full をホストごとに別の呼び出しで読むなら、打ち切りは E のジョブの側で数える。PR B の道具は、ホストごとに別の呼び出しで 1 台ずつ読む（打ち切りは効かない）。
  - **失敗したホストの後回し:** センサーと同じく、失敗したホスト（`HostReadOutcome.failed` に当たるもの）を、vCenter と読み取りの名前ごとに覚え（`services/inventory.py:108` の `_host_read_failures`）、次の回の full は健全なホストの後に、残りの時間の 1/4 以上（`HOST_READ_SUSPECT_SHARE`、`collectors/entity_state.py:959`）で 1 台ずつ読む。1 時間（`HOST_READ_SUSPECT_TTL`、`services/inventory.py:111`）で忘れる。今は `_read_order` などが `services/inventory.py` の内部の関数なので、E で共通の場所に出すか、同じ規則を E のジョブに置く（E の PR で決める）。
- **止められない呼び出し:** light も full も `RetrievePropertiesEx` で、ページの間でだけ止められる。full の 1 台分は 1 回の要求で、途中では止められない。応答が来ないときは、接続の時間切れ（`connect_vcenter` の `httpConnectionTimeout`、`collectors/connection.py:138-139`。道具と同期は `inventory_sync_timeout_seconds`、既定 300 秒を渡している）まで返らない。Issue #565 の `QueryDateTime` と違い、同期のスレッドとは別のジョブなので、止まっても巻き添えになるのはこのジョブの次の回だけである。停止の待ち（合計 75 秒）は増やさない。停止のときは新しい読み取りを始めず、実行中の 1 回は待たずに捨てる案を推す（2.3 の「スレッドと停止」に合わせた推測で、捨てたときに読み取りのスレッドがどう終わるかは E の PR で確かめる）。E のジョブに渡す接続の時間切れを、300 秒より短くするか（light の間隔を超えないようにするか）は、E の PR で決める。

**予定（1 つのジョブ）:** 間隔の既定は 8 章の 2 と 3 で決める。以下は推す案である。
1. light の間隔（既定 300 秒、設定 `storage_paths_interval_seconds`、下限 60）ごとに、接続しているすべてのホストに light を読む。同じ間隔で、データストアの `summary.accessible` と `host` を 1 つの要求で読み、ホストごとのマウントの状態（`storage.mount`）を記録する（2.9。8.3 の N1）。改訂 6 で、マウントの状態は E1 の PR で先に作ることにした（5 章）。E1 のジョブは、E2（LUN とパス）が無効でも動く。
2. 次のどれかに当たるホストだけ、full を 1 台ずつ読む。
   - light に、保存済みのパスの名前と違う名前が出た（パスの追加や削除）。
   - light で、そのホストのどれかのパスの状態が変わった（`operational` と `policy` を、パスの変化と同じ時点で読み直すため）。
   - PDL・APD のイベント（`definitions.py` の PDL と APD の種別）が、そのホストに届いた（8 章の 13）。
   - 最後の full が、full の間隔（既定 3600 秒、設定 `storage_paths_full_interval_seconds`）より前。
   - 初めてのホスト。
3. full は同時に 1 台だけ読む。1 回の応答の大きさは、そのホストの分だけになる。

**保存のときのロック（改訂 6）:** 2.3 と同じである。light・full・データストアの読み取りは、ジョブ専用の枠で、vCenter ごとのロックを持たずに行う。保存のトランザクション（`apply_entity_states`）のときだけ `_locks[vcenter_id]`（`services/inventory.py:80`）を取る。600 秒の同期は読み取りの間もロックを持つので、保存は同期の終わりを待つ。`verified_at` は読み始めの時刻にする。

**保存の形と、今の保存の関数（改訂 6。レビューの指摘）:** 改訂 5 までの `storage.lun` の形（下の「値」と「変化の記録」）は、今の `apply_entity_states`（`services/entity_state.py:339`）では表せない。コード（b01fe053）で確かめたことは次のとおり。

- (a) 比べ方は、`hash_fields` が無ければ値の全体のハッシュである（`StateKeyRule.digest`、同 92〜95 行）。値に `full_verified_at` が入るので、`hash_fields` が無いと full のたびに変化の行ができる。避けるには、`full_verified_at` を `hash_fields` から外し、`refresh_value=True` にする。
- (b) 要約 1 の LUN では、light から作った値に `adapter` が無いので、light と full でハッシュが合わない。`hash_fields` は値の最上位の項目しか選べないので、比べる項目（パスの名前と状態、`counts`、`operational`、`policy`、`lun_type`）を最上位の項目として別に持つ必要がある（例: `path_states` = `{名前: 状態}` を `paths` と別に持つ）。
- (c) 群ごとの `changed_after`（変化の行の区間の始まりは、常に前の行の `verified_at`。同 629〜631 行の `_period`）、変わった項目だけを書く変化の行、1 回の観測を 2 行に分けること、ばたつきと上限の要約の行は、`StateKeyRule` に設定する場所が無い。
- (d) 「light だけの観測で要素を消さない」もできない。持ち越し（`ObservedEntity.carry_over`）はキーごとで、持ち越したキーは値も更新しない（同 403 行）。キーの値を観測に入れると、観測に無い要素は消える（同 406〜408 行）。

したがって、7 章の 11 の「Issue #564 の計画の変更は要らない」は改める。選択肢は次の 3 つである。

| 案 | 内容 | 利点 | 欠点 |
|---|---|---|---|
| A. 保存の関数を広げる | `StateKeyRule` に、群（項目の組と、区間の始まりに使う時刻の項目）、変わった項目だけの変化の行、要素を消さない観測、1 回の観測と 1 時間あたりの上限、ばたつきを足す | 状態の表を書くところが 1 つのまま。Issue #564 の既存のテストが、VM とホストのジョブへの影響を見張る | Issue #562 だけが使う複雑な規則が、共有の関数に入る。VM とホストのジョブ（600 秒の同期）を巻き込む変更になり、E の PR が大きくなる |
| B. `storage.lun` の変化の行は E が自分で書く | 今の値は `apply_entity_states` に `history=False` の規則で任せ、変化の行（`kind = change`・`removed`・`summary`）は E が `inventory_entity_state_changes` に直接書く | Issue #564 の関数を変えない。群ごとの区間、ばたつき、上限を自由に作れる | 変化の表を書くところが 2 つになり、`removed` の行、Text の切り詰め、`kind` の意味、変化の一覧の API（`GET /api/inventory/entity-state-changes`）が読む形を、E の側でそろえ続ける必要がある |
| C. キーを分けて、今の関数の規則に収める | `storage.path`（`moid` はホスト、要素はパスの名前、値は `{"state", "lun", "adapter"}`。`hash_fields=("state",)`、`refresh_value=True`）と、`storage.lun`（`moid` はホスト、要素は 2.2 の要素、値は `{"lun_type", "operational", "policy", "path_count"}`。full でだけ書く）に分ける。light の観測は `storage.path` の値と、`storage.lun` の持ち越し（`carry_over`）を渡し、full の観測は両方を渡す | (a) `storage.lun` の `verified_at` は full でしか進まないので、`full_verified_at` が要らない。(b) light と full で比べるのはパスの状態だけになる（`lun` と `adapter` は `refresh_value` で比べずに新しくする）。(c) パスの変化は 1 本ずつの行になり、区間の始まりはそのパスの前の `verified_at`、`operational` などの変化は前の full の `verified_at` になる。群ごとの区間と行の分け方が、規則を足さずに成り立つ。(d) light では `storage.lun` を持ち越すので、LUN の要素は消えない。16 KB の上限と要約 1・2、`paths_unmapped` も要らない | 行が増える（L = 1,000、P = 4、H = 100 で、今の値は約 40 万行。案 A・B は約 10 万行）。再スキャンでパスの名前が変わると、`removed` と新しい行が出る（`removal_summary_over` で 1 行にまとめられる）。LUN ごとの `counts` は保存せず、API が `storage.path` から数える。light の値の `lun` と `adapter` は、E が今の値から写して渡す（写さないと `refresh_value` で消える）。light に full に無い名前が出たら、`lun` を空にして保存し full を要求する。ばたつきと上限（E3）は、案 C でも規則が要る |

**推す案は C である。** 理由: 今の保存の関数の規則（`hash_fields`・`refresh_value`・`carry_over`・`removal_summary_over`）だけで、(a)〜(d) のうち (a)・(b)・(d) と、(c) の区間と行の分け方が成り立つ。Issue #564 の関数を変えずに E2 を作れる。残るのは (c) のばたつきと上限だけで、これは E3 で、案 A の一部（1 回の観測あたりの上限と、1 時間あたりの上限を `StateKeyRule` に足す。センサーなどほかのキーでも使える形にする）として扱う案を推す。前提として、light のパスの名前の集合が full と同じであること（検証用の実機では一致した。1.5）が要る。複数のパスの環境では確かめていない。一致しないなら、light の観測では `storage.path` も持ち越し、状態の変化は full でだけ記録する（light は full の要求にだけ使う）。決定は E2 の着手の前に行う（8.3 の論点 S1）。

以下の「値」から「vCenter の入れ替わり」までは、改訂 5 の形（案 A・B のとき）である。案 C を採るなら、値は上の表の形になり、要約 1・2、`paths_unmapped`、群ごとの変化の行の規則は要らなくなる。

**値（要素ごと、ホストごと）:** キー `storage.lun`、`moid` はホスト、要素は 2.2 の要素。値（JSON）は次の形にする（`policy` の値は検証用の実機の値。1.5）。

```
{"lun_type": "disk", "operational": ["ok"], "policy": "FIXED",
 "paths": {"vmhba1:C0:T0:L0": {"state": "active", "adapter": "vmhba1"}},
 "counts": {"standby": 0, "active": 1, "disabled": 0, "dead": 0, "unknown": 0, "other": 0},
 "full_verified_at": "2026-12-08T01:00:00Z"}
```

- 案 A・B でこの形を使うときは、(a)・(b) のとおり、`hash_fields` から `full_verified_at` と `paths` を外し、比べる項目を最上位に持ち（`path_states` など）、`refresh_value=True` にする。

- `adapter` は、full の読み取りで、`path.adapter` のキーの文字列の末尾（`key-vim.host.BlockHba-vmhba1` の `vmhba1`）から取る。パスの名前の形（1.1）には頼らない。リンクは解決しない（1.2）。`hostBusAdapter` は、アダプタの一覧の確認に使うだけにする。
- `state` は `pathState` を使う。`MultipathInfo.Path.state` と `isWorkingPath` は記録しない（B の道具で値が違わなければ、後で決める）。
- `counts` は、5 つの値（`standby`・`active`・`disabled`・`dead`・`unknown`）と `other` で数える。5 つの値は `collectors/storage_paths.py` の `PATH_STATES` に固定で持ち、pyVmomi の列挙からは作らない（版で列挙が増えても、保存の値の形を変えないため）。
- `policy` は読んだ値をそのまま入れる。検証用の実機では `FIXED`（`VMW_PSP_` の接頭辞なし）だった。`storageArrayTypePolicy`（SATP）は返らなかった（1.5）。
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

**ばたつきの扱い（変化の行の上限）: 実装しない（2026-12-10 の決定）。** 下の推す案（1 回の観測の上限・ばたつき中の開始と終了の行・1 時間あたりの上限・`paths_flap_state`）は作らない。理由: PR E3 で測った値では、ばたつきの行はパス 1 本あたり 1 日 288 行（1 回 1 行に 1 日の回数を掛けた値）で小さい。大きいのは一斉の障害（500 × 800 で、落ちる回と戻る回に 40 万行ずつ、1 回の障害で 80 万行）だが、それは障害の記録そのもので、間引くと「どのパスが同じ時刻に落ちたか」が失われる。行の量は保持期間の削除で抑える（500 × 800 で 80 万行の削除が 11〜13 秒。SQLite で、測る道具の 1 回の `DELETE` で測った値で、アプリの定期削除の経路ではない）。full の読み取りの側の抑え（窓の中で 2 回まで・1 回の要求の上限）は PR E3 で入れた（2.5 の末尾）。再検討の条件: 保持期間の削除が間隔の内に終わらない、または DB の大きさが問題になる規模の報告があったとき。以下は、そのときのために残す元の案である。
- **1 回の観測の上限:** 変化の行は、1 回の観測で 1 ホストあたり最大 50 件とする。超えた分は、1 件の要約の行にする（`kind = summary`、要素は `{host_moid}/*`、`new_value` に `{"omitted": n}`）。
- **時間の方向の上限:** 1 つのパスが、ばたつきの窓（既定 1 時間）の中で 3 回以上変わったら、そのパスを「ばたつき中」にする。ばたつき中に入った時点で、`new_value` に `{"flapping": "start"}` を含む行を 1 件書く。ばたつき中の変化は行にせず、回数だけを数える。窓の間、変化が無くなったら、`{"flapping": "end", "changes": n}` の行を 1 件書いて、ばたつき中を抜ける。
- **1 時間あたりの上限:** 1 ホストあたり、1 時間に書く変化の行を最大 200 件とする。超えた分は、その時間の終わりに 1 件の要約の行にする。
- **数える値の置き場所:** パスごとの直近の変化の時刻（窓の中の分だけ）と、ばたつき中の回数は、`inventory_storage_sync_states` の `paths_flap_state`（ホストごと、JSON）に持つ。変化の表を検索しない。
- 2 回の観測で同じ状態が続いたときだけ確定する方法は、確定までの遅れと引き換えになる（8 章の 4）。
- light の間隔より短いばたつきは、観測では見えない。イベントに任せる。

**持ち越し:** 接続していないホストは、今の値と `verified_at` を変えない（構成の記録と同じ規則）。

**vCenter の入れ替わり:** `paths_instance_uuid` が変わったら、E2 のジョブのキーの集合（`storage.lun`。案 C なら `storage.path` も）の今の値を消して、やり直す。`storage.mount` は E1 のジョブが自分の列 `mount_instance_uuid` で判定し、自分のキーだけを消す（実装済み）。E2 も自分の列 `paths_instance_uuid` を持ち、`mount_instance_uuid` とは共有しない（調整役の決定、8.3）。`apply_entity_states` の `reset=True` は、渡した規則のキーの行だけを消す（`services/entity_state.py:353-355`）。ほかのジョブのキー（VM とホストのジョブ、C の `storage.nfs`）の行は消さない。

**有効フラグ:** 設定 `storage_paths_enabled` を持つ。既定は 8 章の 14 で決める。構成の読み取りのフラグ（`inventory_config_enabled`）とは独立にする。

**要素ごとの持ち越し（E2 で決める）:** E1 は、読めなかったデータストアと `mountInfo` の無いマウントを、前の値を観測に入れて保存した後に `verified_at` を前の時刻に戻す回避策で、要素ごとに持ち越している（`services/storage_mounts.py`）。この回避策では、持ち越した要素も「要素の半分以上が変わった」の警告の分母に数えられる。E2 で、要素ごとの持ち越し（例: `ObservedEntity` に `(key, element)` の集合を足す）を保存の関数に足すかを決める。

**収集の状態:** `inventory_storage_sync_states` の `paths_instance_uuid`・`paths_first_success_at`・`paths_last_started_at`・`paths_last_success_at`・`paths_last_failure_at`・`paths_last_error`・`paths_last_warning`・`paths_last_warning_at`・`paths_full_read_at`（ホストごと、JSON）・`paths_flap_state`（ホストごと、JSON）・`paths_unmapped`（ホストごと、JSON。対応に無い名前の集合のハッシュと件数）を持つ。時刻の意味は、Issue #564 の計画の 4.1 と同じにする。`*_last_started_at` は最後に成功した観測の読み始めの時刻（成功のときだけ書く）、`*_last_success_at` はその観測の完了の時刻である。持ち越しを判定するときは、行の `verified_at`（読み始めの時刻）を `*_last_started_at` と比べ、`*_last_success_at` とは比べない（2.3 の `mapping_*` も同じ）。

**警告:** 1 回の観測で、比べた要素が 20 以上あり、半分以上が変わったら、`paths_last_warning` に残す（Issue #564 の計画の数え方と同じ）。ファブリックの障害では、要素で数えても警告が出る。これは意図した表示とし、文言を「ストレージのパスの状態が、比べた N 個の LUN のうち M 個で変わった」とする。

**スレッドと停止、模擬のモード:** 2.3 と同じである。ジョブ専用の読み取りの枠とロックを持ち、停止の待ちの合計を増やさない。`settings.mock_mode` では、模擬のホストに、共有の LUN 2 つ（パス 2 本ずつ）とローカルの LUN 1 つを返す。

**保持:** 変化の行の保持期間は、Issue #564 の計画の、キーの種類ごとの保持期間に従う（8 章の 11）。今の値は時刻では消さず、対象や要素が見えなくなったときと CASCADE で消す。

**実装での決定（PR E2a）:** E2 を、full だけの E2a と、light を足す E2b に分けた（調整役の決定）。E2a で決めたこと・計画と違うことは次のとおり。

- **保存の形は案 C（S1）。** キーは `storage.path`（値 `{"state", "lun", "adapter"}`、`hash_fields=("state",)`、`refresh_value=True`）と `storage.lun`（値 `{"lun_type", "operational", "policy", "path_count"}`、値の全体で比べる）。規則は `collectors/storage_path_values.py` の `STORAGE_PATH_RULES` の 1 か所に置く。どちらも `removal_summary_over=20`（rescan などで 1 回に 20 件を超えて消えたら要約の行 1 件）。S1 は利用者の確認待ち。
- **間隔。** ジョブは light の間隔（`storage_paths_interval_seconds`、既定 300 秒）で動き、毎回ホストの一覧（`name`・接続の状態・メンテナンスモード）を読む。full は、初めてのホストと、最後の full から `storage_paths_full_interval_seconds`（既定 3600 秒）を過ぎたホストだけを 1 台ずつ読む。E2b までは、変化の記録の細かさは full の間隔である。
- **保存の範囲（`apply_entity_states` の引数 `moids`）。** 計画では保存の関数を変えないとしていたが、このジョブは毎回一部のホストしか読まないため、保存の関数に範囲の引数を足した。範囲を渡すと、範囲の外の行と変化の行には触れず、範囲の中で観測に無い要素は `removed` になり、範囲の中で観測に無い対象の行は変化の行なしで消える。引数を渡さない既存の呼び出しの挙動は変わらない（テストで固定）。範囲を渡したときの今の値の読み込みは 500 件ずつ。
- **消えたホストの行は、このジョブが消す。** 毎回のホストの一覧に無いのに `storage.path`・`storage.lun` の行が残るホストを範囲に足し、変化の行なしで消す（600 秒の同期のほかの状態と同じく「消すだけ」）。ホストが 0 台の応答で行が残っていれば、失敗（`EntityStateReadMissing`）にして消さない。
- **読めないホスト。** 接続していない・メンテナンスモードのホストは読まず、値をそのまま残し、`paths_full_read_at` から外す（戻ったらすぐに読み直す）。`config.storageDevice` が missingSet のホスト・`scsiLun` があるのに `multipathInfo` が返らないホスト（`missing`）と、前の行があるのに LUN が 0 件のホスト（`empty`）は、値を持ち越し（範囲に入れない）、`paths_full_read_at` を進めない。前の行が無い LUN 0 件のホストは、0 件として時期を進める（警告にしない）。名前の無いパスは記録せず数える（`unnamed_paths`）。
- **読めないホストの後回し（レビューの S1・M2 で改めた）。** full に失敗したホストと持ち越したホストを、プロセスの中の `_retries`（続けての回数と最後に試した時刻）に覚え、初めてのホスト・期限の来たホストのすべてより後ろに、最後に試した時刻の古い順で並べる。読み直しの間隔は回数で延ばす（ジョブの間隔の 2 の累乗倍、上限は full の間隔）。記録は読めたとき・一覧から消えたとき・読めない状態（切断・メンテナンスモード）になったとき・vCenter が入れ替わったときに外し、時間では消えない（読めない状態と入れ替わりは PR #640 の指摘で足した。読めない状態から戻ったホストは次の回に読む）。時間切れの途中の結果には、先に失敗したホストも入れる（同じく PR #640）。状態の遷移ごとの表は `docs/development/backend-internals.md`。前は同じ組の中で後ろに回すだけで、1 時間で記録が消えたため、毎回失敗する 3 台が先頭に並ぶと、続けての失敗の打ち切りでジョブ全体が止まり続けた。計画の「残りの時間の 1/4」の取り分は作っていない。再起動の後の初めの回は、失敗の続くホストも初めてのホストに並ぶ（健全なホストの読み直しが 1 回遅れることがある）。
- **成功と失敗（レビューの S1）。** ホストの一覧を読めた回は、full が 1 台も読めなくても成功として記録し、読めた分・消えたホストの掃除・時期を保存する。読めていないホストの台数は毎回 `paths_last_warning` に残す（「full を読めていないホストが N 台あり、間隔を延ばして読み直します。」）。一覧を読めない回だけを失敗にする。
- **時期の判定（レビューの M1）。** 判定はジョブの時刻、`paths_full_read_at` と `verified_at` は読み始めの時刻で、読み始めは数秒遅れる。そのままだと full の間隔が「full の間隔＋ジョブの間隔」になるため、判定にジョブの間隔の半分の余裕を持たせた（読み直しの間隔も同じ）。
- **時間の上限。** 読み取りの上限は `min(INVENTORY_SYNC_TIMEOUT_SECONDS, storage_paths_interval_seconds)`。新しいホストの full は、上限の `min(60 秒, 上限の半分)` 前までにだけ始める（1 台の要求は途中で止められないため）。読めたホストの分は保存し、残りは次の回に回す（警告に台数）。最後の要求が上限を過ぎても返らないときも、読めた分を保存し、返らなかった 1 台を失敗に数える（レビューの M3。途中の結果は `ReadProgress` に置き、要求中のホストは `read_host_pages` の `on_request` で知る）。
- **要求する項目（レビューの M4）。** `scsiLun`・`multipathInfo` だけ（`PATH_FULL_PATHS`）。`hostBusAdapter`（iSCSI のターゲットのアドレスなど）は E2a で使わないので受け取らない。E2b・E3 で要るなら、そのとき足す。
- **1 回に読む台数の上限（レビューの M7）。** 設けない。要求は 1 台ずつ順に送るので同時の負荷は増えず、上限は 1 周を延ばすだけである（理由と、ホスト 100 台・500 台の見積もりは運用ガイド）。
- **作らなかったもの。** light・PDL と APD のイベントによる full（E2b）、ばたつきと上限・`paths_flap_state`（E3）、`paths_unmapped` と要約 1・2（案 C では要らない）、8 章の「共有の LUN で `localDisk` と `local` が一致しない件数を警告に残す」（E3 に回す）。値の大きさの上限は既存の要素の上限（512 文字を超えるパスの名前はハッシュ）に任せた。
- **F2 への申し送り。** `paths_last_success_at` は、読んだホストが 0 台の回（時期の来たホストが無い回・full が 1 台も読めなかった回）でも進む。画面で記録の範囲や新しさを示すときは、ホストごとの `verified_at` か `paths_full_read_at` で持ち越しを判定する。
- **E2b への申し送り。** light（`config.multipathState`）では `lun`・`adapter` が取れない。`storage.path` は `refresh_value=True` なので、light の値をそのまま渡すと `lun`・`adapter` が None で上書きされる。前の値を混ぜて渡すか、規則を分ける。また「見えない要素を消さない」観測（light に出ないパスを `removed` にしない）には、`apply_entity_states` にさらに引数が要る（範囲の `moids` だけでは表せない）。
- **足したもの。** 収集の状態の `paths_object_count`（保存後の `storage.path` の行の数。その vCenter の全ホストの分）。警告の文言はパスの本数で「ストレージのパスの状態が、比べた N 本のパスのうち M 本で変わりました。」（LUN も同じ形）。
- **漏れの守り。** `tests/test_storage_nfs_not_exported.py` に `storage.path`・`storage.lun` と規則の名前を足した。パスの名前（IQN・WWN・アドレスを含む）は LLM・調査資料の出力・通知に渡さない。ログは件数だけ。（注記 2026-12-10: 利用者が、Issue #555 の生成に限り匿名化して送ると決めた。チャットとダイジェストには引き続き渡さない。扱いは [llm-investigation-summary](2026-12-08-llm-investigation-summary.md) の 2.4.2（パスの名前は `vmhbaN:CN:TN:LN` の形だけをトークンにして送る））

**実装での決定（PR E2b）:**

- **前提の確かめ（事実）。** 1 台のホストの light と full のパスの名前を比べる `compare_light_and_full`（件数だけを返す。保存しない）を足し、検証用の実機で流した。結果は light・full とも ok、パス 1 本が一致、light だけ・full だけとも 0、名前の形は runtime。**確かめたのはホスト 1 台・パス 1 本の環境だけ**で、マルチパス・FC・iSCSI では確かめていない。vcsim の `multipathState` はパスを返さない（前提が崩れる環境。vcsim のテストで、この場合の動きを確かめる）。有効にする前の手順は運用ガイドに書いた。
- **読み方（レビューの S1 で改めた）。** full を読んだことのある読めるホスト（同じ vCenter のときだけ）の `config.multipathState` を 20 台ずつ読む。1 回の読み取りは次の順に進む（レビューの S1 で改めた）。(a) 初めてのホスト・期限の来たホスト・前の回から持ち越した full の要求と PDL・APD のイベントのホスト・読めないことが続くホスト（読み直しの間隔が過ぎたもの）の full（E2a の並びと時間の上限・余裕・再試行の規則のまま）、(b) 残りの時間の半分までで light（(a) に並んだホストは除く）、(c) この回の light が頼んだ full（残りの時間）。(a) は light より前に済むので、light の 1 要求が HTTP のタイムアウトまで返らなくても、(a) の full は飢えない。(b) の半分の上限は新しい要求を始めないだけで、始まった要求は止められないため、(c) を始められない回もある。そのときは要求を持ち越し、次の回の (a) で、light より前に読む（要求は 1 回分待つだけ）。確かめたテスト: `test_slow_light_does_not_take_the_time_of_the_due_full`（light の 1 要求が上限の直前に返っても (a) は読める）、`test_light_uses_at_most_half_of_the_rest_and_requested_full_still_runs`（(b) と (c) の配分）、`test_request_left_by_a_slow_light_is_read_before_the_light_next_run`（(c) を始められなかった要求を次の回の (a) で読む）、`test_job_reads_due_full_first_then_light_then_requested_full`（順序と直列化）。最初の実装（e9f0ad73）の「残りの半分までで、light が full の時間を食い尽くさない」は、始まった 1 要求を止められないので成り立たなかった。
- **保存（`ObservedEntity.keep_unseen` を足した）。** 名前が保存済みの `storage.path` と一致するパスの `state` だけを、`lun`・`adapter` を今の値から写して渡す。`storage.lun` は `carry_over`、`storage.path` は `keep_unseen`（観測に無い要素は値も `verified_at` も残し、`removed` と要約の行を書かない）。`keep_unseen` は対象ごとなので、同じ呼び出しで full の対象と混ぜられる。引数を渡さない既存の呼び出しの動きは変わらない（既定は空）。変化の行は light の時点で作り、full がそのあと同じ状態を読んでも、ハッシュが同じなので二重にならない。light が頼んだ full を同じ回の (c) で読めたホストは、light の観測を先に保存してから full を当てる（light が見た障害が同じ回の full の回復で消えないように。PR #643 の指摘 1。状態が違えば 2 行が時刻の順に、同じなら 1 行）。(a) で full を読むホストは light を読まない。
- **full の要求。** (1) light と保存済みでハッシュ（`state` だけ）が違うパスがある、(2) 名前の一覧が食い違う（light だけの名前・light に無い名前。記録しない LUN のパスは full の結果から覚えて除く）、(3) 最後の full の後に PDL・APD のイベント（障害パターン `pdl`・`apd-timeout`・`apd-repeated` の種類、ホストを指す役割）がある。(3) はイベントの収集に手を入れず、保存済みのイベントの表を full の間隔だけさかのぼって読む。(3) と前の回から持ち越した要求は (a) に、初めて・期限の来たホストの後ろ、読めないことが続くホストの前に、要求の古い順に並べる（調整役の文面では (3) も light の後だったが、light が毎回遅いと (3) が毎回始まらないので light の前にした）。(1)(2) はこの回の (c) で読み、読めなければ持ち越す。E2a の並び・読み直しの間隔・時間の上限・M1 の余裕はそのまま。読めないことが続くホストは要求があっても間隔に従う。今より先（ジョブの間隔の半分を超える）の時刻のイベントは、集計の前に除く（`test_future_events_do_not_request_a_full`）。
- **名前の食い違いの上限（計画からの追加）。** 食い違いでは行を作らず消さず、full を正とする。full を読んだ後も同じ食い違い（要約のハッシュが同じ）が残るホストは要求せず、台数を警告に残す（名前は出さない）。食い違いの中身が変われば 1 回だけ要求する。回数を数えないので、溢れない。
- **light の失敗と後回し（レビューの S1 (c)・N1）。** full の時期・`_retries`・要求には影響させず、台数を警告に残す。失敗（要求の失敗・missingSet・時間切れで返らなかった要求）は、最後に失敗した時刻だけを `light_failed_at` に覚え、次の回の light の後ろに回す（回数を累乗しない）。打ち切り・時間の上限で要求しなかったホストと応答に無かったホストは `light_skipped` に数え（失敗にしない）、次の回に先に読む。light の並びは、最後に light か full でパスの状態を読めた時刻（`light_read_at`）の古い順で、まだ読んでいないホストが先、失敗したホストは後ろ（PR #643 の指摘 2。それまでは失敗の記録の無いホストを moid の順に並べており、要求しなかったホストが先に読まれる保証は無かった）。1 回に 20 台しか読めない配分でも 60 台を 3 回で 1 回ずつ読む（`test_light_order_puts_failed_hosts_last_and_unread_hosts_first`、`test_light_reads_every_host_in_turn_when_only_part_fits_in_a_run`、`test_hosts_left_by_a_light_abort_are_read_before_the_hosts_read_last_time`）。
- **時間切れ（レビューの S1 (d)）。** 途中の結果に、(a) の前に due を、light の途中なら要求中のホストを失敗・要求していないホストを読まなかったとして載せ、保存まで流して警告に台数を残す（`test_timeout_during_the_light_is_saved_with_the_due_full_and_light_failures`、`test_timeout_before_any_full_is_saved_as_a_success_with_the_unread_count`）。light の途中の時間切れでも、読めた light で変化を記録したホストは full の要求を持ち越す（`test_light_change_seen_before_a_timeout_requests_a_full_next_run`）。
- **light の `verified_at`（レビューの N4）。** light で新しくなったパスの行の `verified_at` は、パスの `state` だけを確かめたことを表す。`lun`・`adapter` と LUN の新しさは、`storage.lun` の行の `verified_at` と `paths_full_read_at` で見る。
- **F2 への申し送り（E2b）。** 画面でパスの新しさを示すときは、上の `verified_at` の意味に従う（パスの行だけが新しく、`storage.lun` が古いホストは、light だけで確かめている）。
- **記録（`_light_memory`）。** vCenter ごとに、まだ読めていない要求の時刻、要求中の食い違いの要約（要求した full を後の回に読んだときに after_full へ移す）、full の後の食い違いの要約、記録しない LUN のパスの名前、light に最後に失敗した時刻だけを持つ（どれもホストごとに 1 つで、ホストの数で頭打ち）。full を読めたとき・ホストが消えた・読めない状態になったとき・vCenter が入れ替わったときに外す。削除・無効にした vCenter の分は、`_retries` とともにジョブの回ごとに外す（E2a の `_retries` にも無かった掃除を足した）。回数は持たない（増え続けないことをテストで確かめる）。
- **費用。** 比べるために、毎回 vCenter の保存済みの `storage.path` の要素とハッシュを全部読む（2.5 の目安でパス 8,000 行）。PR E3 で測った（SQLite、500 台 × 800 本で 6 秒以内。運用ガイド）。
- **食い違いの要約の時点。** full の後の食い違いの要約は、その回の full の前の保存済みの名前と light を比べたもの。その full で保存済みの名前が変わると、次の回の要約が違い、もう 1 回だけ full を要求する（2 回で止まる）。
- **イベントの時計。** イベントの時刻は vCenter・ESXi の時計なので、時計がずれていると、ずれの分だけ full を続けて要求する。

**実装での決定（PR E3）:** 調整役の決定で、計画の E3 を、記録を落とさない E3（測定・full の要求の抑え・食い違いの警告）と、変化の行を間引く E3b に分けた。

- **量と時間の測定（事実）。** `scripts/measure_storage_paths.py` が、合成のホストを返す読み取りで本体の `sync_storage_paths_once` を回し、段ごとの秒数と行数を出す。SQLite・開発機で、ホスト 500 台 × パス 16・100・400・800 本を測った（表は最終のコードの 1 回。ほかの日の回と、ほかのコマンドが重なった時間で、最大で約 5 倍の揺れがあった）。いちばん重いのは全ホストの全パスが一斉に落ちる回で、要求の上限を入れる前は 500 × 800 で 121 秒（保存 117 秒。450 台の full を同じ回に保存）、入れた後は 81 秒（保存 76 秒。full は 50 台、残りは light の 40 万行の変化の記録）、レビューの直しの後の回は 29 秒（保存 28 秒。同じ量で、回による揺れ）だった。残りの 450 台はその後 1 回 50 台ずつ読み、落ちた回を含めて 10 回目に要求が 0 台になった（どの規模でも同じ。落ちた次の回で再起動を挟んでも同じ。変化の行から要求を戻す照会は 500 × 800 で 0.3 秒）。合成の LUN の `operational` はパスに合わせる（全部 dead なら `lostCommunication`）ので、変化の行には LUN の行も入る（一斉に落ちた回で 1 万行。この対応は道具の作りで、実機の LUN の状態は確かめていない）。読み取りの時間は含まず、読み取りと保存を合わせて間隔を超えるかは測っていない。保存の間は vCenter ごとのロックを持つ（コードからの推定。ほかの保存の待ちは測っていない）。変化の無い回の時間は、light で読めたパスの行の `verified_at` の書き換えが大半で、パスの本数に比例する（500 × 800 で 13〜26 秒）。保存済みのハッシュの全件の読み込みは 4.7 秒以内、PDL・APD のイベントの問い合わせは 0.05 秒以内、共有とローカルの食い違いの照会は 0.8 秒以内だった。値の表と、測っていない値（PostgreSQL、vCenter の読み取り、実機の名前の長さ、1 日を通した行数）は運用ガイドに書いた。既定の間隔で回らない規模は無かったので、設定の上限・間引き・索引は足していない。一斉に落ちる回の重さは、要求で読む full の上限（下）で抑えた。行数は抑えない（E3b は見送り）。
- **ばたつくホストの full の要求（計画からの追加。2026-12-10 の決定で改めた）。** light の状態の変化で頼む full を、ホストごとに、窓（`change_full_interval`: full の間隔の 4 分の 1 とジョブの間隔の大きいほう、既定 15 分）の中で `CHANGE_FULLS_PER_WINDOW`（2 回）までにした。1 回落ちて戻っただけの回復は、落ちた回と戻った回の両方で full を読み、LUN の状態が遅れない。3 回目からは窓が明けるまで見送り、見送ったホストは `LightMemory.deferred` に入れて、窓が明けた最初の回に (a) で 1 回 full を読む（見送ったまま状態が落ち着いたホストの LUN を、full の間隔まで読まないままにしない。読んだ full も窓の回数に数える）。変化の行は抑えない。見送った台数は警告とログ（`throttled`）に残す。名前の食い違いと PDL・APD のイベントの要求は窓の対象にしない（上限の内で読む。下）。窓が明けた見送りも上限の内で読み、見送った時刻の古い順に並べる（待つあいだに再び変わっても古いほうの時刻）。再起動の直後の最初の回は、保存済みの変化の行と `paths_full_read_at` から、変化のあとに full を読めていないホストを要求に戻す（`_unread_changes`。同じ回の (c) で読んだホストを戻さないよう、読み取りの時間の上限の差を空ける）。記録はホストごとの時刻 2 つまで（`LightMemory.change_requested_at`）と見送りの時刻 1 つで、増え続けない。ほかの記録と同じく、消えた・読めないホストと入れ替わった vCenter の分を外す。
- **要求で読む full の上限（2026-12-10 の決定）。** light・イベントの要求・窓が明けた見送りで読む full を、1 回に合わせて `REQUESTED_FULLS_PER_RUN`（50 台。設定にしない）までにした。(a) で持ち越した要求を要求の古い順に上限まで読み、(c) はその残りの台数まで読む。超えた分は `requests` に持ち越す。初めてのホスト・期限の来たホストには掛けない（E2a の決定のまま）。PDL・APD のイベントのホストは障害の合図なので、要求の中で先頭に、イベントの時刻（アプリの時刻で頭打ち）の古い順に並べ、持ち越しの要求より先に読む（持ち越しが上限を埋め続けても押し出されない）。イベントのホストも上限の内で読み、50 台を超える（全ホストの APD など）ときは古い順に次の回へ回す。full を読めばそのホストの合図は消える（最後の full の後のイベントだけを数える）ので列は進み、持ち越しの要求も読む。イベントが毎回新しく出続けるホストが 50 台以上あり続けると、light の持ち越しの要求は full の期限まで読まれない（期限の full は上限の外で読むので、そこで LUN を読む。受け入れる）。（PR E3 のレビューで改めた。前は、イベントの要求の時刻が毎回その回の時刻になり、持ち越しが 50 台以上あり続けると押し出されて、full の期限まで読まれなかった。）根拠（SQLite、500 × 800、全パスが一斉に落ちた回の保存）: 上限の前は full 500 台（期限の 50 台と要求の 450 台）と light の変化 450 台で 117 秒、上限の後は full 50 台と light の変化 500 台で 76 秒だった（どちらも測った値。117 秒は light の 36 万行の変化の記録を含む）。差から、full の保存は 1 台あたり約 0.1 秒（引き算で出した値で、light の台数も 50 台違うので目安。レビューの直しの後の回では、期限の来た full 450 台と light 50 台の保存が 11.6 秒で、1 台あたり約 0.03 秒だった。上限の前の 117 秒とこの回の 28 秒の差なら約 0.22 秒で、回による揺れを含めて 1 台あたり約 0.03〜0.2 秒の幅がある。どの値でも要求の 50 台の保存は約 2〜11 秒）。要求の 50 台なら、full の保存は約 5 秒、読み取りは 1 台 1〜3 秒の仮定（測っていない）で 50〜150 秒で、時間切れ（既定 300 秒）の内に収まる見積もりである。ただし、この見積もりは要求の 50 台だけのもので、初めてのホスト・期限の来たホストの full は上限の外で同じ回に重なる。パスの変化は、一斉の変化でも light でその回に全部記録し、LUN の読み直しだけが数回に分かれる。溜まっている台数は警告に残す。(a) と (c) を別々に 50 台にしなかったのは、合わせて 100 台になると読み取りが時間切れを超えうるため。
- **`localDisk` と `local` の食い違い（8 章の「決まらないもの」の E2 の側）。** この回に full で保存した `storage.lun` の要素と、開いている `inventory_datastore_devices` の要素を比べる。`naa.`・`eui.` の LUN で、ホストが修飾つきでデータストアが修飾なし、またはその逆を、ホストごとの LUN を単位に数え、件数だけを警告に残す。ホストの `localDisk` が None の LUN は数えない（`HostPathValues.unknown_local`）。データストアの側の `local` が None のときは、対応の表に要素しか残らないので区別できない（PR E3 のレビュー）。共有の LUN では確かめていない（検証用の実機はローカルの LUN 1 つで一致した）。
- **行の量（E3b の判断に使った値）。** 測った値: パス 1 本が落ちて戻ると 2 行、全パスが一斉に落ちて戻ると落ちる回と戻る回にそれぞれ全パスの本数（500 × 800 で 40 万行）と、full で読んだ LUN の行（全ホスト分で 10 万行。合成のデータの値）、1 回の障害で約 100 万行。保持期間の削除は 80 万行で 11〜13 秒、LUN の行を含む 100 万行で 14 秒（測る道具の 1 回の `DELETE`。アプリの定期削除の経路ではない）。掛け算で出した値: パス 1 本が回ごとに変わり続けると 1 日 288 行、30 日で 8,640 行、50 台なら 1 日 14,400 行。ばたつきが無い回は、変化の行は増えない。

### 2.6 変化の見せ方（PR F）

- 構成の差分の欄とカードには出さない。構成の変更のイベントのカードは、パスの変化を扱えないため（1.3）。
- 新しい API: `GET /api/inventory/storage/path-changes?vcenter_id=…&host_moid=…&from=…&to=…`（viewer 以上）。変化の行を新しい順（`observed_at` の降順、同じ時刻は `id` の降順）に最大 200 件と総数で返す。`paths_first_success_at` より前の期間は、「記録を始めていない」と返す。
- タイムライン: `TimelineImpactSection` の中に、ホストで絞ったときだけ「ストレージのパスの変化」の区画を足す。最大 50 件とし、総数を出す。構成の差分の欄とは別の区画にする。要約の行とばたつきの行は、それと分かる文言で出す。
- 調査資料の出力には、F の後の別の作業として扱う。本書では含めない。

**実装での決定（PR F1a）:**

- **分け方（計画からの変更）:** F1 を F1a（マウント）と F1b（PDL の照会の画面。Issue #573 の PR の後）に分けた。LUN とパスの変化、`paths_first_success_at` より前の期間、要約の行とばたつきの行、`storage_paths_enabled` が無効のときの見え方は F2 に送った。区画の名前は「ストレージのパスの変化」ではなく「マウントの変化」にした（F1a はマウントだけを出すため）。
- **API（計画からの変更）:** `path-changes` は作らず、`GET /api/inventory/storage/mounts?vcenter_id=…&(host_moid=…|datastore_moid=…)&from=…&to=…`（viewer 以上）にした。ホストかデータストアのどちらか 1 つを渡し（両方・どちらも無しは 422）、今のマウントの状態（`mounts`、200 件まで、`mounts_total`）と、期間に変化の幅が重なる変化（`changes`、新しい順〔`observed_at` の降順、同じ時刻は `id` の降順〕に 200 件まで、`changes_total`）を返す。ホストが起点の変化は今の `entity-state-changes?key=storage.mount` でも読めるが、要素（データストアの moid）に名前が付かないため、ホストが起点もこの API で返し、データストアの名前を 1 回の問い合わせで付ける（関係の記録に無ければ moid）。データストアが起点の照会は Issue #553 の詳細画面でも使う。収集の状態は `mount_*`（`status`・`first_success_at` など）、記録の始まり（`recorded_since`）は `mount_first_success_at` と保持期間の始まりの遅いほうで、`entity-state-changes` と同じ関数で決める。moid の引数は PR #632 の `api/query_validation.py` と同じ規則で制御文字を拒む（1〜256 文字）。
- **索引:** データストアが起点の読み方（要素で引く）のために、`inventory_entity_states (vcenter_id, key, element)` と `inventory_entity_state_changes (vcenter_id, key, element, observed_at)` を足した（マイグレーション `g562a1b2c3d4`）。今の索引は moid が先頭で、要素だけでは使えない。SQLite の `EXPLAIN QUERY PLAN` で使われることをテストで固定した。SQLite で 12.8 万行（ホスト 64 × データストア 2,000）のとき、データストアで引く照会は索引なしの 31 ms から 3.5 ms になった。要注意のホストの届かないマウントの問い合わせには効かない（すべてのマウントの行が vCenter とキーに当たるため。索引ありで 188 ms、なしで 106 ms）。
- **要注意のホスト:** 理由 `mount_inaccessible` を足した（`mounted is True and accessible is False`）。項目に `inaccessible_mount_count`（既定 0）を足し、データストアの名前と NFS の接続先は返さない。マウントのジョブが無効のときは古い値で要注意にしない。持ち越しはマウントの行の `verified_at` と `mount_last_started_at` で判定する。JSON の値での絞り込みは SQLite と PostgreSQL で同じ結果になることをテストで固定した（値に `mounted`・`accessible` を書くのは `storage.mount` の正規化だけで、真偽値か None）。マウントの行をすべて読んで Python で判定する案と比べ、件数が多いときに速い JSON の絞り込みを選んだ（128,000 行で 188 ms と 897 ms。SQLite）。今は要注意のホストの API を読む画面は無い。
- **設定の画面:** vCenter の一覧の収集の状態に「ストレージの記録」の 1 欄を足した。普段は「マウント: 最後の成功 …・n 件」「LUN の対応: 最後の成功 …・n 件」の 1 行ずつで、失敗・警告がある行だけ詳細を折りたたんで添える。両方とも無効（接続かジョブ）なら「無効（…）」の 1 行にする（レビューで、2 つの欄に分けると一覧の行が main の 198 px から最大 608 px まで高くなったため。まとめて 1920 px で 276〜318 px）。`mount_enabled`・`mapping_enabled` の無い古い応答では出さない。
- **タイムライン:** 影響範囲の中、関係の変化の後に「マウントの変化」の折りたたみを足した。起点がホストかデータストアのときだけ出し、開いたときだけ読み、閉じて開き直したら読み直す。読み込みと失敗は一覧の状態の共通部品（`useListLoad`・`ListState`）で出す（失敗は alert と再試行、読み込み中は `aria-busy`）。50 件まで出し、総数は今の期間で読み終えたときだけ見出しに出す。文言は「届かなくなった（理由）」「届くようになった」「届かないまま理由が変わった（前 → 今）」「マウントが外れた」「マウントされた」「マウントの記録が無くなった」など。記録が無効・失敗が続くときも保存済みの変化は隠さず注記を添える（構成の差分と同じ）。最新の記録で届かないマウントの件数を添える（0 件なら出さない）。構成の差分の欄とは混ぜない。
- **画面写真:** F1 の画面写真（利用者ガイドの `docs/images`）は、PR F1b の後にまとめて撮る。
- マウントの状態・変化は LLM・調査資料の出力・通知に渡さない（`tests/test_storage_nfs_not_exported.py` の許可の一覧は変えていない）。（注記 2026-12-10: 利用者が、Issue #555 の生成に限り匿名化して送ると決めた。チャットとダイジェストには引き続き渡さない。扱いは [llm-investigation-summary](2026-12-08-llm-investigation-summary.md) の 2.4.2・3.4）

**実装での決定（PR F1b）:**

- **入口（2026-12-10 の決定）:** タイムラインの検知のカードのうち、`subject` が `device` でデバイス ID を特定できたもの（今は PDL だけ。まとまりの「ホストごとの検知」の中のカードを含む）に、折りたたみ「このデバイスのデータストアと VM」を足した。まとまりの見出しのカードには出さない（ホストごとに照会の結果が違いうるため）。概要の要注意の区画のまとまりのカードからの入口は後続にする（Issue #573 の PR が触る `AttentionSection` と当たるため）。
- **照会の引数:** `at` は検知の `first_utc`、`host_moid` は検知の対象がホスト（`entity_type` が `HostSystem` か空）のときだけ渡す。開いたときだけ読み、閉じて開き直したら読み直す。読み込みと失敗は一覧の状態の共通部品（`useListLoad`・`ListState`）で出す（前の結果があっても、読み直しの失敗は alert と再試行で出す）。
- **文言（事実だけ）:** `not_recorded`（記録の始まりがあれば添える）、`unknown_device`、`host_required`、`stale`（最後の成功を添え、その時点までの記録を出す）。`stale` でデータストアが 0 件のときは、API は VM を照会しないので、「記録が止まっていたため、この時点でこのデバイスが載っていたデータストアは分かりません（最後の成功 …）」の 1 文だけにし、データストアの見出しと VM の欄を出さない（レビューの指摘。照会していないものを「無い」と言い切らない）。VM の欄はデータストアが 1 件以上あるときだけ出し、`vm_status` の `not_recorded`・`stale` と、0 件を読み分ける（`stale` で 0 件は「残っている記録では、…VM はありません」）。データストアの状態（5 通り）× 件数（0・1 以上）× `vm_status`（3 通り）の組は、`TimelineDeviceLookup.test.tsx` で固定した。ホストを渡したときの見出しは「このホストの VM（n 件）」。データストアの `scope` が `local` なら「（検知のホストで区別するデバイス）」を添える（「ローカル」と呼ばない。PR G と同じ）。時点の注記に、イベントは vCenter の時計、記録はアプリの時計であることを書く（8 章の「PDL の照会の時点」）。
- **多いとき:** データストアと VM は先頭の 10 件を出し、残りは「ほか n 件を表示」の折りたたみに入れる（VM 200 件でカードが数千 px 伸びないように）。中の折りたたみの開閉は、照会の開き直しとして数えない。
- **読み上げ:** 開閉の summary に、同じカードの「説明」の summary と同じ `aria-describedby` を付ける。再試行のボタンの名前にデバイス ID を入れる。
- **対応手順:** `services/diagnostics/procedures.py` の PDL の手順に、コマンドの前の段として、この照会を見る段（コマンドなし）を足した（2.4 の申し送り）。
- 照会の結果は LLM・調査資料の出力・通知に渡さない（画面だけ。API は PR D のまま）。（注記 2026-12-10: 利用者が、Issue #555 の生成に限り匿名化して送ると決めた。チャットとダイジェストには引き続き渡さない。扱いは [llm-investigation-summary](2026-12-08-llm-investigation-summary.md) の 2.4.2・3.4）

**実装での決定（PR F2）:**

- **API:** `GET /api/inventory/storage/paths?vcenter_id&host_moid&from&to`（viewer 以上。検証はマウントの照会と同じ）。`services/entity_state_views.get_storage_paths`。収集の状態は `paths_*`（`_recording` の振り分けに `storage.path`・`storage.lun` を足した）。応答は今の LUN（デバイス ID の順に 200 件まで。このホストのパスの行を値の `lun` で当てて状態ごとに数えた `path_states` つき）と `luns_total`・`paths_total`、期間に変化の幅が重なるパスと LUN の変化（新しい順に 200 件まで）と `changes_total`。変化の `key` は `path`／`lun`（キーの名前を応答のスキーマに書かない。漏れの守りのテストが、守る側の入口から届くモジュールでキーの名前を探すため）。問い合わせの数は件数で増えない。
- **パスの名前（2026-12-10 の決定、案 B）:** `path_name_shape` が `runtime`（`vmhbaN:CN:TN:LN`）の名前だけを返す。ほかの形は API が返さず、今の行の本数（`hidden_path_names`）と、返した変化のうちの件数（`hidden_change_names`）を返す。画面は「アダプター vmhbaN のパス」と書く（アダプターも `vmhba\d+` の形のときだけ返す）。
- **変化の値:** パスは `{state}`、LUN は `{operational, policy, path_count}`、要約の行は `{removed}` だけに絞る。切り詰めた値（要約に元の要素＝パスの名前の先頭が残る）は中身を返さない。
- **新しさ:** `full_read_at` はこのホストの `paths_full_read_at` の時刻、`paths_verified_at` はパスの行の `verified_at` の最新（light を含む）。`full_status` は `ok`／`delayed`（full の間隔とジョブの間隔の和より古い）／`skipped`（行があるのに full の時刻が無い。記録の回で接続中でメンテナンスモードでないと確かめられなかったホスト）／`not_read`。画面はこの 2 つの時刻を別の行に書き、light の時刻については「LUN とアダプターは一覧（full）を読んだときのもの」と添える。
- **画面（計画との差）:** F1a の区画（`TimelineMountChanges`）に混ぜず、影響範囲の中、マウントの変化の下に別の折りたたみ「パスと LUN の変化」（`TimelinePathChanges`）を置いた。起点がホストのときだけ出す。開いたときだけ読み、閉じて開き直したら読み直す。LUN と変化は先頭の 10 件を出し、残りは「ほか n を表示」の折りたたみ（中の折りたたみの開閉は読み直しに数えない）。
- **文言（事実だけ）:** 無効・未記録・失敗が続いている・full が遅れている・full の時刻が無い・full を読んだ記録が今は無い（消えたホストや vCenter の入れ替わりの後にも出るので「まだ読んでいない」と言い切らない）、を書き分ける。`delayed` は理由を書かない（台数が多いときや一斉の変化のあとは、full の読み直しが数回あとになって出ることがある。利用者ガイドに書いた）。「LUN はありませんでした」は `full_status` が `ok`／`delayed` のときだけ、「この期間に記録された変化はありません」は記録が動いているときだけ出す（期間が記録の始まりより前にかかるときは始まりを添える）。組は `TimelinePathChanges.test.tsx` で固定した。
- **今の値の見出し（レビュー）:** LUN の一覧の見出しは「今の LUN（n 件・パス m 本）」とし、「（表示中の期間ではなく、最新の記録の値）」を添える（同じ区画の PR G の「LUN（n 件）」は時点の値で、出どころも件数も違う）。デバイス ID は影響範囲の LUN のグループと同じ等幅（`timeline-impact__device`）で出す。
- **デバイス ID の守り（レビュー）:** デバイス ID は接頭辞（`STORAGE_ID_PREFIXES`）と形（`DEVICE_ID_PATTERN`）が合うものだけを返し、ほかは返さずに数える（`hidden_luns`・`hidden_change_devices`）。要約の行のしきい値は応答の `summary_over`（`REMOVAL_SUMMARY_OVER`）から書く。パスの行しか無いホストでも名前が moid にならないよう、対象の名前を引くキーに `storage.path`・`storage.lun` を足した（状態の API は今までどおりこのキーを受け付けない）。
- **出さないもの:** ばたつきの行（E3 の見送り中）は出さない。E3 は保存しておらず、このブランチにも入れていない（2026-12-10 の決定で F2 から外した）。マイグレーションは無い。
- **後続:** 概要の要注意の区画からの PDL の照会の入口（F1b の決定）。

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

**API・画面で決める必要があること（8.2 の G1〜G3。改訂 6 で推す案のとおり決まった。8.3）:**

- **G1 LUN の項目の形:** `InventoryImpactItem` は `InventoryTarget`（`moid`・`entity_type`・`name`）に `removed` を足した形で、`moid` は管理対象の moid を前提にしている。LUN は管理対象ではない。推す案は、`moid` に要素（デバイス ID、ローカルなら `{host_moid}/{デバイス ID}`）、`entity_type` に管理対象と重ならない値（例: `StorageDevice`）、`name` にデバイス ID を入れる、である。画面は、LUN の項目を対象の詳細へのリンクにも、タイムラインの絞り込みのボタンにもしない（LUN はタイムラインの対象にできない）。ローカルの要素 `{host_moid}/…` は、そのまま表示名にしない。表示はデバイス ID とし、ローカルであることは、修飾したホストの名前（`inventory_objects` から引く）を添えて示す。項目の型を分ける案（`device_id` の欄を持つ別の型）もある。
- **G2 記録の始まり:** 影響範囲の `recorded_since`（318〜322 行）は、関係の同期の最初の成功（と、イベントの保持期間の始まりの遅い方）で決まる。データストアの対応の記録の始まりは `mapping_first_success_at`（2.3）で、別の時刻である。推す案は、LUN のグループに、記録を始める前の時点かを示す欄（グループごとの `recorded_since`）を足し、対応の記録の前の時点では「LUN なし」と読み違えないようにする、である。LUN のグループの `recorded_since` は、全体の `recorded_since` と `mapping_first_success_at` の遅いほうにする（LUN をたどるには、関係〔ホストや VM からデータストア〕と対応の両方が要るため）。
- **G3 変化の一覧の上限:** 上の推す案（同じ上限 200 件）で足りるかは、対応の変化の頻度による。変化の多い環境が分かったら、種類での絞り込みの引数を足す。

D の照会（デバイスからデータストアと VM）と G（データストア・ホスト・VM から LUN）は、向きが逆の読み方で、同じ表 `inventory_datastore_devices` を使う。

**実装での決定（PR G）:**

- **置き場所（計画からの変更）:** LUN を読む関数は `services/inventory_impact.py` ではなく `services/storage_mapping.py` の `add_impact_luns` に置き、影響範囲の API のルート（`api/routes/inventory.py` の `/impact`）で、`get_inventory_impact` の結果に合わせる。影響範囲の本体で対応の表を名前で参照すると、`tests/test_storage_nfs_not_exported.py` の許可の一覧を広げることになるため。どちらのモジュールも、すでに許可の一覧と表を読むモジュールの一覧に入っている（一覧は変えていない）。影響範囲の本体（`get_inventory_impact`）を直接呼ぶ経路には `luns` は入らない（今は影響範囲の API のルートだけが呼ぶ）。
- **応答の形（計画からの変更。G1 の「項目の型を分ける案」。了承済み）:** `ImpactRelation` に `luns` を足して `groups` に入れるのではなく、別の任意の欄 `luns`（`status`・`recorded_since`・`last_success_at`・`items`・`total`）にした。項目は `element`（保存した要素）・`device_id`・`host_moid`・`host_name`。古い画面の zod は `relation` の値を固定しており、`groups` に知らない値が入ると応答全体を読めなくなる。知らない欄は読み飛ばされる（画面のテストで固定）。
- `luns` は、起点がデータストア・ホスト・VM で、影響範囲の状態がほかのグループを読む状態（`ok`・`stale`・`absent_at_time`）のときだけ返す。ほかは欄ごと返さない。対応のジョブが無効（`storage_mapping_enabled` が偽）で一度も成功していないときも欄ごと返さない（記録しない設定で「LUN（0 件）」と出さないため。レビューで追加）。時点は応答の `at`（影響範囲が丸めた後）を使う。
- **記録の始まりと状態:** `recorded_since` は、影響範囲の `recorded_since` と、PR D と同じ対応の記録の始まり（`mapping_first_success_at` と対応の保持期間の始まりの遅いほう）の遅いほう。その前の時点は `not_recorded`（項目は空）。対応のジョブの最後の成功から間隔の 2 倍を超えたら `stale`（項目は返す）。判定は PR D の照会と同じ関数（`mapping_recorded_since`・`mapping_stale`）にまとめた。
- **ホストで修飾した要素（計画に書いていなかったところ）:** 要素をホストで修飾するのはローカルのデバイスに限らない（2.2 の規則で、`naa.`・`eui.` でローカルでないもの以外のすべて。共有の VMFS に載る `t10.` の LUN や、`local` が分からない LUN も）。そのため文書と画面では「ローカル」と呼ばず、「ホストで区別するデバイス」「（ホスト: ホストの名前）」と書く。VM が起点のときは、その時点で VM が動いていたホスト（`vm_host`）で修飾した要素だけを返す（PR D の 8 章の 7 と同じ考え方。同じデバイスをホストの数だけ並べないため）。ホストが起点のときは、修飾なしの要素とそのホストで修飾した要素だけ。データストアが起点のときは、どのホストで修飾した要素も返す。このため、共有のデータストアが `t10.` などの LUN に載っていると、データストアが起点の一覧には、マウントしているホストの数だけ同じ LUN が並び、件数もその数だけ増える。ホストの前方一致は「moid/」までで区切り、`_`・`%` はエスケープする。
- 並びは要素の文字列の順（照合順序は PostgreSQL が `C`、SQLite が `BINARY`）。上限 200 件、`total` は切る前の数。同じ要素が 2 つのデータストアにあっても一度だけ数える。ホストの名前はまとめて 1 回で引き、記録に無ければ moid を入れる。
- **変化の一覧:** データストアが起点で期間を渡したときだけ、対応の行の開始と終了を種類 `datastore_lun` で足す。関係の変化と LUN の変化をそれぞれ時刻の順に 200 件まで読み、合わせて時刻の順に並べ直してから 200 件で切る（同じ時刻は関係を先に）。`total` は合わせた数。LUN の変化の始まりは、期間の始まりと LUN のグループの `recorded_since` の遅いほう。相手（`other`）は `moid` が要素、`entity_type` が `StorageDevice`、`name` がデバイス ID（ホストで修飾した要素なら「デバイス ID（ホストの名前）」）。データストアが起点で `luns` を返すときは、画面の要約を「期間中の変化（関係と LUN の開始・終了 n 件）」にする（LUN の変化が無いときの文言は変えない）。
- 問い合わせの数は件数で増えない（データストアが起点で 4、ホストで 3、VM で 4 増える。テストで固定）。
- 画面: ほかのグループの後ろに「LUN（n 件）」を出す。デバイス ID は等幅でそのまま出し、絞り込みのボタンにもリンクにもしない。ホストで区別するデバイスは「（ホスト: ホストの名前）」を添える。`not_recorded`・`stale` のときは説明を出し、`not_recorded` の見出しは件数を出さず「LUN（記録なし）」にする。ホスト・VM が起点で `ok` かつ 0 件のときはグループを出さない（NFS だけを使うホスト・VM で毎回「LUN（0 件）」を出さないため。画面の側で判定し、応答は変えない）。データストアが起点の 0 件は出す（NFS のデータストアでは 0 件になるが、対応が欠けていることに気づく材料になる）。6 件以上は折りたたみ、上限を超えたぶんは「ほか n 件」。
- 512 文字を超えてハッシュにした要素は `/` を含まないので、共有のデバイスとして出る（PR D と同じく、起きない見込み）。
- LUN のグループと変化は LLM と調査資料の出力に渡さない（調査資料の出力は影響範囲の本体を使わない）。（注記 2026-12-10: 利用者が、Issue #555 の生成に限り匿名化して送ると決めた。チャットとダイジェストには引き続き渡さない。扱いは [llm-investigation-summary](2026-12-08-llm-investigation-summary.md) の 2.4.3・3.4）

### 2.8 プラグイン API

- 本書では、プラグイン API（`packages/plugin-api`）を変えない。`PLUGIN_API_VERSION = 1` のままである（`packages/plugin-api/src/vcenter_event_assistant_plugin_api/__init__.py:31`）。
- 理由は Issue #564 の計画の 2.2 と同じである。`DataKind` は `event`・`metric`・`log` だけで、状態の種類を外部のプラグインに出す口はない（`__init__.py:32`）。状態を外部に出す必要が出たら、別の計画で扱う。

### 2.9 NFS のデータストア（改訂 5。決定 17）

**ここに書くのは設計の案である。** 型の定義（1.4）だけを根拠にしており、実機で値が入るかは 4.2 の 12〜14 で確かめる。結果で変わる箇所は 4.3 に書いた。

**LUN の代わりに何を要素にするか:** NFS には LUN もパスも無い。障害調査で知りたいのは「どのホストから、どのデータストアに届かなくなったか」と「同じ NFS サーバーを使うデータストアはどれか」である。そこで、次の 2 つを記録する。

| 記録 | キーと行 | 値の形（案） | 読む場所 |
|---|---|---|---|
| ホストごとのマウントの状態 | `storage.mount`。`moid` はホスト、要素はデータストアの moid | `{"datastore_type": "NFS", "mounted": true, "accessible": true, "inaccessible_reason": null, "access_mode": "readWrite", "mount_failed_reason": null, "vmknic_active": false}`（検証用の実機の NFS のマウントの値。1.5） | `Datastore.host[].mountInfo`（1.4）と `Datastore.summary.type` |
| データストアの接続先 | `storage.nfs`。`moid` はデータストア、要素なし（空文字） | `{"type": "NFS", "security_type": null, "protocol_endpoint": false, "remote_host": "…", "remote_path": "…", "remote_host_names": ["…"], "server_key": "…"}`（8.3 の N3 の決定により、接続先をそのまま保存する） | `Datastore.info.nas`（1.4） |

- **パスに当たるもの:** ホスト × データストアのマウントを、パスに当たるものとして扱う。VMFS の「LUN のパスが切れた」に当たるのが、NFS では「そのホストのマウントが `accessible = false` になった」である。NFS 4.1 の複数のサーバーのアドレス（`remoteHostNames`、セッションのトランキング）は、アドレスごとの状態が型に無い（1.4）。したがって、アドレスごとの到達は記録できない。数（`remote_host_names_count`）だけを持つ。
- **`storage.mount` は VMFS にも当てはめる:** `MountInfo` は種類によらない型で、`inaccessibleReason` に `PermanentDeviceLoss` と APD がある（1.4）。VMFS のデータストアでも、ホストごとの到達と理由を、LUN のパスとは別の見え方（vCenter のデータストアの見え方）で記録できる。行の数はホスト × マウントの数で、`storage.lun` より少ない見込みである。`datastore_type` は、画面と照会で NFS と VMFS を分けるために持つ。値は、同じ要求に `summary.type` を足して得る（C の値から引くと、E1 が C に依存し、C より先に作れなくなるため）。
- **比べ方:** `storage.mount` は、`mounted`・`accessible`・`inaccessible_reason`・`access_mode`・`mount_failed_reason`・`datastore_type` を比べる（`hash_fields`）。`numTcpConnections`（TCP の接続の数）は値に入れない（8.3 の N2）。`vmknic_active` は値に持つが、比べる項目に入れない（`refresh_value=True` で、変化の行を作らずに新しくする。`services/entity_state.py:71-91`。センサーの読み値と同じ使い方）。検証用の実機では、`vmknic_active` は偽のまま、マウントは `accessible=true` だった（1.5）。したがって `vmknic_active` は到達の指標ではない。`vmknicName` は環境の名前（VMkernel のポートの名前）なので保存しない。
- **読む間隔とジョブ:** `storage.mount` は、E1 のジョブが 300 秒ごとに、Datastore の `summary.type`・`summary.accessible`・`host` を 1 つの要求で読んで記録する（8.3 の N1）。データストアの数を D とすると、応答はマウントの数（D × 平均のホストの数）に比例する。検証用の実機では、データストア 3 つ・マウント 3 つの読み取りが 0.14 秒、JSON にした長さ 4,155 だった（`info` を含む。1.5）。大きな環境の量は確かめていない。`storage.nfs` は、C のジョブがデータストアの対応と同じ読み取り（3600 秒、2.3）で記録する。
- **応答と保存の量（E1 の実装の時点。測っていない推測）:** `HostMount` 1 件が XML で 0.4〜0.6 KB と仮定すると、データストア 2,000 × ホスト 64 で約 13 万マウント、1 回の応答が 50〜80 MB になる。保存は、比べる項目が変わらなくても `refresh_value` で毎回すべての行の値と `verified_at` を UPDATE する（13 万行なら 5 分ごとに 13 万行の UPDATE）。大きな環境では `STORAGE_MOUNT_INTERVAL_SECONDS` を延ばす。マウントの数が定数 `MOUNT_WARN_COUNT`（5 万。設定にはしない）を超えたら、記録は続けたまま、件数を入れた警告を収集の状態に残す。検証用の実機（ホスト 1 台・データストア 3 つ）では 1 回約 0.1 秒だった。
- **持ち越しと消え方:** データストアの読み取りが失敗したら、`storage.mount`・`storage.nfs` の行は持ち越す（閉じない）。`Datastore.host` からマウントが消えたら（データストアをホストから外した）、`storage.mount` の要素を消し、`kind = removed` の行を書く（Issue #564 の 3.5）。ホストが接続していないときは、そのホストの `storage.mount` は持ち越す（vCenter の見え方が古い可能性があるため）。E1 の実装では、さらに次の 2 つを持ち越す（Opus のレビューで追加）。ホストは返ったのにデータストアが 0 件の応答（権限の欠け・応答の欠け）は、前回の行があれば 1 回目はすべて持ち越して警告を残し、2 回続いたら記録する（印は `mount_empty_held`。`ZERO_GUARDED_KEYS` と同じ考え方）。マウントの一覧に出たのにホストの応答に無いホスト（応答の不整合）は、前回の行があれば持ち越し、台数を警告に残す（600 秒の同期の `carry_over_unreported` と同じ考え方）。
- **値の上限:** `storage.mount` の値は小さいので、既定の上限（1,024 バイト）に収まる見込みで、要約は要らない。`storage.nfs` は接続先をそのまま保存する（8.3 の N3）。`remotePath` の長さは確かめていない（検証用の実機の道具は長さを出していない）ので、`storage.nfs` の上限は 4 KB とし、超えたら `remote_path` を省いて `remote_path_omitted: true` にする要約を推す（C の PR で決める）。
- **同じサーバーをまとめる鍵（`server_key`）:** 小文字にした `remoteHost`。`NFS41` で `remoteHostNames` があれば、それを小文字にして並べ替え、`,` でつないだもの。`collectors/storage_paths.py` の `nfs_server_key` に置き、道具と C が使う。IP アドレスと名前で同じサーバーを指している場合は、別の鍵になる（名前の解決はしない）。

**PDL・APD との関係:**

- NFS には SCSI の PDL は無い。D の照会（デバイス ID からデータストアと VM）は、NFS には当てはまらない。
- NFS の障害は、データストアを起点にたどる。データストアからホストと VM へは、今の影響範囲（`_DATASTORE_GROUPS`、1.4）でたどれる。`storage.mount` の変化（どのホストで、いつ `accessible` が偽になったか）を、タイムラインの区画（F）に出す。
- NFS の切断のイベント（`esx.problem.vmfs.nfs.server.disconnect` など）が、本文にデータストアやサーバーの名前を持つかは確かめていない（11 章）。NFS の APD（ESXi が NFS にも APD の扱いを持つこと）と、`inaccessibleReason = AllPathsDown_*` が NFS のマウントで出るかも確かめていない。
- 利用者が、どの NFS サーバーの障害かを特定するには、接続先（`remoteHost`・`remotePath`）が要る。8.3 の N3 で、そのまま保存すると決めた。同じサーバーを使うデータストアは `server_key` でまとめる。

**範囲に入れないもの:** NFS のデータストアの影響範囲マップの LUN の欄（2.7）には何も出さない（NFS には LUN が無い）。NFS サーバーを影響範囲のグループにすることは、別に考える（9 章）。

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

改訂 6 で、検証用の実機の結果（1.5）により、表を 2 つに分けた。

**この環境で決まったもの:**

| 確かめた結果 | 決めたこと |
|---|---|
| `multipathState` が値を返し、light と full のパスの名前の集合が一致した | light を使う（2.5。決定 1 のとおり） |
| 9 つのパスがどれも拒まれなかった（`InvalidProperty`・`InvalidType` なし） | `info` を読む 1 段の読み取りのままにする（2 段にしない） |
| `diskName` が `canonicalName` と一致した（`match=exact`） | 2.3 の対応を、そのまま使う。形の違う値は件数を警告に残す |
| `localDisk` と `VmfsVolume.local` が一致した（`local_agreement=agree`） | 2.2 の 1 つの規則（`device_element`）のまま |
| `pathState` は `active` だけで、列挙に無い値は無かった | `PATH_STATES` の 5 つと `other` のまま |
| `MountInfo` の各項目が返った（`accessible`・`inaccessibleReason`・`mountFailedReason`・`vmknicActive`・`numTcpConnections`） | `storage.mount` の値の形は 2.9 のとおり。返らないときは `null` にする規則を残す |
| `vmknic_active=false` で `accessible=true` だった | `vmknic_active` を比べる項目に入れない（2.9、8.3 の N2） |
| `numTcpConnections` は 3 回とも 1 だった | 値に入れない（8.3 の N2。1 台・3 回では「平常時に変わらない」とは言えないため、決定を変える根拠にしない） |
| NFS の `summary.type` は `NFS`、`info` は `NasDatastoreInfo` だった | 2.9 のとおり `info.nas` から `storage.nfs` を作る |
| データストア 3 つの読み取りが 0.14 秒・JSON にした長さ 4,155 | `storage.mount` は 300 秒ごと（8.3 の N1） |

**この環境では決まらないもの:**

| 確かめられないこと | 決まるまでの扱い |
|---|---|
| パスの名前が UID の形で長いか（FC・iSCSI） | 値の上限は 2.5 のとおり。案 C ならパスごとの値で、上限の問題は小さい |
| 共有の LUN で `localDisk` と `local` が一致するか、`diskName` に区画の番号が付くか | 一致しない・形が違う件数を、C と E2 で警告に残す（E2 の側は PR E3 で足した。2.5 の「実装での決定（PR E3）」） |
| 複数のパスで、light と full のパスの名前の集合が一致するか | 2.5 の案 C の前提。E2 の着手の前に決める（8.3 の S1） |
| パスやマウントが切れたときの値（`dead`・`AllPathsDown_*` など）、届かないときに `info.vmfs` が欠けるか | 2.3・2.9 の持ち越しの規則のとおり（閉じない） |
| NFS 4.1 の `type` と `remoteHostNames` | `nfs_server_key` は `NFS41` を想定して作った。単体テストだけで確かめた |
| `remotePath` の長さ | `storage.nfs` の上限と要約は C の PR で決める（2.9） |
| LUN 1,000・パス 4 本の環境の量、SOAP の通信量 | LUN とパスの記録は既定で無効（8.3 の決定 14） |

## 5. PR の分け方と順序

改訂 6 で、小さく、早く届く順に組み直した（レビューの指摘）。使われない API だけの PR は作らない。

| PR | 内容 | 目安の行数 | 依存 |
|---|---|---|---|
| A | 本書 | 本書だけ | なし |
| B | 実機の確認の道具（4 章。NFS とマウントの項目を含む）、共有のモジュール `collectors/storage_paths.py`（パスの一覧、full の正規化、`device_element`、`nfs_server_key`、`PATH_STATES`）、単体テスト | 1,500〜1,700（実装済み） | A |
| E1 | ホストごとのマウントの状態（`storage.mount`、2.9）: Datastore の `summary.type`・`summary.accessible`・`host` を 300 秒ごとに読むジョブ、規則（今の `apply_entity_states` で表せる）、収集の状態の表 `inventory_storage_sync_states`、模擬のモード、停止、テスト、マイグレーション。既定で有効 | 450〜550 | B |
| C | データストアと LUN の対応（表 `inventory_datastore_devices`、2.3）と NFS の接続先（`storage.nfs`、2.9）: 読み取り、表、収集の状態、保持、模擬のモード、停止、テスト、マイグレーション。既定で有効 | 600〜700 | B（E1 の後なら収集の状態の表を使う。先なら C で作る） |
| D | PDL の照会の API（2.4）、テスト、利用者ガイドの一文 | 350〜450 | C |
| G | 影響範囲マップへの LUN（2.7）: 影響範囲の API が `inventory_datastore_devices` から LUN のグループと変化を返す、`ImpactRelation` の `luns`、画面、テスト | 400〜500 | C（D と並べられる） |
| E2 | LUN とパスの light と full（2.5）、変化の行の仕組み（推す案 C なら `storage.path`・`storage.lun` の規則）、PDL・APD のイベントによる full、設定 `storage_paths_enabled`（既定で無効）、模擬のモード、停止、テスト | 600〜700 | E1、8.3 の S1 の決定 |
| E3 | ばたつきと上限（1 回の観測あたり、1 時間あたり、ばたつき中の開始と終了の行）。推す案では `StateKeyRule` に上限の項目を足す | 300〜400 | E2 |
| F1 | マウントの変化の一覧の API（2.6）、タイムラインの区画、画面、利用者ガイド、画面写真。実装では F1a（マウント）と F1b（PDL の照会の画面）に分けた | 400〜500 | E1 |
| F2 | LUN とパスの変化を F1 の一覧と区画に足す、ばたつきの行の表示、利用者ガイド | 250〜350 | E2（E3 の後なら要約の行も） |

- E1 は、今の `apply_entity_states` の規則（`hash_fields`・`refresh_value`）だけで作れ、C の前に出せる。NFS とデータストアの到達の変化が、最初に届く。
- C は、Issue #564 の決定を待たずに進められる。D と G は C の後に進められる（D と G は互いに依存しない）。D で、PDL の受け入れ条件（デバイスからデータストアと VM まで）を、E2 より先に満たせる。
- E2 は既定で無効なので、検証環境で確かめられない量の問題（8.3 の決定 14）を本番に持ち込まない。
- `storage.mount`・`storage.path`・`storage.lun` の規則は E1・E2 で `ENTITY_STATE_RULES` とは別の規則の集合として足し、`storage.nfs` の規則は C で足す（7 章の 11）。

### 各 PR のテスト

- **B:** 道具の出力に、デバイス ID・名前・moid・NFS のリモートのホスト名とパス・WWN・IQN・iSCSI のアドレスが含まれないこと（`--show-ids` を付けたときはデバイス ID の形の値だけ。接頭辞が無い値やホスト名・IP アドレスの形の値は `id=other` に数える）。出力の件数と分布を、フィクスチャで確かめる。`serialize_retrieve_call`（`tests/collectors/conftest.py:45`）で、道具の要求が直列化でき、`pathSet` が list であること、ホストのパスを読む要求のホストが 1 台であることを確かめる（PR #399 の注意）。拒まれたパス（`InvalidProperty`・`InvalidType`）があっても残りを読むこと、ほかの例外では止まること、missingSet を別に数えること、空の `diskName` を `absent` に数えること、同じ NFS サーバーの 2 つのデータストア（大小文字の違いを含む）を 1 つのサーバーに数えること。共有のモジュールの単体テスト（`tests/collectors/test_storage_paths.py`）で、full の正規化、値の形、要約の 2 段、`device_element` の規則とホスト側・データストア側の一致、`nfs_server_key`、`PATH_STATES` が固定の 5 つであることを確かめる。
- **E1:**
  - `storage.mount` の要素がデータストアの moid であること、`datastore_type` を `summary.type` から取ること。
  - `vmknic_active` だけが変わっても変化の行を書かず、今の値は新しくなること（`refresh_value`）。`numTcpConnections` を保存しないこと。
  - `accessible`・`inaccessible_reason` が変わったら変化の行を書くこと。マウントが消えたら `removed` の行を書くこと。
  - データストアの読み取りの失敗と、接続していないホストの持ち越し。
  - 項目が返らないとき（古い版）に `null` にすること。
  - 保存のときだけ `_locks[vcenter_id]` を取り、読み取りの間は取らないこと。`verified_at` が読み始めの時刻であること。
  - `instance_uuid` が変わったら、E1 のキーの行だけが消え、VM とホストのジョブのキーの行は残ること。
  - 要求の直列化、`pathSet` が list であること。模擬のモードと停止。
- **C:**
  - `diskName` の規則（一致、区画の番号の付いた形、空）。
  - 要素の決め方（`device_element` を使うこと。`naa.`・`eui.` で `local` が偽か None は修飾なし、`local` が真は修飾、`t10.`・`mpx.` は `local` によらず修飾、修飾が要るデータストアを 2 台がマウントしているときはホストごとの要素、`cdrom` の除外、小文字にそろえる）。ホストの読み取りの規則と同じ要素が出ること（E2 と共通のフィクスチャ）。
  - 開いた行と閉じた行（観測に無いものだけ閉じる。関係の表には書かない）。
  - 読み取りの失敗、`summary.accessible` が偽、`info.vmfs` が無い場合の持ち越し（閉じない）。
  - `instance_uuid` が変わったら、やり直す。保存のときだけロックを取ること。
  - 要求の直列化、`pathSet` が list であること。
  - 模擬のモードで、模擬の対応が入ること。停止の後に、新しい読み取りを始めないこと。
  - vcsim では、データストアの対応は、読み取りが通ることだけを確かめる（対応は確かめられない、1.2）。
  - NFS: `NasDatastoreInfo` から `storage.nfs` を作ること（接続先をそのまま、`server_key` は `nfs_server_key`）、`nas` が無いときと読み取りの失敗の持ち越し、`userName` と `vmknicName` を保存しないこと、`remotePath` が長いときの要約。
  - PostgreSQL の名前には `postgres` を入れ、新しいテストのファイルを `.github/workflows/ci.yml` の該当の手順に載せる（`tests/test_ci_postgres_local.py` が載せ忘れを確かめる）。
- **D:** 時点の判定（`at` の前後、`valid_to` の境界）、`datastore_status` と `vm_status` の組み合わせ（データストアは `ok` で VM は `not_recorded` の場合を含む）、`unknown_device`、ローカルの形のデバイス ID と `host_moid` からの要素の組み立て（`device_element`）、`naa.` の接頭辞でも `local` が真で修飾つきで保存された対応を `host_moid` つきで引けること、同じ対応を `host_moid` なしで引くと `host_required` になること、`host_moid` による VM の絞り込み、デバイス ID の大文字と小文字の違い、権限（`tests/test_route_policy.py` の書き方）。
- **G:** 起点ごと（データストア・ホスト・VM、クラスタとネットワークは LUN のグループなし）の LUN のグループ、時点の境界（`valid_from`・`valid_to`）、ホストが起点のときにほかのホストのローカルの LUN を混ぜないこと、上限と総数、`datastore_lun` の変化、LUN のグループの `recorded_since` が全体の `recorded_since` と `mapping_first_success_at` の遅いほうであること（G2）、LUN の項目がリンクにも絞り込みのボタンにもならず、ローカルの要素をそのまま表示名にしないこと（G1）、画面のラベルと zod。
- **E2（推す案 C のとき）:**
  - light の観測で `storage.path` の状態だけを比べ、`lun` と `adapter` を今の値から写すこと。`storage.lun` を持ち越し、LUN の要素が消えないこと。
  - full の観測で、パスの状態の変化の行の `changed_after` がそのパスの前の `verified_at`、`operational` の変化の行の `changed_after` が前の full の時刻になること（full → light → light → full の順で確かめる）。
  - 1 回の full でパスと `operational` が両方変わったとき、行が別のキーで 2 件以上になること。
  - light に full に無い名前が出たら、full を要求すること。再スキャンでパスの名前が変わったときの `removed` と新しい行、`removal_summary_over` による 1 行の要約。
  - `adapter` を `path.adapter` のキーの文字列の末尾から取ること。
  - PDL・APD のイベントで full を要求すること。
  - `storage_paths_enabled` が既定で無効であること。
  - `paths_instance_uuid` が変わったら、E のキーの行だけが消え、ほかのキーの行は残ること。保存のときだけロックを取ること。
  - 要素の長さ（512 文字）。時刻の意味（構成の記録と同じ）。模擬のモードと停止。
  - 収集の失敗の型を足す場合は、`tests/test_collection_error_records.py` と、画面の `frontend/src/utils/collectionErrorMessage.ts` の文言を同じ PR で直す。
  - 案 A・B を採る場合は、改訂 5 の E のテスト（`full_verified_at`、群ごとの `changed_after`、要約 1・2、`paths_unmapped`）を E2 の計画に戻す。
- **E3:** 1 回の観測の上限（50 件を超えると `summary` の行になる）、ばたつき中の開始と終了の行、1 時間あたりの上限。上限の項目を足した `StateKeyRule` で、VM とホストのジョブのキーの振る舞いが変わらないこと。
- **F1:** API の応答（新しい順、上限と総数）、記録を始める前の期間の扱い、タイムラインの区画が構成の差分の欄と混ざらないこと、画面の確かめ（`docs/development/frontend.md`）。
- **F2:** LUN とパスの変化が F1 の一覧と区画に入ること、`paths_first_success_at` より前の期間の扱い、要約の行とばたつきの行の表示、`storage_paths_enabled` が無効のときの見え方。

## 6. 負荷の測り方

- 道具（B）で、ホストごとに light と full の時間と大きさを測る。
- 本番の light と full は、1 周の時間を記録する（`paths_last_success_at` の差）。1 周が、light の間隔の半分を超えたら、間隔を延ばすか、full の頻度を下げる。
- メモリは、full の 1 台分の応答が、ホストの数に関係なく一定に収まることを、テストで確かめる（同時に読むのは 1 台だけ）。
- 大きな環境（LUN 1,000 以上）の測定は、検証環境が無い。検証用の実機は LUN 1 つ・パス 1 本で、外挿の元にならない（1.5）。そこで、LUN とパスの記録は既定で無効にし（8.3 の決定 14）、有効にした環境で 1 周の時間と行の数を収集の状態に残して確かめる。
- 道具の `json_bytes` は、読んだ値を JSON にした長さで、SOAP の通信量ではない（`docs/operations/backend-operations.md`）。

## 7. Issue #564 の計画に求めること（突き合わせの結果）

本書の PR E が使う表について、Issue #564 の計画（`docs/plans/2026-12-08-entity-state.md`）の改訂 2 に、次を入れた。両方の計画書で同じ内容になっていることを、改訂 2 の時点で突き合わせた。

| 項目 | 決めたこと | Issue #564 の計画の場所 |
|---|---|---|
| 1. 要素の列 | `element`（512 文字）。一意キーは `(vcenter_id, moid, key, element)`。Issue #562 の要素は本書の 2.2 の規則（ホストの修飾つき、要約は `{host_moid}/*`）。512 文字を超える値は SHA-256 の先頭 32 文字 | 3.5、4.1 |
| 2. キーごとの規則 | キーごとに、履歴を残すか、比べ方、持ち越し、値の上限、変化の行に書く内容、保持期間を決める | 3.5 |
| 3. 要素の消え方 | 対象が見えていて要素が消えたら、今の値の行を消し、`kind = removed` の行を書く。Issue #562 では、full の観測でだけ要素を消す（本書の 2.5） | 3.5 |
| 4. 消す処理の範囲 | 保存の関数は、呼び出し元のジョブが書くキーの集合だけを対象にする。再設定（`instance_uuid`）、要素の消去、対象の消去のすべてに当てはまる | 3.4、3.5、4.1 |
| 5. 値の上限 | キーごとに決める。既定は 1,024 バイト、`storage.lun` は 16 KB。今の値は切り詰めず、キーごとの要約に置き換える。切り詰めるのは変化の行の Text だけ | 3.5、2.3 の 15 |
| 6. 変化の行の形（改訂 6: 今の保存の関数では表せない。2.5 の案 A〜C で選ぶ） | キーごとに、変化の行に書く内容を決めてよい。`storage.lun` は変わった項目だけ。一部の項目を少ない頻度でしか確かめないキーでは、その項目の `changed_after` を、その項目を最後に確かめた時刻にする（`storage.lun` の全体の読み取りだけの群は `full_verified_at`。群ごとに行を分ける） | 3.4、3.5 |
| 7. 要約とばたつき | `kind` に `summary` を加える。ばたつきの印は値の JSON の中に入れる（列は足さない） | 4.1 |
| 8. 収集の状態 | `inventory_sync_states` の `state_*` は VM とホストのジョブ専用。Issue #562 は独自の表 `inventory_storage_sync_states` を使う | 4.1、4.3 |
| 9. 警告の判定 | キーごとに、比べた行（`storage.lun` では要素）に対する割合で数える。ストレージの障害では警告が出るが、意図した表示とする | 2.3 の 12、4.3 |
| 10. 保持期間 | キーの種類ごとに保持期間を設定できるかは、Issue #564 の 2.3 の 17 で利用者が決める。決まるまでは、`storage.lun` も `inventory_state_retention_days` に従う | 2.3 の 17、4.2 |
| 11. 規則の置き場所（改訂 5、41b10412 で確かめた） | Issue #564 の保存の関数 `apply_entity_states`（`services/entity_state.py:339`）は、規則の集合（`rules`）を引数に取り、その集合のキーの行だけを対象にする（同 353 行）。今の `ENTITY_STATE_RULES`（同 138 行）には `storage.*` の規則は無く、モジュールの説明（6 行）も `storage.lun` の行に触れないと書いている。したがって、E は `storage.lun`・`storage.mount` の規則の集合を、C は `storage.nfs` の規則を自分で持ち、`ENTITY_STATE_RULES` には足さない（VM とホストのジョブが Issue #562 のキーを消さないため）。Issue #564 の計画の変更は要らない。**改訂 6 で改めた:** `storage.mount`（E1）と `storage.nfs`（C）は今の規則で表せるが、改訂 5 の `storage.lun` の形（群ごとの `changed_after`、変わった項目だけの行、1 回の観測を 2 行に分けること、light だけの観測で要素を消さないこと、ばたつきと上限）は表せない（2.5）。推す案 C（キーを分ける）なら、E2 は今の規則で作れ、E3 で上限の項目を `StateKeyRule` に足す（Issue #564 の計画の 3.5 に、追記が要る）。案 A・B を採るなら、Issue #564 の計画の変更の範囲はそれより大きい | 本書の 2.5・2.9 |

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
| 9 大きな環境の受け入れ条件 | 実機 1 台の値からの外挿で受け入れとし、前提を計画書に書く（**改訂 6:** 検証用の実機は LUN 1 つ・パス 1 本で、外挿が成り立たない。8.3 の決定 14） |
| 10 保存先 | 案 B（Issue #564 の決定と同じ） |
| 11 保持期間 | 変化の行もデータストアの対応も 30 日（変化の行は `inventory_state_retention_days` の 1 つで消す） |
| 12 影響範囲マップ | **LUN を影響範囲マップの関係に入れる**（推す案は「入れない」）。PR G を範囲に含める。画面・API・変化の一覧の変更を伴う |
| 13 イベントでの読み直し | PDL・APD のイベントが届いたホストの full を読む。冗長性のイベントは、種別の名前を実機で確かめてから加える |
| 14 有効フラグの既定 | 対応は既定で有効。パスは、B の結果で量が見積もりに収まれば既定で有効、収まらなければ既定で無効（**改訂 6 で変更:** パスは既定で無効。8.3） |
| 15 照会の画面 | API を先に作る（PR D）。画面は F で扱う |
| 16 道具のデバイス ID | 既定で出さず、`--show-ids` を付けたときだけ出す |
| 17 対象のデータストア | **NFS も含める**（推す案は「VMFS だけ」）。NFS で読むプロパティと値の形、パスに当たるものの扱いは未設計で、改訂で決める。vSAN は Issue #568 で扱う |
| 18 道具の実行 | **Claude が、アプリのコードの経路で検証用の vCenter に直接つないで流す**（推す案は「利用者が実行する」）。vCenter Lookup Bridge は使わない。接続先は登録済みの vCenter の名前から読む（PR B の着手のときに決まった）。出力に名前・moid・デバイス ID を出さない方針（8 章の 16）は変えない |

### 8.2 改訂 5 で出た論点

決定 12・17 を本文に反映するときに、次の論点が出た。**改訂 6 で、すべて決まった（8.3）。** 下の表は改訂 5 のときの選択肢と推す案の記録である。

| 論点 | 選択肢 | 推す案 |
|---|---|---|
| N1. マウントの状態（`storage.mount`）を読む間隔 | E のジョブで light と同じ 300 秒 ／ C のジョブで対応と同じ 3600 秒 | 300 秒（E）。NFS の切断は LUN のパスの変化と同じく時刻が大事で、3600 秒では区間がぼやけるため。B の結果で `Datastore.host` の読み取りが大きければ 3600 秒に移す（4.3） |
| N2. NFS の TCP の接続の数（`numTcpConnections`） | 値に入れない ／ 入れて比べない（`hash_fields`） ／ 入れて比べる | 入れない。平常時も変わる見込みで、障害の判断には `accessible` と理由で足りるため。B の結果で値が安定していれば見直す |
| N3. NFS のリモートのホストとパスを保存するか | (a) `remoteHost`・`remotePath`・`remoteHostNames` をそのまま `storage.nfs` に保存する ／ (b) 保存しない（種類・数・セキュリティの方式だけ） ／ (c) 照合用のハッシュだけを保存する | (a)。同じ NFS サーバーを使うデータストアをまとめること（サーバーの障害の影響範囲）は、名前が無いとできない。データストアやホストの名前はすでに DB に保存しており、同じ扱い（画面と API の権限の内側で見せ、LLM には渡さない。渡すときは Issue #555・Issue #557 で匿名化を決める）にする。`userName`（Kerberos の利用者名）は保存しない。道具の出力には出さない（4.1） |
| G1. 影響範囲の LUN の項目の形 | `InventoryImpactItem` に要素を入れる（`entity_type` を `StorageDevice` など） ／ LUN 専用の項目の型を分ける | 前者（2.7）。画面の変更が少なく、項目の並びと総数の扱いを今のグループと同じにできる |
| G2. LUN のグループの記録の始まり | グループごとの `recorded_since` を足す ／ 足さない（全体の `recorded_since` だけ） | 足す（2.7）。データストアの対応の記録の始まりは関係の同期と別の時刻で、記録の前の時点を「LUN なし」と読み違えないため |
| G3. 変化の一覧の LUN の変化 | データストアが起点のときに `datastore_lun` の変化を同じ一覧（上限 200 件）に入れる ／ 入れない | 入れる（2.7）。変化の多い環境が分かったら、種類での絞り込みを足す |
| E1. 失敗したホストの後回しの仕組み | `services/inventory.py` の内部の関数（`_read_order` など）を共通の場所に出して使う ／ E のジョブに同じ規則を置く | E の PR の実装で決める（大きな設計の変更ではないため、決定は E の PR の説明に書く）。2.5 の「読み取りの載せ方」 |

### 8.3 改訂 6 で決まったこと（2026-12-09）

**利用者の決定:**

| 論点 | 決定 |
|---|---|
| N3 NFS の接続先 | (a) `remoteHost`・`remotePath`・`remoteHostNames` をそのまま `storage.nfs` に保存する。データストアの名前と同じ扱いで、閲覧者以上に API と画面で返す。LLM（チャット、ダイジェスト）には渡さない。`userName` は保存しない。理由: 利用者が、どの NFS サーバーの障害かを特定できるようにするため。同じサーバーをまとめる鍵は、小文字にした `remoteHost`（`NFS41` で `remoteHostNames` があれば、小文字にして並べ替えたもの。`nfs_server_key`） （注記 2026-12-10: 利用者が、Issue #555 の生成に限り匿名化して送ると決めた。チャットとダイジェストには引き続き渡さない。扱いは [llm-investigation-summary](2026-12-08-llm-investigation-summary.md) の 2.4.2・3.4） |
| 12 影響範囲マップの LUN（再確認） | LUN は専用の表（`inventory_datastore_devices`）から読み、影響範囲の API と画面に LUN のグループとして出す（2.7 の形） |
| 14 有効フラグの既定（変更） | **`storage_paths_enabled`（LUN とパスの記録）は既定で無効にする。** マウントの状態（`storage.mount`）と、データストアと LUN の対応（`storage_mapping_enabled`）は既定で有効。理由: 検証環境では、共有の LUN、複数のパス、量を確かめられないため。8.1 の決定 9（実機 1 台の値からの外挿で受け入れとする）は、LUN 1 つ・パス 1 本の値では成り立たない（1.5） |

**調整役（コーディネーター）が、推す案のとおり決めたもの:** 利用者への報告が要る。

| 論点 | 決定 |
|---|---|
| N1 マウントを読む間隔 | 300 秒（E1） |
| N2 TCP の接続の数 | 値に入れない。`vmknic_active` も比べる項目に入れない（到達の指標ではない。1.5） |
| G1 LUN の項目の形 | （PR G で変更し、了承済み）`groups` には入れず、別の任意の欄 `luns`（項目は `element`・`device_id`・`host_moid`・`host_name`）にした。古い画面の zod は `relation` の値を固定しており、`groups` に `luns` が入ると影響範囲の応答全体を読めなくなるため（知らない欄は読み飛ばされる）。LUN の項目は絞り込みのボタンにせず、ホストで修飾した要素をそのまま表示名にしない（2.7 の「実装での決定」） |
| G2 記録の始まり | LUN のグループごとの `recorded_since` を足す。値は全体の `recorded_since` と `mapping_first_success_at` の遅いほう |
| G3 変化の一覧の LUN の変化 | データストアが起点のときに `datastore_lun` の変化を同じ一覧に入れる |
| E1 失敗したホストの後回し | E2 の PR の実装で決め、PR の説明に書く |
| 届かないマウントを要注意のホストに出すか | `attention/hosts` の理由には E1 では足さない。F1 か Issue #553 で、条件 `mounted is True and accessible is False`、持ち越しは `mount_last_started_at` で判定する形で足す（F1a で足した。読む画面は無く、API だけ） |
| マウントの収集の状態の画面 | 設定の画面に出すのは F1 で行う（API は E1 で返す。F1a で、対応の記録の状態と合わせて出した） |
| `instanceUuid` の列 | E2 は `paths_instance_uuid` を自分で持ち、E1 の `mount_instance_uuid` と共有しない（2.5） |

**未決（E2 の着手の前に決める）:**

| 論点 | 選択肢 | 推す案 |
|---|---|---|
| S1. `storage.lun` の保存の形 | 案 A 保存の関数を広げる ／ 案 B 変化の行を E が自分で書く ／ 案 C キーを分ける（2.5） | 案 C。複数のパスの環境で light と full の名前の集合が一致しないなら、light では `storage.path` も持ち越す。**案 C で実装（PR E2a）。利用者の確認待ち** |

## 9. 範囲外（後続）

- アラートの条件（「パスが切れたら通知」）と通知先。Issue #576（TSF-16）の範囲である。本書の PR には含めない。
- 対象の詳細画面での LUN の表示。Issue #553 の範囲である。
- vVol・vSAN のデータストア。対象外である。vSAN の障害は Issue #568（TSF-08）で扱う。NFS は決定 17 で対象に入れた（2.9）。
- NFS サーバーを影響範囲マップのグループにすること、NFS サーバーのアドレスごとの到達（2.9）。別に考える（N3 で接続先は保存すると決めた）。
- マルチパスのポリシーを変えたときの、構成の差分の扱い。構成の記録の計画書の 8 章で範囲外にした。本書は、ポリシーを LUN の項目として記録するだけである（8 章の 6）。
- NVMe の名前空間（`nvmeTopology`）と、PSA のプラグイン（`plugStoreTopology`）。対象外である。
- プラグイン API への公開（2.8）。
- LLM への受け渡しと匿名化。`services/llm/llm_anonymization.py` の `_MOID_PATTERN`（40〜43 行）は `naa.*` に当たらない。今は、影響範囲も構成の差分も LLM に渡していないため（`services/chat`・`services/llm`・`services/digest` に参照がない）、すぐには問題にならない。Issue #555 と Issue #557 で渡すときに、デバイス ID・WWN・IQN・表示名の扱いを決める。NFS の接続先は、8.3 の N3 で LLM に渡さないと決めた。（注記 2026-12-10: 利用者が、Issue #555 の生成に限り匿名化して送ると決めた。チャットとダイジェストには引き続き渡さない。扱いは [llm-investigation-summary](2026-12-08-llm-investigation-summary.md) の 2.1・2.4.2（デバイス ID は区分 `device` のトークンにする））
- 調査資料の出力への変化の追加（F の後の別の作業）。
- light の回に、読めたパスの行の `verified_at` を全部書き換える重さ（500 × 800 で 13〜26 秒。PR E3 で測った値）を減らすこと（変化の無いときは書かない、など）。PR E3 では変えない（2026-12-10 の決定）。
- 「LUN の関係で、TSF-13 のまとめる処理をする」こと。TSF-13（Issue #573）は、本書の C と D の成果（デバイス ID の対応と時点の照会）を使う。

## 10. リスク

- **`multipathState` が環境によって使えない:** 検証用の実機では値が返った（1.5）。ほかの環境で返らなければ、full の読み取りの頻度が上がり、量が増える（3.1）。8 章の 1 で選び直す。
- **`diskName` と `canonicalName` の形が違う:** 検証用の実機では一致した（1.5）。共有の LUN や区画の番号の付いた形では確かめていない。違えば対応が取れないので、件数を警告に残す（4.3）。
- **共有とローカルの判定の食い違い:** ホストの読み取り（`localDisk`）とデータストアの読み取り（`local`）で判定が違うと、PDL の照会の要素が合わない。検証用の実機ではローカルの LUN 1 つで一致した。共有の LUN では確かめていない。
- **LUN とパスの量が分からない（改訂 6）:** 検証用の実機は LUN 1 つ・パス 1 本で、大きな環境の量を外挿できない。LUN とパスの記録を既定で無効にする（8.3 の決定 14）。
- **保存の形の決定の遅れ（改訂 6）:** `storage.lun` の保存の形（8.3 の S1）が決まるまで、E2 は始められない。E1・C・D・G・F1 は、S1 を待たずに進められる。
- **パスの名前の変化:** 再スキャンで、パスの名前が変わりえる。名前から要素を引けないときは full を読む（2.5）。
- **ばたつき:** 1 つのポートが不安定なとき、変化の行が増える。行の上限は設けず（2026-12-10 の決定。2.5 の「ばたつきの扱い」）、保持期間の削除で抑える。full の読み取りは窓の中で 2 回までに抑える（2.5 の PR E3 の決定）。
- **`operational` の遅れ:** light では `operational` が分からない。パスの変化やイベントで full を読むが、ファブリックの障害では full が順番待ちになる（3.1）。
- **共有の LUN の複数の見え方:** 同じ LUN が複数のホストから見えるため、障害が 1 件でも、要素ごとに複数の変化が出る。影響範囲を数えるときは、要素で数える（TSF-13 で扱う）。
- **PDL の照会の時点:** 検知の時刻（イベントの vCenter の時計）と、観測の時刻（アプリの時計）がずれる。照会は、検知の時刻を基準にし、ずれの幅は説明に書く。
- **関係の保持期間:** 7 日より前の時点では、データストアは分かっても VM は分からない（2.4 の `vm_status`）。
- **Issue #564 の計画の変更:** 案 C なら E3 で上限の項目を足すだけだが、案 A・B を採ると、Issue #564 の関数か変化の表の扱いを大きく変える（2.5）。
- **権限による欠損:** 権限で値が読めないと、`propSet` に無いか、`missingSet` に入る。持ち越しにより、古い値が残る。
- **vcsim と実機の違い:** vcsim は、`multipathState` を返さず、VMFS の対応も再現しない（1.2）。
- **NFS の項目が版で欠ける（改訂 5）:** `MountInfo` の項目は版ごとに足されており（1.4）、古い ESXi では理由や vmknic の項目が返らない。4.3 のとおり `null` で記録する。
- **NFS の接続先の扱い（改訂 5、改訂 6 で決定）:** N3 で接続先を保存するので、DB に NFS サーバーの名前と輸出のパスが入る。LLM には渡さないと決めた（8.3）が、LLM に渡す処理（Issue #555・Issue #557）で `storage.nfs` を誤って含めるおそれがある。その PR のテストで、接続先が渡らないことを確かめる。（注記 2026-12-10: 利用者が、Issue #555 の生成に限り匿名化して送ると決めた。チャットとダイジェストには引き続き渡さない。扱いは [llm-investigation-summary](2026-12-08-llm-investigation-summary.md) の 2.4.2・9.1（その PR のテストは「接続先が原文で渡らず、トークンだけが渡ること」を確かめる））
- **影響範囲の API の変更（改訂 5）:** G は、今の応答の型（`ImpactRelation`）と画面の zod を同じ PR で変える。片方だけ変えると、画面が応答の検証で落ちる。
- **マウントの読み取りの量（改訂 5）:** 検証用の実機（データストア 3 つ）では 0.14 秒だった（1.5）。大きな環境の量は確かめていない。大きければ N1 を見直す。

## 11. 確かめていないこと

改訂 6 で、検証用の実機（vCenter 8.0.3、ホスト 1 台、LUN 1 つ、パス 1 本、データストア 3 つ）で確かめたものを除いた。確かめた値は 1.5 にある。

- 共有の LUN、複数のパス、複数のホストで、`multipathState` のパスの名前が `multipathInfo` と一致するか。
- FC・iSCSI のパスの名前の形（UID の形か）。
- パスやマウントが切れたときの `pathState`・`operationalState`・`inaccessibleReason` の値（`dead` などがどの場面で出るか）。
- `lunType` が `disk` 以外の LUN の値。`policy` の `FIXED` 以外の値と、SATP が返る環境。
- 共有の LUN での、`localDisk` と `VmfsVolume.local` の一致と、`diskName` が `canonicalName` と同じ形か（区画の番号）。
- 届かないデータストアで、`info.vmfs` が欠けるか。
- 実機の応答の大きさ（SOAP の通信量）。道具の `json_bytes` は JSON にした長さで、通信量ではない。
- 実機で、項目が 0 件のときに `propSet` から消えるか、空の配列で返るか。
- 実機で、`WaitForUpdatesEx` でパスの状態の変化が通知されるか。
- APD のイベントの本文に、デバイス ID が入るか（テストのフィクスチャに、APD の本文の例がない）。
- パスの冗長性が落ちたときのイベントの種別名（`esx.problem.storage.redundancy.lost` などが候補だが、リポジトリに定義がなく、確かめていない）。
- 大きな環境（LUN 1,000 以上）の負荷。
- 提案レポートの判定（「できる」「一部」「できない」）の根拠は、本書の作成では確かめ直していない。
- NFS 4.1 の `summary.type`（`NFS41`）と `remoteHostNames` の値。`remotePath` の長さ。
- NFS のマウントで `inaccessibleReason = AllPathsDown_*` が出るか（改訂 5）。`MountInfo` の各項目は検証用の実機で返った（1.5）。
- NFS の切断のイベント（`esx.problem.vmfs.nfs.server.disconnect` など）の本文に、データストアやサーバーの名前が入るか（改訂 5）。
- `numTcpConnections` が平常時に変わるか（検証用の実機では 3 回とも 1。N2 は値に入れないと決めた）。
- 大きな環境での `Datastore.host` の読み取りの大きさと時間（改訂 5）。
