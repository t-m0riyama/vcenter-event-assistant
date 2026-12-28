from __future__ import annotations
import uuid
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated, Any, get_args

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import Boolean, ColumnElement, case, delete, desc, func, literal, select, update
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession
from vcenter_event_assistant.api.auth_deps import (
    Principal,
    RequireAdmin,
    RequireOperator,
    RequireViewer,
    get_current_principal,
)
from vcenter_event_assistant.api.deps import get_app_settings, get_session
from vcenter_event_assistant.api.import_guards import reject_empty_destructive_import
from vcenter_event_assistant.api.schemas import (
    AlertRuleRead, AlertRuleCreate, AlertRuleUpdate,
    AlertHistoryBulkDeleteRequest, AlertHistoryBulkDeleteResponse,
    AlertHistoryListResponse, AlertHistoryRead, AlertRulesImportRequest,
    AlertRulesImportResponse, AlertStateResolveRequest,
)
from vcenter_event_assistant.api.schemas.alerts import (
    EMAIL_NOTIFY_TARGET,
    AlertDeliveryRead,
    AlertRuleType,
    AlertWebhookRead,
    ensure_alert_rule_config_json,
    validate_alert_rule_config,
)
from vcenter_event_assistant.auth.audit import audit
from vcenter_event_assistant.db.models import AlertDelivery, AlertRule, AlertHistory, AlertState
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alert_evidence_report import CaptureState, read_capture_states
from vcenter_event_assistant.services.alert_history_read import (
    AlertHistoryTarget,
    read_history_deliveries,
    resolve_alert_history_targets,
)
from vcenter_event_assistant.services.alerting.alert_eval import AlertEvaluator
from vcenter_event_assistant.services.alerting.alert_eval_common import MANUALLY_RESOLVABLE_RULE_TYPES
from vcenter_event_assistant.services.alerting.metric_run import METRIC_DURATION_KEYS, expected_read_range
from vcenter_event_assistant.services.alerting.notification.webhook_config import (
    WEBHOOK_NOTIFY_PREFIX,
    load_webhook_targets,
)
from vcenter_event_assistant.services.alerting.notification_outbox import deadline_exceeded
from vcenter_event_assistant.services.alerting.notify_rules import AlertStateChanged
from vcenter_event_assistant.services.incident_timeline_snapshot import alert_rule_captures_evidence
from vcenter_event_assistant.settings import Settings

router = APIRouter(prefix="/alerts", tags=["alerts"])


def _is_alert_rule_name_unique_violation(exc: IntegrityError) -> bool:
    orig = getattr(exc, "orig", None)
    diag = getattr(orig, "diag", None)
    constraint_name = getattr(diag, "constraint_name", None)
    if isinstance(constraint_name, str) and constraint_name:
        lowered = constraint_name.lower()
        if "alert" in lowered and "name" in lowered:
            return True

    parts = [str(exc)]
    if orig is not None:
        parts.append(str(orig))
    message = " ".join(parts).lower()
    return "unique" in message and "alert_rules" in message and "name" in message

@router.get("/rules", dependencies=[RequireViewer], response_model=list[AlertRuleRead])
async def list_alert_rules(session: AsyncSession = Depends(get_session)):
    res = await session.execute(select(AlertRule).order_by(AlertRule.name.asc()))
    return list(res.scalars().all())


@router.get("/webhooks", dependencies=[RequireViewer], response_model=list[AlertWebhookRead])
async def list_alert_webhooks(settings: Settings = Depends(get_app_settings)) -> list[AlertWebhookRead]:
    """ルールの通知先に選べる Webhook の名前と形（設定の順）。URL と鍵は返さない。"""
    return [AlertWebhookRead(name=target.name, format=target.format) for target in load_webhook_targets(settings)]


CAPTURE_EVIDENCE = "capture_evidence"


@dataclass(frozen=True)
class AuditActor:
    """監査に書く操作した人（名前・ID・接続元）。"""

    username: str
    user_id: uuid.UUID | None
    ip: str | None


async def _audit_actor(request: Request, principal: Principal = Depends(get_current_principal)) -> AuditActor:
    return AuditActor(principal.username, principal.user_id, request.client.host if request.client else None)


