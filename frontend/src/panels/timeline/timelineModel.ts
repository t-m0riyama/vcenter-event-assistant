import { API_RANGE_MAX_SPAN_MS } from '../../datetime/apiRangeLimit'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import type {
  IncidentTimelineViewRequest,
  SavedIncidentTimelineViewRequest,
  TimelineLevel,
  TimelineOmittedSource,
  TimelineOverviewBucket,
  TimelineSource,
  TimelineViewItem,
} from '../../api/schemas'
import type { MetricsFocus } from '../../hooks/metricsReplay'
import { correlationHash } from '../../routing/correlationRange'
import {
  DEFAULT_METRIC_THRESHOLD_CPU_PCT,
  DEFAULT_METRIC_THRESHOLD_MEMORY_PCT,
} from '../../hooks/periodMetricThresholdDefaults'
import {
  DEFAULT_TIMELINE_MIN_SCORE,
  TIMELINE_ROLLING_PRESETS,
  TIMELINE_SOURCE_KINDS,
  type TimelineConditions,
  type TimelineRange,
} from '../../routing/timelineHash'
import { itemLogHost } from './timelineLabels'

/** UTC の期間（ISO 8601）。 */
export type ResolvedRange = { readonly from: string; readonly to: string }

/** イベント・ログで開くときに行の時刻の前後に取る幅（ミリ秒）。 */
export const CORRELATION_HALF_WIDTH_MS = 300_000

function iso(ms: number): string {
  return new Date(ms).toISOString()
}

/** 期間を UTC の `from` / `to` にする。直近 N 時間は `nowMs` を終わりにする。 */
export function resolveTimelineRange(range: TimelineRange, nowMs: number): ResolvedRange {
  if (range.mode === 'fixed') return { from: range.from, to: range.to }
  return { from: iso(nowMs - range.durationMs), to: iso(nowMs) }
}

/** 棒 1 本ぶんの範囲。最後の棒は期間の終わりで切れるので、終わりは `min(開始 + バケット幅, to)`。 */
export function bucketRange(bucketStartUtc: string, bucketSeconds: number, toUtc: string): ResolvedRange {
  const start = parseApiUtcInstantMs(bucketStartUtc)
  const end = Math.min(start + bucketSeconds * 1000, parseApiUtcInstantMs(toUtc))
  return { from: iso(start), to: iso(end) }
}

/** ドラッグで選んだ棒（始点と終点、順不同）の範囲。 */
export function dragRange(
  startBucketUtc: string,
  endBucketUtc: string,
  bucketSeconds: number,
  toUtc: string,
): ResolvedRange {
  const a = parseApiUtcInstantMs(startBucketUtc)
  const b = parseApiUtcInstantMs(endBucketUtc)
  const first = a <= b ? startBucketUtc : endBucketUtc
  const last = a <= b ? endBucketUtc : startBucketUtc
  return {
    from: bucketRange(first, bucketSeconds, toUtc).from,
    to: bucketRange(last, bucketSeconds, toUtc).to,
  }
}

/** 起点を中心にした前後 `halfWidthMs` の範囲。 */
export function anchorWindow(anchorUtc: string, halfWidthMs: number): ResolvedRange {
  const t = parseApiUtcInstantMs(anchorUtc)
  return { from: iso(t - halfWidthMs), to: iso(t + halfWidthMs) }
}

/** 対象が未確定のときに出す、対象を 1 つに決める候補（4.4）。 */
export type EntityCandidate = {
  readonly entityName: string
  readonly entityType: string | null
  readonly vcenterId: string
  readonly vcenterName: string | null
  readonly entityMoid: string
}

/**
 * 読み込んだ一覧の行から、対象を 1 つに決める候補を作る（4.4）。
 *
 * 対象名に入力が含まれ（大文字と小文字は区別しない。サーバの部分一致と同じ）、vCenter と moid を持つ行の対象を、
 * vCenter と moid で重ならないように、一覧に先に出てきた順で並べる。ログの行は、サーバがホストの表記に当てるので、
 * 対象名と違う表記（IP など）に入力が含まれるときも候補にする（Issue #569）。
 */
