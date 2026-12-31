"""Application settings (environment / .env)."""

import logging
import os
from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LlmProvider = Literal["openai_compatible", "gemini", "copilot_cli"]
AppEnv = Literal["development", "production"]


def _settings_env_file() -> str | None:
    """`.env` を読むか。

    pytest 時（`VEA_PYTEST=1`）は読まず、開発者の LLM キーがテストに混入しないようにする。
    プラグインの子プロセス（`VEA_SETTINGS_IGNORE_DOTENV=1`）も読まない。`.env` の秘密を
    第三者のコードに渡さないため（監査 M-1）。必要な値は親が環境変数で渡す。
    """
    if os.environ.get("VEA_PYTEST") == "1" or os.environ.get("VEA_SETTINGS_IGNORE_DOTENV") == "1":
        return None
    return ".env"


def _normalize_empty_to_none(v: object) -> str | None:
    """空文字・空白のみは None に正規化する（複数の field_validator 共通）。"""
    if v is None:
        return None
    if isinstance(v, str):
        s = v.strip()
        return s or None
    return str(v).strip() or None


class DatabaseSettingsMixin(BaseModel):
    """Database and data retention settings."""

    database_url: str = Field(
        default="sqlite+aiosqlite:///./data/vea.dev.db",
        description=(
            "Async SQLAlchemy URL. Supported: "
            "PostgreSQL: postgresql+asyncpg://user:pass@host:5432/dbname; "
            "SQLite file: sqlite+aiosqlite:///./path/to/vea.db (create parent dirs as needed); "
            "SQLite memory: sqlite+aiosqlite:///:memory:"
        ),
    )

    vea_db_auto_migrate: bool = Field(default=True)
    vea_db_migration_lock_timeout_secs: int = Field(default=300, ge=0)
    vea_db_backup_generations: int = Field(default=5, ge=0)

    event_poll_interval_seconds: int = Field(default=120, ge=10)
    perf_sample_interval_seconds: int = Field(default=300, ge=60)
    inventory_sync_enabled: bool = True
    inventory_sync_interval_seconds: int = Field(default=600, ge=60)
    inventory_sync_timeout_seconds: int = Field(default=300, ge=1)
    alarms_enabled: bool = Field(
        default=True, validation_alias=AliasChoices("alarms_enabled", "VEA_ALARMS_ENABLED")
    )
    running_tasks_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("running_tasks_enabled", "VEA_RUNNING_TASKS_ENABLED"),
    )
    running_task_long_minutes: int = Field(
        default=30,
        ge=1,
        validation_alias=AliasChoices(
            "running_task_long_minutes", "VEA_RUNNING_TASK_LONG_MINUTES"
        ),
        description="Running tasks older than this many minutes since start are flagged as long-running.",
    )
    inventory_config_enabled: bool = True
    # 分散スイッチと分散ポートグループの構成（Issue #567）。実機で確かめるまで既定で無効。
    # 同期の最後に、ほかの読み取りが使い残した時間だけで読む。無効の間は前の値を残す。
    inventory_config_dvs_enabled: bool = False
    inventory_config_retention_days: int = Field(default=30, ge=1)
    inventory_state_enabled: bool = True
    # ホストのセンサー（runtime.healthSystemRuntime）だけを読まない（Issue #561）。無効の間は前の値を持ち越す。
    inventory_state_sensors_enabled: bool = True
    # ホストの時刻の差と NTP の設定だけを読まない（Issue #565）。無効の間は前の値を持ち越す。
    inventory_state_time_enabled: bool = True
    # ホストと vCenter の時刻の差がこの秒数を超えたら要注意にする（GET /api/inventory/attention/hosts）。
    # 往復の時間で測りきれない差（1 秒未満）を判定しないよう、最小は 1 秒。
    inventory_state_time_skew_seconds: int = Field(default=30, ge=1, le=86400)
    # ホストの証明書・ライセンス・vCenter の TLS の証明書の期限だけを読まない（Issue #565 の 2 つ目）。
    # 無効の間は前の値を持ち越す。
    inventory_state_expiry_enabled: bool = True
    # 期限まで残りこの日数以内を「期限が近い」にする（GET /api/inventory/attention/expirations）。
    # 判定は API の要求のたびに行うので、変えた値はすぐに効く。
    inventory_state_expiry_warn_days: int = Field(default=30, ge=1, le=3650)
    # 物理 NIC のリンクの状態と速度（host.pnic、Issue #567）。実機で確かめるまで既定で無効。
    # 同期の最後に、ほかの読み取りが使い残した時間だけで読む。無効の間は前の値を残す。
    inventory_state_pnic_enabled: bool = False
    inventory_state_retention_days: int = Field(default=30, ge=1)
    # 要注意の VM の「古いスナップショット」の日数（GET /api/inventory/attention/vms）。
    inventory_state_snapshot_age_days: int = Field(default=7, ge=1)
    # ホストごとのデータストアのマウントの状態（storage.mount、Issue #562 の PR E1）を記録する。
    # 600 秒の同期とは別のジョブで、inventory_sync_enabled が無効なら動かない。
    storage_mount_enabled: bool = True
    storage_mount_interval_seconds: int = Field(default=300, ge=60)
    # データストアと LUN の対応・NFS の接続先（storage.nfs）を記録する（Issue #562 の PR C）。
    # 600 秒の同期とは別のジョブで、inventory_sync_enabled が無効なら動かない。
    storage_mapping_enabled: bool = True
    storage_mapping_interval_seconds: int = Field(default=3600, ge=300)
    # 閉じた対応の行を残す日数（計画書 8.1 の 11）。
    storage_mapping_retention_days: int = Field(default=30, ge=1)
    # LUN とパスの今の値と変化（storage.path・storage.lun、Issue #562 の PR E2a）を記録する。既定で無効
    # （量を検証の環境で確かめられないため。計画書 8.1 の 14）。ジョブは light の間隔で動き、full の
    # 間隔を過ぎたホストと初めてのホストだけを 1 台ずつ読む（light の読み取りは PR E2b で足す）。
    storage_paths_enabled: bool = False
    storage_paths_interval_seconds: int = Field(default=300, ge=60)
    storage_paths_full_interval_seconds: int = Field(default=3600, ge=300)
    event_rate_max_buckets: int = Field(
        default=5000,
        ge=1,
        description="GET /api/events/rate-series のバケット数上限。超過時は 422。",
    )
    ingestion_concurrency: int = Field(
        default=3,
        ge=1,
        description="vCenter ごとのイベント／メトリクス取り込みの同時実行上限。",
    )
    purge_interval_hours: int = Field(
        default=6,
        ge=1,
        description="古いイベント・メトリクスを削除するパージジョブの実行間隔（時間）。",
    )
    event_retention_days: int = Field(
        default=7,
        ge=1,
        description="Delete events older than this many days (occurred_at).",
    )
    log_retention_days: int = Field(default=7, ge=1)
    log_pattern_retention_days: int = Field(default=90, ge=0)
    log_pattern_max_per_vcenter: int = Field(default=20000, ge=1)
    log_pattern_warmup_days: int = Field(default=3, ge=0)
    log_pattern_scan_max_rows: int = Field(default=500000, ge=1)
    metric_retention_days: int = Field(
        default=7,
        ge=1,
        description="Delete metric samples older than this many days (sampled_at).",
    )
    alert_history_retention_days: int = Field(
        default=90,
        ge=0,
        description=(
            "Delete alert history older than this many days (notified_at), and alert states that are not firing "
            "and store their target in columns once they are as old. 0 disables purge."
        ),
    )
    alarm_history_retention_days: int = Field(
        default=90,
        ge=0,
        description="Delete closed alarm intervals ended more than this many days ago (ended_at). 0 disables purge.",
    )
    detection_record_retention_days: int = Field(
        default=90,
        ge=0,
        description="障害パターンの検知の記録を、終わり（last_utc）からこの日数で削除する。0 で削除しない。",
    )
    detection_record_interval_seconds: int = Field(
        default=300,
        ge=0,
        description="障害パターンの検知を記録するジョブの間隔（秒）。0 でジョブを止める。",
    )
    detection_record_window_minutes: int = Field(
        default=120,
        ge=1,
        le=10080,
        description="記録のジョブが毎回読み直す窓（分）。60 分以下にすると起動時に警告する。",
    )
    collector_run_retention_days: int = Field(
        default=30,
        ge=0,
        description=(
            "Delete collector run history older than this many days (started_at). 0 disables purge. "
            "The latest result per collector and vCenter (collector_run_states) is never purged."
        ),
    )
    digest_retention_days: int = Field(
        default=365,
        ge=0,
        description="Delete digest records older than this many days (created_at). 0 disables purge.",
    )
    incident_retention_days: int = Field(
        default=90,
        ge=0,
        description="解決からこの日数を過ぎたインシデントを削除する。0 で削除を無効にする。",
    )
    incident_timeline_snapshot_retention_days: int = Field(
        default=90,
        ge=0,
        description=(
            "Delete incident timeline snapshots older than this many days (created_at). "
            "0 disables purge."
        ),
    )
    incident_timeline_snapshot_result_retention_days: int = Field(
        default=0,
        ge=0,
        description=(
            "Clear only the saved view result (result_payload) of incident timeline snapshots older than "
            "this many days (created_at); the row, conditions and note are kept. "
            "0 keeps results as long as the snapshot itself."
        ),
    )

    baseline_enabled: bool = Field(
        default=True,
        description="平常時との比較のための時間帯ごとの集計を行うか。false で集計と比較を止める。",
    )
    baseline_weeks: int = Field(
        default=4,
        ge=2,
        le=13,
        description="平常時として見る過去の週数（同じ曜日・同じ時間帯を比べる）。",
    )
    baseline_retention_days: int | None = Field(
        default=None,
        ge=1,
        description=(
            "時間帯ごとの集計の保持日数。未指定なら BASELINE_WEEKS × 7 + 30 日。"
            "検証後は必ず int で埋まる（読むときは baseline_retention_days_value() を使う）。"
        ),
    )
    baseline_metric_keys: str = Field(
        default="host.*",
        description=(
            "集計するメトリクスのキー（カンマ区切り）。前後の空白と空の要素は無視する。"
            "末尾が * の要素は前方一致。"
        ),
    )

    @model_validator(mode="after")
    def validate_log_pattern_retention(self) -> "DatabaseSettingsMixin":
        if 0 < self.log_pattern_retention_days < self.log_retention_days:
            raise ValueError("LOG_PATTERN_RETENTION_DAYS は 0 か LOG_RETENTION_DAYS 以上にしてください")
        return self

    @model_validator(mode="after")
    def validate_baseline_settings(self) -> "DatabaseSettingsMixin":
        minimum = self.baseline_weeks * 7 + 7
        if self.baseline_retention_days is None:
            self.baseline_retention_days = self.baseline_weeks * 7 + 30
        elif self.baseline_retention_days < minimum:
            raise ValueError("BASELINE_RETENTION_DAYS は BASELINE_WEEKS × 7 + 7 以上にしてください")
        if not self.baseline_metric_key_patterns():
            raise ValueError("BASELINE_METRIC_KEYS には 1 つ以上のキーを指定してください")
        return self

    def baseline_retention_days_value(self) -> int:
        """集計の保持日数。検証後は必ず埋まっているので int で返す。"""
        if self.baseline_retention_days is None:
            return self.baseline_weeks * 7 + 30
        return self.baseline_retention_days

    def baseline_metric_key_patterns(self) -> tuple[str, ...]:
        """BASELINE_METRIC_KEYS を、前後の空白を除き空の要素を捨てて分けたもの。末尾 * は前方一致。"""
        return tuple(p for p in (x.strip() for x in self.baseline_metric_keys.split(",")) if p)


