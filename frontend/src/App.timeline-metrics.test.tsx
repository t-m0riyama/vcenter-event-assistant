/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('./panels/metrics/MetricsPanel', async (importOriginal) => {
  const { MetricsPanel } = await importOriginal<typeof import('./panels/metrics/MetricsPanel')>()
  return {
    MetricsPanel: (props: Parameters<typeof MetricsPanel>[0]) => (
      <>
        <pre data-testid="metrics-replay">{JSON.stringify(props.snapshotReplay ?? null)}</pre>
        {props.snapshotReplay && 'focus' in props.snapshotReplay && props.snapshotReplay.focus.metricKey?.startsWith('vm.')
          ? <MetricsPanel {...props} /> : null}
      </>
    ),
  }
})

import App from './App'
import { emptyViewResponse, jsonResponse } from './test/timelineViewFixtures'

const VC = '11111111-1111-4111-8111-111111111111'

function tabNav(): HTMLElement {
  return document.querySelector('nav.tabs') as HTMLElement
}

describe('App: タイムラインからグラフへ', () => {
  beforeEach(() => {
    localStorage.clear()
    window.history.replaceState(null, '', '/#/timeline')
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        if (url.includes('/api/config')) {
          return Promise.resolve(
            jsonResponse({ event_retention_days: 7, metric_retention_days: 7, perf_sample_interval_seconds: 300 }),
          )
        }
        if (url.endsWith('/api/incident-timeline/view') && init?.method === 'POST') {
          return Promise.resolve(
            jsonResponse(
              emptyViewResponse({
                items: [
                  {
                    id: 'event:1',
                    kind: 'event',
                    timestamp_utc: '2026-03-22T00:10:00Z',
                    end_utc: '2026-03-22T00:14:00Z',
                    level: 'warning',
                    title: 'VmPoweredOffEvent',
                    entity_name: 'esx01',
                    vcenter_id: VC,
                    vcenter_name: 'vc-main',
                    count: 2,
                    ref: {},
                  },
                ],
                total_items: 1,
              }),
            ),
          )
        }
        return Promise.resolve(new Response('not found', { status: 404 }))
      }),
    )
  })
  afterEach(() => vi.unstubAllGlobals())

  it('行の「グラフで開く」でグラフのタブに移り、期間・vCenter・起点の目印が渡る', async () => {
    render(<App />)
    const row = await screen.findByRole('button', { name: /VmPoweredOffEvent/ }, { timeout: 10_000 })
    fireEvent.click(row)
    const region = await screen.findByRole('region', { name: /VmPoweredOffEvent の詳細/ })
    fireEvent.click(within(region).getByRole('button', { name: 'グラフ' }))
    await waitFor(() => expect(window.location.hash).toBe('#/metrics'))
    expect(within(tabNav()).getByRole('button', { name: 'グラフ' })).toHaveClass('active')
    const replay = JSON.parse((await screen.findByTestId('metrics-replay', {}, { timeout: 10_000 })).textContent!)
    expect(replay).toEqual({
      focus: {
        from: '2026-03-21T23:40:00.000Z',
        to: '2026-03-22T00:44:00.000Z',
        vcenterId: VC,
        markerUtc: '2026-03-22T00:10:00.000Z',
      },
      nonce: 1,
    })
  })

  it('同名の VM のうち選んだ moid・指標・ピークを渡してグラフを開く', async () => {
    const { peak, metricsRequests } = mockHostTopVms()
    render(<App />)
    const target = await screen.findByRole('region', { name: '絞った対象の影響範囲と変更' }, { timeout: 10_000 })
    const vm = await within(target).findByRole('button', { name: 'worker（vm-42）の CPU Ready をグラフで開く' }, { timeout: 10_000 })
    expect(vm).toHaveTextContent('vm-42')
    expect(within(target).getByRole('region', { name: '負荷の高い VM' })).toContainElement(vm)
    fireEvent.click(vm)
    await waitFor(() => expect(window.location.hash).toBe('#/metrics'))
    expect(JSON.parse((await screen.findByTestId('metrics-replay', {}, { timeout: 10_000 })).textContent!)).toEqual({
      focus: {
        from: '2026-03-21T23:40:00.000Z', to: '2026-03-22T00:40:00.000Z',
        vcenterId: VC, entityMoid: 'vm-42', entityName: 'worker', metricKey: 'vm.cpu.ready_pct', markerUtc: peak,
      },
      nonce: 1,
    })
    await waitFor(() => expect(metricsRequests().at(-1)?.get('entity_moid')).toBe('vm-42'))
    const query = metricsRequests().at(-1)!
    expect(query.get('metric_key')).toBe('vm.cpu.ready_pct')
    expect(query.get('vcenter_id')).toBe(VC)
  })

  it('対象の欄で「すべて」を選ぶと同じ指標と期間で全 VM の系列に戻り、全 VM が候補に出る', async () => {
    const { metricsRequests } = mockHostTopVms()
    render(<App />)
    fireEvent.click(await screen.findByRole('button', { name: 'worker（vm-42）の CPU Ready をグラフで開く' }, { timeout: 10_000 }))
    const target = await screen.findByRole('combobox', { name: '対象' })
    await waitFor(() => expect(target).toHaveValue('vm-42'))
    expect(within(target).getByRole('option', { selected: true })).toHaveTextContent('worker（vm-42）')
    await waitFor(() => expect(metricsRequests().at(-1)?.get('entity_moid')).toBe('vm-42'))
    expect(await screen.findByText('条件一致: 1 件（表示: 1 件まで）')).toBeVisible()
    const filtered = Object.fromEntries(metricsRequests().at(-1)!)
    fireEvent.change(target, { target: { value: '' } })
    await waitFor(() => expect(metricsRequests().at(-1)?.has('entity_moid')).toBe(false))
    delete filtered.entity_moid
    expect(Object.fromEntries(metricsRequests().at(-1)!)).toEqual(filtered)
    expect(await screen.findByText('条件一致: 2 件（表示: 2 件まで）')).toBeVisible()
    expect(target).toHaveValue('')
    // 同じ名前の VM は moid で見分ける
    await waitFor(() => expect(within(target).getAllByRole('option').map((o) => o.textContent))
      .toEqual(['すべて', 'worker（vm-41）', 'worker（vm-42）']))
  })

  it('VM の応答待ちに解除しても、遅れて届いた絞り込み結果に戻らない', async () => {
    const { metricsRequests, finishFilteredRequest } = mockHostTopVms({ holdFiltered: true })
    render(<App />)
    fireEvent.click(await screen.findByRole('button', { name: 'worker（vm-42）の CPU Ready をグラフで開く' }, { timeout: 10_000 }))
    const target = await screen.findByRole('combobox', { name: '対象' }, { timeout: 10_000 })
    await waitFor(() => expect(metricsRequests().at(-1)?.get('entity_moid')).toBe('vm-42'))
    fireEvent.change(target, { target: { value: '' } })
    expect(await screen.findByText('条件一致: 2 件（表示: 2 件まで）')).toBeVisible()
    expect(metricsRequests().at(-1)?.get('metric_key')).toBe('vm.cpu.ready_pct')
    await act(async () => finishFilteredRequest())
    expect(screen.getByText('条件一致: 2 件（表示: 2 件まで）')).toBeVisible()
  })

  it('VM の指標間は絞り込みを保ち、ホストの指標を選ぶと解除する', async () => {
    const { metricsRequests } = mockHostTopVms({ metricKeys: ['vm.cpu.costop_pct'] })
    render(<App />)
    fireEvent.click(await screen.findByRole('button', { name: 'worker（vm-42）の CPU Ready をグラフで開く' }, { timeout: 10_000 }))
    await waitFor(() => expect(metricsRequests().at(-1)?.get('entity_moid')).toBe('vm-42'))
    const key = screen.getByLabelText('メトリクスキー')
    fireEvent.change(key, { target: { value: 'vm.cpu.costop_pct' } })
    await waitFor(() => expect(metricsRequests().at(-1)?.get('metric_key')).toBe('vm.cpu.costop_pct'))
    expect(metricsRequests().at(-1)?.get('entity_moid')).toBe('vm-42')
    expect(screen.getByRole('combobox', { name: '対象' })).toHaveValue('vm-42')
    fireEvent.change(key, { target: { value: 'host.cpu.usage_pct' } })
    await waitFor(() => expect(metricsRequests().at(-1)?.get('metric_key')).toBe('host.cpu.usage_pct'))
    expect(metricsRequests().at(-1)?.has('entity_moid')).toBe(false)
    expect(screen.getByRole('combobox', { name: '対象' })).toHaveValue('')
  })
})