export function entityCandidates(items: readonly TimelineViewItem[], entity: string): EntityCandidate[] {
  const needle = entity.trim().toLowerCase()
  if (!needle) return []
  const seen = new Set<string>()
  const out: EntityCandidate[] = []
  for (const item of items) {
    const name = item.entity_name?.trim()
    const vcenterId = item.vcenter_id?.trim()
    const entityMoid = item.ref.entity_moid?.trim()
    if (!name || !vcenterId || !entityMoid) continue
    if (![name, itemLogHost(item)].some((text) => text?.toLowerCase().includes(needle))) continue
    const key = JSON.stringify([vcenterId, entityMoid])
    if (seen.has(key)) continue
    seen.add(key)
    out.push({
      entityName: name,
      entityType: item.entity_type?.trim() || null,
      vcenterId,
      vcenterName: item.vcenter_name?.trim() || null,
      entityMoid,
    })
  }
  return out
}

/** 期間を 2 倍に広げる（90 日まで）。直近 N 時間は終わりを今に保ち、固定は前後に半分ずつ足す。 */
export function widenRange(current: ResolvedRange, range: TimelineRange): ResolvedRange {
  const from = parseApiUtcInstantMs(current.from)
  const to = parseApiUtcInstantMs(current.to)
  const span = to - from
  const target = Math.min(span * 2, API_RANGE_MAX_SPAN_MS)
  if (range.mode === 'rolling') return { from: iso(to - target), to: iso(to) }
  const pad = (target - span) / 2
  return { from: iso(from - pad), to: iso(to + pad) }
}

/**
 * 症状の案内の「期間を前へ広げる」（Issue #554）。終わりを保ち、始まりだけを前へ広げる。
 * 直近 N 時間は次のプリセット（1 → 6 → 24 時間）、それを超えるときと固定の期間は、今の幅の 2 倍（上限 90 日）の固定の期間にする。
 * 幅がすでに上限なら null。一覧の「期間を広げる」（`widenRange`）は、固定の期間を前後へ広げるので別にしている。
 */
export function widenRangeBackward(range: TimelineRange, nowMs: number): TimelineRange | null {
  if (range.mode === 'rolling') {
    const next = TIMELINE_ROLLING_PRESETS.find((preset) => preset.durationMs > range.durationMs)
    if (next) return { mode: 'rolling', durationMs: next.durationMs }
  }
  const current = resolveTimelineRange(range, nowMs)
  const to = parseApiUtcInstantMs(current.to)
  const span = to - parseApiUtcInstantMs(current.from)
  if (span >= API_RANGE_MAX_SPAN_MS) return null
  return { mode: 'fixed', from: iso(to - Math.min(span * 2, API_RANGE_MAX_SPAN_MS)), to: current.to }
}

/** 起点に最も近い行の id（区間のある行は区間までの距離）。起点が無い・行が無いときは null。 */
export function nearestItemIdToAnchor(items: readonly TimelineViewItem[], anchorUtc: string | null): string | null {
  if (!anchorUtc || items.length === 0) return null
  const anchor = parseApiUtcInstantMs(anchorUtc)
  let best: { id: string; distance: number } | null = null
  for (const item of items) {
    const start = parseApiUtcInstantMs(item.timestamp_utc)
    const end = item.end_utc ? parseApiUtcInstantMs(item.end_utc) : start
    const distance = anchor < start ? start - anchor : anchor > end ? anchor - end : 0
    if (best === null || distance < best.distance) best = { id: item.id, distance }
  }
  return best?.id ?? null
}

/** 起点を含む棒（開始が起点以前で最も遅いもの）の開始時刻。範囲外なら null。 */
export function bucketStartContaining(
  buckets: readonly TimelineOverviewBucket[],
  bucketSeconds: number,
  anchorUtc: string | null,
): string | null {
  if (!anchorUtc) return null
  const t = parseApiUtcInstantMs(anchorUtc)
  for (const b of buckets) {
    const start = parseApiUtcInstantMs(b.bucket_start_utc)
    if (t >= start && t < start + bucketSeconds * 1000) return b.bucket_start_utc
  }
  return null
}

