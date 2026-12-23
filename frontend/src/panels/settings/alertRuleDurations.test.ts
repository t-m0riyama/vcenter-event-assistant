import { describe, expect, it } from 'vitest'
import { ApiError } from '../../api'
import {
  durationErrors, durationImportError, durationServerErrors, durationSummary, durationText, parseDurationMinutes,
  sameDuration, setDuration,
} from './alertRuleDurations'

// サーバーの文は tests/test_alerts_api.py の test_metric_duration_error_details で固定している。変えるときは両方を直す。
const RETENTION = 'for_minutes / resolve_minutes needs 1455 minutes of samples, longer than METRIC_RETENTION_DAYS (1)'

describe('続いた時間の条件の値（Issue #576 の A2）', () => {
  it.each([
    ['', 0], ['  ', 0], ['0', 0], ['10', 10], [' 10 ', 10], ['１０', 10], ['010', 10], ['1440', 1440],
    ['1441', null], ['99999999999999999999999', null], ['-1', null], ['ー5', null], ['1.5', null], ['10.0', null],
    ['1e2', null], ['+5', null], ['1,440', null], ['0x10', null], ['十', null], ['10²', null], ['⑩', null], ['　５　', 5], ['"10"', null],
  ])('入力 %j は %j 分', (text, expected) => {
    expect(parseDurationMinutes(text)).toBe(expected)
  })

  it.each([
    [undefined, ''], [0, '0'], [10, '10'], [1440, '1440'],
    // 使えない値は、使える値と見分けられる形で出す（空や 10 に丸めると、外したことにならない）。
    ['10', '"10"'], ['', '""'], [null, 'null'], [true, 'true'], [5.5, '5.5'], [-1, '-1'], [1441, '1441'],
  ])('保存した値 %j を欄に %j と出す', (value, expected) => {
    expect(durationText(value)).toBe(expected)
  })

  it('同じ時間の書き方の違いは変更としない。使えない値を外すのは変更とする', () => {
    expect(sameDuration('', '0')).toBe(true)
    expect(sameDuration('１０', '10')).toBe(true)
    expect(sameDuration('10', '')).toBe(false)
    expect(sameDuration('"10"', '10')).toBe(false)
    expect(sameDuration('1441', '')).toBe(false)
  })

  it('空と 0 はキーを消し、ほかは数で入れる', () => {
    expect(setDuration({ threshold: 1, for_minutes: 5 }, 'for_minutes', '')).toEqual({ threshold: 1 })
    expect(setDuration({ for_minutes: 5 }, 'for_minutes', '0')).toEqual({})
    expect(setDuration({ threshold: 1 }, 'resolve_minutes', '２０')).toEqual({ threshold: 1, resolve_minutes: 20 })
  })

  it('一覧の要約は、使える 1 以上の条件だけを書き、使えない値があることを添える', () => {
    expect(durationSummary({})).toBe('')
    expect(durationSummary({ for_minutes: 0, resolve_minutes: 0 })).toBe('')
    expect(durationSummary({ for_minutes: 10 })).toBe('・10 分続いたら発火')
    expect(durationSummary({ resolve_minutes: 5 })).toBe('・しきい値未満が 5 分続いたら解消')
    expect(durationSummary({ for_minutes: 1440, resolve_minutes: '5' }))
      .toBe('・1440 分続いたら発火・時間の条件に使えない値あり')
  })

  it('理由は、入力の誤りと、保存されていた使えない値とで分ける', () => {
    const stored = { for_minutes: '"10"', resolve_minutes: '' }
    expect(durationErrors({ for_minutes: '', resolve_minutes: '5' })).toEqual({})
    expect(durationErrors({ for_minutes: '1.5', resolve_minutes: '5' }, stored)).toEqual({
      for_minutes: '0〜1440 の整数（分）で入力してください。',
    })
    expect(durationErrors(stored, stored)).toEqual({
      for_minutes: '保存されている値は使えないため、条件なしとして判定しています。空にするか、0〜1440 の整数（分）に直して保存してください。',
    })
    expect(durationErrors(stored, stored, false)).toEqual({
      for_minutes: '保存されている値は使えないため、条件なしとして判定しています。',
    })
  })
})

