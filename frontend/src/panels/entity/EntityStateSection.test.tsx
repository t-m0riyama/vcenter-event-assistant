import type { ReactNode } from 'react'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { apiGet } from '../../api'
import { TimeZoneContext } from '../../datetime/timeZoneContext'
import { EntityStateSection } from './EntityStateSection'
import type { EntitySectionProps } from './entitySections'
import { ENTITY_STATE_READS, LICENSE_ELSEWHERE_NOTE, REMOVED_STATES_NOTE } from './entityStates'

vi.mock('../../api', async (importOriginal) => ({ ...await importOriginal<typeof import('../../api')>(), apiGet: vi.fn() }))

const VC = '11111111-1111-4111-8111-111111111111'
const NOW = new Date('2026-12-09T06:00:00Z')
const PERIOD = { from: '2026-12-09T00:00:00.000Z', to: '2026-12-09T06:00:00.000Z' }
const recording = (overrides: Record<string, unknown> = {}) => ({
  status: 'ok',
  first_success_at: '2026-12-01T00:00:00Z',
  last_started_at: '2026-12-09T05:55:00Z',
  last_success_at: '2026-12-09T05:56:00Z',
  last_failure_at: null,
  last_error: null,
  last_warning: null,
  last_warning_at: null,
  ...overrides,
})
const target = { moid: 'host-10', entity_type: 'HostSystem', name: 'esx-01' }
const item = (key: string, key_label: string, value: unknown, overrides: Record<string, unknown> = {}) => ({
  key, key_label, element: '', value, truncated: false, verified_at: '2026-12-09T05:56:00Z', carried_over: false, ...overrides,
})
const HOST_ITEMS = [
  item('host.boot', 'ホストの起動時刻', { boot_time: '2026-12-01T03:00:00Z' }),
  item('host.maintenance', 'メンテナンスモード', { in_maintenance: false }),
  item('host.connection', '接続の状態', { connection_state: 'connected' }),
  item('host.overall_status', 'ホストの全体の状態', { status: 'yellow' }),
  item('host.time', 'ホストの時刻の差', { skew_seconds: -42.5, round_trip_seconds: 0.1, uncertainty_seconds: 0.05, exceeds: true, threshold_seconds: 30 }),
  item('host.ntp', 'NTP の設定', { protocol: 'ntp', servers: ['ntp-a.example', 'ntp-b.example'], server_count: 2, running: true, policy: 'on', ptp_running: false }),
  item('host.certificate', 'ホストの証明書', { not_after: '2026-12-19T06:00:00Z', status: 'good' }),
]
const changes = (items: unknown[] = [], overrides: Record<string, unknown> = {}) => ({
  ...recording(), target, recorded_since: '2026-12-01T00:00:00Z', items, total: items.length, next_cursor: null, ...overrides,
})
const change = (overrides: Record<string, unknown> = {}) => ({
  id: 1, vcenter_id: VC, entity_moid: 'host-10', entity_type: 'HostSystem', entity_name: 'esx-01',
  key: 'host.maintenance', key_label: 'メンテナンスモード', element: '', kind: 'change',
  old_value: { in_maintenance: false }, new_value: { in_maintenance: true }, truncated: false,
  occurred_at: null, changed_after: '2026-12-09T02:00:00Z', observed_at: '2026-12-09T02:05:00Z',
  ...overrides,
})
type Responses = {
  states?: unknown
  changes?: unknown
  sensor?: unknown
  hardware?: unknown
  license?: unknown
}
function route(responses: Responses = {}) {
  vi.mocked(apiGet).mockImplementation(async (path: string) => {
    const url = new URL(String(path), 'http://x')
    const p = url.searchParams
    const pick = (value: unknown) => {
      if (value instanceof Error) throw value
      return value
    }
    // 物理 NIC のリンク（既定で無効）は EntityPnicSection.test.tsx で確かめる
    if (p.get('key') === 'host.pnic') {
      return { ...recording({ status: 'disabled', first_success_at: null, last_success_at: null }), target, recorded_since: null, items: [], total: 0, next_cursor: null }
    }
    if (url.pathname === '/api/inventory/entity-state-changes') return pick(responses.changes ?? changes())
    if (p.get('key') === 'host.sensor') return pick(responses.sensor ?? { ...recording(), target, items: [] })
    if (p.get('key') === 'host.hardware_status') return pick(responses.hardware ?? { ...recording(), target, items: [] })
    if (p.get('key') === 'vcenter.license') {
      return pick(responses.license ?? { ...recording(), target: { moid: 'ServiceInstance', entity_type: 'ServiceInstance', name: 'ServiceInstance' }, items: [] })
    }
    return pick(responses.states ?? { ...recording(), target, items: HOST_ITEMS })
  })
}
const calls = () => vi.mocked(apiGet).mock.calls.map(([p]) => String(p)).filter((p) => p.startsWith('/api/inventory/entity-state'))
const query = (path: string) => Object.fromEntries(new URL(path, 'http://x').searchParams)
const wrap = (child: ReactNode) => <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>{child}</TimeZoneContext.Provider>
const props = (overrides: Partial<EntitySectionProps> = {}): EntitySectionProps => ({
  vcenterId: VC, moid: 'host-10', kind: 'host', inInventory: true, range: '6h', active: true, period: PERIOD, refreshRevision: 0,
  ...overrides,
})
type Extra = { reads?: (typeof ENTITY_STATE_READS)['host'] }
const renderSection = (overrides: Partial<EntitySectionProps> & Extra = {}) => {
  const view = render(wrap(<EntityStateSection {...props(overrides)} reads={overrides.reads} />))
  return {
    ...view,
    update: (next: Partial<EntitySectionProps>) => view.rerender(wrap(<EntityStateSection {...props({ ...overrides, ...next })} reads={overrides.reads} />)),
  }
}
const row = (label: string) => screen.getByRole('rowheader', { name: label }).closest('tr')!

