"""既存のチャットとダイジェストの匿名化の出力を固定する（Issue #555 の計画書 9.2）。

Issue #555 の材料の許可リスト（``services/llm/incident_llm_material.py``）を足しても、チャットとダイジェストの
関数（``anonymize_chat_for_llm``・``anonymize_for_llm``・``_COLLECT_KEYS``）の結果が変わらないことを確かめる。
期待値は、許可リストを足す前の main の出力をそのまま写したもの。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from vcenter_event_assistant.services.chat.chat_incident_timeline import (
    IncidentTimelineEntry,
    build_chat_incident_timeline,
)
from vcenter_event_assistant.services.llm.llm_anonymization import anonymize_chat_for_llm, anonymize_for_llm

_T = datetime(2026, 12, 1, 3, 0, tzinfo=timezone.utc)


def _payload() -> dict[str, Any]:
    return {
        "vcenter_label": "vc-prod-01",
        "top_notable_event_groups": [
            {
                "entity_name": "esx01.example.com", "entity_moid": "host-12", "user_name": "VSPHERE.LOCAL\\admin",
                "message": "Host esx01 (10.0.0.5) lost connection to vm-34 on vc-prod-01; esx01.example.com down",
            },
            {
                "entity_name": "db-vm-7", "entity_moid": "vm-34", "username": "operator1",
                "message": "db-vm-7 on datastore-55 migrated by operator1 via 192.168.1.20",
            },
        ],
        "event_type": "HostConnectionLostEvent",
        "count": 3,
    }


_GROUPS = [
    {
        "entity_name": "__LM_ENTITY_001__",
        "entity_moid": "__LM_MOID_001__",
        "user_name": "__LM_USER_001__",
        "message": (
            "Host __LM_ENTITY_001__ (__LM_IP_001__) lost connection to __LM_MOID_002__ on __LM_VCENTER_001__; "
            "__LM_ENTITY_001__ down"
        ),
    },
    {
        "entity_name": "__LM_ENTITY_002__",
        "entity_moid": "__LM_MOID_002__",
        "username": "__LM_USER_002__",
        "message": "__LM_ENTITY_002__ on __LM_MOID_003__ migrated by __LM_USER_002__ via __LM_IP_002__",
    },
]
_TIMELINE_ITEMS = [
    {"timestamp_utc": "2026-12-01T03:00:00Z", "kind": "event", "title": "HostConnectionLostEvent", "trigger_id": None},
    {"timestamp_utc": "2026-12-01T03:00:00Z", "kind": "metric", "title": "CPU __LM_ENTITY_001__ 95%", "trigger_id": None},
]
_COMMON_REVERSE = {
    "__LM_MOID_001__": "host-12",
    "__LM_MOID_002__": "vm-34",
    "__LM_VCENTER_001__": "vc-prod-01",
    "__LM_ENTITY_001__": "esx01.example.com",
    "__LM_USER_001__": "VSPHERE.LOCAL\\admin",
    "__LM_ENTITY_002__": "db-vm-7",
    "__LM_USER_002__": "operator1",
    "__LM_IP_001__": "10.0.0.5",
    "__LM_IP_002__": "192.168.1.20",
    "__LM_MOID_003__": "datastore-55",
}


def test_chat_anonymization_output_is_unchanged() -> None:
    timeline = build_chat_incident_timeline([
        IncidentTimelineEntry.for_host_metric(
            timestamp_utc=_T, host="esx01.example.com", host_label="esx01.example.com", prefix="CPU ", suffix=" 95%",
        ),
        IncidentTimelineEntry(timestamp_utc=_T, kind="event", title="HostConnectionLostEvent"),
    ])

    payload, contents, attachments, filenames, reverse = anonymize_chat_for_llm(
        _payload(),
        ["esx01 と db-vm-7 を調べて。vc-prod-01.example.local の 10.0.0.5 も", "host-12 の状態は？"],
        extra_vcenter_strings=["vc-prod-01", "vc-prod-01.example.local"],
        attachment_texts=["log: esx01.example.com 10.0.0.9 vm-34"],
        attachment_filenames=["esx01.log"],
        incident_timeline=timeline,
    )

    assert payload == {
        "vcenter_label": "__LM_VCENTER_001__",
        "top_notable_event_groups": _GROUPS,
        "event_type": "HostConnectionLostEvent",
        "count": 3,
        "incident_timeline": {"columns": [{
            "timestamp_utc": "2026-12-01T03:00:00Z",
            "bucket_start_utc": None,
            "bucket_end_utc": None,
            "items": _TIMELINE_ITEMS,
            "visible_items": _TIMELINE_ITEMS,
            "hidden_count": 0,
        }]},
    }
    assert contents == [
        "__LM_ENTITY_001__ と __LM_ENTITY_002__ を調べて。__LM_VCENTER_002__ の __LM_IP_001__ も",
        "__LM_MOID_001__ の状態は？",
    ]
    assert attachments == ["log: __LM_ENTITY_001__ __LM_IP_003__ __LM_MOID_002__"]
    assert filenames == ["__LM_ENTITY_001__.log"]
    assert reverse == {
        **_COMMON_REVERSE,
        "__LM_VCENTER_002__": "vc-prod-01.example.local",
        "__LM_IP_003__": "10.0.0.9",
    }


def test_digest_anonymization_output_is_unchanged() -> None:
    context, markdown, reverse = anonymize_for_llm(
        _payload(), "## esx01 と vc-prod-01 (10.0.0.5)", extra_vcenter_strings=["vc-prod-01"],
    )

    assert context == {
        "vcenter_label": "__LM_VCENTER_001__",
        "top_notable_event_groups": _GROUPS,
        "event_type": "HostConnectionLostEvent",
        "count": 3,
    }
    assert markdown == "## __LM_ENTITY_001__ と __LM_VCENTER_001__ (__LM_IP_001__)"
    assert reverse == _COMMON_REVERSE
