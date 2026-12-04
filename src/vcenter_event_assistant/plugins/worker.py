"""Out-of-process host for external collector plugins.

``python -m vcenter_event_assistant.plugins.worker`` で起動し、stdin から JSON Lines の
要求を読み、stdout へ JSON Lines の応答を書く。stdout はプロトコル専用であり、
プラグインが ``print`` した出力が混ざらないよう、起動直後に ``sys.stdout`` を差し替える。

このモジュールは本アプリのコードであってプラグインではない。vCenter への接続は
ここで確立し、プラグインへは ``open_vcenter_connection`` ファクトリだけを渡すため、
``packages/plugin-api`` の公開契約は変更せずに済む。

セキュリティ上の注意: 同一ワーカー内のプラグインは、渡された接続情報へ到達しうる。
プロセス分離が提供するのはクラッシュ・ハング・依存衝突からの隔離であり、
悪意あるコードに対する完全なサンドボックスではない。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import signal
import sys
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from importlib.metadata import entry_points, distributions
from typing import Any

from vcenter_event_assistant_plugin_api.validation import (
    BatchValidationError as _BatchValidationError,
)
from vcenter_event_assistant.collectors.connection import VCENTER_HTTPS_REQUIRED, VCenterProtocolPolicyError
from vcenter_event_assistant_plugin_api.validation import (
    ManifestValidationError as _ManifestValidationError,
)

from vcenter_event_assistant.plugins.request_files import (
    materialize_request_files,
    replace_ssh_paths,
)

ENTRY_POINT_GROUP = "vcenter_event_assistant.collectors"

logger = logging.getLogger(__name__)


class EntryPointNotFound(LookupError):
    """要求された entry point がこのワーカーから見えない。

    ``LookupError`` そのものを allow-list に載せると ``KeyError`` まで通ってしまう
    （``KeyError`` のメッセージは見つからなかったキー自身なので、プラグインが秘密の値で
    辞書を引いていると、その値が親へ渡ってしまう）。通してよいのはワーカー自身が
    組み立てたこのメッセージだけなので、専用の型にしている。
    """


#: 例外メッセージを親プロセスへ通してよい型。
#:
#: 通す条件は「メッセージがワーカー自身か import 機構だけから生成され、
#: 認証情報やサーバ応答・プラグインが扱うデータを含みえない」こと。
#: ``ImportError`` はモジュール名、``EntryPointNotFound`` は entry point 名、
#: ``NotImplementedError`` は作者が書いた文言である。
#:
#: ``vim.fault.*``・``ssl.SSLError``・汎用の ``RuntimeError``、および ``KeyError`` のように
#: **メッセージにデータが混ざる型**は意図的に除外する（従来どおり型名のみが親へ渡る）。
#: 広い stdlib 基底クラスを信頼しないこと。
_SAFE_DETAIL_TYPES: tuple[type[BaseException], ...] = (
    ImportError,
    EntryPointNotFound,
    NotImplementedError,
    # 検証エラー。メッセージは静的な文言と manifest 由来のメトリクスキーだけで作られる
    # （vCenter 由来のデータは warning 側にしか入れていない）。
    _BatchValidationError,
    _ManifestValidationError,
)


def _safe_detail(exc: BaseException) -> str | None:
    """allow-list に載る型に限り、メッセージを親へ渡せる形で返す。"""
    if type(exc) is VCenterProtocolPolicyError:
        return VCENTER_HTTPS_REQUIRED
    if not isinstance(exc, _SAFE_DETAIL_TYPES):
        return None
    detail = str(exc).strip()
    return detail[:1000] if detail else None


def _extend_sys_path(plugin_paths: list[str]) -> None:
    """インストール済みプラグインのディレクトリを import 経路へ追加する。

    アプリ本体の依存を優先させたいので末尾に足す（先頭に足すとプラグインが同梱する
    古い依存でアプリ側のライブラリを上書きしてしまう）。
    """
    for path in plugin_paths:
        if path and path not in sys.path:
            sys.path.append(path)


def _discover(paths=None) -> list[dict[str, Any]]:
    """entry point を列挙し、manifest だけを返す（プラグイン実体は親へ渡さない）。"""
    from vcenter_event_assistant.plugins.wire import manifest_to_json

    found: list[dict[str, Any]] = []
    entries = (
        entry_points(group=ENTRY_POINT_GROUP)
        if paths is None
        else [
            ep
            for dist in distributions(path=paths)
            for ep in dist.entry_points
            if ep.group == ENTRY_POINT_GROUP
        ]
    )
    for ep in entries:
        try:
            plugin = ep.load()()
            found.append(
                {"name": ep.name, "manifest": manifest_to_json(plugin.manifest)}
            )
            logger.info("collector entry point loaded name=%s", ep.name)
        except Exception as exc:
            # 親へ渡るのは型名だけなので、どのモジュールが足りないのかは
            # ここでしか分からない。オフライン（--no-deps）導入で最も多い失敗である。
            logger.exception(
                "collector entry point load failed name=%s value=%s", ep.name, ep.value
            )
            entry: dict[str, Any] = {"name": ep.name, "error": type(exc).__name__}
            detail = _safe_detail(exc)
            if detail is not None:
                entry["detail"] = detail
            found.append(entry)
    return found


class _PluginHost:
    """1 ワーカーが受け持つプラグイン実体のキャッシュ。"""

    def __init__(self) -> None:
        self._plugins: dict[str, Any] = {}

    def load(self, entry_point_name: str):
        plugin = self._plugins.get(entry_point_name)
        if plugin is not None:
            return plugin
        matches = entry_points(group=ENTRY_POINT_GROUP, name=entry_point_name)
        if not matches:
            raise EntryPointNotFound(f"entry point not found: {entry_point_name}")
        if len(matches) > 1:
            raise EntryPointNotFound(f"duplicate entry point: {entry_point_name}")
        (entry,) = matches
        plugin = entry.load()()
        self._plugins[entry_point_name] = plugin
        return plugin

    def loaded(self) -> list[Any]:
        return list(self._plugins.values())


@asynccontextmanager
async def _open_connection(params):
    from vcenter_event_assistant.collectors.connection import (
        connect_vcenter,
        disconnect,
    )

    si = await asyncio.to_thread(
        connect_vcenter,
        host=params.host,
        protocol=params.protocol,
        port=params.port,
        username=params.username,
        password=params.password,
        proxy_url=params.proxy_url,
        verify_ssl=params.verify_ssl,
        ca_bundle_path=params.ca_bundle_path,
    )
    try:
        yield si
    finally:
        await asyncio.to_thread(disconnect, si)


async def _handle(host: _PluginHost, request: dict[str, Any]) -> Any:
    from vcenter_event_assistant_plugin_api import CollectionContext

    from vcenter_event_assistant.plugins.wire import (
        ConnectionParams,
        batch_to_json,
        target_from_json,
    )

    op = request.get("op")
    if op == "ping":
        return {"ok": True}
    if op == "discover":
        return {"plugins": _discover(request.get("paths"))}

    if op == "harden":
        from vcenter_event_assistant.process_hardening import make_process_non_dumpable

        return {"applied": make_process_non_dumpable()}
    if op == "diagnose":
        from vcenter_event_assistant.services.diagnostics.ssh import diagnose

        return (await diagnose(request)).model_dump()

    entry_point_name = str(request["entry_point"])
    plugin = host.load(entry_point_name)

    if op == "start":
        await plugin.start()
        return {}
    if op == "stop":
        await plugin.stop()
        return {}
    if op in {"collect", "setup"}:
        with materialize_request_files(request.get("files", {})) as paths:
            raw_context = request["context"]
            params = ConnectionParams.from_json(request["connection"])
            if params.ca_bundle_path and params.ca_bundle_path in paths:
                params = replace(params, ca_bundle_path=paths[params.ca_bundle_path])
            context = CollectionContext(
                target=target_from_json(raw_context["target"]),
                config=replace_ssh_paths(dict(raw_context.get("config", {})), paths),
                previous_cursor=raw_context.get("previous_cursor"),
                open_vcenter_connection=lambda: _open_connection(params),
                mock_mode=bool(raw_context.get("mock_mode", False)),
            )
            if op == "setup":
                from dataclasses import asdict

                if request["action"] not in {a.id for a in plugin.manifest.setup_actions}:
                    raise NotImplementedError("undeclared setup action")
                return {"setup": asdict(await plugin.setup(context, request["action"]))}
            started = time.monotonic()
            batch = await plugin.collect(context)
            logger.info(
                "collect finished entry_point=%s elapsed_ms=%d events=%d metrics=%d "
                "had_cursor=%s advanced_cursor=%s",
                entry_point_name,
                int((time.monotonic() - started) * 1000),
                len(batch.events),
                len(batch.metrics),
                context.previous_cursor is not None,
                batch.next_cursor is not None,
            )
            return {"batch": batch_to_json(batch)}

    raise ValueError(f"unknown op: {op}")


#: 親がいなくなっていないか確かめる間隔（秒）。
_PARENT_CHECK_INTERVAL = 1.0


def _exit_when_parent_dies(parent_pid: int) -> None:
    """親が先に終わったら、ワーカーもすぐ終わる。

    ワーカーは親と別のセッションで動く（remote.py）ので、端末のシグナルでは一緒に
    止まらない。待機中なら stdin の EOF で終わるが、プラグインが処理中にハングして
    いると EOF に気づかない。親が強制終了されたときにワーカーを残さないため。
    """
    while True:
        time.sleep(_PARENT_CHECK_INTERVAL)
        if os.getppid() != parent_pid:
            logger.warning("collector worker lost its parent; exiting")
            # 自分がグループの長なら（remote.py の常駐ワーカー）、プラグインが起動した子プロセスも
            # まとめて止める。検出のワーカーは親と同じグループにいるので、グループには送らない。
            if os.getpgrp() == os.getpid():
                with contextlib.suppress(OSError):
                    os.killpg(os.getpgrp(), signal.SIGKILL)
            os._exit(1)


async def _serve(plugin_paths: list[str]) -> int:
    threading.Thread(
        target=_exit_when_parent_dies, args=(os.getppid(),), name="parent-watch", daemon=True
    ).start()
    _extend_sys_path(plugin_paths)

    # プラグインの print / 依存ライブラリのバナー出力がプロトコルを壊さないよう、
    # stdout を退避して以後の sys.stdout は stderr に向ける。
    protocol_out = sys.stdout
    sys.stdout = sys.stderr

    # ログの出力先は「今の」stderr に固定する。dictConfig は設定構築時に stream を
    # 解決するので、この後プラグインが sys.stderr を差し替えても protocol_out へは
    # 向かない。ここを sys.stdout 参照にするとプロトコルが壊れる。
    log_stream = sys.stderr

    from vcenter_event_assistant.logging_config import configure_worker_logging
    from vcenter_event_assistant.settings import get_settings
    from vcenter_event_assistant.settings_binding import bind_settings

    settings = get_settings()
    # connect_vcenter は require_settings() を参照するため、束縛しておく。
    bind_settings(settings)
    configure_worker_logging(settings, stream=log_stream)

    logger.info(
        "collector worker ready pid=%s plugin_paths=%s",
        os.getpid(),
        plugin_paths or "(none)",
    )

    host = _PluginHost()
    loop = asyncio.get_running_loop()

    while True:
        line = await loop.run_in_executor(None, sys.stdin.readline)
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except json.JSONDecodeError:
            logger.warning("collector worker got a malformed request line; ignoring it")
            continue
        request_id = request.get("id")
        try:
            result = await _handle(host, request)
            response = {"id": request_id, "ok": True, "result": result}
        except Exception as exc:
            # 完全な例外情報はこの stderr にだけ出す。運用者は見られるが、
            # 親プロセス経由で API や UI に出ることはない。
            logger.exception(
                "collector worker request failed op=%s entry_point=%s: %r",
                request.get("op"),
                request.get("entry_point"),
                exc,
            )
            # 親へは型名のみ。allow-list に載る型だけメッセージも添える。
            response = {"id": request_id, "ok": False, "error": type(exc).__name__}
            detail = _safe_detail(exc)
            if detail is not None:
                response["detail"] = detail
        from vcenter_event_assistant.plugins.wire import MAX_RESPONSE_BYTES

        encoded = json.dumps(response) + "\n"
        if len(encoded.encode("utf-8")) > MAX_RESPONSE_BYTES:
            encoded = (
                json.dumps({"id": request_id, "ok": False, "error": "ResponseTooLarge"})
                + "\n"
            )
        protocol_out.write(encoded)
        protocol_out.flush()

    for plugin in host.loaded():
        try:
            await plugin.stop()
        except Exception:  # pragma: no cover - 終了処理のベストエフォート
            logger.exception("collector plugin stop failed during worker shutdown")
    logger.info("collector worker shutting down pid=%s", os.getpid())
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="vcenter-event-assistant-collector-worker")
    parser.add_argument(
        "--plugin-path",
        action="append",
        default=[],
        help="Directory to append to sys.path (repeatable).",
    )
    args = parser.parse_args(argv)
    return asyncio.run(_serve(args.plugin_path))


if __name__ == "__main__":  # pragma: no cover - プロセスエントリ
    raise SystemExit(main())
