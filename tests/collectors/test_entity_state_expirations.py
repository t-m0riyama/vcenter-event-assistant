"""ホストの証明書とライセンスの期限の読み取りと正規化を試験する（Issue #565 の 2 つ目の PR）。

規則の正本は ``docs/plans/2026-12-08-entity-state.md`` の 3.9 である。証明書とライセンスの値は本物の型で
組み立て、SOAP に直列化してから読み戻したもので正規化する（PR #399 の注意）。``QueryAssignedLicenses`` と
TLS の証明書は、差し替えられる関数にして試す。
"""

from __future__ import annotations

import datetime as dt
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from pyVmomi import SoapAdapter, vim

from vcenter_event_assistant.collectors import entity_state as reader
from vcenter_event_assistant.collectors.entity_state import (
    CERTIFICATE_INFO_PATHS,
    HOST_CERTIFICATE_KEYS,
    HOST_CERTIFICATE_PATHS,
    HOST_EXTRA_KEYS,
    HOST_SENSOR_KEYS,
    HOST_TIME_KEYS,
    MAX_LICENSE_ASSIGNMENTS,
    VCENTER_KEYS,
    VCENTER_MOID,
    HostCertificateRead,
    HostPatch,
    HostReadOutcome,
    VCenterRead,
    apply_vcenter_read,
    is_vcenter_read,
    license_expiration,
    license_property_profile,
    normalize_certificate_info,
    normalize_entity_states,
    normalize_license_assignments,
    tls_not_after,
)
from vcenter_event_assistant.collectors.inventory_config import PropertyRow
from vcenter_event_assistant.services.entity_state import ENTITY_STATE_RULES, _fit

NOW = datetime(2026, 12, 9, 3, 0, tzinfo=timezone.utc)
CM = "configManager.certificateManager"
INFO = "certificateInfo"
SECRET_KEY = "AAAAA-SECRET-LICENSE-KEY-0000"
SECRET_LABEL = "secret-label-value"


def roundtrip(value, kind):
    xml = SoapAdapter.Serialize(value, version="vim.version.v8_0_3_0")
    return SoapAdapter.Deserialize(xml, kind)


def cert_info(not_after=NOW + timedelta(days=400), status="good", *, serialize=True):
    value = vim.host.CertificateManager.CertificateInfo(
        issuer="CN=ca,O=Example Org",
        subject="CN=esx01.example.com,O=Example Org",
        notBefore=NOW - timedelta(days=365),
        notAfter=not_after,
        status=status,
    )
    return roundtrip(value, vim.host.CertificateManager.CertificateInfo) if serialize else value


def key_value(key, value):
    return vim.KeyAnyValue(key=key, value=value)


def license_info(*, name="vSphere 8 Enterprise Plus", edition="esx.enterprisePlus.cpuPackage", properties=()):
    return vim.LicenseManager.LicenseInfo(
        licenseKey=SECRET_KEY,
        editionKey=edition,
        name=name,
        total=8,
        used=2,
        costUnit="cpuPackage",
        properties=list(properties),
        labels=[vim.KeyValue(key="owner", value=SECRET_LABEL)],
    )


def assignment(entity_id, display, *, info=None, properties=()):
    value = vim.LicenseAssignmentManager.LicenseAssignment(
        entityId=entity_id,
        scope="instance-uuid",
        entityDisplayName=display,
        assignedLicense=info or license_info(),
        properties=list(properties),
    )
    return roundtrip(value, vim.LicenseAssignmentManager.LicenseAssignment)


# --- キーと規則 -----------------------------------------------------------------