class AppLogSettingsMixin(BaseModel):
    """Logging and scheduler execution settings."""

    app_env: AppEnv = Field(
        default="development",
        description=(
            "実行環境（``APP_ENV``）。``production`` では VEA_SECRET_KEY 等の本番必須設定を強制する。"
        ),
    )
    vea_allow_plaintext_passwords: bool = Field(
        default=False,
        description=(
            "``VEA_ALLOW_PLAINTEXT_PASSWORDS``。True のとき VEA_SECRET_KEY 未設定でも vCenter パスワードを平文保存可能（開発専用）。"
        ),
    )
    vcenter_allowed_host_suffixes: str = Field(
        default="",
        description=(
            "vCenter host に許可する FQDN サフィックス（カンマ区切り、`VCENTER_ALLOWED_HOST_SUFFIXES`）。"
            "空のときはサフィックス制限なし（危険 IP は常に拒否）。"
        ),
    )
    chat_preview_enabled: bool | None = Field(
        default=None,
        description=(
            "``CHAT_PREVIEW_ENABLED``。未設定時は development のみ有効、production では無効。"
        ),
    )
    enable_openapi_docs: bool = Field(
        default=True,
        description="OpenAPI /docs を有効化（本番では APP_ENV=production で自動無効）。",
    )

    log_level: str = Field(
        default="INFO",
        description="ルート・アプリ・uvicorn ロガーのレベル（`LOG_LEVEL`）。",
    )
    app_log_file: str | None = Field(
        default=None,
        description="アプリ（`vcenter_event_assistant`）ログのファイルパス。空はファイル出力なし（`APP_LOG_FILE`）。",
    )
    uvicorn_log_file: str | None = Field(
        default=None,
        description="uvicorn 系ログのファイルパス。空はファイル出力なし（`UVICORN_LOG_FILE`）。",
    )

    cors_origins: str = Field(
        default="http://localhost:5173",
        description=(
            "CORS で許可するオリジン（カンマ区切り）。"
            "認証（VEA_AUTH_ENABLED）のセッション Cookie は同一オリジン専用で、資格情報付きの CORS は"
            "許可しない。UI は API と同じオリジンで配信するか、開発時の Vite のようにプロキシ経由にすること。"
        ),
    )
    rate_limit_chat_per_minute: int = Field(default=10, ge=1, le=1000)
    rate_limit_ingest_per_minute: int = Field(default=5, ge=1, le=1000)
    rate_limit_digests_per_minute: int = Field(default=5, ge=1, le=1000)
    rate_limit_diagnostics_per_minute: int = Field(default=10, ge=1, le=1000)
    rate_limit_plugins_per_minute: int = Field(default=10, ge=1, le=1000)
    rate_limit_probe_per_minute: int = Field(
        default=20,
        ge=1,
        le=1000,
        description=(
            "外へ接続して確かめる API（SSH のホスト鍵の取得、セットアップのアクション、ESXi の一覧、"
            "vCenter の接続テスト）の 1 分あたりの上限（クライアントの IP ごと、``RATE_LIMIT_PROBE_PER_MINUTE``）。"
        ),
    )
    context_aggregation_concurrency: int = Field(
        default=4,
        ge=1,
        le=1000,
        description=(
            "チャット・プレビュー・インシデントタイムラインの集計（期間内のイベントとメトリクスの集計）を"
            "同時に実行できる数（プロセス全体、``CONTEXT_AGGREGATION_CONCURRENCY``）。超えた要求は待たずに 503。"
        ),
    )
    context_aggregation_concurrency_per_user: int = Field(
        default=1,
        ge=1,
        le=1000,
        description=(
            "上の集計を同じ利用者が同時に実行できる数（``CONTEXT_AGGREGATION_CONCURRENCY_PER_USER``）。"
            "認証を無効にしているときは全員が 1 人の利用者として数えられる。"
        ),
    )
    context_aggregation_max_rows: int = Field(
        default=100_000,
        ge=1,
        le=10_000_000,
        description=(
            "集計の行数の上限（``CONTEXT_AGGREGATION_MAX_ROWS``）。チャット・プレビューのイベントの時間バケット"
            "集計では集計後の行数（バケット数 × イベント種別数）に当て、超えた要求は 422。タイムライン画面の API では"
            "種別ごとの行数に当て、イベント・通知履歴は超えると 422、エラーログ・メトリクスの超過区間は超えると"
            "その種別の行だけを省く（応答の omitted_sources）。"
        ),
    )
    timeline_metric_breach_sample_limit: int = Field(
        default=40_000,
        ge=1,
        le=10_000_000,
        description=(
            "タイムライン画面の API で、メトリクスの超過区間を作る前に数える、期間内の閾値以上のサンプル数の上限"
            "（``TIMELINE_METRIC_BREACH_SAMPLE_LIMIT``）。CPU とメモリを合わせて数え、vCenter・対象で絞った後の数で"
            "判定する。超えると区間の問い合わせを実行せず、メトリクスを省く（応答の omitted_sources）。区間の"
            "問い合わせの時間はこの数に比例するので、上げると省かれにくくなる代わりに、応答が遅くなり得る。"
        ),
    )
    alarm_clues_member_event_limit: int = Field(
        default=2_000,
        ge=1,
        le=100_000,
        description=(
            "アラームの手掛かりで、クラスタ・データセンターに付いたアラームの配下の対象のイベントを読む件数の上限"
            "（``ALARM_CLUES_MEMBER_EVENT_LIMIT``）。超えたら、スコアの高い順・同じなら時刻の早い順に残し、応答の"
            "member_events_truncated を真にする。アラームの対象そのもののイベントには当てない（Issue #573 の PR E）。"
        ),
    )
    uvicorn_host: str = Field(default="0.0.0.0", description="Uvicorn bind host (UVICORN_HOST)")
    uvicorn_port: int = Field(default=8000, ge=1, le=65535, description="Uvicorn bind port (UVICORN_PORT)")
    uvicorn_graceful_shutdown_seconds: int = Field(
        default=40,
        ge=1,
        description=(
            "停止のとき、処理中の HTTP の要求を待つ秒数の上限（``UVICORN_GRACEFUL_SHUTDOWN_SECONDS``）。"
            "過ぎた要求は取り消してから、lifespan の停止処理（診断・定期ジョブ・プラグインの停止）に進む。"
            "既定の 40 秒は、同梱 Compose の停止猶予 75 秒から lifespan の停止の最悪（約 30 秒）と"
            "余裕を引いた値。"
        ),
    )
    vea_secret_key: str | None = Field(
        default=None,
        description=(
            "vCenter パスワード DB 暗号化用の秘密鍵（``VEA_SECRET_KEY``）。"
            "未設定時は平文保存（起動時 WARNING）。"
        ),
    )
    vcenter_http_proxy: str | None = Field(
        default=None,
        description=(
            "vCenter 接続用 HTTP プロキシの URL（`VCENTER_HTTP_PROXY`）。"
            "例: http://proxy.example.com:8080。未設定でプロキシなし。"
        ),
    )
    vcenter_ca_bundle: str | None = Field(
        default=None,
        description=(
            "vCenter TLS 検証 ON 時の CA バンドルファイルパス（``VCENTER_CA_BUNDLE``）。"
            "未設定時は OS 既定の信頼ストアを使用。"
        ),
    )

    scheduler_enabled: bool = Field(
        default=True, description="Disable for tests or one-shot runs"
    )
    collector_config_file: str | None = Field(
        default=None,
        validation_alias=AliasChoices("collector_config_file", "VEA_COLLECTOR_CONFIG_FILE"),
        description="Optional TOML configuration for collector plugins (VEA_COLLECTOR_CONFIG_FILE).",
    )
    ssh_allowed_ports: str = Field(
        default="",
        validation_alias=AliasChoices("ssh_allowed_ports", "VEA_SSH_ALLOWED_PORTS"),
        description=(
            "SSH の接続先に許可するポート（カンマ区切り、``VEA_SSH_ALLOWED_PORTS``）。"
            "空のときは制限しない。登録・ホスト鍵の取得・ワーカーへの受け渡しで確かめる。"
        ),
    )
    plugin_dir: str = Field(
        default="data/plugins",
        validation_alias=AliasChoices("plugin_dir", "VEA_PLUGIN_DIR"),
        description=(
            "動的インストールしたコレクタプラグインの配置先ディレクトリ（``VEA_PLUGIN_DIR``）。"
            "配下に ``<distribution>/<version>/`` 単位でインストールする。"
        ),
    )
    plugin_service_socket_dir: str | None = Field(
        default=None,
        validation_alias=AliasChoices("plugin_service_socket_dir", "VEA_PLUGIN_SERVICE_SOCKET_DIR"),
    )
    plugin_allow_unauthenticated_build_endpoints: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "plugin_allow_unauthenticated_build_endpoints",
            "VEA_PLUGIN_ALLOW_UNAUTHENTICATED_BUILD_ENDPOINTS",
        ),
    )
    plugin_management_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "plugin_management_enabled", "VEA_PLUGIN_MANAGEMENT_ENABLED"
        ),
        description=(
            "プラグインの変更系 API（設定変更・リロード・インストール）を有効化する"
            "（``VEA_PLUGIN_MANAGEMENT_ENABLED``）。実質的に任意コード実行を許すため既定は無効。"
            "有効にする場合はリバースプロキシ等で認証を必須にすること。"
        ),
    )
    plugin_allow_index_install: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "plugin_allow_index_install", "VEA_PLUGIN_ALLOW_INDEX_INSTALL"
        ),
        description=(
            "パッケージインデックスからの名前指定インストールを許可する"
            "（``VEA_PLUGIN_ALLOW_INDEX_INSTALL``）。サプライチェーンリスクのため既定は無効。"
        ),
    )
    uv_bin: str | None = Field(
        default=None,
        validation_alias=AliasChoices("uv_bin", "VEA_UV_BIN"),
        description=(
            "プラグインインストールに使う ``uv`` 実行ファイルのパス（``VEA_UV_BIN``）。"
            "未設定時は PATH から探索する。"
        ),
    )
    plugin_index_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("plugin_index_url", "VEA_PLUGIN_INDEX_URL"),
        description="インデックスインストール時に使用する index URL（``VEA_PLUGIN_INDEX_URL``）。",
    )
    collector_worker_log_level: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "collector_worker_log_level", "VEA_COLLECTOR_WORKER_LOG_LEVEL"
        ),
        description=(
            "コレクタワーカープロセスのログレベル（``VEA_COLLECTOR_WORKER_LOG_LEVEL``）。"
            "未設定時は ``log_level`` を継承する。外部プラグインのログだけを "
            "``DEBUG`` にしたい場合に使う。"
        ),
    )
    plugin_worker_env_passthrough: str = Field(
        default="",
        validation_alias=AliasChoices(
            "plugin_worker_env_passthrough", "VEA_PLUGIN_WORKER_ENV_PASSTHROUGH"
        ),
        description=(
            "コレクタワーカーに追加で渡す環境変数の名前（カンマ区切り、"
            "``VEA_PLUGIN_WORKER_ENV_PASSTHROUGH``）。ワーカーには許可した変数しか渡さないので、"
            "プラグインが独自の環境変数を読む場合に指定する。"
        ),
    )
    process_non_dumpable: bool = Field(
        default=True,
        validation_alias=AliasChoices("process_non_dumpable", "VEA_PROCESS_NON_DUMPABLE"),
        description=(
            "Linux で本体のプロセスを ``prctl(PR_SET_DUMPABLE, 0)`` にする（``VEA_PROCESS_NON_DUMPABLE``）。"
            "同じ UID の子プロセス（プラグイン）から ``/proc/<pid>/environ`` やメモリを読めなくする。"
            "コアダンプが出なくなり、root 以外のデバッガ（py-spy など）も接続できなくなる。"
        ),
    )
    mock_mode: bool = Field(
        default=False,
        description=(
            "デモ・開発用モックモード（`MOCK_MODE`）。"
            "vCenter / SMTP / LLM / WEB 検索へ実接続せず、合成データと固定応答で動作する。"
        ),
    )

    @property
    def is_production(self) -> bool:
        """本番環境かどうか（``APP_ENV=production``）。"""
        return self.app_env == "production"

    @property
    def vcenter_allowed_host_suffix_list(self) -> list[str]:
        """``VCENTER_ALLOWED_HOST_SUFFIXES`` をリスト化。"""
        return [s.strip() for s in self.vcenter_allowed_host_suffixes.split(",") if s.strip()]

    @property
    def ssh_allowed_port_list(self) -> list[int]:
        """``VEA_SSH_ALLOWED_PORTS`` をリスト化。空なら制限なし。"""
        return [int(p) for p in self.ssh_allowed_ports.split(",") if p.strip()]

    @field_validator("ssh_allowed_ports")
    @classmethod
    def _validate_ssh_allowed_ports(cls, value: str) -> str:
        for part in value.split(","):
            if part.strip() and not (part.strip().isdigit() and 1 <= int(part) <= 65535):
                raise ValueError("VEA_SSH_ALLOWED_PORTS must be comma-separated port numbers (1-65535)")
        return value

    @property
    def effective_chat_preview_enabled(self) -> bool:
        """チャットプレビュー API の実効有効フラグ。"""
        if self.chat_preview_enabled is not None:
            return self.chat_preview_enabled
        return not self.is_production

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, v: str) -> str:
        """`logging` が解釈できるレベル名のみ許可する。"""
        name = v.strip().upper()
        if not name or not isinstance(getattr(logging, name, None), int):
            raise ValueError(f"無効な log_level: {v!r}（例: DEBUG, INFO, WARNING）")
        return name

    @field_validator("collector_worker_log_level")
    @classmethod
    def validate_collector_worker_log_level(cls, v: str | None) -> str | None:
        """未設定（``None``）は ``log_level`` の継承を意味する。"""
        if v is None:
            return None
        return cls.validate_log_level(v)

    @field_validator(
        "app_log_file",
        "uvicorn_log_file",
        "collector_config_file",
        "plugin_index_url",
        "plugin_service_socket_dir",
        "uv_bin",
        "collector_worker_log_level",
        mode="before",
    )
    @classmethod
    def empty_log_path_to_none(cls, v: object) -> str | None:
        return _normalize_empty_to_none(v)

    @field_validator("vea_secret_key", mode="before")
    @classmethod
    def empty_vea_secret_key_to_none(cls, v: object) -> str | None:
        return _normalize_empty_to_none(v)

    @field_validator("vcenter_ca_bundle", mode="before")
    @classmethod
    def empty_vcenter_ca_bundle_to_none(cls, v: object) -> str | None:
        return _normalize_empty_to_none(v)

    @field_validator("vcenter_http_proxy", mode="before")
    @classmethod
    def empty_vcenter_proxy_to_none(cls, v: object) -> str | None:
        return _normalize_empty_to_none(v)


