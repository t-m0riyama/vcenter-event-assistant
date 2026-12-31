"""ログのホストの対応を、タイムラインと平常比較の絞り込みと行の形に使う（Issue #569 の PR C1b）。"""

from __future__ import annotations

import itertools
import json
from collections.abc import Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, select

from vcenter_event_assistant.db import session as db
from vcenter_event_assistant.db.models import (
    EventRecord,
    HourlyCoverage,
    HourlyLogCount,
    InventoryObject,
    InventorySyncState,
    LogHostLink,
    LogPattern,
    LogPatternBackfillState,
    LogPatternBaseline,
    LogRecord,
    VCenter,
    VCenterAlarmInterval,
)
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.plugins.config import CollectorConfig
from vcenter_event_assistant.plugins.registry import CollectorRegistration, CollectorRegistry, set_collector_registry
from vcenter_event_assistant.plugins.runtime import run_collector_for_vcenter
from vcenter_event_assistant.services import log_host_links
from vcenter_event_assistant.services.baseline import compare
from vcenter_event_assistant.services.log_host_links import load_read_links
from vcenter_event_assistant.services.log_patterns.masking import MASK_VERSION
from vcenter_event_assistant.services.sql_like import contains_case_insensitive, equals_case_insensitive
from vcenter_event_assistant.settings import get_settings
import vea_remote_log_collector as remote_logs
from vea_remote_log_collector import RemoteLogCollector
from vea_remote_log_collector.transport import RemoteFile

BOTH_DATABASES = pytest.mark.parametrize("incident_db", ["sqlite", "postgres"], indirect=True)
HOUR = datetime(2026, 12, 28, 3, tzinfo=timezone.utc)
NOW = HOUR + timedelta(hours=2)
VIEW = "/api/incident-timeline/view"
CLUES = "/api/incident-timeline/alarm-clues"
NAME = "esxi-1.example.net"
IP = "192.0.2.11"
_positions = itertools.count(1)


@pytest.fixture(autouse=True)
def registry(monkeypatch):
    monkeypatch.setattr(compare, "utcnow", lambda: NOW)
    use_sources()
    yield
    set_collector_registry(None)


def use_sources(*sources: dict[str, object]) -> None:
    plugin = RemoteLogCollector()
    plugin_id = plugin.manifest.id
    set_collector_registry(CollectorRegistry({plugin_id: CollectorRegistration(
        plugin_id, plugin, "example", CollectorConfig(True, 60, values={"sources": list(sources)}), "enabled",
    )}))


async def add(*rows: object) -> None:
    async with session_scope() as session:
        session.add_all(rows)


async def add_vcenter(name: str = "vc-1") -> UUID:
    """ESXi 2 台が見えていて、過去の週の集計がある vCenter。"""
    vid = uuid4()
    await add(VCenter(id=vid, name=name, host=f"{name}.example.net", username="u", password="p"))
    await add(
        InventorySyncState(vcenter_id=vid, instance_uuid="uuid-1", last_success_at=NOW),
        *(InventoryObject(vcenter_id=vid, moid=moid, entity_type="HostSystem", name=host, first_seen_at=HOUR)
          for moid, host in (("host-1", NAME), ("host-2", "esxi-2.example.net"))),
        *(HourlyCoverage(vcenter_id=vid, hour_start=HOUR - timedelta(weeks=week)) for week in range(5)),
        LogPatternBaseline(
            vcenter_id=vid, source_id="source", log_kind="vmkernel", pattern_version=MASK_VERSION,
            started_at=HOUR - timedelta(days=30),
        ),
    )
    async with session_scope() as session:
        # 初期化が作った行があれば、その行を埋め戻し済みにする。
        await session.merge(LogPatternBackfillState(
            pattern_version=MASK_VERSION, upper_id=0, last_id=0, completed_at=HOUR - timedelta(days=30),
        ))
    return vid


