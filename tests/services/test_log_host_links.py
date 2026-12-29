"""ログのホストの候補と、対応の状態の判定（Issue #569 の PR B1b）。DB を使わない。"""

from __future__ import annotations

import pytest

from vcenter_event_assistant.db.models import LogHostLink
from vcenter_event_assistant.services.log_host_links import HostIndex, HostRef, link_status

HOSTS = (
    HostRef("host-1", "esxi-1.example.net"), HostRef("host-2", "esxi-1.example.org"), HostRef("host-3", "esxi-3"),
    HostRef("host-4", "192.0.2.14"), HostRef("host-5", "2001:db8::5"), HostRef("host-6", "192"), HostRef("host-7", ""),
)


@pytest.mark.parametrize(("notation", "chosen", "expected"), [
    ("192.0.2.99", ["ESXi-3"], [("host-3", "inventory_host")]),
    # 段は順に見て、最初に当たった段だけを返す。
    ("esxi-3", ["esxi-1.example.net"], [("host-1", "inventory_host")]),
    ("esxi-3", ["typed-by-hand"], [("host-3", "name")]),
    # 設定で選んだ名前は、短い名前だけの一致では使わない。
    ("192.0.2.99", ["esxi-1"], []),
    ("nat", ["esxi-3", "typed-by-hand", "esxi-1.example.net"], [("host-1", "inventory_host"), ("host-3", "inventory_host")]),
    ("ESXI-1.example.net.", [], [("host-1", "name")]),
    ("2001:0DB8:0:0::0005", [], [("host-5", "name")]),
    ("esxi-1", [], [("host-1", "short_name"), ("host-2", "short_name")]),
    ("esxi-3.example.net", [], [("host-3", "short_name")]),
    # ドメインの違う FQDN どうしと、IP の最初の数字は比べない。
    ("esxi-1.example.com", [], []),
    ("192.0.2.15", [], []),
    (".", [], []),
], ids=[
    "chosen-host", "chosen-host-first", "unknown-chosen-host", "chosen-short-name", "two-chosen-hosts", "trailing-dot",
    "ipv6-spelling", "short-name-of-two", "fqdn-of-short-name", "other-domain", "ip-is-not-a-label", "only-dot",
])
def test_candidates(notation, chosen, expected):
    found = HostIndex(HOSTS).candidates(notation, chosen)
    assert [(item.host_moid, item.match) for item in found] == expected


@pytest.mark.parametrize(("problem", "current", "moid", "readable", "expected"), [
    ("ambiguous", "uuid-2", "gone", False, "ambiguous"),
    ("vcenter_log", "uuid-2", "gone", False, "vcenter_log"),
    (None, "uuid-2", "gone", False, "instance_changed"),
    (None, "uuid-1", "gone", False, "host_missing"),
    (None, "uuid-1", "host-1", False, "unverified"),
    (None, "uuid-1", "host-1", True, "ok"),
    (None, None, "host-1", True, "ok"),
], ids=["ambiguous", "vcenter-log", "instance-changed", "host-missing", "unverified", "ok", "no-current-instance"])
def test_status_order(problem, current, moid, readable, expected):
    link = LogHostLink(host_moid=moid, vcenter_instance_uuid="uuid-1")
    assert link_status(link, problem, instance_uuid=current, host_moids={"host-1"}, settings_readable=readable) == expected


def test_link_without_an_instance_uuid_is_not_changed():
    link = LogHostLink(host_moid="host-1", vcenter_instance_uuid=None)
    assert link_status(link, None, instance_uuid="uuid-2", host_moids={"host-1"}, settings_readable=True) == "ok"
