"""ログのホストの表記と、インベントリのホストの moid の対応（Issue #569）。

決まりは ``docs/plans/2026-12-29-log-kinds-and-host-moid.md`` の 2.3 と 2.4。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from ipaddress import ip_address
from sqlite3 import SQLITE_CONSTRAINT_FOREIGNKEY, SQLITE_CONSTRAINT_UNIQUE
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import and_, delete, false, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from vcenter_event_assistant.api.schemas.incident_timeline_view import LogScope
from vcenter_event_assistant.auth.timeutil import utcnow
from vcenter_event_assistant.db.constraints import is_constraint
from vcenter_event_assistant.db.models import (
    HourlyLogCount,
    InventoryObject,
    InventorySyncState,
    LogHostLink,
    SSHConnection,
    VCenter,
)
from vcenter_event_assistant.plugins.registry import CollectorRegistry, get_collector_registry
from vcenter_event_assistant.services.plugin_settings import load_collector_db_overrides
from vcenter_event_assistant.services.sql_like import contains_case_insensitive, equals_case_insensitive

_DEFAULT_SSH_PORT = 22
# 一覧に出す、過去のログにだけある表記の数の上限（vCenter ごと）。設定の接続先と、対応のある表記は省かない。
MAX_LOG_ONLY_HOSTS = 500

NotationProblem = Literal["ambiguous", "vcenter_log"]
# 前にあるものほど優先する。``unverified`` は、設定を読めず、``ambiguous`` と ``vcenter_log`` ではないと言えないこと。
LinkStatus = Literal["ambiguous", "vcenter_log", "instance_changed", "host_missing", "unverified", "ok"]
CandidateMatch = Literal["inventory_host", "name", "short_name"]
# 1 つの表記で、SQL の ``replace()`` を重ねる数の上限。重ねすぎると、式の組み立てが再帰の上限を超える。
_MAX_FOLDED_LETTERS = 32
# 読む側が使う状態。ほかの状態の表記は、その moid のログとしても、名前の一致でも拾わない。
_USED_STATUSES: frozenset[LinkStatus] = frozenset({"ok", "unverified", "host_missing"})


class LogHostLinkError(Exception):
    """対応を変えられない理由。``code`` は応答の ``X-VEA-Error-Code``。"""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class LogSource:
    """適用済みの収集の設定にある、SSH の接続先の 1 件。``vcenter_id`` が None なら、すべての vCenter で集める。"""

    vcenter_id: UUID | None
    host: str
    port: int
    product: str | None
    # 設定で選んだ（か、手で入れた）インベントリのホストの名前。
    inventory_host: str | None = None


@dataclass(frozen=True, slots=True)
class InventoryHost:
    name: str
    instance_uuid: str | None


@dataclass(frozen=True, slots=True)
class HostRef:
    host_moid: str
    host_name: str


@dataclass(frozen=True, slots=True)
class HostCandidate(HostRef):
    match: CandidateMatch


@dataclass(frozen=True, slots=True)
class LogHost:
    """一覧の 1 行。``link_status`` は、対応が無ければ None。"""

    host: str
    link: LogHostLink | None
    link_status: LinkStatus | None
    ambiguous: bool
    candidates: list[HostCandidate]


@dataclass(slots=True)
class VCenterLogHosts:
    vcenter_id: UUID
    vcenter_name: str
    inventory_synced: bool
    inventory_hosts: list[HostRef] = field(default_factory=list)
    hosts: list[LogHost] = field(default_factory=list)
    hosts_total: int = 0


@dataclass(frozen=True, slots=True)
class LogHostList:
    settings_readable: bool
    unreadable_collectors: list[str]
    vcenters: list[VCenterLogHosts]


def host_key(host: str) -> str:
    """一意の判定と照合に使う値。末尾のドットや IP の書き方はそろえない。

    SQL の ``lower()`` とは ASCII 以外の文字で食い違う（SQLite は ASCII だけを小文字にする）。照合は Python の側で行う。
    """
    return host.lower()


def _comparable_name(host: str) -> tuple[str, bool]:
    """候補を探すときだけの、そろえた名前と、IP かどうか。"""
    name = host_key(host).removesuffix(".")
    try:
        return str(ip_address(name)), True
    except ValueError:
        return name, False


def _short_name_key(host: str) -> tuple[str, bool] | None:
    """最初のラベルと、FQDN かどうか。IP にはラベルが無い。"""
    name, is_ip = _comparable_name(host)
    label, dot, _ = name.partition(".")
    return None if is_ip or not label else (label, bool(dot))


class HostIndex:
    """vCenter の 1 台分の、インベントリのホストの名前から候補を引く。"""

    def __init__(self, hosts: Iterable[HostRef]) -> None:
        self._names: defaultdict[str, list[HostRef]] = defaultdict(list)
        self._labels: defaultdict[tuple[str, bool], list[HostRef]] = defaultdict(list)
        for host in hosts:
            self._names[_comparable_name(host.host_name)[0]].append(host)
            if short := _short_name_key(host.host_name):
                self._labels[short].append(host)

    def _named(self, names: Iterable[str]) -> list[HostRef]:
        return [host for name in names if name for host in self._names.get(name, ())]

    def candidates(self, notation: str, chosen_names: Iterable[str]) -> list[HostCandidate]:
        """最初に当たった段の候補を、すべて返す。``chosen_names`` は、その表記の接続先の ``inventory_host``。"""
        short = _short_name_key(notation)
        stages: tuple[tuple[CandidateMatch, list[HostRef]], ...] = (
            ("inventory_host", self._named(sorted({_comparable_name(name)[0] for name in chosen_names}))),
            ("name", self._named([_comparable_name(notation)[0]])),
            # 片方が FQDN で、もう片方が短い名前のときだけ比べる。
            ("short_name", self._labels.get((short[0], not short[1]), []) if short else []),
        )
        return next(
            ([HostCandidate(host.host_moid, host.host_name, match) for host in found] for match, found in stages if found),
            [],
        )


def _properties(schema: Mapping) -> Iterator[tuple[str, Mapping]]:
    """書式の項目。外部のプラグインの書式は検査の前のことがあるので、辞書でないものは飛ばす。"""
    properties = schema.get("properties")
    if isinstance(properties, Mapping):
        yield from ((name, child) for name, child in properties.items() if isinstance(child, Mapping))


def _marks_source(schema: Mapping) -> bool:
    # 値は項目の名前。外部のプラグインの書式は検査の前のことがあるので、文字列でなければ宣言とみなさない。
    field = schema.get("x-vea-ssh-connection")
    return bool(field and isinstance(field, str))


def _declares_sources(schema: object) -> bool:
    return isinstance(schema, Mapping) and (
        _marks_source(schema) or _declares_sources(schema.get("items"))
        or any(_declares_sources(child) for _, child in _properties(schema))
    )


def _source_items(value: object, schema: object) -> Iterator[tuple[Mapping, Mapping] | None]:
    """書式で SSH の接続先と宣言された項目を、値と書式の組で返す。値は検証の前のことがあり、形が違えば None を返す。"""
    if value is None or not isinstance(schema, Mapping) or not _declares_sources(schema):
        return
    children = [(name, child) for name, child in _properties(schema) if _declares_sources(child)]
    if isinstance(value, Mapping) and (children or _marks_source(schema)):
        if _marks_source(schema):
            yield value, schema
        for name, child in children:
            yield from _source_items(value.get(name), child)
    elif isinstance(value, list) and _declares_sources(schema.get("items")):
        for item in value:
            yield from _source_items(item, schema["items"])
    else:
        yield None


def _uuid(value: object) -> UUID | None:
    try:
        return UUID(str(value))
    except ValueError:
        return None


async def configured_log_sources(
    session: AsyncSession, registry: CollectorRegistry,
) -> tuple[list[LogSource], set[str]]:
    """適用済みの設定の接続先と、読めずに捨てた接続先のある収集の ID。

    登録した SSH の接続先と、TOML に直に書いた接続先の両方を読む。無効・失敗の設定は検証されていないことがある。
    ``registry`` は呼び出し元が 1 度だけ取って渡す。DB を待つ間に再読み込みされても、2 つの世代を混ぜないため。
    """
    items = []
    dropped: set[str] = set()
    # 過去のログが残っているので、無効にした収集の設定も数える。
    for plugin_id, registration in registry.registrations.items():
        if registration.plugin is None or registration.config is None:
            continue
        for item in _source_items(registration.config.values, registration.plugin.manifest.configuration_schema):
            if item is None:
                dropped.add(plugin_id)
            else:
                value, schema = item
                items.append((plugin_id, value, schema, value.get(schema["x-vea-ssh-connection"])))
    identifiers = {identifier for *_, reference in items if reference and (identifier := _uuid(reference))}
    rows = await session.execute(
        select(SSHConnection.id, SSHConnection.host, SSHConnection.port).where(
            SSHConnection.id.in_(identifiers), SSHConnection.purpose == "logs",
        )
    )
    connections = {identifier: (host, port) for identifier, host, port in rows}

    sources = []
    for plugin_id, value, schema, reference in items:
        # 登録した接続先があれば、収集と同じく、設定に直に書いたホストより優先する（``materialize_ssh``）。
        if reference:
            address = connections.get(_uuid(reference))
        else:
            address = (value.get("host"), value.get("port", _DEFAULT_SSH_PORT))
        source = _log_source(value, schema, address)
        if source is None:
            dropped.add(plugin_id)
        else:
            sources.append(source)
    return sources, dropped


def _log_source(value: Mapping, schema: Mapping, address: tuple | None) -> LogSource | None:
    """値が壊れていて集められない接続先は None。"""
    raw_vcenter = _widget_value(value, schema, "vcenter")
    vcenter_id = _uuid(raw_vcenter) if raw_vcenter else None
    if raw_vcenter and vcenter_id is None or address is None or not address[0]:
        return None
    try:
        port = int(address[1])
    except (TypeError, ValueError, OverflowError):
        return None
    product = value.get("product")
    chosen = _widget_value(value, schema, "esxi-host")
    return LogSource(
        vcenter_id, str(address[0]), port, str(product) if product else None,
        chosen if chosen and isinstance(chosen, str) else None,
    )


def _widget_value(value: Mapping, schema: Mapping, widget: str) -> object:
    return next((value.get(name) for name, child in _properties(schema) if child.get("x-vea-widget") == widget), None)


def _looks_like_source(value: object, connections: Collection[UUID]) -> bool:
    """書式の分からない設定の値に、ログ用の SSH の接続先の ID か、``host`` を持つオブジェクトがあるか。"""
    if isinstance(value, Mapping):
        return bool(value.get("host")) or any(_looks_like_source(child, connections) for child in value.values())
    if isinstance(value, list):
        return any(_looks_like_source(child, connections) for child in value)
    return isinstance(value, str) and _uuid(value) in connections


async def _unreadable_collectors(session: AsyncSession, registry: CollectorRegistry) -> set[str]:
    """接続先があるかもしれないのに、適用済みの設定を読めない収集。"""
    unreadable = {
        plugin_id for plugin_id, registration in registry.registrations.items()
        # プラグインが無い行には、設定のファイルの読み込みと、プラグインの検出の失敗も含む。
        if registration.plugin is None and not registration.config_absent
        or registration.plugin is not None and registration.config is None
        and _declares_sources(registration.plugin.manifest.configuration_schema)
    }
    # 画面で保存した設定は、プラグインを消しても残り、消す手段が無い。関係の無い設定まで数えると、元に戻せなくなる。
    left = {
        plugin_id: values["config_values"] for plugin_id, values in (await load_collector_db_overrides(session)).items()
        if values.get("config_values") and ((found := registry.get(plugin_id)) is None or found.plugin is None)
    }
    if left:
        connections = set(await session.scalars(select(SSHConnection.id).where(SSHConnection.purpose == "logs")))
        unreadable |= {plugin_id for plugin_id, values in left.items() if _looks_like_source(values, connections)}
    return unreadable


def notation_problem(vcenter_host: str, key: str, sources: Sequence[LogSource]) -> NotationProblem | None:
    """その表記のログが、1 台の ESXi のものだと言えない理由。``sources`` は、その vCenter・その表記の接続先。"""
    from_vcenter = [source.product == "vcenter" for source in sources]
    # ESXi の接続先が混ざらなければ、ポートが違っても vCenter のログである。
    if host_key(vcenter_host) == key or from_vcenter and all(from_vcenter):
        return "vcenter_log"
    if len({source.port for source in sources}) > 1:
        return "ambiguous"
    return "vcenter_log" if any(from_vcenter) else None


def link_status(
    link: LogHostLink, problem: NotationProblem | None, *,
    instance_uuid: str | None, host_moids: Collection[str], settings_readable: bool,
) -> LinkStatus:
    """対応の状態。``instance_uuid`` と ``host_moids`` は、その vCenter の今の値（消えたホストを除く）。"""
    if problem:
        return problem
    if link.vcenter_instance_uuid and instance_uuid and link.vcenter_instance_uuid != instance_uuid:
        return "instance_changed"
    if link.host_moid not in host_moids:
        return "host_missing"
    return "ok" if settings_readable else "unverified"


async def _check_notation(session: AsyncSession, vcenter_id: UUID, key: str) -> None:
    """その表記のログが、1 台の ESXi のものだと言えるかを確かめる。"""
    vcenter_host = await session.scalar(select(VCenter.host).where(VCenter.id == vcenter_id))
    if vcenter_host is None:
        raise _vcenter_not_found()
    configured, _ = await configured_log_sources(session, get_collector_registry())
    sources = [
        source for source in configured
        if source.vcenter_id in (None, vcenter_id) and host_key(source.host) == key
    ]
    problem = notation_problem(vcenter_host, key, sources)
    if problem == "ambiguous":
        raise LogHostLinkError(
            422, "log_host_ambiguous",
            "同じホストの表記で、ポートの違う接続先が 2 つ以上あります。どちらのログかを見分けられないため、対応を付けられません。",
        )
    if problem == "vcenter_log":
        raise LogHostLinkError(422, "log_host_is_vcenter", "vCenter のログには、ホストの対応を付けられません。")


async def find_host(session: AsyncSession, vcenter_id: UUID, moid: str) -> InventoryHost:
    """今見えているホストの名前と、vCenter の ``instance_uuid``。

    1 つの文で読む。分けて読むと、間に vCenter の入れ替わりが記録されたとき、前の moid と新しい ``instance_uuid`` を
    組にしてしまう。
    """
    row = (
        await session.execute(
            select(InventoryObject.name, InventorySyncState.instance_uuid)
            .join(InventorySyncState, InventorySyncState.vcenter_id == InventoryObject.vcenter_id)
            .where(
                InventoryObject.vcenter_id == vcenter_id,
                InventoryObject.moid == moid,
                InventoryObject.entity_type == "HostSystem",
                InventoryObject.removed_at.is_(None),
                InventorySyncState.last_success_at.is_not(None),
            )
        )
    ).one_or_none()
    if row is not None:
        return InventoryHost(row.name, row.instance_uuid or None)
    if await session.scalar(
        select(InventorySyncState.last_success_at).where(InventorySyncState.vcenter_id == vcenter_id)
    ) is None:
        raise LogHostLinkError(
            422, "log_host_inventory_not_synced",
            "この vCenter のインベントリがまだ同期されていません。同期が終わってから、もう一度選んでください。",
        )
    raise LogHostLinkError(
        422, "log_host_not_found", "選んだ ESXi ホストが、この vCenter のインベントリに見つかりません。",
    )


async def save_link(
    session: AsyncSession, *, vcenter_id: UUID, host: str, host_moid: str, revision: UUID | None, actor: str,
) -> LogHostLink:
    """対応を作る（``revision`` が None）か、付け替える。確定は呼び出し元が行う。

    同じ moid への付け替えでも、名前と ``instance_uuid`` を今の値にする（vCenter の作り直しの後の確定し直し）。
    """
    key = host_key(host)
    await _check_notation(session, vcenter_id, key)
    found = await find_host(session, vcenter_id, host_moid)
    now = utcnow()
    values = {
        "host": host, "host_moid": host_moid, "host_name": found.name,
        "vcenter_instance_uuid": found.instance_uuid, "updated_by": actor, "updated_at": now,
    }
    if revision is None:
        return await _insert(
            session, LogHostLink(vcenter_id=vcenter_id, host_key=key, created_by=actor, created_at=now, **values),
        )
    same_host = (LogHostLink.vcenter_id == vcenter_id, LogHostLink.host_key == key)
    # revision の照合と書き込みを 1 つの文にして、同時に届いた変更を見分ける。
    link = await session.scalar(
        update(LogHostLink).where(*same_host, LogHostLink.revision == revision)
        .values(**values, revision=uuid4()).returning(LogHostLink)
    )
    if link is None:
        raise await _not_written(session, *same_host)
    return link


async def _insert(session: AsyncSession, link: LogHostLink) -> LogHostLink:
    session.add(link)
    try:
        await session.flush()
    except IntegrityError as exc:
        if is_constraint(exc, "23505", SQLITE_CONSTRAINT_UNIQUE):
            raise LogHostLinkError(
                409, "log_host_link_exists", "このホストの表記には、対応がすでにあります。読み直してください。",
            ) from None
        if is_constraint(exc, "23503", SQLITE_CONSTRAINT_FOREIGNKEY):
            raise _vcenter_not_found() from None
        raise
    return link


async def delete_link(session: AsyncSession, identifier: UUID, revision: UUID) -> LogHostLink:
    """対応を消し、消した行を返す。確定は呼び出し元が行う。"""
    link = await session.scalar(
        delete(LogHostLink).where(LogHostLink.id == identifier, LogHostLink.revision == revision)
        .returning(LogHostLink)
    )
    if link is None:
        raise await _not_written(session, LogHostLink.id == identifier)
    return link


async def _not_written(session: AsyncSession, *conditions) -> LogHostLinkError:
    if await session.scalar(select(LogHostLink.id).where(*conditions)) is None:
        return LogHostLinkError(404, "log_host_link_not_found", "ログのホストの対応が見つかりません。")
    return LogHostLinkError(
        409, "log_host_link_stale", "ログのホストの対応が変更されました。読み直してください。",
    )


def _vcenter_not_found() -> LogHostLinkError:
    return LogHostLinkError(404, "vcenter_not_found", "vCenter が見つかりません。")


def collector_registry_or_none() -> CollectorRegistry | None:
    """今のプラグインの一覧。起動の途中などでまだ無ければ None。"""
    try:
        return get_collector_registry()
    except RuntimeError:
        return None


def _host_key_in(column: ColumnElement[str], keys: Sequence[str]) -> ColumnElement[bool]:
    """列の値の ``host_key`` が、``keys`` のどれかと同じ。

    SQLite の ``lower()`` は ASCII だけを、PostgreSQL の ``lower()`` はロケールに従って小文字にする。残る大文字は、
    ``keys`` に出てくる文字の分だけ置き換える。語末のシグマ（``ς``）のように、前後の文字で小文字が変わる文字は、拾えないか、
    別の表記を拾うことがある（``ασ`` と ``ας`` は、大文字がどちらも ``ΑΣ``）。``İ`` は、PostgreSQL でだけ同じことが起きうる。
    """
    lowered = func.lower(column)
    plain = [key for key in keys if key.isascii()]
    clauses = [lowered.in_(plain)] if plain else []
    for key in keys:
        if key.isascii():
            continue
        letters = [
            char for char in sorted(set(key))
            if not char.isascii() and char.upper() != char and char.upper().lower() == char
        ]
        folded = lowered
        # 超えた分の文字は置き換えず、大文字の綴りを拾わない側に倒す。
        for char in letters[:_MAX_FOLDED_LETTERS]:
            folded = func.replace(folded, char.upper(), char)
        clauses.append(folded == key)
    return or_(*clauses)


@dataclass(frozen=True, slots=True)
class LogHostFilter:
    """1 つの要求でログを絞る条件。行・件数・初出の型・平常比較のすべてが、同じものを使う。"""

    scope: LogScope = "all"
    name: str | None = None
    # 名前の全体が一致すること。偽なら部分一致。
    exact: bool = False
    # 対象の moid に結んだ表記（``host_key`` の形）。
    keys: tuple[str, ...] = ()

    def clause(self, host: ColumnElement[str]) -> ColumnElement[bool] | None:
        """ホストの表記の列に当てる条件。絞らなければ None。"""
        if self.scope == "all":
            return None
        clauses = []
        if self.name:
            clauses.append((equals_case_insensitive if self.exact else contains_case_insensitive)(host, self.name))
        if self.keys:
            clauses.append(_host_key_in(host, self.keys))
        return or_(*clauses) if clauses else false()


@dataclass(frozen=True, slots=True)
class LogHostReadLinks:
    """読む側が使う対応。鍵は vCenter と ``host_key``。対応があっても使わない表記は、値が None になる。"""

    hosts: Mapping[tuple[UUID, str], HostRef | None] = field(default_factory=dict)

    def find(self, vcenter_id: UUID, host: str) -> HostRef | None:
        """その表記のログが、どのホストのものか。分からなければ None。"""
        return self.hosts.get((vcenter_id, host_key(host))) if self.hosts else None

    def is_unused(self, vcenter_id: UUID, host: str) -> bool:
        """対応はあるが、今は使わない表記か。同名のホストのログとしても数えない。"""
        key = (vcenter_id, host_key(host))
        return key in self.hosts and self.hosts[key] is None

    def narrow(self, *, vcenter_id: UUID | None, entity: str | None, entity_moid: str | None) -> LogHostFilter:
        """要求の対象から条件を作る。moid は vCenter と組でだけ使う（同じ moid が別の vCenter にもあるため）。"""
        if entity_moid is None:
            return LogHostFilter("name", entity) if entity else LogHostFilter()
        keys = tuple(sorted(
            key for (owner, key), host in self.hosts.items()
            if owner == vcenter_id and host is not None and host.host_moid == entity_moid
        ))
        # 対応のある表記は、結んだ先でだけ拾う。使わない対応や別の moid の対応の表記を、名前の側から入れない。
        name = entity if entity and (vcenter_id, host_key(entity)) not in self.hosts else None
        return LogHostFilter("linked" if keys else "name" if name else "none", name, True, keys)


async def load_read_links(
    session: AsyncSession, registry: CollectorRegistry | None, vcenter_id: UUID | None,
) -> LogHostReadLinks:
    """対応を、今の状態と合わせて読む。要求ごとに 1 度だけ呼ぶ。``vcenter_id`` が None なら、すべての vCenter の分を読む。

    ``registry`` が無ければ、接続先を 1 件も読めなかったとき（``unverified``）と同じに扱う。
    """
    # moid・名前・``instance_uuid`` は、確定のとき（``find_host``）と同じく 1 つの文で読む。
    query = (
        select(LogHostLink, VCenter.host, InventorySyncState.instance_uuid, InventoryObject.name)
        .join(VCenter, VCenter.id == LogHostLink.vcenter_id)
        .outerjoin(InventorySyncState, InventorySyncState.vcenter_id == LogHostLink.vcenter_id)
        .outerjoin(InventoryObject, and_(
            InventoryObject.vcenter_id == LogHostLink.vcenter_id,
            InventoryObject.moid == LogHostLink.host_moid,
            InventoryObject.entity_type == "HostSystem",
            InventoryObject.removed_at.is_(None),
            InventorySyncState.last_success_at.is_not(None),
        ))
    )
    if vcenter_id is not None:
        query = query.where(LogHostLink.vcenter_id == vcenter_id)
    rows = (await session.execute(query)).tuples().all()
    if not rows:
        return LogHostReadLinks()
    configured: defaultdict[tuple[UUID | None, str], list[LogSource]] = defaultdict(list)
    if registry is not None:
        for source in (await configured_log_sources(session, registry))[0]:
            configured[source.vcenter_id, host_key(source.host)].append(source)
    hosts: dict[tuple[UUID, str], HostRef | None] = {}
    for link, vcenter_host, instance_uuid, name in rows:
        key = (link.vcenter_id, link.host_key)
        problem = notation_problem(
            vcenter_host, link.host_key, [*configured.get((None, link.host_key), ()), *configured.get(key, ())],
        )
        status = link_status(
            link, problem, instance_uuid=instance_uuid, host_moids=() if name is None else (link.host_moid,),
            # ``unverified`` は ``ok`` と同じに使うので、読めない設定があるかは調べない。
            settings_readable=True,
        )
        hosts[key] = HostRef(link.host_moid, name or link.host_name) if status in _USED_STATUSES else None
    return LogHostReadLinks(hosts)


async def list_log_hosts(session: AsyncSession) -> LogHostList:
    """ホストの表記の一覧。設定の接続先・件数の集計・対応のどれかにあるものを、vCenter ごとに集める。"""
    registry = collector_registry_or_none()
    sources: list[LogSource] = []
    unreadable: set[str] = set()
    if registry is not None:
        sources, dropped = await configured_log_sources(session, registry)
        unreadable = dropped | await _unreadable_collectors(session, registry)
    settings_readable = registry is not None and not unreadable

    # 確定のとき（``find_host``）と同じく、moid と ``instance_uuid`` を 1 つの文で読む。
    rows = await session.execute(
        select(
            VCenter.id, VCenter.name, VCenter.host, InventorySyncState.instance_uuid,
            InventorySyncState.last_success_at, InventoryObject.moid, InventoryObject.name.label("host_name"),
        )
        .outerjoin(InventorySyncState, InventorySyncState.vcenter_id == VCenter.id)
        .outerjoin(InventoryObject, and_(
            InventoryObject.vcenter_id == VCenter.id,
            InventoryObject.entity_type == "HostSystem",
            InventoryObject.removed_at.is_(None),
            InventorySyncState.last_success_at.is_not(None),
        ))
    )
    vcenters: dict[UUID, VCenterLogHosts] = {}
    addresses: dict[UUID, tuple[str, str | None]] = {}
    for row in rows:
        vcenter = vcenters.setdefault(row.id, VCenterLogHosts(row.id, row.name, row.last_success_at is not None))
        addresses[row.id] = (row.host, row.instance_uuid)
        if row.moid is not None:
            vcenter.inventory_hosts.append(HostRef(row.moid, row.host_name))

    links: defaultdict[UUID, dict[str, LogHostLink]] = defaultdict(dict)
    for link in await session.scalars(select(LogHostLink)):
        links[link.vcenter_id][link.host_key] = link
    logged: defaultdict[UUID, dict[str, str]] = defaultdict(dict)
    for vcenter_id, host in await session.execute(select(HourlyLogCount.vcenter_id, HourlyLogCount.host).distinct()):
        key = host_key(host)
        logged[vcenter_id][key] = min(host, logged[vcenter_id].get(key, host))

    for vcenter in vcenters.values():
        # 並びは DB の照合順序に頼らない。
        vcenter.inventory_hosts.sort(key=lambda host: (host.host_name, host.host_moid))
        configured: defaultdict[str, list[LogSource]] = defaultdict(list)
        for source in sources:
            if source.vcenter_id in (None, vcenter.vcenter_id):
                configured[host_key(source.host)].append(source)
        vcenter_host, instance_uuid = addresses[vcenter.vcenter_id]
        _fill_hosts(
            vcenter, vcenter_host, instance_uuid, configured, links[vcenter.vcenter_id], logged[vcenter.vcenter_id],
            settings_readable=settings_readable,
        )
    return LogHostList(
        settings_readable, sorted(unreadable), sorted(vcenters.values(), key=lambda item: (item.vcenter_name, item.vcenter_id)),
    )


def _fill_hosts(
    vcenter: VCenterLogHosts, vcenter_host: str, instance_uuid: str | None, configured: Mapping[str, list[LogSource]],
    links: Mapping[str, LogHostLink], logged: Mapping[str, str], *, settings_readable: bool,
) -> None:
    index = HostIndex(vcenter.inventory_hosts)
    moids = {host.host_moid for host in vcenter.inventory_hosts}
    ranked = []
    log_only = 0
    for key in sorted({*configured, *links, *logged}):
        sources = configured.get(key, [])
        link = links.get(key)
        problem = notation_problem(vcenter_host, key, sources)
        # vCenter のログの表記は出さない。付けた後で vCenter のログになった対応は、消せるように出す。
        if link is None and problem == "vcenter_log":
            continue
        vcenter.hosts_total += 1
        if link is None and not sources:
            log_only += 1
            if log_only > MAX_LOG_ONLY_HOSTS:
                continue
        status = link and link_status(
            link, problem, instance_uuid=instance_uuid, host_moids=moids, settings_readable=settings_readable,
        )
        # 直す行（対応の無い重なりを含む）、対応の無い表記、使える対応の順。
        rank = 0 if problem else 1 if status is None else 2 if status in ("ok", "unverified") else 0
        ranked.append((rank, LogHost(
            host=link.host if link else min((source.host for source in sources), default=logged.get(key, key)),
            link=link,
            link_status=status,
            ambiguous=problem == "ambiguous",
            candidates=[] if problem == "vcenter_log" else index.candidates(
                key, [source.inventory_host for source in sources if source.inventory_host],
            ),
        )))
    vcenter.hosts = [host for _, host in sorted(ranked, key=lambda item: item[0])]
