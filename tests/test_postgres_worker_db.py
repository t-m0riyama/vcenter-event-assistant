"""並列（xdist）の作業プロセスごとに PostgreSQL の DB を分ける処理のテスト。

``test_postgres_`` で始まるテストは ``VEA_TEST_POSTGRES_URL`` の DB につなぎ、無ければ skip する。CI の
``data-postgres`` が並列で流すので、``conftest.py`` の呼び出しが抜けるとそこで落ちる。
"""

from __future__ import annotations

import os
import re
from uuid import uuid4

import pytest
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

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


@pytest.mark.parametrize("base", ["d" * 60, "記" * 20], ids=["ascii", "multibyte"])
def test_rejects_a_name_postgres_would_truncate(base):
    """63 バイトまでは使え、超えると止める（切られると作業プロセスごとに分かれない）。"""
    url = f"postgresql+asyncpg://u:p@127.0.0.1/{base}"
    assert make_url(worker_database_url(url, "g0")).database == f"{base}_g0"
    with pytest.raises(ValueError, match="63 バイト"):
        worker_database_url(url, "gw0")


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


@pytest.fixture
def postgres_url() -> str:
    url = os.environ.get(URL_ENV)
    if not url:
        pytest.skip(f"{URL_ENV} must point to a dedicated test DB")
    return url


async def test_postgres_tests_connect_to_the_database_of_this_worker(postgres_url):
    engine = create_async_engine(postgres_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            name = await connection.scalar(text("SELECT current_database()"))
    finally:
        await engine.dispose()
    if worker := os.environ.get(WORKER_ENV):
        assert name.endswith(f"_{worker}")
    else:
        assert re.search(r"_gw\d+$", name) is None


async def test_postgres_recreates_a_database_that_is_still_in_use(postgres_url):
    """前の実行の表を残さず、接続が残っていても作り直す。"""
    target = worker_database_url(postgres_url, f"recreate_{uuid4().hex[:8]}")
    engine = create_async_engine(target, poolclass=NullPool)
    table = text("SELECT to_regclass('leftover') IS NOT NULL")
    try:
        await postgres_worker_db._recreate_database(postgres_url, target)
        held = await engine.connect()
        try:
            await held.execute(text("CREATE TABLE leftover (id int)"))
            await held.commit()
            assert await held.scalar(table) is True
            await postgres_worker_db._recreate_database(postgres_url, target)
        finally:
            await held.invalidate()  # 作り直しで切られた接続なので、戻さずに捨てる。
        async with engine.connect() as connection:
            assert await connection.scalar(table) is False
    finally:
        await engine.dispose()
        admin = create_async_engine(postgres_url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
        async with admin.connect() as connection:
            await connection.execute(text(f'DROP DATABASE IF EXISTS "{make_url(target).database}" WITH (FORCE)'))
        await admin.dispose()
