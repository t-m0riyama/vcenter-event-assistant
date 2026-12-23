import type { IncidentDetail } from '../../api/schemas/incidents'
import type { IncidentLlmEvidence } from '../../api/schemas/incidentLlmTexts'
import type { IncidentRowKind } from './revealIncidentRow'

/**
 * LLM の文の根拠が指す、インシデントの詳細の行（計画書 5.3）。紐付けを外したなどで無ければ null、詳細の行を指さない根拠
 * （タイムラインの項目など）は undefined。
 *
 * 行の ID だけで決める。写し・スナップショット・診断の表は、SQLite でも消した行の ID を使い直さない
 * （`db/models.py` の `sqlite_autoincrement`）。
 */
export function incidentRowOfEvidence(
  incident: IncidentDetail, { ref }: IncidentLlmEvidence,
): { kind: IncidentRowKind; id: number } | null | undefined {
  const find = (kind: IncidentRowKind, rows: readonly { id: number }[]) => {
    const row = rows.find(({ id }) => id === ref.id)
    return row ? { kind, id: row.id } : null
  }
  switch (ref.kind) {
    case 'incident_event': return find('event', incident.events)
    case 'incident_alert': return find('alert', incident.alerts)
    case 'incident_log': return find('log', incident.logs)
    case 'incident_diagnostic_run': return find('diagnostic', incident.diagnostic_runs)
    case 'incident_snapshot': return find('snapshot', incident.snapshots)
    default: return undefined
  }
}
