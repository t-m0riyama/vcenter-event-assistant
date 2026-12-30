"""集める種類の選択（Issue #569 の PR A2）。収集のコマンドは、偽の接続から手元のシェルで動かす。"""

import asyncio
from contextlib import asynccontextmanager
import copy
from io import BytesIO
import json
import logging
import os
from pathlib import Path
import tomllib
from types import SimpleNamespace
from uuid import UUID

import asyncssh
import pytest

import vea_remote_log_collector as module
from vea_remote_log_collector import RemoteLogCollector
from vea_remote_log_collector.config import sources_from_config
from vea_remote_log_collector.transport import SSHReader

VCENTER = "00000000-0000-0000-0000-000000000001"
BOTH = {"collect_vobd": True, "collect_fdm": True}
BASE_KINDS = ("vmkernel", "hostd", "vpxa")
MISSING = "optional log file is missing"
LEGACY = Path(__file__).parent / "fixtures" / "cursor_0_3.json"


def line(name, minute=0, *, size=0):
    """位置のテストに使う、中身に依らない 1 行。"""
    return f"2026-12-01T01:{minute:02}:00Z info {name}{'x' * size}\n".encode()


class Output(BytesIO):
    async def read(self, size):
        return super().read(size)


class Host:
    """1 台のログの置き場所。/var の下のパスを、自分のフォルダに読み替える。"""

    def __init__(self, root, environment):
        self.root = root
        self.environment = environment
        self.clock = 1_796_000_000
        self.unreadable = set()

    def path(self, name):
        folder = "var/log/vmware/vpxd" if name.startswith("vpxd") else "var/run/log"
        path = self.root / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def append(self, name, *lines):
        with self.path(name).open("ab") as log:
            log.write(b"".join(lines))
        self.clock += 1
        os.utime(self.path(name), (self.clock, self.clock))

    def rotate(self, kind):
        self.path(f"{kind}.log").rename(self.path(f"{kind}.0"))

    def remove(self, *names):
        for name in names:
            self.path(name).unlink()

    async def create_process(self, command, **_):
        if any(command.startswith(f"test -r /var/run/log/{kind}.log") for kind in self.unreadable):
            command = "exit 1"
        # vCenter では PATH を固定するので、手元の stat の読み替えを残す。
        command = command.replace("export PATH=", "export PATH=$PATH:")
        prefix = f"{self.root}/var/"
        child = await asyncio.create_subprocess_shell(
            command.replace("/var/", prefix), env=self.environment,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await child.communicate()

        async def wait_closed():
            pass

        return SimpleNamespace(
            stdout=Output(stdout.replace(prefix.encode(), b"/var/")), stderr=Output(stderr),
            exit_status=child.returncode, exit_signal=None, wait_closed=wait_closed,
        )

    def abort(self):
        pass


class Collection:
    """同じ vCenter の接続先を、位置を引き継ぎながら繰り返し集める。"""

    def __init__(self, tmp_path, environment):
        self.tmp_path = tmp_path
        self.environment = environment
        self.hosts = {}
        self.config = {"sources": []}
        self.cursor = None

    def add(self, name="esxi-1", *, product="esxi", kinds=BASE_KINDS, **options):
        for file in ("id", "known_hosts"):
            (self.tmp_path / file).touch()
        host = self.hosts[name] = Host(self.tmp_path / name, self.environment)
        for kind in kinds:
            host.append(f"{kind}.log", line("a"), line("b", 1))
        self.config["sources"].append({
            "id": name, "vcenter_id": VCENTER, "product": product, "host": f"{name}.example.net", "username": "reader",
            "private_key_file": str(self.tmp_path / "id"), "known_hosts_file": str(self.tmp_path / "known_hosts"),
            **options,
        })
        return host

    def select(self, **options):
        for source in self.config["sources"]:
            source.update(options)

    @property
    def context(self):
        return SimpleNamespace(
            mock_mode=False, config=copy.deepcopy(self.config), target=SimpleNamespace(id=UUID(VCENTER)),
            previous_cursor=json.dumps(self.cursor) if self.cursor else None,
        )

    async def run(self):
        batch = await RemoteLogCollector().collect(self.context)
        self.cursor = json.loads(batch.next_cursor)
        return batch

    async def collect(self):
        return [(row.log_kind, row.message.split()[2]) for row in (await self.run()).logs]

    async def setup(self, action="test_connection"):
        return await RemoteLogCollector().setup(self.context, action)


@pytest.fixture
def collection(tmp_path, shell_env, monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    collection = Collection(tmp_path, shell_env)

    @asynccontextmanager
    async def open_local(source):
        yield SSHReader(collection.hosts[source.id], source)

    monkeypatch.setattr(module, "open_reader", open_local)
    return collection


# --- 選び方 ---------------------------------------------------------------------------------------


def test_package_and_manifest_versions_match():
    project = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert RemoteLogCollector.manifest.version == project["version"]


@pytest.mark.parametrize(("product", "options", "kinds"), [
    ("esxi", {}, BASE_KINDS),
    ("esxi", {"collect_vobd": False, "collect_fdm": True}, (*BASE_KINDS, "fdm")),
    ("esxi", BOTH, (*BASE_KINDS, "vobd", "fdm")),
    ("vcenter", BOTH, ("vpxd",)),
], ids=["not-specified", "fdm-only", "both", "ignored-for-vcenter"])
def test_options_decide_the_kinds(collection, product, options, kinds):
    collection.add(product=product, **options)
    [source] = sources_from_config(collection.config)
    assert source.kinds == kinds


@pytest.mark.parametrize("name", list(BOTH))
@pytest.mark.parametrize("value", ["false", "true", 1, None], ids=["text-false", "text-true", "number", "null"])
def test_option_must_be_a_boolean(collection, name, value):
    """TOML の設定は書式の検証を通らないので、読むところで誤りにする。"""
    collection.add(**{name: value})
    with pytest.raises(ValueError, match=name):
        sources_from_config(collection.config)


def test_option_is_checked_even_where_it_is_ignored(collection):
    collection.add(product="vcenter", collect_vobd="false")
    with pytest.raises(ValueError, match="collect_vobd"):
        sources_from_config(collection.config)


async def test_only_selected_kinds_are_read_and_share_the_budgets(collection, monkeypatch):
    collection.add("esxi-1", kinds=(*BASE_KINDS, "vobd", "fdm"), **BOTH)
    collection.add("esxi-2", kinds=(*BASE_KINDS, "vobd", "fdm"))
    collection.add("vcenter", product="vcenter", kinds=["vpxd"], **BOTH)
    shares = {}
    read = RemoteLogCollector._stream

    async def recorded(self, reader, source, kind, previous, allowance, now, wire):
        shares[source.id, kind] = (allowance, wire)
        return await read(self, reader, source, kind, previous, allowance, now, wire)

    monkeypatch.setattr(RemoteLogCollector, "_stream", recorded)
    batch = await collection.run()
    selected = [("esxi-1", kind) for kind in (*BASE_KINDS, "vobd", "fdm")]
    selected += [("esxi-2", kind) for kind in BASE_KINDS] + [("vcenter", "vpxd")]
    assert sorted(shares) == sorted(selected)
    assert set(shares.values()) == {(module.MAX_READ_BYTES // 9, (module.MAX_BATCH_BYTES - 1024 * 1024) // 9)}
    assert sorted((row.source_id, row.log_kind) for row in batch.logs) == sorted(selected)


async def test_cursor_of_version_0_3_continues_without_changes(collection, monkeypatch):
    """0.3.0 のコード（24182f77）が作った位置から続け、同じコードが返した行と位置に一致する。"""
    saved = json.loads(LEGACY.read_text(encoding="utf-8"))
    collection.add("esxi-1", kinds=())
    collection.add("vcenter", product="vcenter", kinds=())
    esxi, vcenter = collection.hosts["esxi-1"], collection.hosts["vcenter"]
    prepare_legacy_files(esxi, vcenter)

    def with_identities(value):
        """見本の inode は、ファイルの名前（回した後も、作ったときの名前）で書いてある。"""
        for files in (stream["files"] for stream in value["streams"].values()):
            for file in files:
                file["identity"] = identities[file["identity"]]
        return value

    identities = file_identities(esxi, vcenter)
    collection.cursor = with_identities(saved["cursor"])
    append_legacy_files(esxi, vcenter)
    identities["new vmkernel.log"] = file_identities(esxi, vcenter)["vmkernel.log"]
    monkeypatch.setattr(module, "uuid4", lambda: SimpleNamespace(hex="new-generation"))
    batch = await collection.run()
    rows = [[r.source_id, r.log_kind, r.file_generation, r.byte_offset, r.message, r.severity] for r in batch.logs]
    assert rows == saved["next_rows"]
    assert collection.cursor == with_identities(saved["next_cursor"])


def prepare_legacy_files(esxi, vcenter):
    esxi.append("vmkernel.1", line("archived"))
    for kind in BASE_KINDS:
        esxi.append(f"{kind}.log", line("a"), line("b", 1))
    vcenter.append("vpxd.log", line("a"), line("b", 1))


def append_legacy_files(esxi, vcenter):
    esxi.append("vmkernel.log", line("c", 2))
    esxi.rotate("vmkernel")
    esxi.append("vmkernel.log", line("d", 3), line("e", 4))
    esxi.append("hostd.log", line("c", 2))
    vcenter.append("vpxd.log", line("c", 2))


def file_identities(*hosts):
    paths = [path for host in hosts for path in host.root.rglob("*") if path.is_file()]
    return {path.name: f"{path.stat().st_dev}:{path.stat().st_ino}" for path in paths}


# --- ファイルが無いとき -----------------------------------------------------------------------------


async def test_missing_optional_file_does_not_stop_the_other_kinds(collection, monkeypatch, caplog):
    monkeypatch.setattr(module, "BOOTSTRAP_BYTES", len(line("f") * 2))
    host = collection.add(**BOTH, kinds=(*BASE_KINDS, "vobd"))
    assert await collection.collect() == [(kind, "a") for kind in (*BASE_KINDS, "vobd")]
    assert collection.cursor["absent"] == ["esxi-1:fdm"]
    assert "esxi-1:fdm" not in collection.cursor["streams"]
    host.append("vmkernel.log", line("c", 2))
    # vobd は、変わっていないファイルの最後の 1 件を確定する（A1）。
    assert await collection.collect() == [("vmkernel", "b"), ("vobd", "b")]
    assert caplog.text.count(MISSING) == 1

    # 現れたら末尾から始め、ローテーション済みのファイルは読まない。
    host.append("fdm.0", line("archived"))
    host.append("fdm.log", line("old"), line("old", 1), line("f", 2), line("g", 3))
    assert await collection.collect() == [("fdm", "f")]
    assert "absent" not in collection.cursor
    assert caplog.text.count(MISSING) == 1


async def test_missing_file_is_reported_again_after_it_came_back(collection, caplog):
    host = collection.add(kinds=(*BASE_KINDS, "fdm"), collect_fdm=True)
    await collection.run()
    position = collection.cursor["streams"]["esxi-1:fdm"]
    host.remove("fdm.log")
    for _ in range(2):
        await collection.run()
        assert collection.cursor["streams"]["esxi-1:fdm"] == position
    assert caplog.text.count(MISSING) == 1
    host.append("fdm.log", line("c", 2))
    await collection.run()
    host.remove("fdm.log")
    await collection.run()
    assert caplog.text.count(MISSING) == 2


@pytest.mark.parametrize("change", ["deselect-kind", "remove-source"])
async def test_mark_of_a_missing_file_is_removed_with_its_selection(collection, caplog, change):
    collection.add(collect_fdm=True)
    await collection.run()
    assert collection.cursor["absent"] == ["esxi-1:fdm"]
    sources = collection.config["sources"]
    if change == "deselect-kind":
        collection.select(collect_fdm=False)
    else:
        collection.config["sources"] = []
    await collection.run()
    assert "absent" not in collection.cursor
    assert set(collection.cursor["streams"]) == {f"esxi-1:{kind}" for kind in BASE_KINDS}
    collection.config["sources"] = sources
    collection.select(collect_fdm=True)
    await collection.run()
    assert caplog.text.count(MISSING) == 2


async def test_rotated_files_alone_are_treated_as_a_switch_in_progress(collection, caplog):
    host = collection.add(kinds=(*BASE_KINDS, "fdm"), collect_fdm=True)
    await collection.run()
    position = collection.cursor["streams"]["esxi-1:fdm"]
    host.rotate("fdm")
    assert await collection.collect() == []
    assert "absent" not in collection.cursor
    assert collection.cursor["streams"]["esxi-1:fdm"] == position
    host.append("fdm.log", line("c", 2), line("d", 3))
    assert await collection.collect() == [("fdm", "b"), ("fdm", "c")]
    assert not caplog.records


async def test_rotated_files_do_not_reset_the_report_of_a_missing_file(collection, caplog):
    host = collection.add(collect_fdm=True)
    await collection.run()
    host.append("fdm.0", line("archived"))
    await collection.run()
    assert collection.cursor["absent"] == ["esxi-1:fdm"]
    host.remove("fdm.0")
    await collection.run()
    assert caplog.text.count(MISSING) == 1


@pytest.mark.parametrize("cursor", [
    None, "not json", "[]", '{"version": 2, "streams": {}, "absent": ["a:fdm"]}', '{"version": 1, "streams": {}}',
], ids=["none", "broken", "not-an-object", "other-version", "nothing-reported"])
async def test_cursor_is_returned_as_it_is_without_sources(collection, cursor):
    context = collection.context
    context.previous_cursor = cursor
    batch = await RemoteLogCollector().collect(context)
    assert (batch.logs, batch.next_cursor) == ((), cursor)


async def test_missing_existing_kind_still_fails(collection):
    collection.add(kinds=("hostd", "vpxa"), **BOTH)
    with pytest.raises(FileNotFoundError) as error:
        await collection.run()
    # 型の名前は、収集の履歴に残る。
    assert type(error.value) is FileNotFoundError


async def test_unreadable_optional_file_still_fails(collection):
    host = collection.add(kinds=(*BASE_KINDS, "fdm"), collect_fdm=True)
    host.unreadable.add("fdm")
    with pytest.raises(asyncssh.ProcessError):
        await collection.run()


async def test_kind_selected_again_continues_without_duplicates(collection):
    host = collection.add(kinds=(*BASE_KINDS, "fdm"), collect_fdm=True)
    rows = list((await collection.run()).logs)
    collection.select(collect_fdm=False)
    host.append("fdm.log", line("c", 2))
    rows += (await collection.run()).logs
    host.rotate("fdm")
    host.append("fdm.log", line("d", 3), line("e", 4))
    collection.select(collect_fdm=True)
    rows += (await collection.run()).logs
    rows += (await collection.run()).logs
    fdm = [row for row in rows if row.log_kind == "fdm"]
    assert [row.message.split()[2] for row in fdm] == ["a", "b", "c", "d"]
    assert len({(row.file_generation, row.byte_offset) for row in fdm}) == 4


# --- 接続テストと試し読み ---------------------------------------------------------------------------


@pytest.mark.parametrize("rotated", [False, True], ids=["no-file", "rotated-files-only"])
async def test_connection_test_warns_about_a_missing_optional_file(collection, rotated):
    host = collection.add(**BOTH)
    if rotated:
        host.append("fdm.0", line("a"))
    result = await collection.setup()
    assert result.checks and all(check.ok for check in result.checks)
    assert len(result.warnings) == 2
    vobd, fdm = result.warnings
    assert "vobd.log がありません" in vobd and "HA" not in vobd
    assert "esxi-1.example.net" in fdm and "HA が無効のホスト" in fdm


@pytest.mark.parametrize("kind", ["vmkernel", "fdm"])
async def test_connection_test_fails_for_an_unreadable_file(collection, kind):
    host = collection.add(kinds=(*BASE_KINDS, "vobd", "fdm"), **BOTH)
    host.unreadable.add(kind)
    result = await collection.setup()
    assert [check.ok for check in result.checks][-1] is False
    assert kind in result.checks[-1].message


async def test_connection_test_fails_without_an_existing_kind(collection):
    collection.add(kinds=("hostd", "vpxa"))
    result = await collection.setup()
    assert not result.checks[-1].ok


async def test_preview_shows_every_selected_kind(collection):
    host = collection.add(kinds=("hostd", "vpxa", "vobd", "fdm"), **BOTH)
    host.append("vmkernel.log", *(line(f"m{i}", i) for i in range(40)))
    result = await collection.setup("preview")
    kinds = [sample["log_kind"] for sample in result.samples]
    # 行の少ない種類の残りは、行の多い種類に回す。
    assert kinds == ["vmkernel"] * 12 + ["hostd"] * 2 + ["vpxa"] * 2 + ["vobd"] * 2 + ["fdm"] * 2
    assert result.samples[0]["message"].endswith("m0")
    assert not result.warnings


async def test_preview_names_the_kinds_beyond_the_limit(collection):
    for number in range(5):
        collection.add(f"esxi-{number}", kinds=(*BASE_KINDS, "vobd", "fdm"), **BOTH)
    result = await collection.setup("preview")
    assert len(result.samples) == 20
    assert len({(sample["host"], sample["log_kind"]) for sample in result.samples}) == 20
    [warning] = result.warnings
    for kind in (*BASE_KINDS, "vobd", "fdm"):
        assert f"esxi-4.example.net / {kind}" in warning
    assert "esxi-3" not in warning
    assert not (await collection.setup()).warnings


# --- 読み残しの印 -----------------------------------------------------------------------------------


async def test_run_that_reads_everything_is_not_marked(collection):
    """現行のファイルの最後の 1 件は、割り当てが余っていても保留する。読み残しではない。"""
    host = collection.add()
    assert (await collection.run()).truncated is False
    host.append("hostd.log", line("c", 2))
    assert (await collection.run()).truncated is False
    assert (await collection.run()).truncated is False


@pytest.mark.parametrize("limit", ["read", "response"])
async def test_run_that_leaves_lines_unread_is_marked(collection, monkeypatch, limit):
    host = collection.add()
    await collection.run()
    host.append("hostd.log", *(line(f"m{i}", i, size=400) for i in range(10)))
    if limit == "read":
        monkeypatch.setattr(module, "MAX_READ_BYTES", 3 * 2000)
    else:
        monkeypatch.setattr(module, "MAX_BATCH_BYTES", 1024 * 1024 + 3 * 2000)
    marks, messages = [], []
    for _ in range(6):
        batch = await collection.run()
        marks.append(batch.truncated)
        messages += [row.message.split()[2].rstrip("x") for row in batch.logs]
    assert messages == ["b", *(f"m{i}" for i in range(9))]
    assert marks[0] is True and marks[-1] is False
    assert marks == sorted(marks, reverse=True)


async def test_file_skipped_after_the_budget_ran_out_is_marked(collection, monkeypatch):
    host = collection.add()
    await collection.run()
    host.append("hostd.log", line("c", 2))
    host.rotate("hostd")
    host.append("hostd.log", line("d", 3), line("e", 4))
    # ローテーション済みのファイルの残りをちょうど読み切ると、現行のファイルを読む分が無い。
    monkeypatch.setattr(module, "MAX_READ_BYTES", 3 * len(line("b") + line("c")))
    batch = await collection.run()
    assert [row.message.split()[2] for row in batch.logs] == ["b", "c"]
    assert batch.truncated is True
    assert await collection.collect() == [("hostd", "d")]
