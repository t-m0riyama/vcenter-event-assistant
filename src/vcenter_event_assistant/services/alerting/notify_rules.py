"""通知の規則（Issue #576 の計画書 2.6。②③④⑤ に共通）。上限と間隔を使うのは、対象ごとの
``event_score`` と、状態のアラートと、平常との比較のルール。ほかの種類の評価は、版の比較（``write_assigned``）と、種類を
変えたルールに残った、対象を列に持つ行を閉じること（``close_target_rows``）に使う。

知らせた事実は履歴、受け側から見た開閉は ``open_targets``、行の版と送った順は ``notify_seq`` で表す。
状態の行は ``write_state`` だけで変える。属性に代入すると、id だけを条件に flush され、版の比較をすり抜ける。
今の種類の評価は、属性に代入した後、flush の前に ``write_assigned`` で書く。

通知先の名前は、ルールの ``notify_targets`` だけが ``webhook:名前`` で、``open_targets``・配送・``PendingAlertNotification`` は
``webhook:`` を付けない。変えるのは ``rule_targets`` だけ。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import batched
from typing import Any, Literal, TypeVar

from sqlalchemy import func, inspect, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from vcenter_event_assistant.db.models import AlertHistory, AlertRule, AlertState
from vcenter_event_assistant.services.alerting import notification_outbox
from vcenter_event_assistant.services.alerting.alert_entity_resolution import IN_CHUNK_SIZE, chunks
from vcenter_event_assistant.services.alerting.alert_eval_common import AlertEvaluationDeps, as_utc
from vcenter_event_assistant.services.alerting.notification.webhook_config import (
    WEBHOOK_NOTIFY_PREFIX,
    load_webhook_targets,
)

T = TypeVar("T")

EMAIL_TARGET = "email"
# 通知なしの解消と鍵の移動を、Webhook にだけ伝えるときの理由（計画書 2.6 の「通知なしの解消」）。
SilentReason = Literal["quiet", "out_of_scope", "moved"]
_SILENT_TEXTS: dict[tuple[str, SilentReason], str] = {
    ("resolved", "quiet"): (
        "条件に当たる新しい発生を確かめられなくなったため、解消しました（直ったことを確かめたわけではありません）"
    ),
    ("resolved", "out_of_scope"): "判定の対象から外れたため、解消しました",
    ("resolved", "moved"): "まとめ先が変わったため、このアラートを解消しました。続きは、まとめ先のアラートを見てください",
    ("firing", "moved"): "続いているアラートのまとめ先が変わりました。新しく発生したものではありません",
}
# 1 つのルールの発火の通知は、直近のこの時間でこの件数まで。
FIRING_LIMIT = 20
FIRING_WINDOW = timedelta(minutes=10)


# --- 通知先の計算（``open_targets``。NULL は「分からない」、[] は「どこにも開いていない」） ---
# 移行 a576e3a4b5c6 が NULL を無くし、どの種類も値を入れて行を作る。残っていても、足しも外しもせず NULL のまま扱う。
# 今の種類（メトリクス、種別ごとのスコア、障害パターン）は ``known_targets`` を通し、必ず値を書く。


def rule_targets(rule: AlertRule) -> list[str]:
    """ルールの通知先の名前。設定に無い名前も含む（配送を ``skipped`` で残すため）。"""
    if rule.notify_targets is None:
        return [EMAIL_TARGET]
    return [target.removeprefix(WEBHOOK_NOTIFY_PREFIX) for target in rule.notify_targets]


def configured_webhooks(deps: AlertEvaluationDeps) -> frozenset[str]:
    """``ALERT_WEBHOOKS`` にある名前。1 回の ``evaluate_all`` の中で使い回す。"""
    if "webhooks" not in deps.shared:
        deps.shared["webhooks"] = frozenset(target.name for target in load_webhook_targets(deps.settings))
    return deps.shared["webhooks"]


def known_targets(state: AlertState) -> list[str]:
    """発火を知らせた先。NULL の行は、移行と同じ規則で読む（値を書かなかった前の版は、いつもメールに知らせた）。"""
    if state.open_targets is not None:
        return list(state.open_targets)
    return [EMAIL_TARGET] if state.state in ("firing", "stale") else []


def mark_notified(deps: AlertEvaluationDeps, rule: AlertRule, state: AlertState) -> list[str]:
    """今の種類の発火を知らせる先を行に足し、送る先を返す。今ある行では、発火に変える前に呼ぶ（NULL を、変える前の状態で読む）。"""
    before = [] if state.id is None else known_targets(state)
    targets = rule_targets(rule)
    state.open_targets = opened_targets(before, targets, configured=configured_webhooks(deps))
    return targets


def opened_targets(
    open_targets: Sequence[str] | None, targets: Sequence[str], *, configured: Collection[str],
) -> list[str] | None:
    """発火を知らせた後に開いている先。設定に無い Webhook の名前は足さない。"""
    if open_targets is None:
        return None
    opened = list(open_targets)
    return opened + [name for name in targets if name not in opened and (name == EMAIL_TARGET or name in configured)]


def closing_targets(open_targets: Sequence[str] | None, rule_targets: Sequence[str]) -> list[str]:
    """回復と ``stale`` を送る先。発火を知らせた先で、分からなければルールの通知先。"""
    return list(rule_targets if open_targets is None else open_targets)


def silent_close_targets(
    open_targets: Sequence[str] | None, *, configured: Collection[str], moved: bool = False,
) -> tuple[list[str], list[str] | None]:
    """通知なしの解消で（``resolved`` を送る Webhook、開いたまま残す先）。

    メールには送らないので残す（後の手動の解消で回復が届く）。``moved`` は、メールを新しい鍵の行へ引き継いだとき。
    設定から消えた名前は、送らずに外す。
    """
    if open_targets is None:
        return [], None
    webhooks = [name for name in open_targets if name != EMAIL_TARGET and name in configured]
    return webhooks, [EMAIL_TARGET] if EMAIL_TARGET in open_targets and not moved else []


def move_targets(
    source: Sequence[str] | None, destination: Sequence[str] | None, *,
    configured: Collection[str], notified: Collection[str] = (),
) -> tuple[list[str], list[str] | None]:
    """発火中の対象が別の鍵へ移ったとき、新しい行の（``firing`` を送る Webhook、開いている先）。

    ``notified`` は、同じ評価で新しい鍵の普通の通知を送る先。
    """
    webhooks = [
        name for name in source or []
        if name != EMAIL_TARGET and name in configured and name not in (destination or []) and name not in notified
    ]
    return webhooks, opened_targets(destination, source or [], configured=configured)


# --- 版の比較 ---


class AlertStateChanged(Exception):
    """読んだ後に、ほかの処理が状態の行を変えた（消した）。トランザクションを丸ごと戻し、読み直してやり直す。"""


async def write_state(session: AsyncSession, state: AlertState, values: Mapping[str, Any]) -> None:
    """読んだときの版のままの行だけを変え、版を 1 進める。負けたら ``AlertStateChanged``（``state`` は変えない）。

    まだ保存していない行は版 1 で作り、``open_targets`` に必ず値を入れる（NULL は「分からない」の意味になる）。
    """
    if state.id is None:
        for name, value in ({"open_targets": state.open_targets or []} | dict(values) | {"notify_seq": 1}).items():
            setattr(state, name, value)
        session.add(state)
        await session.flush()
        return
    changed = {**values, "notify_seq": state.notify_seq + 1}
    result = await session.execute(
        update(AlertState)
        .where(AlertState.id == state.id, AlertState.notify_seq == state.notify_seq)
        .values(**changed)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        raise AlertStateChanged(state.context_key)
    for name, value in changed.items():
        set_committed_value(state, name, value)


def _same(old: Any, new: Any) -> bool:
    """SQLite から読んだ時刻には時差が無いので、そろえて比べる。"""
    return (as_utc(old) if isinstance(old, datetime) else old) == (as_utc(new) if isinstance(new, datetime) else new)


async def write_assigned(
    session: AsyncSession, states: Iterable[AlertState], *, touched: Collection[str] = (),
) -> None:
    """今の種類の評価が属性に代入した値を、``write_state`` で書く。負けたら ``AlertStateChanged``。

    値の変わった行と、``touched`` の鍵の行の版を進める（``touched`` は、障害パターンで単位だけが変わったとき）。
    今ある行を id の順に先に書き、新しい行と、ほかの変更（障害パターンの単位）は最後にまとめて書く。手動の解消も「行 →
    単位」の順なので、PostgreSQL でデッドロックしない。**代入を始めてから呼ぶまでに、flush も問い合わせも
    ``begin_nested()`` もしない**（id だけを条件に書かれ、版の比較をすり抜ける。単位も先に書かれる）。
    """
    rows = list(states)
    with session.no_autoflush:
        for state in sorted((row for row in rows if row.id is not None), key=lambda row: row.id):
            changed: dict[str, Any] = {}
            for attribute in inspect(state).attrs:
                added, _, deleted = attribute.history
                if not added:
                    continue
                if deleted and _same(deleted[0], added[0]):
                    set_committed_value(state, attribute.key, added[0])
                else:
                    changed[attribute.key] = added[0]
            if changed or state.context_key in touched:
                await write_state(session, state, changed)
    for state in rows:
        if state.id is None:
            state.open_targets, state.notify_seq = state.open_targets or [], 1
            session.add(state)
    await session.flush()


async def read_rule_states(session: AsyncSession, rule: AlertRule, keys: Iterable[str]) -> dict[str, AlertState]:
    """解消していない行（種類を変えたルールに残った行を含む）の全部と、``keys`` の行。

    解消した行は通知履歴の保持期間まで残るので、全部は読まない。
    """
    rows = await session.scalars(
        select(AlertState).where(AlertState.rule_id == rule.id, AlertState.state != "resolved").order_by(AlertState.id)
    )
    states = {row.context_key: row for row in rows}
    for batch in chunks([key for key in keys if key not in states], IN_CHUNK_SIZE):
        rows = await session.scalars(
            select(AlertState).where(AlertState.rule_id == rule.id, AlertState.context_key.in_(batch))
        )
        states.update((row.context_key, row) for row in rows)
    return states


async def retry_if_changed(attempt: Callable[[], Awaitable[T]], *, tries: int = 3) -> T:
    """手動の解消用。続けて負けたら最後の ``AlertStateChanged`` をそのまま出す。

    ``attempt`` は毎回新しいセッションで行を読み直す（同じセッションでは、前に読んだ版が返る）。
    """
    for _ in range(tries - 1):
        try:
            return await attempt()
        except AlertStateChanged:
            pass
    return await attempt()


# --- 知らせるかどうか ---


@dataclass(frozen=True)
class FiringCandidate:
    """発火と判定した 1 件。``values`` は、知らせなくても行に書く列（``fired_at``・``stage`` など）。"""

    state: AlertState
    # new はなし・resolved から、stage は段が進んだ、repeat は firing のままの再通知。
    kind: Literal["new", "stage", "repeat"]
    values: Mapping[str, Any]
    extra_context: Mapping[str, Any]

    def order(self) -> tuple[bool, datetime, str]:
        """枠を使う順。一度も知らせていない行を先に、次に古い順。"""
        last = self.state.last_notified_at
        at = last or self.values.get("fired_at") or self.state.fired_at
        return last is not None, as_utc(at), self.state.context_key


async def register_firings(
    deps: AlertEvaluationDeps, session: AsyncSession, rule: AlertRule, candidates: Sequence[FiringCandidate], *,
    cooldown: timedelta | None = None,
    load_details: Callable[[Sequence[FiringCandidate]], Awaitable[Mapping[str, str]]] | None = None,
) -> int:
    """1 回の評価の発火をまとめて受け、行を変えて通知と履歴を登録する。送った件数を返す。

    ``load_details`` は、送ると決まった分の本文（鍵ごとの ``details``）を読む。省く分の本文を読まないため。

    ``cooldown`` は再通知の間隔（②）。段の進みと、先の時刻の通知（時計を戻したとき）には掛けない。
    """
    now = notification_outbox.utc_now()
    targets, configured = rule_targets(rule), configured_webhooks(deps)
    room = FIRING_LIMIT - await _recent_firings(session, rule.id, now)
    sent: list[FiringCandidate] = []
    limited: set[str] = set()
    # 省いた行を先に登録する。最後に送った行より後の行が、まだ件数を伝えていない分になる。
    for candidate in sorted(candidates, key=FiringCandidate.order):
        state, last = candidate.state, candidate.state.last_notified_at
        if cooldown and candidate.kind != "stage" and last and timedelta(0) <= now - as_utc(last) < cooldown:
            reason = "cooldown"
        elif len(sent) < room:
            sent.append(candidate)
            continue
        else:
            reason = "rate_limit"
            limited.add(state.context_key)
        await write_state(session, state, _firing_values(candidate))
        if candidate.kind != "repeat":
            deps.queue_notify(rule, state, dict(candidate.extra_context), targets=(), notify_reason=reason)

    for candidate in sent:
        state = candidate.state
        opened = [] if state.id is None else state.open_targets
        await write_state(session, state, _firing_values(candidate) | {
            "last_notified_at": now, "open_targets": opened_targets(opened, targets, configured=configured),
        })
    if sent:
        limited |= await _unreported_keys(session, rule.id)
        omitted = len(limited - {candidate.state.context_key for candidate in sent})
        details = {} if load_details is None else await load_details(sent)
        for candidate in sent:
            context = dict(candidate.extra_context)
            if candidate.state.context_key in details:
                context["details"] = details[candidate.state.context_key]
            if omitted and candidate is sent[-1]:
                note = f"ほかに {omitted} 件が発火しています。画面で確かめてください"
                context |= {"details": f"{context.get('details', '')}\n{note}".strip(), "omitted_count": omitted}
            deps.queue_notify(rule, candidate.state, context, targets=targets)
    await deps.persist_pending(session)
    return len(sent)


def _firing_values(candidate: FiringCandidate) -> dict[str, Any]:
    return {**candidate.values, "state": "firing", "resolved_at": None}


async def _recent_firings(session: AsyncSession, rule_id: int, now: datetime) -> int:
    """窓の中で知らせた発火の数。再送で進む ``notified_at`` と、イベントの時刻の ``occurred_at`` は使わない。

    上端も区切る（時計を戻したとき、先の時刻の行が、追いつくまで枠を占め続けないように）。
    """
    return await session.scalar(select(func.count()).select_from(AlertHistory).where(
        AlertHistory.rule_id == rule_id,
        AlertHistory.state == "firing",
        AlertHistory.notify_reason.is_(None),
        AlertHistory.registered_at > now - FIRING_WINDOW,
        AlertHistory.registered_at <= now,
    )) or 0


async def _unreported_keys(session: AsyncSession, rule_id: int) -> set[str]:
    """上限で省き、まだどの通知にも件数を書いていない、今も発火中の鍵。"""
    last_sent = select(func.coalesce(func.max(AlertHistory.id), 0)).where(
        AlertHistory.rule_id == rule_id, AlertHistory.state == "firing", AlertHistory.notify_reason.is_(None),
    ).scalar_subquery()
    return set(await session.scalars(
        select(AlertHistory.context_key)
        .join(AlertState, (AlertState.rule_id == AlertHistory.rule_id) & (AlertState.context_key == AlertHistory.context_key))
        .where(
            AlertHistory.rule_id == rule_id,
            AlertHistory.notify_reason == "rate_limit",
            AlertHistory.id > last_sent,
            AlertState.state == "firing",
        )
    ))


async def stale_already_notified(
    session: AsyncSession, rule_id: int, states: Sequence[AlertState], *, batch_size: int,
) -> set[str]:
    """最後に知らせたのが、今の発火の後の ``stale`` である鍵。

    ``stale`` から通知なしで ``firing`` に戻した行がこれに当たる。メトリクスでは、点の間隔が鮮度の窓より長い系列が、
    解消を待つ間に点ごとに ``stale`` と ``firing`` を行き来する。状態のアラートでは、読めたり読めなかったりするホストが
    同じになる。2 回目からの ``stale`` は知らせない。履歴の行を消したときは、もう一度知らせる側に倒れる（発火の行だけを
    消しても、発火より前の ``stale`` は数えない）。
    """
    notified: set[str] = set()
    for batch in batched(states, batch_size):
        fired_at = {state.context_key: as_utc(state.fired_at) for state in batch}
        last_ids = (
            select(func.max(AlertHistory.id))
            .where(AlertHistory.rule_id == rule_id, AlertHistory.context_key.in_(list(fired_at)))
            .group_by(AlertHistory.context_key)
        )
        rows = await session.execute(
            select(AlertHistory.context_key, AlertHistory.occurred_at)
            .where(AlertHistory.id.in_(last_ids), AlertHistory.state == "stale")
        )
        notified.update(key for key, occurred_at in rows if as_utc(occurred_at) >= fired_at[key])
    return notified


async def register_closing(
    deps: AlertEvaluationDeps, session: AsyncSession, rule: AlertRule, state: AlertState, *,
    to: Literal["resolved", "stale"], extra_context: Mapping[str, Any], values: Mapping[str, Any] | None = None,
    reason: Literal["recovered", "manual"] = "recovered",
) -> list[str]:
    """回復か ``stale`` を登録し、送る先を返す。上限には数えない。発火を知らせていなければ、履歴だけを残す。

    ``reason`` は回復の理由（``stale`` では使わない）。
    """
    recipients = closing_targets(state.open_targets, rule_targets(rule))
    closed: dict[str, Any] = {}
    if to == "resolved":
        closed = {
            "resolved_at": notification_outbox.utc_now(), "open_targets": None if state.open_targets is None else [],
        }
    await write_state(session, state, {**closed, **(values or {}), "state": to})
    queue_closing(deps, rule, state, extra_context, recipients, reason=reason)
    await deps.persist_pending(session)
    return recipients


def queue_closing(
    deps: AlertEvaluationDeps, rule: AlertRule, state: AlertState, extra_context: Mapping[str, Any],
    recipients: Sequence[str], *, reason: Literal["recovered", "manual"] = "recovered",
) -> None:
    """回復か ``stale``（``state`` の今の状態）を ``recipients`` へ送る。空なら、送らずに履歴だけを残す。"""
    deps.queue_notify(
        rule, state, dict(extra_context), targets=recipients, notify_reason=None if recipients else "not_opened",
        reason=reason if state.state == "resolved" else None,
    )


async def close_silently(
    deps: AlertEvaluationDeps, session: AsyncSession, rule: AlertRule, state: AlertState, *, reason: SilentReason,
) -> list[str]:
    """メールに知らせずに解消し、``resolved`` を伝える Webhook を返す。無ければ履歴も作らない。"""
    webhooks, remaining = silent_close_targets(state.open_targets, configured=configured_webhooks(deps))
    await write_state(session, state, {
        "state": "resolved", "resolved_at": notification_outbox.utc_now(), "open_targets": remaining,
    })
    if webhooks:
        lines = [f"条件: {state.condition}"] if state.condition else []
        queue_webhook_only(deps, rule, state, webhooks, reason=reason, lines=lines)
        await deps.persist_pending(session)
    return webhooks


def queue_webhook_only(
    deps: AlertEvaluationDeps, rule: AlertRule, state: AlertState, webhooks: Sequence[str], *, reason: SilentReason,
    lines: Sequence[str] = (), extra_context: Mapping[str, Any] | None = None,
) -> None:
    """メールには送らない変化を、Webhook にだけ伝える。本文には理由を書き、``lines`` を続ける。"""
    details = "\n".join([_SILENT_TEXTS[state.state, reason], *lines])
    deps.queue_notify(
        rule, state, {**(extra_context or {}), "details": details}, targets=webhooks, reason=reason,
        notify_reason=notification_outbox.WEBHOOK_ONLY,
    )


async def close_rows_silently(
    deps: AlertEvaluationDeps, session: AsyncSession, rule: AlertRule, rows: Iterable[AlertState],
    reason: Callable[[AlertState], SilentReason],
) -> int:
    """解消していない行を、知らせずに解消する。``pending`` は発火していないので、返す件数に入れない。"""
    resolutions = 0
    for row in rows:
        if row.state != "resolved":
            resolutions += row.state != "pending"
            await close_silently(deps, session, rule, row, reason=reason(row))
    return resolutions


async def close_target_rows(
    deps: AlertEvaluationDeps, session: AsyncSession, rule: AlertRule, states: Mapping[str, AlertState],
) -> int:
    """対象を列に持たない種類の評価の最初に、対象を列に持つ行（``vcenter_id`` がある）を閉じる。

    読み込みで種類を変えたか、``key_by`` を戻したルールに残った行で、今の種類の行ではない。残すと、鍵を今の種類の
    ものとして読み、メトリクスでは行ごとに ``stale`` を知らせ、障害パターンでは発火中のまま残る。
    """
    rows = [row for row in states.values() if row.vcenter_id is not None]
    return await close_rows_silently(deps, session, rule, rows, lambda _: "out_of_scope")
