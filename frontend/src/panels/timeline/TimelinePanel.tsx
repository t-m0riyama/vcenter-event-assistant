import './TimelinePanel.css'
import { AlarmHistoryView, type SavedAlarmSource } from '../alarms/AlarmHistory'
import { openAlarmHistory } from '../alarms/alarmHistoryAnchor'
import { useAlarmIntervals } from '../alarms/useAlarmIntervals'
import { CurrentAlarms } from '../alarms/AlarmPanels'
import { RunningTasks } from '../alarms/RunningTasks'

import { useCallback, useContext, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type ComponentProps } from 'react'
import { flushSync } from 'react-dom'

import { apiGet } from '../../api'
import type { IncidentTimelineManualSnapshotListItem } from '../../api/schemas'
import { pickAlarmClueConditions } from '../../api/schemas/incidentTimelineAlarmClues'
import { eventPatternsResponseSchema, type EventPatternsResponse } from '../../api/schemas/eventPatterns'
import { useAuth } from '../../auth/useAuth'
import { ButtonWithDisabledReason } from '../../components/ButtonWithDisabledReason'
import { validateApiRange } from '../../datetime/apiRangeLimit'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import type { ChatHandoff } from '../../hooks/chatHandoff'
import type { MetricsFocus } from '../../hooks/metricsReplay'
import { publishTimelineConditionShare, sharedConditionFromRequest } from '../../hooks/timelineConditionShare'
import { DEFAULT_TIMELINE_CONDITIONS, type TimelineConditions } from '../../routing/timelineHash'
import { entityDetailHash, entityRangeOf } from '../../routing/entityHash'
import { useTimelineSnapshots } from '../../hooks/useTimelineSnapshots'
import { useTimelineViewController } from '../../hooks/useTimelineViewController'
import { useIntervalWhenEnabled } from '../../hooks/useIntervalWhenEnabled'
import { AutoRefreshPreferencesContext } from '../../preferences/autoRefreshPreferencesContext'
import { IncidentLinkDialogProvider, type IncidentLinked } from '../incidents/IncidentLinkDialog'
import { type LlmIncident, TimelineLlmSummary } from './TimelineLlmSummary'
import { TimelineAutoRefreshNotice } from './TimelineAutoRefreshNotice'
import { TimelineClueSummary } from './TimelineClueSummary'
import { TimelineConditionBar } from './TimelineConditionBar'
import { TimelineInvestigationHeader, type InvestigationDestination, type InvestigationNextView, type TimelineResultNotice } from './TimelineInvestigationHeader'
import {
  draftTraceNotice,
  hasInvestigationTrace,
  INVESTIGATION_STEP_NAMES,
  investigationNextAction,
  investigationStepStates,
  isBlockedResult,
  staleNoticeText,
  staleShortText,
  staleStepsOnCommit,
  type EntityCandidateState,
  type InvestigationActionId,
  type InvestigationResult,
  type InvestigationStep,
} from './investigationSteps'
import { useInvestigationSteps, useNextActionAnnouncement } from './useInvestigationSteps'
import { createGuideLoader } from './eventTypeGuideLoader'
import { TimelineExportControls } from './TimelineExportControls'
import { TimelineEvidenceSection, type RecordedEvidence } from './TimelineEvidenceSection'
import { TIMELINE_VIEWER_REASON } from './timelineEvidence'
import { useTimelineExportActivity } from './useTimelineExportActivity'
import { ConfigChangesCard, TimelineHighlights } from './TimelineHighlights'
import { findSymptom, symptomTargetKind } from './symptoms'
import { TimelineSymptomGuide, type SymptomEmptyClues } from './TimelineSymptomGuide'
import type { SymptomCheckPlace } from './symptoms'
import { logScopeNote, logsNotCollectedReason } from './logScopeNotes'
import { emptyClueNotes } from './symptomEmptyClues'
import { SymptomStartButton } from '../../components/SymptomStart'
import { buildClueLinks, findClueLink, type ClueActions, type ClueTab } from './clueLinks'
import { matchHighlight, needsPatternEventTypes, pressedRows, type HighlightDescription, type HighlightRule } from './clueRows'
import { detectedPatternRows } from './clueSummary'
import { AlarmClueCards } from './AlarmClueCards'
import { useAlarmClues } from './useAlarmClues'
import { TimelineConfigDiffSection } from './TimelineConfigDiffSection'
import { SavedImpactSection, TimelineImpactSection } from './TimelineImpactSection'
import { SavedTopVmsSection, TimelineTopVmsSection } from './TimelineTopVmsSection'
import { SAVED_CONTEXT_TEXT, savedAlarmTotal, savedContextSection } from './timelineSavedContext'
import { TimelineItemList } from './TimelineItemList'
import { TimelineAlarmLanes } from './TimelineAlarmLanes'
import { TimelineItemMarkers, type ItemMarkerSelection } from './TimelineItemMarkers'
import { TimelineOverviewChart } from './TimelineOverviewChart'
import { TimelineSnapshotSection } from './TimelineSnapshotSection'
import type { SnapshotOpen, SnapshotToOpen } from './TimelineEvidenceView'
import { KIND_LABELS } from './timelineLabels'
import {
  createTimelineColumnTracker,
  isTimelineTargetInView,
  scrollTimelineTarget,
  type TimelineColumnTracker,
} from './timelineScroll'
import {
  conditionsFromViewRequest,
  defaultImpactTime,
  groupTimelineItemsByFilter,
  entityCandidates,
  isMetricOmitted,
  omittedKindLabels,
  nearestItemIdToAnchor,
  omittedSourceMessages,
  sortTimelineItems,
  TIMELINE_ITEM_FILTERS,
  unknownTimelineItemSources,
  type EntityCandidate,
  type TimelineItemFilter,
} from './timelineModel'

function goTo(target: HTMLElement | null, scrollTarget = target) {
  target?.focus({ preventScroll: true })
  scrollTimelineTarget(scrollTarget, 'start')
}

const ITEM_FILTER_LABELS: Record<TimelineItemFilter, string> = {
  all: 'すべて',
  notable: '重大・エラー・警告',
  config: '構成変更',
}

/** 時刻だけ（日付なし）。次にすることの文とボタンに使う。 */
function formatTimeOnly(iso: string, timeZone: string, withSeconds: boolean) {
  const date = new Date(parseApiUtcInstantMs(iso))
  if (Number.isNaN(date.getTime())) return '—'
  try {
    return new Intl.DateTimeFormat(undefined, { timeStyle: withSeconds ? 'medium' : 'short', timeZone }).format(date)
  } catch {
    return date.toISOString().slice(11, withSeconds ? 19 : 16)
  }
}

function timelineViewport() {
  if (window.innerWidth <= 768) return 'compact'
  return window.innerWidth <= 1023 ? 'narrow' : 'wide'
}

function isHiddenFocusTarget(element: Element) {
  return element.checkVisibility?.({ visibilityProperty: true }) === false || element.getClientRects().length === 0
}

/**
 * タイムライン: 開くと自動で読み込み、期間・対象・種別の条件を URL に持つ。
 */
/**
 * 自動で反映すると消えたり作り直されたりしうる場所。ここの中の部品に焦点がある間は、一覧を書き換えない（Issue #547）。
 * 一覧の行・手掛かりの候補とアラームの選択欄・影響範囲と負荷の高い VM（`.timeline-impact`）・構成の差分・
 * グラフの印・アラームの帯。固定の見出しや条件の欄のボタンは反映しても残るので含めない。
 */
const AUTO_REFRESH_VOLATILE_AREAS = [
  '.timeline-list', '.timeline-highlights', '.timeline-impact', '.timeline-config-diffs',
  '.timeline-item-markers', '.timeline-alarm-lanes',
].join(', ')

/** 値を入れる部品（input・textarea・select）か。入力の途中かを見る。ボタンの類の input は含めない。 */
function isEntryField(element: Element) {
  if (element instanceof HTMLTextAreaElement || element instanceof HTMLSelectElement) return true
  return element instanceof HTMLInputElement && !['button', 'submit', 'reset', 'image'].includes(element.type)
}

