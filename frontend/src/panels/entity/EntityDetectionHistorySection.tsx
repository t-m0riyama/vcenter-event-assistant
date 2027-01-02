import { useEffect, useLayoutEffect, useRef, useState } from 'react'

import { ApiError } from '../../api'
import { getDetectionHistory, getEventPatternTitle } from '../../api/eventPatterns'
import type { DetectionHistoryPage, DetectionRecord } from '../../api/schemas/eventPatterns'
import { ListState } from '../../components/ListState'
import {
  formatIsoDateOnlyInTimeZone, formatIsoInTimeZone, parseApiUtcInstantMs,
} from '../../datetime/formatIsoInTimeZone'
import { useTimeZone } from '../../datetime/useTimeZone'
import { toErrorMessage } from '../../utils/errors'
import { entityDetailHash } from '../../routing/entityHash'
import { buildTimelineHash, DEFAULT_TIMELINE_CONDITIONS, TIMELINE_ENTRY_HALF_WIDTH_MS } from '../../routing/timelineHash'
import { historyDate } from '../timeline/detectionHistory'
import { LEVEL_BADGE_CLASS, LEVEL_LABELS } from '../timeline/timelineLabels'
import type { EntitySectionProps } from './entitySections'
import { useEntitySectionLoad } from './useEntitySectionLoad'

/** 記録していない理由ごとの文（計画書 3.6、PR B の ``reason``）。知らない理由は最後の文にする。 */
const NOT_RECORDED_TEXT: Record<string, string> = {
  disabled: '検知の記録を止めているため、新しい検知は記録されません。',
  no_cursor: 'この vCenter の検知の記録はまだありません。',
  stale: '検知の記録のジョブが動いていないため、最近の検知が載っていないことがあります。',
}
/**
 * パターンで絞ったときの ``no_cursor``。vCenter の記録が無いのか、足した・条件を変えた直後のパターンなのかは、
 * 応答では分からないので、両方を書く（後のほうでは、前の条件の行が残ることがある）。
 */
const PATTERN_NOT_STARTED = 'この vCenter の検知の記録がまだ無いか、このパターンを今の条件でまだ記録していません。'
const NOT_RECORDED_FALLBACK = '記録していないため、一覧がすべてとは限りません。'
export const PAGING_NOTE = 'ページを送る間に記録が延びると、行が抜けることがあります。抜けが気になるときは先頭から読み直してください。'
export const HOLDING_NOTE = '続きを読んだ一覧を残すため、自動の読み直しを止めています。「先頭から読み直す」で再開します。'

/** 始まり ～ 終わり。終わりが始まりと同じ日（設定のタイムゾーン）なら、終わりは時刻だけにする。 */
function spanText(first: string, last: string, timeZone: string): string {
  const start = formatIsoInTimeZone(first, timeZone)
  const sameDay = formatIsoDateOnlyInTimeZone(first, timeZone) === formatIsoDateOnlyInTimeZone(last, timeZone)
  const lastMs = parseApiUtcInstantMs(last)
  if (!sameDay || !Number.isFinite(lastMs)) return `${start} ～ ${formatIsoInTimeZone(last, timeZone)}`
  const end = new Intl.DateTimeFormat(undefined, { timeStyle: 'medium', timeZone }).format(new Date(lastMs))
  return `${start} ～ ${end}`
}

const LATER_STARTS_SHOWN = 5
/** 記録の始まりが vCenter より遅いパターンの注記。無ければ null。 */
function laterStartsText(head: DetectionHistoryPage | null | undefined, timeZone: string): string | null {
  if (!head?.recorded_since || head.later_starts.length === 0) return null
  const at = (value: string) => formatIsoInTimeZone(value, timeZone, { omitSeconds: true })
  const names = head.later_starts.slice(0, LATER_STARTS_SHOWN)
    .map((p) => `${p.title}（${p.recorded_since ? `${at(p.recorded_since)} から` : 'まだ記録していません'}）`)
  const rest = head.later_starts.length - names.length
  if (rest > 0) names.push(`ほか ${rest} 件`)
  return `一部のパターンは、記録の始まりが vCenter の記録の始まり（${at(head.recorded_since)}）より後です: ${names.join('、')}。`
}

type Level = keyof typeof LEVEL_LABELS
const isLevel = (value: string | null | undefined): value is Level => value != null && value in LEVEL_LABELS

