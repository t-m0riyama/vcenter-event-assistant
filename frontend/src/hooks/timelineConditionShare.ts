import { useSyncExternalStore } from 'react'
import { parseApiUtcInstantMs } from '../datetime/formatIsoInTimeZone'

/**
 * タイムラインで読み込んでいる（下書きではない）条件のうち、ほかのタブへ写せるもの（Issue #549）。
 * 期間は読み込んだときに決まった UTC の端点で持つ。直近 N 時間でも、タイムラインが表示している時間帯と同じにするため。
 */
export type SharedTimelineCondition = {
  readonly from: string
  readonly to: string
  /** 空文字は vCenter の指定なし（すべて）。 */
  readonly vcenterId: string
  /** 対象名（moid が無ければタイムラインでは部分一致）。空文字は指定なし。 */
  readonly entity: string
  readonly entityMoid: string | null
  /** 起点（UTC の ISO 8601）。 */
  readonly anchor: string | null
}

/**
 * - `none`: タイムラインをまだ読み込んでいない（ページを読み直した直後、読み込みの失敗を含む）。
 * - `saved`: 保存結果を表示中（現在のデータの条件ではないので写さない）。
 * - `loaded`: 読み込んだ結果を表示中。
 */
export type TimelineConditionShare =
  | { readonly status: 'none' }
  | { readonly status: 'saved' }
  | { readonly status: 'loaded'; readonly condition: SharedTimelineCondition }

const NONE: TimelineConditionShare = { status: 'none' }

// タイムラインのパネルが外れても（エラーの境界・タブの切り替え）読めるよう、パネルの外に 1 つだけ持つ。
let current: TimelineConditionShare = NONE
const listeners = new Set<() => void>()

/** タイムラインが読み込みの状態を書く。同じ値なら何もしない（読む側を描き直さない）。 */
export function publishTimelineConditionShare(next: TimelineConditionShare): void {
  if (JSON.stringify(next) === JSON.stringify(current)) return
  current = next
  for (const listener of listeners) listener()
}

/**
 * 未読み込みに戻す。前の利用者の条件を次の利用者に見せないよう、ログアウトと利用者の切り替えで
 * `AuthGate` が呼ぶ（チャットの保存の範囲を外すのと同じ時点）。
 */
export function clearTimelineConditionShare(): void {
  publishTimelineConditionShare(NONE)
}

/** 単体テストの間で状態を持ち越さないよう、未読み込みに戻す（`src/test/setup.ts` が毎回呼ぶ）。 */
export function resetTimelineConditionShareForTests(): void {
  current = NONE
  for (const listener of listeners) listener()
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

/** タイムラインの読み込み済みの条件を読む。 */
export function useTimelineConditionShare(): TimelineConditionShare {
  return useSyncExternalStore(subscribe, () => current, () => current)
}

function isoOrNull(value: string | null | undefined): string | null {
  if (!value) return null
  const ms = parseApiUtcInstantMs(value)
  return Number.isFinite(ms) ? new Date(ms).toISOString() : null
}

/** タイムラインの要求の本文（`IncidentTimelineViewRequest`）から、写せる条件を取り出す。 */
export function sharedConditionFromRequest(request: {
  readonly from: string
  readonly to: string
  readonly vcenter_id?: string | null
  readonly entity?: string | null
  readonly entity_moid?: string | null
  readonly anchor?: string | null
}): SharedTimelineCondition {
  const vcenterId = request.vcenter_id ?? ''
  return {
    from: isoOrNull(request.from) ?? request.from,
    to: isoOrNull(request.to) ?? request.to,
    vcenterId,
    entity: request.entity?.trim() ?? '',
    entityMoid: vcenterId ? request.entity_moid?.trim() || null : null,
    anchor: isoOrNull(request.anchor),
  }
}

/**
 * タイムラインの終わり（含まない）を、終わりを含む API（イベント・ログ）に渡す終わりにする（1ms 前）。
 * グラフも、終わりの分をこの値の分にする（境目ちょうどの 01:30:00.000 は 01:29 になる）。
 */
export function timelineEndInclusive(to: string): string {
  const ms = parseApiUtcInstantMs(to)
  return Number.isFinite(ms) ? new Date(ms - 1).toISOString() : to
}

/** 各タブが写した結果。`copied` と `notCopied` は項目の名前（「期間」「vCenter」「対象」「起点」）。 */
export type TimelineCopyResult = {
  readonly copied: readonly string[]
  /** タイムラインで指定していたが、写さなかった項目（理由を `notes` で言う項目は除く）。 */
  readonly notCopied: readonly string[]
  /** 必要なときだけ添える短い一言（句点なし）。外した絞り込み・写し方の違いなど。 */
  readonly notes?: readonly string[]
  /**
   * 写した結果が読み込みのあとで決まるとき（グラフで vCenter が替わり、指標を選び直すまで対象を保てるか分からない
   * など）の、決まった結果。ボタンは決まったら知らせを直す。写したあとで外した項目は、`notCopied` と理由の `notes` の
   * 両方で言う。
   */
  readonly settled?: Promise<TimelineCopyResult>
}

/** 知らせに出す対象の名前。長い名前で知らせが折り返さないよう、ログの絞り込みの要約と同じく 18 文字までにする。 */
export function timelineEntityLabel(condition: SharedTimelineCondition): string {
  const text = condition.entity || condition.entityMoid || ''
  return text.length > 18 ? `${text.slice(0, 17)}…` : text
}

/**
 * 対象の欄があるタブ（イベント・グラフ）の規則は「タイムラインと同じ条件にする」。タイムラインの対象を
 * そのタブで絞れないとき・タイムラインに対象が無いときは、対象の絞り込みを空にする。その一言を返す（空にする
 * 前も空なら、絞れないことだけ言う。対象が無く前も空なら何も言わない）。
 */
export function clearedTargetNote(
  condition: SharedTimelineCondition,
  { hadTarget, reason = 'このタブでは絞れない' }: { hadTarget: boolean; reason?: string },
): string | undefined {
  const label = timelineEntityLabel(condition)
  if (!label) return hadTarget ? 'タイムラインに対象がないため、対象の絞り込みを外しました' : undefined
  return hadTarget
    ? `タイムラインの対象（${label}）は${reason}ため、対象の絞り込みを外しました`
    : `タイムラインの対象（${label}）は${reason}ため写していません`
}

/**
 * 写した項目と写していない項目を 1 行で言う（`aria-live="polite"` で読み上げる）。
 * 例: 「写した: 期間・vCenter ／ 写していない: 対象・起点。」
 */
export function describeTimelineCopy({ copied, notCopied, notes = [] }: TimelineCopyResult): string {
  let text = `写した: ${copied.join('・')}`
  if (notCopied.length > 0) text += ` ／ 写していない: ${notCopied.join('・')}`
  return `${text}。${notes.map((note) => `${note}。`).join('')}`
}
