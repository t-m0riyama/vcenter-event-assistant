import type { ReactNode } from 'react'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { apiGet } from '../../api'
import { TimeZoneContext } from '../../datetime/timeZoneContext'
import { parseTimelineHash } from '../../routing/timelineHash'
import { CLUSTER_EVENTS_NOTE, EntityEventSection } from './EntityEventSection'
import type { EntitySectionProps } from './entitySections'

vi.mock('../../api', async (importOriginal) => ({ ...await importOriginal<typeof import('../../api')>(), apiGet: vi.fn() }))

const VC = '11111111-1111-4111-8111-111111111111'
const NOW = new Date('2026-12-09T06:00:00Z')
const row = (id: number, eventType: string, overrides: Record<string, unknown> = {}) => ({
  id, vcenter_id: VC, occurred_at: `2026-12-09T0${5 - (id % 5)}:00:00Z`, event_type: eventType, message: 'm',
  severity: 'warning', notable_score: 30, entity_name: 'esx-01', entity_moid: 'host-10', entity_type: 'HostSystem',
  entity_match: 'primary', ...overrides,
})
const diffs = {
  target: { moid: 'host-10', entity_type: 'HostSystem', name: 'esx-01' }, status: 'ok', total: 0, items: [],
  recorded_since: '2026-12-01T00:00:00Z', first_success_at: '2026-12-01T00:00:00Z', last_success_at: '2026-12-09T05:00:00Z',
}

function route(events: unknown = { total: 3, items: [row(1, 'HostConnectionLostEvent'), row(2, 'HostConnectionLostEvent', { entity_match: 'related', entity_moid: 'vm-1', entity_name: 'vm-1' }), row(3, 'VmPoweredOffEvent')] }) {
  vi.mocked(apiGet).mockImplementation(async (path: string) => {
    const value = path.startsWith('/api/events') ? events : diffs
    if (value instanceof Error) throw value
    return value
  })
}
const calls = (prefix: string) => vi.mocked(apiGet).mock.calls.map(([p]) => String(p)).filter((p) => p.startsWith(prefix))
const wrap = (child: ReactNode) => <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>{child}</TimeZoneContext.Provider>
const PERIOD = { from: '2026-12-09T00:00:00.000Z', to: '2026-12-09T06:00:00.000Z' }
const props = (overrides: Partial<EntitySectionProps> = {}): EntitySectionProps => ({
  vcenterId: VC, moid: 'host-10', kind: 'host', entityType: 'HostSystem', inInventory: true, range: '6h', active: true, period: PERIOD, refreshRevision: 0,
  ...overrides,
})
const renderSection = (overrides: Partial<EntitySectionProps> = {}) => {
  const view = render(wrap(<EntityEventSection {...props(overrides)} />))
  return { ...view, update: (next: Partial<EntitySectionProps>) => view.rerender(wrap(<EntityEventSection {...props({ ...overrides, ...next })} />)) }
}
const eventsRegion = () => screen.getByRole('region', { name: '直近のイベント' })

beforeEach(() => {
  vi.resetAllMocks()
  vi.useFakeTimers({ shouldAdvanceTime: true })
  vi.setSystemTime(NOW)
})
afterEach(() => vi.useRealTimers())

it('reads the events of the target by moid in [from, to) with score 1 or more', async () => {
  route()
  renderSection()
  await within(eventsRegion()).findByText('VmPoweredOffEvent')
  const q = new URLSearchParams(calls('/api/events')[0].split('?')[1])
  expect(Object.fromEntries(q)).toMatchObject({
    vcenter_id: VC, entity_moid: 'host-10', from: '2026-12-09T00:00:00.000Z', to: '2026-12-09T06:00:00.000Z', min_score: '1',
  })
  expect(q.has('entity_contains')).toBe(false)
})

it('summarizes the count and the top event types, and marks rows matched as a related entity', async () => {
  route()
  renderSection()
  await within(eventsRegion()).findByText('VmPoweredOffEvent')
  expect(within(eventsRegion()).getByText(/スコア 1 以上のイベント: 3 件/)).toBeInTheDocument()
  const types = within(eventsRegion()).getByRole('list', { name: '多い種類' })
  expect(within(types).getAllByRole('listitem').map((li) => li.textContent)).toEqual(['HostConnectionLostEvent 2 件', 'VmPoweredOffEvent 1 件'])
  const related = within(eventsRegion()).getByText('vm-1').closest('tr')!
  expect(within(related).getByText('関連')).toBeInTheDocument()
  expect(within(within(eventsRegion()).getAllByText('esx-01')[0].closest('tr')!).queryByText('関連')).not.toBeInTheDocument()
})

