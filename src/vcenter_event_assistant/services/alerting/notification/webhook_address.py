"""Webhook の宛先のアドレスの判定（Issue #576 の PR E2a。計画書 2.5 の「送り先の制限」）。"""

from __future__ import annotations

import ipaddress

from vcenter_event_assistant.services.address_checks import METADATA_IP_LITERALS, IpAddress, is_special_address


def refused_address_reason(ip: IpAddress, *, allow_loopback: bool) -> str | None:
    """送ってはいけないアドレスなら理由。社内のプライベートのアドレスは許す。

    順に意味がある。IPv4 を埋め込んだ IPv6（``::ffff:…``・6to4・Teredo）は、中の IPv4 で判定する。``::1`` は予約にも当たるので、ループバックを予約より先に見る。NAT64（``64:ff9b::/96``）は
    予約に当たり、中のアドレスによらず断る。
    """
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.scope_id is not None:
            return "ゾーンの付いたアドレス"
        embedded = ip.ipv4_mapped or ip.sixtofour or (ip.teredo[1] if ip.teredo else None)
        if embedded is not None:
            return refused_address_reason(embedded, allow_loopback=allow_loopback)
    if str(ip) in METADATA_IP_LITERALS:
        return "クラウドのメタデータ"
    if ip.is_loopback:
        return None if allow_loopback else "ループバック"
    if is_special_address(ip):
        return "リンクローカル・マルチキャスト・未指定・予約"
    return None
