"""障害パターンの定義の入口（Issue #575 の PR B1）。

検知・記録・アラート・画面は、定義をここから引く。今は組み込みだけを返す。管理者の定義は、後の PR で DB の表から
足す（``docs/plans/2027-01-02-event-pattern-extension.md`` の 2.1）。1 回の処理の始めに 1 回読み、プロセスには覚えない。

組み込みだけの機能（対応手順、``storage_paths.py``、LLM の題と説明、対象ごとのアラートの鍵）は、ここではなく
``definitions.BUILTIN_PATTERNS`` を使う。

ルールの ``pattern_ids`` の検証（``api/schemas/alerts.py``）も、今は組み込みの定数を使う。こちらは組み込みだけの
機能ではなく、管理者の定義を通す PR E2 で置き換える。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.services.event_patterns.definitions import BUILTIN_PATTERNS, EventPattern


@dataclass(frozen=True, slots=True)
class PatternCatalog:
    # 判定に使う定義。組み込みと、有効な管理者の定義。
    active: tuple[EventPattern, ...]
    # 無効なものも含む、ID から定義を引く表（題とルールの検証に使う）。
    known: Mapping[str, EventPattern]
    # 保存した行を読めなかった ID。判定も解消もしない。
    unreadable: frozenset[str] = frozenset()

    @property
    def event_types(self) -> frozenset[str]:
        """判定に使う定義の、段のイベント種別のすべて。"""
        return frozenset(name for pattern in self.active for step in pattern.steps for name in step.event_types)


async def read_pattern_catalog(session: AsyncSession) -> PatternCatalog:
    """今の定義を読む。``session`` は、管理者の定義の表を読むために受け取る（今は使わない）。"""
    return PatternCatalog(
        active=BUILTIN_PATTERNS, known=MappingProxyType({pattern.id: pattern for pattern in BUILTIN_PATTERNS}),
    )
