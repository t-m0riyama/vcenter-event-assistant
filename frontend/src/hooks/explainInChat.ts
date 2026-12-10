import { validateApiRange } from '../datetime/apiRangeLimit'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../datetime/formatIsoInTimeZone'
import { TIMELINE_ENTRY_HALF_WIDTH_MS } from '../routing/timelineHash'
import type { ChatHandoff } from './chatHandoff'

/**
 * 「この出来事を説明させる」（Issue #557）でチャットの期間にする、出来事の前後の幅。
 * 同じ行の「タイムライン」「前後 30 分のタイムライン」で開く幅（{@link TIMELINE_ENTRY_HALF_WIDTH_MS}）に合わせる。
 */
export const EXPLAIN_HALF_WIDTH_MS = TIMELINE_ENTRY_HALF_WIDTH_MS

/**
 * 説明を求める出来事。画面にすでに出ている種類・種別・対象の名前・時刻だけを持つ
 * （メッセージ・運用メモ・インシデントの件名やメモなどの自由記述は入れない）。
 */
export type ExplainSubject = {
  /** 出来事の種類（「イベント」「アラート」「障害パターン」など）。 */
  readonly kind: string
  /** 種別（イベント種別・ルール名・パターン名など）。 */
  readonly typeName: string
  readonly entityName?: string | null
  /** 出来事の時刻（まとめた行・パターンでは始まり）。`Z` が無ければ UTC として読む。 */
  readonly at: string
  /** まとめた行・パターンの終わり。 */
  readonly endAt?: string | null
  readonly vcenterId?: string | null
}

function endMsOf(subject: ExplainSubject, startMs: number): number {
  const end = subject.endAt ? parseApiUtcInstantMs(subject.endAt) : NaN
  return Number.isFinite(end) && end > startMs ? end : startMs
}

/** 質問の下書き。時刻は設定のタイムゾーンで書き、タイムゾーンの名前を添える。 */
export function explainDraft(subject: ExplainSubject, timeZone: string): string {
  const startMs = parseApiUtcInstantMs(subject.at)
  const endMs = endMsOf(subject, startMs)
  const start = formatIsoInTimeZone(subject.at, timeZone)
  const time = endMs > startMs ? `${start} ～ ${formatIsoInTimeZone(new Date(endMs).toISOString(), timeZone)}` : start
  const entity = subject.entityName?.trim()
  const minutes = EXPLAIN_HALF_WIDTH_MS / 60_000
  return [
    '次の出来事について、何が起きたのか、考えられる原因、次に確かめることを説明してください。',
    `- 種類: ${subject.kind}`,
    `- 種別: ${subject.typeName}`,
    ...(entity ? [`- 対象: ${entity}`] : []),
    `- 時刻: ${time}（${timeZone}）`,
    `チャットの期間は、この時刻の前後 ${minutes} 分にしています。`,
  ].join('\n')
}

/**
 * チャットに渡す条件（出来事の前後の期間・vCenter・質問の下書き）。送信はチャットの利用者が行う。
 * 時刻が読めないとき、チャットが受け付けない期間（90 日超など）になるときは null（操作を出さない）。
 */
export function buildExplainHandoff(subject: ExplainSubject, timeZone: string): ChatHandoff | null {
  if (!subject.at?.trim()) return null
  const startMs = parseApiUtcInstantMs(subject.at)
  if (!Number.isFinite(startMs)) return null
  const endMs = endMsOf(subject, startMs)
  const range = {
    from: new Date(startMs - EXPLAIN_HALF_WIDTH_MS).toISOString(),
    to: new Date(endMs + EXPLAIN_HALF_WIDTH_MS).toISOString(),
  }
  if (validateApiRange(range)) return null
  return {
    ...range,
    vcenterId: subject.vcenterId || null,
    narrowedBy: [],
    fromSavedSnapshot: false,
    origin: 'explain',
    draft: explainDraft(subject, timeZone),
  }
}