beforeEach(() => {
  vi.resetAllMocks()
  vi.useFakeTimers({ shouldAdvanceTime: true })
  vi.setSystemTime(NOW)
})
afterEach(() => vi.useRealTimers())

it('reads the host state with 7 requests: the plain keys, the changes of the period, the sensors, the hardware, the assigned license, and the links of the NICs with their changes', async () => {
  route()
  renderSection()
  await screen.findByRole('rowheader', { name: 'ホストの起動時刻' })
  await waitFor(() => expect(calls()).toHaveLength(7))
  const queries = calls().map(query)
  expect(queries).toContainEqual({ vcenter_id: VC, entity_moid: 'host-10' })
  expect(queries).toContainEqual({ vcenter_id: VC, entity_moid: 'host-10', from: PERIOD.from, to: PERIOD.to })
  expect(queries).toContainEqual({ vcenter_id: VC, entity_moid: 'host-10', key: 'host.sensor' })
  expect(queries).toContainEqual({ vcenter_id: VC, entity_moid: 'host-10', key: 'host.hardware_status' })
  // ライセンスは vCenter 単位の対象に載るので、このホストの要素だけを引く（ほかのホスト・クラスタの割り当ては読まない）
  expect(queries).toContainEqual({ vcenter_id: VC, entity_moid: 'ServiceInstance', key: 'vcenter.license', element: 'host-10' })
})

it.each([['vm', 'vm-1'], ['datastore', 'datastore-1']] as const)('reads the %s state with 2 requests (no sensors, no license)', async (kind, moid) => {
  route({ states: { ...recording(), target: { ...target, moid }, items: [] } })
  renderSection({ kind, moid })
  await waitFor(() => expect(calls()).toHaveLength(2))
  await act(async () => { await new Promise((r) => setTimeout(r, 30)) })
  expect(calls()).toHaveLength(2)
  expect(calls().map(query).every((q) => q.key === undefined)).toBe(true)
})

it('names each key by the key_label of the response and writes the values of the host (time skew, NTP, certificate)', async () => {
  route()
  renderSection()
  await screen.findByRole('rowheader', { name: 'ホストの時刻の差' })
  expect(row('ホストの起動時刻')).toHaveTextContent('12/1/26, 3:00:00 AM')
  expect(row('メンテナンスモード')).toHaveTextContent('メンテナンスモードではない')
  expect(row('接続の状態')).toHaveTextContent('接続中')
  // 印と同じ文は重ねない（「警告 警告」にしない）
  expect(row('ホストの全体の状態').querySelector('td')).toHaveTextContent(/^警告$/)
  expect(row('ホストの時刻の差')).toHaveTextContent('vCenter より 42.5 秒遅れ（しきい値 30 秒を超えています）')
  expect(row('NTP の設定')).toHaveTextContent('NTP サーバー 2 件・ntpd 実行中・起動の方針 on')
  // サーバーの名前は出さない（件数だけ）
  expect(screen.queryByText(/ntp-a\.example/)).not.toBeInTheDocument()
  expect(row('ホストの証明書')).toHaveTextContent('期限 12/19/26, 6:00:00 AM（あと 10 日）')
})