async def add_logs(vid: UUID, *hosts: str) -> None:
    """表記ごとに、行・初出の型・平常より多いエラーの集計を 1 つずつ入れる。"""
    for host in hosts:
        number = next(_positions)
        at = HOUR + timedelta(minutes=number % 50)
        key = f"key-{number}"
        await add(
            LogRecord(
                vcenter_id=vid, collector_id="test.logs", source_id="source", host=host, log_kind="vmkernel",
                file_generation="g", byte_offset=number, collected_at=at, effective_at=at, severity="error",
                message="lost access", pattern_key=key, pattern_version=MASK_VERSION,
            ),
            LogPattern(
                vcenter_id=vid, pattern_key=key, pattern_version=MASK_VERSION, log_kind="vmkernel", template=host,
                first_seen_at=at, last_seen_at=at, total_count=1, max_severity_rank=4, warning_first_seen_at=at,
                warning_first_source_id="source",
            ),
            *(HourlyLogCount(
                vcenter_id=vid, hour_start=HOUR - timedelta(weeks=week), host=host, log_count=100, warning_count=0,
                error_count=0 if week else 30,
            ) for week in range(5)),
        )


async def link(vid: UUID, host: str, moid: str = "host-1", *, name: str = NAME, instance: str = "uuid-1") -> None:
    await add(LogHostLink(
        vcenter_id=vid, host=host, host_key=host.lower(), host_moid=moid, host_name=name,
        vcenter_instance_uuid=instance, created_by="admin", updated_by="admin", created_at=NOW, updated_at=NOW,
    ))


def host_event(vid: UUID) -> EventRecord:
    return EventRecord(
        vcenter_id=vid, occurred_at=HOUR + timedelta(minutes=59), event_type="E", message="m", entity_name=NAME,
        entity_type="HostSystem", entity_moid="host-1", notable_score=70, vmware_key=1,
    )


async def view(client, **body: object) -> dict:
    response = await client.post(VIEW, json={
        "from": HOUR.isoformat(), "to": (HOUR + timedelta(hours=1)).isoformat(),
        **{key: str(value) if isinstance(value, UUID) else value for key, value in body.items()},
    })
    assert response.status_code == 200, response.text
    return response.json()


def log_items(data: dict) -> list[dict]:
    return [item for item in data["items"] if item["kind"] == "log"]


def counted_hosts(data: dict) -> set[str]:
    """ログの行・件数の推移・初出の型・エラーログが多いホストの 4 つが、同じ表記の集まりを使うことを確かめて返す。"""
    hosts = {item["ref"]["log_host"] for item in log_items(data)}
    highlights = data["highlights"]
    assert sum(bucket["log_error"] for bucket in data["overview"]) == len(hosts)
    assert {host for pattern in highlights["new_log_patterns"] for host in pattern["hosts"]} == hosts
    assert highlights["baseline_status"] == "ok"
    assert {item["host"] for item in highlights["unusual_log_hosts"]} == hosts
    return hosts


@BOTH_DATABASES
async def test_moid_alone_finds_the_logs_collected_by_ip(incident_db, client):
    vid = await add_vcenter()
    await add_logs(vid, IP, NAME, "192.0.2.99")
    before = await view(client, vcenter_id=vid, entity_moid="host-1")
    assert (counted_hosts(before), before["log_scope"]) == (set(), "none")
    await link(vid, IP)
    after = await view(client, vcenter_id=vid, entity_moid="host-1")
    assert (counted_hosts(after), after["log_scope"]) == ({IP}, "linked")