const ITEM_MARKER_KINDS = ['event', 'configChange', 'alert', 'log'] as const
const ITEM_MARKER_LEVEL_RANK: Record<TimelineLevel, number> = { info: 0, warning: 1, error: 2, critical: 3 }
const MIN_ITEM_MARKER_WIDTH = 24

function isNotableTimelineItem(item: TimelineViewItem): boolean {
  return item.level !== 'info' || Boolean(item.config_change_kind)
}

export const TIMELINE_ITEM_FILTERS = ['all', 'notable', 'config'] as const
export type TimelineItemFilter = (typeof TIMELINE_ITEM_FILTERS)[number]

/** 一覧の絞り込みごとの行。まとめられた出来事も、1 行として扱う。 */
export function groupTimelineItemsByFilter(
  items: readonly TimelineViewItem[],
): Record<TimelineItemFilter, readonly TimelineViewItem[]> {
  return {
    all: items,
    notable: items.filter(isNotableTimelineItem),
    config: items.filter((item) => Boolean(item.config_change_kind)),
  }
}

/** 結果の一覧に取得できた行数が分からない種別。 */
export function unknownTimelineItemSources(
  requestedSources: readonly TimelineSource[],
  omittedSources: readonly TimelineOmittedSource[],
  logsNotCollected: boolean,
): TimelineSource[] {
  return TIMELINE_SOURCE_KINDS.filter((source) =>
    !requestedSources.includes(source)
    || omittedSources.some((omitted) => omitted.source === source)
    || (source === 'log' && logsNotCollected),
  )
}

export type ItemMarkerKind = (typeof ITEM_MARKER_KINDS)[number]

/** 件数の推移のマーカーで、行を載せるレーン。マーカーにしない行（メトリクス・情報）は null。 */
export function itemMarkerLane(item: TimelineViewItem): ItemMarkerKind | null {
  if (item.kind === 'metric') return null
  // 情報の行は数が多く印が埋もれるので、構成変更のときだけ印にする
  if (!isNotableTimelineItem(item)) return null
  return item.config_change_kind ? 'configChange' : item.kind
}
type ItemMarkerBucketSpan = { bucketIndex: number; bucketCount: number }
type ItemMarker = ItemMarkerBucketSpan & {
  count: number
  levelCounts: Record<TimelineLevel, number>
  level: TimelineLevel
  latest: Pick<TimelineViewItem, 'id' | 'title'>
  itemIds: string[]
}

type ItemMarkerLane = { kind: ItemMarkerKind; markers: ItemMarker[] }

/** 各バケットが属する組の開始位置と幅。短い端は直前の組に含め、押せる範囲を確保する。 */
function itemMarkerBucketSpans(bucketCount: number, trackWidth: number): ItemMarkerBucketSpan[] {
  const pixelsPerBucket = trackWidth / bucketCount
  const groupSize = Math.min(bucketCount, Math.max(1, Math.ceil(MIN_ITEM_MARKER_WIDTH / pixelsPerBucket)))
  const tailStart = Math.floor((bucketCount - 1) / groupSize) * groupSize
  const lastStart = tailStart > 0 && (bucketCount - tailStart) * pixelsPerBucket < MIN_ITEM_MARKER_WIDTH
    ? tailStart - groupSize
    : tailStart
  return Array.from({ length: bucketCount }, (_, i) => {
    const bucketIndex = Math.min(Math.floor(i / groupSize) * groupSize, lastStart)
    return { bucketIndex, bucketCount: bucketIndex === lastStart ? bucketCount - lastStart : groupSize }
  })
}