export function TimelinePanel({
  onError,
  onOpenSnapshotInMetrics,
  snapshotToOpen,
  onSnapshotOpenRequested,
  onBackToAlertHistory,
  onOpenInMetrics,
  onOpenInChat,
  onNavigate,
  incidentLlmSummary = null,
  incidentToSummarize = null,
  onIncidentToSummarizeTaken,
  active = true,
}: {
  onError: (e: string | null) => void
  snapshotToOpen?: SnapshotToOpen | null
  onSnapshotOpenRequested?: () => void
  /** 材料の区画の「通知履歴に戻る」。開いたときの通知の行の ID を渡す。 */
  onBackToAlertHistory?: (alertId: number) => void
  onOpenSnapshotInMetrics?: (item: IncidentTimelineManualSnapshotListItem) => void
  /** 行から「グラフで開く」。期間・vCenter・起点の目印を渡す。 */
  onOpenInMetrics?: (focus: MetricsFocus) => void
  /** チャットを開けるときに、表示中の期間と vCenter を渡す。 */
  onOpenInChat?: (handoff: ChatHandoff) => void
  /** このタブが表示中か。表示中のときだけ URL を書き、戻ったときに読み直す。 */
  active?: boolean
  /** 症状から調査を始めるときの画面の移り方（App の横断検索と同じ）。無ければハッシュを書き換える。 */
  onNavigate?: (hash: string) => void
  /** インシデントの LLM の要約の区画の設定（operator 以上で、機能が使えるときだけ。null なら出さない。Issue #555）。 */
  incidentLlmSummary?: { timeoutSeconds: number } | null
  /** インシデントの詳細から渡された、「LLM で要約」で選ぶインシデント。受け取ったら `onIncidentToSummarizeTaken` を呼ぶ。 */
  incidentToSummarize?: LlmIncident | null
  onIncidentToSummarizeTaken?: () => void
}) {
  const canChat = useAuth().hasRole('operator')
  /** 保存結果から外れる直前に呼ぶ（4.3）。最新の描画で数えた調査の跡で、要確認を付けるかを決める。 */
  const leaveSaved = useRef<() => void>(() => {})
  const onLeaveSaved = useCallback(() => leaveSaved.current(), [])
  const c = useTimelineViewController(onError, { active, onLeaveSaved })
  const sharedRequest = c.loadedRequest
  const showingSaved = c.savedView !== null
  useEffect(() => {
    // 読み込んだ条件をほかのタブの「タイムラインの条件を使う」へ渡す（Issue #549）。外れても消さない。
    publishTimelineConditionShare(
      showingSaved ? { status: 'saved' }
        : sharedRequest ? { status: 'loaded', condition: sharedConditionFromRequest(sharedRequest) }
          : { status: 'none' },
    )
  }, [sharedRequest, showingSaved])
  const resultsRef = useRef<HTMLDivElement>(null)
  const headerRef = useRef<HTMLElement>(null)
  const focusedControl = useRef<{ target: Element; inResults: boolean } | null>(null)
  const focusBeforeResize = useRef<HTMLElement | null>(null)
  const headerFocusBeforeResize = useRef<HTMLElement | null>(null)
  const subscribeToWorkbenchWidth = useCallback((onChange: () => void) => {
    let previous = timelineViewport()
    const onResize = () => {
      const viewport = timelineViewport()
      if (viewport === previous) return
      const focused = document.activeElement
      const lastFocus = focusedControl.current?.target
      // メディアクエリで隠れた時点ですでにフォーカスが外れた場合も、元の操作を拾う。
      const headerFocus = focused === document.body && lastFocus instanceof HTMLElement && isHiddenFocusTarget(lastFocus)
        ? lastFocus : focused
      headerFocusBeforeResize.current = headerFocus instanceof HTMLElement && headerRef.current?.contains(headerFocus)
        ? headerFocus : null
      if (viewport === 'wide' || previous === 'wide') {
        focusBeforeResize.current = focused instanceof HTMLElement && resultsRef.current?.contains(focused) ? focused : null
      }
      previous = viewport
      onChange()
    }
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [])
  const viewport = useSyncExternalStore(subscribeToWorkbenchWidth, timelineViewport)
  const narrowWorkbench = viewport !== 'wide'
  const workbenchColumnClass = narrowWorkbench ? '' : ' timeline-workbench__column'
  useLayoutEffect(() => {
    // DOM の移動だけで外れたフォーカスを戻す。別の操作に移った場合はそのままにする。
    const focused = focusBeforeResize.current
    focusBeforeResize.current = null
    const headerFocus = headerFocusBeforeResize.current
    headerFocusBeforeResize.current = null
    const header = headerRef.current
    const currentFocus = document.activeElement
    // 主操作を別の行に作り直したり、メニューを CSS で隠したりしたら、現在の段から操作を続ける。
    if (active && headerFocus && header &&
      (currentFocus === document.body || (currentFocus === headerFocus && isHiddenFocusTarget(headerFocus)))) {
      const menu = header.querySelector<HTMLDetailsElement>('.timeline-investigation-header__menu')
      if (menu) menu.open = false
      const target = viewport === 'compact'
        ? menu?.querySelector('summary')
        : header.querySelector<HTMLElement>('.timeline-investigation-header__steps [aria-current="step"]')
      target?.focus({ preventScroll: true })
      return
    }
    if (active && focused?.isConnected && currentFocus === document.body) {
      focused.focus({ preventScroll: true })
    }
  }, [active, viewport])
  const [alarmRefreshRevision, setAlarmRefreshRevision] = useState(0)
  const refresh = () => {
    c.refresh()
    setAlarmRefreshRevision((revision) => revision + 1)
  }
  const snapshots = useTimelineSnapshots({
    onError,
    vcenterId: c.conditions.vcenterId,
    loadedRange: c.loadedRange,
    loadedRequest: c.loadedRequest,
    applyConditions: c.applySnapshotConditions,
    applyViewRequest: c.applyViewRequest,
    showSavedResult: c.showSavedResult,
    getIntent: c.getIntent,
  })
  const requestedSnapshot = useRef<number | null>(null)
  const { select: selectSnapshot } = snapshots
  // スナップショットを開く頼みの入口（一覧の行・インシデント・通知履歴から）。どの経路も同じ処理を通り、開くたびに n を進める
  // （閉じた材料の区画をまた出す・保存結果の知らせへフォーカスを移す。通知履歴からは材料の区画の見出しへ移す）
  const [snapshotOpen, setSnapshotOpen] = useState<SnapshotOpen | null>(null)
  const openSnapshot = useCallback((source: IncidentTimelineManualSnapshotListItem | string, alertId?: number) => {
    const id = typeof source === 'string' ? source : source.snapshot_id
    setSnapshotOpen((previous) => ({ id, n: (previous?.n ?? 0) + 1, alertId }))
    void selectSnapshot(source)
  }, [selectSnapshot])
  useEffect(() => {
    if (!active || !snapshotToOpen || requestedSnapshot.current === snapshotToOpen.nonce) return
    requestedSnapshot.current = snapshotToOpen.nonce
    // eslint-disable-next-line react-hooks/set-state-in-effect -- ほかのタブからの頼みを、一覧の行と同じ入口で受ける
    openSnapshot(snapshotToOpen.id, snapshotToOpen.alertId)
    onSnapshotOpenRequested?.()
  }, [active, snapshotToOpen, openSnapshot, onSnapshotOpenRequested])
  const [expandedIds, setExpandedIds] = useState<ReadonlySet<string>>(new Set())
  const [itemFilter, setItemFilter] = useState<TimelineItemFilter>('all')
  const [reveal, setReveal] = useState<{ id: string; nonce: number; expand: boolean; block?: 'center' } | null>(null)
  const revealNonce = useRef(0)
  const measureLastRow = useRef<() => void>(() => {})
  // 一覧が行へ移る（reveal を処理する）のは描画のあとの effect。移ったらすぐ測り直し、
  // スクロールのイベントを待つ間に「確かめていた行に戻る」を一瞬出さない。
  const onRevealed = useCallback(() => measureLastRow.current(), [])
  /**
   * 一覧の強調。元の選択の記述（行 ID と当て方）で持ち、条件を変えても縮めず・消さずに、
   * 描画のたびに表示中の一覧と照らし合わせる（6.5）。
   */
  const [markerHighlight, setMarkerHighlight] = useState<HighlightDescription & {
    kindLabel: string
    rangeLabel?: string
    clueKey?: string
    snapshotId: string | undefined
    /**
     * 押したときに表示していた結果の条件。同じ条件のまま行が消えたのか、条件を変えたのかで、当たらないときの知らせを分ける。
     * 再集計中は前の結果の上で押すので、要求した条件ではなく読み込んだ結果の条件で比べる。
     */
    loadedConditionsKey: string | null
    lastMovedId: string
  } | null>(null)
  const [guideLoader] = useState(createGuideLoader)
  const [patternDefinitions, setPatternDefinitions] = useState<EventPatternsResponse>([])
  const requestedPatternDefinitions = useRef(false)
  const exportActivity = useTimelineExportActivity()
  const itemsHeadingId = useId()
  const itemFilterNotesId = useId()
  const unavailableOverviewHeadingId = useId()
  const highlightsHeadingId = useId()
  const targetHeadingId = useId()
  const recordsId = useId()
  const nowHeadingId = useId()
  const snapshotBanner = useRef<HTMLElement>(null)
  const focusedSnapshot = useRef<typeof c.savedView | string>(null)
  const itemsHeading = useRef<HTMLHeadingElement>(null)
  const allItemsFilterButton = useRef<HTMLButtonElement>(null)
  const itemsSection = useRef<HTMLElement>(null)
  const highlightBanner = useRef<HTMLDivElement>(null)
  const leftRecalculationNotice = useRef<HTMLParagraphElement>(null)
  const overviewHeading = useRef<HTMLHeadingElement>(null)
  const targetSection = useRef<HTMLHeadingElement>(null)
  const recordsHeading = useRef<HTMLHeadingElement>(null)
  const currentDestinationHeading = useRef<HTMLElement | null>(null)
  /** 2 列の作業台で（1 列には列が無い）、今の段の列が固定の見出しのすぐ下に接していたかを覚える。 */
  const columnTracker = useRef<TimelineColumnTracker | null>(null)
  const loadingRef = useRef(c.loading)
  useLayoutEffect(() => {
    loadingRef.current = c.loading
  })
  /**
   * 調査条件の欄の開閉（Issue #544）。null は自動（769px 以上では結果が出るまでと失敗の間だけ開き、768px 以下では畳む）。
   * 'open'・'closed' は利用者か画面の操作で決めたもの。条件の読み込みが済んだら自動に戻す（下の settled の処理）。
   */
  const [conditionsChoice, setConditionsChoice] = useState<'open' | 'closed' | null>(null)
  const setCompactConditionsOpen = (open: boolean) => setConditionsChoice(open ? 'open' : 'closed')
  /** 畳んだときに焦点が欄の中（隠れる操作）にあったら、「条件を表示」へ移す要求（Issue #544）。 */
  const [conditionsFocusReturn, setConditionsFocusReturn] = useState(0)
  const focusEntityInputAfterRender = useRef(false)
  const [entityFocusRequest, setEntityFocusRequest] = useState(0)
  /**
   * 条件の欄の中へフォーカスを移す。狭い幅では候補や対象の欄が条件の欄の見出しから離れるので、
   * 固定の見出しの下に見えていなければ画面に出す。
   */
  const focusInConditions = (target: HTMLElement | null | undefined) => {
    if (!target) return
    target.focus({ preventScroll: true })
    const header = headerRef.current
    if (header && !isTimelineTargetInView(target, header)) target.scrollIntoView?.({ block: 'center' })
  }
  const focusInConditionsRef = useRef(focusInConditions)
  useLayoutEffect(() => {
    focusInConditionsRef.current = focusInConditions
  })
  useLayoutEffect(() => {
    if (!focusEntityInputAfterRender.current) return
    focusEntityInputAfterRender.current = false
    // 対象の候補があれば先頭の候補へ、なければ対象の欄へ移す（4.4）。
    const section = conditionsRef.current
    focusInConditionsRef.current(section?.querySelector<HTMLElement>('.timeline-bar__candidates button')
      ?? section?.querySelector<HTMLInputElement>('input[type="search"]'))
  }, [entityFocusRequest])
  const conditionsRef = useRef<HTMLElement>(null)
  const conditionsHeading = useRef<HTMLHeadingElement>(null)
  const statusRef = useRef<HTMLSpanElement>(null)
  const highlightsHeading = useRef<HTMLHeadingElement>(null)
  const nowHeading = useRef<HTMLHeadingElement>(null)
  const alarmPickerRef = useRef<HTMLSelectElement>(null)
  const [clueTab, setClueTab] = useState<ClueTab>('detection')
  // 症状から開いたら（同じ症状を選び直したときも）、その症状で最初に見る手掛かりのタブを開く（Issue #554）。
  const symptomStartRef = useRef<HTMLButtonElement>(null)
  const [appliedSymptomNonce, setAppliedSymptomNonce] = useState(0)
  if (c.symptomNonce !== appliedSymptomNonce) {
    setAppliedSymptomNonce(c.symptomNonce)
    const symptomTab = findSymptom(c.symptom)?.clueTab
    if (symptomTab) setClueTab(symptomTab)
  }
  const pendingClueKey = useRef<string | null>(null)
  const clearClueEmphasis = useRef<(() => void) | undefined>(undefined)
  useEffect(() => () => clearClueEmphasis.current?.(), [])
  const [alarmSelection, setAlarmSelection] = useState<{ id: string; requestKey: string } | null>(null)
  const [dismissedEntry, setDismissedEntry] = useState<number | null>(null)
  const dismissEntryEmphasis = useCallback(() => setDismissedEntry(c.entryNonce), [c.entryNonce])
  const showEntryEmphasis = dismissedEntry !== c.entryNonce

  useEffect(() => {
    const panel = headerRef.current?.parentElement
    if (!active || !panel || !showEntryEmphasis || c.entry === 'direct') return
    // 読み込みを待っている間の操作も数える。スクロール・フォーカス・幅の変更では外さない。
    const onClick = (event: MouseEvent) => {
      if (!(event.target instanceof Element)) return
      const control = event.target.closest('button, summary, a[href], [role="application"]')
      if (control && !control.hasAttribute('data-preserve-entry-emphasis')) dismissEntryEmphasis()
    }
    const onChartKey = (event: KeyboardEvent) => {
      if (event.target instanceof Element && event.target.closest('[role="application"]') &&
        ['ArrowLeft', 'ArrowRight', 'Home', 'End', 'Enter'].includes(event.key)) dismissEntryEmphasis()
    }
    panel.addEventListener('click', onClick, true)
    panel.addEventListener('change', dismissEntryEmphasis, true)
    panel.addEventListener('input', dismissEntryEmphasis, true)
    panel.addEventListener('keydown', onChartKey, true)
    return () => {
      panel.removeEventListener('click', onClick, true)
      panel.removeEventListener('change', dismissEntryEmphasis, true)
      panel.removeEventListener('input', dismissEntryEmphasis, true)
      panel.removeEventListener('keydown', onChartKey, true)
    }
  }, [active, c.entry, dismissEntryEmphasis, showEntryEmphasis])

  useLayoutEffect(() => {
    const header = headerRef.current
    const panel = header?.parentElement
    if (!active || !header || !panel) return
    const tabs = panel.closest('.app')?.querySelector<HTMLElement>('.tabs')
    const page = document.documentElement
    const tracker = createTimelineColumnTracker({
      header,
      getHeading: () => currentDestinationHeading.current,
      isLoading: () => loadingRef.current,
      // 固定されて 1 行に縮めた見出し（Issue #546、TimelineInvestigationHeader の data-condensed）。
      isCondensed: () => header.hasAttribute('data-condensed'),
      onHeaderHeight: (headerHeight) => {
        const tabsHeight = Math.ceil(tabs?.getBoundingClientRect().height ?? 0) || tabs?.offsetHeight || 0
        if (headerHeight) panel.style.setProperty('--timeline-header-height', `${headerHeight}px`)
        if (tabsHeight) panel.style.setProperty('--timeline-tabs-height', `${tabsHeight}px`)
        // 列の上端をページに合わせるときに、固定バーの高さを空ける。
        if (!narrowWorkbench && headerHeight) {
          page.style.setProperty('--timeline-page-scroll-padding', `${tabsHeight + headerHeight}px`)
        }
      },
    })
    columnTracker.current = tracker
    // 見出しの高さが変わったら、段 3 で戻った行を読んでいるときのように段の見出しが列の中で上へ送られていると、上では合わせない。
    // そのときも、見出しに接していた列が伸びた見出しの裏に入ったら、入った分だけページを戻す（列の中の位置は変えない）。
    // 列の位置で決めるので、結果が替わったときの戻しと同じ描画で重なっても二重には動かない。
    const updateScrollOffsets = () => tracker.syncHeader()
    const rememberColumn = () => tracker.pageScrolled()
    updateScrollOffsets()
    // ほかのタブから戻ったときは、離れる前の位置ではなく今の位置を覚え直す。
    tracker.remember()
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(updateScrollOffsets)
    observer?.observe(header, { box: 'border-box' })
    if (tabs) observer?.observe(tabs, { box: 'border-box' })
    // 列の中のスクロールでは列の上端は動かないので、ページのスクロールだけを聞く。
    window.addEventListener('scroll', rememberColumn, { passive: true })
    return () => {
      observer?.disconnect()
      window.removeEventListener('scroll', rememberColumn)
      columnTracker.current = null
      if (!narrowWorkbench) page.style.removeProperty('--timeline-page-scroll-padding')
    }
  }, [active, narrowWorkbench])

  useEffect(() => {
    if (!active) return
    const rememberFocus = (event: FocusEvent) => {
      const target = event.target
      focusedControl.current = target instanceof Element && [
        conditionsRef.current, headerRef.current, resultsRef.current,
      ].some((section) => section?.contains(target))
        ? { target, inResults: resultsRef.current?.contains(target) ?? false }
        : null
    }
    const forgetVisibleFocus = (event: FocusEvent) => {
      const control = focusedControl.current
      if (!control || event.target !== control.target) return
      const { target } = control
      // Chromium は DOM から外す直前に focusout を送る。削除と React のレイアウト effect を待つ。
      queueMicrotask(() => {
        if (focusedControl.current === control && target.isConnected &&
          document.activeElement !== target && !isHiddenFocusTarget(target)) {
          focusedControl.current = null
        }
      })
    }
    document.addEventListener('focusin', rememberFocus)
    document.addEventListener('focusout', forgetVisibleFocus)
    return () => {
      document.removeEventListener('focusin', rememberFocus)
      document.removeEventListener('focusout', forgetVisibleFocus)
      focusedControl.current = null
    }
  }, [active])

  useLayoutEffect(() => {
    const control = focusedControl.current
    if (!active || !control || control.target.isConnected || document.activeElement !== document.body) return
    // 読み込み後に案内の開閉ボタンや「詳しく」が消えた場合も、見出しの状態の行に移す。
    focusedControl.current = null
    const fallback = control.inResults && c.data
      ? itemsHeading.current ?? statusRef.current
      : statusRef.current
    fallback?.focus({ preventScroll: true })
  })

  const focusedOpen = useRef(0)
  useEffect(() => {
    const snapshot = c.savedView ?? c.notice
    // 開き直したとき（知らせの文が前と同じでも）も、知らせへ移す。一覧の行・インシデントのどちらから開いても同じ。
    // 通知履歴から開いたときは材料の区画の見出しへ移すので、後から届く知らせに奪わせない
    const opened = snapshotOpen?.n ?? 0
    if (!active || (focusedSnapshot.current === snapshot && focusedOpen.current === opened)) return
    focusedSnapshot.current = snapshot
    focusedOpen.current = opened
    if (snapshot && snapshotOpen?.alertId === undefined) snapshotBanner.current?.focus()
  }, [active, c.savedView, c.notice, snapshotOpen])
  const setSnapshotBanner = useCallback((element: HTMLElement | null) => {
    snapshotBanner.current = element
  }, [])

  const { data } = c
  const renderedResult = useRef({ data, requestedKey: c.requestedConditionsKey })
  useLayoutEffect(() => {
    const previous = renderedResult.current
    const tracker = columnTracker.current
    if (previous.data !== data) {
      renderedResult.current = { data, requestedKey: c.requestedConditionsKey }
      // 件数の推移などの列の上の欄は、結果の有無で高さが変わる。固定の見出しの高さが同じでも列が動く。
      // 同じ条件の読み直し（「更新」「再読み込み」とその失敗）では、動いた分だけ戻す。
      // 条件を変えた結果や保存結果（要求した条件の鍵が無い）では、利用者は新しい結果を見に行くので、
      // 列が見出しの裏へ引き上げられたとき（条件を変えた読み込みの失敗など）だけ戻す。
      const sameRequest = previous.requestedKey !== null && previous.requestedKey === c.requestedConditionsKey
      if (active) tracker?.restoreAfterResult(sameRequest)
    }
    // 読み込みが終わったら、結果が替わらない失敗でも、見出しの縮みによる追跡を終える（戻したあとに行う）。
    if (!c.loading) tracker?.finishLoading()
  }, [active, data, c.requestedConditionsKey, c.loading])
  const [reaggregatingSaved, setReaggregatingSaved] = useState(false)
  if (reaggregatingSaved && (c.error || data !== null)) setReaggregatingSaved(false)
  const recalculating = c.loading && data !== null
  const recalculationNotice = '再集計中…（表示は前の結果のまま）'
  const exportSource = c.savedView
    ? { snapshotId: c.savedView.snapshotId }
    : data && c.loadedRequest ? { request: c.loadedRequest } : null
  const { entityMoid, vcenterId } = c.conditions
  const showImpact = !c.urlIssue && validateApiRange(c.resolvedRange) === null && entityMoid && vcenterId
  const { configDiffQuery } = c
  const impactRange = c.loadedRange ?? c.resolvedRange
  // 期間と vCenter・対象は、読み込みが終わった要求から一緒に取る（片方だけ前の読み込みのままにしない）。
  const alarmLoading = !c.savedView && !c.urlIssue && c.impactTimelineState === 'pending'
  const alarmFromRequest = !c.savedView && c.loadedRequest !== null && c.impactTimelineState === 'ready'
  const alarmScope = alarmFromRequest && c.loadedRequest
    ? {
      vcenterId: c.loadedRequest.vcenter_id ?? '',
      entityMoid: c.loadedRequest.entity_moid ?? null,
      period: { from: c.loadedRequest.from, to: c.loadedRequest.to },
    }
    : { vcenterId, entityMoid, period: impactRange }
  const alarmPeriod = c.urlIssue || validateApiRange(alarmScope.period) !== null ? null : alarmScope.period
  // 保存した結果に区間があれば、その区間を表とグラフの帯に使い、現在の記録を引き直さない（Issue #578 の PR G2）
  const savedResult = c.savedView ? data : null
  const savedAlarmSection = savedContextSection(savedResult, 'alarm_intervals')
  const savedIntervals = savedResult?.alarm_intervals
  const savedAlarms: SavedAlarmSource | undefined = savedAlarmSection.kind === 'saved' && savedIntervals
    ? { kind: 'saved', intervals: savedIntervals }
    : savedAlarmSection.kind === 'legacy' ? { kind: 'legacy' }
      : savedAlarmSection.kind === 'live' ? undefined
        : { kind: 'message', text: savedAlarmSection.kind === 'absent' ? savedAlarmSection.text : SAVED_CONTEXT_TEXT.omitted }
  const fromSavedAlarms = savedAlarms !== undefined && savedAlarms.kind !== 'legacy'
  const savedAlarmPage = useMemo(() => {
    if (!fromSavedAlarms) return null
    const items = savedIntervals?.items ?? []
    const red = items.filter(({ max_severity: severity }) => severity === 'red').length
    const page = savedIntervals ? { items, next_cursor: null, red_count: red, yellow_count: items.length - red } : null
    return { path: null, data: page, error: false, loading: false, lastData: page, lastArrivedData: page }
  }, [fromSavedAlarms, savedIntervals])
  // 表とグラフの帯で、同じ 1 ページ目を使う（同じ要求を二重に出さない）
  const liveAlarmPage = useAlarmIntervals(
    {
      vcenterId: alarmScope.vcenterId, entityMoid: alarmScope.entityMoid, period: alarmPeriod, loading: alarmLoading,
      active: active && savedAlarmPage === null,
      keepWhilePeriodAdvances: c.quietRefresh,
    },
    alarmRefreshRevision,
  )
  const alarmPage = savedAlarmPage ?? liveAlarmPage
  const savedImpact = savedContextSection(savedResult, 'impact')
  const savedTopVms = savedContextSection(savedResult, 'top_vms')
  // 保存した区間は上限で切れていることがあるので、件数は保存した全件数を使う
  const alarmCount = fromSavedAlarms && savedIntervals ? savedAlarmTotal(savedIntervals)
    : (alarmPage.lastData?.red_count ?? 0) + (alarmPage.lastData?.yellow_count ?? 0)
  // アラームの欄の失敗は role="alert" で読み上げる。読み込みの失敗の帯（role="alert"）が出ている間だけ外し、同じ失敗を
  // 二重に読み上げない。アラームの要求は帯を出さないので、アラームだけが失敗したときは欄で読み上げる（frontend.md）
  const alarmAnnounceError = c.error === null
  const clueConditions = c.loadedRequest ? pickAlarmClueConditions(c.loadedRequest) : null
  const alarmSelectionKey = JSON.stringify(clueConditions)
  // 選択中は、次のページを受け取るまで最後に取得できた候補を保つ。
  const alarmOptionsPage = alarmSelection ? alarmPage.lastArrivedData : alarmPage.lastData
  const selectableAlarms = c.savedView ? [] : alarmOptionsPage?.items ?? []
  const selectedAlarm = alarmSelection?.requestKey === alarmSelectionKey
    ? selectableAlarms.find((alarm) => alarm.id === alarmSelection.id)
    : undefined
  const clueConditionsChanged = clueConditions !== null && alarmSelection?.requestKey !== alarmSelectionKey
  const alarmDisappeared = alarmPage.data !== null
    && !alarmPage.data.items.some((alarm) => alarm.id === alarmSelection?.id)
  if (alarmSelection && (c.savedView || clueConditionsChanged || alarmDisappeared)) setAlarmSelection(null)
  const selectAlarm = (id: string) => setAlarmSelection(id ? { id, requestKey: alarmSelectionKey } : null)
  const pickAlarm = (id: string) => {
    if (id) markDone('clues')
    selectAlarm(id)
  }
  const returnToPeriodClues = () => {
    selectAlarm('')
    // 選択を外すと候補は lastData に切り替わる。取得に失敗した場合は選択欄も消える。
    const target = alarmPage.lastData?.items.length ? alarmPickerRef.current : highlightsHeading.current
    target?.focus()
  }
  const alarmClues = useAlarmClues(
    selectedAlarm?.id ?? null,
    c.loadedRequest,
    !active || c.impactTimelineState === 'pending',
  )
  const openAlarmClues = (id: string) => {
    pickAlarm(id)
    scrollTimelineTarget(highlightsHeading.current, 'start')
    alarmPickerRef.current?.focus({ preventScroll: true })
  }
  const alarmLaneNotes: string[] = []
  // アラームは vCenter と moid の組でしか絞れない。対象名だけ（または vCenter なしの moid）で絞っているときは、
  // 対象で絞られていないアラームが並ぶ
  const alarmEntityName = alarmFromRequest ? c.loadedRequest?.entity : c.conditions.entity.trim()
  const alarmFilteredByMoid = Boolean(alarmScope.vcenterId && alarmScope.entityMoid)
  if (!alarmFilteredByMoid && (alarmEntityName || alarmScope.entityMoid)) {
    alarmLaneNotes.push('アラームは対象では絞っていません（vCenter と moid の指定が必要です）。')
  }
  if (fromSavedAlarms) {
    alarmLaneNotes.push(savedIntervals && savedAlarmTotal(savedIntervals) > savedIntervals.items.length
      ? `保存の時点の区間です（全 ${savedAlarmTotal(savedIntervals)} 件のうち ${savedIntervals.items.length} 件を保存しています）。`
      : '保存の時点の区間です。')
  }
  else if (c.savedView) alarmLaneNotes.push('保存時点ではなく、現在の記録から取得しています。')
  const impactPeriod = c.impactTimelineState === 'ready' || c.impactTimelineState === 'unprocessable' ? {
    ...impactRange,
    anchor: c.conditions.anchor,
    defaultAt: defaultImpactTime(
      impactRange.from,
      data?.anchor_utc ?? c.conditions.anchor,
      data?.highlights.first_signal?.timestamp_utc,
    ),
  } : null
  const needsPatternDefinitions = useMemo(() => Boolean(data && (
    data.highlights.omitted_patterns.length > 0
    || detectedPatternRows(data.highlights).rows
      .some((row) => needsPatternEventTypes(row.kind === 'group' ? row.group : row.detection, data.items))
  )), [data])
  useEffect(() => {
    if (!needsPatternDefinitions || requestedPatternDefinitions.current) return
    requestedPatternDefinitions.current = true
    void apiGet<unknown>('/api/event-patterns')
      .then((raw) => setPatternDefinitions(eventPatternsResponseSchema.parse(raw)))
      .catch(() => {
        // 定義が読めないときも、注記にはパターンの ID を出す。
      })
  }, [needsPatternDefinitions])
  const patternTitles = useMemo(() => new Map(patternDefinitions.map(({ id, title }) => [id, title])), [patternDefinitions])
  const patternEventTypes = useMemo(() => new Map(patternDefinitions.map(({ id, steps }) => [
    id, new Set(steps.flatMap(({ event_types }) => event_types)),
  ])), [patternDefinitions])

  const sortedItems = useMemo(() => (data ? sortTimelineItems(data.items, c.sortOrder) : []), [data, c.sortOrder])
  const itemsByFilter = useMemo(() => groupTimelineItemsByFilter(sortedItems), [sortedItems])
  const visibleItems = itemsByFilter[itemFilter]
  // 一覧が外れたら、次に作り直した一覧へ前回の移動を持ち越さない。
  if (visibleItems.length === 0 && reveal) setReveal(null)
  const visibleIds = useMemo(() => new Set(visibleItems.map(({ id }) => id)), [visibleItems])
  const listedIds = useMemo(() => new Set(data?.items.map((i) => i.id) ?? []), [data])
  const snapshotId = c.savedView?.snapshotId
  // 強調を応答を待たずに消すのは、保存結果と通常の表示を行き来したときだけ（6.5）。条件を変えても消さない。
  const shownHighlight = markerHighlight?.snapshotId === snapshotId ? markerHighlight : null
  if (markerHighlight && !shownHighlight) setMarkerHighlight(null)
  // 元の記述は縮めず、表示中の一覧と ID か当て方で照らし合わせる。読み込みに失敗して応答が無い間は、出す行が無いだけで記述は保つ。
  const highlightIds = shownHighlight?.ids
  const highlightRule = shownHighlight?.rule
  const matchedItems = useMemo(
    () => (data && highlightIds && highlightRule
      ? matchHighlight({ ids: highlightIds, rule: highlightRule }, data, { items: sortedItems, patternEventTypes })
      : []),
    [data, sortedItems, highlightIds, highlightRule, patternEventTypes],
  )
  const highlightMissing = shownHighlight !== null && data !== null && matchedItems.length === 0
  const highlightedItems = matchedItems.filter(({ id }) => visibleIds.has(id))
  const highlightedCount = highlightedItems.reduce((total, item) => total + item.count, 0)
  const hiddenHighlightCount = matchedItems.length - highlightedItems.length
  const bannerVisible = matchedItems.length > 0 || highlightMissing || recalculating
  // 行の移動（lastMovedId）だけでは作り直さない（帯の高さの測り直しの鍵にもなる）。
  const highlightedRowIds = useMemo(
    () => (highlightIds ? new Set(matchedItems.map(({ id }) => id)) : undefined),
    [matchedItems, highlightIds],
  )
  useLayoutEffect(() => {
    if (!active) return
    const banners = [bannerVisible ? highlightBanner.current : null, narrowWorkbench ? null : leftRecalculationNotice.current]
      .filter((banner) => banner !== null)
    const measure = () => {
      for (const banner of banners) {
        banner.parentElement?.style.setProperty('--timeline-highlight-height', `${banner.offsetHeight}px`)
      }
    }
    measure()
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure)
    for (const banner of banners) observer?.observe(banner, { box: 'border-box' })
    const columns = banners.map((banner) => banner.parentElement)
    return () => {
      observer?.disconnect()
      for (const column of columns) column?.style.removeProperty('--timeline-highlight-height')
    }
  }, [active, bannerVisible, highlightedRowIds, hiddenHighlightCount, highlightMissing, narrowWorkbench, recalculating])
  // 起点は結果を取ったときのもの。条件を変えた直後に、古い結果の上へ新しい起点を描かない
  const resultSources = c.loadedRequest?.sources ?? c.conditions.sources
  const includesEvents = resultSources.includes('event')
  const resultEntity = c.savedView ? c.conditions.entity : c.loadedRequest?.entity
  const resultEntityMoid = c.savedView ? entityMoid : c.loadedRequest?.entity_moid
  // ログをどう絞ったかは応答の log_scope で決める。項目の無い古い結果では、moid だけの条件を未集計とみなす（Issue #569）
  const logsNotCollectedWhy = resultSources.includes('log') ? logsNotCollectedReason({
    scope: data?.log_scope, entity: resultEntity, guessed: Boolean(resultEntityMoid) && !resultEntity?.trim(),
  }) : null
  const logsNotCollected = logsNotCollectedWhy !== null
  const unknownItemSources = unknownTimelineItemSources(resultSources, data?.omitted_sources ?? [], logsNotCollected)
  const itemFilterNotes = [
    (data?.truncated || data?.config_change_items_truncated) && '（一部の行だけ）',
    unknownItemSources.length > 0 && `（${unknownItemSources.map((source) => KIND_LABELS[source]).join('・')}は不明）`,
  ].filter(Boolean).join(' ')
  const hasCollectedSources = resultSources.some((source) => !unknownItemSources.includes(source))
  const changesWithTarget = data && includesEvents && showImpact &&
    (c.savedView !== null || (c.loadedRequest?.vcenter_id === vcenterId && c.loadedRequest.entity_moid === entityMoid))
  const dataAnchor = data?.anchor_utc ?? null
  const nearestAnchorId = useMemo(
    () => (data ? nearestItemIdToAnchor(data.items, dataAnchor) : null),
    [data, dataAnchor],
  )

  const omittedMessages = useMemo(() => omittedSourceMessages(data?.omitted_sources ?? []), [data])
  const metricOmitted = useMemo(() => isMetricOmitted(data?.omitted_sources ?? []), [data])

  // 段 1 の結果の状態。0 件は、一覧の「期間を広げる」を出す条件（絞り込みに依らない部分）と揃える。
  const unresolvedEntity = resultEntity?.trim() && !resultEntityMoid ? resultEntity.trim() : null
  const investigationResult: InvestigationResult = c.error ? (c.error.kind === 'invalid' ? 'invalid' : 'failed')
    : !data ? 'none'
      : unresolvedEntity ? 'unresolved'
        : data.items.length === 0 && omittedMessages.length === 0 && !logsNotCollected ? 'empty'
          : 'ready'
  const { state: stepsState, go: goToStep, markDone: markDoneNow, markCommitted, setLastRow } = useInvestigationSteps({
    entry: c.entry,
    entryNonce: c.entryNonce,
    requestedConditionsKey: c.requestedConditionsKey,
    resultSettled: c.resultSettled,
    resultBlocked: isBlockedResult(investigationResult),
  })
  // 条件を変えて読み直しているあいだは前の結果が残る。その結果での操作（行を開く・書き出すなど）では、新しい調査を済みにしない。
  const resultMatchesConditions = c.loadedConditionsKey === c.requestedConditionsKey
  const [entryResult, setEntryResult] = useState<{ nonce: number; nearest: string | null } | null>(null)
  const firstEntryResult = entryResult?.nonce === c.entryNonce ? entryResult : null
  if (!firstEntryResult && showEntryEmphasis && (c.entry === 'anchor' || c.entry === 'target') &&
    c.resultSettled && resultMatchesConditions && data !== null) {
    setEntryResult({ nonce: c.entryNonce, nearest: nearestAnchorId })
  }
  // 症状の案内（Issue #554 の PR2）。メトリクスは読み込んだ結果の期間・vCenter・対象で開き、0 件は期間全体の手掛かりで数える
  const symptomMetricScope = c.symptom && data ? {
    from: data.from_utc,
    to: data.to_utc,
    vcenterId: (c.savedView ? c.conditions.vcenterId : c.loadedRequest?.vcenter_id) || null,
    entityMoid: resultEntityMoid ?? null,
    entityName: resultEntity?.trim() || null,
  } : null
  const symptomEmptyNotes = c.symptom ? emptyClueNotes({
    data,
    settled: !c.loading && c.error === null && resultMatchesConditions && c.savedView === null && !unresolvedEntity,
    sources: resultSources,
    logsNotCollected: logsNotCollectedWhy,
  }) : null
  // 一覧も空なら、一覧の「期間を広げる」（下の空の状態）があるので、案内にはボタンを重ねない
  // 対象名と同じ表記の対応を使えないだけなら、期間を広げればほかの種別は見つかりうる（ログは増えない）
  const widenFindsOthers = !logsNotCollected || (logsNotCollectedWhy === 'linkCheck' && resultSources.some((source) => source !== 'log'))
  const listOffersWiden = data !== null && data.items.length === 0 && omittedMessages.length === 0 && widenFindsOthers
  const symptomEmptyClues: SymptomEmptyClues | null = symptomEmptyNotes && data ? {
    notes: symptomEmptyNotes.notes,
    widen: !c.canWidenBackward ? { kind: 'limit' } : listOffersWiden ? { kind: 'list' } : { kind: 'backward', onWiden: c.widenBackward },
    collection: {
      from: data.from_utc,
      to: data.to_utc,
      vcenterId: c.loadedRequest?.vcenter_id || null,
      vcenterCount: c.vcentersLoaded ? c.vcenters.length : null,
      sources: resultSources,
    },
  } : null
  const markDone: typeof markDoneNow = (key, options) => {
    if (resultMatchesConditions) markDoneNow(key, options)
  }
  // 対象が未確定のときの候補（4.4）。読み込んだ一覧の行から作る。
  const unresolvedCandidates = useMemo(
    () => (data && unresolvedEntity ? entityCandidates(data.items, unresolvedEntity) : []),
    [data, unresolvedEntity],
  )
  // 候補は、表示中の結果が今の条件のものときだけ決まる（読み直しの間に前の結果の候補で決めない）。
  // 対象の欄の入力は下書きなので、書き換えている途中でも読み込んだ結果の候補は変わらない。
  // 候補の欄・影響範囲の欄・次にすることは、どれもこの値で決める。
  const entityCandidateState: EntityCandidateState | null = investigationResult !== 'unresolved' || !unresolvedEntity ? null
    : !resultMatchesConditions ? 'pending'
      : unresolvedCandidates.length > 0 ? 'available' : 'none'
  const entityChoice = unresolvedEntity && (entityCandidateState === 'available' || entityCandidateState === 'none')
    ? { entity: unresolvedEntity, candidates: unresolvedCandidates }
    : null
  // 769px 以上でも、768px 以下と同じく条件の欄を畳む（Issue #544）。結果が出るまでと失敗の間は、自動では開いておく。
  const wideConditions = viewport !== 'compact'
  const conditionsHoldOpen = wideConditions && (c.error !== null || (!data && c.savedView === null))
  const compactConditionsOpen = conditionsChoice === 'open' || (conditionsChoice === null && conditionsHoldOpen)
  // 条件の読み込みが済んだら（入口・確定した条件・保存結果が替わったとき）自動に戻して畳む。同じ条件の「更新」では戻さない。
  // 入力の途中・下書き・期間の入力の誤り・769px 以上での対象の候補があるときは、開いた欄を開いたままにする。
  const settledConditionsKey = c.resultSettled && !c.error && data
    ? JSON.stringify([c.entryNonce, c.loadedConditionsKey, c.savedView?.snapshotId ?? null])
    : null
  const [seenSettledConditions, setSeenSettledConditions] = useState<string | null>(null)
  if (settledConditionsKey !== null && settledConditionsKey !== seenSettledConditions) {
    setSeenSettledConditions(settledConditionsKey)
    // 焦点は済んだ時点の DOM で見る。押したボタン（「この条件で読み込む」など）は消えて blur が届かないことがあるので、
    // 焦点の出入りを覚えたフラグには頼らない。値を入れる部品（input・textarea・select）に焦点があるときだけ、入力の途中として畳まない。
    const focused = document.activeElement
    const focusInControls = focused instanceof HTMLElement && focused.closest('.timeline-bar__controls') !== null
    const keepOpen = (focusInControls && isEntryField(focused)) || c.hasDraft || c.rangeInputError !== null
      || (wideConditions && entityChoice !== null)
    if (!keepOpen) {
      if (conditionsChoice === 'open') setConditionsChoice(null)
      // 畳むと欄の中の操作は隠れる。焦点を欄の中に残さず、欄を開き直せる「条件を表示」へ移す。
      if (focusInControls) setConditionsFocusReturn((n) => n + 1)
    } else if (conditionsChoice === null && wideConditions) {
      setConditionsChoice('open')
    }
  }
  useLayoutEffect(() => {
    if (conditionsFocusReturn === 0) return
    conditionsRef.current?.querySelector<HTMLButtonElement>('.timeline-bar__compact > button')?.focus({ preventScroll: true })
  }, [conditionsFocusReturn])
  const pickEntityCandidate = (candidate: EntityCandidate) => {
    // 調査の跡があれば下書きに入れ、「この条件で読み込む」へフォーカスを移す（narrowToEntity）。
    if (narrowToEntity(candidate.entityName, candidate.vcenterId, candidate.entityMoid) !== 'loaded') return
    // 候補は読み直しで消えるので、残る対象の欄へフォーカスを移す。
    focusInConditions(conditionsRef.current?.querySelector<HTMLInputElement>('input[type="search"]'))
  }
  /** 件数の推移の「出来事のマーカー」。起点付きの入口では、マーカーを省いた低い形で始める（4.2）。 */
  const markersShownAtEntry = c.entry !== 'anchor'
  const [markerView, setMarkerView] = useState({ entryNonce: c.entryNonce, shown: markersShownAtEntry })
  if (markerView.entryNonce !== c.entryNonce) setMarkerView({ entryNonce: c.entryNonce, shown: markersShownAtEntry })
  const markersShown = markerView.entryNonce === c.entryNonce ? markerView.shown : markersShownAtEntry
  // 「出来事のマーカー」を省くと、マーカーで付けた強調の出どころが画面から辿れない。帯に出どころを書く（F2・G1）。
  const markerOriginHidden = shownHighlight?.rule.kind === 'marker' && !markersShown
  const highlightOrigin = !shownHighlight ? ''
    : markerOriginHidden ? `件数の推移のマーカー（${shownHighlight.kindLabel}・${shownHighlight.rangeLabel}）`
      : `${shownHighlight.kindLabel}${shownHighlight.rangeLabel ? `・${shownHighlight.rangeLabel}` : ''}`
  const [savedDetailsRequest, setSavedDetailsRequest] = useState(0)
  const [recordedEvidence, setRecordedEvidence] = useState<ReadonlyMap<string, RecordedEvidence>>(() => new Map())
  const shownSnapshotId = c.savedView?.snapshotId ?? null
  const currentSnapshotId = useRef(shownSnapshotId)
  useLayoutEffect(() => {
    currentSnapshotId.current = shownSnapshotId
  }, [shownSnapshotId])
  // 世代を保つ「現在のデータで再集計」でも、操作の始めと終わりで表示中の保存結果を照らし合わせる。
  const recordEpoch = stepsState.epoch
  const [incidentsRevision, setIncidentsRevision] = useState(0)
  const markRecorded = () => {
    if (currentSnapshotId.current === shownSnapshotId) {
      markDone('record', { epoch: recordEpoch })
    }
  }
  const markLinked = (link: IncidentLinked) => {
    const { source, incidentId } = link
    // 作ったインシデントを LLM の要約の区画ですぐ選べるよう、一覧を読み直させる。
    if (link.created) setIncidentsRevision((n) => n + 1)
    if (!source) return
    if (source.label) {
      const key = JSON.stringify([incidentId, source])
      const evidence = { incidentId, label: source.label }
      setRecordedEvidence((previous) => previous.has(key) ? previous : new Map(previous).set(key, evidence))
    }
    // 一覧で表示中の保存結果以外を追加しても、今の調査の段は済みにしない。
    if (source.kind === 'snapshots' && (shownSnapshotId === null || !source.ids.includes(shownSnapshotId))) return
    markRecorded()
  }
  const currentStep = stepsState.step

  // 調査の跡（6.2）。強調と開いた行は、表示中の一覧と照らし合わせて数える。
  const expandedVisibleCount = useMemo(
    () => [...expandedIds].filter((id) => visibleIds.has(id)).length,
    [expandedIds, visibleIds],
  )
  const trace = {
    highlightedRows: highlightedItems.length,
    expandedRows: expandedVisibleCount,
    zoomed: c.canUndoZoom,
    alarmSelected: selectedAlarm !== undefined,
    recentDone: stepsState.recentDone,
  }
  const traced = hasInvestigationTrace(trace)
  const commitStaleSteps = staleStepsOnCommit(trace)
  // 要確認を付けた時点の知らせの番号。これより後に出た拡大・起点の知らせは、要確認より新しいので状態の行に出す（決定 A）。
  const [staleNoticeSeq, setStaleNoticeSeq] = useState(0)
  const markCommittedNow = (reason: 'conditions' | 'saved') => {
    if (commitStaleSteps.size > 0) setStaleNoticeSeq(c.getChangeNoticeSeq())
    markCommitted(reason, commitStaleSteps)
  }
  useLayoutEffect(() => {
    // 保存結果から外れるとき、調査の跡があれば段を要確認にする（4.3）。
    leaveSaved.current = () => markCommittedNow('saved')
  })
  /** 「この条件で読み込む」。確定する時点で調査の跡があれば、段を要確認にする（6.3・決定 A）。 */
  const commitConditions = () => {
    if (c.commitDraft()) markCommittedNow('conditions')
  }
  const [draftFocusRequest, setDraftFocusRequest] = useState(0)
  const focusDraftAfterRender = useRef(false)
  useLayoutEffect(() => {
    if (!focusDraftAfterRender.current) return
    focusDraftAfterRender.current = false
    focusInConditionsRef.current(conditionsRef.current?.querySelector<HTMLElement>('[data-draft-commit]'))
  }, [draftFocusRequest])
  /**
   * 行・カードの「この対象で絞る」と、未確定の対象の「…に決める」（6.4）。
   * 調査の跡がなければすぐ読み直す。あれば下書きに入れ、段 1 へ移って確定を求める。
   */
  const narrowToEntity = (entityName: string, vcenterId?: string | null, entityMoidValue?: string | null): 'drafted' | 'loaded' | 'unchanged' => {
    if (!traced) {
      c.filterByEntity(entityName, vcenterId, entityMoidValue)
      return 'loaded'
    }
    // もう絞っている対象を選んだときは、下書きが空のまま。確定のボタンの無い段 1 へ移らない（7）。
    if (!c.draftEntity(entityName, vcenterId, entityMoidValue)) return 'unchanged'
    goToStep(1)
    currentDestinationHeading.current = conditionsHeading.current
    setCompactConditionsOpen(true)
    focusDraftAfterRender.current = true
    setDraftFocusRequest((n) => n + 1)
    rememberDestinationColumn()
    return 'drafted'
  }

  const toggle = (id: string) => {
    if (!expandedIds.has(id)) {
      markDone('confirm')
      setLastRow(id)
    }
    setExpandedIds((prev) => {
      const next = new Set(prev)
      if (!next.delete(id)) next.add(id)
      return next
    })
  }

  const revealItem = (id: string, expand: boolean, block?: 'center') => {
    if (expand) setExpandedIds((prev) => new Set(prev).add(id))
    setLastRow(id)
    setReveal({ id, expand, block, nonce: ++revealNonce.current })
  }

  const openItem = (id: string) => {
    if (listedIds.has(id) && !visibleIds.has(id)) setItemFilter('all')
    revealItem(id, true)
  }

  const changeItemFilter = (filter: TimelineItemFilter) => {
    if (filter === itemFilter) return
    // 一覧を出し直したとき、以前の移動先へフォーカスを戻さない。
    setReveal(null)
    setItemFilter(filter)
  }

  const resetItemFilter = () => {
    changeItemFilter('all')
    allItemsFilterButton.current?.focus()
  }

  /** 押したときに読み込んでいた要求の vCenter・対象（マーカーの強調の範囲）。 */
  const highlightScope = {
    vcenterId: c.loadedRequest?.vcenter_id ?? null,
    entityMoid: c.loadedRequest?.entity_moid ?? null,
    entity: c.loadedRequest?.entity ?? null,
  }
  const highlightRows = ({ ids, kindLabel, rangeLabel, clueKey, rule }: Pick<ItemMarkerSelection, 'ids' | 'kindLabel'> & {
    rangeLabel?: string
    clueKey?: string
    rule: HighlightRule
  }, expand = false) => {
    if (!data) return
    const description = { ids: new Set(ids), rule }
    const rows = matchHighlight(description, data, { items: sortedItems, patternEventTypes })
    const first = rows[0]
    if (!first) return
    if (rows.some(({ id }) => !visibleIds.has(id))) setItemFilter('all')
    setMarkerHighlight({
      ...description, kindLabel, rangeLabel, clueKey, snapshotId,
      loadedConditionsKey: c.loadedConditionsKey, lastMovedId: first.id,
    })
    revealItem(first.id, expand)
  }
  const moveHighlight = (direction: -1 | 1) => {
    const rows = Array.from(itemsSection.current?.querySelectorAll<HTMLElement>('.timeline-row--highlighted') ?? [])
    const focused = document.activeElement
    const focusedIndex = rows.findIndex((row) => row.contains(focused))
    const lastMovedIndex = rows.findIndex((row) => row.dataset.itemId === markerHighlight?.lastMovedId)
    const current = focusedIndex >= 0 ? focusedIndex : lastMovedIndex
    let target: HTMLElement | undefined
    if (current >= 0) {
      target = rows[(current + direction + rows.length) % rows.length]
    } else {
      const focusedRow = focused?.closest('.timeline-row')
      const anchor = focusedRow && itemsSection.current?.contains(focusedRow) ? focusedRow : null
      const scrollTop = Math.max(0, highlightBanner.current?.getBoundingClientRect().bottom ?? 0)
      const candidates = direction === 1 ? rows : rows.reverse()
      const relativePosition = direction === 1 ? Node.DOCUMENT_POSITION_FOLLOWING : Node.DOCUMENT_POSITION_PRECEDING
      target = candidates.find((row) => anchor
        ? Boolean(anchor.compareDocumentPosition(row) & relativePosition)
        : direction === 1 ? row.getBoundingClientRect().top >= scrollTop : row.getBoundingClientRect().top < scrollTop)
        ?? candidates[0]
    }
    const id = target?.dataset.itemId
    if (!id || !markerHighlight) return
    markDone('confirm')
    setMarkerHighlight({ ...markerHighlight, lastMovedId: id })
    revealItem(id, false)
  }

  const clueResult = alarmClues.result
  const alarm = selectedAlarm && clueResult?.status === 'ready' ? clueResult.clues : null
  const alarmId = selectedAlarm?.id
  const clueLinks = useMemo(() => buildClueLinks(data, {
    alarmId, alarm, includesEvents, changesWithTarget: Boolean(changesWithTarget), logsNotCollected, timeZone: c.timeZone, patternEventTypes,
  }), [data, alarmId, alarm, includesEvents, changesWithTarget, logsNotCollected, c.timeZone, patternEventTypes])
  const clueActions: ClueActions = {
    find: (clue) => findClueLink(clueLinks, clue),
    highlight: (link, includeRelated) => {
      const rows = includeRelated ? [...link.primary, ...link.related] : link.primary
      markDone('clues')
      // 1 行へ移って開くときは、その行を確かめたことにもなる。
      if (!includeRelated && rows.length === 1) markDone('confirm')
      highlightRows({
        ids: rows.map(({ id }) => id), kindLabel: link.name, clueKey: link.key,
        // 押したときの一覧の期間も持つ（highlightRows は一覧が無ければ何もしない）。
        rule: { kind: 'clue', ...link.match, includeRelated, period: { fromUtc: data?.from_utc ?? '', toUtc: data?.to_utc ?? '' } },
      }, !includeRelated && rows.length === 1)
    },
  }
  const focusClue = useCallback((key: string) => {
    clearClueEmphasis.current?.()
    const cards = resultsRef.current?.querySelectorAll<HTMLElement>('[data-clue-key]') ?? []
    const card = Array.from(cards).find((candidate) => candidate.dataset.clueKey === key)
    if (!card) {
      goTo(highlightsHeading.current)
      return
    }
    // まとまりのメンバーのように畳んだ中のカードは、開いてから移る（Issue #573）。開くと toggle で開閉の状態も更新される。
    for (let closed = card.closest('details:not([open])'); closed; closed = closed.parentElement?.closest('details:not([open])') ?? null) {
      (closed as HTMLDetailsElement).open = true
    }
    card.classList.add('timeline-clue--returned')
    card.focus({ preventScroll: true })
    scrollTimelineTarget(card, 'start', 8)
    const timeout = window.setTimeout(() => {
      card.classList.remove('timeline-clue--returned')
      clearClueEmphasis.current = undefined
    }, 2400)
    clearClueEmphasis.current = () => {
      window.clearTimeout(timeout)
      card.classList.remove('timeline-clue--returned')
      clearClueEmphasis.current = undefined
    }
  }, [])
  useLayoutEffect(() => {
    const key = pendingClueKey.current
    if (!key) return
    pendingClueKey.current = null
    focusClue(key)
  }, [clueTab, focusClue])
  const goToClue = (key: string) => {
    const tab = clueLinks.byKey.get(key)?.tab
    if (tab && tab !== clueTab) {
      pendingClueKey.current = key
      setClueTab(tab)
    } else {
      focusClue(key)
    }
  }
  const highlightedClueKey = shownHighlight?.clueKey
  let selectedAlarmClues: ComponentProps<typeof TimelineHighlights>['selectedAlarmClues']
  if (selectedAlarm && data && clueConditions) {
    const name = selectedAlarm.alarm_name || selectedAlarm.alarm_moid
    if (clueResult?.status === 'ready') {
      const { clues } = clueResult
      const omitted = omittedKindLabels(clues.omitted_sources)
      const includesAlarmEvents = clueConditions.sources?.includes('event') !== false
      selectedAlarmClues = {
        counts: {
          patterns: '未判定',
          changes: clues.config_changes === null
            ? includesAlarmEvents ? '未判定' : '未取得'
            : Math.max(clues.config_changes.length, clues.config_changes_total),
          targets: '未判定',
          comparison: clues.new_event_types.length,
          comparisonIncomplete: true,
        },
        summary: [
          name,
          clues.first_signal && `最初の兆候 ${formatIsoInTimeZone(clues.first_signal.timestamp_utc, c.timeZone)}`,
          (includesAlarmEvents || clues.new_event_types.length > 0)
            ? `初出イベント ${clues.new_event_types.length} 種類`
            : '初出イベントは未判定',
          clues.config_changes === null ? '構成変更は未判定' : `構成変更 ${clues.config_changes_total} 件`,
          omitted.length > 0 && `${omitted.join('・')}を省略`,
        ].filter(Boolean).join('・'),
        content: <AlarmClueCards
          clues={clues}
          tab={clueTab}
          clueConditions={clueConditions}
          loadedPeriod={{ from: data.from_utc, to: data.to_utc }}
          clueActions={clueActions}
          timeZone={c.timeZone}
          onSetAnchor={c.setAnchor}
        />,
      }
    } else if (clueResult?.status === 'busy') {
      selectedAlarmClues = {
        summary: `${name}・混み合っています`,
        content: (
          <>
            <p role="status">サーバが混み合っています。しばらく待ってから再読み込みしてください。</p>
            <button type="button" className="btn btn--gray" onClick={alarmClues.reload}>手掛かりを再読み込み</button>
          </>
        ),
      }
    } else if (clueResult?.status === 'error') {
      selectedAlarmClues = {
        summary: `${name}・読み込みに失敗しました`,
        content: <p role="status">{clueResult.message}</p>,
      }
    } else {
      selectedAlarmClues = {
        summary: `${name}・読み込み中…`,
        content: <p role="status">アラームの手掛かりを読み込み中…</p>,
      }
    }
  }

  const evidenceCluesStatus = selectedAlarmClues ? clueResult?.status : c.error?.kind
  const evidenceCluesUnavailableReason = evidenceCluesStatus === 'busy' ? 'サーバが混み合っているため、候補を出せません。'
    : evidenceCluesStatus === 'rate_limited' ? '短時間に操作が多すぎるため、候補を出せません。'
      : evidenceCluesStatus === 'error' || evidenceCluesStatus === 'invalid' ? '手掛かりを読み込めなかったため、候補を出せません。'
        : undefined

  // 種別を省いたときは、「N 件の出来事」が省いた種別を含まないことを添える（ライブ領域でも読み上げる）
  const omittedKinds = omittedKindLabels(data?.omitted_sources ?? [])
  const statusNotes = omittedKinds.length > 0 ? [`${omittedKinds.join('・')}は省いています`] : []
  if (logsNotCollectedWhy) statusNotes.push(logScopeNote(logsNotCollectedWhy, 'status'))
  const addedConfigCount = data?.config_change_items_shown ?? 0
  if (addedConfigCount > 0) statusNotes.push(`ほかに構成変更 ${addedConfigCount} 行を一覧に足しています`)
  const statusNote = statusNotes.length > 0 ? `（${statusNotes.join('。')}）` : ''
  const shownItemCount = data ? data.items.length - addedConfigCount : 0
  // 要確認と拡大・起点の知らせは、新しく出た方の短い形を状態の行に出し、説明は 4 行目の「詳しく」に畳む（5.3・決定 A・B）。
  const staleText = staleNoticeText(stepsState.stale, stepsState.staleReason)
  // 保存結果の表示中に拡大・起点の操作で外れたときは、その知らせより要確認を出す（保存結果から現在のデータへ替わる方が重いため）。
  const changeNoticeIsNewer = c.changeNotice !== null && (stepsState.stale.size === 0
    || (c.changeNotice.seq > staleNoticeSeq && !c.changeNotice.leftSaved))
  const statusNoteText = changeNoticeIsNewer ? c.changeNotice!.short : staleShortText(stepsState.stale)
  const resultNotices: TimelineResultNotice[] = [
    // 保存結果の表示中の拡大・起点では、状態の行は要確認にするが、その操作の説明は「詳しく」に残す。
    ...(c.changeNotice && (changeNoticeIsNewer || c.changeNotice.leftSaved)
      ? [{ label: '読み直し', message: c.changeNotice.text, collapse: true, inStatus: changeNoticeIsNewer }]
      : []),
    ...(staleText ? [{ label: '要確認', message: staleText, collapse: true, inStatus: !changeNoticeIsNewer }] : []),
    ...(data?.truncated ? [{
      label: '一部表示',
      message: `${data.total_items} 件中 ${shownItemCount} 件を表示しています。期間や対象を絞ってください。残した行は${dataAnchor ? '起点に近い順' : '重大度の高い順などの優先順'}です。`,
    }] : []),
    ...(data?.config_change_items_truncated ? [{
      label: '構成変更の上限',
      message: `構成変更の行は、${dataAnchor ? '起点' : '期間の終わり'}に近い ${data.config_change_items_shown} 件だけを一覧に出しています`,
    }] : []),
    ...omittedMessages.map((message) => ({ label: '種別の省略', message })),
  ]
  const statusText = c.loading
    ? (recalculating ? recalculationNotice : reaggregatingSaved ? '再集計中…' : '読み込み中…')
    : data
      ? data.truncated
        ? `${data.total_items} 件中 ${shownItemCount} 件の出来事を表示しています${statusNote}。`
        : `${shownItemCount} 件の出来事を表示しています${statusNote}。`
      : ''

  /** 段に移った直後の列の位置を覚える。すでに合っていてページが動かなかったときのため。 */
  const rememberDestinationColumn = () => {
    columnTracker.current?.remember()
  }
  const showConditions = () => {
    currentDestinationHeading.current = conditionsHeading.current
    setCompactConditionsOpen(true)
    goTo(conditionsHeading.current)
    rememberDestinationColumn()
  }
  const conditionsButton = (
    <button type="button" className="btn btn--gray" onClick={() => {
      goToStep(1)
      showConditions()
    }}>
      調査条件へ移動
    </button>
  )
  const resultExplanation = (reason: string) => (
    <div className="timeline-result-explanation">
      <p className="hint">{reason}</p>
      {conditionsButton}
    </div>
  )
  const retryLaterReason = c.error?.kind === 'busy' ? 'サーバが混み合っています。'
    : c.error?.kind === 'rate_limited' ? '短時間に操作が多すぎます。' : null
  const unavailableReason = c.loading ? '読み込み中…'
    : retryLaterReason ? `${retryLaterReason} 時間をおいて再読み込みしてください。`
      : c.error?.kind === 'invalid' ? `${c.error.message} 調査条件を見直してください。`
      : c.error ? '読み込みに失敗したため表示できません。調査条件で再読み込みしてください。'
        : '調査条件を指定して読み込んでください。'
  const unavailableResult = <p className="hint">{unavailableReason}</p>
  const overviewHasCounts = data?.overview.some((bucket) => (
    bucket.event_total > 0 || bucket.alert > 0 || bucket.log_error > 0 || (!metricOmitted && bucket.metric_breach > 0)
  ))
  const omittedResultsReason = '件数の上限を超えた種別があります。期間を短くするか、対象を絞ってください。'
  const logsNotCollectedPrefix = logsNotCollected ? 'ログは集計していません。' : ''
  const cluesEmptyReason = omittedMessages.length > 0 ? omittedResultsReason
    : logsNotCollected ? `この条件で表示できる手掛かりはありません。調査条件で${logsNotCollectedWhy !== 'linkCheck' ? '対象' : widenFindsOthers ? '期間' : '種別'}を見直してください。`
      : data?.total_items === 0 ? 'この期間の出来事は 0 件です。調査条件で期間や対象を見直してください。'
        : 'この期間の出来事から表示できる手掛かりがありません。調査条件で期間や対象を見直してください。'
  // 期間を広げても取得できないときは、調査条件を見直せるようにする。
  const incompleteListReason = omittedMessages.length > 0
    ? 'この期間に、一覧へ表示できる出来事はありません。期間を短くするか、対象を絞ってください。'
    : widenFindsOthers ? null : 'この条件で一覧に表示できる出来事はありません。'
  const topEntity = data?.highlights.top_entities.find((entity) => entity.vcenter_id && entity.entity_moid)
  const topEntityVCenter = topEntity && (
    topEntity.vcenter_name || c.vcenters.find(({ id }) => id === topEntity.vcenter_id)?.name || topEntity.vcenter_id
  )
  const overview = (
    <div key="overview" className="timeline-results__overview">
      {c.canUndoZoom ? (
        <p>
          <button type="button" className="btn btn--gray" onClick={c.undoZoom}>
            絞り込み前の期間に戻す
          </button>
        </p>
      ) : null}
      {data ? <TimelineOverviewChart
        headingRef={overviewHeading}
        buckets={data.overview}
        bucketSeconds={data.bucket_seconds}
        toUtc={data.to_utc}
        anchorUtc={dataAnchor}
        timeZone={c.timeZone}
        metricOmitted={metricOmitted}
        headingAction={<>
          {alarmCount > 0 && (
            <button type="button" className="btn btn--gray" onClick={openAlarmHistory}>
              選択期間のアラームを見る（{alarmCount} 件）
            </button>
          )}
          <button type="button" className={markersShown ? 'btn btn--filled' : 'btn btn--gray'} aria-pressed={markersShown}
            onClick={() => setMarkerView({ entryNonce: c.entryNonce, shown: !markersShown })}
          >
            出来事のマーカー
          </button>
        </>}
        scopeNotice={logScopeNote(logsNotCollectedWhy, 'overview') ?? undefined}
        emptyNotice={!overviewHasCounts && resultExplanation(
          omittedMessages.length > 0 ? omittedResultsReason
            : logsNotCollected ? 'この条件で表示できる集計はありません。' : 'この期間に集計された出来事はありません。',
        )}
        onSelectRange={(range) => {
          if (validateApiRange(range) !== null) return
          dismissEntryEmphasis()
          // 拡大は条件を変えるが、拡大したこと自体は段 2 の操作として残す（済んだ操作は条件を変えても空にしない）。
          // 拡大したことは段 2 の操作として残す。保存結果の表示中は、拡大で保存結果から外れて要確認が付くので、
          // 先に済みにすると段 2 にも要確認が残る。拡大してから済みにする（6）。
          c.zoomTo(range)
          markDone('overview')
        }}
        lanes={
          <>
            {markersShown && <TimelineItemMarkers
              items={data.items}
              sortedItems={sortedItems}
              highlightedIds={highlightedRowIds}
              buckets={data.overview}
              bucketSeconds={data.bucket_seconds}
              toUtc={data.to_utc}
              timeZone={c.timeZone}
              anchorUtc={dataAnchor}
              truncatedItemCount={data.truncated ? shownItemCount : null}
              truncatedConfigChangeCount={data.config_change_items_truncated ? data.config_change_items_shown : null}
              onHighlight={({ lane, fromUtc, toUtc, ...selection }) => {
                markDone('overview')
                // 押した行ごとの区間・まとめ方の鍵と直前の同じ鍵の行を持ち、拡大や種別の足し引きでまとまり方が変わっても当てる。
                const pressed = pressedRows(data.items, selection.ids)
                highlightRows({
                  ...selection,
                  rule: { kind: 'marker', lane, fromUtc, toUtc, scope: highlightScope, pressed },
                })
              }}
            />}
            {alarmPage.lastData && (
              <TimelineAlarmLanes
                intervals={alarmPage.lastData.items}
                totalCount={alarmCount}
                buckets={data.overview}
                bucketSeconds={data.bucket_seconds}
                toUtc={data.to_utc}
                timeZone={c.timeZone}
                notes={alarmLaneNotes}
                onShowAll={openAlarmHistory}
                onSelectAlarm={selectableAlarms.length > 0 ? openAlarmClues : undefined}
              />
            )}
          </>
        }
      /> : (
        <section aria-labelledby={unavailableOverviewHeadingId}>
          <h3 id={unavailableOverviewHeadingId} ref={overviewHeading} tabIndex={-1} className="timeline-section-title">件数の推移</h3>
          {unavailableResult}
          {!c.loading && !retryLaterReason && conditionsButton}
        </section>
      )}
    </div>
  )
  const items = (
    <section
      key="items"
      ref={itemsSection}
      className={`timeline-items${workbenchColumnClass}`}
      aria-labelledby={itemsHeadingId}
      onFocus={(event) => {
        // キーボードで強調した行へ移ったときも、そこを「前の行」「次の行」の起点にする
        const row = event.target.closest<HTMLElement>('.timeline-row--highlighted')
        const id = row?.dataset.itemId
        if (id && markerHighlight && markerHighlight.lastMovedId !== id) setMarkerHighlight({ ...markerHighlight, lastMovedId: id })
      }}
    >
      <div className="timeline-items__head">
        <h3 id={itemsHeadingId} ref={itemsHeading} tabIndex={-1} className="timeline-section-title">出来事の一覧</h3>
        {data && <label className="timeline-items__sort">
          並び順
          <select value={c.sortOrder} onChange={(e) => c.setSortOrder(e.target.value === 'asc' ? 'asc' : 'desc')}>
            <option value="asc">古い順</option>
            <option value="desc">新しい順</option>
          </select>
        </label>}
      </div>
      {data && <p className="hint">イベント・アラート・メトリクスの超過・ログを時刻順に並べます。続けて起きた同じ種類の項目は 1 行にまとめます。行を開くと詳細と操作が出ます。</p>}
      {data && (
        <div className="timeline-items__filters">
          <div
            className="timeline-items__filter-buttons"
            role="group"
            aria-label="出来事の一覧の絞り込み"
            aria-describedby={itemFilterNotes ? itemFilterNotesId : undefined}
          >
            {TIMELINE_ITEM_FILTERS.map((filter) => (
              <button
                key={filter}
                ref={filter === 'all' ? allItemsFilterButton : undefined}
                type="button"
                className={filter === itemFilter ? 'btn btn--filled' : 'btn btn--gray'}
                aria-pressed={filter === itemFilter}
                onClick={() => changeItemFilter(filter)}
              >
                {ITEM_FILTER_LABELS[filter]}（{itemsByFilter[filter].length}）
              </button>
            ))}
          </div>
          {itemFilterNotes && <span id={itemFilterNotesId} className="hint">{itemFilterNotes}</span>}
        </div>
      )}
      <div className="timeline-items__highlight" data-active={bannerVisible || undefined} data-workbench-sticky={bannerVisible || undefined} ref={highlightBanner}>
        {recalculating && <p className="timeline-workbench__recalculating" aria-hidden="true">{recalculationNotice}</p>}
        <p role="status" aria-label={highlightedClueKey ? '手掛かりの強調' : 'マーカーの強調'}>
          {shownHighlight && highlightedItems.length > 0 && (
            <>{highlightOrigin}{markerOriginHidden ? '' : ' '}の {highlightedItems.length} 行を強調しています
              {highlightedCount !== highlightedItems.length && `（出来事 ${highlightedCount} 件）`}</>
          )}
          {hiddenHighlightCount > 0 && (
            <>{highlightedItems.length > 0 && '。'}絞り込みで {hiddenHighlightCount} 行を隠しています</>
          )}
          {highlightMissing && (
            <>{markerOriginHidden && `${highlightOrigin}: `}{shownHighlight?.loadedConditionsKey === c.loadedConditionsKey
              ? '読み直した一覧に、強調していた行はありません。'
              : '条件を変えたため、強調していた行は一覧にありません。'}</>
          )}
        </p>
        {highlightedItems.length > 1 && (
          <>
            {/* ポインターで押すときは、移動の起点を調べるまで現在の行にフォーカスを残す。 */}
            <button type="button" className="btn btn--gray" onMouseDown={(event) => event.preventDefault()} onClick={() => moveHighlight(-1)}>前の行</button>
            <button type="button" className="btn btn--gray" onMouseDown={(event) => event.preventDefault()} onClick={() => moveHighlight(1)}>次の行</button>
          </>
        )}
        {hiddenHighlightCount > 0 && (
          <button type="button" className="btn btn--gray" onClick={resetItemFilter}>すべてに戻す</button>
        )}
        {/* 元のカードが今の結果に無ければ、手掛かりの見出しへ移る（focusClue）。 */}
        {(matchedItems.length > 0 || highlightMissing) && highlightedClueKey && (
          <button type="button" className="btn btn--gray" onClick={() => goToClue(highlightedClueKey)}>
            手掛かりに戻る
          </button>
        )}
        {(matchedItems.length > 0 || highlightMissing) && <button type="button" className="btn btn--gray" onClick={() => {
          setMarkerHighlight(null)
          itemsHeading.current?.focus({ preventScroll: true })
        }}>強調を解除</button>}
      </div>
      {data ? (visibleItems.length === 0 ? (
        <div className="timeline-empty">
          {data.items.length > 0 && itemFilter !== 'all' ? (
            <>
              <p className="table-empty">この絞り込みに該当する行はありません。</p>
              <button type="button" className="btn btn--gray" onClick={resetItemFilter}>
                絞り込みを解除（すべて）
              </button>
            </>
          ) : incompleteListReason ? (
            <>
              <p className="table-empty">{logsNotCollectedPrefix}{incompleteListReason}</p>
              {conditionsButton}
            </>
          ) : (
            <>
              <p className="table-empty">
                {logsNotCollected ? `${logsNotCollectedPrefix}この期間に、読み込んだほかの種別の出来事はありません。` : 'この期間に出来事はありません。'}
              </p>
              <button type="button" className="btn btn--gray" onClick={c.widen}>
                期間を広げる
              </button>
            </>
          )}
        </div>
      ) : (
        <TimelineItemList
          items={visibleItems}
          timeZone={c.timeZone}
          nearestAnchorId={nearestAnchorId}
          emphasizeNearest={showEntryEmphasis && c.entry === 'anchor' && firstEntryResult?.nearest === nearestAnchorId}
          expandedIds={expandedIds}
          highlightedIds={highlightedRowIds}
          cluesByRow={clueLinks.byRow}
          onGoToClue={goToClue}
          onToggle={toggle}
          reveal={reveal}
          onRevealed={onRevealed}
          guideLoader={guideLoader}
          onFilterEntity={narrowToEntity}
          onSetAnchor={c.setAnchor}
          onOpenInMetrics={onOpenInMetrics}
          showingSaved={c.savedView !== null}
        />
      )) : unavailableResult}
    </section>
  )
  const navigate = (step: InvestigationStep, destination: InvestigationDestination) => {
    goToStep(step)
    if (destination === 'overview') markDone('overview')
    if (destination === 'clues') markDone('clues')
    if (destination === 'anchor' && nearestAnchorId && !c.loading) markDone('anchor')
    if (destination === 'target' && showImpact) markDone('impact')
    moveTo(destination)
  }
  const lastRowId = stepsState.lastRowId
  const lastRowItem = lastRowId && visibleIds.has(lastRowId) ? visibleItems.find(({ id }) => id === lastRowId) : undefined
  // 確かめていた行が今の画面（2 列では列の見える範囲）に見えているか。ページや列のスクロールのたびに測り直す。
  const [lastRowInView, setLastRowInView] = useState(false)
  const shownLastRowId = active ? lastRowItem?.id ?? null : null
  useLayoutEffect(() => {
    const measure = () => {
      const header = headerRef.current
      const button = shownLastRowId && header
        ? itemsSection.current?.querySelector<HTMLElement>(`[data-item-id="${CSS.escape(shownLastRowId)}"] button`) ?? null
        : null
      const inView = header !== null && isTimelineTargetInView(button, header)
      setLastRowInView((previous) => (previous === inView ? previous : inView))
    }
    measureLastRow.current = measure
    measure()
    if (!shownLastRowId) return
    // 列の中のスクロールも拾うため、捕捉の段階で聞く。
    document.addEventListener('scroll', measure, { capture: true, passive: true })
    window.addEventListener('resize', measure)
    return () => {
      document.removeEventListener('scroll', measure, { capture: true })
      window.removeEventListener('resize', measure)
    }
  }, [shownLastRowId])
  // 描き直しで行が動いたとき（絞り込み・行の開閉・段の移動）も測り直す。
  useLayoutEffect(() => measureLastRow.current())

  /** 確かめていた行を一覧の中央に出し、フォーカスを移す。 */
  const returnToLastRow = () => {
    if (!lastRowItem) return false
    // 列の位置は一覧の見出しで覚える（行は描き直しで置き換わることがあり、列を測れなくなる）。
    currentDestinationHeading.current = itemsHeading.current
    revealItem(lastRowItem.id, false, 'center')
    rememberDestinationColumn()
    return true
  }
  const selectStep = (step: InvestigationStep) => {
    goToStep(step)
    // 段 3 だけは、確かめていた行が表示中の一覧にあれば、その行を優先する。
    if (step === 3 && returnToLastRow()) return
    moveTo(({ 1: 'conditions', 2: 'overview', 3: 'items', 4: 'records' } as const)[step])
  }
  const moveTo = (destination: InvestigationDestination) => {
    if (destination === 'conditions') {
      showConditions()
      return
    }
    const target = {
      anchor: itemsHeading.current,
      overview: overviewHeading.current,
      clues: highlightsHeading.current,
      items: itemsHeading.current,
      target: targetSection.current,
      records: recordsHeading.current,
    }[destination]
    currentDestinationHeading.current = target
    if (destination === 'anchor' && nearestAnchorId && !c.loading) {
      openItem(nearestAnchorId)
      rememberDestinationColumn()
      return
    }
    // 2 列では見出しと並び順の行全体を列の上に出す。
    const headingRow = !narrowWorkbench && (destination === 'items' || destination === 'anchor')
      ? target?.parentElement
      : null
    goTo(target, headingRow ?? target)
    rememberDestinationColumn()
  }
  /** 段 1 の条件の欄へ移り、対象の候補（なければ対象の欄）へフォーカスを移す。 */
  const pickEntity = () => {
    navigate(1, 'conditions')
    // 768px 以下では条件の欄が畳まれているので、開いた描画のあとで移す。
    focusEntityInputAfterRender.current = true
    setEntityFocusRequest((n) => n + 1)
  }
  const targetFirst = narrowWorkbench && c.entry === 'target'
  // 起点付きと保存結果の入口では、1023px 以下で一覧を先に置く（4.2）。
  const itemsFirst = narrowWorkbench && !targetFirst && (c.entryHasAnchor || c.entry === 'saved')
  const workbenchTarget = (
    <section key="target" className="timeline-target-sections" aria-labelledby={targetHeadingId}
      data-entry-emphasis={showEntryEmphasis && firstEntryResult && c.entry === 'target' && showImpact ? true : undefined}
    >
      <h3 id={targetHeadingId} className="timeline-section-title" ref={targetSection} tabIndex={-1}>絞った対象の影響範囲と変更</h3>
      {showImpact ? (
        <>
          <p className="hint">指定した対象（moid）に関係する構成要素、構成の差分、構成変更などを確かめられます。</p>
          <p className="hint timeline-target-sections__detail">
            <a href={entityDetailHash({ vcenterId, moid: entityMoid, range: entityRangeOf(c.conditions.range) })}>対象の詳細を開く</a>
          </p>
          {c.savedView && (
            <p className="hint">
              {savedImpact.kind === 'legacy' ? `影響範囲・負荷の高い VM・構成の差分は、現在取得できる記録を参照しています。${SAVED_CONTEXT_TEXT.legacy}`
                : '保存した結果を開いています。構成の差分は、現在取得できる記録を参照しています。'}
            </p>
          )}
          {savedImpact.kind === 'live' || savedImpact.kind === 'legacy' ? (
            <TimelineImpactSection
              vcenterId={vcenterId}
              entityMoid={entityMoid}
              period={impactPeriod}
              timelineFailed={c.impactTimelineState === 'failed'}
              timeZone={c.timeZone}
              quiet={c.quietRefresh}
              onFilterEntity={narrowToEntity}
              onChangeTime={() => markDone('impact')}
            />
          ) : (
            <SavedImpactSection
              impact={savedImpact.kind === 'saved' ? savedResult?.impact ?? null : null}
              message={savedImpact.kind === 'absent' ? savedImpact.text : SAVED_CONTEXT_TEXT.omitted}
              vcenterId={vcenterId}
              timeZone={c.timeZone}
              onFilterEntity={narrowToEntity}
            />
          )}
          {configDiffQuery?.vcenter_id === vcenterId && configDiffQuery.entity_moid === entityMoid && (
            <TimelineConfigDiffSection
              key={JSON.stringify([vcenterId, entityMoid])}
              query={configDiffQuery}
              showingSaved={c.savedView !== null}
              timeZone={c.timeZone}
              quiet={c.quietRefresh}
            />
          )}
          {changesWithTarget && (
            <ConfigChangesCard
              highlights={data.highlights}
              showingSaved={c.savedView !== null}
              anchorUtc={dataAnchor}
              clueActions={clueActions}
              timeZone={c.timeZone}
              onFilterEntity={narrowToEntity}
              onSetAnchor={c.setAnchor}
            />
          )}
          {savedTopVms.kind === 'live' || savedTopVms.kind === 'legacy' ? (
            <TimelineTopVmsSection
              key={JSON.stringify(['top-vms', vcenterId, entityMoid])}
              vcenterId={vcenterId}
              hostMoid={entityMoid}
              period={impactPeriod}
              timelineFailed={c.impactTimelineState === 'failed'}
              timeZone={c.timeZone}
              quiet={c.quietRefresh}
              onOpenInMetrics={onOpenInMetrics}
            />
          ) : savedTopVms.kind !== 'not_host' && (
            <SavedTopVmsSection
              data={savedTopVms.kind === 'saved' ? savedResult?.top_vms ?? null : null}
              message={savedTopVms.kind === 'absent' ? savedTopVms.text : SAVED_CONTEXT_TEXT.omitted}
              vcenterId={vcenterId}
              timeZone={c.timeZone}
              onOpenInMetrics={onOpenInMetrics}
            />
          )}
        </>
      ) : !data || (vcenterId && entityMoid) ? unavailableResult : unresolvedEntity ? (
        <div className="timeline-result-explanation">
          {entityCandidateState === 'available' ? (
            <>
              <p className="hint">対象「{unresolvedEntity}」は名前の部分一致で、1 つに決まっていません。調査条件の下の候補から対象を決めると、ここで影響範囲と変更を確かめられます。</p>
              <button type="button" className="btn btn--gray" onClick={pickEntity}>候補から選ぶ</button>
            </>
          ) : entityCandidateState === 'pending' ? (
            <p className="hint">対象「{unresolvedEntity}」は名前の部分一致で、1 つに決まっていません。読み込みが終わると、調査条件の下に対象の候補を出します。</p>
          ) : (
            <>
              <p className="hint">この期間の出来事に一致する対象がありません。名前を見直すか、期間を広げてください。</p>
              {conditionsButton}
            </>
          )}
        </div>
      ) : (
        <div className="timeline-result-explanation">
          <p className="hint">vCenter と対象（ホスト・VM）を 1 つに決めると、影響範囲・構成の差分・構成変更・負荷の高い VM をここで確かめられます。</p>
          {topEntity ? (
            <button type="button" className="btn btn--gray"
              onClick={() => {
                if (narrowToEntity(topEntity.entity_name, topEntity.vcenter_id, topEntity.entity_moid) === 'loaded') {
                  targetSection.current?.focus({ preventScroll: true })
                }
              }}
            >
              {topEntity.entity_name}（{topEntityVCenter}）で絞る
            </button>
          ) : (
            <>
              <p className="hint">影響の大きい対象の候補がありません。調査条件で対象を指定してください。</p>
              {conditionsButton}
            </>
          )}
        </div>
      )}
    </section>
  )
  const workbenchLeft = (
    <section key="workbench-left" className={`timeline-workbench__left${workbenchColumnClass}`} aria-label="手掛かりと影響">
      {recalculating && (
        <p ref={leftRecalculationNotice} className="timeline-workbench__recalculating" aria-hidden="true" data-workbench-sticky>
          {recalculationNotice}
        </p>
      )}
      {targetFirst && workbenchTarget}
      <section className="timeline-highlights" aria-labelledby={highlightsHeadingId}>
        <h3 id={highlightsHeadingId} ref={highlightsHeading} tabIndex={-1} className="timeline-section-title">自動で見つけた手掛かり</h3>
        {data ? (
          <TimelineHighlights
            highlights={data.highlights}
            tab={clueTab}
            onChangeTab={(tab) => {
              dismissEntryEmphasis()
              markDone('clues')
              setClueTab(tab)
            }}
            noItems={data.total_items === 0}
            emptyNotice={resultExplanation(cluesEmptyReason)}
            alarmPicker={selectableAlarms.length > 0 && (
              <div className="timeline-highlights__alarm-picker">
                <label>
                  手掛かりを探すアラーム
                  <select ref={alarmPickerRef} value={selectedAlarm?.id ?? ''} onChange={(event) => pickAlarm(event.target.value)}>
                    <option value="">期間全体</option>
                    {selectableAlarms.map((alarm) => (
                      <option key={alarm.id} value={alarm.id}>
                        {alarm.alarm_name || alarm.alarm_moid} — {alarm.entity_name || alarm.entity_moid} — {formatIsoInTimeZone(alarm.triggered_at, c.timeZone)}
                      </option>
                    ))}
                  </select>
                </label>
                {selectedAlarm && (
                  <button type="button" className="btn btn--gray" onClick={returnToPeriodClues}>
                    期間全体の手掛かりに戻す
                  </button>
                )}
              </div>
            )}
            selectedAlarmClues={selectedAlarmClues}
            patternTitles={patternTitles}
            clueActions={clueActions}
            includesEvents={includesEvents}
            onOpenTargetChanges={changesWithTarget ? () => goTo(targetSection.current) : undefined}
            includesLogs={resultSources.includes('log')}
            includesMetrics={resultSources.includes('metric')}
            logsNotCollected={logsNotCollectedWhy}
            hasCollectedSources={hasCollectedSources}
            showingSaved={c.savedView !== null}
            entityFiltered={c.savedView ? Boolean(c.conditions.entity.trim() || c.conditions.entityMoid) : Boolean(c.loadedRequest?.entity || c.loadedRequest?.entity_moid)}
            omittedKinds={omittedKinds}
            anchorUtc={dataAnchor}
            period={{ from: data.from_utc, to: data.to_utc }}
            timeZone={c.timeZone}
            onFilterEntity={narrowToEntity}
            onSetAnchor={c.setAnchor}
          />
        ) : unavailableResult}
      </section>

      <AlarmHistoryView
        page={alarmPage}
        period={alarmPeriod}
        periodLoading={alarmLoading}
        showingSaved={c.savedView !== null}
        layout={narrowWorkbench ? 'table' : 'cards'}
        announceError={alarmAnnounceError}
        saved={savedAlarms}
      />

      {!targetFirst && workbenchTarget}
    </section>
  )
  const resultSections = targetFirst ? [workbenchLeft, overview, items]
    : itemsFirst ? [items, overview, workbenchLeft] : [overview, workbenchLeft, items]

  const stepStates = investigationStepStates(stepsState, { loading: c.loading, result: investigationResult })
  const nextAction = investigationNextAction({
    ...stepsState,
    entry: c.entry,
    result: investigationResult,
    hasAnchor: dataAnchor !== null,
    hasTarget: Boolean(showImpact),
    hasSavedResult: c.savedView !== null,
    entityCandidates: entityCandidateState ?? 'none',
    hasHighlight: highlightedItems.length > 0,
    lastRowOffscreen: lastRowItem !== undefined && !lastRowInView,
    labels: {
      anchor: dataAnchor && formatIsoInTimeZone(dataAnchor, c.timeZone, { omitSeconds: true }),
      target: showImpact ? (c.conditions.entity.trim() || entityMoid) : null,
      entity: unresolvedEntity,
    },
  })
  const runNextAction = (id: InvestigationActionId) => {
    switch (id) {
      case 'saved':
        goToStep(1)
        markDone('saved')
        // 見出しの保存結果の知らせで詳細を開き、要約へフォーカスを移す（知らせは固定の見出しの中にある）。
        setSavedDetailsRequest((n) => n + 1)
        snapshotBanner.current?.focus()
        return
      case 'overview': return navigate(2, 'overview')
      case 'clues': return navigate(2, 'clues')
      case 'anchor': return navigate(3, 'anchor')
      case 'items': return navigate(3, 'items')
      case 'impact': return navigate(3, 'target')
      case 'records': return navigate(4, 'records')
      case 'conditions': return navigate(1, 'conditions')
      case 'widen': return c.widen()
      case 'pickEntity': return pickEntity()
    }
  }
  const forwardStep = nextAction.forward
  /** 症状の案内の「見るところ」の行き先へ移る。手掛かりはタブを開き、ほかは区画の見出しへ。 */
  const openSymptomCheck = (place: Exclude<SymptomCheckPlace, null>) => {
    switch (place) {
      case 'clue-detection':
      case 'clue-comparison':
        if (selectedAlarm) selectAlarm('')
        setClueTab(place === 'clue-detection' ? 'detection' : 'comparison')
        return navigate(2, 'clues')
      case 'now': return goTo(nowHeading.current)
      case 'overview': return navigate(2, 'overview')
      case 'list': return navigate(3, 'items')
      // 影響範囲・負荷の高い VM・構成の差分は、どれも「絞った対象の影響範囲と変更」の区画にある
      case 'impact':
      case 'top-vms':
      case 'config-diff':
        return navigate(3, 'target')
    }
  }
  // 結果の知らせ（読み込みの状態・エラー・保存結果や再集計の注記・入口）が替わったら、落ち着くまで読み上げない。
  const announcementQuietKey = JSON.stringify([
    statusText, c.error?.message ?? null, investigationResult, c.entryNonce, c.savedView?.snapshotId ?? null, c.notice,
  ])
  const nextAnnouncement = useNextActionAnnouncement(nextAction.text, {
    moves: stepsState.moves, loading: c.loading, quietKey: announcementQuietKey,
  })
  const primaryAction = nextAction.action
  const nextView: InvestigationNextView = {
    text: nextAction.text,
    announcement: nextAnnouncement,
    action: primaryAction && {
      label: primaryAction.label,
      onClick: () => runNextAction(primaryAction.id),
    },
    forward: forwardStep && {
      label: `次の段へ進む（${forwardStep} ${INVESTIGATION_STEP_NAMES[forwardStep]}）`,
      shortLabel: viewport === 'compact' ? `次へ（${forwardStep}）` : `次の段へ（${forwardStep}）`,
      onClick: () => selectStep(forwardStep),
    },
    returnToRow: nextAction.returnToRow && lastRowItem ? {
      label: `確かめていた行に戻る（${formatTimeOnly(lastRowItem.timestamp_utc, c.timeZone, true)}）`,
      shortLabel: '行に戻る',
      onClick: () => {
        goToStep(3)
        returnToLastRow()
      },
    } : null,
  }

  // ---- 直近 N 時間の自動更新（Issue #547） ----------------------------------------
  // 概要・イベント・グラフと同じ設定（自動更新の有無と間隔）に従う。Provider の外（単体テスト）では既定の有効・5 分。
  const autoRefreshPreferences = useContext(AutoRefreshPreferencesContext)
  const autoRefreshEnabled = autoRefreshPreferences?.autoRefreshEnabled ?? true
  const autoRefreshIntervalMinutes = autoRefreshPreferences?.autoRefreshIntervalMinutes ?? 5
  /**
   * 調査の途中か。真の間は、自動の読み直しで一覧を書き換えずに新しい出来事の件数を知らせる。
   * 今の状態だけで決める（段の済みや調査の跡は、一度付くとその世代の間ずっと真になるので使わない）。
   */
  const investigatingNow = () => {
    if (expandedVisibleCount > 0 || shownHighlight !== null || selectedAlarm !== undefined) return true
    if (c.hasDraft || c.entityInputEdited || c.rangeInputError !== null || exportActivity.active !== null) return true
    if (document.querySelector('dialog[open]')) return true
    const panel = headerRef.current?.parentElement
    // 裏付けの候補の選択・「詳しく」や「移動先」を開いている間は、書き換えると選択や開いた欄が外れる。
    if (panel?.querySelector([
      '.timeline-records input[type="checkbox"]:checked',
      '.timeline-investigation-header__notice-summary [aria-expanded="true"]',
      'details.timeline-investigation-header__menu[open]',
    ].join(', '))) return true
    // 焦点では、値を入れている部品（チェックボックスは上の選択の判定に任せる）と、反映で消えたり作り直されたり
    // しうる場所の中の部品だけ書き換えない。「更新」やプリセットなど反映しても残るボタンに焦点が残っているだけなら
    // 反映する（押したあと眺めているだけで、毎回知らせにならないように）。
    const focused = document.activeElement
    if (!(focused instanceof HTMLElement) || panel?.contains(focused) !== true) return false
    const choice = focused instanceof HTMLInputElement && (focused.type === 'checkbox' || focused.type === 'radio')
    if (isEntryField(focused) && !choice) return true
    return focused.closest(AUTO_REFRESH_VOLATILE_AREAS) !== null
  }
  /**
   * 裏の読み直しを送らないか。書き出し（今の表示・保存した結果）とスナップショットの保存は、`/view` と同じ集計の枠
   * （利用者ごとに既定 1）を使う。ダイアログの操作も使うことがある。
   */
  const autoRefreshBlockedNow = () =>
    exportActivity.active !== null || snapshots.saving || document.querySelector('dialog[open]') !== null
  const investigating = useRef(investigatingNow)
  const autoRefreshBlocked = useRef(autoRefreshBlockedNow)
  useLayoutEffect(() => {
    investigating.current = investigatingNow
    autoRefreshBlocked.current = autoRefreshBlockedNow
  })
  const { backgroundReload } = c
  const autoRefreshIntervalMs = autoRefreshIntervalMinutes * 60_000
  // 描画のたびにタイマーを張り直さないよう、判定は ref から読む。ページが隠れている間は読み直さない。
  const autoRefresh = useCallback(() => {
    if (document.visibilityState === 'hidden') return
    backgroundReload({
      hold: () => investigating.current(),
      block: () => autoRefreshBlocked.current(),
      intervalMs: autoRefreshIntervalMs,
    })
  }, [backgroundReload, autoRefreshIntervalMs])
  useIntervalWhenEnabled(
    autoRefreshEnabled && active && c.conditions.range.mode === 'rolling' && c.savedView === null && c.urlIssue === null,
    autoRefreshIntervalMs,
    autoRefresh,
  )
  /** 知らせのボタンを押した。手の「更新」と同じく読み直し（要確認は付けない）、消えるボタンから一覧の見出しへ焦点を移す。 */
  const reloadFromAutoRefresh = () => {
    refresh()
    const target = itemsHeading.current ?? statusRef.current
    target?.focus({ preventScroll: true })
    // 移り先が画面の外なら、焦点が見えるところまで送る（画面の中なら動かさない）。
    const rect = target?.getBoundingClientRect()
    if (target && rect && (rect.bottom <= 0 || rect.top >= window.innerHeight)) target.scrollIntoView({ block: 'nearest' })
  }
  const autoRefreshLoadedAt = c.loadedPeriod
    ? formatIsoInTimeZone(new Date(c.loadedPeriod.resolvedAtMs).toISOString(), c.timeZone, { omitSeconds: true })
    : null

  return (
    <IncidentLinkDialogProvider active={active} onLinked={markLinked} className={`panel timeline-panel${narrowWorkbench ? '' : ' timeline-panel--wide-workbench'}`}>
      <TimelineInvestigationHeader
        ref={headerRef}
        c={c}
        active={active}
        compact={viewport === 'compact'}
        currentStep={currentStep}
        stepStates={stepStates}
        nextStep={nextAction.step}
        next={nextView}
        hasDataAnchor={dataAnchor !== null}
        onSelectStep={selectStep}
        onNavigate={navigate}
        onRefresh={refresh}
        onReaggregate={() => {
          setReaggregatingSaved(true)
          c.reaggregate()
        }}
        statusText={statusText}
        resultNotices={resultNotices}
        retryLaterReason={retryLaterReason}
        statusRef={statusRef}
        statusNote={statusNoteText}
        snapshotBannerRef={setSnapshotBanner}
        emphasizeSavedNotice={showEntryEmphasis && c.entry === 'saved'}
        savedDetailsRequest={savedDetailsRequest}
      />
      {/* 手掛かりの要約と、症状から調査を始める入口（Issue #554）を 1 行に並べ、行を増やさない */}
      <div className="timeline-lead">
        <TimelineClueSummary
          highlights={data?.highlights ?? null}
          loading={c.loading}
          failed={c.error !== null}
          options={{ includesEvents, showingSaved: c.savedView !== null, hasCollectedSources }}
          periodWide={selectedAlarm !== undefined}
          timeZone={c.timeZone}
          onOpen={() => {
            // 要約は期間全体の手掛かり。アラームの手掛かりを出していたら、期間全体に戻してから移る。
            if (selectedAlarm) selectAlarm('')
            setClueTab('detection')
            navigate(2, 'clues')
          }}
        />
        {!c.symptom && (
          <SymptomStartButton onNavigate={onNavigate} className="btn btn--gray timeline-lead__symptom" buttonRef={symptomStartRef} />
        )}
      </div>
      <TimelineSymptomGuide
        symptom={c.symptom}
        target={{
          kind: symptomTargetKind(c.conditions.entityMoid),
          detailHref: c.conditions.vcenterId && c.conditions.entityMoid
            ? entityDetailHash({ vcenterId: c.conditions.vcenterId, moid: c.conditions.entityMoid, range: entityRangeOf(c.conditions.range) })
            : null,
        }}
        onClose={() => {
          // 閉じると案内の中のボタンが消えるので、要約の行に戻る入口へフォーカスを移す
          flushSync(() => c.clearSymptom())
          symptomStartRef.current?.focus()
        }}
        onNavigate={onNavigate}
        metrics={symptomMetricScope}
        onOpenInMetrics={onOpenInMetrics}
        emptyClues={symptomEmptyClues}
        onOpenCheck={openSymptomCheck}
      />
      <TimelineConditionBar
        ref={conditionsRef}
        headingRef={conditionsHeading}
        c={c}
        compactOpen={compactConditionsOpen}
        onCompactOpenChange={setCompactConditionsOpen}
        entityChoice={entityChoice}
        onPickEntity={pickEntityCandidate}
        onCommitDraft={commitConditions}
        draftTraceNotice={traced ? draftTraceNotice(trace, commitStaleSteps) : null}
      />

      <section className="timeline-now" aria-labelledby={nowHeadingId}>
        <h2 id={nowHeadingId} ref={nowHeading} tabIndex={-1} className="timeline-group-title">今起きていること（期間に関係なし）</h2>
        <div className="timeline-now__panels">
          <CurrentAlarms key={JSON.stringify([vcenterId, entityMoid, active])} vcenterId={vcenterId} entityMoid={entityMoid} active={active} refreshRevision={alarmRefreshRevision} showingSaved={c.savedView !== null} announceError={alarmAnnounceError} />
          <RunningTasks key={JSON.stringify(['running-tasks', vcenterId, entityMoid, active])} vcenterId={vcenterId} entityMoid={entityMoid} active={active} refreshRevision={alarmRefreshRevision} showingSaved={c.savedView !== null} announceError={alarmAnnounceError} />
        </div>
      </section>
      <h2 className="timeline-group-title">選んだ期間の出来事</h2>
      <div
        ref={resultsRef}
        className={recalculating ? 'timeline-results timeline-results--loading' : 'timeline-results'}
        data-narrow={narrowWorkbench || undefined}
        aria-busy={c.loading}
      >
        {resultSections}
      </div>

      <section className="timeline-records" aria-labelledby={recordsId}>
        <h2 id={recordsId} ref={recordsHeading} tabIndex={-1} className="timeline-group-title">調査の保存と共有</h2>
        <div className="timeline-records__grid">
          <TimelineEvidenceSection
            clues={selectedAlarmClues ? alarm : data?.highlights ?? null}
            cluesUnavailableReason={evidenceCluesUnavailableReason}
            timeZone={c.timeZone}
            showingPreviousResult={!resultMatchesConditions}
            evidence={recordedEvidence}
          />
          <section className="timeline-records__frame">
            <h3 className="timeline-section-title">調査資料を出力</h3>
            <TimelineExportControls activity={exportActivity} source={exportSource} timeZone={c.timeZone} onExported={markRecorded} showLabel={false} />
          </section>
          <section className="timeline-records__frame">
            <h3 className="timeline-section-title">チャットで分析</h3>
            {(!canChat || onOpenInChat) && (
              <ChatHandoffButton
                range={c.loadedRange}
                // 表示中の結果の要求から取る。保存済みの結果なら、保存したときの vCenter を使う。
                vcenterId={c.loadedRequest ? (c.loadedRequest.vcenter_id ?? '') : c.conditions.vcenterId}
                narrowedBy={narrowedConditions(c.loadedRequest ? conditionsFromViewRequest(c.loadedRequest) : c.conditions)}
                fromSavedSnapshot={c.savedView !== null}
                permissionReason={canChat ? undefined : TIMELINE_VIEWER_REASON}
                onOpen={(handoff) => {
                  markDone('record')
                  onOpenInChat?.(handoff)
                }}
              />
            )}
          </section>
          <TimelineSnapshotSection
            snapshots={snapshots}
            exportActivity={exportActivity}
            canSaveNow={c.loadedRequest !== null && !c.loading}
            showingSaved={c.savedView !== null}
            shownSnapshotId={shownSnapshotId}
            timeZone={c.timeZone}
            onOpenSnapshotInMetrics={onOpenSnapshotInMetrics}
            onRecorded={markRecorded}
            opened={snapshotOpen}
            onOpen={(item) => openSnapshot(item)}
            onBackToAlertHistory={onBackToAlertHistory}
          />
        </div>
        {incidentLlmSummary && (
          <TimelineLlmSummary vcenters={c.vcenters} timeoutSeconds={incidentLlmSummary.timeoutSeconds} timeZone={c.timeZone}
            active={active} incidentsRevision={incidentsRevision} timelineLoading={c.loading}
            incidentToSelect={incidentToSummarize} onIncidentSelected={onIncidentToSummarizeTaken} />
        )}
      </section>
      <TimelineAutoRefreshNotice active={active} update={c.autoRefreshUpdate} failed={c.autoRefreshFailed}
        loadedAt={autoRefreshLoadedAt} onReload={reloadFromAutoRefresh} />
    </IncidentLinkDialogProvider>
  )
}

