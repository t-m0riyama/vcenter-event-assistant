"""FastAPI アプリケーションエントリ。

``create_app`` で API ルーター・CORS・静的 SPA フォールバックを組み立て、
lifespan で DB 初期化と APScheduler を管理する。
"""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware

from vcenter_event_assistant.rate_limit import check_rate_limit

from vcenter_event_assistant.api.auth_deps import get_current_principal
from vcenter_event_assistant.api.request_body_limit import (
    RequestBodyLimitMiddleware,
    body_limit_http_exception_handler,
)
from vcenter_event_assistant.api.routes.auth import router as auth_router
from vcenter_event_assistant.api.routes.auth_directories import router as auth_directories_router
from vcenter_event_assistant.api.routes.auth_users import router as auth_users_router
from vcenter_event_assistant.api.routes.chat import router as chat_router
from vcenter_event_assistant.api.routes.config import router as config_router
from vcenter_event_assistant.api.routes.dashboard import router as dashboard_router
from vcenter_event_assistant.api.routes.digests import router as digests_router
from vcenter_event_assistant.api.routes.entities import router as entities_router
from vcenter_event_assistant.api.routes.event_patterns import router as event_patterns_router
from vcenter_event_assistant.api.routes.event_score_rules import router as event_score_rules_router
from vcenter_event_assistant.api.routes.event_type_guides import router as event_type_guides_router
from vcenter_event_assistant.api.routes.events import router as events_router
from vcenter_event_assistant.api.routes.log_hosts import router as log_hosts_router
from vcenter_event_assistant.api.routes.logs import router as logs_router
from vcenter_event_assistant.api.routes.health import router as health_router
from vcenter_event_assistant.api.routes.metrics import router as metrics_router
from vcenter_event_assistant.api.routes.vcenters import router as vcenters_router
from vcenter_event_assistant.api.routes.alerts import router as alerts_router
from vcenter_event_assistant.api.routes.incident_llm_texts import router as incident_llm_texts_router
from vcenter_event_assistant.api.routes.incidents import router as incidents_router
from vcenter_event_assistant.api.routes.ingest import router as ingest_router
from vcenter_event_assistant.api.routes.alarms import router as vcenter_alarms_router
from vcenter_event_assistant.api.routes.running_tasks import router as running_tasks_router
from vcenter_event_assistant.api.routes.search import router as search_router
from vcenter_event_assistant.api.routes.inventory import router as inventory_router
from vcenter_event_assistant.api.routes.incident_timeline import (
    router as incident_timeline_router,
)
from vcenter_event_assistant.api.routes.plugins import (
    installed_router as plugins_installed_router,
    management_router as plugins_management_router,
    router as plugins_router,
)
from vcenter_event_assistant.auth.bootstrap import ensure_bootstrap_admin
from vcenter_event_assistant.auth.service import session_policy
from vcenter_event_assistant.auth.sessions import purge_expired_sessions
from vcenter_event_assistant.auth.csrf import CsrfMiddleware
from vcenter_event_assistant.auth.principal_header import PrincipalHeaderMiddleware
from vcenter_event_assistant.dev.mock_mode_seed import run_mock_mode_seed_if_enabled
from vcenter_event_assistant.dev.screenshot_e2e_seed import run_screenshot_e2e_seed_if_enabled
from vcenter_event_assistant.db.session import init_db, session_scope
from vcenter_event_assistant.db.secret_storage_migration import ensure_secret_storage
from vcenter_event_assistant.jobs.scheduler import setup_scheduler, shutdown_scheduler
from vcenter_event_assistant.logging_config import configure_logging
from vcenter_event_assistant.services.digest.legacy_settings_deprecation import (
    warn_if_legacy_digest_settings_in_use,
)
from vcenter_event_assistant.services.inventory import (
    shutdown_inventory_reads,
    start_inventory_reads,
)
from vcenter_event_assistant.services.storage_mapping import (
    shutdown_storage_mapping_reads,
    start_storage_mapping_reads,
)
from vcenter_event_assistant.services.storage_mounts import (
    shutdown_storage_mount_reads,
    start_storage_mount_reads,
)
from vcenter_event_assistant.services.storage_paths import (
    shutdown_storage_path_reads,
    start_storage_path_reads,
)
from vcenter_event_assistant.settings import get_settings
from vcenter_event_assistant.settings_binding import bind_settings
from vcenter_event_assistant.process_hardening import harden_process, warn_if_parent_keeps_secrets
from vcenter_event_assistant.security_startup import (
    validate_startup_settings,
    warn_invalid_vcenter_transports,
    warn_rules_without_email,
)
from vcenter_event_assistant.plugins.registry import (
    get_collector_registry,
    set_collector_registry,
    shutdown_collector_registry,
)
from vcenter_event_assistant.plugins.reload import build_initial_collector_registry
from vcenter_event_assistant.plugins.remote import (
    abort_discoveries,
    discoveries_aborted,
    reset_discoveries_aborted,
)

