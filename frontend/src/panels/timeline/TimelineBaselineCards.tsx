import { useId } from 'react'
import { ClueRowActions } from './ClueRowActions'
import { clueFocusProps, type ClueActions } from './clueLinks'
import type { TimelineHighlights as Highlights } from '../../api/schemas'
import type {
  BaselineBand,
  BaselineStatus,
  TimelineUnusualEventType,
  TimelineUnusualLogHost,
  TimelineUnusualMetric,
} from '../../api/schemas/incidentTimelineView'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import { correlationHash } from '../../routing/correlationRange'

type Period = { from: string; to: string }

const UNJUDGED_TEXT: Record<Exclude<BaselineStatus, 'ok'>, string> = {
  disabled: '平常との比較は無効です（BASELINE_ENABLED=false）',
  warming_up: '比べられる過去の週が足りないため判定していません（ならし中）',
  window_too_long: '期間が 7 日を超えるため判定していません',
  out_of_range: '比べる過去が集計の保持期間より古いため判定していません',
}
const OLD_SNAPSHOT_TEXT = '判定していません（この機能の前に保存した結果）'

const UNJUDGED_SUMMARY: Record<Exclude<BaselineStatus, 'ok'>, string> = {
  disabled: '平常との比較は無効',
  warming_up: '平常との比較はならし中',
  window_too_long: '平常との比較は未判定（期間が長い）',
  out_of_range: '平常との比較は未判定（保持期間外）',
}

/** 整数は小数点なし、それ以外は小数 1 桁までで表す（書き出しの _compact と同じ）。 */
function compact(value: number): string {
  const rounded = Math.round(value * 10) / 10
  return Number.isInteger(rounded) ? String(rounded) : rounded.toFixed(1)
}

function bandText(band: BaselineBand, unit = ''): string {
  return `平常 ${compact(band.low)}〜${compact(band.high)}${unit}（中央値 ${compact(band.median)}、${band.weeks} 週）`
}

// eslint-disable-next-line react-refresh/only-export-components -- 要約の文言を同じ表の文言から作るため、このファイルに置く
export function baselineSummaryParts(highlights: Highlights): string[] {
  const status = highlights.baseline_status
  if (status == null) return ['平常との比較は未判定']
  if (status !== 'ok') return [UNJUDGED_SUMMARY[status]]
  const parts: string[] = []
  if (Array.isArray(highlights.unusual_event_types)) parts.push(`平常より多い種別 ${highlights.unusual_event_types_total} 件`)
  if (highlights.unusual_metrics_omitted) parts.push('平常との比較で指標を省略')
  else if (Array.isArray(highlights.unusual_metrics)) parts.push(`平常から外れた指標 ${highlights.unusual_metrics_total} 件`)
  if (Array.isArray(highlights.unusual_log_hosts)) parts.push(`エラーログが多いホスト ${highlights.unusual_log_hosts_total} 件`)
  return parts
}

/** 1 時間の窓なら、その 1 時間を開く範囲にする。期間全体なら、表示中の期間。 */
function openRange(hourStartUtc: string | null | undefined, period: Period): Period {
  if (!hourStartUtc) return period
  const start = parseApiUtcInstantMs(hourStartUtc)
  if (!Number.isFinite(start)) return period
  return { from: new Date(start).toISOString(), to: new Date(start + 3_600_000).toISOString() }
}

function whenText(hourStartUtc: string | null | undefined, timeZone: string): string {
  return hourStartUtc ? `${formatIsoInTimeZone(hourStartUtc, timeZone)} の 1 時間` : '期間全体'
}

function Card({ title, children }: { title: string; children: React.ReactNode }) {
  const headingId = useId()
  return (
    <section className="timeline-highlights__card timeline-highlights__grouped" aria-labelledby={headingId}>
      <h4 id={headingId}>{title}</h4>
      {children}
    </section>
  )
}

function ListBody<T>({ items, total, render }: { items: readonly T[]; total: number; render: (item: T) => React.ReactNode }) {
  if (items.length === 0) return <p>この期間に該当するものはありません（判定済み）</p>
  return (
    <>
      <ul>{items.map(render)}</ul>
      {total > items.length && <p className="hint">ほかに {total - items.length} 件</p>}
    </>
  )
}

