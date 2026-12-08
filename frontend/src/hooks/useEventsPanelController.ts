import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { correlationHash, readCorrelationRange } from '../routing/correlationRange'
import { createQuietHashWriter } from '../routing/quietHash'
import type { SharedTimelineCondition, TimelineCopyResult } from './timelineConditionShare'
import { apiGet } from '../api'
import type { EventRow, VCenter } from '../api/schemas'
import { normalizeEventListPayload } from '../api/schemas'
import { resolveEventApiRange } from '../datetime/graphRange'
import { parseApiUtcInstantMs } from '../datetime/formatIsoInTimeZone'
import { useTimeZone } from '../datetime/useTimeZone'
import {
  EMPTY_ZONED_RANGE_PARTS,
  zonedRangePartsFromUtcIsoEndpoints,
  zonedRangePartsToCombinedInputs,
  type ZonedRangeParts,
} from '../datetime/zonedRangeParts'
import { buildEventListSearchParams } from '../events/buildEventListQuery'
import { DEFAULT_EVENT_LIST_MIN_SCORE, EVENT_PAGE_SIZES } from '../events/constants'
import { eventRowToCsvRow } from '../events/eventRowToCsv'
import {
  buildEventExportFilename,
  downloadEventListCsv,
  eventRowsToCsv,
} from '../events/eventCsv'
import { fetchAllEventsForExport } from '../events/fetchAllEventsForExport'
import { useEventCommentEdit } from './useEventCommentEdit'
import { useListLoad, type ListLoadOptions, type ListQuery, type ListStatus } from './useListLoad'
import { asArray } from '../utils/asArray'
import { toErrorMessage } from '../utils/errors'

export type EventsPanelPageSize = (typeof EVENT_PAGE_SIZES)[number]

/** 一覧の状態（``useListLoad`` の ``ListStatus``）。 */
export type EventListStatus = ListStatus

export type EventListLoadOptions = ListLoadOptions

/**
 * イベント一覧の取得・ページング・CSV 出力・運用メモ編集の状態と副作用をまとめる。
 */