logger = logging.getLogger(__name__)

FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"

_RATE_LIMITED_POST_PATHS: dict[str, tuple[str, int]] = {
    "/api/auth/login": ("login", 60),
    "/api/chat": ("chat", 60),
    "/api/chat/preview": ("chat_preview", 60),
    # Viewer でも呼べる重い集計（Issue #301）。タイムライン画面は条件を変えるたびに読み込むので、
    # チャットとは別の枠で数える。上限はプレビューと同じ考え方でチャットの 2 倍。
    "/api/incident-timeline/view": ("incident_timeline_view", 60),
    "/api/incident-timeline/export": ("incident_timeline_view", 60),
    # スナップショットの保存は view と同じ集計をサーバで走らせるので、同じ枠で数える。
    "/api/incident-timeline/snapshots/manual": ("incident_timeline_view", 60),
    "/api/ingest/run": ("ingest", 60),
    "/api/digests/run": ("digests", 60),
    "/api/plugins/collectors/reload": ("plugins", 60),
    "/api/plugins/installed": ("plugins", 60),
    "/api/plugins/installed/upload": ("plugins", 60),
}

# 外へ接続して確かめる API（監査 M-3）や、保存したタイムラインから調査資料を作る重い API を数える。
# パスに ID が入るので、``/`` で区切った部品ごとに照合し、``*`` は部品 1 つに一致する。
_RATE_LIMITED_PATTERNS: tuple[tuple[str, tuple[str, ...], str, int], ...] = tuple(
    (method, tuple(pattern.split("/")), bucket, window)
    for method, pattern, bucket, window in (
        ("POST", "/api/plugins/ssh/connections/*/host-key", "probe", 60),
        ("POST", "/api/plugins/collectors/*/draft/actions/*", "probe", 60),
        ("GET", "/api/plugins/vcenters/*/hosts", "probe", 60),
        ("POST", "/api/diagnostics/ssh/connections/*/host-key", "probe", 60),
        ("GET", "/api/diagnostics/vcenters/*/hosts", "probe", 60),
        ("POST", "/api/diagnostics/incidents/*/runs", "diagnostics", 60),
        ("GET", "/api/vcenters/*/test", "probe", 60),
        (
            "GET",
            "/api/incident-timeline/snapshots/manual/*/export",
            "incident_timeline_view",
            60,
        ),
        # インシデントの調査資料（最大でおよそ 28 MB の写しを読んで ZIP にする）も、同じ枠で数える。
        ("GET", "/api/incidents/*/export", "incident_timeline_view", 60),
        # LLM の要約のプレビュー（Issue #555）は、タイムラインを区画の数（最大 5）だけ組み立てる。
        ("POST", "/api/incidents/*/llm-texts/preview", "incident_timeline_view", 60),
        # 生成（PR D2b）は外部の LLM を呼ぶので、チャットと同じ枠で数える。
        ("POST", "/api/incidents/*/llm-texts", "chat", 60),
    )
)


def _rate_limit_spec(method: str, path: str) -> tuple[str, int] | None:
    """rate limit をかけるリクエストなら ``(バケット, 窓の秒数)`` を返す。"""
    if method == "POST" and path in _RATE_LIMITED_POST_PATHS:
        return _RATE_LIMITED_POST_PATHS[path]
    parts = path.split("/")
    for spec_method, pattern, bucket, window in _RATE_LIMITED_PATTERNS:
        if spec_method == method and len(pattern) == len(parts) and all(
            (p == "*" and part != "") or p == part for p, part in zip(pattern, parts)
        ):
            return bucket, window
    return None


