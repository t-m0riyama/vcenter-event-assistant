"""Webhook の本文。自作の受け側に送る固定の JSON と、Teams・Slack の形の入口（Issue #576。計画書 2.5 の「送り方」）。"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

from vcenter_event_assistant.services.alerting.alert_eval_common import PendingAlertNotification, as_utc
from vcenter_event_assistant.services.alerting.notification.webhook_chat import ChatMessage, slack_body, teams_body
from vcenter_event_assistant.services.alerting.notification.webhook_config import WebhookFormat

WEBHOOK_BODY_VERSION = 1
MAX_WEBHOOK_BODY_BYTES = 64 * 1024
# 本文のほかの文字列の上限。件名はテンプレートしだいで長くなる。どれも上限まで使っても、64 KiB に収まる。
_MAX_LABEL_CHARS = 1000
_CUT_MARK = "\n…（長いため、ここで切りました）"


def build_webhook_body(
    pending: PendingAlertNotification,
    *,
    delivery_id: int,
    alert_uid: uuid.UUID | None,
    sequence: int | None,
    reason: str | None,
    occurred_at: datetime,
    subject: str,
    text: str,
    vcenter_name: str | None,
    include_details: bool,
    link: str | None,
    format: WebhookFormat = "json",
) -> str:
    """送信待ちに保存する本文。再送でも作り直さない。``format`` は送り先の設定の値。

    既定（``include_details`` が偽）では、対象・vCenter・イベントの本文を含みうる項目を入れず、件名もルール名だけで
    作り直す。``subject``・``text`` はメールと同じ件名と本文で、詳細を足すときだけ使う。
    """
    resource = pending.extra_context.get("resource_label") or pending.entity_name
    omitted_count = pending.extra_context.get("omitted_count", 0)
    if format != "json":
        details = (("対象", resource), ("vCenter", vcenter_name if pending.vcenter_id else None), ("件名", subject))
        message = ChatMessage(
            state=pending.state, reason=reason, rule_name=pending.rule_name, alert_level=pending.alert_level,
            occurred_at=as_utc(occurred_at), omitted_count=omitted_count,
            ids=(("通知", delivery_id), ("アラート", alert_uid), ("番号", sequence)), link=link,
            details=details if include_details else (), text=text if include_details else "",
        )
        return _dump(teams_body(message) if format == "teams" else slack_body(message))
    body: dict[str, Any] = {
        "version": WEBHOOK_BODY_VERSION,
        "delivery_id": delivery_id,
        "alert_uid": _string(alert_uid),
        "sequence": sequence,
        "event": pending.state,
        "reason": reason,
        "occurred_at": as_utc(occurred_at).isoformat(),
        "rule": {"name": pending.rule_name},
        "alert_level": pending.alert_level,
        "fired_at": as_utc(pending.fired_at).isoformat(),
        "resolved_at": as_utc(pending.resolved_at).isoformat() if pending.resolved_at else None,
        "omitted_count": omitted_count,
        "subject": f"[{pending.state.upper()}] {pending.rule_name}",
    }
    if link is not None:
        body["link"] = link
    if not include_details:
        return _dump(body)
    body |= {
        "rule": {"id": pending.rule_id, "name": pending.rule_name, "type": pending.rule_type},
        "context_key": pending.context_key,
        "resource": _clip(resource),
        "vcenter": {"id": str(pending.vcenter_id), "name": _clip(vcenter_name)} if pending.vcenter_id else None,
        "subject": _clip(subject),
    }
    return _dump(body | {"text": _fit(body, text)})


def _string(value: uuid.UUID | None) -> str | None:
    return None if value is None else str(value)


def _clip(value: str | None) -> str | None:
    if value is None or len(value) <= _MAX_LABEL_CHARS:
        return value
    return f"{value[:_MAX_LABEL_CHARS - 1]}…"


def _dump(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _fit(body: dict[str, Any], text: str) -> str:
    """全体が上限に収まるように切った ``text``。長さは、JSON にした後のバイト数で測る。"""
    room = MAX_WEBHOOK_BODY_BYTES - _size(body | {"text": ""})

    def fits(value: str) -> bool:
        return _size(value) - 2 <= room  # 引用符の分は、``room`` で引いてある。

    # 1 文字は 1 バイト以上なので、上限より長い分は測らずに落とせる。
    if len(text) <= room and fits(text):
        return text
    low, high = 0, min(len(text), room)
    while low < high:
        middle = (low + high + 1) // 2
        if fits(text[:middle] + _CUT_MARK):
            low = middle
        else:
            high = middle - 1
    return text[:low] + _CUT_MARK


def _size(value: object) -> int:
    return len(_dump(value).encode("utf-8"))
