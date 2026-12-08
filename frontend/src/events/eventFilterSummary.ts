import {
  EVENT_TEXT_FILTER_SUMMARY_CLIP,
  EVENT_TEXT_FILTER_SUMMARY_MAX,
} from './constants'

function clipForFilterSummary(s: string, max: number): string {
  const t = s.trim()
  if (!t) return ''
  return t.length <= max ? t : `${t.slice(0, max - 1)}…`
}

/** 閉じた絞り込みの欄に出す、期間・種別・対象・重大度・メッセージ・コメントの 1 行の要約。 */
export function summarizeEventTextFilters(filters: {
  readonly eventType: string
  readonly entity: string
  readonly severity: string
  readonly message: string
  readonly comment: string
  /** 表示期間の入力（壁時計の `YYYY-MM-DDTHH:mm`）。閉じた欄でも期間が分かるようにする。 */
  readonly rangeFrom?: string
  readonly rangeTo?: string
}): string {
  const pairs: Array<{ label: string; value: string }> = [
    { label: '種別', value: filters.eventType },
    { label: '対象', value: filters.entity },
    { label: '重大度', value: filters.severity },
    { label: 'メッセージ', value: filters.message },
    { label: 'コメント', value: filters.comment },
  ]
  const active = pairs.filter((p) => p.value.trim())
  const wall = (value: string | undefined) => (value ?? '').trim().replace('T', ' ') || '指定なし'
  const hasRange = Boolean((filters.rangeFrom ?? '').trim() || (filters.rangeTo ?? '').trim())
  if (active.length === 0 && !hasRange) return '条件なし'
  // 期間は切り詰めない（端が欠けると、どの時間帯かが分からなくなる）。
  const range = hasRange ? `期間「${wall(filters.rangeFrom)} ～ ${wall(filters.rangeTo)}」` : ''
  let out = active
    .map((p) => `${p.label}「${clipForFilterSummary(p.value, EVENT_TEXT_FILTER_SUMMARY_CLIP)}」`)
    .join(' · ')
  if (out.length > EVENT_TEXT_FILTER_SUMMARY_MAX) {
    out = `${out.slice(0, EVENT_TEXT_FILTER_SUMMARY_MAX - 1)}…`
  }
  return [range, out].filter(Boolean).join(' · ')
}