/** 1 回分の始まりの 30 分前から終わりの 30 分後までのタイムライン（起点は始まり、対象で絞る）。 */
function timelineHref(row: DetectionRecord, vcenterId: string, moid: string): string | null {
  const first = parseApiUtcInstantMs(row.first_utc)
  const last = parseApiUtcInstantMs(row.last_utc)
  if (!Number.isFinite(first) || !Number.isFinite(last)) return null
  return buildTimelineHash({
    ...DEFAULT_TIMELINE_CONDITIONS,
    range: {
      mode: 'fixed',
      from: new Date(first - TIMELINE_ENTRY_HALF_WIDTH_MS).toISOString(),
      to: new Date(Math.max(first, last) + TIMELINE_ENTRY_HALF_WIDTH_MS).toISOString(),
    },
    anchor: new Date(first).toISOString(),
    vcenterId,
    entityMoid: moid,
  })
}

/** 絞ったパターンを API が知らない（422）。再試行しても直らないので、すべてのパターンの表示を勧める。 */
const UNKNOWN_PATTERN = { unknownPattern: true } as const
/** 頼んだ後に利用者が続きを読み始めた（または先頭から読み直した）1 ページ目の応答。一覧に反映しない。 */
const SUPERSEDED = { superseded: true } as const
type Fetched = DetectionHistoryPage | typeof UNKNOWN_PATTERN | typeof SUPERSEDED

type Loaded = {
  key: string; head: DetectionHistoryPage | null; items: DetectionRecord[]; next: string | null; pages: number
  unknownPattern: boolean
}

/**
 * 対象の詳細画面の「過去の障害パターンの検知」の区画（Issue #574 の PR C2、計画書 3.6）。
 *
 * - この対象（ホストの検知の単位）の検知の記録を、終わりの新しい順に 50 件ずつ読む（``GET /api/event-patterns/history``）。
 *   まとまり（2 台以上）の記録は含まない（API が対象で引けるのは検知の単位だけ）。
 * - 続きはカーソルで読み足す。ページの間で行が延びると抜けることがあるので、続きを読んだ後は「先頭から読み直す」を置く。
 * - 続きを読んだ後は、パネルの自動の読み直しで 1 ページ目に戻さない（読み足した行を消さない）。
 * - URL の ``pattern`` があれば、そのパターンだけに絞り、すべてのパターンに戻すリンクを出す。
 */
