import type { ReactNode } from 'react'
import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { AutoRefreshPreferencesContext } from '../../preferences/autoRefreshPreferencesContext'
import type { EntityRangeKey } from '../../routing/entityHash'
import { entityPeriodOf, useEntityPeriod } from './useEntityPeriod'

const T0 = new Date('2026-12-09T06:00:00Z')

function setVisibility(state: DocumentVisibilityState) {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state })
  document.dispatchEvent(new Event('visibilitychange'))
}

let autoRefreshEnabled = true
const wrapper = ({ children }: { children: ReactNode }) => (
  <AutoRefreshPreferencesContext.Provider value={{
    autoRefreshEnabled, setAutoRefreshEnabled: vi.fn(), autoRefreshIntervalMinutes: 1, setAutoRefreshIntervalMinutes: vi.fn(),
  }}
  >
    {children}
  </AutoRefreshPreferencesContext.Provider>
)

type Props = { scopeKey: string | null; range: EntityRangeKey; active: boolean }
const renderPeriod = (initial: Partial<Props> = {}) => renderHook((props: Props) => useEntityPeriod(props), {
  wrapper, initialProps: { scopeKey: 'a', range: '6h', active: true, ...initial },
})

beforeEach(() => {
  autoRefreshEnabled = true
  vi.useFakeTimers()
  vi.setSystemTime(T0)
})
afterEach(() => {
  vi.useRealTimers()
  setVisibility('visible')
})

it('starts from the range ending now', () => {
  const { result } = renderPeriod()
  expect(result.current).toMatchObject({ from: '2026-12-09T00:00:00.000Z', to: '2026-12-09T06:00:00.000Z' })
  expect(entityPeriodOf('1h', T0.getTime())).toEqual({ from: '2026-12-09T05:00:00.000Z', to: '2026-12-09T06:00:00.000Z' })
})

it('moves the period forward when the page becomes visible again', () => {
  const { result } = renderPeriod()
  const first = result.current
  act(() => setVisibility('hidden'))
  act(() => { vi.setSystemTime(new Date(T0.getTime() + 10 * 60_000)) })
  expect(result.current).toBe(first)
  act(() => setVisibility('visible'))
  expect(result.current.to).toBe('2026-12-09T06:10:00.000Z')
  expect(result.current.revision).toBe(first.revision + 1)
})

it('moves the period forward when the panel is shown again', () => {
  const { result, rerender } = renderPeriod()
  const first = result.current
  rerender({ scopeKey: 'a', range: '6h', active: false })
  vi.setSystemTime(new Date(T0.getTime() + 3 * 60_000))
  rerender({ scopeKey: 'a', range: '6h', active: true })
  expect(result.current.to).toBe('2026-12-09T06:03:00.000Z')
  expect(result.current.revision).toBe(first.revision + 1)
})

it('moves the period forward on the auto refresh interval while shown, and not while hidden or turned off', () => {
  const { result, rerender } = renderPeriod()
  act(() => { vi.advanceTimersByTime(60_000) })
  expect(result.current.to).toBe('2026-12-09T06:01:00.000Z')
  act(() => setVisibility('hidden'))
  const hidden = result.current
  act(() => { vi.advanceTimersByTime(5 * 60_000) })
  expect(result.current).toBe(hidden)

  act(() => setVisibility('visible'))
  autoRefreshEnabled = false
  rerender({ scopeKey: 'a', range: '6h', active: true })
  const off = result.current
  act(() => { vi.advanceTimersByTime(5 * 60_000) })
  expect(result.current).toBe(off)
})

it('starts again from now when the target or range changes', () => {
  const { result, rerender } = renderPeriod()
  vi.setSystemTime(new Date(T0.getTime() + 2 * 60_000))
  rerender({ scopeKey: 'b', range: '1h', active: true })
  expect(result.current).toMatchObject({ from: '2026-12-09T05:02:00.000Z', to: '2026-12-09T06:02:00.000Z' })
})
