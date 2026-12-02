"""ソケットを開く統合テストに needs_loopback が付いていることを確かめる。"""

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SERVER_CALLS = {
    "start_server", "create_server", "start_tcp_server", "create_tcp_listener",
    "HTTPServer", "ThreadingHTTPServer", "TCPServer", "bind", "listen",
}
NON_SOCKET_CALLS = {
    "event.listen",  # SQLAlchemy のイベント購読
    "sql_event.listen",
}
NON_SOCKET_SITES = {
    ("tests/test_auth_directory.py", "connect", "conn.bind"),  # ldap3 の MOCK_SYNC 認証
}
LOOPBACK_ADDRESS = re.compile(r"(?:127\.0\.0\.1|localhost|\[::1\]):0")
FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)


def _marked(expressions):
    return any(
        isinstance(node, ast.Attribute) and ast.unparse(node) == "pytest.mark.needs_loopback"
        for expression in expressions
        for node in ast.walk(expression)
    )


def _mark_values(body):
    return [
        statement.value
        for statement in body
        if isinstance(statement, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "pytestmark" for target in statement.targets)
    ]


def _listener(node, path, owner):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return LOOPBACK_ADDRESS.fullmatch(node.value) is not None
    if not isinstance(node, ast.Call):
        return False
    name = ast.unparse(node.func)
    return (
        name.rsplit(".", 1)[-1] in SERVER_CALLS
        and name not in NON_SOCKET_CALLS
        and (path, owner, name) not in NON_SOCKET_SITES
    )


def unmarked_listeners(source: str, path: str) -> list[str]:
    module = ast.parse(source, filename=path)
    if _marked(_mark_values(module.body)):
        return []

    functions = [node for node in ast.walk(module) if isinstance(node, FUNCTION)]
    marked_class_tests = {
        id(method)
        for node in ast.walk(module)
        if isinstance(node, ast.ClassDef) and _marked([*node.decorator_list, *_mark_values(node.body)])
        for method in node.body if isinstance(method, FUNCTION)
    }
    names_needing_loopback = {
        func.name for func in functions
        if any(_listener(node, path, func.name) for node in ast.walk(func))
    }

    # 待ち受けを作るヘルパーの呼び出しと、フィクスチャを使うテストにもマーカーが必要。
    references = [
        (func.name, {
            node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else node.arg
            for node in ast.walk(func)
            if isinstance(node, (ast.Name, ast.Attribute, ast.arg))
        })
        for func in functions
    ]
    while linked := {
        name for name, used in references
        if name not in names_needing_loopback and used & names_needing_loopback
    }:
        names_needing_loopback.update(linked)

    return [
        f"{path}:{func.lineno}: {func.name}"
        for func in functions
        if func.name.startswith("test_") and func.name in names_needing_loopback
        and id(func) not in marked_class_tests and not _marked(func.decorator_list)
    ]


def test_loopback_listeners_are_marked():
    paths = {
        path
        for directory in ("tests", "packages/*/tests")
        for pattern in ("test_*.py", "*_test.py")
        for path in ROOT.glob(f"{directory}/**/{pattern}")
    }
    missing = [
        test for path in sorted(paths)
        for test in unmarked_listeners(path.read_text(encoding="utf-8"), str(path.relative_to(ROOT)))
    ]
    assert not missing, "needs_loopback が必要です\n" + "\n".join(missing)


@pytest.mark.parametrize("call", [
    'await asyncio.start_server(handler, "127.0.0.1", 0)',
    'await asyncssh.listen("127.0.0.1", 0)',
    'await loop.create_server(factory, "127.0.0.1", 0)',
    'run(["sim", "-l", "127.0.0.1:0"])',
    'sock.bind(("127.0.0.1", 0))',
    'sock.listen()',
])
def test_scan_finds_unmarked_test_using_listener_fixture(call):
    source = f"async def listener():\n    {call}\n\nasync def test_server(listener):\n    pass\n"
    assert unmarked_listeners(source, "tests/test_sample.py") == ["tests/test_sample.py:4: test_server"]
    assert unmarked_listeners("pytestmark = pytest.mark.needs_loopback\n" + source, "sample") == []
    marked = source.replace("async def test_server", "@pytest.mark.needs_loopback\nasync def test_server")
    assert unmarked_listeners(marked, "sample") == []
