import type { TimelineHighlights } from '../../api/schemas'

/** 障害パターンの件数。判定していないときは理由の文字にする（手掛かりの区画とその要約で共有する）。 */
export type DetectedPatternCount = number | '未判定' | '未取得'

export type PatternSummaryOptions = {
  /** 表示中の結果がイベントを取得しているか。 */
  includesEvents: boolean
  /** 保存結果を表示中か。保存結果では、検知しなかったことを判定済みとは扱わない。 */
  showingSaved: boolean
}

type PatternHighlights = Pick<TimelineHighlights, 'detected_patterns' | 'detected_patterns_total' | 'omitted_patterns'>

export function summarizeDetectedPatterns(highlights: PatternHighlights, { includesEvents, showingSaved }: PatternSummaryOptions) {
  const total = Math.max(highlights.detected_patterns.length, highlights.detected_patterns_total)
  const omitted = highlights.omitted_patterns.length
  const evaluated = includesEvents && omitted === 0 && !showingSaved
  const count: DetectedPatternCount = total > 0 || evaluated ? total : includesEvents ? '未判定' : '未取得'
  return {
    total,
    count,
    evaluated,
    /** 保存結果に障害パターンの検知の記録が無い。 */
    noSavedRecord: showingSaved && includesEvents && total === 0 && omitted === 0,
  }
}

export type ClueSummaryText = {
  patterns: string
  /** 検知した障害パターンの名前。無ければ null。 */
  patternNames: string | null
  firstSignal: string | null
  topEntity: string | null
}

/**
 * 調査の見出しの直下に出す、手掛かりの 1 行の要約（Issue #544）。
 * 手掛かりの区画と同じ応答（期間全体の手掛かり）から作り、別の取得はしない。
 */
export function clueSummaryText(
  highlights: PatternHighlights & Pick<TimelineHighlights, 'first_signal' | 'top_entities'>,
  options: PatternSummaryOptions & {
    /** 取得できた種別があるか。無ければ最初の兆候が無くても「なし」と言わない（手掛かりの区画と同じ）。既定は真。 */
    hasCollectedSources?: boolean
  },
  format: (iso: string) => string,
): ClueSummaryText {
  const { count, total, noSavedRecord } = summarizeDetectedPatterns(highlights, options)
  const patterns = noSavedRecord ? '障害パターンの検知記録なし'
    : count === '未判定' ? '障害パターンは未判定'
      : count === '未取得' ? '障害パターンは未取得（イベントを選んでいません）'
        : count === 0 ? '障害パターンは検知していません'
          : `障害パターン ${count} 件`
  const titles = [...new Set(highlights.detected_patterns.map(({ title }) => title.trim()).filter(Boolean))]
  const rest = total - highlights.detected_patterns.length
  const patternNames = titles.length > 0 ? `${titles.join('・')}${rest > 0 ? ` ほか ${rest} 件` : ''}` : null
  const first = highlights.first_signal
  const top = highlights.top_entities[0]
  return {
    patterns,
    patternNames,
    firstSignal: first ? `最初の兆候 ${format(first.timestamp_utc)}`
      : first === null ? options.hasCollectedSources === false ? '最初の兆候は未判定' : '最初の兆候なし'
        : null,
    topEntity: top ? `影響の大きい対象 ${top.entity_name}（${top.item_count} 件）` : null,
  }
}
