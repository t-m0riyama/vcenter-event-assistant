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

from sqlalchemy import null, select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.datetime_utils import to_utc
from vcenter_event_assistant.db.models import AlertEvidenceCapture, IncidentTimelineManualSnapshot
from vcenter_event_assistant.services.investigation_export_format import CELL_LIMIT, code_span, format_time
from vcenter_event_assistant.services.snapshot_links import snapshot_linkable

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
#: 集める側の ``alert_evidence.SCHEMA_VERSION``・``ROW_LIMIT_FAILED`` と同じ値（import しないため写す。テストで同じことを確かめる）。
SCHEMA_VERSION = 1
ROW_LIMIT_FAILED = "失敗: タイムラインの行数の上限のため、期間を狭めても集められませんでした。"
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
    # スナップショットにタイムラインの結果（``result_payload``）が残っているか。
    has_result: bool = False


async def read_evidence_sources(
    session: AsyncSession, snapshot_ids: Iterable[uuid.UUID], *, with_payload: bool = True,
) -> dict[uuid.UUID, EvidenceSource]:
    """スナップショットの ID ごとの材料の行（行の無い ID は含めない）。

    ``with_payload`` が偽なら材料（``evidence_payload``）を読まない（``evidence_payload`` は None。インシデントの出力は
    行ごとに ``read_evidence_payload`` で読み、全件の材料を同時に持たない）。タイムラインの結果も読まず、残っているかだけ
    を DB で判定する。
    """
    ids = list(snapshot_ids)
    if not ids:
        return {}
    capture, snapshot = AlertEvidenceCapture, IncidentTimelineManualSnapshot
    columns = [
        capture.snapshot_id, capture.capture_status, capture.capture_error, capture.fired_at, capture.deadline_at,
        capture.requested_from, snapshot.from_time, snapshot.to_time, snapshot.trigger_evidence,
        snapshot.result_payload.is_not(None),
    ]
    rows = await session.execute(
        select(*columns, capture.evidence_payload if with_payload else null())
        .join(snapshot, snapshot.id == capture.snapshot_id)
        .where(capture.snapshot_id.in_(ids))
    )
    return {
        sid: EvidenceSource(
            snapshot_id=sid, capture_status=status, capture_error=error, fired_at=fired_at, deadline_at=deadline_at,
            evidence_payload=payload if isinstance(payload, dict) else None, requested_from=requested_from,
            from_time=from_time, to_time=to_time, trigger_evidence=trigger if isinstance(trigger, dict) else None,
            has_result=bool(has_result),
        )
        for (
            sid, status, error, fired_at, deadline_at, requested_from, from_time, to_time, trigger, has_result, payload,
        ) in rows.tuples()
    }


async def read_evidence_payload(session: AsyncSession, snapshot_id: uuid.UUID) -> dict[str, Any] | None:
    """材料の行 1 件の材料（``evidence_payload``）。"""
    payload = await session.scalar(
        select(AlertEvidenceCapture.evidence_payload).where(AlertEvidenceCapture.snapshot_id == snapshot_id)
    )
    return payload if isinstance(payload, dict) else None


async def read_triggers_without_capture(
    session: AsyncSession, snapshot_ids: Iterable[uuid.UUID],
) -> dict[uuid.UUID, dict[str, Any]]:
    """材料の行の無いスナップショットのうち、アラートの根拠（``trigger_evidence``）があるものの根拠。

    材料を保存しない設定のルールの発火や、材料の機能より前の自動のスナップショット。
    """
    ids = list(snapshot_ids)
    if not ids:
        return {}
    snapshot, capture = IncidentTimelineManualSnapshot, AlertEvidenceCapture
    has_capture = select(capture.id).where(capture.snapshot_id == snapshot.id).exists()
    rows = await session.execute(
        select(snapshot.id, snapshot.trigger_evidence).where(
            snapshot.id.in_(ids), snapshot.trigger_evidence.is_not(None), ~has_capture,
        )
    )
    return {sid: trigger for sid, trigger in rows.tuples() if isinstance(trigger, dict)}


