# Changelog

## 未リリース

- `CollectionBatch.truncated` の説明を直した（Issue #563）。上限で対象を絞り、残りを次の回にも読まない場合にも `True` にしてよい。契約と動きは変わらない。

## 1.9.0

- `EventInput` に、`EventEx` の引数を渡す `arguments`（キーと値の組のタプル）と、fault の型の名前を渡す `fault_type`、先に引数を切ったことを伝える `arguments_truncated` を追加した（Issue #570）。どれも省略できる。値は文字列・数値・真偽・None にする。
- `vmware.event_arguments()`・`vmware.event_fault_type()`・`vmware.fault_type_name()` を追加した。`fault_type_name()` は `TaskInfo.error` などの `MethodFault` の型の名前を返す。前者は管理対象の参照を moid に、日時を ISO 8601 に、配列を JSON の文字列に、そのほかの入れ子の値を `str()` に直す。後者は `MethodFault` の値を持つ最初の属性（`EventEx` などの `fault`、失敗のイベントの `reason`）の型の名前を返す。
- `limits` に引数の上限（`MAX_EVENT_ARGUMENTS`・`MAX_EVENT_ARGUMENT_KEY`・`MAX_EVENT_ARGUMENT_VALUE`・`MAX_EVENT_ARGUMENTS_BYTES`）と `MAX_FAULT_TYPE`、上限に収める `fit_event_arguments()` と値を直す `event_argument_value()` を追加した。上限を超えた分と重複したキーの値はアプリが保存のときに捨て、切ったことを記録する。全体のバイト数に入りきらない引数は捨て、後ろの入る引数は残す。UTF-8 にできない文字は `?` に置き換える。
- 検証は、組でない引数、文字列でないキー、JSON のスカラーでない値、真偽値でない `arguments_truncated`、長すぎる `fault_type` を warning にする。引数の数と長さの上限は warning にしない。
- イベントコレクタの雛形は、引数と fault の型を渡す。
- `CollectionBatch.truncated` を追加した（Issue #571）。件数の上限などで取得を途中で切り、情報源に読み残しがある回に `True` にする。既定は `False`。アプリは収集の実行の履歴に読み残しの印として残す。
- `EventCollector.collect` は、`fetch_window()` が `complete=False` を返した回に `truncated=True` を付ける。範囲（`event_range`）を主張しないコレクタでも付く。

## 1.8.0

- イベントを取りこぼさずに取った範囲を伝える `CollectedRange` と `CollectionBatch.event_range` を追加した（Issue #443）。既定は `None`（範囲を主張しない）。アプリは平常時との比較で、範囲の外の時間帯を「収集できていなかった」として扱う予定である。
- `EventCollector.claims_event_range` を追加した。`True` にしたコレクタだけが、取得の範囲（`since` から取得の時刻まで）を主張する。既定は `False`。外部プラグインはアプリが同梱する plugin-api で動くので、既定で主張すると、作者が何もしなくても主張が始まってしまうためである。主張するなら、`fetch` で失敗を握りつぶして空を返さず、例外にすること。
- `EventCollector.fetch_window()` と `FetchedEvents` を追加した。件数の上限で取得を切るコレクタは上書きし、切った回は `complete=False` と、古い順に読めた分の最大時刻（`covered_until`、含まない）を返す。既定は `fetch()` を包み、取りきれたものとして扱う。
- `EventCollector` は、取得の前に取った時刻を基準にする。カーソルの無い初回に 1 件も取れなかったときのカーソルは、取得の後ではなく前の時刻になる（取得の終わりからその時刻までのイベントを飛ばさないため）。`TimestampCursor.default_lookback` も同じ時刻から数える。
- 検証は、`event_range` の誤り（タイムゾーンが無い、`start > end`、`data_kinds` に event が無い）を warning にする。バッチは拒否しない。`validation.usable_event_range()` は、誤りが無ければ範囲を返す。

## 1.7.0

- `EventInput` に主な対象の `entity_moid` と、すべての対象を渡す `entities` を追加した（Issue #347）。どちらも省略できる。
- `limits.MAX_EVENT_ENTITY_ROLE` を追加した。検証では、対象の列長、役割と位置の重複、主な対象の件数に問題があれば warning を返す。イベントコレクタの雛形は対象の moid と全件を渡す。
- `vmware.entity_priority()` を公開した。イベントの対象を、主な対象を選ぶ順に並べ替えるキーとして使える。

