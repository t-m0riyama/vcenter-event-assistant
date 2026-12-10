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
 * 説明を求める出来事。下書きに入れてよいのは、種類（コードの定数）・種別（イベント種別・ログの種類・指標のキー・
 * 組み込みのパターン名など、型の列挙やコードの定数から引いた文）・時刻と、匿名化に登録する対象の名前だけ。
 * サーバーが名前や自由記述を混ぜて作る文（行の見出し・メッセージ・運用メモ・ルール名・インシデントの件名など）は入れない。
 * 対象の名前を入れられないとき（登録の上限・サーバーが断る名前）に、ほかの欄から名前が漏れないようにするため。
 */
export type ExplainSubject = {
  /** 出来事の種類（「イベント」「アラート」「障害パターン」など）。 */
  readonly kind: string
  /** 種別（イベント種別・ログの種類・指標のキー・パターン名など）。無ければ種別の行を省く。 */
  readonly typeName: string | null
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
 * 改行・タブ・制御文字・行の区切りの並びを空白 1 つにし、前後を落とす。
 * 名前に改行を入れて、下書きの行（「- 種別:」など）を増やせないようにする。
 * 全角空白や空白の連続は残す（集計の原文と同じ綴りにして、匿名化で同じトークンにする）。
 */
export function normalizeExplainText(text: string | null | undefined): string {
  // eslint-disable-next-line no-control-regex -- 制御文字をまとめるのが目的
  return (text ?? '').replace(/[\u0000-\u001f\u007f-\u009f\u2028\u2029]+/g, ' ').trim()
}

/** サーバー（チャットの要求の anonymize_entity_names）が受け付ける名前の長さと、断るトークンの形。 */
const ANONYMIZE_NAME_MIN_CHARS = 2
const ANONYMIZE_NAME_MAX_CHARS = 1024
// サーバーの `__LM_[A-Z]+_\d+__`。Python の `\d` は Unicode の数字にも当たるので `\p{Nd}` にする
const LLM_TOKEN_RE = /__LM_[A-Z]+_\p{Nd}+__/u
// 対になっていないサロゲート（JSON で送ると壊れた文字になり、サーバーが断る）
const LONE_SURROGATE_RE = /\p{Surrogate}/u

/**
 * 匿名化に登録できる名前か（正規化した後の値で判定する）。2 文字未満は置換されず、トークンの形は
 * 応答を元に戻す置換が連鎖するので、サーバーが 422 で断る。断られる名前は下書きに入れない。
 * 長さはサーバー（Python の `len`）と同じくコードポイントで数える（補助面の 1 文字は UTF-16 では 2 単位）。
 */
export function isAnonymizableEntityName(name: string): boolean {
  if (LONE_SURROGATE_RE.test(name)) return false
  const chars = [...name].length
  return chars >= ANONYMIZE_NAME_MIN_CHARS && chars <= ANONYMIZE_NAME_MAX_CHARS && !LLM_TOKEN_RE.test(name)
}

/** 下書きに入れる対象の名前。名前が無いとき、匿名化に登録できないときは空。 */
function draftEntityName(subject: ExplainSubject): string {
  const name = normalizeExplainText(subject.entityName)
  return name && isAnonymizableEntityName(name) ? name : ''
}

/**
 * 匿名化の登録に名前を足す。上限なら、まだ使われていない名前（下書きにも、送る範囲の会話にも無い。古い順）を外す。
 * どれもまだ使われていれば足さない（`added: false`。呼び出し側は対象の行を下書きに入れない）。
 */
export function registerAnonymizeEntityName(
  names: readonly string[],
  name: string,
  isInUse: (name: string) => boolean,
  max: number,
): { names: string[]; added: boolean } {
  if (names.includes(name)) return { names: [...names], added: true }
  if (names.length < max) return { names: [...names, name], added: true }
  const dropIndex = names.findIndex((n) => !isInUse(n))
  if (dropIndex === -1) return { names: [...names], added: false }
  return { names: [...names.slice(0, dropIndex), ...names.slice(dropIndex + 1), name], added: true }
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
  const entity = draftEntityName(subject)
  const typeName = normalizeExplainText(subject.typeName)
  const times = startAndEndMs(subject)
  const spanned = times !== null && times.endMs > times.startMs
  return [
    '次の出来事について、何が起きたのか、考えられる原因、次に確かめることを説明してください。',
    `- 種類: ${normalizeExplainText(subject.kind)}`,
    ...(typeName ? [`- 種別: ${typeName}`] : []),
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
  const entityName = draftEntityName(subject)
  return {
    from: range.from,
    to: range.to,
    vcenterId: subject.vcenterId || null,
    narrowedBy: [],
    fromSavedSnapshot: subject.fromSavedSnapshot === true,
    origin: 'explain',
    draft: explainDraft(subject, timeZone),
    explainSpanned: range.spanned,
    // 下書きに入れた名前と同じ文字列を、匿名化に登録する。登録の上限で足せないときは、対象の行の無い下書きを使う
    ...(entityName ? { entityName, draftWithoutEntity: explainDraft({ ...subject, entityName: null }, timeZone) } : {}),
  }
}
