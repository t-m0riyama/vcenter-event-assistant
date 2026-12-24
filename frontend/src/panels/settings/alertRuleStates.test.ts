import { describe, expect, it } from 'vitest'
import { ApiError } from '../../api'
import { sameStateValues } from './alertRuleDrafts'
import { dropUnusedStateKeys, expiryDaysText, sameExpiryDays, sensorLevelOf, setStateConfig, stateErrors, stateServerErrors, stateSummary, storedConditions } from './alertRuleStates'

const states = (conditions: string[], expiry_days = '', sensor_level: 'red' | 'yellow' = 'red') => ({ conditions, expiry_days, sensor_level })
const RANGE = /^1〜3650 の整数（日）で入力してください。/

describe('状態と期限のルールの条件と日数（Issue #576 の C3）', () => {
  it.each([
    [undefined, ''], [30, '30'], [1, '1'], [3650, '3650'], [0, '0'], [3651, '3651'], ['30', '"30"'], [1.5, '1.5'], [null, 'null'],
  ])('保存されている日数 %j を欄の文字にする', (value, text) => {
    expect(expiryDaysText(value)).toBe(text)
  })

  it.each([
    ['', undefined], ['  ', undefined], ['1', 1], ['3650', 3650], ['６０', 60], ['014', 14],
  ])('日数 %j を設定に入れる（空はキーを消す）', (text, days) => {
    const values = states(['license'], text)
    expect(stateErrors(values)).toEqual({})
    expect(setStateConfig({ expiry_days: 7, capture_evidence: true }, values)).toEqual({
      conditions: ['license'], capture_evidence: true, ...(days === undefined ? {} : { expiry_days: days }),
    })
  })

  it.each(['0', '3651', '-1', '1.5', '1e2', 'abc', '10²', '"30"'])('日数 %j は使えない', (text) => {
    expect(stateErrors(states(['license'], text)).expiry_days).toMatch(RANGE)
    // 期限の条件が無ければ、欄が出ないので確かめず、送らない。
    expect(stateErrors(states(['time_skew'], text))).toEqual({})
    expect(setStateConfig({ expiry_days: 7 }, states(['time_skew'], text))).toEqual({ conditions: ['time_skew'] })
  })

  it('保存されている使えない日数には、別の理由を出す。見るだけの人には直し方を書かない', () => {
    const values = states(['license'], '"30"')
    expect(stateErrors(values, values).expiry_days).toMatch(/^保存されている値は使えないため、.*空にすると/)
    expect(stateErrors(values, values, false).expiry_days).toBe('保存されている値は使えないため、サーバーの設定の日数で判定しています。')
  })

  it('条件が無いときと、この版で使えない条件があるときの理由', () => {
    expect(stateErrors(states([])).conditions).toBe('条件を 1 つ以上選んでください。')
    expect(stateErrors(states(['time_skew', 'x', 'constructor'])).conditions)
      .toBe('この版で使えない条件（x、constructor）は、判定していません。条件などを変えて保存するには、外してください。')
    expect(stateErrors(states(['x']), undefined, false).conditions).toBe('この版で使えない条件（x）は、判定していません。')
  })

  it('条件は順序によらず、日数は書き方によらず比べる。期限の条件が無い間の日数は比べない', () => {
    expect(sameStateValues(states(['a', 'license'], '30'), states(['license', 'a'], '３０'))).toBe(true)
    expect(sameStateValues(states(['license'], '30'), states(['license'], ''))).toBe(false)
    expect(sameStateValues(states(['time_skew']), states(['time_skew'], '14'))).toBe(true)
    expect(sameExpiryDays('"30"', '30')).toBe(false)
  })

  it.each([[undefined, 'red'], ['red', 'red'], ['yellow', 'yellow'], ['green', 'red'], [['yellow'], 'red'], [null, 'red']])(
    '保存されている重さ %j は %s として出す（評価と同じ）', (value, level) => {
      expect(sensorLevelOf(value)).toBe(level)
    },
  )

  it.each([
    ['黄にする', {}, 'yellow', { sensor_level: 'yellow' }],
    ['赤だけは送らない', {}, 'red', {}],
    ['黄から戻すとキーを消す', { sensor_level: 'yellow' }, 'red', {}],
    ['触っていない赤は残す', { sensor_level: 'red' }, 'red', { sensor_level: 'red' }],
    ['使えない値は外す', { sensor_level: 'green' }, 'red', {}],
  ] as const)('重さを設定に入れる: %s', (_name, config, level, sent) => {
    expect(setStateConfig(config, states(['sensor'], '', level))).toEqual({ conditions: ['sensor'], ...sent })
    // センサーの条件が無ければ、欄が出ないので送らない。
    expect(setStateConfig(config, states(['time_skew'], '', level))).toEqual({ conditions: ['time_skew'] })
  })

  it('効かない日数と重さを外す', () => {
    const config = { expiry_days: 14, sensor_level: 'yellow' }
    expect(dropUnusedStateKeys(config, ['sensor', 'license'])).toEqual(config)
    expect(dropUnusedStateKeys(config, ['license'])).toEqual({ expiry_days: 14 })
    expect(dropUnusedStateKeys(config, ['sensor'])).toEqual({ sensor_level: 'yellow' })
  })

  it('重さは、センサーの条件があるときだけ比べる', () => {
    expect(sameStateValues(states(['sensor']), states(['sensor'], '', 'yellow'))).toBe(false)
    expect(sameStateValues(states(['time_skew']), states(['time_skew'], '', 'yellow'))).toBe(true)
  })

  it('一覧の文', () => {
    expect(stateSummary({ conditions: ['sensor', 'time_skew'] })).toBe('センサーの異常、ホストの時刻のずれ')
    expect(stateSummary({ conditions: ['sensor', 'time_skew'], sensor_level: 'yellow' })).toBe('センサーの異常（黄も）、ホストの時刻のずれ')
    expect(stateSummary({ conditions: ['time_skew', 'x'] })).toBe('ホストの時刻のずれ、x')
    expect(stateSummary({ conditions: ['license'] })).toBe('ライセンスの期限')
    expect(stateSummary({ conditions: ['license'], expiry_days: 14 })).toBe('期限の 14 日前から・ライセンスの期限')
    expect(stateSummary({ conditions: ['license'], expiry_days: '14' })).toBe('日数に使えない値あり・ライセンスの期限')
    expect(stateSummary({ conditions: 'x' })).toBe('条件なし')
    expect(storedConditions(['a', 'b', 'a'])).toEqual(['a', 'b'])
  })

  it.each([
    [422, 'unknown entity_state conditions: license, x', { conditions: 'サーバーが受け付けない条件があります（ライセンスの期限、x）。外してから保存してください。' }],
    [422, 'entity_state config.conditions must be a non-empty array of strings', { conditions: '条件を 1 つ以上選んでください。' }],
    [422, 'entity_state config.expiry_days must be an integer in 1..3650', { expiry_days: expect.stringMatching(RANGE) }],
    [422, 'entity_state config does not accept: sensor_level', { conditions: expect.stringContaining('（sensor_level）') }],
    [422, 'entity_state config.sensor_level must be "red" or "yellow"', { sensor_level: 'サーバーが受け付けない重さです。選び直してください。' }],
    [422, 'config.key_by is only for event_score rules', null],
    [409, 'unknown entity_state conditions: x', null],
  ])('%i「%s」を欄の理由にする', (status, detail, errors) => {
    expect(stateServerErrors(new ApiError(detail, status, null, null, detail))).toEqual(errors)
  })
})
