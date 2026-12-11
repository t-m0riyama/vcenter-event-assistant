import { describe, expect, it } from 'vitest'

/**
 * src/test/setup.ts の localStorage / sessionStorage のモック。`length` が常に 0 だと、
 * `expect(sessionStorage.length).toBe(0)` のような確かめが何も確かめないことになる（PR G のレビュー）。
 */
describe('テストの保存先のモック', () => {
  it.each([['localStorage', () => localStorage], ['sessionStorage', () => sessionStorage]] as const)(
    '%s の length は入っている件数を返し、key と合う',
    (_name, storage) => {
      const s = storage()
      s.clear()
      expect(s.length).toBe(0)
      s.setItem('a', '1')
      s.setItem('b', '2')
      expect(s.length).toBe(2)
      expect([s.key(0), s.key(1)].sort()).toEqual(['a', 'b'])
      s.setItem('a', '3')
      expect(s.length).toBe(2)
      s.removeItem('a')
      expect(s.length).toBe(1)
      s.clear()
      expect(s.length).toBe(0)
    },
  )
})
