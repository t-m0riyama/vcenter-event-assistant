# 分散スイッチの構成の記録と、物理 NIC のリンク速度の記録（Issue #567）

最終更新: 2026-12-31（下書き。計画書のレビューの指摘を反映。6.1 の 6 件は、利用者の決定待ち）

[Issue #567](https://github.com/t-m0riyama/vcenter-event-assistant/issues/567)（TSF-07）の、実装の前の計画である。Issue の 2 つの提案を、2 つの単位で扱う。

| 単位 | 内容 | 保存先 | 確かめるのに分散スイッチが要るか |
|---|---|---|---|
| ① | 分散スイッチと分散ポートグループの構成を記録し、差分を残す | 構成の差分の表（既存） | 要る |
| ② | 物理 NIC のリンクの状態と速度を記録し、変化を残す | 状態の表（既存） | 要らない |

用語。**DVS** は分散スイッチ、**DVPG** は分散ポートグループ。**リンク**は、物理 NIC（`vmnic0` など）が接続先とつながっている状態。**構成の記録**は `inventory_config_states`・`inventory_config_diffs`、**状態の記録**は `inventory_entity_states`・`inventory_entity_state_changes`。**同期**は、既定 600 秒ごとの `sync_inventory`。**T** は同期の時間の上限（`inventory_sync_timeout_seconds`、既定 300 秒）。

コードの場所は、`docs/`・`frontend/`・`packages/`・`tests/`・`scripts/`・`.github/` で始まるものを除き、`src/vcenter_event_assistant/` を起点に書く。行番号は main の 24182f77 のもの。pyVmomi の行番号は、入っている 9.0.0.0 の `_typeinfo_vim.py` のもの。1 章は事実、2 章から後は設計である。

## 進捗

| PR | 内容 | 状態 |
|----|------|------|
| A | 本計画書 | この PR |
| B | 実機の確かめの道具（① と ②） | 未着手 |
| C | ② リンクの状態と速度の記録、対象の詳細での表示 | 未着手 |
| D1a | ① DVS と DVPG の読み取りと正規化。まだ同期に組み込まない | 未着手 |
| D1b | ① 同期への組み込み、差分と記録の状態の保存、API（既定で無効） | 未着手 |
| D1c | ① 画面と報告書の文、対象の詳細の判定、既定の切り替え | 未着手（6.1 の 2） |
| D2 | ① ホストごとの、DVS のアップリンクと vmnic の対応 | 未着手（6.1 の 4） |
| D3 | ① シード、利用者ガイド、画面の写し | 未着手 |
| E | ② タイムラインに、リンクの変化を出す | 未着手（6.1 の 5） |

## Context

標準 vSwitch の構成の差分は記録しているが、DVS は「変えた」というイベントしか残らない。DVS を範囲外にしたのは、構成の差分の計画書での利用者の決定である（`docs/plans/2026-11-26-config-snapshots.md:27,463`）。物理 NIC はエラーと破棄の数を集めているが、リンクの速度は集めていない。

| 受け入れ条件（Issue #567） | 節 | PR | どう確かめるか |
|---|---|---|---|
| DVPG の VLAN とチーミングの変更が、変更の前後の値とともに履歴に残る | 2.2・2.3 | D1a・D1b・D1c | pyVmomi の型で作った 2 回の観測から、前後の値を持つ差分の行ができること。実機では、DVPG の VLAN とチーミングを変えて確かめる（3.3） |
| 物理 NIC のリンクの速度が変わると、履歴に残る | 2.4 | C | 10,000 Mbps から 1,000 Mbps への変化が、変化の行 1 行になること。実機で速度を下げる確かめは、できるか未確認 |
| DVS のない環境では、収集の時間が増えない | 2.1 | D1b | 実時間ではなく、vCenter への呼び出しの列と要求の中身が、変更の前と同じことをテストで固定する |

- **3 つ目の条件は、① についての条件と読んでいる。** DVPG も ① の保存済みの行も無ければ、① の要求を 1 つも送らない。
- **② は、DVS の無い環境でも応答を大きくする。** 往復は増えないが、時間がまったく増えないとは言えない（見当は 2.4）。この読み方でよいかは、利用者に決めてもらう（6.1 の 3）。
- どれも、新しい画面が無くても満たせる。D2・D3・E は、記録を調査で使いやすくするための PR である。

## 1. 前提（確かめたこと）

### 1.1 構成の記録

- 種類は 6 つで、正規化の版を種類ごとに持つ（`collectors/config_values.py:15-25`）。ネットワークは標準 vSwitch（`host_vswitch`）とポートグループ（`host_portgroup`）だけで、値はホストの下の「要素」として持つ（同 81-108 行）。
- 段 1 は、ホスト・クラスタ・VM の属性を 1 つの要求で読む（`collectors/inventory_config.py:96-105,140-183`）。段 2 は、変わった VM の詳細を、締め切りまで読む（同 186-215 行）。
- **段 1 で `InvalidProperty` が出ると、クラスタのパスが拒まれたとみなし、代わりのパスで読み直す。** 成功すれば、その vCenter ではプロセスが終わるまで代わりを使う（同 339-347 行）。
- **保存のとき、今回の観測の `objects` に無い moid の行を消す**（`services/inventory_config.py:192-199`）。差分は作らない。種類は見ない。
- 差分の行は、`(vcenter_id, moid)` と時刻で引く。種類では絞らない（`services/inventory_config_diffs.py:129-142`）。種類と項目の表示名は、同じファイルの辞書で付ける（27・35 行）。
- **差分の API の `status` は、`INVENTORY_CONFIG_ENABLED` などの設定と、vCenter 全体の `config_first_success_at` だけで決まる**（`services/inventory_config_diffs.py:87-92,220-228`）。`ok` で 0 件なら、画面は「この期間に観測した構成の差分はありません」と出す（`frontend/src/panels/timeline/TimelineConfigDiffSection.tsx`）。
- 差分の値の null は、画面に「未設定」と出る（`frontend/src/panels/timeline/TimelineConfigDiffList.tsx` の `valueText`）。
- **構成の結果は、段 1 と段 2 が両方終わってから 1 つにまとめて渡す**（`services/inventory.py:644-659`）。途中で期限（T）が過ぎると `ConfigReadTimeout` になり、段 1 で読めたホストとクラスタも保存されない。HTTP の時間切れも T と同じである（同 187-198 行）。
- 構成の後に、センサー・ホストの証明書・ライセンスと vCenter の証明書・時刻を、この順に別々の結果として読む。それぞれの上限は、0.2T と、0.95T までの残りを残りの読み取りの数で割った時間の、短い方（同 602-641 行）。**1 つが失敗しても、ほかの結果は保存される。**
- 差分の値は 1,024 文字で切る（`collectors/config_values.py:26,309-326`）。
- 種類の列は文字列で（`db/models.py:372-412`）、種類を足すだけなら移行は要らない。収集の成否は、`inventory_sync_states` の `config_*` の列に残る（同 227-264 行）。

### 1.2 状態の記録

- キーごとに規則を持つ（`services/entity_state.py:74-103,141-220`）。要素を持つキー（センサーなど）は、比べる項目を絞れる（`hash_fields`）。
- VM・ホスト・データストアの基本の状態は、1 つの要求で読む（`collectors/entity_state.py:77-89,402-437`）。取り分は 0.2T（`services/inventory.py:87`）。
- 接続していないホストは、`HOST_CARRIED_KEYS` のキーを持ち越す（`collectors/entity_state.py:139-144,266-276`）。
- **要素を持つキーは、値も持ち越しも無いと「要素が 1 つも無い」とみなす。** 行をすべて消し、`removed` の変化を書く（`services/entity_state.py:226-242,426-457`）。
- 変化の API は、`key` を省くと全キーの変化を返す（`services/entity_state_views.py:353-383`）。発火時の材料もこの関数を使う（`services/alert_evidence.py:324-333`）。**材料は、インシデントの調査資料の ZIP にそのまま入る**（`services/alert_evidence_report.py:232-250` の `evidence_document`）。書き方の無いキーは、画面に「（この画面では値を出していません）」と出る（`frontend/src/panels/entity/entityStates.ts:228-235`）。
- 状態のアラート（Issue #576）の条件は 8 つで、固定である（`services/entity_state_judgement.py:29-34`）。ネットワークの条件は無い。

### 1.3 イベント、関係、画面

- DVS と DVPG の再構成は、構成変更として分類している（`rules/config_changes.py:71-91`）。
- 構成変更のカードは、イベントの対象の moid が同じ差分を添える（`services/incident_timeline_view.py:1692-1730`）。イベントの主な対象は、`net` を `dvs` より先に選ぶ（`packages/plugin-api/src/vcenter_event_assistant_plugin_api/vmware.py:177-184`）。**実機の DVPG のイベントに `net` が入るかは未確認。**
- 関係の読み取りは `vim.Network` を読み、DVPG も返る（`collectors/inventory.py:14,45`）。DVS は読まない。この観測は、構成の読み取りより前に手元にある（`services/inventory.py:644-651`）。
- タイムラインの「構成の差分」の欄は、対象の種類を問わず moid で引く（`frontend/src/hooks/useTimelineViewController.ts` の `configDiffQueryFor`）。
- **対象の詳細は、ネットワークを「差分を記録していない種類」と決めている**（`frontend/src/panels/entity/EntityEventSection.tsx:24,165`）。区分 `network` には、標準のネットワークと NSX のネットワークも入る（`frontend/src/routing/entityHash.ts` の `ENTITY_KINDS`）。
- DVS は、対象の詳細と全体の検索で扱う 7 つの種類に入っていない。
- 構成の差分は、LLM の材料に入れていない（`services/llm/incident_llm_material.py:159-163` の `N`）。

### 1.4 物理 NIC の今の記録

- 送受信のエラー・破棄・通信量は、性能カウンタの `net` の系列で、NIC ごとに集めている（`collectors/host_perf_counters.py:26-33`）。値はメトリクスの表に入る。
- リンクの切断は、イベント `esx.problem.net.vmnic.linkstate.down` の繰り返しを障害パターンで検知している（`services/event_patterns/definitions.py:101-104`）。
- リンクの速度は、SSH 診断の `esxcli network nic list` で、手動でなら見られる（`services/diagnostics/catalog.py:209`）。

### 1.5 pyVmomi の型

型と属性の名前があることだけを確かめた。**値がどう返るかは、1.6 の vcsim の分を除いて未確認。**

| 型（行） | 使う属性 | 注意 |
|---|---|---|
| `DistributedVirtualSwitch`（3977） | `name`・`config` | `config` の宣言は基底の `DVSConfigInfo` |
| `DVSConfigInfo`（3993） | `uplinkPortPolicy`・`defaultPortConfig`（使わない `host[]` も入る） | `host[]` はホストの数だけ並ぶ |
| `DVSNameArrayUplinkPortPolicy`（3990） | `uplinkPortName[]` | アップリンクの名前。`uplinkPortPolicy` の宣言は基底の型で、**名前は部分型にだけある** |
| `VMwareDVSConfigInfo`（4059） | `maxMtu` | **部分型にだけある** |
| `DistributedVirtualPortgroup`（3015、`Network` の部分型） | `name`・`config.defaultPortConfig` | `defaultPortConfig` の宣言は基底の `DVPortSetting` |
| `VMwareDVSPortSetting`（4072） | `vlan`・`uplinkTeamingPolicy`・`securityPolicy`・`macManagementPolicy`・`blocked`（`blocked` は基底） | **`vlan` などは部分型にだけある** |
| VLAN の 3 つの型（4065-4067） | `VlanIdSpec.vlanId`・`TrunkVlanSpec.vlanId[]`（`start`・`end`）・`PvlanSpec.pvlanId` | どれも `inherited` を持つ |
| チーミング（4061・4063） | `policy.value`、`uplinkPortOrder.activeUplinkPort`・`standbyUplinkPort` | 項目ごとと全体の両方に `inherited` がある |
| セキュリティ（4068・4071） | `allowPromiscuous`・`macChanges`・`forgedTransmits` | 同じ 3 項目を、`securityPolicy`（4.0 から）と `macManagementPolicy`（6.7 から）が持つ |
| `HostProxySwitch`（1876） | `dvsName`・`mtu`・`uplinkPort[]`（キーと名前）・`spec.backing.pnicSpec[]`（vmnic とポートのキー） | ホストの側から見た DVS |
| `PhysicalNic`（2040） | `device`・`linkSpeed`・`validLinkSpecification[]`・`spec.linkSpeed` | `linkSpeed` は任意の項目 |
| `PhysicalNicLinkInfo`（2043） | `speedMb`（整数）・`duplex`（真偽） | どちらも必須 |

**部分型にだけある属性をパスに書くと、実機で拒まれるおそれがある。** 同じ形の `configurationEx.dasConfig` を、vcsim は受け付け、実機の vCenter 8.0.3 は `InvalidProperty` で拒んだ（`docs/plans/2026-11-26-config-snapshots.md:81,87,103`）。

### 1.6 vcsim で確かめたこと

vcsim 0.52.0 を 127.0.0.1 で動かして読んだ（2026-12-31）。vcsim の値が実機と同じとは限らない。

- **2.1 のパス（`config` と `config.defaultPortConfig` の全体）は、計画書のレビューで `read_overview` に通し、ホスト 4・DVPG 2・DVS 1 が返った。** DVS の `config` は `VMwareDVSConfigInfo` だった。
- 狭いパス（`config.maxMtu` など）は、下書きのときに `read_overview` で読んだ。`config` の全体を読んだのは、試しのために書いた関数である。

| 確かめたこと | 結果 |
|---|---|
| 既定の構成 | DVS 1 つ、DVPG 2 つ（うち 1 つはアップリンク用）、ホスト 4 台。`-pg 0` で起動すると、DVS も DVPG も 0 になる |
| DVS を足す（`govc dvs.create`） | アップリンク用の DVPG も自動でできた |
| DVPG をすべて消す（`govc object.destroy`） | DVPG は 0 になり、**DVS は 2 つとも残った** |
| 構成の要求で DVS のパスを拒む（要求を差し替えて試した） | `InvalidProperty` になり、ホストとクラスタも読めない。クラスタのパスの記憶は変わらない |
| 種類の名前 | 返る対象の名前は `DistributedVirtualSwitch`。`VmwareDistributedVirtualSwitch` を指定して読むと 0 件だった |
| 要求 1 つで DVS・DVPG・ホストを読む | 通った。呼び出しは View の作成・読み取り・View の破棄の 3 回 |
| 部分型のパス（`config.maxMtu`・`config.defaultPortConfig.vlan`） | 値が返った。**実機でも通る根拠にはならない**（1.5） |
| VLAN | ID とトランク（0〜4094）が、それぞれの型で返った |
| チーミングを変える（再構成のタスク） | 方針とアクティブ・スタンバイの並びが、変更後の値で返った。ただし、指定しなかった VLAN が消えた |
| `linkSpeed` | 物理 NIC 1 つに、10,000・全二重が返った |

**vcsim で確かめられないこと:** `config.network.proxySwitch`（DVS があっても空だった）、`configVersion`（空か、値なし）、セキュリティの値（DC0_DVPG0 では値なし）、**DVS の既定の値とアップリンクの名前（既定の DVS では、`defaultPortConfig` も `uplinkPortPolicy` も値なし）**、継承、リンクが落ちた NIC、応答の実際の大きさ。

vcsim を使うテストは既にある（`tests/services/test_entity_state_vcsim.py` など 3 つ）。**CI には vcsim が無いので、CI では飛ばされる。**

## 2. 設計

### 2.1 ① 読み取り

**構成とは別の結果として、構成（段 1 と段 2）の後、ホストの時刻の前に読む。** 関係・状態と同じ接続とスレッドを使う。

- **構成の要求に混ぜない。** DVS のパスが 1 つ拒まれると、ホストとクラスタの構成まで読めなくなる（1.6）。
- **構成と同じ結果にも入れない。** 段 1 と段 2 の間で読むと、① の応答が返らないとき、先に読めたホストとクラスタの構成も保存されない（1.1）。① を後ろに置けば、構成の結果は ① を読み始める前に渡っている。段 1 だけを先に渡す作り替えは要らない。
- **段 2 が締め切り（0.8T）を使い切っても、① の時間は残る。** 0.8T から 0.95T までを、センサーなどと等分する（1.1）。毎晩スナップショットを取る環境では、段 2 が締め切りを使い切ることがある（`docs/plans/2026-12-08-entity-state.md` の「段 2 が締め切りを使い切る仕組み」）。
- 時刻の前に置くのは、時刻の呼び出しが途中で止められず、今も最後に置いているためである。

① だけ HTTP の時間切れを短くする案は採らない。時間切れは接続ごとに決まる作りで、もう 1 本の接続（ログイン）が要る。

#### 送る条件

**関係の観測に DVPG が 1 つでもあるか、① の保存済みの行があるときだけ送る。** どちらも無ければ、View も作らず、何も送らない。保存済みの行の有無は、同期の始めに DB から読む（vCenter への往復は増えない）。

- 保存済みの行も見るのは、DVPG が一時的に見えない回と、DVPG だけが消えて DVS が残る場合のためである。DVS だけが残ることは vcsim で起きた（1.6）。
- **最初から DVPG が 1 つも見えない環境では、DVS があっても記録しない。** 権限が足りない場合を含む。実機の DVS に、必ずアップリンク用の DVPG があるかは**未確認**。

#### 読むもの

`read_overview`（既存）に、次の 1 つの要求を渡す。

| 型 | パス |
|---|---|
| `vim.DistributedVirtualSwitch` | `name`・`config` |
| `vim.dvs.DistributedVirtualPortgroup` | `name`・`config.defaultPortConfig` |

- **宣言の型にあるパスだけを使い、部分型の値は、受け取ってから取り出す**（1.5）。版ごとの代わりのパスは要らなくなる。
- 型は基底の `vim.DistributedVirtualSwitch` で指定する。種類の名前は、返った `_wsdlName` をそのまま保存する。
- DVS の `config` は `host[]` を含む。ホストが多いときの大きさは**未確認**で、B で測る。大きければ、`config.maxMtu` などの狭いパスに替える。狭いパスが実機で通ることを、B で先に確かめる。
- DVPG の `config` は全体を読まない。ポートの数や説明など、使わない値を含むためである。
- `PropertySpec` は `property_spec()` だけで作り、要求を直列化するテストを書く（PR #399 の教訓）。
- **D2 の `proxySwitch` は、もう 1 つの要求にする**（`vim.HostSystem` の `runtime.connectionState`・`config.network.proxySwitch`）。同じ要求に足すと、拒まれたときに DVS と DVPG まで読めなくなる。DVS と DVPG の結果を渡した後に読み、成否も別に残す。

#### 往復の数と時間

| 環境 | ① で増える呼び出し | D2 で増える呼び出し |
|---|---|---|
| DVPG も保存済みの行も無い | **0 回** | **0 回** |
| 行が 1,000 以下 | 3 回（View の作成・読み取り・破棄） | 3 回 |
| 行が 1,000 を超える | 3 回と、続きの読み取り（1,000 行ごとに 1 回） | 同じ |

vCenter が 1,000 行より小さく区切ることがあるかは**未確認**。

- 時間の上限は、0.1T（既定 30 秒）と、0.95T までの残りを残りの読み取りの数で割った時間の、短い方。段 2 が 0.8T を使い切った回は、残りが 5 つなら 0.03T（9 秒）になる。ページの間で打ち切る。
- 送らない環境では、読み取りの数に ① を数えない。センサーなどの取り分は今と同じである。
- 打ち切った回は、① の全体を「読めなかった」とする。途中までの観測を使うと、見えなかった DVPG の行を消してしまうためである。
- 大きさの見当: 項目を埋めた `defaultPortConfig` を直列化すると 2.7 KB だった（手で作った値で、実機の値ではない）。DVPG 1 つを 3 KB と**仮定**すると、1,000 で 3 MB、5,000 で 15 MB。実機の段 2 は約 265 KB を 0.06〜0.08 秒で読んだ（`docs/plans/2026-11-26-config-snapshots.md:92`）。同じ速さなら 5,000 で 3〜5 秒になる。**DVPG の大きさと時間は、実機で測った値ではない。** B で測り、上限に収まらなければ、D1b の前に読み方を決め直す。

`configVersion` を先に読み、変わった DVPG だけを読む方法は採らない。往復が増え、`configVersion` が必ず変わるかも未確認のためである。

#### 読めなかったとき

**① の失敗は、例外の型によらず ① だけの失敗とする。** 構成の結果は先に渡っているので、接続が切れたのか、① だけが拒まれたのかを見分けて構成の成否を変える必要はない。型は、残す文に使う。

| 起きたこと | 型 | ① の扱い | ほかへの影響 |
|---|---|---|---|
| パスの拒否、権限の不足など、vCenter が返した失敗 | `vmodl.query.InvalidProperty`、そのほかの `vmodl.MethodFault` | 失敗 | 無い |
| 時間の上限での打ち切り | `DvsReadTimeout`（新設） | 失敗 | 無い |
| 値の形が想定と違う | `TypeError`・`ValueError`・`AttributeError` | 失敗 | 無い |
| 接続が切れた、応答が途中で壊れた、セッションが無効 | `OSError`（`TimeoutError`・`ssl.SSLError` を含む）、`http.client.HTTPException`、`xml.parsers.expat.ExpatError`、`vim.fault.NotAuthenticated` | 失敗 | 後ろの時刻の読み取りも、自分の接続の失敗として記録する見込み |
| **1 ページの応答が返らない** | 待つ側の期限が先に来て `DvsReadTimeout` | 失敗 | **時刻の読み取りが時間を失い、前回の値のまま警告が残る。** 状態の保存は期限（T）まで待つ。構成・センサー・証明書の値は保存される |
| 関係の読み取りが失敗した | 関係の失敗と同じ | 記録が 1 度でもあれば失敗、無ければ何も書かない | 今と同じ |

- 応答が返らないとき、スレッドはソケットの時間切れ（T）まで残る。最も遅くて 0.95T に読み始めても 1.95T で終わり、既定では次の同期（600 秒）に間に合う。止められない読み取りが最後にある今の作りと同じである。間隔を短くした環境では、次の回が `InventoryReadStillRunning` になりうる。
- **① の失敗の回は、① の種類の行に触れない。** 次に読めた回の差分は、失敗の前の時刻からの幅を持つ。
- 設定で ① を止めている間も、行を残す（構成の記録を止めたときと同じ）。
- 1 つの対象だけ値が無いとき（`missingSet`、`propSet` に無い、`defaultPortConfig` が None）は、その対象を持ち越す（既存の `carry_over`）。DVPG が関係の観測には見えていて ① に無いときも、同じにする。

**行を消す規則**

- 保存済みの行がある種類（DVS か DVPG）が、読めた回に 1 つも返らなければ、**1 回目は行を残して失敗とし**、「前回あった分散スイッチが 1 つも返りませんでした」と残す。2 回続いたら消し、消した件数を `config_dvs_last_warning` に残す。マウントの記録の `mount_empty_held` と同じ考え方である（`services/storage_mounts.py:187-191`）。
- 一部だけが無いときは、関係の観測にも ① にも無い DVPG と、① に無い DVS の行を消す（ほかの対象と同じ）。差分は作らない。
- 最後の DVS が消えた環境では、行が消えた次の回から要求を送らなくなる。

権限は、名前と構成を読むだけなので、今の読み取り専用の権限で足りる見込み。**実機では未確認。**

### 2.2 ① 値の形

種類を足す。どれも正規化の版は 1 から始める。

| 種類 | 対象（moid） | 項目 |
|---|---|---|
| `dvs` | DVS | `mtu`（`maxMtu`）、`uplinks`（`uplinkPortName`。並びのまま）、既定の値（`default_` を付けた、下の DVPG の 8 項目） |
| `dvs_portgroup` | DVPG | `vlan`、`teaming_policy`、`active_uplinks`、`standby_uplinks`、`allow_promiscuous`、`mac_changes`、`forged_transmits`、`blocked` |
| `host_dvs_uplinks`（D2） | ホスト。DVS の名前を要素にする | `mtu`、`uplinks` |

`blocked`（全ポートの遮断）は Issue に無いが、DVPG の全 VM の通信が止まる変更で、同じ値から取れるので残す。ほかの Issue に無い項目（DVS の版、PVLAN の対応表、ポートの割り当て方）は外し、後続に回す（5 章）。

**DVPG は、DVS の下の要素ではなく、自分の moid の行にする。** イベントのカードと、対象で絞ったタイムラインが、DVPG の moid で差分を引くためである。

- 代わりに、**DVPG の作成と削除は差分の行にならない**（標準のポートグループは「追加」「削除」の行になる）。作成と削除は、`DVPortgroupCreatedEvent`・`DVPortgroupDestroyedEvent` で分かる。
- 名前の変更も差分にしない（ほかの対象と同じ）。`DVPortgroupRenamedEvent` で分かる。

#### 正規化

| 項目 | 規則 |
|---|---|
| 継承 | **DVPG では、継承している項目を固定の印 `"inherited"` にする**（細かい規則は下）。画面と報告書では「DVS の既定に従う」と出す。None にしないのは、画面が null を「未設定」と出し、継承から上書きへの変更が「未設定 → 20」に見えるためである |
| 値が無い | 上書きの印があるのに値が None の項目と、印も値も無い項目は None（「vCenter が値を返さなかった」）。継承とは別にする |
| VLAN | 1 つの文字列にする。`10`（`0` は VLAN なし）、`trunk 1-5,10`、`pvlan 101`。種類が変わっても、差分は前後の値を持つ 1 行になる。トランクの範囲は並べ替え、重なりと隣り合いをまとめる |
| チーミング | 方針の文字列と、アクティブ・スタンバイの並び。並びには意味があるので並べ替えない。LAG の名前もそのまま入る |
| セキュリティ | 入れ物が 2 つある。選び方は下に書く。**実機でどちらに入るか、両方に入るときに同じ値かは未確認。** B で確かめる |
| `uplinks`（ホスト） | `Uplink 1=vmnic2` の形の一覧。並べ替える。アップリンクの名前を引けなければ `vmnic2` だけにする |
| `proxySwitch` が空のホスト | 空の値として比べる。最後の DVS から外れたことを「削除」の行にするため |
| 知らない型（VLAN、`uplinkPortPolicy`） | None にせず、その対象を持ち越して警告に数を残す。型の違いを「未設定」と読み違えないため |

**継承の印の読み方**（どれも**実機では未確認**。B で印の組み合わせごとの数を数え、D1a の前に確かめる）

- 印は、方針の全体と、中の項目の両方にある（1.5）。**食い違うときは、項目の印を使う。** 全体の印は、項目が印を持たないとき（VLAN、アップリンクの並び、`macManagementPolicy`）だけ使う。全体の印を先に見ると、項目だけの上書きを落とす。
- アップリンクの並びは、`uplinkPortOrder` の印を使う。
- **DVS の既定の値（`default_`）には、この規則を使わない。** 印によらず値を記録する。印にすると、既定の変更が DVS と DVPG のどちらにも残らない。
- VLAN は、型より先に印を見る。継承している知らない型は `"inherited"` にし、持ち越さない。
- セキュリティは、項目ごとに、上書きしていて値のある側を使う。両方にあれば `macManagementPolicy` を使う。上書きの印があるのに値がどちらにも無ければ None、両方が継承なら `"inherited"` にする。DVS の既定の値では、`macManagementPolicy` に値があればそれを使う。

**継承で、差分の数がどう変わるか**

- VLAN やチーミングの方針の既定を DVS で変えると、差分は DVS の 1 行だけになる。継承している DVPG には並ばない。
- **アップリンクの名前を変えると、並びを上書きしている DVPG の数だけ差分が並ぶ見込みである**（推測。DVPG が並びを名前で持つため）。1 行で済むのは、継承している場合だけである。
- 継承から上書きへ変えた行に、前の実効値（DVS の既定の値）は出ない（7 章）。

保存しないもの: `numPorts`・`portKeys`（自動で増減する）、`configVersion`（変えるたびに変わる）、DVS の `host[]`（ホストの出入りはイベントで分かる）、説明と連絡先。

差分の行の例。

| 変化 | `element` | `attribute` | 前 | 後 |
|---|---|---|---|---|
| DVPG の VLAN を 10 から 20 に | NULL | `vlan` | `"10"` | `"20"` |
| DVS の既定に従っていた VLAN を 20 に上書き | NULL | `vlan` | `"inherited"`（画面では「DVS の既定に従う」） | `"20"` |
| VLAN をトランクに | NULL | `vlan` | `"20"` | `"trunk 1-5,10"` |
| アクティブとスタンバイを入れ替えた（2 行） | NULL | `active_uplinks`・`standby_uplinks` | `["Uplink 1"]`・`["Uplink 2"]` | `["Uplink 2"]`・`["Uplink 1"]` |
| ホストの vmnic を DVS から外した | `DVS0` | `uplinks` | `["Uplink 1=vmnic2","Uplink 2=vmnic3"]` | `["Uplink 1=vmnic2"]` |

#### 範囲に入れないもの

- **ポートごとの上書き。** DVS ごとに `FetchDVPorts` を呼ぶ必要があり、往復と量がポートの数で増える。`DvsPortReconfiguredEvent` で、変えたことだけは分かる。
- LACP の詳細（LAG の作り）、NIOC、帯域の制限、ヘルスチェック、フィルタ、NetFlow、ミラーリング、MAC ラーニング。
- チーミングの残り（切り戻し、スイッチへの通知、ビーコン）。標準 vSwitch でも記録していない。足すなら両方に足す。

### 2.3 ① 保存、記録の状態、既存の画面・API への影響

- 値と差分の保存先は、既存の構成の記録の 2 つの表。保持は `INVENTORY_CONFIG_RETENTION_DAYS`（既定 30 日）で、掃除も今の処理がそのまま効く。
- **① の保存は、構成とは別のトランザクションにする。** 今の保存の処理を、扱う種類を引数で受ける形に分け、読む行・消す行・やり直し（`reset`）を自分の種類だけに限る。こうすると、構成の保存が DVS と DVPG の行を消さない（今のままだと、`objects` に無いので毎回すべて消える。1.1）。
- 今の値の行は、DVS と DVPG ごとに 1 行、D2 でホストと 1 行ずつ増える。DVPG 5,000 なら 5,000 行を同期のたびに更新する。VM 5,000 台の見積もり（`docs/plans/2026-11-26-config-snapshots.md:292`）と同じ桁である。
- SQLite と PostgreSQL の差は、今の保存の処理と同じ見込み。新しい SQL は、種類を絞る条件だけである。

#### ① の記録の状態

**① の成否と記録の始まりを、構成とは別に持つ。** 今の差分の API は vCenter 全体の構成の記録しか見ない（1.1）。このままだと、① が無効・未記録・失敗続きのときも、DVPG に「この期間に観測した構成の差分はありません」と出る。

- `inventory_sync_states` に、`config_dvs_` で始まる列を足す: `instance_uuid`・`first_success_at`・`last_started_at`・`last_success_at`・`last_failure_at`・`last_error`・`last_warning`・`last_warning_at`・`object_count`・`empty_held`。**空の列を足す移行が 1 本要る**（D1b）。
- D2 は、ホストの分の `config_dvs_uplinks_` の列（成功の始まり・最後の成功・最後の失敗・理由）を、もう 1 本の移行で足す。D1b より後に記録が始まり、拒まれ方も別になるためである。
- `instance_uuid` が変わったら、① の行を消して記録の始まりをやり直す。① の行が 1 つも無い状態から書いた回も、始まりをやり直す（前の版に戻していた間に行が消えた場合のため）。
- 送る条件を満たさなかった回は、どの列も動かさない。

**差分の API（`GET /api/inventory/config-diffs`）**

対象の種類と名前は、関係の記録、`inventory_config_states`、最新の差分の順に引く。今は関係の記録と最新の差分しか見ない（`services/inventory_config_diffs.py:230-245`）ので、DVS は、記録中でも差分が 0 件なら種類が分からない。

| 対象の種類 | `status`・`first_success_at`・`recorded_since`・`last_success_at` の元 |
|---|---|
| DVS・DVPG | ① の列。今の 3 つの設定（`SCHEDULER_ENABLED`・`INVENTORY_SYNC_ENABLED`・`INVENTORY_CONFIG_ENABLED`）と `INVENTORY_CONFIG_DVS_ENABLED` のどれかが無効か、vCenter の接続が無効なら `disabled` |
| ホスト・VM・クラスタ | 今と同じ。D2 で、ホストにだけ `dvs_uplinks`（状態・始まり・最後の成功・最後の失敗）を添える |
| 分からない（`entity_type` が null） | 今と同じ |

`status` の 3 つの値は変えず、項目を 3 つ足す: `source`（`config` か `dvs`）、`disabled_by`（無効にしている設定の名前。接続なら `vcenter`）、`last_failure_at`。最後の失敗が最後の成功より新しければ「前回の値のまま」である。接続を無効にした vCenter を `disabled` にするのは、状態の記録と同じ（`services/entity_state_views.py` の `_recording`）。ホスト・VM・クラスタの判定は変えない。

| DVPG・DVS の状態 | 画面の文（0 件でも、件数があっても出す） |
|---|---|
| ① が無効 | 分散スイッチの記録は無効です（〔`disabled_by` の設定名〕）。接続が無効なら「vCenter の接続が無効のため、記録していません」 |
| 一度も読めていない | まだ分散スイッチの構成を読み取っていません（失敗が続いているときも同じ）。設定の vCenter 一覧への案内を添える（今の作り） |
| 失敗中（前回の値のまま） | 分散スイッチの構成を読めていません。最後に読めたのは〔時刻〕です |
| 記録中で、0 件 | この期間に観測した構成の差分はありません。期間が記録の始まりより前にかかれば「記録は〔時刻〕から」（今の作り） |

- **失敗中は、0 件でも「差分はありません」と出さない。** 最後に読めた時刻より後のことは分からないためである。
- **種類が分からない対象で 0 件のときも、「差分はありません」と出さない。** 「この対象の種類が分からないため、記録しているかを言えません」とする。DVS は関係の記録に無いので、① を 1 度も読めていないと種類が分からない（1.3）。無効・未記録の文が DVS に出るのは、種類が分かるとき（保存済みの行か差分があるとき）だけである。
- 標準のネットワークやデータストアで絞ったタイムラインにも、今は「差分はありません」と出る（前からの問題）。対象の詳細の判定（2.5）と同じ関数を使って、D1c で一緒に直す。

**`GET /api/inventory/status`** には `dvs_enabled`（先例は `paths_enabled`）と、vCenter ごとの `config_dvs_*` を足す。**設定 → vCenter** に「分散スイッチの読み取り」の行を足し、無効なら設定名を出す。DVPG が見えず記録も無い vCenter では「分散ポートグループが見えないため、読み取っていません」とする。

**構成変更のカード**は、記録の始まりを差分の種類ごとに選ぶ（`services/incident_timeline_view.py:1692-1730`）。今のままだと、構成の記録の始まりで DVPG の差分を省いたり、「記録をやり直す前の値」と誤って付けたりする。

#### そのほかの影響

| 場所 | 変えること | 変えないと起きること |
|---|---|---|
| `services/inventory_config_diffs.py:27-81` | 種類 3 つと項目の表示名 | 画面と報告書に `dvs_portgroup` のような内部の名前が出る |
| `collectors/config_values.py:333` | `host_dvs_uplinks` を、要素を持つ種類に足す（D2） | 要素の中の項目ごとの差分にならない |
| `mocks/mock_inventory.py:98-104,129-223` | DVS 1 つと、今ある DVPG の構成 | モックとシードに差分が出ない |
| `services/incident_timeline_export.py:408` | 継承の印を「DVS の既定に従う」と出す | 報告書に `inherited` と出る |

- `config_object_count` は変わらない（① の数は別の列に入る）。
- **前の版に戻すと、DVS と DVPG の今の値の行は、前の版の保存で消える。** 差分の行は残り、種類の名前が内部の名前で出る。ホストのアップリンク（D2）の行はホストの moid なので消えず、もう一度上げたときの最初の差分は、戻していた期間の幅を持つ。

### 2.4 ② 記録

**構成の記録ではなく、状態の記録に入れる。** リンクの速度は、設定ではなく、接続先との間で決まった今の結果だからである。

- キーは `host.pnic`、要素は装置名（`vmnic0`）。対象はホスト。
- 基本の状態の要求（`HOST_STATE_PATHS`）に `config.network.pnic` を足す。**往復は増えない。** ホストごとの追加の読み取り（`HostStateRead`）にすると、ホスト 20 台ごとに要求が増える。
- **応答の大きさの見当:** 項目を埋めた `PhysicalNic` を直列化すると、1 つ約 640 バイトだった（手で作った値で、実機の値ではない）。NIC の数を掛けると、ホスト 100 台・4 個ずつで約 0.26 MB、100 台・8 個ずつで約 0.5 MB、500 台・8 個ずつで約 2.6 MB になる。2.1 と同じ速さ（265 KB を 0.06〜0.08 秒）なら、順に 0.1 秒、0.2 秒、0.8 秒ほどの見当である。B で測る。
- **`INVENTORY_STATE_PNIC_ENABLED`（既定 `true`）を足し、② だけを止められるようにする**（6.1 の 3）。`false` の間はパスを要求に入れず、`host.pnic` を持ち越す。今は `INVENTORY_STATE_ENABLED` を切るしかなく、VM とホストの状態の記録がすべて止まる。先例は `INVENTORY_STATE_SENSORS_ENABLED`。
- 拒まれると基本の状態の全体が失敗する。同じ型の `config.network.vswitch` は実機で読めているので、危険は小さいと見ている（**推測**。B で確かめてから C をマージする）。

#### 値

| 項目 | 中身 | 比べるか |
|---|---|---|
| `link` | `up` か `down`。NIC の行があって `linkSpeed` が無ければ `down` | 比べる |
| `speed_mb` | 速度（Mbps の整数。`speedMb` のまま）。`down` なら None | 比べる |
| `duplex` | 全二重なら真。`down` なら None | 比べる |
| `configured_speed_mb`・`configured_duplex` | 手で決めた値（`spec.linkSpeed`）。None は自動 | 比べない |
| `max_speed_mb` | `validLinkSpecification` の最大。無ければ None | 比べない |

- `linkSpeed` が無いことを「リンクが落ちている」と読むのは、**実機では未確認**。`speedMb` が 0 で返ることがあるかも未確認で、0 なら `down` とみなす。
- 比べない項目も、同期のたびに書き直す（`refresh_value`）。設定を変えて速度が変わったときは、速度の変化の行に、変更後の設定の値も入る。
- `max_speed_mb` は、記録を始める前から遅かった NIC（10 Gbps の NIC が 1 Gbps で動いている）に気づくために持つ。
- MAC アドレス、PCI の番号、ドライバーの名前は保存しない。

#### 何を変化とするか

- リンクの上げ下げ、速度、二重のどれかが変われば、変化の行を 1 行書く。待って確定することはしない（ハートビートなどと同じ。`docs/plans/2026-12-08-entity-state.md:189`）。
- **量の上限:** 同期 1 回につき、NIC 1 つで最大 1 行。オートネゴシエーションで毎回揺れ続けても、既定の間隔で 1 日 144 行、30 日で 4,320 行である。間引かない。
- **同期の間（既定 10 分）に落ちて戻った変化は残らない。** 短い切断は、今までどおりイベントで見る。
- NIC の行が消えたら `removed` になる。NIC の故障や、番号の付け直しで起きる。

#### 持ち越し

- 接続していないホスト、`missingSet`、`propSet` に無いとき、配列が空のときは、`host.pnic` を持ち越す。物理 NIC が 1 つも無いホストは無いとみなす。
- `HOST_CARRIED_KEYS` に足す。足し忘れると、切断のたびに全 NIC が `removed` になる（1.2）。
- 同じ装置名が 2 つ返ったら、最初の 1 つを残して警告に数を出す。

#### 保存

既存の表に入り、**移行は要らない。** 保持は `INVENTORY_STATE_RETENTION_DAYS`（既定 30 日）。今の値は、ホスト 1 台につき NIC の数だけ増える。

### 2.5 見せ方

| 場所 | ① | ② |
|---|---|---|
| 構成変更のカード | D1b・D1c（イベントの対象の moid が合えば出る） | 出さない（構成ではない） |
| タイムライン（対象で絞ったとき） | D1c（既存の「構成の差分」の欄） | E（6.1 の 5） |
| 対象の詳細 | D1c（DVPG に「構成の差分」を出す） | C（今の一覧と、期間の変化） |
| 報告書と、タイムラインの調査資料 | D1b・D1c（カードに添う分） | 入れない |
| インシデントの調査資料（ZIP） | 上と同じ | **発火時の材料があるインシデントでは、`host.pnic` の変化が入る**（材料をそのまま ZIP に入れるため。1.2） |
| 発火時の材料（Issue #577） | 変えない | 変化の一覧に、自動で入る（1.2） |
| アラート | 入れない | 後続（6.1 の 6） |
| LLM の材料 | 入れない（今の規則のまま） | 入れない |

- **C には、表示の文を必ず含める。** 記録だけを先に出すと、対象の詳細の変化の一覧に「（この画面では値を出していません）」が並ぶ。書き方は「10 Gbps・全二重 → 1 Gbps・全二重」「リンクなし」とする。
- 対象の詳細では、ホストの「現在の状態」に物理 NIC の表を足す。要素を持つキーなので、読み込みの要求が 1 つ増える。
- リンクなしの NIC に、警告の色は付けない。使っていない NIC は、いつもリンクなしだからである。
- **対象の詳細の「差分を記録していない種類」の判定を、区分ではなく種類の名前で行う**（D1c。`NO_CONFIG_DIFFS_NOTE` と `recordsDiffs` を置き換える）。区分 `network` をまとめて「記録している」に変えると、記録していない標準のネットワークと NSX のネットワークで「差分はありません」と出る。
- **D1b は既定で無効にして出し、D1c で文をそろえてから既定を切り替える**（6.1 の 2）。先に有効にすると、DVPG の差分があるのに「記録していません」と出る期間ができる。
- 値には DVPG とアップリンクの名前が入る。標準のポートグループと同じ扱いで、viewer にも見え、報告書にも入る。利用者ガイドの「外部に渡すとき」の説明（`docs/userguide/timeline.md:681-687`）に、分散スイッチの分（D1c）と、発火時の材料に入る物理 NIC の装置名・速度の分（C）を足す。

### 2.6 収集の時間が増えないことの確かめ方

**テスト（D1b。実時間を使わない）**

1. 偽の接続で、呼び出しの名前の列を記録する。DVPG も保存済みの行も無いとき、① を有効にした回と無効にした回で、列が同じである。
2. 同じ条件で、要求を直列化した XML と、センサーなどに渡す時間の上限も同じである。
3. DVPG が 1 つあると、読み取りの要求がちょうど 1 つ増える（守りが効いていることの裏返し）。DVPG が見えず、保存済みの行だけがあるときも増える。
4. 締め切りの判定は、時計を差し替えて確かめる。

**テスト（C）:** 基本の状態の要求の数が変わらず、増えるパスが `config.network.pnic` の 1 つだけである。設定で ② を止めると、要求の XML が変更の前と同じになる。

**vcsim（手元だけ）:** DVS のある既定の構成と、`-pg 0` の構成で、同期の本体を流し、呼び出しの数を比べる。

**実機（B の道具）:** `config.network.pnic` のホスト 1 台あたりの大きさと、足す前後の要求の時間を測る。時間は目安で、合否には使わない。

## 3. 実機の値なしで進めるための作り

検証用の vCenter に DVS があるかは**未確認**である。検証用の vCenter は 8.0.3 で、ホストは 1 台（`docs/plans/2026-12-08-storage-paths.md:148`）。

### 3.1 確かめの道具（PR B）

既存の 2 つの道具に足す。読み取り専用で、DB にも vCenter にも書かない。**名前・moid・VLAN の番号は出さず、件数・型・大きさ・時間だけを出す。**

- `scripts/probe_inventory_config.py --dvs`: DVS と DVPG の数、パスごとの受け付け（狭いパスも試す）、種類の名前、アップリンク用の DVPG の有無、VLAN の型ごとの数、継承の印の組み合わせごとの数（全体と項目、DVS と DVPG）と値の有無、`uplinkPortPolicy` の型、セキュリティの 2 つの入れ物の食い違いの数、`proxySwitch` の有無と、アップリンクの名前を引けた数、1 対象あたりの大きさ、時間、2 回読んだときに変わった項目の名前。
- `scripts/probe_entity_state.py --pnic`: NIC の数、`linkSpeed` の有無、速度ごとの数、`speedMb` が 0 の数、`validLinkSpecification` の有無、1 台あたりの大きさ、2 回読んだときの変化の数。

実機で流すのは、`--dvs` も `--pnic` も、利用者の許可を得てから、アプリの接続の経路で行う（6.1 の 1）。

### 3.2 見本を 1 か所に集める

- `tests/fixtures/dvs_samples.py` と `tests/fixtures/pnic_samples.py` に、見本を集める。1 件ごとに、内容を表す ID と `origin`（`real`・`vcsim`・`guess`）を付ける。
- **見本は、偽のオブジェクトではなく pyVmomi の型で作る。** 型に無い属性を書くと、作るときに例外になる（1.6 のときに確かめた）。属性の名前の誤りを、実機の前に見つけられる。
- 正規化のテストは、この見本だけを読む。実機の値が届いたら、見本を差し替え、落ちたテストに沿って正規化を直す。

| 推測 | 外れたら直す場所 |
|---|---|
| `config` と `config.defaultPortConfig` は実機で読める | `collectors/dvs_config.py`（新規）のパスの表 |
| 部分型の値（VLAN など）は、受け取った値にそのまま入っている | 同じファイルの正規化 |
| `inherited` が真なら、DVS の既定に従っている | 同上（継承の規則） |
| セキュリティは `macManagementPolicy` を先に見てよい | 同上 |
| DVS には必ずアップリンク用の DVPG がある | 送る条件（2.1）。外れると、アップリンク用も含めて DVPG の無い DVS を記録しない |
| `linkSpeed` が無ければリンクが落ちている | `collectors/entity_state.py` の `host.pnic` の正規化 |

保存を始めた後に正規化を直すときは、版（`FORMATS`、`StateKeyRule.format`）を上げる。版の違いは差分にならない。

### 3.3 実機での確かめ

DVS は、ホストを 1 台もつながなくても作れる見込みである。**空の DVS と DVPG を検証用の vCenter に作れば、VLAN・チーミング・セキュリティ・継承は確かめられる。** 作るのは変更の操作なので、利用者が行う（6.1 の 1）。

| 確かめること | 空の DVS で足りるか |
|---|---|
| パス、型、継承、セキュリティ、DVS の既定の変更 | 足りる |
| 受け入れ条件 1（VLAN とチーミングを変えて、カードに前後の値が出る） | 足りる |
| DVPG のイベントに `net` が入り、カードに差分が添うか | 足りる |
| ホストごとの vmnic の対応（D2）、`host[]` の大きさ | 足りない（ホストの接続が要る） |
| 多数の DVPG での大きさと時間 | 足りない（1 つあたりの大きさから見積もる） |

② は、検証用のホストの今の値は読める見込みである。リンクを落とす・速度を変える確かめは、使っていない NIC があるときだけ、利用者が行う。

## 4. PR の分け方

実装とレビューは `.claude/agents/implementer.md` と `.claude/agents/reviewer.md` の定義で行う。1 本 1,000 行ほどまで。

**② を先にする。** DVS が無くても最後まで確かめられ、① の実機の用意を待たずに進められる。

| 順 | PR | 前提 | 移行 | 行数の見当 | 実機なしで確かめられる範囲 |
|---|---|---|---|---|---|
| 1 | B | — | 無 | 500〜750 | 道具のテストと vcsim まで。結果は実機が要る |
| 2 | C | B の結果（`--pnic`） | 無 | 700〜950 | 速度の変化から画面まで。落ちた NIC の返り方は実機 |
| 3 | D1a | B の結果（`--dvs`）か、6.1 の 2 の決定 | 無 | 450〜650 | 見本での正規化と差分。値の返り方は実機 |
| 4 | D1b | D1a | **有** | 750〜1,000 | 呼び出しの数、保存、失敗の扱い、記録の状態の API |
| 5 | D1c | D1b | 無 | 400〜600 | 画面と報告書の文のすべて。既定の切り替えは実機 |
| 6 | D2 | D1c | **有** | 450〜650 | 見本まで。vcsim では値が返らない |
| 7 | D3 | D1c | 無 | 200〜350 | すべて |
| 8 | E | C | 無 | 350〜500 | すべて |

本計画書を除いて 8 本。行数はテストを含む見当で、測ったものではない。合計は 3,800〜5,450 行。D1 を 3 本に分けたのは、1 本では 1,000 行を超えるためである。**D1b が 1,000 行を超えそうなら、保存の処理を種類ごとに分ける所（動きは変わらない）を、先に別の PR にする。** 移行の番号は、着手のときの先頭（`alembic heads`）に続ける。

### B. 実機の確かめの道具

- **範囲:** 3.1。表と収集には触れない。
- **触るファイル:** `scripts/probe_inventory_config.py`、`scripts/probe_entity_state.py`、`tests/test_probe_inventory_config.py`、`tests/test_probe_entity_state.py`、`docs/operations/backend-operations.md`
- **テスト:** 名前・moid・VLAN の番号が出力に出ない。DVS が 0 のとき、その旨を出して正常に終わる。パスが拒まれても、ほかのパスの結果を出す。要求が直列化できる。
- **確かめる方法:** vcsim（DVS ありと `-pg 0`）。実機は、許可を得てから流し、結果を本書の 1 章に書き足す。

### C. ② リンクの状態と速度

- **範囲:** 2.4 と、2.5 の ② のうち対象の詳細と文書。
- **設定:** `INVENTORY_STATE_PNIC_ENABLED`（既定 `true`。6.1 の 3）。
- **触るファイル:** `settings.py`、`.env.example`、`services/inventory.py`（設定を渡す）、`collectors/entity_state.py`、`services/entity_state.py`、`services/entity_state_views.py`、`api/routes/inventory.py`（説明の文）、`mocks/mock_inventory.py`、`dev/screenshot_e2e_seed.py`、`frontend/src/panels/entity/entityStates.ts`・`EntityStateSection.tsx`、`docs/development/backend.md`、`docs/operations/backend-operations.md`、`docs/userguide/entity-detail.md`・`timeline.md`・`incidents.md`（外部に渡すときの確認）、`CHANGELOG.md`
- **テスト:**
  - 10,000 から 1,000 への変化が、前後の値を持つ 1 行になる（受け入れ条件 2）
  - リンクが落ちる・戻る、二重だけが変わる
  - 設定の値と最大の速度だけが変わっても、変化の行ができず、今の値は新しくなる
  - 初めての観測で、変化の行ができない
  - 切断中のホスト・`missingSet`・`propSet` に無い・空の配列で、行が消えず `removed` もできない
  - 要求の数が変わらず、直列化できる。設定で止めるとパスが入らず、行が残る
  - 発火時の材料の ZIP に `host.pnic` の変化が入る（2.5 の表のとおりであることを固定する）
  - `key` を省いた今の状態の API に、NIC の行が混ざらない
  - 画面で、変化の一覧に「値を出していません」が出ない
- **確かめる方法:** SQLite と PostgreSQL（`tests/services/test_entity_state.py` は既に CI のジョブにある）、vcsim（手元）、vitest、`tsc -b`、ビルド。明暗の両テーマと 4 つの横幅。

### D1a. ① 読み取りと正規化

- **範囲:** 2.1 の「読むもの」と 2.2（ホストの分を除く）。同期からは呼ばない。
- **触るファイル:** `collectors/dvs_config.py`（新規）、`tests/fixtures/dvs_samples.py`（新規）、`tests/collectors/test_dvs_config.py`（新規）
- **テスト:**
  - VLAN の変更と、チーミングの変更が、前後の値を持つ差分になる（受け入れ条件 1 の前半）
  - トランクの範囲の順と区切り方だけが違っても、差分が出ない。アクティブの並びが変わると出る
  - 全体の印と項目の印が食い違うとき、項目の上書きが残る。セキュリティの 2 つの入れ物で、片方だけが上書きのとき、その値が残る
  - DVS の既定を変えると、差分は DVS の 1 行だけで、継承している DVPG には出ない。DVS の側の印が継承でも、値が残る
  - **継承から上書き、上書きから継承、継承から「値なし」への変更が、それぞれ別の差分になる。** 既定と同じ値で上書きしても、差分になる
  - 上書きの印があって値が None のとき、None になる。セキュリティでは、もう一方の入れ物に上書きの値があればそれを使う
  - 継承している知らない VLAN の型は `"inherited"`、上書きしている知らない型は持ち越し
  - ポートの数や `configVersion` だけが変わっても、差分が出ない
  - 要求が直列化でき、宣言の型に無いパスを含まない
- **確かめる方法:** 上のテストと vcsim（手元）。

### D1b. ① 同期への組み込み、保存、記録の状態

- **範囲:** 2.1（D2 を除く）と、2.3 の保存・列・API・カードの記録の始まり。
- **触るファイル:** `db/models.py` と移行 1 本、`settings.py`、`.env.example`、`collectors/config_values.py`（種類の版）、`collectors/dvs_config.py`、`services/inventory.py`、`services/inventory_config.py`、`services/inventory_config_diffs.py`、`services/incident_timeline_view.py`、`api/schemas/inventory.py`、`api/routes/inventory.py`、`mocks/mock_inventory.py`、`frontend/src/utils/collectionErrorMessage.ts`・`collectionErrorRecords.json`（新しい例外の型。`tests/test_collection_error_records.py` の一覧も直す）、`docs/development/backend.md`、`docs/operations/backend-operations.md`、`CHANGELOG.md`
- **設定:** `INVENTORY_CONFIG_DVS_ENABLED`。この PR では既定 `false`。
- **テスト**（`tests/services/test_inventory_config.py`、`tests/test_incident_timeline_config_changes.py`、差分の API、移行）:
  - VLAN とチーミングの変更が、API とカードに前後の値とともに出る（受け入れ条件 1）
  - 2.6 の 4 つ（受け入れ条件 3）
  - **DVPG の差分の API が、① の無効・一度も読めていない・失敗中・記録中を、別の応答にする。構成の記録が `ok` のときも、① の状態を返す**
  - **記録中で差分が 0 件の DVS が、種類と名前を持ち、`source=dvs`・`ok` を返す**
  - 4 つの設定と vCenter の接続のどれを無効にしても `disabled` になり、`disabled_by` が合う
  - 後から ① を有効にすると、`recorded_since` が ① を最初に読めた時刻になる
  - ① の失敗（2.1 の表の型ごと）で、DVS と DVPG の行が残り、ホスト・クラスタ・VM の構成とその成否が変わらない。次に読めた回の差分の幅が、失敗の前の時刻から始まる
  - **① の応答が返らないまま期限が来ても、先に渡した構成が保存される**（偽の読み取りを `Event` で止め、時計を差し替える）
  - 構成の失敗の回にも ① を保存できる。構成の保存が、① の行を消さない
  - 設定で ① を止めると、DVPG があっても要求を送らず、行は残る
  - DVPG が見えない回に、保存済みの行があれば要求を送る。0 件の 1 回目は行が残って失敗になり、2 回目で消えて、件数が警告に残る
  - 一部だけ消えた DVPG の行だけが消える。関係に見えて ① に無い DVPG は残る
  - vCenter の作り直し（`instance_uuid` の変化）で、① の行と始まりだけがやり直しになる
  - LLM の材料に差分が入らない
- **確かめる方法:** SQLite と PostgreSQL（移行を含む。既存のファイルは CI のジョブにある）、vcsim（手元）、vitest（収集の失敗の案内）。実機は 3.3。

### D1c. ① 画面と報告書の文、既定の切り替え

- **範囲:** 2.3 の画面の文、2.5 の ① の分。
- **触るファイル:** `frontend/src/api/schemas/inventory.ts`、`frontend/src/panels/timeline/TimelineConfigDiffSection.tsx`（`statusMessage`）・`TimelineConfigDiffList.tsx`（`valueText`）、`frontend/src/panels/entity/EntityEventSection.tsx`（`NO_CONFIG_DIFFS_NOTE`・`recordsDiffs`）・`entitySections.tsx`・`EntityDetailPanel.tsx`（種類の名前を渡す）、`frontend/src/panels/settings/VCentersPanel.tsx`、`frontend/src/help/tabHelpContent.ts:76`（「構成の差分（ホスト・VM・クラスタだけ）」）、`services/incident_timeline_export.py`、`settings.py` と `.env.example`（既定）、`docs/userguide/entity-detail.md:56`（「記録しているのはホスト・VM・クラスタだけ」）・`timeline.md`、`CHANGELOG.md`
- **テスト:**
  - **2.3 の表の 4 つの文が、DVPG と、種類の分かる DVS に出る。無効・一度も読めていない・失敗中では、0 件でも「差分はありません」と出ない**
  - 種類が分からない対象、標準のネットワーク、NSX のネットワーク、データストアで「差分はありません」と出ない
  - 対象の詳細で、DVPG に差分が出る
  - 継承が「DVS の既定に従う」と出る（画面と報告書）。片方の値が切り詰められた行でも同じ。ほかの種類の `inherited` という文字列は変えない
  - 設定の画面に、無効・対象なし・失敗・成功が出る
- **既定の切り替え:** 6.1 の 2 の条件を満たしたときだけ、既定を `true` にする。満たさなければ `false` のまま出し、切り替えは別の小さい PR にする。
- **確かめる方法:** vitest、`tsc -b`、ビルド、報告書のテスト。明暗の両テーマと 4 つの横幅。

### D2. ① ホストごとのアップリンク

- **範囲:** `host_dvs_uplinks`（2.1・2.2）と、ホストの差分に添える記録の状態（2.3）。
- **触るファイル:** `db/models.py` と移行 1 本、`collectors/dvs_config.py`、`collectors/config_values.py`、`services/inventory.py`、`services/inventory_config.py`、`services/inventory_config_diffs.py`、`api/schemas/inventory.py`、`mocks/mock_inventory.py`、`frontend/src/api/schemas/inventory.ts`・`TimelineConfigDiffSection.tsx`、文書
- **テスト:** vmnic を足す・外す・別のアップリンクへ移す。接続していないホストは持ち越す。**`proxySwitch` が拒まれても、DVS と DVPG の構成は保存される。** 送る条件を満たさない環境で要求が増えない。ホストの欄に、アップリンクの記録が無効・未記録・失敗中であることが出る（DVS の無い vCenter では何も出さない）。
- **確かめる方法:** 見本と、ホストをつないだ DVS のある実機。画面の文を足すので、明暗の両テーマと 4 つの横幅。**実機で確かめられなければ、マージを保留する。**

### D3. ① シード、利用者ガイド、画面の写し

- **触るファイル:** `dev/screenshot_e2e_seed.py`、E2E、`docs/userguide/timeline.md`・`entity-detail.md`、`docs/features/config-change-detection.md`、`docs/images`
- **テスト:** シードの DVPG の差分が、カード・タイムラインの欄・対象の詳細に出る（E2E）。シードとモックの値がずれず、余計な差分が出ない。
- **確かめる方法:** シードのテストと E2E。明暗の両テーマ。

### E. ② タイムラインのリンクの変化

- **範囲:** 対象をホストの moid で絞ったとき、影響範囲の「マウントの変化」と並べて「物理 NIC のリンクの変化」を出す。開いたときだけ読む。**API は足さない**（`entity-state-changes` に `key=host.pnic` を渡す）。
- **触るファイル:** `frontend/src/panels/timeline/TimelineNicChanges.tsx`（新規）とテスト、`TimelineImpactSection.tsx`、`docs/userguide/timeline.md`、`docs/images`
- **テスト:** 記録が無効・未記録・失敗が続くときの注記。0 件のとき「変化なし」と言い切らない。保存した結果を開いているときの扱いは、「マウントの変化」と同じにする。
- **確かめる方法:** vitest、`tsc -b`、ビルド、E2E。明暗の両テーマと 4 つの横幅。

## 5. 後続に回すこと

- リンクの切断と速度の低下のアラート（6.1 の 6）。使っていない NIC を外すため、標準 vSwitch と DVS のアップリンクの記録（D2）と突き合わせる。
- DVS を対象の詳細と全体の検索の種類に足すこと、影響範囲に DVS を入れること。
- ホストの詳細から、つながっている DVPG の差分をたどること。
- DVS の版（`productInfo.version`）、PVLAN の対応表（`pvlanConfig`）、DVPG のポートの割り当て方（`config.type`）の記録。Issue に無い項目である。PVLAN の番号は DVPG の `vlan` に残るので、対応表が無くても、DVPG の側の変更は分かる。
- DVPG の差分に、継承の元（DVS の既定）の値を添えること。
- ポートごとの上書き、LACP、NIOC、ヘルスチェック（2.2）。
- イベントの `configChanges`（`DvsReconfiguredEvent` などの任意の項目。6.5 から）を使うこと。変更の内容が文字列で入る見込みだが、実機の中身は未確認。
- 差分とリンクの変化を LLM に渡すこと。名前の匿名化を先に決める。

## 6. 決定

### 6.1 利用者に決めてもらうこと

**1. 実機での確かめ方と、道具を流す許可**

- (a)【推す案】道具（読み取り専用。件数・型・大きさ・時間だけを出す）を、検証用の vCenter で Claude が流すことを許可する。`--pnic`（物理 NIC）と `--dvs`（分散スイッチ）の両方。DVS が無ければ、ホストをつながない空の DVS と DVPG を 1 つずつ、利用者が作る（ライセンスで作れるかは未確認）
- (b) 道具も利用者が流す
- (c) `--pnic` だけを流し、分散スイッチは実機で確かめない（2 へ）
- 理由: vcsim が受け付けたパスを、実機が拒んだ例がある（1.5）。新しいパスは、実機で確かめてからマージする決まりである（`docs/development/backend-internals.md:92`）。② も、B の結果を見てから C をマージする。
- 変わる PR: B の流し方、C・D1a・D1b の時期。D2 には、ホストをつないだ DVS が要る。

**2. 分散スイッチを実機で確かめられないとき、どう出し、Issue #567 をいつ閉じるか**

- (a)【推す案】既定で無効のまま出し、「実機では未確認」と書く。**Issue #567 は、有効にするまで閉じない。** 有効にする条件は「実機でパスと値を `--dvs` で確かめ、DVPG の VLAN とチーミングの変更が前後の値とともに出ること」とする
- (b) 既定で無効のまま出し、同じ条件を書いた追跡の Issue を作って、Issue #567 は閉じる
- (c) 既定で有効にして出す。失敗しても、ほかの構成の記録は止まらない（2.1）
- (d) 確かめられるまで D1b と D1c を出さない
- 理由: LUN とパスの記録（`STORAGE_PATHS_ENABLED`）は、同じ理由で 2026-12-09 に既定で無効にして出し、今も無効のままである。閉じると、無効のまま忘れられやすい。無効であることは、画面にも出す（2.3）。1 で確かめられたら、D1c で既定を有効にする。
- 変わる PR: D1c（既定）。(a)〜(c) は `backend-internals.md:92` の決まりの例外になる。

**3. 「DVS のない環境では、収集の時間が増えない」の読み方と、② を止める設定**

- (a)【推す案】この条件は ①（分散スイッチ）についてのものと読む。② はどの環境でも応答を少し大きくするので、② だけを止める設定 `INVENTORY_STATE_PNIC_ENABLED`（既定で有効）を足す
- (b) 同じ読み方で、設定は足さない。止めるには、VM とホストの状態の記録をすべて止めることになる
- (c) ② にも当てはめ、② を既定で無効にする
- 理由: ② の増え方は、ホスト 100 台・NIC 8 個ずつで約 0.5 MB、500 台で約 2.6 MB の見当で、往復は増えない（2.4。実機では測っていない）。
- 変わる PR: C。

**4. 「アップリンク」をどこまで記録するか**

- (a)【推す案】DVS のアップリンクの名前に加えて、ホストごとに、どの vmnic がどのアップリンクにつながっているかも記録する（D2）
- (b) DVS のアップリンクの名前だけにする（D2 を作らない）
- 理由: 標準 vSwitch では、アップリンクとして vmnic を記録している。名前だけにすると、ホストの vmnic を DVS から外した変更が残らない。
- 変わる PR: D2 の有無。

**5. リンクの変化を、タイムラインにも出すか**

- (a)【推す案】対象の詳細（C）に加えて、ホストで絞ったタイムラインにも出す（E）
- (b) 対象の詳細だけにする（E を作らない）
- 理由: 調査はタイムラインから始まる。マウントとパスの変化も、タイムラインに出している。受け入れ条件は C だけで満たす。
- 変わる PR: E の有無。

**6. リンクの切断と速度の低下のアラートを、今回入れるか**

- (a)【推す案】入れず、後続の Issue にする
- (b) 今回入れる。状態のアラートに条件を足す
- 理由: 使っていない NIC はいつもリンクなしなので、使っている NIC を見分ける記録（D2）が先に要る。「遅い」の基準も、記録を見てから決めるほうがよい。
- 変わる PR: (b) なら D2 の後に、評価・ルールの画面・通知の文の PR が 1〜2 本加わる。

### 6.2 こちらで決めたこと

| 決めたこと | PR |
|---|---|
| ① は構成の記録、② は状態の記録に入れる。保持は今の設定（30 日） | C・D1b |
| ② は移行なし。① は、記録の状態の列を足す移行が D1b と D2 に 1 本ずつ | C・D1b・D2 |
| ① の成否と記録の始まりを、構成とは別に持つ。無効・未記録・失敗中に「差分はありません」と言わない | D1b・D1c |
| ① は構成の結果を渡した後に、別の結果として読む。① の失敗は、型によらず ① だけの失敗にする | D1b |
| DVPG は自分の moid で記録する。作成と削除は差分にしない | D1a・D1b |
| 継承している項目は固定の印にし、「値なし」と分ける。DVS の既定の値は DVS に記録する | D1a・D1c |
| DVPG も保存済みの行も無ければ、① の要求を送らない。1 つも返らない回は、1 回だけ行を残す | D1b |
| `proxySwitch` は別の要求にする | D2 |
| 部分型にだけある属性を、パスに書かない | D1a |
| 二重の変化も、リンクの変化に数える。間引きも、確定待ちもしない | C |
| 今の収集の間隔（600 秒）を使い、専用のジョブを作らない | C・D1b |
| LLM の材料には入れない | C・D1b |

## 7. リスクと残す限界

- **変化の時刻は幅を持つ。** 分かるのは「前の値を最後に確かめた時刻」から「新しい値を読んだ時刻」の間である。収集の失敗が続くと広がる。
- **同期の間に元へ戻った変更は残らない。** リンクの短い切断と、すぐに戻した VLAN の変更が当てはまる。
- **カードに差分が添わないことがある。** 実機の DVPG のイベントの対象が DVPG でなければ、カードには出ない。DVPG の moid で絞れば見られる。
- **DVS の既定を変えたとき、影響を受ける DVPG は示さない。** 差分は DVS の行にだけ残り、継承している DVPG の画面には何も出ない。
- **DVS の差分に届く道が少ない。** DVS は対象の詳細にも全体の検索にも無い（1.3）。届くのは、構成変更のイベントのカードか、タイムラインで DVS の moid を指定したときだけである。カードから届くかは、実機の DVS のイベントの対象による（8 章の 10）。
- **継承から上書きへ変えた行に、前の実効値は出ない。** 「DVS の既定に従う → 20」とだけ出る。DVS の既定の今の値も、画面では見られない（差分しか出さないため）。
- **DVS の名前を変えると、ホストのアップリンク（D2）は「削除」と「追加」に見える。** 名前を要素にするためである。
- **NSX が管理する DVPG も記録する。** 数が多い環境での量と、VLAN の返り方は未確認。
- **長いトランクの範囲は、差分の行で切れる。** 1,024 文字を超えた分は出ない。
- **大きな環境で打ち切りが続くと、① は 1 度も記録されない。** DVPG の「構成の差分」の欄と設定の画面で分かる（2.3）。間引いて読む作りは、量を測ってから決める。
- **応答の 1 ページを待つ間は止められない。** ① の応答が返らないと、後ろの時刻の読み取りがその回は時間を失う。構成・センサー・証明書は失わない（2.1）。設定で ① を止められる。
- **DVS のある環境では、センサー・証明書・時刻の時間の取り分が減る。** 0.95T までの残りを等分する数が 1 つ（D2 で 2 つ）増えるためである。
- **1 つの DVPG だけを読めない回が続いても、その DVPG には「差分はありません」と出る。** 知らない VLAN の型や `missingSet` で持ち越した場合である。① の全体は成功なので、設定の画面の警告に数だけが出る。
- **DVPG が一部だけ見えなくなると、その行は知らせずに消える。** 権限の変更と、本当の削除を見分けられない。1 つも返らない回だけを守る。
- **② は、DVS の無い環境でも応答を大きくする**（2.4）。

## 8. 未確認のこと

**実機で確かめる（B）**

1. 検証用の vCenter に DVS があるか。無ければ、ライセンスで DVS を作れるか、ホストをつなげるか
2. 2.1 のパスが実機で読めるか、部分型の値（VLAN、アップリンクの名前など）が入って返るか、狭いパスが通るか
3. DVS に必ずアップリンク用の DVPG があるか
4. 継承の印の、全体と項目の組み合わせ。印が真の項目に値が入るか
5. セキュリティの 3 項目が、2 つの入れ物のどちらに入るか、両方なら同じ値か
6. DVPG・DVS・物理 NIC の、1 つあたりの大きさと時間
7. リンクが落ちた NIC の `linkSpeed` の返り方、`speedMb` が 0 になることがあるか
8. `validLinkSpecification` と `spec.linkSpeed` の返り方
9. 今の読み取り専用の権限で足りるか

**イベントか、ホストをつないだ DVS が要る**

10. DVPG と DVS の再構成のイベントに入る対象
11. `proxySwitch` の値と、アップリンクの名前の引き方（LACP を使う場合を含む）

**検証用の環境では確かめられない見込み**

12. vCenter 7.x と 9.x での違い
13. DVPG が数百から数千の環境での時間、vCenter がページを区切る大きさ
14. NSX が管理する DVPG の値

PR ごとの行数の見積もりも、測ったものではない。