def test_expiry_keys_and_rules():
    assert HOST_CERTIFICATE_KEYS == ("host.certificate",)
    assert HOST_EXTRA_KEYS == (*HOST_TIME_KEYS, *HOST_SENSOR_KEYS, *HOST_CERTIFICATE_KEYS)
    assert HOST_CERTIFICATE_PATHS == ("configManager.certificateManager",)
    assert CERTIFICATE_INFO_PATHS == ("certificateInfo",)
    assert VCENTER_MOID == "ServiceInstance"
    assert VCENTER_KEYS == ("vcenter.license", "vcenter.licenses", "vcenter.certificate")

    cert = ENTITY_STATE_RULES["host.certificate"]
    assert cert.entity_types == frozenset({"HostSystem"}) and not cert.elements
    # 値の全体（not_after と status）を比べる。残りの日数は保存しない。
    assert cert.history and cert.hash_fields is None and not cert.refresh_value

    lic = ENTITY_STATE_RULES["vcenter.license"]
    assert lic.entity_types == frozenset({"ServiceInstance"}) and lic.elements and lic.history
    # 割り当て先の表示名は比べない（名前を変えただけで変化の行を作らない）。毎回書き直す。
    assert "entity_name" not in lic.hash_fields and "expires_at" in lic.hash_fields
    assert lic.refresh_value and lic.removal_summary_over == 20

    summary = ENTITY_STATE_RULES["vcenter.licenses"]
    assert summary.entity_types == frozenset({"ServiceInstance"}) and not summary.elements
    assert not summary.history and summary.refresh_value

    vc_cert = ENTITY_STATE_RULES["vcenter.certificate"]
    assert vc_cert.entity_types == frozenset({"ServiceInstance"}) and not vc_cert.elements
    assert vc_cert.history


def test_base_observation_always_has_the_vcenter_entity_carrying_its_keys():
    row = PropertyRow(
        vim.HostSystem("host-1"),
        {"name": "esx", "runtime.connectionState": "connected", "runtime.bootTime": NOW,
         "runtime.inMaintenanceMode": False, "overallStatus": "green"},
        set(),
    )
    observation = normalize_entity_states([row], instance_uuid="i", started_at=NOW, observed_at=NOW)
    vc = observation.entities[VCENTER_MOID]
    assert vc.entity_type == "ServiceInstance" and vc.values == {}
    assert vc.carry_over == set(VCENTER_KEYS)
    assert "host.certificate" in observation.entities["host-1"].carry_over
    # 対象が 0 件の応答でも、vCenter の対象は作る（行を「見えない対象」として消さない）。
    empty = normalize_entity_states([], instance_uuid="i", started_at=NOW, observed_at=NOW)
    assert set(empty.entities) == {VCENTER_MOID}


# --- 証明書の正規化 ----------------------------------------------------------------


def test_certificate_info_keeps_only_not_after_and_status():
    value, naive = normalize_certificate_info(cert_info(datetime(2027, 3, 1, 12, 0, 5, 999, tzinfo=timezone.utc)))
    assert value == {"not_after": "2027-03-01T12:00:05Z", "status": "good"}
    assert not naive
    # subject と issuer（ホスト名・組織名）は持たない。
    assert "example" not in repr(value)


def test_certificate_info_time_zones_and_missing_values():
    tokyo = timezone(timedelta(hours=9))
    value, _ = normalize_certificate_info(
        cert_info(datetime(2027, 3, 1, 9, 0, tzinfo=tokyo), serialize=False)
    )
    assert value["not_after"] == "2027-03-01T00:00:00Z"
    naive_value, naive = normalize_certificate_info(
        cert_info(datetime(2027, 3, 1, 0, 0), serialize=False)
    )
    assert naive_value["not_after"] == "2027-03-01T00:00:00Z" and naive
    none_value, _ = normalize_certificate_info(cert_info(None, status="unknown", serialize=False))
    assert none_value == {"not_after": None, "status": "unknown"}
    weird, _ = normalize_certificate_info(Obj(notAfter="2027", status="bad\x00" + "x" * 300))
    assert weird["not_after"] is None and weird["status"] == ("bad" + "x" * 300)[:200]


# --- 証明書の読み取り ---------------------------------------------------------------


def raw(ref, props, missing=()):
    return Obj(
        obj=ref,
        propSet=[Obj(name=name, val=val) for name, val in props.items()],
        missingSet=[Obj(path=path) for path in missing],
    )


def page(*rows, token=None):
    return Obj(token=token, objects=list(rows))


def manager_page(*moids, shared=None, missing=()):
    return page(*(
        raw(vim.HostSystem(moid),
            {} if moid in missing else {CM: vim.host.CertificateManager(shared or f"cm-{moid}")},
            missing=(CM,) if moid in missing else ())
        for moid in moids
    ))


