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

/** 押したときに読み込んでいた要求の vCenter・対象。指定があった項目だけを照合で要求する。 */
export type HighlightScope = {
  vcenterId?: string | null
  entityMoid?: string | null
  entity?: string | null
}

/**
 * 一覧の強調の当て方（6.5）。行 ID は期間で変わることがある（まとめた行・メトリクスの行）ので、
 * 押したときの選択を ID のほかに時刻・種別・対象でも表しておき、表示中の一覧と照らし合わせ直す。
 */
export type HighlightRule =
  /**
   * 件数の推移のマーカー: レーンの種別と、印が表すバケットの時刻の範囲（終わりは含まない）。
   * 押したときと同じバケットの幅なら印と同じく行の始まりで当て（元の一覧で印とちょうど一致する）、
   * 幅が違えば（拡大・戻す）、行の始まりから end_utc までの範囲が [fromUtc, toUtc) に重なる行に当てる。
   * 加えて、押した行の区間に重なり、まとめ方の鍵（`timelineMergeKey`）が同じ行にも当てる（代わりの照合）。
   * - 幅が違うとき（拡大・戻す）は、押した行すべてで使う。押した行の ID が残っていても、拡大で後半が別の行に分かれる。
   * - 幅が同じときは、ID が今の一覧に無い押した行だけで使う（種別を外して前の行とまとまったときなど）。
   *   ID が残っていればまとめ方は変わっていないので、ID だけで当てる。端点の一致で接する同じ鍵の別のまとまりを拾わない。
   */
  | {
    kind: 'marker'
    lane: ItemMarkerKind
    fromUtc: string
    toUtc: string
    bucketSeconds: number
    scope: HighlightScope
    /** 押した行ごとの ID・区間・まとめ方の鍵。まとめない行（鍵が null）は持たない。 */
    pressed: readonly { id: string; fromUtc: string; toUtc: string; key: string }[]
  }
  /**
   * 手掛かりのカード: 5.1 の当て方（`clueRows`）をそのまま使う。アラームの範囲と、押したときの一覧の期間を持つ。
   * 期間の外の行には当てない（期間を広げても、カードが見ていなかった行は強調しない）。
   */
  | {
    kind: 'clue'
    clue: TimelineClue
    includeRelated: boolean
    alarm?: AlarmScope
    period: { fromUtc: string; toUtc: string }
  }

/** 元の選択の記述。縮めずに持ち続け、描画のたびに `matchHighlight` で表示中の一覧と照らし合わせる。 */
export type HighlightDescription = {
  ids: ReadonlySet<string>
  rule: HighlightRule
}

/**
 * バックエンドが続けて起きた項目を 1 行にまとめる鍵（`incident_timeline_view.py` の `merge_key`）。
 * まとめるのはイベントとログだけで、ほかの行は null。
 */
export function timelineMergeKey(row: TimelineViewItem): string | null {
  if (row.kind === 'event') {
    const moid = row.vcenter_id ? row.ref.entity_moid || null : null
    return JSON.stringify(['event', row.ref.event_type ?? null, row.entity_name ?? null, row.vcenter_id ?? null, moid, row.level])
  }
  // ログの title は「ホスト名 ログの種類」で、まとめる鍵のホストとログの種類を含む。
  if (row.kind === 'log') return JSON.stringify(['log', row.vcenter_id ?? null, row.title, row.level])
  return null
}

/** 要求の vCenter・対象の絞り込みに、行が入るか（バックエンドの絞り込みに合わせる）。 */
function inScope(row: TimelineViewItem, scope: HighlightScope): boolean {
  // event_score のアラートは vCenter にまたがる情報で、vCenter で絞っても一覧に残る（vcenter_id は null）。
  const crossCenterAlert = row.kind === 'alert' && !row.vcenter_id && row.ref.alert_rule_type === 'event_score'
  if (scope.vcenterId && row.vcenter_id !== scope.vcenterId && !crossCenterAlert) return false
  const name = scope.entity?.trim().toLowerCase()
  const rowName = row.entity_name?.toLowerCase()
  if (scope.entityMoid) {
    // moid の無いイベントやログは、収集と同じく名前の完全一致（大文字・小文字は区別しない）で照合する。
    return row.ref.entity_moid ? row.ref.entity_moid === scope.entityMoid : Boolean(name) && rowName === name
  }
  // 名前だけの絞り込みは部分一致。
  return !name || Boolean(rowName?.includes(name))
}

/**
 * 記述に当たる行（ID が同じ行と、当て方で当たる行）。並びは `items` のまま。
 * 障害パターンの定義のイベント種別は、押したときではなく今の定義（`patternEventTypes`）を引く。
 */
