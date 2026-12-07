"""vCenter event collection (blocking pyVmomi; run in a thread)."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from pyVmomi import vim
from vcenter_event_assistant_plugin_api.limits import MAX_EVENT_TYPE
from vcenter_event_assistant_plugin_api.timeutils import ensure_aware
from vcenter_event_assistant_plugin_api.vmware import event_arguments, event_entities, event_fault_type

from vcenter_event_assistant.collectors.connection import connect_vcenter, disconnect
from vcenter_event_assistant.collectors.paging import read_pages

logger = logging.getLogger(__name__)


# plugin-api 側の実装を使う。naive に UTC を付与するだけで、aware な値は変換しない
# （`to_utc` と取り違えると既存イベントの時刻がずれる）。名前を残しているのは、
# テストがこのモジュール属性をドット文字列で差し替えているため。
_ensure_aware = ensure_aware


def fetch_events_blocking(
    *,
    host: str,
    protocol: str = "https",
    port: int,
    username: str,
    password: str,
    since: datetime | None,
    max_pages: int = 100,
    proxy_url: str | None = None,
    verify_ssl: bool = False,
    ca_bundle_path: str | None = None,
) -> tuple[list[dict[str, Any]], datetime | None]:
    """
    Pull events from vCenter since ``since`` (inclusive window start).
    Returns normalized dicts and the max ``occurred_at`` in the batch.
    """
    si = connect_vcenter(
        host=host,
        protocol=protocol,
        port=port,
        username=username,
        password=password,
        proxy_url=proxy_url,
        verify_ssl=verify_ssl,
        ca_bundle_path=ca_bundle_path,
    )
    try:
        return fetch_events_from_connection_blocking(si, since=since, max_pages=max_pages, host_label=host)
    finally:
        disconnect(si)


def fetch_events_from_connection_blocking(
    si: Any,
    *,
    since: datetime | None,
    max_pages: int = 100,
    host_label: str | None = None,
) -> tuple[list[dict[str, Any]], datetime | None]:
    """Collect events using an existing vCenter session."""
    normalized, _ = fetch_event_window_blocking(si, since=since, max_pages=max_pages, host_label=host_label)
    return normalized, max((row["occurred_at"] for row in normalized), default=None)


def fetch_event_window_blocking(
    si: Any,
    *,
    since: datetime | None,
    max_pages: int = 100,
    host_label: str | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """``since`` から今までのイベントと、``max_pages`` で読み残したかを返す。

    読み残したときは古い順に読んだ分だけを返す（:func:`~.paging.read_pages`）。
    """
    content = si.RetrieveContent()
    em = content.eventManager
    filt = vim.event.EventFilterSpec()
    filt.time = vim.event.EventFilterSpec.ByTime()
    end = datetime.now(timezone.utc)
    filt.time.endTime = end
    if since:
        filt.time.beginTime = _ensure_aware(since)
    else:
        filt.time.beginTime = end - timedelta(days=1)

    collector = em.CreateCollectorForEvents(filt)
    try:
        raw, truncated = read_pages(collector.ReadNextEvents, max_pages)
    finally:
        collector.DestroyCollector()
    if truncated:
        logger.warning(
            "event fetch hit max_pages=%s (host=%s); more events may remain in vCenter",
            max_pages,
            host_label or "unknown",
        )

    normalized = [row for e in raw if (row := normalize_event(e)) is not None]
    return normalized, truncated


def _event_type_of(e: Any) -> str:
    event_type_id = getattr(e, "eventTypeId", None)
    if isinstance(event_type_id, str):
        event_type_id = event_type_id.strip()
        if event_type_id and len(event_type_id) <= MAX_EVENT_TYPE:
            return event_type_id
    return type(e).__name__


def normalize_event(e: Any) -> dict[str, Any] | None:
    """Map a pyVmomi event object to a plain dict for persistence.

    ``key`` が無い、または ``None`` のイベントは ``vmware_key=0`` に潰さずスキップする。
    """
    event_type = _event_type_of(e)
    created = getattr(e, "createdTime", None) or datetime.now(timezone.utc)
    created = _ensure_aware(created)
    message = getattr(e, "fullFormattedMessage", None) or str(e)

    if not hasattr(e, "key") or getattr(e, "key", None) is None:
        logger.warning(
            "event missing vmware key, skipping insert: event_type=%s message=%r",
            event_type,
            message[:200],
        )
        return None

    vmware_key = int(getattr(e, "key"))
    chain_id = getattr(e, "chainId", None)
    if chain_id is not None:
        chain_id = int(chain_id)

    severity = getattr(e, "severity", None)
    if severity is not None:
        severity = str(severity).lower()

    entities = event_entities(e)
    primary = next((item for item in entities if item.is_primary), None)

    user_name = getattr(e, "userName", None)

    return {
        "occurred_at": created,
        "event_type": event_type,
        "message": message,
        "severity": severity,
        "user_name": user_name,
        "entity_name": primary.entity_name if primary is not None else None,
        "entity_type": primary.entity_type if primary is not None else None,
        "entity_moid": primary.entity_moid if primary is not None else None,
        "entities": entities,
        "vmware_key": vmware_key,
        "chain_id": chain_id,
        "arguments": event_arguments(e),
        "fault_type": event_fault_type(e),
    }
