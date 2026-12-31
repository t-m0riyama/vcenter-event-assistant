import { act, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiGet } from '../../api'
import { TimeZoneContext } from '../../datetime/timeZoneContext'
import { EntityStateSection } from './EntityStateSection'
import { PNIC_UNVERIFIED_NOTE } from './entityStates'
import type { EntityKind } from '../../routing/entityHash'

vi.mock('../../api', async (importOriginal) => ({ ...await importOriginal<typeof import('../../api')>(), apiGet: vi.fn() }))

const VC = '11111111-1111-4111-8111-111111111111'
const PERIOD = { from: '2026-12-09T00:00:00.000Z', to: '2026-12-09T06:00:00.000Z' }
const LAST = '2026-12-09T05:56:00Z'
const recording = (overrides: Record<string, unknown> = {}) => ({
  status: 'ok', first_success_at: '2026-12-01T00:00:00Z', last_started_at: '2026-12-09T05:55:00Z', last_success_at: LAST,
  last_failure_at: null, last_error: null, last_warning: null, last_warning_at: null, ...overrides,
})
const NEVER = { first_success_at: null, last_started_at: null, last_success_at: null }
const target = { moid: 'host-10', entity_type: 'HostSystem', name: 'esx-01' }
const link = (overrides: Record<string, unknown> = {}) => ({
  link: 'up', speed_mb: 10_000, duplex: true, configured_speed_mb: null, configured_duplex: null, max_speed_mb: 10_000, ...overrides,
})
const DOWN = link({ link: 'down', speed_mb: null, duplex: null })
const nic = (element: string, value: unknown = link(), overrides: Record<string, unknown> = {}) => ({
  key: 'host.pnic', key_label: '物理 NIC のリンク', element, value, truncated: false, verified_at: LAST, carried_over: false, ...overrides,
})
const change = (old_value: unknown, new_value: unknown, overrides: Record<string, unknown> = {}) => ({
  id: 1, vcenter_id: VC, entity_moid: 'host-10', entity_type: 'HostSystem', entity_name: 'esx-01',
  key: 'host.pnic', key_label: '物理 NIC のリンク', element: 'vmnic0', kind: 'change', old_value, new_value, truncated: false,
  occurred_at: null, changed_after: '2026-12-09T02:00:00Z', observed_at: '2026-12-09T02:10:00Z', ...overrides,
})

type Pnic = { rec?: Record<string, unknown>; items?: unknown[] | Error; changes?: unknown[]; base?: Record<string, unknown> | Error | 'pending' }
/** 物理 NIC の要求だけに答える。ほかのキーの記録は、いつも正常で空（``base`` で上書き）。 */
function route({ rec = recording(), items = [], changes = [], base = recording() }: Pnic) {
  vi.mocked(apiGet).mockImplementation(async (path: string) => {
    const url = new URL(String(path), 'http://x')
    const pnic = url.searchParams.get('key') === 'host.pnic'
    if (!pnic && base instanceof Error) throw base
    if (!pnic && base === 'pending') return new Promise(() => {})
    const common = { ...(pnic ? rec : base as Record<string, unknown>), target }
    if (url.pathname.endsWith('/entity-state-changes')) {
      const rows = pnic ? changes : []
      return { ...common, recorded_since: common.first_success_at, items: rows, total: rows.length, next_cursor: null }
    }
    if (pnic && items instanceof Error) throw items
    return { ...common, items: pnic ? items : [] }
  })
}
const section = (kind: EntityKind = 'host', refreshRevision = 0) => (
  <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>
    <EntityStateSection vcenterId={VC} moid="host-10" kind={kind} inInventory range="6h" active period={PERIOD} refreshRevision={refreshRevision} />
  </TimeZoneContext.Provider>
)
const renderSection = (kind: EntityKind = 'host') => render(section(kind))
const table = () => screen.findByRole('table', { name: '物理 NIC のリンク' })
const changesRegion = () => screen.findByRole('region', { name: '期間の物理 NIC のリンクの変化' })
/** 折り返さない空白を、ふつうの空白にそろえる。 */
const plain = (text: string | null) => text!.replaceAll('\u00a0', ' ')
const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 30)) })
/** 読めていないのに、正常・無し・変化なしと読める文を出していない。 */
function expectNoReassurance() {
  expect(screen.queryByText(/リンクなし/)).not.toBeInTheDocument()
  expect(screen.queryByText(/物理 NIC のリンクの変化はありません/)).not.toBeInTheDocument()
  expect(screen.queryByText(/NIC (は|が)ありません|0 件|正常/)).not.toBeInTheDocument()
}

