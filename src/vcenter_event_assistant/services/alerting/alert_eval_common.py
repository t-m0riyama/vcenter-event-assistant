"""アラート評価の共通ユーティリティ。"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

MANUALLY_RESOLVABLE_RULE_TYPES = ("event_score", "event_pattern")
# 障害パターンのルールの通知のまとめ方（Issue #573 の PR F）。host はホストごと（既定）、shared は相異なるホストが
# 2 台以上のまとまりを共通の対象の鍵で 1 件にする。
EVENT_PATTERN_GROUPINGS = ("host", "shared")

if TYPE_CHECKING:
    from vcenter_event_assistant.db.models import AlertRule, AlertState
    from vcenter_event_assistant.settings import Settings


def metric_context_key(vcenter_id: uuid.UUID, entity_moid: str) -> str:
    """metric_threshold 用の vCenter スコープ付き context_key。"""
    return f"{vcenter_id}:{entity_moid}"


def is_vcenter_scoped_context_key(context_key: str) -> bool:
    """``{vcenter_id}:{entity_moid}`` 形式かどうか。"""
    if ":" not in context_key:
        return False
    prefix, _rest = context_key.split(":", 1)
    if not prefix or not _rest:
        return False
    try:
        uuid.UUID(prefix)
    except ValueError:
        return False
    return True


_CONTEXT_KEY_MAX_LENGTH = 512  # ``context_key`` の列の長さ


def entity_condition_context_key(
    vcenter_id: uuid.UUID, entity_moid: str | None, condition: str, element: str | None = None
) -> str:
    """対象と条件（イベントの種別か条件の ID）の鍵 ``{vcenter_id}:{moid}:{条件}``（Issue #576 の計画書 2.2）。

    ``element`` は、同じ対象の中で分ける要素の ID（ライセンスの割り当て先）で、渡せば後ろに付ける。moid が無ければ空。
    それぞれの ``%`` と ``:`` を符号化し、値の中の ``:`` を区切りと取り違えない。列の長さを超えたら、vCenter の ID より
    後ろの全体を ``%h`` とハッシュに替える（``%h`` は符号化からは出ない）。元には戻せないので、対象は鍵を分解せず
    ``vcenter_id``・``entity_moid``・``condition`` の列から読む。
    """
    parts = [entity_moid or "", condition, *([] if element is None else [element])]
    rest = ":".join(part.replace("%", "%25").replace(":", "%3A") for part in parts)
    key = f"{vcenter_id}:{rest}"
    if len(key) <= _CONTEXT_KEY_MAX_LENGTH:
        return key
    return f"{vcenter_id}:%h{hashlib.sha256(rest.encode()).hexdigest()}"


def event_pattern_context_key(vcenter_id: uuid.UUID, entity_moid: str, pattern_id: str) -> str:
    """障害パターンの vCenter・対象・パターンを 1 つの key にする。"""
    return f"{vcenter_id}:{entity_moid}:{pattern_id}"


def parse_event_pattern_context_key(context_key: str) -> tuple[uuid.UUID, str, str] | None:
    """最初と最後の区切りで分ける。対象の moid はコロンを含み得る。"""
    prefix, _, remainder = context_key.partition(":")
    moid, _, pattern_id = remainder.rpartition(":")
    if not moid or not pattern_id:
        return None
    try:
        return uuid.UUID(prefix), moid, pattern_id
    except ValueError:
        return None


EventPatternScopeKind = Literal["cluster", "device"]
# 共通の対象の鍵の真ん中の印（Issue #573 の PR F）。vCenter の moid は ``@`` で始まらない前提で、
# ``@`` で始まる moid の行はパターンの材料から除く（``event_patterns/query.py``）。
RESERVED_MOID_PREFIX = "@"
_SCOPE_PREFIXES: dict[EventPatternScopeKind, str] = {"cluster": "@cluster/", "device": "@device/"}


@dataclass(frozen=True)
class EventPatternScope:
    """``grouping: "shared"`` のルールの鍵の、共通の対象（クラスタの moid かデバイス ID）。"""

    kind: EventPatternScopeKind
    value: str


def is_reserved_moid(moid: str) -> bool:
    """鍵の真ん中が共通の対象の印（``@``）で始まるか。ホストの moid として扱わない。"""
    return moid.startswith(RESERVED_MOID_PREFIX)


def parse_event_pattern_scope(moid: str) -> EventPatternScope | None:
    """鍵の真ん中（``parse_event_pattern_context_key`` の 2 つ目）が共通の対象なら、その種類と値を返す。

    ``@cluster/{moid}``・``@device/{id}`` だけを読む。値は最初の ``/`` より後ろのすべて（デバイス ID は
    ``:``・``/`` を含み得る）。値の無いものや知らない印は ``None``（呼び出し側は ``is_reserved_moid`` で、
    ホストの moid とも扱わない）。
    """
    for kind, prefix in _SCOPE_PREFIXES.items():
        if moid.startswith(prefix) and len(moid) > len(prefix):
            return EventPatternScope(kind, moid[len(prefix):])
    return None


def event_pattern_scope_key(vcenter_id: uuid.UUID, scope: EventPatternScope, pattern_id: str) -> str:
    """共通の対象の鍵 ``{vcenter_id}:@cluster/{moid}:{pattern_id}``・``{vcenter_id}:@device/{id}:{pattern_id}``。"""
    return event_pattern_context_key(vcenter_id, f"{_SCOPE_PREFIXES[scope.kind]}{scope.value}", pattern_id)


def as_utc(dt: datetime) -> datetime:
    """naive datetime を UTC aware に正規化する。

    Args:
        dt: タイムゾーン付きまたは naive の日時。

    Returns:
        UTC ``tzinfo`` 付き日時。
    """
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


@dataclass(frozen=True)
class PendingAlertNotification:
    """状態と同時に永続化する通知内容のスナップショット。"""

    rule_id: int
    rule_name: str
    rule_type: str
    alert_level: str
    state: str
    context_key: str
    fired_at: datetime
    resolved_at: datetime | None
    extra_context: dict[str, Any]
    # 対象と条件（``ALERT_TARGET_FIELDS``）。対象を列に持たない種類では None。
    vcenter_id: uuid.UUID | None = None
    entity_moid: str | None = None
    entity_name: str | None = None
    condition: str | None = None
    stage: str | None = None
    # 普通の通知ではない理由（``AlertHistory.notify_reason``）。None は普通の通知。``webhook_only`` だけは送る。
    notify_reason: str | None = None
    # 送る先の名前（``email`` か、``webhook:`` を付けない Webhook の名前）。空なら、履歴だけを残す。
    targets: tuple[str, ...] = ("email",)
    # Webhook の本文の ``reason``（計画書 2.6）。回復は recovered・manual、通知なしの解消は quiet・out_of_scope・moved、
    # 鍵が移った先の発火は moved。
    reason: str | None = None


# ``AlertState``・``AlertHistory``・``PendingAlertNotification`` が同じ名前で持つ、対象と条件（Issue #576 の PR B1a）。
ALERT_TARGET_FIELDS = ("vcenter_id", "entity_moid", "entity_name", "condition", "stage")


def alert_target_values(source: AlertState | PendingAlertNotification) -> dict[str, Any]:
    return {name: getattr(source, name) for name in ALERT_TARGET_FIELDS}


def clear_alert_target(state: AlertState) -> None:
    """対象を列に持たない種類が発火させた行から、前の種類が書いた対象を外す（Issue #576 の PR C1c）。

    種類を変えたルールでは、前の種類の行と鍵が同じ文字列になりうる（イベントの種別がパターンの ID と同じ、など）。
    残すと、次の評価が前の種類の行と取り違えて閉じる。通知を登録する前に呼ぶ。``open_targets`` は残す（前の発火を
    知らせ、まだ回復を知らせていない先がありうる）。
    """
    if state.vcenter_id is None:
        return
    for name in (*ALERT_TARGET_FIELDS, "resource_label", "last_judged_at", "candidate_since"):
        setattr(state, name, None)


@dataclass
class AlertEvaluationDeps:
    """ルール種別ごとの評価関数が明示的に受け取る依存。"""

    settings: Settings
    enqueue: (
        Callable[[PendingAlertNotification, AsyncSession], Awaitable[None]] | None
    ) = None
    # 1 回の ``evaluate_all`` の中で、ルールの間で使い回す計算（平常との比較の判定）。
    shared: dict[str, Any] = field(default_factory=dict)
    _pending: list[PendingAlertNotification] = field(default_factory=list)

    def queue_notify(
        self,
        rule: AlertRule,
        state: AlertState,
        extra_context: dict[str, Any],
        *,
        targets: Iterable[str],
        reason: str | None = None,
        notify_reason: str | None = None,
    ) -> None:
        """通知をキューに積む（評価セッション commit 後に送る）。``targets`` は送る先の名前。"""
        level = getattr(rule, "alert_level", None) or "warning"
        self._pending.append(
            PendingAlertNotification(
                rule_id=rule.id,
                rule_name=rule.name,
                rule_type=rule.rule_type,
                alert_level=str(level),
                state=state.state,
                context_key=state.context_key,
                fired_at=state.fired_at,
                resolved_at=state.resolved_at,
                extra_context=extra_context,
                **alert_target_values(state),
                notify_reason=notify_reason,
                targets=tuple(targets),
                reason=reason,
            )
        )

    async def persist_pending(self, session: AsyncSession) -> None:
        """State and all notifications for this rule commit or roll back together."""
        from vcenter_event_assistant.services.alerting.notification_outbox import (
            enqueue_notification,
        )

        for pending in self.drain_pending():
            if self.enqueue is not None:
                await self.enqueue(pending, session)
            else:
                await enqueue_notification(session, self.settings, pending)

    def drain_pending(self) -> list[PendingAlertNotification]:
        """キューに積んだ通知を取り出してクリアする。"""
        pending = list(self._pending)
        self._pending.clear()
        return pending
