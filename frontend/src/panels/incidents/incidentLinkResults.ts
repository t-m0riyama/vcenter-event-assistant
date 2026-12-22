import type { IncidentLinkResult } from '../../api/schemas/incidents'

/** 作成の応答の、紐付けの種類ごとの結果をまとめる（ログを含む。Issue #548）。 */
export function createdLinkResults(linkResults: Record<'events' | 'alerts' | 'snapshots' | 'logs', IncidentLinkResult[]>) {
  return [...linkResults.events, ...linkResults.alerts, ...linkResults.logs, ...linkResults.snapshots]
}

const resultMessages: Record<IncidentLinkResult['result'], string> = {
  added: '件を追加しました',
  already_linked: '件はすでに紐付いています',
  not_found: '件は見つかりませんでした',
  no_result: '件には保存した結果がありません',
  limit_exceeded: '件は紐付けの上限を超えています',
}

export function formatIncidentLinkResults(results: readonly IncidentLinkResult[]): string {
  const counts = new Map<IncidentLinkResult['result'], number>()
  for (const { result } of results) counts.set(result, (counts.get(result) ?? 0) + 1)
  return (Object.keys(resultMessages) as IncidentLinkResult['result'][])
    .filter((result) => counts.has(result))
    .map((result) => `${counts.get(result)} ${resultMessages[result]}`)
    .join('。') || '追加する項目はありませんでした'
}

/** 通知に添えて紐付ける、発火時の材料（自動のスナップショット。Issue #577）。 */
export type LinkEvidence = {
  snapshotId: string
  /** サーバーが紐付けと同じ条件で返す `evidence_linkable`。false なら送らない。 */
  linkable: boolean
}

const evidenceMessages: Record<IncidentLinkResult['result'], string> = {
  added: '追加しました',
  already_linked: 'すでに紐付いています',
  not_found: '見つかりませんでした',
  no_result: '材料が残っていないため、紐付けませんでした',
  limit_exceeded: '紐付けの上限を超えています',
}

/** 材料の結果。`results` は応答、`error` は 2 本目の要求の失敗の理由、どちらも無ければ送っていない。 */
export type EvidenceOutcome = { results?: readonly IncidentLinkResult[]; error?: string }

/** 通知と発火時の材料の結果を分けて書く。 */
export function formatAlertAndEvidenceResults(alerts: readonly IncidentLinkResult[], { results, error }: EvidenceOutcome): string {
  const alertText = `通知: ${formatIncidentLinkResults(alerts)}。`
  if (error !== undefined) return `${alertText}発火時の材料: 送信に失敗しました。${error}`
  const result = results?.[0]?.result
  return result ? `${alertText}発火時の材料: ${evidenceMessages[result]}` : `${alertText}発火時の材料は紐付けませんでした`
}
