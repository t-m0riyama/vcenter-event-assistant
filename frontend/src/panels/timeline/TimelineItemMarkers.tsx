import { Fragment, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react'

import type { TimelineOverviewBucket, TimelineViewItem } from '../../api/schemas'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { LEVEL_LABELS, titleBesideEntity } from './timelineLabels'
import { bucketRange, bucketRangeLabel, buildItemMarkers, type ItemMarkerKind } from './timelineModel'

const LANE_LABELS = { event: 'イベント', configChange: '構成変更', alert: 'アラート', log: 'ログ' } as const
const COUNT_LEVELS = ['critical', 'error', 'warning', 'info'] as const
const FALLBACK_WIDTH = 640
const PREVIEW_LIMIT = 5
type LaneKind = keyof typeof LANE_LABELS

export type ItemMarkerSelection = {
  ids: readonly string[]
  kindLabel: string
  rangeLabel: string
  count: number
  /** 一覧の強調の当て方（6.5）。レーンの種別と、印が表すバケットの範囲（終わりは含まない）。 */
  lane: ItemMarkerKind
  fromUtc: string
  toUtc: string
}

type Props = {
  items: readonly TimelineViewItem[]
  buckets: readonly TimelineOverviewBucket[]
  bucketSeconds: number
  toUtc: string
  timeZone: string
  sortedItems: readonly TimelineViewItem[]
  highlightedIds?: ReadonlySet<string>
  anchorUtc: string | null
  /** 打ち切られた出来事の一覧で表示中の件数。打ち切りがなければ null。 */
  truncatedItemCount: number | null
  /** 別枠で打ち切られた構成変更の表示件数。打ち切りがなければ null。 */
  truncatedConfigChangeCount: number | null
  onHighlight: (selection: ItemMarkerSelection) => void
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
  items, buckets, bucketSeconds, toUtc, timeZone, sortedItems, highlightedIds, anchorUtc, truncatedItemCount, truncatedConfigChangeCount, onHighlight,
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
        const { bucketIndex, bucketCount, count, level, levelCounts, itemIds } = marker
        const firstStart = buckets[bucketIndex].bucket_start_utc
        const lastStart = buckets[bucketIndex + bucketCount - 1].bucket_start_utc
        const range = bucketRangeLabel(firstStart, bucketSeconds, toUtc, timeZone, lastStart)
        const span = { fromUtc: bucketRange(firstStart, bucketSeconds, toUtc).from, toUtc: bucketRange(lastStart, bucketSeconds, toUtc).to }
        const severity = count === 1 ? LEVEL_LABELS[level] : COUNT_LEVELS
          .filter((key) => levelCounts[key] > 0)
          .map((key) => `${LEVEL_LABELS[key]} ${levelCounts[key]} 件`)
          .join('・')
        const kindLabel = LANE_LABELS[kind]
        const summary = `${kindLabel} ${count} 件（${severity}）、${range}`
        return { ...marker, summary, selection: { ids: itemIds, kindLabel, rangeLabel: range, count, lane: kind, ...span } }
      }),
    })),
    [items, buckets, bucketSeconds, toUtc, timeZone, trackWidth],
  )
  const previewBySelection = useMemo(() => {
    const byId = new Map<string, TimelineViewItem[]>()
    const previews = new Map<ItemMarkerSelection, TimelineViewItem[]>()
    for (const { markers } of lanes) {
      for (const { selection } of markers) {
        const rows: TimelineViewItem[] = []
        previews.set(selection, rows)
        for (const id of selection.ids) byId.set(id, rows)
      }
    }
    for (const item of sortedItems) {
      const rows = byId.get(item.id)
      if (rows && rows.length < PREVIEW_LIMIT) rows.push(item)
    }
    return new Map(Array.from(previews, ([selection, rows]) => [selection, rows.map((item) => ({
      id: item.id,
      time: formatIsoInTimeZone(item.timestamp_utc, timeZone),
      level: LEVEL_LABELS[item.level],
      entity: item.entity_name,
      title: titleBesideEntity(item.title, item.entity_name),
      count: item.count >= 2 ? ` ×${item.count}` : '',
    }))]))
  }, [lanes, sortedItems, timeZone])
  const descriptionId = useId()
  const [detail, setDetail] = useState<{
    summary: string
    selection: ItemMarkerSelection
    activated: boolean
  } | null>(null)
  const [activeItems, setActiveItems] = useState<Partial<Record<LaneKind, string>>>({})
  // 押したあとにリストへフォーカスが移っても、その印の説明を残す。
  const clearPreview = () => setDetail((current) => current?.activated ? current : null)
  const previewItems = detail && previewBySelection.get(detail.selection)
  const preview = previewItems ? detail : null
  const remainder = (selection: ItemMarkerSelection) => {
    const count = selection.ids.length - PREVIEW_LIMIT
    if (count <= 0) return ''
    const highlighted = selection.ids.every((id) => highlightedIds?.has(id))
    return `ほか ${count} 行（${highlighted ? '一覧で強調中' : '押すと一覧で強調します'}）`
  }
  const detailRef = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    if (detailRef.current) detailRef.current.scrollTop = 0
  }, [preview, sortedItems])
  if (lanes.length === 0 && truncatedItemCount === null && truncatedConfigChangeCount === null) return null

  return (
    <section
      className="timeline-item-markers"
      aria-label="重要な出来事と構成変更"
      onMouseLeave={clearPreview}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) clearPreview()
      }}
    >
      <p className="timeline-item-markers__label">
        重要な出来事と構成変更{' '}
        {lanes.length > 0 && (
          <span className="timeline-item-markers__note">
            重大・エラー・警告と構成変更が、出来事の一覧のどの時間帯にあるかを示します。押すと一覧で該当の行を強調します。
          </span>
        )}
        {truncatedItemCount !== null && (
          <span className="timeline-item-markers__note">
            出来事の一覧は{anchorUtc ? '起点の近くの' : '起点が無いときの優先順（重大度の高い順など）で選んだ'} {truncatedItemCount} 件だけを表示しているため、マーカーもその分だけです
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
          <ul className="timeline-item-markers__list">
            {lanes.map(({ kind, markers }, laneIndex) => {
              const activeItem = activeItems[kind]
              const tabStop = Math.max(0, markers.findIndex(({ itemIds }) => activeItem !== undefined && itemIds.includes(activeItem)))
              return (
                <li key={kind} className="timeline-item-marker-lane">
                  <div className="timeline-item-marker-lane__title">{LANE_LABELS[kind]}</div>
                  <div className="timeline-item-marker-lane__track" ref={laneIndex === 0 ? setTrack : undefined}>
                    {markers.map(({ bucketIndex, bucketCount, count, level, latest, summary, selection }, index) => {
                      const showDetail = (activated: boolean) => setDetail({ summary, selection, activated })
                      const id = `${descriptionId}-${kind}-${bucketIndex}`
                      return (
                        <Fragment key={bucketIndex}>
                          <button
                            type="button"
                            className={`timeline-item-marker timeline-item-marker--${level}`}
                            aria-label={`${summary}。押すと出来事の一覧でこの ${selection.ids.length} 行を強調します`}
                            aria-describedby={id}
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
                            onKeyDown={(event) => moveMarkerFocus(event, index, markers.length - 1)}
                            onClick={() => {
                              showDetail(true)
                              onHighlight(selection)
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
                          {/* フォーカスが入る前から参照先を用意し、説明文はボタンの説明としてだけ読む。 */}
                          <span id={id} className="visually-hidden" aria-hidden="true">
                            {previewBySelection.get(selection)?.map(({ time, level, entity, title, count }) =>
                              [time, level, entity, `${title}${count}`].filter(Boolean).join('、'),
                            ).join('。')}。{remainder(selection)}
                          </span>
                        </Fragment>
                      )
                    })}
                  </div>
                </li>
              )
            })}
          </ul>
          {preview && previewItems && (
            <div className="timeline-item-markers__detail" aria-hidden="true">
              {/* スクロール領域を自動で Tab の停止先にするブラウザーでも、説明の読み上げはマーカーにまとめる。 */}
              <div ref={detailRef} className="timeline-item-markers__detail-scroll" tabIndex={-1}>
                <p>{preview.summary}、{preview.selection.ids.length} 行</p>
                <ul className="timeline-item-markers__preview">
                  {previewItems.map((item) => (
                    <li key={item.id}>
                      <span className="timeline-item-markers__time">{item.time}</span>
                      <span>{item.level}</span>
                      <span className="timeline-item-markers__item">
                        {item.entity && <><strong>{item.entity}</strong>{' '}</>}
                        {item.title}
                        {item.count && <span className="timeline-row__count">{item.count}</span>}
                      </span>
                    </li>
                  ))}
                </ul>
                {remainder(preview.selection) && <p>{remainder(preview.selection)}</p>}
              </div>
            </div>
          )}
        </>
      )}
    </section>
  )
}
