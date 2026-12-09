"""NFS の接続先（``storage.nfs``）を LLM と調査資料の出力に渡さないことを固定する（Issue #562 の PR C）。

接続先はそのまま保存し、viewer 以上の API で返す（計画書 8.3 の N3）。チャット・ダイジェスト・調査資料
（インシデントの出力・タイムラインの出力）は、状態の表も対応の表も読まない。読むモジュールを足すときは、
匿名化か除外を決めてからこの許可の一覧を直す。
"""

from __future__ import annotations

import re
from pathlib import Path

import vcenter_event_assistant

ROOT = Path(vcenter_event_assistant.__file__).parent
# 状態の表・対応の表・storage.nfs を名前で参照してよいモジュール。
ALLOWED = {
    "api/routes/inventory.py",
    "collectors/storage_mapping.py",
    "db/models.py",
    "services/entity_state.py",
    "services/entity_state_views.py",
    "services/inventory.py",
    "services/storage_mapping.py",
    "services/storage_mounts.py",
    "mocks/mock_inventory.py",
    # ジョブの登録・起動と停止・設定の名前だけ（値は読まない）。
    "jobs/scheduler.py",
    "main.py",
    "settings.py",
}
PATTERN = re.compile(
    r"InventoryEntityState\b|inventory_entity_states\b|InventoryDatastoreDevice|inventory_datastore_devices"
    r"|storage\.nfs|STORAGE_NFS|entity_state_views|storage_mapping"
)
# LLM と調査資料の出力の入口。ここから参照されていないことを、名前の一致と import の両方で見る。
GUARDED = (
    "services/llm",
    "services/chat",
    "services/digest",
    "services/incident_export.py",
    "services/incident_timeline_export.py",
    "services/incident_timeline_snapshot.py",
    "services/incident_timeline_view.py",
    "services/investigation_export_format.py",
)


def _sources() -> dict[str, str]:
    return {
        path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8")
        for path in ROOT.rglob("*.py")
        if "__pycache__" not in path.parts
    }


def test_only_allowed_modules_reference_the_state_and_mapping_tables():
    referencing = {name for name, text in _sources().items() if PATTERN.search(text)}
    assert referencing <= ALLOWED, sorted(referencing - ALLOWED)


def test_llm_and_export_modules_do_not_reference_storage_nfs():
    sources = _sources()
    guarded = [
        name for name in sources if any(name == g or name.startswith(f"{g}/") for g in GUARDED)
    ]
    # 入口のパスが変わったら、この試験が空振りしないように気づけるようにする。
    for entry in GUARDED:
        assert any(name == entry or name.startswith(f"{entry}/") for name in guarded), entry
    assert [name for name in guarded if PATTERN.search(sources[name])] == []