function EventTypeItem({ item, period, timeZone, clueActions }: {
  item: TimelineUnusualEventType; period: Period; timeZone: string; clueActions: ClueActions
}) {
  const descriptionId = useId()
  const link = clueActions.find(item)
  const range = openRange(item.hour_start_utc, period)
  const href = correlationHash('events', { vcenterId: item.vcenter_id, ...range, eventType: item.event_type, minScore: '0' })
  return (
    <li {...clueFocusProps(link)}>
      <p><strong id={descriptionId}>{item.event_type}</strong></p>
      <p className="timeline-highlights__meta">
        {[item.vcenter_name || item.vcenter_id, `${item.count} 件`, bandText(item.band, ' 件'), whenText(item.hour_start_utc, timeZone)]
          .filter(Boolean).join('・')}
      </p>
      <div className="timeline-highlights__actions">
        <a className="btn btn--gray timeline-highlights__link" href={href} aria-describedby={descriptionId}>イベントで開く</a>
        <ClueRowActions link={link} highlight={clueActions.highlight} />
      </div>
    </li>
  )
}

function MetricItem({ item, timeZone, clueActions }: { item: TimelineUnusualMetric; timeZone: string; clueActions: ClueActions }) {
  const direction = item.direction === 'high' ? '平常より多い' : '平常より少ない'
  const link = clueActions.find(item)
  return (
    <li {...clueFocusProps(link)}>
      <p><strong>{item.entity_name || item.entity_moid}</strong> {item.metric_key}</p>
      <p className="timeline-highlights__meta">
        {[item.vcenter_name || item.vcenter_id, `${compact(item.value)}（${direction}）`, bandText(item.band), whenText(item.hour_start_utc, timeZone)]
          .filter(Boolean).join('・')}
      </p>
      <div className="timeline-highlights__actions">
        <ClueRowActions link={link} highlight={clueActions.highlight} />
      </div>
    </li>
  )
}

function LogHostItem({ item, period, timeZone, clueActions }: {
  item: TimelineUnusualLogHost; period: Period; timeZone: string; clueActions: ClueActions
}) {
  const descriptionId = useId()
  const link = clueActions.find(item)
  const href = correlationHash('logs', { vcenterId: item.vcenter_id, ...openRange(item.hour_start_utc, period) })
  return (
    <li {...clueFocusProps(link)}>
      <p><strong id={descriptionId}>{item.host}</strong></p>
      <p className="timeline-highlights__meta">
        {[item.vcenter_name || item.vcenter_id, `${item.error_count} 件`, bandText(item.band, ' 件'), whenText(item.hour_start_utc, timeZone)]
          .filter(Boolean).join('・')}
      </p>
      <div className="timeline-highlights__actions">
        <a className="btn btn--gray timeline-highlights__link" href={href} aria-describedby={descriptionId}>ログで開く</a>
        <ClueRowActions link={link} highlight={clueActions.highlight} />
      </div>
    </li>
  )
}

export function BaselineCards({ highlights, period, timeZone, entityFiltered, clueActions }: {
  highlights: Highlights
  period: Period
  timeZone: string
  entityFiltered: boolean
  clueActions: ClueActions
}) {
  const status = highlights.baseline_status
  const events = highlights.unusual_event_types
  const metrics = highlights.unusual_metrics
  const logs = highlights.unusual_log_hosts
  if (status !== 'ok') {
    return (
      <Card title="平常との比較">
        <p>{status == null ? OLD_SNAPSHOT_TEXT : UNJUDGED_TEXT[status]}</p>
      </Card>
    )
  }
  return (
    <>
      {events != null && (
        <Card title="平常より多いイベント種別">
          <ListBody
            items={events}
            total={highlights.unusual_event_types_total}
            render={(e) => (
              <EventTypeItem
                key={JSON.stringify([e.vcenter_id, e.event_type, e.hour_start_utc ?? null])}
                item={e}
                period={period}
                timeZone={timeZone}
                clueActions={clueActions}
              />
            )}
          />
          {entityFiltered && <p className="hint">対象を絞っていても、イベント種別は vCenter 全体で比べています。</p>}
        </Card>
      )}
      {(metrics != null || highlights.unusual_metrics_omitted) && (
        <Card title="平常から外れた指標">
          {metrics != null && (
            <ListBody
              items={metrics}
              total={highlights.unusual_metrics_total}
              render={(m) => (
                <MetricItem
                  key={JSON.stringify([m.vcenter_id, m.entity_moid, m.metric_key, m.hour_start_utc ?? null])}
                  item={m}
                  timeZone={timeZone}
                  clueActions={clueActions}
                />
              )}
            />
          )}
          {highlights.unusual_metrics_omitted && (
            <p className="hint">系列が多すぎるため判定を省きました（BASELINE_METRIC_KEYS で対象を絞れます）</p>
          )}
        </Card>
      )}
      {logs != null && (
        <Card title="エラーログが多いホスト">
          <ListBody
            items={logs}
            total={highlights.unusual_log_hosts_total}
            render={(h) => (
              <LogHostItem
                key={JSON.stringify([h.vcenter_id, h.host, h.hour_start_utc ?? null])}
                item={h}
                period={period}
                timeZone={timeZone}
                clueActions={clueActions}
              />
            )}
          />
        </Card>
      )}
    </>
  )
}