@dataclass(frozen=True)
class CaptureState:
    """材料の行の状態だけ（材料そのものは読まない）。通知履歴とスナップショットの一覧の行に添える（PR F2a）。"""

    snapshot_id: uuid.UUID
    alert_history_id: int | None
    capture_status: str
    capture_error: str | None
    # 材料の行（``evidence_payload``）が残っているか。大きすぎた印や、どの節も集めていない行でも真なので、
    # 「材料がある」の意味では使わない（それは材料を読む API の ``has_material``）。
    evidence_saved: bool
    # スナップショットにタイムラインの結果が残っているか（紐付けられるかの判定に使う）。
    has_result: bool

    @property
    def linkable(self) -> bool:
        """インシデントに紐付けられるか（紐付けと同じ ``snapshot_linkable``）。"""
        return snapshot_linkable(
            has_result=self.has_result, capture_status=self.capture_status, evidence_saved=self.evidence_saved,
        )


async def read_capture_states(
    session: AsyncSession, *, snapshot_ids: Iterable[uuid.UUID] = (), history_ids: Iterable[int] = (),
) -> list[CaptureState]:
    """スナップショットの ID か通知履歴の ID で引いた材料の行の状態。1 ページの ID で 1 本の問い合わせ。

    材料とタイムラインの結果は読まず、残っているかだけを SQL の ``IS NOT NULL`` で見る。
    """
    sids, hids = list(snapshot_ids), list(history_ids)
    if not sids and not hids:
        return []
    capture, snapshot = AlertEvidenceCapture, IncidentTimelineManualSnapshot
    condition = capture.snapshot_id.in_(sids) if sids else capture.alert_history_id.in_(hids)
    rows = await session.execute(
        select(
            capture.snapshot_id, capture.alert_history_id, capture.capture_status, capture.capture_error,
            capture.evidence_payload.is_not(None), snapshot.result_payload.is_not(None),
        )
        .join(snapshot, snapshot.id == capture.snapshot_id)
        .where(condition)
    )
    return [
        CaptureState(sid, history_id, status, error, bool(saved), bool(has_result))
        for sid, history_id, status, error, saved, has_result in rows.tuples()
    ]


#: 画面の材料の行で、材料の全体の置き場所として書く名前（報告書では ZIP の中のファイルの名前）。
SCREEN_DOCUMENT = "調査資料の出力（ZIP）"
#: 画面が表で見せる節（今の値しか残らない 2 つ。計画書 4.8 の「発火時の状態」）。
SCREEN_SECTIONS = ("running_tasks", "entity_states")


def evidence_view(source: EvidenceSource, zone: ZoneInfo) -> dict[str, Any]:
    """画面に返す材料（PR F2a）。行は報告書と同じ書式で作り、表にする 2 つの節だけを値で返す。

    形式の版を知らない材料は、節を返さない（読み違えないため。行がそう書く）。
    """
    payload = source.evidence_payload
    data = payload if isinstance(payload, dict) and payload.get("schema_version") == SCHEMA_VERSION else {}
    sections = {name: _dict(data.get(name)) or None for name in SCREEN_SECTIONS}
    captured = _parse_time(data.get("captured_at"))
    return {
        "snapshot_id": str(source.snapshot_id),
        "capture_status": source.capture_status,
        "capture_error": source.capture_error,
        "fired_at": _utc_text(source.fired_at),
        "captured_at": _utc_text(captured),
        "timeline_collected": timeline_collected(source),
        "narrowed": narrowed(source),
        "has_result": source.has_result,
        "has_material": _has_material(payload),
        "lines": evidence_lines(source, zone, document=SCREEN_DOCUMENT),
        **sections,
    }


def _utc_text(value: datetime | None) -> str | None:
    return None if value is None else to_utc(value).isoformat().replace("+00:00", "Z")


def timeline_collected(source: EvidenceSource) -> bool:
    """2 段目（タイムライン）を集め終えたか。``requested_from`` は 2 段目を終えたときだけ書かれる。"""
    return source.capture_status == "complete"