def info_page(*moids, infos=None, missing=()):
    infos = infos or {}
    return page(*(
        raw(vim.host.CertificateManager(f"cm-{moid}"),
            {} if moid in missing else {INFO: infos.get(moid, cert_info())},
            missing=(INFO,) if moid in missing else ())
        for moid in moids
    ))


def pc_content(pages):
    collector = Mock()
    collector.RetrievePropertiesEx.side_effect = list(pages)
    return Obj(propertyCollector=collector, about=Obj(instanceUuid="instance")), collector


def test_certificate_read_uses_two_requests_per_page_with_list_paths(serialize_retrieve_call):
    content, collector = pc_content([
        manager_page("host-1", "host-2"),
        info_page("host-1", "host-2", infos={"host-2": cert_info(NOW + timedelta(days=10), "expiring")}),
    ])
    outcome = HostCertificateRead().read(content, ["host-1", "host-2"], deadline=float("inf"))
    xml = serialize_retrieve_call(collector)
    assert b"<pathSet>configManager.certificateManager</pathSet>" in xml
    assert b"<pathSet>certificateInfo</pathSet>" in xml
    first, second = collector.RetrievePropertiesEx.call_args_list
    (host_spec,) = first.kwargs["specSet"]
    (cm_spec,) = second.kwargs["specSet"]
    assert [o.obj._moId for o in host_spec.objectSet] == ["host-1", "host-2"]
    assert [o.obj._wsdlName for o in cm_spec.objectSet] == ["HostCertificateManager"] * 2
    assert [o.obj._moId for o in cm_spec.objectSet] == ["cm-host-1", "cm-host-2"]
    assert all(isinstance(p.pathSet, list) for spec in (host_spec, cm_spec) for p in spec.propSet)
    assert outcome.warnings == () and outcome.hosts == 2
    assert outcome.patches["host-2"] == HostPatch(
        frozenset({"host.certificate"}),
        {("host.certificate", ""): {"not_after": reader.utc_text(NOW + timedelta(days=10)), "status": "expiring"}},
    )


def test_certificate_missing_set_is_carried_with_the_privilege_in_the_warning():
    content, _ = pc_content([
        manager_page("host-1", "host-2", "host-3", missing=("host-3",)),
        info_page("host-1", "host-2", missing=("host-2",)),
    ])
    outcome = HostCertificateRead().read(content, ["host-1", "host-2", "host-3"], deadline=float("inf"))
    assert set(outcome.patches) == {"host-1"}
    text = " ".join(outcome.warnings)
    assert "Certificate.Manage" in text and "1 台" in text
    assert "certificateManager" in text


def test_shared_certificate_manager_is_not_assigned_to_any_host():
    content, collector = pc_content([
        manager_page("host-1", "host-2", shared="cm-same"),
        page(raw(vim.host.CertificateManager("cm-same"), {INFO: cert_info()})),
    ])
    outcome = HostCertificateRead().read(content, ["host-1", "host-2"], deadline=float("inf"))
    assert outcome.patches == {}
    assert any("共有" in w and "2 台" in w for w in outcome.warnings)


