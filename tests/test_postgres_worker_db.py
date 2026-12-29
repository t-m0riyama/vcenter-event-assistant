"""並列（xdist）の作業プロセスごとに PostgreSQL の DB を分ける処理のテスト。DB にはつながない。"""

from __future__ import annotations

import pytest

from tests import postgres_worker_db
from tests.postgres_worker_db import URL_ENV, WORKER_ENV, use_worker_database, worker_database_url

URL = "postgresql+asyncpg://vea_ci:p%40ss@127.0.0.1:55432/vea_ci"


@pytest.fixture
def recreated(monkeypatch) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []

    async def record(url: str, worker_url: str) -> None:
        calls.append((url, worker_url))

    monkeypatch.setattr(postgres_worker_db, "_recreate_database", record)
    return calls


def test_worker_database_url_changes_only_the_database_name():
    """パスワードを伏せ字にせず、接続の引数も残す。"""
    assert worker_database_url(f"{URL}?ssl=disable", "gw3") == (
        "postgresql+asyncpg://vea_ci:p%40ss@127.0.0.1:55432/vea_ci_gw3?ssl=disable"
    )


def test_each_worker_gets_its_own_database(recreated):
    environments = [{URL_ENV: URL, WORKER_ENV: worker} for worker in ("gw0", "gw1")]
    for environ in environments:
        use_worker_database(environ)

    urls = [environ[URL_ENV] for environ in environments]
    assert [url.rpartition("/")[2] for url in urls] == ["vea_ci_gw0", "vea_ci_gw1"]
    assert recreated == [(URL, url) for url in urls]


@pytest.mark.parametrize(
    "environ",
    [{URL_ENV: URL}, {WORKER_ENV: "gw0"}, {URL_ENV: "", WORKER_ENV: "gw0"}],
    ids=["without_xdist", "without_url", "empty_url"],
)
def test_leaves_the_environment_alone(recreated, environ):
    before = dict(environ)
    use_worker_database(environ)
    assert environ == before
    assert recreated == []


def test_failure_does_not_fall_back_to_the_shared_database(monkeypatch):
    async def fail(url: str, worker_url: str) -> None:
        raise RuntimeError("cannot create")

    monkeypatch.setattr(postgres_worker_db, "_recreate_database", fail)
    with pytest.raises(RuntimeError, match="cannot create"):
        use_worker_database({URL_ENV: URL, WORKER_ENV: "gw0"})
