import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { IncidentTimelineViewRequest } from '../../api/schemas'
import { ALARM_CLUES, ALARM_ID, OTHER_ALARM_ID } from '../../test/alarmCluesFixtures'
import { jsonResponse } from '../../test/timelineViewFixtures'
import { useAlarmClues } from './useAlarmClues'

const request = {
  from: '2026-03-22T00:00:00Z',
  to: '2026-03-22T01:00:00Z',
  anchor: '2026-03-22T00:20:00Z',
  min_score: 40,
  sources: ['event', 'log'],
  metric_threshold_cpu_pct: 90,
  metric_threshold_memory_pct: 70.5,
  metric_threshold_disk_pct: 60,
  item_limit: 50,
} satisfies IncidentTimelineViewRequest & { metric_threshold_disk_pct: number }

function renderClues(loading = false) {
  return renderHook(
    ({ id, body, loading }: { id: string | null; body: IncidentTimelineViewRequest; loading: boolean }) =>
      useAlarmClues(id, body, loading),
    { initialProps: { id: ALARM_ID, body: request, loading } },
  )
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('useAlarmClues', () => {
  it('要求には区間 ID と読み込み済みの 4 項目だけを送る', async () => {
    const fetchAlarm = vi.fn<typeof fetch>(async () => jsonResponse(ALARM_CLUES))
    vi.stubGlobal('fetch', fetchAlarm)
    const { result } = renderClues()
    await waitFor(() => expect(result.current.result?.status).toBe('ready'))
    const [url, init] = fetchAlarm.mock.calls[0]
    expect(url).toBe('/api/incident-timeline/alarm-clues')
    expect(init?.method).toBe('POST')
    expect(JSON.parse(String(init?.body))).toEqual({
      alarm_interval_id: ALARM_ID, min_score: 40, sources: ['event', 'log'],
      metric_threshold_cpu_pct: 90, metric_threshold_memory_pct: 70.5,
    })
  })

  it('区間変更・条件変更・アンマウントで中断する', () => {
    const fetchAlarm = vi.fn<typeof fetch>(() => new Promise(() => {}))
    vi.stubGlobal('fetch', fetchAlarm)
    const { rerender, unmount } = renderClues()
    const signal = (index: number) => fetchAlarm.mock.calls[index][1]?.signal
    expect(signal(0)?.aborted).toBe(false)
    rerender({ id: OTHER_ALARM_ID, body: request, loading: false })
    expect(signal(0)?.aborted).toBe(true)
    rerender({ id: OTHER_ALARM_ID, body: { ...request, min_score: 41 }, loading: false })
    expect(signal(1)?.aborted).toBe(true)
    expect(signal(2)?.aborted).toBe(false)
    unmount()
    expect(signal(2)?.aborted).toBe(true)
  })

  it('同じ区間を選び直したあと、遅れた最初の応答で新しい結果を上書きしない', async () => {
    const pending: Array<(response: Response) => void> = []
    const fetchAlarm = vi.fn<typeof fetch>(() => new Promise((resolve) => pending.push(resolve)))
    vi.stubGlobal('fetch', fetchAlarm)
    const { result, rerender } = renderClues()
    rerender({ id: null, body: request, loading: false })
    rerender({ id: ALARM_ID, body: request, loading: false })
    expect(fetchAlarm).toHaveBeenCalledTimes(2)
    expect(fetchAlarm.mock.calls[0][1]?.signal?.aborted).toBe(true)
    const fresh = { ...ALARM_CLUES, alarm_name: '選び直した結果' }
    await act(async () => pending[1](jsonResponse(fresh)))
    expect(result.current.result).toEqual({ status: 'ready', clues: fresh })
    await act(async () => pending[0](jsonResponse(ALARM_CLUES)))
    expect(result.current.result).toEqual({ status: 'ready', clues: fresh })
  })

  it.each([
    { min_score: 41 },
    { sources: ['event'] as const },
    { metric_threshold_cpu_pct: 91 },
    { metric_threshold_memory_pct: 71 },
  ])('同じアラームでも条件 %o の値が違えば別の結果を取得する', async (change) => {
    const fetchAlarm = vi.fn<typeof fetch>(async () => jsonResponse(ALARM_CLUES))
    vi.stubGlobal('fetch', fetchAlarm)
    const { result, rerender } = renderClues()
    await waitFor(() => expect(result.current.result?.status).toBe('ready'))
    const body = { ...request, ...change, sources: [...(change.sources ?? request.sources)] }
    rerender({ id: ALARM_ID, body, loading: false })
    expect(fetchAlarm).toHaveBeenCalledTimes(2)
    await waitFor(() => expect(result.current.result?.status).toBe('ready'))
    rerender({ id: ALARM_ID, body: request, loading: false })
    await waitFor(() => expect(result.current.result?.status).toBe('ready'))
    expect(fetchAlarm).toHaveBeenCalledTimes(2)
  })

  it.each([
    ['2026-03-22T00:40:00Z', 1],
    ['2026-03-22T00:39:59Z', 2],
  ])('窓の終わりが %s の結果に戻ったときの要求数は %d', async (to_utc, expectedCalls) => {
    const fetchAlarm = vi.fn<typeof fetch>(async () => jsonResponse({
      ...ALARM_CLUES, to_utc, anchor_utc: '2026-03-22T00:10:00.500Z',
    }))
    vi.stubGlobal('fetch', fetchAlarm)
    const { result, rerender } = renderClues()
    await waitFor(() => expect(result.current.result?.status).toBe('ready'))
    rerender({ id: null, body: request, loading: false })
    rerender({ id: ALARM_ID, body: request, loading: false })
    await waitFor(() => expect(result.current.result?.status).toBe('ready'))
    expect(fetchAlarm).toHaveBeenCalledTimes(expectedCalls)
  })

  it('同じ値の本体の条件を組み直しても、表示中の短い窓の結果を取り直さない', async () => {
    const fetchAlarm = vi.fn<typeof fetch>(async () => jsonResponse({ ...ALARM_CLUES, to_utc: '2026-03-22T00:20:00Z' }))
    vi.stubGlobal('fetch', fetchAlarm)
    const { result, rerender } = renderClues()
    await waitFor(() => expect(result.current.result?.status).toBe('ready'))
    await act(async () => rerender({ id: ALARM_ID, body: { ...request, sources: [...request.sources] }, loading: false }))
    expect(result.current.result?.status).toBe('ready')
    expect(fetchAlarm).toHaveBeenCalledTimes(1)
  })

  it('本体の読み込み中は要求を出さず、開始済みの要求も中断する', () => {
    const fetchAlarm = vi.fn<typeof fetch>(() => new Promise(() => {}))
    vi.stubGlobal('fetch', fetchAlarm)
    const { rerender } = renderClues(true)
    expect(fetchAlarm).not.toHaveBeenCalled()
    rerender({ id: ALARM_ID, body: request, loading: false })
    expect(fetchAlarm).toHaveBeenCalledTimes(1)
    rerender({ id: ALARM_ID, body: request, loading: true })
    expect(fetchAlarm.mock.calls[0][1]?.signal?.aborted).toBe(true)
    expect(fetchAlarm).toHaveBeenCalledTimes(1)
  })

  it('503 では Retry-After を過ぎても自動再試行せず、再読み込みでだけ要求する', async () => {
    vi.useFakeTimers()
    const fetchAlarm = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse({}, 503, { 'Retry-After': '1' }))
      .mockResolvedValue(jsonResponse(ALARM_CLUES))
    vi.stubGlobal('fetch', fetchAlarm)
    const { result } = renderClues()
    await act(async () => {})
    await act(async () => vi.advanceTimersByTimeAsync(60_000))
    expect(fetchAlarm).toHaveBeenCalledTimes(1)
    expect(result.current.result?.status).toBe('busy')
    await act(async () => result.current.reload())
    expect(fetchAlarm).toHaveBeenCalledTimes(2)
    expect(result.current.result?.status).toBe('ready')
  })

  it.each([
    [404, '対象のアラーム区間が見つかりません。'],
    [422, '件数が多すぎます。'],
    [500, 'アラームの手掛かりを読み込めませんでした。'],
  ])('%d の失敗を表示用の文にする', async (status, message) => {
    vi.stubGlobal('fetch', vi.fn(async () => jsonResponse({ detail: '件数が多すぎます。' }, status)))
    const { result } = renderClues()
    await waitFor(() => expect(result.current.result).toEqual({ status: 'error', message }))
  })

  it('窓の時刻が欠けた応答を結果として扱わない', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => jsonResponse({ ...ALARM_CLUES, to_utc: undefined })))
    const { result } = renderClues()
    await waitFor(() => expect(result.current.result?.status).toBe('error'))
  })
})
