import { useCallback, useContext, useEffect, useRef, useState } from 'react'
import { z } from 'zod'
import { apiGet, ApiError } from '../../api'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import { useTimeZone } from '../../datetime/useTimeZone'
import { useIntervalWhenEnabled } from '../../hooks/useIntervalWhenEnabled'
import { AutoRefreshPreferencesContext } from '../../preferences/autoRefreshPreferencesContext'
import { buildTimelineHash, DEFAULT_TIMELINE_CONDITIONS } from '../../routing/timelineHash'

const sourceSchema = z.object({
  vcenter_id: z.string(),
  vcenter_name: z.string(),
  status: z.enum(['disabled', 'pending', 'failed', 'stale', 'ready']),
  last_success_at: z.string().nullable(),
  red_count: z.number().nullable(),
  yellow_count: z.number().nullable(),
})
const summarySchema = z.object({
  status: z.enum(['disabled', 'unavailable', 'partial', 'ready']),
  red_count: z.number(),
  yellow_count: z.number(),
  vcenters: z.array(sourceSchema),
})
const activeSchema = z.object({
  vcenters: z.array(sourceSchema),
  items: z.array(z.object({
    vcenter_id: z.string(),
    alarm_key: z.string(),
    alarm_name: z.string().nullable(),
    alarm_moid: z.string(),
    entity_name: z.string().nullable(),
    entity_moid: z.string(),
    entity_type: z.string(),
    severity: z.enum(['red', 'yellow']),
    triggered_at: z.string(),
    acknowledged: z.boolean().nullable(),
  })),
  next_cursor: z.string().nullable(),
})
type Source = z.infer<typeof sourceSchema>
type Active = z.infer<typeof activeSchema>
const sourceLabels: Record<Source['status'], string> = {
  disabled: '無効', pending: '初回取得待ち', failed: '取得失敗', stale: '古い情報', ready: '正常',
}
const summaryLabels = { disabled: '無効', unavailable: '取得できません', partial: '一部のみ取得', ready: '正常' }

