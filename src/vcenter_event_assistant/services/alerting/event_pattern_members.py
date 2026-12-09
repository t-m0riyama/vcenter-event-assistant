"""障害パターンの通知の「通知済みのメンバー」（Issue #573 の PR F2）。

正本は ``docs/plans/2026-12-09-detection-grouping.md`` の 6 章の PR F の項の F2 の決定 3・4。

- ``AlertState.notified_members`` は、通知した時点のメンバー（ホストの moid → その検知の ``last_utc``）。
  通知したとき・引き継いだときに書き直す。共通の対象の鍵（``@…``）では、クールダウン中に吸収したときも、吸収した
  延長を記録に入れる（吸収するのは、延長のホストがすべてどれかの記録にいるときだけ）。
- 検知がある状態で「済んでいる」とは、状態の範囲にその検知のホストがあり、検知の ``last_utc`` が範囲の時刻以下のこと。
  - 自分の鍵がホストの鍵なら、範囲は ``max(記録の時刻, fired_at)``（クールダウン中に吸収した延長を ``fired_at`` に
    入れる今の規則を、ホストの鍵で変えないため）。共通の対象の鍵なら、記録の時刻だけ（``fired_at`` はほかの
    ホストの時刻を含む最大なので、ホストごとの範囲に使わない）。
  - 別の鍵から借りる範囲は、記録の時刻だけ。
  - ``@device/{ID}`` の鍵の範囲は、同じデバイス（検知のデバイス ID を小文字にしたもの）の検知にだけ当てる。
- 記録の無い古い状態（列を足す前に発火したもの）は、鍵の真ん中がホストの moid ならそのホスト 1 台を ``fired_at``
  まで記録とみなし、それ以外（``@…``）は記録なしとみなす（通知し直す側に倒す）。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime

from vcenter_event_assistant.db.models import AlertState
from vcenter_event_assistant.services.alerting.alert_eval_common import (
    as_utc,
    is_reserved_moid,
    parse_event_pattern_context_key,
    parse_event_pattern_scope,
)
from vcenter_event_assistant.services.event_patterns.detection import PatternDetection

type Members = dict[str, datetime]


def members_of(detections: Iterable[PatternDetection]) -> Members:
    """ホストごとの最も新しい ``last_utc``。"""
    members: Members = {}
    for detection in detections:
        last = detection.last_utc
        if detection.entity_moid not in members or members[detection.entity_moid] < last:
            members[detection.entity_moid] = last
    return members


def encode_members(members: Mapping[str, datetime]) -> dict[str, str]:
    return {moid: as_utc(at).isoformat() for moid, at in sorted(members.items())}


def recorded_members(state: AlertState) -> Members:
    """状態の記録。記録の無い古い状態は、鍵の真ん中がホストの moid ならそのホストを ``fired_at`` まで。"""
    raw = state.notified_members
    if isinstance(raw, dict):
        members: Members = {}
        for moid, value in raw.items():
            try:
                members[moid] = as_utc(datetime.fromisoformat(value))
            except (TypeError, ValueError):
                continue
        return members
    parsed = parse_event_pattern_context_key(state.context_key)
    if parsed is None or is_reserved_moid(parsed[1]):
        return {}
    return {parsed[1]: as_utc(state.fired_at)}


def detection_device(detection: PatternDetection) -> str | None:
    """検知のデバイス ID（小文字）。PDL は検知のデバイス、APD はまとめるときに使う本文のデバイス。"""
    device = detection.device_id if detection.device_id is not None else detection.group_device_id
    return device.lower() if device is not None else None


@dataclass(frozen=True, slots=True)
class Coverage:
    """ある状態で済んでいる範囲（ホストごとの時刻と、``@device`` の鍵ならそのデバイス）。"""

    until: Mapping[str, datetime] = field(default_factory=dict)
    device: str | None = None

    def knows(self, detection: PatternDetection) -> bool:
        """検知のホスト（とデバイス）を、この状態が記録しているか（時刻は問わない）。"""
        return detection.entity_moid in self.until and (
            self.device is None or detection_device(detection) == self.device
        )

    def covers(self, detection: PatternDetection) -> bool:
        return self.knows(detection) and detection.last_utc <= self.until[detection.entity_moid]


def _scope_device(state: AlertState) -> str | None:
    parsed = parse_event_pattern_context_key(state.context_key)
    scope = parse_event_pattern_scope(parsed[1]) if parsed is not None else None
    return scope.value.lower() if scope is not None and scope.kind == "device" else None


def is_scope_state(state: AlertState) -> bool:
    parsed = parse_event_pattern_context_key(state.context_key)
    return parsed is not None and is_reserved_moid(parsed[1])


def is_known(state: AlertState) -> bool:
    """記録の単位を「知っている」とみなす状態か（R1）。発火中か、入れ替わりで閉じた印（R5）のある状態。"""
    return state.state == "firing" or state.handed_over_at is not None


def own_coverage(state: AlertState) -> Coverage:
    """自分の鍵の範囲。ホストの鍵は ``fired_at`` まで広げ、共通の対象の鍵は記録の時刻だけ。"""
    record = recorded_members(state)
    if is_scope_state(state):
        return Coverage(record, _scope_device(state))
    fired_at = as_utc(state.fired_at)
    return Coverage({moid: max(at, fired_at) for moid, at in record.items()})


def borrowed_coverage(state: AlertState) -> Coverage:
    """別の鍵から借りる範囲。記録の時刻だけ。"""
    return Coverage(recorded_members(state), _scope_device(state))


def extend_record(state: AlertState, members: Mapping[str, datetime]) -> None:
    """クールダウン中に吸収した延長を記録に入れる（発火中の鍵で、R4 の済んだ検知のメンバーも）。

    呼ぶのは、延長の単位がすべてどれかの記録にいるときだけ（知らない単位は吸収せずに通知する）。ホストの鍵も
    入れる（自分では ``fired_at`` で済ませるが、ほかの鍵は記録しか借りないので、ルールを切り替えて鍵が変わった
    ときに、吸収した延長を送り直さないため）。
    """
    record = recorded_members(state)
    for moid, at in members.items():
        record[moid] = max(at, record.get(moid, at))
    state.notified_members = encode_members(record)
