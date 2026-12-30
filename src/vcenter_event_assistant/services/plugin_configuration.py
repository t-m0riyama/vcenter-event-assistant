"""Declarative configuration validation and non-persisting setup actions."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
import json
from uuid import UUID

from jsonschema import Draft202012Validator
from sqlalchemy import select
from vcenter_event_assistant_plugin_api import CollectionContext, VCenterTarget

from vcenter_event_assistant.collectors.connection import VCENTER_HTTPS_REQUIRED
from vcenter_event_assistant.db.models import VCenter
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.plugins.remote import RemoteCollectorPlugin
from vcenter_event_assistant.plugins.runtime import _connection_params, _open_connection, is_vcenter_protocol_policy_error
from vcenter_event_assistant.services.ssh_management import materialize_ssh, ssh_objects

_TYPES = {"object", "array", "string", "number", "integer", "boolean"}
MAX_SAMPLES = 20
_WIDGETS = {"vcenter", "esxi-host", "ssh-connection"}
_KEYWORDS = {
    "$schema",
    "type",
    "properties",
    "items",
    "required",
    "enum",
    "title",
    "description",
    "default",
    "minimum",
    "maximum",
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
    "additionalProperties",
    "x-vea-widget",
    "x-vea-ssh-connection",
    "x-vea-generated-id",
    "x-vea-vcenter-field",
    "x-vea-host-field",
}


def schema_error(schema):
    if not isinstance(schema, dict):
        return "設定定義がありません。従来のTOML設定を使用してください。"
    try:
        Draft202012Validator.check_schema(schema)

        def check(node):
            if set(node) - _KEYWORDS or node.get("type") not in _TYPES:
                raise ValueError()
            if node.get("x-vea-widget") and node["x-vea-widget"] not in _WIDGETS:
                raise ValueError()
            if "additionalProperties" in node and not isinstance(
                node["additionalProperties"], bool
            ):
                raise ValueError()
            if any(isinstance(value, (dict, list)) for value in node.get("enum", [])):
                raise ValueError()
            for child in node.get("properties", {}).values():
                check(child)
            if "items" in node:
                check(node["items"])

        check(schema)
    except Exception:
        return "この設定定義には未対応の項目があります。TOML設定を使用してください。"
    return None


def validate_values(config, schema, *, allow_legacy_ssh=True):
    reason = schema_error(schema)
    if reason:
        raise ValueError(reason)
    if not allow_legacy_ssh:
        # Report the migration error before schema validation rejects old fields.
        for _ in ssh_objects(config, schema, allow_legacy=False):
            pass
    errors = list(Draft202012Validator(schema).iter_errors(config))
    if errors:
        paths = [
            ".".join(str(p) for p in e.absolute_path) or "設定" for e in errors[:10]
        ]
        raise ValueError("入力を確認してください: " + ", ".join(paths))


def vcenter_ids(value, schema):
    if schema.get("x-vea-widget") == "vcenter" and value:
        yield UUID(str(value))
    if isinstance(value, dict):
        for name, child in schema.get("properties", {}).items():
            if name in value:
                yield from vcenter_ids(value[name], child)
    elif isinstance(value, list):
        for child in value:
            yield from vcenter_ids(child, schema.get("items", {}))


async def validate_targets(session, config, schema):
    for identifier in set(vcenter_ids(config, schema)):
        vc = await session.get(VCenter, identifier)
        if not vc or not vc.is_enabled:
            raise ValueError("有効なvCenterを選択してください。")


def _share_samples(samples):
    """vCenter ごとの見本を合わせて上限に収める。接続先とログの種類ごとに 1 件ずつ順に配り、並びは保つ。

    1 件も出せなかったものの名前も返す。ホストと種類の無い見本は、vCenter ごとに配る。
    """
    counts, ranked = {}, []
    for position, (vcenter, sample) in enumerate(samples):
        fields = sample if isinstance(sample, dict) else {}
        names = [str(fields[key]) for key in ("host", "log_kind") if fields.get(key)]
        label = " / ".join([vcenter, *names])
        ranked.append((counts.get(label, 0), position, label, sample))
        counts[label] = counts.get(label, 0) + 1
    ranked.sort(key=lambda row: row[:2])
    shown = sorted(ranked[:MAX_SAMPLES], key=lambda row: row[1])
    labels = {label for _, _, label, _ in shown}
    return [sample for *_, sample in shown], [label for label in counts if label not in labels]


async def run_setup(settings, registration, config, action):
    schema = registration.plugin.manifest.configuration_schema
    validate_values(config, schema)
    async with session_scope(settings=settings) as session:
        await validate_targets(session, config, schema)
        identifiers = set(vcenter_ids(config, schema))
        if not identifiers:
            identifiers = set(
                (
                    await session.scalars(
                        select(VCenter.id).where(VCenter.is_enabled.is_(True))
                    )
                ).all()
            )
        targets = []
        for identifier in sorted(identifiers, key=str):
            vc = await session.get(VCenter, identifier)
            targets.append(
                (
                    VCenterTarget(
                        vc.id,
                        vc.name,
                        vc.host,
                        vc.protocol,
                        vc.port,
                        vc.username,
                        vc.verify_ssl,
                    ),
                    _connection_params(vc, settings),
                )
            )
    if not targets:
        raise ValueError("有効なvCenterを登録してください。")
    checks, samples, warnings = [], [], []
    for target, params in targets:
        plugin = registration.plugin
        worker_files = {} if settings.plugin_service_socket_dir and isinstance(plugin, RemoteCollectorPlugin) else None
        async with materialize_ssh(
            settings, config, schema, target.id, worker_files=worker_files,
        ) as resolved:
            context = CollectionContext(
                target,
                resolved,
                None,
                lambda: _open_connection(params),
                settings.mock_mode,
            )
            timeout = registration.config.timeout_seconds
            try:
                if isinstance(plugin, RemoteCollectorPlugin):
                    result = await plugin.setup_with_connection(
                        context, params, action, timeout=timeout, worker_files=worker_files,
                    )
                else:
                    async with asyncio.timeout(timeout):
                        result = asdict(await plugin.setup(context, action))
                checks.extend(result.get("checks", []))
                samples.extend((target.name, sample) for sample in result.get("samples", [])[:MAX_SAMPLES])
                warnings.extend(result.get("warnings", []))
            except Exception as exc:
                checks.append(
                    {
                        "id": str(target.id),
                        "label": target.name,
                        "ok": False,
                        "message": (
                            VCENTER_HTTPS_REQUIRED
                            if is_vcenter_protocol_policy_error(exc)
                            else "接続テストを完了できません。SSH設定・権限・タイムアウトを確認してください。"
                        ),
                    }
                )
    shown, omitted = _share_samples(samples)
    if omitted:
        warnings.append(f"試し読みの表示は合計{MAX_SAMPLES}件までのため、次は表示していません: " + "、".join(omitted))
    result = {"checks": checks, "samples": shown, "warnings": warnings}
    if len(json.dumps(result).encode()) > 256 * 1024:
        result["samples"] = []
        result["warnings"].append("表示上限を超えたためサンプルは省略しました。")
    return result