function Sources({ sources }: { sources: Source[] }) {
  const { timeZone } = useTimeZone()
  if (!sources.length) return <p>対象の vCenter はありません。</p>
  return (
    <div className="table-scroll">
      <table className="table">
        <thead>
          <tr>
            <th>vCenter（接続元）</th><th>状態</th><th>最終取得</th>
            <th>重大</th><th>警告</th><th>操作</th>
          </tr>
        </thead>
        <tbody>
          {sources.map((source) => (
            <tr key={source.vcenter_id}>
              <td>{source.vcenter_name}</td>
              <td>
                {sourceLabels[source.status]}
                {(source.status === 'stale' || source.status === 'failed') && source.red_count !== null ? '（前回値）' : ''}
              </td>
              <td>{source.last_success_at ? formatIsoInTimeZone(source.last_success_at, timeZone) : '未取得'}</td>
              <td>{source.red_count ?? '—'}</td>
              <td>{source.yellow_count ?? '—'}</td>
              <td>
                <a href={buildTimelineHash({ ...DEFAULT_TIMELINE_CONDITIONS, vcenterId: source.vcenter_id })}>
                  タイムラインで見る
                </a>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/** Scope-tagged state prevents a previous scope from appearing before effect cleanup. */
function useAlarmRequest<T>(path: string | null, parse: (value: unknown) => T, refreshRevision = 0) {
  const [result, setResult] = useState<{ path: string; data: T | null; error: boolean; loading: boolean } | null>(null)
  const [revision, setRevision] = useState(0)
  const sequence = useRef(0)
  const refresh = useCallback(() => setRevision((n) => n + 1), [])
  const preferences = useContext(AutoRefreshPreferencesContext)
  const autoRefreshEnabled = preferences?.autoRefreshEnabled ?? true
  const autoRefreshIntervalMinutes = preferences?.autoRefreshIntervalMinutes ?? 5
  useIntervalWhenEnabled(autoRefreshEnabled && path !== null, autoRefreshIntervalMinutes * 60_000, refresh)
  useEffect(() => {
    const id = ++sequence.current
    if (!path) return
    const controller = new AbortController()
    Promise.resolve().then(() => {
      if (id === sequence.current) setResult({ path, data: null, error: false, loading: true })
    })
    void apiGet<unknown>(path, controller.signal)
      .then(parse)
      .then((data) => {
        if (id === sequence.current) setResult({ path, data, error: false, loading: false })
      })
      .catch(() => {
        if (id === sequence.current && !controller.signal.aborted) {
          setResult({ path, data: null, error: true, loading: false })
        }
      })
    return () => {
      controller.abort()
      sequence.current = id + 1
    }
  }, [path, parse, revision, refreshRevision])
  const current = result?.path === path ? result : null
  return { data: current?.data ?? null, error: current?.error ?? false, loading: path !== null && (current?.loading ?? true), refresh }
}
const parseSummary = (value: unknown) => summarySchema.parse(value)
const parseActive = (value: unknown) => activeSchema.parse(value)

const visibilityNote = '収集アカウントから参照できるアラームのみ表示します。'

export function AlarmSummary() {
  const { data, error, loading } = useAlarmRequest('/api/alarms/summary', parseSummary)
  return (
    <section aria-label="現在のアラーム">
      <h3>現在のアラーム</h3>
      <p className="hint">{visibilityNote}</p>
      {loading && <p>読み込み中…</p>}
      {error && <p>アラームを取得できませんでした。</p>}
      {data && (
        <>
          <p>
            状態: {summaryLabels[data.status]}
            {(data.status === 'ready' || data.status === 'partial') && <> ／ 重大: {data.red_count} ／ 警告: {data.yellow_count}</>}
          </p>
          <p className="hint">合計は正常に取得できた接続元のみです。古い情報と取得失敗の前回値は含みません。</p>
          <Sources sources={data.vcenters} />
        </>
      )}
    </section>
  )
}

export function CurrentAlarms({ vcenterId, entityMoid, active, refreshRevision = 0 }: {
  vcenterId: string
  entityMoid: string | null
  active: boolean
  refreshRevision?: number
}) {
  const { timeZone } = useTimeZone()
  const [extra, setExtra] = useState<Active['items']>([])
  const [cursor, setCursor] = useState<string | null>(null)
  const [moreError, setMoreError] = useState(false)
  const [moreLoading, setMoreLoading] = useState(false)
  const [pageIdentity, setPageIdentity] = useState<{ path: string | null; data: Active | null } | null>(null)
  const request = useRef<AbortController | null>(null)
  const scope = useRef(0)
  const params = new URLSearchParams()
  if (vcenterId) params.set('vcenter_id', vcenterId)
  if (vcenterId && entityMoid) params.set('entity_moid', entityMoid)
  const path = active ? `/api/alarms/active?${params}` : null
  const { data, error, loading, refresh } = useAlarmRequest(path, parseActive, refreshRevision)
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
  const sources = data?.vcenters ?? []
  const enabledSources = sources.filter(({ status }) => status !== 'disabled')
  const currentSources = sources.filter(({ status }) => status === 'ready')
  const currentRedCount = currentSources.reduce((sum, source) => sum + (source.red_count ?? 0), 0)
  const alarmCounts = currentSources.length > 0
    ? `重大 ${currentRedCount} 件・警告 ${currentSources.reduce((sum, source) => sum + (source.yellow_count ?? 0), 0)} 件`
    : '現在の件数を取得できません'
  const lastSuccess = enabledSources.reduce<string | null>((latest, { last_success_at: at }) =>
    at && (!latest || parseApiUtcInstantMs(at) > parseApiUtcInstantMs(latest)) ? at : latest, null)
  const acquisitionLabel = enabledSources.length > 1 ? '最終取得（最新）' : '最終取得'
  const summary = error ? '取得失敗' : !data ? '読み込み中…' : [
    sources.length > 0 && enabledSources.length === 0 ? '収集無効' : alarmCounts,
    currentSources.length > 0 && currentSources.length < enabledSources.length ? '一部のみ取得' : null,
    lastSuccess ? `${acquisitionLabel} ${formatIsoInTimeZone(lastSuccess, timeZone)}` : null,
  ].filter(Boolean).join('・')

  const loadMore = async () => {
    if (!visibleCursor || !path || request.current) return
    const controller = new AbortController()
    request.current = controller
    const id = scope.current
    setMoreLoading(true)
    try {
      const separator = path.includes('?') ? '&' : '?'
      const page = parseActive(await apiGet<unknown>(`${path}${separator}cursor=${encodeURIComponent(visibleCursor)}`, controller.signal))
      if (scope.current === id) {
        setExtra((old) => [...old, ...page.items])
        setCursor(page.next_cursor)
      }
    } catch (e) {
      if (scope.current === id && !controller.signal.aborted) {
        if (e instanceof ApiError && e.status === 409) refresh()
        else setMoreError(true)
      }
    } finally {
      if (request.current === controller) request.current = null
      if (scope.current === id) setMoreLoading(false)
    }
  }

  return (
    <details className="timeline-disclosure timeline-current-alarms">
      <summary>
        <strong>現在のアラーム</strong>{' '}
        {data && currentRedCount > 0 && <span className="badge badge--critical">重大アラーム {currentRedCount} 件</span>}{' '}
        <span className="timeline-disclosure__note">{summary}</span>
      </summary>
      <section aria-label="現在のアラーム">
        <p className="hint">{visibilityNote}</p>
        <p className="hint">表示期間に関係なく現在の状態を表示します。対象は直接指定された MOID に限ります。</p>
        {error && <p>アラームを取得できませんでした。</p>}
        {data && (
          <>
            <Sources sources={data.vcenters} />
            {data.items.length + visibleExtra.length === 0 ? (
              <p>現在表示できるアラームはありません。取得状態を確認してください。</p>
            ) : (
              <div className="table-scroll">
                <table className="table">
                  <thead>
                    <tr>
                      <th>vCenter（接続元）</th><th>状態</th><th>重要度</th>
                      <th>アラーム</th><th>対象</th><th>発生時刻</th><th>確認</th>
                    </tr>
                  </thead>
                  <tbody>
                    {[...data.items, ...visibleExtra].map((item) => {
                      const source = data.vcenters.find((s) => s.vcenter_id === item.vcenter_id)
                      const previous = source?.status === 'stale' || source?.status === 'failed'
                      return (
                        <tr key={`${item.vcenter_id}:${item.alarm_key}:${item.entity_moid}`}>
                          <td>{source?.vcenter_name ?? item.vcenter_id}</td>
                          <td>{previous ? '前回値' : source?.status === 'ready' ? '現在' : '不明'}</td>
                          <td>{item.severity === 'red' ? '重大' : '警告'}</td>
                          <td>{item.alarm_name ?? item.alarm_moid}</td>
                          <td>{item.entity_name ?? item.entity_moid} ({item.entity_type}, {item.entity_moid})</td>
                          <td>{formatIsoInTimeZone(item.triggered_at, timeZone)}</td>
                          <td>{item.acknowledged === null ? '不明' : item.acknowledged ? '確認済み' : '未確認'}</td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}
            {pageCurrent && moreError && <p>続きを取得できませんでした。</p>}
            {visibleCursor && (
              <button className="btn btn--gray" type="button" disabled={moreLoading} onClick={() => void loadMore()}>
                続きを表示
              </button>
            )}
          </>
        )}
      </section>
    </details>
  )
}
