import './AlarmHistory.css'
import { useEffect, useRef, useState } from 'react'
import { apiGet } from '../../api'
import { ALARM_NARROW_CLEAR_WINDOW_MS, parseAlarmHistoryPage, type AlarmHistoryPage, type AlarmInterval } from '../../api/schemas/alarmHistory'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import type { IncidentTimelineViewResponse } from '../../api/schemas'
import { alarmObservationNote, SAVED_CONTEXT_TEXT, savedAlarmTotal } from '../timeline/timelineSavedContext'
import { useTimeZone } from '../../datetime/useTimeZone'
import { timelineEntryHash } from '../../routing/timelineHash'
import { AlarmFetchError } from './AlarmFetchError'
import { ALARM_HISTORY_ID } from './alarmHistoryAnchor'
import { useAlarmIntervals, type AlarmIntervalsState } from './useAlarmIntervals'

type Interval = AlarmInterval
type AlarmHistoryLayout = 'table' | 'cards'

const severityLabel = { red: '重大', yellow: '警告' } as const
const severityBadge = { red: 'badge--critical', yellow: 'badge--warning' } as const

function ClearedCell({ item }: { item: Interval }) {
  const { timeZone } = useTimeZone()
  if (item.state !== 'cleared' || !item.ended_at) return <>—</>
  const ended = formatIsoInTimeZone(item.ended_at, timeZone)
  const gap = parseApiUtcInstantMs(item.ended_at) - parseApiUtcInstantMs(item.last_seen_at)
  if (gap <= ALARM_NARROW_CLEAR_WINDOW_MS) return <>{ended}</>
  return <>{formatIsoInTimeZone(item.last_seen_at, timeZone)} 〜 {ended} の間</>
}

function StateCell({ item }: { item: Interval }) {
  const { timeZone } = useTimeZone()
  const label = {
    open: '発生中',
    open_unknown: `状態不明（最終確認 ${formatIsoInTimeZone(item.last_seen_at, timeZone)}）`,
    cleared: '解消',
    unknown: '不明（接続先の変更など）',
  }[item.state]
  return (
    <>
      {label}
      {item.gap_count >= 1 && <><br /><span className="hint">途中で取得が途切れた</span></>}
    </>
  )
}

function AlarmHistoryRow({ item, layout, periodFromMs, showVcenter, timeZone }: {
  item: Interval
  layout: AlarmHistoryLayout
  periodFromMs: number
  showVcenter: boolean
  timeZone: string
}) {
  const alarmName = item.alarm_name || item.alarm_moid
  const entityName = item.entity_name || item.entity_moid
  const entity = `${entityName} (${item.entity_type}, ${item.entity_moid})`
  const started = formatIsoInTimeZone(item.triggered_at, timeZone)
  const beforePeriod = parseApiUtcInstantMs(item.triggered_at) < periodFromMs
  const lastSeverity = item.last_severity !== item.max_severity ? `（最後は${severityLabel[item.last_severity]}）` : ''
  const link = timelineEntryHash({
    at: item.triggered_at, vcenterId: item.vcenter_id, entityMoid: item.entity_moid, entity: item.entity_name,
  })
  const action = link && (
    <a href={link} aria-label={`${alarmName}（${entityName}、${started} 発生）の前後をタイムラインで開く`}>タイムライン</a>
  )

  if (layout === 'cards') {
    return (
      <li className="alarm-history-card">
        <div className="alarm-history-card__line">
          <strong>{alarmName}</strong>
          <span>
            <span className={`badge ${severityBadge[item.max_severity]}`} title={`重要度（最大）: ${severityLabel[item.max_severity]}`}>
              {severityLabel[item.max_severity]}
            </span>
            {lastSeverity && <span className="hint">{lastSeverity}</span>}
          </span>
        </div>
        <div className="alarm-history-card__line">
          <span>{entity}</span>
          {showVcenter && <span className="hint">vCenter {item.vcenter_name}</span>}
          {action}
        </div>
        <div className="alarm-history-card__line">
          <span>発生 {started}{beforePeriod && <span className="hint">（期間より前）</span>}</span>
          {item.state === 'cleared' && (
            item.ended_at ? <span>解消 <ClearedCell item={item} /></span> : <span>解消時刻不明</span>
          )}
          <span><StateCell item={item} /></span>
        </div>
      </li>
    )
  }

  return (
    <tr>
      <td>{item.vcenter_name}</td>
      <td>{severityLabel[item.max_severity]}{lastSeverity}</td>
      <td>{alarmName}</td>
      <td>{entity}</td>
      <td>
        {started}
        {beforePeriod && <><br /><span className="hint">期間より前</span></>}
      </td>
      <td><ClearedCell item={item} /></td>
      <td><StateCell item={item} /></td>
      <td>{action}</td>
    </tr>
  )
}

