import type {
  IncidentTimelineViewResponse,
  TimelineConfigChange,
  TimelineDetectedPattern,
  TimelineDetectedPatternGroup,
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
import { itemLogHost } from './timelineLabels'
import { itemMarkerLane, type ItemMarkerKind } from './timelineModel'

export type TimelineClue =
  | { kind: 'signal'; data: TimelineViewItem }
  | { kind: 'pattern'; data: TimelineDetectedPattern }
  /** 検知のまとまり（Issue #573 の PR D）。応答に入ったメンバー（上限 50 件）の行を合わせて選ぶ。 */
  | { kind: 'patternGroup'; data: TimelineDetectedPatternGroup }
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
  if (alarm.entity_moid && row.ref.log_link_unused) return false
  // 収集と同じく、moid の無いイベントやログは名前で照合できる。
  return alarm.entity_moid && row.ref.entity_moid
    ? sameMoid(row, alarm)
    : Boolean(alarm.entity_name) && row.entity_name?.toLowerCase() === alarm.entity_name.toLowerCase()
}

/** 兆候の行と対象が同じか。ログは、ホストの対応を付けると対象が変わるので、題のホストの表記（`sameSignalType`）に任せる。 */
function sameSignalTarget(row: TimelineViewItem, signal: TimelineViewItem): boolean {
  return signal.kind === 'log' ? sameCenter(row, signal) : sameTarget(row, { ...signal, entity_moid: signal.ref.entity_moid })
}

