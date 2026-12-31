"""状態の記録のジョブが動く設定か。設定だけを見る（表を読むモジュールを import できない評価からも使う）。"""

from __future__ import annotations

from vcenter_event_assistant.settings import Settings


def inventory_state_enabled(settings: Settings) -> bool:
    return (
        settings.scheduler_enabled
        and settings.inventory_sync_enabled
        and settings.inventory_state_enabled
    )


def storage_mount_enabled(settings: Settings) -> bool:
    """ジョブが動く設定か（スケジューラ・インベントリの同期・マウントの記録がすべて有効）。"""
    return (
        settings.scheduler_enabled
        and settings.inventory_sync_enabled
        and settings.storage_mount_enabled
    )


def host_pnic_enabled(settings: Settings) -> bool:
    """物理 NIC のリンクを記録する設定か（状態の記録も有効なときだけ読む。Issue #567）。"""
    return inventory_state_enabled(settings) and settings.inventory_state_pnic_enabled
