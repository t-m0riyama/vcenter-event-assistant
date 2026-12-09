"""アラート評価の共通ユーティリティ。"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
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


@dataclass
class AlertEvaluationDeps:
    """ルール種別ごとの評価関数が明示的に受け取る依存。"""

    settings: Settings
    enqueue: (
        Callable[[PendingAlertNotification, AsyncSession], Awaitable[None]] | None
    ) = None
    _pending: list[PendingAlertNotification] = field(default_factory=list)

    def queue_notify(
        self,
        rule: AlertRule,
        state: AlertState,
        extra_context: dict[str, Any],
    ) -> None:
        """通知をキューに積む（評価セッション commit 後に送る）。"""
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