@BOTH_DATABASES
@pytest.mark.parametrize("state, used", [
    ("unlinked", True), ("unlinked_on_two_ports", True), ("ok", True), ("host_missing", True), ("unverified", True),
    ("other_moid", False), ("instance_changed", False), ("ambiguous", False), ("vcenter_log", False),
])
async def test_which_links_are_used(incident_db, client, state, used):
    """対象と同名の表記が、対応の状態ごとに入るか。IP の表記は、いつも host-1 に結んである。"""
    vid = await add_vcenter()
    other = await add_vcenter("vc-2")
    await add_logs(vid, IP, NAME.upper(), "192.0.2.12")
    # 同じ表記と moid が別の vCenter にもある。
    await add_logs(other, IP, NAME)
    await link(vid, IP)
    await link(vid, "192.0.2.12", "host-2")
    await link(other, IP)
    source = {"vcenter_id": str(vid), "host": NAME}
    if state in ("ambiguous", "unlinked_on_two_ports"):
        use_sources({**source, "port": 22}, {**source, "port": 2222})
    elif state == "vcenter_log":
        use_sources({**source, "product": "vcenter"})
    elif state == "unverified":
        set_collector_registry(None)
    if state == "host_missing":
        async with session_scope() as session:
            host = (await session.scalars(
                select(InventoryObject).where(InventoryObject.vcenter_id == vid, InventoryObject.moid == "host-1")
            )).one()
            host.removed_at = NOW
    if not state.startswith("unlinked"):
        await link(
            vid, NAME, "host-2" if state == "other_moid" else "host-1",
            instance="old" if state == "instance_changed" else "uuid-1",
        )
    data = await view(client, vcenter_id=vid, entity_moid="host-1", entity=NAME)
    assert counted_hosts(data) == ({IP, NAME.upper()} if used else {IP})
    assert data["log_scope"] == "linked"
    # 絞らないときの行の形。使えない対応の行は、対応の無い行と同じにする。
    (row,) = [i for i in log_items(await view(client, vcenter_id=vid)) if i["ref"]["log_host"] == NAME.upper()]
    moid = {"other_moid": "host-2", "unlinked": None, "unlinked_on_two_ports": None}.get(state, "host-1" if used else None)
    assert (row["ref"]["entity_moid"], row["entity_type"]) == (moid, "HostSystem" if moid else "host")


@BOTH_DATABASES
async def test_same_notation_in_two_vcenters_is_not_mixed(incident_db, client):
    """vCenter を選ばない表示でも、対応と接続先の重なりは、その vCenter のログにだけ効く。"""
    first, second = await add_vcenter(), await add_vcenter("vc-2")
    for vid, moid in ((first, "host-1"), (second, "host-2")):
        await add_logs(vid, IP, NAME)
        await link(vid, IP, moid)
        await link(vid, NAME, moid)
    use_sources(*({"vcenter_id": str(second), "host": NAME, "port": port} for port in (22, 2222)))
    data = await view(client)
    assert data["log_scope"] == "all"
    assert {(i["vcenter_id"], i["ref"]["log_host"]): i["ref"]["entity_moid"] for i in log_items(data)} == {
        (str(first), IP): "host-1", (str(first), NAME): "host-1", (str(second), IP): "host-2", (str(second), NAME): None,
    }


@BOTH_DATABASES
@pytest.mark.parametrize("state", ["instance_changed", "ambiguous", "vcenter_log"])
async def test_unusable_link_is_not_merged_into_the_host_by_name(incident_db, client, state):
    """使わない対応の表記のログは、絞らない表示の「影響の大きい対象」でも、同名のホストに数えない。"""
    vid = await add_vcenter()
    await add_logs(vid, NAME)
    await link(vid, NAME, instance="old" if state == "instance_changed" else "uuid-1")
    if state == "ambiguous":
        use_sources(*({"vcenter_id": str(vid), "host": NAME, "port": port} for port in (22, 2222)))
    elif state == "vcenter_log":
        use_sources({"vcenter_id": str(vid), "host": NAME, "product": "vcenter"})
    await add(host_event(vid))
    data = await view(client)
    assert {(e["entity_moid"], e["entity_name"], e["item_count"]) for e in data["highlights"]["top_entities"]} == {
        ("host-1", NAME, 1), (None, NAME, 1),
    }
    # 画面が同じように見分けるための印。使える行と、ほかの種別の行には付かない。
    assert {item["kind"]: item["ref"]["log_link_unused"] for item in data["items"]} == {"event": None, "log": True}


@BOTH_DATABASES
async def test_unlinked_log_is_still_merged_by_name(incident_db, client):
    vid = await add_vcenter()
    await add_logs(vid, NAME)
    await add(host_event(vid))
    data = await view(client)
    (entity,) = data["highlights"]["top_entities"]
    assert (entity["entity_moid"], entity["item_count"]) == ("host-1", 2)
    assert {item["ref"]["log_link_unused"] for item in data["items"]} == {None}