export function matchHighlight(
  { ids, rule }: HighlightDescription,
  listing: Listing & { bucket_seconds?: number },
  {
    items = listing.items,
    patternEventTypes,
  }: { items?: readonly TimelineViewItem[]; patternEventTypes?: ReadonlyMap<string, ReadonlySet<string>> } = {},
): TimelineViewItem[] {
  let matched: ReadonlySet<string>
  if (rule.kind === 'marker') {
    const from = parseApiUtcInstantMs(rule.fromUtc)
    const to = parseApiUtcInstantMs(rule.toUtc)
    const sameWidth = listing.bucket_seconds === rule.bucketSeconds
    const listedIds = new Set(listing.items.map(({ id }) => id))
    const pressed = rule.pressed
      .filter(({ id }) => !sameWidth || !listedIds.has(id))
      .map(({ id, fromUtc, toUtc, key }) => ({
        from: parseApiUtcInstantMs(fromUtc), to: parseApiUtcInstantMs(toUtc), key, listed: listedIds.has(id),
      }))
    const order = new Map(listing.items.map(({ id }, index) => [id, index]))
    /**
     * 押した行の終わりと同じ時刻に始まる行の前に、同じ時刻の鍵の違う行が並んでいるか。
     * 一覧は同時刻を種類と元の ID の順で並べ、隣り合う同じ鍵だけをまとめる。押した行の最後の項目と
     * この行の間に鍵の違う行が挟まるなら、この行は押した行の一部ではなく、別のまとまりである。
     */
    const separatedAtEnd = (row: TimelineViewItem, at: number, key: string) => {
      const index = order.get(row.id) ?? -1
      return listing.items.some((other, otherIndex) => otherIndex < index
        && parseApiUtcInstantMs(other.timestamp_utc) === at && timelineMergeKey(other) !== key)
    }
    /**
     * 押した行の一部（拡大で分かれた後半）か、押した行を含むまとまり（種別を外す・戻すでまとまった行）か。
     * 区間が端点だけで接する行は、別のまとまりのことがあるので見分ける。見分けられないときは当てない
     * （ほかの出来事を余分に強調するより、端の 1 件を漏らす方がよい）。
     */
    const partOf = (row: TimelineViewItem, key: string, part: (typeof pressed)[number]) => {
      if (part.key !== key) return false
      const start = parseApiUtcInstantMs(row.timestamp_utc)
      const end = row.end_utc ? parseApiUtcInstantMs(row.end_utc) : start
      if (end < part.from || start > part.to) return false
      // 押した行より前から始まる行は、押した行の途中まで続けば押した行を含むまとまり。
      // 押した行の始まりちょうどで終わる行は、押した行の ID が一覧から消えた（まとまった）ときだけ当てる。
      if (start < part.from) return end > part.from || !part.listed
      // 押した行の始まりから終わりの前までに始まる行は、分かれた後半。押した行の始まりは押したときの印の範囲の中にあるので、
      // 印の範囲に入る行は上の判定ですでに当たっている。
      if (start < part.to) return true
      // 押した行の終わりちょうどに始まる行は、間に鍵の違う行が挟まらなければ、分かれた最後の項目。
      return !separatedAtEnd(row, part.to, key)
    }
    matched = new Set(listing.items.filter((row) => {
      if (itemMarkerLane(row) !== rule.lane || !inScope(row, rule.scope)) return false
      // 印に入るかは、幅が同じなら印と同じく行の始まりで、違えば行の範囲の重なりで決める。
      if (sameWidth) {
        const at = parseApiUtcInstantMs(row.timestamp_utc)
        if (at >= from && at < to) return true
      } else {
        // 印の範囲の前から始まる行は、範囲の中まで続くときだけ当てる。範囲の始まりちょうどで終わる行は、
        // 範囲の前のまとまりのことがある（範囲の始まりの項目が押した行なら、下の押した行の照合で当たる）。
        const start = parseApiUtcInstantMs(row.timestamp_utc)
        const end = row.end_utc ? parseApiUtcInstantMs(row.end_utc) : start
        if (start >= from ? start < to : end > from) return true
      }
      // 幅が同じでも、種別を外すと間の行が消えてまとまり方が変わる（先頭が印の範囲の前の行にまとまり、押した行の ID が消える）。
      // そのときと幅が違うときは、押した行の一部か、押した行を含むまとまりにも当てる。
      const key = timelineMergeKey(row)
      return key !== null && pressed.some((part) => partOf(row, key, part))
    }).map(({ id }) => id))
  } else {
    const { clue } = rule
    const { primary, related } = clueRows(clue, listing, {
      alarm: rule.alarm,
      patternEventTypes: clue.kind === 'pattern' ? patternEventTypes?.get(clue.data.pattern_id) : undefined,
    })
    const periodFrom = parseApiUtcInstantMs(rule.period.fromUtc)
    const periodTo = parseApiUtcInstantMs(rule.period.toUtc)
    matched = new Set((rule.includeRelated ? [...primary, ...related] : primary)
      .filter((row) => overlaps(row, periodFrom, periodTo, true))
      .map(({ id }) => id))
  }
  return items.filter(({ id }) => ids.has(id) || matched.has(id))
}
