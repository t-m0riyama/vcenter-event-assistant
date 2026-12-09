"""障害パターンの通知の「通知済みのメンバー」（Issue #573 の PR F2）。

正本は ``docs/plans/2026-12-09-detection-grouping.md`` の 4.2 の「引き継ぎの規則」。

- ``AlertState.notified_members`` は、通知した時点のメンバー（ホストの moid → その検知の ``last_utc``）。
  通知したときだけ書き直す。クールダウン中の吸収では書かない。
- あるホストのある時刻までの検知が、ある状態で「済んでいる」とは、状態の記録にそのホストがあり、検知の
  ``last_utc`` が ``max(記録の last_utc, 状態の fired_at)`` 以下のこと。``fired_at`` を含めるのは、クールダウン中に
  伸びた分を ``fired_at`` に吸収する今の規則（同じホストの延長は、クールダウンの後でも新しい出来事と数えない）を、
  ホストの鍵のルールで変えないため。記録に無いホスト（遅れて届いた別のホスト・吸収されたホスト）は済んでいない。
- 記録の無い古い状態（列を足す前に発火したもの）は、鍵の真ん中がホストの moid ならそのホスト 1 台を記録とみなし、
  それ以外（``@…``）は記録なしとみなす（通知し直す側に倒す）。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime

from vcenter_event_assistant.db.models import AlertState
from vcenter_event_assistant.services.alerting.alert_eval_common import (
    as_utc,
    is_reserved_moid,
    parse_event_pattern_context_key,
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


def notified_member_count(state: AlertState) -> int:
    """最後に通知した時点の相異なるホストの数（記録の無い古い状態は上の規則でみなす）。

    発火中の行・インシデントの写しに台数を付ける案（計画書の PR F の項、F1 の決定 2 の (b)）のために置く。
    """
    return len(recorded_members(state))


def covered_until(state: AlertState) -> dict[str, datetime]:
    """ホストごとに、この状態で済んでいる検知の ``last_utc`` の上限。"""
    fired_at = as_utc(state.fired_at)
    return {moid: max(at, fired_at) for moid, at in recorded_members(state).items()}


def uncovered(members: Mapping[str, datetime], *coverages: Mapping[str, datetime]) -> list[str]:
    """どの状態でも済んでいないメンバー（ホストの moid の順）。"""
    return sorted(
        moid for moid, last in members.items()
        if not any(moid in coverage and last <= coverage[moid] for coverage in coverages)
    )
