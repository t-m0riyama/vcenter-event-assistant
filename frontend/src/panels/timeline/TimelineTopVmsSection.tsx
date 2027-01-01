import { useEffect, useId, useState, type ReactNode } from 'react'

import { ApiError } from '../../api'
import { getInventoryTopVms } from '../../api/inventory'
import type { InventoryTopVmsResponse } from '../../api/schemas'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import type { MetricsFocus } from '../../hooks/metricsReplay'
import { formatChartTooltipNumber } from '../../metrics/export/chartYAxisFormat'
import { metricName } from '../../metrics/metricLabels'
import { METRICS_FOCUS_HALF_WIDTH_MS } from './timelineModel'

const DISK_LATENCY_KEY = 'host.disk.max_latency_ms'
const withName = (key: string) => [key, metricName(key) ?? key] as const
const HOST_PEAKS = ['host.cpu.usage_pct', 'host.mem.state', 'host.cpu.ready_pct', DISK_LATENCY_KEY].map(withName)
const MEMORY_STATES = ['余裕あり（high）', '解放開始（clear）', '軽度の逼迫（soft）', '強い逼迫（hard）', '深刻な逼迫（low）']
const VM_METRICS = [
  'vm.cpu.ready_pct', 'vm.cpu.costop_pct', 'vm.mem.balloon_bytes', 'vm.mem.swapped_bytes', 'vm.disk.latency_ms',
].map(withName)
const vmMetricLabels = new Map<string, string>(VM_METRICS)
const vmMetricOrder = new Map<string, number>(VM_METRICS.map(([key], index) => [key, index]))
const peakNumber = new Intl.NumberFormat('ja-JP', { maximumFractionDigits: 2 })

function formatPeak(metricKey: string, value: number): string {
  if (metricKey === 'host.mem.state') return MEMORY_STATES[value] ?? '不明'
  if (metricKey.endsWith('_pct')) return `${peakNumber.format(value)}%`
  if (metricKey.endsWith('_ms')) return `${peakNumber.format(value)} ms`
  const number = formatChartTooltipNumber(value, { metricKey })
  if (metricKey.endsWith('_bytes') && !number.endsWith(' B')) return `${number}B`
  return number
}

type Period = { from: string; to: string }
type TopVmsScope = { vcenterId: string; hostMoid: string }
type TopVmsQuery = TopVmsScope & Period
type TopVmsDisplay = {
  timeZone: string
  onOpenInMetrics?: (focus: MetricsFocus) => void
}

export function TimelineTopVmsSection({
  vcenterId, hostMoid, period, timelineFailed, timeZone, onOpenInMetrics, quiet = false,
}: TopVmsScope & TopVmsDisplay & {
  period: Period | null
  timelineFailed: boolean
  /** 自動更新で期間だけが進んだ。取り直す間も前の結果を出し続ける（欄を消さない。Issue #547）。 */
  quiet?: boolean
}) {
  const [lastReady, setLastReady] = useState<TopVmsQuery | null>(null)
  const lastForHost = lastReady?.vcenterId === vcenterId && lastReady.hostMoid === hostMoid ? lastReady : null
  if (period && (lastForHost?.from !== period.from || lastForHost.to !== period.to)) {
    setLastReady({ vcenterId, hostMoid, from: period.from, to: period.to })
  }
  const from = period?.from ?? lastForHost?.from
  const to = period?.to ?? lastForHost?.to
  const [fetched, setFetched] = useState<(TopVmsQuery & ({ data: InventoryTopVmsResponse } | { error: string })) | null>(null)
  const sameHost = fetched?.vcenterId === vcenterId && fetched.hostMoid === hostMoid
  const result = sameHost && ((fetched.from === from && fetched.to === to) || (quiet && 'data' in fetched)) ? fetched : null

  useEffect(() => {
    if (!from || !to) return
    const controller = new AbortController()
    const { signal } = controller
    void Promise.resolve().then(async () => {
      if (signal.aborted) return
      try {
        const data = await getInventoryTopVms({ vcenter_id: vcenterId, host_moid: hostMoid, from, to }, signal)
        if (!signal.aborted) setFetched({ vcenterId, hostMoid, from, to, data })
      } catch (e) {
        if (signal.aborted) return
        setFetched({
          vcenterId,
          hostMoid,
          from,
          to,
          error: e instanceof ApiError && e.status === 404
            ? 'この vCenter は登録されていません。'
            : '負荷の高い VM を読み込めませんでした。',
        })
      }
    })
    return () => controller.abort()
  }, [vcenterId, hostMoid, from, to])

  if (result && 'data' in result && !result.data.is_host) return null
  if (timelineFailed) return <p className="hint" role="status">タイムラインを読み込めなかったため、負荷の高い VM を出せません。</p>
  if (!result) return null
  if ('error' in result) return <p className="hint" role="status">{result.error}</p>

  return (
    <TopVmsSection>
      <TopVmsBody data={result.data} vcenterId={vcenterId} timeZone={timeZone} onOpenInMetrics={onOpenInMetrics} />
    </TopVmsSection>
  )
}