it('says the types are from the newest rows when the total is larger than the rows read', async () => {
  route({ total: 120, items: [row(1, 'A'), row(2, 'B')] })
  renderSection()
  expect(await within(eventsRegion()).findByText(/新しい 2 件の内訳/)).toBeInTheDocument()
})

it('links to the timeline and the event list with the moid, the same window as the section and score only (no name)', async () => {
  route()
  renderSection()
  await within(eventsRegion()).findByText('VmPoweredOffEvent')
  const timeline = within(eventsRegion()).getByRole('link', { name: 'タイムラインですべて見る' }).getAttribute('href')!
  const params = new URLSearchParams(timeline.split('?')[1])
  // タイムラインも区画と同じ固定の窓で開く（押した時刻からの直近ではない）
  expect(Object.fromEntries(params)).toEqual({ from: PERIOD.from, to: PERIOD.to, vcenter_id: VC, entity_moid: 'host-10', min_score: '1' })
  const parsed = parseTimelineHash(timeline)!
  expect(parsed.issue).toBeNull()
  expect(parsed.conditions).toMatchObject({
    vcenterId: VC, entityMoid: 'host-10', entity: '', minScore: 1, range: { mode: 'fixed', from: PERIOD.from, to: PERIOD.to },
  })
  const list = within(eventsRegion()).getByRole('link', { name: 'イベント一覧ですべて見る' }).getAttribute('href')!
  expect(list.startsWith('#/events?')).toBe(true)
  expect(Object.fromEntries(new URLSearchParams(list.split('?')[1]))).toEqual({
    vcenter_id: VC, from: '2026-12-09T00:00:00.000Z', to: '2026-12-09T06:00:00.000Z', min_score: '1', entity_moid: 'host-10',
  })
  const rowLink = within(within(eventsRegion()).getByText('VmPoweredOffEvent').closest('tr')!).getByRole('link', { name: /タイムラインで開く/ })
  expect(rowLink.getAttribute('href')).toContain('entity_moid=host-10')
  expect(rowLink.getAttribute('href')).not.toContain('entity=')
})

it('shows an empty state when no event has score 1 or more in the period', async () => {
  route({ total: 0, items: [] })
  renderSection()
  expect(await within(eventsRegion()).findByText('この期間に、スコア 1 以上のイベントはありません。')).toBeInTheDocument()
})

it('reports a failed request in the section with a retry', async () => {
  route(new Error('down'))
  renderSection()
  expect(await within(eventsRegion()).findByText(/イベントを取得できませんでした。/)).toBeInTheDocument()
  route()
  fireEvent.click(within(eventsRegion()).getByRole('button', { name: 'イベントを再試行' }))
  expect(await within(eventsRegion()).findByText('VmPoweredOffEvent')).toBeInTheDocument()
})

it.each([
  ['vm', 'VirtualMachine', null], ['host', 'HostSystem', null], ['cluster', 'ClusterComputeResource', null], [null, null, null],
  ['network', 'DistributedVirtualPortgroup', null],
  ['datastore', 'Datastore', 'この種類（データストア）の構成の差分は記録していません。'],
  ['network', 'Network', 'この種類（標準のネットワーク）の構成の差分は記録していません。'],
  ['network', 'OpaqueNetwork', 'この種類（NSX のネットワーク）の構成の差分は記録していません。'],
] as const)(
  'reads config diffs only for the recorded types (%s, %s)',
  async (kind, entityType, note) => {
    route()
    renderSection({ kind, entityType })
    await within(eventsRegion()).findByText('VmPoweredOffEvent')
    const configRegion = screen.getByRole('region', { name: '構成の差分' })
    if (note === null) {
      expect(await within(configRegion).findByText('この期間に観測した構成の差分はありません')).toBeInTheDocument()
      const q = new URLSearchParams(calls('/api/inventory/config-diffs')[0].split('?')[1])
      expect(Object.fromEntries(q)).toMatchObject({ vcenter_id: VC, entity_moid: 'host-10', from: '2026-12-09T00:00:00.000Z', to: '2026-12-09T06:00:00.000Z' })
    } else {
      expect(within(configRegion).getByText(note)).toBeInTheDocument()
      expect(within(configRegion).queryByText(/差分はありません/)).not.toBeInTheDocument()
      expect(calls('/api/inventory/config-diffs')).toHaveLength(0)
    }
  },
)

