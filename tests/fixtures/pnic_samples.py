"""物理 NIC の見本（Issue #567 の計画書 3.2）。値の返り方の推測は、ここの 1 か所に集める。

``origin`` は値の出どころ（``real``: 実機、``vcsim``: vcsim、``guess``: 推測）。**``real`` は今は 0 件。** 実機の
値が届いたら ``real`` の見本を足し、食い違う ``guess`` を消して、落ちたテストに沿って正規化を直す。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pyVmomi import VmomiSupport, vim


def link(speed: int, duplex: bool = True) -> Any:
    return vim.host.PhysicalNic.LinkSpeedDuplex(speedMb=speed, duplex=duplex)


def pnic(device: str = "vmnic0", now: Any = None, *, configured: Any = None, valid: tuple[Any, ...] = ()) -> Any:
    return vim.host.PhysicalNic(
        key=f"key-vim.host.PhysicalNic-{device}", device=device, pci="0000:00:00.0", mac="00:00:00:00:00:00",
        linkSpeed=now, spec=vim.host.PhysicalNic.Specification(linkSpeed=configured),
        validLinkSpecification=list(valid),
    )


def pnic_array(pnics: list[Any]) -> Any:
    """応答の値は型の付いた配列で返る。"""
    return VmomiSupport.GetVmodlType("vim.host.PhysicalNic[]")(pnics)


def value(speed: int | None, duplex: bool | None = True, **extra: Any) -> dict[str, Any]:
    return {
        "link": "down" if speed is None else "up", "speed_mb": speed, "duplex": None if speed is None else duplex,
        "configured_speed_mb": None, "configured_duplex": None, "max_speed_mb": None, **extra,
    }


@dataclass(frozen=True)
class PnicSample:
    id: str
    origin: Literal["real", "vcsim", "guess"]
    pnics: list[Any]
    expected: dict[str, dict[str, Any]]


SAMPLES = (
    # 2026-12-31 に vcsim から、本体の読み取りで読んだ値（どのホストも同じ）。設定の値にも速度が入って返る。
    PnicSample("two-10g-full", "vcsim",
               [pnic(device, link(10_000), configured=link(10_000), valid=(link(10_000),))
                for device in ("vmnic0", "vmnic1")],
               {device: value(10_000, configured_speed_mb=10_000, configured_duplex=True, max_speed_mb=10_000)
                for device in ("vmnic0", "vmnic1")}),
    PnicSample("no-link-speed-means-down", "guess", [pnic(valid=(link(1_000), link(10_000)))],
               {"vmnic0": value(None, max_speed_mb=10_000)}),
    PnicSample("zero-speed-means-down", "guess", [pnic(now=link(0))], {"vmnic0": value(None)}),
    PnicSample("fixed-speed-below-the-maximum", "guess",
               [pnic(now=link(1_000, False), configured=link(1_000, False), valid=(link(10_000), link(1_000)))],
               {"vmnic0": value(1_000, False, configured_speed_mb=1_000, configured_duplex=False,
                                max_speed_mb=10_000)}),
    PnicSample("duplicate-device-keeps-the-first", "guess", [pnic(now=link(10_000)), pnic(now=link(1_000))],
               {"vmnic0": value(10_000)}),
    PnicSample("nul-is-removed-and-empty-names-are-skipped", "guess",
               [pnic("vm\x00nic1", link(25_000)), pnic("\x00"), pnic("")], {"vmnic1": value(25_000)}),
    PnicSample("long-name-is-cut", "guess", [pnic("n" * 300, link(1_000))], {"n" * 200: value(1_000)}),
)