/**
 * 保存した結果の負荷の高い VM（Issue #578 の PR G2）。API で引き直さず、保存した値だけを出す。
 * 対象がホストではないと分かっているときは、今の表示と同じく欄を出さない（呼び出し元が描かない）。
 */
export function SavedTopVmsSection({ data, message, vcenterId, timeZone, onOpenInMetrics }: TopVmsDisplay & {
  data: InventoryTopVmsResponse | null
  /** 値が無いときの理由 */
  message: string
  vcenterId: string
}) {
  return (
    <TopVmsSection>
      {data ? (
        <>
          <p className="hint">保存の時点の値です。</p>
          <TopVmsBody data={data} vcenterId={vcenterId} timeZone={timeZone} onOpenInMetrics={onOpenInMetrics} />
        </>
      ) : <p className="hint">{message}</p>}
    </TopVmsSection>
  )
}

function TopVmsBody({ data, vcenterId, timeZone, onOpenInMetrics }: TopVmsDisplay & {
  data: InventoryTopVmsResponse
  vcenterId: string
}) {
  const { host_peaks, metrics } = data
  const peaks = new Map(host_peaks.map(({ metric_key, peak_value }) => [metric_key, peak_value]))
  const orderOf = (key: string) => vmMetricOrder.get(key) ?? VM_METRICS.length
  const groups = metrics.filter(({ vms }) => vms.length > 0)
    .sort((a, b) => orderOf(a.metric_key) - orderOf(b.metric_key))

  return (
    <>
      <p className="hint">
        ホストの期間中の最大値：
        {HOST_PEAKS.map(([key, label]) => {
          const value = peaks.get(key)
          return `${label} ${value === undefined ? '—' : formatPeak(key, value)}`
        }).join(' ／ ')}
      </p>
      {/* 画面はコレクタの設定を知らないので、VM の値を常時記録していてもいなくても正しい文にする（Issue #563） */}
      {groups.length > 0 && (
        <p className="hint">記録した値の中で、指標ごとに最大値の高い VM です。ホストの負荷が高いとは限りません。</p>
      )}
      {groups.length === 0 ? (
        <p className="hint">
          {peaks.has(DISK_LATENCY_KEY)
            ? '表示する VM がありません。この期間は、VM が記録の対象にならなかったか、VM の値がすべて 0 だった可能性があります。'
            : '表示する VM がありません。ホストのディスク遅延の記録が無いため、この期間は、このコレクタで収集していない可能性があります。'}
        </p>
      ) : (
        <div className="timeline-impact__groups">
          {groups.map(({ metric_key: key, vms }) => {
            const label = vmMetricLabels.get(key) ?? key
            return (
              <div key={key} className="timeline-impact__group">
                <h4>{label}</h4>
                <ol className="timeline-top-vms__ranking">
                  {vms.map(({ vm_moid: moid, name, peak_value: value, peak_at_utc: at }) => {
                    const peakMs = parseApiUtcInstantMs(at)
                    return (
                      <li key={moid}>
                        {onOpenInMetrics ? (
                          <button
                            type="button"
                            className="btn btn--gray timeline-impact__filter"
                            aria-label={`${name}（${moid}）の ${label} をグラフで開く`}
                            onClick={() => onOpenInMetrics({
                              vcenterId,
                              entityMoid: moid,
                              entityName: name,
                              metricKey: key,
                              markerUtc: at,
                              from: new Date(peakMs - METRICS_FOCUS_HALF_WIDTH_MS).toISOString(),
                              to: new Date(peakMs + METRICS_FOCUS_HALF_WIDTH_MS).toISOString(),
                            })}
                          >
                            {name} <small>（{moid}）</small>
                          </button>
                        ) : name}
                        {' '}{formatPeak(key, value)}{' '}
                        <time dateTime={at}>{formatIsoInTimeZone(at, timeZone, 'ja-JP')}</time>
                      </li>
                    )
                  })}
                </ol>
              </div>
            )
          })}
        </div>
      )}
    </>
  )
}

function TopVmsSection({ children }: { children: ReactNode }) {
  const headingId = useId()
  return (
    <section className="timeline-impact timeline-top-vms" aria-labelledby={headingId}>
      <div className="timeline-impact__head">
        <h3 className="timeline-section-title" id={headingId}>負荷の高い VM</h3>
      </div>
      <div className="timeline-impact__content" aria-live="polite">{children}</div>
    </section>
  )
}
