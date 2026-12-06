import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { readCorrelationRange } from '../routing/correlationRange'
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
import { asArray } from '../utils/asArray'
import { toErrorMessage } from '../utils/errors'

export type EventsPanelPageSize = (typeof EVENT_PAGE_SIZES)[number]

/**
 * 一覧の状態。``loading`` は条件を変えた読み込み中（自動更新・再試行は含めない）、``error`` は直近の取得の失敗、
 * ``invalid`` は期間の入力が誤っていて取得していない。
 * 最初の表示は読み込み中から始め、取得前に「全 0 件」を出さない。
 */
export type EventListStatus = 'loading' | 'ready' | 'error' | 'invalid'

export type EventListLoadOptions = {
  /**
   * 自動更新・再試行。直前に試したのと同じ条件なら、読み込み中を出さずに今の表示（一覧・失敗の欄）を残したまま取り直す。
   * 上の帯の知らせも消さない。
   */
  background?: boolean
}

/**
 * イベント一覧の取得・ページング・CSV 出力・運用メモ編集の状態と副作用をまとめる。
 */
export function useEventsPanelController(onError: (e: string | null) => void) {
  const { timeZone } = useTimeZone()
  const initialLink = readCorrelationRange('events')
  const [linkedRange, setLinkedRange] = useState(initialLink)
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
  const [status, setStatusState] = useState<EventListStatus>('loading')
  /** 描画を待たずに今の状態を読む（タブを開き直したときの判定に使う）。 */
  const statusRef = useRef<EventListStatus>('loading')
  const setStatus = useCallback((next: EventListStatus) => {
    statusRef.current = next
    setStatusState(next)
  }, [])
  const [retrying, setRetrying] = useState(false)
  const [listError, setListError] = useState<string | null>(null)
  /** 表示中の一覧を取得した時刻（ISO）。失敗したときに、残した一覧がいつのものかを示す。 */
  const [fetchedAt, setFetchedAt] = useState<string | null>(null)
  /** 表示中の一覧の取得条件（クエリ文字列）。失敗したとき、同じ条件の一覧だけを残すのに使う。 */
  const rowsQueryRef = useRef<string | null>(null)
  /** 直前に試した取得条件（失敗を含む）。失敗中の自動更新・再試行を、表示を残したままの取り直しにするのに使う。 */
  const attemptedQueryRef = useRef<string | null>(null)
  /** 要求の連番。遅れて届いた古い応答で状態を上書きしない。 */
  const requestSeqRef = useRef(0)
  /** 進行中の取得。自動更新・再試行が同じ条件の取得を追い越して、応答を捨て続けないようにする。 */
  const inFlightRef = useRef<{ seq: number; query: string; promise: Promise<void> } | null>(null)
  /** 「再試行」で始めた（または待っている）取得の連番。条件が変わってその取得が無効になったら「再試行中…」を解く。 */
  const retrySeqRef = useRef<number | null>(null)
  const retryRequestedRef = useRef(false)
  /** 再試行の応答でページを補正した。補正したページの取得へ再試行を引き継ぐ。 */
  const retryCarryRef = useRef(false)
  const endRetry = useCallback(() => {
    retrySeqRef.current = null
    retryCarryRef.current = false
    setRetrying(false)
  }, [])
  /** 新しい取得を始めた（古い取得が無効になった）ときに呼ぶ。再試行で始めたものなら連番を覚える。 */
  const trackRetry = useCallback((seq: number) => {
    if (retryRequestedRef.current || retryCarryRef.current) {
      retryRequestedRef.current = false
      retryCarryRef.current = false
      retrySeqRef.current = seq
    } else if (retrySeqRef.current !== null) {
      endRetry()
    }
  }, [endRetry])
  const [minScore, setMinScore] = useState(initialLink?.minScore ?? DEFAULT_EVENT_LIST_MIN_SCORE)
  const [filterEventType, setFilterEventType] = useState(initialLink?.eventType ?? '')
  const [filterSeverity, setFilterSeverity] = useState('')
  const [filterMessage, setFilterMessage] = useState('')
  const [filterComment, setFilterComment] = useState('')
  const [pageSize, setPageSize] = useState<EventsPanelPageSize>(50)
  const [page, setPage] = useState(1)
  const [exporting, setExporting] = useState(false)
  const [rangeParts, setRangePartsState] = useState<ZonedRangeParts>(() => initialLink
    ? zonedRangePartsFromUtcIsoEndpoints(initialLink.from, initialLink.to, timeZone) : EMPTY_ZONED_RANGE_PARTS)
  const setRangeParts = (next: ZonedRangeParts) => { setLinkedRange(null); setRangePartsState(next) }
  useEffect(() => {
    const sync = () => {
      const link = readCorrelationRange('events')
      if (!link) return
      setLinkedRange(link); setVcenterId(link.vcenterId)
      setRangePartsState(zonedRangePartsFromUtcIsoEndpoints(link.from, link.to, timeZone))
      setPage(1); setMinScore(link.minScore ?? DEFAULT_EVENT_LIST_MIN_SCORE); setFilterEventType(link.eventType ?? ''); setFilterSeverity(''); setFilterMessage(''); setFilterComment('')
    }
    window.addEventListener('hashchange', sync)
    return () => window.removeEventListener('hashchange', sync)
  }, [timeZone])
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
    }),
    [vcenterId, minScore, filterEventType, filterSeverity, filterMessage, filterComment],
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

  const load = useCallback(async (options: EventListLoadOptions = {}): Promise<void> => {
    const range = resolveEventApiRange(rangeFromInput, rangeToInput, timeZone)
    if (!range.ok) {
      // 取得中の応答は捨てる
      ++requestSeqRef.current
      retryRequestedRef.current = false
      endRetry()
      // 期間の入力の誤りは帯に出す。取得していないので、前の条件の一覧や失敗の欄は残さず、件数も 0 と出さない
      onError(range.message)
      rowsQueryRef.current = null
      attemptedQueryRef.current = null
      setRows([])
      setTotal(0)
      setFetchedAt(null)
      setListError(null)
      setStatus('invalid')
      return
    }
    const q = buildEventListSearchParams({
      limit: pageSize,
      offset: (page - 1) * pageSize,
      filters,
      range: { from: linkedRange?.from ?? range.from, to: linkedRange?.to ?? range.to },
    }).toString()
    const inFlight = inFlightRef.current
    if (options.background === true && inFlight && inFlight.seq === requestSeqRef.current && inFlight.query === q) {
      // 同じ条件の取得が進行中。新しい要求は出さず、その結果を待つ（間隔より遅い応答でも、いつか表示に反映される）
      if (retryRequestedRef.current) {
        retryRequestedRef.current = false
        retrySeqRef.current = inFlight.seq
      }
      return inFlight.promise
    }
    const seq = ++requestSeqRef.current
    trackRetry(seq)
    const savesAtStart = saveCountRef.current
    const isCurrent = () => seq === requestSeqRef.current
    const background =
      options.background === true &&
      (rowsQueryRef.current === q || (statusRef.current === 'error' && attemptedQueryRef.current === q))
    attemptedQueryRef.current = q
    if (!background) {
      onError(null)
      setStatus('loading')
    }
    const promise = fetchAndApply()
    inFlightRef.current = { seq, query: q, promise }
    try {
      await promise
    } finally {
      if (inFlightRef.current?.seq === seq) inFlightRef.current = null
      if (retrySeqRef.current === seq) endRetry()
    }

    async function fetchAndApply(): Promise<void> {
      try {
        const raw = await apiGet<unknown>(`/api/events?${q}`)
        if (!isCurrent()) return
        const { items, total: nextTotal } = normalizeEventListPayload(raw)
        const maxPage =
          nextTotal === 0 ? 1 : Math.max(1, Math.ceil(nextTotal / pageSize))
        if (page > maxPage) {
          // 件数が減ってページが範囲の外になった。補正したページの読み込みを待つ（空の一覧を出さない）
          setStatus('loading')
          setPage(maxPage)
          if (retrySeqRef.current === seq) {
            retrySeqRef.current = null
            retryCarryRef.current = true
          }
          return
        }
        rowsQueryRef.current = q
        setRows(withSavedComments(items, savedCommentsRef.current, savesAtStart))
        setTotal(nextTotal)
        setFetchedAt(new Date().toISOString())
        setListError(null)
        setStatus('ready')
      } catch (e) {
        if (!isCurrent()) return
        // 失敗は一覧の位置に出す（上の帯には重ねない）。別の条件の一覧は残さない
        if (rowsQueryRef.current !== q) {
          rowsQueryRef.current = null
          setRows([])
          setTotal(0)
          setFetchedAt(null)
        }
        setListError(toErrorMessage(e))
        setStatus('error')
      }
    }
  }, [
    filters,
    linkedRange,
    onError,
    page,
    pageSize,
    rangeFromInput,
    rangeToInput,
    setStatus,
    timeZone,
    trackRetry,
    endRetry,
  ])

  useEffect(() => {
    void load()
  }, [load])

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

  /** 失敗の欄の「再試行」。欄（とボタン）を残したまま取り直し、フォーカスを失わせない。 */
  const retry = useCallback(async () => {
    setRetrying(true)
    retryRequestedRef.current = true
    await load({ background: true })
    // 期間の誤りなどで取得を始めなかったとき
    if (retryRequestedRef.current) {
      retryRequestedRef.current = false
      endRetry()
    }
  }, [load, endRetry])

  /** タブを開き直したとき、失敗したままなら取り直す。描画を待たずに状態を見るので、条件の変更と重なっても二重に取らない。 */
  const reloadIfFailed = useCallback(() => {
    if (statusRef.current === 'error') void load({ background: true })
  }, [load])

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
    pageSize,
    setPageSize,
    page,
    setPage,
    rangeParts,
    setRangeParts,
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
