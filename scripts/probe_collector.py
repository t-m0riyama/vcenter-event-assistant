"""登録済みの vCenter で組み込みコレクタを 1 回だけ試す。"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import warnings
from collections import Counter
from contextlib import asynccontextmanager
from time import monotonic
from typing import TYPE_CHECKING, Any

from vcenter_event_assistant_plugin_api import (
    BatchValidationError,
    CollectionContext,
    VCenterTarget,
    validate_batch,
)
from vcenter_event_assistant_plugin_api.collector import CollectorBase, EventCollector, MetricCollector

from vcenter_event_assistant.collectors.connection import disconnect
from vcenter_event_assistant.plugins.builtin import builtin_collectors
from vcenter_event_assistant.settings import get_settings
from vcenter_event_assistant.settings_binding import bind_settings

if TYPE_CHECKING or __package__:
    from ._probe_vcenter import _find_vcenter, connect
else:
    from _probe_vcenter import _find_vcenter, connect


class RejectedBatch(ValueError):
    pass


def config_pair(raw: str) -> tuple[str, str]:
    key, separator, value = raw.partition("=")
    if not separator or not key.strip():
        raise argparse.ArgumentTypeError("キー=値 の形で指定してください。")
    return key, value


async def probe(
    collector: CollectorBase, name: str, config: dict[str, str]
) -> dict[str, Any] | None:
    if not isinstance(collector, (MetricCollector, EventCollector)):
        raise TypeError("unsupported collector")
    settings = get_settings()
    bind_settings(settings)
    center = await _find_vcenter(name, settings)
    if center is None:
        return None

    @asynccontextmanager
    async def open_connection():
        si = connect(center, settings)
        try:
            yield si
        finally:
            disconnect(si)

    # キー以外の文字列（イベント本文、利用者名、オブジェクト名など）は表示しない。
    secrets = sorted(filter(None, (center.password, *config.values())), key=len, reverse=True)

    def redact(value: str) -> str:
        for secret in secrets:
            value = value.replace(secret, "[redacted]")
        return value

    context = CollectionContext(
        target=VCenterTarget(
            center.id, center.name, center.host, center.protocol, center.port,
            center.username, center.verify_ssl,
        ),
        config=config,
        previous_cursor=None,
        open_vcenter_connection=open_connection,
        mock_mode=False,
    )
    started = monotonic()
    batch = await collector.collect(context)
    elapsed = monotonic() - started
    try:
        validate_batch(collector.manifest, batch)
    except BatchValidationError as exc:
        raise RejectedBatch(redact(str(exc))) from None

    if isinstance(collector, MetricCollector):
        kind = "metric"
        keys = [redact(row.metric_key) for row in batch.metrics]
        head = [
            {"metric_key": key, "sampled_at": row.sampled_at.isoformat(), "value": row.value}
            for key, row in zip(keys[:5], batch.metrics[:5], strict=True)
        ]
    else:
        kind = "event"
        keys = [redact(row.event_type) for row in batch.events]
        head = [
            {"event_type": key, "occurred_at": row.occurred_at.isoformat(), "vmware_key": row.vmware_key}
            for key, row in zip(keys[:5], batch.events[:5], strict=True)
        ]
    return {
        "collector_id": collector.manifest.id,
        "kind": kind,
        "count": len(keys),
        "counts_by_key": dict(sorted(Counter(keys).items())),
        "preview": head,
        # 取得の上限で切った回は、読めたところまでの範囲になる。範囲を主張しないコレクタは None。
        "event_range": (
            {"start": batch.event_range.start.isoformat(), "end": batch.event_range.end.isoformat()}
            if batch.event_range is not None
            else None
        ),
        "elapsed_seconds": round(elapsed, 6),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("collector_id", help="組み込みコレクタの ID")
    parser.add_argument("vcenter_name", help="登録済みの vCenter の名前")
    parser.add_argument("--config", action="append", type=config_pair, default=[], metavar="キー=値")
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    collector = next((item for item in builtin_collectors() if item.manifest.id == args.collector_id), None)
    if collector is None:
        print("組み込みコレクタが見つかりません。", file=sys.stderr)
        return 1

    # 収集コードの警告や例外に含まれる接続情報やイベント本文も表示しない。
    previous_level = logging.root.manager.disable
    logging.disable(sys.maxsize)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            result = asyncio.run(probe(collector, args.vcenter_name, dict(args.config)))
    except RejectedBatch as exc:
        print(f"バッチを拒否しました: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(type(exc).__name__, file=sys.stderr)
        return 1
    finally:
        logging.disable(previous_level)
    if result is None:
        print("登録済みの vCenter が見つかりません。", file=sys.stderr)
        return 1
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(f"{result['collector_id']} ({result['kind']}) {result['count']} 件 / {result['elapsed_seconds']:.6f} 秒")
        span = result["event_range"]
        print(f"取得できた範囲: {span['start']} 〜 {span['end']}" if span else "取得できた範囲: 主張なし")
        for key, count in result["counts_by_key"].items():
            print(f"  {key}: {count} 件")
        for row in result["preview"]:
            print(json.dumps(row, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