/** 既定から変えていて、チャットには引き継がれない条件の名前。 */
function narrowedConditions(c: TimelineConditions): string[] {
  const d = DEFAULT_TIMELINE_CONDITIONS
  const out: string[] = []
  if (c.entity.trim() !== '' || c.entityMoid) out.push('対象')
  if (c.anchor !== null) out.push('起点')
  if (c.sources.length !== d.sources.length || !d.sources.every((k) => c.sources.includes(k))) out.push('種別')
  if (c.minScore !== d.minScore) out.push('最小スコア')
  if (c.cpuThresholdPct !== d.cpuThresholdPct || c.memoryThresholdPct !== d.memoryThresholdPct) out.push('しきい値')
  return out
}

const CHAT_HANDOFF_TITLE =
  '表示中の期間（保存済みの結果なら保存した期間）と vCenter をチャットに渡します。対象・種別・起点などの絞り込みは渡らず、メッセージも自動では送りません。'

/** チャットのタブに期間と vCenter を渡す。チャットが受け付けない期間（90 日超など）は押せない。 */
function ChatHandoffButton({
  range,
  vcenterId,
  narrowedBy,
  fromSavedSnapshot,
  permissionReason,
  onOpen,
}: {
  range: { from: string; to: string } | null
  vcenterId: string
  narrowedBy: string[]
  fromSavedSnapshot: boolean
  permissionReason?: string
  onOpen: (handoff: ChatHandoff) => void
}) {
  const rangeReason = range ? validateApiRange(range) : '結果を読み込むと使えます。'
  const reason = permissionReason ?? rangeReason
  return (
    <ButtonWithDisabledReason
      type="button"
      className="btn btn--gray"
      reason={reason ?? undefined}
      title={reason ? undefined : CHAT_HANDOFF_TITLE}
      onClick={() => { if (range) onOpen({ ...range, vcenterId: vcenterId || null, narrowedBy, fromSavedSnapshot }) }}
    >
      この範囲をチャットで分析
    </ButtonWithDisabledReason>
  )
}
