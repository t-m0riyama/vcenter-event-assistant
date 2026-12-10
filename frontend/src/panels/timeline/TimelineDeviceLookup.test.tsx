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
  render(
    <TimelineDeviceLookup
      vcenterId={vcenterId} deviceId="naa.600A" at={at} hostMoid={hostMoid} timeZone={timeZone} describedBy="t e d w"
    />,
  )
  return fetch
}

/** 折りたたみ（「ほか n 件を表示」）の外に出している項目の文。 */
function shownItems(list: HTMLElement) {
  return Array.from(list.querySelectorAll(':scope > li')).map((item) => item.textContent)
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
    // 読み上げで、どの検知の照会か分かるよう、同じカードの「説明」と同じ説明を付ける。
    expect(screen.getByText('このデバイスのデータストアと VM', { selector: 'summary' }))
      .toHaveAttribute('aria-describedby', 't e d w')
    fireEvent.click(screen.getByText('このデバイスのデータストアと VM'))
    fireEvent.click(screen.getByText('このデバイスのデータストアと VM'))
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
  })

  it('ホストが分からない検知はホストを渡さず、VM の見出しを絞らない。多い VM は 10 件を出して残りを畳む', async () => {
    const vms = Array.from({ length: 200 }, (_, index) => ({ moid: `vm-${index}`, name: `vm-${index}` }))
    const fetch = show({ ...response, host_moid: null, vms: { items: vms, total: 230 } }, null)
    open()
    await within(details()).findByText('ds-a')
    expect(new URL(fetch.mock.calls[0][0], 'http://localhost').searchParams.has('host_moid')).toBe(false)
    const box = within(details())
    expect(box.getByText('VM（230 件）')).toBeInTheDocument()
    const list = box.getByRole('list', { name: 'VM（230 件）' })
    expect(shownItems(list)).toEqual(vms.slice(0, 10).map((vm) => vm.name))
    const more = box.getByText('ほか 190 件を表示', { selector: 'summary' })
    expect(more.closest('details')!.querySelectorAll('li')).toHaveLength(190)
    expect(box.getByText('ほか 30 件は一覧に出していません（一覧は 200 件まで）。')).toBeInTheDocument()
    // 中の折りたたみの開閉は、照会の開き直しとして数えない（読み直さない）。
    fireEvent.click(more)
    fireEvent(more.closest('details')!, new Event('toggle'))
    await Promise.resolve()
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(box.getByText('VM（230 件）')).toBeInTheDocument()
  })

  it('多いデータストアも 10 件を出して残りを畳む', async () => {
    const datastores = Array.from({ length: 15 }, (_, index) => ({
      moid: `datastore-${index}`, name: `ds-${String(index).padStart(2, '0')}`, scope: 'shared', valid_from: since, valid_to: null,
    }))
    show({ ...response, datastores })
    open()
    const box = within(details())
    const list = await box.findByRole('list', { name: 'データストア（15 件）' })
    expect(shownItems(list)).toEqual(datastores.slice(0, 10).map((datastore) => datastore.name))
    expect(box.getByText('ほか 5 件を表示', { selector: 'summary' }).closest('details')!.querySelectorAll('li'))
      .toHaveLength(5)
  })

  // データストアの状態とデータストアの件数の組。データストアが 0 件なら API は VM を照会しない（vms は空）ので、
  // VM の状態がどれでも VM の欄（見出し・「VM の記録はありません」・VM の注記）を出さない。
  const vmStates = [
    { vm_status: 'ok' },
    { vm_status: 'stale' },
    { vm_status: 'not_recorded', vms_recorded_since: since },
  ]
  const noDatastores = [
    [{ datastore_status: 'not_recorded', datastores_recorded_since: since },
      `この時点では、データストアと LUN の対応をまだ記録していません（記録は ${time(since)} から）。`],
    [{ datastore_status: 'not_recorded', datastores_recorded_since: null },
      'データストアと LUN の対応は、まだ記録していません。'],
    [{ datastore_status: 'unknown_device' },
      'この時点で、このデバイスが載っているデータストアの記録はありません。'],
    [{ datastore_status: 'host_required', host_moid: null },
      'このデバイスはホストごとに区別して記録しています。検知のホストが分からないため、データストアを引けません。'],
    // 記録が止まっていた時点で対応の行が無い。「無い」とは言えないので、分からないとだけ書く。
    [{ datastore_status: 'stale' },
      `記録が止まっていたため、この時点でこのデバイスが載っていたデータストアは分かりません（最後の成功 ${time(last)}）。`],
    [{ datastore_status: 'stale', datastores_last_success_at: null },
      '記録が止まっていたため、この時点でこのデバイスが載っていたデータストアは分かりません。'],
  ] as const
  it.each(noDatastores.flatMap(([datastore, text]) => vmStates.map((vm) => [{ ...datastore, ...vm }, text] as const)))(
    'データストアが 0 件のときは、状態ごとに事実の 1 文だけを出し、データストアと VM の欄を出さない（%o）',
    async (overrides, text) => {
      show({ ...response, ...overrides, datastores: [], vms: { items: [], total: 0 } })
      open()
      const box = within(details())
      expect(await box.findByText(text)).toBeInTheDocument()
      expect(box.queryByText(/データストア（/)).toBeNull()
      expect(box.queryByText(/VM/, { ignore: 'summary, script, style' })).toBeNull()
      expect(box.queryAllByRole('listitem')).toHaveLength(0)
      expect(box.getAllByText(/./, { selector: 'p.hint' })).toHaveLength(1)
    },
  )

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

  it('VM の関係の記録が止まっていた時点で VM が 0 件なら、残っている記録の話として出す', async () => {
    show({ ...response, vm_status: 'stale', vms: { items: [], total: 0 } })
    open()
    const box = within(details())
    expect(await box.findByText('残っている記録では、これらのデータストアを使う VM はありません。')).toBeInTheDocument()
    expect(box.queryByText('この時点で、これらのデータストアを使う VM の記録はありません。')).toBeNull()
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
    // 開き直しは別の取得として扱う。前の結果の文と「表示中の一覧は…」を残さない。
    expect(box.queryByText('この時点で、このデバイスが載っているデータストアの記録はありません。')).toBeNull()
    expect(box.queryByText(/表示中の一覧は/)).toBeNull()
    // 再試行のボタンは、カードごとに見分けられるようデバイス ID を名前に入れる。
    fireEvent.click(box.getByRole('button', { name: 'データストアと VM を再試行（naa.600a）' }))
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(3))
  })
})