## 1.6.0

- `vmware.event_entities()` と `EventEntityInput` を追加した（Issue #347）。イベントの対象をすべて取り出し、主な対象に `is_primary` を付ける。
- イベントコレクタの雛形は、主な対象の名前と `HostSystem` などの種別を使う。ホストの接続切れなどのイベントにも名前が入る。取り込み済みの行と新しい行は、アプリの保持期間（`event_retention_days`、既定 7 日）が過ぎるまで混ざる。
- `testing.fake_host()` などの偽オブジェクトに型名を持たせ、イベントの引数を作る `testing.fake_event_argument()` を追加した。

## 1.5.2

- 雛形が生成するイベントコレクタでは、`eventTypeId` の前後の空白を除いた値が 1〜512 文字ならイベント種別に使い、それ以外ならクラス名を使う（Issue #346）。

## 1.5.1

- Reject IPv6 literals with scope identifiers in SSH configuration and connections. Use a permitted address without a scope identifier or a DNS name.

## 1.5.0

- `network` submodule: `check_ssh_address` and `resolve_ssh_address` resolve an SSH target once and reject loopback, link-local (cloud metadata), multicast, unspecified and reserved addresses, so that plugins connect to the checked IP instead of resolving the name again (DNS rebinding).

## 1.4.0

- Optional JSON Schema configuration and setup action declarations on CollectorManifest.
- SetupAction, SetupCheck, SetupResult, and optional CollectorSetupPlugin diagnostics.
- CollectorBase supports the new declarations; existing constructors and contract generation remain compatible.


