import type { IncidentTimelineViewResponse } from '../../api/schemas'

/**
 * 保存した結果の 3 つの節（影響範囲・原因の候補の VM・期間のアラーム。Issue #578 の PR G2）の出し分け。
 * 文は調査資料の報告書（`services/incident_timeline_export.py`）の文とそろえる。
 */
export type SavedContextName = 'impact' | 'top_vms' | 'alarm_intervals'
type AlarmObservations = NonNullable<IncidentTimelineViewResponse['alarm_intervals']>['observations']

export const SAVED_CONTEXT_TEXT = {
  /** `omitted_sections` の欄が無い保存。この機能の前の保存と、外した節の名前さえ入らなかった保存を区別できない */
  legacy: 'この機能の前の保存、または大きさの上限のため、保存した結果に入っていません。',
  omitted: '大きさの上限のため入れていません。',
  unknownType: '対象の種類が分からないため入れていません。',
  unregistered: '登録されていない vCenter のため入れていません。',
  /** 期間のアラームが無い理由が分からない（報告書の「入れていません」と同じ） */
  notIncluded: '入れていません。',
  unobserved: '観測していないため、アラームが無かったとは言えません。',
} as const

export type SavedContextSection =
  /** 保存した結果ではない（今までどおり API で引き直す） */
  | { kind: 'live' }
  /** 欄が無い保存。今までどおり引き直し、保存した結果に無いことを添える */
  | { kind: 'legacy' }
  | { kind: 'omitted' }
  | { kind: 'saved' }
  /** 対象がホストではない（今の表示と同じく原因 VM の欄を出さない） */
  | { kind: 'not_host' }
  | { kind: 'absent'; text: string }

export function savedContextSection(saved: IncidentTimelineViewResponse | null, name: SavedContextName): SavedContextSection {
  if (!saved) return { kind: 'live' }
  const omitted = saved.omitted_sections
  if (omitted === undefined) return { kind: 'legacy' }
  if (omitted.includes(name)) return { kind: 'omitted' }
  if (saved[name] != null) return { kind: 'saved' }
  if (name === 'impact') return { kind: 'absent', text: SAVED_CONTEXT_TEXT.unregistered }
  if (name === 'alarm_intervals') return { kind: 'absent', text: SAVED_CONTEXT_TEXT.notIncluded }
  // 種類は影響範囲の対象からしか分からない（在庫に無い moid・影響範囲を外した結果）
  const entityType = saved.impact?.target.entity_type
  if (name === 'top_vms' && entityType != null && entityType !== 'HostSystem') return { kind: 'not_host' }
  return { kind: 'absent', text: SAVED_CONTEXT_TEXT.unknownType }
}

const OBSERVATION_LABELS = {
  ready: '観測中',
  stale: '最新の観測が古い',
  failed: '取得に失敗している',
  pending: 'まだ観測していない',
  disabled: '観測していない（無効）',
} as const

/** 区間が 0 件のときの文。「アラームが無かった」とは書かず、観測の状態を添える。 */
export function alarmObservationText(observations: AlarmObservations): string[] {
  const observed = observations.map(({ vcenter_name: name, status }) => `${name} は${OBSERVATION_LABELS[status]}`).join('、')
    || '観測する vCenter がありません'
  const lines = [`記録された区間はありません（アラームの観測（保存の時点）: ${observed}）。`]
  if (observations.length === 0 || observations.some(({ status }) => status !== 'ready')) lines.push(SAVED_CONTEXT_TEXT.unobserved)
  return lines
}