def test_certificate_read_stops_at_the_deadline_and_orders_by_last_read(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(reader, "monotonic", lambda: now[0])
    hosts = [f"host-{i:02d}" for i in range(25)]

    def retrieve(specSet, options):
        moids = [o.obj._moId for o in specSet[0].objectSet]
        if specSet[0].objectSet[0].obj._wsdlName == "HostSystem":
            return manager_page(*moids)
        now[0] += 10
        return info_page(*(m.removeprefix("cm-") for m in moids))

    collector = Mock()
    collector.RetrievePropertiesEx.side_effect = retrieve
    content = Obj(propertyCollector=collector)
    last = {moid: NOW for moid in hosts[:20]}
    outcome = HostCertificateRead(last_read=last).read(content, hosts, deadline=105.0)
    # 読んでいない 5 台が先。上限で 2 ページ目に進まない。
    assert set(outcome.patches) == set(hosts[20:]) | set(hosts[:15])
    assert any("上限の時間を超えた" in w and "5 台" in w for w in outcome.warnings)


def test_certificate_info_request_failure_retries_one_by_one():
    calls = []

    def retrieve(specSet, options):
        objs = [o.obj for o in specSet[0].objectSet]
        calls.append([o._moId for o in objs])
        if objs[0]._wsdlName == "HostSystem":
            return manager_page(*(o._moId for o in objs))
        if any(o._moId == "cm-host-2" for o in objs):
            raise vim.fault.NoPermission(privilegeId="Certificate.Manage")
        return info_page(*(o._moId.removeprefix("cm-") for o in objs))

    collector = Mock()
    collector.RetrievePropertiesEx.side_effect = retrieve
    outcome = HostCertificateRead().read(Obj(propertyCollector=collector), ["host-1", "host-2"], deadline=float("inf"))
    assert set(outcome.patches) == {"host-1"}
    assert outcome.failed == ("host-2",)
    assert any("NoPermission" in w for w in outcome.warnings)


# --- ライセンスの正規化 -------------------------------------------------------------


def test_license_expiration_reads_properties_defensively():
    when = datetime(2027, 1, 31, 0, 0, tzinfo=timezone.utc)
    assert license_expiration([[key_value("expirationDate", when)]]) == ("date", when)
    assert license_expiration([[key_value("expirationDate", "2027-01-31T09:00:00+09:00")]]) == (
        "date", when,
    )
    assert license_expiration([[key_value("expirationDate", "2027-01-31T00:00:00Z")]]) == ("date", when)
    # 時刻帯の無い値は UTC とみなす。
    assert license_expiration([[Obj(key="expirationDate", value=datetime(2027, 1, 31))]]) == ("date", when)
    assert license_expiration([[key_value("ProductName", "VMware ESX Server")]]) == ("none", None)
    assert license_expiration([[]]) == ("none", None)
    assert license_expiration([None]) == ("none", None)
    assert license_expiration([[key_value("expirationDate", "soon")]]) == ("unreadable", None)
    assert license_expiration([[Obj(key="expirationDate", value=12345)]]) == ("unreadable", None)
    assert license_expiration([[Obj(key="expirationDate", value=None)]]) == ("unreadable", None)
    # 年の範囲を外れる時刻は OverflowError になる（as_utc）。
    big = datetime(9999, 12, 31, 23, 0, tzinfo=timezone(timedelta(hours=-5)))
    assert license_expiration([[Obj(key="expirationDate", value=big)]]) == ("unreadable", None)
    # 複数あれば最も早い時刻。割り当てとライセンスの両方の properties を見る。
    later = when + timedelta(days=5)
    assert license_expiration(
        [[key_value("expirationDate", later)], [key_value("expirationDate", when)]]
    ) == ("date", when)
    # 型の無い入れ物（Obj）でもキーの無い要素は飛ばす。
    assert license_expiration([[Obj(value=when), Obj(key=None, value=when)]]) == ("none", None)


def test_license_with_only_hours_and_minutes_is_unreadable_not_perpetual():
    """expirationDate が無く expirationHours・expirationMinutes だけがある形は「期限なし」にしない（レビュー B）。"""
    only_relative = [[key_value("expirationHours", 500), key_value("expirationMinutes", 30000)]]
    assert license_expiration(only_relative) == ("unreadable", None)
    assert license_expiration([[key_value("expirationMinutes", 30000)]]) == ("unreadable", None)
    # 実機では 3 つが並んで出る。expirationDate があればそれを使う。
    when = datetime(2027, 1, 31, tzinfo=timezone.utc)
    assert license_expiration(
        [[key_value("expirationDate", when), key_value("expirationHours", 500),
          key_value("expirationMinutes", 30000)]]
    ) == ("date", when)
    # 割り当て側に日付、ライセンス側に時間だけ、でも日付を使う。
    assert license_expiration(
        [[key_value("expirationDate", when)], [key_value("expirationHours", 500)]]
    ) == ("date", when)
    # 正規化では unreadable に数え、既存の「期限を読めなかった」の警告に乗る。
    reading = normalize_license_assignments(
        [assignment("host-1", "esx", properties=[key_value("expirationHours", 500),
                                                 key_value("expirationMinutes", 30000)])],
        instance_uuid="i",
        entity_types={"host-1": "HostSystem"},
    )
    assert reading.values["host-1"]["expiration"] == "unreadable"
    assert reading.summary["unreadable"] == 1
    read, _ = vcenter_read([assignment("host-1", "esx", properties=[key_value("expirationHours", 500)])])
    outcome = read.read(Obj(about=Obj(instanceUuid="i")), {"host-1": "HostSystem"}, deadline=float("inf"))
    assert any("期限を読めなかった" in w for w in outcome.warnings)


def test_license_assignments_are_normalized_per_entity_without_the_key():
    eval_until = NOW + timedelta(days=20)
    assignments = [
        assignment("instance", "vcsa01", info=license_info(name="vCenter Server 8 Standard", edition="vc.standard.instance")),
        assignment("host-1", "esx01.example.com",
                   info=license_info(name="Evaluation Mode", edition="eval",
                                     properties=[key_value("expirationDate", eval_until),
                                                 key_value("feature", vim.KeyValue(key="f", value="v"))])),
        assignment("domain-c8", "cluster-a", info=license_info(name="vSAN", edition="vsan.enterprise")),
        assignment("other-vc-host", "esx99", properties=[key_value("expirationDate", "bad")]),
    ]
    reading = normalize_license_assignments(
        assignments,
        instance_uuid="instance",
        entity_types={"host-1": "HostSystem", "domain-c8": "ClusterComputeResource"},
    )
    assert set(reading.values) == {"instance", "host-1", "domain-c8", "other-vc-host"}
    assert reading.values["instance"] == {
        "license_name": "vCenter Server 8 Standard",
        "edition_key": "vc.standard.instance",
        "evaluation": False,
        "target": "vcenter",
        "entity_name": "vcsa01",
        "expires_at": None,
        "expiration": "none",
    }
    assert reading.values["host-1"]["target"] == "host"
    assert reading.values["host-1"]["evaluation"] is True
    assert reading.values["host-1"]["expires_at"] == reader.utc_text(eval_until)
    assert reading.values["host-1"]["expiration"] == "date"
    assert reading.values["domain-c8"]["target"] == "cluster"
    assert reading.values["other-vc-host"]["target"] == "other"
    assert reading.values["other-vc-host"]["expiration"] == "unreadable"
    assert reading.summary == {
        "assignments": 4,
        "dated": 1,
        "evaluation": 1,
        "unreadable": 1,
        "skipped": 0,
        "dropped": 0,
    }
    assert reading.property_keys == frozenset({"expirationDate", "feature"})
    assert SECRET_KEY not in repr(reading) and SECRET_LABEL not in repr(reading)


def test_license_assignments_dedupe_skip_and_limit():
    many = [assignment(f"host-{i:05d}", f"esx{i}") for i in range(MAX_LICENSE_ASSIGNMENTS + 3)]
    weird = [
        Obj(entityId=None, entityDisplayName="x", assignedLicense=None, properties=None),
        Obj(entityId="dup", entityDisplayName="a\x01", assignedLicense=None, properties=None),
        Obj(entityId="dup", entityDisplayName="b", assignedLicense=None, properties=None),
    ]
    reading = normalize_license_assignments(
        list(reversed(many)) + weird, instance_uuid="i", entity_types={}
    )
    assert len(reading.values) == MAX_LICENSE_ASSIGNMENTS
    # 並べてから切る（応答の順に依らない）。重複には #2 を付ける。
    assert "dup" in reading.values and "dup#2" in reading.values
    assert reading.values["dup"]["entity_name"] == "a"
    assert reading.summary["skipped"] == 1
    assert reading.summary["dropped"] == 5
    # 返った件数（entityId の無い 1 件も数える）。
    assert reading.summary["assignments"] == MAX_LICENSE_ASSIGNMENTS + 6
    long_id = "x" * 300
    long = normalize_license_assignments([assignment(long_id, "esx")], instance_uuid="i", entity_types={})
    assert list(long.values) == ["x" * 200]


def test_license_property_profile_counts_shapes_without_values():
    """道具が評価版の判定を実機で確かめるための集計（レビュー C）。値そのものは持たない。"""
    assignments = [
        assignment("host-1", "esx01", info=license_info(
            edition="eval", name="Evaluation Mode",
            properties=[key_value("Evaluation", True), key_value("expirationDate", NOW),
                        key_value("expirationHours", 500)],
        )),
        assignment("host-2", "esx02", info=license_info(
            edition=" EVAL ", properties=[key_value("Evaluation", False)],
        )),
        assignment("instance", "vcsa", info=license_info(
            edition="vc.evaluation.instance", properties=[key_value("Evaluation", "yes")],
        ), properties=[key_value("expirationDate", "2027-01-01T00:00:00Z")]),
        assignment("domain-c8", "cluster", info=license_info(edition="vsan.enterprise")),
    ]
    profile = license_property_profile(assignments)
    # "eval" と一致（前後の空白と大文字小文字を無視）、それ以外、eval を含む（部分一致）。
    assert (profile.edition_eval, profile.edition_other, profile.edition_contains_eval) == (2, 2, 3)
    assert profile.property_types == {
        "Evaluation": frozenset({"bool", "str"}),
        "expirationDate": frozenset({"datetime", "str"}),
        "expirationHours": frozenset({"int"}),
    }
    assert profile.property_sides == {
        "Evaluation": frozenset({"license"}),
        "expirationDate": frozenset({"assignment", "license"}),
        "expirationHours": frozenset({"license"}),
    }
    assert dict(profile.evaluation_values) == {"true": 1, "false": 1, "type=str": 1}
    text = repr(profile)
    for secret in (SECRET_KEY, SECRET_LABEL, "vc.evaluation.instance", "vsan.enterprise", "esx01", "yes"):
        assert secret not in text


def test_license_value_summary_keeps_expiry_when_too_large():
    rule = ENTITY_STATE_RULES["vcenter.license"]
    value = {
        "license_name": "名" * 300, "edition_key": "e" * 200, "evaluation": True, "target": "host",
        "entity_name": "表" * 200, "expires_at": "2027-01-01T00:00:00Z", "expiration": "date",
    }
    stored, truncated = _fit(rule, value, rule.digest(value))
    assert truncated and stored["expires_at"] == "2027-01-01T00:00:00Z"
    assert stored["expiration"] == "date" and stored["target"] == "host" and stored["evaluation"] is True


# --- vCenter の証明書（TLS の相手） ----------------------------------------------------


def make_der(not_after):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "vcsa.example.com")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(1).not_valid_before(not_after - timedelta(days=30)).not_valid_after(not_after)
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.DER)