it('does not write the raw value of a key without a display part (names or addresses may be in it)', async () => {
  route({ states: { ...recording(), target, items: [item('host.future', '新しいキー', { address: '10.0.0.1', b: 'x' })] } })
  renderSection()
  await screen.findByRole('rowheader', { name: '新しいキー' })
  expect(row('新しいキー')).toHaveTextContent('（この画面では値を出していません）')
  expect(row('新しいキー')).not.toHaveTextContent(/10\.0\.0\.1|\{/)
})

it('adds the time last verified to a carried-over value', async () => {
  route({ states: { ...recording(), target, items: [item('host.maintenance', 'メンテナンスモード', { in_maintenance: true }, { carried_over: true, verified_at: '2026-12-09T04:00:00Z' })] } })
  renderSection()
  await screen.findByRole('rowheader', { name: 'メンテナンスモード' })
  expect(row('メンテナンスモード')).toHaveTextContent('前回の値（今回は読めませんでした。最後に確かめた時刻: 12/9/26, 4:00:00 AM）')
})

it.each([
  ['disabled', 'この環境では、状態を収集していません。'],
  ['not_recorded', 'まだ状態を収集していません。'],
] as const)('says %s apart from the other cases, without rows or "no change"', async (status, text) => {
  route({
    states: { ...recording({ status, first_success_at: null, last_started_at: null, last_success_at: null }), target, items: [] },
    changes: changes([], { ...recording({ status, first_success_at: null, last_started_at: null, last_success_at: null }), recorded_since: null }),
  })
  renderSection()
  expect(await screen.findByText(text)).toBeInTheDocument()
  expect(screen.queryByText(/状態の変化はありません/)).not.toBeInTheDocument()
  expect(screen.queryByRole('table', { name: '今の状態' })).not.toBeInTheDocument()
})

it('says the last collection failed and the values are from the last success (the record is old)', async () => {
  route({ states: { ...recording({ last_failure_at: '2026-12-09T05:58:00Z', last_error: 'Timeout' }), target, items: HOST_ITEMS } })
  renderSection()
  expect(await screen.findByText(
    '最後の状態の収集（12/9/26, 5:58:00 AM）は失敗しました。値は最後に成功した収集（12/9/26, 5:56:00 AM）のものです。',
  )).toBeInTheDocument()
})

it('lists the changes of the period with the reboot on the host clock, and the start of the record', async () => {
  route({
    changes: changes([
      change({ id: 2, key: 'host.boot', key_label: 'ホストの起動時刻', kind: 'reboot', occurred_at: '2026-12-09T03:01:00Z',
        old_value: { boot_time: '2026-12-01T03:00:00Z' }, new_value: { boot_time: '2026-12-09T03:01:00Z' },
        changed_after: '2026-12-09T03:00:00Z', observed_at: '2026-12-09T03:05:00Z' }),
      change(),
    ], { recorded_since: '2026-12-09T01:00:00Z' }),
  })
  renderSection()
  const list = await screen.findByRole('list', { name: '期間の状態の変化' })
  const items = within(list).getAllByRole('listitem')
  expect(items[0]).toHaveTextContent('ホストの再起動（ホストの時計で 12/9/26, 3:01:00 AM）')
  expect(items[0]).toHaveTextContent('12/9/26, 3:05:00 AM')
  expect(items[1]).toHaveTextContent('メンテナンスモード: メンテナンスモードではない → メンテナンスモード')
  expect(screen.getByText('状態の変化の記録は 12/9/26, 1:00:00 AM からです。それより前の変化は分かりません。')).toBeInTheDocument()
})

it('says there is no change only after the start of the record', async () => {
  route({ changes: changes([], { recorded_since: '2026-12-01T00:00:00Z' }) })
  renderSection()
  expect(await screen.findByText('この期間に記録した状態の変化はありません。')).toBeInTheDocument()
})

it('says the sensors have no record without guessing a reason, and lists the sensors and hardware that are not normal', async () => {
  route({
    states: { ...recording(), target, items: [item('host.sensors', 'センサーの取得結果', { available: false, runtime: true, numeric_sensors: 0, hardware_elements: 0, dropped: 0, non_hardware_sensors: 0 })] },
    hardware: { ...recording(), target, items: [
      item('host.hardware_status', 'ハードウェアの状態', { category: 'memory', name: 'DIMM 1', status: 'red' }, { element: 'memory/DIMM 1' }),
      item('host.hardware_status', 'ハードウェアの状態', { category: 'cpu', name: 'CPU 1', status: 'green' }, { element: 'cpu/CPU 1' }),
    ] },
  })
  renderSection()
  expect(await screen.findByText('センサーの記録はありません。')).toBeInTheDocument()
  expect(screen.queryByText(/物理(?! NIC)|仮想/)).not.toBeInTheDocument()
  expect(screen.getByText('ハードウェアの状態: 2 件（正常 1・異常 1）')).toBeInTheDocument()
  const abnormal = screen.getByRole('table', { name: '正常でないハードウェアの状態' })
  expect(within(abnormal).getByText('DIMM 1')).toBeInTheDocument()
  expect(within(abnormal).queryByText('CPU 1')).not.toBeInTheDocument()
})

it('shows the license assigned to the host with its name and expiry, without the edition', async () => {
  route({ license: { ...recording(), target: { moid: 'ServiceInstance', entity_type: 'ServiceInstance', name: 'ServiceInstance' }, items: [
    item('vcenter.license', 'ライセンス', { license_name: 'vSphere 8 Enterprise Plus', edition_key: 'esx.enterprisePlus.cpuPackage', evaluation: false,
      target: 'host', entity_name: 'esx-01', expires_at: '2026-12-01T00:00:00Z', expiration: 'date' }, { element: 'host-10' }),
  ] } })
  renderSection()
  const license = await screen.findByRole('rowheader', { name: '割り当てたライセンス' })
  expect(license.closest('tr')).toHaveTextContent('vSphere 8 Enterprise Plus・期限 12/1/26, 12:00:00 AM（8 日前に切れました）')
  expect(screen.queryByText(/esx\.enterprisePlus/)).not.toBeInTheDocument()
})

it('does not read the license and points to the overview when the table turns it off', async () => {
  route()
  renderSection({ reads: { ...ENTITY_STATE_READS.host, assignedLicense: false } })
  await screen.findByRole('rowheader', { name: 'ホストの起動時刻' })
  await waitFor(() => expect(calls()).toHaveLength(6))
  expect(calls().some((p) => p.includes('vcenter.license'))).toBe(false)
  expect(screen.getByText(LICENSE_ELSEWHERE_NOTE)).toBeInTheDocument()
})

it('keeps the main table when only the sensors fail, and offers a retry there', async () => {
  route({ sensor: new Error('boom') })
  renderSection()
  await screen.findByRole('rowheader', { name: 'ホストの起動時刻' })
  expect(await screen.findByRole('button', { name: 'センサーを再試行' })).toBeInTheDocument()
})

it('reads each request once when the detail tab comes back with an advanced period (not twice)', async () => {
  route()
  const { update } = renderSection()
  await screen.findByRole('rowheader', { name: 'ホストの起動時刻' })
  await waitFor(() => expect(calls()).toHaveLength(7))
  update({ active: false })
  update({ active: true, period: { from: '2026-12-09T00:10:00.000Z', to: '2026-12-09T06:10:00.000Z' }, refreshRevision: 1 })
  await waitFor(() => expect(calls()).toHaveLength(14))
  await act(async () => { await new Promise((r) => setTimeout(r, 50)) })
  expect(calls()).toHaveLength(14)
  expect(calls().slice(7).map(query)).toContainEqual({ vcenter_id: VC, entity_moid: 'host-10', from: '2026-12-09T00:10:00.000Z', to: '2026-12-09T06:10:00.000Z' })
})

it('does not request anything while the detail tab is hidden', () => {
  route()
  renderSection({ active: false })
  expect(apiGet).not.toHaveBeenCalled()
})

describe('carried-over sensors and hardware (Codex review of PR #641)', () => {
  const hw = (name: string, status: string, overrides: Record<string, unknown> = {}) =>
    item('host.hardware_status', 'ハードウェアの状態', { category: 'memory', name, status }, { element: `memory/${name}`, ...overrides })
  const OLD = { carried_over: true, verified_at: '2026-12-09T03:00:00Z' }
  const OLDER = { carried_over: true, verified_at: '2026-12-09T02:00:00Z' }
  const section = () => screen.getByRole('region', { name: 'ハードウェアの状態' })

  it('marks the carried-over abnormal row and counts the carried elements in the breakdown (some carried)', async () => {
    route({ hardware: { ...recording(), target, items: [hw('DIMM 1', 'red', OLD), hw('DIMM 2', 'red'), hw('CPU 1', 'green')] } })
    renderSection()
    expect(await screen.findByText('ハードウェアの状態: 3 件（正常 1・異常 2）')).toBeInTheDocument()
    expect(within(section()).getByText('うち 1 件は前回の値です（今回は読めませんでした。最も古いものを最後に確かめた時刻: 12/9/26, 3:00:00 AM）')).toBeInTheDocument()
    const table = within(section()).getByRole('table', { name: '正常でないハードウェアの状態' })
    expect(within(table).getByText('DIMM 1').closest('tr')).toHaveTextContent('前回の値（今回は読めませんでした。最後に確かめた時刻: 12/9/26, 3:00:00 AM）')
    expect(within(table).getByText('DIMM 2').closest('tr')).not.toHaveTextContent('前回の値')
  })

  it('says all elements are carried over with the oldest time (all carried)', async () => {
    route({ hardware: { ...recording(), target, items: [hw('DIMM 1', 'red', OLD), hw('CPU 1', 'green', OLDER)] } })
    renderSection()
    await screen.findByText('ハードウェアの状態: 2 件（正常 1・異常 1）')
    expect(within(section()).getByText('うち 2 件は前回の値です（今回は読めませんでした。最も古いものを最後に確かめた時刻: 12/9/26, 2:00:00 AM）')).toBeInTheDocument()
  })

  it('says so in the breakdown when only normal elements are carried over (no row in the table)', async () => {
    route({ hardware: { ...recording(), target, items: [hw('CPU 1', 'green', OLD), hw('CPU 2', 'green')] } })
    renderSection()
    await screen.findByText('ハードウェアの状態: 2 件（正常 2）')
    expect(within(section()).queryByRole('table')).toBeNull()
    expect(within(section()).getByText('うち 1 件は前回の値です（今回は読めませんでした。最も古いものを最後に確かめた時刻: 12/9/26, 3:00:00 AM）')).toBeInTheDocument()
  })

  it('writes nothing about carrying over when no element is carried', async () => {
    route({ hardware: { ...recording(), target, items: [hw('DIMM 1', 'red'), hw('CPU 1', 'green')] } })
    renderSection()
    await screen.findByText('ハードウェアの状態: 2 件（正常 1・異常 1）')
    expect(within(section()).queryByText(/前回の値/)).toBeNull()
  })

  it('does the same for the sensors', async () => {
    route({ sensor: { ...recording(), target, items: [
      item('host.sensor', 'センサー', { name: 'PSU 1', type: 'power', health: 'red' }, { element: 'power/PSU 1', ...OLD }),
    ] } })
    renderSection()
    await screen.findByText('センサー: 1 件（異常 1）')
    const sensors = screen.getByRole('region', { name: 'センサー' })
    expect(within(sensors).getByText(/^うち 1 件は前回の値です/)).toBeInTheDocument()
    expect(within(sensors).getByText('PSU 1').closest('tr')).toHaveTextContent('前回の値（今回は読めませんでした。')
  })
})

describe('review fixes (PR G)', () => {
  const NEXT = { from: '2026-12-09T00:05:00.000Z', to: '2026-12-09T06:05:00.000Z' }
  const changePaths = () => calls().filter((p) => p.startsWith('/api/inventory/entity-state-changes') && !p.includes('key=host.pnic'))

  /** 2 本目以降の変化の要求を ``second`` で返す（保留・失敗を作る）。 */
  function routeChanges(first: unknown, second: () => Promise<unknown>) {
    route({ changes: first })
    const base = vi.mocked(apiGet).getMockImplementation()!
    let n = 0
    vi.mocked(apiGet).mockImplementation(async (path: string, ...rest: unknown[]) => {
      if (String(path).startsWith('/api/inventory/entity-state-changes') && !String(path).includes('key=host.pnic') && n++ > 0) return second()
      return (base as (p: string, ...r: unknown[]) => Promise<unknown>)(path, ...rest)
    })
  }

  it('keeps the change list while the panel advances the period, and reads the new period', async () => {
    let release: (value: unknown) => void = () => {}
    routeChanges(changes([change()]), () => new Promise((resolve) => { release = resolve }))
    const { update } = renderSection()
    await screen.findByRole('list', { name: '期間の状態の変化' })
    update({ period: NEXT, refreshRevision: 1 })
    await waitFor(() => expect(changePaths()).toHaveLength(2))
    expect(screen.getByRole('list', { name: '期間の状態の変化' })).toBeInTheDocument()
    expect(screen.queryByText(/状態の変化を読み込み中/)).not.toBeInTheDocument()
    expect(query(changePaths()[1])).toMatchObject({ from: NEXT.from, to: NEXT.to })
    await act(async () => { release(changes([change(), change({ id: 3 })])) })
    expect(await screen.findAllByText(/メンテナンスモードではない → メンテナンスモード/)).toHaveLength(2)
  })

  it('keeps the previous change list when the re-read fails', async () => {
    routeChanges(changes([change()]), async () => { throw new Error('boom') })
    const { update } = renderSection()
    await screen.findByRole('list', { name: '期間の状態の変化' })
    update({ period: NEXT, refreshRevision: 1 })
    expect(await screen.findByRole('button', { name: '状態の変化を再試行' })).toBeInTheDocument()
    expect(screen.getByRole('list', { name: '期間の状態の変化' })).toHaveTextContent('メンテナンスモードではない → メンテナンスモード')
  })

  it.each([
    ['a cut JSON text', '{"protocol":"ntp","servers":["ntp-secret.example","ntp-b.exa', '（値が大きいため省略）'],
    ['the summary JSON', '{"truncated":true,"protocol":"ntp","servers":null,"server_count":40,"running":true,"policy":"on","ptp_running":false}', 'NTP サーバー 40 件'],
    ['the generic summary', '{"truncated":true,"bytes":5000,"hash":"0123456789abcdef"}', '（値が大きいため省略）'],
  ])('writes a truncated NTP change from %s without the raw text', async (_name, raw, expected) => {
    route({ changes: changes([change({ key: 'host.ntp', key_label: 'NTP の設定', truncated: true, old_value: raw, new_value: raw })]) })
    renderSection()
    const list = await screen.findByRole('list', { name: '期間の状態の変化' })
    expect(list).toHaveTextContent(expected)
    expect(list).not.toHaveTextContent(/ntp-secret|ntp-b|servers|hash|\{/)
  })

  it('writes a truncated change of a key without a display part as omitted', async () => {
    route({ changes: changes([change({ key: 'host.future', key_label: '新しいキー', truncated: true, old_value: '{"address":"10.0.0.1"', new_value: '{"a":1}' })]) })
    renderSection()
    const list = await screen.findByRole('list', { name: '期間の状態の変化' })
    expect(list).toHaveTextContent('新しいキー: （値が大きいため省略） → （値が大きいため省略）')
    expect(list).not.toHaveTextContent(/10\.0\.0\.1|\{/)
  })

  it('writes a sensor change by its health, not as JSON', async () => {
    route({ changes: changes([change({ key: 'host.sensor', key_label: 'センサー', element: 'power/PSU 1',
      old_value: { name: 'PSU 1', type: 'power', health: 'green' }, new_value: { name: 'PSU 1', type: 'power', health: 'red' } })]) })
    renderSection()
    const list = await screen.findByRole('list', { name: '期間の状態の変化' })
    expect(list).toHaveTextContent('センサー（PSU 1）: 正常 → 異常')
    expect(list).not.toHaveTextContent('{')
  })

  it('says the last collection failed when the failure is later only below a millisecond', async () => {
    route({ states: { ...recording({ last_success_at: '2026-12-09T05:56:00.000100Z', last_failure_at: '2026-12-09T05:56:00.000200Z' }), target, items: HOST_ITEMS } })
    renderSection()
    expect(await screen.findByText(/^最後の状態の収集（.*）は失敗しました。/)).toBeInTheDocument()
  })

  it('shows the saved values, elements and changes when the collection is disabled, with the note', async () => {
    const disabled = recording({ status: 'disabled' })
    route({
      states: { ...disabled, target, items: HOST_ITEMS },
      hardware: { ...disabled, target, items: [item('host.hardware_status', 'ハードウェアの状態', { category: 'memory', name: 'DIMM 1', status: 'red' }, { element: 'memory/DIMM 1' })] },
      changes: changes([change()], { ...disabled }),
    })
    renderSection()
    expect(await screen.findByText(/^この環境では、状態を収集していません。値は最後に収集した/)).toBeInTheDocument()
    expect(screen.getByRole('table', { name: '今の状態' })).toBeInTheDocument()
    expect(await screen.findByText('ハードウェアの状態: 1 件（異常 1）')).toBeInTheDocument()
    expect(screen.getByRole('list', { name: '期間の状態の変化' })).toHaveTextContent('メンテナンスモードではない → メンテナンスモード')
    expect(screen.getByText('状態の収集を止めているので、止めた後の変化は記録していません。')).toBeInTheDocument()
  })

  it('says under the change subtitle that nothing is recorded yet', async () => {
    const none = recording({ status: 'not_recorded', first_success_at: null, last_started_at: null, last_success_at: null })
    route({ states: { ...none, target, items: [] }, changes: changes([], { ...none, recorded_since: null }) })
    renderSection()
    const section = await screen.findByRole('region', { name: '期間の状態の変化' })
    expect(await within(section).findByText('まだ状態を収集していないので、変化の記録はありません。')).toBeInTheDocument()
  })

  it('does not read any state for a kind outside the table (cluster)', async () => {
    route()
    renderSection({ kind: 'cluster', moid: 'domain-c1' })
    await act(async () => { await new Promise((r) => setTimeout(r, 30)) })
    expect(apiGet).not.toHaveBeenCalled()
  })

  it('shows the newest 20 changes and folds the rest with the count, and the rest beyond the cap', async () => {
    const many = Array.from({ length: 25 }, (_, i) => change({ id: 100 - i }))
    route({ changes: changes(many, { total: 230 }) })
    renderSection()
    const list = await screen.findByRole('list', { name: '期間の状態の変化' })
    expect(within(list).getAllByRole('listitem')).toHaveLength(20)
    const folded = screen.getByText('古い変化 5 件').closest('details')!
    expect(folded).not.toHaveAttribute('open')
    expect(within(folded).getAllByRole('listitem')).toHaveLength(5)
    expect(screen.getByText('ほか 205 件（新しい 25 件だけを出しています）')).toBeInTheDocument()
  })

  it('says vCenter did not return the health information, without a reason', async () => {
    route({ states: { ...recording(), target, items: [item('host.sensors', 'センサーの取得結果', { available: false, runtime: false })] } })
    renderSection()
    await screen.findByRole('rowheader', { name: 'センサーの取得結果' })
    expect(row('センサーの取得結果')).toHaveTextContent('vCenter がホストの健全性の情報を返しませんでした。')
  })

  it('reads no state for a removed target and says so in one line', async () => {
    route()
    renderSection({ removedAt: '2026-12-08T12:00:00Z' })
    expect(screen.getByText(REMOVED_STATES_NOTE)).toBeInTheDocument()
    await act(async () => { await new Promise((r) => setTimeout(r, 30)) })
    expect(apiGet).not.toHaveBeenCalled()
  })

  it('shows the license rows that were read when the plain values fail', async () => {
    route({
      states: new Error('boom'),
      license: { ...recording(), target: { moid: 'ServiceInstance', entity_type: 'ServiceInstance', name: 'ServiceInstance' }, items: [
        item('vcenter.license', 'ライセンス', { license_name: 'vSphere 8 Enterprise Plus', evaluation: false, expiration: 'none' }, { element: 'host-10' }),
      ] },
    })
    renderSection()
    expect(await screen.findByRole('button', { name: '現在の状態を再試行' })).toBeInTheDocument()
    expect(await screen.findByRole('rowheader', { name: '割り当てたライセンス' })).toBeInTheDocument()
    expect(row('割り当てたライセンス')).toHaveTextContent('vSphere 8 Enterprise Plus・期限なし')
  })
})