/** 出来事の一覧の項目を、開始時刻で件数の推移グラフのバケットに割り当てる。 */
export function buildItemMarkers(
  items: readonly TimelineViewItem[],
  buckets: readonly TimelineOverviewBucket[],
  bucketSeconds: number,
  toUtc: string,
  trackWidth = Infinity,
): ItemMarkerLane[] {
  if (buckets.length === 0) return []
  const starts = buckets.map((bucket) => parseApiUtcInstantMs(bucket.bucket_start_utc))
  const width = bucketSeconds * 1000
  const end = parseApiUtcInstantMs(toUtc)
  const spans = itemMarkerBucketSpans(buckets.length, trackWidth)
  const groups = new Map<ItemMarkerKind, Map<number, { marker: ItemMarker; latestTime: number }>>()
  for (const item of items) {
    const kind = itemMarkerLane(item)
    if (!kind) continue
    const time = parseApiUtcInstantMs(item.timestamp_utc)
    if (!(time < end)) continue
    const index = starts.findIndex((start) => time >= start && time < start + width)
    if (index < 0) continue
    const span = spans[index]
    const { bucketIndex } = span

    let lane = groups.get(kind)
    if (!lane) {
      lane = new Map()
      groups.set(kind, lane)
    }
    const { id, title, level, count } = item
    const group = lane.get(bucketIndex)
    if (!group) {
      lane.set(bucketIndex, {
        latestTime: time,
        marker: {
          ...span, count, level, levelCounts: { critical: 0, error: 0, warning: 0, info: 0, [level]: count },
          latest: { id, title }, itemIds: [id],
        },
      })
      continue
    }

    const { marker } = group
    marker.count += count
    marker.levelCounts[level] += count
    marker.itemIds.push(id)
    if (ITEM_MARKER_LEVEL_RANK[level] > ITEM_MARKER_LEVEL_RANK[marker.level]) marker.level = level
    if (time >= group.latestTime) {
      group.latestTime = time
      marker.latest = { id, title }
    }
  }

  return ITEM_MARKER_KINDS.flatMap((kind) => {
    const lane = groups.get(kind)
    if (!lane) return []
    const markers = [...lane.values()].map(({ marker }) => marker).sort((a, b) => a.bucketIndex - b.bucketIndex)
    return [{ kind, markers }]
  })
}

export type TimelineSortOrder = 'asc' | 'desc'

/** API は古い順で返す。新しい順のときだけ反転する。 */
export function sortTimelineItems(items: readonly TimelineViewItem[], order: TimelineSortOrder): TimelineViewItem[] {
  return order === 'asc' ? [...items] : [...items].reverse()
}

/**
 * スナップショットに保存した view のリクエストを、画面の条件へ写す。期間は固定の期間にする。
 * ディスク・ネットワークの閾値と `item_limit` は画面の条件に無いので使わない。
 */
export function conditionsFromViewRequest(request: SavedIncidentTimelineViewRequest): TimelineConditions {
  const anchorMs = request.anchor ? parseApiUtcInstantMs(request.anchor) : NaN
  const sources = TIMELINE_SOURCE_KINDS.filter((kind) => request.sources?.includes(kind))
  return {
    range: {
      mode: 'fixed',
      from: iso(parseApiUtcInstantMs(request.from)),
      to: iso(parseApiUtcInstantMs(request.to)),
    },
    anchor: Number.isFinite(anchorMs) ? iso(anchorMs) : null,
    vcenterId: request.vcenter_id ?? '',
    entity: request.entity ?? '',
    entityMoid: request.vcenter_id ? request.entity_moid?.trim() || null : null,
    minScore: request.min_score ?? DEFAULT_TIMELINE_MIN_SCORE,
    sources: sources.length > 0 ? sources : TIMELINE_SOURCE_KINDS,
    cpuThresholdPct: request.metric_threshold_cpu_pct ?? DEFAULT_METRIC_THRESHOLD_CPU_PCT,
    memoryThresholdPct: request.metric_threshold_memory_pct ?? DEFAULT_METRIC_THRESHOLD_MEMORY_PCT,
  }
}

/** `POST /api/incident-timeline/view` の本文を組み立てる。 */
export function buildViewRequest(conditions: TimelineConditions, range: ResolvedRange): IncidentTimelineViewRequest {
  const body: IncidentTimelineViewRequest = {
    from: range.from,
    to: range.to,
    min_score: conditions.minScore,
    sources: [...conditions.sources],
    metric_threshold_cpu_pct: conditions.cpuThresholdPct,
    metric_threshold_memory_pct: conditions.memoryThresholdPct,
  }
  if (conditions.anchor) body.anchor = conditions.anchor
  if (conditions.vcenterId) {
    body.vcenter_id = conditions.vcenterId
    if (conditions.entityMoid) body.entity_moid = conditions.entityMoid
  }
  if (conditions.entity) body.entity = conditions.entity
  return body
}

