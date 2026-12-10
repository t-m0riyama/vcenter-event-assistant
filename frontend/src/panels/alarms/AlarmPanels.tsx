import { useEffect, useRef, useState } from 'react'
import { z } from 'zod'
import { apiGet, ApiError } from '../../api'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import { useTimeZone } from '../../datetime/useTimeZone'
import { TimelineLink } from '../../components/TimelineLink'
import { buildTimelineHash, DEFAULT_TIMELINE_CONDITIONS } from '../../routing/timelineHash'
import { AlarmFetchError } from './AlarmFetchError'
import { alarmSourceSchema, parseActiveAlarms, type ActiveAlarms, type AlarmSource } from './activeAlarms'
import { isPreviousStatus, observationLabels } from './observation'
import { useAlarmRequest } from './useAlarmRequest'

const summarySchema = z.object({
  status: z.enum(['disabled', 'unavailable', 'partial', 'ready']),
  red_count: z.number(),
  yellow_count: z.number(),
  vcenters: z.array(alarmSourceSchema),
})
type Source = AlarmSource
type Active = ActiveAlarms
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
                {observationLabels[source.status]}
                {isPreviousStatus(source.status) && source.red_count !== null ? '（前回値）' : ''}
              </td>
              <td>{source.last_success_at ? formatIsoInTimeZone(source.last_success_at, timeZone) : '未取得'}</td>
              <td>{source.red_count ?? '—'}</td>
              <td>{source.yellow_count ?? '—'}</td>
              <td>
                <a
                  href={buildTimelineHash({ ...DEFAULT_TIMELINE_CONDITIONS, vcenterId: source.vcenter_id })}
                  aria-label={`${source.vcenter_name} のアラームをタイムラインで開く`}
                >
                  タイムライン
                </a>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

const parseSummary = (value: unknown) => summarySchema.parse(value)
const parseActive = parseActiveAlarms

const visibilityNote = '収集アカウントから参照できるアラームのみ表示します。'

