"""Collector plugin status and management API."""

from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vcenter_event_assistant.api.auth_deps import RequireAdmin, RequireViewer
from vcenter_event_assistant.api.deps import get_app_settings, get_session
from vcenter_event_assistant.api.routes.setup_common import PluginManagementRoute
from vcenter_event_assistant.api.schemas.base import UtcDateTime
from vcenter_event_assistant.api.schemas.plugins import (
    CollectorReloadResponse,
    CollectorRunListResponse,
    CollectorRunRead,
    CollectorRunStatusRead,
    CollectorSettingUpdate,
    CollectorStatusListResponse,
    CollectorStatusRead,
    EventCollectionSpanListResponse,
    EventCollectionSpanRead,
    InstalledPluginListResponse,
    InstalledPluginRead,
    PluginInstallRequest,
)
from vcenter_event_assistant.db.models import (
    CollectorRun,
    CollectorRunState,
    EventCollectionSpan,
    VCenter,
)
from vcenter_event_assistant.plugins.config import (
    MAX_COLLECTOR_TIMEOUT_SECONDS,
    collector_env_locked_fields,
)
from vcenter_event_assistant.plugins.installer import (
    MAX_UPLOAD_BYTES,
    PluginInstallError,
    parse_requirement,
    parse_upload_filename,
)
from vcenter_event_assistant.plugins.registry import (
    CollectorRegistry,
    get_collector_registry,
)
from vcenter_event_assistant.plugins.reload import reload_collector_registry
from vcenter_event_assistant.plugins.remote import CollectorWorkerError
from vcenter_event_assistant.services.plugin_installs import (
    PluginPublicationBusyError,
    create_upload_dir,
    list_installed_plugins,
    remove_installed_plugin,
    remove_upload_dir,
    start_install,
)
from vcenter_event_assistant.services.plugin_settings import (
    load_collector_db_overrides,
    update_collector_setting,
)
from vcenter_event_assistant.settings import Settings



# 参照系（一覧）は常に使え、管理の経路は本文を読む前に機能の有効・無効を調べる。
router = APIRouter(prefix="/plugins/collectors", tags=["plugins"])
management_router = APIRouter(
    prefix="/plugins/collectors",
    tags=["plugins"],
    route_class=PluginManagementRoute,
)
installed_router = APIRouter(
    prefix="/plugins/installed",
    tags=["plugins"],
    route_class=PluginManagementRoute,
)


async def _run_statuses_by_plugin(
    session: AsyncSession,
) -> dict[str, list[CollectorRunStatusRead]]:
    result = await session.execute(
        select(CollectorRunState, VCenter.name)
        .join(VCenter, VCenter.id == CollectorRunState.vcenter_id)
        .order_by(
            CollectorRunState.collector_id.asc(),
            VCenter.name.asc(),
            CollectorRunState.vcenter_id.asc(),
        )
    )
    by_plugin: dict[str, list[CollectorRunStatusRead]] = {}
    for state, vcenter_name in result.all():
        by_plugin.setdefault(state.collector_id, []).append(
            CollectorRunStatusRead(
                vcenter_id=state.vcenter_id,
                vcenter_name=vcenter_name,
                status=state.status,
                collector_version=state.collector_version,
                last_started_at=state.last_started_at,
                last_success_at=state.last_success_at,
                last_failure_at=state.last_failure_at,
                events_inserted=state.events_inserted,
                metrics_inserted=state.metrics_inserted,
                logs_inserted=state.logs_inserted,
                error=state.error_message,
            )
        )
    return by_plugin