/**
 * 行の時刻の前後 5 分と vCenter をイベント・ログのタブへ渡すハッシュ。vCenter が無い行は null。
 * まとめた行は、最初の時刻の 5 分前から最後の時刻（`end_utc`）の 5 分後までを渡す。
 */
export function correlationHashForItem(tab: 'events' | 'logs', item: TimelineViewItem): string | null {
  if (!item.vcenter_id) return null
  const t = parseApiUtcInstantMs(item.timestamp_utc)
  if (!Number.isFinite(t)) return null
  const endRaw = item.end_utc ? parseApiUtcInstantMs(item.end_utc) : t
  const end = Number.isFinite(endRaw) ? Math.max(endRaw, t) : t
  return correlationHash(tab, {
    vcenterId: item.vcenter_id,
    from: iso(t - CORRELATION_HALF_WIDTH_MS),
    to: iso(end + CORRELATION_HALF_WIDTH_MS),
  })
}

/** グラフで開くときに行の時刻の前後に取る幅（ミリ秒）。 */
export const METRICS_FOCUS_HALF_WIDTH_MS = 30 * 60_000

/**
 * 行の時刻の前後 30 分と vCenter、目印（行の最初の時刻）をグラフのタブへ渡す条件。metric のアラートと
 * メトリクスの超過区間は指標、イベントは種別も渡す。超過区間の目印はピークの時刻（無ければ区間の開始）。
 * vCenter が無い行・時刻が読めない行・指標を持たないログの行は null。まとめた行・区間は `end_utc` の 30 分後まで。
 */
export function metricsFocusForItem(item: TimelineViewItem): MetricsFocus | null {
  if (!item.vcenter_id || item.kind === 'log') return null
  const t = parseApiUtcInstantMs(item.timestamp_utc)
  if (!Number.isFinite(t)) return null
  const endRaw = item.end_utc ? parseApiUtcInstantMs(item.end_utc) : t
  const end = Number.isFinite(endRaw) ? Math.max(endRaw, t) : t
  const focus: MetricsFocus = {
    from: iso(t - METRICS_FOCUS_HALF_WIDTH_MS),
    to: iso(end + METRICS_FOCUS_HALF_WIDTH_MS),
    vcenterId: item.vcenter_id,
    markerUtc: iso(t),
  }
  // metric のアラートはその指標を、イベントはその種別の件数の重ね表示を渡す
  if ((item.kind === 'alert' || item.kind === 'metric') && item.ref.metric_key) focus.metricKey = item.ref.metric_key
  if (item.kind === 'metric' && item.ref.peak_at_utc) {
    const peak = parseApiUtcInstantMs(item.ref.peak_at_utc)
    if (Number.isFinite(peak)) focus.markerUtc = iso(peak)
  }
  if (item.kind === 'event' && item.ref.event_type) focus.chartEventType = item.ref.event_type
  return focus
}

/** 棒または隣り合う棒の範囲。最後の棒の終わりは `min(開始 + バケット幅, to)`。 */
export function bucketRangeLabel(
  bucketStartUtc: string,
  bucketSeconds: number,
  toUtc: string,
  timeZone: string,
  lastBucketStartUtc = bucketStartUtc,
): string {
  const r = bucketRange(bucketStartUtc, bucketSeconds, toUtc)
  const end = lastBucketStartUtc === bucketStartUtc ? r.to : bucketRange(lastBucketStartUtc, bucketSeconds, toUtc).to
  return `${formatIsoInTimeZone(r.from, timeZone)} ～ ${formatIsoInTimeZone(end, timeZone)}`
}