このパッケージのバージョンは [Semantic Versioning](https://semver.org/lang/ja/) に従う。

## バージョニング規約

**2 つのバージョンを混同しないこと。**

- **パッケージの `__version__`（SemVer）**: 後方互換な追加で minor、契約の破壊的変更で
  major を上げる。プラグインは `vcenter-event-assistant-plugin-api>=1.1,<2` のように宣言する。
- **`PLUGIN_API_VERSION`（契約世代）**: アプリの `registry._validate_plugin` が
  `manifest.api_version` と突き合わせ、一致しないプラグインを
  `unsupported plugin API version` として `failed` にする。したがって
  **契約を壊すときだけ**上げる。ヘルパの追加で上げてはならない。上げた時点で
  既存の全プラグインが一斉に動かなくなる。

## リリース手順

公開は CI が行う。手元でビルドした wheel をアップロードしない。

1. `packages/plugin-api/pyproject.toml` の `version` と `__init__.py` の `__version__`
   を揃えて上げ、この CHANGELOG に項目を書く。
2. main にマージする。
3. タグを打つ。

   ```bash
   git tag plugin-api-v1.1.0 && git push origin plugin-api-v1.1.0
   ```

`.github/workflows/release-plugin-api.yml` が発火し、**タグとパッケージのバージョンが
一致すること**を確認したうえでビルド・検証し、PyPI の Trusted Publishing（OIDC）で
公開する。API トークンはシークレットに置かない。

`workflow_dispatch` は常にビルドと検証だけを行う。公開ジョブは `main` に含まれるコミットへの
タグの push で起動し、`pypi` Environment の承認を待つ。

### Trusted Publishing の設定と切替

1. GitHub の `pypi` Environment で承認者を設定し、デプロイ対象をタグ `plugin-api-v*` に限定する。
   同じタグの作成権限をリリース担当者に絞り、更新・削除を ruleset で保護する。
   承認者が一人の間は自己承認になる。独立した承認者を追加できる場合は自己承認を禁止する。
2. PyPI の Publishing 設定で Owner `t-m0riyama`、Repository `vcenter-event-assistant`、
   Workflow `release-plugin-api.yml`、Environment `pypi` の Publisher を登録する。
   初回公開前の場合は、同じ値で Pending Publisher を登録する。
3. 同じワークフローの Environment 指定なしの Publisher を削除し、一覧で残っていないことを確認する。
4. ワークフローを `main` にマージし、手動実行で検証用成果物が生成されることを確認してからタグを作る。

アプリ本体はワークスペースに同梱した Plugin API を使用する。インデックスから Plugin API
`1.5.1` 以上を要求するプラグインを導入する場合は、そのバージョンの PyPI 公開後に行う。

## [1.3.0] - 2026-10-02

- Add `LogRecordInput`, `CollectionBatch.logs`, and `DataKind="log"` with shared validation.
- Add `CollectorManifest.default_timeout_seconds` (default 300) so external collectors can declare a timeout without changing existing defaults.
- Existing positional arguments and contract generation (`PLUGIN_API_VERSION = 1`) remain compatible.

## [1.2.0]

契約（データクラスと `CollectorPlugin` Protocol）は壊していない。`PLUGIN_API_VERSION`
は `1` のままである。既存のプラグインは何も変えずに動く（`description` 未設定は空文字）。

### Added

- `CollectorManifest.description` と、それに対応する `CollectorBase.description`
  クラス属性。運用者向けの説明文で、アプリの**設定 → プラグイン**の詳細行にそのまま
  表示される。1〜2 文で「何を集めるか」「無効にすると何が止まるか」を書く。
  位置引数での構築を壊さないよう、データクラスの**末尾**に追加している。
- `validation`: `description` が 1000 文字を超えるマニフェストを
  `description_too_long` として拒否する。DB には入らないが、API 応答と画面へ
  素通しで出るため頭を押さえる。

## [1.1.0]

契約（データクラスと `CollectorPlugin` Protocol）は変更していない。`PLUGIN_API_VERSION`
は `1` のままである。既存のプラグインは何も変えずに動く。

### Added

- `collector`: 宣言的な基底クラス。`MetricCollector` / `EventCollector` を継承すると、
  実装するのは同期のメソッド 1 つ（`sample()` / `fetch()`）だけになる。マニフェストは
  クラス属性から組み立てられ、**クラス定義の時点で**検証される。接続の開閉、
  `run_blocking` でのスレッド退避、`mock_mode` の分岐、`CollectionBatch` の組み立て、
  カーソルの decode と前進は基底が引き受ける。`data_kinds` は基底クラスから導出される
  （書き忘れるとバッチが丸ごと拒否される宣言なので、手で書かせない）。
  既存の `manifest = CollectorManifest(...)` を明示するスタイルもそのまま動く。
- `cursors.TimestampCursor`: タイムスタンプ 1 つをカーソルとして扱う規則。
  取得範囲を既定 1 秒だけ戻して境界のイベントを取りこぼさず、**空のバッチでも必ず前進する**
  （前進しないと同じ範囲を永久に読み直す）。壊れたカーソルは初回として扱う。
- `config`: `get_str` / `get_int` / `get_float` / `get_bool` / `get_str_list` /
  `require_str`。環境変数由来の値は常に `str`、TOML 由来は TOML の型という非対称を吸収する。
  エラーメッセージにはキー名と型だけを含め、値は含めない。
- `validation`: アプリと同一の検査規則。`check_batch()` / `check_manifest()` は問題を
  `Issue` の列として返し、`validate_batch()` / `validate_manifest()` は送出する。
  `severity` が `"error"` のものはアプリが実際に拒否する条件と一致する。`"warning"` は
  アプリは拒否しないが放置するとデータが静かに失われるもの（列長超過、`vmware_key` の
  32 bit 範囲外、バッチ内の重複排除キー衝突、空の `entity_moid`）。
- `limits`: DB の列長、`vmware_key` の範囲、`truncate()`、`stable_int63()` /
  `stable_int31()`、`composite_entity_moid()` / `composite_entity_name()`
  （1 ホストが NIC やディスクごとに複数系列を持つ場合の複合 ID）。
- `vmware`: pyVmomi でのインベントリ走査。`container_view()` は例外時も含めて
  必ず `Destroy()` する。`iter_hosts()` は切断中のホストを既定で除き、
  `iter_datastores()` はアクセス不能なデータストアを除く。`moid()` が private な
  `_moId` への参照を 1 箇所に閉じる。型は **名前の文字列**で指定するので、
  プラグインは `from pyVmomi import vim` を書かなくてよい。
  **pyVmomi はモジュールの import 時には読み込まれない**（関数内で遅延 import する）
  ため、コアの依存ゼロは保たれている。アプリの外で使う場合のみ extra
  `vcenter-event-assistant-plugin-api[vmware]` が要る。
- `timeutils`: `now_utc()` / `is_aware()` / `ensure_aware()` / `to_utc()`。
  `ensure_aware` は naive に付与するだけ、`to_utc` は aware も変換する。
- `blocking.run_blocking()`: キャンセルされてもスレッドと vCenter セッションを
  取り残さないスレッド退避。素の `asyncio.to_thread` の代わりに使う。
- `testing`: アプリを起動せずにコレクタを検証するハーネス。`run_collect()` が
  `start` → `collect` → `stop` を回し、バッチをアプリと同一の規則で検証し
  （既定では warning でも落とす）、vCenter 接続のリークと `CreateContainerView` の
  `Destroy()` 漏れも検査する。`make_context()` は**既定で動く**接続ファクトリを張る
  （`lambda: None` を置くと非 mock 経路がそもそも試せない）。`FakeServiceInstance` /
  `fake_host` / `fake_datastore` でインベントリを模し、`StubCollector` /
  `stub_manifest()` / `stub_plugin_source()` でコレクタのスタブを得る。
  **pytest には依存しない**（stdlib のみ）。pytest の fixture は
  `testing.fixtures` に隔離されており、`pytest11` としては**登録していない**
  （登録するとこのパッケージを入れた全ての pytest セッションに載ってしまう）。
  使うには `pytest_plugins = ["vcenter_event_assistant_plugin_api.testing.fixtures"]`
  と明示的に書く。
- `scaffold`: `python -m vcenter_event_assistant_plugin_api.scaffold <配布名>` で、
  そのまま動くプラグインのプロジェクトを生成する CLI。`--kind metric|event`。
  生成物は宣言的な基底クラス・`config` 経由の設定読み・`vmware` ヘルパ・
  `get_plugin_logger` を使い、`testing.run_collect` のテストが**最初から通る**。
  `manifest.id` は entry point 名・マニフェスト・メトリクスキーの 3 箇所に現れ、
  不一致は本番で初めて露見するので、生成して一致を保証する。
  cookiecutter などの外部ツールは使わない（`string.Template` のみ）。
- `testing.fake_event()` と `FakeServiceInstance(events=[...])`: イベントコレクタを
  テストできるようにする。`eventManager.CreateCollectorForEvents` の
  `beginTime` / `endTime` を実際に解釈するので、カーソルが効いているかを確かめられる。
  `DestroyCollector()` 漏れは `run_collect()` が検出する。
- `logs.get_plugin_logger()`: `VEA_COLLECTOR_WORKER_LOG_LEVEL` が効く名前空間の
  ロガーを返す。
- `MetricDefinition.at()`: 定義から `metric_key` / `entity_type` / `sampled_at` を
  補って `MetricSampleInput` を作る。メトリクスキーの二重記述と naive な datetime を
  同時に防ぐ。
- `py.typed`（型情報を配布する）、`__version__`、パッケージメタデータ一式。
- `__all__` に `ConnectionFactory` / `DataKind` / `SeriesMode` を追加（従来は定義済みだが
  未公開で、作者が自分の型注釈に使えなかった）。

### Changed

- 具象コレクタを継承して**振る舞いだけ**差し替えたサブクラス（テストでよく書く形）は、
  親のマニフェストをそのまま引き継ぐ。`id` などマニフェストに関わる宣言を 1 つでも
  足していれば作り直すので、`display_name` だけ変えた場合にその変更が黙って
  失われることはない。

### Notes

- `stable_int31()` は**推奨しない**。`vmware_key` の重複排除は
  `ON CONFLICT DO NOTHING` なので、31 bit 空間では約 4.6 万件で 50% の誕生日衝突が起き、
  衝突したイベントがエラーもログもなく捨てられる。情報源の自然キーを使うこと。

## [1.0.0]

### Added

- 初版。`CollectorPlugin` Protocol、`CollectorManifest`、`MetricDefinition`、
  `EventInput`、`MetricSampleInput`、`CollectionBatch`、`VCenterTarget`、
  `CollectionContext`、`ConnectionFactory`、`PLUGIN_API_VERSION`。