@BOTH_DATABASES
async def test_link_of_another_vcenter_does_not_add_a_notation(incident_db, client):
    """同じ moid が別の vCenter にもある。そこで結んだ表記は、この vCenter のログには使わない。"""
    vid, other = await add_vcenter(), await add_vcenter("vc-2")
    await add_logs(vid, IP, "192.0.2.50")
    await link(vid, IP)
    await link(other, "192.0.2.50")
    data = await view(client, vcenter_id=vid, entity_moid="host-1")
    assert counted_hosts(data) == {IP}


async def test_source_for_every_vcenter_makes_the_link_ambiguous(client):
    vid = await add_vcenter()
    await add_logs(vid, NAME)
    await link(vid, NAME)
    use_sources(*({"vcenter_id": "", "host": NAME, "port": port} for port in (22, 2222)))
    data = await view(client, vcenter_id=vid, entity_moid="host-1", entity=NAME)
    assert (counted_hosts(data), data["log_scope"]) == (set(), "none")


@BOTH_DATABASES
async def test_entity_name_in_another_case_does_not_bypass_the_link(incident_db, client):
    vid = await add_vcenter()
    await add_logs(vid, NAME)
    await link(vid, NAME, "host-2")
    data = await view(client, vcenter_id=vid, entity_moid="host-1", entity=NAME.upper())
    assert (counted_hosts(data), data["log_scope"]) == (set(), "none")


@BOTH_DATABASES
async def test_notation_with_many_non_ascii_letters_does_not_fail(incident_db, client):
    """置き換える文字の数には上限がある。超えても 500 にせず、綴りが同じ行は拾う。"""
    letters = ((0xE0, 0xF7), (0x3B1, 0x3C2), (0x430, 0x450), (0x561, 0x587))
    host = "".join(chr(code) for start, end in letters for code in range(start, end))
    vid = await add_vcenter()
    await add_logs(vid, host)
    await link(vid, host)
    assert counted_hosts(await view(client, vcenter_id=vid, entity_moid="host-1")) == {host}


@BOTH_DATABASES
async def test_letter_whose_upper_case_has_another_lower_case(incident_db, client):
    """``\u03d0`` の大文字は ``\u0392`` で、その小文字は ``\u03b2`` になる。大文字の表記は別のホストなので拾わない。"""
    vid = await add_vcenter()
    await add_logs(vid, "esx\u03d0-1", "esx\u0392-1", "esx\u03b2-1")
    await link(vid, "esx\u03d0-1")
    assert counted_hosts(await view(client, vcenter_id=vid, entity_moid="host-1")) == {"esx\u03d0-1"}


async def test_settings_are_not_read_without_links(client, monkeypatch):
    async def fail(*_args):
        raise AssertionError("対応が無いのに収集の設定を読んだ")

    monkeypatch.setattr(log_host_links, "configured_log_sources", fail)
    vid = await add_vcenter()
    await add_logs(vid, NAME)
    assert log_items(await view(client, vcenter_id=vid))


@BOTH_DATABASES
async def test_name_of_an_unusable_link_is_not_searched(incident_db, client):
    """対象と同名の表記が別の moid に結んであり、この moid の対応も無ければ、ログは集計していない。"""
    vid = await add_vcenter()
    await add_logs(vid, NAME)
    await link(vid, NAME, "host-2")
    data = await view(client, vcenter_id=vid, entity_moid="host-1", entity=NAME)
    assert (counted_hosts(data), data["log_scope"]) == (set(), "none")


@BOTH_DATABASES
@pytest.mark.parametrize("linked, logged", [
    ("esxi-é.example.net", "ESXI-É.example.net"), ("ESXI-É.example.net", "esxi-é.EXAMPLE.net"),
    ("ホスト-Ａ", "ホスト-ａ"),
], ids=["upper_in_logs", "upper_in_link", "full_width"])
async def test_case_of_non_ascii_notations_is_folded(incident_db, client, linked, logged):
    """SQLite の lower() は ASCII だけを小文字にする。両方の DB で、綴りの大小が違う行も拾う。"""
    vid = await add_vcenter()
    await add_logs(vid, logged, linked, "esxi-e.example.net")
    await link(vid, linked)
    data = await view(client, vcenter_id=vid, entity_moid="host-1")
    assert counted_hosts(data) == {linked, logged}
    assert {item["ref"]["entity_moid"] for item in log_items(data)} == {"host-1"}