// 種類の分からない対象でも、応答で分散スイッチと分かれば、その記録の状態を出す（DVS は関係の記録に無い。Issue #567）
it.each([
  ['a distributed port group', 'network', 'DistributedVirtualPortgroup'], ['a switch known only from the response', null, null],
] as const)('does not say there are no diffs while the switch record is disabled (%s)', async (_name, kind, entityType) => {
  vi.mocked(apiGet).mockImplementation(async (path: string) => (path.startsWith('/api/events') ? { total: 0, items: [] } : {
    ...diffs, source: 'dvs', status: 'disabled', disabled_by: 'INVENTORY_CONFIG_DVS_ENABLED',
    target: { moid: 'dvs-1', entity_type: entityType ?? 'VmwareDistributedVirtualSwitch', name: 'dvs-app' },
  }))
  renderSection({ kind, entityType })
  const configRegion = screen.getByRole('region', { name: '構成の差分' })
  expect(await within(configRegion).findByText('分散スイッチの構成の記録は無効です（INVENTORY_CONFIG_DVS_ENABLED）。')).toBeInTheDocument()
  expect(within(configRegion).queryByText(/差分はありません/)).not.toBeInTheDocument()
})

it('explains what the cluster list holds', async () => {
  route()
  renderSection({ kind: 'cluster' })
  expect(await screen.findByText(CLUSTER_EVENTS_NOTE)).toBeInTheDocument()
})

it('re-reads the events and config diffs in the period the panel moved to, keeping the rows without a busy state', async () => {
  route()
  const { update } = renderSection()
  await within(eventsRegion()).findByText('VmPoweredOffEvent')
  await within(screen.getByRole('region', { name: '構成の差分' })).findByText('この期間に観測した構成の差分はありません')
  let resolveEvents: (value: unknown) => void = () => {}
  vi.mocked(apiGet).mockImplementation(async (path: string) => {
    if (path.startsWith('/api/events')) return new Promise((r) => { resolveEvents = r })
    return diffs
  })
  const later = { from: '2026-12-09T00:10:00.000Z', to: '2026-12-09T06:10:00.000Z' }
  update({ period: later, refreshRevision: 1 })
  await waitFor(() => expect(calls('/api/events')).toHaveLength(2))
  const q = new URLSearchParams(calls('/api/events')[1].split('?')[1])
  expect([q.get('from'), q.get('to')]).toEqual([later.from, later.to])
  await waitFor(() => expect(calls('/api/inventory/config-diffs')).toHaveLength(2))
  const d = new URLSearchParams(calls('/api/inventory/config-diffs')[1].split('?')[1])
  expect([d.get('from'), d.get('to')]).toEqual([later.from, later.to])
  // 取り直しの間も前の行を残し、読み込み中の印や「更新中…」を出さない
  expect(within(eventsRegion()).getByText('VmPoweredOffEvent')).toBeInTheDocument()
  expect(eventsRegion().querySelector('[aria-busy="true"]')).toBeNull()
  expect(screen.queryByText(/更新中/)).not.toBeInTheDocument()
  // リンクは区画が読んでいる窓に合わせる
  const list = within(eventsRegion()).getByRole('link', { name: 'イベント一覧ですべて見る' }).getAttribute('href')!
  expect(new URLSearchParams(list.split('?')[1]).get('to')).toBe(later.to)
  await act(async () => { resolveEvents({ total: 1, items: [row(4, 'NewerEvent')] }) })
  expect(await within(eventsRegion()).findByText('NewerEvent')).toBeInTheDocument()
})

it('reads once in the advanced period when the detail tab comes back (not twice)', async () => {
  route()
  const { update } = renderSection()
  await within(eventsRegion()).findByText('VmPoweredOffEvent')
  await waitFor(() => expect(calls('/api/inventory/config-diffs')).toHaveLength(1))
  update({ active: false })
  const later = { from: '2026-12-09T00:10:00.000Z', to: '2026-12-09T06:10:00.000Z' }
  // パネルは表示に戻った描画で期間を進める（useEntityPeriod）
  update({ active: true, period: later, refreshRevision: 1 })
  await waitFor(() => expect(calls('/api/events')).toHaveLength(2))
  await waitFor(() => expect(calls('/api/inventory/config-diffs')).toHaveLength(2))
  await act(async () => { await new Promise((r) => setTimeout(r, 50)) })
  expect(calls('/api/events')).toHaveLength(2)
  expect(calls('/api/inventory/config-diffs')).toHaveLength(2)
  const q = new URLSearchParams(calls('/api/events')[1].split('?')[1])
  expect([q.get('from'), q.get('to')]).toEqual([later.from, later.to])
})

it('does not request anything while the detail tab is hidden', () => {
  route()
  renderSection({ active: false })
  expect(apiGet).not.toHaveBeenCalled()
})
