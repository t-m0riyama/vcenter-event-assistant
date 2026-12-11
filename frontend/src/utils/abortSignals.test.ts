import { afterEach, describe, expect, it, vi } from 'vitest'

import { anySignal, timeoutSignal } from './abortSignals'

/** `AbortSignal.any`・`AbortSignal.timeout` が無いブラウザの代わりの処理。 */
describe('abortSignals の代わりの処理', () => {
  const original = { any: AbortSignal.any, timeout: AbortSignal.timeout }
  const drop = (name: 'any' | 'timeout') => {
    Object.defineProperty(AbortSignal, name, { value: undefined, configurable: true, writable: true })
  }
  afterEach(() => {
    Object.defineProperty(AbortSignal, 'any', { value: original.any, configurable: true, writable: true })
    Object.defineProperty(AbortSignal, 'timeout', { value: original.timeout, configurable: true, writable: true })
    vi.useRealTimers()
  })

  it('anySignal: どれかが中止されたら、その理由で中止する（すでに中止されたものがあれば、すぐに中止する）', () => {
    drop('any')
    const first = new AbortController()
    const second = new AbortController()
    const combined = anySignal([first.signal, second.signal])
    expect(combined.aborted).toBe(false)
    second.abort('二つ目')
    expect(combined.aborted).toBe(true)
    expect(combined.reason).toBe('二つ目')

    const done = new AbortController()
    done.abort('先に中止')
    const already = anySignal([new AbortController().signal, done.signal])
    expect(already.aborted).toBe(true)
    expect(already.reason).toBe('先に中止')
  })

  it('timeoutSignal: 時間が来たら TimeoutError で中止する（その前は中止しない）', () => {
    drop('timeout')
    vi.useFakeTimers()
    const signal = timeoutSignal(1000)
    vi.advanceTimersByTime(999)
    expect(signal.aborted).toBe(false)
    vi.advanceTimersByTime(1)
    expect(signal.aborted).toBe(true)
    expect(signal.reason).toBeInstanceOf(DOMException)
    expect((signal.reason as DOMException).name).toBe('TimeoutError')
  })
})
