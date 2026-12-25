"""運用の文書に載せた、受け側の署名の検証の例が動くこと（Issue #576 の PR E2a）。例は文書から取り出して使う。"""

from __future__ import annotations

import hashlib
import hmac
import re
import textwrap
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

DOC = Path(__file__).resolve().parents[1] / "docs" / "operations" / "backend-operations.md"
BODY = '{"subject":"負荷"}'.encode()
SECRET = "鍵"


@pytest.fixture
def verify() -> Callable[..., bool]:
    (code,) = [block for block in re.findall(r"```python\n(.*?)```", DOC.read_text(encoding="utf-8"), re.S) if "def verify(" in block]
    scope: dict[str, Any] = {}
    exec(textwrap.dedent(code), scope)  # noqa: S102 - リポジトリの文書の例
    return scope["verify"]


def _sign(timestamp: str, body: bytes = BODY) -> str:
    return "v1=" + hmac.new(SECRET.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def test_accepts_what_we_send(verify: Callable[..., bool]) -> None:
    now = str(int(time.time()))
    assert verify(SECRET, now, _sign(now), BODY) is True


def test_refuses_broken_input_without_an_exception(verify: Callable[..., bool]) -> None:
    now = str(int(time.time()))
    old = str(int(time.time()) - 301)
    good = _sign(now)
    cases = {
        "body": (now, good, BODY + b" "),
        "old": (old, _sign(old), BODY),
        "signature": (now, "v1=" + "0" * 64, BODY),
        "no signature": (now, "", BODY),
        "signature is not ASCII": (now, "v1=あ", BODY),
        "signature is not UTF-8": (now, "v1=\udcff", BODY),
    }
    for number, broken in enumerate(("", "abc", "-1", "1.5", "１２３", "²", "9" * 5000, f" {now}", f"{now}\n", "\udcff")):
        cases[f"timestamp {number}"] = (broken, good, BODY)
    for name, (timestamp, signature, body) in cases.items():
        assert verify(SECRET, timestamp, signature, body) is False, name
