import type { ReactNode } from 'react'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { apiGet } from '../../api'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { TimeZoneContext } from '../../datetime/timeZoneContext'
import {
  ENTITY_INCIDENTS_PAGE_SIZE,
  EntityIncidentSection,
  NO_INCIDENTS_RELATED_NOTE,
  NO_INCIDENTS_SNAPSHOT_NOTE,
  NO_INCIDENTS_TEXT,
} from './EntityIncidentSection'
import type { EntitySectionProps } from './entitySections'

vi.mock('../../api', async (importOriginal) => ({ ...await importOriginal<typeof import('../../api')>(), apiGet: vi.fn() }))

const VC = '11111111-1111-4111-8111-111111111111'
const NOW = new Date('2026-12-09T06:00:00Z')
let seq = 0
const incident = (overrides: Record<string, unknown> = {}) => {
  seq += 1
  return {
    id: `00000000-0000-4000-8000-${String(seq).padStart(12, '0')}`,
    title: `障害 ${seq}`, status: 'open', level: null, assignee: null,
    started_at: '2026-12-08T01:00:00Z', resolved_at: null, created_by: 'u', updated_by: 'u',
    created_at: '2026-12-08T01:00:00Z', updated_at: '2026-12-08T02:00:00Z', revision: '00000000-0000-4000-8000-000000000000',
    event_count: 3, alert_count: 1, snapshot_count: 0, log_count: 0, entity_event_count: 2, entity_alert_count: 1,
    ...overrides,
  }
}

function route(value: unknown) {
  vi.mocked(apiGet).mockImplementation(async () => {
    if (value instanceof Error) throw value
    return value
  })
}
const calls = () => vi.mocked(apiGet).mock.calls.map(([p]) => String(p)).filter((p) => p.startsWith('/api/entities/incidents'))
const query = (n: number) => Object.fromEntries(new URLSearchParams(calls()[n].split('?')[1]))
const wrap = (child: ReactNode) => <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>{child}</TimeZoneContext.Provider>
const PERIOD = { from: '2026-12-09T00:00:00.000Z', to: '2026-12-09T06:00:00.000Z' }
const props = (overrides: Partial<EntitySectionProps> = {}): EntitySectionProps => ({
  vcenterId: VC, moid: 'vm-1', kind: 'vm', inInventory: true, range: '6h', active: true, period: PERIOD, refreshRevision: 0,
  ...overrides,
})
const renderSection = (overrides: Partial<EntitySectionProps> = {}) => {
  const view = render(wrap(<EntityIncidentSection {...props(overrides)} />))
  return { ...view, update: (next: Partial<EntitySectionProps>) => view.rerender(wrap(<EntityIncidentSection {...props({ ...overrides, ...next })} />)) }
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.useFakeTimers({ shouldAdvanceTime: true })
  vi.setSystemTime(NOW)
})
afterEach(() => vi.useRealTimers())

it('reads the incidents linked to the target and shows the title link, status, start, last update and matches', async () => {
  const open = incident({ title: '対応中の障害' })
  const resolved = incident({ title: '解決した障害', status: 'resolved', resolved_at: '2026-12-08T03:00:00Z', started_at: null, entity_event_count: 0 })
  route({ items: [open, resolved], total: 2 })
  renderSection()
  const link = await screen.findByRole('link', { name: '対応中の障害' })
  expect(link).toHaveAttribute('href', `#/incidents/${open.id}`)
  expect(query(0)).toEqual({ vcenter_id: VC, entity_moid: 'vm-1', limit: String(ENTITY_INCIDENTS_PAGE_SIZE), offset: '0' })
  const openRow = link.closest('tr')!
  expect(within(openRow).getByText('対応中')).toBeInTheDocument()
  expect(within(openRow).getByText(formatIsoInTimeZone('2026-12-08T01:00:00Z', 'UTC'))).toBeInTheDocument()
  expect(within(openRow).getByText(formatIsoInTimeZone('2026-12-08T02:00:00Z', 'UTC'))).toBeInTheDocument()
  expect(within(openRow).getByText('イベント 2・通知 1')).toBeInTheDocument()
  const resolvedRow = screen.getByRole('link', { name: '解決した障害' }).closest('tr')!
  expect(within(resolvedRow).getByText('解決')).toBeInTheDocument()
  // 開始が無ければ「—」
  expect(within(resolvedRow).getAllByRole('cell')[2]).toHaveTextContent('—')
  expect(within(resolvedRow).getByText('通知 1')).toBeInTheDocument()
})

it('tells what an empty list means', async () => {
  route({ items: [], total: 0 })
  renderSection()
  expect(await screen.findByText(NO_INCIDENTS_TEXT)).toBeInTheDocument()
  for (const note of [NO_INCIDENTS_RELATED_NOTE, NO_INCIDENTS_SNAPSHOT_NOTE]) expect(screen.getByText(note)).toBeInTheDocument()
})

