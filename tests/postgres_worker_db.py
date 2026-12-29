"""並列（xdist）で流すとき、作業プロセスごとに PostgreSQL の DB を分ける。

共有の ``public`` スキーマを作り直すテストがあり、1 つの DB に並列で流すと消し合うため。
"""

from __future__ import annotations

import asyncio
from collections.abc import MutableMapping

from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import create_async_engine

URL_ENV = "VEA_TEST_POSTGRES_URL"
WORKER_ENV = "PYTEST_XDIST_WORKER"
# PostgreSQL の識別子の上限。超えた分は黙って切られ、作業プロセスごとの名前が同じになりうる。
MAX_NAME_BYTES = 63


def worker_database_url(url: str, worker: str) -> str:
    """元の DB の名前に作業プロセスの名前を付けた URL を返す（``vea_ci`` と ``gw0`` なら ``vea_ci_gw0``）。"""
    parsed = make_url(url)
    name = f"{parsed.database}_{worker}"
    if len(name.encode()) > MAX_NAME_BYTES:
        raise ValueError(f"DB の名前 {name} が {MAX_NAME_BYTES} バイトを超えています。元の DB の名前を短くしてください")
    return parsed.set(database=name).render_as_string(hide_password=False)


async def _recreate_database(url: str, worker_url: str) -> None:
    # CREATE DATABASE と DROP DATABASE はトランザクションの中で流せない。
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT")
    name = engine.dialect.identifier_preparer.quote_identifier(str(make_url(worker_url).database))
    try:
        async with engine.connect() as connection:
            await connection.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
            await connection.execute(text(f"CREATE DATABASE {name}"))
    finally:
        await engine.dispose()


def use_worker_database(environ: MutableMapping[str, str]) -> None:
    """xdist の作業プロセスなら、専用の DB を作り直して URL を差し替える。xdist なしでは何もしない。

    作れなければ例外で止める（共有の DB のまま並列で流さない）。
    """
    url, worker = environ.get(URL_ENV), environ.get(WORKER_ENV)
    if not url or not worker:
        return
    worker_url = worker_database_url(url, worker)
    asyncio.run(_recreate_database(url, worker_url))
    environ[URL_ENV] = worker_url
