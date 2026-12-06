/**
 * 条件の下書き（6.1）。条件の欄で変えたが、まだ読み込んでいない条件の差分を持つ。
 *
 * - 変えた項目だけを持つ。丸ごと写すと、下書きの間に拡大や起点を変えたとき、確定で古い期間・起点に戻してしまう。
 * - 期間は決めた方法のまま持つ。起点の前後は、確定するときの起点から計算する。
 */

import type { ZonedRangeParts } from '../../datetime/zonedRangeParts'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import {
  TIMELINE_ROLLING_PRESETS,
  TIMELINE_SOURCE_KINDS,
  type TimelineConditions,
  type TimelineRange,
  type TimelineSourceKind,
} from '../../routing/timelineHash'
import { formatTimelineEndpoints } from './formatTimelineRangeLabel'
import { formatPct, KIND_LABELS } from './timelineLabels'
import { anchorWindow, formatDurationMs, resolveTimelineRange } from './timelineModel'

/** 下書きの期間。プリセット・起点の前後・「この期間にする」の、決めた方法のまま持つ。 */
export type DraftRange =
  | { readonly kind: 'rolling'; readonly durationMs: number }
  | { readonly kind: 'anchorWindow'; readonly halfWidthMs: number }
  | { readonly kind: 'fixed'; readonly from: string; readonly to: string }

export type ConditionDraft = {
  readonly range?: DraftRange
  readonly vcenterId?: string
  /** 対象名と moid は一緒に変わる（名前を書き換えると moid を外す）。 */
  readonly target?: { readonly entity: string; readonly entityMoid: string | null }
  readonly sources?: readonly TimelineSourceKind[]
  readonly minScore?: number
  readonly cpuThresholdPct?: number
  readonly memoryThresholdPct?: number
}

export const EMPTY_CONDITION_DRAFT: ConditionDraft = {}

/** 下書きの期間を、起点（確定した条件の起点）を当てて条件の期間にする。起点が無い起点の前後は null。 */
export function resolveDraftRange(range: DraftRange, anchor: string | null): TimelineRange | null {
  switch (range.kind) {
    case 'rolling':
      return { mode: 'rolling', durationMs: range.durationMs }
    case 'fixed':
      return { mode: 'fixed', from: range.from, to: range.to }
    case 'anchorWindow': {
      if (anchor === null) return null
      const { from, to } = anchorWindow(anchor, range.halfWidthMs)
      return { mode: 'fixed', from, to }
    }
  }
}

const sameRange = (a: TimelineRange, b: TimelineRange) => JSON.stringify(a) === JSON.stringify(b)
const sameSources = (a: readonly TimelineSourceKind[], b: readonly TimelineSourceKind[]) =>
  a.length === b.length && a.every((kind) => b.includes(kind))

/**
 * 確定した条件と同じ値になった項目を除く。起点が無い起点の前後も除く（計算できないため）。
 * 確定した条件は拡大や起点で動くので、比べるたびに今の確定した条件で除き直す。
 */
export function normalizeConditionDraft(committed: TimelineConditions, draft: ConditionDraft): ConditionDraft {
  const out: { -readonly [K in keyof ConditionDraft]: ConditionDraft[K] } = {}
  if (draft.range) {
    const range = resolveDraftRange(draft.range, committed.anchor)
    if (range && !sameRange(range, committed.range)) out.range = draft.range
  }
  if (draft.vcenterId !== undefined && draft.vcenterId !== committed.vcenterId) out.vcenterId = draft.vcenterId
  if (draft.target && (draft.target.entity !== committed.entity || draft.target.entityMoid !== committed.entityMoid)) {
    out.target = draft.target
  }
  if (draft.sources && !sameSources(draft.sources, committed.sources)) out.sources = draft.sources
  if (draft.minScore !== undefined && draft.minScore !== committed.minScore) out.minScore = draft.minScore
  if (draft.cpuThresholdPct !== undefined && draft.cpuThresholdPct !== committed.cpuThresholdPct) {
    out.cpuThresholdPct = draft.cpuThresholdPct
  }
  if (draft.memoryThresholdPct !== undefined && draft.memoryThresholdPct !== committed.memoryThresholdPct) {
    out.memoryThresholdPct = draft.memoryThresholdPct
  }
  return out
}

export function isEmptyConditionDraft(draft: ConditionDraft): boolean {
  return Object.keys(draft).length === 0
}

/** 確定した条件に下書きを重ねる（条件の欄に出す値と、確定するときの条件）。 */
export function applyConditionDraft(committed: TimelineConditions, draft: ConditionDraft): TimelineConditions {
  const range = draft.range ? resolveDraftRange(draft.range, committed.anchor) ?? committed.range : committed.range
  const vcenterId = draft.vcenterId ?? committed.vcenterId
  const target = draft.target ?? { entity: committed.entity, entityMoid: committed.entityMoid }
  return {
    ...committed,
    range,
    vcenterId,
    entity: target.entity,
    // moid は vCenter が分かるときだけ使う（URL と同じ）。vCenter を替えたら外す。
    entityMoid: vcenterId === committed.vcenterId || draft.target ? target.entityMoid : null,
    sources: draft.sources ? TIMELINE_SOURCE_KINDS.filter((kind) => draft.sources!.includes(kind)) : committed.sources,
    minScore: draft.minScore ?? committed.minScore,
    cpuThresholdPct: draft.cpuThresholdPct ?? committed.cpuThresholdPct,
    memoryThresholdPct: draft.memoryThresholdPct ?? committed.memoryThresholdPct,
  }
}

