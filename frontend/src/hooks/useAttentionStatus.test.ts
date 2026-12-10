/**
 * @vitest-environment happy-dom
 */
import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { resetNewAlertCountForTests } from '../alerts/newAlertCount'
import { useAttentionStatus } from './useAttentionStatus'

function body(firing: number) {
  return JSON.stringify({ notable_events_last_24h: 0, firing_alerts: firing })
}

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  resetNewAlertCountForTests({ user: 'auth-disabled', session: 'auth-disabled' })
})

afterEach(() => {
  vi.unstubAllGlobals()
  resetNewAlertCountForTests(null)
})

describe('useAttentionStatus', () => {
  it('後から送った要求より遅れて届いた、前の要求の応答は捨てる', async () => {
    const pending: ((r: Response) => void)[] = []
    vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>((resolve) => pending.push(resolve))))
    const { result } = renderHook(() => useAttentionStatus())
    await waitFor(() => expect(pending).toHaveLength(1))
    act(() => result.current.refresh())
    await waitFor(() => expect(pending).toHaveLength(2))
    // 後の要求が先に返り、前の要求が遅れて返る
    await act(async () => { pending[1](new Response(body(2), { status: 200 })) })
    await waitFor(() => expect(result.current.attention?.firing_alerts).toBe(2))
    await act(async () => { pending[0](new Response(body(1), { status: 200 })) })
    await act(async () => { await new Promise((r) => setTimeout(r, 0)) })
    expect(result.current.attention?.firing_alerts).toBe(2)
  })

  it('応答に 60 秒より長くかかっても、次の間隔の要求に捨てられず反映する（レビューの指摘 3）', async () => {
    vi.useFakeTimers()
    try {
      let calls = 0
      vi.stubGlobal('fetch', vi.fn(() => {
        calls += 1
        const firing = calls
        return new Promise<Response>((resolve) => setTimeout(() => resolve(new Response(body(firing), { status: 200 })), 70_000))
      }))
      const { result } = renderHook(() => useAttentionStatus())
      for (let i = 0; i < 3; i++) {
        await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
      }
      expect(calls).toBeGreaterThan(1)
      expect(result.current.attention).not.toBeNull()
      // 反映した応答より前に送った要求の応答は、その後に届いても反映しない
      const shown = result.current.attention!.firing_alerts
      await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
      expect(result.current.attention!.firing_alerts).toBeGreaterThanOrEqual(shown)
    } finally {
      vi.useRealTimers()
    }
  })

  it('通信の失敗の後も、次の要求の応答は受ける', async () => {
    let n = 0
    vi.stubGlobal('fetch', vi.fn(() => {
      n += 1
      return n === 1 ? Promise.reject(new TypeError('network')) : Promise.resolve(new Response(body(3), { status: 200 }))
    }))
    const { result } = renderHook(() => useAttentionStatus())
    await act(async () => { await new Promise((r) => setTimeout(r, 0)) })
    expect(result.current.attention).toBeNull()
    act(() => result.current.refresh())
    await waitFor(() => expect(result.current.attention?.firing_alerts).toBe(3))
  })

  it('応答に、その要求に付けた基準を組にして返す', async () => {
    sessionStorage.setItem('vea.new_alerts.baseline', JSON.stringify({ owner: 'auth-disabled', value: { historyId: 5, alarmsAt: null, alarms: [] } }))
    const urls: string[] = []
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      urls.push(String(input))
      return Promise.resolve(new Response(body(0), { status: 200 }))
    }))
    const { result } = renderHook(() => useAttentionStatus())
    await waitFor(() => expect(result.current.response).not.toBeNull())
    expect(result.current.response?.query).toBe('?fired_after_id=5&red_alarms_after=1970-01-01T00%3A00%3A00Z')
    expect(urls[0]).toContain(result.current.response!.query)
  })
})