def is_spa_fallback_reserved_path(full_path: str) -> bool:
    """SPA フォールバックで配信してはいけないパス（API / OpenAPI）かどうか。"""
    return (
        full_path == "api"
        or full_path.startswith("api/")
        or full_path in ("docs", "openapi.json", "redoc")
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    """起動時に DB 初期化とスケジューラ開始、終了時に scheduler を停止する。"""
    # 検出の打ち切りの印は、前の lifespan の停止で立ったままのことがある（同じプロセスで回し直すとき）。
    reset_discoveries_aborted()
    settings = get_settings()
    if settings.plugin_service_socket_dir:
        from vcenter_event_assistant.plugins.service_protocol import verify_local_uid

        verify_local_uid("app")
    # プラグインのワーカーを起動する前に行う。
    harden_process(settings)
    warn_if_parent_keeps_secrets()
    warn_if_legacy_digest_settings_in_use(settings)
    if settings.is_production and settings.langsmith_tracing_enabled:
        logger.warning(
            "LangSmith tracing is enabled in production; LLM prompts may be sent to external services."
        )
    from vcenter_event_assistant.services.ssh_management import cleanup_stale_ssh_files
    cleanup_stale_ssh_files()
    from vcenter_event_assistant.services.plugin_installs import (
        cancel_installs,
        cleanup_stale_upload_dirs,
        recover_plugin_publication,
    )
    cleanup_stale_upload_dirs()
    await init_db(settings=settings)
    if not settings.local_login_enabled:
        async with session_scope(settings) as db:
            await purge_expired_sessions(db, session_policy(settings))
    await recover_plugin_publication(settings)
    await warn_invalid_vcenter_transports(settings)
    await warn_rules_without_email(settings)
    await ensure_bootstrap_admin(settings)
    await ensure_secret_storage(settings=settings)
    registry = await build_initial_collector_registry(settings)
    await run_screenshot_e2e_seed_if_enabled()
    await run_mock_mode_seed_if_enabled()
    start_inventory_reads()
    start_storage_mount_reads()
    start_storage_mapping_reads()
    start_storage_path_reads()
    try:
        # 起動中に停止の合図を受けて検出を打ち切ったときは、すぐ走るジョブを始めない。
        if settings.scheduler_enabled and not discoveries_aborted():
            setup_scheduler(app, settings, registry=registry)
        yield
    finally:
        # 以後の検出（再読み込み・インストールの検証）は、ワーカーを止めてすぐ失敗させる。
        abort_discoveries()
        # 診断と定期ジョブの終わりは並べて待つ（どちらも 10 秒待ち、終わらなければ取り消す）。
        # インストールも並べて止める（uv とビルドの子は別のセッションなので、ここで止めないと残る）。
        for result in await asyncio.gather(
            app.state.diagnostic_runs.shutdown(),
            shutdown_scheduler(app),
            cancel_installs(settings),
            return_exceptions=True,
        ):
            if isinstance(result, BaseException):
                logger.error("shutdown step failed", exc_info=result)
        # 実行中の inventory_sync を待ち終えてから、読み取りの受付を閉じる。
        shutdown_inventory_reads()
        # マウントの状態・対応・LUN とパスのジョブ（Issue #562 の PR E1・C・E2a）も同じ時点で閉じる。
        # 待ち時間は足さない。
        shutdown_storage_mount_reads()
        shutdown_storage_mapping_reads()
        shutdown_storage_path_reads()
        alarm_poller = getattr(app.state, "alarm_poller", None)
        if alarm_poller is not None:
            await alarm_poller.shutdown()
        # ホットリロード後は起動時のローカル変数が旧世代を指すため、現行スナップショットを引き直す。
        await shutdown_collector_registry(get_collector_registry())
        set_collector_registry(None)


def create_app() -> FastAPI:
    """設定に基づき FastAPI アプリを構築する。

    Returns:
        ルーター・ミドルウェア・（存在すれば）フロントエンド静的配信を設定したアプリ。
    """
    settings = get_settings()
    bind_settings(settings)
    validate_startup_settings(settings)
    configure_logging(settings)
    docs_enabled = settings.enable_openapi_docs and not settings.is_production
    app = FastAPI(
        title="vCenter Event Assistant",
        lifespan=lifespan,
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        openapi_url="/openapi.json" if docs_enabled else None,
    )
    from vcenter_event_assistant.services.diagnostics.runs import DiagnosticRuns

    app.state.diagnostic_runs = DiagnosticRuns()
    app.add_exception_handler(StarletteHTTPException, body_limit_http_exception_handler)
    # add_middleware は後から登録したものが外側になる。
    app.add_middleware(
        RequestBodyLimitMiddleware, chat_attachment_max_files=settings.chat_attachment_max_files
    )

    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    if settings.is_production and ("*" in origins or not origins):
        origins = []
    allowed_origins = origins or ["http://localhost:5173"]
    # 認証は同一オリジン専用（SameSite=Strict の Cookie）。資格情報付き CORS は有効にしないので、
    # 別オリジンの UI からはログインできない。UI は同一オリジンかプロキシ経由で配信する前提。
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        # X-VEA-Background: 画面の定期更新など、利用者の操作によらない要求の印（フロントの userActivity.ts）
        # X-VEA-Expected-Principal: 画面に表示中の利用者（フロントの api.ts。auth_deps で照合する）
        allow_headers=[
            "Accept",
            "Content-Type",
            "Authorization",
            "X-Requested-With",
            "X-VEA-Background",
            "X-VEA-Expected-Principal",
        ],
    )

    class SecurityHeadersMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request: Request, call_next):
            response = await call_next(request)
            response.headers.setdefault("X-Content-Type-Options", "nosniff")
            response.headers.setdefault("X-Frame-Options", "DENY")
            response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
            response.headers.setdefault(
                "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
            )
            if settings.is_production:
                response.headers.setdefault(
                    "Content-Security-Policy-Report-Only",
                    "default-src 'self'; img-src 'self' data:; script-src 'self'; style-src 'self' 'unsafe-inline'",
                )
            return response

    app.add_middleware(SecurityHeadersMiddleware)

    class RateLimitMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request: Request, call_next):
            if os.environ.get("VEA_PYTEST") == "1":
                return await call_next(request)
            spec = _rate_limit_spec(request.method, request.url.path)
            if spec is not None:
                bucket, window = spec
                if bucket == "diagnostics" and not settings.diagnostics_enabled:
                    return await call_next(request)
                client_host = request.client.host if request.client else "unknown"
                key = f"{bucket}:{client_host}"
                limit = {
                    "chat": settings.rate_limit_chat_per_minute,
                    "chat_preview": settings.rate_limit_chat_per_minute * 2,
                    "incident_timeline_view": settings.rate_limit_chat_per_minute * 2,
                    "ingest": settings.rate_limit_ingest_per_minute,
                    "digests": settings.rate_limit_digests_per_minute,
                    "plugins": settings.rate_limit_plugins_per_minute,
                    "login": settings.rate_limit_login_per_minute,
                    "probe": settings.rate_limit_probe_per_minute,
                    "diagnostics": settings.rate_limit_diagnostics_per_minute,
                }[bucket]
                if not check_rate_limit(key, limit=limit, window_seconds=window):
                    return JSONResponse(
                        status_code=429,
                        content={"detail": "Too many requests"},
                    )
            return await call_next(request)

    app.add_middleware(RateLimitMiddleware)

    class NoStoreApiCacheMiddleware(BaseHTTPMiddleware):
        """動的 API の GET が中間キャッシュ・ブラウザに残らないよう ``Cache-Control: no-store`` を付与する。"""

        async def dispatch(self, request: Request, call_next):
            response = await call_next(request)
            p = request.url.path
            if p == "/api" or p.startswith("/api/"):
                response.headers["Cache-Control"] = "no-store"
            return response

    app.add_middleware(NoStoreApiCacheMiddleware)

    if settings.auth_enabled:
        app.add_middleware(CsrfMiddleware, trusted_origins=allowed_origins)
        app.add_middleware(PrincipalHeaderMiddleware)

    app.include_router(health_router)

    app.include_router(auth_router)
    app.include_router(auth_users_router)
    app.include_router(auth_directories_router)

    # ``/api`` 配下は全 route でログインを必須にし、各 route が最低ロールを宣言する。
    api = APIRouter(prefix="/api", dependencies=[Depends(get_current_principal)])
    api.include_router(config_router)
    api.include_router(event_patterns_router)
    api.include_router(event_score_rules_router)
    api.include_router(event_type_guides_router)
    api.include_router(vcenters_router)
    api.include_router(events_router)
    api.include_router(logs_router)
    api.include_router(log_hosts_router)
    api.include_router(metrics_router)
    api.include_router(dashboard_router)
    api.include_router(digests_router)
    api.include_router(chat_router)
    api.include_router(incidents_router)
    api.include_router(incident_llm_texts_router)
    api.include_router(incident_timeline_router)
    api.include_router(alerts_router)
    api.include_router(ingest_router)
    api.include_router(inventory_router)
    api.include_router(entities_router)
    api.include_router(search_router)
    api.include_router(vcenter_alarms_router)
    api.include_router(running_tasks_router)
    api.include_router(plugins_router)

    app.include_router(api)

    # 機能別のルートクラスで、本文の解析やログイン確認より先に有効・無効を判定する。
    from vcenter_event_assistant.api.routes.diagnostics import router as diagnostics_router
    from vcenter_event_assistant.api.routes.plugin_setup import router as plugin_setup_router

    for gated in (plugins_management_router, plugins_installed_router, plugin_setup_router, diagnostics_router):
        app.include_router(
            gated,
            prefix="/api",
            dependencies=[Depends(get_current_principal)],
        )

    if FRONTEND_DIST.is_dir() and (FRONTEND_DIST / "index.html").is_file():
        assets = FRONTEND_DIST / "assets"
        if assets.is_dir():
            app.mount("/assets", StaticFiles(directory=assets), name="assets")

        @app.get("/{full_path:path}")
        async def spa_fallback(full_path: str):
            if is_spa_fallback_reserved_path(full_path):
                raise HTTPException(status_code=404, detail="Not found")
            
            target_path = (FRONTEND_DIST / full_path).resolve()
            try:
                if target_path.is_relative_to(FRONTEND_DIST.resolve()) and target_path.is_file():
                    return FileResponse(target_path)
            except ValueError:
                pass  # Fallback to index.html if resolution fails or is not relative
            
            return FileResponse(FRONTEND_DIST / "index.html")

    return app
