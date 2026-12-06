import { describe, expect, it } from 'vitest'
import { digestKindLabel } from './digestKind'

describe('digestKindLabel', () => {
  it('既知の種別は日本語で出す', () => {
    expect(digestKindLabel('daily')).toBe('日次')
    expect(digestKindLabel('weekly')).toBe('週次')
    expect(digestKindLabel('monthly')).toBe('月次')
  })

  it('知らない種別と、絞り込みだけの all は、サーバーの値のまま出す', () => {
    expect(digestKindLabel('custom')).toBe('custom')
    expect(digestKindLabel('all')).toBe('all')
    expect(digestKindLabel('toString')).toBe('toString')
  })
})
