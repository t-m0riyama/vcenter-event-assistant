import { useRef, useState } from 'react'

import { getDetectionHistory } from '../../api/eventPatterns'
import type { DetectionHistoryPage, DetectionRecord } from '../../api/schemas/eventPatterns'
import { ListState } from '../../components/ListState'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import { useTimeZone } from '../../datetime/useTimeZone'
import { toErrorMessage } from '../../utils/errors'
import { entityDetailHash } from '../../routing/entityHash'
import { buildTimelineHash, DEFAULT_TIMELINE_CONDITIONS, TIMELINE_ENTRY_HALF_WIDTH_MS } from '../../routing/timelineHash'
import { LEVEL_BADGE_CLASS, LEVEL_LABELS } from '../timeline/timelineLabels'
import type { EntitySectionProps } from './entitySections'
import { useEntitySectionLoad } from './useEntitySectionLoad'

/** 記録していない理由ごとの文（計画書 3.6、PR B の ``reason``）。知らない理由は最後の文にする。 */
const NOT_RECORDED_TEXT: Record<string, string> = {
  disabled: '検知の記録を止めているため、新しい検知は記録されません。',
  no_cursor: 'この vCenter の検知の記録はまだありません。',
  stale: '検知の記録のジョブが動いていないため、最近の検知が載っていないことがあります。',
}
const NOT_RECORDED_FALLBACK = '記録していないため、一覧がすべてとは限りません。'
export const PAGING_NOTE = 'ページを送る間に記録が延びると、行が抜けることがあります。抜けが気になるときは先頭から読み直してください。'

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

type Loaded = { key: string; head: DetectionHistoryPage; items: DetectionRecord[]; next: string | null; pages: number }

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
  const scope = JSON.stringify([vcenterId, moid, pattern])
  const [frozen, setFrozen] = useState<{ scope: string; revision: number } | null>(null)
  const frozenRevision = frozen?.scope === scope ? frozen.revision : null
  const [more, setMore] = useState<{ key: string; status: 'loading' | 'error'; error?: string } | null>(null)
  const moreSeq = useRef(0)

  const list = useEntitySectionLoad<DetectionHistoryPage>(
    active
      ? { key, fetch: (signal) => getDetectionHistory({ vcenter_id: vcenterId, entity_moid: moid, pattern }, signal) }
      : null,
    {
      onData: (page) => {
        setLoaded({ key, head: page, items: page.items, next: page.next_cursor ?? null, pages: 1 })
        setMore(null)
      },
      onClear: () => setLoaded(null),
    },
    { refreshRevision: frozenRevision ?? refreshRevision },
  )

  const data = loaded?.key === key ? loaded : null
  const moreState = more?.key === key ? more : null

  const loadMore = async () => {
    if (!data?.next || moreState?.status === 'loading') return
    const seq = ++moreSeq.current
    setMore({ key, status: 'loading' })
    setFrozen((current) => (current?.scope === scope ? current : { scope, revision: refreshRevision }))
    try {
      const page = await getDetectionHistory({ vcenter_id: vcenterId, entity_moid: moid, pattern, cursor: data.next })
      if (seq !== moreSeq.current) return
      setLoaded((current) => current && current.key === key
        ? { ...current, items: [...current.items, ...page.items], next: page.next_cursor ?? null, pages: current.pages + 1 }
        : current)
      setMore(null)
    } catch (error) {
      if (seq !== moreSeq.current) return
      setMore({ key, status: 'error', error: toErrorMessage(error) })
    }
  }

  const reloadFromStart = () => {
    moreSeq.current += 1
    setMore(null)
    setFrozen(null)
    setRestart((n) => n + 1)
  }

  const head = data?.head
  const recorded = head?.status === 'recorded'
  const notRecordedText = head && !recorded ? NOT_RECORDED_TEXT[head.reason ?? ''] ?? NOT_RECORDED_FALLBACK : null
  const empty = recorded
    ? head?.recorded_since
      ? `記録の始まり（${formatIsoInTimeZone(head.recorded_since, timeZone)}）以降、この対象の障害パターンの検知は記録されていません。`
      : 'この対象の障害パターンの検知は記録されていません。'
    : '記録された検知はありません。'
  const retention = [
    eventRetentionDays != null && `イベントは ${eventRetentionDays} 日で消えます。`,
    head?.window_days != null && `記録は ${head.window_days} 日残ります。`,
  ].filter(Boolean).join('')
  const patternTitle = pattern ? data?.items.find((r) => r.pattern_id === pattern)?.title ?? pattern : null

  return (
    <div className="entity-detections">
      {pattern && (
        <p className="entity-detections__filter">
          {`パターン「${patternTitle}」の検知だけを出しています。`}{' '}
          <a href={entityDetailHash({ vcenterId, moid, range })}>すべてのパターンを表示</a>
        </p>
      )}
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
                      <td>{`${formatIsoInTimeZone(row.first_utc, timeZone)} ～ ${formatIsoInTimeZone(row.last_utc, timeZone)}`}</td>
                      <td className="entity-detections__num">{row.event_count}</td>
                      <td className="entity-detections__device">{row.device_id ?? '—'}</td>
                      <td className="entity-detections__nowrap">
                        {href ? <a href={href}>その時刻のタイムライン</a> : '—'}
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
      <ul className="hint entity-detections__notes">
        {data && (data.next || data.pages > 1) && <li>{PAGING_NOTE}</li>}
        {retention && <li>{retention}</li>}
        <li>件数はその回にまとめたイベントの数です。まとまり（2 台以上）の記録は含みません。</li>
      </ul>
    </div>
  )
}
