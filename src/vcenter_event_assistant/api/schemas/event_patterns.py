"""組み込みの障害パターンの一覧 API のスキーマ。"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from vcenter_event_assistant.services.event_patterns.definitions import PatternKind, PatternLevel, PatternSubject


class EventPatternStepRead(BaseModel):
    event_types: list[str]


class EventPatternRead(BaseModel):
    id: str
    title: str
    description: str
    level: PatternLevel
    kind: PatternKind
    steps: list[EventPatternStepRead]
    within_minutes: int
    min_count: int | None
    subject: PatternSubject | None = None


class DetectionRecordRead(BaseModel):
    """検知の記録の 1 回分（Issue #574 の PR B）。"""

    id: int
    pattern_id: str
    title: str = Field(description="パターンの題名。組み込みに無くなったパターンは pattern_id")
    level: PatternLevel | None = None
    unit_kind: Literal["entity", "cluster", "device"]
    subject_key: str = Field(description="entity はホストの moid、cluster はクラスタの moid、device は小文字のデバイス ID")
    device_id: str | None = Field(default=None, description="entity でデバイスが主語のパターンだけ。小文字")
    entity_type: str | None = None
    name: str = Field(description="今のインベントリの名前、無ければ記録した時点の名前、それも無ければ subject_key")
    first_utc: datetime
    last_utc: datetime
    event_count: int = Field(
        description=(
            "1 回分に数えたイベントの数（目安）。行が記録のジョブの読む範囲（窓の 4 時間前から）より前から続くときは"
            "少なく、並びの起点が入れ替わったときやまとまりからホストが外れたときは多く出ることがある"
        ),
    )
    host_count: int | None = Field(default=None, description="まとまりだけ。見たホストの数（500 台まで）")
    host_overflow: bool = Field(default=False, description="まとまりのホストが 500 台の上限に達した")


class DetectionHistoryPage(BaseModel):
    status: Literal["recorded", "not_recorded"] = Field(
        description="not_recorded は、記録のジョブを止めている・この vCenter の記録がまだ無い・ジョブが動いていない",
    )
    reason: Literal["disabled", "no_cursor", "stale"] | None = Field(
        default=None, description="not_recorded の理由（タイムラインの history の reason と同じ）。recorded なら None",
    )
    recorded_since: datetime | None = Field(
        default=None,
        description="回数を数えられる範囲の始まり（これより後に終わった検知はすべて記録した確かな下限と、"
        "保持期間の始まりの遅いほう）。"
        "これより前の行も返すが、間に読めなかった範囲がありうる",
    )
    window_days: int | None = Field(default=None, description="記録の保持期間（日）。0（消さない）なら None")
    items: list[DetectionRecordRead]
    next_cursor: str | None = None
