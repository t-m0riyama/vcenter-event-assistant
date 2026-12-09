import { eventTypeHash } from './correlationRange'
import { entityDetailHash } from './entityHash'
import { incidentHash } from './incidentHash'
import { buildTimelineHash, DEFAULT_TIMELINE_CONDITIONS, TIMELINE_ROLLING_PRESETS } from './timelineHash'

/** 横断検索の候補の行き先（Issue #552）。 */
export type SearchTarget =
  | { readonly kind: 'entity'; readonly vcenterId: string; readonly moid: string; readonly name: string }
  | { readonly kind: 'entity-detail'; readonly vcenterId: string; readonly moid: string }
  | { readonly kind: 'event-type'; readonly eventType: string }
  | { readonly kind: 'incident'; readonly id: string }

const DAY = TIMELINE_ROLLING_PRESETS.find((preset) => preset.key === '24h')!

/**
 * 候補を選んだときに開く URL のハッシュ。
 * - 対象: その対象で絞った直近 24 時間のタイムライン（名前と moid を渡す。moid で絞り、名前は表示に使う）
 * - 対象の詳細: `#/entity/<vcenter_id>/<moid>`（期間は既定の 24 時間）
 * - イベント種別: その種別・すべての vCenter・期間なし・最小スコア 0 のイベント一覧（注目度に関係なく出す）
 * - インシデント: インシデントの詳細
 */
export function searchTargetHash(target: SearchTarget): string {
  switch (target.kind) {
    case 'entity':
      return buildTimelineHash({
        ...DEFAULT_TIMELINE_CONDITIONS,
        range: { mode: 'rolling', durationMs: DAY.durationMs },
        vcenterId: target.vcenterId,
        entity: target.name,
        entityMoid: target.moid,
      })
    case 'entity-detail':
      return entityDetailHash({ vcenterId: target.vcenterId, moid: target.moid })
    case 'event-type':
      return eventTypeHash({ eventType: target.eventType, minScore: '0' })
    case 'incident':
      return incidentHash(target.id)
  }
}
