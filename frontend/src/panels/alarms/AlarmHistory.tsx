import { useEffect, useRef, useState } from 'react'
import { z } from 'zod'
import { apiGet } from '../../api'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import { useTimeZone } from '../../datetime/useTimeZone'
import { timelineEntryHash } from '../../routing/timelineHash'
import { useAlarmRequest } from './useAlarmRequest'

const severitySchema = z.enum(['red', 'yellow'])
const historySchema = z.object({
  items: z.array(z.object({
    id: z.string(),
    vcenter_id: z.string(),
    vcenter_name: z.string(),
    alarm_key: z.string(),
    alarm_name: z.string(),
    alarm_moid: z.string(),
    entity_name: z.string(),
    entity_moid: z.string(),
    entity_type: z.string(),
    triggered_at: z.string(),
    last_triggered_at: z.string(),
    first_seen_at: z.string(),
    last_seen_at: z.string(),
    ended_at: z.string().nullable(),
    end_reason: z.enum(['cleared', 'unknown']).nullable(),
    gap_count: z.number(),
    max_severity: severitySchema,
    last_severity: severitySchema,
    acknowledged: z.boolean().nullable(),
    state: z.enum(['open', 'open_unknown', 'cleared', 'unknown']),
  })),
  next_cursor: z.string().nullable(),
  red_count: z.number().nullable(),
  yellow_count: z.number().nullable(),
})
type History = z.infer<typeof historySchema>
type Interval = History['items'][number]
const parseHistory = (value: unknown) => historySchema.parse(value)

/** 取得の間隔（120 秒）の 2 倍。これ以下なら、解消の時刻の幅は 1 つの時刻として出す。 */
const NARROW_CLEAR_WINDOW_MS = 2 * 120_000
const severityLabel = { red: '重大', yellow: '警告' } as const

function ClearedCell({ item }: { item: Interval }) {
  const { timeZone } = useTimeZone()
  if (item.state !== 'cleared' || !item.ended_at) return <>—</>
  const ended = formatIsoInTimeZone(item.ended_at, timeZone)
  const gap = parseApiUtcInstantMs(item.ended_at) - parseApiUtcInstantMs(item.last_seen_at)
  if (gap <= NARROW_CLEAR_WINDOW_MS) return <>{ended}</>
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

export function AlarmHistory({ vcenterId, entityMoid, period, loading: periodLoading = false, active, showingSaved = false, refreshRevision = 0 }: {
  vcenterId: string
  entityMoid: string | null
  /** 表示期間（UTC の ISO 8601）。API が受け付けない期間のときは null。 */
  period: { from: string; to: string } | null
  /** タイムラインの読み込みが終わるまで（期間と対象が確定するまで）は要求しない。 */
  loading?: boolean
  active: boolean
  /** 保存したスナップショットの結果を開いているか。区間は保存されないので、現在の記録から別途取得する。 */
  showingSaved?: boolean
  refreshRevision?: number
}) {
  const { timeZone } = useTimeZone()
  const [extra, setExtra] = useState<Interval[]>([])
  const [cursor, setCursor] = useState<string | null>(null)
  const [moreError, setMoreError] = useState(false)
  const [moreLoading, setMoreLoading] = useState(false)
  const [pageIdentity, setPageIdentity] = useState<{ path: string | null; data: History | null } | null>(null)
  const request = useRef<AbortController | null>(null)
  const scope = useRef(0)
  let path: string | null = null
  if (active && period && !periodLoading) {
    const params = new URLSearchParams({ from: period.from, to: period.to })
    if (vcenterId) params.set('vcenter_id', vcenterId)
    if (vcenterId && entityMoid) params.set('entity_moid', entityMoid)
    path = `/api/alarms/history?${params}`
  }
  const { data, error, loading } = useAlarmRequest(path, parseHistory, refreshRevision)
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

  const loadMore = async () => {
    if (!visibleCursor || !path || request.current) return
    const controller = new AbortController()
    request.current = controller
    const id = scope.current
    setMoreLoading(true)
    try {
      const page = parseHistory(await apiGet<unknown>(`${path}&cursor=${encodeURIComponent(visibleCursor)}`, controller.signal))
      if (scope.current === id) {
        setExtra((old) => [...old, ...page.items])
        setCursor(page.next_cursor)
      }
    } catch {
      if (scope.current === id && !controller.signal.aborted) setMoreError(true)
    } finally {
      if (request.current === controller) request.current = null
      if (scope.current === id) setMoreLoading(false)
    }
  }

  const warnings = `警告 ${data?.yellow_count ?? 0} 件`
  const summary = !period ? '期間を確認してください'
    : periodLoading ? '読み込み中…'
      : error ? '取得失敗'
        : !data ? '読み込み中…'
          : red > 0 ? warnings : `重大 0 件・${warnings}`
  return (
    <details className="timeline-disclosure timeline-alarm-history">
      <summary>
        <strong>期間中のアラーム（選択期間）</strong>{' '}
        {data && red > 0 && <span className="badge badge--critical">重大アラーム {red} 件</span>}{' '}
        <span className="timeline-disclosure__note">
          {showingSaved && '別途取得・'}{summary}
        </span>
      </summary>
      <section aria-label="期間中のアラーム">
        <p className="hint">
          対象は直接指定された MOID に限ります。
          アプリが 2 分ごとに取得した結果から作った区間です。収集を始める前の状態と、収集が止まっていた間の変化は分かりません。
          重大・警告から gray・green に下がった場合も、解消として扱います。
        </p>
        {showingSaved && (
          <p className="hint">
            保存時点の内容ではなく、現在の記録から別途取得しています。区間が保持期間を過ぎて消えている場合は表示されません。
          </p>
        )}
        {error && <p>期間中のアラームを取得できませんでした。</p>}
        {!periodLoading && data && (rows.length === 0 ? (
          <p>この期間に発生していたアラームはありません。</p>
        ) : (
          <div className="table-scroll">
            <table className="table">
              <thead>
                <tr>
                  <th>vCenter（接続元）</th><th>重要度（最大）</th><th>アラーム</th><th>対象</th>
                  <th>発生</th><th>解消</th><th>状態</th><th>操作</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((item) => {
                  const link = timelineEntryHash({
                    at: item.triggered_at, vcenterId: item.vcenter_id, entityMoid: item.entity_moid, entity: item.entity_name,
                  })
                  return (
                    <tr key={item.id}>
                      <td>{item.vcenter_name}</td>
                      <td>
                        {severityLabel[item.max_severity]}
                        {item.last_severity !== item.max_severity && `（最後は${severityLabel[item.last_severity]}）`}
                      </td>
                      <td>{item.alarm_name || item.alarm_moid}</td>
                      <td>{item.entity_name || item.entity_moid} ({item.entity_type}, {item.entity_moid})</td>
                      <td>
                        {formatIsoInTimeZone(item.triggered_at, timeZone)}
                        {parseApiUtcInstantMs(item.triggered_at) < periodFromMs && <><br /><span className="hint">期間より前</span></>}
                      </td>
                      <td><ClearedCell item={item} /></td>
                      <td><StateCell item={item} /></td>
                      <td>{link ? <a href={link} aria-label={`${item.alarm_name || item.alarm_moid}（${item.entity_name || item.entity_moid}、${formatIsoInTimeZone(item.triggered_at, timeZone)} 発生）の前後をタイムラインで開く`}>タイムライン</a> : null}</td>
                    </tr>
                  )
                })}
              </tbody>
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