def _collector_reads(
    registry: CollectorRegistry,
    runs_by_plugin: dict[str, list[CollectorRunStatusRead]],
) -> list[CollectorStatusRead]:
    collectors: list[CollectorStatusRead] = []
    for registration in sorted(
        registry.registrations.values(), key=lambda item: item.plugin_id
    ):
        manifest = registration.plugin.manifest if registration.plugin else None
        collectors.append(
            CollectorStatusRead(
                id=registration.plugin_id,
                display_name=manifest.display_name if manifest else None,
                description=(manifest.description or None) if manifest else None,
                configuration_available=bool(
                    manifest and manifest.configuration_schema
                ),
                source=registration.source,
                status=registration.status,
                error=registration.error,
                version=manifest.version if manifest else None,
                api_version=manifest.api_version if manifest else None,
                data_kinds=sorted(manifest.data_kinds) if manifest else [],
                interval_seconds=registration.config.interval_seconds
                if registration.config
                else None,
                timeout_seconds=registration.config.timeout_seconds
                if registration.config
                else None,
                env_locked_fields=collector_env_locked_fields(registration.env_locked_fields),
                runs=runs_by_plugin.get(registration.plugin_id, []),
            )
        )
    return collectors


def _reload_required(registry: CollectorRegistry, overrides: dict[str, dict]) -> bool:
    """DB の保存値が稼働中の世代に未反映かどうか。

    環境変数でロックされたフィールドは DB 値が適用されないのが正しい挙動なので、
    未反映として数えない。
    """
    for plugin_id, values in overrides.items():
        registration = registry.get(plugin_id)
        if registration is None or registration.config is None:
            # 未インストール、または設定が組み立てられなかったものは判定対象外。
            continue
        locked = set(collector_env_locked_fields(registration.env_locked_fields))
        config = registration.config
        effective = {
            "enabled": registration.status == "enabled",
            "interval_seconds": config.interval_seconds,
            "timeout_seconds": config.timeout_seconds,
        }
        for field_name, desired in values.items():
            if field_name in locked or field_name not in effective:
                continue
            if effective[field_name] != desired:
                return True
    return False


