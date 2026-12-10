import type { ReactNode } from 'react'
import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { apiGet } from '../../api'
import { AutoRefreshPreferencesContext, type AutoRefreshPreferencesContextValue } from '../../preferences/autoRefreshPreferencesContext'
import { useAlarmRequest } from './useAlarmRequest'

vi.mock('../../api', async (importOriginal) => ({ ...await importOriginal<typeof import('../../api')>(), apiGet: vi.fn() }))

const parse = (value: unknown) => value as { id: string }
const preferences = (overrides: Partial<AutoRefreshPreferencesContextValue> = {}): AutoRefreshPreferencesContextValue => ({
  autoRefreshEnabled: true,
  setAutoRefreshEnabled: vi.fn(),
  autoRefreshIntervalMinutes: 1,
  setAutoRefreshIntervalMinutes: vi.fn(),
  ...overrides,
})
const wrapper = (value: AutoRefreshPreferencesContextValue) => ({ children }: { children: ReactNode }) => (
  <AutoRefreshPreferencesContext.Provider value={value}>{children}</AutoRefreshPreferencesContext.Provider>
)

beforeEach(() => vi.resetAllMocks())
afterEach(() => vi.useRealTimers())

// --- 改修の前後で残す挙動（Issue #553 の PR C で、改修の前に固定する） ---

it('returns null data and an error after a failed first load', async () => {
  vi.mocked(apiGet).mockRejectedValueOnce(new Error('down'))
  const { result } = renderHook(() => useAlarmRequest('/api/a', parse), { wrapper: wrapper(preferences()) })
  expect(result.current.loading).toBe(true)
  await waitFor(() => expect(result.current.error).toBe(true))
  expect(result.current.data).toBeNull()
  expect(result.current.loading).toBe(false)
})

it('never returns the previous path data after the path changes, and drops its late response', async () => {
  let resolveOld: (value: unknown) => void = () => {}
  vi.mocked(apiGet)
    .mockResolvedValueOnce({ id: 'a' })
    .mockReturnValueOnce(new Promise((r) => { resolveOld = r }))
    .mockResolvedValueOnce({ id: 'c' })
  const { result, rerender } = renderHook(({ path }) => useAlarmRequest(path, parse), {
    initialProps: { path: '/api/a' },
    wrapper: wrapper(preferences()),
  })
  await waitFor(() => expect(result.current.data?.id).toBe('a'))
  rerender({ path: '/api/b' })
  expect(result.current.data).toBeNull()
  expect(result.current.loading).toBe(true)
  rerender({ path: '/api/c' })
  await waitFor(() => expect(result.current.data?.id).toBe('c'))
  await act(async () => { resolveOld({ id: 'b' }) })
  expect(result.current.data?.id).toBe('c')
})

it('does not request while the path is null', () => {
  const { result } = renderHook(() => useAlarmRequest(null, parse), { wrapper: wrapper(preferences()) })
  expect(apiGet).not.toHaveBeenCalled()
  expect(result.current.loading).toBe(false)
  expect(result.current.data).toBeNull()
})

it('does not refresh on a timer when auto refresh is turned off in the settings', async () => {
  vi.useFakeTimers()
  vi.mocked(apiGet).mockResolvedValue({ id: 'a' })
  renderHook(() => useAlarmRequest('/api/a', parse), { wrapper: wrapper(preferences({ autoRefreshEnabled: false })) })
  await act(async () => { await vi.advanceTimersByTimeAsync(5 * 60_000) })
  expect(apiGet).toHaveBeenCalledTimes(1)
})

it('refreshes once per interval when auto refresh is on', async () => {
  vi.useFakeTimers()
  vi.mocked(apiGet).mockResolvedValue({ id: 'a' })
  renderHook(() => useAlarmRequest('/api/a', parse), { wrapper: wrapper(preferences()) })
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
  expect(apiGet).toHaveBeenCalledTimes(2)
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
  expect(apiGet).toHaveBeenCalledTimes(3)
})

// --- 改修で変える挙動（計画書 6.1.1） ---

function setVisibility(state: DocumentVisibilityState) {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state })
  document.dispatchEvent(new Event('visibilitychange'))
}
afterEach(() => setVisibility('visible'))

it('keeps the data while the same path refetches by refresh, and flags refreshing instead of loading', async () => {
  let resolveSecond: (value: unknown) => void = () => {}
  vi.mocked(apiGet).mockResolvedValueOnce({ id: 'a' }).mockReturnValueOnce(new Promise((r) => { resolveSecond = r }))
  const { result } = renderHook(() => useAlarmRequest('/api/a', parse), { wrapper: wrapper(preferences()) })
  await waitFor(() => expect(result.current.data?.id).toBe('a'))
  expect(result.current.refreshing).toBe(false)
  expect(result.current.lastSuccessAt).not.toBeNull()
  act(() => result.current.refresh())
  await waitFor(() => expect(result.current.refreshing).toBe(true))
  expect(result.current.data?.id).toBe('a')
  expect(result.current.loading).toBe(false)
  await act(async () => { resolveSecond({ id: 'b' }) })
  expect(result.current.data?.id).toBe('b')
  expect(result.current.refreshing).toBe(false)
})