class Sock:
    def __init__(self, der):
        self.der = der

    def getpeercert(self, binary_form=False):
        assert binary_form
        return self.der


def stub_content(*ders):
    import threading

    stub = Obj(pool=[(Obj(sock=Sock(der)), 0.0) for der in ders], lock=threading.Lock())
    return Obj(propertyCollector=Obj(_stub=stub))


def test_tls_not_after_reads_the_pooled_connection_without_a_new_connection():
    until = datetime(2028, 5, 1, 0, 0, tzinfo=timezone.utc)
    assert tls_not_after(stub_content(make_der(until))) == until
    assert tls_not_after(stub_content()) is None
    assert tls_not_after(stub_content(None)) is None
    assert tls_not_after(Obj(propertyCollector=Obj(_stub=Obj()))) is None
    assert tls_not_after(stub_content(b"not a certificate")) is None


# --- vCenter 単位の読み取り ---------------------------------------------------------


def vcenter_read(assignments=(), *, error=None, not_after=None, cert_error=None, licenses=None):
    calls = []

    def query(content):
        calls.append("query")
        if error is not None:
            raise error
        return list(assignments)

    def peer(content):
        if cert_error is not None:
            raise cert_error
        return not_after

    def owned(content):
        return licenses

    read = VCenterRead(query_licenses=query, peer_not_after=peer, owned_licenses=owned)
    return read, calls


