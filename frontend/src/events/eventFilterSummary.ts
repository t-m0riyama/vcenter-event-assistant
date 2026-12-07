import {
  EVENT_TEXT_FILTER_SUMMARY_CLIP,
  EVENT_TEXT_FILTER_SUMMARY_MAX,
} from './constants'

function clipForFilterSummary(s: string, max: number): string {
  const t = s.trim()
  if (!t) return ''
  return t.length <= max ? t : `${t.slice(0, max - 1)}…`
}

/** 閉じた絞り込みの欄に出す、種別・対象・重大度・メッセージ・コメントの 1 行の要約。 */
export function summarizeEventTextFilters(filters: {
  readonly eventType: string
  readonly entity: string
  readonly severity: string
  readonly message: string
  readonly comment: string
}): string {
  const pairs: Array<{ label: string; value: string }> = [
    { label: '種別', value: filters.eventType },
    { label: '対象', value: filters.entity },
    { label: '重大度', value: filters.severity },
    { label: 'メッセージ', value: filters.message },
    { label: 'コメント', value: filters.comment },
  ]
  const active = pairs.filter((p) => p.value.trim())
  if (active.length === 0) return '条件なし'
  let out = active
    .map((p) => `${p.label}「${clipForFilterSummary(p.value, EVENT_TEXT_FILTER_SUMMARY_CLIP)}」`)
    .join(' · ')
  if (out.length > EVENT_TEXT_FILTER_SUMMARY_MAX) {
    out = `${out.slice(0, EVENT_TEXT_FILTER_SUMMARY_MAX - 1)}…`
  }
  return out
}
