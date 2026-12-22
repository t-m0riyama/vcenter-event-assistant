import type { IncidentDetail } from '../../api/schemas/incidents'
import type { IncidentLlmEvidence } from '../../api/schemas/incidentLlmTexts'
import { parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import type { IncidentRowKind } from './revealIncidentRow'

type Row = { kind: IncidentRowKind; id: number }

/**
 * LLM の文の根拠が指す、インシデントの詳細の行（計画書 5.3）。紐付けを外したなどで無ければ null、詳細の行を指さない根拠
 * （タイムラインの項目など）は undefined。
 *
 * SQLite は末尾の行を消した後に同じ ID を使い直すので、行の時刻も根拠の時刻と比べる（別の行へ移さない）。保存した結果の
 * 根拠の時刻は詳細の応答に無い値なので、文を作った後に保存されたものだけを除く。
 */
export function incidentRowOfEvidence(
  incident: IncidentDetail, { ref, occurred_at_utc: at }: IncidentLlmEvidence, generatedAt: string,
): Row | null | undefined {
  const find = <T extends { id: number }>(kind: IncidentRowKind, rows: readonly T[], same: (row: T) => boolean): Row | null => {
    const row = rows.find(({ id }) => id === ref.id)
    return row && same(row) ? { kind, id: row.id } : null
  }
  const sameTime = (time: string) => at === null || parseApiUtcInstantMs(time) === parseApiUtcInstantMs(at)
  switch (ref.kind) {
    case 'incident_event': return find('event', incident.events, (row) => sameTime(row.occurred_at))
    case 'incident_alert': return find('alert', incident.alerts, (row) => sameTime(row.occurred_at))
    case 'incident_log': return find('log', incident.logs, (row) => sameTime(row.occurred_at ?? row.effective_at))
    case 'incident_diagnostic_run': return find('diagnostic', incident.diagnostic_runs, (row) => sameTime(row.started_at))
    case 'incident_snapshot':
      return find('snapshot', incident.snapshots, (row) => parseApiUtcInstantMs(row.created_at) <= parseApiUtcInstantMs(generatedAt))
    default: return undefined
  }
}
