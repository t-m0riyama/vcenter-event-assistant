import { describe, expect, it } from 'vitest'

import { logScopeNote, logsNotCollectedReason } from './logScopeNotes'

const SCOPES = ['all', 'linked', 'name', 'none', null, undefined] as const

describe('ログを集計していない理由（Issue #569）', () => {
  it.each([
    ['対象名あり', 'esx01', { none: 'linkCheck' }],
    ['対象名なし', '', { none: 'noName', null: 'nameMissing', undefined: 'nameMissing' }],
    ['空白だけの対象名', '  ', { none: 'noName', null: 'nameMissing', undefined: 'nameMissing' }],
    ['対象名が未定義', undefined, { none: 'noName', null: 'nameMissing', undefined: 'nameMissing' }],
  ])('log_scope があればそれで決め、無い結果だけ対象名から推測する（%s）', (_label, entity, expected) => {
    const actual = Object.fromEntries(SCOPES
      .map((scope) => [String(scope), logsNotCollectedReason({ scope, entity, guessed: !entity?.trim() })] as const)
      .filter(([, reason]) => reason !== null))
    expect(actual).toEqual(expected)
  })

  it('log_scope の無い結果で、推測に当たらなければ理由を出さない', () => {
    expect(logsNotCollectedReason({ scope: undefined, entity: '', guessed: false })).toBeNull()
  })

  it('どの場所でも、3 つの理由の文が互いに違う', () => {
    for (const place of ['overview', 'status', 'clues', 'alarmClues', 'symptom'] as const) {
      expect(new Set((['noName', 'linkCheck', 'nameMissing'] as const).map((reason) => logScopeNote(reason, place))).size).toBe(3)
    }
  })

  it('log_scope の無い結果の文は、項目を足す前と同じ', () => {
    expect(logScopeNote('nameMissing', 'overview')).toBe('対象名が無いため、エラーログは集計していません。')
    expect(logScopeNote('nameMissing', 'status')).toBe('ログは対象名が無いため集計していません')
    expect(logScopeNote('nameMissing', 'clues')).toBe('ログは取得していません（対象名がないため）。')
    expect(logScopeNote('nameMissing', 'alarmClues')).toBe('ログは取得していません（対象名がないため）。')
    expect(logScopeNote('nameMissing', 'symptom')).toBe('ログは対象名が無いため集計していません')
  })

  it('理由が無ければ文も無い', () => {
    expect(logScopeNote(null, 'overview')).toBeNull()
  })
})
