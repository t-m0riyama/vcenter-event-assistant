import type { TimelineConfigChange, TimelineDetectedPattern, TimelineDetectedPatternGroup, TimelineViewItem } from '../../api/schemas'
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

/** まとまりから追加するホストの上限（Issue #573 の計画書 3.10）。調査資料の出力と同じく、別々のホストの数で数える。 */
export const GROUP_LINK_HOSTS_LIMIT = 20

/**
 * まとまりの追加の元（Issue #573 の PR D）。ホストごとに最初のメンバーの先頭のイベントを 1 件ずつ、先頭の 20 台分まで。
 * 応答のメンバーは上限（50 件）で切れることがあり、切れた分のホストは追加しない。
 */
export function timelineGroupLinkSource(group: TimelineDetectedPatternGroup) {
  const seen = new Set<string>()
  const items: { id: number; occurred_from: string; occurred_to: string }[] = []
  for (const member of group.members) {
    if (seen.has(member.entity_moid)) continue
    const id = member.event_ids[0]
    // ID の無いメンバーではホストを使ったことにしない（同じホストのあとのメンバーの ID を使う）。
    if (id === undefined) continue
    seen.add(member.entity_moid)
    items.push({ id, occurred_from: member.first_utc, occurred_to: member.last_utc })
    if (items.length >= GROUP_LINK_HOSTS_LIMIT) break
  }
  if (items.length === 0) return null
  return {
    source: { kind: 'events' as const, items, label: group.title.trim() || '障害パターン' },
    notice: group.host_count > items.length
      ? `ホスト ${group.host_count} 台のうち、先頭の ${items.length} 台分（それぞれ最初のイベント）を追加します`
      : `ホスト ${items.length} 台の、それぞれ最初のイベントを 1 件ずつ追加します`,
  }
}
