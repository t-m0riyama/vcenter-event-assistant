import { expect, it } from 'vitest'
import { alertConditionText } from './stateConditions'

const row = { rule_type: 'entity_state', condition: 'license', state: 'firing' }

it.each([
  [{ ...row }, 'ライセンスの期限'],
  [{ ...row, stage: 'expiring' }, 'ライセンスの期限（期限が近い）'],
  [{ ...row, stage: 'expired' }, 'ライセンスの期限（期限切れ）'],
  [{ ...row, state: 'stale', stage: 'expired' }, 'ライセンスの期限（期限切れ）'],
  [{ ...row, condition: 'sensor', stage: 'yellow' }, 'センサーの異常（黄）'],
  [{ ...row, condition: 'sensor', stage: 'red' }, 'センサーの異常（赤）'],
  // 回復した行の段は、今の状態と読み違える。
  [{ ...row, state: 'resolved', stage: 'expired' }, 'ライセンスの期限'],
  [{ ...row, stage: 'future' }, 'ライセンスの期限'],
  [{ ...row, condition: 'future_condition' }, 'future_condition'],
  // イベントスコアの行の condition は、イベントの種別。
  [{ ...row, rule_type: 'event_score', stage: 'expired' }, 'license'],
  [{ rule_type: 'entity_state', condition: null }, null],
  [{ rule_type: 'metric_threshold' }, null],
])('%j の条件の文', (value, text) => {
  expect(alertConditionText(value)).toBe(text)
})