def narrowed(source: EvidenceSource) -> bool | None:
    """2 段目で期間の始まりを狭めたか。2 段目を終えていない行と、求めた始まりが無い完了の行（PR E1b より前）は
    None（狭めたかを言えない）。"""
    if not timeline_collected(source) or source.requested_from is None:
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
        # 2 段目を終えていない行は false（期間はまだ 1 段目のもの）で、narrowed は null。終えた行で null なら、
        # 狭めたかが分からない（PR E1b より前の行）。
        "timeline_collected": timeline_collected(source),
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
    """「アラートの根拠」（``trigger_evidence``）。外から来た文字列は 200 文字でコードスパンに入れる。

    対象を列に持つ通知（Issue #576）の根拠は表記と条件を持つので、UUID を含む鍵の代わりに出す（上限で条件が
    切れないよう、分けて切る）。
    """
    if not isinstance(trigger, Mapping):
        return ["記録がありません。"]

    def span(key: str) -> str:
        value = trigger.get(key)
        return code_span(None if value is None else str(value), limit=CELL_LIMIT, cell=True)

    target = " / ".join(span(key) for key in ("target_label", "condition") if trigger.get(key))
    rule_id = trigger.get("rule_id")
    return [
        f"- ルール: {span('rule_name')}（ID {rule_id if isinstance(rule_id, int) else '-'}）",
        f"- 対象の鍵: {target or span('context_key')}",
        f"- 状態: {span('state')}",
        f"- 発火の時刻: {format_time(_parse_time(trigger.get('fired_at_utc')), zone)}",
        f"- 詳細: {span('details')}",
    ]


def _since(value: object, zone: ZoneInfo) -> str:
    """記録の始まりから数えたことの但し書き（「初めての検知」と読ませない）。"""
    since = _parse_time(value)
    if since is None:
        return "記録を始めた時刻が残っていないため、いつからの数かは分かりません"
    return f"記録を始めた {format_time(since, zone)} からの数です（それより前は数えていません）"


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
        status = data.get("status")
        text = f"関係のある対象 {total} 件（記録の状態: {code_span(str(status))}）"
        if status != "ok":
            text += "。ok ではないため、0 件でも関係のある対象が無いとは限りません"
        return text
    if name == "top_vms":
        metrics = _list(data.get("metrics"))
        vms = sum(len(_list(_dict(metric).get("vms"))) for metric in metrics)
        peaks = len(_list(data.get("host_peaks")))
        text = f"指標 {len(metrics)} 個、VM {vms} 件。ホストの指標の観測: {peaks} 個"
        if vms == 0:
            text += "（期間に 0 より大きい VM の指標の値が無いため、0 件でも負荷の高い VM が無かったとは限りません）"
        return text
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
    text += f"。{_since(recording.get('recorded_since'), zone)}"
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


def _spaced(document: str) -> str:
    """文の中の置き場所。ファイルの名前（ASCII）は前後に空白を置き、日本語の名前は詰める。"""
    return f" {document} " if document.isascii() else document


def _has_material(payload: dict[str, Any] | None) -> bool:
    return isinstance(payload, dict) and any(
        _dict(payload.get(name)).get("status") == "collected" for name in SECTION_LABELS
    )


def _period_lines(source: EvidenceSource, zone: ZoneInfo, material: bool) -> list[str]:
    """タイムライン（2 段目）の期間と、2 段目の前なら 1 段目の材料の期間を、分けて書く。

    ``requested_from`` は 2 段目を終えたときだけ書かれるので、狭めたかを比べるのは ``complete`` の行だけ。
    2 段目の前のスナップショットの期間は、1 段目が集めた期間（2 段目で、集めた期間に置き換わる）。
    """
    to_text = format_time(source.to_time, zone)
    window = f"{format_time(source.from_time, zone)} ～ {to_text}"
    status = source.capture_status
    if status == "complete":
        state = narrowed(source)
        if state is None:
            return [f"- タイムラインの期間: {window}（求めた期間の始まりが記録されていないため、狭めたかは分かりません）"]
        if not state:
            return [f"- タイムラインの期間: {window}（求めた期間のとおり）"]
        assert source.requested_from is not None
        return [
            f"- タイムラインの求めた期間: {format_time(source.requested_from, zone)} ～ {to_text}",
            f"- タイムラインの集めた期間: {window}（行数の上限のため、始まりを狭めました。求めた期間の全部は見ていません）",
        ]
    if status in ("pending", "partial"):
        lines = ["- タイムラインの期間: タイムライン（2 段目）はまだ集めていません。"]
    elif status == "failed" and (source.capture_error or "").startswith(ROW_LIMIT_FAILED):
        lines = ["- タイムラインの期間: 行数の上限のため、期間を狭めても集められませんでした（タイムラインはありません）。"]
    else:
        lines = ["- タイムラインの期間: タイムラインは集めていません。"]
    if material:
        lines.append(
            f"- 1 段目の材料の期間: {window}（状態の変化とマウントの状態は、材料を集めた時刻まで。"
            "実行中のタスクと今の状態は、集めた時点の値）"
        )
    return lines


