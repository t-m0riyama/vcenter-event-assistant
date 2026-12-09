"""診断引数とイベント本文で扱うストレージデバイス ID。"""

import re
from collections.abc import Mapping

DEVICE_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
# 引数から採るのは、ストレージのデバイス ID の形の値だけ（ホスト名や利用者名を ID にしない）。
_STORAGE_ID_ARGUMENT = re.compile(r"(?ai:naa|eui|t10|mpx|vml)\.[A-Za-z0-9._:-]+")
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
    """本文から ID を取り出し、取れないときだけ引数のデバイス ID の形の値を使う。

    引数のキーは実機で確かめていないので、本文から取れていた ID より引数を優先しない（引数と
    食い違っても本文を採り、既存のデータで検知の結果を変えない）。
    """
    from_message = extract_storage_device_id(message)
    if from_message is not None:
        return from_message
    key = STORAGE_DEVICE_ARGUMENT_KEYS.get(event_type or "")
    if key is not None and isinstance(arguments, Mapping):
        value = arguments.get(key)
        if (
            isinstance(value, str)
            and _STORAGE_ID_ARGUMENT.fullmatch(value)
            and DEVICE_ID_PATTERN.fullmatch(value)
        ):
            return value
    return None


def mentions_storage_device_id(message: str | None) -> bool:
    """本文にデバイス ID らしい値（``naa.``・``eui.``・``mpx.``）があるか。取り出せたかは問わない。

    ``extract_storage_device_id`` が None を返したとき、ID が無いのか、2 つ以上あって決められないのかを分ける。
    """
    return bool(message) and any(
        not match[0].lower().startswith("t10.") for match in _STORAGE_ID_IN_MESSAGE.finditer(message or "")
    )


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