export function useEventsPanelController(onError: (e: string | null) => void) {
  const { timeZone } = useTimeZone()
  const initialLink = readCorrelationRange('events')
  const [linkedRange, setLinkedRange] = useState(initialLink)
  /** 相関リンクで開き直した回数。同じ条件のリンクでも取り直すよう、一覧の取得条件の ``key`` に混ぜる（API には送らない） */
  const [linkNonce, setLinkNonce] = useState(0)
  const [vcenterId, setVcenterId] = useState(initialLink?.vcenterId ?? '')
  const [vcenters, setVcenters] = useState<VCenter[]>([])
  useEffect(() => {
    let cancelled = false
    apiGet<unknown>('/api/vcenters').then((raw) => {
      if (!cancelled) setVcenters(asArray<VCenter>(raw))
    }).catch((e) => { if (!cancelled) onError(toErrorMessage(e)) })
    return () => { cancelled = true }
  }, [onError])
  const [rows, setRows] = useState<EventRow[]>([])
  const [total, setTotal] = useState(0)
  const [minScore, setMinScore] = useState(initialLink?.minScore ?? DEFAULT_EVENT_LIST_MIN_SCORE)
  const [filterEventType, setFilterEventType] = useState(initialLink?.eventType ?? '')
  const [filterSeverity, setFilterSeverity] = useState('')
  const [filterMessage, setFilterMessage] = useState('')
  const [filterComment, setFilterComment] = useState('')
  const [filterEntity, setFilterEntity] = useState('')
  const [pageSize, setPageSize] = useState<EventsPanelPageSize>(50)
  const [page, setPage] = useState(1)
  const [exporting, setExporting] = useState(false)
  const [rangeParts, setRangePartsState] = useState<ZonedRangeParts>(() => initialLink
    ? zonedRangePartsFromUtcIsoEndpoints(initialLink.from, initialLink.to, timeZone) : EMPTY_ZONED_RANGE_PARTS)
  const setRangeParts = (next: ZonedRangeParts) => { setLinkedRange(null); setRangePartsState(next) }
  const [hashWriter] = useState(createQuietHashWriter)
  useEffect(() => {
    const sync = (event: HashChangeEvent) => {
      // 「タイムラインの条件を使う」で書き換えた URL の通知（happy-dom）は取り込まない（写した対象などを消さない）
      if (hashWriter.isOwnEcho(event)) return
      const link = readCorrelationRange('events')
      if (!link) return
      setLinkedRange(link); setLinkNonce((n) => n + 1); setVcenterId(link.vcenterId)
      setRangePartsState(zonedRangePartsFromUtcIsoEndpoints(link.from, link.to, timeZone))
      setPage(1); setMinScore(link.minScore ?? DEFAULT_EVENT_LIST_MIN_SCORE); setFilterEventType(link.eventType ?? ''); setFilterSeverity(''); setFilterMessage(''); setFilterComment(''); setFilterEntity('')
    }
    window.addEventListener('hashchange', sync)
    return () => window.removeEventListener('hashchange', sync)
  }, [hashWriter, timeZone])

  /**
   * タイムラインで読み込んでいる期間・vCenter・対象を写して読み込む（Issue #549）。ほかの絞り込みは残す。
   * 期間は相関リンクと同じく秒まで保ち（欄は分単位の壁時計）、同じ条件でも読み直す。対象は名前の部分一致で写す。
   */
  const applyTimelineCondition = useCallback((condition: SharedTimelineCondition): TimelineCopyResult => {
    const link = { vcenterId: condition.vcenterId, from: condition.from, to: condition.to }
    setLinkedRange(link)
    setLinkNonce((n) => n + 1)
    setVcenterId(condition.vcenterId)
    setRangePartsState(zonedRangePartsFromUtcIsoEndpoints(condition.from, condition.to, timeZone))
    setPage(1)
    const copied = ['期間', 'vCenter']
    const skipped: string[] = []
    setFilterEntity(condition.entity)
    if (condition.entity) copied.push('対象（名前の部分一致）')
    else if (condition.entityMoid) skipped.push('対象')
    if (condition.anchor) skipped.push('起点')
    if (window.location.hash.split('?', 1)[0] === '#/events') {
      // 相関リンクの URL は vCenter が必須なので、「すべて」のときはクエリを外す
      hashWriter.write(condition.vcenterId
        ? correlationHash('events', { ...link, minScore: /^\d+$/.test(minScore) ? minScore : undefined })
        : '#/events')
    }
    return { copied, skipped }
  }, [hashWriter, minScore, timeZone])
  const { rangeFromInput, rangeToInput } = useMemo(
    () => zonedRangePartsToCombinedInputs(rangeParts),
    [rangeParts],
  )

  const filters = useMemo(
    () => ({
      vcenterId,
      minScore,
      filterEventType,
      filterSeverity,
      filterMessage,
      filterComment,
      filterEntity,
    }),
    [vcenterId, minScore, filterEventType, filterSeverity, filterMessage, filterComment, filterEntity],
  )

  /**
   * 保存した運用メモ。保存より前に始まった取得の応答は保存の前の値を持つので、表示ではこちらを優先する。
   * ``at`` は保存の成功の通し番号で、取得を始めたときの番号と比べる。
   */
  const savedCommentsRef = useRef(new Map<number, { userComment: EventRow['user_comment']; at: number }>())
  const saveCountRef = useRef(0)
  const onCommentSaved = useCallback((updated: EventRow) => {
    saveCountRef.current += 1
    savedCommentsRef.current.set(updated.id, { userComment: updated.user_comment, at: saveCountRef.current })
  }, [])
  const commentEdit = useEventCommentEdit({ onError, setRows, onSaved: onCommentSaved })
  const {
    editingCommentId,
    commentDraft,
    setCommentDraft,
    savingComment,
    beginCommentEdit,
    cancelCommentEdit,
    saveComment,
    resetCommentEdit,
  } = commentEdit

  const listQuery = useMemo((): ListQuery<{ raw: unknown; savesAtStart: number }> => {
    const range = resolveEventApiRange(rangeFromInput, rangeToInput, timeZone)
    if (!range.ok) return { invalid: true, message: range.message }
    const q = buildEventListSearchParams({
      limit: pageSize,
      offset: (page - 1) * pageSize,
      filters,
      range: { from: linkedRange?.from ?? range.from, to: linkedRange?.to ?? range.to },
    }).toString()
    return {
      key: `${q}#${linkNonce}`,
      fetch: async (signal) => {
        const savesAtStart = saveCountRef.current
        return { raw: await apiGet<unknown>(`/api/events?${q}`, signal), savesAtStart }
      },
    }
  }, [filters, linkedRange, linkNonce, page, pageSize, rangeFromInput, rangeToInput, timeZone])

  const list = useListLoad(listQuery, {
    onData: ({ raw, savesAtStart }) => {
      const { items, total: nextTotal } = normalizeEventListPayload(raw)
      const maxPage = nextTotal === 0 ? 1 : Math.max(1, Math.ceil(nextTotal / pageSize))
      if (page > maxPage) {
        setPage(maxPage)
        return true
      }
      setRows(withSavedComments(items, savedCommentsRef.current, savesAtStart))
      setTotal(nextTotal)
    },
    onClear: () => {
      setRows([])
      setTotal(0)
    },
    onStart: () => onError(null),
    // 期間の入力の誤りは帯に出す
    onInvalid: (message) => onError(message ?? null),
  })
  const { status, load, retry, retrying, reloadIfFailed, listError, fetchedAt } = list

  const { start, end, safePage } = useMemo(() => {
    if (total === 0) return { start: 0, end: 0, safePage: 1 }
    const maxPage = Math.max(1, Math.ceil(total / pageSize))
    const sp = Math.min(page, maxPage)
    const s = (sp - 1) * pageSize + 1
    const e = Math.min(sp * pageSize, total)
    return { start: s, end: e, safePage: sp }
  }, [page, pageSize, total])

  // 失敗中・期間の誤りの間は件数が確かでないので、ページを送れなくする
  const countKnown = status !== 'error' && status !== 'invalid'
  const canPrev = countKnown && safePage > 1
  const canNext = countKnown && total > 0 && safePage * pageSize < total

  useEffect(() => {
    resetCommentEdit()
  }, [resetCommentEdit, page, pageSize, filters, rangeParts])

  const downloadCsv = useCallback(async () => {
    onError(null)
    setExporting(true)
    try {
      const range = resolveEventApiRange(rangeFromInput, rangeToInput, timeZone)
      if (!range.ok) {
        onError(range.message)
        return
      }
      const vcenters = await apiGet<unknown>('/api/vcenters')
      const vcenterList = asArray<VCenter>(vcenters)
      const nameById = new Map(vcenterList.map((v) => [v.id, v.name]))

      const all = await fetchAllEventsForExport(
        (q) => apiGet<unknown>(`/api/events?${q.toString()}`),
        filters,
        { from: linkedRange?.from ?? range.from, to: linkedRange?.to ?? range.to },
      )
      all.sort(
        (a, b) =>
          parseApiUtcInstantMs(a.occurred_at) - parseApiUtcInstantMs(b.occurred_at),
      )
      const csv = eventRowsToCsv(
        all.map((e) =>
          eventRowToCsvRow(
            e,
            nameById.get(e.vcenter_id) ?? e.vcenter_id,
            timeZone,
          ),
        ),
      )
      downloadEventListCsv(csv, buildEventExportFilename())
    } catch (e) {
      onError(toErrorMessage(e))
    } finally {
      setExporting(false)
    }
  }, [filters, linkedRange, onError, rangeFromInput, rangeToInput, timeZone])

  return {
    load,
    retry,
    retrying,
    reloadIfFailed,
    status,
    listError,
    fetchedAt,
    vcenterId,
    setVcenterId,
    vcenters,
    timeZone,
    rows,
    total,
    minScore,
    setMinScore,
    filterEventType,
    setFilterEventType,
    filterSeverity,
    setFilterSeverity,
    filterMessage,
    setFilterMessage,
    filterComment,
    setFilterComment,
    filterEntity,
    setFilterEntity,
    pageSize,
    setPageSize,
    page,
    setPage,
    rangeParts,
    setRangeParts,
    applyTimelineCondition,
    start,
    end,
    canPrev,
    canNext,
    exporting,
    downloadCsv,
    editingCommentId,
    commentDraft,
    setCommentDraft,
    savingComment,
    beginCommentEdit,
    cancelCommentEdit,
    saveComment,
  }
}

/**
 * 取得を始めた後に保存した運用メモを、応答の行に重ねる。
 * 取得を始める前に保存したものはサーバの値に入っているので、覚えておく必要がなくなり消す。
 */
function withSavedComments(
  items: EventRow[],
  saved: Map<number, { userComment: EventRow['user_comment']; at: number }>,
  savesAtStart: number,
): EventRow[] {
  for (const [id, entry] of saved) {
    if (entry.at <= savesAtStart) saved.delete(id)
  }
  if (saved.size === 0) return items
  return items.map((row) => {
    const entry = saved.get(row.id)
    return entry ? { ...row, user_comment: entry.userComment } : row
  })
}