beforeEach(() => vi.resetAllMocks())

describe('the current links', () => {
  it('writes the speed, duplex and "no link" in words, in the numeric order of the devices', async () => {
    route({ items: [
      nic('vmnic0'), nic('vmnic1', link({ speed_mb: 1000 })), nic('vmnic10', link({ speed_mb: 2500, max_speed_mb: null })),
      nic('vmnic2', DOWN), nic('vmnic3', link({ speed_mb: 100, duplex: false, configured_speed_mb: 100, configured_duplex: false, max_speed_mb: 100 })),
    ] })
    renderSection()
    const rows = within(await table()).getAllByRole('row').slice(1).map((r) => [...r.children].map((c) => plain(c.textContent)))
    expect(rows).toEqual([
      ['vmnic0', '10 Gbps・全二重', '自動', '10 Gbps'],
      ['vmnic1', '最大より低速1 Gbps・全二重', '自動', '10 Gbps'],
      ['vmnic2', 'リンクなし', '自動', '10 Gbps'],
      ['vmnic3', '要確認100 Mbps・半二重', '100 Mbps・半二重', '100 Mbps'],
      ['vmnic10', '2.5 Gbps・全二重', '自動', '不明'],
    ])
    expect(screen.getByText('物理 NIC: 5 件（リンクあり 4・リンクなし 1）')).toBeInTheDocument()
    // 使っていない NIC はいつもリンクなしなので、警告の印を付けない
    expect(within(await table()).getByText('リンクなし').querySelector('.badge')).toBeNull()
  })

  it('writes a speed of 0 as unknown, and marks neither it nor a link faster than the maximum', async () => {
    route({ items: [
      nic('vmnic0', link({ configured_speed_mb: 0, configured_duplex: false, max_speed_mb: 0 })),
      nic('vmnic1', link({ speed_mb: 25_000 })),
      nic('vmnic2', link({ speed_mb: 0 })),
    ] })
    renderSection()
    const rows = within(await table()).getAllByRole('row').slice(1).map((r) => [...r.children].map((c) => plain(c.textContent)))
    expect(rows).toEqual([
      ['vmnic0', '10 Gbps・全二重', '不明', '不明'],
      ['vmnic1', '25 Gbps・全二重', '自動', '10 Gbps'],
      ['vmnic2', '速度は不明・全二重', '自動', '10 Gbps'],
    ])
  })

  it('names each row by the device, and says the reading has not been verified on a real host', async () => {
    route({ items: [nic('vmnic0')] })
    renderSection()
    expect(within(await table()).getByRole('rowheader', { name: 'vmnic0' })).toBeInTheDocument()
    expect(within((await table()).closest('section')!).getByText(PNIC_UNVERIFIED_NOTE)).toBeInTheDocument()
  })

  it('does not take a value it cannot read for "no link"', async () => {
    route({ items: [nic('vmnic0', { truncated: true, bytes: 5000, hash: 'ab' }, { truncated: true }), nic('vmnic1', { link: 'other' }), nic('vmnic2', link({ speed_mb: null, duplex: null }))] })
    renderSection()
    const cells = within(await table()).getAllByRole('row').slice(1).map((r) => r.children[1].textContent)
    expect(cells).toEqual(['（値が大きいため省略）', '不明', '速度は不明・二重は不明'])
    expect(screen.getByText('物理 NIC: 3 件（リンクあり 1・不明 2）')).toBeInTheDocument()
    expect(await table()).not.toHaveTextContent('リンクなし')
  })

  it('marks the carried-over values with the time last verified, and does not say "no change"', async () => {
    const old = { carried_over: true, verified_at: '2026-12-09T03:00:00Z' }
    route({ items: [nic('vmnic0', link(), old), nic('vmnic1', DOWN, old)] })
    renderSection()
    expect(within((await table()).closest('section')!).getByText('うち 2 件は前回の値です（今回は読めませんでした。最も古いものを最後に確かめた時刻: 12/9/26, 3:00:00 AM）')).toBeInTheDocument()
    expect(within(await table()).getByText('vmnic1').closest('tr')).toHaveTextContent('前回の値')
    expect(await within(await changesRegion()).findByText('このホストの物理 NIC を最後に確かめた時刻（12/9/26, 3:00:00 AM）より後の変化は分かりません。')).toBeInTheDocument()
    expect(screen.queryByText(/物理 NIC のリンクの変化はありません/)).not.toBeInTheDocument()
  })
})

