"""記録の始まり（確かな下限）の不変条件を、設定・回の並び・削除のジョブの組み合わせで確かめる（PR #668）。

不変条件: 記録している（``recording``）と告げた vCenter で、告げた下限（``recorded_since``）より後に終わった検知は、
元のイベントから作れるものがすべて記録されている。答えは、入れたイベントを全部、削除の済んだ後に別の vCenter へ
入れ直して一度に読んだ検知（削除で消えたイベントも含む）。読む DB からは答えを作らない（消えた分が見えないため）。

表の各行は、これまでの指摘（穴の後の窓、最初の回の省略、記録の保持期間の延長、イベントの保持期間より長い窓、
イベントの保持期間の延長）のどれかを元に戻すと落ちるように選んである。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

import pytest
from sqlalchemy import select
from vcenter_event_assistant_plugin_api.validation import PLUGIN_ID_PATTERN

from tests.services.test_event_pattern_history import FLAPPING, _at, _flap, _record, _vc
from vcenter_event_assistant.auth.timeutil import as_utc
from vcenter_event_assistant.db.models import EventPatternDetectionRecord
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.event_patterns import history, query
from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS
from vcenter_event_assistant.services.event_patterns.query import query_event_patterns
from vcenter_event_assistant.services.event_patterns.record_bound import EVENT_PURGE_KIND, events_kept_from
from vcenter_event_assistant.services.ingestion import purge_old_detection_records, purge_old_events
from vcenter_event_assistant.settings import get_settings

DAY = 24 * 60
_LIMIT = query.PATTERN_ROW_LIMIT

# 既定の設定（各行で上書きする）。イベントの保持期間は長くし、行が狙う穴だけを作る。
_BASE = {"detection_record_window_minutes": 120, "event_retention_days": 30, "detection_record_retention_days": 90}


@dataclass
class _World:
    vid: object
    settings: dict = field(default_factory=lambda: dict(_BASE))
    log: list[tuple[str, tuple[float, ...]]] = field(default_factory=list)
    checked: int = 0

    async def flap(self, moid: str, *minutes: float) -> None:
        self.log.append((moid, minutes))
        await _flap(self.vid, moid, *minutes)

    async def unrecorded(self, since: datetime, end_minute: float, monkeypatch) -> list[tuple]:
        """告げた下限より後に終わった答えの検知のうち、重なる記録の行が無いもの。"""
        twin = await _vc(f"answer-{uuid.uuid4()}")
        for moid, minutes in self.log:
            await _flap(twin, moid, *minutes)
        limit = query.PATTERN_ROW_LIMIT
        monkeypatch.setattr(query, "PATTERN_ROW_LIMIT", _LIMIT)
        try:
            async with session_scope() as session:
                result = await query_event_patterns(
                    session, _at(-30 * DAY), _at(end_minute), vcenter_id=twin, entity_moid=None,
                    patterns=BUILTIN_PATTERNS,
                )
                answer, omitted = result.detections, result.omitted
        finally:
            monkeypatch.setattr(query, "PATTERN_ROW_LIMIT", limit)
        assert omitted == []
        async with session_scope() as session:
            rows = (await session.scalars(select(EventPatternDetectionRecord).where(
                EventPatternDetectionRecord.vcenter_id == self.vid,
                EventPatternDetectionRecord.unit_kind == "entity",
                EventPatternDetectionRecord.pattern_id == FLAPPING,
            ))).all()
        spans = [(r.subject_key, as_utc(r.first_utc), as_utc(r.last_utc)) for r in rows]
        return [
            (d.entity_moid, d.first_utc, d.last_utc) for d in answer
            if d.pattern.id == FLAPPING and d.last_utc >= since and not any(
                s == d.entity_moid and first <= d.last_utc and d.first_utc <= last for s, first, last in spans
            )
        ]

    async def check(self, now_minute: float, monkeypatch) -> None:
        settings = get_settings().model_copy(update=self.settings)
        async with session_scope() as session:
            state = (await history.pattern_recording_states(
                session, [self.vid], {p.id: p for p in BUILTIN_PATTERNS}, settings=settings, now=_at(now_minute),
            ))[self.vid, FLAPPING]
        if not state.recording:
            return
        assert state.recorded_since is not None
        missing = await self.unrecorded(state.recorded_since, now_minute, monkeypatch)
        assert missing == [], (now_minute, state.recorded_since, missing)
        self.checked += 1


async def _play(steps: list[tuple], monkeypatch) -> _World:
    world = _World(await _vc())
    for step in steps:
        match step:
            case ("flap", moid, *minutes):
                await world.flap(moid, *minutes)
            case ("set", changes):
                world.settings.update(changes)
            case ("limit", limit):
                monkeypatch.setattr(query, "PATTERN_ROW_LIMIT", limit)
            case ("run", minute):
                await _record(world.vid, minute, **world.settings)
                await world.check(minute, monkeypatch)
            case ("purge_events", minute):
                settings = get_settings().model_copy(update=world.settings)
                async with session_scope() as session:
                    await purge_old_events(session, settings=settings, now=_at(minute))
            case ("purge_records", minute):
                settings = get_settings().model_copy(update=world.settings)
                async with session_scope() as session:
                    await purge_old_detection_records(session, settings=settings, now=_at(minute))
            case _:
                raise AssertionError(step)
    return world


# 1 日 = 1440 分。T = 締め切り（イベントの削除の時刻 − 保持期間）。
_TABLE: dict[str, list[tuple]] = {
    # 指摘 4（今回）: 窓 7 日・イベントの保持期間 1 日で、最初の回が消えたイベントの期間を告げない。
    "first run, window longer than the event retention": [
        ("set", {"detection_record_window_minutes": 7 * DAY, "event_retention_days": 1}),
        ("flap", "host-1", DAY, DAY + 1, DAY + 2),
        ("flap", "host-2", 2.5 * DAY, 2.5 * DAY + 1, 2.5 * DAY + 2),
        ("purge_events", 3 * DAY),
        ("run", 3 * DAY),
    ],
    # 締め切りの直後に終わる検知は、締め切りより前の手順が消えて作れない（問い合わせは窓の前を幅だけ読む）。
    "first run, a detection ending just after the event cutoff": [
        ("set", {"detection_record_window_minutes": 7 * DAY, "event_retention_days": 1}),
        ("flap", "host-1", 2 * DAY - 30, 2 * DAY - 20, 2 * DAY + 5),
        ("purge_events", 3 * DAY),
        ("run", 3 * DAY),
    ],
    # 指摘 4: 保持期間の穴から立て直す回も同じ。
    "hole rebuild, window longer than the event retention": [
        ("run", 0),
        ("flap", "host-1", DAY, DAY + 1, DAY + 2),
        ("set", {"detection_record_window_minutes": 7 * DAY, "event_retention_days": 1}),
        ("purge_events", 3 * DAY),
        ("run", 3 * DAY),
    ],
    # 止めて（間隔 0）消えた後に再開する。いつもの窓。
    "stop, event purge, resume": [
        ("set", {"event_retention_days": 1}),
        ("run", 0),
        ("flap", "host-1", DAY, DAY + 1, DAY + 2),
        ("purge_events", 3 * DAY),
        ("flap", "host-2", 3 * DAY - 10, 3 * DAY - 9, 3 * DAY - 8),
        ("run", 3 * DAY),
    ],
    # イベントの保持期間を、削除の後に延ばしてから再開する（記録の保持期間と同じ形の穴）。
    "event retention extended after a purge": [
        ("set", {"event_retention_days": 1}),
        ("run", 0),
        ("flap", "host-1", 0.5 * DAY, 0.5 * DAY + 1, 0.5 * DAY + 2),
        ("flap", "host-2", 2.5 * DAY, 2.5 * DAY + 1, 2.5 * DAY + 2),
        ("purge_events", 3 * DAY),
        ("set", {"event_retention_days": 30}),
        ("run", 3 * DAY),
    ],
    # 指摘 3: 記録の保持期間を、削除の後に延ばす（7 日 → 90 日）・0 にする。
    "record retention extended after a purge": [
        ("flap", "host-1", 0, 1, 2),
        ("run", 30),
        ("set", {"detection_record_retention_days": 7}),
        ("purge_records", 10 * DAY),
        ("set", {"detection_record_retention_days": 90}),
        ("flap", "host-1", 10 * DAY - 20, 10 * DAY - 19, 10 * DAY - 18),
        ("run", 10 * DAY),
    ],
    "record retention set to 0 after a purge": [
        ("flap", "host-1", 0, 1, 2),
        ("run", 30),
        ("set", {"detection_record_retention_days": 7}),
        ("purge_records", 10 * DAY),
        ("set", {"detection_record_retention_days": 0}),
        ("flap", "host-1", 10 * DAY - 20, 10 * DAY - 19, 10 * DAY - 18),
        ("run", 10 * DAY),
    ],
    # 指摘 2: 最初の回で窓を行数の上限で省く。
    "first run over the row limit": [
        ("limit", 3),
        ("flap", "host-1", 40, 41, 42, 43),
        ("run", 60),
    ],
    # 指摘 1: 窓を省いた回の後、省いた検知が窓の外に出てから次の回が流れる。
    "window omitted, then a run outside the window": [
        ("limit", 3),
        ("run", 0),
        ("flap", "host-1", 40, 41, 42, 43),
        ("run", 60),
        ("flap", "host-1", 270, 271, 272),
        ("run", 300),
    ],
    # 記録の始まりを後ろへ戻さない: 削除が進めた後、窓の長い回が遅れた範囲を省き（穴）、記録の保持期間は延ばしてある。
    "hole after a record purge with a window longer than the record retention": [
        ("set", {"detection_record_window_minutes": 3 * DAY, "detection_record_retention_days": 1}),
        ("limit", 3),
        ("run", 0),
        ("flap", "host-1", 8 * DAY, 8 * DAY + 1, 8 * DAY + 2),
        ("run", 8 * DAY + 10),
        ("purge_records", 10 * DAY),
        ("flap", "host-2", 7 * DAY, 7 * DAY + 1, 7 * DAY + 2, 7 * DAY + 3),
        ("set", {"detection_record_retention_days": 90}),
        ("run", 10 * DAY + 30),
    ],
    # 窓を狭くしても、前の回より新しい ID のイベントは遅れて届いた範囲として読む。
    "window narrowed": [
        ("run", 0),
        ("flap", "host-1", 100, 101, 102),
        ("set", {"detection_record_window_minutes": 30}),
        ("run", 200),
    ],
}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", list(_TABLE))
async def test_no_unrecorded_detection_after_the_claimed_start(name, monkeypatch):
    world = await _play(_TABLE[name], monkeypatch)
    assert world.checked > 0


async def _kept_from(vid, now_minute: float, **overrides) -> datetime:
    settings = get_settings().model_copy(update=overrides)
    async with session_scope() as session:
        return await events_kept_from(session, vid, settings=settings, now=_at(now_minute))


async def _purge_events(now_minute: float, days: int) -> None:
    settings = get_settings().model_copy(update={"event_retention_days": days})
    async with session_scope() as session:
        await purge_old_events(session, settings=settings, now=_at(now_minute))


@pytest.mark.asyncio
async def test_event_purge_remembers_its_cutoff_for_every_vcenter_and_never_moves_it_back():
    """保持期間を後から延ばしても、消した期間はイベントの残っている始まりに含めない。"""
    first, second = await _vc("a"), await _vc("b")
    await _purge_events(10 * DAY, 1)
    assert await _kept_from(first, 10 * DAY, event_retention_days=30) == _at(9 * DAY)
    assert await _kept_from(second, 10 * DAY, event_retention_days=30) == _at(9 * DAY)
    # 延ばした後の削除の締め切りは前に戻るが、残す値は変えない。
    await _purge_events(11 * DAY, 30)
    assert await _kept_from(first, 11 * DAY, event_retention_days=30) == _at(9 * DAY)
    # 設定の保持期間の始まりのほうが遅ければ、そちら。
    assert await _kept_from(first, 11 * DAY, event_retention_days=1) == _at(10 * DAY)
    # 後から足した vCenter には、次の削除から残す（それまでにその vCenter のイベントは消えていない）。
    third = await _vc("c")
    assert await _kept_from(third, 11 * DAY, event_retention_days=30) == _at(-19 * DAY)
    await _purge_events(12 * DAY, 1)
    assert await _kept_from(third, 12 * DAY, event_retention_days=30) == _at(11 * DAY)


def test_the_purge_state_kind_cannot_be_a_plugin_id():
    """``ingestion_state`` の種類はプラグインの ID と同じ列。プラグインの ID に使えない名前にする。"""
    assert PLUGIN_ID_PATTERN.fullmatch(EVENT_PURGE_KIND) is None
    assert len(EVENT_PURGE_KIND) <= 64
