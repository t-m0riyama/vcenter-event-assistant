from vcenter_event_assistant.services.alerting.notification.renderer import NotificationRenderer
from vcenter_event_assistant.db.models import AlertRule, AlertState
from vcenter_event_assistant.settings import get_settings
from datetime import datetime, timezone

def test_render_firing_alert():
    renderer = NotificationRenderer(get_settings())
    rule = AlertRule(name="High CPU", rule_type="metric_threshold")
    state = AlertState(
        state="firing",
        context_key="host-123",
        fired_at=datetime(2026, 4, 23, 10, 0, 0, tzinfo=timezone.utc)
    )
    # config 等のコンテキストデータ
    context = {
        "rule_name": rule.name,
        "state": state.state,
        "context_key": state.context_key,
        "fired_at": state.fired_at,
        "details": "Usage is 95%"
    }
    
    subject, body = renderer.render(rule, state, context)

    assert "[FIRING]" in subject
    assert "[warning]" in subject
    assert "High CPU" in subject
    assert "High CPU" in body
    assert "FIRING" in body.upper()
    assert "警告" in body
    assert "host-123" in body
    assert "95%" in body

def test_render_resolved_alert():
    renderer = NotificationRenderer(get_settings())
    rule = AlertRule(name="High CPU", rule_type="metric_threshold")
    state = AlertState(
        state="resolved",
        context_key="host-123",
        fired_at=datetime(2026, 4, 23, 10, 0, 0, tzinfo=timezone.utc),
        resolved_at=datetime(2026, 4, 23, 11, 0, 0, tzinfo=timezone.utc)
    )
    context = {
        "rule_name": rule.name,
        "state": state.state,
        "context_key": state.context_key,
        "fired_at": state.fired_at,
        "resolved_at": state.resolved_at,
        "details": "Usage is now 20%"
    }
    
    subject, body = renderer.render(rule, state, context)

    assert "[RESOLVED]" in subject
    assert "[warning]" in subject
    assert "High CPU" in subject
    assert "RESOLVED" in body.upper()
    assert "警告" in body
    assert "Usage is now 20%" in body


def test_render_stale_alert():
    renderer = NotificationRenderer(get_settings())
    rule = AlertRule(name="High CPU", rule_type="metric_threshold")
    state = AlertState(
        state="stale",
        context_key="host-123",
        fired_at=datetime(2026, 4, 23, 10, 0, 0, tzinfo=timezone.utc),
    )
    context = {
        "rule_name": rule.name,
        "state": state.state,
        "context_key": state.context_key,
        "fired_at": state.fired_at,
        "details": "Metric data is outdated",
    }

    subject, body = renderer.render(rule, state, context)

    assert "[STALE]" in subject
    assert "STALE" in body.upper()
    assert "Metric data is outdated" in body


def _stale(**context) -> tuple[str, str]:
    fired_at = datetime(2026, 4, 23, 10, 0, 0, tzinfo=timezone.utc)
    return NotificationRenderer(get_settings()).render(
        AlertRule(name="r", rule_type="metric_threshold"),
        AlertState(state="stale", context_key="host-123", fired_at=fired_at),
        {"rule_name": "r", "context_key": "host-123", "fired_at": fired_at, "details": "d", **context},
    )


def test_stale_reason_defaults_to_the_metric_text():
    assert _stale()[1].splitlines()[0] == "Alert is STALE (metric data is outdated)."


def test_stale_reason_can_be_given():
    subject, body = _stale(stale_reason="state has not been observed for 30 minutes")
    assert subject == "[STALE][warning] r - host-123"
    assert body.splitlines()[0] == "Alert is STALE (state has not been observed for 30 minutes)."
    assert "metric data" not in body
