# 変更履歴

このファイルには、リリースごとの主な変更と、更新するときの注意を書く。版は [Semantic Versioning](https://semver.org/lang/ja/) に従う（1.0.0 より前は、互換性のない変更でも minor を上げる）。

同梱のパッケージの変更は、それぞれの CHANGELOG を参照する（[plugin-api](packages/plugin-api/CHANGELOG.md)）。

## 未リリース

### 更新の前に（互換性のない変更）

- **監査ログのレベルを INFO に固定した。** `vcenter_event_assistant.audit` は `LOG_LEVEL` にかかわらず INFO で記録する。
- **同梱の SQLite・PostgreSQL 用 Compose で app サービスの停止猶予を 75 秒にした。** 実行中の診断の完了と結果の保存を待つため、`stop_grace_period: 75s` を設定した。
- **更新すると完了したタスクの収集が始まる。** 失敗は標準で 50 点になり、閾値が 50 点以下のイベントスコアのアラートが新たに発火することがある。失敗した vMotion は vCenter のイベントとタスクの結果の 2 行になる。
- **イベントの API 応答とイベントタブの CSV に主な対象の `entity_moid` を加えた**（Issue #347）。CSV では `entity_type` の直後に列が増えるため、列の位置で読んでいるスクリプトは直す必要がある
- **イベントに主な対象の名前と種別を入れるようにした**（Issue #347）。ホストの接続切れなどのイベントに対象の名前が入り、`entity_type` は `HostSystem` や `VirtualMachine` の形になる
  - 保存済みの行は更新しない。保持期間（`event_retention_days`、既定 7 日）が過ぎるまでは、空欄や引数の型名が入った古い行と新しい行が混ざる
- **`EventEx` と `ExtendedEvent` のイベント種別に `eventTypeId` を使うようにした**（Issue #346）。前後の空白を除いて空か 512 文字を超える場合は、クラス名を使う
  - `vim.event.EventEx` と `vim.event.ExtendedEvent` に設定したスコアルールとガイドは、それぞれのクラス名で保存した古い行と、`eventTypeId` が空などでクラス名を使う新しい行にだけ当たる。`ExtendedEvent` は `eventTypeId` が必須なので、ほぼすべてが新しい種別になる。ID で取り込まれるイベントに適用するには、`esx.problem.storage.apd.start` などの ID で設定し直す。スコアルールは種別の完全一致で適用する
  - イベントスコアのアラートは種別を状態のキー（`context_key`）にする。これまでクラス名ごとに 1 件にまとまっていたアラートの状態と再通知の間隔は `eventTypeId` ごとに分かれるため、更新直後から通知が増えることがある
  - `vim.event.EventEx` と `vim.event.ExtendedEvent` で発火中のイベントスコアのアラートは自動で解消されないため、手で解消する
  - 保存済みの古い行は `event_retention_days`（既定 7 日）が過ぎると消える
- **新しく取り込む 5 種別のイベントに、要注目スコアの種別加点（+40）が付くようにした**（Issue #350）。対象は `vim.event.VmFailedToPowerOnEvent`、`vim.event.VmFailedToStandbyGuestEvent`、`vim.event.VmFailedToSuspendEvent`、`vim.event.HostConnectionLostEvent`、`vim.event.DatastoreRemovedOnHostEvent`。vSphere API に存在しない `HostNotRespondingEvent` は対象から外した
  - この加点だけで要注意（40 点以上）になり、概要・ダイジェストの要注意件数に入り、概要タブのアテンションドットの対象になる。WEB 調査のスコア条件（`research_event_score_threshold`、既定 40）も満たすため、調査件数が増えることがある（1 サイクルの上限は `research_max_per_cycle`）
  - 取り込み時に重大度が付かない 5 種別は、スコアルールの加算が 0 なら、警告語の有無に応じて 40 点か 50 点になり、イベントスコアのアラートの既定の閾値（60 点）には届かない。閾値が 40 点以下のときや、警告語を含むイベントで閾値が 50 点以下のときは、通知が増えることがある
  - 更新時に保存済みのスコアとタグは変わらず、古い行は保持期間（`event_retention_days`、既定 7 日）が過ぎると消える。それまでは、概要の「種別上位」とダイジェストの種別表がその都度計算する最大スコアと、イベント一覧が表示する保存済みのスコアが食い違うことがある
  - すぐに揃えたいときは、対象の種別のスコアルールを保存する。ルールが無い種別には加算 0 のルールを追加する（追加後に削除してもよい）。各ルールの操作はその種別の行を、スコアルールの JSON インポートは全イベント行を再計算する。再計算するとスコアもタグも現在の採点方法に揃う。インポートは 1 回の要求で全行を読み込むため、行が多い環境では時間がかかる
- アラートルールを更新する `PATCH /api/alerts/rules/{id}` には、一覧などで取得した `revision` が必要になった（Issue #279）。直接呼び出すスクリプトは本文に `revision` を含める。複数台で運用する場合は旧バックエンドを停止し、全台を更新してから書き込みを再開する。 [API の仕様](docs/development/backend.md#24-ルールガイドアラート)
- `PATCH /api/alerts/rules/{id}` は `config` をルールの種類ごとに検証する。これまで更新できた不正な設定（イベントスコアの範囲外の `threshold` や `cooldown_minutes: 0`、メトリクス閾値の `metric_key` の欠落など）は 422 になる。
- ローカルログインを無効にすると、ローカルユーザーの既存セッションも失効する（Issue #292）。複数台で運用する場合は旧設定のインスタンスを停止してから切替を完了する。[ディレクトリ認証ガイド](docs/userguide/directory-auth.md#11-ディレクトリだけで運用する)
- 旧形式のプラグイン用環境変数が複数のプラグインに対応する場合は、対象のプラグインが起動しない（Issue #299）。起動ログに出る変数を一意な新形式に置き換える。[移行方法](docs/operations/collector-plugins.md)
- SSH の接続先にはスコープ指定のない IPv6 アドレスか DNS 名を使う（Issue #294）。既存設定でスコープ付きリテラルを指定している場合は接続先を更新する。
- **公式 Compose で、アプリ、プラグインワーカー、wheel インストーラ、sdist ビルダーを別の非 root ユーザーで実行する。** 既存環境ではプラグインを専用ボリュームへ移行する（Issue #274）。[移行手順と脅威モデル](docs/operations/collector-plugins.md#脅威モデル)
- **ディスク I/O の合計の指標名が、`host.disk.usage_pct` から `host.disk.usage_kbps` に変わった**（Issue #316）。値は vSphere の `disk.usage`（KB/s）で、以前から % ではなかった。集める値は変わらない
  - 保存済みのサンプル・アラートルール・スナップショットは、起動時のマイグレーション（`b5c6d7e8f9a0`）が新しい名前に付け替える。サンプルが多い環境では、付け替えが終わるまで起動に時間がかかる（[バックエンド運用ガイドの 5.4](docs/operations/backend-operations.md#54-索引を足すマイグレーションの所要時間)）
  - 手元に残したアラートルールの JSON に古い名前があれば、取り込む前に `metric_key` を直す。古い名前のまま取り込んだルールは発火しない
  - メトリクスの API を `metric_key=host.disk.usage_pct` で呼んでいるスクリプトは、新しい名前に直す
- **`POST /api/incident-timeline` を消した**（Issue #325）。画面からは使っていなかった
  - この API を直接呼んでいるスクリプトは、`POST /api/incident-timeline/view` に移す。応答の形は違う（時間バケットごとの集計ではなく、個々の出来事の一覧）
  - 要求の項目も違う。`/view` は `include_period_metrics_*`・`alert_top_n`・`top_notable_min_score` を受け付けず、送ると 422 になる。重要度の下限は `min_score`、対象の種別は `sources` で指定する
  - 時間バケットごとの形が必要なら、同じ形の `incident_timeline` が `POST /api/chat/preview` の応答に入っている。ただし operator 以上の権限と `messages`（1 件以上）が要り、本番では `CHAT_PREVIEW_ENABLED=true` にしないと 404 になる
  - 保存済みのスナップショットはそのまま開ける
- **`POST /api/incident-timeline/snapshots/manual` の外側の `from` / `to` に、常に 90 日の上限を当てるようにした**（Issue #330）。今まで `view_request` か `build_request_payload` が 90 日以内なら、外側が 90 日を超えていても 201 で保存できていた。これからは 422 になる
  - 影響するのは、この API を直接呼んで、外側だけ 90 日を超える本文を送っているスクリプト
  - 外側の `from` / `to` を、`view_request` と同じ 90 日以内の期間にする
  - 画面は外側にも表示中の期間を送るので、画面からの保存には影響しない
- **`POST /api/incident-timeline/view` は最小スコアに満たない構成変更も一覧に返すようになった。** 追加した行の枠は別に設けているため、`len(items)` が `item_limit` や `total_items` を超えることがある。
  - 影響するのは、応答のイベント行がすべて最小スコア以上だとみなす処理や、一覧の長さを `item_limit` や `total_items` と比較するスクリプト。
  - 対処は、構成変更の種類を `config_change_kind` で確認し、追加した行を見分ける場合は `score` と最小スコアを比較する。追加した行の表示件数は `config_change_items_shown` を使い、従来の行の表示件数は `len(items)` からこの値を引く。

### 追加

- viewer 以上で使える `POST /api/incident-timeline/alarm-clues` を追加した。アラーム区間 1 件の対象と発生の前後（1 時間前〜30 分後）に絞って、最初の兆候・新しいイベントの種別・発生までの構成変更を返す。本体の集計とは別の枠で数える。
- タイムラインの件数の俯瞰に、重大・エラーの項目と構成変更の印を追加した。印を押すと、その種類と時間帯で最新の項目を時系列リストで開ける。
- タイムラインの件数の俯瞰の下に、期間中に鳴っていた vCenter のアラームを 1 件 1 行の横棒で並べる。終わりが分からない間は斜線、表示期間の外へ続く端は尖らせて示す。
- タイムラインを ESXi ホストで絞ると「負荷の高い VM」に指標ごとの上位と最大値を表示する。VM 名からピーク時刻を目印にしたグラフを開ける。VM のグラフでは収集が途切れた区間で線を切る。
- viewer 以上で使える `GET /api/inventory/top-vms` を追加した。指定期間中、そのホストに所属していた VM の指標別上位と、ホストの CPU・メモリ状態・ディスク遅延のピークを確認できる。
- **ESXi ホストの CPU Ready・メモリ状態・ディスク最大遅延と、高負荷ホストの上位 VM を収集する組み込みコレクタを追加した。** メモリ圧迫は `mem.state` で判定し、ディスク最大遅延には NFS データストアの読み書き遅延も含める。VM は CPU Ready、Co-Stop、バルーニング、スワップ、ディスク遅延の各指標で上位 5 台までを記録する。判定の閾値、台数、取得幅は設定で変更できる。[設定方法](docs/userguide/plugins.md#61-高負荷ホストの上位-vm-を収集する設定)
- 平常時との比較で、イベントのコレクタが取りきれなかった時間帯を過去の週から除く（Issue #443）。組み込みのイベントとタスクのコレクタは、取りこぼさずに取った時刻の範囲を記録する。メトリクスだけが届き、イベントの収集が失敗した時間帯を「0 件の週」として帯に入れない。記録を始める前の週は、これまでどおり集計の有無で選ぶ（新しく足したプラグインの種別も同じ）。外部プラグインは `claims_event_range = True` で同じ扱いにできる（plugin-api 1.8.0）。[プラグインの作り方](docs/development/collector-plugin-authoring.md)

- 通知履歴で、選択した行をまとめて削除できるようにした（管理者）。表示中ページのすべて選択にも対応する。`POST /api/alerts/history/bulk-delete`。[アラート機能の使い方](docs/userguide/alerts.md)

- ストレージデバイスの恒久的な喪失（PDL）を障害パターンとして検知する（Issue #398）。同じホストとデバイスで 300 秒以内に続くイベントは 1 件にまとめる。通知と調査資料には特定できたデバイス ID を出す。デバイスを特定できない検知では、タイムラインと調査資料にイベント ID を併記する。[障害パターン](docs/userguide/timeline.md#検知した障害パターン)

- タイムラインで対象を moid で絞ると、影響範囲の隣で観測した構成の差分を確認できる。「構成変更」カードにも関連する差分を表示する。設定の vCenter 一覧に、構成の読み取りの成否、警告、読み残した VM の台数を表示する。[タイムラインの使い方](docs/userguide/timeline.md#構成の差分)
- viewer 以上で使える構成差分 API `GET /api/inventory/config-diffs` を追加した。タイムラインの構成変更と調査資料に観測した差分を添え、`GET /api/inventory/status` で構成の収集状態を確認できる。
- ESXi のビルド、クラスタの HA・DRS、標準 vSwitch・ポートグループ、VM の構成の差分を記録するようにした。`INVENTORY_CONFIG_ENABLED`（既定 `true`）で切り替え、`INVENTORY_CONFIG_RETENTION_DAYS`（既定 30 日）で差分の保持期間を指定する。
- インシデント記録 API（`/api/incidents`）を追加した。件名・状態・担当・要約と経過を残し、イベント・通知の写しや保存済みスナップショットを紐付けられる。解決から既定 90 日でインシデントを削除する。紐付いたスナップショットの行と保存結果は、紐付けがある間は保持期間による削除の対象外になる。[バックエンド運用ガイド](docs/operations/backend-operations.md)
- 「インシデント」タブを追加した。状態・担当・要約や経過のメモを記録し、イベント・通知履歴・タイムラインから調査に関係する行を紐付けられる。詳細から保存済みのスナップショットを開き、調査資料を出力できる。[インシデントの使い方](docs/userguide/incidents.md)
- インシデントの詳細に障害パターンの対応手順と診断の結果を追加した。紐付けたイベントや通知から候補の手順を表示する。`VEA_DIAGNOSTICS_ENABLED=true` を設定すると、admin は「設定 → 診断」でログ収集と別の SSH 鍵・接続先・対象や追加のコマンドを管理し、詳細から ESXi・vCenter に組み込みまたは追加のコマンドを実行できる。実行前に接続先とコマンドを表示し、結果をインシデントに保存する。 [対応手順と診断コマンド](docs/userguide/diagnostics.md)

- ログタブで「一覧」と「型ごと」を切り替えられるようにした。型ごとの件数と時刻を確認し、選んだ型と vCenter で一覧・CSV を絞り込める。[ログの使い方](docs/userguide/remote-log-collector.md#ログの型でまとめて調べる)

- タイムラインに「初めて警告以上で出たログの型」のカードを追加した。最初の時刻を起点にしたり、表示期間・型・vCenter で絞ったログ一覧を開いたりできる。[タイムラインの使い方](docs/userguide/timeline.md#初めて警告以上で出たログの型)

- ログを型ごとに集計する `GET /api/logs/patterns` を追加した。ログの一覧と CSV は `pattern_key` で絞り込める。

- タイムライン API、保存結果、調査資料に「初めて警告以上で出たログの型」を追加した。埋め戻し・慣らしの期間・ログの保持期間に関する判定の状態も返す。

- リモートログの先頭行から時刻や数値などを伏せた型を作り、型ごとの初出・最終観測・件数・初めて警告以上で出た時刻を台帳に保存する。保存済みのログは 5 分ごとのジョブで埋め戻す。[バックエンド運用ガイド](docs/operations/backend-operations.md#54-索引を足すマイグレーションの所要時間)

- タイムライン API に、起点までの構成変更のハイライトと、最小スコアに満たない構成変更の行を追加した。調査資料の報告書・`result.json` と手動スナップショットの保存結果には、構成変更を行った利用者名が入る。`items.csv` には構成変更の種類を追加した。
  - 一覧には最小スコアに満たない構成変更の行も最大 50 件出る（`item_limit` が 50 件未満ならその件数）。
  - タイムラインのハイライトに「構成変更」カードを追加し、時系列リストの該当行に「構成変更」の印を付けた。カードでは構成変更の種類ごとの件数や対象・利用者を確認できる。変更の最後の時刻を起点にする、対象で絞る、該当する一覧の行を開く操作を追加した。 [タイムラインの使い方](docs/userguide/timeline.md#構成変更)
- **完了したタスクの結果と所要時間をイベントとして取り込むようにした。** 組み込みの `builtin.vcenter.tasks` は既定で有効で、更新すると成功・失敗・キャンセルの収集が始まる。必要に応じてプラグイン設定から無効にできる。
  - 失敗したタスクは標準で 50 点になり、閾値が 50 点以下のイベントスコアのアラートが発火することがある。ダイジェストの要注目と Web の事前調査にも入る。
  - 失敗した vMotion は `vim.event.VmFailedMigrateEvent` と `task.error.*` の 2 行になる。スコア・アラート・ダイジェストでは 2 件と数えられる。
- viewer 以上で使えるインシデントタイムラインの調査資料出力 API を追加した。今の表示と手動スナップショットの保存結果を Markdown または ZIP（報告書・CSV・JSON）で出力できる。
- タイムライン画面とスナップショット一覧に「調査資料を出力」を追加した。viewer 以上が Markdown または ZIP をダウンロードできる。
- タイムラインに「影響範囲」を追加した。対象を moid で絞ると、起点など指定時点の VM・ホストなどの関係と、期間中の変化を確認できる。設定の vCenter 一覧には関係の収集状態を表示する。
- viewer 以上で使える影響範囲 API `GET /api/inventory/impact` と収集状態 API `GET /api/inventory/status` を追加した。指定時点での VM やホストなどの関係と観測時刻、vCenter ごとの収集結果を確認できる。
- 有効な vCenter の VM、ホスト、クラスタ、データストア、ポートグループの関係を、既定で 10 分ごとに観測して保存する。閉じた関係と観測の履歴はイベントの保持期間に従い、モックでも VM のホスト移動を記録する。
- アラートルールに「障害パターン」を加えた（10 案の「案 5」）。組み込みパターンの検知で通知し、通知履歴とタイムラインで対象を確認できる。対象のパターンと再通知間隔を設定でき、発火中のルールは通知履歴で解消できる。モックモードにはホストの切断の繰り返しで発火するルールを追加した。
- タイムラインのハイライトに「検知した障害パターン」を加えた。対象・vCenter・期間・件数と説明を確認でき、検知の最初の時刻を起点にできる。
- タイムライン API のハイライトに、ホストの切断の繰り返しや APD のタイムアウトなど、組み込みの障害パターン 7 種類の検知結果を加えた。定義は `GET /api/event-patterns` で参照できる。
- 新しく取り込むイベントは、主な対象の moid を `events.entity_moid` に、すべての対象を `event_entities` に保存する（Issue #347）。対象を含まない旧プラグインのイベントや、保存済みイベントの列と子表は後から補完しない。
- タイムライン API で、vCenter と対象の `entity_moid` を指定して絞り込めるようにした。イベントの参照、「影響の大きい対象」、新形式のメトリクス通知履歴にも moid を返す。対象名を指定する `entity` の上限は 1024 文字に広げた（Issue #347）。
- タイムラインの「この対象で絞る」「影響の大きい対象」と他のタブの「タイムラインで見る」で、vCenter と moid が分かる対象を完全一致で絞り込むようにした。moid は URL にも入り、対象の欄を編集すると名前の部分一致に戻る（Issue #347）。

### 修正

- 組み込みのイベントとタスクのコレクタで、カーソルの無い初回に 1 件も取れなかったとき、カーソルを取得の後の時刻に進めていた。取得の終わりからその時刻までのイベントを飛ばすことがあったので、取得の前の時刻にした（Issue #443）。1 回の取得の上限（500 件 × 100 ページ）をちょうど読みきった回に、読み残しの警告を出さないようにした。

- 概要・イベント・通知履歴・アラームの「タイムラインで見る」と、タイムラインの行の「イベントで開く」「グラフで開く」、スナップショットの「グラフで開く」の表示を、「タイムライン」「イベント」「グラフ」に短くした。

- 設定の vCenter とプラグインの実行状況で、収集の失敗に種類ごとの日本語の説明を表示する。失敗後に成功していれば「過去の失敗」と成功時刻を表示し、元のエラー記録は「詳細」で確認できる。
- 収集の失敗の案内に、vCenter が読み取りの項目を受け付けなかった場合（`InvalidProperty`）と、読み取りの途中で対象が削除された可能性がある場合（`ManagedObjectNotFound`）を足した。今までは種類だけを添えた一般の案内（「収集できませんでした。」）になっていた。プラグインがよく投げる `RuntimeError` は、内部エラーの可能性の案内に含めた。
- 影響範囲マップの関係の収集が、実機の vCenter で毎回失敗していたのを直した。PropertyCollector に渡す属性の一覧をタプルのまま渡していたため、pyVmomi が要求を組み立てられなかった（`AttributeError`）。設定の vCenter の一覧の「関係の収集」に失敗が出ていた環境では、更新後の最初の収集から記録が始まる。
- タイムラインの「影響の大きい対象」を vCenter と moid ごとに数えるようにした。同名の別の対象を分け、名前を変えた対象は最新の名前で 1 つにまとめる（Issue #347）。
- タイムラインでイベントをまとめるキーに moid を加え、同じ名前で moid が異なる対象の連続したイベントは別の行にしたため、`entity_moid` を指定しない要求でも `items`、`total_items`、各行の `count` が変わることがある（Issue #347）。
- チャットの期間メトリクスやダイジェストの上位ホストの moid を、LLM への送信前に匿名化するようにした。会話やイベント CSV などのテキスト添付、イベントのメッセージ、ダイジェストの本文に現れる `vm-123` や `host-45` も同じ仕組みで置き換える。テキスト添付のファイル名も本文と同じ規則で匿名化する
- アラートルールを別タブや別ユーザー、JSON インポートが変更した後、古い画面から保存しても上書きされなくなった（Issue #279）。変更を検出した行から「編集を破棄して読み直す」を選べる。
- 保存済みスナップショットの `build_request_payload.vcenter_id` が RFC 形式以外の UUID でも、画面で一覧・詳細・保存直後の応答を読めるようにした。既存の行をそのまま読め、マイグレーションは不要（Issue #341）
- チャットで、ディスクとネットワークの指標（KB/s）に % の閾値を当てていたのをやめた。この 2 つはインシデントタイムラインの項目にせず、画面の「Disk 閾値（%）」「Network 閾値（%）」を外した。バケット平均は今までどおり LLM に渡る（Issue #316、PR #322）
- グラフ画面で vCenter を「全て」にしたとき、SQLite で期間に関係なく指標の全サンプルを読んでいたのを直した。登録済みの vCenter の id を並べて絞り、索引を使えるようにした。24 時間の表示では、件数と一覧の合計が約 20 秒から約 0.6 秒になる。PostgreSQL は変わらない（Issue #324）。新しい SQLite（3.51.0 以降で確認）でも、統計が無いときにこの索引を使うよう、`INDEXED BY` で固定した（Issue #334）
- `POST /api/incident-timeline/snapshots/manual` が、外側の `from` / `to` が 90 日を超えて `view_request` も `build_request_payload` も無いときに 500 を返していたのを、422 にした。`from` と `to` の片方だけにタイムゾーンが無いときも 500 を返していたが、タイムゾーンの無い値を UTC とみなして受け付けるようにした。期間の `from` / `to` に、UTC に直すと日時の範囲を外れる値（`0001-01-01T00:00:00+01:00` など）を送ったときも、500 ではなく 422 にした。タイムラインとチャットの要求の `from` / `to` は UTC に揃えて保存し、保存済みのスナップショットの `build_request_payload` も読むときに UTC で返すため、UTC 以外で保存したスナップショットで画面の一覧が読めなくなる問題も起きなくなる。保存済みのスナップショットの `build_request_payload` が UTC に直せない値を含むときは、一覧と詳細の API が 500 にならないよう、保存した期間（列の `from` / `to`）から作って返す（Issue #330）
- 日時の項目に、UTC に直すと日時の範囲を外れる値（`0001-01-01T00:00:00+01:00` など）を送ったとき、500 ではなく 422 を返すようにした（Issue #331）
  - 対象は `POST /api/incident-timeline/snapshots/manual` の `timestamp_utc`・`graph_context` の `marker_timestamp_utc` と `captured_range` の `from` / `to`・`view_request` の `anchor`、`POST /api/incident-timeline/view` の `anchor`、`POST /api/digests/run` の `from_time` / `to_time`、`GET /api/events`・`/api/events/rate-series`・`/api/logs`・`/api/logs/export.csv`・`/api/metrics` のクエリの `from` / `to`
  - `timestamp_utc` は今まで行を保存した後に 500 を返していたので、クライアントが送り直すと同じスナップショットが重複していた。これからは保存の前に 422 になる
  - `timestamp_utc` と `graph_context` の日時は UTC に揃えて保存して返すようにした。今まで `timestamp_utc` を +09:00 などで送ると、SQLite ではオフセットが落ちて 9 時間ずれた時刻で保存されていた。すでにずれて保存された値は直らない
  - `graph_context` は送った形のまま保存して返していたので、UTC 以外の値が 1 件あると画面の一覧が読めなくなっていた。保存済みの `graph_context` も読むときに UTC で返す。UTC に直せない値を含むときは、一覧と詳細が 500 にならないよう `graph_context` を null で返す
  - `POST /api/digests/run` で `from_time` と `to_time` の片方だけにタイムゾーンが無いと 500 を返していたのを、タイムゾーンの無い値を UTC とみなして受け付けるようにした
- 画面で、読めない `graph_context` を持つスナップショットが 1 件でもあると、スナップショットの一覧全体が読めずにエラーになっていたのを直した。その項目は `graph_context` が無いものとして扱う。詳細を開くときと保存した直後の応答も同じで、保存済みの `view_request` と同じ扱いである（Issue #332）
  - 読めない `graph_context` は、API を直接呼んで保存したときにできる。日時の末尾に Z が無い値は、上の Issue #331 の項のとおりサーバが UTC に揃えて返すようになった。一方、`vcenter_id` に RFC 4122 の形に合わない UUID（`11111111-1111-1111-1111-111111111111` など）を入れると、サーバは受け付けるが画面は読めない
  - `graph_context` が無い項目からグラフを開くと、期間はスナップショットに保存した期間（`build_request_payload` の `from` / `to`）に、vCenter は `build_request_payload` の `vcenter_id` に、縦線の時刻は `timestamp_utc` に戻る。指標は先頭のものになり、イベント件数の重ね表示は無くなる

## 0.2.0 - 2026-10-10

最初のリリース。今までの main（0.1.0 を名乗っていた）から更新する場合は、下の「更新の前に」を必ず読むこと。詳しい手順は [バックエンド運用ガイドの 4.2](docs/operations/backend-operations.md#42-認証を導入したバージョンへの更新) にある。

### 更新の前に（互換性のない変更）

- **認証が既定で有効になった**（`VEA_AUTH_ENABLED=true`）。更新の前に初期 admin を用意する（`VEA_BOOTSTRAP_ADMIN_USERNAME`・`VEA_BOOTSTRAP_ADMIN_PASSWORD` か、`vcenter-event-assistant-admin create-user <ユーザー名> --role admin`）。本番（`APP_ENV=production`）では admin がいないと起動しない
  - `create-user` の既定のロールは viewer なので、`--role admin` を必ず付ける。ユーザーが 1 人でもいると bootstrap の環境変数は使われないので、付け忘れたら `vcenter-event-assistant-admin set-role <ユーザー名> admin` で admin に変える
  - HTTPS で配信していて `APP_ENV=production` でなければ、`VEA_SESSION_COOKIE_SECURE=true` を設定する
  - `curl` などで API を直接呼んでいるスクリプトは、ログインしてセッション Cookie を使う必要がある。POST / PUT / PATCH / DELETE には `X-Requested-With: XMLHttpRequest` ヘッダが要る
  - リバースプロキシで行っていた認証は、二重になるので外してよい。ログインできたら `VEA_BOOTSTRAP_ADMIN_PASSWORD` を `.env` から消す
- **アラートメールの STARTTLS で、SMTP サーバの証明書を検証するようになった。自己署名や社内 CA の証明書の SMTP では、更新すると通知が止まる。** 社内 CA なら `SMTP_CA_BUNDLE` に CA のファイルを、どうしても検証できなければ `SMTP_TLS_VERIFY=false` を設定する（起動時に WARNING が出る）
  - `SMTP_CA_BUNDLE` に指定したファイルがないと起動しない。Docker では、CA のファイルをコンテナに読み取り専用でマウントし（compose なら `volumes:` に `./certs/smtp-ca.pem:/etc/vea/smtp-ca.pem:ro`）、`SMTP_CA_BUNDLE` にはコンテナの中のパス（`/etc/vea/smtp-ca.pem`）を指定する。ファイルはコンテナの実行ユーザー（UID 1000）が読める権限にする
- **プラグインのワーカーには、許可した環境変数しか渡さなくなった。** プラグインが独自の環境変数（機密値など）を読む場合は、その名前を `VEA_PLUGIN_WORKER_ENV_PASSTHROUGH` に書く。インデックスからのインストールでは `UV_INDEX_URL` などが効かなくなったので、`VEA_PLUGIN_INDEX_URL` で指定する。本番では `uv run` を使わず `exec .venv/bin/vcenter-event-assistant` で起動する
- **Docker イメージで、アプリのコードと `.venv`（`/app`）を root の所有にした。** compose のテンプレートと、`docker run` で `/app/data` にボリュームをマウントしている場合は、そのまま動く。`/app` の下に他のファイルを書き込む構成なら、`/data` に移す
- **SSH の接続先（リモートログの収集）は、接続の直前に名前解決し、ループバック・リンクローカル（メタデータ）・マルチキャスト・予約済み・未指定のアドレスに解決される名前には接続しなくなった**（RFC1918 は今までどおり）。SSH のホスト鍵の取得・セットアップのアクション・ESXi の一覧・vCenter の接続テストに rate limit（`RATE_LIMIT_PROBE_PER_MINUTE`、既定 20 回/分）がかかる。同梱のリモートログのプラグイン 0.3.0 は plugin-api 1.5 以降が必要

### セキュリティ

2026-10 のセキュリティ監査（`docs/reports/security-audit-report-2026-10-05.md`）の指摘に対応した。

- SMTP の STARTTLS で証明書を検証する（Issue #236、PR #271）
- CSV の書き出しで、`=` `+` `-` `@` などで始まる値を数式として解釈させない（Issue #238、PR #272）
- プラグインのアップロードの一時ディレクトリを、インストールの後と起動時に消す（Issue #239、PR #272）
- プラグインの権限分離（Issue #235）
  - ワーカーとインストーラに渡す環境変数を許可リストにし、`VEA_SECRET_KEY`・`DATABASE_URL`・LLM や SMTP の資格情報を渡さない。資格情報付きのインデックスやプロキシでは wheel だけを入れる。Linux では本体のプロセスを dumpable でなくし（`VEA_PROCESS_NON_DUMPABLE`）、同じユーザーの親プロセスが秘密を持ったまま残っていれば起動時に警告する（PR #273）
  - Docker イメージで `/app` を root の所有にし、プラグインが本体のコードを書き換えられないようにした。何を守り、何を守れないかを [コレクタプラグインの「脅威モデル」](docs/operations/collector-plugins.md#脅威モデル) にまとめた（PR #275）
- SSH の接続先を、名前解決して検証した IP に接続する（DNS rebinding の対策）。許可するポートを `VEA_SSH_ALLOWED_PORTS` で絞れる。外へ接続して確かめる API に rate limit をかけた（Issue #237、PR #276）

### 主な追加

- **ログインとロール**: ローカルのユーザーでのログイン、viewer・operator・admin の 3 つのロール、ユーザー管理の画面と CLI（`vcenter-event-assistant-admin`）、パスワードの変更、ログインの rate limit とロックアウト、監査ログ（ロガー `vcenter_event_assistant.audit`）。[ログインとロール](docs/userguide/authentication.md)
- **AD / LDAP でのログイン**: 認証ディレクトリの管理画面、グループとロールの対応表、保存前の接続試験と管理者ログイン不能の防止。[AD / LDAP でのログイン](docs/userguide/directory-auth.md)
- **コレクタプラグイン**: 画面からのインストール・アンインストール・設定・「変更を反映」、プラグインごとのワーカープロセス、開発キット（`vcenter-event-assistant-plugin-api`、ひな形の生成、テストハーネス）。[プラグイン（利用者向け）](docs/userguide/plugins.md)、[コレクタプラグインの開発](docs/development/collector-plugin-authoring.md)
- **リモートログの収集**: 同梱のプラグイン VEA Remote Logs（`vea.remote.logs`）で、ESXi と vCenter のログを SSH で差分収集する。SSH 鍵の生成・ホスト鍵の承認・接続テストを画面から行う。[画面からリモートログ収集を導入する](docs/userguide/remote-log-collector.md)
- **メール通知の配送の分離**: アラートの評価と SMTP の配送を分け、送信予定を保存して再起動後も再送する。通知履歴に配送状態と試行回数を表示する

機能の全体は [機能一覧](docs/features/features_list.md) を参照する。

### 画面の改善

PR #278 で、リリースの前に画面を見直した。

- イベント・ログ・通知履歴・ダイジェストのページ切り替えを共通にし、一覧の下にも置いた。通知履歴は今まで新しい 50 件しか見えなかったが、表示件数とページ切り替えで古い通知もたどれる
- チャットとタイムラインの期間を、グラフと同じ折りたためる「表示期間」にした。条件（vCenter・閾値・メトリクス）はイベント・ログと同じツールバーの形に揃えた
- ヘッダーの利用者名・ロール・パスワード変更・ログアウトを、アバターのメニューにまとめた
- スコアルール・イベント種別ガイド・アラートルールの「ファイルにエクスポート」は operator 以上だけに表示する
- 設定のアラートとチャットのサンプルの一覧を、イベント種別ガイドと同じ折りたたみの行にした。アラートは行の中で編集して保存する。編集中にインポートなどで自分が変えた項目が変わったときは、上書きせずに知らせる（サーバ側での競合の検出は Issue #279）
- イベントの「最小スコア」の欄の幅、設定の説明文の幅と文体なども揃えた

### 廃止予告

- ダイジェストのレガシーな環境変数 `DIGEST_SCHEDULER_ENABLED`・`DIGEST_CRON` は 0.3.0 で削除する。使っていると起動時に WARNING が出る

### 既知の制約

- プラグインはアプリと同じ OS のユーザーで動く。SQLite の DB ファイル、インストール中の uv の資格情報、同じユーザーで残った親プロセスの環境変数は、プラグインから読める（Issue #274。[脅威モデル](docs/operations/collector-plugins.md#脅威モデル)）
- Samba の AD では `DOMAIN\user` の形でログインできない（Issue #266）
- グループの DN に独自 OID の属性が含まれると、対応表に登録できない（Issue #251）

### 同梱のパッケージ

- `vcenter-event-assistant-plugin-api` 1.5.0（`network.resolve_ssh_address` を追加）
- `vea-remote-log-collector` 0.3.0（接続の直前に名前解決して検証した IP に接続する）

どちらも本体と一緒に `uv sync` と Docker のビルドで入る。PyPI への公開は別に行う。
