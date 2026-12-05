import type {
  IncidentTimelineViewResponse,
  TimelineConfigChange,
  TimelineDetectedPattern,
  TimelineNewEventType,
  TimelineTopEntity,
  TimelineUnusualEventType,
  TimelineUnusualLogHost,
  TimelineUnusualMetric,
  TimelineViewItem,
} from '../../api/schemas'
import type { IncidentTimelineAlarmClues } from '../../api/schemas/incidentTimelineAlarmClues'
import type { TimelineNewLogPattern } from '../../api/schemas/logPatterns'
import { parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import { itemMarkerLane, type ItemMarkerKind } from './timelineModel'

export type TimelineClue =
  | { kind: 'signal'; data: TimelineViewItem }
  | { kind: 'pattern'; data: TimelineDetectedPattern }
  | { kind: 'change'; data: TimelineConfigChange }
  | { kind: 'target'; data: TimelineTopEntity }
  | { kind: 'newEvent'; data: TimelineNewEventType }
  | { kind: 'unusualEvent'; data: TimelineUnusualEventType }
  | { kind: 'unusualMetric'; data: TimelineUnusualMetric }
  | { kind: 'unusualLog'; data: TimelineUnusualLogHost }
  | { kind: 'newLog'; data: TimelineNewLogPattern }

type Listing = Pick<IncidentTimelineViewResponse,
  'items' | 'from_utc' | 'to_utc' | 'truncated' | 'config_change_items_truncated'> & {
  highlights?: { top_entities: readonly TimelineTopEntity[] }
}

type Target = {
  vcenter_id?: string | null
  entity_moid?: string | null
  entity_name?: string | null
}

export type AlarmScope = Pick<IncidentTimelineAlarmClues, 'vcenter_id' | 'entity_moid' | 'entity_name' | 'from_utc' | 'to_utc'>

function sameCenter(row: TimelineViewItem, target: Target): boolean {
  return (row.vcenter_id ?? null) === (target.vcenter_id ?? null)
}

function sameMoid(row: TimelineViewItem, target: Target): boolean {
  return Boolean(target.vcenter_id && target.entity_moid)
    && row.vcenter_id === target.vcenter_id && row.ref.entity_moid === target.entity_moid
}

function sameTarget(row: TimelineViewItem, target: Target): boolean {
  if (target.entity_moid) return sameMoid(row, target)
  return sameCenter(row, target) && Boolean(target.entity_name) && row.entity_name === target.entity_name
}

function inAlarmScope(row: TimelineViewItem, alarm: AlarmScope, start: number, end: number): boolean {
  if (!sameCenter(row, alarm) || !overlaps(row, start, end, true)) return false
  // 収集と同じく、moid の無いイベントやログは名前で照合できる。
  return alarm.entity_moid && row.ref.entity_moid
    ? sameMoid(row, alarm)
    : Boolean(alarm.entity_name) && row.entity_name?.toLowerCase() === alarm.entity_name.toLowerCase()
}

function sameSignalType(row: TimelineViewItem, signal: TimelineViewItem): boolean {
  if (row.kind !== signal.kind) return false
  switch (signal.kind) {
    case 'event':
      return Boolean(signal.ref.event_type) && row.ref.event_type === signal.ref.event_type && row.level === signal.level
    case 'log':
      // ログの title は「ホスト名 ログの種類」で、別途 log_kind は返らない。
      return row.title === signal.title && row.level === signal.level
    case 'metric':
      return Boolean(signal.ref.metric_key) && row.ref.metric_key === signal.ref.metric_key
    case 'alert':
      return signal.ref.alert_rule_id != null && row.ref.alert_rule_id === signal.ref.alert_rule_id
  }
}

function topEntityRows(data: TimelineTopEntity, items: readonly TimelineViewItem[], top: readonly TimelineTopEntity[]) {
  const moidsByName = new Map<string, Set<string>>()
  const namedTop = new Set<string>()
  const addOwner = (name: string | null | undefined, moid: string) => {
    if (!name || name === moid) return
    const key = name.toLowerCase()
    const owners = moidsByName.get(key) ?? new Set<string>()
    owners.add(moid)
    moidsByName.set(key, owners)
  }
  const centerRows = items.filter((row) => sameCenter(row, data))
  for (const row of centerRows) {
    if (row.vcenter_id && row.ref.entity_moid) addOwner(row.entity_name, row.ref.entity_moid)
  }
  for (const entity of top) {
    if ((entity.vcenter_id ?? null) !== (data.vcenter_id ?? null)) continue
    if (entity.entity_moid) addOwner(entity.entity_name, entity.entity_moid)
    else namedTop.add(entity.entity_name.toLowerCase())
  }
  if (data.vcenter_id && data.entity_moid) addOwner(data.entity_name, data.entity_moid)
  return centerRows.filter((row) => {
    if (row.vcenter_id && row.ref.entity_moid) return row.ref.entity_moid === data.entity_moid
    const name = row.entity_name?.toLowerCase()
    if (!name) return false
    const owners = moidsByName.get(name)
    if (owners?.size === 1 && !namedTop.has(name)) return Boolean(data.entity_moid && owners.has(data.entity_moid))
    return !data.entity_moid && name === data.entity_name.toLowerCase()
  })
}

function overlaps(row: TimelineViewItem, start: number, end: number, endExclusive = false): boolean {
  const rowStart = parseApiUtcInstantMs(row.timestamp_utc)
  const rowEnd = row.end_utc ? parseApiUtcInstantMs(row.end_utc) : rowStart
  return rowEnd >= start && (endExclusive ? rowStart < end : rowStart <= end)
}

function overlapsHour(row: TimelineViewItem, hour: string | null | undefined): boolean {
  // 平常比較は期間全体で判定することもある。
  if (!hour) return true
  const start = parseApiUtcInstantMs(hour)
  return overlaps(row, start, start + 3_600_000, true)
}

function eventRowIds(ids: readonly number[]): ReadonlySet<string> {
  return new Set(ids.map((id) => `event:${id}`))
}

function patternRowsInScope(pattern: TimelineDetectedPattern, items: readonly TimelineViewItem[]) {
  const first = parseApiUtcInstantMs(pattern.first_utc)
  const last = parseApiUtcInstantMs(pattern.last_utc)
  return items.filter((row) => row.kind === 'event' && sameMoid(row, pattern) && overlaps(row, first, last))
}

export function needsPatternEventTypes(pattern: TimelineDetectedPattern, items: readonly TimelineViewItem[]): boolean {
  const ids = eventRowIds(pattern.event_ids)
  const listed = items.filter((row) => row.kind === 'event' && ids.has(row.id)).length
  return (listed < ids.size || pattern.event_count > ids.size)
    && patternRowsInScope(pattern, items).some((row) => !ids.has(row.id) && row.count > 1 && Boolean(row.ref.event_type))
}

export function clueRows(
  clue: TimelineClue,
  listing: Listing,
  { alarm, patternEventTypes }: { alarm?: AlarmScope; patternEventTypes?: ReadonlySet<string> } = {},
): {
  primary: TimelineViewItem[]
  related: TimelineViewItem[]
  missingAtLimit: boolean
} {
  const { truncated } = listing
  const alarmStart = alarm ? parseApiUtcInstantMs(alarm.from_utc) : -Infinity
  const alarmEnd = alarm ? parseApiUtcInstantMs(alarm.to_utc) : Infinity
  const items = alarm ? listing.items.filter((row) => inAlarmScope(row, alarm, alarmStart, alarmEnd)) : listing.items
  const { kind, data } = clue
  const withinPeriod = (first: number, last: number) =>
    first < Math.min(parseApiUtcInstantMs(listing.to_utc), alarmEnd)
    && last >= Math.max(parseApiUtcInstantMs(listing.from_utc), alarmStart)
  let primary: TimelineViewItem[]
  let related: TimelineViewItem[] = []
  let limited = false

  switch (kind) {
    case 'signal': {
      const at = parseApiUtcInstantMs(data.timestamp_utc)
      const exact = items.find((row) => row.id === data.id)
      primary = exact ? [exact] : items.filter((row) => sameSignalType(row, data)
        && sameTarget(row, { ...data, entity_moid: data.ref.entity_moid }) && overlaps(row, at, at))
      limited = truncated && withinPeriod(at, at)
      break
    }
    case 'pattern':
    case 'change': {
      const ids = eventRowIds(data.event_ids)
      const first = parseApiUtcInstantMs(data.first_utc)
      const last = parseApiUtcInstantMs(data.last_utc)
      if (kind === 'pattern') {
        primary = items.filter((row) => row.kind === 'event' && ids.has(row.id))
        const candidates = patternRowsInScope(data, items).filter((row) => !ids.has(row.id))
        if (primary.length < ids.size || data.event_count > ids.size) {
          // 応答にない個々の ID の時刻・種別は、検知の期間とパターン定義で補う。
          const eventTypes = new Set(patternEventTypes)
          for (const row of primary) {
            if (row.ref.event_type) eventTypes.add(row.ref.event_type)
          }
          for (const row of candidates) {
            if (row.count > 1 && row.ref.event_type && eventTypes.has(row.ref.event_type)) primary.push(row)
            else related.push(row)
          }
        } else {
          related = candidates
        }
      } else {
        primary = items.filter((row) => row.kind === 'event'
          && (ids.has(row.id) || (row.config_change_kind === data.kind && sameTarget(row, data) && overlaps(row, first, last))))
      }
      limited = ids.size > 0 && withinPeriod(first, last)
        && (truncated || (kind === 'change' && listing.config_change_items_truncated))
      break
    }
    case 'target':
      primary = topEntityRows(data, items, listing.highlights?.top_entities ?? [])
      limited = truncated
      break
    case 'newEvent': {
      const first = parseApiUtcInstantMs(data.first_seen_utc)
      primary = items.filter((row) => row.kind === 'event' && row.ref.event_type === data.event_type)
      limited = truncated && withinPeriod(first, first)
      break
    }
    case 'unusualEvent':
      primary = items.filter((row) => row.kind === 'event' && row.vcenter_id === data.vcenter_id
        && row.ref.event_type === data.event_type && overlapsHour(row, data.hour_start_utc))
      break
    case 'unusualMetric':
      primary = items.filter((row) => row.kind === 'metric' && sameMoid(row, data) && row.ref.metric_key === data.metric_key)
      break
    case 'unusualLog':
      primary = items.filter((row) => row.kind === 'log' && row.vcenter_id === data.vcenter_id
        && row.entity_name === data.host && overlapsHour(row, data.hour_start_utc))
      break
    case 'newLog':
      primary = []
      break
  }

  // ID が欠けているだけでは、まとめた行に含まれていることがある。
  return { primary, related, missingAtLimit: primary.length === 0 && limited }
}

/**
 * 一覧の強調の当て方（6.5）。行 ID は期間で変わることがある（まとめた行・メトリクスの行）ので、
 * 押したときの選択を ID のほかに時刻・種別・対象でも表しておき、表示中の一覧と照らし合わせ直す。
 */
export type HighlightRule =
  /** 件数の推移のマーカー: レーンの種別と、印が表すバケットの時刻の範囲（終わりは含まない）。 */
  | { kind: 'marker'; lane: ItemMarkerKind; fromUtc: string; toUtc: string }
  /** 手掛かりのカード: 5.1 の当て方（`clueRows`）をそのまま使う。アラームの範囲は押したときのものを持つ。 */
  | { kind: 'clue'; clue: TimelineClue; includeRelated: boolean; alarm?: AlarmScope; patternEventTypes?: ReadonlySet<string> }

/** 元の選択の記述。縮めずに持ち続け、描画のたびに `matchHighlight` で表示中の一覧と照らし合わせる。 */
export type HighlightDescription = {
  ids: ReadonlySet<string>
  rule: HighlightRule
}

/** 記述に当たる行（ID が同じ行と、当て方で当たる行）。並びは `items` のまま。 */
export function matchHighlight(
  { ids, rule }: HighlightDescription,
  listing: Listing,
  items: readonly TimelineViewItem[] = listing.items,
): TimelineViewItem[] {
  let matched: ReadonlySet<string>
  if (rule.kind === 'marker') {
    const from = parseApiUtcInstantMs(rule.fromUtc)
    const to = parseApiUtcInstantMs(rule.toUtc)
    matched = new Set(listing.items.filter((row) => {
      if (itemMarkerLane(row) !== rule.lane) return false
      const at = parseApiUtcInstantMs(row.timestamp_utc)
      return at >= from && at < to
    }).map(({ id }) => id))
  } else {
    const { primary, related } = clueRows(rule.clue, listing, { alarm: rule.alarm, patternEventTypes: rule.patternEventTypes })
    matched = new Set((rule.includeRelated ? [...primary, ...related] : primary).map(({ id }) => id))
  }
  return items.filter(({ id }) => ids.has(id) || matched.has(id))
}