export type DescribeContext = {
  readonly timeZone: string
  /** 「今年なら年を省く」と、直近 N 時間の端点の基準にする時刻。 */
  readonly nowMs: number
  /** vCenter の ID から表示名を引く。 */
  readonly vcenterName: (id: string) => string
  /**
   * 期間の入力欄で入力したが「この期間にする」を押していない値（設定のタイムゾーンの日付と時刻）。
   * あれば期間の行に出す（「この条件で読み込む」で一緒に読み込むため）。
   */
  readonly pendingRange?: ZonedRangeParts | null
}

function rollingLabel(durationMs: number): string {
  return TIMELINE_ROLLING_PRESETS.find((preset) => preset.durationMs === durationMs)?.label
    ?? `直近 ${formatDurationMs(durationMs)}`
}

function describeRange(range: TimelineRange, { timeZone, nowMs }: DescribeContext): string {
  if (range.mode === 'rolling') return rollingLabel(range.durationMs)
  return `固定期間 ${formatTimelineEndpoints(resolveTimelineRange(range, nowMs), timeZone, nowMs)}`
}

function describeDraftRange(range: DraftRange, anchor: string | null, context: DescribeContext): string {
  if (range.kind !== 'anchorWindow') return describeRange(resolveDraftRange(range, anchor)!, context)
  const width = formatDurationMs(range.halfWidthMs)
  const at = anchor ? `（読み込むときの起点 ${formatIsoInTimeZone(anchor, context.timeZone, { omitSeconds: true })} から計算）` : ''
  return `起点の前後 ${width}${at}`
}

function describeTarget(entity: string, entityMoid: string | null): string {
  if (!entity && !entityMoid) return '指定なし'
  if (!entityMoid) return entity
  return entity ? `${entity}（moid ${entityMoid}）` : `moid ${entityMoid}`
}

function describeSources(sources: readonly TimelineSourceKind[]): string {
  return sources.length === TIMELINE_SOURCE_KINDS.length
    ? 'すべて'
    : TIMELINE_SOURCE_KINDS.filter((kind) => sources.includes(kind)).map((kind) => KIND_LABELS[kind]).join('・')
}

/**
 * 下書きの中身を「期間: 固定期間 12/02 22:00 〜 06:00 → 直近 6 時間」のような文にする（1 項目 1 行）。
 * 確定した条件と同じ値の項目は出さない。
 */
export function describeConditionChanges(
  committed: TimelineConditions,
  rawDraft: ConditionDraft,
  context: DescribeContext,
): string[] {
  const draft = normalizeConditionDraft(committed, rawDraft)
  const next = applyConditionDraft(committed, draft)
  const lines: string[] = []
  const vcenterLabel = (id: string) => (id ? context.vcenterName(id) : 'すべて')
  if (context.pendingRange) {
    const { fromDate, fromTime, toDate, toTime } = context.pendingRange
    const at = (date: string, time: string) => [date, time].filter(Boolean).join(' ') || '未入力'
    lines.push(`期間: ${describeRange(committed.range, context)} → 入力中の期間（${at(fromDate, fromTime)} 〜 ${at(toDate, toTime)}）`)
  } else if (draft.range) {
    lines.push(`期間: ${describeRange(committed.range, context)} → ${describeDraftRange(draft.range, committed.anchor, context)}`)
  }
  if (next.vcenterId !== committed.vcenterId) {
    lines.push(`vCenter: ${vcenterLabel(committed.vcenterId)} → ${vcenterLabel(next.vcenterId)}`)
  }
  if (next.entity !== committed.entity || next.entityMoid !== committed.entityMoid) {
    lines.push(`対象: ${describeTarget(committed.entity, committed.entityMoid)} → ${describeTarget(next.entity, next.entityMoid)}`)
  }
  if (draft.sources) lines.push(`種別: ${describeSources(committed.sources)} → ${describeSources(next.sources)}`)
  if (draft.minScore !== undefined) lines.push(`最小スコア: ${committed.minScore} → ${next.minScore}`)
  if (draft.cpuThresholdPct !== undefined) {
    lines.push(`CPU 使用率のしきい値: ${formatPct(committed.cpuThresholdPct)} → ${formatPct(next.cpuThresholdPct)}`)
  }
  if (draft.memoryThresholdPct !== undefined) {
    lines.push(`メモリ使用率のしきい値: ${formatPct(committed.memoryThresholdPct)} → ${formatPct(next.memoryThresholdPct)}`)
  }
  return lines
}
