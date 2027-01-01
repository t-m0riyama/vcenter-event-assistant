"""データストアの URL と、性能カウンタのインスタンスの組の見本（Issue #563 の PR D1）。

対応の取り方のテストの値は、ここだけに置く。実機の値が届いたら ``origin="real"`` の見本を足し、食い違う
``guess`` を消して、落ちたテストに沿って ``collectors/datastore_latency.py`` を直す（計画書
``docs/plans/2027-01-01-datastore-latency-and-vm-perf.md`` の 3.1）。

``origin`` は ``real``（実機）・``vcsim``（vcsim が返した形）・``guess``（推測）。**今は ``real`` が 1 件も無い。**
テストが通っても、実機で対応が取れる根拠にはならない。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class Sample:
    """``url`` のデータストアに、``instance`` の値を付けてよいか（``matches``）。"""

    id: str
    origin: Literal["real", "vcsim", "guess"]
    url: str | None
    instance: str
    matches: bool


SAMPLES = (
    Sample("vmfs-uuid", "guess", "ds:///vmfs/volumes/5f1e0a00-1a2b3c4d-0001-005056000001/",
           "5f1e0a00-1a2b3c4d-0001-005056000001", True),
    Sample("nfs-short-hash", "guess", "ds:///vmfs/volumes/2fd6a3bd-9c1b7e44/", "2fd6a3bd-9c1b7e44", True),
    Sample("vsan-uuid", "guess", "ds:///vmfs/volumes/vsan:52aa0000000000aa-bb00000000000001/",
           "vsan:52aa0000000000aa-bb00000000000001", True),
    Sample("vvol-uuid", "guess", "ds:///vmfs/volumes/vvol:aa00000000000001-bb00000000000001/",
           "vvol:aa00000000000001-bb00000000000001", True),
    Sample("no-trailing-slash", "guess", "ds:///vmfs/volumes/2fd6a3bd-9c1b7e44", "2fd6a3bd-9c1b7e44", True),
    # vcsim の URL は一時フォルダのパスで、データストアのインスタンスの値は返さない（インスタンスは推測）。
    Sample("vcsim-temporary-folder", "vcsim", "/tmp/govcsim-384641834/DC0-LocalDS_0", "DC0-LocalDS_0", True),
    # 表記が違うときは、合わせにいかない。
    Sample("different-case", "guess", "ds:///vmfs/volumes/2FD6A3BD-9C1B7E44/", "2fd6a3bd-9c1b7e44", False),
    Sample("surrounding-space", "guess", "ds:///vmfs/volumes/2fd6a3bd-9c1b7e44/", " 2fd6a3bd-9c1b7e44", False),
    Sample("only-a-part", "guess", "ds:///vmfs/volumes/2fd6a3bd-9c1b7e44/", "2fd6a3bd", False),
    Sample("instance-is-the-name", "guess", "ds:///vmfs/volumes/2fd6a3bd-9c1b7e44/", "Datastore A", False),
    Sample("url-unreadable", "guess", None, "2fd6a3bd-9c1b7e44", False),
    Sample("url-empty", "guess", "", "2fd6a3bd-9c1b7e44", False),
    Sample("url-only-slashes", "guess", "///", "2fd6a3bd-9c1b7e44", False),
)