class AlertSettingsMixin(BaseModel):
    """SMTP and Alert Notifications settings."""

    smtp_host: str | None = Field(
        default=None, description="SMTP server host (e.g., smtp.gmail.com)."
    )
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str | None = Field(default=None)
    smtp_password: str | None = Field(default=None)
    smtp_use_tls: bool = Field(default=True)
    smtp_tls_verify: bool = Field(
        default=True,
        description=(
            "STARTTLS でサーバ証明書とホスト名を検証するか（``SMTP_TLS_VERIFY``）。"
            "false は検証用の環境向けで、起動時に WARNING を出す。"
        ),
    )
    smtp_ca_bundle: str | None = Field(
        default=None,
        description=(
            "SMTP の証明書の検証に使う CA バンドルのパス（``SMTP_CA_BUNDLE``）。"
            "未設定時は OS 既定の信頼ストアを使用。"
        ),
    )
    smtp_timeout_seconds: int = Field(
        default=10,
        ge=1,
        le=300,
        description="SMTP 接続・送受信のタイムアウト（秒）。",
    )
    alert_email_from: str = Field(default="noreply@example.com")
    alert_email_to: str | None = Field(
        default=None, description="Global recipient for alerts (comma-separated)."
    )
    alert_webhooks: SecretStr | None = Field(
        default=None,
        description=(
            "Webhook の送り先の一覧（JSON の配列。``ALERT_WEBHOOKS``）。URL と鍵を含むので文字列のまま持ち、"
            "``notification/webhook_config.py`` が読む。ここで型を付けて検証すると、誤りの文に値が出る。"
        ),
    )
    alert_webhook_ca_bundle: str | None = Field(
        default=None,
        description="Webhook の証明書の検証に、OS 既定の信頼ストアに加えて使う CA バンドルのパス。",
    )
    alert_webhook_allow_loopback: bool = Field(
        default=False,
        description="Webhook をループバックのアドレスへ送れるようにする。手元の確認用で、本番では起動を断る。",
    )
    app_public_url: str | None = Field(
        default=None,
        description="利用者のブラウザから見たこのアプリの URL（``APP_PUBLIC_URL``）。Webhook の本文のリンクに使う。",
    )
    alert_eval_interval_seconds: int = Field(
        default=60, ge=10, description="Alert evaluation job interval."
    )
    alert_delivery_interval_seconds: int = Field(default=10, ge=1)
    alert_delivery_batch_size: int = Field(default=20, ge=1, le=1000)
    alert_retry_initial_seconds: int = Field(default=60, ge=1)
    alert_retry_max_seconds: int = Field(default=3600, ge=1)
    alert_retry_ttl_seconds: int = Field(default=86400, ge=1)

    @model_validator(mode="after")
    def validate_alert_retry_intervals(self) -> "AlertSettingsMixin":
        if not self.alert_retry_initial_seconds <= self.alert_retry_max_seconds <= self.alert_retry_ttl_seconds:
            raise ValueError("alert retry intervals require initial <= max <= ttl")
        return self

    alert_snapshot_lookback_hours: int = Field(
        default=2,
        ge=1,
        le=168,
        description="AlertRule firing スナップショットの from_time を fired_at から遡る時間（時間単位）。",
    )
    # 発火時の材料（Issue #577）。ルールの config.capture_evidence が真のルールだけが対象。
    alert_evidence_max_per_key_per_day: int = Field(
        default=3, ge=1, le=100, description="同じルールと鍵の材料を、24 時間の窓で何件まで集めるか。",
    )
    alert_evidence_max_per_day: int = Field(
        default=50, ge=0, le=1000,
        description="全体の材料を、24 時間の窓で何件まで集めるか。0 は全体を止める（材料の行を作らない。集めている途中の行は最後まで集める）。",
    )
    alert_evidence_after_minutes: int = Field(
        default=30, ge=1, le=360, description="発火の後ろの幅（分）。この時刻を過ぎてからタイムラインを集める。",
    )
    alert_evidence_deadline_hours: int = Field(
        default=6, ge=1, le=48, description="発火からこの時間を過ぎても集め終えない材料は failed（期限切れ）にする。",
    )

    @model_validator(mode="after")
    def validate_alert_evidence_window(self) -> "AlertSettingsMixin":
        if self.alert_evidence_after_minutes >= self.alert_evidence_deadline_hours * 60:
            raise ValueError("ALERT_EVIDENCE_AFTER_MINUTES must be shorter than ALERT_EVIDENCE_DEADLINE_HOURS")
        return self
    alert_event_eval_lookback_hours: int = Field(
        default=1,
        ge=1,
        le=168,
        description=(
            "event_score アラート評価ウィンドウ（時間）。"
            "occurred_at がこの時間より古いイベントは判定に使わない。"
        ),
    )
    alert_template_firing_path: str | None = Field(
        default=None, description="Custom Jinja2 template for firing alerts."
    )
    alert_template_resolved_path: str | None = Field(
        default=None, description="Custom Jinja2 template for resolved alerts."
    )
    alert_template_stale_path: str | None = Field(
        default=None,
        description="Custom Jinja2 template for stale metric_threshold alerts.",
    )
    metric_staleness_window_seconds: int | None = Field(
        default=None,
        ge=60,
        le=86400,
        description=(
            "metric_threshold 評価に使う最新サンプルの鮮度上限（秒）。"
            "未設定時は perf_sample_interval_seconds * 3。"
        ),
    )

    @property
    def effective_metric_staleness_window_seconds(self) -> int:
        """metric_threshold 評価の鮮度上限（秒）。"""
        if self.metric_staleness_window_seconds is not None:
            return self.metric_staleness_window_seconds
        return self.perf_sample_interval_seconds * 3

    @field_validator(
        "smtp_host",
        "smtp_username",
        "smtp_password",
        "smtp_ca_bundle",
        "alert_webhook_ca_bundle",
        "app_public_url",
        "alert_email_to",
        "alert_template_firing_path",
        "alert_template_resolved_path",
        "alert_template_stale_path",
        mode="before",
    )
    @classmethod
    def empty_alert_settings_to_none(cls, v: object) -> str | None:
        return _normalize_empty_to_none(v)


