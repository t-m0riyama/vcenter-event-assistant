import type { IncidentTimelineViewResponse } from '../../api/schemas'
import { parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'

/**
 * 自動の読み直しで裏に読んだ結果と、表示中の結果の違い（Issue #547）。
 *
 * - `count`: 新しい出来事の行の数。
 * - `uncounted`: 違いはあるが、行の数を数えられない（どちらかの一覧が一部だけ）。
 * - `none`: 知らせるほどの違いがない。
 */
export type BackgroundUpdate =
  | { readonly kind: 'none' }
  | { readonly kind: 'count'; readonly count: number }
  | { readonly kind: 'uncounted' }

const isPartial = (view: IncidentTimelineViewResponse) => view.truncated || view.config_change_items_truncated

/**
 * 表示中の結果 `previous` に対して、裏に読んだ `next` に新しい出来事が何行あるかを数える。
 *
 * 新しい行は「表示中の一覧に無い ID」かつ「表示中の期間の終わりより後に始まる」行とする。ID だけで比べないのは、
 * まとめた行やメトリクスの行の ID が先頭の出来事で決まり、期間がずれて先頭が外れると ID が替わるため
 * （期間の内側で始まる行は、ID が替わっても新しい出来事として数えない）。行で数えるのは、状態の行の
 * 「N 件の出来事を表示しています」と同じ数え方にするため。
 * どちらかの一覧が一部だけ（優先順で残した行）のときは、行の出入りが新しい出来事とは限らないので数えない。
 */
export function describeBackgroundUpdate(
  previous: IncidentTimelineViewResponse,
  next: IncidentTimelineViewResponse,
): BackgroundUpdate {
  const known = new Set(previous.items.map(({ id }) => id))
  if (isPartial(previous) || isPartial(next)) {
    const changed = next.total_items !== previous.total_items
      || next.items.length !== previous.items.length
      || next.items.some(({ id }) => !known.has(id))
    return changed ? { kind: 'uncounted' } : { kind: 'none' }
  }
  const previousEnd = parseApiUtcInstantMs(previous.to_utc)
  const count = next.items.filter((item) => !known.has(item.id) && parseApiUtcInstantMs(item.timestamp_utc) > previousEnd).length
  return count > 0 ? { kind: 'count', count } : { kind: 'none' }
}

/** 知らせの文。知らせないときは null。 */
export function autoRefreshNoticeText(update: BackgroundUpdate): string | null {
  if (update.kind === 'count') return `新しい出来事が ${update.count} 件あります`
  if (update.kind === 'uncounted') return '新しい出来事があります'
  return null
}
