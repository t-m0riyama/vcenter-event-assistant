"""診断引数とイベント本文で扱うストレージデバイス ID。"""

import re
from collections.abc import Mapping

DEVICE_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_PDL_MESSAGE = re.compile(r"Device (.*?) has been removed or is permanently inaccessible", re.DOTALL)
_STORAGE_ID_IN_MESSAGE = re.compile(
    r"(?<![A-Za-z0-9._:-])(?ai:naa|eui|mpx|t10)\.[A-Za-z0-9_.:-]*[A-Za-z0-9_]"
)
_STORAGE_ID_SEPARATOR = re.compile(r"""[\s,;'")\]]|[^\x00-\x7f]""")
_STORAGE_ID_END = re.compile(rf"\Z|{_STORAGE_ID_SEPARATOR.pattern}|\.(?:\Z|\s)")


# 引数にデバイス ID が入る種別と、そのキー。根拠は vCenter 8 のイベントのカタログの書式
# 「Device {1} has been removed or is permanently inaccessible. ...」（Issue #398 の実機の記録、
# docs/plans/2026-11-27-pdl-pattern.md の 1 章）。実際のイベントの引数は実機で確かめていない。
# APD の種別の {1} は「デバイスまたはファイルシステム」なので含めない。
STORAGE_DEVICE_ARGUMENT_KEYS: Mapping[str, str] = {
    "esx.problem.scsi.device.state.permanentloss": "1",
    "esx.problem.psastor.device.state.permanentloss": "1",
}


def storage_device_id(
    message: str | None,
    *,
    event_type: str | None = None,
    arguments: Mapping[str, object] | None = None,
) -> str | None:
    """引数に ID の規則に合う値があればそれを使い、なければ本文から取り出す。"""
    key = STORAGE_DEVICE_ARGUMENT_KEYS.get(event_type or "")
    if key is not None and isinstance(arguments, Mapping):
        value = arguments.get(key)
        if isinstance(value, str) and DEVICE_ID_PATTERN.fullmatch(value):
            return value
    return extract_storage_device_id(message)


def extract_storage_device_id(message: str | None) -> str | None:
    if not message:
        return None
    formatted = _PDL_MESSAGE.match(message)
    if formatted is not None:
        value = formatted[1]
        return value if DEVICE_ID_PATTERN.fullmatch(value) else None

    # 同じ ID の表記が複数あれば、本文で最初に出た表記を残す。
    candidates: dict[str, str] = {}
    rejected_end: int | None = None
    for match in _STORAGE_ID_IN_MESSAGE.finditer(message):
        if rejected_end is not None and _STORAGE_ID_SEPARATOR.search(message, rejected_end, match.start()) is None:
            # naa.a/naa.b のようにつながった値から、後半だけを採用しない。
            return None
        if _STORAGE_ID_END.match(message, match.end()) is None:
            rejected_end = match.end()
            continue
        rejected_end = None
        value = match[0]
        normalized = value.lower()
        # t10 は連結の判定にだけ使う。定型文の外では ID として返さない。
        if not normalized.startswith("t10.") and DEVICE_ID_PATTERN.fullmatch(value):
            candidates.setdefault(normalized, value)
    return next(iter(candidates.values())) if len(candidates) == 1 else None
