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

// 取り込みを省いた種類（omitted_sources）があるときも、窓が進んで上限を下回ると省いていた行が戻るので、一部だけとして扱う。
const isPartial = (view: IncidentTimelineViewResponse) =>
  view.truncated || view.config_change_items_truncated || view.omitted_sources.length > 0

const endMs = (item: IncidentTimelineViewItem) => parseApiUtcInstantMs(item.end_utc ?? item.timestamp_utc)

/** まとめる単位（サーバーの merge_key に近いもの）。窓がずれて先頭が替わった行を見分けるのに使う。 */
const groupKey = (item: IncidentTimelineViewItem) =>
  // ログの行は、表記と種類が title に入っている。対象名と moid はホストの対応を付けると変わるので使わない（Issue #569）。
  // ほかの行は、同じ名前の対象が同じ vCenter に 2 つあっても取り違えないよう、moid も入れる（サーバーも moid でまとめる）。
  JSON.stringify([
    item.kind,
    item.title,
    // メトリクスの区間のレベルは窓の中のピークから決まるので、古いピークが窓から外れるだけで変わる。
    // 同じ系列（指標としきい値は title、対象は moid）の続きを見分けるのに、レベルは使わない。
    item.kind === 'metric' ? null : item.level,
    item.kind === 'log' ? null : item.ref.entity_moid ?? null,
    item.kind === 'log' ? null : item.entity_name ?? null,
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
 * - 前の一覧と同じ ID の行は、`count` が増えていれば新しい出来事がある（`end_utc` だけ進んだときは件数なし）。
 *
 * 件数は「新しい窓に入る出来事の総数（各行の `count` の合計）の差」。行ごとの差で数えると、遅れて届いた行で
 * まとめた行が割れたり、離れていた行がつながったりしたときに数え違える。新しい窓の始まりをまたぐ前の行が
 * あるときは、外れた分が分からないので件数を付けない。どちらかの一覧が一部だけ（優先順で残した行、取り込みを
 * 省いた種類がある）のときは、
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
  for (const item of next.items) {
    const known = byId.get(item.id)
    if (known) {
      if (item.count > known.count) {
        changed = true
      } else if (item.count === known.count && endMs(item) > endMs(known)) {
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
  }
  if (!changed) return { kind: 'none' }
  if (!countable) return { kind: 'uncounted' }
  // 件数は、行ごとの差ではなく、出来事の総数（各行の count の合計）の差で出す。遅れて届いた行で、まとめた行が
  // 割れたり、離れていた行が 1 つにつながったりしても、総数の差は届いた件数と一致する。
  // 新しい窓の始まりをまたぐ前の行は、窓から外れた分が分からないので、件数を付けない。
  let previousTotal = 0
  for (const item of previous.items) {
    if (endMs(item) < nextStart) continue
    if (parseApiUtcInstantMs(item.timestamp_utc) < nextStart) return { kind: 'uncounted' }
    previousTotal += item.count
  }
  const count = next.items.reduce((sum, item) => sum + item.count, 0) - previousTotal
  return count > 0 ? { kind: 'count', count } : { kind: 'uncounted' }
}

/** 知らせの文。知らせないときは null。 */
export function autoRefreshNoticeText(update: BackgroundUpdate): string | null {
  if (update.kind === 'count') return `新しい出来事が ${update.count} 件あります`
  if (update.kind === 'uncounted') return '新しい出来事があります'
  return null
}
