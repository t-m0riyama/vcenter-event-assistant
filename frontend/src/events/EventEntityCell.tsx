import { TimelineLink } from '../components/TimelineLink'
import type { EventRow } from '../api/schemas'
import { withDotBreaks } from './withDotBreaks'
import './EventEntityCell.css'

type EntityEvent = Pick<EventRow, 'occurred_at' | 'vcenter_id' | 'entity_name' | 'entity_moid'>

/**
 * イベント一覧・概要の要注意イベントの「対象」の列（Issue #543）。
 * 対象名は、その vCenter と対象で絞ったタイムラインへのリンクにする。行の「タイムライン」リンクと同じ部品・同じ条件
 * （起点の前後、moid があれば moid）で開き、名前（aria-label）で「対象で絞る」ことを区別する。
 * 対象の無いイベントは「—」。`vcenterName` を渡すと（vCenter が 2 台以上のとき）、対象の下に小さく添える。
 */
export function EventEntityCell({ event, vcenterName }: { event: EntityEvent; vcenterName?: string }) {
  const entity = event.entity_name?.trim() ?? ''
  const label = vcenterName
    ? `対象「${entity}」（vCenter「${vcenterName}」）で絞ったタイムラインを開く`
    : `対象「${entity}」で絞ったタイムラインを開く`
  return (
    <td className="event-entity-cell">
      {entity ? (
        <TimelineLink
          at={event.occurred_at}
          vcenterId={event.vcenter_id}
          entity={entity}
          entityMoid={event.vcenter_id ? event.entity_moid : undefined}
          ariaLabel={label}
        >
          {withDotBreaks(entity)}
        </TimelineLink>
      ) : (
        '—'
      )}
      {vcenterName && (
        <span className="event-entity-cell__vcenter" title={vcenterName}>
          {vcenterName}
        </span>
      )}
    </td>
  )
}