@BOTH_DATABASES
async def test_linked_row_and_named_event_are_one_entity(incident_db, client):
    vid = await add_vcenter()
    await add_logs(vid, IP)
    # 確定したときの名前より、インベントリの今の名前を優先する。
    await link(vid, IP, name="old-name.example.net")
    await add(host_event(vid))
    data = await view(client)
    (row,) = log_items(data)
    assert data["log_scope"] == "all"
    assert (row["title"], row["entity_name"], row["entity_type"]) == (f"{IP} vmkernel", NAME, "HostSystem")
    assert (row["ref"]["entity_moid"], row["ref"]["log_host"]) == ("host-1", IP)
    (entity,) = data["highlights"]["top_entities"]
    assert (entity["entity_moid"], entity["entity_name"], entity["entity_type"], entity["item_count"]) == (
        "host-1", NAME, "HostSystem", 2,
    )


async def test_removed_host_keeps_the_confirmed_name(client):
    vid = await add_vcenter()
    await add_logs(vid, IP)
    # 同じ moid でも、ホストでないものの名前は使わない。
    await add(InventoryObject(
        vcenter_id=vid, moid="host-gone", entity_type="VirtualMachine", name="app-1", first_seen_at=HOUR,
    ))
    await link(vid, IP, "host-gone", name="esxi-9.example.net")
    (row,) = log_items(await view(client))
    assert (row["entity_name"], row["ref"]["entity_moid"]) == ("esxi-9.example.net", "host-gone")


@pytest.mark.parametrize("body, scope", [
    ({}, "all"), ({"entity": "esxi-1"}, "name"), ({"entity": NAME, "entity_moid": "host-1"}, "name"),
    ({"entity_moid": "host-1"}, "none"), ({"sources": ["event"]}, None),
], ids=["all", "partial_name", "moid_and_name", "moid_only", "logs_not_requested"])
async def test_environment_without_links_is_unchanged(client, body, scope):
    """対応が無いときの条件は今と同じ式で、関係の無い対応が 1 件あっても応答は変わらない。"""
    vid = await add_vcenter()
    await add_logs(vid, NAME, IP)
    before = await view(client, vcenter_id=vid, **body)
    assert before["log_scope"] == scope
    assert all(
        (item["entity_name"], item["entity_type"], item["ref"]["entity_moid"]) == (item["ref"]["log_host"], "host", None)
        for item in log_items(before)
    )
    async with session_scope() as session:
        clause = (await load_read_links(session, None, vid)).narrow(
            vcenter_id=vid, entity=body.get("entity"), entity_moid=body.get("entity_moid"),
        ).clause(LogRecord.host)
    expected = {
        "all": None, "none": "false",
        "name": str((equals_case_insensitive if "entity_moid" in body else contains_case_insensitive)(LogRecord.host, "x")),
        None: None,
    }[scope]
    assert (None if clause is None else str(clause)) == expected
    await link(vid, "unrelated.example.net", "host-2")
    assert await view(client, vcenter_id=vid, **body) == before


async def test_name_only_filter_ignores_links(client):
    vid = await add_vcenter()
    await add_logs(vid, NAME, IP)
    await link(vid, IP)
    data = await view(client, vcenter_id=vid, entity="ESXI-1")
    assert (counted_hosts(data), data["log_scope"]) == ({NAME}, "name")


@BOTH_DATABASES
async def test_alarm_clues_use_the_links(incident_db, client):
    vid = await add_vcenter()
    await add_logs(vid, IP)
    alarm = uuid4()
    await add(VCenterAlarmInterval(
        id=alarm, vcenter_id=vid, instance_uuid="uuid-1", alarm_key="k", alarm_moid="alarm-1", alarm_name="A",
        entity_moid="host-1", entity_type="HostSystem", entity_name="", triggered_at=HOUR + timedelta(minutes=30),
        last_triggered_at=HOUR, first_seen_at=HOUR, last_seen_at=NOW, gap_count=0, max_severity="red",
        last_severity="red", acknowledged=False,
    ))

    async def clues(**body: object) -> dict:
        response = await client.post(CLUES, json={"alarm_interval_id": str(alarm), **body})
        assert response.status_code == 200, response.text
        return response.json()

    before = await clues()
    assert (before["first_signal"], before["log_scope"]) == (None, "none")
    await link(vid, IP)
    after = await clues()
    assert (after["first_signal"]["ref"]["log_host"], after["log_scope"]) == (IP, "linked")
    assert (await clues(sources=["event"]))["log_scope"] is None