@router.get("", dependencies=[RequireViewer], response_model=CollectorStatusListResponse)
async def list_collectors(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> CollectorStatusListResponse:
    registry = get_collector_registry()
    runs_by_plugin = await _run_statuses_by_plugin(session)
    overrides = await load_collector_db_overrides(session)
    return CollectorStatusListResponse(
        generation=registry.generation,
        management_enabled=settings.plugin_management_enabled,
        reload_required=_reload_required(registry, overrides),
        collectors=_collector_reads(registry, runs_by_plugin),
    )


#: 実行の長さの上限とみなす時間。期間より前に始まった実行を探す範囲を、開始の時刻の索引で絞るために使う。
#: タイムアウトは収集（``collect``）だけを打ち切り、その前の SSH の準備と後の保存は含まないので、
#: 設定できるタイムアウトの上限（``MAX_COLLECTOR_TIMEOUT_SECONDS``、1 日）に 1 時間の余裕を足す。
#: TOML と環境変数のタイムアウトには上限の検証が無く、これより長く動いた実行は、期間より前に
#: 始まっていると返らない（期間の中に始まった実行は、長さによらず返る）。
_MAX_RUN_DURATION = timedelta(seconds=MAX_COLLECTOR_TIMEOUT_SECONDS) + timedelta(hours=1)


def _check_period(from_time, to_time) -> None:
    if from_time > to_time:
        raise HTTPException(status_code=400, detail="期間の開始は終了より前にしてください。")


@router.get("/runs", dependencies=[RequireViewer], response_model=CollectorRunListResponse)
async def list_collector_runs(
    from_time: UtcDateTime = Query(alias="from"),
    to_time: UtcDateTime = Query(alias="to"),
    collector_id: str | None = Query(default=None, max_length=64),
    vcenter_id: uuid.UUID | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> CollectorRunListResponse:
    """期間に重なる収集の実行の履歴を、開始の新しい順に返す（Issue #571）。

    実行 ``[started_at, finished_at]`` と期間 ``[from, to]`` はどちらも両端を含み、
    ``started_at <= to`` かつ ``finished_at >= from`` の実行を返す。期間の少し前に始まり、
    期間の中で失敗した実行も含める。
    """
    _check_period(from_time, to_time)
    conditions = [
        CollectorRun.started_at <= to_time,
        CollectorRun.finished_at >= from_time,
        # 結果は変えず、開始の時刻の索引で読む範囲を絞るための条件（_MAX_RUN_DURATION）。
        CollectorRun.started_at >= from_time - _MAX_RUN_DURATION,
    ]
    if collector_id is not None:
        conditions.append(CollectorRun.collector_id == collector_id)
    if vcenter_id is not None:
        conditions.append(CollectorRun.vcenter_id == vcenter_id)
    total = (
        await session.execute(select(func.count()).select_from(CollectorRun).where(*conditions))
    ).scalar_one()
    rows = await session.execute(
        select(CollectorRun, VCenter.name)
        .join(VCenter, VCenter.id == CollectorRun.vcenter_id)
        .where(*conditions)
        # 同じ開始の時刻でも id で並びを決め、ページをまたいで行が重複・欠落しないようにする。
        .order_by(CollectorRun.started_at.desc(), CollectorRun.id.desc())
        .offset(offset)
        .limit(limit)
    )
    return CollectorRunListResponse(
        items=[
            CollectorRunRead(
                id=run.id,
                collector_id=run.collector_id,
                collector_version=run.collector_version,
                vcenter_id=run.vcenter_id,
                vcenter_name=vcenter_name,
                started_at=run.started_at,
                finished_at=run.finished_at,
                status=run.status,
                events_inserted=run.events_inserted,
                metrics_inserted=run.metrics_inserted,
                logs_inserted=run.logs_inserted,
                truncated=run.truncated,
                error_type=run.error_type,
                error=run.error_message,
            )
            for run, vcenter_name in rows.all()
        ],
        total=total,
    )


@router.get("/event-spans", dependencies=[RequireViewer], response_model=EventCollectionSpanListResponse)
async def list_event_collection_spans(
    from_time: UtcDateTime = Query(alias="from"),
    to_time: UtcDateTime = Query(alias="to"),
    collector_id: str | None = Query(default=None, max_length=64),
    vcenter_id: uuid.UUID | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> EventCollectionSpanListResponse:
    """イベントを取りこぼさずに取った範囲のうち、期間に重なるものを新しい順に返す（Issue #443）。

    範囲は半開区間 ``[span_start, span_end)``、期間は両端を含む ``[from, to]`` なので、
    ``span_start <= to`` かつ ``span_end > from`` の範囲を返す。
    """
    _check_period(from_time, to_time)
    conditions = [EventCollectionSpan.span_start <= to_time, EventCollectionSpan.span_end > from_time]
    if collector_id is not None:
        conditions.append(EventCollectionSpan.collector_id == collector_id)
    if vcenter_id is not None:
        conditions.append(EventCollectionSpan.vcenter_id == vcenter_id)
    total = (
        await session.execute(select(func.count()).select_from(EventCollectionSpan).where(*conditions))
    ).scalar_one()
    # DB の既定の照合順序によらず、コレクタの ID はバイト順で並べる（SQLite と PostgreSQL で揃える）。
    collation = "C" if session.get_bind().dialect.name == "postgresql" else "BINARY"
    rows = await session.execute(
        select(EventCollectionSpan, VCenter.name)
        .join(VCenter, VCenter.id == EventCollectionSpan.vcenter_id)
        .where(*conditions)
        .order_by(
            EventCollectionSpan.span_start.desc(),
            EventCollectionSpan.collector_id.collate(collation).asc(),
            EventCollectionSpan.vcenter_id.asc(),
        )
        .offset(offset)
        .limit(limit)
    )
    return EventCollectionSpanListResponse(
        items=[
            EventCollectionSpanRead(
                collector_id=span.collector_id,
                vcenter_id=span.vcenter_id,
                vcenter_name=vcenter_name,
                span_start=span.span_start,
                span_end=span.span_end,
                claimed_end=span.claimed_end,
            )
            for span, vcenter_name in rows.all()
        ],
        total=total,
    )


@management_router.patch("/{plugin_id}", dependencies=[RequireAdmin], response_model=CollectorStatusListResponse)
async def update_collector(
    plugin_id: str,
    payload: CollectorSettingUpdate,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> CollectorStatusListResponse:
    """設定を DB に保存する。稼働中の世代への反映は明示的なリロードで行う。"""
    registry = get_collector_registry()
    current = registry.get(plugin_id)
    if current is None:
        raise HTTPException(status_code=404, detail="collector is not registered")
    if current.env_conflict:
        raise HTTPException(409, current.error)
    for field in collector_env_locked_fields(current.env_locked_fields):
        value = getattr(payload, field)
        if value is not None and (current.config is None or value != getattr(current.config, field)):
            raise HTTPException(422, "環境変数で設定した項目は変更できません。")
    if (
        payload.enabled is True
        and current.plugin
        and current.plugin.manifest.configuration_schema
    ):
        from vcenter_event_assistant.db.models import (
            CollectorPluginSetting,
            PluginConfigurationDraft,
        )
        from vcenter_event_assistant.services.ssh_management import reference_digest

        saved = await session.get(CollectorPluginSetting, plugin_id)
        if saved and saved.configuration_managed:
            draft = await session.get(PluginConfigurationDraft, plugin_id)
            if draft is None or draft.config_values != saved.config_values:
                raise HTTPException(422, "導入画面で設定を検証して適用してください。")
            try:
                digest = await reference_digest(
                    session,
                    saved.config_values,
                    current.plugin.manifest.configuration_schema,
                )
            except ValueError:
                raise HTTPException(
                    422, "SSH接続先の承認とテストをやり直してください。"
                ) from None
            for action in current.plugin.manifest.setup_actions:
                test = draft.tests.get(action.id, {})
                if action.required_for_enable and (
                    not test.get("ok")
                    or test.get("digest") != digest
                    or test.get("version") != current.plugin.manifest.version
                ):
                    raise HTTPException(
                        422,
                        "現在の設定で接続テストを完了してください。「設定を始める」を開き、"
                        "「テストと開始」で接続テストをして「収集を開始」を押すと、有効になります。",
                    )
        elif current.config is None or not current.config.values:
            raise HTTPException(
                422, "設定を始めるから接続テストと設定の適用を行ってください。"
            )
    try:
        await update_collector_setting(
            session,
            plugin_id,
            enabled=payload.enabled,
            interval_seconds=payload.interval_seconds,
            timeout_seconds=payload.timeout_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    runs_by_plugin = await _run_statuses_by_plugin(session)
    overrides = await load_collector_db_overrides(session)
    return CollectorStatusListResponse(
        generation=registry.generation,
        management_enabled=True,
        reload_required=_reload_required(registry, overrides),
        collectors=_collector_reads(registry, runs_by_plugin),
    )


@management_router.post("/reload", dependencies=[RequireAdmin], response_model=CollectorReloadResponse)
async def reload_collectors(
    request: Request,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> CollectorReloadResponse:
    """レジストリを再構築して原子的に差し替え、スケジューラのジョブを追従させる。"""
    try:
        result = await reload_collector_registry(
            settings, scheduler=getattr(request.app.state, "scheduler", None)
        )
    except CollectorWorkerError as exc:
        raise HTTPException(503, "プラグイン検出に失敗しました。現在の設定は維持されています。") from exc
    registry = get_collector_registry()
    runs_by_plugin = await _run_statuses_by_plugin(session)
    return CollectorReloadResponse(
        generation=result.generation,
        jobs_added=result.job_changes["added"],
        jobs_removed=result.job_changes["removed"],
        jobs_rescheduled=result.job_changes["rescheduled"],
        collectors=_collector_reads(registry, runs_by_plugin),
    )


def _installed_reads(rows) -> list[InstalledPluginRead]:
    return [
        InstalledPluginRead(
            distribution=row.distribution,
            version=row.version,
            source=row.source,
            origin=row.origin,
            status=row.status,
            error=row.error_message,
            installed_at=row.installed_at,
        )
        for row in rows
    ]


@installed_router.get("", dependencies=[RequireAdmin], response_model=InstalledPluginListResponse)
async def list_installed(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> InstalledPluginListResponse:
    """インストール済み・進行中・失敗した配布物の一覧。"""
    rows = await list_installed_plugins(session)
    return InstalledPluginListResponse(
        management_enabled=True,
        index_install_enabled=settings.plugin_allow_index_install,
        plugins=_installed_reads(rows),
    )


@installed_router.post("", dependencies=[RequireAdmin], response_model=InstalledPluginListResponse, status_code=202)
async def install_from_index(
    payload: PluginInstallRequest,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> InstalledPluginListResponse:
    """インデックスから名前指定でインストールする（既定では無効）。"""
    if not settings.plugin_allow_index_install:
        raise HTTPException(
            status_code=409,
            detail="installing from a package index is disabled",
        )
    try:
        distribution, version = parse_requirement(payload.requirement)
        requirement = f"{distribution}=={version}" if version else distribution
        await start_install(
            session,
            settings,
            distribution=distribution,
            source=requirement,
            origin=requirement,
            from_index=True,
        )
    except PluginInstallError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    rows = await list_installed_plugins(session)
    return InstalledPluginListResponse(
        management_enabled=True,
        index_install_enabled=True,
        plugins=_installed_reads(rows),
    )


@installed_router.post(
    "/upload", dependencies=[RequireAdmin], response_model=InstalledPluginListResponse, status_code=202
)
async def install_from_upload(
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> InstalledPluginListResponse:
    """アップロードされた wheel / sdist をインストールする。"""
    try:
        distribution, _version = parse_upload_filename(file.filename or "")
    except PluginInstallError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    payload = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(payload) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"plugin package exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)}MB",
        )
    if not payload:
        raise HTTPException(status_code=422, detail="uploaded file is empty")

    # インストーラは自分で管理するパスだけを uv へ渡す（引数注入を避けるため）。
    staging_dir = create_upload_dir()
    try:
        staged = staging_dir / Path(file.filename or "package").name
        staged.write_bytes(payload)
        # 以後の削除はジョブが受け持つ（監査 L-1）。
        await start_install(
            session,
            settings,
            distribution=distribution,
            source=str(staged),
            origin=Path(file.filename or "").name,
            from_index=False,
            upload_dir=staging_dir,
        )
    except BaseException as exc:
        remove_upload_dir(staging_dir)
        if isinstance(exc, PluginInstallError):
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        raise

    rows = await list_installed_plugins(session)
    return InstalledPluginListResponse(
        management_enabled=True,
        index_install_enabled=settings.plugin_allow_index_install,
        plugins=_installed_reads(rows),
    )


@installed_router.delete("/{distribution}", dependencies=[RequireAdmin], response_model=InstalledPluginListResponse)
async def uninstall(
    distribution: str,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> InstalledPluginListResponse:
    """配布物を削除する。稼働中の世代への反映には別途リロードが必要である。"""
    try:
        removed = await remove_installed_plugin(session, settings, distribution)
    except PluginPublicationBusyError as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    except PluginInstallError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not removed:
        raise HTTPException(status_code=404, detail="plugin is not installed")

    rows = await list_installed_plugins(session)
    return InstalledPluginListResponse(
        management_enabled=True,
        index_install_enabled=settings.plugin_allow_index_install,
        plugins=_installed_reads(rows),
    )