/** 継続時間を「10 分」「1 時間 5 分」「1 日 3 時間」のように書く。負の値は 0 秒。 */
export function formatDurationMs(ms: number): string {
  const total = Math.max(0, Math.round(ms / 1000))
  const days = Math.floor(total / 86_400)
  const hours = Math.floor((total % 86_400) / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const seconds = total % 60
  const parts: string[] = []
  if (days > 0) {
    parts.push(`${days} 日`)
    if (hours > 0) parts.push(`${hours} 時間`)
  } else if (hours > 0) {
    parts.push(`${hours} 時間`)
    if (minutes > 0) parts.push(`${minutes} 分`)
  } else if (minutes > 0) {
    parts.push(`${minutes} 分`)
  } else {
    parts.push(`${seconds} 秒`)
  }
  return parts.join(' ')
}

/** メトリクスの超過区間の長さ（ミリ秒）。単発（`end_utc` が無い）は null。 */
export function intervalDurationMs(item: Pick<TimelineViewItem, 'timestamp_utc' | 'end_utc'>): number | null {
  if (!item.end_utc) return null
  const start = parseApiUtcInstantMs(item.timestamp_utc)
  const end = parseApiUtcInstantMs(item.end_utc)
  return Number.isFinite(start) && Number.isFinite(end) ? Math.max(0, end - start) : null
}

/** メトリクスを省いたか。省いたときの `metric_breach` は当てにならないので、件数の推移に系列を出さない。 */
export function isMetricOmitted(omitted: readonly TimelineOmittedSource[]): boolean {
  return omitted.some((o) => o.source === 'metric')
}

/** 件数が多すぎて一覧から省いた種別の知らせ（1 種別 1 文）。 */
export function omittedSourceMessages(omitted: readonly TimelineOmittedSource[]): string[] {
  return omitted.map((o) => {
    if (o.source === 'log') {
      return 'ログは件数が多すぎるため、一覧から省いています（件数は「件数の推移」に出ています）。期間を短くするか、対象を絞ってください。'
    }
    if (o.source === 'metric') {
      return 'メトリクスの超過区間は件数が多すぎるため、一覧から省いています（グラフにも出ていません）。しきい値を上げるか、期間を短くするか、対象を絞ってください。'
    }
    return `${o.source} は件数が多すぎるため、一覧から省いています。期間を短くするか、対象を絞ってください。`
  })
}

/** 省いた種別の画面上の名前（状態の欄に使う）。 */
export function omittedKindLabels(omitted: readonly TimelineOmittedSource[]): string[] {
  return omitted.map((o) => (o.source === 'log' ? 'ログ' : o.source === 'metric' ? 'メトリクス' : o.source))
}

/**
 * メトリクスの超過区間の文。`format` は時刻の書き方（設定のタイムゾーン）。
 * 期間の端で続いている超過は、始まり・終わりを言い切らず、継続時間は「N 分以上」にする
 * （`continues_from_before`: 開始は期間の開始前、`continues_after`: 終わりは期間の終わりより後）。
 */
export function metricIntervalText(
  item: Pick<TimelineViewItem, 'timestamp_utc' | 'end_utc' | 'ref'>,
  format: (iso: string) => string,
): string {
  const before = item.ref.continues_from_before === true
  const after = item.ref.continues_after === true
  const duration = intervalDurationMs(item)
  const start = format(item.timestamp_utc)
  const end = item.end_utc && duration !== null ? format(item.end_utc) : null
  const length = duration === null ? '' : formatDurationMs(duration)
  const head = before ? '期間の開始前から' : null
  if (after) {
    const tail = end === null ? '期間の終わりでも継続中' : `期間の終わり（${end}）でも継続中。継続 ${length}以上`
    return `超過区間: ${head ?? `${start} から`}（${tail}）`
  }
  if (end === null) return before ? `超過区間: ${head} ${start} まで（継続）` : `超過区間: ${start}（単発）`
  return `超過区間: ${head ? `${head} ` : `${start} から `}${end} まで（継続 ${length}${before ? '以上' : ''}）`
}

/** 影響範囲は、起点、最初の兆候、期間の始まりの順に時点を選ぶ。 */
export function defaultImpactTime(from: string, anchor?: string | null, firstSignal?: string | null): string {
  const at = anchor ?? firstSignal ?? from
  // タイムラインは末尾の Z がない時刻も UTC として返す。観測の境界に使う小数秒はそのまま渡す。
  return /(?:Z|[+-]\d{2}:\d{2})$/.test(at) ? at : `${at}Z`
}