export function AlarmSummary({ announceError = true }: {
  /** 失敗を読み上げるか。概要の上の帯が本体の失敗を知らせている間は偽（``AlarmFetchError``） */
  announceError?: boolean
} = {}) {
  const { data, error, loading, refreshing, lastSuccessAt, refresh } = useAlarmRequest('/api/alarms/summary', parseSummary)
  if (data?.status === 'disabled') {
    // 収集が無効なら表は出さず 1 行にする（Issue #542。無効でも表が約 300px を使っていた）。
    // 「無効」は前回の結果かもしれない。取り直しに失敗していれば、古い表示の注記と再試行を出す（失敗を隠さない）
    return (
      <section aria-label="現在のアラーム" className="collection-off">
        <p className="hint collection-off__text">現在のアラーム: 収集は無効です（サーバーの設定）。</p>
        {error && (
          <AlarmFetchError noun="アラーム" hasData lastSuccessAt={lastSuccessAt} refreshing={refreshing} onRetry={refresh} announceError={announceError} />
        )}
      </section>
    )
  }
  return (
    <section aria-label="現在のアラーム">
      <h3>現在のアラーム</h3>
      <p className="hint">{visibilityNote}</p>
      {loading && <p>読み込み中…</p>}
      {error && (
        <AlarmFetchError noun="アラーム" hasData={data !== null} lastSuccessAt={lastSuccessAt} refreshing={refreshing} onRetry={refresh} announceError={announceError} />
      )}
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

export function CurrentAlarms({ vcenterId, entityMoid, active, refreshRevision = 0, showingSaved = false, timelineLinks = false, onCurrentRedCount, autoRefresh = true, announceError = true }: {
  vcenterId: string
  entityMoid: string | null
  active: boolean
  refreshRevision?: number
  /** 保存したスナップショットの結果を開いているか。この欄は保存時点ではなく現在の状態。 */
  showingSaved?: boolean
  /**
   * 各行に、発生時刻の前後を対象で絞ったタイムラインのリンクを付けるか（対象の詳細画面）。タイムラインの中では付けない。
   * 絞り込みは vCenter と moid だけで、名前は渡さない（計画書 2026-12-08-entity-detail.md の 9 章の 20）。
   */
  timelineLinks?: boolean
  /**
   * 現在の重大アラームの件数（取得できた接続元のみ。分からなければ null）と、取り直しに失敗して前回の値か（``stale``）。
   * 対象の詳細画面の見出しに使う。
   */
  onCurrentRedCount?: (count: number | null, stale: boolean) => void
  /** 自分の時計で自動更新するか。対象の詳細画面はパネルが期間と一緒に進める（``refreshRevision``）ので偽を渡す */
  autoRefresh?: boolean
  /** 失敗を読み上げるか。タイムラインの読み込みの失敗の帯が出ている間は偽（``AlarmFetchError``） */
  announceError?: boolean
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
  const { data, error, loading, refreshing, lastSuccessAt, refresh } = useAlarmRequest(path, parseActive, refreshRevision, { autoRefresh })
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
  const currentRedKnown = data !== null && currentSources.length > 0 ? currentRedCount : null
  const stale = error && data !== null
  useEffect(() => {
    onCurrentRedCount?.(currentRedKnown, stale)
  }, [onCurrentRedCount, currentRedKnown, stale])
  // 取り直しに失敗したら、閉じた見出しの行でも分かるよう「更新失敗」を足す（件数は前の結果のまま）
  const summary = error && !data ? '取得失敗' : !data ? '読み込み中…' : [
    sources.length > 0 && enabledSources.length === 0 ? '収集無効' : alarmCounts,
    currentSources.length > 0 && currentSources.length < enabledSources.length ? '一部のみ取得' : null,
    lastSuccess ? `${acquisitionLabel} ${formatIsoInTimeZone(lastSuccess, timeZone)}` : null,
    stale ? '更新失敗' : null,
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
        <span className="timeline-disclosure__note">{showingSaved && '現在の状態（保存結果の時点ではありません）・'}{summary}</span>
      </summary>
      <section aria-label="現在のアラーム">
        <p className="hint">{visibilityNote}</p>
        <p className="hint">対象は直接指定された moid に限ります。</p>
        {error && (
          <AlarmFetchError noun="現在のアラーム" failedText="アラームを取得できませんでした。" hasData={data !== null} lastSuccessAt={lastSuccessAt} refreshing={refreshing} onRetry={refresh} announceError={announceError} />
        )}
        {data && (
          <>
            <Sources sources={data.vcenters} />
            {data.items.length + visibleExtra.length === 0 ? (
              sources.length > 0 && enabledSources.length === 0
                ? <p>この環境では、アラームを収集していません。</p>
                : <p>現在表示できるアラームはありません。取得状態を確認してください。</p>
            ) : (
              <div className="table-scroll">
                <table className="table">
                  <thead>
                    <tr>
                      <th>vCenter（接続元）</th><th>状態</th><th>重要度</th>
                      <th>アラーム</th><th>対象</th><th>発生時刻</th><th>確認</th>
                      {timelineLinks && <th>操作</th>}
                    </tr>
                  </thead>
                  <tbody>
                    {[...data.items, ...visibleExtra].map((item) => {
                      const source = data.vcenters.find((s) => s.vcenter_id === item.vcenter_id)
                      const previous = isPreviousStatus(source?.status)
                      return (
                        <tr key={`${item.vcenter_id}:${item.alarm_key}:${item.entity_moid}`}>
                          <td>{source?.vcenter_name ?? item.vcenter_id}</td>
                          <td>{previous ? '前回値' : source?.status === 'ready' ? '現在' : '不明'}</td>
                          <td>{item.severity === 'red' ? '重大' : '警告'}</td>
                          <td>{item.alarm_name ?? item.alarm_moid}</td>
                          <td>{item.entity_name ?? item.entity_moid} ({item.entity_type}, {item.entity_moid})</td>
                          <td>{formatIsoInTimeZone(item.triggered_at, timeZone)}</td>
                          <td>{item.acknowledged === null ? '不明' : item.acknowledged ? '確認済み' : '未確認'}</td>
                          {timelineLinks && (
                            <td>
                              <TimelineLink
                                at={item.triggered_at}
                                vcenterId={item.vcenter_id}
                                entityMoid={item.entity_moid}
                                ariaLabel={`${item.alarm_name ?? item.alarm_moid}（${formatIsoInTimeZone(item.triggered_at, timeZone)} 発生）の前後をタイムラインで開く`}
                              />
                            </td>
                          )}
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
