"""JSON encoding for the collector plugin worker protocol.

外部プラグインは別プロセスで実行するため、``CollectionContext`` と ``CollectionBatch`` を
プロセス境界を越えられる形に変換する必要がある。変換規則をここ 1 箇所に集約する。

``open_vcenter_connection`` は関数であり転送できない。代わりに接続パラメータ
(``ConnectionParams``) を別メッセージとして送り、ワーカー側（＝本アプリのコード）が
接続を張ってプラグインへファクトリとして渡す。これによりプラグイン側の契約
(``packages/plugin-api``) は変更せずに済む。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any

from vcenter_event_assistant_plugin_api import (
    CollectedRange,
    CollectionBatch,
    CollectorManifest,
    EventEntityInput,
    EventInput,
    LogRecordInput,
    MetricDefinition,
    MetricSampleInput,
    VCenterTarget,
    SetupAction,
    limits,
)

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = 1
MAX_REQUEST_BYTES = 8 * 1024 * 1024
MAX_RESPONSE_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class ConnectionParams:
    """vCenter 接続に必要な値一式（パスワードを含む）。

    ワーカーへは collect 要求ごとに送る。ログや API レスポンスへ出してはならない。
    """

    host: str
    protocol: str
    port: int
    username: str
    password: str
    verify_ssl: bool
    proxy_url: str | None = None
    ca_bundle_path: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "host": self.host,
            "protocol": self.protocol,
            "port": self.port,
            "username": self.username,
            "password": self.password,
            "verify_ssl": self.verify_ssl,
            "proxy_url": self.proxy_url,
            "ca_bundle_path": self.ca_bundle_path,
        }

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> "ConnectionParams":
        return cls(
            host=str(raw["host"]),
            protocol=str(raw["protocol"]),
            # 接続を開くときに元の値を検証できるよう、整数に変換しない。
            port=raw["port"],
            username=str(raw["username"]),
            password=str(raw["password"]),
            verify_ssl=bool(raw["verify_ssl"]),
            proxy_url=raw.get("proxy_url"),
            ca_bundle_path=raw.get("ca_bundle_path"),
        )

    def __repr__(self) -> str:  # pragma: no cover - 事故防止の表示のみ
        return f"ConnectionParams(host={self.host!r}, username={self.username!r}, password=***)"


def _dt_to_json(value: datetime) -> str:
    return value.isoformat()


def _dt_from_json(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        # tz 無しは契約違反。ここで黙って UTC を補うと検証をすり抜けるため拒否する。
        raise ValueError("datetime must be timezone-aware")
    return parsed


def metric_definition_to_json(definition: MetricDefinition) -> dict[str, Any]:
    return {
        "key": definition.key,
        "display_name": definition.display_name,
        "unit": definition.unit,
        "entity_type": definition.entity_type,
        "series_mode": definition.series_mode,
        "category": definition.category,
        "description": definition.description,
    }


def metric_definition_from_json(raw: dict[str, Any]) -> MetricDefinition:
    return MetricDefinition(
        key=str(raw["key"]),
        display_name=str(raw["display_name"]),
        unit=str(raw["unit"]),
        entity_type=str(raw["entity_type"]),
        series_mode=raw.get("series_mode", "entity"),
        category=str(raw.get("category", "other")),
        description=str(raw.get("description", "")),
    )


def manifest_to_json(manifest: CollectorManifest) -> dict[str, Any]:
    return {
        "id": manifest.id,
        "display_name": manifest.display_name,
        "version": manifest.version,
        "api_version": manifest.api_version,
        "data_kinds": sorted(manifest.data_kinds),
        "default_interval_seconds": manifest.default_interval_seconds,
        "metric_definitions": [
            metric_definition_to_json(d) for d in manifest.metric_definitions
        ],
        "description": manifest.description,
        "default_timeout_seconds": manifest.default_timeout_seconds,
        "configuration_schema": manifest.configuration_schema,
        "setup_actions": [{"id": a.id, "title": a.title, "required_for_enable": a.required_for_enable} for a in manifest.setup_actions],
    }


def manifest_from_json(raw: dict[str, Any]) -> CollectorManifest:
    return CollectorManifest(
        id=str(raw["id"]),
        display_name=str(raw["display_name"]),
        version=str(raw["version"]),
        api_version=int(raw["api_version"]),
        data_kinds=frozenset(raw.get("data_kinds", ())),
        default_interval_seconds=int(raw.get("default_interval_seconds", 300)),
        metric_definitions=tuple(
            metric_definition_from_json(d) for d in raw.get("metric_definitions", ())
        ),
        # 古いワーカー（description を知らない版）からの応答でも壊れないよう欠落を許す。
        description=str(raw.get("description", "")),
        default_timeout_seconds=float(raw.get("default_timeout_seconds", 300.0)),
        configuration_schema=raw.get("configuration_schema"),
        setup_actions=tuple(SetupAction(**a) for a in raw.get("setup_actions", ())),
    )


def target_to_json(target: VCenterTarget) -> dict[str, Any]:
    return {
        "id": str(target.id),
        "name": target.name,
        "host": target.host,
        "protocol": target.protocol,
        "port": target.port,
        "username": target.username,
        "verify_ssl": target.verify_ssl,
    }


def target_from_json(raw: dict[str, Any]) -> VCenterTarget:
    return VCenterTarget(
        id=uuid.UUID(str(raw["id"])),
        name=str(raw["name"]),
        host=str(raw["host"]),
        protocol=str(raw["protocol"]),
        port=int(raw["port"]),
        username=str(raw["username"]),
        verify_ssl=bool(raw["verify_ssl"]),
    )


def context_to_json(context) -> dict[str, Any]:
    """``open_vcenter_connection`` を除いた転送可能な部分だけを返す。"""
    return {
        "target": target_to_json(context.target),
        "config": dict(context.config),
        "previous_cursor": context.previous_cursor,
        "mock_mode": context.mock_mode,
    }


def batch_to_json(batch: CollectionBatch) -> dict[str, Any]:
    return {
        "events": [
            {
                "occurred_at": _dt_to_json(event.occurred_at),
                "event_type": event.event_type,
                "message": event.message,
                "vmware_key": event.vmware_key,
                "severity": event.severity,
                "user_name": event.user_name,
                "entity_name": event.entity_name,
                "entity_type": event.entity_type,
                "chain_id": event.chain_id,
                "entity_moid": event.entity_moid,
                "entities": [asdict(entity) for entity in event.entities],
                **_arguments_to_json(event),
                "fault_type": event.fault_type if isinstance(event.fault_type, str) else None,
            }
            for event in batch.events
        ],
        "metrics": [
            {
                "sampled_at": _dt_to_json(sample.sampled_at),
                "entity_type": sample.entity_type,
                "entity_moid": sample.entity_moid,
                "entity_name": sample.entity_name,
                "metric_key": sample.metric_key,
                "value": sample.value,
            }
            for sample in batch.metrics
        ],
        "logs": [
            {"source_id": r.source_id, "host": r.host, "log_kind": r.log_kind,
             "file_generation": r.file_generation, "byte_offset": r.byte_offset,
             "collected_at": _dt_to_json(r.collected_at), "message": r.message,
             "occurred_at": _dt_to_json(r.occurred_at) if r.occurred_at else None,
             "severity": r.severity}
            for r in batch.logs
        ],
        "next_cursor": batch.next_cursor,
        "event_range": _event_range_to_json(batch.event_range),
        "truncated": batch.truncated is True,
    }


def _arguments_to_json(event: EventInput) -> dict[str, Any]:
    """引数をワーカーの中で上限まで切り、切った印と一緒に送る。

    切らないと、大きな引数で応答が ``MAX_RESPONSE_BYTES`` を超え、バッチもカーソルも失って毎回同じ
    所で止まる。組でないものは送らず、捨てたことを印に含める。アプリは同じ関数をもう一度通すので、
    保存する値は変わらない。
    """
    raw = event.arguments if isinstance(event.arguments, (tuple, list)) else ()
    pairs = [(pair[0], pair[1]) for pair in raw if isinstance(pair, (tuple, list)) and len(pair) == 2]
    fitted, truncated = limits.fit_event_arguments(pairs)
    return {
        "arguments": [[key, value] for key, value in fitted.items()],
        "arguments_truncated": truncated or len(pairs) != len(raw) or event.arguments_truncated is True,
    }


def _arguments_from_json(raw: Any) -> tuple[tuple[str, Any], ...]:
    """キーの無い JSON（引数を知らない版のワーカー）と、読めない組は空として扱う。"""
    if not isinstance(raw, list):
        return ()
    return tuple(
        (pair[0], limits.event_argument_value(pair[1]))
        for pair in raw
        if isinstance(pair, list) and len(pair) == 2 and isinstance(pair[0], str)
    )


def _event_range_to_json(event_range: CollectedRange | None) -> dict[str, str] | None:
    """datetime でない範囲は送らない（ワーカーの中で落ちると、バッチもカーソルも失う）。"""
    if event_range is None or not (
        isinstance(event_range.start, datetime) and isinstance(event_range.end, datetime)
    ):
        return None
    return {"start": event_range.start.isoformat(), "end": event_range.end.isoformat()}


def _event_range_from_json(raw: Any) -> CollectedRange | None:
    """読めない範囲は捨てる（範囲を主張しなかった扱い）。範囲のせいでバッチを落とさない。

    キーの無い JSON（範囲を知らない版のワーカー）も ``None`` になる。
    """
    if raw is None:
        return None
    try:
        if not isinstance(raw, dict):
            raise ValueError("event_range must be an object")
        return CollectedRange(_dt_from_json(str(raw["start"])), _dt_from_json(str(raw["end"])))
    except (KeyError, ValueError):
        # 作者が誤りに気づけるように残す（アプリの検証の warning は、捨てた範囲には出ない）。
        logger.warning("collector returned an unreadable event_range; the range is ignored")
        return None


def batch_from_json(raw: dict[str, Any]) -> CollectionBatch:
    return CollectionBatch(
        events=tuple(
            EventInput(
                occurred_at=_dt_from_json(str(event["occurred_at"])),
                event_type=str(event["event_type"]),
                message=str(event["message"]),
                vmware_key=int(event["vmware_key"]),
                severity=event.get("severity"),
                user_name=event.get("user_name"),
                entity_name=event.get("entity_name"),
                entity_type=event.get("entity_type"),
                chain_id=event.get("chain_id"),
                entity_moid=event.get("entity_moid"),
                entities=tuple(
                    EventEntityInput(
                        role=entity.get("role"),
                        position=entity.get("position", 0),
                        entity_type=entity.get("entity_type"),
                        entity_moid=entity.get("entity_moid"),
                        entity_name=entity.get("entity_name"),
                        is_primary=entity.get("is_primary", False),
                    )
                    for entity in (event.get("entities") or ())
                    if isinstance(entity, dict) and "role" in entity
                ),
                arguments=_arguments_from_json(event.get("arguments")),
                fault_type=event.get("fault_type") if isinstance(event.get("fault_type"), str) else None,
                # キーの無い JSON（印を知らない版のワーカー）は切っていない扱い。
                arguments_truncated=event.get("arguments_truncated") is True,
            )
            for event in raw.get("events", ())
        ),
        metrics=tuple(
            MetricSampleInput(
                sampled_at=_dt_from_json(str(sample["sampled_at"])),
                entity_type=str(sample["entity_type"]),
                entity_moid=str(sample["entity_moid"]),
                entity_name=str(sample["entity_name"]),
                metric_key=str(sample["metric_key"]),
                value=float(sample["value"]),
            )
            for sample in raw.get("metrics", ())
        ),
        next_cursor=raw.get("next_cursor"),
        event_range=_event_range_from_json(raw.get("event_range")),
        # 印を知らない版のワーカーはキーを送らない。真偽値の true だけを印とみなす。
        truncated=raw.get("truncated") is True,
        logs=tuple(LogRecordInput(
            source_id=str(r["source_id"]), host=str(r["host"]), log_kind=str(r["log_kind"]),
            file_generation=str(r["file_generation"]), byte_offset=int(r["byte_offset"]),
            collected_at=_dt_from_json(r["collected_at"]), message=str(r["message"]),
            occurred_at=_dt_from_json(r["occurred_at"]) if r.get("occurred_at") else None,
            severity=r.get("severity"),
        ) for r in raw.get("logs", ())),
    )
