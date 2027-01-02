"""組み込みの障害パターン。"""

from dataclasses import dataclass
from typing import Literal

PatternLevel = Literal["critical", "error", "warning"]
PatternKind = Literal["repeat", "sequence", "occurrence", "absence"]
PatternSubject = Literal["device"]
# 複数のホストの検知をまとめる層（Issue #573）。cluster はクラスタ、device_or_cluster は共有のデバイス ID で、
# 取れなければクラスタ。None はまとめない（ha-failover はすでにクラスタ単位）。
PatternGroupBy = Literal["cluster", "device_or_cluster"]


# 下の 3 つの型の、欄の既定値は変えない。既定値のままの欄はハッシュ（``starts.definition_hash``）に入らないので、変えると、
# 今ある定義のハッシュが変わらないまま判定だけが変わり、回数を数え直さない。
@dataclass(frozen=True, slots=True)
class TargetRule:
    roles: frozenset[str]
    entity_types: frozenset[str]


@dataclass(frozen=True, slots=True)
class PatternStep:
    event_types: frozenset[str]


@dataclass(frozen=True, slots=True)
class EventPattern:
    id: str
    title: str
    description: str
    level: PatternLevel
    kind: PatternKind
    steps: tuple[PatternStep, ...]
    target: TargetRule
    within_minutes: int
    min_count: int | None = None
    collapse_seconds: int = 0
    subject: PatternSubject | None = None
    group_by: PatternGroupBy | None = None
    # ``absence`` だけが使う、起きるはずのイベントの種別。``steps``（起点の種別）に入れないのは、手順の候補が
    # ``steps`` の全種別を見るため（Issue #575 の計画書 2.2）。
    awaits: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if self.kind == "absence" and not self.awaits:
            raise ValueError(f"{self.id}: absence には awaits が要る")

    @property
    def event_types(self) -> frozenset[str]:
        """判定に読むイベントの種別のすべて（待つ種別を含む）。"""
        return self.awaits.union(*(step.event_types for step in self.steps))


def _step(*event_types: str) -> PatternStep:
    return PatternStep(frozenset(event_types))


_HOST = TargetRule(frozenset({"host", "object", "managedObject"}), frozenset({"HostSystem"}))
_CLUSTER = TargetRule(frozenset({"computeResource"}), frozenset({"ClusterComputeResource"}))
_HOST_CONNECTION_LOST = _step("vim.event.HostConnectionLostEvent")
_APD_START = _step("esx.problem.storage.apd.start")

# 判定に関わる欄を変える PR は、``event_pattern_starts`` の空のハッシュの行を、変える前の定義のハッシュで埋める移行を
# 一緒に入れる。空は「今の定義と同じ」と読むので、埋めないと、まだ 1 回も記録していない環境で変更が見えない。
BUILTIN_PATTERNS = (
    EventPattern(
        id="host-conn-flapping",
        title="ホストの切断の繰り返し",
        description="同じホストと vCenter の接続が短時間に繰り返し切れています。まず管理ネットワークの疎通とホストの管理エージェントの状態を確認してください。",
        level="error",
        kind="repeat",
        steps=(_HOST_CONNECTION_LOST,),
        target=_HOST,
        within_minutes=60,
        min_count=3,
        group_by="cluster",
    ),
    EventPattern(
        id="host-reconnect-failed",
        title="ホストの切断後の再接続の失敗",
        description="ホストとの接続が切れたあと、vCenter からの再接続に失敗しています。まずホストの稼働状態と管理ネットワークの疎通を確認してください。",
        level="error",
        kind="sequence",
        steps=(_HOST_CONNECTION_LOST, _step("vim.event.HostReconnectionFailedEvent")),
        target=_HOST,
        within_minutes=30,
        group_by="cluster",
    ),
    EventPattern(
        id="apd-timeout",
        title="APD のタイムアウト",
        description="ホストからストレージデバイス（LUN）への全パスが失われ、APD がタイムアウトに達しました。まず同じ時間帯のほかのホストの APD とストレージのパスを確認してください。",
        level="critical",
        kind="sequence",
        steps=(_APD_START, _step("esx.problem.storage.apd.timeout")),
        target=_HOST,
        within_minutes=10,
        group_by="device_or_cluster",
    ),
    EventPattern(
        id="apd-repeated",
        title="APD の繰り返し",
        description="同じホストでストレージデバイス（LUN）への全パスが繰り返し失われています。まず同じ時間帯のほかのホストの APD とストレージのパスを確認してください。",
        level="error",
        kind="repeat",
        steps=(_APD_START,),
        target=_HOST,
        within_minutes=60,
        min_count=2,
        collapse_seconds=120,
        group_by="device_or_cluster",
    ),
    EventPattern(
        id="nic-link-flapping",
        title="NIC のリンクの不安定",
        description="同じホストの物理 NIC でリンクダウンが繰り返し起きています。まず該当する vmnic と接続先のスイッチポートのログを確認してください。",
        level="warning",
        kind="repeat",
        steps=(_step("esx.problem.net.vmnic.linkstate.down"),),
        target=_HOST,
        within_minutes=30,
        min_count=3,
        collapse_seconds=60,
        group_by="cluster",
    ),
    EventPattern(
        id="ha-failover",
        title="HA によるフェイルオーバー",
        description="HA がホストの障害を検知したあと、同じクラスタで VM が再起動しています。まず再起動した VM と障害ホストの状態を確認してください。",
        level="critical",
        kind="sequence",
        steps=(
            _step("vim.event.DasHostFailedEvent", "com.vmware.vc.HA.DasHostFailedEvent"),
            _step("com.vmware.vc.ha.VmRestartedByHAEvent", "vim.event.VmRestartedOnAlternateHostEvent"),
        ),
        target=_CLUSTER,
        within_minutes=30,
    ),
    EventPattern(
        id="vmotion-failures",
        title="vMotion の連続失敗",
        description="同じホストに関係する vMotion が繰り返し失敗しています。まず失敗した移行タスクの詳細と、移行元・移行先の vMotion ネットワークを確認してください。",
        level="warning",
        kind="repeat",
        steps=(_step("vim.event.VmFailedMigrateEvent"),),
        target=_HOST,
        within_minutes=60,
        min_count=3,
        group_by="cluster",
    ),
    EventPattern(
        id="pdl",
        title="デバイスの恒久的な喪失（PDL）",
        description=(
            "ホストからストレージデバイス（LUN）が恒久的に失われた（PDL）と報告されました。"
            "パスが戻るのを待っても回復しません。"
            "まずデバイスの状態と、同じデバイスを使うほかのホストを確認してください。"
        ),
        level="critical",
        kind="occurrence",
        steps=(_step(
            "esx.problem.scsi.device.state.permanentloss",
            "esx.problem.psastor.device.state.permanentloss",
        ),),
        target=_HOST,
        within_minutes=5,
        collapse_seconds=300,
        subject="device",
        group_by="device_or_cluster",
    ),
)
