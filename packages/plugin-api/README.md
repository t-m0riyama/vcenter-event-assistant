# vcenter-event-assistant-plugin-api

[vCenter Event Assistant](https://github.com/t-m0riyama/vcenter-event-assistant) の
コレクタプラグインを書くための契約とヘルパである。**依存パッケージを持たない。**

プラグインはこのパッケージだけに依存する。アプリ本体（`vcenter_event_assistant`）を
import してはならない。

## クイックスタート

```bash
pip install vcenter-event-assistant-plugin-api
python -m vcenter_event_assistant_plugin_api.scaffold my-sensor-collector --kind metric
cd my-sensor-collector
pytest -q          # アプリも vCenter も起動せずに通る
```

実装するのは**同期のメソッド 1 つ**だけである。

```python
from vcenter_event_assistant_plugin_api import MetricCollector, MetricDefinition, vmware

TEMPERATURE = MetricDefinition(
    key="example.host.temperature_c",
    display_name="Host temperature",
    unit="C",
    entity_type="HostSystem",
)


class TemperatureCollector(MetricCollector):
    id = "example.host.temperature"
    display_name = "Example Host Temperature"
    description = "ESXi ホストごとの温度を 1 点ずつ収集する。"  # 管理画面の詳細行に出る
    version = "0.1.0"
    metrics = (TEMPERATURE,)

    def sample(self, si, context):
        for host in vmware.iter_hosts(si):
            yield TEMPERATURE.at(
                entity_moid=vmware.moid(host),
                entity_name=host.name,
                value=read_temperature(host),
            )


build_collector = TemperatureCollector   # クラス自体が引数なしファクトリになる
```

`vmware.event_entities()` で取り出した対象は、plugin-api 1.7 以降の `EventInput` に渡せる。
主な対象の moid は `entity_moid` に、主な対象を含む全件は `entities` に入れる。
plugin-api 1.9 以降では、`vmware.event_arguments()` で取り出した `EventEx` の引数を `arguments` に、
`vmware.event_fault_type()` で取り出した fault の型の名前を `fault_type` に入れられる。
引数の数と長さの上限（`limits.MAX_EVENT_ARGUMENTS` など）を超えた分と重複したキーの値は、アプリが保存のときに
捨てて「切った」と記録する。先に `limits.fit_event_arguments()` で切ったときは、2 つ目の値を `arguments_truncated` に入れる。
同じく 1.9 以降では、件数の上限などで取得を途中で切り、情報源に読み残しがある回に `CollectionBatch.truncated` を `True` にする
（イベントごとの `arguments_truncated` とは別の、バッチ全体の印）。`EventCollector` は `fetch_window()` が `complete=False` を返した回に自動で付ける。
アプリは収集の実行の履歴に読み残しとして残す。上限で対象を絞り、残りを次の回にも読まない場合にも `True` にしてよい。

```toml
[project]
dependencies = ["vcenter-event-assistant-plugin-api>=1.7,<2"]

# entry point の名前は CollectorManifest.id と一致させる。
[project.entry-points."vcenter_event_assistant.collectors"]
"example.host.temperature" = "example_temperature_collector:build_collector"
```

## 2 つのバージョン

| | 意味 | 上げるとき |
|---|---|---|
| `__version__` | 配布パッケージの SemVer | 後方互換な追加で minor |
| `PLUGIN_API_VERSION` | 契約世代。アプリが `manifest.api_version` と突き合わせる | **契約を壊すときだけ** |

アプリは `api_version` が一致しないプラグインを `failed` として拒否する。
`PLUGIN_API_VERSION` を上げると既存の全プラグインが動かなくなる。

## 主なモジュール

| モジュール | 用途 |
|---|---|
| （ルート） | `CollectorPlugin` / `CollectorManifest` / `CollectionBatch` / `EventEntityInput` などの契約 |
| `collector` | `MetricCollector` / `EventCollector`。宣言的な基底クラス |
| `cursors` | `TimestampCursor`。空バッチでもカーソルを返し、境界を取りこぼさない |
| `config` | 設定値の型を吸収する（環境変数由来は常に `str`） |
| `validation` | アプリと**同一**の検査規則。`check_batch()` を自分のテストで呼べる |
| `limits` | DB の列長と `vmware_key` の範囲、イベントの引数の上限、安定キー生成 |
| `timeutils` | `now_utc()` / `ensure_aware()` / `to_utc()` |
| `blocking` | `run_blocking()`。キャンセル安全なスレッド退避 |
| `logs` | `get_plugin_logger()`。ロガー名の規約 |
| `vmware` | インベントリ走査と、`event_entities()`・`event_arguments()`・`event_fault_type()`・`fault_type_name()` によるイベントの対象・引数・fault の取り出し |
| `network` | `resolve_ssh_address()`。接続先を名前解決して検証し、接続に使う IP を返す（DNS rebinding 対策） |
| `testing` | アプリを起動せずにコレクタを回すテストハーネス |
| `scaffold` | そのまま動くプロジェクトを生成する CLI |

インベントリ走査のヘルパーをアプリの外で動かすときは pyVmomi が要る。
`event_entities()` は pyVmomi に依存せず、主な対象に `is_primary` を付けた
`EventEntityInput` のタプルを返す。

```bash
pip install "vcenter-event-assistant-plugin-api[vmware]"
```

実行時はアプリ本体の依存としてワーカーの `sys.path` に見えているので、プラグイン側の
`dependencies` に加える必要はない。

## ドキュメント

- [コレクタプラグインの開発](https://github.com/t-m0riyama/vcenter-event-assistant/blob/main/docs/development/collector-plugin-authoring.md)
  — 実装・テスト・落とし穴・配布
- [コレクタプラグイン](https://github.com/t-m0riyama/vcenter-event-assistant/blob/main/docs/operations/collector-plugins.md)
  — 設定・管理画面・トラブルシュート（運用側）
- [CHANGELOG](https://github.com/t-m0riyama/vcenter-event-assistant/blob/main/packages/plugin-api/CHANGELOG.md)

## ライセンス

Apache License 2.0
