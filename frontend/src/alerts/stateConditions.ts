import type { ENTITY_STATE_CONDITIONS } from '../api/schemas/alerts'

/**
 * 状態と期限のアラート（`rule_type: "entity_state"`。Issue #576 の計画書 2.3）の言葉。設定・通知履歴・概要・対象の詳細・
 * インシデント・デスクトップ通知で同じにする。サーバーの応答は ID のままで、画面で名前に直す。
 */
export const STATE_RULE_TYPE_LABEL = '状態と期限'
/** 平常との比較のアラート（`rule_type: "baseline_unusual"`。同 2.4）の種類の名前。条件はイベントの種別なので、言葉に替えずに出す。 */
export const BASELINE_RULE_TYPE_LABEL = '平常との比較'

export type StateCondition = (typeof ENTITY_STATE_CONDITIONS)[number]

/** 条件の名前。通知の本文（`alert_eval_entity_state.py` の `_LABELS`）と同じ言葉にする（tests/test_entity_state_alert_flow.py で比べる）。 */
export const STATE_CONDITION_LABELS: Record<StateCondition, string> = {
  time_skew: 'ホストの時刻のずれ',
  ntp_no_servers: 'NTP サーバーの設定なし',
  ntp_not_running: 'NTP サービスの停止',
  mount_inaccessible: '届かないマウント',
  sensor: 'センサーの異常',
  host_certificate: 'ホストの証明書の期限',
  vcenter_certificate: 'vCenter の証明書の期限',
  license: 'ライセンスの期限',
}

const LABELS = new Map<string, string>(Object.entries(STATE_CONDITION_LABELS))
const STAGE_LABELS = new Map([['expiring', '期限が近い'], ['expired', '期限切れ'], ['yellow', '黄'], ['red', '赤']])

export function isStateCondition(id: string): id is StateCondition {
  return LABELS.has(id)
}

/** 条件の名前。知らない ID はそのまま出す。 */
export function stateConditionLabel(id: string): string {
  return LABELS.get(id) ?? id
}

/**
 * アラートの行の `condition` を画面の文にする。名前に直すのは状態と期限のルールだけ（イベントスコアの行では、イベントの種別が
 * 入っている）。段は、同じ対象の 2 件（期限の「近い」と「切れた」、センサーの「黄」と「赤」）を
 * 見分けるために添える。回復した行では、
 * 今の状態と読み違えるので添えない（知らない段も出さない）。
 */
export function alertConditionText(row: {
  rule_type?: string | null
  condition?: string | null
  stage?: string | null
  state?: string | null
}): string | null {
  if (!row.condition || row.rule_type !== 'entity_state') return row.condition || null
  const stage = row.state === 'resolved' ? undefined : STAGE_LABELS.get(row.stage ?? '')
  return stateConditionLabel(row.condition) + (stage ? `（${stage}）` : '')
}
