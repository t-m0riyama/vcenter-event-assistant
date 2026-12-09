import type { TimelineDetectedPatternRow, TimelineHighlights } from '../../api/schemas'

/** 障害パターンの件数。判定していないときは理由の文字にする（手掛かりの区画とその要約で共有する）。 */
export type DetectedPatternCount = number | '未判定' | '未取得'

export type PatternSummaryOptions = {
  /** 表示中の結果がイベントを取得しているか。 */
  includesEvents: boolean
  /** 保存結果を表示中か。保存結果では、検知しなかったことを判定済みとは扱わない。 */
  showingSaved: boolean
}

type PatternHighlights = Pick<TimelineHighlights, 'detected_patterns' | 'detected_patterns_total' | 'omitted_patterns'>
  & Partial<Pick<TimelineHighlights, 'detected_pattern_rows' | 'detected_pattern_rows_total'>>

/**
 * パターンのカードに出す行と、その合計（Issue #573）。まとまりは 1 行と数える。
 * 行の項目が無い・null（保存済みの古い結果、イベントを取得していない）ときは、今の検知を 1 件ずつの行にする。
 */
export function detectedPatternRows(highlights: PatternHighlights): { rows: TimelineDetectedPatternRow[]; total: number } {
  const rows = highlights.detected_pattern_rows
  if (rows == null) {
    return {
      rows: highlights.detected_patterns.map((detection) => ({ kind: 'detection' as const, detection })),
      total: Math.max(highlights.detected_patterns.length, highlights.detected_patterns_total),
    }
  }
  return { rows, total: Math.max(rows.length, highlights.detected_pattern_rows_total ?? 0) }
}

type GroupScopeSource = {
  host_count: number
  scope: { kind: string; device_id?: string | null; name?: string | null; moid?: string | null }
}

/** まとまりの共通の対象と台数（Issue #573）。カード・時刻の順の一覧・手掛かりの説明で同じ書き方にする。 */
export function patternGroupScopeLabel({ scope, host_count }: GroupScopeSource): string {
  const target = scope.kind === 'device'
    ? `デバイス ${scope.device_id ?? '不明'}`
    : `クラスタ ${scope.name || scope.moid || '不明'}`
  return `${target} のホスト ${host_count} 台`
}

export function summarizeDetectedPatterns(highlights: PatternHighlights, { includesEvents, showingSaved }: PatternSummaryOptions) {
  const { total } = detectedPatternRows(highlights)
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
  const { rows } = detectedPatternRows(highlights)
  const titles = [...new Set(rows.map((row) => (row.kind === 'group' ? row.group : row.detection).title.trim()).filter(Boolean))]
  const rest = total - rows.length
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
