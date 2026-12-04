import './TimelinePanel.css'
import { AlarmHistoryView } from '../alarms/AlarmHistory'
import { openAlarmHistory } from '../alarms/alarmHistoryAnchor'
import { useAlarmIntervals } from '../alarms/useAlarmIntervals'
import { CurrentAlarms } from '../alarms/AlarmPanels'
import { RunningTasks } from '../alarms/RunningTasks'

import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type ComponentProps } from 'react'

import { apiGet } from '../../api'
import type { IncidentTimelineManualSnapshotListItem } from '../../api/schemas'
import { pickAlarmClueConditions } from '../../api/schemas/incidentTimelineAlarmClues'
import { eventPatternsResponseSchema, type EventPatternsResponse } from '../../api/schemas/eventPatterns'
import { validateApiRange } from '../../datetime/apiRangeLimit'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import type { ChatHandoff } from '../../hooks/chatHandoff'
import type { MetricsFocus } from '../../hooks/metricsReplay'
import { DEFAULT_TIMELINE_CONDITIONS, type TimelineConditions } from '../../routing/timelineHash'
import { useTimelineSnapshots } from '../../hooks/useTimelineSnapshots'
import { useTimelineViewController } from '../../hooks/useTimelineViewController'
import { IncidentLinkDialogProvider } from '../incidents/IncidentLinkDialog'
import { TimelineConditionBar } from './TimelineConditionBar'
import { createGuideLoader } from './eventTypeGuideLoader'
import { TimelineExportControls } from './TimelineExportControls'
import { useTimelineExportActivity } from './useTimelineExportActivity'
import { ConfigChangesCard, TimelineHighlights } from './TimelineHighlights'
import { buildClueLinks, type ClueActions, type ClueTab } from './clueLinks'
import { needsPatternEventTypes } from './clueRows'
import { AlarmClueCards } from './AlarmClueCards'
import { useAlarmClues } from './useAlarmClues'
import { TimelineConfigDiffSection } from './TimelineConfigDiffSection'
import { TimelineImpactSection } from './TimelineImpactSection'
import { TimelineTopVmsSection } from './TimelineTopVmsSection'
import { TimelineItemList } from './TimelineItemList'
import { TimelineAlarmLanes } from './TimelineAlarmLanes'
import { TimelineItemMarkers, type ItemMarkerSelection } from './TimelineItemMarkers'
import { TimelineOverviewChart } from './TimelineOverviewChart'
import { TimelineSnapshotSection } from './TimelineSnapshotSection'
import { KIND_LABELS } from './timelineLabels'
import { scrollTimelineTarget } from './timelineScroll'
import {
  defaultImpactTime,
  groupTimelineItemsByFilter,
  isMetricOmitted,
  omittedKindLabels,
  nearestItemIdToAnchor,
  omittedSourceMessages,
  sortTimelineItems,
  TIMELINE_ITEM_FILTERS,
  unknownTimelineItemSources,
  type TimelineItemFilter,
} from './timelineModel'

function goTo(target: HTMLElement | null, scrollTarget = target) {
  target?.focus({ preventScroll: true })
  scrollTimelineTarget(scrollTarget, 'start')
}

const JUMP_LABELS = {
  anchor: '起点付近へ移動',
  overview: '件数の推移を見る',
  items: '出来事の一覧を見る',
  target: '影響範囲と変更を見る',
  records: '保存と共有へ',
}
type JumpDestination = keyof typeof JUMP_LABELS

const ITEM_FILTER_LABELS: Record<TimelineItemFilter, string> = {
  all: 'すべて',
  notable: '重大・エラー・警告',
  config: '構成変更',
}

function isNarrowWorkbench() {
  return window.innerWidth <= 1023
}

/**
 * タイムライン: 開くと自動で読み込み、期間・対象・種別の条件を URL に持つ。
 */