# ルートの引数の最後に置く（既定値つきにして、ルートを直接呼ぶテストの引数の並びを変えない）。
Actor = Depends(_audit_actor)


def _audit_capture_evidence(actor: AuditActor, operation: str, **fields: object) -> None:
    """発火時の材料（Issue #577）の設定を、確定の後に監査ログへ残す（PR E1c）。

    ルールの ID と値（読み込みは切り替わった数）だけを書く。ルールの名前・``config`` のほかの値は書かない。
    """
    audit(
        "alert_rule.capture_evidence",
        username=actor.username,
        user_id=actor.user_id,
        ip=actor.ip,
        operation=operation,
        **fields,
    )


NOTIFY_TARGETS = "notify_targets"


def _audit_notify_targets(actor: AuditActor, operation: str, **fields: object) -> None:
    """通知先（Issue #576 の計画書 2.5）の変更を、確定の後に監査ログへ残す。ルールの名前は書かない。"""
    audit(
        "alert_rule.notify_targets", username=actor.username, user_id=actor.user_id, ip=actor.ip, operation=operation,
        **fields,
    )


def _targets_text(targets: list[str] | None) -> str:
    """null（メールだけ）は default、空（送らない）は none。"""
    return "default" if targets is None else ",".join(targets) or "none"


class StoredCaptureEvidence(ColumnElement[bool]):
    """保存した ``alert_rules.config`` の ``capture_evidence`` が、JSON の真偽の ``true`` か（方言ごとに組む）。

    数値の 1・文字列の ``"true"``・null・欄なしは偽。PostgreSQL は型を先に見るので、文字列を真偽に読み替える
    失敗（500）を起こさない。SQLite は ``json_type`` が ``'true'`` を返すのが JSON の true のときだけ。
    """

    type = Boolean()
    inherit_cache = True


@compiles(StoredCaptureEvidence, "sqlite")
def _stored_capture_evidence_sqlite(element: StoredCaptureEvidence, compiler: Any, **kw: Any) -> str:
    return f"(json_type(alert_rules.config, '$.{CAPTURE_EVIDENCE}') = 'true')"


@compiles(StoredCaptureEvidence, "postgresql")
def _stored_capture_evidence_postgresql(element: StoredCaptureEvidence, compiler: Any, **kw: Any) -> str:
    value = f"CAST(alert_rules.config AS json) -> '{CAPTURE_EVIDENCE}'"
    return f"(json_typeof({value}) = 'boolean' AND ({value})::text = 'true')"


def config_update_value(config: dict) -> ColumnElement:
    """変更（PATCH）で書く ``config`` の値。``capture_evidence`` を送らなかったときは、今の値を保つ（PR E1c）。

    外すのは明示の ``false`` だけにする（欄を知らないクライアントの編集で、黙って外れないように）。今の値は
    更新文の中で読む（更新前に読むと、SQLite の同時更新で書き込み待ちと競合する）。保つのは保存した値が JSON の
    真偽の ``true`` のときだけで（``StoredCaptureEvidence``）、ほかは else に落ちる（オフ）。
    """
    config_type = AlertRule.__table__.c.config.type
    sent = literal(config, type_=config_type)
    if CAPTURE_EVIDENCE in config:
        return sent
    return case(
        (StoredCaptureEvidence(), literal({**config, CAPTURE_EVIDENCE: True}, type_=config_type)),
        else_=sent,
    )


def _validated_config(rule_type: str, config: dict, settings: Settings) -> dict:
    """種類ごとの検証に、設定（環境変数）に照らした検証を足す。"""
    validated = validate_alert_rule_config(rule_type, config)
    # 生データの保持より長い範囲を読む条件は、点が足りず発火も解消もできない（Issue #576 の計画書 2.1）。
    if any(validated.get(key) for key in METRIC_DURATION_KEYS):
        needed = expected_read_range(
            validated,
            window=timedelta(seconds=settings.effective_metric_staleness_window_seconds),
            interval=timedelta(seconds=settings.perf_sample_interval_seconds),
        )
        if needed > timedelta(days=settings.metric_retention_days):
            raise ValueError(
                f"for_minutes / resolve_minutes needs {needed / timedelta(minutes=1):g} minutes of samples, "
                f"longer than METRIC_RETENTION_DAYS ({settings.metric_retention_days})"
            )
    return validated


