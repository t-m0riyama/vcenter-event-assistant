export type CorrelationRange = {
  vcenterId: string
  from: string
  to: string
  patternKey?: string
  eventType?: string
  minScore?: string
  /** イベントタブだけ。対象の moid の完全一致（Issue #553 の対象の詳細画面の「イベント一覧ですべて見る」）。 */
  entityMoid?: string
  /**
   * イベントタブだけ。``entityMoid`` と一緒のときだけ使う対象名。moid の無い古いイベントを名前の完全一致で拾う
   * （タイムラインの対象名と同じ意味。「タイムラインの条件を使う」で写す。PR #632 の指摘）。
   */
  entityName?: string
}

export function readCorrelationRange(tab: 'logs' | 'events'): CorrelationRange | null {
  const [path, query] = window.location.hash.split('?', 2)
  if (path !== `#/${tab}`) return null
  const params = new URLSearchParams(query)
  const vcenterId = params.get('vcenter_id') ?? ''
  const from = params.get('from') ?? ''
  const to = params.get('to') ?? ''
  if (!vcenterId || !Number.isFinite(Date.parse(from)) || !Number.isFinite(Date.parse(to)) || Date.parse(from) > Date.parse(to)) return null
  const patternKey = tab === 'logs' ? params.get('pattern_key') : null
  const eventType = tab === 'events' ? params.get('event_type') : null
  const range: CorrelationRange = { vcenterId, from, to }
  if (patternKey) range.patternKey = patternKey
  if (eventType) range.eventType = eventType
  const minScore = tab === 'events' ? params.get('min_score') : null
  if (minScore && /^\d+$/.test(minScore)) range.minScore = minScore
  const entityMoid = tab === 'events' ? params.get('entity_moid')?.trim() : null
  if (entityMoid && entityMoid.length <= 256) {
    range.entityMoid = entityMoid
    const entityName = params.get('entity')?.trim()
    if (entityName && entityName.length <= 1024) range.entityName = entityName
  }
  return range
}

/**
 * 一覧のタブを、期間・vCenter で絞って開くリンク。
 * - イベントタブは `minScore` を渡さないと、既定の最小スコア（`DEFAULT_EVENT_LIST_MIN_SCORE`、10）で絞る。
 *   注目度に関係なく数えた件数から開くときは `minScore: '0'` を渡す。
 * - イベントタブの `eventType` は部分一致（大文字と小文字を区別しない）で絞る。
 * - イベントタブの `entityMoid` は対象の moid の完全一致（主な対象と関連する対象）。期間の終わりは含まない（`[from, to)`）。
 *   `entityName` を添えると、moid の無い古いイベントを対象名の完全一致で拾う（タイムラインと同じ）。
 * - ログタブにはホストの絞り込みが無い。ホストの件数から開いても、同じ vCenter・期間の別のホストの行が出る。
 */
export function correlationHash(tab: 'logs' | 'events', range: CorrelationRange): string {
  const params = new URLSearchParams({ vcenter_id: range.vcenterId, from: range.from, to: range.to })
  if (tab === 'logs' && range.patternKey) params.set('pattern_key', range.patternKey)
  if (tab === 'events' && range.eventType) params.set('event_type', range.eventType)
  if (tab === 'events' && range.minScore) params.set('min_score', range.minScore)
  if (tab === 'events' && range.entityMoid) {
    params.set('entity_moid', range.entityMoid)
    if (range.entityName) params.set('entity', range.entityName)
  }
  return `#/${tab}?${params}`
}

export function logsAroundEvent(vcenterId: string, occurredAt: string): string {
  const time = Date.parse(occurredAt)
  return correlationHash('logs', {
    vcenterId, from: new Date(time - 300_000).toISOString(), to: new Date(time + 300_000).toISOString(),
  })
}

/** イベント種別だけで開くイベント一覧のリンク（横断検索の行き先、Issue #552）。vCenter と期間は付けない。 */
export type EventTypeLink = { eventType: string; minScore?: string }

/**
 * `#/events?event_type=<種別>&min_score=<数>` を読む。vCenter・期間のどれかを持つ URL は相関リンク
 * （`readCorrelationRange`）なので、ここでは読まない。
 */
export function readEventTypeLink(): EventTypeLink | null {
  const [path, query] = window.location.hash.split('?', 2)
  if (path !== '#/events') return null
  const params = new URLSearchParams(query)
  if (params.has('vcenter_id') || params.has('from') || params.has('to')) return null
  const eventType = params.get('event_type') ?? ''
  if (!eventType) return null
  const link: EventTypeLink = { eventType }
  const minScore = params.get('min_score')
  if (minScore && /^\d+$/.test(minScore)) link.minScore = minScore
  return link
}

/** イベント種別だけで開くイベント一覧のリンク。すべての vCenter・期間なしで、その種別（部分一致）に絞る。 */
export function eventTypeHash(link: EventTypeLink): string {
  const params = new URLSearchParams({ event_type: link.eventType })
  if (link.minScore) params.set('min_score', link.minScore)
  return `#/events?${params}`
}