function mockHostTopVms({ holdFiltered = false, metricKeys = [] as string[] } = {}) {
  const pendingFiltered: Array<() => void> = []
  window.history.replaceState(null, '', `/#/timeline?vcenter_id=${VC}&entity_moid=host-1&from=2026-03-22T00:00:00Z&to=2026-03-22T01:00:00Z`)
  localStorage.setItem('vea.displayTimeZone', 'UTC')
  const peak = '2026-03-22T00:10:00Z'
  const queries: URLSearchParams[] = []
  const fetch = vi.mocked(globalThis.fetch)
  const baseFetch = fetch.getMockImplementation()!
  fetch.mockImplementation((input, init) => {
    const url = new URL(String(input), 'http://test')
    if (url.pathname === '/api/inventory/top-vms') {
      expect(Object.fromEntries(url.searchParams)).toEqual({
        vcenter_id: VC, host_moid: 'host-1', from: '2026-03-22T00:00:00.000Z', to: '2026-03-22T01:00:00.000Z',
      })
      const row = { name: 'worker', peak_at_utc: peak, points: 2 }
      return Promise.resolve(jsonResponse({
        host_moid: 'host-1', is_host: true, host_peaks: [],
        metrics: [{
          metric_key: 'vm.cpu.ready_pct',
          vms: [{ ...row, vm_moid: 'vm-41', peak_value: 9 }, { ...row, vm_moid: 'vm-42', peak_value: 7 }],
        }],
      }))
    }
    // カタログ・キー一覧が VM の指標を返さなくても、選んだ指標を表示できる。
    if (url.pathname === '/api/metrics/keys') return Promise.resolve(jsonResponse({ metric_keys: metricKeys }))
    if (url.pathname === '/api/vcenters') return Promise.resolve(jsonResponse([]))
    if (url.pathname === '/api/metrics') {
      queries.push(url.searchParams)
      const entity = url.searchParams.get('entity_moid')
      const points = ['vm-41', 'vm-42'].filter((moid) => !entity || moid === entity).map((moid) => ({
        sampled_at: peak, entity_moid: moid, entity_name: 'worker',
        metric_key: 'vm.cpu.ready_pct', vcenter_id: VC, value: 7,
      }))
      const response = jsonResponse({ points, total: points.length })
      if (entity && holdFiltered) {
        return new Promise<Response>((resolve) => pendingFiltered.push(() => resolve(response)))
      }
      return Promise.resolve(response)
    }
    return baseFetch(input, init)
  })
  return { peak, metricsRequests: () => queries, finishFilteredRequest: () => pendingFiltered.forEach((finish) => finish()) }
}