def _config_for_save(body: AlertRuleCreate, settings: Settings) -> dict:
    try:
        ensure_alert_rule_config_json(body.config)
        return _validated_config(body.rule_type, body.config, settings)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/rules", dependencies=[RequireAdmin], response_model=AlertRuleRead, status_code=status.HTTP_201_CREATED)
async def create_alert_rule(
    body: AlertRuleCreate,
    session: AsyncSession = Depends(get_session),
    actor: AuditActor = Actor,
    settings: Settings = Depends(get_app_settings),
):
    config = _config_for_save(body, settings)
    # 同名のルールがないかチェック
    res = await session.execute(select(AlertRule.id).where(AlertRule.name == body.name))
    if res.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="Alert rule with this name already exists")
    
    rule = AlertRule(
        name=body.name,
        rule_type=body.rule_type,
        is_enabled=body.is_enabled,
        alert_level=body.alert_level,
        config=config,
        notify_targets=body.notify_targets,
    )
    session.add(rule)
    try:
        await session.flush()
    except IntegrityError as exc:
        if _is_alert_rule_name_unique_violation(exc):
            raise HTTPException(status_code=409, detail="Alert rule with this name already exists") from exc
        raise
    await session.refresh(rule)
    if CAPTURE_EVIDENCE in config or body.notify_targets is not None:
        await session.commit()
    if CAPTURE_EVIDENCE in config:
        _audit_capture_evidence(actor, "create", rule_id=rule.id, enabled=config[CAPTURE_EVIDENCE])
    if body.notify_targets is not None:
        _audit_notify_targets(actor, "create", rule_id=rule.id, targets=_targets_text(body.notify_targets))
    return rule

async def _alert_rule_update_session(
    settings: Settings = Depends(get_app_settings),
) -> AsyncIterator[AsyncSession]:
    async with session_scope(settings=settings, isolate_memory=True) as session:
        yield session


@router.patch("/rules/{rule_id}", dependencies=[RequireAdmin], response_model=AlertRuleRead)
async def patch_alert_rule(
    rule_id: int,
    body: AlertRuleUpdate,
    session: AsyncSession = Depends(_alert_rule_update_session, scope="function"),
    actor: AuditActor = Actor,
    settings: Settings = Depends(get_app_settings),
):
    changes = body.model_dump(exclude={"revision", NOTIFY_TARGETS}, exclude_none=True)
    sends_targets = NOTIFY_TARGETS in body.model_fields_set
    if sends_targets:  # null は「既定に戻す」なので、捨てない。
        changes[NOTIFY_TARGETS] = body.notify_targets
    criteria = [AlertRule.id == rule_id, AlertRule.revision == body.revision]
    config_errors: dict[str, str] = {}
    if body.config is not None:
        try:
            ensure_alert_rule_config_json(body.config)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        value = config_update_value(body.config)
        for rule_type in get_args(AlertRuleType):
            try:
                config = _validated_config(rule_type, body.config, settings)
            except ValueError as exc:
                config_errors[rule_type] = str(exc)
                continue
            if config != body.config:
                # 対象の種類と版を更新文で確かめてから、その種類の正規化を適用する。
                value = case((AlertRule.rule_type == rule_type, config_update_value(config)), else_=value)
        changes["config"] = value
        if config_errors:
            criteria.append(AlertRule.rule_type.not_in(list(config_errors)))
    # 更新前に読み取ると、SQLite の同時更新で書き込み待ちと競合する。
    statement = (
        update(AlertRule)
        .where(*criteria)
        .values(**changes, revision=uuid.uuid4())
        .returning(AlertRule)
    )
    try:
        rule = (await session.scalars(statement)).one_or_none()
    except IntegrityError as exc:
        if _is_alert_rule_name_unique_violation(exc):
            raise HTTPException(status_code=409, detail="Alert rule with this name already exists") from exc
        raise
    if rule is not None:
        sends_capture = body.config is not None and CAPTURE_EVIDENCE in body.config
        if sends_capture or sends_targets:
            await session.commit()
        if body.config is not None and sends_capture:
            _audit_capture_evidence(
                actor, "update", rule_id=rule.id, enabled=body.config[CAPTURE_EVIDENCE],
            )
        if sends_targets:
            _audit_notify_targets(actor, "update", rule_id=rule.id, targets=_targets_text(body.notify_targets))
        return rule

    existing = (await session.execute(
        select(AlertRule.revision, AlertRule.rule_type).where(AlertRule.id == rule_id)
    )).one_or_none()
    if existing is None:
        raise HTTPException(status_code=404, detail="Alert rule not found")
    if existing.revision == body.revision and existing.rule_type in config_errors:
        raise HTTPException(status_code=422, detail=config_errors[existing.rule_type])
    raise HTTPException(
        status_code=409,
        detail="Alert rule has changed since it was read",
        headers={"X-VEA-Error-Code": "alert_rule_stale"},
    )

