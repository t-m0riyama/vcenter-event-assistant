import type { IncidentTimelineViewResponse } from '../../api/schemas'
import type { TimelineSourceKind } from '../../routing/timelineHash'
import { UNJUDGED_SUMMARY } from './baselineSummary'
import { logScopeNote, type LogsNotCollectedReason } from './logScopeNotes'
import { KIND_LABELS } from './timelineLabels'

const ALL_SOURCES: readonly TimelineSourceKind[] = ['event', 'alert', 'metric', 'log']

/**
 * 症状の案内の「手掛かりが 0 件」（Issue #554 の PR2）。0 件でなければ null。
 *
 * 0 件は、期間全体の自動で見つけた手掛かり（`/view` の応答の highlights）がどれも 0 件のこと。数える欄は次のとおり。
 *
 * | 手掛かり | 応答の欄 |
 * |---|---|
 * | 障害パターン | `detected_patterns`・`detected_patterns_total`・`detected_pattern_rows_total` |
 * | 構成変更 | `config_changes`・`config_changes_total` |
 * | 初出のイベントの種類 | `new_event_types` |
 * | 初出のログの型 | `new_log_patterns`・`new_log_patterns_total` |
 * | 平常比較 | `unusual_event_types_total`・`unusual_metrics_total`・`unusual_log_hosts_total` |
 *
 * 最初の兆候（`first_signal`）と影響の大きい対象（`top_entities`）は数えない。一覧の行の数も見ない。
 *
 * 次のときは 0 件と扱わない。
 * - `settled` が偽（読み込み中・失敗・今の条件と違う結果・保存結果・対象が決まっていない）。
 * - 一部だけ取得した結果（行の打ち切り・件数で省いた種別・判定を省いたパターン）。既存の文が「期間を短く」と
 *   案内しているので、「期間を広げる」と並べない。
 *
 * 判定していない欄は 0 件を止めずに注記に並べる。種別で外したものは「読み込んでいない」と書き、収集とは書き分ける。
 */
export function emptyClueNotes({ data, settled, sources, logsNotCollected }: {
  data: IncidentTimelineViewResponse | null
  settled: boolean
  sources: readonly TimelineSourceKind[]
  logsNotCollected: LogsNotCollectedReason | null
}): { notes: string[] } | null {
  if (!settled || !data) return null
  if (data.truncated || data.omitted_sources.length > 0) return null
  const h = data.highlights
  if (h.omitted_patterns.length > 0) return null
  const counts = [
    h.new_event_types.length,
    h.detected_patterns.length, h.detected_patterns_total, h.detected_pattern_rows_total ?? 0,
    h.config_changes?.length ?? 0, h.config_changes_total,
    h.new_log_patterns?.length ?? 0, h.new_log_patterns_total,
    h.unusual_event_types_total, h.unusual_metrics_total, h.unusual_log_hosts_total,
  ]
  if (counts.some((count) => count > 0)) return null

  const notes: string[] = []
  const notLoaded = ALL_SOURCES.filter((source) => !sources.includes(source))
  if (notLoaded.length > 0) notes.push(`この条件では${notLoaded.map((source) => KIND_LABELS[source]).join('・')}を読み込んでいません`)
  if (logsNotCollected) notes.push(logScopeNote(logsNotCollected, 'symptom'))
  if (sources.includes('event') && h.config_changes == null) notes.push('構成変更は判定していません')
  if (h.baseline_status && h.baseline_status !== 'ok') notes.push(UNJUDGED_SUMMARY[h.baseline_status])
  if (sources.includes('log') && !logsNotCollected) {
    if (h.new_log_patterns == null) notes.push('初出のログの型は判定していません')
    else if (h.log_patterns_warming_up_total > 0 || h.new_log_patterns_out_of_retention) {
      notes.push('初出のログの型は、判定の範囲に制限があります')
    }
  }
  return { notes }
}
