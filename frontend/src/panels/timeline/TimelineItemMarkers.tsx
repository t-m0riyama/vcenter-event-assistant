import { useEffect, useMemo, useState, type KeyboardEvent } from 'react'

import type { TimelineOverviewBucket, TimelineViewItem } from '../../api/schemas'
import { LEVEL_LABELS } from './timelineLabels'
import { bucketRangeLabel, buildItemMarkers } from './timelineModel'

const LANE_LABELS = { event: 'イベント', configChange: '構成変更', alert: '通知', log: 'ログ' } as const
const COUNT_LEVELS = ['critical', 'error', 'warning', 'info'] as const
const FALLBACK_WIDTH = 640
type LaneKind = keyof typeof LANE_LABELS

type Props = {
  items: readonly TimelineViewItem[]
  buckets: readonly TimelineOverviewBucket[]
  bucketSeconds: number
  toUtc: string
  timeZone: string
  anchorUtc: string | null
  /** 打ち切られた時系列リストで表示中の件数。打ち切りがなければ null。 */
  truncatedItemCount: number | null
  /** 別枠で打ち切られた構成変更の表示件数。打ち切りがなければ null。 */
  truncatedConfigChangeCount: number | null
  onReveal: (id: string) => void
}

function moveMarkerFocus(event: KeyboardEvent<HTMLButtonElement>, index: number, last: number) {
  let next: number
  switch (event.key) {
    case 'ArrowLeft':
      next = Math.max(index - 1, 0)
      break
    case 'ArrowRight':
      next = Math.min(index + 1, last)
      break
    case 'Home':
      next = 0
      break
    case 'End':
      next = last
      break
    default: return
  }
  event.preventDefault()
  event.currentTarget.parentElement?.querySelectorAll('button')[next]?.focus()
}

export function TimelineItemMarkers({
  items, buckets, bucketSeconds, toUtc, timeZone, anchorUtc, truncatedItemCount, truncatedConfigChangeCount, onReveal,
}: Props) {
  // すべてのトラックは同じ描画域を使うので、先頭の行だけを測る。
  const [track, setTrack] = useState<HTMLDivElement | null>(null)
  const [width, setWidth] = useState(0)
  const trackWidth = width > 0 ? width : FALLBACK_WIDTH
  useEffect(() => {
    if (!track) return
    const update = () => setWidth(track.clientWidth)
    update()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(update)
    observer.observe(track)
    return () => observer.disconnect()
  }, [track])

  const lanes = useMemo(
    () => buildItemMarkers(items, buckets, bucketSeconds, toUtc, trackWidth).map(({ kind, markers }) => ({
      kind,
      markers: markers.map((marker) => {
        const { bucketIndex, bucketCount, count, level, levelCounts, latest } = marker
        const range = bucketRangeLabel(
          buckets[bucketIndex].bucket_start_utc, bucketSeconds, toUtc, timeZone,
          buckets[bucketIndex + bucketCount - 1].bucket_start_utc,
        )
        const severity = count === 1 ? LEVEL_LABELS[level] : COUNT_LEVELS
          .filter((key) => levelCounts[key] > 0)
          .map((key) => `${key === 'critical' ? '重大' : LEVEL_LABELS[key]} ${levelCounts[key]} 件`)
          .join('・')
        const text = `${LANE_LABELS[kind]} ${count} 件（${severity}）、${range}、最新: ${latest.title}。押すと時系列リストのこの行へ移動します`
        return { ...marker, text }
      }),
    })),
    [items, buckets, bucketSeconds, toUtc, timeZone, trackWidth],
  )
  const [detail, setDetail] = useState<{ lanes: typeof lanes; text: string; activated: boolean } | null>(null)
  const [activeItems, setActiveItems] = useState<Partial<Record<LaneKind, string>>>({})
  // 押したあとにリストへフォーカスが移っても、その印の説明を残す。
  const clearPreview = () => setDetail((current) => current?.activated ? current : null)
  if (lanes.length === 0 && truncatedItemCount === null && truncatedConfigChangeCount === null) return null

  return (
    <section className="timeline-item-markers" aria-label="時系列リストの項目の印">
      <p className="timeline-item-markers__label">
        時系列リストの項目の印
        {truncatedItemCount !== null && (
          <span className="timeline-item-markers__note">
            時系列リストは{anchorUtc ? '起点の近くの' : '起点が無いときの優先順（重大度の高い順など）で選んだ'} {truncatedItemCount} 件だけを表示しているため、印もその分だけです
          </span>
        )}
        {truncatedConfigChangeCount !== null && (
          <span className="timeline-item-markers__note">
            構成変更は{anchorUtc ? '起点' : '期間の終わり'}に近い {truncatedConfigChangeCount} 件だけです
          </span>
        )}
      </p>
      {lanes.length > 0 && (
        <>
          <ul className="timeline-item-markers__list" onMouseLeave={clearPreview}>
            {lanes.map(({ kind, markers }, laneIndex) => {
              const activeItem = activeItems[kind]
              const tabStop = Math.max(0, markers.findIndex(({ itemIds }) => activeItem !== undefined && itemIds.includes(activeItem)))
              return (
                <li key={kind} className="timeline-item-marker-lane">
                  <div className="timeline-item-marker-lane__title">{LANE_LABELS[kind]}</div>
                  <div className="timeline-item-marker-lane__track" ref={laneIndex === 0 ? setTrack : undefined}>
                    {markers.map(({ bucketIndex, bucketCount, count, level, latest, text }, index) => {
                      const showDetail = (activated: boolean) => setDetail({ lanes, text, activated })
                      return (
                        <button
                          key={bucketIndex}
                          type="button"
                          className={`timeline-item-marker timeline-item-marker--${level}`}
                          aria-label={text}
                          tabIndex={index === tabStop ? 0 : -1}
                          style={{
                            left: `${((bucketIndex + bucketCount / 2) / buckets.length) * 100}%`,
                            width: `${(bucketCount / buckets.length) * 100}%`,
                          }}
                          onMouseEnter={() => showDetail(false)}
                          onFocus={() => {
                            setActiveItems((current) => ({ ...current, [kind]: latest.id }))
                            showDetail(false)
                          }}
                          onBlur={clearPreview}
                          onKeyDown={(event) => moveMarkerFocus(event, index, markers.length - 1)}
                          onClick={() => {
                            showDetail(true)
                            onReveal(latest.id)
                          }}
                        >
                          <span
                            className="timeline-item-marker__dot"
                            aria-hidden="true"
                            style={count >= 1000 ? { fontSize: `${32 / String(count).length}px` } : undefined}
                          >
                            {count > 1 ? count : null}
                          </span>
                        </button>
                      )
                    })}
                  </div>
                </li>
              )
            })}
          </ul>
          <p className="timeline-item-markers__detail" aria-hidden="true">
            {detail?.lanes === lanes ? detail.text : ''}
          </p>
        </>
      )}
    </section>
  )
}