export function EntityDetectionHistorySection({
  vcenterId, moid, range, active, refreshRevision, pattern = null, eventRetentionDays = null,
}: EntitySectionProps) {
  const { timeZone } = useTimeZone()
  const [restart, setRestart] = useState(0)
  const key = JSON.stringify([vcenterId, moid, pattern, restart])
  const [loaded, setLoaded] = useState<Loaded | null>(null)
  // 続きを読み足した後は、パネルの読み直しの番号を止める（読み直すと 1 ページ目だけに戻るため）。
  // 止めたのと同じ条件（対象と絞り）の間だけ効かせ、「すべてのパターンを表示」などで条件が変わったら止めない
  const [frozen, setFrozen] = useState<{ key: string; revision: number } | null>(null)
  const [more, setMore] = useState<{ key: string; status: 'loading' | 'error'; error?: string } | null>(null)
  // 続きの読み込みの番号。新しい 1 ページ目が届いたら進め、それより前に頼んだ続きを捨てる
  // （絞りを替えて同じ条件に戻ったとき、古い続きを新しい 1 ページ目に足さない）
  const moreSeq = useRef(0)
  // 利用者が一覧の土台を変えた回数（続きを読み始めた・先頭から読み直した）。1 ページ目の取得は頼んだときの値を覚え、
  // 届いたときに変わっていれば捨てる（自動の読み直しは飛び始めたら止められず、応答が読み足した一覧を 1 ページ目に
  // 戻してしまうため。失敗の応答も、読み足した一覧に失敗を出さない。PR #677 の指摘）
  const pageEpoch = useRef(0)
  // 今表示している条件（隠れている間は null）。続きの応答が届いたとき、頼んだ条件のままかを確かめる
  const shownKey = useRef<string | null>(null)
  useLayoutEffect(() => {
    shownKey.current = active ? key : null
  })
  const [announce, setAnnounce] = useState<{ key: string; text: string } | null>(null)
  const [title, setTitle] = useState<{ pattern: string; title: string | null } | null>(null)
  const sectionRef = useRef<HTMLDivElement>(null)
  const focusedFor = useRef<string | null>(null)

  const data = loaded?.key === key ? loaded : null
  const moreState = more?.key === key ? more : null
  // 続きを読み足した一覧（または読み足している途中）を出している間だけ、パネルの読み直しの番号を止める
  // （読み直すと 1 ページ目だけに戻るため）。条件が変わって 1 ページ目に戻ったら止めない
  const holding = data !== null && (data.pages > 1 || moreState?.status === 'loading')
  const frozenRevision = holding && frozen?.key === key ? frozen.revision : null

  const list = useEntitySectionLoad<Fetched>(
    active
      ? {
          key,
          fetch: async (signal) => {
            const epoch = pageEpoch.current
            try {
              const page = await getDetectionHistory({ vcenter_id: vcenterId, entity_moid: moid, pattern }, signal)
              return pageEpoch.current === epoch ? page : SUPERSEDED
            } catch (error) {
              if (pageEpoch.current !== epoch) return SUPERSEDED
              if (pattern && error instanceof ApiError && error.status === 422) return UNKNOWN_PATTERN
              throw error
            }
          },
        }
      : null,
    {
      onData: (page) => {
        if ('superseded' in page) return
        moreSeq.current += 1
        setLoaded('unknownPattern' in page
          ? { key, head: null, items: [], next: null, pages: 1, unknownPattern: true }
          : { key, head: page, items: page.items, next: page.next_cursor ?? null, pages: 1, unknownPattern: false })
        setMore(null)
        setAnnounce(null)
      },
      onClear: () => setLoaded(null),
    },
    { refreshRevision: frozenRevision ?? refreshRevision },
  )

  const loadMore = async () => {
    if (!data?.next || moreState?.status === 'loading') return
    const seq = ++moreSeq.current
    pageEpoch.current += 1
    setMore({ key, status: 'loading' })
    setFrozen((current) => (holding && current?.key === key ? current : { key, revision: refreshRevision }))
    // 応答が届いたときに条件を替えていた・隠れていたら、その一覧には足さない（戻ったときに、古い続きを足した
    // 一覧を読み直しの前に見せない）。戻ると 1 ページ目を読み直す
    const abandoned = () => {
      if (shownKey.current === key) return false
      setMore((current) => (current?.key === key ? null : current))
      return true
    }
    try {
      const page = await getDetectionHistory({ vcenter_id: vcenterId, entity_moid: moid, pattern, cursor: data.next })
      if (seq !== moreSeq.current || abandoned()) return
      setLoaded((current) => current && current.key === key
        ? { ...current, items: [...current.items, ...page.items], next: page.next_cursor ?? null, pages: current.pages + 1 }
        : current)
      setAnnounce({ key, text: `${page.items.length} 件を読み足しました（表示中 ${data.items.length + page.items.length} 件）。` })
      setMore(null)
    } catch (error) {
      if (seq !== moreSeq.current || abandoned()) return
      setMore({ key, status: 'error', error: toErrorMessage(error) })
    }
  }

  const reloadFromStart = () => {
    moreSeq.current += 1
    setMore(null)
    setFrozen(null)
    setAnnounce(null)
    setRestart((n) => n + 1)
  }

  const rowTitle = pattern ? data?.items.find((r) => r.pattern_id === pattern)?.title ?? null : null
  // 0 件で行から題を引けないときは、パターンの一覧から引く（引けなければ ID のまま）
  const needTitle = pattern !== null && data !== null && !data.unknownPattern && rowTitle === null
  useEffect(() => {
    if (!needTitle || !pattern) return
    const controller = new AbortController()
    getEventPatternTitle(pattern, controller.signal)
      .then((found) => { if (!controller.signal.aborted) setTitle({ pattern, title: found }) })
      .catch(() => { if (!controller.signal.aborted) setTitle({ pattern, title: null }) })
    return () => controller.abort()
  }, [needTitle, pattern])

  // パターンで絞って開いたとき（カードの回数の行から来たとき）は、読み込んだ後に区画を画面に入れ、
  // 区画の見出しに焦点を置く。条件ごとに 1 回だけ（読み直しや続きでは動かさない）。絞っていなければ何もしない
  const focusScope = pattern ? JSON.stringify([vcenterId, moid, pattern]) : null
  const ready = data !== null
  useEffect(() => {
    if (!focusScope || !ready || focusedFor.current === focusScope) return
    focusedFor.current = focusScope
    const section = sectionRef.current?.closest('section')
    const heading = section?.querySelector<HTMLElement>('h2, h3')
    heading?.focus({ preventScroll: true })
    section?.scrollIntoView?.({ block: 'start' })
  }, [focusScope, ready])

  const head = data?.head
  const recorded = head?.status === 'recorded'
  const notRecordedText = !head || recorded ? null
    : pattern && head.reason === 'no_cursor' ? PATTERN_NOT_STARTED
      : NOT_RECORDED_TEXT[head.reason ?? ''] ?? NOT_RECORDED_FALLBACK
  const laterStarts = laterStartsText(head, timeZone)
  const empty = data?.unknownPattern
    ? `このパターンは知らない ID です（${pattern}）。すべてのパターンを表示してください。`
    : !recorded
      ? '記録された検知はありません。'
      : laterStarts
        ? '記録した範囲では、この対象の障害パターンの検知はありません。記録の始まりはパターンによって違います。'
        : head?.recorded_since
          ? `記録の始まり（${historyDate(head.recorded_since, timeZone)}）以降、この対象の障害パターンの検知は記録されていません。`
          : 'この対象の障害パターンの検知は記録されていません。'
  const retention = [
    eventRetentionDays != null && `イベントは ${eventRetentionDays} 日で消えます。`,
    head?.window_days != null && `記録は ${head.window_days} 日残ります。`,
  ].filter(Boolean).join('')
  const patternTitle = rowTitle ?? (title?.pattern === pattern ? title.title : null) ?? pattern
  const allPatterns = <a href={entityDetailHash({ vcenterId, moid, range })}>すべてのパターンを表示</a>

  return (
    <div className="entity-detections" ref={sectionRef}>
      {pattern && !data?.unknownPattern && (
        <p className="entity-detections__filter">
          {`パターン「${patternTitle}」の検知だけを出しています。`}{' '}
          {allPatterns}
        </p>
      )}
      {pattern && data?.unknownPattern && <p className="entity-detections__filter">{allPatterns}</p>}
      {notRecordedText && <p className="entity-detections__warning">{notRecordedText}</p>}
      <ListState
        list={list}
        noun="障害パターンの検知の記録"
        hasRows={data !== null && data.items.length > 0}
        timeZone={timeZone}
        retryLabel="障害パターンの検知の記録を再試行"
        empty={empty}
      >
        {data && data.items.length > 0 && (
          <div className="table-scroll">
            <table className="table">
              <thead>
                <tr>
                  <th>パターン</th>
                  <th>始まり ～ 終わり</th>
                  <th className="entity-detections__num">件数（目安）</th>
                  <th>デバイス</th>
                  <th>タイムライン</th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((row) => {
                  const href = timelineHref(row, vcenterId, moid)
                  return (
                    <tr key={row.id}>
                      <td>
                        {isLevel(row.level) && (
                          <><span className={LEVEL_BADGE_CLASS[row.level]}>{LEVEL_LABELS[row.level]}</span>{' '}</>
                        )}
                        <span>{row.title}</span>
                      </td>
                      <td>{spanText(row.first_utc, row.last_utc, timeZone)}</td>
                      <td className="entity-detections__num">{row.event_count}</td>
                      <td className="entity-detections__device">{row.device_id ?? '—'}</td>
                      <td className="entity-detections__nowrap">
                        {href ? (
                          <a href={href} aria-label={`その時刻のタイムライン（${formatIsoInTimeZone(row.first_utc, timeZone)} から）`}>
                            その時刻のタイムライン
                          </a>
                        ) : '—'}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </ListState>
      {data && (data.next || data.pages > 1) && (
        <div className="entity-detections__paging">
          {data.next && (
            <button
              type="button"
              className="btn btn--gray"
              aria-disabled={moreState?.status === 'loading' ? 'true' : undefined}
              onClick={() => void loadMore()}
            >
              {moreState?.status === 'loading' ? '読み込み中…' : '続きを読み込む'}
            </button>
          )}
          {data.pages > 1 && (
            <button type="button" className="btn btn--gray" onClick={reloadFromStart}>先頭から読み直す</button>
          )}
          {moreState?.status === 'error' && (
            <p className="error-banner entity-detections__more-error" role="alert">
              {`続きを取得できませんでした。${moreState.error ?? ''}`}
            </p>
          )}
        </div>
      )}
      <p className="visually-hidden" role="status">{announce?.key === key ? announce.text : ''}</p>
      <ul className="hint entity-detections__notes">
        {holding && <li>{HOLDING_NOTE}</li>}
        {data && (data.next || data.pages > 1) && <li>{PAGING_NOTE}</li>}
        {laterStarts && <li>{laterStarts}</li>}
        {retention && <li>{retention}</li>}
        <li>件数はその回にまとめたイベントの数です。まとまり（2 台以上）の記録は含みません。</li>
      </ul>
    </div>
  )
}
