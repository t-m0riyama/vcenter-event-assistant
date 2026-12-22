import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import type { IncidentTimelineManualSnapshotListItem } from './api/schemas'
import type { ChatHandoff, ChatHandoffInput } from './hooks/chatHandoff'
import { ExplainInChatContext } from './components/explainInChatContext'
import type { MetricsFocus } from './hooks/metricsReplay'
import { useAppConfig } from './hooks/useAppConfig'
import { incidentLlmSummarySettings } from './api/incidentLlmTexts'
import type { LlmIncident } from './panels/timeline/TimelineLlmSummary'
import { useAttentionStatus } from './hooks/useAttentionStatus'
import { useDocumentTitleCount, useNewAlertCount } from './hooks/useNewAlertCount'
import { useAppTabHashSync } from './hooks/useAppTabHashSync'
import { buildAppHash, parseAppHash, TAB_ROW_IDS } from './routing/appHashRouting'
import { hashOfUrl, markExplicitNavigation } from './routing/quietHash'
import { focusActiveTabButton, focusPanelHeading, MAIN_TAB_PANEL_ATTRIBUTE } from './components/focusPanelHeading'
import { LogsPanel } from './panels/logs/LogsPanel'
import { EventsPanel } from './panels/events/EventsPanel'
import { ChatSamplePromptsPanel } from './panels/settings/ChatSamplePromptsPanel'
import { ChatWebSearchPrefsPanel } from './panels/settings/ChatWebSearchPrefsPanel'
import { GeneralSettingsPanel } from './panels/settings/GeneralSettingsPanel'
import { EventTypeGuidesPanel } from './panels/settings/EventTypeGuidesPanel'
import { ScoreRulesPanel } from './panels/settings/ScoreRulesPanel'
import { DiagnosticsPanel } from './panels/settings/DiagnosticsPanel'
import { DirectoriesPanel } from './panels/settings/DirectoriesPanel'
import { UsersPanel } from './panels/settings/UsersPanel'
import { VCentersPanel } from './panels/settings/VCentersPanel'
import { AlertRulesPanel } from './panels/settings/AlertRulesPanel'
import { PluginsPanel } from './panels/settings/PluginsPanel'
import type { SnapshotToOpen } from './panels/timeline/TimelineEvidenceView'
import { AlertHistoryPanel } from './panels/alerts/AlertHistoryPanel'
import { SummaryPanel } from './panels/summary/SummaryPanel'
import { IncidentsPanel, type IncidentsPanelHandle } from './panels/incidents/IncidentsPanel'
import type { MainTabId, TabRowId } from './components/main-tab-icons'
import { MainTabNavigation } from './components/MainTabNavigation'
import { SettingsSubTabIcon, type SettingsSubTabId } from './components/settings-subtab-icons'
import { HelpIcon } from './components/help-icon'
import { TabHelpSection } from './components/TabHelpSection'
import { AppProviders } from './components/AppProviders'
import { PanelShell } from './components/PanelErrorBoundary'
import { resolveTabHelp } from './help/tabHelpContent'
import { UserMenu } from './auth/UserMenu'
import { GlobalSearch } from './components/GlobalSearch'
import { useAuth } from './auth/useAuth'
import './App.css'

const MetricsPanel = lazy(async () => {
  const m = await import('./panels/metrics/MetricsPanel')
  return { default: m.MetricsPanel }
})

const DigestsPanel = lazy(async () => {
  const m = await import('./panels/digests/DigestsPanel')
  return { default: m.DigestsPanel }
})

const ChatPanel = lazy(async () => {
  const m = await import('./panels/chat/ChatPanel')
  return { default: m.ChatPanel }
})

const EntityDetailPanel = lazy(async () => {
  const m = await import('./panels/entity/EntityDetailPanel')
  return { default: m.EntityDetailPanel }
})

const TimelinePanel = lazy(async () => {
  const m = await import('./panels/timeline/TimelinePanel')
  return { default: m.TimelinePanel }
})

type MainTabConfig = {
  readonly id: MainTabId
  readonly label: string
  readonly panelLabel: string
  readonly render: (onError: (message: string | null) => void, active: boolean) => ReactNode
}

