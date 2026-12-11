import type { IncidentStatus } from '../../api/schemas/incidents'
import type { IncidentLlmKind } from '../../api/schemas/incidentLlmTexts'

/** LLM で作る文の種類（Issue #555）。 */
export const INCIDENT_LLM_KIND_LABELS: Record<IncidentLlmKind, string> = {
  investigation_summary: '調査の要約',
  incident_summary_draft: '要約欄の下書き',
  report_draft: '報告書の下書き',
}

export const INCIDENT_STATUS_LABELS: Record<IncidentStatus, string> = {
  open: '対応中',
  monitoring: '様子見',
  resolved: '解決',
}

export const INCIDENT_STATUS_BADGES: Record<IncidentStatus, string> = {
  open: 'badge badge--info',
  monitoring: 'badge badge--warning',
  resolved: 'badge',
}


// サーバーが記録する診断の実行者と同じ形式。
export function incidentActorName({ display_name: displayName, username }: { display_name?: string | null; username: string }) {
  const available = 256 - Array.from(username).length - 2
  return displayName && displayName !== username && available > 0
    ? `${Array.from(displayName).slice(0, available).join('')}（${username}）`
    : username
}