export function AlarmHistory({ vcenterId, entityMoid, period, loading: periodLoading = false, active, showingSaved = false, refreshRevision = 0, keepRowsWhilePeriodAdvances = false, autoRefresh = true, announceError = true }: {
  vcenterId: string
  entityMoid: string | null
  /** 表示期間（UTC の ISO 8601）。API が受け付けない期間のときは null。 */
  period: { from: string; to: string } | null
  /** タイムラインの読み込みが終わるまで（期間と対象が確定するまで）は要求しない。 */
  loading?: boolean
  active: boolean
  /** 保存したスナップショットの結果を開いているか。区間を保存していない結果（`saved` が無いか legacy）は、現在の記録から別途取得する。 */
  showingSaved?: boolean
  refreshRevision?: number
  /**
   * 期間だけが進んだ（vCenter・対象は同じ）とき、届くまで前の期間の行を残す（対象の詳細画面。パネルが期間を進める）。
   * 進めた期間の取得に失敗したときも前の行を残し、更新の失敗として出す。
   */
  keepRowsWhilePeriodAdvances?: boolean
  /** 自分の時計で自動更新するか（既定は真）。対象の詳細画面はパネルが期間を進めるので偽 */
  autoRefresh?: boolean
  announceError?: boolean
}) {
  const page = useAlarmIntervals(
    { vcenterId, entityMoid, period, loading: periodLoading, active, keepRowsWhilePeriodAdvances, autoRefresh },
    refreshRevision,
  )
  return <AlarmHistoryView page={page} period={period} periodLoading={periodLoading} showingSaved={showingSaved} announceError={announceError} />
}

/**
 * 保存した結果を開いているときの区間の出どころ（Issue #578 の PR G2）。
 * `saved` は保存した区間（`page` は保存した区間から作ったもの）、`message` は保存した結果に入っていない理由、
 * `legacy` は欄が無い保存（今までどおり現在の記録から別途取得する）。
 */
export type SavedAlarmSource =
  | { kind: 'saved'; intervals: NonNullable<IncidentTimelineViewResponse['alarm_intervals']> }
  | { kind: 'message'; text: string }
  | { kind: 'legacy' }

