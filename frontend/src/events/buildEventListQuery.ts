import { severityFilterValue } from './severityLabels'

/**
 * UI のフィルタ入力（`GET /api/events` と共通）。
 */
export type EventListFilterFields = {
  readonly vcenterId?: string
  readonly minScore: string
  readonly filterEventType: string
  readonly filterSeverity: string
  readonly filterMessage: string
  readonly filterComment: string
  /** 対象名（`entity_name`）の部分一致（Issue #543）。 */
  readonly filterEntity: string
  /**
   * 対象の moid の完全一致（Issue #553。主な対象と関連する対象）。vCenter を 1 つ選んでいるときだけ送る
   * （moid は vCenter の中でしか一意でない）。送ると、サーバーは期間の終わりを含まない（`[from, to)`）。
   */
  readonly filterEntityMoid?: string
  /**
   * moid と一緒に送る対象名（`entity`）。moid の無い古いイベントを名前の完全一致で拾う（タイムラインと同じ。
   * 「タイムラインの条件を使う」で写す）。moid を送らないときは送らない。部分一致の `filterEntity` とは別。
   */
  readonly filterEntityMoidName?: string
}

export type EventListUtcRange = {
  readonly from?: string
  readonly to?: string
}

/**
 * `limit` / `offset` に加え、スコア・テキスト絞り込みと UTC の `from` / `to` を付与する。
 */
export function buildEventListSearchParams(args: {
  readonly limit: number
  readonly offset: number
  readonly filters: EventListFilterFields
  readonly range: EventListUtcRange
}): URLSearchParams {
  const q = new URLSearchParams({
    limit: String(args.limit),
    offset: String(args.offset),
  })
  const { minScore, filterEventType, filterSeverity, filterMessage, filterComment, filterEntity } =
    args.filters
  if (args.filters.vcenterId) q.set('vcenter_id', args.filters.vcenterId)
  const moid = args.filters.filterEntityMoid?.trim()
  if (args.filters.vcenterId && moid) {
    q.set('entity_moid', moid)
    const name = args.filters.filterEntityMoidName?.trim()
    if (name) q.set('entity', name)
  }
  if (minScore) q.set('min_score', minScore)
  const et = filterEventType.trim()
  if (et) q.set('event_type_contains', et)
  // 表示の語（警告など）で入力されたら英語の値に直す。CSV の全件取得もこの関数を通る。
  const sv = severityFilterValue(filterSeverity)
  if (sv) q.set('severity_contains', sv)
  const msg = filterMessage.trim()
  if (msg) q.set('message_contains', msg)
  const cm = filterComment.trim()
  if (cm) q.set('comment_contains', cm)
  const en = filterEntity.trim()
  if (en) q.set('entity_contains', en)
  if (args.range.from) q.set('from', args.range.from)
  if (args.range.to) q.set('to', args.range.to)
  return q
}
