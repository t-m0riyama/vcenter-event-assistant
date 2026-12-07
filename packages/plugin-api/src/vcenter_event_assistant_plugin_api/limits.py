"""Field limits imposed by the application's database schema.

これらは ``vcenter_event_assistant.db.models`` の列定義を写したものである。
plugin-api の ``validation.check_batch()`` は、列長を超えた値を warning として報告する。
イベントの対象を保存するときは、本体が上限を超えた子の名前を切り詰め、子の種別と moid、
およびイベント本体の moid を NULL にする。上限を超えた役割を持つ子の行は破棄する。

``tests/test_plugin_api_limits_match_models.py`` が models との一致を検証しており、
片方だけ変えるとテストが落ちる。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterable

#: ``EventRecord.collector_id`` / ``MetricSample.collector_id``（= プラグイン ID）。
MAX_PLUGIN_ID = 64

#: ``MetricSample.metric_key``。
MAX_METRIC_KEY = 256
#: ``MetricSample.entity_type``。**イベント側とは値が違う**。
MAX_METRIC_ENTITY_TYPE = 128
#: ``MetricSample.entity_moid`` / ``EventRecord.entity_moid`` / ``EventEntity.entity_moid``。
MAX_ENTITY_MOID = 256
#: ``MetricSample.entity_name`` / ``EventRecord.entity_name`` / ``EventEntity.entity_name``。
MAX_ENTITY_NAME = 1024

#: ``EventRecord.event_type``。
MAX_EVENT_TYPE = 512
#: ``EventRecord.severity``。
MAX_SEVERITY = 64
#: ``EventRecord.user_name``。
MAX_USER_NAME = 512
#: ``EventRecord.entity_type`` / ``EventEntity.entity_type``。**メトリクス側とは値が違う**。
MAX_EVENT_ENTITY_TYPE = 256
#: ``EventEntity.role``。
MAX_EVENT_ENTITY_ROLE = 64

#: ``EventRecord.fault_type``。
MAX_FAULT_TYPE = 256

#: ``EventRecord.arguments`` に残す引数の数。超えた分は捨てる。
MAX_EVENT_ARGUMENTS = 32
#: 引数のキー 1 つの文字数。超えたキーは末尾を切る。
MAX_EVENT_ARGUMENT_KEY = 128
#: 文字列の値 1 つの文字数。超えた値は末尾を切り、``…`` を付ける。
MAX_EVENT_ARGUMENT_VALUE = 1024
#: ``EventRecord.arguments`` の JSON（UTF-8、``ensure_ascii=False``）のバイト数。
#: 入りきらない引数は捨て、後ろの入る引数は残す。アプリの JSON 列の保存形式と同じ数え方である。
MAX_EVENT_ARGUMENTS_BYTES = 4096

#: ``EventRecord.vmware_key`` は ``Integer`` である。PostgreSQL では範囲外で失敗する。
VMWARE_KEY_MIN = -(2**31)
VMWARE_KEY_MAX = 2**31 - 1

_ELLIPSIS = "…"

#: イベントの引数の値として保存できる型。入れ子の値は文字列にしてから渡す。
EventArgumentValue = str | int | float | bool | None


def event_argument_value(value: object) -> EventArgumentValue:
    """値を JSON にできるスカラーに直す。長さは切らない。

    ``bool`` と有限の ``float`` と ``int`` と ``str`` は同じ型の素の値にする（派生型の enum や
    pyVmomi の数値も素の型になる）。NaN と無限大は PostgreSQL の JSON が拒むので文字列にする。
    それ以外の値は ``str()`` にする。文字列の中の UTF-8 にできない文字（孤立したサロゲート）は
    ``?`` に置き換える（保存が例外になり、同じイベントで収集が止まり続けないように）。
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return bool(value)
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value) if math.isfinite(value) else str(value)
    return _utf8_safe(str(value))


def _utf8_safe(text: str) -> str:
    return text.encode("utf-8", "replace").decode("utf-8")