@router.delete("/rules/{rule_id}", dependencies=[RequireAdmin], status_code=status.HTTP_204_NO_CONTENT)
async def delete_alert_rule(
    rule_id: int, session: AsyncSession = Depends(get_session), actor: AuditActor = Actor,
):
    rule = await session.get(AlertRule, rule_id)
    if not rule:
        raise HTTPException(status_code=404, detail="Alert rule not found")
    capturing = alert_rule_captures_evidence(rule.config)
    await session.delete(rule)
    await session.flush()
    if capturing:
        # 材料を集める設定だったルールの削除も残す（数だけ。名前は書かない）。
        await session.commit()
        _audit_capture_evidence(actor, "delete", rule_id=rule_id, deleted=1)


@router.post("/rules/import", dependencies=[RequireAdmin], response_model=AlertRulesImportResponse)
async def import_alert_rules(
    body: AlertRulesImportRequest,
    session: AsyncSession = Depends(get_session),
    actor: AuditActor = Actor,
    settings: Settings = Depends(get_app_settings),
) -> AlertRulesImportResponse:
    configs = [_config_for_save(rule, settings) for rule in body.rules]
    names_in_file = [rule.name for rule in body.rules]
    if len(names_in_file) != len(set(names_in_file)):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="duplicate name in rules",
        )

    if body.delete_rules_not_in_import:
        reject_empty_destructive_import(
            item_count=len(body.rules),
            delete_not_in_import=True,
            resource_label="alert rules",
        )

    if session.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as dialect_insert
    else:
        from sqlalchemy.dialects.sqlite import insert as dialect_insert

    before = await _capturing_names(session, names_in_file)
    targets_before = await _saved_targets(session, names_in_file)
    for imported_rule, config in zip(body.rules, configs, strict=True):
        values = imported_rule.model_dump(exclude={"name", "config"})
        values["config"] = config
        values["revision"] = uuid.uuid4()
        statement = dialect_insert(AlertRule).values(name=imported_rule.name, **values)
        if NOTIFY_TARGETS not in imported_rule.model_fields_set:
            del values[NOTIFY_TARGETS]  # 欄の無い古いファイルで上書きしても、今の通知先を保つ。
        if body.overwrite_existing:
            statement = statement.on_conflict_do_update(index_elements=[AlertRule.name], set_=values)
        else:
            statement = statement.on_conflict_do_nothing(index_elements=[AlertRule.name])
        await session.execute(statement)

    deleted = 0
    if body.delete_rules_not_in_import:
        outside = ~AlertRule.name.in_(names_in_file)
        configs_outside = (await session.scalars(select(AlertRule.config).where(outside))).all()
        deleted = sum(1 for config in configs_outside if alert_rule_captures_evidence(config))
        await session.execute(delete(AlertRule).where(outside))

    rules_count = (await session.execute(select(func.count()).select_from(AlertRule))).scalar_one()
    # 読み込みはファイルを正とする置き換え（欄の無い古い形はオフ）。切り替わったルールの数を監査に残す。
    after = await _capturing_names(session, names_in_file)
    enabled, disabled = len(after - before), len(before - after)
    targets_after = await _saved_targets(session, names_in_file)
    changed_targets = sum(targets != targets_before.get(name) for name, targets in targets_after.items())
    if before != after or deleted or changed_targets:
        await session.commit()
    if changed_targets:
        _audit_notify_targets(actor, "import", changed=changed_targets)
    if before != after:
        _audit_capture_evidence(actor, "import", enabled=enabled, disabled=disabled)
    if deleted:
        _audit_capture_evidence(actor, "delete", deleted=deleted)
    # 知らせるのは、この読み込みで書いた値だけ（飛ばしたルールと、欄の無いルールに前から入っている値は含めない）。
    written = [
        rule.notify_targets for rule in body.rules
        if NOTIFY_TARGETS in rule.model_fields_set and (body.overwrite_existing or rule.name not in targets_before)
    ]
    return AlertRulesImportResponse(
        rules_count=rules_count, capture_evidence_enabled=enabled, capture_evidence_disabled=disabled,
        unknown_notify_targets=_unknown_targets(written, settings),
    )