it('keeps the data while the refresh revision refetches', async () => {
  vi.mocked(apiGet).mockResolvedValueOnce({ id: 'a' }).mockReturnValueOnce(new Promise(() => {}))
  const { result, rerender } = renderHook(({ revision }) => useAlarmRequest('/api/a', parse, revision), {
    initialProps: { revision: 0 },
    wrapper: wrapper(preferences()),
  })
  await waitFor(() => expect(result.current.data?.id).toBe('a'))
  rerender({ revision: 1 })
  await waitFor(() => expect(result.current.refreshing).toBe(true))
  expect(result.current.data?.id).toBe('a')
  expect(result.current.loading).toBe(false)
})

it('keeps the data while the timer refetches', async () => {
  vi.useFakeTimers()
  vi.mocked(apiGet).mockResolvedValueOnce({ id: 'a' }).mockReturnValueOnce(new Promise(() => {}))
  const { result } = renderHook(() => useAlarmRequest('/api/a', parse), { wrapper: wrapper(preferences()) })
  await act(async () => { await vi.advanceTimersByTimeAsync(0) })
  expect(result.current.data?.id).toBe('a')
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
  expect(apiGet).toHaveBeenCalledTimes(2)
  expect(result.current.data?.id).toBe('a')
  expect(result.current.refreshing).toBe(true)
  expect(result.current.loading).toBe(false)
})

it('keeps the previous data and flags an error when a refresh fails', async () => {
  vi.mocked(apiGet).mockResolvedValueOnce({ id: 'a' }).mockRejectedValueOnce(new Error('down'))
  const { result } = renderHook(() => useAlarmRequest('/api/a', parse), { wrapper: wrapper(preferences()) })
  await waitFor(() => expect(result.current.data?.id).toBe('a'))
  const at = result.current.lastSuccessAt
  act(() => result.current.refresh())
  await waitFor(() => expect(result.current.error).toBe(true))
  expect(result.current.data?.id).toBe('a')
  expect(result.current.refreshing).toBe(false)
  expect(result.current.lastSuccessAt).toBe(at)
})

it('pauses the timer while the page is hidden, and refetches once when it becomes visible after the interval', async () => {
  vi.useFakeTimers()
  vi.mocked(apiGet).mockResolvedValue({ id: 'a' })
  renderHook(() => useAlarmRequest('/api/a', parse), { wrapper: wrapper(preferences()) })
  await act(async () => { await vi.advanceTimersByTimeAsync(0) })
  expect(apiGet).toHaveBeenCalledTimes(1)
  act(() => setVisibility('hidden'))
  await act(async () => { await vi.advanceTimersByTimeAsync(3 * 60_000) })
  expect(apiGet).toHaveBeenCalledTimes(1)
  act(() => setVisibility('visible'))
  await act(async () => { await vi.advanceTimersByTimeAsync(0) })
  expect(apiGet).toHaveBeenCalledTimes(2)
})

it('does not refetch when the page becomes visible before the interval has passed', async () => {
  vi.useFakeTimers()
  vi.mocked(apiGet).mockResolvedValue({ id: 'a' })
  renderHook(() => useAlarmRequest('/api/a', parse), { wrapper: wrapper(preferences()) })
  await act(async () => { await vi.advanceTimersByTimeAsync(0) })
  act(() => setVisibility('hidden'))
  await act(async () => { await vi.advanceTimersByTimeAsync(20_000) })
  act(() => setVisibility('visible'))
  await act(async () => { await vi.advanceTimersByTimeAsync(0) })
  expect(apiGet).toHaveBeenCalledTimes(1)
  // 見えるようになった後は、最後の取得から間隔が過ぎたところで取り直す
  await act(async () => { await vi.advanceTimersByTimeAsync(40_000) })
  expect(apiGet).toHaveBeenCalledTimes(2)
})

it('does not refetch on becoming visible when auto refresh is off', async () => {
  vi.useFakeTimers()
  vi.mocked(apiGet).mockResolvedValue({ id: 'a' })
  renderHook(() => useAlarmRequest('/api/a', parse), { wrapper: wrapper(preferences({ autoRefreshEnabled: false })) })
  await act(async () => { await vi.advanceTimersByTimeAsync(0) })
  act(() => setVisibility('hidden'))
  await act(async () => { await vi.advanceTimersByTimeAsync(3 * 60_000) })
  act(() => setVisibility('visible'))
  await act(async () => { await vi.advanceTimersByTimeAsync(0) })
  expect(apiGet).toHaveBeenCalledTimes(1)
})