def _status_text(source: EvidenceSource, material: bool, known: bool) -> str:
    status = source.capture_status
    error = code_span(source.capture_error)
    payload = source.evidence_payload
    if status in ("pending", "partial"):
        retry = f"前の試みは失敗しました（理由: {error}）。" if source.capture_error else ""
        return _STATUS_TEXT[status] + retry
    if status == "complete":
        if payload is None and not source.has_result:
            return f"材料とタイムラインを集めましたが、どちらも今は残っていません（{NOT_NOTHING}）。"
        if payload is None:
            return "材料とタイムラインを集めました。材料は今は残っていません。"
        if not source.has_result:
            return "材料とタイムラインを集めました。タイムラインの結果は今は残っていません。"
        return _STATUS_TEXT[status]
    if status == "skipped":
        return f"集めていません。理由: {error}（{NOT_NOTHING}）。"
    if status == "failed" and not known:
        return f"集めきれませんでした（失敗）。理由: {error}。この出力が知らない形式の材料が残っています。"
    if status == "failed":
        return f"集めきれませんでした（失敗）。理由: {error}。" + (
            "集めた部分の材料を、下の節に書きます。" if material else f"この行に材料はありません（{NOT_NOTHING}）。"
        )
    return f"状態が分かりません（{code_span(status)}）。"


def evidence_lines(source: EvidenceSource, zone: ZoneInfo, *, document: str = "evidence.json") -> list[str]:
    """報告書の「発火時の材料」の行（見出しは呼び出し側）。``document`` は ZIP の材料のファイルの名前。"""
    payload = source.evidence_payload
    status = source.capture_status
    known = not isinstance(payload, dict) or payload.get("schema_version") == SCHEMA_VERSION
    material = known and _has_material(payload)
    lines = [
        f"- 材料の状態: {_status_text(source, material, known)}", f"- 発火の時刻: {format_time(source.fired_at, zone)}",
    ]
    if isinstance(payload, dict) and payload.get("captured_at") is not None:
        captured = f"- 材料を集めた時刻: {format_time(_parse_time(payload.get('captured_at')), zone)}"
        late = _dict(payload.get("late"))
        if late:
            captured += f"（発火の {_int(late.get('delay_seconds'))} 秒後。予定より遅れて集めました）"
        lines.append(captured)
    lines.extend(_period_lines(source, zone, material))
    if status in ("pending", "skipped") or (status == "failed" and not material and payload is None):
        return lines
    if payload is not None and not known:
        version = payload.get("schema_version")
        lines.append(
            f"- この出力が知らない形式（schema_version {code_span(str(version))}）の材料です。"
            f"節の要約は書きません。全体は{_spaced(document)}を見てください（{NOT_NOTHING}）。"
        )
        return lines
    if payload is None:
        lines.append(f"- 材料は残っていません（{NOT_NOTHING}）。")
        return lines
    if payload.get("too_large"):
        lines.append(f"- 材料が大きさの上限（8 MiB）を超えたため、保存していません（{NOT_NOTHING}）。")
        return lines
    omitted = [SECTION_LABELS.get(str(name), str(name)) for name in _list(payload.get("omitted"))]
    if omitted:
        lines.append(f"- 大きさの上限（8 MiB）のため外した節: {'、'.join(omitted)}")
    lines.extend(_section_line(name, payload.get(name), zone) for name in SECTION_LABELS)
    return lines