describe('the states of the record are kept apart from "no link" and "no change"', () => {
  it('says only that the record is disabled, with the setting, even if old values and changes remain', async () => {
    route({ rec: recording({ status: 'disabled' }), items: [nic('vmnic0', DOWN)], changes: [change(link(), DOWN)] })
    renderSection()
    expect(await screen.findByText('物理 NIC のリンクの記録は無効です（INVENTORY_STATE_PNIC_ENABLED）。')).toBeInTheDocument()
    await settle()
    expect(screen.queryByRole('table', { name: '物理 NIC のリンク' })).not.toBeInTheDocument()
    expect(screen.queryByRole('region', { name: '期間の物理 NIC のリンクの変化' })).not.toBeInTheDocument()
    expectNoReassurance()
  })

  it('does not blame the setting of the NICs when the whole state collection is stopped (e.g. the vCenter is disabled)', async () => {
    route({ rec: recording({ status: 'disabled', ...NEVER }), base: recording({ status: 'disabled' }) })
    renderSection()
    expect(await screen.findByText('物理 NIC のリンクの記録は無効です（状態の収集を止めているため）。')).toBeInTheDocument()
    expect(screen.queryByText(/INVENTORY_STATE_PNIC_ENABLED/)).not.toBeInTheDocument()
  })

  it.each([
    ['are still loading', 'pending' as const],
    ['cannot be fetched', new Error('boom')],
  ])('gives no reason for the disabled record while the other states %s', async (_name, base) => {
    route({ rec: recording({ status: 'disabled', ...NEVER }), base })
    renderSection()
    expect(await screen.findByText('物理 NIC のリンクの記録は無効です。')).toBeInTheDocument()
    await settle()
    expect(screen.queryByText(/INVENTORY_STATE_PNIC_ENABLED|状態の収集を止めている/)).not.toBeInTheDocument()
    // 値を出していないので、読み方の注記も出さない
    expect(screen.queryByText(PNIC_UNVERIFIED_NOTE)).not.toBeInTheDocument()
  })

  it.each([
    ['never read', null, '物理 NIC のリンクはまだ読めていません。'],
    ['failing since the start', '2026-12-09T05:58:00Z', '物理 NIC のリンクはまだ読めていません。最後の読み取り（12/9/26, 5:58:00 AM）は失敗しました。'],
  ])('says nothing has been read yet (%s)', async (_name, last_failure_at, text) => {
    route({ rec: recording({ status: 'not_recorded', ...NEVER, last_failure_at }) })
    renderSection()
    expect(await screen.findByText(text)).toBeInTheDocument()
    expect(await within(await changesRegion()).findByText('物理 NIC のリンクをまだ読めていないので、変化は分かりません。')).toBeInTheDocument()
    expectNoReassurance()
  })

  it('says the last read failed and from when the changes are unknown (the rows are not marked as carried over then)', async () => {
    route({ rec: recording({ last_failure_at: '2026-12-09T05:58:00Z' }), items: [nic('vmnic0')] })
    renderSection()
    expect(await screen.findByText('最後の物理 NIC の読み取り（12/9/26, 5:58:00 AM）は失敗しました。値は最後に成功した読み取り（12/9/26, 5:56:00 AM）のものです。')).toBeInTheDocument()
    expect(await within(await changesRegion()).findByText('最後に成功した読み取り（12/9/26, 5:56:00 AM）より後の変化は分かりません。')).toBeInTheDocument()
    expectNoReassurance()
  })

  it('says this host has not been read when the other hosts were (not that it has no NIC)', async () => {
    route({ items: [] })
    renderSection()
    expect(await screen.findByText('このホストの物理 NIC は読めていません。NIC が無いという意味ではありません。')).toBeInTheDocument()
    expect(await within(await changesRegion()).findByText('このホストの物理 NIC を読めていないので、変化は分かりません。')).toBeInTheDocument()
    expect(screen.queryByText(/リンクの変化はありません|リンクなし|0 件/)).not.toBeInTheDocument()
  })

  it('does not say "no change" when the current links cannot be fetched, and keeps the other states', async () => {
    route({ items: new Error('boom') })
    renderSection()
    expect(await screen.findByRole('button', { name: '物理 NIC のリンクを再試行' })).toBeInTheDocument()
    expect(await within(await changesRegion()).findByText('物理 NIC の今の値を取得できないので、変化が無かったかは分かりません。')).toBeInTheDocument()
    expect(screen.getByText('この期間に記録した状態の変化はありません。')).toBeInTheDocument()
    expectNoReassurance()
  })
})

