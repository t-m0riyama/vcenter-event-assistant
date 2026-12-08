/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useEffect } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { TimeZoneProvider } from '../../datetime/TimeZoneProvider'
import { useTimelineConditionShare } from '../../hooks/timelineConditionShare'
import { emptyViewResponse, installTimelineFetchMock, jsonResponse } from '../../test/timelineViewFixtures'
import { ThemeProvider } from '../../theme/ThemeProvider'
import { TimelinePanel } from './TimelinePanel'

const VC = '11111111-1111-4111-8111-111111111111'
const SNAPSHOT_ID = '00000000-0000-4000-8000-0000000000aa'
const viewRequest = {
  from: '2026-03-10T00:00:00Z',
  to: '2026-03-10T03:00:00Z',
  vcenter_id: VC,
  entity: 'esx01',
  anchor: null,
  min_score: 40,
  sources: ['event', 'alert'],
  metric_threshold_cpu_pct: 90,
  metric_threshold_memory_pct: 88,
  metric_threshold_disk_pct: 75,
  metric_threshold_network_pct: 75,
  item_limit: 500,
}

let latest: unknown = null
function Probe() {
  const share = useTimelineConditionShare()
  useEffect(() => {
    latest = share
  }, [share])
  return null
}

let harness: ReturnType<typeof installTimelineFetchMock>

function show() {
  return render(
    <ThemeProvider>
      <TimeZoneProvider>
        <TimelinePanel onError={vi.fn()} />
        <Probe />
      </TimeZoneProvider>
    </ThemeProvider>,
  )
}

async function answer(index: number, response: Response) {
  await waitFor(() => expect(harness.calls.length).toBeGreaterThan(index))
  await act(async () => harness.calls[index].resolve(response))
}

beforeEach(() => {
  window.history.replaceState(null, '', '/#/timeline')
})

afterEach(() => {
  vi.unstubAllGlobals()
  window.history.replaceState(null, '', '/')
})

describe('タイムラインが読み込み済みの条件をほかのタブへ渡す（Issue #549）', () => {
  it('読み込むまでは none、読み込むと読み込んだ要求の期間（UTC の端点）を loaded で渡す。パネルが外れても残る', async () => {
    harness = installTimelineFetchMock({ vcenters: [{ id: VC, name: 'vc-main' }] })
    vi.stubGlobal('fetch', vi.fn(harness.fetchMock))
    const view = show()
    expect(latest).toEqual({ status: 'none' })
    await answer(0, jsonResponse(emptyViewResponse()))
    const body = harness.calls[0].body
    await waitFor(() => expect(latest).toMatchObject({ status: 'loaded' }))
    expect(latest).toEqual({
      status: 'loaded',
      condition: {
        from: new Date(String(body.from)).toISOString(),
        to: new Date(String(body.to)).toISOString(),
        vcenterId: (body.vcenter_id as string | null) ?? '',
        entity: '',
        entityMoid: null,
        anchor: null,
      },
    })
    // タイムラインのパネルが外れても、ほかのタブは読める
    view.unmount()
    latest = null
    render(<Probe />)
    expect(latest).toMatchObject({ status: 'loaded' })
  })

  it('読み込みに失敗すると none に戻す', async () => {
    harness = installTimelineFetchMock()
    vi.stubGlobal('fetch', vi.fn(harness.fetchMock))
    show()
    await answer(0, jsonResponse(emptyViewResponse()))
    await waitFor(() => expect(latest).toMatchObject({ status: 'loaded' }))
    fireEvent.click(screen.getByRole('button', { name: '更新' }))
    await answer(1, new Response('boom', { status: 500 }))
    await waitFor(() => expect(latest).toEqual({ status: 'none' }))
  })

  it('保存結果を表示している間は saved を渡す', async () => {
    const item = {
      snapshot_id: SNAPSHOT_ID,
      from: viewRequest.from,
      to: viewRequest.to,
      operator_note: '結果つきメモ',
      timestamp_utc: '2026-03-10T03:30:00Z',
      build_request_payload: { from: viewRequest.from, to: viewRequest.to, vcenter_id: VC },
      has_result: true,
      view_request: viewRequest,
    }
    harness = installTimelineFetchMock({ snapshots: [item] })
    harness.extra.set(`/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}`, () =>
      jsonResponse({ ...item, result: emptyViewResponse({ from_utc: viewRequest.from, to_utc: viewRequest.to }) }))
    vi.stubGlobal('fetch', vi.fn(harness.fetchMock))
    show()
    await answer(0, jsonResponse(emptyViewResponse()))
    fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
    fireEvent.click(await screen.findByRole('button', { name: '結果つきメモ' }))
    await screen.findByRole('note', { name: '保存結果を表示中' })
    await waitFor(() => expect(latest).toEqual({ status: 'saved' }))
  })
})
