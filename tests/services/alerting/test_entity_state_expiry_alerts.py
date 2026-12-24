"""期限の状態のアラート（ホストの証明書・vCenter の証明書・ライセンス。Issue #576 の計画書 2.3・2.6、PR C2）。

状態の記録は、同期が使う保存の関数（``persist_entity_states``）で残す。時計とルールは ``test_entity_state_alerts.py`` の
``World`` を共に使う。PostgreSQL は ``VEA_TEST_POSTGRES_URL`` が専用のテスト DB を指すときだけ流す。
"""
# ruff: noqa: F811
# （fixture の world を import し、テストの引数で受けるため）

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, update

from tests.services.alerting.test_entity_state_alerts import (
    CARRIED,
    HOST,
    VC,
    World,
    _evaluate_while_saving,
    world,  # noqa: F401
)
from vcenter_event_assistant.collectors.entity_state import normalize_license_assignments, utc_text
from vcenter_event_assistant.db.models import (
    AlertHistory,
    AlertNotificationOutbox,
    AlertState,
    IncidentTimelineManualSnapshot,
    InventoryEntityState,
    InventoryObject,
    InventorySyncState,
    VCenter,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services.alerting.alert_eval_common import as_utc
from vcenter_event_assistant.services.alerting.notification_outbox import pending_from_outbox, save_snapshot
from vcenter_event_assistant.services.entity_state import (
    ENTITY_STATE_RULES,
    VCENTER_MOID,
    EntityStateObservation,
    ObservedEntity,
    persist_entity_states,
)

INSTANCE = "11111111-2222-3333-4444-555555555555"
FAR, NEAR = timedelta(days=400), timedelta(days=10)
CONDITIONS = ["host_certificate", "vcenter_certificate", "license"]


def cert(at: datetime | None, status: str = "good") -> dict:
    return {"not_after": at and utc_text(at), "status": status}


def lic(at: datetime | None, **extra) -> dict:
    return {
        "license_name": "vSphere Standard", "edition_key": "CANARY-edition", "evaluation": False, "target": "host",
        "entity_name": "esx01", "expires_at": at and utc_text(at), "expiration": "date" if at else "none", **extra,
    }


async def save(
    world: World, *, certs: dict[str, object] | None = None, tls: object = CARRIED, licenses: object = CARRIED,
    instance: str = "a", vc=VC, summary: dict | None = None,
) -> None:
    """1 回の同期。``CARRIED`` は読めなかったキー（前の行が残る）。``certs`` に無いホストは消えたものとする。"""
    certs = {HOST: CARRIED} if certs is None else certs
    await world.sync({moid: {} for moid in certs}, vc=vc, states=False)
    entities = {}
    for moid, values in {
        **{moid: {("host.certificate", ""): value} for moid, value in certs.items()},
        VCENTER_MOID: {
            ("vcenter.certificate", ""): tls,
            **({("vcenter.license", ""): CARRIED} if licenses is CARRIED else {
                ("vcenter.licenses", ""): summary or {"assignments": len(licenses), "dropped": 0},
                **{("vcenter.license", element): value for element, value in licenses.items()},
            }),
        },
    }.items():
        kind = VCENTER_MOID if moid == VCENTER_MOID else "HostSystem"
        read = {key: value for key, value in values.items() if value is not CARRIED}
        seen = {key for key, _ in read} | ({"vcenter.license"} if licenses is not CARRIED else set())
        entities[moid] = ObservedEntity(
            kind, "vc01" if kind == VCENTER_MOID else "esx01", read,
            carry_over={key for key, rule in ENTITY_STATE_RULES.items() if rule.applies_to(kind)} - seen,
        )
    async with session_scope() as session:
        await persist_entity_states(session, vc, EntityStateObservation(instance, world.now, world.now, entities))


async def observe(world: World, condition: str, at: datetime | None, *, read: bool = True) -> None:
    """その条件の対象が 1 つだけの同期。``read=False`` は読めなかった回。"""
    values = {
        "host_certificate": lambda: {"certs": {HOST: cert(at)}},
        "vcenter_certificate": lambda: {"tls": {"not_after": at and utc_text(at), "source": "tls_peer"}},
        "license": lambda: {"licenses": {HOST: lic(at)}},
    }[condition]()
    await save(world, **(values if read else {}))


async def rows(world: World) -> list[str]:
    """通知履歴の「状態/段」。知らせなかった行には理由を付ける。"""
    async with session_scope() as session:
        found = await session.execute(
            select(AlertHistory.state, AlertHistory.stage, AlertHistory.notify_reason).order_by(AlertHistory.id)
        )
        return [state + (f"/{stage}" if stage else "") + (f":{why}" if why else "") for state, stage, why in found]


# --- 状態の移り方と段 ---

E, X, R = "firing/expiring", "firing/expired", "resolved"
SEQUENCES = [
    # 10 分ごとの観測。F は先、E は近い、X は切れた、U は読めない。最後の状態と段、履歴
    ("F", None, None, []),
    ("U", None, None, []),
    ("E", "firing", "expiring", [E]),  # 期限は揺れないので、1 回の観測で決める
    ("X", "firing", "expired", [X]),  # いきなり切れていても 1 通
    ("EEE", "firing", "expiring", [E]),
    ("EXX", "firing", "expired", [E, X]),
    ("XE", "firing", "expiring", [X]),  # 段が戻っても知らせない
    ("XEX", "firing", "expired", [X, X]),
    ("EF", "resolved", None, [E, R]),
    ("EFF", "resolved", None, [E, R]),
    ("EFE", "firing", "expiring", [E, R, E]),
    ("XFE", "firing", "expiring", [X, R, E]),
    ("EUU", "firing", "expiring", [E]),
    ("EUF", "resolved", None, [E, R]),
    ("EUUU", "stale", "expiring", [E, "stale/expiring"]),
    ("EUUUE", "firing", "expiring", [E, "stale/expiring"]),
    ("EUUUX", "firing", "expired", [E, "stale/expiring", X]),  # 切れたことは、まだ知らせていない
    ("XUUUE", "firing", "expiring", [X, "stale/expired"]),
    ("EUUUF", "resolved", None, [E, "stale/expiring", R]),
    ("EUUUEUUU", "stale", "expiring", [E, "stale/expiring"]),
    ("EUUUXUUU", "stale", "expired", [E, "stale/expiring", X, "stale/expired"]),
]


# ライセンスの解消と段の戻りは、2 回続けた観測で決める（``CANDIDATE`` は、その 1 回目が残っていること）。
CANDIDATE = object()
LICENSE_SEQUENCES = [
    ("EF", "firing", "expiring", [E], CANDIDATE),
    ("EFU", "firing", "expiring", [E], CANDIDATE),
    ("EFUF", "resolved", None, [E, R], None),
    ("EFEF", "firing", "expiring", [E], CANDIDATE),
    ("XFXFX", "firing", "expired", [X], None),  # 途中の 1 回で段を消さないので、もう一度知らせない
    ("EFX", "firing", "expired", [E, X], None),
    ("EUUUF", "stale", "expiring", [E, "stale/expiring"], CANDIDATE),
    ("XE", "firing", "expired", [X], CANDIDATE),
    ("XEXEXEX", "firing", "expired", [X], None),
    ("XEUE", "firing", "expiring", [X], None),
    ("XUUUE", "firing", "expired", [X, "stale/expired"], CANDIDATE),
    ("XEF", "firing", "expired", [X], CANDIDATE),  # 段の戻りの 1 回目は、解消の 1 回目に数えない
    ("XEUF", "firing", "expired", [X], CANDIDATE),
    ("XEFF", "resolved", None, [X, R], None),
    ("XFE", "firing", "expiring", [X], None),  # どちらの回にも切れたものは無いので、段は戻す
    ("XFEF", "firing", "expiring", [X], CANDIDATE),
]


@pytest.mark.parametrize("condition", CONDITIONS)
async def test_expiry_transitions(world: World, condition: str) -> None:
    await world.rule(config={"conditions": [condition]})
    cases = [(*case, None) for case in SEQUENCES]
    if condition == "license":
        cases = [
            ((steps.replace("E", "EE") if steps[0] == "X" else steps).replace("F", "FF"), *rest) for steps, *rest in cases
        ] + LICENSE_SEQUENCES
    for steps, state, stage, history, candidate in cases:
        async with session_scope() as session:
            for table in (AlertNotificationOutbox, AlertHistory, AlertState, InventoryEntityState, InventorySyncState):
                await session.execute(delete(table))
        await world.rule()
        for step in steps:
            world.now += timedelta(minutes=10)
            left = {"F": FAR, "E": NEAR, "X": -NEAR, "U": FAR}[step]
            await observe(world, condition, world.now + left, read=step != "U")
            await world.evaluate()
        found = list((await world.states()).values())
        assert [(row.state, row.stage, row.candidate_since is not None) for row in found] == (
            [(state, stage, candidate is CANDIDATE)] if state else []
        ), steps
        assert await rows(world) == history, steps


async def test_the_same_observation_moves_to_the_next_stage_when_the_time_comes(world: World) -> None:
    """残りの日数は評価の時刻で決める。期限ちょうどまでは有効で、暦の日付や時刻帯では切らない。"""
    await world.rule(config={"conditions": ["host_certificate"], "expiry_days": 1})
    expires = world.now + timedelta(days=1, seconds=1)
    await observe(world, "host_certificate", expires)
    await world.evaluate()
    assert await rows(world) == []
    world.now += timedelta(seconds=1)
    await world.rule()
    await world.evaluate()
    assert await rows(world) == [E]
    first = await world.state()
    assert "残り 1 日。" in (await world.mails())[-1][1]
    world.now = expires - timedelta(minutes=10)
    await observe(world, "host_certificate", expires)
    await world.evaluate()
    world.now = expires
    await world.evaluate()
    assert await rows(world) == [E]
    world.now += timedelta(seconds=1)
    await world.rule()
    assert await world.evaluate() == (1, 0)
    assert await rows(world) == [E, X]
    state = await world.state()
    # 段が進んだ通知は、進んだときの時刻で残す（履歴・タイムライン・スナップショットが 1 日前に並ばない）
    assert state.id == first.id and as_utc(state.fired_at) == world.now
    async with session_scope() as session:
        assert [as_utc(at) for at in await session.scalars(select(AlertHistory.occurred_at).order_by(AlertHistory.id))][-1] == world.now


async def test_days_come_from_the_rule_or_the_setting(world: World) -> None:
    """日数を減らして当たらなくなったときも、期限が延びたとは書かない。"""
    condition = {"conditions": ["license"]}
    expires = world.now + timedelta(days=20, hours=1)
    world.settings = world.settings.model_copy(update={"inventory_state_expiry_warn_days": 15})
    await world.rule(config=condition)
    await observe(world, "license", expires)
    await world.evaluate()
    assert await rows(world) == []
    await world.rule(config={**condition, "expiry_days": 21})
    await world.evaluate()
    assert "残り 20 日。しきい値 21 日" in (await world.mails())[-1][1]
    await world.rule(config={**condition, "expiry_days": 19})
    await world.evaluate(10)
    await observe(world, "license", expires)
    await world.evaluate(10)
    assert await rows(world) == [E, R]
    body = (await world.mails())[-1][1]
    assert f"期限: {expires:%Y-%m-%d %H:%M:%S} UTC" in body and "しきい値 19 日" in body
    assert not [word for word in ("延び", "更新") if word in body]


@pytest.mark.parametrize("days", [0, 3651, True, "30", 1.5, None])
async def test_unusable_days_in_the_database_fall_back_to_the_setting(world: World, caplog, days) -> None:
    await world.rule(config={"conditions": ["license"], "expiry_days": days})
    await observe(world, "license", world.now + NEAR)
    with caplog.at_level(logging.WARNING, logger="vcenter_event_assistant"):
        assert await world.evaluate() == (1, 0)
    assert "expiry_days" in caplog.text


async def test_unusual_values_are_unknown_and_do_not_stop_the_rule(world: World) -> None:
    await world.rule(config={"conditions": CONDITIONS})
    good = world.now + NEAR
    await save(world, certs={HOST: cert(good), "host-2": cert(good), "host-3": cert(good)}, licenses={"a": lic(good), "b": lic(good)})
    await world.evaluate(10)
    assert await rows(world) == [E] * 5
    far = {"not_after": "9999-12-31T23:59:59-14:00", "status": "good"}
    await save(
        world, certs={HOST: far, "host-2": {"not_after": 5, "status": "good"}, "host-3": {"not_after": "2026-99-01"}},
        licenses={"a": lic(None, expiration="unreadable"), "b": lic(None, expiration="date")},
    )
    await world.evaluate(10)
    assert await rows(world) == [E] * 5  # 読めないだけでは、期限が延びたとみなさない
    assert {row.state for row in (await world.states()).values()} == {"firing"}


# --- 行に入れる値と、件名・本文 ---


async def test_rows_and_texts_for_each_target(world: World) -> None:
    await world.rule(config={"conditions": CONDITIONS})
    near, past = world.now + NEAR, world.now - NEAR
    values = dict(
        certs={HOST: cert(near), "host-2": cert(None, "expired"), "host-3": cert(None, "expiring")}, tls={"not_after": utc_text(near), "source": "tls_peer"},
        licenses={
            INSTANCE: lic(past, target="vcenter", entity_name="CANARY-display", license_name="vCenter Standard"),
            HOST: lic(near, license_name="Evaluation Mode", evaluation=True),  # 同じホストの 2 件は、1 件にまとめる
            f"{HOST}#2": lic(near, license_name="vSAN"),
            "domain-c1": lic(near, target="cluster", entity_name="cl01"),
            "99999999-2222-3333-4444-555555555555": lic(near, target="other", entity_name="別の製品"),
            "88888888-2222-3333-4444-555555555555": lic(near, target="other", entity_name="88888888-2222-3333-4444-555555555555"),
        },
    )
    await save(world, **values)
    await world.evaluate()
    world.now += timedelta(minutes=10)  # vCenter の判定だけの証明書は、2 回目の観測で発火する
    await save(world, **values)
    await world.evaluate()
    states = await world.states()
    prefix = f"{VC}:{VCENTER_MOID}"
    assert {key: (row.entity_moid, row.entity_name, row.condition, row.stage, row.resource_label) for key, row in states.items()} == {
        f"{VC}:{HOST}:host_certificate": (HOST, "esx01", "host_certificate", "expiring", "esx01（vc01）"),
        f"{VC}:host-2:host_certificate": ("host-2", "esx01", "host_certificate", "expired", "esx01（vc01）"),
        f"{VC}:host-3:host_certificate": ("host-3", "esx01", "host_certificate", "expiring", "esx01（vc01）"),
        f"{prefix}:vcenter_certificate": (None, None, "vcenter_certificate", "expiring", "vc01"),
        f"{prefix}:license:{INSTANCE}": (None, None, "license", "expired", "vc01"),
        f"{prefix}:license:{HOST}": (HOST, "esx01", "license", "expiring", "esx01（vc01）"),
        f"{prefix}:license:domain-c1": ("domain-c1", "cl01", "license", "expiring", "cl01（vc01）"),
        f"{prefix}:license:99999999-2222-3333-4444-555555555555": (None, None, "license", "expiring", "別の製品（vc01）"),
        f"{prefix}:license:88888888-2222-3333-4444-555555555555": (None, None, "license", "expiring", "vc01"),
    }
    assert {row.vcenter_id for row in states.values()} == {VC}
    assert all(as_utc(row.last_judged_at) == world.now and row.open_targets == ["email"] for row in states.values())
    async with session_scope() as session:
        sent = [row.notification for row in await session.scalars(select(AlertNotificationOutbox))]
    mails = dict(zip([item["context_key"] for item in sent], [body for _, body in await world.mails()], strict=True))
    for key, expected in {
        f"{VC}:{HOST}:host_certificate": (
            "条件: ホストの証明書の期限（host_certificate）", "期限が近づいています（残り 10 日。しきい値 30 日）",
            f"期限: {near:%Y-%m-%d %H:%M:%S} UTC", "確かめた時刻: ",
        ),
        f"{VC}:host-2:host_certificate": ("期限が切れています", "期限: 不明（vCenter の判定）"),
        # vCenter の判定では日数を使わないので、しきい値を書かない
        f"{VC}:host-3:host_certificate": ("期限が近づいています\n期限: 不明（vCenter の判定）",),
        f"{prefix}:vcenter_certificate": ("条件: vCenter の証明書の期限（vcenter_certificate）", "接続の相手の証明書", "負荷分散装置"),
        f"{prefix}:license:{INSTANCE}": ("期限が切れています", "ライセンス: vCenter Standard", "割り当て先: vCenter"),
        f"{prefix}:license:{HOST}": (
            "ライセンス: Evaluation Mode（評価版）", "割り当て先: ホスト esx01",
            f"同じ割り当て先で、期限が近いか切れたライセンス:\n- vSAN（期限: {near:%Y-%m-%d %H:%M:%S} UTC）",
        ),
        f"{prefix}:license:domain-c1": ("割り当て先: クラスタ cl01",),
        f"{prefix}:license:99999999-2222-3333-4444-555555555555": ("割り当て先: 別の製品",),
        f"{prefix}:license:88888888-2222-3333-4444-555555555555": ("割り当て先: 名前を読めません",),
    }.items():
        assert not [text for text in expected if text not in mails[key]], (key, mails[key])
    shown = "\n".join([text for mail in await world.mails() for text in mail] + [str(item["extra_context"]) for item in sent])
    assert not [word for word in ("CANARY", str(VC), "-2222-3333-", VCENTER_MOID, "None") if word in shown]


async def test_license_target_does_not_change_the_key(world: World) -> None:
    """割り当て先の種類は関係の観測で決まる。その回だけ分からなくても、別のアラートにしない。"""
    await world.rule(config={"conditions": ["license"]})
    for target in ("host", "other", "host"):
        await save(world, licenses={HOST: lic(world.now + NEAR, target=target)})
        await world.evaluate(10)
    state = await world.state()
    assert (state.entity_moid, state.entity_name, state.state) == (HOST, "esx01", "firing")
    assert await rows(world) == [E]


async def test_replaced_certificate_and_license_resolve_the_same_row(world: World) -> None:
    await world.rule(config={"conditions": ["host_certificate", "license"]})
    await save(world, certs={HOST: cert(world.now - NEAR)}, licenses={HOST: lic(world.now + NEAR, evaluation=True)})
    await world.evaluate(10)
    await save(world, certs={HOST: cert(world.now + FAR)}, licenses={HOST: lic(None, license_name="Enterprise Plus")})
    assert await world.evaluate(10) == (0, 1)  # ライセンスは、もう 1 回続けて読めてから
    await save(world, certs={HOST: cert(world.now + FAR)}, licenses={HOST: lic(None, license_name="Enterprise Plus")})
    assert await world.evaluate(10) == (0, 1)
    assert sorted(await rows(world)) == [X, E, R, R]
    bodies = "\n".join(body for _, body in (await world.mails())[2:])
    assert "ライセンス: Enterprise Plus" in bodies and "期限: なし" in bodies
    assert all(row.open_targets == [] for row in (await world.states()).values())


async def test_snapshot_shows_the_stage_only_in_the_text(world: World) -> None:
    """段は根拠の項目には足さない。履歴が消えた後も、本文（details）で読める。段が進むと別のスナップショットになる。"""
    await world.rule(config={"conditions": ["vcenter_certificate"], "capture_evidence": True})
    for left in (NEAR, -NEAR):
        await observe(world, "vcenter_certificate", world.now + left)
        await world.evaluate(10)
    async with session_scope() as session:
        for row in list(await session.scalars(select(AlertNotificationOutbox).order_by(AlertNotificationOutbox.history_id))):
            await save_snapshot(
                session, pending_from_outbox(row), world.settings, world.now, history_id=row.history_id, now=world.now,
            )
    async with session_scope() as session:
        found = list(await session.scalars(select(IncidentTimelineManualSnapshot).order_by(IncidentTimelineManualSnapshot.timestamp_utc)))
    assert [item.operator_note for item in found] == ["自動スナップショット: 状態 (vc01 / vcenter_certificate)"] * 2
    assert ["期限が近づいています" in found[0].trigger_evidence["details"], "期限が切れています" in found[1].trigger_evidence["details"]] == [True, True]
    assert not any("stage" in item.trigger_evidence for item in found)
    assert {(item.view_request_payload["vcenter_id"], item.view_request_payload["entity_moid"]) for item in found} == {(str(VC), None)}


# --- 評価の途中で、収集の保存が割り込む場面 ---
# vc01 の、同期の記録・ホストの一覧・値の順に 3 回読む。4 番目は、値の問い合わせを 2 つに分けたら落ちるようにするため。


@pytest.mark.parametrize("before", [1, 2, 3, 4])
@pytest.mark.parametrize("condition", CONDITIONS)
async def test_carried_value_is_not_judged_as_new_when_a_save_lands_while_reading(
    world: World, monkeypatch, condition: str, before: int,
) -> None:
    """読む間に保存された回がその対象を読めていなくても、発火も回復もさせず、最後に判定できた時刻を進めない。"""
    await world.rule(config={"conditions": [condition]})
    expires = world.now + NEAR
    await observe(world, condition, expires)
    await world.evaluate()
    judged = as_utc((await world.state()).last_judged_at)
    world.now += timedelta(minutes=10)
    await _evaluate_while_saving(world, monkeypatch, before, lambda: observe(world, condition, None, read=False))
    state = await world.state()
    assert (state.state, as_utc(state.last_judged_at)) == ("firing", judged)
    assert await rows(world) == [E]


@pytest.mark.parametrize("before", [1, 2, 3, 4])
@pytest.mark.parametrize("change", ["renewed", "removed", "instance"])
async def test_saves_that_land_while_reading_the_licenses(world: World, monkeypatch, change: str, before: int) -> None:
    """要素の行と、一覧を読めたかの印は、1 つの問い合わせで読む。分けると、読めなかった回を「割り当てが外れた」と取り違える。"""
    await world.rule(config={"conditions": ["license"]})
    await save(world, licenses={HOST: lic(world.now + NEAR), "host-2": lic(world.now + FAR)})
    await world.evaluate()
    world.now += timedelta(minutes=10)
    await _evaluate_while_saving(world, monkeypatch, before, lambda: save(world, **{
        "renewed": {"licenses": {HOST: lic(world.now + FAR), "host-2": lic(world.now + FAR)}},
        "removed": {"licenses": {"host-2": lic(world.now + FAR)}},
        "instance": {"instance": "b"},  # 別の vCenter になって行が全部消え、ライセンスは読めなかった
    }[change]))
    expected = {"renewed": ("resolved", [E, R]), "removed": ("resolved", [E]), "instance": ("firing", [E])}[change]
    if before == 4:  # 読み終えた後の保存は、次の評価で見る
        assert ((await world.state()).state, await rows(world)) == ("firing", [E])
        await world.evaluate(10)
    if change == "renewed":  # ライセンスの解消は、2 回続けた観測で決める
        assert ((await world.state()).state, await rows(world)) == ("firing", [E])
        world.now += timedelta(minutes=10)
        await save(world, licenses={HOST: lic(world.now + FAR), "host-2": lic(world.now + FAR)})
        await world.evaluate(10)
    assert ((await world.state()).state, await rows(world)) == expected


# --- 収集の応答の揺れ（PR C2 のレビューで再現した場面） ---


def assigned(name: str | None, at: datetime | None = None, *, entity: str | None = HOST, props: bool = True, info: bool = True):
    """``QueryAssignedLicenses`` の 1 件。``props`` は properties が、``info`` は assignedLicense が返ったか。"""
    properties = [SimpleNamespace(key="ProductName", value="x"), *([SimpleNamespace(key="expirationDate", value=at)] if at else [])]
    return SimpleNamespace(entityId=entity, entityDisplayName="esx01", properties=None, assignedLicense=SimpleNamespace(
        name=name, editionKey="esx.ent", properties=properties if props else None,
    ) if info else None)


async def assign(world: World, *assignments) -> None:
    """応答を、収集の正規化に通して保存し、評価する。"""
    reading = normalize_license_assignments(assignments, instance_uuid=INSTANCE, entity_types={HOST: "HostSystem"})
    await save(world, licenses=reading.values, summary=reading.summary)
    await world.evaluate(10)


async def test_another_license_on_the_same_host_does_not_hide_or_repeat_the_expired_one(world: World) -> None:
    """2 件目からの要素（``#2``）は名前の順番で、同じ物の印ではない。1 件 → 2 件 → 1 件でも、鍵と知らせは変わらない。"""
    await world.rule(config={"conditions": ["license"]})
    expired, perpetual = assigned("M", world.now - NEAR), assigned("A")
    for step in ([expired], [expired, perpetual], [perpetual, expired], [expired], [expired, perpetual]):
        await assign(world, *step)
        assert await rows(world) == [X]
    for _ in range(2):
        await assign(world, perpetual)
    assert await rows(world) == [X, R]


async def test_removing_the_first_of_two_licenses_does_not_notify_again(world: World) -> None:
    await world.rule(config={"conditions": ["license"]})
    first, second = assigned("A", world.now + NEAR), assigned("M", world.now - NEAR)
    await assign(world, first, second)
    before = await rows(world)
    for _ in range(2):
        await assign(world, second)
    assert await rows(world) == before == [X]


async def test_order_of_licenses_with_the_same_name_does_not_matter(world: World) -> None:
    await world.rule(config={"conditions": ["license"]})
    pair = [assigned("M", world.now - NEAR), assigned("M", world.now + FAR)]
    for _ in range(4):
        await assign(world, *pair)
        pair.reverse()
    assert await rows(world) == [X]


async def test_missing_license_details_are_not_a_recovery(world: World) -> None:
    await world.rule(config={"conditions": ["license"]})
    expired = assigned("M", world.now - NEAR)
    await assign(world, expired)
    for broken in (assigned("M", info=False), assigned("M", props=False), assigned("M")):
        await assign(world, broken)
        await assign(world, expired)
    assert await rows(world) == [X]
    for _ in range(3):  # ライセンスそのものが返らない間は、何回続いても不明
        await assign(world, assigned("M", info=False))
    assert await rows(world) == [X, "stale/expired"]
    for _ in range(2):  # 無期限のライセンスとは、続けて読めたことで見分ける
        await assign(world, assigned("Enterprise"))
    assert await rows(world) == [X, "stale/expired", R]


async def test_one_unreadable_license_keeps_the_group_unknown(world: World) -> None:
    """切れたほうだけを読めない回が続いても、もう 1 つの期限が先だからといって回復にはしない。"""
    await world.rule(config={"conditions": ["license"]})
    world.now += timedelta(minutes=10)  # 不明の時間は起動の後から数えるので、起動の時刻に左右されないようにする
    far = assigned("A", world.now + FAR)
    await assign(world, far, assigned("M", world.now - NEAR))
    for _ in range(2):
        await assign(world, far, assigned("M", info=False))
    assert await rows(world) == [X, "stale/expired"]


@pytest.mark.parametrize("broken", ["row", "info", "props"])
async def test_expired_license_that_comes_and_goes_beside_a_near_one_is_notified_once(world: World, broken: str) -> None:
    """切れた M が 1 回欠けて、期限の近い A だけが見えても、段を戻さない（戻すと、M が戻るたびに「切れた」が届く）。"""
    await world.rule(config={"conditions": ["license"]})
    expired, near = assigned("M", world.now - NEAR), assigned("A", world.now + NEAR)
    missing = {"row": [], "info": [assigned("M", info=False)], "props": [assigned("M", props=False)]}[broken]
    await assign(world, expired, near)
    fired_at = (await world.state()).fired_at
    for _ in range(3):
        await assign(world, near, *missing)
        await assign(world, expired, near)
    assert await rows(world) == [X]
    assert (await world.state()).fired_at == fired_at


async def test_stage_does_not_go_back_while_a_license_is_unreadable(world: World) -> None:
    await world.rule(config={"conditions": ["license"]})
    expired, near, unreadable = assigned("M", world.now - NEAR), assigned("A", world.now + NEAR), assigned("M", info=False)
    await assign(world, expired, near)
    for _ in range(3):
        await assign(world, near, unreadable)
    # 読めない回をはさむと、1 回目から数え直す
    for step, stage in (([near], "expired"), ([near, unreadable], "expired"), ([near], "expired"), ([near], "expiring")):
        await assign(world, *step)
        assert (await world.state()).stage == stage
    assert await rows(world) == [X]
    await assign(world, expired, near)
    assert await rows(world) == [X, X]  # 戻した後に切れたものは、また知らせる


async def test_near_license_fires_although_another_is_unreadable(world: World) -> None:
    await world.rule(config={"conditions": ["license"]})
    await assign(world, assigned("A", world.now + NEAR), assigned("M", info=False))
    assert await rows(world) == [E]


async def test_stale_text_does_not_show_the_expiry_of_another_license(world: World) -> None:
    """読めなくなったのは切れた M なのに、残る A の期限を「最後に読めた期限」と書かない。"""
    await world.rule(config={"conditions": ["license"]})
    world.now += timedelta(minutes=10)
    far = assigned("A", world.now + FAR)
    await assign(world, assigned("M", world.now - NEAR), far)
    for _ in range(3):
        await assign(world, far, assigned("M", info=False))
    assert await rows(world) == [X, "stale/expired"]
    assert "最後に読めた期限: 記録に残っていません" in (await world.mails())[-1][1].splitlines()


async def test_stale_text_has_the_earliest_expiry_of_the_carried_licenses(world: World) -> None:
    """全部を持ち越しているときは、最も早い期限を書く。期限の無いライセンスがあっても変わらない。"""
    await world.rule(config={"conditions": ["license"]})
    world.now += timedelta(minutes=10)
    first = world.now + NEAR
    await assign(world, assigned("A", world.now + FAR), assigned("B"), assigned("M", first))
    for _ in range(3):
        await save(world)
        await world.evaluate(10)
    assert await rows(world) == [E, "stale/expiring"]
    assert f"最後に読めた期限: {first:%Y-%m-%d %H:%M:%S} UTC" in (await world.mails())[-1][1].splitlines()


async def test_many_licenses_are_cut_in_the_text(world: World) -> None:
    await world.rule(config={"conditions": ["license"]})
    await assign(world, *(assigned(f"L{n:02}", world.now + timedelta(days=1, minutes=n)) for n in range(15)))
    [(_, body)] = await world.mails()
    assert "ライセンス: L00\n" in body and body.count("- L") == 10 and "- ほか 4 件" in body


async def test_partial_answer_for_two_licenses_is_not_a_recovery(world: World) -> None:
    await world.rule(config={"conditions": ["license"]})
    expired, far = assigned("M", world.now - NEAR), assigned("A", world.now + FAR)
    for step in ([expired, far], [far], [expired, far]):
        await assign(world, *step)
    assert await rows(world) == [X]


async def test_status_without_the_date_needs_two_observations(world: World) -> None:
    """期限が 200 日先でも、vCenter の判定は（既定で 240 日前から）expiring。notAfter が 1 回欠けただけで発火しない。"""
    await world.rule(config={"conditions": ["host_certificate"]})
    far, near, past = world.now + timedelta(days=200), world.now + NEAR, world.now - NEAR

    async def read(at: datetime | None, status: str) -> list[str]:
        await save(world, certs={HOST: cert(at, status)})
        await world.evaluate(10)
        return await rows(world)

    for _ in range(2):
        assert await read(far, "expiring") == []
        assert await read(None, "expiring") == []
    assert await read(far, "expiring") == []
    await read(None, "expiring")
    await world.rule()
    await world.evaluate()  # 同じ観測をもう一度評価しても、2 回目には数えない
    assert await rows(world) == []
    assert await read(None, "expiring") == [E]
    assert await read(None, "expired") == [E]  # 段の進みも 2 回
    assert await read(None, "expiring") == [E]
    assert await read(None, "expired") == [E]
    assert await read(None, "expired") == [E, X]
    assert await read(None, "expiring") == [E, X]
    assert await read(None, "good") == [E, X]  # 不明
    assert await read(past, "expired") == [E, X]  # status だけの回で段を戻さないので、また知らせない
    assert await read(far, "expiring") == [E, X, R]  # 期限を読めれば、1 回で決める
    assert await read(near, "good") == [E, X, R, E]
    assert await read(None, "expired") == [E, X, R, E]
    assert await read(near, "good") == [E, X, R, E]


async def test_date_read_after_the_status_fires_at_once(world: World) -> None:
    await world.rule(config={"conditions": ["host_certificate"]})
    await save(world, certs={HOST: cert(None, "expiring")})
    await world.evaluate(10)
    await save(world, certs={HOST: cert(world.now + NEAR)})
    await world.evaluate(10)
    assert await rows(world) == [E]


@pytest.mark.parametrize("summary", [{"skipped": 1, "dropped": 0}, {"skipped": 0, "dropped": 1}])
async def test_incomplete_list_is_not_taken_as_removed(world: World, summary: dict) -> None:
    await world.rule(config={"conditions": ["license"]})
    await save(world, licenses={HOST: lic(world.now + NEAR)})
    await world.evaluate(10)
    await save(world, licenses={"host-0": lic(world.now + FAR)}, summary=summary)
    assert await world.evaluate(10) == (0, 0)
    assert (await world.state()).state == "firing"


@pytest.mark.parametrize("condition", CONDITIONS)
async def test_stale_text_has_the_last_expiry(world: World, condition: str) -> None:
    await world.rule(config={"conditions": [condition]})
    for left, passed in ((timedelta(minutes=15), True), (NEAR, False)):
        expires = world.now + left
        await observe(world, condition, expires)
        await world.evaluate(10)
        for _ in range(3):
            await observe(world, condition, None, read=False)
            await world.evaluate(10)
        subject, body = (await world.mails())[-1]
        line = f"最後に読めた期限: {expires:%Y-%m-%d %H:%M:%S} UTC{'（過ぎています）' if passed else ''}"
        assert subject.startswith("[STALE]") and "期限" not in subject and line in body.splitlines()
        for _ in range(2):
            await observe(world, condition, world.now + FAR)
            await world.evaluate(10)


# --- 外れた行の始末と、消えた値 ---


async def test_removed_license_is_closed_even_if_the_next_read_fails(world: World) -> None:
    """外れたことは、最後に読めた一覧で分かっている。次の回を読めなくても、不明にはしない。"""
    await world.rule(config={"conditions": ["license"]})
    await save(world, licenses={HOST: lic(world.now + NEAR), "host-2": lic(world.now + FAR)})
    await world.evaluate(10)
    await save(world, licenses={"host-2": lic(world.now + FAR)})
    world.now += timedelta(minutes=1)
    await save(world)
    assert await world.evaluate(10) == (0, 1)
    assert await rows(world) == [E]


async def test_removed_license_closes_silently_and_an_empty_answer_waits_once(world: World) -> None:
    await world.rule(config={"conditions": ["license"]})
    near = world.now + NEAR
    await save(world, licenses={HOST: lic(near), "host-2": lic(near)})
    await world.evaluate(10)
    await save(world, licenses={"host-2": lic(near)})
    assert await world.evaluate(10) == (0, 1)
    await save(world, licenses={})  # 1 回目の 0 件は、保存の側が前の行を持ち越す
    assert await world.evaluate(10) == (0, 0)
    await save(world, licenses={})
    assert await world.evaluate(10) == (0, 1)
    assert {row.state for row in (await world.states()).values()} == {"resolved"}
    assert await rows(world) == [E, E]


@pytest.mark.parametrize("condition", CONDITIONS)
async def test_carried_value_neither_fires_nor_moves_the_stage(world: World, condition: str) -> None:
    """読めずに持ち越した値は、古くなくても「不明」。替えた後の証明書を読めていないだけかもしれない。"""
    expires = world.now + timedelta(minutes=5)
    await observe(world, condition, expires)
    world.now += timedelta(minutes=1)
    await observe(world, condition, None, read=False)
    await world.rule(config={"conditions": [condition]})
    await world.evaluate()
    assert await rows(world) == []
    await observe(world, condition, expires)
    await world.evaluate(10)
    assert await rows(world) == [X]
    if condition == "license":  # 段の戻りは、2 回続けた観測で決める
        await observe(world, condition, world.now + timedelta(minutes=15))
        await world.evaluate(10)
        assert (await world.state()).stage == "expired"
    await observe(world, condition, world.now + timedelta(minutes=5))
    await world.evaluate()
    await world.rule()
    await world.evaluate()
    assert (await world.state()).stage == "expiring"
    world.now += timedelta(minutes=10)
    await observe(world, condition, None, read=False)
    await world.evaluate()
    assert await rows(world) == [X]  # 期限の時刻は過ぎたが、この回は読めていない
    await observe(world, condition, world.now - timedelta(minutes=5))
    await world.evaluate(10)
    assert await rows(world) == [X, X]


@pytest.mark.parametrize("condition", CONDITIONS)
async def test_unread_values_after_the_vcenter_was_replaced_are_unknown(world: World, condition: str) -> None:
    """vCenter が入れ替わると行が全部消える。読めなかっただけの対象を、回復とも、対象から外れたともみなさない。"""
    await world.rule(config={"conditions": [condition]})
    await observe(world, condition, world.now + NEAR)
    await world.evaluate(10)
    for _ in range(3):
        await save(world, instance="b")
        await world.evaluate(10)
    assert (await world.state()).state == "stale"
    assert await rows(world) == [E, "stale/expiring"]
    subject, body = (await world.mails())[-1]
    assert subject.startswith("[STALE][warning] 状態 - ") and str(VC) not in body
    assert "期限を読めない場合を含みます" in body


@pytest.mark.parametrize(("change", "left"), [
    ("vcenter_disabled", set()), ("vcenter_deleted", set()), ("host_removed", {"vcenter_certificate"}),
    ("conditions", {"license"}), ("inventory_state_expiry_enabled", set()), ("inventory_state_enabled", set()),
    ("inventory_state_time_enabled", {"host_certificate", "vcenter_certificate", "license"}),
])
async def test_expiry_rows_out_of_scope_are_closed_silently(world: World, change: str, left: set) -> None:
    await world.rule(config={"conditions": CONDITIONS})
    near = world.now + NEAR
    values = {"certs": {HOST: cert(near)}, "tls": {"not_after": utc_text(near)}, "licenses": {HOST: lic(near)}}
    await save(world, **values)
    await world.evaluate(10)
    if change == "host_removed":
        await save(world, certs={"host-2": CARRIED})  # ライセンスは読めず、消えたホストの割り当てが残る
    elif change == "conditions":
        await world.rule(config={"conditions": ["license"]})
    elif change.startswith("vcenter"):
        async with session_scope() as session:
            if change == "vcenter_disabled":
                await session.execute(update(VCenter).where(VCenter.id == VC).values(is_enabled=False))
            else:
                await session.delete(await session.get(VCenter, VC))
    else:
        world.settings = world.settings.model_copy(update={change: False})
    await world.evaluate(10)
    assert {row.condition for row in (await world.states()).values() if row.state == "firing"} == left
    assert await rows(world) == [E] * 3
    if change == "inventory_state_expiry_enabled":
        # 戻しても、次に読めるまでは古い値で発火しない。読めて、まだ近ければ、新しい発火として知らせる。
        world.settings = world.settings.model_copy(update={change: True})
        world.now += timedelta(hours=1)
        await save(world)
        await world.evaluate()
        assert await rows(world) == [E] * 3
        await save(world, **values)
        await world.evaluate(10)
        assert await rows(world) == [E] * 6


async def test_failed_sync_does_not_close_or_recover(world: World) -> None:
    await world.rule(config={"conditions": CONDITIONS})
    world.now += timedelta(minutes=10)  # 不明の時間は起動の後から数えるので、起動の時刻に左右されないようにする
    near = world.now + NEAR
    await save(world, certs={HOST: cert(near)}, tls={"not_after": utc_text(near)}, licenses={HOST: lic(near)})
    await world.evaluate(10)
    await world.fail_sync()
    await world.evaluate(10)
    assert await rows(world) == [E] * 3
    await world.fail_sync()
    await world.evaluate(10)
    assert await rows(world) == [E] * 3 + ["stale/expiring"] * 3


async def test_expired_vcenter_certificate_is_notified_although_the_sync_stops(world: World) -> None:
    """切れると vCenter につなげず、同期の全体が失敗する。最後に読めた値が古くなる前の評価で、切れたことを知らせる。"""
    await world.rule(config={"conditions": ["vcenter_certificate"]})
    world.now += timedelta(minutes=10)  # 不明の時間は起動の後から数えるので、起動の時刻に左右されないようにする
    expires = world.now + timedelta(minutes=1)
    await observe(world, "vcenter_certificate", expires)
    await world.evaluate()
    assert await rows(world) == [E]
    for history in ([E, X], [E, X], [E, X, "stale/expired"], [E, X, "stale/expired"]):
        world.now += timedelta(minutes=10)
        await world.fail_sync()
        await world.evaluate()
        assert await rows(world) == history


# --- 2.6 の筋書き (j) と上限 ---


async def test_stage_moves_within_the_limit(world: World) -> None:
    """(j) 知らせ済みの 100 台が一度に切れる: 20 件を送り、80 件は履歴だけ。次の評価は何もせず、回復は 100 件とも届く。"""
    await world.rule(config={"conditions": ["host_certificate"]})
    expires = world.now + timedelta(days=2)
    hosts = [f"host-{n:03}" for n in range(100)]
    for count in range(20, 101, 20):
        await save(world, certs={moid: cert(expires if n < count else world.now + FAR) for n, moid in enumerate(hosts)})
        assert await world.evaluate(10) == (20, 0)
    world.now = expires + timedelta(minutes=1)
    await save(world, certs=dict.fromkeys(hosts, cert(expires)))
    assert await world.evaluate() == (20, 0)
    history = await rows(world)
    assert (history.count(E), history.count(X), history.count(f"{X}:rate_limit")) == (100, 20, 80)
    assert "ほかに 80 件が発火しています" in (await world.mails())[-1][1]
    states = (await world.states()).values()
    assert {(row.stage, tuple(row.open_targets)) for row in states} == {("expired", ("email",))}
    await save(world, certs=dict.fromkeys(hosts, cert(expires)))
    assert await world.evaluate(10) == (0, 0)
    assert await rows(world) == history
    await save(world, certs=dict.fromkeys(hosts, cert(world.now + FAR)))
    assert await world.evaluate(10) == (0, 100)
    assert (await rows(world)).count("resolved") == 100


async def test_expiry_and_two_observation_conditions_share_a_rule(world: World) -> None:
    """期限は 1 回で決め、ほかの条件は 2 回続けた観測のまま。"""
    await world.rule(config={"conditions": ["time_skew", "host_certificate"]})
    await world.observe("time_skew", "M")
    async with session_scope() as session:
        session.add(InventoryEntityState(
            vcenter_id=VC, moid=HOST, entity_type="HostSystem", entity_name="esx01", key="host.certificate", element="",
            format=1, value=cert(world.now + NEAR), value_hash="h", verified_at=world.now,
        ))
        assert await session.scalar(select(InventoryObject.moid)) == HOST
    await world.evaluate()
    assert {(row.condition, row.state) for row in (await world.states()).values()} == {
        ("time_skew", "pending"), ("host_certificate", "firing"),
    }