def _json_bytes(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def fit_event_arguments(
    pairs: Iterable[tuple[object, object]],
) -> tuple[dict[str, EventArgumentValue], bool]:
    """キーと値の組を、保存できる辞書と「切ったか」の組にする。

    - キーは文字列にし、:data:`MAX_EVENT_ARGUMENT_KEY` を超えれば末尾を切る。
    - 同じキーが 2 回以上あれば最初の値を残し、後の値は捨てる。
    - 値は :func:`event_argument_value` で直し、文字列が :data:`MAX_EVENT_ARGUMENT_VALUE`
      を超えれば末尾を切って ``…`` を付ける。
    - キーと文字列の値の、UTF-8 にできない文字は ``?`` に置き換える。
    - :data:`MAX_EVENT_ARGUMENTS` 個を超える引数から後ろは捨てる。
      :data:`MAX_EVENT_ARGUMENTS_BYTES` バイトに入りきらない引数は捨て、後ろの入る引数は残す。

    どれか 1 つでも切った・捨てたときは、2 つ目の値が ``True`` になる。
    """
    fitted: dict[str, EventArgumentValue] = {}
    truncated = False
    size = 2  # "{}"
    for raw_key, raw_value in pairs:
        key = _utf8_safe(raw_key if isinstance(raw_key, str) else str(raw_key))
        if len(key) > MAX_EVENT_ARGUMENT_KEY:
            key = truncate(key, MAX_EVENT_ARGUMENT_KEY)
            truncated = True
        if key in fitted:
            truncated = True
            continue
        value = event_argument_value(raw_value)
        if isinstance(value, str) and len(value) > MAX_EVENT_ARGUMENT_VALUE:
            value = truncate(value, MAX_EVENT_ARGUMENT_VALUE)
            truncated = True
        if len(fitted) >= MAX_EVENT_ARGUMENTS:
            truncated = True
            break
        # 区切りの ", " と ": " を含めて数える。
        entry = _json_bytes(key) + 2 + _json_bytes(value) + (2 if fitted else 0)
        if size + entry > MAX_EVENT_ARGUMENTS_BYTES:
            truncated = True
            continue
        fitted[key] = value
        size += entry
    return fitted, truncated


def truncate(value: str, limit: int, *, ellipsis: str = _ELLIPSIS) -> str:
    """``limit`` 文字に収める。切り詰めたことが分かるよう末尾に記号を付ける。

    黙って値を変える操作なので、呼ぶかどうかは作者が決める。``MetricDefinition.at()``
    などのヘルパは自動では切り詰めない（代わりに ``validation.check_batch`` が
    warning として報告する）。
    """
    if limit <= 0:
        return ""
    if len(value) <= limit:
        return value
    if limit <= len(ellipsis):
        return value[:limit]
    return value[: limit - len(ellipsis)] + ellipsis


def stable_int63(*parts: object) -> int:
    """引数から決定的な 63 bit 正整数を作る。

    再実行しても同じ値になるので、情報源に自然な一意キーがない場合の
    ``EventInput.vmware_key`` の材料に使える。

    警告: ``EventRecord.vmware_key`` は現在 ``Integer``（32 bit）なので、この値は
    **そのままでは入らない**。64 bit 化されるまでは、自然キー（vCenter の
    ``Event.key`` など）を使うこと。:func:`stable_int31` も参照。
    """
    digest = hashlib.sha256("\x1f".join(map(repr, parts)).encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") >> 1


def stable_int31(*parts: object) -> int:
    """引数から決定的な 31 bit 正整数を作る。**推奨しない。**

    ``vmware_key`` の重複排除は ``(vcenter_id, collector_id, vmware_key)`` の
    ``ON CONFLICT DO NOTHING`` である。31 bit しかない空間にハッシュを押し込むと、
    同一 ``(vcenter, collector)`` で **約 4.6 万件で 50% の確率で誕生日衝突**が起き、
    衝突したイベントは**エラーもログもなく捨てられる**。

    使ってよいのは、総件数が数万件未満であると保証できる小規模なコレクタだけである。
    それ以外では自然キーを使うこと。
    """
    return stable_int63(*parts) >> 32


def sanitize_instance_for_moid(instance: str, *, host_moid_len: int) -> str:
    """インスタンス名を ``entity_moid`` のサフィックスとして安全な短い文字列にする。

    長い NAA 識別子などはハッシュで短縮する。``host_moid_len`` は接頭辞となる
    ホスト MOID の長さで、区切りの ``:`` 込みで :data:`MAX_ENTITY_MOID` に
    収まるようサフィックス長を決める。
    """
    raw = (instance or "").strip()
    safe = re.sub(r"[^a-zA-Z0-9]+", "_", raw).strip("_")
    if not safe:
        safe = "instance"
    # "host_moid:" + suffix が MAX_ENTITY_MOID 以下
    max_suffix = max(8, MAX_ENTITY_MOID - host_moid_len - 1)
    if len(safe) > max_suffix:
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
        prefix_len = max(0, max_suffix - 1 - len(digest))
        safe = f"{safe[:prefix_len]}_{digest}" if prefix_len else digest
        if len(safe) > max_suffix:
            safe = safe[:max_suffix]
    return safe


def composite_entity_moid(host_moid: str, instance: str) -> str:
    """``<host_moid>:<instance>`` 形式の複合 ``entity_moid`` を作る。

    1 つのホストが NIC やディスクごとに複数系列を持つ場合に使う。

    **生成規則を変えてはならない。** ``entity_moid`` はメトリクスの重複排除キー
    ``(vcenter_id, sampled_at, entity_moid, metric_key)`` の一部なので、1 文字でも
    変わると古い系列と新しい系列が別物になり、時系列が分断される。
    """
    suffix = sanitize_instance_for_moid(instance, host_moid_len=len(host_moid))
    out = f"{host_moid}:{suffix}"
    if len(out) <= MAX_ENTITY_MOID:
        return out
    return out[:MAX_ENTITY_MOID]


def composite_entity_name(host_name: str, instance: str) -> str:
    """``<host_name> / <instance>`` 形式の表示名を作り、列長に収める。"""
    return truncate(f"{host_name} / {instance}", MAX_ENTITY_NAME)