/** 選択期間のアラーム。1 ページ目は呼び出し元が取り（グラフの帯と共有する）、続きだけをここで取る。 */
export function AlarmHistoryView({ page, period, periodLoading = false, showingSaved = false, layout = 'table', announceError = true, saved }: {
  page: AlarmIntervalsState
  period: { from: string; to: string } | null
  periodLoading?: boolean
  showingSaved?: boolean
  layout?: AlarmHistoryLayout
  /** 失敗を読み上げるか。タイムラインの読み込みの失敗の帯が出ている間は偽（``AlarmFetchError``） */
  announceError?: boolean
  saved?: SavedAlarmSource
}) {
  const { path, data, error, loading, refreshing = false, lastSuccessAt = null, refresh } = page
  const { timeZone } = useTimeZone()
  const [extra, setExtra] = useState<Interval[]>([])
  const [cursor, setCursor] = useState<string | null>(null)
  const [moreError, setMoreError] = useState(false)
  const [moreLoading, setMoreLoading] = useState(false)
  const [pageIdentity, setPageIdentity] = useState<{ path: string | null; data: AlarmHistoryPage | null } | null>(null)
  const request = useRef<AbortController | null>(null)
  const scope = useRef(0)
  useEffect(() => {
    const id = ++scope.current
    request.current?.abort()
    request.current = null
    Promise.resolve().then(() => {
      if (scope.current === id) {
        setExtra([])
        setCursor(data?.next_cursor ?? null)
        setMoreError(false)
        setMoreLoading(false)
        setPageIdentity({ path, data })
      }
    })
    return () => {
      scope.current = id + 1
      request.current?.abort()
    }
  }, [path, data, loading])

  const pageCurrent = pageIdentity?.path === path && pageIdentity.data === data
  const visibleExtra = pageCurrent ? extra : []
  const visibleCursor = pageCurrent ? cursor : null
  const rows = data ? [...data.items, ...visibleExtra] : []
  const periodFromMs = period ? parseApiUtcInstantMs(period.from) : NaN
  const red = data?.red_count ?? 0
  const showVcenter = layout === 'cards' && new Set(rows.map((item) => item.vcenter_id)).size > 1
  const renderRow = (item: Interval) => (
    <AlarmHistoryRow key={item.id} item={item} layout={layout} periodFromMs={periodFromMs} showVcenter={showVcenter} timeZone={timeZone} />
  )

  const loadMore = async () => {
    if (!visibleCursor || !path || request.current) return
    const controller = new AbortController()
    request.current = controller
    const id = scope.current
    setMoreLoading(true)
    try {
      const next = parseAlarmHistoryPage(await apiGet<unknown>(`${path}&cursor=${encodeURIComponent(visibleCursor)}`, controller.signal))
      if (scope.current === id) {
        setExtra((old) => [...old, ...next.items])
        setCursor(next.next_cursor)
      }
    } catch {
      if (scope.current === id && !controller.signal.aborted) setMoreError(true)
    } finally {
      if (request.current === controller) request.current = null
      if (scope.current === id) setMoreLoading(false)
    }
  }

  const warnings = `警告 ${data?.yellow_count ?? 0} 件`
  const fromSaved = saved?.kind === 'saved' || saved?.kind === 'message'
  const savedTotal = saved?.kind === 'saved' ? savedAlarmTotal(saved.intervals) : 0
  // 保存した区間が上限で切れているとき、重大・警告の件数は保存した分だけから数える（切れた分の内訳は分からない）
  const subset = saved?.kind === 'saved' && savedTotal > rows.length
  const subsetPrefix = subset ? `保存した ${rows.length} 件のうち` : ''
  const summary = saved?.kind === 'message' ? '保存した結果に入っていません'
    : !period ? '期間を確認してください'
    : periodLoading ? '読み込み中…'
      : error && !data ? '取得失敗'
        : !data ? '読み込み中…'
          : `${subsetPrefix}${red > 0 ? warnings : `重大 0 件・${warnings}`}${error ? '・更新失敗' : ''}${subset ? `（全 ${savedTotal} 件）` : ''}`
  const observation = saved?.kind === 'saved' && !periodLoading && data
    ? alarmObservationNote(saved.intervals.observations, rows.length > 0) : null
  return (
    <details id={ALARM_HISTORY_ID} className="timeline-disclosure timeline-alarm-history">
      <summary>
        <strong>選択期間のアラーム</strong>{' '}
        {data && red > 0 && <span className="badge badge--critical">{subset ? `${subsetPrefix}重大 ${red} 件` : `重大アラーム ${red} 件`}</span>}{' '}
        <span className="timeline-disclosure__note">
          {saved?.kind === 'saved' ? '保存の時点・' : showingSaved && !fromSaved && '別途取得・'}{summary}
        </span>
      </summary>
      <section aria-label="選択期間のアラーム">
        <p className="hint">
          選んだ期間に発生していた vCenter アラームを、発生から解消までの区間で並べます。対象は直接指定された moid に限ります。
          アプリが 2 分ごとに取得した結果から作った区間です。収集を始める前の状態と、収集が止まっていた間の変化は分かりません。
          重大・警告から gray・green に下がった場合も、解消として扱います。
        </p>
        {saved?.kind === 'saved' && (
          <p className="hint">
            保存の時点の区間です（状態も保存の時点のもの）。
            {subset && `全 ${savedTotal} 件のうち ${rows.length} 件を保存しています。`}
          </p>
        )}
        {saved?.kind === 'message' && <p>{saved.text}</p>}
        {showingSaved && !fromSaved && (
          <p className="hint">
            {saved?.kind === 'legacy' && SAVED_CONTEXT_TEXT.legacy}
            保存時点の内容ではなく、現在の記録から別途取得しています。区間が保持期間を過ぎて消えている場合は表示されません。
          </p>
        )}
        {error && (refresh ? (
          <AlarmFetchError noun="選択期間のアラーム" hasData={data !== null} lastSuccessAt={lastSuccessAt} refreshing={refreshing} onRetry={refresh} announceError={announceError} />
        ) : (
          <p role={announceError ? 'alert' : undefined}>選択期間のアラームを取得できませんでした。</p>
        ))}
        {observation && (
          <>
            <p>{observation.lead}</p>
            {observation.vcenters.length > 0 && (
              <ul aria-label="アラームの観測（保存の時点）">{observation.vcenters.map((text) => <li key={text}>{text}</li>)}</ul>
            )}
            {observation.after.map((text) => <p key={text}>{text}</p>)}
          </>
        )}
        {!periodLoading && data && (rows.length === 0 ? (
          saved?.kind !== 'saved' && <p>この期間に発生していたアラームはありません。</p>
        ) : layout === 'cards' ? (
          <ul className="alarm-history-cards" role="list">{rows.map(renderRow)}</ul>
        ) : (
          <div className="table-scroll">
            <table className="table">
              <thead>
                <tr>
                  <th>vCenter（接続元）</th><th>重要度（最大）</th><th>アラーム</th><th>対象</th>
                  <th>発生</th><th>解消</th><th>状態</th><th>操作</th>
                </tr>
              </thead>
              <tbody>{rows.map(renderRow)}</tbody>
            </table>
          </div>
        ))}
        {pageCurrent && moreError && <p>続きを取得できませんでした。</p>}
        {visibleCursor && (
          <button className="btn btn--gray" type="button" disabled={moreLoading} onClick={() => void loadMore()}>
            さらに表示
          </button>
        )}
      </section>
    </details>
  )
}