async def _saved_targets(session: AsyncSession, names: list[str]) -> dict[str, list[str] | None]:
    rows = await session.execute(select(AlertRule.name, AlertRule.notify_targets).where(AlertRule.name.in_(names)))
    return dict(rows.tuples().all())


def _unknown_targets(saved: Iterable[list[str] | None], settings: Settings) -> list[str]:
    """設定に無い通知先。断らずに保存し、応答で知らせる（計画書 2.5）。"""
    names = {name for targets in saved for name in targets or [] if name != EMAIL_NOTIFY_TARGET}
    if not names:
        return []
    return sorted(names - {f"{WEBHOOK_NOTIFY_PREFIX}{target.name}" for target in load_webhook_targets(settings)})


async def _capturing_names(session: AsyncSession, names: list[str]) -> set[str]:
    """名前のうち、材料を集める設定（``capture_evidence`` が True）のルールの名前。"""
    rows = await session.execute(select(AlertRule.name, AlertRule.config).where(AlertRule.name.in_(names)))
    return {name for name, config in rows if alert_rule_captures_evidence(config)}


def _delivery_to_read(delivery: AlertDelivery) -> AlertDeliveryRead:
    return AlertDeliveryRead(
        channel=delivery.channel,
        destination=delivery.destination,
        status=delivery.status,
        deadline_exceeded=deadline_exceeded(delivery.status, delivery.error_message),
        attempt_count=delivery.attempt_count,
        next_attempt_at=delivery.next_attempt_at,
        error_message=delivery.error_message,
    )


def _history_deadline_exceeded(item: AlertHistory, deliveries: list[AlertDeliveryRead]) -> bool:
    if deliveries:
        return any(delivery.deadline_exceeded for delivery in deliveries)
    # 配送の表を足す前に終わった行はメールだけで、1 回でも試みて終わった失敗は、期限で打ち切ったものとみなす。版を戻してから
    # 上げ直した行には、ほかの失敗も混ざりうるが、見分けられない。
    return item.delivery_status == "failed" and (
        bool(item.attempt_count) or deadline_exceeded(item.delivery_status, item.error_message)
    )


def _history_item_to_read(
    item: AlertHistory, target: AlertHistoryTarget, open_targets: dict[tuple[int, str], list[str] | None],
    sent: list[AlertDelivery], evidence: CaptureState | None = None,
) -> AlertHistoryRead:
    deliveries = [_delivery_to_read(delivery) for delivery in sent]
    rule_type = item.rule.rule_type if item.rule else ""
    key = (item.rule_id, item.context_key)
    can_resolve = rule_type in MANUALLY_RESOLVABLE_RULE_TYPES and key in open_targets
    return AlertHistoryRead(
        evidence_snapshot_id=str(evidence.snapshot_id) if evidence else None,
        evidence_status=evidence.capture_status if evidence else None,
        evidence_reason=evidence.capture_error if evidence else None,
        evidence_saved=evidence.evidence_saved if evidence else False,
        evidence_linkable=evidence.linkable if evidence else False,
        id=item.id,
        rule_id=item.rule_id,
        rule_name=item.rule.name if item.rule else None,
        rule_type=rule_type,
        alert_level=item.alert_level,
        state=item.state,
        context_key=item.context_key,
        notified_at=item.notified_at,
        occurred_at=item.occurred_at,
        vcenter_id=target.vcenter_id,
        entity_moid=target.entity_moid,
        entity_name=target.entity_name,
        scope_kind=target.scope_kind,
        scope_value=target.scope_value,
        scope_name=target.scope_name,
        target_label=target.target_label,
        condition=item.condition,
        stage=item.stage,
        notify_reason=item.notify_reason,
        channel=item.channel,
        success=item.success,
        error_message=item.error_message,
        delivery_status=item.delivery_status,
        deadline_exceeded=_history_deadline_exceeded(item, deliveries),
        deliveries=deliveries,
        attempt_count=item.attempt_count,
        last_attempt_at=item.last_attempt_at,
        next_attempt_at=item.next_attempt_at,
        can_resolve=can_resolve,
        # NULL（分からない）の行は、ルールの通知先へ送る。[] だけが「どこにも知らせていない」。
        resolves_silently=can_resolve and open_targets[key] == [],
    )


