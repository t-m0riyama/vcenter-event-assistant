"""物理 NIC のリンクの状態と速度を読み、正規化する（Issue #567 の計画書 2.4）。

基本の状態（``collectors/entity_state.py``）とは別の要求で、同期の一番最後に読む。パスが読めるか、値が
どう返るかは **実機では未確認** で、推測は ``tests/fixtures/pnic_samples.py`` の見本に集めている。
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from http.client import HTTPException
from itertools import batched
from time import monotonic
from typing import Any

from pyVmomi import vim, vmodl

from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.collectors.config_values import Value
from vcenter_event_assistant.collectors.entity_state import _cut, _fault_name, _read_host_chunk
from vcenter_event_assistant.collectors.inventory_config import PropertyRow

PNIC_PATH = "config.network.pnic"
# 1 つの要求のホストの数。応答が大きくなりすぎるのを防ぎ、解釈できない応答の巻き添えを 1 組に留める。
PNIC_BATCH_SIZE = 100
# 失敗した組を半分ずつに分けて読み直す要求の、1 回の上限（下の試しは別に数える）。解釈できないホスト 1 台を絞り込むのに 20 回ほど要る。
PNIC_MAX_REREADS = 50
# 1 台も読めていないときに、読み直しの前に 1 台ずつ試すホストの数。どれも読めなければ、どのホストも同じとみてやめる。
PNIC_PROBE_HOSTS = 5
# 残りの組も同じ結果になる失敗。TimeoutError と ssl.SSLError は OSError に含まれる。
_STOP_ERRORS = (vmodl.query.InvalidProperty, OSError, HTTPException, vim.fault.NotAuthenticated)
_NO_VALUE = "値なし"


class PnicReadTimeout(TimeoutError):
    """物理 NIC の読み取りの時間が足りなかった。"""


class PnicReadMissing(Exception):
    """物理 NIC の値を 1 台も読めなかった（基本の状態を読めず、対象が分からない回を含む）。"""


@dataclass
class PnicRead:
    """1 回の読み取り。``hosts`` は読めたホストごとの、装置名から値への対応。"""

    started_at: datetime
    observed_at: datetime
    hosts: dict[str, dict[str, dict[str, Value]]] = field(default_factory=dict)
    # 接続中なのに読めなかったホストの数と、理由（例外の型の名前）。
    unread: int = 0
    reasons: tuple[str, ...] = ()


def normalize_pnics(pnics: Iterable[Any]) -> dict[str, dict[str, Value]]:
    """1 台のホストの ``PhysicalNic`` の配列を、装置名ごとの値にする。

    ``linkSpeed`` が無いか ``speedMb`` が 0 なら、リンクが落ちているとみなす（推測）。MAC アドレス・PCI の
    番号・ドライバーの名前は持たない。
    """
    values: dict[str, dict[str, Value]] = {}
    for nic in pnics:
        device = _cut(nic.device)
        if not device or device in values:
            continue
        now = nic.linkSpeed if nic.linkSpeed is not None and nic.linkSpeed.speedMb > 0 else None
        configured = nic.spec.linkSpeed if nic.spec is not None else None
        values[device] = {
            "link": "down" if now is None else "up",
            "speed_mb": None if now is None else int(now.speedMb),
            "duplex": None if now is None else bool(now.duplex),
            "configured_speed_mb": None if configured is None else int(configured.speedMb),
            "configured_duplex": None if configured is None else bool(configured.duplex),
            "max_speed_mb": max((int(valid.speedMb) for valid in nic.validLinkSpecification or ()), default=None),
        }
    return values


def read_host_pnics(content: Any, hosts: Sequence[str] | None, *, deadline: float) -> PnicRead:
    """接続中のホスト（``hosts``。None は基本の状態を読めなかった回）の物理 NIC を、組に分けて読む。

    読めたホストだけを返す。1 台も読めなければ、最初の失敗を投げる。``deadline``（``monotonic`` の時刻）は
    要求とページの間で確かめる。要求の途中で切るのは呼び出し元（``RequestDeadline``）である。

    pyVmomi は応答の全体を先に解釈するので、解釈できない値を持つホストが 1 台あると、組の全体が例外になる。
    失敗した組は半分ずつに分けて後ろに回し、``PNIC_MAX_REREADS`` 回まで読み直す（先にほかの組を読む）。
    どの組も読めなければ、先に離れた ``PNIC_PROBE_HOSTS`` 台を 1 台ずつ試し、どれも読めなければやめる。
    """
    if hosts is None:
        raise PnicReadMissing
    started_at = utcnow()
    found: dict[str, dict[str, dict[str, Value]]] = {}
    # 応答のあったホストと、1 台だけの要求でも失敗したホスト。もう読み直さない。
    settled: set[str] = set()
    answered = False
    # 読めなかったホストの理由。読み直して読めたホストの分は使わない。
    reasons: dict[str, str] = {}
    first_error: Exception | None = None

    def add(rows: list[PropertyRow]) -> None:
        nonlocal first_error, answered
        for row in rows:
            moid = row.ref._moId
            settled.add(moid)
            answered = True
            try:
                values = normalize_pnics(row.get(PNIC_PATH) or ())
            except Exception as exc:
                first_error = first_error or exc
                reasons[moid] = _fault_name(exc)
                continue
            # 使える装置名が 1 つも無いホストは、消えたことにせず、読めなかったとする。
            if values:
                found[moid] = values
            else:
                reasons.pop(moid, None)

    pending = deque((list(batch), False) for batch in batched(hosts, PNIC_BATCH_SIZE))
    rereads, limit = 0, PNIC_MAX_REREADS
    while pending:
        chunk, again = pending.popleft()
        if again:
            if rereads == 0 and not answered:
                pending.appendleft((chunk, True))
                rest = [moid for others, _ in pending for moid in others]
                last = PNIC_PROBE_HOSTS - 1
                probes = list(dict.fromkeys(rest[index * (len(rest) - 1) // last] for index in range(last + 1)))
                pending.extendleft(([moid], True) for moid in reversed(probes))
                chunk, _ = pending.popleft()
                limit += len(probes)
            chunk = [moid for moid in chunk if moid not in settled]
            if not chunk:
                continue
            if rereads >= (limit if answered else PNIC_PROBE_HOSTS):
                break
            rereads += 1
        try:
            if monotonic() >= deadline or not _read_host_chunk(
                content.propertyCollector, chunk, (PNIC_PATH,), deadline=deadline, on_page=add,
                max_objects=PNIC_BATCH_SIZE,
            ):
                raise PnicReadTimeout
            continue
        except Exception as exc:
            error = exc
            # 締め切りで切られた接続の例外は、読み残しなど形がさまざまなので、時間切れに揃える。
            if monotonic() >= deadline or isinstance(exc, TimeoutError):
                error = PnicReadTimeout()
                error.__cause__ = exc
        first_error = first_error or error
        rest = [moid for moid in chunk if moid not in settled]
        reasons.update(dict.fromkeys(rest, _fault_name(error)))
        if isinstance(error, _STOP_ERRORS):
            for others, _ in pending:
                for moid in others:
                    reasons.setdefault(moid, _fault_name(error))
            break
        if len(chunk) == 1:
            settled.update(chunk)
        else:
            half = (len(rest) + 1) // 2
            pending.extend((part, True) for part in (rest[:half], rest[half:]) if part)
    if hosts and not found:
        raise first_error or PnicReadMissing()
    unread = [moid for moid in hosts if moid not in found]
    return PnicRead(
        started_at, utcnow(), {moid: found[moid] for moid in hosts if moid in found}, len(unread),
        tuple(sorted({reasons.get(moid, _NO_VALUE) for moid in unread})),
    )
