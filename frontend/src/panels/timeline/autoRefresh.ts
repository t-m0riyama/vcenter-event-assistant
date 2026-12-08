import type { IncidentTimelineViewResponse } from '../../api/schemas'
import { parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'

type IncidentTimelineViewItem = IncidentTimelineViewResponse['items'][number]

/**
 * 自動の読み直しで裏に読んだ結果と、表示中の結果の違い（Issue #547）。
 *
 * - `count`: 新しい出来事の件数。
 * - `uncounted`: 新しい出来事はあるが、件数を数えられない（どちらかの一覧が一部だけなど）。
 * - `none`: 新しい出来事が無い（窓がずれて古い行が外れただけを含む）。
 */
export type BackgroundUpdate =
  | { readonly kind: 'none' }
  | { readonly kind: 'count'; readonly count: number }
  | { readonly kind: 'uncounted' }

const isPartial = (view: IncidentTimelineViewResponse) => view.truncated || view.config_change_items_truncated

const endMs = (item: IncidentTimelineViewItem) => parseApiUtcInstantMs(item.end_utc ?? item.timestamp_utc)

/** まとめる単位（サーバーの merge_key に近いもの）。窓がずれて先頭が替わった行を見分けるのに使う。 */
const groupKey = (item: IncidentTimelineViewItem) =>
  // 同じ名前の対象が同じ vCenter に 2 つあっても取り違えないよう、moid も入れる（サーバーも moid でまとめる）。
  JSON.stringify([
    item.kind,
    item.title,
    // メトリクスの区間のレベルは窓の中のピークから決まるので、古いピークが窓から外れるだけで変わる。
    // 同じ系列（指標としきい値は title、対象は moid）の続きを見分けるのに、レベルは使わない。
    item.kind === 'metric' ? null : item.level,
    item.ref.entity_moid ?? null,
    item.entity_name ?? null,
    item.vcenter_id ?? null,
  ])

/**
 * 表示中の結果 `previous` に対して、裏に読んだ `next` に新しい出来事があるか、何件かを調べる。
 *
 * 「変わったか」は重なる期間（両方の窓に入る時間帯）で比べ、窓がずれて古い行が外れただけは変わったとしない。
 * - 前の一覧に無い ID の行は新しい出来事とする（前の終わりより後に始まる行のほか、発生は前の終わりより前でも
 *   後から収集された行を含む。イベントの収集は 120 秒ごと、メトリクスは 300 秒ごとなので遅れて届く）。
 *   ただし、前の一覧の同じまとまりの行が新しい窓の始まりより前に始まり、その行の区間の中で始まる行は、
 *   先頭が窓から外れて ID が替わっただけ（まとめた行・メトリクスの区間）なので数えない。その行の終わりが
 *   前の行の終わりより進んでいれば続きが増えているが、増分が分からないので件数なしにする。
 * - 前の一覧と同じ ID の行は、`count` の増分を数える（`end_utc` だけ進んだときは件数なし）。
 *   `count` が減ったときは、まとめた行が遅れて届いた行で割れているので、件数なしにする。
 *
 * 件数は「新しい ID の行の数＋同じ ID の行の count の増分」。どちらかの一覧が一部だけ（優先順で残した行）のときは、
 * 前の一覧に無い ID の行が単に前は選ばれなかっただけのことがあるので、前の終わりより後に始まる行と同じ ID の行の
 * 増分だけで判定し、件数は付けない。
 */
export function describeBackgroundUpdate(
  previous: IncidentTimelineViewResponse,
  next: IncidentTimelineViewResponse,
): BackgroundUpdate {
  const partial = isPartial(previous) || isPartial(next)
  const previousEnd = parseApiUtcInstantMs(previous.to_utc)
  const nextStart = parseApiUtcInstantMs(next.from_utc)
  const byId = new Map(previous.items.map((item) => [item.id, item]))
  const clipped = new Map<string, IncidentTimelineViewItem[]>()
  for (const item of previous.items) {
    if (parseApiUtcInstantMs(item.timestamp_utc) >= nextStart) continue
    const key = groupKey(item)
    clipped.set(key, [...(clipped.get(key) ?? []), item])
  }
  let changed = false
  let countable = !partial
  let count = 0
  for (const item of next.items) {
    const known = byId.get(item.id)
    if (known) {
      const delta = item.count - known.count
      if (delta > 0) {
        changed = true
        count += delta
      } else if (delta < 0) {
        // 同じ先頭のまま件数が減るのは、遅れて届いた行がまとまりのあいだに入り、後ろが別の行に割れたとき
        // （サーバーは隣り合う行だけをまとめる）。割れた後ろの行は前から見えていた出来事なので、件数は出さない。
        countable = false
      } else if (endMs(item) > endMs(known)) {
        changed = true
        countable = false
      }
      continue
    }
    const start = parseApiUtcInstantMs(item.timestamp_utc)
    const head = (clipped.get(groupKey(item)) ?? []).find((old) => endMs(old) >= start)
    if (head) {
      if (endMs(item) > endMs(head)) {
        changed = true
        countable = false
      }
      continue
    }
    if (partial && start <= previousEnd) continue
    changed = true
    count += 1
  }
  if (!changed) return { kind: 'none' }
  return countable && count > 0 ? { kind: 'count', count } : { kind: 'uncounted' }
}

/** 知らせの文。知らせないときは null。 */
export function autoRefreshNoticeText(update: BackgroundUpdate): string | null {
  if (update.kind === 'count') return `新しい出来事が ${update.count} 件あります`
  if (update.kind === 'uncounted') return '新しい出来事があります'
  return null
}