@contextmanager
def captured_sql(table: str) -> Iterator[list[tuple[str, object]]]:
    engine = db.get_engine().sync_engine
    captured: list[tuple[str, object]] = []

    def listener(_conn, _cursor, statement, parameters, _context, _many) -> None:
        if f"FROM {table}" in statement:
            captured.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", listener)
    try:
        yield captured
    finally:
        event.remove(engine, "before_cursor_execute", listener)


async def test_links_are_read_once_and_logs_stay_on_the_index(client):
    vid = await add_vcenter()
    await add_logs(vid, IP, NAME)
    await link(vid, IP)
    with captured_sql("log_host_links") as links, captured_sql("log_records") as logs:
        await view(client, vcenter_id=vid, entity_moid="host-1", entity=NAME)
        await view(client, vcenter_id=vid, sources=["event"])
    assert len(links) == 1
    rows = [(sql, values) for sql, values in logs if "log_records.message" not in sql and "pattern_key" not in sql]
    assert len(rows) == 2
    async with db.get_engine().connect() as connection:
        for sql, values in rows:
            plan = str((await connection.exec_driver_sql(f"EXPLAIN QUERY PLAN {sql}", values)).fetchall())
            assert "SEARCH log_records USING INDEX ix_log_records_vcenter_severity_norm_effective" in plan, plan


async def test_problem_line_of_vobd_reaches_the_timeline_of_its_linked_host(client, monkeypatch):
    """vobd の障害の行を集めて保存し、API で付けた対応の moid で絞ると、エラーのログとして出る（PR A2）。"""
    vid = await add_vcenter()
    path = Path(__file__).parents[1] / "packages/remote-log-collector/tests/fixtures/esxi_log_lines.json"
    raw = next(s["raw"] for s in json.loads(path.read_text(encoding="utf-8")) if s["id"] == "vobd-problem-marked-info")
    # 続きの無い 2 件目を置き、1 件目を確定させる。
    data = f"{raw}\n{raw}\n".encode()

    class Reader:
        async def files(self, kind, previous=None):
            log = data if kind == "vobd" else b""
            return [RemoteFile(f"/var/run/log/{kind}.log", kind, len(log), 1, log[:256], True, len(log))]

        async def read(self, path, offset, length):
            return data[offset:offset + length] if "vobd" in path else b""

        async def verify(self, file):
            pass

    @asynccontextmanager
    async def open_reader(source):
        yield Reader()

    monkeypatch.setattr(remote_logs, "open_reader", open_reader)
    key = Path(__file__)
    plugin = RemoteLogCollector()
    source = {
        "id": "esxi-1", "vcenter_id": str(vid), "product": "esxi", "host": IP, "username": "reader",
        "private_key_file": str(key), "known_hosts_file": str(key), "collect_vobd": True,
    }
    registration = CollectorRegistration(
        plugin.manifest.id, plugin, "example", CollectorConfig(True, 60, values={"sources": [source]}), "enabled",
    )
    result = await run_collector_for_vcenter(get_settings(), registration, vid)
    assert (result.status, result.logs_inserted) == ("ok", 1)

    linked = await client.put("/api/log-hosts/links", json={"vcenter_id": str(vid), "host": IP, "host_moid": "host-1"})
    assert linked.status_code == 201, linked.text
    period = {"from": "2026-12-01T01:00:00Z", "to": "2026-12-01T02:00:00Z", "vcenter_id": vid}
    [item] = log_items(await view(client, **period, entity_moid="host-1"))
    assert (item["ref"]["log_kind"], item["ref"]["log_host"], item["detail"]) == ("vobd", IP, raw)
    assert not log_items(await view(client, **period, entity_moid="host-2"))
