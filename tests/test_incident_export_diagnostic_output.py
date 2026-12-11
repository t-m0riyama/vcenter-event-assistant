"""インシデントの出力に、選んだときだけ診断の出力を入れる（Issue #578、計画書の PR H）。"""

from __future__ import annotations

import io
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from uuid import UUID
from zipfile import ZipFile

import pytest

from vcenter_event_assistant.db.models import IncidentDiagnosticRun
from vcenter_event_assistant.db.session import session_scope
from vcenter_event_assistant.services import incident_export

ROOT = "/api/incidents"
AT = datetime(2026, 11, 1, 5, 50, tzinfo=timezone.utc)
# 出力に入れてはならない値（コマンドライン・引数・接続先）。
SECRETS = ("hunter2", "PARAM-SECRET", "10.0.0.99", "diag-user")


def _files(content: bytes) -> dict[str, bytes]:
    with ZipFile(io.BytesIO(content)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _section(report: str, name: str) -> str:
    return report.split(f"## {name}\n", 1)[1].split("\n## ", 1)[0]


async def _create(client) -> str:
    response = await client.post(ROOT, json={"title": "ストレージ障害"})
    assert response.status_code == 201, response.text
    return response.json()["incident"]["id"]


async def _run(incident_id: str, minutes: int, **fields: object) -> int:
    """診断の実行を 1 件入れ、ID を返す。``minutes`` は開始の時刻のずれ（大きいほど新しい）。"""
    row = IncidentDiagnosticRun(**{
        "incident_id": UUID(incident_id), "command_kind": "builtin", "command_ref": "esxi.hostname",
        "command_title": "ホスト名", "command_line": "secret-command --password hunter2", "executed": True,
        "params": {"vmk": "PARAM-SECRET"}, "target_id": None, "product": "esxi", "host_name": "esx-01",
        "ssh_host": "10.0.0.99", "ssh_port": 22, "ssh_username": "diag-user", "status": "succeeded",
        "exit_status": 0, "error_code": None, "stdout": "STDOUT-TEXT", "stderr": "STDERR-TEXT",
        "stdout_truncated": False, "stderr_truncated": False, "elapsed_ms": 10,
        "started_at": AT + timedelta(minutes=minutes), "finished_at": AT + timedelta(minutes=minutes, seconds=5),
        "run_by": "診断した人",
        **fields,
    })
    async with session_scope() as session:
        session.add(row)
        await session.flush()
        return row.id


async def _export(client, incident_id: str, export_format: str, **params: str):
    response = await client.get(f"{ROOT}/{incident_id}/export", params={"format": export_format, **params})
    assert response.status_code == 200, response.text
    return response


async def test_default_and_false_leave_diagnostic_output_out(client):
    """既定（引数なし）と false では、今までどおり出力を入れない。"""
    incident_id = await _create(client)
    await _run(incident_id, 0)
    for params in ({}, {"include_diagnostic_output": "false"}):
        report = (await _export(client, incident_id, "md", **params)).text
        assert "STDOUT-TEXT" not in report
        assert "コマンドの出力、コマンドライン、接続先は入れていません。画面の診断の結果で確かめてください。" in report
        assert "### " not in report
        files = _files((await _export(client, incident_id, "zip", **params)).content)
        assert sorted(files) == ["alerts.csv", "events.csv", "incident.json", "logs.csv", "report.md"]
        assert "diagnostic_output" not in json.loads(files["incident.json"])
        for content in files.values():
            assert b"STDOUT-TEXT" not in content
            assert b"STDERR-TEXT" not in content


async def test_invalid_flag_is_rejected(viewer_client, client):
    incident_id = await _create(client)
    response = await viewer_client.get(
        f"{ROOT}/{incident_id}/export", params={"format": "md", "include_diagnostic_output": "maybe"},
    )
    assert response.status_code == 422


async def test_viewer_can_include_output_in_markdown_and_zip(client, viewer_client, caplog):
    incident_id = await _create(client)
    run_id = await _run(incident_id, 0)
    caplog.set_level(logging.DEBUG)

    report = (await _export(viewer_client, incident_id, "md", include_diagnostic_output="true")).text
    assert "診断の出力（IP・WWN・利用者名を含むことがあります）が入っています。" in report
    body = _section(report, "診断の実行")
    assert "コマンドライン、接続先は入れていません。" in body
    assert "コマンドの出力、" not in body
    assert "出力は、1 件ごとに標準出力と標準エラーの先頭 4 KiB までです。" in body
    # 表はこれまでどおり。表の後に実行ごとの小見出しを置く。
    assert "| 2026/11/01 05:50:00 +00:00 | ` ホスト名 ` | ` esx-01 ` | 成功 | 0 | - |" in body
    assert f"### 実行 ID {run_id}: 2026/11/01 05:50:00 +00:00 ` ホスト名 `（` esx-01 `）" in body
    assert "標準出力（11 バイト）\n\n```\nSTDOUT-TEXT\n```" in body
    assert "標準エラー（11 バイト）\n\n```\nSTDERR-TEXT\n```" in body
    for secret in SECRETS:
        assert secret not in report, secret

    archive = await _export(viewer_client, incident_id, "zip", include_diagnostic_output="true")
    files = _files(archive.content)
    assert files[f"diagnostics/{run_id}-stdout.txt"] == b"STDOUT-TEXT"
    assert files[f"diagnostics/{run_id}-stderr.txt"] == b"STDERR-TEXT"
    data = json.loads(files["incident.json"])
    # incident の中の診断の実行は、出力を選んでも今と同じ列だけ。
    assert set(data["incident"]["diagnostic_runs"][0]) == set(incident_export.DIAGNOSTIC_RUN_FIELDS)
    assert data["diagnostic_output"] == {
        "limit_bytes": 4 * 1024 * 1024,
        "runs": [{
            "id": run_id, "included": True, "stdout_bytes": 11, "stderr_bytes": 11,
            "stdout_truncated": False, "stderr_truncated": False,
        }],
    }
    for name, content in files.items():
        for secret in SECRETS:
            assert secret.encode() not in content, (name, secret)
    # 出力の本文は、ログに出さない。出したことは残す。
    assert "STDOUT-TEXT" not in caplog.text
    assert "diagnostic_output=included" in caplog.text


async def test_markdown_keeps_first_4_kib_and_points_to_zip(client):
    incident_id = await _create(client)
    # 「あ」は 3 バイト。4,096 バイトに収まるのは 1,365 文字。
    run_id = await _run(incident_id, 0, stdout="あ" * 2000 + "末尾", stderr="e" * 4096)
    report = (await _export(client, incident_id, "md", include_diagnostic_output="true")).text
    assert "標準出力（6006 バイト）\n\n```\n" + "あ" * 1365 + "\n```" in report
    assert f"先頭 4 KiB。全文は ZIP で出力したときの diagnostics/{run_id}-stdout.txt にあります。" in report
    assert "末尾" not in report
    # ちょうど 4 KiB は切らない。
    assert "標準エラー（4096 バイト）\n\n```\n" + "e" * 4096 + "\n```" in report
    assert f"diagnostics/{run_id}-stderr.txt" not in report

    files = _files((await _export(client, incident_id, "zip", include_diagnostic_output="true")).content)
    assert f"先頭 4 KiB。全文は ZIP の diagnostics/{run_id}-stdout.txt にあります。" in files["report.md"].decode()
    assert files[f"diagnostics/{run_id}-stdout.txt"].decode() == "あ" * 2000 + "末尾"


async def test_output_cut_when_saved_is_not_called_full_text(client):
    incident_id = await _create(client)
    run_id = await _run(incident_id, 0, stdout="o" * 5000, stdout_truncated=True, stderr="x", stderr_truncated=True)
    report = (await _export(client, incident_id, "zip", include_diagnostic_output="true")).content
    text = _files(report)["report.md"].decode()
    assert f"先頭 4 KiB。保存した分は ZIP の diagnostics/{run_id}-stdout.txt にあります。" in text
    # 保存の上限は受け取ったバイト数に当てる。読めない UTF-8 を置き換えると、保存した文字列は少し超えうる。
    assert "保存のときに、受け取った出力の先頭 64 KiB だけを残したため、それより後の出力は残っていません。" in text
    assert "保存のときに、受け取った出力の先頭 16 KiB だけを残したため、それより後の出力は残っていません。" in text
    assert "全文" not in _section(text, "診断の実行").split("### ", 1)[1]


async def test_empty_output_is_stated_as_bytes_not_as_no_problem(client):
    incident_id = await _create(client)
    await _run(
        incident_id, 0, status="error", exit_status=None, error_code="auth_failed", executed=False,
        stdout="", stderr="",
    )
    report = (await _export(client, incident_id, "md", include_diagnostic_output="true")).text
    body = _section(report, "診断の実行").split("### ", 1)[1]
    assert "コマンドを実行する前に終わりました。" in body
    assert body.count("記録された出力は 0 バイトです。") == 2
    for phrase in ("異常なし", "問題なし", "何も無", "なし"):
        assert phrase not in body, phrase
    files = _files((await _export(client, incident_id, "zip", include_diagnostic_output="true")).content)
    assert [name for name in files if name.startswith("diagnostics/")] == []
    # 作らないファイルを、実行ごとの案内で指さない。
    assert ".txt" not in files["report.md"].decode()


async def test_total_limit_takes_newest_runs_that_fit(client, monkeypatch):
    """合計の上限は新しい順に当て、入らない実行を飛ばして、収まる古い実行は入れる。"""
    assert incident_export.DIAGNOSTIC_OUTPUT_LIMIT == 4 * 1024 * 1024
    monkeypatch.setattr(incident_export, "DIAGNOSTIC_OUTPUT_LIMIT", 20)
    incident_id = await _create(client)
    oldest = await _run(incident_id, 0, stdout="c" * 3, stderr="cc")  # 5 バイト
    middle = await _run(incident_id, 1, stdout="b" * 10, stderr="")  # 10 バイト。新しい方と合わせて 25 で超える
    newest = await _run(incident_id, 2, stdout="a" * 10, stderr="a" * 5)  # 15 バイト
    # ちょうど上限（15 + 5 = 20）は入れる。

    report = (await _export(client, incident_id, "md", include_diagnostic_output="true")).text
    body = _section(report, "診断の実行")
    assert "出力の合計の上限（4 MiB）のため、1 件の実行の出力を入れていません。新しい実行から順に、収まるものを入れています。" in body
    headings = re.findall(r"^### 実行 ID (\d+):", body, re.M)
    assert headings == [str(oldest), str(middle), str(newest)]
    middle_body = body.split(f"### 実行 ID {middle}:", 1)[1].split("### ", 1)[0]
    assert "出力の合計の上限のため、この実行の出力は入れていません。画面の診断の結果で確かめてください。" in middle_body
    assert "b" * 10 not in report
    assert "a" * 10 in report
    assert "ccc" in report

    files = _files((await _export(client, incident_id, "zip", include_diagnostic_output="true")).content)
    assert sorted(name for name in files if name.startswith("diagnostics/")) == sorted([
        f"diagnostics/{oldest}-stdout.txt", f"diagnostics/{oldest}-stderr.txt",
        f"diagnostics/{newest}-stdout.txt", f"diagnostics/{newest}-stderr.txt",
    ])
    manifest = json.loads(files["incident.json"])["diagnostic_output"]
    assert manifest["limit_bytes"] == 20
    assert [(run["id"], run["included"]) for run in manifest["runs"]] == [
        (oldest, True), (middle, False), (newest, True),
    ]


@pytest.mark.parametrize("export_format", ["md", "zip"])
async def test_no_runs_with_flag_keeps_none(client, export_format):
    incident_id = await _create(client)
    response = await _export(client, incident_id, export_format, include_diagnostic_output="true")
    report = response.text if export_format == "md" else _files(response.content)["report.md"].decode()
    assert _section(report, "診断の実行").strip() == "なし"


INCLUDED_NOTICE = "診断の出力（IP・WWN・利用者名を含むことがあります）が入っています。"


async def test_notice_does_not_claim_output_when_none_fits(client, monkeypatch):
    """入れた出力が 1 件も無いときは「入っています」と書かず、無いことと理由の場所を書く（「異常なし」と読ませない）。"""
    monkeypatch.setattr(incident_export, "DIAGNOSTIC_OUTPUT_LIMIT", 3)
    incident_id = await _create(client)
    await _run(incident_id, 0, stdout="a" * 10, stderr="")
    for export_format in ("md", "zip"):
        response = await _export(client, incident_id, export_format, include_diagnostic_output="true")
        report = response.text if export_format == "md" else _files(response.content)["report.md"].decode()
        head = report.split("\n## ", 1)[0]
        assert INCLUDED_NOTICE not in report
        assert "診断の出力を含める指定で出力しましたが、入れた出力はありません（理由は「診断の実行」の節にあります）。" in head
        assert "異常" not in head


async def test_notice_without_runs_says_there_is_no_run(client):
    incident_id = await _create(client)
    report = (await _export(client, incident_id, "md", include_diagnostic_output="true")).text
    head = report.split("\n## ", 1)[0]
    assert INCLUDED_NOTICE not in report
    assert "診断の出力を含める指定で出力しましたが、診断の実行が無いため、入れた出力はありません。" in head


async def test_notice_is_kept_when_some_output_is_included(client, monkeypatch):
    monkeypatch.setattr(incident_export, "DIAGNOSTIC_OUTPUT_LIMIT", 5)
    incident_id = await _create(client)
    await _run(incident_id, 0, stdout="ok", stderr="")
    await _run(incident_id, 1, stdout="b" * 10, stderr="")
    report = (await _export(client, incident_id, "md", include_diagnostic_output="true")).text
    assert INCLUDED_NOTICE in report.split("\n## ", 1)[0]
    assert "入れた出力はありません" not in report
