"""記録したホストの状態の値から、条件に当たるかを 3 つの値で決める（Issue #576 の PR C1a）。

状態のアラート（計画書 ``docs/plans/2026-12-22-alert-conditions-and-webhook.md`` の 2.3）は、値が読めなく
なっただけで回復を通知しないよう、「非該当」と「不明」を分ける。要注意のホストの一覧
（``GET /api/inventory/attention/hosts``）は、同じ判定の「該当」だけを使う。

- 受け取るのは値だけで、DB も設定も読まない。アラートのモジュールからは状態の表を読むモジュールを import
  できない（``tests/test_storage_nfs_not_exported.py``）ので、判定だけをここに分けた。
- 期限（``judge_expiry``）は、今の時刻と日数も受け取る。期限の一覧（``GET /api/inventory/attention/expirations``）も同じ関数を使う。
- 値が古いか（持ち越し、同期の停止）は見ない。一覧は、持ち越した値でも理由を出すためである。アラートで
  古い値を不明とするのは呼ぶ側で、値の代わりに None を渡す（マウントの持ち越した行は、不明の行として
  数える。ジョブそのものが止まっているときは ``judge_mount_inaccessible`` の説明を見る）。
- 返すのは判定だけで、NTP のサーバー名などの値は返さない。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Literal, NoReturn, cast

from vcenter_event_assistant.auth.timeutil import as_utc

RecordingStatus = Literal["disabled", "not_recorded", "ok"]
StateValue = dict[str, Any] | None

# 状態のアラートの条件の ID。評価できるものだけを並べる（API はここに無い ID を断る）。
TIME_CONDITIONS = ("time_skew", "ntp_no_servers", "ntp_not_running")
MOUNT_CONDITION = "mount_inaccessible"
LICENSE_CONDITION = "license"
EXPIRY_CONDITIONS = ("host_certificate", "vcenter_certificate", LICENSE_CONDITION)
SENSOR_CONDITION = "sensor"
STATE_CONDITIONS = (*TIME_CONDITIONS, MOUNT_CONDITION, SENSOR_CONDITION, *EXPIRY_CONDITIONS)

# 期限の段。後ろほど進んでいる。
ExpiryStage = Literal["expiring", "expired"]
EXPIRY_STAGES: tuple[ExpiryStage, ...] = ("expiring", "expired")
# 期限の何日前から「近い」とするか。上限は INVENTORY_STATE_EXPIRY_WARN_DAYS と、期限の一覧の days と同じ。
MAX_EXPIRY_DAYS = 3650

# センサーの段（後ろほど重い）と、ルールで選ぶ重さ（``sensor_level``。この段以上を該当とする）。
SensorStage = Literal["yellow", "red"]
SENSOR_STAGES: tuple[SensorStage, ...] = ("yellow", "red")
DEFAULT_SENSOR_LEVEL: SensorStage = "red"


class StateJudgement(Enum):
    MET = "met"  # 該当
    NOT_MET = "not_met"  # 非該当
    UNKNOWN = "unknown"  # 不明

    def __bool__(self) -> NoReturn:
        # 既定では「非該当」も「不明」も真になる。if に直接書いた誤りを、黙って通さない。
        raise TypeError("StateJudgement は is で比べる")


def text_field(value: StateValue, field: str) -> str | None:
    raw = value.get(field) if isinstance(value, dict) else None
    return raw if isinstance(raw, str) else None


def flag_field(value: StateValue, field: str) -> bool | None:
    raw = value.get(field) if isinstance(value, dict) else None
    return raw if isinstance(raw, bool) else None


def count_field(value: StateValue, field: str) -> int | None:
    raw = value.get(field) if isinstance(value, dict) else None
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else None


def ntp_servers(value: StateValue) -> list[str] | None:
    raw = value.get("servers") if isinstance(value, dict) else None
    return [item for item in raw if isinstance(item, str)] if isinstance(raw, list) else None


def _judge(met: bool | None) -> StateJudgement:
    if met is None:
        return StateJudgement.UNKNOWN
    return StateJudgement.MET if met else StateJudgement.NOT_MET


def judge_time_skew(host_time: StateValue) -> StateJudgement:
    """``host.time`` の ``exceeds``（読んだときのしきい値と誤差の幅で決めた値）だけで決める。

    差の秒数と今の設定では判定し直さない。往復の遅い環境で、判定が揺れるためである。
    """
    return _judge(flag_field(host_time, "exceeds"))


def _uses_ptp(ntp: StateValue) -> bool:
    # PTP か分からないときは、PTP ではないとみなす。
    return text_field(ntp, "protocol") == "ptp" or flag_field(ntp, "ptp_running") is True


def _has_servers(ntp: StateValue) -> bool | None:
    """サーバーの有無。値が 1,024 バイトを超えて要約になると一覧は None になるが、件数は残る。"""
    servers = ntp_servers(ntp)
    count = count_field(ntp, "server_count")
    if servers is None and count is None:
        return None
    return bool(servers) or bool(count)


def judge_ntp_no_servers(ntp: StateValue) -> StateJudgement:
    """NTP のサーバーが無い。PTP で合わせているホストは非該当。"""
    if _uses_ptp(ntp):
        return StateJudgement.NOT_MET
    has_servers = _has_servers(ntp)
    return _judge(None if has_servers is None else not has_servers)


def judge_ntp_not_running(ntp: StateValue) -> StateJudgement:
    """サーバーがあるのに ``ntpd`` が動いていない。PTP で合わせているホストは非該当。

    読めた値だけで当たらないと決まるとき（動いている、サーバーが無い）は、もう片方が不明でも非該当にする。
    """
    has_servers = _has_servers(ntp)
    running = flag_field(ntp, "running")
    if _uses_ptp(ntp) or has_servers is False or running is True:
        return StateJudgement.NOT_MET
    if has_servers is None or running is None:
        return StateJudgement.UNKNOWN
    return StateJudgement.MET


def judge_mount_row(mount: StateValue) -> StateJudgement:
    """マウント 1 つ（``storage.mount`` の 1 行）が、マウントしていて届かないか。

    マウントしていないか、届くと分かれば、もう片方が不明でも非該当にする。要注意のホストの一覧は、行が
    多いので「該当」と同じ条件を SQL で絞る。変えるときは両方を変える。
    """
    mounted = flag_field(mount, "mounted")
    accessible = flag_field(mount, "accessible")
    if mounted is False or accessible is True:
        return StateJudgement.NOT_MET
    if mounted is None or accessible is None:
        return StateJudgement.UNKNOWN
    return StateJudgement.MET


def judge_mount_inaccessible(
    recording: RecordingStatus, *, vcenter_rows: int, inaccessible: int, unknown: int
) -> StateJudgement:
    """1 台のホストに、届かないマウントがあるか。

    ``recording`` はマウントのジョブの記録の状態、``vcenter_rows`` は vCenter 全体のマウントの行の数、
    ``inaccessible`` と ``unknown`` は、そのホストの行のうち ``judge_mount_row`` が該当・不明になる行の数。
    行をすべて読まずに、数だけを SQL で集計しても渡せる。

    ホストの行が 0 件でも、ジョブが成功していて、vCenter にほかの行があれば非該当にする（届かない
    データストアをホストから外したとき）。vCenter 全体で 0 件なら不明にする。データストアが 0 件の応答が
    2 回続くと、保存の側が全部の行を消して成功として記録するので、外したのか見えなくなったのかが
    分からないためである。

    ``recording`` は、一度成功したジョブがその後ずっと失敗していても ``ok`` のままである。最後の成功が古い
    ときは、行が 0 件でも不明なので、呼ぶ側がこの関数を呼ばずに不明とする。
    """
    if recording not in ("ok", "not_recorded"):
        return StateJudgement.UNKNOWN
    if inaccessible:
        return StateJudgement.MET
    if recording != "ok" or unknown or not vcenter_rows:
        return StateJudgement.UNKNOWN
    return StateJudgement.NOT_MET


def judge_sensors(
    *, available: bool | None, dropped: int | None, red: int, yellow: int, green: int, unknown: int, level: SensorStage,
) -> tuple[StateJudgement, SensorStage | None]:
    """1 台のホストの、センサーとハードウェアの状態（判定と段）。段は、該当のうち最も重いもの。

    ``available`` と ``dropped`` は取得の要約（``host.sensors``）の値で、今回読めていなければ None。``red``・``yellow``・
    ``green`` は今回読めた要素の数、``unknown`` は残り（``unknown``、知らない語、型違い、持ち越した要素）の数。

    非該当とするのは、今回読めた要素があり、分からない要素も、上限で記録しなかった要素も無いときだけ。センサーが 0 件の
    ホストは「全部が正常」ではなく不明にする。
    """
    if available is not True:
        return StateJudgement.UNKNOWN, None
    if red:
        return StateJudgement.MET, "red"
    if yellow and level == "yellow":
        return StateJudgement.MET, "yellow"
    if unknown or dropped != 0 or not yellow + green:
        return StateJudgement.UNKNOWN, None
    return StateJudgement.NOT_MET, None


def is_expiry_days(value: object) -> bool:
    return type(value) is int and 1 <= value <= MAX_EXPIRY_DAYS


def parse_time(text: str | None) -> datetime | None:
    if text is None:
        return None
    try:
        return as_utc(datetime.fromisoformat(text))
    except (ValueError, OverflowError):
        return None


def expiry_state(expires_at: datetime, now: datetime, warn_days: int) -> tuple[int, ExpiryStage | None]:
    """期限までの日数と段（使うたびに今の時刻で計算する。保存しない）。

    - 日数は ``(expires_at - now)`` を 24 時間で切り捨てる（暦日ではない。時刻帯に依らない）。
      切れる前の最後の 24 時間は 0、切れた直後から -1。
    - ``now > expires_at`` なら ``expired``（``notAfter`` の時刻ちょうどまでは有効）。
    - ``expires_at - now <= warn_days 日`` なら ``expiring``。それより先は None（一覧に出さない）。
    """
    left = as_utc(expires_at) - as_utc(now)
    days_left = left // timedelta(days=1)
    if left < timedelta(0):
        return days_left, "expired"
    if left <= timedelta(days=warn_days):
        return days_left, "expiring"
    return days_left, None


@dataclass(frozen=True)
class ExpiryJudgement:
    judgement: StateJudgement
    # 該当のときだけ。
    stage: ExpiryStage | None = None
    # 期限と残りの日数。該当でも、vCenter の判定だけで決めたときは None。
    expires_at: datetime | None = None
    days_left: int | None = None


def expiry_date(condition: str, value: StateValue) -> datetime | None:
    """記録した期限の時刻。期限が無いか、読めなければ None。"""
    if condition != LICENSE_CONDITION:
        return parse_time(text_field(value, "not_after"))
    return parse_time(text_field(value, "expires_at")) if text_field(value, "expiration") == "date" else None


def judge_expiry(condition: str, value: StateValue, now: datetime, warn_days: int) -> ExpiryJudgement:
    """証明書かライセンス（``EXPIRY_CONDITIONS``）の期限が近いか、切れたか。

    期限があれば、期限と日数だけで決める（vCenter の ``status`` は使わない。vCenter の ``expiring`` は既定で 240 日前からで、
    別の基準のため）。ホストの証明書で期限が無く、vCenter が ``expired``・``expiring`` と判定しているものは、取りこぼさない
    よう該当にする（このとき ``expires_at`` は None）。期限の無いライセンス（``none``）は非該当、読めないもの
    （``unreadable``、型違い）は不明。収集は、ライセンスの中身が返らなかった割り当ても ``none`` と記録するので、名前も
    エディションも無ければ不明にする。
    """
    expires_at = expiry_date(condition, value)
    if expires_at is not None:
        days_left, stage = expiry_state(expires_at, now, warn_days)
        return ExpiryJudgement(_judge(stage is not None), stage, expires_at, days_left)
    if condition == LICENSE_CONDITION and text_field(value, "expiration") == "none":
        known = text_field(value, "license_name") or text_field(value, "edition_key")
        return ExpiryJudgement(StateJudgement.NOT_MET if known else StateJudgement.UNKNOWN)
    status = text_field(value, "status") if condition == "host_certificate" else None
    if status in EXPIRY_STAGES:
        return ExpiryJudgement(StateJudgement.MET, cast(ExpiryStage, status))
    return ExpiryJudgement(StateJudgement.UNKNOWN)