def test_vcenter_read_calls_query_once_and_patches_the_service_instance():
    until = datetime(2028, 5, 1, tzinfo=timezone.utc)
    read, calls = vcenter_read(
        [assignment("instance", "vcsa"), assignment("host-1", "esx")],
        not_after=until,
        licenses=[license_info(), license_info()],
    )
    assert is_vcenter_read(read) and read.scope == "vcenter"
    outcome = read.read(Obj(about=Obj(instanceUuid="instance")), {"host-1": "HostSystem"}, deadline=float("inf"))
    assert calls == ["query"]
    patch = outcome.patches[VCENTER_MOID]
    assert patch.keys == frozenset(VCENTER_KEYS)
    assert patch.values["vcenter.certificate", ""] == {"not_after": "2028-05-01T00:00:00Z", "source": "tls_peer"}
    assert {element for key, element in patch.values if key == "vcenter.license"} == {"instance", "host-1"}
    summary = patch.values["vcenter.licenses", ""]
    assert summary["assignments"] == 2 and summary["unassigned"] == 0
    assert outcome.warnings == () and outcome.hosts == 1 and outcome.elements == 2
    assert SECRET_KEY not in repr(outcome) and SECRET_LABEL not in repr(outcome)


def test_vcenter_read_counts_unassigned_licenses_in_memory_only():
    other = license_info()
    other.licenseKey = "BBBBB-OTHER"
    read, _ = vcenter_read([assignment("instance", "vcsa")], licenses=[license_info(), other])
    outcome = read.read(Obj(about=Obj(instanceUuid="instance")), {}, deadline=float("inf"))
    summary = outcome.patches[VCENTER_MOID].values["vcenter.licenses", ""]
    assert summary["unassigned"] == 1
    assert "BBBBB" not in repr(outcome)


