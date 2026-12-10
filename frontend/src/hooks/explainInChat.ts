import { validateApiRange } from '../datetime/apiRangeLimit'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../datetime/formatIsoInTimeZone'
import { TIMELINE_ENTRY_HALF_WIDTH_MS } from '../routing/timelineHash'
import type { ChatHandoff } from './chatHandoff'

/**
 * 「この出来事を説明させる」（Issue #557）でチャットの期間にする、出来事の前後の幅。
 * 同じ行の「タイムライン」「前後 30 分のタイムライン」で開く幅（{@link TIMELINE_ENTRY_HALF_WIDTH_MS}）に合わせる。
 */
export const EXPLAIN_HALF_WIDTH_MS = TIMELINE_ENTRY_HALF_WIDTH_MS
const EXPLAIN_HALF_WIDTH_MINUTES = EXPLAIN_HALF_WIDTH_MS / 60_000

/**
 * 説明を求める出来事。画面にすでに出ている種類・種別・対象の名前・時刻だけを持つ
 * （メッセージ・運用メモ・インシデントの件名やメモなどの自由記述は入れない）。
 */
export type ExplainSubject = {
  /** 出来事の種類（「イベント」「アラート」「障害パターン」など）。 */
  readonly kind: string
  /** 種別（イベント種別・ルール名・パターン名など）。 */
  readonly typeName: string
  /** 対象の名前。名前が無いときは渡さない（moid は下書きに入れない）。 */
  readonly entityName?: string | null
  /** 出来事の時刻（まとめた行・パターンでは始まり）。`Z` が無ければ UTC として読む。 */
  readonly at: string
  /** まとめた行・パターンの終わり。 */
  readonly endAt?: string | null
  readonly vcenterId?: string | null
  /** 保存結果（スナップショット）の表示中か。チャットは現在のデータで集計するので、注記で伝える。 */
  readonly fromSavedSnapshot?: boolean
}

/** 期間と、範囲の出来事（終わりが始まりより後）かどうか。 */
export type ExplainRange = { from: string; to: string; spanned: boolean }

/**
 * 改行・タブ・制御文字・行の区切りを含む空白の並びを空白 1 つにし、前後を落とす。
 * 名前に改行を入れて、下書きの行（「- 種別:」など）を増やせないようにする。
 */
export function normalizeExplainText(text: string | null | undefined): string {
  // eslint-disable-next-line no-control-regex -- 制御文字をまとめるのが目的
  return (text ?? '').replace(/[\s\u0000-\u001f\u007f-\u009f]+/g, ' ').trim()
}

function startAndEndMs(subject: ExplainSubject): { startMs: number; endMs: number } | null {
  if (!subject.at?.trim()) return null
  const startMs = parseApiUtcInstantMs(subject.at)
  if (!Number.isFinite(startMs)) return null
  const end = subject.endAt ? parseApiUtcInstantMs(subject.endAt) : NaN
  return { startMs, endMs: Number.isFinite(end) && end > startMs ? end : startMs }
}

/**
 * チャットの期間（出来事の前後 30 分。範囲なら始まりの 30 分前から終わりの 30 分後まで）。
 * 描画では、操作を出すかどうかの判定にだけ使う。時刻が読めない・チャットが受け付けない期間（90 日超など）は null。
 */
export function explainRange(subject: ExplainSubject): ExplainRange | null {
  const times = startAndEndMs(subject)
  if (!times) return null
  const range = {
    from: new Date(times.startMs - EXPLAIN_HALF_WIDTH_MS).toISOString(),
    to: new Date(times.endMs + EXPLAIN_HALF_WIDTH_MS).toISOString(),
  }
  if (validateApiRange(range)) return null
  return { ...range, spanned: times.endMs > times.startMs }
}

function timeText(subject: ExplainSubject, timeZone: string): string {
  const times = startAndEndMs(subject)
  const start = formatIsoInTimeZone(subject.at, timeZone)
  if (!times || times.endMs <= times.startMs) return start
  return `${start} ～ ${formatIsoInTimeZone(new Date(times.endMs).toISOString(), timeZone)}`
}

/** 範囲の出来事かどうかに合わせた、チャットの期間の言い方。 */
export function explainPeriodText(spanned: boolean): string {
  const m = EXPLAIN_HALF_WIDTH_MINUTES
  return spanned ? `始まりの ${m} 分前から終わりの ${m} 分後まで` : `前後 ${m} 分`
}

/** 質問の下書き。時刻は設定のタイムゾーンで書き、タイムゾーンの名前を添える。 */
export function explainDraft(subject: ExplainSubject, timeZone: string): string {
  const entity = normalizeExplainText(subject.entityName)
  const times = startAndEndMs(subject)
  const spanned = times !== null && times.endMs > times.startMs
  return [
    '次の出来事について、何が起きたのか、考えられる原因、次に確かめることを説明してください。',
    `- 種類: ${normalizeExplainText(subject.kind)}`,
    `- 種別: ${normalizeExplainText(subject.typeName)}`,
    ...(entity ? [`- 対象: ${entity}`] : []),
    `- 時刻: ${timeText(subject, timeZone)}（${timeZone}）`,
    `チャットの期間は、この時刻の${explainPeriodText(spanned)}にしています。`,
  ].join('\n')
}

/** 操作の読み上げ用の名前（どの出来事の操作か分かるよう、種別・対象・時刻を入れる）。 */
export function explainAriaLabel(subject: ExplainSubject, timeZone: string): string {
  const head = [normalizeExplainText(subject.typeName), normalizeExplainText(subject.entityName)].filter(Boolean).join('・')
  return `${head}（${timeText(subject, timeZone)}）をチャットで説明させる`
}

/**
 * チャットに渡す条件（出来事の前後の期間・vCenter・質問の下書き）。押したときに組み立てる。送信はチャットの利用者が行う。
 * 時刻が読めないとき、チャットが受け付けない期間（90 日超など）になるときは null。
 */
export function buildExplainHandoff(subject: ExplainSubject, timeZone: string): ChatHandoff | null {
  const range = explainRange(subject)
  if (!range) return null
  const entityName = normalizeExplainText(subject.entityName)
  return {
    from: range.from,
    to: range.to,
    vcenterId: subject.vcenterId || null,
    narrowedBy: [],
    fromSavedSnapshot: subject.fromSavedSnapshot === true,
    origin: 'explain',
    draft: explainDraft(subject, timeZone),
    explainSpanned: range.spanned,
    // 下書きに入れた名前と同じ文字列を、匿名化に登録する
    ...(entityName ? { entityName } : {}),
  }
}
