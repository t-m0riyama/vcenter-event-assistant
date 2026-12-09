import type { ReactNode } from 'react'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { apiGet } from '../../api'
import { TimeZoneContext } from '../../datetime/timeZoneContext'
import { parseTimelineHash } from '../../routing/timelineHash'
import { EntityRelationSection, REMOVED_RELATIONS_NOTE, VM_OVERFLOW_NOTE } from './EntityRelationSection'
import type { EntitySectionProps } from './entitySections'

vi.mock('../../api', async (importOriginal) => ({ ...await importOriginal<typeof import('../../api')>(), apiGet: vi.fn() }))

const VC = '11111111-1111-4111-8111-111111111111'
const NOW = new Date('2026-12-09T06:00:00Z')
const vm = (n: number, overrides: Record<string, unknown> = {}) => ({
  moid: `vm-${n}`, entity_type: 'VirtualMachine', name: `app-${n}`, removed: false, ...overrides,
})
const impact = (overrides: Record<string, unknown> = {}) => ({
  target: { moid: 'host-10', entity_type: 'HostSystem', name: 'esx-01' },
  at: '2026-12-09T05:59:00Z',
  status: 'ok',
  recorded_since: '2026-12-01T00:00:00Z',
  last_success_at: '2026-12-09T05:59:00Z',
  observed_before: '2026-12-09T05:59:00Z',
  observed_after: null,
  groups: [
    { relation: 'cluster', items: [{ moid: 'domain-c1', entity_type: 'ClusterComputeResource', name: 'cl01', removed: false }], total: 1 },
    { relation: 'vms', items: [vm(1), vm(2, { removed: true })], total: 2 },
  ],
  changes: null,
  ...overrides,
})

function route(value: unknown = impact()) {
  vi.mocked(apiGet).mockImplementation(async () => {
    if (value instanceof Error) throw value
    return value
  })
}
const calls = () => vi.mocked(apiGet).mock.calls.map(([p]) => String(p)).filter((p) => p.startsWith('/api/inventory/impact'))
const wrap = (child: ReactNode) => <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>{child}</TimeZoneContext.Provider>
const PERIOD = { from: '2026-12-09T00:00:00.000Z', to: '2026-12-09T06:00:00.000Z' }
const props = (overrides: Partial<EntitySectionProps> = {}): EntitySectionProps => ({
  vcenterId: VC, moid: 'host-10', kind: 'host', inInventory: true, range: '6h', active: true, period: PERIOD, refreshRevision: 0,
  removedAt: null,
  ...overrides,
})
const renderSection = (overrides: Partial<EntitySectionProps> = {}) => {
  const view = render(wrap(<EntityRelationSection {...props(overrides)} />))
  return { ...view, update: (next: Partial<EntitySectionProps>) => view.rerender(wrap(<EntityRelationSection {...props({ ...overrides, ...next })} />)) }
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.useFakeTimers({ shouldAdvanceTime: true })
  vi.setSystemTime(NOW)
})
afterEach(() => vi.useRealTimers())

it('reads the current relations once without a time, the same way as the summary', async () => {
  route()
  renderSection()
  await screen.findByText('app-1')
  expect(calls()).toHaveLength(1)
  expect(Object.fromEntries(new URLSearchParams(calls()[0].split('?')[1]))).toEqual({ vcenter_id: VC, entity_moid: 'host-10' })
})

it('shows the groups of the shared impact list with links to the detail of each related entity (no name in the URL)', async () => {
  route()
  renderSection()
  expect(await screen.findByRole('heading', { level: 4, name: 'クラスタ（1 件）' })).toBeInTheDocument()
  expect(screen.getByRole('heading', { level: 4, name: 'VM（2 件）' })).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'cl01' })).toHaveAttribute('href', `#/entity/${VC}/domain-c1?range=6h`)
  expect(screen.getByRole('link', { name: 'app-1' })).toHaveAttribute('href', `#/entity/${VC}/vm-1?range=6h`)
  // 消えた対象の印は、タイムラインと同じ部品が出す
  expect(within(screen.getByRole('link', { name: 'app-2' }).closest('li')!).getByText('（現在は見えない）')).toBeInTheDocument()
  // タイムラインの「〜で絞る」ボタンは出さない
  expect(screen.queryByRole('button', { name: /で絞る/ })).not.toBeInTheDocument()
})

