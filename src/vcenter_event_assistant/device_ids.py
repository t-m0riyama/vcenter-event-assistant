"""診断引数とイベント本文で扱うストレージデバイス ID。"""

import re
from collections.abc import Mapping

DEVICE_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
# ストレージのデバイス ID の接頭辞（大小文字を区別しない）。
STORAGE_ID_PREFIXES = ("naa", "eui", "t10", "mpx", "vml")
# 世界で一意の識別子の規格（NAA・EUI-64）の接頭辞。ホストをまたいで同じデバイスと言える ID。
SHAREABLE_DEVICE_PREFIXES = ("naa.", "eui.")
_PREFIX_ALTERNATION = "|".join(STORAGE_ID_PREFIXES)
# 引数から採るのは、ストレージのデバイス ID の形の値だけ（ホスト名や利用者名を ID にしない）。
_STORAGE_ID_ARGUMENT = re.compile(rf"(?ai:{_PREFIX_ALTERNATION})\.[A-Za-z0-9._:-]+")
# 本文の中のデバイスの名指し（取り出せるかは問わない）。接頭辞は引数と同じ集合。
_STORAGE_ID_MENTION = re.compile(rf"(?<![A-Za-z0-9._:-])(?ai:{_PREFIX_ALTERNATION})\.[A-Za-z0-9._:-]*[A-Za-z0-9_]")
# APD の本文の定型の文言「Device or filesystem with identifier [...]」。角括弧の中はデバイス ID のことも、
# ファイルシステムの UUID のこともある。文言だけではファイルシステムの名指しと決めない。
_FILESYSTEM_IDENTIFIER = re.compile(r"(?i)\bfilesystem with identifier\b")
# ファイルシステム（VMFS）の UUID の形。
_FILESYSTEM_UUID = re.compile(r"(?i)(?<![0-9a-f.-])[0-9a-f]{8}-[0-9a-f]{4,8}-[0-9a-f]{4}-[0-9a-f]{4,12}(?![0-9a-f])")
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


def shareable_device_id_in_message(message: str | None) -> tuple[str | None, bool]:
    """本文から、ホストをまたいで共有しうるデバイス ID（``naa.``・``eui.``）を取り出す。

    返すのは ``(ID, 名指しの有無)``。名指しの有無は、本文がデバイス（``naa``・``eui``・``t10``・``mpx``・
    ``vml``）かファイルシステムの UUID を名指ししているか（定型の文言「Device or filesystem with identifier
    […]」は、角括弧の中が共有の ID だけなら、その ID を使う。UUID か、デバイスの名指しが無ければ決められない）。
    ID は、本文の中のデバイスの名指しをすべて数え（同じ ID の 2 回目は数えない）、名指しがちょうど 1 つで、
    それが共有の接頭辞の ID で、ファイルシステムの名指しが無いときだけ返す。LUN のパスの名前
    （``vmhba1:C0:T0:L0``）はデバイス ID ではないので数えない。ID が None で名指しがあれば、決められない本文
    である（別のデバイスとの併記・2 つ以上の ID・ファイルシステム）。
    """
    if not message:
        return None, False
    mentions = {match[0].lower() for match in _STORAGE_ID_MENTION.finditer(message)}
    # ファイルシステムの名指しとみなすのは、UUID の形の値があるときと、定型の文言があるのにデバイスの
    # 名指しが 1 つも無いとき（何を指しているか分からない）。定型の文言の ID が共有の ID だけなら、使う。
    filesystem = _FILESYSTEM_UUID.search(message) is not None or (
        _FILESYSTEM_IDENTIFIER.search(message) is not None and not mentions
    )
    device = extract_storage_device_id(message)
    if (
        device is not None
        and device.lower().startswith(SHAREABLE_DEVICE_PREFIXES)
        and not filesystem
        and mentions == {device.lower()}
    ):
        return device, True
    return None, bool(mentions) or filesystem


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