def test_vcenter_read_failure_is_a_warning_and_carries_license_keys(caplog):
    caplog.set_level(logging.DEBUG)
    read, _ = vcenter_read(error=vim.fault.NoPermission(privilegeId="System.View"),
                           not_after=datetime(2028, 1, 1, tzinfo=timezone.utc))
    outcome = read.read(Obj(about=Obj(instanceUuid="i")), {}, deadline=float("inf"))
    patch = outcome.patches[VCENTER_MOID]
    assert patch.keys == frozenset({"vcenter.certificate"})
    assert any("ライセンス" in w and "NoPermission" in w for w in outcome.warnings)
    # ログにも警告にも、ライセンスキー・ラベルの文字列が出ない（レビュー）。
    assert caplog.records, "読み取りの失敗はログに残る"
    assert all(SECRET_KEY not in r.getMessage() and SECRET_LABEL not in r.getMessage() for r in caplog.records)
    assert SECRET_KEY not in caplog.text and SECRET_LABEL not in caplog.text
    assert SECRET_KEY not in repr(outcome) and SECRET_LABEL not in repr(outcome)


def test_vcenter_read_failure_with_the_key_in_the_fault_does_not_log_the_key(caplog):
    """fault の本文にキーが入っていても、ログと警告には型の名前しか出さない。"""
    caplog.set_level(logging.DEBUG)
    fault = vim.fault.InvalidLicense(licenseContent=SECRET_KEY)
    fault.msg = f"bad key {SECRET_KEY}"
    read, _ = vcenter_read(error=fault, licenses=[license_info()])
    outcome = read.read(Obj(about=Obj(instanceUuid="i")), {}, deadline=float("inf"))
    assert any("InvalidLicense" in w for w in outcome.warnings)
    assert SECRET_KEY not in caplog.text and SECRET_KEY not in repr(outcome)


def test_vcenter_read_empty_assignments_observe_the_license_key_without_elements():
    """0 件の回は vcenter.license を観測したことにし（要素なし）、1 回持ち越すかは保存の側が決める（レビュー E）。"""
    read, _ = vcenter_read([])
    outcome = read.read(Obj(about=Obj(instanceUuid="i")), {}, deadline=float("inf"))
    patch = outcome.patches[VCENTER_MOID]
    assert {"vcenter.license", "vcenter.licenses"} <= patch.keys
    assert not [key for key, _ in patch.values if key == "vcenter.license"]
    assert patch.values["vcenter.licenses", ""]["assignments"] == 0


