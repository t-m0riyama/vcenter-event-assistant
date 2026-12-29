"""ログのホストの対応（Issue #569）の要求と応答。"""

from typing import Annotated
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from vcenter_event_assistant.api.query_validation import reject_control_characters
from vcenter_event_assistant.api.schemas.diagnostics import SettingRead
from vcenter_event_assistant.services.log_host_links import CandidateMatch, LinkStatus, host_key

_HOST_MAX_LENGTH = 512


def _key_must_fit(value: str) -> str:
    # 小文字にすると文字数が増える文字がある。
    if len(host_key(value)) > _HOST_MAX_LENGTH:
        raise ValueError("ホストの表記が長すぎます。")
    return value


class LogHostLinkInput(BaseModel):
    """``revision`` は、付け替えのときだけ入れる。"""

    model_config = ConfigDict(extra="forbid")

    vcenter_id: UUID
    host: Annotated[
        str, Field(min_length=1, max_length=_HOST_MAX_LENGTH),
        AfterValidator(reject_control_characters), AfterValidator(_key_must_fit),
    ]
    host_moid: Annotated[str, Field(min_length=1, max_length=256), AfterValidator(reject_control_characters)]
    revision: UUID | None = None


class LogHostLinkRead(SettingRead):
    vcenter_id: UUID
    host: str
    host_moid: str
    host_name: str


class _FromAttributes(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class InventoryHostRead(_FromAttributes):
    host_moid: str
    host_name: str


class LogHostCandidateRead(InventoryHostRead):
    match: CandidateMatch


class LogHostRead(_FromAttributes):
    """``link_status`` は、対応が無ければ null。``ambiguous`` の表記には、対応を付けられない。"""

    host: str
    link: LogHostLinkRead | None
    link_status: LinkStatus | None
    ambiguous: bool
    candidates: list[LogHostCandidateRead]


class VCenterLogHostsRead(_FromAttributes):
    """``hosts_total`` は、上限で省いた表記を含む数。"""

    vcenter_id: UUID
    vcenter_name: str
    inventory_synced: bool
    inventory_hosts: list[InventoryHostRead]
    hosts: list[LogHostRead]
    hosts_total: int


class LogHostListRead(_FromAttributes):
    """``settings_readable`` が false の間は、ポート違いの重なりと、vCenter のログの接続先を見落とし得る。"""

    settings_readable: bool
    unreadable_collectors: list[str]
    vcenters: list[VCenterLogHostsRead]
