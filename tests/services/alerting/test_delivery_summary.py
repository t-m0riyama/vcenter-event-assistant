"""履歴の列に入れる、配送のまとめ（Issue #576 の PR E1b。計画書 2.5「履歴のまとめ」の表）。"""

from datetime import datetime, timedelta, timezone

import pytest

from vcenter_event_assistant.db.models import AlertDelivery, AlertHistory
from vcenter_event_assistant.services.alerting import notification_outbox as outbox

T0 = datetime(2026, 12, 25, 3, 0, tzinfo=timezone.utc)
SOON, LATER = T0 + timedelta(minutes=1), T0 + timedelta(minutes=5)


def _delivery(
    status: str, attempts: int = 0, *, error: str | None = None, next_at: datetime | None = None,
    last_at: datetime | None = None, name: str = "email", mock: bool = False,
) -> AlertDelivery:
    return AlertDelivery(
        channel="email" if name == "email" else "webhook", destination=name, is_mock=mock, status=status,
        attempt_count=attempts, error_message=error, next_attempt_at=next_at, last_attempt_at=last_at,
    )


def _summary(*deliveries: AlertDelivery) -> AlertHistory:
    history = AlertHistory(notified_at=T0)
    outbox._write_history(history, list(deliveries))
    assert history.notified_at == T0  # 進めるのは、試行の開始だけ。
    return history


@pytest.mark.parametrize(
    ("status", "attempts", "mock", "channel", "success"),
    [
        ("pending", 0, False, "email", None),
        ("pending", 1, False, "email", None),  # 1 回目の試行の途中。
        ("pending", 0, True, "mock", None),
        ("retrying", 3, False, "email", False),
        ("retrying", 1, True, "mock", False),
        ("succeeded", 2, False, "email", True),
        ("succeeded", 1, True, "mock", True),
        ("failed", 0, False, "email", False),
        ("failed", 9, True, "mock", False),
        ("skipped", 0, False, "none", None),
        ("skipped", 1, True, "none", None),
    ],
)
def test_one_delivery_is_copied_as_is(status, attempts, mock, channel, success) -> None:
    history = _summary(_delivery(status, attempts, error="理由: そのまま", next_at=SOON, last_at=T0, mock=mock))
    assert (history.delivery_status, history.channel, history.success) == (status, channel, success)
    assert (history.attempt_count, history.error_message) == (attempts, "理由: そのまま")
    assert (history.next_attempt_at, history.last_attempt_at) == (SOON, T0)


@pytest.mark.parametrize(
    ("mail", "webhook", "status", "success"),
    [
        # 残りがある。
        (("pending", 0), ("pending", 0), "pending", None),
        (("pending", 1), ("pending", 0), "retrying", None),
        (("retrying", 1), ("pending", 0), "retrying", False),
        (("retrying", 2), ("retrying", 1), "retrying", False),
        (("succeeded", 1), ("pending", 0), "retrying", None),
        (("succeeded", 1), ("retrying", 1), "retrying", False),
        (("failed", 5), ("pending", 0), "retrying", False),
        (("failed", 5), ("retrying", 1), "retrying", False),
        # 登録の時点で決まったメール（SMTP の未設定、ヘッダーの誤り）は、試みていない。
        (("skipped", 0), ("pending", 0), "pending", None),
        (("failed", 0), ("pending", 0), "pending", False),
        (("skipped", 0), ("retrying", 1), "retrying", False),
        # 終わった。
        (("succeeded", 1), ("succeeded", 3), "succeeded", True),
        (("succeeded", 1), ("failed", 4), "failed", False),
        (("failed", 0), ("failed", 4), "failed", False),
        (("skipped", 0), ("succeeded", 1), "succeeded", True),
        (("skipped", 0), ("failed", 4), "failed", False),
        (("skipped", 0), ("skipped", 0), "skipped", None),
    ],
)
def test_two_deliveries_are_summarized(mail, webhook, status, success) -> None:
    for pair in ((mail, webhook), (webhook, mail)):
        history = _summary(_delivery(*pair[0]), _delivery(*pair[1], name="ops"))
        assert (history.delivery_status, history.success, history.channel) == (status, success, "multiple")
        assert history.attempt_count == max(mail[1], webhook[1])


def test_times_and_counts_of_several_deliveries() -> None:
    """次の時刻は残りの最も早いもの、最後の時刻は最も遅いもの。SQLite から読んだ、時差の無い時刻も混ざる。"""
    history = _summary(
        _delivery("succeeded", 4, last_at=LATER),
        _delivery("retrying", 2, next_at=LATER, last_at=T0.replace(tzinfo=None), name="ops"),
        _delivery("pending", 0, next_at=SOON.replace(tzinfo=None), name="chat"),
    )
    assert history.attempt_count == 4
    assert (history.next_attempt_at, history.last_attempt_at) == (SOON.replace(tzinfo=None), LATER)
    done = _summary(_delivery("succeeded", 1, last_at=T0), _delivery("failed", 2, last_at=SOON, name="ops"))
    assert (done.next_attempt_at, done.last_attempt_at) == (None, SOON)


@pytest.mark.parametrize(
    ("deliveries", "message"),
    [
        ([("succeeded", 1, None), ("failed", 2, "HTTP 500")], "ops: HTTP 500"),
        ([("failed", 2, "smtp down"), ("retrying", 1, "HTTP 500")], "email: smtp down\nops: HTTP 500"),
        ([("retrying", 2, "smtp down"), ("succeeded", 1, None)], "email: smtp down"),
        ([("failed", 1, None), ("succeeded", 1, None)], "email"),
        ([("succeeded", 1, "warning"), ("succeeded", 1, None)], None),
        ([("skipped", 0, "SMTP_HOST is not set"), ("succeeded", 1, None)], None),
        ([("skipped", 0, "SMTP_HOST is not set"), ("failed", 1, "HTTP 500")], "ops: HTTP 500"),
        # 全部が未送信なら、理由はほかに出る所が無い。
        ([("skipped", 0, "SMTP_HOST is not set"), ("skipped", 0, "no such name")],
         "email: SMTP_HOST is not set\nops: no such name"),
    ],
    ids=["one-failed", "failed-and-retrying", "retrying", "no-reason", "succeeded", "skipped-ok", "skipped-failed",
         "all-skipped"],
)
def test_error_message_names_the_failed_destinations(deliveries, message) -> None:
    rows = [
        _delivery(status, attempts, error=error, name=name)
        for (status, attempts, error), name in zip(deliveries, ("email", "ops"), strict=True)
    ]
    assert _summary(*rows).error_message == message