def test_vcenter_read_without_tls_certificate_carries_it_with_a_warning():
    read, _ = vcenter_read([assignment("i", "vcsa")], cert_error=AttributeError("pool"))
    outcome = read.read(Obj(about=Obj(instanceUuid="i")), {}, deadline=float("inf"))
    assert "vcenter.certificate" not in outcome.patches[VCENTER_MOID].keys
    assert any("TLS" in w for w in outcome.warnings)
    read, _ = vcenter_read([assignment("i", "vcsa")], not_after=None)
    outcome = read.read(Obj(about=Obj(instanceUuid="i")), {}, deadline=float("inf"))
    assert "vcenter.certificate" not in outcome.patches[VCENTER_MOID].keys


def test_vcenter_read_past_the_deadline_does_not_call(monkeypatch):
    monkeypatch.setattr(reader, "monotonic", lambda: 200.0)
    read, calls = vcenter_read([assignment("i", "vcsa")])
    outcome = read.read(Obj(about=Obj(instanceUuid="i")), {}, deadline=100.0)
    assert calls == [] and outcome.patches == {}
    assert any("上限の時間" in w for w in outcome.warnings)


def test_apply_vcenter_read_only_touches_the_carried_service_instance():
    observation = normalize_entity_states([], instance_uuid="i", started_at=NOW, observed_at=NOW)
    values = {("vcenter.licenses", ""): {"assignments": 0}}
    outcome = HostReadOutcome(
        patches={VCENTER_MOID: HostPatch(frozenset({"vcenter.licenses"}), values)},
        warnings=("w",), finished_at=NOW + timedelta(seconds=3), hosts=1, elements=0,
    )
    apply_vcenter_read(observation, outcome)
    vc = observation.entities[VCENTER_MOID]
    assert vc.values == values and "vcenter.licenses" not in vc.carry_over
    assert observation.warnings == ["w"] and observation.observed_at == NOW + timedelta(seconds=3)
    stray = HostReadOutcome(
        patches={VCENTER_MOID: HostPatch(frozenset({"vcenter.license"}), values)},
        warnings=(), finished_at=NOW, hosts=1, elements=0,
    )
    with pytest.raises(ValueError):
        apply_vcenter_read(normalize_entity_states([], instance_uuid="i", started_at=NOW, observed_at=NOW), stray)


def test_tls_der_from_vcsim_like_dates_is_aware_utc():
    der = make_der(datetime(2084, 1, 29, 16, 0, tzinfo=timezone.utc))
    assert tls_not_after(stub_content(der)).tzinfo == dt.UTC


@pytest.mark.parametrize(
    ("edition", "expected"),
    [
        ("eval", True),
        (" EVAL ", True),
        # 実機（vCenter 8.0.3）では、期限のある評価ライセンスの editionKey が "eval" と一致せず、"eval" を含む形で返った。
        ("esx.eval.cpuPackage", True),
        ("vc.evaluation.instance", True),
        ("esx.enterprisePlus.cpuPackage", False),
        ("vc.standard.instance", False),
        ("", False),
        (None, False),
    ],
)
def test_evaluation_is_decided_by_eval_in_the_edition_key(edition, expected) -> None:
    assert reader.is_evaluation_edition(edition) is expected


def test_vcenter_read_skips_the_unassigned_count_when_the_query_used_up_the_limit(monkeypatch):
    """割り当ての問い合わせが上限を使い切ったら、止められない次の呼び出し（未割り当ての数）は始めない。"""
    clock = {"now": 100.0}
    monkeypatch.setattr(reader, "monotonic", lambda: clock["now"])
    owned_calls = []

    def query(content):
        clock["now"] = 200.0  # 問い合わせのあいだに上限（150）を過ぎる
        return [assignment("instance", "vcsa")]

    def owned(content):
        owned_calls.append(1)
        return [license_info()]

    read = VCenterRead(query_licenses=query, peer_not_after=lambda content: None, owned_licenses=owned)
    outcome = read.read(Obj(about=Obj(instanceUuid="instance")), {}, deadline=150.0)
    assert owned_calls == []
    patch = outcome.patches[VCENTER_MOID]
    # 読めた割り当ては捨てない。未割り当ての数だけ不明（None）にする。
    assert patch.values["vcenter.licenses", ""]["unassigned"] is None
    assert {element for key, element in patch.values if key == "vcenter.license"} == {"instance"}