function sameSignalType(row: TimelineViewItem, signal: TimelineViewItem): boolean {
  if (row.kind !== signal.kind) return false
  switch (signal.kind) {
    case 'event':
      return Boolean(signal.ref.event_type) && row.ref.event_type === signal.ref.event_type && row.level === signal.level
    case 'log':
      // ログの title は「ホストの表記 ログの種類」。項目の無い保存済みの結果とも比べられるよう、title で比べる。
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
  // 使わない対応のログは、サーバーが名前だけの対象として別に数える。そのために並んだ対象は、同名の持ち主が複数ある印ではない。
  for (const row of centerRows) {
    if (row.ref.log_link_unused && row.entity_name) namedTop.delete(row.entity_name.toLowerCase())
  }
  return centerRows.filter((row) => {
    if (row.vcenter_id && row.ref.entity_moid) return row.ref.entity_moid === data.entity_moid
    const name = row.entity_name?.toLowerCase()
    if (!name) return false
    const owners = row.ref.log_link_unused ? undefined : moidsByName.get(name)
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

/** まとまりは、どれかのメンバーが定義を要るときに要る（Issue #573 の PR D）。 */
export function needsPatternEventTypes(
  pattern: TimelineDetectedPattern | TimelineDetectedPatternGroup, items: readonly TimelineViewItem[],
): boolean {
  if ('members' in pattern) return pattern.members.some((member) => needsPatternEventTypes(member, items))
  const ids = eventRowIds(pattern.event_ids)
  const listed = items.filter((row) => row.kind === 'event' && ids.has(row.id)).length
  return (listed < ids.size || pattern.event_count > ids.size)
    && patternRowsInScope(pattern, items).some((row) => !ids.has(row.id) && row.count > 1 && Boolean(row.ref.event_type))
}

/** 配下の最初の兆候・配下だけの新しい種別・アラームの対象ではない構成変更。一覧の絞り込みの外にある。 */
function outsideAlarmTarget(clue: TimelineClue, alarm: AlarmScope): boolean {
  switch (clue.kind) {
    case 'signal':
      return clue.data.entity_match === 'member'
    case 'newEvent':
      return clue.data.member_count != null && clue.data.member_count > 0 && clue.data.member_count === clue.data.count
    case 'change':
      return Boolean(alarm.entity_moid && clue.data.entity_moid) && clue.data.entity_moid !== alarm.entity_moid
    default:
      return false
  }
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
        && sameSignalTarget(row, data) && overlaps(row, at, at))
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
    case 'patternGroup': {
      // メンバーごとに検知と同じ照合をし、どれかのメンバーで主の行は主にする。
      const results = data.members.map((member) => clueRows({ kind: 'pattern', data: member }, listing, { alarm, patternEventTypes }))
      const primaryIds = new Set(results.flatMap((result) => result.primary.map(({ id }) => id)))
      const relatedIds = new Set(results.flatMap((result) => result.related.map(({ id }) => id)))
      primary = items.filter(({ id }) => primaryIds.has(id))
      related = items.filter(({ id }) => relatedIds.has(id) && !primaryIds.has(id))
      limited = results.some((result) => result.missingAtLimit)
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
        && itemLogHost(row) === data.host && overlapsHour(row, data.hour_start_utc))
      break
    case 'newLog':
      primary = []
      break
  }

  // アラームを選んでいるとき、一覧はアラームの対象で絞るので、配下の項目に行が無いのは上限のせいではない（Issue #573 の PR E）。
  if (alarm && outsideAlarmTarget(clue, alarm)) limited = false
  // ID が欠けているだけでは、まとめた行に含まれていることがある。
  // まとまりは、メンバーのどれかの行が上限で欠けていれば、ほかのメンバーの行が見つかっていても欠けている。
  return { primary, related, missingAtLimit: limited && (kind === 'patternGroup' || primary.length === 0) }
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
   * 件数の推移のマーカー: レーンの種別と、印が表すバケットの時刻の範囲（終わりは含まない）。次のどちらかの行に当てる。
   * - 行の始まりが [fromUtc, toUtc) の中にある行（印と同じ。元の一覧では印の行とちょうど一致する）。
   * - 押した行の一部か、押した行を含むまとまり（押した行の区間とまとめ方の鍵 `timelineMergeKey` で見分ける）。
   *   拡大や種別の追加でまとめた行が分かれたとき、戻す・種別を外すで前の行とまとまったときに当たる。
   *   期間の長さ（バケットの幅）には関係なく使う。幅が同じでも、種別を足し引きするとまとまり方は変わる。
   */
  | {
    kind: 'marker'
    lane: ItemMarkerKind
    fromUtc: string
    toUtc: string
    scope: HighlightScope
    /** 押した行ごとの ID・区間・まとめ方の鍵。まとめない行（鍵が null）は持たない。 */
    pressed: readonly PressedRow[]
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

/**
 * 押した行の記録（ID・区間・まとめ方の鍵）。`previous` は、押したときの一覧で押した行より前にある、
 * 最も近い同じ鍵の行の ID と件数。押した行が消えたあと、この行の件数が増えていれば押した行を吸収したとみなす。
 */
export type PressedRow = {
  id: string
  fromUtc: string
  toUtc: string
  key: string
  previous?: { id: string; count: number }
}

/** 押した行の記録を作る。まとめない行（鍵が null）は持たない。`items` は一覧の並び（古い順）。 */
export function pressedRows(items: readonly TimelineViewItem[], ids: readonly string[]): PressedRow[] {
  const pressedIds = new Set(ids)
  const lastByKey = new Map<string, TimelineViewItem>()
  const out: PressedRow[] = []
  for (const item of items) {
    const key = timelineMergeKey(item)
    if (key === null) continue
    if (pressedIds.has(item.id)) {
      const previous = lastByKey.get(key)
      out.push({
        id: item.id, fromUtc: item.timestamp_utc, toUtc: item.end_utc ?? item.timestamp_utc, key,
        ...(previous ? { previous: { id: previous.id, count: previous.count } } : {}),
      })
    }
    lastByKey.set(key, item)
  }
  return out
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
  // ログの title は「ホストの表記 ログの種類」で、まとめる鍵のホストとログの種類を含む。
  if (row.kind === 'log') return JSON.stringify(['log', row.vcenter_id ?? null, row.title, row.level])
  return null
}

/** 要求の vCenter・対象の絞り込みに、行が入るか（バックエンドの絞り込みに合わせる）。 */
function inScope(row: TimelineViewItem, scope: HighlightScope): boolean {
  // 種別だけを鍵にする event_score のアラートは vCenter にまたがる情報で、vCenter で絞っても一覧に残る（vcenter_id は
  // null）。対象を列に持つ行（Issue #576）は vcenter_id があるので、ほかの種類と同じく vCenter で絞る。
  const crossCenterAlert = row.kind === 'alert' && !row.vcenter_id && row.ref.alert_rule_type === 'event_score'
  if (scope.vcenterId && row.vcenter_id !== scope.vcenterId && !crossCenterAlert) return false
  const name = scope.entity?.trim().toLowerCase()
  const rowName = row.entity_name?.toLowerCase()
  if (scope.entityMoid) {
    // クラスタの共通の対象の鍵のアラート（Issue #573 の PR F）は、バックエンドと同じくクラスタの moid で当てる。
    if (row.kind === 'alert' && row.ref.scope_kind === 'cluster') return row.ref.scope_value === scope.entityMoid
    if (row.ref.log_link_unused) return false
    // moid の無いイベントやログは、収集と同じく名前の完全一致（大文字・小文字は区別しない）で照合する。
    return row.ref.entity_moid ? row.ref.entity_moid === scope.entityMoid : Boolean(name) && rowName === name
  }
  // 名前だけの絞り込みは部分一致。ログの行は、収集と同じくホストの表記に当てる（対象名とは違うことがある。Issue #569）。
  const matched = row.kind === 'log' ? itemLogHost(row)?.toLowerCase() : rowName
  return !name || Boolean(matched?.includes(name))
}

/** バックエンドの entry_sort_key と同じ並びの位置（時刻、alert → event → metric → log、元の ID）。 */
type SortKey = readonly [number, number, number]
const KIND_ORDER: Record<string, number> = { alert: 0, event: 1, metric: 2, log: 3 }

function sortKey(id: string, at: string | number): SortKey {
  const [kind, source] = id.split(':')
  const sourceId = Number(source)
  return [
    typeof at === 'number' ? at : parseApiUtcInstantMs(at),
    KIND_ORDER[kind] ?? 4,
    // 元の ID が数でないときは後ろに置く（挟まる行があるとみなし、当てない側に倒れる）。
    Number.isFinite(sourceId) ? sourceId : Number.POSITIVE_INFINITY,
  ]
}

function compareSortKeys(a: SortKey, b: SortKey): number {
  return a[0] - b[0] || a[1] - b[1] || a[2] - b[2]
}

/**
 * 記述に当たる行（ID が同じ行と、当て方で当たる行）。並びは `items` のまま。
 * 障害パターンの定義のイベント種別は、押したときではなく今の定義（`patternEventTypes`）を引く。
 */
export function matchHighlight(
  { ids, rule }: HighlightDescription,
  listing: Listing,
  {
    items = listing.items,
    patternEventTypes,
  }: { items?: readonly TimelineViewItem[]; patternEventTypes?: ReadonlyMap<string, ReadonlySet<string>> } = {},
): TimelineViewItem[] {
  let matched: ReadonlySet<string>
  if (rule.kind === 'marker') {
    const from = parseApiUtcInstantMs(rule.fromUtc)
    const to = parseApiUtcInstantMs(rule.toUtc)
    const listedIds = new Set(listing.items.map(({ id }) => id))
    const pressed = rule.pressed
      .map(({ id, fromUtc, toUtc, key, previous }) => ({
        id, from: parseApiUtcInstantMs(fromUtc), to: parseApiUtcInstantMs(toUtc), key, previous, listed: listedIds.has(id),
      }))
    /**
     * 時刻 `at` に、並び順で `before` より前に並ぶ、鍵の違う行があるか。
     * 一覧は同時刻を種類と元の ID の順で並べ（バックエンドの entry_sort_key）、隣り合う同じ鍵だけをまとめる。
     * 端点で接する 2 つの行の間に鍵の違う行が挟まるなら、2 つは別のまとまりである。
     * `before` は、後ろ側の行の並びの位置（一覧から消えた押した行は、ID と時刻から推す）。
     * 次のときは見分けを誤ることがある（どちらも同じ秒に端点が重なるときだけ起きる）。
     * - 表示件数の上限（バックエンドの select_within_limit）で、間の行が一覧から落ちたとき。
     * - 構成変更の追加分（上限とは別に足す行）や、同時刻のアラートがあるとき（一覧の並びと、まとめたときの並びが一致しない）。
     */
    const separatedAt = (at: number, before: SortKey, key: string) => listing.items.some((other) => {
      const otherKey = sortKey(other.id, other.timestamp_utc)
      return otherKey[0] === at && compareSortKeys(otherKey, before) < 0 && timelineMergeKey(other) !== key
    })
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
      if (start < part.from) {
        // 押した行より前から始まり、押した行の途中まで続く行は、押した行を含むまとまり。
        if (end > part.from) return true
        // 押した行の始まりちょうどで終わる行は、押した行を吸収した前の行のときだけ当てる。今の一覧に区切りが
        // 無いことは証拠にならない（押した行と区切りが一緒に除かれることがある）ので、押したときの記録で判断する。
        // 押した行の ID が消え、この行が押したときの直前の同じ鍵の行で、件数が増えているときだけ当てる。
        return !part.listed && part.previous?.id === row.id && row.count > part.previous.count
      }
      // 押した行の始まりから終わりの前までに始まる行は、分かれた後半。押した行の始まりは押したときの印の範囲の中にあるので、
      // 印の範囲に入る行は上の判定ですでに当たっている。
      if (start < part.to) return true
      // 押した行の終わりちょうどに始まる行は、間に鍵の違う行が挟まらなければ、分かれた最後の項目。
      return !separatedAt(part.to, sortKey(row.id, row.timestamp_utc), key)
    }
    matched = new Set(listing.items.filter((row) => {
      if (itemMarkerLane(row) !== rule.lane || !inScope(row, rule.scope)) return false
      // 印と同じく、行の始まりが印の範囲に入る行。
      const at = parseApiUtcInstantMs(row.timestamp_utc)
      if (at >= from && at < to) return true
      // 範囲の前から始まる行や、範囲の後に分かれた行は、押した行の一部か押した行を含むまとまりのときだけ当てる。
      const key = timelineMergeKey(row)
      return key !== null && pressed.some((part) => partOf(row, key, part))
    }).map(({ id }) => id))
  } else {
    const { clue } = rule
    const { primary, related } = clueRows(clue, listing, {
      alarm: rule.alarm,
      patternEventTypes: clue.kind === 'pattern' || clue.kind === 'patternGroup' ? patternEventTypes?.get(clue.data.pattern_id) : undefined,
    })
    const periodFrom = parseApiUtcInstantMs(rule.period.fromUtc)
    const periodTo = parseApiUtcInstantMs(rule.period.toUtc)
    matched = new Set((rule.includeRelated ? [...primary, ...related] : primary)
      .filter((row) => overlaps(row, periodFrom, periodTo, true))
      .map(({ id }) => id))
  }
  return items.filter(({ id }) => ids.has(id) || matched.has(id))
}
