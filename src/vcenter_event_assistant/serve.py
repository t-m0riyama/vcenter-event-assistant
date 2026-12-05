"""uvicorn でアプリを動かす。

``uvicorn.run`` の代わりに ``Config`` と ``Server`` の子クラスを使う。uvicorn は SIGINT と SIGTERM
だけを扱い、SIGHUP（端末を閉じたとき）では既定の動作ですぐ落ちる。lifespan の停止処理を飛ばすと、
別のセッションで起動した子プロセス（プラグインのインストールの uv など）が残る。
"""

from __future__ import annotations

import contextlib
import signal
import sys
import threading
from collections.abc import Generator
from types import FrameType

import uvicorn
from uvicorn.main import STARTUP_FAILURE

from vcenter_event_assistant.plugins.remote import abort_discoveries
from vcenter_event_assistant.settings import Settings


class AppServer(uvicorn.Server):
    """SIGHUP も SIGTERM と同じ停止の流れにする ``uvicorn.Server``。"""

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None, None, None]:
        with super().capture_signals():
            sighup = getattr(signal, "SIGHUP", None)
            # nohup などで無視にしてある起動は、無視のままにする。
            if (
                sighup is None
                or threading.current_thread() is not threading.main_thread()
                or signal.getsignal(sighup) is not signal.SIG_DFL
            ):
                yield
                return
            signal.signal(sighup, self.handle_exit)
            try:
                yield
            finally:
                # 親の後始末より先に戻す。親は受けたシグナルを再送するので、そのときに既定の
                # 動作に戻っていれば、後始末を終えた後に SIGHUP で終わる（SIGTERM と同じ扱い）。
                signal.signal(sighup, signal.SIG_DFL)

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        super().handle_exit(sig, frame)
        if not self.started:
            # 起動中の検出は、イベントループのスレッドで同期にワーカーを待つ。ワーカーは別の
            # セッションにいて端末の Ctrl+C が届かないので、ここで打ち切る。起動を終えた後は、
            # lifespan の停止の始めに打ち切る（処理中の要求を待つ間の再読み込みは失敗させない）。
            abort_discoveries()


def run_server(settings: Settings) -> None:
    """設定に従ってアプリを起動し、止まるまで動かす。"""
    from vcenter_event_assistant.main import create_app

    config = uvicorn.Config(
        create_app,
        factory=True,
        host=settings.uvicorn_host,
        port=settings.uvicorn_port,
        timeout_graceful_shutdown=settings.uvicorn_graceful_shutdown_seconds,
    )
    serve(config)


def serve(config: uvicorn.Config) -> None:
    """``AppServer`` で動かす。``uvicorn.run`` と同じく、Ctrl+C の後始末で出る
    ``KeyboardInterrupt`` は飲み込み、起動に失敗したときは 0 以外で終わる。"""
    server = AppServer(config=config)
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    if not server.started:
        sys.exit(STARTUP_FAILURE)