it.each([['cluster', true], ['network', true], ['host', false]] as const)(
  'adds the note after the rest of the VMs for %s: %s',
  async (kind, noted) => {
    route(impact({ groups: [{ relation: 'vms', items: Array.from({ length: 200 }, (_, i) => vm(i)), total: 250 }] }))
    renderSection({ kind, moid: 'domain-c1' })
    const heading = await screen.findByRole('heading', { level: 4, name: 'VM（250 件）' })
    const group = heading.closest('details')!
    expect(within(group).getByText('ほか 50 件')).toBeInTheDocument()
    if (noted) expect(within(group).getByText(VM_OVERFLOW_NOTE)).toBeInTheDocument()
    else expect(screen.queryByText(VM_OVERFLOW_NOTE)).not.toBeInTheDocument()
  },
)

it('does not add the VM note when every VM fits', async () => {
  route()
  renderSection({ kind: 'cluster', moid: 'domain-c1' })
  await screen.findByText('app-1')
  expect(screen.queryByText(VM_OVERFLOW_NOTE)).not.toBeInTheDocument()
})

it('tells that a removed target has no current relations and links to the timeline around the removal, without reading', async () => {
  route()
  renderSection({ removedAt: '2026-12-08T12:00:00Z' })
  expect(screen.getByText(REMOVED_RELATIONS_NOTE)).toBeInTheDocument()
  const href = screen.getByRole('link', { name: '消えた時刻の前後をタイムラインで開く' }).getAttribute('href')!
  const parsed = parseTimelineHash(href)!
  expect(parsed.conditions).toMatchObject({ vcenterId: VC, entityMoid: 'host-10', entity: '' })
  const range = parsed.conditions.range
  expect(range.mode).toBe('fixed')
  if (range.mode === 'fixed') {
    expect(Date.parse(range.from)).toBeLessThan(Date.parse('2026-12-08T12:00:00Z'))
    expect(Date.parse(range.to)).toBeGreaterThan(Date.parse('2026-12-08T12:00:00Z'))
  }
  expect(apiGet).not.toHaveBeenCalled()
})

it('re-reads when the panel moves the period, keeping the groups, and keeps them with a retry when the refetch fails', async () => {
  route()
  const { update } = renderSection()
  await screen.findByText('app-1')
  route(new Error('down'))
  update({ period: { from: '2026-12-09T00:10:00.000Z', to: '2026-12-09T06:10:00.000Z' }, refreshRevision: 1 })
  await waitFor(() => expect(calls()).toHaveLength(2))
  expect(await screen.findByText(/関係する対象を取得できませんでした。.*表示中の一覧は/)).toBeInTheDocument()
  expect(screen.getByText('app-1')).toBeInTheDocument()
  route(impact({ groups: [{ relation: 'vms', items: [vm(3)], total: 1 }] }))
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '関係する対象を再試行' })) })
  expect(await screen.findByText('app-3')).toBeInTheDocument()
})

it('reports a failed first request with a retry', async () => {
  route(new Error('down'))
  renderSection()
  expect(await screen.findByText(/関係する対象を取得できませんでした。/)).toBeInTheDocument()
})

it('explains an old record without speaking of a point in time (the detail reads the current relations)', async () => {
  route(impact({ status: 'stale', observed_before: '2026-12-09T04:00:00Z', observed_after: null, last_success_at: '2026-12-09T05:00:00Z' }))
  renderSection()
  const note = await screen.findByRole('note')
  // 見出しの「最後の同期」と同じ欄・同じ言葉
  expect(note).toHaveTextContent('構成の記録が古いため、最後の同期（12/9/26, 5:00:00 AM）の後の関係の変化は反映していません。')
  expect(note.textContent).not.toMatch(/この時点/)
})

it('reads once when the detail tab comes back with an advanced period (not twice)', async () => {
  route()
  const { update } = renderSection()
  await screen.findByRole('link', { name: 'cl01' })
  update({ active: false })
  update({ active: true, period: { from: '2026-12-09T00:10:00.000Z', to: '2026-12-09T06:10:00.000Z' }, refreshRevision: 1 })
  await waitFor(() => expect(calls()).toHaveLength(2))
  await act(async () => { await new Promise((r) => setTimeout(r, 50)) })
  expect(calls()).toHaveLength(2)
})

it('does not request anything while the detail tab is hidden', () => {
  route()
  renderSection({ active: false })
  expect(apiGet).not.toHaveBeenCalled()
})
