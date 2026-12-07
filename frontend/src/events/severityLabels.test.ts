import { describe, expect, it } from 'vitest'

import { SEVERITY_LABELS, severityFilterValue, severityLabel } from './severityLabels'

describe('severityLabel', () => {
  it.each([
    ['info', '情報'], ['warning', '警告'], ['error', 'エラー'], ['critical', 'クリティカル'],
    [' WARNING ', '警告'], ['Error', 'エラー'],
  ])('%j を %s と表示する', (raw, label) => {
    expect(severityLabel(raw)).toBe(label)
  })

  it.each([
    ['warn', '警告'], [' WARN ', '警告'], ['err', 'エラー'], ['Crit', 'クリティカル'],
  ])('略語の %j も同じ語 %s で表示する', (raw, label) => {
    expect(severityLabel(raw)).toBe(label)
  })

  it.each(['panic', 'fatal', 'alert', 'emerg', 'debug', 'verbose', 'custom'])(
    '語の無い %j は元の値のまま表示する',
    (raw) => {
      expect(severityLabel(` ${raw} `)).toBe(raw)
    },
  )

  it('語の表は 4 語だけを持つ（タイムラインのレベルに代入しているため）', () => {
    expect(Object.keys(SEVERITY_LABELS).sort()).toEqual(['critical', 'error', 'info', 'warning'])
  })
})

describe('severityFilterValue', () => {
  it.each([
    ['情報', 'info'], ['警告', 'warning'], [' エラー ', 'error'], ['クリティカル', 'critical'],
  ])('語 %j を API の値 %s に直す', (input, value) => {
    expect(severityFilterValue(input)).toBe(value)
  })

  it.each([['warn', 'warn'], [' Error ', 'Error'], ['警', '警'], ['重大', '重大'], ['', '']])(
    '語と一致しない %j は空白を除いてそのまま渡す',
    (input, value) => {
      expect(severityFilterValue(input)).toBe(value)
    },
  )
})
