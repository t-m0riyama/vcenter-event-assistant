"""発火時の材料（Issue #577）を調査資料の出力に入れる書式（PR E2）。

タイムラインの出力（``incident_timeline_export``）とインシデントの出力（``incident_export``）が使う。報告書には
件数と時刻と状態だけを書き、材料の全体は JSON のファイル（``evidence_document``）に入れる。

報告書は「何も無かった」と読ませない: 節の ``not_collected``（理由）・``failed``・``transient``・``omitted``・
大きすぎた印・遅れ・0 件のときの観測の状態・上限で切ったこと・検知の記録の注記を文にする。今の状態と実行中の
タスクは、集めた時点（``as_of``）の値として、発火の時刻と並べて書く。

このモジュールは状態の表を読むモジュール（``services.alert_evidence`` など）を import しない
（``tests/test_storage_nfs_not_exported.py`` の守る側の入口）。節の名前は ``SECTION_LABELS`` に持ち、集める側の
``SECTIONS`` と同じことをテストで確かめる。材料は LLM・チャットには渡さない（PR E1b の決定）。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.datetime_utils import to_utc
from vcenter_event_assistant.db.models import AlertEvidenceCapture, IncidentTimelineManualSnapshot
from vcenter_event_assistant.services.investigation_export_format import CELL_LIMIT, code_span, format_time

#: 節の名前と報告書の見出し（集める側の ``alert_evidence.SECTIONS`` と同じ順）。
SECTION_LABELS = {
    "running_tasks": "実行中のタスク",
    "entity_states": "対象の今の状態",
    "state_changes": "対象の状態の変化",
    "storage": "マウントの状態",
    "impact": "影響範囲",
    "top_vms": "負荷の高い VM",
    "alarm_intervals": "アラームの区間",
    "detection_records": "検知の記録",
}
NOT_NOTHING = "何も無かったという意味ではありません"
_STATUS_TEXT = {
    "pending": f"集めています。この出力の時点で、材料はまだありません（{NOT_NOTHING}）。",
    "partial": "1 段目の材料を集めました。タイムライン（2 段目）はまだ集めています。",
    "complete": "材料とタイムラインを集めました。",
}


@dataclass(frozen=True)
class EvidenceSource:
    """材料の行 1 件と、そのスナップショットの期間。セッションの外（出力のスレッド）へ持ち出す値。"""

    snapshot_id: uuid.UUID
    capture_status: str
    capture_error: str | None
    fired_at: datetime
    deadline_at: datetime
    evidence_payload: dict[str, Any] | None
    requested_from: datetime | None
    from_time: datetime
    to_time: datetime
    # スナップショットの「アラートの根拠」（``trigger_evidence``）。
    trigger_evidence: dict[str, Any] | None = None


async def read_evidence_sources(
    session: AsyncSession, snapshot_ids: Iterable[uuid.UUID],
) -> dict[uuid.UUID, EvidenceSource]:
    """スナップショットの ID ごとの材料の行（行の無い ID は含めない）。"""
    ids = list(snapshot_ids)
    if not ids:
        return {}
    capture, snapshot = AlertEvidenceCapture, IncidentTimelineManualSnapshot
    rows = await session.execute(
        select(capture, snapshot.from_time, snapshot.to_time, snapshot.trigger_evidence)
        .join(snapshot, snapshot.id == capture.snapshot_id)
        .where(capture.snapshot_id.in_(ids))
    )
    return {
        row.snapshot_id: EvidenceSource(
            snapshot_id=row.snapshot_id, capture_status=row.capture_status, capture_error=row.capture_error,
            fired_at=row.fired_at, deadline_at=row.deadline_at,
            evidence_payload=row.evidence_payload if isinstance(row.evidence_payload, dict) else None,
            requested_from=row.requested_from, from_time=from_time, to_time=to_time,
            trigger_evidence=trigger if isinstance(trigger, dict) else None,
        )
        for row, from_time, to_time, trigger in rows.tuples()
    }


def _utc_text(value: datetime | None) -> str | None:
    return None if value is None else to_utc(value).isoformat().replace("+00:00", "Z")


def narrowed(source: EvidenceSource) -> bool | None:
    """2 段目で期間の始まりを狭めたか。求めた始まりが無い（PR E1b より前の行）なら None（分からない）。"""
    if source.requested_from is None:
        return None
    return to_utc(source.requested_from) != to_utc(source.from_time)


def evidence_document(source: EvidenceSource) -> dict[str, Any]:
    """ZIP に入れる材料の JSON（行の状態・期間と、``evidence_payload`` をそのまま）。"""
    return {
        "snapshot_id": str(source.snapshot_id),
        "capture_status": source.capture_status,
        "capture_error": source.capture_error,
        "fired_at": _utc_text(source.fired_at),
        "deadline_at": _utc_text(source.deadline_at),
        "requested_from": _utc_text(source.requested_from),
        "from_time": _utc_text(source.from_time),
        "to_time": _utc_text(source.to_time),
        "narrowed": narrowed(source),
        "evidence": source.evidence_payload,
    }


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def trigger_lines(trigger: Mapping[str, Any] | None, zone: ZoneInfo) -> list[str]:
    """「アラートの根拠」（``trigger_evidence``）。外から来た文字列は 200 文字でコードスパンに入れる。"""
    if not isinstance(trigger, Mapping):
        return ["記録がありません。"]

    def span(key: str) -> str:
        value = trigger.get(key)
        return code_span(None if value is None else str(value), limit=CELL_LIMIT, cell=True)

    rule_id = trigger.get("rule_id")
    return [
        f"- ルール: {span('rule_name')}（ID {rule_id if isinstance(rule_id, int) else '-'}）",
        f"- 対象の鍵: {span('context_key')}",
        f"- 状態: {span('state')}",
        f"- 発火の時刻: {format_time(_parse_time(trigger.get('fired_at_utc')), zone)}",
        f"- 詳細: {span('details')}",
    ]


def _recording_note(data: dict[str, Any], what: str) -> str:
    status = data.get("status")
    text = f"状態の収集: {code_span(str(status))}"
    return text if status == "ok" else f"{text}（ok ではないため、{what}とは限りません）"


def _cut(shown: int, total: int, *, newest: bool = False) -> str:
    text = f"{shown} 件（全 {total} 件{'、新しい順' if newest else ''}）"
    if total > shown:
        text += f"。上限で切ったため、{'古い ' if newest else 'ほかの '}{total - shown} 件は入れていません"
    return text


def _collected(name: str, section: dict[str, Any], zone: ZoneInfo) -> str:
    data = _dict(section.get("data"))
    as_of = f"集めた時点（{format_time(_parse_time(section.get('as_of')), zone)}）の値で"
    if name == "running_tasks":
        vcenter = _dict(data.get("vcenter"))
        status = vcenter.get("status")
        count = len(_list(data.get("items")))
        text = f"{as_of} {count} 件。vCenter のタスクの観測: {code_span(str(status))}"
        if status != "ready":
            text += "（観測が ready ではないため、0 件でもタスクが無かったとは限りません）"
        if vcenter.get("truncated"):
            text += f"。上限で切りました（ほかに {_int(vcenter.get('dropped_count'))} 件）"
        return text
    if name == "entity_states":
        return (
            f"{as_of} {len(_list(data.get('items')))} 項目。"
            + _recording_note(data, "項目が無くても状態が無い")
        )
    if name == "state_changes":
        text = _cut(len(_list(data.get("items"))), _int(data.get("total")), newest=True)
        return text if data.get("status") == "ok" else f"{text}。{_recording_note(data, '変化が無かった')}"
    if name == "storage":
        mounts = _dict(data.get("mounts"))
        text = (
            f"マウント {len(_list(mounts.get('mounts')))} 件（全 {_int(mounts.get('mounts_total'))} 件）、"
            f"変化 {len(_list(mounts.get('changes')))} 件（全 {_int(mounts.get('changes_total'))} 件、新しい順）"
        )
        return text if mounts.get("status") == "ok" else f"{text}。{_recording_note(mounts, 'マウントが無い')}"
    if name == "impact":
        total = sum(_int(_dict(group).get("total")) for group in _list(data.get("groups")))
        return f"関係のある対象 {total} 件（記録の状態: {code_span(str(data.get('status')))}）"
    if name == "top_vms":
        metrics = _list(data.get("metrics"))
        vms = sum(len(_list(_dict(metric).get("vms"))) for metric in metrics)
        return f"指標 {len(metrics)} 個、VM {vms} 件"
    if name == "alarm_intervals":
        text = _cut(len(_list(data.get("items"))), _int(data.get("total")))
        statuses = sorted({str(_dict(o).get("status")) for o in _list(data.get("observations"))} - {"ready"})
        if statuses:
            text += (
                f"。観測の状態: {code_span(', '.join(statuses))}"
                "（ready ではないため、0 件でも区間が無かったとは限りません）"
            )
        return text
    # detection_records
    recording = _dict(data.get("recording"))
    text = _cut(len(_list(data.get("records"))), _int(data.get("total")))
    if recording.get("recording") is not True:
        text += f"。記録の状態: {code_span(str(recording.get('reason')))}"
    note = data.get("note")
    return f"{text}。{note}" if isinstance(note, str) else text


def _section_line(name: str, section: object, zone: ZoneInfo) -> str:
    label = SECTION_LABELS[name]
    if not isinstance(section, dict):
        return f"- {label}: 記録がありません（{NOT_NOTHING}）。"
    status = section.get("status")
    reason = section.get("reason")
    reason_span = code_span(reason if isinstance(reason, str) else None)
    if status == "collected":
        return f"- {label}: {_collected(name, section, zone)}"
    if status == "not_collected":
        return f"- {label}: 集めていません。理由: {reason_span}"
    if status == "failed":
        tail = "（一時的な DB の失敗のまま、ほかの節で進めました）" if section.get("transient") else ""
        return f"- {label}: 集める処理が失敗しました。理由: {reason_span}{tail}"
    return f"- {label}: 状態が分かりません（{code_span(str(status))}）。"


def _has_material(payload: dict[str, Any] | None) -> bool:
    return isinstance(payload, dict) and any(
        _dict(payload.get(name)).get("status") == "collected" for name in SECTION_LABELS
    )


def _period_lines(source: EvidenceSource, zone: ZoneInfo) -> list[str]:
    to_text = format_time(source.to_time, zone)
    collected = f"{format_time(source.from_time, zone)} ～ {to_text}"
    state = narrowed(source)
    if state is None:
        return [f"- 期間: {collected}（求めた期間の始まりが記録されていないため、狭めたかは分かりません）"]
    if not state:
        return [f"- 期間: {collected}（求めた期間のとおり）"]
    assert source.requested_from is not None
    return [
        f"- 求めた期間: {format_time(source.requested_from, zone)} ～ {to_text}",
        f"- 集めた期間: {collected}（行数の上限のため、始まりを狭めました。求めた期間の全部は見ていません）",
    ]


def evidence_lines(source: EvidenceSource, zone: ZoneInfo) -> list[str]:
    """報告書の「発火時の材料」の行（見出しは呼び出し側）。"""
    payload = source.evidence_payload
    status = source.capture_status
    error = code_span(source.capture_error)
    material = _has_material(payload)
    if status in _STATUS_TEXT:
        state = _STATUS_TEXT[status]
    elif status == "skipped":
        state = f"集めていません。理由: {error}（{NOT_NOTHING}）。"
    elif status == "failed":
        state = f"集めきれませんでした（失敗）。理由: {error}。" + (
            "集めた部分の材料を、下の節に書きます。" if material else f"この行に材料はありません（{NOT_NOTHING}）。"
        )
    else:
        state = f"状態が分かりません（{code_span(status)}）。"
    lines = [f"- 材料の状態: {state}", f"- 発火の時刻: {format_time(source.fired_at, zone)}"]
    if isinstance(payload, dict) and payload.get("captured_at") is not None:
        captured = f"- 材料を集めた時刻: {format_time(_parse_time(payload.get('captured_at')), zone)}"
        late = _dict(payload.get("late"))
        if late:
            captured += f"（発火の {_int(late.get('delay_seconds'))} 秒後。予定より遅れて集めました）"
        lines.append(captured)
    lines.extend(_period_lines(source, zone))
    if status in ("pending", "skipped") or (status == "failed" and not material and payload is None):
        return lines
    if payload is None:
        lines.append(f"- 材料は残っていません（保持期間を過ぎて消したか、集められなかったため。{NOT_NOTHING}）。")
        return lines
    if payload.get("too_large"):
        lines.append(f"- 材料が大きさの上限（8 MiB）を超えたため、保存していません（{NOT_NOTHING}）。")
        return lines
    omitted = [SECTION_LABELS.get(str(name), str(name)) for name in _list(payload.get("omitted"))]
    if omitted:
        lines.append(f"- 大きさの上限（8 MiB）のため外した節: {'、'.join(omitted)}")
    lines.extend(_section_line(name, payload.get(name), zone) for name in SECTION_LABELS)
    return lines