class DigestSettingsMixin(BaseModel):
    """Event Digest scheduler and template settings."""

    digest_scheduler_enabled: bool = Field(
        default=False,
        description=(
            "（非推奨・v0.3.0 削除予定）日次ダイジェストを有効化するレガシー名。"
            "`DIGEST_SCHEDULER_ENABLED`。移行先は `digest_daily_enabled` / `DIGEST_DAILY_ENABLED`。"
            "新設定と OR で実効化される（`effective_digest_daily_enabled`）。"
        ),
    )
    digest_cron: str = Field(
        default="0 7 * * *",
        description=(
            "（非推奨・v0.3.0 削除予定）レガシー日次 cron。`DIGEST_CRON`。"
            "移行先は `digest_daily_cron` / `DIGEST_DAILY_CRON`。"
            "`digest_daily_enabled` が True のときは `digest_daily_cron` が優先され、"
            "レガシーのみ有効なときだけ本フィールドが実効（`effective_digest_daily_cron`）。"
        ),
    )

    digest_daily_enabled: bool = Field(
        default=False,
        description="日次ダイジェスト APScheduler ジョブ（`DIGEST_DAILY_ENABLED`）。",
    )
    digest_daily_cron: str = Field(
        default="0 7 * * *",
        description="日次ダイジェストの cron（`DIGEST_DAILY_CRON`、5 フィールド）。",
    )
    digest_weekly_enabled: bool = Field(
        default=False,
        description="週次ダイジェスト APScheduler ジョブ（`DIGEST_WEEKLY_ENABLED`）。",
    )
    digest_weekly_cron: str = Field(
        default="0 8 * * 0",
        description=(
            "週次ダイジェストの cron（`DIGEST_WEEKLY_CRON`、5 フィールド）。"
            "既定は毎週月曜 8:00（ローカル TZ。曜日 0）。"
            "APScheduler は曜日を Python weekday と同じに解釈する（0=月曜…6=日曜）。"
            "Unix cron の 7（日曜の別表記）は使えない。"
        ),
    )
    digest_monthly_enabled: bool = Field(
        default=False,
        description="月次ダイジェスト APScheduler ジョブ（`DIGEST_MONTHLY_ENABLED`）。",
    )
    digest_monthly_cron: str = Field(
        default="5 0 1 * *",
        description="月次ダイジェストの cron（`DIGEST_MONTHLY_CRON`）。例: 毎月 1 日 00:05 UTC。",
    )

    digest_template_path: str | None = Field(default=None)
    digest_template_dir: str | None = Field(default=None)
    digest_template_file: str = Field(default="digest.md.j2")
    digest_template_weekly_path: str | None = Field(default=None)
    digest_template_monthly_path: str | None = Field(default=None)
    digest_display_timezone: str = Field(
        default="UTC",
        description="ダイジェスト集計ウィンドウの暦境界および日時表示に用いる IANA TZ 名。",
    )

    @property
    def effective_digest_daily_enabled(self) -> bool:
        """日次ダイジェストの実効有効フラグ（新設定 OR レガシー設定）。"""
        return self.digest_daily_enabled or self.digest_scheduler_enabled

    @property
    def effective_digest_daily_cron(self) -> str:
        """日次ダイジェストの実効 cron 式（新設定をレガシーより優先）。"""
        if self.digest_daily_enabled:
            return self.digest_daily_cron
        if self.digest_scheduler_enabled:
            return self.digest_cron
        return self.digest_daily_cron


