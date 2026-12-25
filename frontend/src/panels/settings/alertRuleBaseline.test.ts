import { describe, expect, it } from 'vitest'
import { ApiError } from '../../api'
import {
  appendExcludedType,
  baselineErrors,
  baselineServerErrors,
  baselineServerNotice,
  dropUnusableExcludedTypes,
  excludedTypesText,
  parseExcludedTypes,
  sameExcludedTypes,
  setExcludedTypes,
} from './alertRuleBaseline'

const lines = (count: number) => Array.from({ length: count }, (_, i) => `t${i}`)
const errorOf = (text: string) => baselineErrors({ exclude_event_types: text }).exclude_event_types

describe('除く種別の欄の文字（Issue #576 の D2）', () => {
  it('前後の空白・空の行・重複を除き、どの改行でも分ける', () => {
    expect(parseExcludedTypes(' b \r\n\n　\na\rb\n')).toEqual(['b', 'a'])
    expect(parseExcludedTypes(' \n')).toEqual([])
  })

  it('空白・空の行・重複・順序だけの違いは、同じとみなす', () => {
    expect(sameExcludedTypes('a\nb', 'b\n\n a \nb')).toBe(true)
    expect(sameExcludedTypes('a\nb', 'a')).toBe(false)
    expect(sameExcludedTypes('a', 'a\nb')).toBe(false)
    expect(sameExcludedTypes('a', 'A')).toBe(false)
  })

  it('空にするとキーを消し、ほかのキーは残す', () => {
    const config = { exclude_event_types: ['a'], capture_evidence: true, other: 1 }
    expect(setExcludedTypes(config, ' \n')).toEqual({ capture_evidence: true, other: 1 })
    expect(setExcludedTypes(config, 'c\nb')).toEqual({ ...config, exclude_event_types: ['c', 'b'] })
  })

  it('保存されている使えない値だけを外す', () => {
    expect(dropUnusableExcludedTypes({ exclude_event_types: 'x' })).toEqual({})
    expect(dropUnusableExcludedTypes({ exclude_event_types: [1, 'a', ''] })).toEqual({ exclude_event_types: ['a'] })
    for (const config of [{}, { exclude_event_types: [] }, { exclude_event_types: ['a'] }]) {
      expect(dropUnusableExcludedTypes(config)).toBe(config)
    }
    expect(excludedTypesText([1, 'a', 'b'])).toBe('a\nb')
    expect(excludedTypesText('x')).toBe('')
  })

  it('件数は重複を除いて数え、200 件まで', () => {
    expect(errorOf(lines(200).join('\n'))).toBeUndefined()
    expect(errorOf([...lines(200), 't0', '', ' t1 '].join('\n'))).toBeUndefined()
    expect(errorOf(lines(201).join('\n'))).toBe('除く種別は 200 件までです（今は 201 件）。減らしてから保存してください。')
  })

  it('長さは前後の空白を除いた文字（コードポイント）の数で、512 文字まで。行の番号を書く', () => {
    expect(errorOf(` ${'x'.repeat(512)} `)).toBeUndefined()
    expect(errorOf('😀'.repeat(512))).toBeUndefined()
    expect(errorOf(`a\n\n${'😀'.repeat(513)}`)).toBe('3 行目の種別が、512 文字を超えています。')
  })

  it('末尾に 1 行で加える', () => {
    expect(appendExcludedType('', 'a')).toBe('a')
    expect(appendExcludedType('a', 'b')).toBe('a\nb')
    expect(appendExcludedType('a\n', 'b')).toBe('a\nb')
    expect(appendExcludedType('a\n b ', 'b')).toBeNull()
  })

  it.each([
    ['baseline_unusual config.exclude_event_types must be an array of non-empty strings', /^サーバーが受け付けない種別があります/],
    ['baseline_unusual config.exclude_event_types must have at most 200 items of at most 512 characters', /^除く種別は 200 件まで、1 件 512 文字まで/],
  ])('サーバーの 422 を日本語にする: %s', (detail, expected) => {
    expect(baselineServerErrors(new ApiError(detail, 422, null, null, detail))?.exclude_event_types).toMatch(expected)
  })

  it('除く種別のせいでない 422 は、欄の理由にせず、上の帯の文にする', () => {
    const detail = 'baseline_unusual config does not accept: weeks'
    const error = new ApiError(detail, 422, null, null, detail)
    expect(baselineServerErrors(error)).toBeNull()
    expect(baselineServerNotice(error)).toMatch(/^サーバーが受け付けない設定（weeks）が残っている/)
    expect(baselineServerNotice(new Error('x'))).toBeNull()
  })

  it('ほかの理由の 422 は受け持たない', () => {
    expect(baselineServerErrors(new ApiError('x', 422, null, null, 'config.capture_evidence must be a boolean'))).toBeNull()
    expect(baselineServerErrors(new Error('x'))).toBeNull()
  })
})