@router.get("/history", dependencies=[RequireViewer], response_model=AlertHistoryListResponse)
async def list_alert_history(
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
):
    # 合計件数
    count_res = await session.execute(select(func.count(AlertHistory.id)))
    total = count_res.scalar_one()
    
    # 履歴取得 (rule を結合して名前を取得できるようにする)
    res = await session.execute(
        select(AlertHistory)
        .options(selectinload(AlertHistory.rule))
        .order_by(desc(AlertHistory.notified_at))
        .limit(limit)
        .offset(offset)
    )
    items = list(res.scalars().all())

    # 発火中の行の鍵と、発火を知らせた先
    open_targets: dict[tuple[int, str], list[str] | None] = {}
    rule_ids = {item.rule_id for item in items}
    if rule_ids:
        firing_res = await session.execute(
            select(AlertState.rule_id, AlertState.context_key, AlertState.open_targets)
            .join(AlertRule, AlertRule.id == AlertState.rule_id)
            .where(
                AlertState.state == "firing",
                AlertRule.rule_type.in_(MANUALLY_RESOLVABLE_RULE_TYPES),
                AlertState.rule_id.in_(rule_ids),
            )
        )
        open_targets = {(row.rule_id, row.context_key): row.open_targets for row in firing_res.all()}

    targets = await resolve_alert_history_targets(session, items, settings.perf_sample_interval_seconds)
    # 発火時の材料の行（PR F2a）。ページの ID で 1 本だけ引き、材料そのものは読まない。
    evidence = {
        state.alert_history_id: state
        for state in await read_capture_states(session, history_ids=[item.id for item in items])
    }
    deliveries = await read_history_deliveries(session, [item.id for item in items])
    return AlertHistoryListResponse(
        items=[
            _history_item_to_read(item, targets[item.id], open_targets, deliveries.get(item.id, []), evidence.get(item.id))
            for item in items
        ],
        total=total,
    )


@router.post("/states/resolve", dependencies=[RequireOperator], status_code=status.HTTP_204_NO_CONTENT)
async def resolve_alert_state(
    body: AlertStateResolveRequest,
    settings: Settings = Depends(get_app_settings),
) -> None:
    evaluator = AlertEvaluator(settings)
    try:
        await evaluator.resolve_event_alert_manually(body.rule_id, body.context_key)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except AlertStateChanged as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="アラートの状態が続けて変わったため、解消できませんでした。通知履歴を確認して、もう一度解消してください。",
            headers={"X-VEA-Error-Code": "alert_state_changed"},
        ) from exc


@router.post(
    "/history/bulk-delete",
    dependencies=[RequireAdmin],
    response_model=AlertHistoryBulkDeleteResponse,
)
async def bulk_delete_alert_history(
    body: AlertHistoryBulkDeleteRequest,
    session: AsyncSession = Depends(get_session),
) -> AlertHistoryBulkDeleteResponse:
    ids = list(dict.fromkeys(body.ids))
    result = await session.execute(delete(AlertHistory).where(AlertHistory.id.in_(ids)))
    await session.flush()
    return AlertHistoryBulkDeleteResponse(deleted=int(result.rowcount or 0))


@router.delete("/history/{history_id}", dependencies=[RequireAdmin], status_code=status.HTTP_204_NO_CONTENT)
async def delete_alert_history(
    history_id: int,
    session: AsyncSession = Depends(get_session),
) -> None:
    history = await session.get(AlertHistory, history_id)
    if history is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Alert history not found")
    await session.delete(history)
    await session.flush()