class ResearchSettingsMixin(BaseModel):
    """WEB 調査（event_type 単位の原因・対処情報の検索と要約）設定。"""

    web_research_enabled: bool = Field(
        default=False,
        description=(
            "WEB 調査機能のマスタースイッチ（`WEB_RESEARCH_ENABLED`）。"
            "検索プロバイダの API キー未設定時は、この値に関わらず機能は無効。"
        ),
    )
    search_provider: Literal["tavily", "firecrawl"] = Field(
        default="tavily",
        description="WEB 調査に使う検索プロバイダ（`SEARCH_PROVIDER`）。tavily または firecrawl。",
    )
    tavily_api_key: str | None = Field(
        default=None,
        description="Tavily Search API キー（`TAVILY_API_KEY`）。未設定で WEB 調査機能は無効。",
    )
    firecrawl_api_key: str | None = Field(
        default=None,
        description=(
            "Firecrawl API キー（`FIRECRAWL_API_KEY`）。"
            "クラウド（base_url 未設定）では必須。セルフホストでは任意。"
        ),
    )
    firecrawl_base_url: str | None = Field(
        default=None,
        description=(
            "セルフホスト Firecrawl のベース URL（`FIRECRAWL_BASE_URL`）。"
            "例: http://firecrawl.internal:3002。未設定でクラウド API を使う。"
        ),
    )
    search_timeout_seconds: int = Field(
        default=15,
        ge=1,
        le=120,
        description="検索 API 呼び出しのタイムアウト（秒）。",
    )
    search_http_proxy: str | None = Field(
        default=None,
        description=(
            "検索 API 用 HTTP プロキシの URL（`SEARCH_HTTP_PROXY`）。"
            "例: http://proxy.example.com:8080。未設定でプロキシなし。"
        ),
    )
    search_max_results: int = Field(
        default=5,
        ge=1,
        le=10,
        description="1 クエリ当たりの検索結果取得件数。",
    )
    research_success_ttl_days: int = Field(
        default=90,
        ge=1,
        description="調査成功（status=ok）結果の鮮度期限（日）。超過で再調査対象になる。",
    )
    research_no_result_ttl_days: int = Field(
        default=30,
        ge=1,
        description="成果なし（status=no_result）結果の鮮度期限（日）。超過で再調査対象になる。",
    )
    research_error_retry_minutes: int = Field(
        default=60,
        ge=1,
        description=(
            "検索失敗（status=error）後に再調査を試みるまでの間隔（分）。"
            "API キー不備等での毎サイクル再検索を防ぐ。"
        ),
    )
    research_interval_seconds: int = Field(
        default=600,
        ge=60,
        description="事前調査ジョブ（高スコア event_type の WEB 調査）の実行間隔（秒）。",
    )
    research_event_score_threshold: int = Field(
        default=40,
        ge=0,
        description=(
            "WEB 調査の対象とする notable_score の下限。"
            "既定 40 はダイジェストの「要注意イベント」と同じ閾値。"
        ),
    )
    research_event_lookback_hours: int = Field(
        default=24,
        ge=1,
        description="WEB 調査対象イベントの遡り時間（時間）。この範囲の高スコアイベント種別を調査する。",
    )
    research_max_per_cycle: int = Field(
        default=5,
        ge=1,
        description="事前調査ジョブ 1 サイクル当たりの検索実行上限（レート・課金の保護）。",
    )
    research_attach_max_items: int = Field(
        default=3,
        ge=1,
        le=10,
        description="ダイジェスト・チャットに付記する調査結果の上限件数（スコア上位）。",
    )
    chat_web_search_max_calls: int = Field(
        default=2,
        ge=1,
        le=5,
        description="チャット 1 メッセージ当たりの WEB 検索（LLM ツール呼び出し）実行上限。",
    )

    @field_validator(
        "tavily_api_key",
        "firecrawl_api_key",
        "firecrawl_base_url",
        "search_http_proxy",
        mode="before",
    )
    @classmethod
    def empty_research_str_to_none(cls, v: object) -> str | None:
        return _normalize_empty_to_none(v)


