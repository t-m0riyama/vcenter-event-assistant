import type { EventRow } from '../api/schemas'
import { entityDetailHash, entityKindOf } from '../routing/entityHash'
import { withDotBreaks } from './withDotBreaks'
import './EventEntityCell.css'

type EntityEvent = Pick<EventRow, 'occurred_at' | 'vcenter_id' | 'entity_name' | 'entity_moid' | 'entity_type'>

/**
 * イベント一覧・概要の要注意イベントの「対象」の列（Issue #543、Issue #553 の PR H）。
 * 対象名は、その対象の詳細画面へのリンクにする（計画書 7 章・9.1 の 3）。リンクにするのは、vCenter と moid がそろい、
 * 種類が詳細画面の扱う 7 つの種類（{@link entityKindOf}）のどれかの行だけで、ほかの行（moid の無い古いイベント、
 * フォルダ・データセンターなど）は名前を文字だけで出す。タイムラインへは、各画面の行の「タイムライン」から開く
 * （1 つの名前にリンクを重ねない）。
 * 対象名は 2 段までに抑え（.event-entity-cell__name）、全体は title で見せる。
 * 対象の無いイベントは「—」。`vcenterName` を渡すと（vCenter が 2 台以上で、1 台に絞っていないとき）、対象の下に小さく添える。
 */
export function EventEntityCell({
  event,
  vcenterName,
}: {
  event: EntityEvent
  vcenterName?: string
}) {
  const entity = event.entity_name?.trim() ?? ''
  const href = event.vcenter_id && event.entity_moid && entityKindOf(event.entity_type)
    ? entityDetailHash({ vcenterId: event.vcenter_id, moid: event.entity_moid })
    : null
  // リンクは詳細画面へ行くが、クラスは timeline-link のままにする。見た目と、EventEntityCell.css の負の余白・2 段の切り詰めを
  // 行の「タイムライン」と同じにするため（行の高さと列の幅を変えない）
  const label = vcenterName ? `${entity}（vCenter「${vcenterName}」）の詳細を開く` : `${entity} の詳細を開く`
  return (
    <td className="event-entity-cell">
      {entity ? (
        <span className="event-entity-cell__name" title={entity}>
          {href ? (
            <a className="timeline-link" href={href} aria-label={label}>
              {withDotBreaks(entity)}
            </a>
          ) : (
            <span className="event-entity-cell__text">{withDotBreaks(entity)}</span>
          )}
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