describe('続いた時間の条件の 422', () => {
  const error = (detail: unknown) => new ApiError('m', 422, null, null, detail)
  const LIMIT = 'メトリクスの保持期間（1 日）より長い計測が要るため、保存できません。1425 分以下にしてください。'

  it.each([
    ['1440', '5', { for_minutes: LIMIT }],
    ['5', '1440', { resolve_minutes: LIMIT }],
    ['1440', '1440', { for_minutes: LIMIT, resolve_minutes: LIMIT }],
    // 短いほうも上限を超えていれば、両方に出す（1 つ直してもう一度断られないように）。
    ['1440', '1430', { for_minutes: LIMIT, resolve_minutes: LIMIT }],
    ['1440', '1425', { for_minutes: LIMIT }],
  ])('保持期間の理由を、上限を超えた欄に結び付ける（%s・%s）', (for_minutes, resolve_minutes, expected) => {
    expect(durationServerErrors(error(RETENTION), { for_minutes, resolve_minutes })).toEqual(expected)
  })

  it('保持期間が 2 日以上でも、保存できる長さを正しく出す', () => {
    expect(durationServerErrors(
      error('for_minutes / resolve_minutes needs 2940 minutes of samples, longer than METRIC_RETENTION_DAYS (2)'),
      { for_minutes: '1440', resolve_minutes: '' },
    )).toEqual({ for_minutes: 'メトリクスの保持期間（2 日）より長い計測が要るため、保存できません。1380 分以下にしてください。' })
  })

  it('1 分も使えない設定では、そのことを書く', () => {
    expect(durationServerErrors(
      error('for_minutes / resolve_minutes needs 1510 minutes of samples, longer than METRIC_RETENTION_DAYS (1)'),
      { for_minutes: '10', resolve_minutes: '' },
    )).toEqual({ for_minutes: 'メトリクスの保持期間（1 日）より長い計測が要るため、今のサーバーの設定では時間の条件を使えません。' })
  })

  it('項目を名指しした理由は、その欄に結び付ける', () => {
    expect(durationServerErrors(
      error('metric_threshold config.resolve_minutes must be an integer in 0..1440'),
      { for_minutes: '', resolve_minutes: '5' },
    )).toEqual({ resolve_minutes: '0〜1440 の整数（分）で入力してください。' })
  })

  it('ほかの理由と、422 でない失敗は扱わない', () => {
    const values = { for_minutes: '10', resolve_minutes: '' }
    expect(durationServerErrors(error('metric_threshold config requires numeric threshold'), values)).toBeNull()
    expect(durationServerErrors(error(null), values)).toBeNull()
    expect(durationServerErrors(new ApiError('m', 500, null, null, RETENTION), values)).toBeNull()
    expect(durationServerErrors(new Error(RETENTION), values)).toBeNull()
  })

  it('読み込みの理由を日本語にする', () => {
    expect(durationImportError(RETENTION)).toBe(
      'for_minutes・resolve_minutes が、メトリクスの保持期間（METRIC_RETENTION_DAYS、1 日）に対して長すぎます。短くしてください。',
    )
    expect(durationImportError('metric_threshold config.for_minutes must be an integer in 0..1440')).toBe(
      'for_minutes は 0〜1440 の整数（分）で指定してください（条件を付けないときは項目を消します）。',
    )
    expect(durationImportError('config.resolve_minutes is only for metric_threshold rules')).toBe(
      'resolve_minutes はメトリクスしきい値（metric_threshold）のルールだけに指定できます。ほかの種類のルールからは resolve_minutes を消してください。',
    )
    expect(durationImportError('unknown')).toBeNull()
    expect(durationImportError(null)).toBeNull()
  })
})