class LlmSettingsMixin(BaseModel):
    """LLM (Chat/Digest) and LangSmith settings."""

    llm_digest_provider: LlmProvider = Field(default="openai_compatible")
    llm_digest_api_key: str | None = Field(default=None)
    llm_digest_base_url: str = Field(default="https://api.openai.com/v1")
    llm_digest_model: str = Field(default="gpt-4o-mini")
    llm_digest_timeout_seconds: float = Field(default=60.0, ge=5.0, le=7200.0)

    llm_chat_provider: LlmProvider | None = Field(default=None)
    llm_chat_api_key: str | None = Field(default=None)
    llm_chat_base_url: str | None = Field(default=None)
    llm_chat_model: str | None = Field(default=None)
    llm_chat_timeout_seconds: float | None = Field(default=None, ge=5.0, le=7200.0)
    llm_chat_max_input_tokens: int = Field(default=32_000, ge=512, le=256_000)

    chat_attachment_max_files: int = Field(
        default=5,
        ge=0,
        le=20,
        description="チャット 1 送信あたりに添付できるファイル数（0 で添付を無効化）",
    )
    chat_attachment_max_file_bytes: int = Field(
        default=10 * 1024 * 1024,
        ge=1024,
        le=10 * 1024 * 1024,
        description="添付 1 ファイルの上限バイト数（クライアント側の受付判定に用いる）",
    )
    chat_attachment_max_text_chars: int = Field(
        default=100_000,
        ge=1_000,
        le=200_000,
        description="テキスト添付 1 ファイルあたりの文字数上限（超過分は切り詰め）",
    )

    llm_copilot_cli_path: str | None = Field(default=None)
    llm_copilot_cli_session_auth: bool = Field(default=False)
    llm_anonymization_enabled: bool = Field(default=True)
    incident_llm_summary_enabled: bool = Field(
        default=True,
        description=(
            "``INCIDENT_LLM_SUMMARY_ENABLED``。インシデントの LLM の要約（Issue #555）のプレビューと生成を有効にする。"
            "既定は有効。偽のとき、プレビューと生成は 404 で、保存した文は読めて、経過へ写せる。"
        ),
    )

    langsmith_tracing_enabled: bool = Field(default=False)
    langsmith_api_key: str | None = Field(default=None)
    langsmith_project: str | None = Field(default=None)
    langsmith_endpoint: str | None = Field(default=None)

    @field_validator(
        "llm_digest_api_key",
        "llm_chat_api_key",
        "llm_chat_base_url",
        "llm_chat_model",
        mode="before",
    )
    @classmethod
    def empty_llm_optional_str_to_none(cls, v: object) -> str | None:
        return _normalize_empty_to_none(v)

    @field_validator("llm_digest_base_url", mode="before")
    @classmethod
    def normalize_llm_digest_base_url(cls, v: object) -> str:
        if v is None:
            return "https://api.openai.com/v1"
        s = str(v).strip()
        return s or "https://api.openai.com/v1"

    @field_validator(
        "langsmith_api_key", "langsmith_project", "langsmith_endpoint", mode="before"
    )
    @classmethod
    def empty_langsmith_str_to_none(cls, v: object) -> str | None:
        return _normalize_empty_to_none(v)

    @field_validator("llm_copilot_cli_path", mode="before")
    @classmethod
    def empty_copilot_cli_path_to_none(cls, v: object) -> str | None:
        return _normalize_empty_to_none(v)


