"""NFS の接続先（``storage.nfs``）と、LUN とパス（``storage.path``・``storage.lun``）、物理 NIC のリンク
（``host.pnic``）を LLM・通知・調査資料の出力に渡さないことを固定する（Issue #562 の PR C・PR E2a、Issue #567 の PR C1b）。

パスの名前には IQN・WWN・iSCSI のアドレスが入り、LUN の要素はデバイス ID である。

接続先はそのまま保存し（今の値と、``history=True`` の変化の ``old_value``・``new_value``）、viewer 以上の
API で返す（計画書 8.3 の N3）。対応の表の ``datastore_name`` も、LLM に渡すなら匿名化の対象になる。

確かめ方:

1. 名前の照合（``references``）: 状態の表（今の値と変化）・対応の表・``storage.nfs``・状態を読む関数の名前を
   ソースの文字列で探す。参照してよいモジュールは ``ALLOWED`` に固定する。
2. import の推移（``reachable``）: 守る側の入口（LLM・チャット・ダイジェスト・調査資料の出力・通知・
   調べもの・監査ログ）から import を AST で推移的にたどり、表を読むモジュール（``READERS``）に届かない
   ことと、届いたモジュールが名前の照合に当たらないことを確かめる。型と模擬のデータだけを定義する
   モジュール（``DEFINITIONS``）は、名前の照合からは外す（たどるのは続ける）。

読むモジュールを足すときは、匿名化か除外を決めてから、この一覧を直す。
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import vcenter_event_assistant

ROOT = Path(vcenter_event_assistant.__file__).parent
PACKAGE = "vcenter_event_assistant"
PATTERN = re.compile(
    r"InventoryEntityState\w*|inventory_entity_state\w*|InventoryDatastoreDevice|inventory_datastore_devices"
    r"|storage\.nfs|STORAGE_NFS|entity_state_views|storage_mapping|apply_entity_states"
    r"|get_entity_state\w*|ENTITY_STATE_RULES"
    r"|storage\.path\b|storage\.lun\b|STORAGE_PATH_KEY|STORAGE_LUN_KEY|STORAGE_PATH_RULES"
    r"|host\.pnic\b|HOST_PNIC_\w+|persist_host_pnics|services\.pnic_state"
)
# 状態の表・対応の表・storage.nfs を名前で参照してよいモジュール。
ALLOWED = {
    "api.routes.inventory",
    "api.schemas.inventory",
    "collectors.storage_mapping",
    "collectors.storage_path_values",
    "db.models",
    "jobs.scheduler",
    "main",
    "mocks.mock_inventory",
    "services.entity_state",
    "services.entity_state_views",
    "services.inventory",
    # 物理 NIC のリンク（host.pnic。Issue #567 の PR C1b）の規則と保存。
    "services.pnic_state",
    "services.storage_mapping",
    "services.storage_mounts",
    "services.storage_paths",
    "settings",
    "services.event_patterns.group_relations",
    # 発火時の材料（Issue #577 の PR E1a）。今の状態（要素の無いキー）・状態の変化（ENTITY_STATE_RULES のキー）・
    # マウントの状態だけを evidence_payload に残し、LUN とパスと NFS の接続先は読まない（材料は PR E2 で
    # 調査資料の出力に入る）。守る側の入口から import で届かないことは READERS で固定する。
    "services.alert_evidence",
    # 状態のアラート（Issue #576 の PR C1b）。下の VETTED_READERS を見る。
    "services.entity_state_alert_source",
}
# 守る側の入口から届いてよい、対応の表を読むモジュール（決めた理由つき）。名前の照合からも外す。
# - group_relations（Issue #573 の PR G）: 検知の時点の対応の表で、デバイスがローカルか共有かを決め、共有なら
#   データストアの moid と名前を返す。調整役の決定（2026-12-10、計画書 docs/plans/2026-12-09-detection-grouping.md の
#   6 章の PR G の項）で、分類は通知の「ローカルのデバイス n 件」とまとめ方に使ってよく、データストアの名前は
#   タイムラインのカードにだけ出す。名前が通知（件名・本文・JSON）と調査資料の出力（Markdown・ZIP、保存した
#   スナップショットからも）に入らないことは、tests/services/alerting/test_event_pattern_grouping_eval.py と
#   tests/test_event_patterns_api.py で固定している。要素（デバイス ID）と NFS の接続先は返さない。
#   通知と概要は名前を読まない（``read_group_relations`` の ``with_datastores`` の既定は False。名前を読むのは
#   タイムラインだけ）。届いてよい守る側の入口は、ここに挙げたものだけ（ほかの入口から届いたら落とす）。
VETTED_READERS: dict[str, frozenset[str]] = {
    "services.event_patterns.group_relations": frozenset({
        "services.alerting.alert_eval",
        "services.alerting.alert_eval_event_pattern",
        "services.incident_timeline_view",
        "services.incident_timeline_export",
        # Issue #555 の PR D1: プレビューはタイムラインを組み立てて送る（build_incident_timeline_view を呼ぶ）。
        # データストアの名前は材料の分類表（incident_llm_material）でトークンに置き換え、原文は送らない。
        "services.incident_llm_preview",
    }),
    # 状態のアラート（Issue #576 の計画書 2.3 の「C1b への申し送り」）: host.time・host.ntp・storage.mount と、期限
    # （host.certificate・vcenter.certificate・vcenter.license。PR C2）の、判定に要る項目だけを読む。返すのは判定・時刻・対象の
    # 名前・差の秒数・届かないマウントの数・期限と、ライセンスの名前・評価版か・割り当て先（計画書 2.3 の「通知に出す範囲」）で、
    # NTP のサーバー名・データストア名・ライセンスの editionKey と要素の ID・センサーの名前と ID は返さない（通知に出ないことは
    # tests/services/alerting/test_entity_state_alerts.py・test_entity_state_expiry_alerts.py・test_entity_state_sensor_alerts.py と
    # tests/test_entity_state_alert_flow.py・test_entity_state_expiry_flow.py・test_entity_state_sensor_flow.py で固定）。届いてよいのは、評価と、それを呼ぶ alert_eval だけ。
    "services.entity_state_alert_source": frozenset({
        "services.alerting.alert_eval",
        "services.alerting.alert_eval_entity_state",
    }),
}
# まとまりに添えたデータストア（PR G の ``device_datastores``）を名前で参照してよいモジュール。
# 調査資料の出力は、外すためだけに参照する。Issue #555 の材料の分類（services.llm.incident_llm_material）は、
# 生成でだけ名前を匿名化して渡すために参照する（2026-12-10 の利用者の決定。計画書
# docs/plans/2026-12-08-llm-investigation-summary.md の 13.16 の U2）。名前が原文で出ないことは
# tests/services/llm/test_incident_llm_material.py で固定している。チャットとダイジェストには渡さない。
DEVICE_DATASTORES = re.compile(r"\bdevice_datastores\b")
DEVICE_DATASTORES_ALLOWED = {
    "api.schemas.incident_timeline_view",
    "services.event_patterns.group_relations",
    "services.incident_timeline_export",
    "services.incident_timeline_view",
    "services.llm.incident_llm_material",
}
# 表を読み書きするモジュール。守る側の入口から import でたどり着いてはいけない。
READERS = {
    "api.routes.inventory",
    "services.alert_evidence",
    "services.entity_state_views",
    "services.inventory",
    "services.pnic_state",
    "services.storage_jobs",
    "services.storage_mapping",
    "services.storage_mounts",
    "services.storage_paths",
}
# 型・規則・模擬のデータを定義するだけのモジュール（名前の照合から外す。import はたどる）。
DEFINITIONS = {
    # 応答の型だけ（パスと LUN の応答の説明にキーの名前を書く）。
    "api.schemas.inventory",
    "collectors.entity_state",
    "collectors.storage_mapping",
    "collectors.storage_path_values",
    "db.models",
    "mocks.mock_inventory",
    "services.entity_state",
    "settings",
}
GUARDED = (
    "services.llm",
    "services.chat",
    "services.digest",
    "services.incident_export",
    "services.incident_timeline_export",
    "services.incident_timeline_snapshot",
    "services.incident_timeline_view",
    "services.investigation_export_format",
    "services.alerting",
    "services.research",
    "auth.audit",
    "api.diagnostics_audit",
    # Issue #555 の PR D1: LLM に送る構造を組み立てるプレビュー（計画書 9.1）。
    "services.incident_llm_preview",
    # Issue #577 の PR E2: 発火時の材料を調査資料の出力（タイムライン・インシデント）に入れる書式。材料は
    # services.alert_evidence が集める（READERS）。書式はそれを import せず、保存した材料だけを読む。
    "services.alert_evidence_report",
    # Issue #555 の PR D2b: 一時保存の構造を LLM に送り、戻した文を保存する生成（計画書 9.1）。
    "services.incident_llm_generate",
)


def references(text: str) -> bool:
    return PATTERN.search(text) is not None


def _module_name(path: Path) -> str:
    parts = path.relative_to(ROOT).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def load_sources() -> dict[str, tuple[bool, str]]:
    """モジュール名（パッケージ名を除く）→（パッケージか、ソース）。"""
    return {
        _module_name(path): (path.name == "__init__.py", path.read_text(encoding="utf-8"))
        for path in ROOT.rglob("*.py")
        if "__pycache__" not in path.parts
    }


def imports(name: str, sources: dict[str, tuple[bool, str]]) -> set[str]:
    """``name`` が import するパッケージ内のモジュール（相対 import と ``from a import b`` の b も見る）。"""
    is_package, text = sources[name]
    here = name if is_package else name.rpartition(".")[0]
    found: set[str] = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parts = [p for p in here.split(".") if p]
                parts = parts[: len(parts) - (node.level - 1)] if node.level > 1 else parts
                base = ".".join([PACKAGE, *parts, *([node.module] if node.module else [])])
            else:
                base = node.module or ""
            found.add(base)
            found.update(f"{base}.{alias.name}" for alias in node.names)
    result: set[str] = set()
    for target in found:
        if target != PACKAGE and not target.startswith(f"{PACKAGE}."):
            continue
        local = target.removeprefix(PACKAGE).removeprefix(".")
        while local and local not in sources:
            local = local.rpartition(".")[0]
        if local:
            result.add(local)
    return result


def reachable(entries: list[str], sources: dict[str, tuple[bool, str]]) -> dict[str, str | None]:
    """入口から import でたどり着くモジュールと、たどり着いた元（入口は None）。"""
    seen: dict[str, str | None] = {entry: None for entry in entries}
    stack = list(entries)
    while stack:
        current = stack.pop()
        for target in imports(current, sources):
            if target not in seen:
                seen[target] = current
                stack.append(target)
    return seen


def violations(entries: list[str], sources: dict[str, tuple[bool, str]]) -> list[str]:
    """表を読むモジュールに届いた経路と、名前の照合に当たったモジュールを返す。"""
    seen = reachable(entries, sources)

    def chain(name: str) -> str:
        path = [name]
        while (parent := seen[path[-1]]) is not None:
            path.append(parent)
        return " <- ".join(path)

    found = [f"reader: {chain(name)}" for name in seen if name in READERS]
    # 決めた入口だけが届いてよい読み手。入口ごとにたどり、ほかの入口から届いたら違反にする。
    for reader, allowed in VETTED_READERS.items():
        if reader not in seen:
            continue
        for entry in entries:
            if entry not in allowed and reader in reachable([entry], sources):
                found.append(f"vetted reader {reader} reached from {entry}")
    found += [
        f"reference: {chain(name)}"
        for name in seen
        if name not in DEFINITIONS and name not in READERS and name not in VETTED_READERS
        and references(sources[name][1])
    ]
    return sorted(found)


def guarded_entries(sources: dict[str, tuple[bool, str]]) -> list[str]:
    return [name for name in sources if any(name == g or name.startswith(f"{g}.") for g in GUARDED)]


def test_only_allowed_modules_reference_the_state_and_mapping_tables():
    referencing = {name for name, (_, text) in load_sources().items() if references(text)}
    assert referencing <= ALLOWED, sorted(referencing - ALLOWED)


def test_guarded_modules_do_not_reach_the_state_and_mapping_tables():
    sources = load_sources()
    entries = guarded_entries(sources)
    # 入口のパスが変わったら、この試験が空振りしないように気づけるようにする。
    for guarded in GUARDED:
        assert any(name == guarded or name.startswith(f"{guarded}.") for name in entries), guarded
    assert violations(entries, sources) == []


# Issue #555 の材料のモジュール（データストアの名前などを匿名化して LLM に渡す）。チャット・ダイジェスト・
# 通知・調査資料の出力から import で届かないことを固定する（計画書 2.7 の線引き）。届いてよい入口は
# ``MATERIAL_ENTRIES`` に理由つきで足す（PR D1 でプレビューを足した。生成の入口は PR D2 で足す）。
MATERIAL_MODULES = frozenset({"services.llm.incident_llm_material", "services.llm.incident_llm_values"})
MATERIAL_ENTRIES: frozenset[str] = frozenset({
    # PR D1: 材料を組み立て、匿名化した構造を一時保存に入れる（Issue #555 の生成の入口）。
    "services.incident_llm_preview",
})


def material_violations(
    entries: list[str],
    sources: dict[str, tuple[bool, str]],
    modules: frozenset[str] = MATERIAL_MODULES,
    allowed_entries: frozenset[str] = MATERIAL_ENTRIES,
) -> list[str]:
    found: list[str] = []
    for entry in entries:
        if entry in modules or entry in allowed_entries:
            continue
        reached = reachable([entry], sources)
        found += [f"{module} reached from {entry}" for module in sorted(modules) if module in reached]
    return sorted(found)


def test_guarded_modules_do_not_reach_the_llm_material():
    sources = load_sources()
    assert all(module in sources for module in MATERIAL_MODULES)
    assert material_violations(guarded_entries(sources), sources) == []


# Issue #555 の生成した文（戻した後の本文と根拠）を読み書きするモジュール（PR C2）。チャット・ダイジェスト・
# 通知・調査資料の出力から import で届かないことを固定する（生成した文は、インシデントの詳細とチャットのタブの
# 一覧の API だけで見せる。計画書 5.2）。届いてよい入口は ``LLM_TEXT_ENTRIES`` に理由つきで足す。
LLM_TEXT_MODULES = frozenset({"services.incident_llm_texts", "api.schemas.incident_llm_texts"})
LLM_TEXT_ENTRIES: frozenset[str] = frozenset({
    # PR D2b: 生成した文を ``save_llm_text`` で保存する（件数の上限もここで確かめる）。読み出しには使わない。
    "services.incident_llm_generate",
})


def test_guarded_modules_do_not_reach_the_llm_texts():
    sources = load_sources()
    assert all(module in sources for module in LLM_TEXT_MODULES)
    entries = guarded_entries(sources)
    assert material_violations(entries, sources, LLM_TEXT_MODULES, LLM_TEXT_ENTRIES) == []


# 経過（メモと、生成した文の写し）を名前で参照してよいモジュール（Issue #555 の PR F1）。表のほかに、経過の本文を
# 持つ詳細（``read_incident_detail``・``IncidentDetails``・``IncidentDetail``・``EntryRead``）も見る。
INCIDENT_ENTRIES = re.compile(
    r"\bIncidentEntry\b|\bincident_entries\b|\bread_incident_detail\b|\bIncidentDetails?\b|\bEntryRead\b"
)
INCIDENT_ENTRIES_ALLOWED = {
    "api.routes.incidents",  # 詳細の表示、経過の追加と削除
    "api.schemas.incidents",  # 詳細と経過の応答の型
    "db.models",  # 表の定義
    "dev.diagnostics_seed",  # 開発用のデータ
    "dev.screenshot_e2e_seed",  # 開発用のデータ
    "services.diagnostics.runs",  # 診断の実行の記録を足す（読まない）
    "services.incident_export",  # 調査資料の出力（経過の本文を載せる。LLM には渡さない）
    "services.incident_llm_preview",  # LLM の材料の元を読む（本文は下の分類で除く）
    "services.incidents",  # 詳細の読み取りと、自動の記録
    "services.llm.incident_llm_material",  # 本文を送らない分類（計画書 2.2）
}
# 経過の本文を読む関数と型を持つモジュール。間に別のモジュールを挟んだ読みも、import の推移で捕まえる。
ENTRY_MODULES = frozenset({
    "api.routes.incidents", "api.schemas.incidents", "services.incident_export", "services.incident_llm_preview",
    "services.incidents",
})
# 届いてよい守る側の入口。チャット・ダイジェスト・通知・調べもの・監査は入れない。
ENTRY_ENTRIES = frozenset({
    "services.incident_export",  # 調査資料の出力
    "services.incident_llm_preview",  # 材料を組み立てる（本文は送らない）
    "services.incident_llm_generate",  # 保存の関数がインシデントの行のロックを使う（経過は読まない）
    "services.llm.incident_llm_material",  # 分類のために型の一覧を使う
    "services.llm.incident_llm_values",  # 種類の一覧（``EntryKind``）を使う
})


def test_only_allowed_modules_reference_the_incident_entries():
    referencing = {name for name, (_, text) in load_sources().items() if INCIDENT_ENTRIES.search(text)}
    assert referencing == INCIDENT_ENTRIES_ALLOWED


def test_chat_and_digest_do_not_reach_the_incident_entries():
    sources = load_sources()
    assert all(module in sources for module in ENTRY_MODULES)
    entries = guarded_entries(sources)
    assert ENTRY_ENTRIES <= set(entries)
    assert material_violations(entries, sources, ENTRY_MODULES, ENTRY_ENTRIES) == []


# 発火時の材料（Issue #577）を出力に入れる書式。LLM・チャット・ダイジェスト・通知から import で届かないことを
# 固定する（材料は LLM に渡さない。PR E1b の決定）。届いてよいのは調査資料の出力の入口だけ。
EVIDENCE_MODULES = frozenset({"services.alert_evidence_report"})
EVIDENCE_ENTRIES = frozenset({
    "services.alert_evidence_report",
    "services.incident_export",
    "services.incident_timeline_export",
})


def test_guarded_modules_other_than_exports_do_not_reach_the_evidence_report():
    sources = load_sources()
    assert all(module in sources for module in EVIDENCE_MODULES)
    entries = guarded_entries(sources)
    assert material_violations(entries, sources, EVIDENCE_MODULES, EVIDENCE_ENTRIES) == []


def test_generation_does_not_reach_the_timeline_or_the_material():
    """生成（PR D2b）は一時保存の構造だけを送る。タイムラインの組み立て・まとまりの読み手・材料の組み立て・
    表を読むモジュールのどれにも届かない（材料を組み立て直さない。計画書 4.2 の 4・9.1）。"""
    sources = load_sources()
    reached = reachable(["services.incident_llm_generate"], sources)
    forbidden = {
        *MATERIAL_MODULES, *READERS, *VETTED_READERS, "services.incident_llm_preview",
        "services.incident_timeline_view",
    }
    assert sorted(forbidden & set(reached)) == []


def test_llm_text_modules_do_not_reach_the_state_and_mapping_tables():
    """生成の処理（PR D2。守る側の入口に入る）が保存の関数を import しても、表を読むモジュールに届かない。"""
    sources = load_sources()
    assert violations(sorted(LLM_TEXT_MODULES), sources) == []


def test_material_violations_catch_an_import_from_chat():
    sources = fake(
        services__chat__x="from vcenter_event_assistant.services.llm import incident_llm_material",
        services__llm__incident_llm_material="from vcenter_event_assistant.services.llm import incident_llm_values",
        services__llm__incident_llm_values="",
    )
    assert material_violations(["services.chat.x"], sources) == [
        "services.llm.incident_llm_material reached from services.chat.x",
        "services.llm.incident_llm_values reached from services.chat.x",
    ]


# --- 照合そのものが、壊したときに落ちること ---


def fake(**modules: str) -> dict[str, tuple[bool, str]]:
    sources = {name.replace("__", "."): (False, text) for name, text in modules.items()}
    for name in list(sources):
        parts = name.split(".")
        for i in range(1, len(parts)):
            sources.setdefault(".".join(parts[:i]), (True, ""))
    return sources


def test_references_match_the_change_table_and_reader_functions():
    for text in (
        "from vcenter_event_assistant.db.models import InventoryEntityStateChange",
        "select(inventory_entity_state_changes)",
        "from vcenter_event_assistant.services.entity_state import ENTITY_STATE_RULES",
        "await get_entity_state_changes(session)",
        "await apply_entity_states(session)",
        "InventoryDatastoreDevice.datastore_name",
        "key == 'storage.nfs'",
        "key == 'storage.path'",
        "key = \"storage.lun\"",
        "from vcenter_event_assistant.collectors.storage_path_values import STORAGE_PATH_RULES",
        "rows[STORAGE_LUN_KEY]",
        "key = 'host.pnic'",
        "from vcenter_event_assistant.services.pnic_state import HOST_PNIC_RULES",
    ):
        assert references(text), text
    assert not references("from vcenter_event_assistant.db.models import InventoryObject")
    # 共有のモジュールの名前（collectors.storage_paths）には当てない。
    assert not references("from vcenter_event_assistant.collectors.storage_paths import device_element")
    assert not references("storage.paths_enabled")
    # 設定だけを見る関数の名前には当てない（評価からも使うモジュールにある）。
    assert not references("host_pnic_enabled(settings)")


def test_violations_catch_a_reader_of_the_path_values():
    sources = fake(
        services__incident_export="from vcenter_event_assistant.services.storage_paths import x",
        services__storage_paths="STORAGE_PATH_KEY = 'storage.path'",
    )
    assert violations(["services.incident_export"], sources) == [
        "reader: services.storage_paths <- services.incident_export"
    ]


def test_violations_catch_a_direct_import_of_the_change_table():
    sources = fake(
        services__digest__context="from vcenter_event_assistant.db.models import InventoryEntityStateChange",
        db__models="class InventoryEntityStateChange: ...",
    )
    assert violations(["services.digest.context"], sources) == [
        "reference: services.digest.context"
    ]


def test_violations_catch_a_reader_reached_through_a_helper():
    sources = fake(
        services__digest__context="from vcenter_event_assistant.services import helper",
        services__helper="from ..services.entity_state_views import get_entity_states  # noqa",
        services__entity_state_views="def get_entity_states(): ...",
    )
    found = violations(["services.digest.context"], sources)
    assert "reader: services.entity_state_views <- services.helper <- services.digest.context" in found
    assert "reference: services.helper <- services.digest.context" in found


def test_definitions_are_followed_but_not_matched():
    sources = fake(
        services__chat__run="from vcenter_event_assistant.mocks.mock_inventory import data",
        mocks__mock_inventory="from vcenter_event_assistant.services.storage_mapping import x",
        services__storage_mapping="STORAGE_NFS_KEY = 'storage.nfs'",
    )
    assert violations(["services.chat.run"], sources) == [
        "reader: services.storage_mapping <- mocks.mock_inventory <- services.chat.run"
    ]


def test_only_allowed_modules_reference_device_datastores():
    referencing = {name for name, (_, text) in load_sources().items() if DEVICE_DATASTORES.search(text)}
    assert referencing <= DEVICE_DATASTORES_ALLOWED, sorted(referencing - DEVICE_DATASTORES_ALLOWED)


def test_vetted_reader_from_another_guarded_entry_fails():
    sources = fake(
        services__digest__job="from vcenter_event_assistant.services.event_patterns import group_relations",
        services__event_patterns__group_relations="InventoryDatastoreDevice",
        services__alerting__alert_eval="from vcenter_event_assistant.services.event_patterns import group_relations",
    )
    found = violations(["services.digest.job", "services.alerting.alert_eval"], sources)
    assert found == ["vetted reader services.event_patterns.group_relations reached from services.digest.job"]
