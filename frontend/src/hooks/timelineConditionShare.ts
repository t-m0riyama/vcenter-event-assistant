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

/** 各タブが写した結果。`copied` と `skipped` は項目の名前（「期間」「vCenter」「対象」「起点」）。 */
export type TimelineCopyResult = {
  readonly copied: readonly string[]
  /** タイムラインで指定していたが、そのタブでは使えないため写さなかった項目。 */
  readonly skipped: readonly string[]
  /** 写したことで変わったほかの条件など、添える一言。 */
  readonly extra?: string
}

/** 写した項目と写していない項目を 1 行で言う（`aria-live="polite"` で読み上げる）。 */
export function describeTimelineCopy({ copied, skipped, extra }: TimelineCopyResult): string {
  let text = `タイムラインの条件を写しました（${copied.join('・')}）。`
  if (skipped.length > 0) text += `${skipped.join('・')}はこのタブでは使えないため写していません。`
  if (extra) text += extra
  return text
}
