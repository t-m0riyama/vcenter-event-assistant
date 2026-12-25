"""接続先のアドレスの判定のうち、vCenter への接続と Webhook の送信に共通の部分。

プライベートのアドレスを許すかなど、条件の違う判定は使う側に置く
（``vcenter_host_validation.py``・``alerting/notification/webhook_channel.py``）。
"""

from __future__ import annotations

import ipaddress

IpAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

# クラウドメタデータ等の既知危険アドレス
METADATA_IP_LITERALS = frozenset(
    {
        "169.254.169.254",  # AWS / Azure / GCP metadata
        "fd00:ec2::254",
    }
)


def is_special_address(ip: IpAddress) -> bool:
    """1 台のホストを指さないか、同じリンクの中だけのアドレス。どの接続でも断る。"""
    return ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified
