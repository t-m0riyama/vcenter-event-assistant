import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { jsonResponse } from '../../test/timelineViewFixtures'
import { TimelineDeviceLookup } from './TimelineDeviceLookup'

const at = '2026-03-22T00:05:00Z'
const since = '2026-03-21T00:00:00Z'
const last = '2026-03-22T00:00:00Z'
const timeZone = 'UTC'
const vcenterId = '11111111-1111-4111-8111-111111111111'
const time = (value: string) => formatIsoInTimeZone(value, timeZone)

const response = {
  vcenter_id: vcenterId, device_id: 'naa.600a', host_moid: 'host-1', at,
  datastore_status: 'ok', datastores_recorded_since: since, datastores_last_success_at: last,
  datastores: [
    { moid: 'datastore-1', name: 'ds-a', scope: 'shared', valid_from: since, valid_to: null },
    { moid: 'datastore-2', name: null, scope: 'local', valid_from: since, valid_to: null },
  ],
  vm_status: 'ok', vms_recorded_since: since,
  vms: { items: [{ moid: 'vm-1', name: 'vm-a' }, { moid: 'vm-2', name: null }], total: 2 },
}

function show(body: Record<string, unknown>, hostMoid: string | null = 'host-1') {
  const fetch = vi.fn<(url: string) => Promise<Response>>(async () => jsonResponse(body))
  vi.stubGlobal('fetch', fetch)
  render(<TimelineDeviceLookup vcenterId={vcenterId} deviceId="naa.600A" at={at} hostMoid={hostMoid} timeZone={timeZone} />)
  return fetch
}

function details() {
  return screen.getByText('このデバイスのデータストアと VM', { selector: 'summary' }).closest('details')!
}

function open() {
  fireEvent.click(screen.getByText('このデバイスのデータストアと VM'))
}

afterEach(() => vi.unstubAllGlobals())

describe('TimelineDeviceLookup', () => {
  it('開いたときだけ、検知の時刻とホストで照会し、データストアと VM を出す。開き直したら読み直す', async () => {
    const fetch = show(response)
    expect(fetch).not.toHaveBeenCalled()
    open()
    await within(details()).findByText('ds-a')
    const url = new URL(fetch.mock.calls[0][0], 'http://localhost')
    expect(url.pathname).toBe('/api/inventory/storage/device-lookup')
    expect(Object.fromEntries(url.searchParams)).toEqual({
      vcenter_id: vcenterId, device_id: 'naa.600A', at, host_moid: 'host-1',
    })
    const box = within(details())
    expect(box.getByText('データストア（2 件）')).toBeInTheDocument()
    // 名前の記録が無いデータストア・VM は moid で出す。ホストで区別するデバイスはそれと分かるように添える。
    expect(box.getByText('datastore-2（検知のホストで区別するデバイス）')).toBeInTheDocument()
    expect(box.getByText('このホストの VM（2 件）')).toBeInTheDocument()
    expect(box.getAllByRole('listitem').map((item) => item.textContent)).toEqual([
      'ds-a', 'datastore-2（検知のホストで区別するデバイス）', 'vm-a', 'vm-2',
    ])
    expect(box.getByText(`時点: ${time(at)}（検知の最初の時刻。`, { exact: false })).toBeInTheDocument()
    fireEvent.click(screen.getByText('このデバイスのデータストアと VM'))
    fireEvent.click(screen.getByText('このデバイスのデータストアと VM'))
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
  })

  it('ホストが分からない検知はホストを渡さず、VM の見出しを絞らない。上限を超えた VM は件数で出す', async () => {
    const vms = Array.from({ length: 200 }, (_, index) => ({ moid: `vm-${index}`, name: `vm-${index}` }))
    const fetch = show({ ...response, host_moid: null, vms: { items: vms, total: 230 } }, null)
    open()
    await within(details()).findByText('ds-a')
    expect(new URL(fetch.mock.calls[0][0], 'http://localhost').searchParams.has('host_moid')).toBe(false)
    const box = within(details())
    expect(box.getByText('VM（230 件）')).toBeInTheDocument()
    expect(box.getByText('ほか 30 件')).toBeInTheDocument()
  })

  it.each([
    [{ datastore_status: 'not_recorded', datastores: [], datastores_recorded_since: since },
      [`この時点では、データストアと LUN の対応をまだ記録していません（記録は ${time(since)} から）。`]],
    [{ datastore_status: 'not_recorded', datastores: [], datastores_recorded_since: null },
      ['データストアと LUN の対応は、まだ記録していません。']],
    [{ datastore_status: 'unknown_device', datastores: [] },
      ['この時点で、このデバイスが載っているデータストアの記録はありません。']],
    [{ datastore_status: 'host_required', datastores: [], host_moid: null },
      ['このデバイスはホストごとに区別して記録しています。検知のホストが分からないため、データストアを引けません。']],
  ])('データストアを引けないときは、状態ごとに事実だけを出し、VM の欄を出さない（%o）', async (overrides, texts) => {
    show({ ...response, ...overrides })
    open()
    const box = within(details())
    for (const text of texts) expect(await box.findByText(text)).toBeInTheDocument()
    expect(box.queryByText(/VM（/)).toBeNull()
    expect(box.queryAllByRole('listitem')).toHaveLength(0)
  })

  it('記録が止まっていた時点は、残っている記録を出して注記を添える', async () => {
    show({ ...response, datastore_status: 'stale', vm_status: 'stale' })
    open()
    const box = within(details())
    expect(await box.findByText(
      `この時点では、データストアと LUN の対応の記録が止まっていました（最後の成功 ${time(last)}）。その時点までの記録を出しています。`,
    )).toBeInTheDocument()
    expect(box.getByText('この時点では、VM とデータストアの関係の記録が止まっていました。その時点までの記録を出しています。'))
      .toBeInTheDocument()
    expect(box.getByText('ds-a')).toBeInTheDocument()
    expect(box.getByText('vm-a')).toBeInTheDocument()
  })

  it('VM の関係を記録する前の時点と、VM が 0 件の時点を読み分ける', async () => {
    show({ ...response, vm_status: 'not_recorded', vms_recorded_since: since, vms: { items: [], total: 0 } })
    open()
    const box = within(details())
    expect(await box.findByText(`この時点では、VM とデータストアの関係をまだ記録していません（記録は ${time(since)} から）。`))
      .toBeInTheDocument()
    expect(box.queryByText(/この時点で、これらのデータストアを使う VM の記録はありません/)).toBeNull()
  })

  it('VM が 0 件なら、そう出す', async () => {
    show({ ...response, vms: { items: [], total: 0 } })
    open()
    expect(await within(details()).findByText('この時点で、これらのデータストアを使う VM の記録はありません。'))
      .toBeInTheDocument()
  })

  it('読めなかったら失敗と再試行を出し、前の結果があっても失敗を隠さない', async () => {
    const fetch = vi.fn<(url: string) => Promise<Response>>()
      .mockResolvedValueOnce(jsonResponse({ ...response, datastore_status: 'unknown_device', datastores: [] }))
      .mockResolvedValue(jsonResponse({ detail: 'boom' }, 500))
    vi.stubGlobal('fetch', fetch)
    render(<TimelineDeviceLookup vcenterId={vcenterId} deviceId="naa.600a" at={at} hostMoid="host-1" timeZone={timeZone} />)
    open()
    const box = within(details())
    await box.findByText('この時点で、このデバイスが載っているデータストアの記録はありません。')
    // 閉じて開き直すと読み直す。読み直しが失敗したら、前の結果が「記録なし」でも失敗と再試行を出す。
    fireEvent.click(screen.getByText('このデバイスのデータストアと VM'))
    fireEvent.click(screen.getByText('このデバイスのデータストアと VM'))
    expect(await box.findByRole('alert')).toBeInTheDocument()
    fireEvent.click(box.getByRole('button', { name: 'データストアと VM を再試行' }))
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(3))
  })
})