it('pages with limit and offset and shows the total', async () => {
  route({ items: [incident({ title: '1 ページ目' })], total: ENTITY_INCIDENTS_PAGE_SIZE + 5 })
  renderSection()
  await screen.findByRole('link', { name: '1 ページ目' })
  expect(screen.getAllByText(`全 ${ENTITY_INCIDENTS_PAGE_SIZE + 5} 件中 1–1 件を表示`)[0]).toBeInTheDocument()
  route({ items: [incident({ title: '2 ページ目' })], total: ENTITY_INCIDENTS_PAGE_SIZE + 5 })
  fireEvent.click(screen.getAllByRole('button', { name: '次へ' })[0])
  expect(await screen.findByRole('link', { name: '2 ページ目' })).toBeInTheDocument()
  expect(query(1)).toMatchObject({ offset: String(ENTITY_INCIDENTS_PAGE_SIZE) })
})

it('goes back to the last page when incidents disappear and the page falls past the total, without saying there are none', async () => {
  route({ items: [incident({ title: '1 ページ目' })], total: ENTITY_INCIDENTS_PAGE_SIZE + 5 })
  const { update } = renderSection()
  await screen.findByRole('link', { name: '1 ページ目' })
  route({ items: [incident({ title: '2 ページ目' })], total: ENTITY_INCIDENTS_PAGE_SIZE + 5 })
  fireEvent.click(screen.getAllByRole('button', { name: '次へ' })[0])
  await screen.findByRole('link', { name: '2 ページ目' })
  // 2 ページ目のインシデントが消えた: offset 50 の応答は空で、総数は 50
  vi.mocked(apiGet).mockImplementation(async (path: string) => {
    const offset = Number(new URLSearchParams(String(path).split('?')[1]).get('offset'))
    return offset >= ENTITY_INCIDENTS_PAGE_SIZE
      ? { items: [], total: ENTITY_INCIDENTS_PAGE_SIZE }
      : { items: [incident({ title: '戻った 1 ページ目' })], total: ENTITY_INCIDENTS_PAGE_SIZE }
  })
  update({ refreshRevision: 1 })
  expect(await screen.findByRole('link', { name: '戻った 1 ページ目' })).toBeInTheDocument()
  expect(query(calls().length - 1)).toMatchObject({ offset: '0' })
  expect(screen.queryByText(NO_INCIDENTS_TEXT)).not.toBeInTheDocument()
})

it('does not say there are none while the total is 1 or more, even when the page has no rows', async () => {
  route({ items: [], total: 3 })
  renderSection()
  await waitFor(() => expect(calls()).toHaveLength(1))
  await act(async () => { await new Promise((r) => setTimeout(r, 20)) })
  expect(screen.queryByText(NO_INCIDENTS_TEXT)).not.toBeInTheDocument()
  expect(screen.queryByText(NO_INCIDENTS_RELATED_NOTE)).not.toBeInTheDocument()
})

it('reports the total to the header and marks it stale when a refetch fails', async () => {
  const reportCount = vi.fn()
  route({ items: [incident()], total: 7 })
  const { update } = renderSection({ reportCount })
  await waitFor(() => expect(reportCount).toHaveBeenLastCalledWith('incidents', 7, false))
  route(new Error('down'))
  update({ refreshRevision: 1 })
  await waitFor(() => expect(calls()).toHaveLength(2))
  await waitFor(() => expect(reportCount).toHaveBeenLastCalledWith('incidents', 7, true))
  expect(screen.getByText(/インシデントを取得できませんでした。.*表示中の一覧は/)).toBeInTheDocument()
  route({ items: [incident({ title: '再試行の後' })], total: 8 })
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'インシデントを再試行' })) })
  expect(await screen.findByRole('link', { name: '再試行の後' })).toBeInTheDocument()
  await waitFor(() => expect(reportCount).toHaveBeenLastCalledWith('incidents', 8, false))
})

it('reports an unknown count when the first request fails', async () => {
  const reportCount = vi.fn()
  route(new Error('down'))
  renderSection({ reportCount })
  expect(await screen.findByText(/インシデントを取得できませんでした。/)).toBeInTheDocument()
  expect(reportCount).not.toHaveBeenCalledWith('incidents', expect.any(Number), expect.anything())
})

it('reads once when the detail tab comes back with an advanced period (not twice)', async () => {
  route({ items: [incident({ title: '戻る前' })], total: 1 })
  const { update } = renderSection()
  await screen.findByRole('link', { name: '戻る前' })
  update({ active: false })
  update({ active: true, period: { from: '2026-12-09T00:10:00.000Z', to: '2026-12-09T06:10:00.000Z' }, refreshRevision: 1 })
  await waitFor(() => expect(calls()).toHaveLength(2))
  await act(async () => { await new Promise((r) => setTimeout(r, 50)) })
  expect(calls()).toHaveLength(2)
})

it('does not request anything while the detail tab is hidden', () => {
  route({ items: [], total: 0 })
  renderSection({ active: false })
  expect(apiGet).not.toHaveBeenCalled()
})