type SettingsSubTabConfig = {
  readonly id: SettingsSubTabId
  readonly label: string
  readonly panelLabel: string
  /** ``active`` はこのサブタブが表示中か（開き直したときに読み直すパネル用）。 */
  readonly render: (onError: (e: string | null) => void, active: boolean) => ReactNode
  /**
   * サーバに保存する設定で、admin 以外には閲覧専用で見せるもの（お知らせを出す）。
   * 変更系の操作部品はパネル自身がロールで出し分ける（展開など閲覧の操作は残す。ファイルへのエクスポートは operator 以上）。
   */
  readonly adminOnlyEdit?: boolean
}

/** 認証の管理（admin のみ、認証が有効なときだけ出す）の設定サブタブ。 */
const AUTH_ADMIN_SUB_TABS: ReadonlySet<SettingsSubTabId> = new Set(['users', 'directories'])

function initialMountedMainTabs(): Set<MainTabId> {
  return new Set([parseAppHash(window.location.hash).tab])
}

function initialMountedSettingsSubTabs(): Set<SettingsSubTabId> {
  const parsed = parseAppHash(window.location.hash)
  return parsed.tab === 'settings' ? new Set([parsed.settingsSubTab]) : new Set()
}

/** アプリのルート。メインタブと設定サブタブで各パネルを切り替える。 */
export default function App() {
  const { tab, setTab, settingsSubTab, setSettingsSubTab } = useAppTabHashSync()
  const [mountedMainTabs, setMountedMainTabs] = useState<Set<MainTabId>>(initialMountedMainTabs)
  const [mountedSettingsSubTabs, setMountedSettingsSubTabs] = useState<Set<SettingsSubTabId>>(
    initialMountedSettingsSubTabs,
  )
  /** グラフのタブへ渡す条件の元（スナップショットまたは期間・vCenter の指定）。 */
  const [metricsReplaySource, setMetricsReplaySource] = useState<
    { item: IncidentTimelineManualSnapshotListItem } | { focus: MetricsFocus } | null
  >(null)
  const [metricsReplayNonce, setMetricsReplayNonce] = useState(0)
  const incidentsRef = useRef<IncidentsPanelHandle>(null)
  const [snapshotToOpen, setSnapshotToOpen] = useState<SnapshotToOpen | null>(null)
  const snapshotNonce = useRef(0)
  const [incidentToSummarize, setIncidentToSummarize] = useState<LlmIncident | null>(null)
  /** 材料の区画の「通知履歴に戻る」で戻る通知の行（通知履歴のパネルがフォーカスを移したら消す）。 */
  const [evidenceReturn, setEvidenceReturn] = useState<number | null>(null)
  /** チャットのタブへ渡す期間・vCenter。`nonce` が変わるたびにチャット側で差し替える。 */
  const [chatHandoff, setChatHandoff] = useState<ChatHandoffInput | null>(null)
  const chatHandoffNonce = useRef(0)
  const [appErr, setAppErr] = useState<string | null>(null)
  const [showHelp, setShowHelp] = useState(false)
  /** 対象の詳細に入る直前の画面の URL（Issue #553 の計画書 2.3）。URL を直接開いたときは null（「戻る」は概要へ）。 */
  const entityReturnHash = useRef<string | null>(null)
  /** 画面の「戻る」で移る先のタブ。移ったら、そのパネルの見出しへフォーカスを移す（計画書 2.3）。 */
  const focusAfterBack = useRef<MainTabId | null>(null)
  /** 同じタブの中で移ったとき（横断検索など）にも見出しへのフォーカスをやり直すための通し番号 */
  const [focusNonce, setFocusNonce] = useState(0)
  /** 見出しを待ち直す回数。横断検索からはまだ読み込んでいないパネル（遅延読み込み）へも移るので長く待つ */
  const focusAttempts = useRef(5)
  const { retention, configLoading } = useAppConfig(setAppErr)
  const { me, hasRole } = useAuth()
  const canChat = hasRole('operator')
  const llmSummary = useMemo(() => incidentLlmSummarySettings(retention, canChat), [retention, canChat])
  const isAdmin = hasRole('admin')
  const canManageDiagnostics = isAdmin && retention?.diagnostics_enabled === true
  // ユーザー管理と認証ディレクトリは admin のみ。認証が無効なサーバではログインがないので出さない
  const canManageUsers = isAdmin && me.auth_enabled
  const attentionStatus = useAttentionStatus()
  const attention = attentionStatus.attention

  // タブに出すアテンションドット。概要=直近24hの要注意イベント、通知履歴=firing 中のアラート
  const tabAttention: Partial<Record<MainTabId, boolean>> = {
    summary: (attention?.notable_events_last_24h ?? 0) > 0,
    alerts: (attention?.firing_alerts ?? 0) > 0,
  }

  useEffect(() => {
    // 権限のないタブ（URL の直接指定など）は概要に戻す
    if (tab === 'chat' && !canChat) {
      setTab('summary')
    }
  }, [canChat, setTab, tab])

  useEffect(() => {
    if (tab === 'settings' && AUTH_ADMIN_SUB_TABS.has(settingsSubTab) && !canManageUsers) {
      setSettingsSubTab('general')
    }
  }, [canManageUsers, setSettingsSubTab, settingsSubTab, tab])

  useEffect(() => {
    if (tab === 'settings' && settingsSubTab === 'diagnostics'
      && (!isAdmin || (!configLoading && !canManageDiagnostics))) {
      setSettingsSubTab('general')
    }
  }, [canManageDiagnostics, configLoading, isAdmin, setSettingsSubTab, settingsSubTab, tab])

  useEffect(() => {
    if (tab !== 'metrics') {
      setMetricsReplaySource(null)
    }
  }, [tab])

  useEffect(() => {
    const rememberReturn = (event: HashChangeEvent) => {
      if (parseAppHash(window.location.hash).tab !== 'entity') return
      const previous = hashOfUrl(event.oldURL)
      // 詳細画面の中で対象を移ったときは、最初に入る前の画面を覚えたままにする
      if (previous !== null && parseAppHash(previous).tab !== 'entity') entityReturnHash.current = previous
    }
    window.addEventListener('hashchange', rememberReturn)
    return () => window.removeEventListener('hashchange', rememberReturn)
  }, [])

  const backFromEntity = useCallback(() => {
    const next = entityReturnHash.current ?? buildAppHash('summary')
    focusAfterBack.current = parseAppHash(next).tab
    window.location.hash = next
    setShowHelp(false)
  }, [])

  /** 横断検索の候補を開く（Issue #552）。履歴に残し、移った先のパネルの見出しへフォーカスを移す。 */
  const navigateFromSearch = useCallback((hash: string) => {
    focusAfterBack.current = parseAppHash(hash).tab
    focusAttempts.current = 40
    if (window.location.hash === hash) {
      // 同じ URL を開き直しても hashchange は届かない。選び直したら条件を開いたときに戻せるよう、自分で送る
      window.dispatchEvent(new HashChangeEvent('hashchange', { oldURL: window.location.href, newURL: window.location.href }))
    } else {
      window.location.hash = hash
      // 詳細画面から、入る前の一覧と同じ URL を選んでも、戻りではなく開き直しとして取り込ませる
      markExplicitNavigation(window.location.hash)
    }
    setShowHelp(false)
    setFocusNonce((n) => n + 1)
  }, [])

  // 新しいアラートの件数（Issue #556）をページのタイトルに出し、設定が有効ならデスクトップにも通知する。
  // 概要か通知履歴のパネルが読み込みを終えたら件数は消える。通知を押すと、横断検索の候補と同じく開く
  useDocumentTitleCount(useNewAlertCount(attentionStatus, navigateFromSearch))

  useEffect(() => {
    // 押した「戻る」は隠れた詳細画面に残り、そのままだとフォーカスが body に落ちる。移った先のパネルの見出しへ移し、
    // 見出しが無ければタブのボタンへ移す。移る先は入る前に表示していた画面なので、パネルはふつう描画済みである。
    // 見出しを読み込みの後に出すパネルに備えて、少しだけ待ち直す
    const target = focusAfterBack.current
    if (target === null || tab !== target) return
    focusAfterBack.current = null
    const limit = focusAttempts.current
    focusAttempts.current = 5
    let attempts = 0
    let timer: number | undefined
    const tryFocus = () => {
      const current = document.activeElement
      // 待つ間に利用者が見えている場所へフォーカスを移したら触らない
      if (current !== null && current !== document.body && current.closest('[hidden]') === null) return
      if (focusPanelHeading(target)) return
      attempts += 1
      // 長く待つのは、パネルをまだ描いていない（遅延読み込みの途中）間だけ。描き終えて見出しが無ければすぐタブのボタンへ
      const panel = document.querySelector(`[${MAIN_TAB_PANEL_ATTRIBUTE}="${target}"]`)
      const loading = panel === null || panel.querySelector('[data-panel-loading]') !== null
      if (attempts < (loading ? limit : 5)) timer = window.setTimeout(tryFocus, limit > 5 ? 50 : 30)
      else focusActiveTabButton()
    }
    timer = window.setTimeout(tryFocus, 0)
    return () => window.clearTimeout(timer)
  }, [tab, focusNonce])

  const ensureMainTabMounted = (id: MainTabId) => {
    setMountedMainTabs((prev) => (prev.has(id) ? prev : new Set(prev).add(id)))
  }

  const ensureSettingsSubTabMounted = (id: SettingsSubTabId) => {
    ensureMainTabMounted('settings')
    setMountedSettingsSubTabs((prev) => (prev.has(id) ? prev : new Set(prev).add(id)))
  }

  useEffect(() => {
    ensureMainTabMounted(tab)
    if (tab === 'settings') {
      ensureSettingsSubTabMounted(settingsSubTab)
    }
    // hashchange 等で tab が変わったときもマウントを追従させる
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settingsSubTab, tab])

  const openMetricsReplay = useCallback(
    (source: NonNullable<typeof metricsReplaySource>) => {
      setMetricsReplaySource(source)
      setMetricsReplayNonce((n) => n + 1)
      setMountedMainTabs((prev) => (prev.has('metrics') ? prev : new Set(prev).add('metrics')))
      setTab('metrics')
      setShowHelp(false)
    },
    [setTab],
  )

  /** スナップショットをタイムラインで開く（インシデントから。通知履歴の「発火時の材料」からは通知の行の ID を付ける）。 */
  const openSnapshotInTimeline = useCallback((id: string, alertId?: number) => {
    setSnapshotToOpen({ id, nonce: ++snapshotNonce.current, alertId })
    setMountedMainTabs((prev) => (prev.has('timeline') ? prev : new Set(prev).add('timeline')))
    window.location.hash = buildAppHash('timeline')
    setTab('timeline')
    setShowHelp(false)
  }, [setTab])

  /** インシデントの詳細から、そのインシデントを選んでタイムラインの「LLM で要約」を開く（Issue #555 の PR F2b）。 */
  const openLlmSummary = useCallback((incident: LlmIncident) => {
    setIncidentToSummarize(incident)
    setMountedMainTabs((prev) => (prev.has('timeline') ? prev : new Set(prev).add('timeline')))
    window.location.hash = buildAppHash('timeline')
    setTab('timeline')
    setShowHelp(false)
  }, [setTab])
  const clearIncidentToSummarize = useCallback(() => setIncidentToSummarize(null), [])

  const clearSnapshotToOpen = useCallback(() => setSnapshotToOpen(null), [])

  const returnToAlertHistory = useCallback((alertId: number) => {
    setEvidenceReturn(alertId)
    setMountedMainTabs((prev) => (prev.has('alerts') ? prev : new Set(prev).add('alerts')))
    window.location.hash = buildAppHash('alerts')
    setTab('alerts')
    setShowHelp(false)
  }, [setTab])

  const clearEvidenceReturn = useCallback(() => setEvidenceReturn(null), [])

  const openChatWithRange = useCallback(
    (focus: ChatHandoff) => {
      const nonce = ++chatHandoffNonce.current
      setChatHandoff({ focus, nonce })
      setMountedMainTabs((prev) => (prev.has('chat') ? prev : new Set(prev).add('chat')))
      setTab('chat')
      setShowHelp(false)
    },
    [setTab],
  )
  /** チャットが引き継ぎを適用したら消す（チャットが作り直されても、古い引き継ぎを当て直さない）。 */
  const clearChatHandoff = useCallback(() => setChatHandoff(null), [])

  const selectMainTab = (next: TabRowId) => {
    ensureMainTabMounted(next)
    if (next === 'incidents' && tab === next) {
      incidentsRef.current?.showList()
    } else {
      setTab(next)
    }
    setShowHelp(false)
  }

  const selectSettingsSubTab = (next: SettingsSubTabId) => {
    ensureSettingsSubTabMounted(next)
    setSettingsSubTab(next)
    setShowHelp(false)
  }

  const mainTabs: MainTabConfig[] = useMemo(
    () => [
      {
        id: 'summary',
        label: '概要',
        panelLabel: '概要',
        render: (onError, active) => <SummaryPanel onError={onError} active={active} onNavigate={navigateFromSearch} />,
      },
      {
        id: 'timeline',
        label: 'タイムライン',
        panelLabel: 'タイムライン',
        render: (onError, active) => (
          <Suspense fallback={<p className="hint" data-panel-loading="">タイムラインを読み込み中…</p>}>
            <TimelinePanel
              onError={onError}
              active={active}
              snapshotToOpen={snapshotToOpen}
              onSnapshotOpenRequested={clearSnapshotToOpen}
              onBackToAlertHistory={returnToAlertHistory}
              onOpenSnapshotInMetrics={(item) => openMetricsReplay({ item })}
              onOpenInMetrics={(focus) => openMetricsReplay({ focus })}
              onOpenInChat={canChat ? openChatWithRange : undefined}
              onNavigate={navigateFromSearch}
              incidentLlmSummary={llmSummary}
              incidentToSummarize={incidentToSummarize}
              onIncidentToSummarizeTaken={clearIncidentToSummarize}
            />
          </Suspense>
        ),
      },
      {
        id: 'incidents',
        label: 'インシデント',
        panelLabel: 'インシデント',
        render: (_onError, active) => <IncidentsPanel active={active} canRunDiagnostics={canManageDiagnostics} ref={incidentsRef} onOpenSnapshot={openSnapshotInTimeline}
          onSummarize={llmSummary ? openLlmSummary : undefined} />,
      },
      {
        id: 'events',
        label: 'イベント',
        panelLabel: 'イベント一覧',
        render: (onError, active) => <EventsPanel onError={onError} active={active} />,
      },
      {
        id: 'logs',
        label: 'ログ',
        panelLabel: 'ログ検索',
        render: (onError, active) => <LogsPanel onError={onError} active={active} />,
      },
      {
        id: 'metrics',
        label: 'グラフ',
        panelLabel: 'グラフ',
        render: (onError) => (
          <Suspense fallback={<p className="hint" data-panel-loading="">グラフを読み込み中…</p>}>
            <MetricsPanel
              onError={onError}
              perfBucketSeconds={retention?.perf_sample_interval_seconds ?? 300}
              snapshotReplay={
                metricsReplaySource ? { ...metricsReplaySource, nonce: metricsReplayNonce } : null
              }
            />
          </Suspense>
        ),
      },
      {
        id: 'alerts',
        label: '通知履歴',
        panelLabel: '通知履歴',
        render: (onError, active) => (
          <AlertHistoryPanel onError={onError} active={active} onOpenEvidence={openSnapshotInTimeline}
            evidenceReturn={evidenceReturn} onEvidenceReturned={clearEvidenceReturn} />
        ),
      },
      {
        id: 'digests',
        label: 'ダイジェスト',
        panelLabel: 'ダイジェスト',
        render: (onError, active) => (
          <Suspense fallback={<p className="hint" data-panel-loading="">ダイジェストを読み込み中…</p>}>
            <DigestsPanel onError={onError} active={active} />
          </Suspense>
        ),
      },
      {
        id: 'chat',
        label: 'チャット',
        panelLabel: 'チャット',
        render: (onError, active) => (
          <Suspense fallback={<p className="hint" data-panel-loading="">チャットを読み込み中…</p>}>
            <ChatPanel onError={onError} handoff={chatHandoff} onHandoffApplied={clearChatHandoff} active={active} />
          </Suspense>
        ),
      },
      {
        // タブの並びには出さない（URL `#/entity/...` で開く。Issue #553）
        id: 'entity',
        label: '対象の詳細',
        panelLabel: '対象の詳細',
        render: (_onError, active) => (
          <Suspense fallback={<p className="hint" data-panel-loading="">対象の詳細を読み込み中…</p>}>
            <EntityDetailPanel
              active={active}
              onBack={backFromEntity}
              perfSampleIntervalSeconds={retention?.perf_sample_interval_seconds ?? null}
              eventRetentionDays={retention?.event_retention_days ?? null}
            />
          </Suspense>
        ),
      },
    ],
    [
      backFromEntity,
      canChat,
      canManageDiagnostics,
      clearEvidenceReturn,
      clearIncidentToSummarize,
      incidentToSummarize,
      llmSummary,
      openLlmSummary,
      clearSnapshotToOpen,
      chatHandoff,
      clearChatHandoff,
      metricsReplayNonce,
      metricsReplaySource,
      navigateFromSearch,
      openChatWithRange,
      evidenceReturn,
      openMetricsReplay,
      openSnapshotInTimeline,
      retention,
      returnToAlertHistory,
      snapshotToOpen,
    ],
  )
  // チャットは operator 以上（LLM の呼び出しを伴うため）
  const visibleMainTabs = mainTabs.filter((t) => t.id !== 'chat' || canChat)

  const settingsSubTabs: SettingsSubTabConfig[] = useMemo(
    () => [
      {
        id: 'general',
        label: '一般',
        panelLabel: '一般設定',
        render: () => <GeneralSettingsPanel />,
      },
      {
        id: 'vcenters',
        label: 'vCenter',
        panelLabel: 'vCenter 設定',
        adminOnlyEdit: true,
        render: (onError, active) => <VCentersPanel onError={onError} active={active} />,
      },
      {
        id: 'score_rules',
        label: 'スコアルール',
        panelLabel: 'スコアルール',
        adminOnlyEdit: true,
        render: (onError, active) => <ScoreRulesPanel onError={onError} active={active} />,
      },
      {
        id: 'event_type_guides',
        label: 'イベント種別ガイド',
        panelLabel: 'イベント種別ガイド',
        adminOnlyEdit: true,
        render: (onError, active) => <EventTypeGuidesPanel onError={onError} active={active} />,
      },
      {
        id: 'alerts',
        label: 'アラート',
        panelLabel: 'アラート設定',
        adminOnlyEdit: true,
        render: (onError, active) => (
          <AlertRulesPanel onError={onError} active={active} evidenceSettings={retention?.alert_evidence ?? null} />
        ),
      },
      {
        id: 'plugins',
        label: 'プラグイン',
        panelLabel: 'プラグイン管理',
        adminOnlyEdit: true,
        render: (onError, active) => <PluginsPanel onError={onError} active={active} />,
      },
      {
        id: 'diagnostics',
        label: '診断',
        panelLabel: '診断の設定',
        render: (_onError, active) => <DiagnosticsPanel active={active} />,
      },
      {
        id: 'users',
        label: 'ユーザー',
        panelLabel: 'ユーザー管理',
        render: (onError, active) => <UsersPanel onError={onError} active={active} />,
      },
      {
        id: 'directories',
        label: '認証ディレクトリ',
        panelLabel: '認証ディレクトリ',
        render: (onError, active) => <DirectoriesPanel onError={onError} active={active} />,
      },
      {
        id: 'chat_samples',
        label: 'チャット',
        panelLabel: 'チャット設定',
        render: (onError, active) => (
          <>
            <ChatSamplePromptsPanel onError={onError} active={active} />
            <ChatWebSearchPrefsPanel />
          </>
        ),
      },
    ],
    [retention?.alert_evidence],
  )

  const visibleSettingsSubTabs = settingsSubTabs.filter(
    (sub) => (sub.id !== 'diagnostics' || canManageDiagnostics)
      && (!AUTH_ADMIN_SUB_TABS.has(sub.id) || canManageUsers),
  )

  const helpEntry = resolveTabHelp(tab, settingsSubTab)

  return (
    <AppProviders>
      <div className="app">
        <header className="header">
          <div className="header__row">
            <img src="/favicon-small-light.svg" alt="" className="header__logo header__logo--light" width={44} height={44} />
            <img src="/favicon-small.svg" alt="" className="header__logo header__logo--dark" width={44} height={44} />
            <h1>vCenter Event Assistant</h1>
            <div className="header__actions">
              <GlobalSearch onNavigate={navigateFromSearch} />
              <button
                type="button"
                className="help-toggle-button"
                onClick={() => setShowHelp(!showHelp)}
                aria-label="使い方を表示"
              >
                <HelpIcon />
                <span>使い方を表示</span>
              </button>
              <UserMenu />
            </div>
          </div>
          {retention && (
            <p className="retention-hint">
              データ保持: イベント {retention.event_retention_days} 日 / メトリクス{' '}
              {retention.metric_retention_days} 日 / ログ {retention.log_retention_days} 日（サーバー設定）
            </p>
          )}
          {retention?.mock_mode === true && (
            <p className="mock-mode-banner" role="status">
              モックモード: 外部サービス（vCenter / SMTP / LLM / WEB 検索）には接続しません
            </p>
          )}
        </header>

        {appErr && (
          <div className="error-banner app-error-banner" role="alert">
            {appErr}
          </div>
        )}

        {showHelp && <TabHelpSection entry={helpEntry} />}

        <MainTabNavigation
          items={[
            ...visibleMainTabs
              .flatMap(({ id, label }) => {
                const rowId = TAB_ROW_IDS.find((row) => row === id)
                return rowId === undefined ? [] : [{ id: rowId, label, attention: tabAttention[rowId] }]
              }),
            { id: 'settings', label: '設定' },
          ]}
          activeTab={tab}
          onSelect={selectMainTab}
        />

        <main className="main">
          {mountedMainTabs.has('settings') && (
            <div
              className="settings-view"
              hidden={tab !== 'settings'}
              aria-hidden={tab !== 'settings'}
              {...{ [MAIN_TAB_PANEL_ATTRIBUTE]: 'settings' }}
            >
              <nav className="settings-subtabs" aria-label="設定">
                {visibleSettingsSubTabs.map((sub) => (
                  <button
                    key={sub.id}
                    type="button"
                    className={settingsSubTab === sub.id ? 'active' : undefined}
                    aria-current={settingsSubTab === sub.id ? 'page' : undefined}
                    onClick={() => selectSettingsSubTab(sub.id)}
                  >
                    <span className="tab-button__inner">
                      <SettingsSubTabIcon tabId={sub.id} />
                      <span className="tab-button__label">{sub.label}</span>
                    </span>
                  </button>
                ))}
              </nav>
              {visibleSettingsSubTabs.map(
                (sub) =>
                  mountedSettingsSubTabs.has(sub.id) && (
                    <div
                      key={sub.id}
                      hidden={tab !== 'settings' || settingsSubTab !== sub.id}
                      aria-hidden={tab !== 'settings' || settingsSubTab !== sub.id}
                    >
                      <PanelShell panelLabel={sub.panelLabel}>
                        {(onError) =>
                          sub.adminOnlyEdit && !isAdmin ? (
                            <>
                              <p className="readonly-notice" role="note">
                                閲覧のみです。この設定を変更できるのは管理者だけです。
                              </p>
                              {sub.render(onError, tab === 'settings' && settingsSubTab === sub.id)}
                            </>
                          ) : (
                            sub.render(onError, tab === 'settings' && settingsSubTab === sub.id)
                          )
                        }
                      </PanelShell>
                    </div>
                  ),
              )}
            </div>
          )}

          {/* 「この出来事を説明させる」（Issue #557）はチャットのタブと同じ条件で出す */}
          <ExplainInChatContext.Provider value={canChat ? openChatWithRange : null}>
            {visibleMainTabs.map(
              (t) =>
                mountedMainTabs.has(t.id) &&
                t.id !== 'settings' && (
                  <div key={t.id} hidden={tab !== t.id} aria-hidden={tab !== t.id} {...{ [MAIN_TAB_PANEL_ATTRIBUTE]: t.id }}>
                    <PanelShell panelLabel={t.panelLabel}>
                      {(onError) => t.render(onError, tab === t.id)}
                    </PanelShell>
                  </div>
                ),
            )}
          </ExplainInChatContext.Provider>
        </main>
      </div>
    </AppProviders>
  )
}