describe('the changes of the period', () => {
  it('stops saying "no change" when only the re-read of the current links fails (the kept rows are old)', async () => {
    route({ items: [nic('vmnic0')] })
    const view = renderSection()
    expect(await screen.findByText('この期間に記録した物理 NIC のリンクの変化はありません。')).toBeInTheDocument()
    route({ items: new Error('boom') })
    view.rerender(section('host', 1))
    expect(await screen.findByRole('button', { name: '物理 NIC のリンクを再試行' })).toBeInTheDocument()
    expect(within(await table()).getByText('vmnic0')).toBeInTheDocument()
    expect(await within(await changesRegion()).findByText('物理 NIC の今の値を取得できないので、変化が無かったかは分かりません。')).toBeInTheDocument()
    expect(screen.queryByText(/物理 NIC のリンクの変化はありません/)).not.toBeInTheDocument()
  })

  it('says from when the changes are recorded, and that a new NIC does not appear in them', async () => {
    route({ rec: recording({ first_success_at: '2026-12-09T01:00:00Z' }), items: [nic('vmnic0')] })
    renderSection()
    const region = within(await changesRegion())
    expect(await region.findByText('物理 NIC のリンクの変化の記録は 12/9/26, 1:00:00 AM からです。それより前の変化は分かりません。')).toBeInTheDocument()
    expect(region.getByText('新しく見つかった NIC は、変化に出ません。')).toBeInTheDocument()
    expect(within(screen.getByRole('region', { name: '期間の状態の変化' })).queryByText(/新しく見つかった/)).not.toBeInTheDocument()
  })

  it('writes the values before and after, apart from the other state changes', async () => {
    route({ items: [nic('vmnic0', link({ speed_mb: 1000 }))], changes: [
      change(link(), link({ speed_mb: 1000 }), { id: 4 }),
      change(link({ speed_mb: 1000 }), link({ speed_mb: 1000, duplex: false }), { id: 3, element: 'vmnic1' }),
      change(link(), DOWN, { id: 2, element: 'vmnic2' }),
      change(DOWN, null, { id: 1, element: 'vmnic3', kind: 'removed' }),
    ] })
    renderSection()
    const items = within(await within(await changesRegion()).findByRole('list')).getAllByRole('listitem').map((li) => plain(li.textContent).split(/12\/9\/26, 2:10:00 AM\s*/)[1])
    expect(items).toEqual([
      '物理 NIC のリンク（vmnic0）: 10 Gbps・全二重 → 1 Gbps・全二重',
      '物理 NIC のリンク（vmnic1）: 1 Gbps・全二重 → 1 Gbps・半二重',
      '物理 NIC のリンク（vmnic2）: 10 Gbps・全二重 → リンクなし',
      '物理 NIC のリンク（vmnic3）: 値が無くなりました（前の値: リンクなし）',
    ])
    expect(screen.queryByText(/値を出していません/)).not.toBeInTheDocument()
    expect(within(screen.getByRole('region', { name: '期間の状態の変化' })).queryByText(/vmnic/)).not.toBeInTheDocument()
  })

  it('says there is no change only when this host was read and the last read succeeded', async () => {
    route({ items: [nic('vmnic0')] })
    renderSection()
    expect(await screen.findByText('この期間に記録した物理 NIC のリンクの変化はありません。')).toBeInTheDocument()
  })

  it('reads both with key=host.pnic for a host, and neither for a VM or a datastore', async () => {
    route({ items: [nic('vmnic0')] })
    const pnicCalls = () => vi.mocked(apiGet).mock.calls.map(([p]) => String(p)).filter((p) => p.includes('key=host.pnic'))
    const view = renderSection()
    await table()
    await waitFor(() => expect(pnicCalls()).toHaveLength(2))
    expect(pnicCalls().map((p) => Object.fromEntries(new URL(p, 'http://x').searchParams))).toEqual(expect.arrayContaining([
      { vcenter_id: VC, entity_moid: 'host-10', key: 'host.pnic' },
      { vcenter_id: VC, entity_moid: 'host-10', key: 'host.pnic', from: PERIOD.from, to: PERIOD.to },
    ]))
    view.unmount()
    vi.mocked(apiGet).mockClear()
    for (const kind of ['vm', 'datastore'] as const) {
      const other = renderSection(kind)
      await screen.findByText('この期間に記録した状態の変化はありません。')
      other.unmount()
    }
    expect(vi.mocked(apiGet)).toHaveBeenCalled()
    expect(pnicCalls()).toHaveLength(0)
  })
})
