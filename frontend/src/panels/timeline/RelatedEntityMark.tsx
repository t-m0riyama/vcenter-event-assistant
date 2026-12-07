import type { TimelineViewItem } from '../../api/schemas'

/**
 * moid で絞ったとき、絞り込んだ対象を関連する対象（子表）としてだけ持つイベントに付ける印（Issue #572）。
 * 出来事の一覧の行・最初の兆候のカード（アラームの手掛かりを含む）で同じ形にする。
 * 読み上げは「関連（主な対象ではない）」。説明は行の詳細と利用者ガイドに置き、title で重ねない。
 */
export function RelatedEntityMark({ item }: { item: Pick<TimelineViewItem, 'entity_match'> }) {
  if (item.entity_match !== 'related') return null
  return (
    <span className="timeline-row__kind timeline-row__related-mark">
      関連<span className="visually-hidden">（主な対象ではない）</span>
    </span>
  )
}
