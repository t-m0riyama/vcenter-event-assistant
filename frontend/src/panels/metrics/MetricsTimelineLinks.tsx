import { TimelineLink } from '../../components/TimelineLink'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import type { ChartPeak, MetricTargetOption } from '../../metrics/metricTarget'

type Props = {
  /** 空文字は「すべて」。タイムラインにも vCenter を付けない。 */
  readonly vcenterId: string
  /** グラフで絞っている対象。タイムラインも同じ対象で開く。 */
  readonly target: MetricTargetOption | null
  readonly peak: ChartPeak | null
  /** グラフの点を押して選んだ時刻。 */
  readonly pickedTimeMs: number | null
  readonly timeZone: string
  readonly formatValue: (value: number) => string
}

/**
 * グラフの時刻から、その時刻を起点にタイムラインを開くリンク（Issue #548）。
 * 最大値の時刻のリンクはいつも出す（キーボードで届く入口）。点を押して時刻を選ぶと、その時刻のリンクも出す。
 * vCenter・対象はグラフの条件をそのまま渡す（最大値の系列の対象ではない）。
 */
export function MetricsTimelineLinks({ vcenterId, target, peak, pickedTimeMs, timeZone, formatValue }: Props) {
  if (!peak) return null
  const entry = (ms: number) => ({
    at: new Date(ms).toISOString(),
    vcenterId,
    // vCenter が「すべて」なら対象も付けない（moid は vCenter の中でだけ一意。名前だけで絞ると別の vCenter の同名も入る）
    entity: vcenterId ? target?.name : undefined,
    entityMoid: vcenterId ? target?.moid : undefined,
  })
  const time = (ms: number) => formatIsoInTimeZone(new Date(ms).toISOString(), timeZone)
  return (
    <div className="metrics-time-links" role="group" aria-label="グラフの時刻">
      <span className="metrics-time-links__item">
        <span className="metrics-time-links__label">
          最大値 {formatValue(peak.value)}{peak.seriesName ? `（${peak.seriesName}）` : ''}・{time(peak.tMs)}
        </span>
        <TimelineLink {...entry(peak.tMs)} ariaLabel={`最大値の時刻（${time(peak.tMs)}）のタイムライン`}>
          この時刻のタイムライン
        </TimelineLink>
      </span>
      {pickedTimeMs !== null ? (
        <span className="metrics-time-links__item">
          <span className="metrics-time-links__label">選んだ時刻 {time(pickedTimeMs)}</span>
          <TimelineLink {...entry(pickedTimeMs)} ariaLabel={`選んだ時刻（${time(pickedTimeMs)}）のタイムライン`}>
            この時刻のタイムライン
          </TimelineLink>
        </span>
      ) : (
        <span className="hint metrics-time-links__hint">グラフの点を押すと、その時刻を選べます</span>
      )}
    </div>
  )
}