class AuthSettingsMixin(BaseModel):
    """認証・認可（ログイン、セッション、ロックアウト、初期 admin）の設定。"""

    auth_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("auth_enabled", "VEA_AUTH_ENABLED"),
        description=(
            "アプリ内蔵の認証・認可を有効にする（``VEA_AUTH_ENABLED``、既定 true）。"
            "無効時は全リクエストを admin として扱う（従来の動作）。本番（APP_ENV=production）では無効にできない。"
        ),
    )
    diagnostics_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("diagnostics_enabled", "VEA_DIAGNOSTICS_ENABLED"),
        description="admin 向けの診断設定 API を有効にする。認証が必須。",
    )

    @model_validator(mode="after")
    def validate_diagnostics_auth(self) -> "AuthSettingsMixin":
        if self.diagnostics_enabled and not self.auth_enabled:
            raise ValueError("VEA_DIAGNOSTICS_ENABLED=true には VEA_AUTH_ENABLED=true が必要です。")
        return self

    session_idle_timeout_minutes: int = Field(
        default=60,
        ge=1,
        le=7 * 24 * 60,
        validation_alias=AliasChoices(
            "session_idle_timeout_minutes", "VEA_SESSION_IDLE_TIMEOUT_MINUTES"
        ),
        description="無操作でセッションが失効するまでの分数（``VEA_SESSION_IDLE_TIMEOUT_MINUTES``）。",
    )
    session_absolute_timeout_hours: int = Field(
        default=12,
        ge=1,
        le=30 * 24,
        validation_alias=AliasChoices(
            "session_absolute_timeout_hours", "VEA_SESSION_ABSOLUTE_TIMEOUT_HOURS"
        ),
        description="ログインから強制失効までの時間（``VEA_SESSION_ABSOLUTE_TIMEOUT_HOURS``）。",
    )
    session_cookie_secure: bool | None = Field(
        default=None,
        validation_alias=AliasChoices("session_cookie_secure", "VEA_SESSION_COOKIE_SECURE"),
        description=(
            "セッション Cookie に Secure 属性を付けるか（``VEA_SESSION_COOKIE_SECURE``）。"
            "未設定時は本番環境でのみ付ける。"
        ),
    )
    local_login_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("local_login_enabled", "VEA_LOCAL_LOGIN_ENABLED"),
        description="ローカル DB ユーザーでのログインを許可する（``VEA_LOCAL_LOGIN_ENABLED``）。",
    )
    login_max_failed_attempts: int = Field(
        default=5,
        ge=1,
        le=100,
        validation_alias=AliasChoices(
            "login_max_failed_attempts", "VEA_LOGIN_MAX_FAILED_ATTEMPTS"
        ),
        description="ローカルユーザーをロックするまでの連続失敗回数（``VEA_LOGIN_MAX_FAILED_ATTEMPTS``）。",
    )
    login_lockout_minutes: int = Field(
        default=15,
        ge=1,
        le=24 * 60,
        validation_alias=AliasChoices("login_lockout_minutes", "VEA_LOGIN_LOCKOUT_MINUTES"),
        description="ロックアウトの継続分数（``VEA_LOGIN_LOCKOUT_MINUTES``）。",
    )
    rate_limit_login_per_minute: int = Field(
        default=10,
        ge=1,
        le=1000,
        description="接続元 IP ごとのログイン試行の上限（1 分あたり、``RATE_LIMIT_LOGIN_PER_MINUTE``）。",
    )
    password_min_length: int = Field(
        default=12,
        ge=8,
        le=128,
        validation_alias=AliasChoices("password_min_length", "VEA_PASSWORD_MIN_LENGTH"),
        description="ローカルユーザーのパスワード最小長（``VEA_PASSWORD_MIN_LENGTH``）。",
    )
    bootstrap_admin_username: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "bootstrap_admin_username", "VEA_BOOTSTRAP_ADMIN_USERNAME"
        ),
        description=(
            "ユーザーが 1 人もいないときに作成する初期 admin のユーザー名"
            "（``VEA_BOOTSTRAP_ADMIN_USERNAME``）。"
        ),
    )
    bootstrap_admin_password: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "bootstrap_admin_password", "VEA_BOOTSTRAP_ADMIN_PASSWORD"
        ),
        description="初期 admin のパスワード（``VEA_BOOTSTRAP_ADMIN_PASSWORD``）。",
    )
    directory_allow_insecure_tls: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "directory_allow_insecure_tls", "VEA_DIRECTORY_ALLOW_INSECURE_TLS"
        ),
        description=(
            "AD / LDAP 接続でサーバ証明書の検証を無効にする設定を許可する"
            "（``VEA_DIRECTORY_ALLOW_INSECURE_TLS``）。false にすると全ディレクトリで検証を強制する。"
        ),
    )

    @property
    def effective_session_cookie_secure(self) -> bool:
        """Cookie の Secure 属性。未指定なら本番だけ付ける。"""
        if self.session_cookie_secure is not None:
            return self.session_cookie_secure
        return getattr(self, "app_env", "development") == "production"

    @field_validator("bootstrap_admin_username", mode="before")
    @classmethod
    def empty_bootstrap_admin_username_to_none(cls, v: object) -> str | None:
        return _normalize_empty_to_none(v)

    @field_validator("bootstrap_admin_password", mode="before")
    @classmethod
    def empty_bootstrap_admin_password_to_none(cls, v: object) -> object:
        if isinstance(v, str) and not v.strip():
            return None
        return v


