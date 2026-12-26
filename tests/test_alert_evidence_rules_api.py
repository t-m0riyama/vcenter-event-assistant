"""発火時の材料（Issue #577 の PR E1c）の設定 ``config.capture_evidence`` を、ルールの API で受け付ける。

決めたこと（計画書の PR E1c）:

- 3 種類のルールのどれでも真偽を受け付ける（どれも今の経路で材料を集められる）。真偽でない値は 422。
- 変更（PATCH）の ``config`` に ``capture_evidence`` が無いときは、今の値を保つ。外すのは明示の ``false`` だけ。
- 読み込み（import）はファイルを正とする置き換えで、欄の無い古い形は ``false`` と同じ（オフ）。
- 監査は、作成・変更で送った値（と結果）と、読み込みで切り替わったルールの数を残す。名前と ``config`` は書かない。

PostgreSQL の側は CI の ``-k postgres`` で流す（``incident_db`` が ``VEA_TEST_POSTGRES_URL`` を読み、無ければ skip）。
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient

pytestmark = pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)

AUDIT = "vcenter_event_assistant.audit"
CONFIGS: dict[str, dict] = {
    "metric_threshold": {"metric_key": "cpu", "threshold": 90},
    "event_pattern": {"pattern_ids": ["pdl"], "cooldown_minutes": 10},
    "event_score": {"threshold": 60},
}


def _entry(rule_type: str, name: str | None = None, **extra) -> dict:
    return {
        "name": name or f"Evidence {rule_type}", "rule_type": rule_type, "alert_level": "warning",
        "config": {**CONFIGS[rule_type], **extra},
    }


async def _create(client: AsyncClient, rule_type: str = "metric_threshold", name: str | None = None, **extra) -> dict:
    response = await client.post("/api/alerts/rules", json=_entry(rule_type, name, **extra))
    assert response.status_code == 201, response.text
    return response.json()


async def _rules(client: AsyncClient) -> dict[str, dict]:
    return {rule["name"]: rule for rule in (await client.get("/api/alerts/rules")).json()}


async def _patch(client: AsyncClient, rule: dict, **body):
    return await client.patch(f"/api/alerts/rules/{rule['id']}", json={"revision": rule["revision"], **body})


def _audit_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == AUDIT and "alert_rule.capture_evidence" in r.getMessage()]


# ---- 受け付ける値 -------------------------------------------------------------------------------


@pytest.mark.parametrize("value", [True, False])
@pytest.mark.parametrize("rule_type", list(CONFIGS))
async def test_boolean_is_accepted_on_create_patch_and_import(client: AsyncClient, rule_type: str, value: bool):
    created = await _create(client, rule_type, capture_evidence=value)
    assert created["config"] == {**CONFIGS[rule_type], "capture_evidence": value}

    patched = await _patch(client, created, config={**CONFIGS[rule_type], "capture_evidence": not value})
    assert patched.status_code == 200, patched.text
    assert patched.json()["config"]["capture_evidence"] is (not value)

    imported = await client.post("/api/alerts/rules/import", json={"rules": [_entry(rule_type, capture_evidence=value)]})
    assert imported.status_code == 200, imported.text
    assert (await _rules(client))[created["name"]]["config"] == {**CONFIGS[rule_type], "capture_evidence": value}


@pytest.mark.parametrize("value", ["true", 1, 0, None, [], {}])
async def test_non_boolean_is_rejected_everywhere(client: AsyncClient, value):
    """"true" や 1 を黙って無効（集めるのは True そのものだけ）にしないよう断る。変更は版が合っていても 422。"""
    invalid = _entry("metric_threshold", capture_evidence=value)
    assert (await client.post("/api/alerts/rules", json=invalid)).status_code == 422
    assert (await client.post("/api/alerts/rules/import", json={"rules": [invalid]})).status_code == 422
    created = await _create(client)
    patched = await _patch(client, created, config=invalid["config"])
    assert patched.status_code == 422
    assert "capture_evidence" in patched.text
    assert [rule["config"] for rule in (await _rules(client)).values()] == [CONFIGS["metric_threshold"]]


async def test_only_admin_can_set_it(incident_db, open_client) -> None:
    for role in ("viewer", "operator"):
        async with open_client(role, username=f"evidence-{role}") as other:
            response = await other.post("/api/alerts/rules", json=_entry("event_score", capture_evidence=True))
            assert response.status_code == 403


# ---- 今の画面（capture_evidence を知らない）の編集で外れない・付かない ------------------------------------


async def test_screen_shaped_patch_keeps_the_setting(client: AsyncClient) -> None:
    """今の画面は、設定を変えたときだけ ``{...rule.config, 変えた項目}`` を送り、ほかの変更では config を送らない。"""
    rule = await _create(client, capture_evidence=True)
    other = await _create(client, name="Without")
    (row,) = [r for r in (await client.get("/api/alerts/rules")).json() if r["id"] == rule["id"]]
    edited = await _patch(client, row, config={**row["config"], "threshold": 70})
    assert edited.status_code == 200
    assert edited.json()["config"] == {"metric_key": "cpu", "threshold": 70, "capture_evidence": True}
    renamed = await _patch(client, edited.json(), name="Renamed", is_enabled=False)
    assert renamed.json()["config"]["capture_evidence"] is True
    # 欄の無いルールを同じ形で編集しても、付かない。
    untouched = await _patch(client, other, config={**other["config"], "threshold": 70})
    assert untouched.json()["config"] == {"metric_key": "cpu", "threshold": 70}


async def test_config_without_the_key_keeps_the_setting_and_explicit_false_turns_it_off(client: AsyncClient) -> None:
    rule = await _create(client, capture_evidence=True)
    kept = await _patch(client, rule, config={"metric_key": "mem", "threshold": 80})
    assert kept.json()["config"] == {"metric_key": "mem", "threshold": 80, "capture_evidence": True}
    off = await _patch(client, kept.json(), config={"metric_key": "mem", "threshold": 80, "capture_evidence": False})
    assert off.json()["config"]["capture_evidence"] is False
    # オフのルールに欄の無い config を送っても、オンにはならない。
    still_off = await _patch(client, off.json(), config={"metric_key": "mem", "threshold": 81})
    assert still_off.json()["config"] == {"metric_key": "mem", "threshold": 81}


async def test_event_pattern_keeps_the_setting_while_its_ids_are_deduplicated(client: AsyncClient) -> None:
    """種類ごとの正規化（障害パターンの重複の除去）と、欄の保持が同じ更新で両方効く。"""
    rule = await _create(client, "event_pattern", capture_evidence=True)
    patched = await _patch(client, rule, config={"pattern_ids": ["pdl", "pdl"], "cooldown_minutes": 20})
    assert patched.json()["config"] == {"pattern_ids": ["pdl"], "cooldown_minutes": 20, "capture_evidence": True}


async def test_stale_revision_after_a_toggle_is_a_conflict(client: AsyncClient) -> None:
    """古い版を持つ画面は、別の人が切り替えた後に保存できない（409）。切り替えた値は残る。"""
    stale = await _create(client)
    turned = await _patch(client, stale, config={**stale["config"], "capture_evidence": True})
    assert turned.status_code == 200
    late = await _patch(client, stale, config={**stale["config"], "threshold": 50})
    assert late.status_code == 409
    assert (await _rules(client))[stale["name"]]["config"]["capture_evidence"] is True


# ---- 出力・読み込み ------------------------------------------------------------------------------


async def test_export_and_import_round_trip_keeps_true_false_and_absent(client: AsyncClient) -> None:
    await _create(client, name="On", capture_evidence=True)
    await _create(client, name="Off", capture_evidence=False)
    await _create(client, name="Absent")
    # 画面の出力（buildAlertRulesExportPayload）と同じ項目。
    exported = [
        {key: rule[key] for key in ("name", "rule_type", "is_enabled", "alert_level", "config")}
        for rule in (await client.get("/api/alerts/rules")).json()
    ]
    for rule in (await client.get("/api/alerts/rules")).json():
        assert (await client.delete(f"/api/alerts/rules/{rule['id']}")).status_code == 204
    assert (await client.post("/api/alerts/rules/import", json={"rules": exported})).status_code == 200
    configs = {name: rule["config"] for name, rule in (await _rules(client)).items()}
    assert configs == {
        "On": {**CONFIGS["metric_threshold"], "capture_evidence": True},
        "Off": {**CONFIGS["metric_threshold"], "capture_evidence": False},
        "Absent": CONFIGS["metric_threshold"],
    }


async def test_old_file_without_the_key_turns_it_off_and_is_audited(client: AsyncClient, caplog) -> None:
    """読み込みはファイルを正とする。欄の無い古い形で上書きするとオフになり、その数が監査に残る。"""
    rule = await _create(client, name="Old", capture_evidence=True)
    caplog.set_level("INFO", logger=AUDIT)
    caplog.clear()
    old = [_entry("metric_threshold", "Old"), _entry("event_score", "New")]
    assert (await client.post("/api/alerts/rules/import", json={"rules": old})).status_code == 200
    rules = await _rules(client)
    assert rules["Old"]["config"] == CONFIGS["metric_threshold"]
    assert rules["New"]["config"] == CONFIGS["event_score"]
    assert rules["Old"]["id"] == rule["id"]
    (line,) = _audit_lines(caplog)
    assert "operation=import" in line and "enabled=0" in line and "disabled=1" in line


async def test_import_without_overwrite_does_not_switch_and_is_not_audited(client: AsyncClient, caplog) -> None:
    await _create(client, name="Kept")
    caplog.set_level("INFO", logger=AUDIT)
    caplog.clear()
    body = {"overwrite_existing": False, "rules": [_entry("metric_threshold", "Kept", capture_evidence=True)]}
    assert (await client.post("/api/alerts/rules/import", json=body)).status_code == 200
    assert (await _rules(client))["Kept"]["config"] == CONFIGS["metric_threshold"]
    assert _audit_lines(caplog) == []


async def test_import_that_turns_rules_on_is_audited(client: AsyncClient, caplog) -> None:
    await _create(client, name="A")
    caplog.set_level("INFO", logger=AUDIT)
    caplog.clear()
    rules = [_entry("metric_threshold", "A", capture_evidence=True), _entry("event_score", "B", capture_evidence=True)]
    assert (await client.post("/api/alerts/rules/import", json={"rules": rules})).status_code == 200
    (line,) = _audit_lines(caplog)
    assert "enabled=2" in line and "disabled=0" in line


# ---- 監査 --------------------------------------------------------------------------------------


async def test_sent_values_are_audited_without_names_or_config(client: AsyncClient, caplog) -> None:
    caplog.set_level("INFO", logger=AUDIT)
    caplog.clear()
    await _create(client, name="Plain")
    assert _audit_lines(caplog) == []  # 送らなければ残さない

    rule = await _create(client, name="Secret-name-evidence", capture_evidence=True)
    off = await _patch(client, rule, config={**rule["config"], "capture_evidence": False})
    await _patch(client, off.json(), config={"metric_key": "cpu", "threshold": 10})  # 欄なし（保つ）は残さない
    lines = _audit_lines(caplog)
    assert len(lines) == 2
    assert f"operation=create rule_id={rule['id']} enabled=True" in lines[0]
    assert f"operation=update rule_id={rule['id']} enabled=False" in lines[1]
    assert all("username=test-admin" in line for line in lines)
    text = "\n".join(lines)
    for leaked in ("Secret-name-evidence", "metric_key", "cpu", "threshold"):
        assert leaked not in text


async def test_rejected_or_conflicting_changes_are_not_audited(client: AsyncClient, caplog) -> None:
    rule = await _create(client)
    turned = await _patch(client, rule, config={**rule["config"], "capture_evidence": True})
    caplog.set_level("INFO", logger=AUDIT)
    caplog.clear()
    assert (await _patch(client, rule, config={**rule["config"], "capture_evidence": False})).status_code == 409
    assert (await _patch(client, turned.json(), config={"capture_evidence": False})).status_code == 422
    assert _audit_lines(caplog) == []


# ---- レビューの指摘（保つ式・読み込みの応答・削除の監査）-------------------------------------------------


@pytest.mark.parametrize(("stored", "kept"), [
    (True, True), (False, False), (None, False), ("true", False), (1, False), ("abc", False), ("absent", False),
])
async def test_only_a_stored_json_true_is_kept_by_a_config_without_the_key(client: AsyncClient, stored, kept) -> None:
    """欄の無い config の変更で保つのは、保存した値が JSON の真偽の true のときだけ（両方の方言で同じ意味）。

    数値の 1・文字列・null は保たない（オフ）。PostgreSQL で文字列を真偽に読み替える失敗（500）も出さない。
    """
    from sqlalchemy import update

    from vcenter_event_assistant.db.models import AlertRule
    from vcenter_event_assistant.db.session import session_scope

    rule = await _create(client, name=f"Stored {stored!r}")
    config = dict(CONFIGS["metric_threshold"]) if stored == "absent" else {
        **CONFIGS["metric_threshold"], "capture_evidence": stored,
    }
    async with session_scope() as session:
        await session.execute(update(AlertRule).where(AlertRule.id == rule["id"]).values(config=config))
    response = await _patch(client, rule, config={"metric_key": "cpu", "threshold": 70})
    assert response.status_code == 200, response.text
    expected = {"metric_key": "cpu", "threshold": 70, **({"capture_evidence": True} if kept else {})}
    assert response.json()["config"] == expected


async def test_import_response_has_the_switched_counts(client: AsyncClient) -> None:
    """読み込みの応答に、材料を集める設定が切り替わったルールの数を返す（画面での表示は PR F）。"""
    await _create(client, name="On", capture_evidence=True)
    await _create(client, name="Off")
    rules = [_entry("metric_threshold", "On"), _entry("metric_threshold", "Off", capture_evidence=True),
             _entry("event_score", "Added", capture_evidence=True)]
    response = await client.post("/api/alerts/rules/import", json={"rules": rules})
    assert response.status_code == 200, response.text
    assert response.json() == {"rules_count": 3, "capture_evidence_enabled": 2, "capture_evidence_disabled": 1,
                               "unknown_notify_targets": []}
    again = await client.post("/api/alerts/rules/import", json={"rules": rules})
    assert again.json() == {"rules_count": 3, "capture_evidence_enabled": 0, "capture_evidence_disabled": 0,
                               "unknown_notify_targets": []}


async def test_deleting_capturing_rules_is_audited_with_counts_only(client: AsyncClient, caplog) -> None:
    """材料を集める設定だったルールの削除（DELETE と、読み込みの消す指定）を、数だけで監査に残す。"""
    secret = await _create(client, name="Secret-delete-name", capture_evidence=True)
    plain = await _create(client, name="Plain-delete")
    await _create(client, name="Gone-by-import", capture_evidence=True)
    await _create(client, name="Gone-plain")
    caplog.set_level("INFO", logger=AUDIT)
    caplog.clear()
    assert (await client.delete(f"/api/alerts/rules/{plain['id']}")).status_code == 204
    assert _audit_lines(caplog) == []  # 集めない設定のルールは残さない
    assert (await client.delete(f"/api/alerts/rules/{secret['id']}")).status_code == 204
    body = {"delete_rules_not_in_import": True, "rules": [_entry("event_score", "Kept")]}
    assert (await client.post("/api/alerts/rules/import", json=body)).status_code == 200
    lines = _audit_lines(caplog)
    assert len(lines) == 2
    assert f"operation=delete rule_id={secret['id']} deleted=1" in lines[0]
    assert "operation=delete deleted=1" in lines[1]
    text = "\n".join(lines)
    assert "Secret-delete-name" not in text and "Gone-by-import" not in text
