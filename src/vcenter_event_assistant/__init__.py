"""vCenter Event Assistant パッケージ。

vCenter イベントとホストメトリクスを収集し、ダッシュボード向け API を提供する。
"""

__version__ = "0.2.0"


def main() -> None:
    """Uvicorn で FastAPI アプリを起動する CLI エントリポイント。"""
    from vcenter_event_assistant.serve import run_server
    from vcenter_event_assistant.settings import get_settings

    run_server(get_settings())
