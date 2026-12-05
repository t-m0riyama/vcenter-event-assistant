import type { TimelineConfigChange, TimelineDetectedPattern, TimelineViewItem } from '../../api/schemas'
import { KIND_LABELS } from './timelineLabels'

export const TIMELINE_VIEWER_REASON = 'viewer の権限では使えません（operator 以上）'

export function timelineRowLinkSource(item: TimelineViewItem) {
  if (item.kind !== 'event' && item.kind !== 'alert') return null
  const id = item.kind === 'event' ? item.ref.event_id : item.ref.alert_history_id
  if (id == null) return null
  const notice = item.count > 1 ? `まとめた ${item.count} 件のうち、先頭の 1 件を追加します` : undefined
  return {
    source: {
      kind: item.kind === 'event' ? 'events' as const : 'alerts' as const,
      items: [{ id, occurred_at: item.timestamp_utc }],
      label: item.title.trim() || KIND_LABELS[item.kind],
    },
    notice,
  }
}

export function timelineCardLinkSource(card: TimelineConfigChange | TimelineDetectedPattern) {
  const items = card.event_ids.slice(0, 20).map((id) => ({
    id,
    occurred_from: card.first_utc,
    occurred_to: card.last_utc,
  }))
  if (items.length === 0) return null
  const label = 'title' in card ? card.title.trim() || '障害パターン' : card.label.trim() || '構成変更'
  return {
    source: { kind: 'events' as const, items, label },
    notice: card.event_count > items.length ? `${card.event_count} 件のうち、先頭の ${items.length} 件を追加します` : undefined,
  }
}