export function TimelinePanel({
  onError,
  onOpenSnapshotInMetrics,
  snapshotToOpen,
  onSnapshotOpenRequested,
  onOpenInMetrics,
  onOpenInChat,
  active = true,
}: {
  onError: (e: string | null) => void
  snapshotToOpen?: { id: string; nonce: number } | null
  onSnapshotOpenRequested?: () => void
  onOpenSnapshotInMetrics?: (item: IncidentTimelineManualSnapshotListItem) => void
  /** 行から「グラフで開く」。期間・vCenter・起点の目印を渡す。 */
  onOpenInMetrics?: (focus: MetricsFocus) => void
  /** 「この範囲をチャットで分析」。渡すと操作を出す（チャットを使える権限があるときだけ渡す）。期間と vCenter だけを渡す。 */
  onOpenInChat?: (handoff: ChatHandoff) => void
  /** このタブが表示中か。表示中のときだけ URL を書き、戻ったときに読み直す。 */
  active?: boolean
}) {
  const c = useTimelineViewController(onError, { active })
  const resultsRef = useRef<HTMLDivElement>(null)
  const focusBeforeResize = useRef<HTMLElement | null>(null)
  const subscribeToWorkbenchWidth = useCallback((onChange: () => void) => {
    let previous = isNarrowWorkbench()
    const onResize = () => {
      const narrow = isNarrowWorkbench()
      if (narrow === previous) return
      previous = narrow
      const focused = document.activeElement
      focusBeforeResize.current = focused instanceof HTMLElement && resultsRef.current?.contains(focused) ? focused : null
      onChange()
    }
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [])
  const narrowWorkbench = useSyncExternalStore(subscribeToWorkbenchWidth, isNarrowWorkbench)
  const workbenchColumnClass = narrowWorkbench ? '' : ' timeline-workbench__column'
  useLayoutEffect(() => {
    // DOM の移動だけで外れたフォーカスを戻す。別の操作に移った場合はそのままにする。
    const focused = focusBeforeResize.current
    focusBeforeResize.current = null
    if (active && focused?.isConnected && document.activeElement === document.body) {
      focused.focus({ preventScroll: true })
    }
  }, [active, narrowWorkbench])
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
  useEffect(() => {
    if (!active || !snapshotToOpen || requestedSnapshot.current === snapshotToOpen.nonce) return
    requestedSnapshot.current = snapshotToOpen.nonce
    void selectSnapshot(snapshotToOpen.id)
    onSnapshotOpenRequested?.()
  }, [active, snapshotToOpen, selectSnapshot, onSnapshotOpenRequested])
  const [expandedIds, setExpandedIds] = useState<ReadonlySet<string>>(new Set())
  const [itemFilter, setItemFilter] = useState<TimelineItemFilter>('all')
  const [reveal, setReveal] = useState<{ id: string; nonce: number; expand: boolean } | null>(null)
  const revealNonce = useRef(0)
  const [markerHighlight, setMarkerHighlight] = useState<{
    ids: ReadonlySet<string>
    kindLabel: string
    rangeLabel?: string
    clueKey?: string
    snapshotId: string | undefined
    conditionsKey: string | null
    /** 押したときに要求していた条件。これが変わったら、応答を待たずに解除する。 */
    requestedConditionsKey: string | null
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
  const overviewSection = useRef<HTMLDivElement>(null)
  const targetSection = useRef<HTMLHeadingElement>(null)
  const recordsHeading = useRef<HTMLHeadingElement>(null)
  const navigationRef = useRef<HTMLDivElement>(null)
  const jumpMenuRef = useRef<HTMLDetailsElement>(null)
  const [jumpMenuOpen, setJumpMenuOpen] = useState(false)
  const conditionsRef = useRef<HTMLElement>(null)
  const statusRef = useRef<HTMLParagraphElement>(null)
  const highlightsHeading = useRef<HTMLHeadingElement>(null)
  const alarmPickerRef = useRef<HTMLSelectElement>(null)
  const [clueTab, setClueTab] = useState<ClueTab>('detection')
  const pendingClueKey = useRef<string | null>(null)
  const clearClueEmphasis = useRef<(() => void) | undefined>(undefined)
  useEffect(() => () => clearClueEmphasis.current?.(), [])
  const [alarmSelection, setAlarmSelection] = useState<{ id: string; requestKey: string } | null>(null)
  const focusedControl = useRef<{ target: Element; inResults: boolean } | null>(null)

  useLayoutEffect(() => {
    const navigation = navigationRef.current
    const panel = navigation?.parentElement
    if (!active || !navigation || !panel) return
    const tabs = panel.closest('.app')?.querySelector<HTMLElement>('.tabs')
    const page = document.documentElement
    const updateScrollOffsets = () => {
      const jumpHeight = navigation.offsetHeight
      const tabsHeight = tabs?.offsetHeight ?? 0
      if (jumpHeight) panel.style.setProperty('--timeline-jump-height', `${jumpHeight}px`)
      if (tabsHeight) panel.style.setProperty('--timeline-tabs-height', `${tabsHeight}px`)
      // 列の上端をページに合わせるときに、固定バーの高さを空ける。
      if (!narrowWorkbench && jumpHeight) {
        const pageJumpHeight = Math.ceil(navigation.getBoundingClientRect().height) || jumpHeight
        page.style.setProperty('--timeline-page-scroll-padding', `${tabsHeight + pageJumpHeight}px`)
      }
    }
    updateScrollOffsets()
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(updateScrollOffsets)
    observer?.observe(navigation, { box: 'border-box' })
    if (tabs) observer?.observe(tabs, { box: 'border-box' })
    return () => {
      observer?.disconnect()
      if (!narrowWorkbench) page.style.removeProperty('--timeline-page-scroll-padding')
    }
  }, [active, narrowWorkbench])

  useEffect(() => {
    if (!active) return
    const closeOnOutsidePointer = (event: PointerEvent) => {
      const menu = jumpMenuRef.current
      if (menu?.open && event.target instanceof Node && !menu.contains(event.target)) menu.open = false
    }
    document.addEventListener('pointerdown', closeOnOutsidePointer)
    return () => document.removeEventListener('pointerdown', closeOnOutsidePointer)
  }, [active])

  useEffect(() => {
    if (!active) return
    const rememberFocus = (event: FocusEvent) => {
      const target = event.target
      focusedControl.current = target instanceof Element && [
        snapshotBanner.current, conditionsRef.current, navigationRef.current, resultsRef.current,
      ].some((section) => section?.contains(target))
        ? { target, inResults: resultsRef.current?.contains(target) ?? false }
        : null
    }
    document.addEventListener('focusin', rememberFocus)
    return () => {
      document.removeEventListener('focusin', rememberFocus)
      focusedControl.current = null
    }
  }, [active])

  useLayoutEffect(() => {
    const control = focusedControl.current
    if (!active || !control || control.target.isConnected || document.activeElement !== document.body) return
    focusedControl.current = null
    const fallback = control.inResults && c.data
      ? itemsHeading.current ?? statusRef.current
      : statusRef.current
    fallback?.focus({ preventScroll: true })
  })

  useEffect(() => {
    const snapshot = c.savedView ?? c.notice
    if (!active || focusedSnapshot.current === snapshot) return
    focusedSnapshot.current = snapshot
    if (snapshot) goTo(snapshotBanner.current)
  }, [active, c.savedView, c.notice])
  const setSnapshotBanner = useCallback((element: HTMLElement | null) => {
    snapshotBanner.current = element
  }, [])

  const { data } = c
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
  // 表とグラフの帯で、同じ 1 ページ目を使う（同じ要求を二重に出さない）
  const alarmPage = useAlarmIntervals(
    { vcenterId: alarmScope.vcenterId, entityMoid: alarmScope.entityMoid, period: alarmPeriod, loading: alarmLoading, active },
    alarmRefreshRevision,
  )
  const alarmCount = (alarmPage.lastData?.red_count ?? 0) + (alarmPage.lastData?.yellow_count ?? 0)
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
    selectAlarm(id)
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
  if (c.savedView) alarmLaneNotes.push('保存時点ではなく、現在の記録から取得しています。')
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
    || data.highlights.detected_patterns.some((pattern) => needsPatternEventTypes(pattern, data.items))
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
  // 条件を変えた要求が失敗して応答が残らなくても、条件を変えた時点で解除する
  const highlightOutdated = markerHighlight !== null && (markerHighlight.snapshotId !== snapshotId
    || markerHighlight.requestedConditionsKey !== c.requestedConditionsKey)
  const matchingHighlight = !highlightOutdated && markerHighlight?.conditionsKey === c.loadedConditionsKey ? markerHighlight : null
  const matchedItems = matchingHighlight ? sortedItems.filter(({ id }) => matchingHighlight.ids.has(id)) : []
  if (highlightOutdated) {
    setMarkerHighlight(null)
  } else if (data && markerHighlight) {
    // 失敗で応答が無い間は判定を保留し、次の読み込み結果と照合する。
    if (matchedItems.length === 0) {
      setMarkerHighlight(null)
    } else if ([...markerHighlight.ids].some((id) => !listedIds.has(id))) {
      setMarkerHighlight({ ...markerHighlight, ids: new Set(matchedItems.map(({ id }) => id)) })
    }
  }
  const highlightedItems = matchedItems.filter(({ id }) => visibleIds.has(id))
  const highlightedCount = highlightedItems.reduce((total, item) => total + item.count, 0)
  const hiddenHighlightCount = matchedItems.length - highlightedItems.length
  const bannerVisible = matchedItems.length > 0 || recalculating
  const highlightedRowIds = matchingHighlight?.ids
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
  }, [active, bannerVisible, highlightedRowIds, hiddenHighlightCount, narrowWorkbench, recalculating])
  // 起点は結果を取ったときのもの。条件を変えた直後に、古い結果の上へ新しい起点を描かない
  const resultSources = c.loadedRequest?.sources ?? c.conditions.sources
  const includesEvents = resultSources.includes('event')
  const resultEntity = c.savedView ? c.conditions.entity : c.loadedRequest?.entity
  const resultEntityMoid = c.savedView ? entityMoid : c.loadedRequest?.entity_moid
  const logsNotCollected = resultSources.includes('log') && Boolean(resultEntityMoid) && !resultEntity?.trim()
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

  const toggle = useCallback((id: string) => {
    setExpandedIds((prev) => {
      const next = new Set(prev)
      if (!next.delete(id)) next.add(id)
      return next
    })
  }, [])

  const revealItem = useCallback((id: string, expand: boolean) => {
    if (expand) setExpandedIds((prev) => new Set(prev).add(id))
    setReveal({ id, expand, nonce: ++revealNonce.current })
  }, [])

  const openItem = useCallback((id: string) => {
    if (listedIds.has(id) && !visibleIds.has(id)) setItemFilter('all')
    revealItem(id, true)
  }, [listedIds, visibleIds, revealItem])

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

  const highlightRows = ({ ids, kindLabel, rangeLabel, clueKey }: Pick<ItemMarkerSelection, 'ids' | 'kindLabel'> & {
    rangeLabel?: string
    clueKey?: string
  }, expand = false) => {
    const idSet = new Set(ids)
    const first = sortedItems.find(({ id }) => idSet.has(id))
    if (!first) return
    if (ids.some((id) => listedIds.has(id) && !visibleIds.has(id))) setItemFilter('all')
    setMarkerHighlight({
      ids: idSet, kindLabel, rangeLabel, clueKey, snapshotId,
      conditionsKey: c.loadedConditionsKey, requestedConditionsKey: c.requestedConditionsKey, lastMovedId: first.id,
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
    find: (clue) => clueLinks.byData.get(clue),
    highlight: (link, includeRelated) => {
      const rows = includeRelated ? [...link.primary, ...link.related] : link.primary
      highlightRows({ ids: rows.map(({ id }) => id), kindLabel: link.name, clueKey: link.key }, !includeRelated && rows.length === 1)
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
  const highlightedClueKey = matchingHighlight?.clueKey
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

  // 種別を省いたときは、「N 件の出来事」が省いた種別を含まないことを添える（ライブ領域でも読み上げる）
  const omittedKinds = omittedKindLabels(data?.omitted_sources ?? [])
  const statusNotes = omittedKinds.length > 0 ? [`${omittedKinds.join('・')}は省いています`] : []
  if (logsNotCollected) statusNotes.push('ログは対象名が無いため集計していません')
  const addedConfigCount = data?.config_change_items_shown ?? 0
  if (addedConfigCount > 0) statusNotes.push(`ほかに構成変更 ${addedConfigCount} 行を一覧に足しています`)
  const statusNote = statusNotes.length > 0 ? `（${statusNotes.join('。')}）` : ''
  const shownItemCount = data ? data.items.length - addedConfigCount : 0
  const statusText = c.loading
    ? (recalculating ? recalculationNotice : reaggregatingSaved ? '再集計中…' : '読み込み中…')
    : data
      ? data.truncated
        ? `${data.total_items} 件中 ${shownItemCount} 件の出来事を表示しています${statusNote}。`
        : `${shownItemCount} 件の出来事を表示しています${statusNote}。`
      : ''


  const conditionsButton = (
    <button type="button" className="btn btn--gray" onClick={() => goTo(conditionsRef.current)}>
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
    : logsNotCollected ? 'この条件で表示できる手掛かりはありません。調査条件で対象を見直してください。'
      : data?.total_items === 0 ? 'この期間の出来事は 0 件です。調査条件で期間や対象を見直してください。'
        : 'この期間の出来事から表示できる手掛かりがありません。調査条件で期間や対象を見直してください。'
  // 期間を広げても取得できないときは、調査条件を見直せるようにする。
  const incompleteListReason = omittedMessages.length > 0
    ? 'この期間に、一覧へ表示できる出来事はありません。期間を短くするか、対象を絞ってください。'
    : logsNotCollected ? 'この条件で一覧に表示できる出来事はありません。' : null
  const topEntity = data?.highlights.top_entities.find((entity) => entity.vcenter_id && entity.entity_moid)
  const topEntityVCenter = topEntity && (
    topEntity.vcenter_name || c.vcenters.find(({ id }) => id === topEntity.vcenter_id)?.name || topEntity.vcenter_id
  )
  const overview = (
    <div key="overview" className="timeline-results__overview" ref={overviewSection} tabIndex={-1}>
      {c.canUndoZoom ? (
        <p>
          <button type="button" className="btn btn--gray" onClick={c.undoZoom}>
            絞り込み前の期間に戻す
          </button>
        </p>
      ) : null}
      {data ? <TimelineOverviewChart
        buckets={data.overview}
        bucketSeconds={data.bucket_seconds}
        toUtc={data.to_utc}
        anchorUtc={dataAnchor}
        timeZone={c.timeZone}
        metricOmitted={metricOmitted}
        headingAction={alarmCount > 0 && (
          <button type="button" className="btn btn--gray" onClick={openAlarmHistory}>
            選択期間のアラームを見る（{alarmCount} 件）
          </button>
        )}
        scopeNotice={logsNotCollected ? '対象名が無いため、エラーログは集計していません。' : undefined}
        emptyNotice={!overviewHasCounts && resultExplanation(
          omittedMessages.length > 0 ? omittedResultsReason
            : logsNotCollected ? 'この条件で表示できる集計はありません。' : 'この期間に集計された出来事はありません。',
        )}
        onSelectRange={(range) => {
          if (validateApiRange(range) === null) c.zoomTo(range)
        }}
        lanes={
          <>
            <TimelineItemMarkers
              items={data.items}
              sortedItems={sortedItems}
              highlightedIds={matchingHighlight?.ids}
              buckets={data.overview}
              bucketSeconds={data.bucket_seconds}
              toUtc={data.to_utc}
              timeZone={c.timeZone}
              anchorUtc={dataAnchor}
              truncatedItemCount={data.truncated ? shownItemCount : null}
              truncatedConfigChangeCount={data.config_change_items_truncated ? data.config_change_items_shown : null}
              onHighlight={highlightRows}
            />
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
          <h3 id={unavailableOverviewHeadingId} className="timeline-section-title">件数の推移</h3>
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
          {matchingHighlight && highlightedItems.length > 0 && (
            <>{matchingHighlight.kindLabel}{matchingHighlight.rangeLabel && `・${matchingHighlight.rangeLabel}`} の {highlightedItems.length} 行を強調しています
              {highlightedCount !== highlightedItems.length && `（出来事 ${highlightedCount} 件）`}</>
          )}
          {hiddenHighlightCount > 0 && (
            <>{highlightedItems.length > 0 && '。'}絞り込みで {hiddenHighlightCount} 行を隠しています</>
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
        {matchedItems.length > 0 && highlightedClueKey && (
          <button type="button" className="btn btn--gray" onClick={() => goToClue(highlightedClueKey)}>
            手掛かりに戻る
          </button>
        )}
        {matchedItems.length > 0 && <button type="button" className="btn btn--gray" onClick={() => {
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
              <p className="table-empty">この期間に出来事はありません。</p>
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
          expandedIds={expandedIds}
          highlightedIds={matchingHighlight?.ids}
          cluesByRow={clueLinks.byRow}
          onGoToClue={goToClue}
          onToggle={toggle}
          reveal={reveal}
          guideLoader={guideLoader}
          onFilterEntity={c.filterByEntity}
          onSetAnchor={c.setAnchor}
          onOpenInMetrics={onOpenInMetrics}
        />
      )) : unavailableResult}
    </section>
  )
  const primaryJump = data && (dataAnchor ? 'anchor' : 'overview')
  const otherJumps: JumpDestination[] = []
  if (data) otherJumps.push('items')
  if (dataAnchor) otherJumps.push('overview')
  if (showImpact) otherJumps.push('target')
  otherJumps.push('records')

  const jumpTo = (destination: JumpDestination) => {
    if (destination === 'anchor' && nearestAnchorId && !c.loading) {
      openItem(nearestAnchorId)
      return
    }
    const target = {
      anchor: itemsHeading.current,
      overview: overviewSection.current,
      items: itemsHeading.current,
      target: targetSection.current,
      records: recordsHeading.current,
    }[destination]
    // 2 列では見出しと並び順の行全体を列の上に出す。
    const headingRow = !narrowWorkbench && (destination === 'items' || destination === 'anchor')
      ? target?.parentElement
      : null
    goTo(target, headingRow ?? target)
  }

  const workbenchLeft = (
    <section key="workbench-left" className={`timeline-workbench__left${workbenchColumnClass}`} aria-label="手掛かりと影響">
      {recalculating && (
        <p ref={leftRecalculationNotice} className="timeline-workbench__recalculating" aria-hidden="true" data-workbench-sticky>
          {recalculationNotice}
        </p>
      )}
      <section className="timeline-highlights" aria-labelledby={highlightsHeadingId}>
        <h3 id={highlightsHeadingId} ref={highlightsHeading} tabIndex={-1} className="timeline-section-title">自動で見つけた手掛かり</h3>
        {data ? (
          <TimelineHighlights
            highlights={data.highlights}
            tab={clueTab}
            onChangeTab={setClueTab}
            noItems={data.total_items === 0}
            emptyNotice={resultExplanation(cluesEmptyReason)}
            alarmPicker={selectableAlarms.length > 0 && (
              <div className="timeline-highlights__alarm-picker">
                <label>
                  手掛かりを探すアラーム
                  <select ref={alarmPickerRef} value={selectedAlarm?.id ?? ''} onChange={(event) => selectAlarm(event.target.value)}>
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
            logsNotCollected={logsNotCollected}
            hasCollectedSources={hasCollectedSources}
            showingSaved={c.savedView !== null}
            entityFiltered={c.savedView ? Boolean(c.conditions.entity.trim() || c.conditions.entityMoid) : Boolean(c.loadedRequest?.entity || c.loadedRequest?.entity_moid)}
            omittedKinds={omittedKinds}
            anchorUtc={dataAnchor}
            period={{ from: data.from_utc, to: data.to_utc }}
            timeZone={c.timeZone}
            onFilterEntity={c.filterByEntity}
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
      />

      <section className="timeline-target-sections" aria-labelledby={targetHeadingId}>
        <h3 id={targetHeadingId} className="timeline-section-title" ref={targetSection} tabIndex={-1}>絞った対象の影響範囲と変更</h3>
        {showImpact ? (
          <>
            <p className="hint">指定した対象（moid）に関係する構成要素、構成の差分、構成変更などを確かめられます。</p>
            {c.savedView && <p className="hint">影響範囲・負荷の高い VM・構成の差分は、現在取得できる記録を参照しています。</p>}
            <TimelineImpactSection
              vcenterId={vcenterId}
              entityMoid={entityMoid}
              period={impactPeriod}
              timelineFailed={c.impactTimelineState === 'failed'}
              timeZone={c.timeZone}
              onFilterEntity={c.filterByEntity}
            />
            {configDiffQuery?.vcenter_id === vcenterId && configDiffQuery.entity_moid === entityMoid && (
              <TimelineConfigDiffSection
                key={JSON.stringify([vcenterId, entityMoid])}
                query={configDiffQuery}
                showingSaved={c.savedView !== null}
                timeZone={c.timeZone}
              />
            )}
            {changesWithTarget && (
              <ConfigChangesCard
                highlights={data.highlights}
                showingSaved={c.savedView !== null}
                anchorUtc={dataAnchor}
                clueActions={clueActions}
                timeZone={c.timeZone}
                onFilterEntity={c.filterByEntity}
                onSetAnchor={c.setAnchor}
              />
            )}
            <TimelineTopVmsSection
              key={JSON.stringify(['top-vms', vcenterId, entityMoid])}
              vcenterId={vcenterId}
              hostMoid={entityMoid}
              period={impactPeriod}
              timelineFailed={c.impactTimelineState === 'failed'}
              timeZone={c.timeZone}
              onOpenInMetrics={onOpenInMetrics}
            />
          </>
        ) : !data || (vcenterId && entityMoid) ? unavailableResult : (
          <div className="timeline-result-explanation">
            <p className="hint">vCenter と対象（ホスト・VM）を 1 つに決めると、影響範囲・構成の差分・構成変更・負荷の高い VM をここで確かめられます。</p>
            {topEntity ? (
              <button type="button" className="btn btn--gray"
                onClick={() => {
                  c.filterByEntity(topEntity.entity_name, topEntity.vcenter_id, topEntity.entity_moid)
                  targetSection.current?.focus({ preventScroll: true })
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
    </section>
  )
  const itemsFirst = narrowWorkbench && (c.entryHasAnchor || c.savedView !== null)

  return (
    <IncidentLinkDialogProvider active={active} className={`panel timeline-panel${narrowWorkbench ? '' : ' timeline-panel--wide-workbench'}`}>
      <div ref={navigationRef} className="timeline-jump-controls" role="group" aria-label="調査箇所への移動">
        {primaryJump && (
          <button type="button" className="btn btn--filled" onClick={() => jumpTo(primaryJump)}>{JUMP_LABELS[primaryJump]}</button>
        )}
        <div className="timeline-jump-controls__buttons">
          {otherJumps.map((destination) => (
            <button key={destination} type="button" className="btn btn--gray" onClick={() => jumpTo(destination)}>
              {JUMP_LABELS[destination]}
            </button>
          ))}
        </div>
        <details ref={jumpMenuRef} className="timeline-jump-controls__menu"
          onToggle={(event) => setJumpMenuOpen(event.currentTarget.open)}
          onBlur={(event) => {
            if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) event.currentTarget.open = false
          }}
          onKeyDown={(event) => {
            if (event.key !== 'Escape' || !event.currentTarget.open) return
            event.preventDefault()
            event.currentTarget.open = false
            event.currentTarget.querySelector('summary')?.focus({ preventScroll: true })
          }}>
          <summary className="btn btn--gray">移動先</summary>
          {jumpMenuOpen && (
            <div className="timeline-jump-controls__options">
              {otherJumps.map((destination) => (
                <button key={destination} type="button" className="btn btn--gray" onClick={() => {
                  if (jumpMenuRef.current) jumpMenuRef.current.open = false
                  jumpTo(destination)
                }}>{JUMP_LABELS[destination]}</button>
              ))}
            </div>
          )}
        </details>
      </div>
      {c.notice ? (
        <p ref={setSnapshotBanner} tabIndex={-1} className="timeline-truncated" role="note" aria-label="読み込みの注記">
          {c.notice}
        </p>
      ) : null}
      {c.savedView ? (
        <div ref={setSnapshotBanner} tabIndex={-1} className="timeline-saved-banner" role="note" aria-label="保存時点の内容">
          <p>
            <strong>保存時点の内容を表示しています。</strong>
            保存した日時: {formatIsoInTimeZone(c.savedView.savedAt, c.timeZone)}（{c.timeZone}）。
          </p>
          <p>保存した期間: {formatIsoInTimeZone(c.savedView.range.from, c.timeZone)} ～ {formatIsoInTimeZone(c.savedView.range.to, c.timeZone)}</p>
          <p className="timeline-saved-banner__hint">
            元のイベント・ログ・メトリクスが保持期間を過ぎていると、行の「イベント」「ログで開く」「グラフ」の先は空になります。
            「この対象で絞る」「ここを起点にする」は、現在のデータでの再集計になります。
          </p>
          <p className="timeline-saved-banner__memo">運用メモ: {c.savedView.note}</p>
          <button type="button" className="btn btn--gray" onClick={() => {
            setReaggregatingSaved(true)
            c.reaggregate()
          }}>
            現在のデータで再集計
          </button>
        </div>
      ) : null}
      <TimelineConditionBar ref={conditionsRef} c={c} onRefresh={refresh} />

      {/* 期間の条件に従わない欄と、選んだ期間の結果を見出しで分ける。読み込みの状態・注記・エラーは期間の結果の側に置く */}
      <section className="timeline-now" aria-labelledby={nowHeadingId}>
        <h2 id={nowHeadingId} className="timeline-group-title">今起きていること（期間に関係なし）</h2>
        <div className="timeline-now__panels">
          <CurrentAlarms key={JSON.stringify([vcenterId, entityMoid, active])} vcenterId={vcenterId} entityMoid={entityMoid} active={active} refreshRevision={alarmRefreshRevision} showingSaved={c.savedView !== null} />
          <RunningTasks key={JSON.stringify(['running-tasks', vcenterId, entityMoid, active])} vcenterId={vcenterId} entityMoid={entityMoid} active={active} refreshRevision={alarmRefreshRevision} showingSaved={c.savedView !== null} />
        </div>
      </section>
      <h2 className="timeline-group-title">選んだ期間の出来事</h2>
      {c.loadedRange && !c.savedView ? (
        <p className="timeline-loaded-range">
          読み込んだ期間: {formatIsoInTimeZone(c.loadedRange.from, c.timeZone)} ～{' '}
          {formatIsoInTimeZone(c.loadedRange.to, c.timeZone)}（{c.timeZone}）
        </p>
      ) : null}

      <p ref={statusRef} tabIndex={-1} className="timeline-status" role="status" aria-label="タイムラインの読み込み" aria-live="polite">
        {statusText}
      </p>
      {data && (data.truncated || data.config_change_items_truncated || omittedMessages.length > 0) ? (
        <section className="timeline-notices" aria-label="表示結果の注記">
          {data.truncated ? (
            <p className="timeline-truncated" role="note">
              {data.total_items} 件中 {shownItemCount} 件を表示しています。期間や対象を絞ってください
            </p>
          ) : null}
          {data.config_change_items_truncated ? (
            <p className="timeline-truncated" role="note">
              構成変更の行は、{dataAnchor ? '起点' : '期間の終わり'}に近い {data.config_change_items_shown} 件だけを一覧に出しています
            </p>
          ) : null}
          {omittedMessages.map((message) => (
            <p key={message} className="timeline-truncated" role="note">
              {message}
            </p>
          ))}
        </section>
      ) : null}
      {c.error ? (
        <div className="error-banner timeline-error" role="alert">
          <p>{retryLaterReason ?? c.error.message}</p>
          {c.error.kind !== 'invalid' ? (
            <button type="button" className="btn btn--gray" onClick={refresh}>
              再読み込み
            </button>
          ) : null}
        </div>
      ) : null}

      <div
        ref={resultsRef}
        className={recalculating ? 'timeline-results timeline-results--loading' : 'timeline-results'}
        data-narrow={narrowWorkbench || undefined}
        aria-busy={c.loading}
      >
        {itemsFirst ? [items, overview, workbenchLeft] : [overview, workbenchLeft, items]}
      </div>

      <section className="timeline-records" aria-labelledby={recordsId}>
        <h2 id={recordsId} ref={recordsHeading} tabIndex={-1} className="timeline-group-title">調査の保存と共有</h2>
        <p className="hint">
          {onOpenInChat
            ? '調査資料（Markdown・ZIP）の出力、チャットへの引き継ぎ、スナップショットの保存ができます。'
            : '調査資料（Markdown・ZIP）の出力と、スナップショットの保存ができます。'}
        </p>
        <TimelineExportControls activity={exportActivity} source={exportSource} timeZone={c.timeZone} />
        {onOpenInChat && c.loadedRange ? (
          <ChatHandoffButton
            range={c.loadedRange}
            // 期間と同じく、表示中の結果の要求から取る（保存済みの結果の表示中は、保存した要求の条件）
            vcenterId={c.loadedRequest ? (c.loadedRequest.vcenter_id ?? '') : c.conditions.vcenterId}
            narrowedBy={narrowedConditions({ ...c.conditions, entity: c.entityInput })}
            fromSavedSnapshot={c.savedView !== null}
            onOpen={onOpenInChat}
          />
        ) : null}
        <TimelineSnapshotSection
          snapshots={snapshots}
          exportActivity={exportActivity}
          canSaveNow={c.loadedRequest !== null && !c.loading}
          showingSaved={c.savedView !== null}
          timeZone={c.timeZone}
          onOpenSnapshotInMetrics={onOpenSnapshotInMetrics}
        />
      </section>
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
  onOpen,
}: {
  range: { from: string; to: string }
  vcenterId: string
  narrowedBy: string[]
  fromSavedSnapshot: boolean
  onOpen: (handoff: ChatHandoff) => void
}) {
  const invalid = validateApiRange(range)
  return (
    <p>
      <button
        type="button"
        className="btn btn--gray"
        disabled={invalid !== null}
        title={invalid ? `チャットに渡せません。${invalid}` : CHAT_HANDOFF_TITLE}
        onClick={() => onOpen({ from: range.from, to: range.to, vcenterId: vcenterId || null, narrowedBy, fromSavedSnapshot })}
      >
        この範囲をチャットで分析
      </button>
    </p>
  )
}