class Settings(
    BaseSettings,
    DatabaseSettingsMixin,
    AppLogSettingsMixin,
    AlertSettingsMixin,
    DigestSettingsMixin,
    ResearchSettingsMixin,
    LlmSettingsMixin,
    AuthSettingsMixin,
):
    """アプリケーション設定（各 Mixin を合成した単一 Settings モデル）。"""

    model_config = SettingsConfigDict(
        env_file=_settings_env_file(),
        env_file_encoding="utf-8",
        extra="ignore",
        # 誤りの文に入力の値を出さない。設定の全体にかかる検証では、ほかの項目の値も入力として出る（長ければ途中を省く）。
        hide_input_in_errors=True,
    )

    @property
    def alert_evidence_second_stage_margin_seconds(self) -> int:
        """発火時の材料の 2 段目を ``capture_due_at`` からさらに待つ秒数（Issue #577 の PR E1b）。

        イベントと指標の取り込みの間隔の大きいほう + 60 秒。後ろの幅のイベントと指標が取り込まれてから集める。
        """
        return max(self.event_poll_interval_seconds, self.perf_sample_interval_seconds) + 60

    @model_validator(mode="after")
    def validate_alert_evidence_margin(self) -> "Settings":
        """後ろの幅と 2 段目の余裕を足しても、期限より前に 2 段目が動けること。"""
        start = self.alert_evidence_after_minutes * 60 + self.alert_evidence_second_stage_margin_seconds
        if start >= self.alert_evidence_deadline_hours * 3600:
            raise ValueError(
                "ALERT_EVIDENCE_AFTER_MINUTES plus the ingestion margin (the longer of EVENT_POLL_INTERVAL_SECONDS "
                "and PERF_SAMPLE_INTERVAL_SECONDS, plus 60 seconds) must be shorter than ALERT_EVIDENCE_DEADLINE_HOURS"
            )
        return self


@lru_cache
def get_settings() -> Settings:
    """環境変数から読み込んだ ``Settings`` シングルトンを返す。"""
    return Settings()
