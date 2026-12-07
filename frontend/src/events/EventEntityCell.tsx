import { TimelineLink } from '../components/TimelineLink'
import type { EventRow } from '../api/schemas'
import { formatIsoInTimeZone } from '../datetime/formatIsoInTimeZone'
import { withDotBreaks } from './withDotBreaks'
import './EventEntityCell.css'

type EntityEvent = Pick<EventRow, 'occurred_at' | 'vcenter_id' | 'entity_name' | 'entity_moid'>

/**
 * イベント一覧・概要の要注意イベントの「対象」の列（Issue #543）。
 * 対象名は、その vCenter と対象で絞ったタイムラインへのリンクにする。行の「タイムライン」リンクと同じ部品・同じ条件
 * （起点の前後、moid があれば moid）で開く。名前（aria-label）には見える対象名と起点の時刻を入れ、
 * 「対象で絞る」ことを示す。
 * 対象名は 2 段までに抑え（.event-entity-cell__name）、全体は title で見せる。
 * 対象の無いイベントは「—」。`vcenterName` を渡すと（vCenter が 2 台以上で、1 台に絞っていないとき）、対象の下に小さく添える。
 */
export function EventEntityCell({
  event,
  timeZone,
  vcenterName,
}: {
  event: EntityEvent
  timeZone: string
  vcenterName?: string
}) {
  // trim は表示と空の判定だけに使う。リンクには行の「タイムライン」と同じ元の値を渡し、href を揃える
  const entity = event.entity_name?.trim() ?? ''
  const at = formatIsoInTimeZone(event.occurred_at, timeZone)
  const where = vcenterName ? `vCenter「${vcenterName}」、${at}` : at
  return (
    <td className="event-entity-cell">
      {entity ? (
        <span className="event-entity-cell__name" title={entity}>
          <TimelineLink
            at={event.occurred_at}
            vcenterId={event.vcenter_id}
            entity={event.entity_name}
            entityMoid={event.vcenter_id ? event.entity_moid : undefined}
            ariaLabel={`${entity}（${where}）の前後を、対象で絞ったタイムラインで開く`}
          >
            {withDotBreaks(entity)}
          </TimelineLink>
        </span>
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
