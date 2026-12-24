import type { ReactNode } from 'react'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { apiGet } from '../../api'
import { TimeZoneContext } from '../../datetime/timeZoneContext'
import { AutoRefreshPreferencesContext } from '../../preferences/autoRefreshPreferencesContext'
import { EntityAlarmSection, NO_METRIC_ALERTS_NOTE } from './EntityAlarmSection'
import type { EntitySectionProps } from './entitySections'

vi.mock('../../api', async (importOriginal) => ({ ...await importOriginal<typeof import('../../api')>(), apiGet: vi.fn() }))

const VC = '11111111-1111-4111-8111-111111111111'
const source = { vcenter_id: VC, vcenter_name: 'vc A', status: 'ready', last_success_at: '2026-12-09T00:00:00Z', red_count: 1, yellow_count: 0 }
const alarm = {
  vcenter_id: VC, alarm_key: 'k', alarm_name: 'Host CPU', alarm_moid: 'alarm-1', entity_name: 'esx-01', entity_moid: 'host-10',
  entity_type: 'HostSystem', severity: 'red', triggered_at: '2026-12-09T00:10:00Z', acknowledged: false,
}
const alert = (overrides: Record<string, unknown> = {}) => ({
  rule_id: 1, rule_name: 'CPU 高負荷', rule_type: 'metric_threshold', alert_level: 'critical',
  context_key: `${VC}:host-10`, fired_at: '2026-12-09T00:20:00Z', ...overrides,
})
const historyPage = { items: [], next_cursor: null, red_count: 0, yellow_count: 0 }

type Responses = { active?: unknown; alerts?: unknown; history?: unknown }
function route({ active = { vcenters: [source], items: [alarm], next_cursor: null }, alerts = { enabled_rule_count: 3, items: [alert()] }, history = historyPage }: Responses = {}) {
  vi.mocked(apiGet).mockImplementation(async (path: string) => {
    const value = path.startsWith('/api/alarms/active') ? active : path.startsWith('/api/entities/alerts') ? alerts : history
    if (value instanceof Error) throw value
    return value
  })
}
const calls = (prefix: string) => vi.mocked(apiGet).mock.calls.filter(([path]) => String(path).startsWith(prefix))

const preferences = { autoRefreshEnabled: true, setAutoRefreshEnabled: vi.fn(), autoRefreshIntervalMinutes: 1, setAutoRefreshIntervalMinutes: vi.fn() }
const wrap = (child: ReactNode) => (
  <AutoRefreshPreferencesContext.Provider value={preferences}>
    <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>{child}</TimeZoneContext.Provider>
  </AutoRefreshPreferencesContext.Provider>
)
const PERIOD = { from: '2026-12-09T00:00:00.000Z', to: '2026-12-09T06:00:00.000Z' }
const props = (overrides: Partial<EntitySectionProps> = {}): EntitySectionProps => ({
  vcenterId: VC, moid: 'host-10', kind: 'host', inInventory: true, range: '6h', active: true, period: PERIOD, refreshRevision: 0,
  ...overrides,
})
const renderSection = (overrides: Partial<EntitySectionProps> = {}) => {
  const view = render(wrap(<EntityAlarmSection {...props(overrides)} />))
  return { ...view, update: (next: Partial<EntitySectionProps>) => view.rerender(wrap(<EntityAlarmSection {...props({ ...overrides, ...next })} />)) }
}
const alertsRegion = () => screen.getByRole('region', { name: '発火中のアラート' })

function setVisibility(state: DocumentVisibilityState) {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state })
  document.dispatchEvent(new Event('visibilitychange'))
}

beforeEach(() => vi.resetAllMocks())
afterEach(() => {
  vi.useRealTimers()
  setVisibility('visible')
})

it('reads the current alarms, firing alerts and the period intervals for the target only', async () => {
  route()
  renderSection()
  await within(alertsRegion()).findByText('CPU 高負荷')
  expect(calls('/api/alarms/active')[0][0]).toBe(`/api/alarms/active?vcenter_id=${VC}&entity_moid=host-10`)
  expect(calls('/api/entities/alerts')[0][0]).toBe(`/api/entities/alerts?vcenter_id=${VC}&entity_moid=host-10`)
  const history = new URL(`http://x${calls('/api/alarms/history')[0][0]}`)
  expect(history.searchParams.get('from')).toBe('2026-12-09T00:00:00.000Z')
  expect(history.searchParams.get('to')).toBe('2026-12-09T06:00:00.000Z')
  expect(history.searchParams.get('entity_moid')).toBe('host-10')
  expect(history.searchParams.get('vcenter_id')).toBe(VC)
  expect(screen.getByRole('region', { name: '現在のアラーム' })).toBeInTheDocument()
  expect(screen.getByRole('region', { name: '選択期間のアラーム' })).toBeInTheDocument()
})

it('shows each firing alert with its level, rule type and a timeline link around the firing time by moid only', async () => {
  route({ alerts: { enabled_rule_count: 3, items: [alert(), alert({ rule_id: 2, rule_name: 'PDL', rule_type: 'event_pattern', alert_level: 'warning', context_key: `${VC}:host-10:pdl` })] } })
  renderSection()
  const row = (await within(alertsRegion()).findByText('CPU 高負荷')).closest('tr')!
  expect(within(row).getByText('クリティカル')).toBeInTheDocument()
  expect(within(row).getByText('指標のしきい値')).toBeInTheDocument()
  const href = within(row).getByRole('link', { name: /CPU 高負荷.*タイムラインで開く/ }).getAttribute('href')!
  expect(href).toContain(`vcenter_id=${VC}`)
  expect(href).toContain('entity_moid=host-10')
  expect(href).toContain('anchor=2026-12-09T00%3A20%3A00.000Z')
  expect(href).not.toContain('entity=')
  expect(within(within(alertsRegion()).getByText('PDL').closest('tr')!).getByText('障害パターン')).toBeInTheDocument()
})

it('shows the condition of alerts that keep their target in columns, and nothing extra for the others', async () => {
  route({ alerts: { enabled_rule_count: 3, items: [
    alert(),
    alert({ rule_id: 2, rule_name: 'スコア', rule_type: 'event_score', context_key: `${VC}:host-10:HostEvent`, condition: 'HostEvent' }),
    alert({ rule_id: 2, rule_name: 'スコア', rule_type: 'event_score', context_key: `${VC}:host-10:OtherEvent`, condition: 'OtherEvent' }),
    alert({ rule_id: 3, rule_name: '期限', rule_type: 'entity_state', context_key: `${VC}:host-10:host_certificate`, condition: 'host_certificate', stage: 'expired' }),
  ] } })
  const { container } = renderSection()
  const row = (await within(alertsRegion()).findByText('HostEvent')).closest('tr')!
  expect(within(row).getByText('イベントスコア')).toBeInTheDocument()
  expect(within(alertsRegion()).getByText('OtherEvent')).toBeInTheDocument()
  expect(container.querySelectorAll('.entity-alarms__condition')).toHaveLength(3)
  const state = within(alertsRegion()).getByText('ホストの証明書の期限（期限切れ）').closest('td')!
  expect(state).toHaveTextContent(/^状態と期限/)
})

it('links current alarm rows to the timeline by moid only', async () => {
  route()
  renderSection()
  const row = (await screen.findByText('Host CPU')).closest('tr')!
  const href = within(row).getByRole('link', { name: /Host CPU.*タイムラインで開く/ }).getAttribute('href')!
  expect(href).toContain('entity_moid=host-10')
  expect(href).not.toContain('entity=')
})

it.each([
  [{ enabled_rule_count: 0, items: [] }, '有効なアラートルールが無いため、確かめていません。'],
  [{ enabled_rule_count: 3, items: [] }, '有効なルール 3 件で、発火中のアラートはありません。'],
])('tells unchecked from checked when no alert is firing (%#)', async (alerts, text) => {
  route({ alerts })
  renderSection()
  expect(await within(alertsRegion()).findByText(text)).toBeInTheDocument()
})

it('shows a loading state before the alerts arrive, and nothing empty meanwhile', () => {
  vi.mocked(apiGet).mockImplementation(() => new Promise(() => {}))
  renderSection()
  expect(alertsRegion().querySelector('[aria-busy="true"]')).not.toBeNull()
  expect(within(alertsRegion()).queryByText(/発火中のアラートはありません/)).not.toBeInTheDocument()
})

it('reports a failed alerts request in the section with a retry', async () => {
  route({ alerts: new Error('down') })
  renderSection()
  expect(await within(alertsRegion()).findByText(/発火中のアラートを取得できませんでした。/)).toBeInTheDocument()
  route()
  fireEvent.click(within(alertsRegion()).getByRole('button', { name: '発火中のアラートを再試行' }))
  expect(await within(alertsRegion()).findByText('CPU 高負荷')).toBeInTheDocument()
})

it('says alarms are not collected when every vCenter has collection disabled', async () => {
  route({ active: { vcenters: [{ ...source, status: 'disabled', red_count: null, yellow_count: null }], items: [], next_cursor: null } })
  renderSection()
  expect(await screen.findByText('この環境では、アラームを収集していません。')).toBeInTheDocument()
})

it.each([['cluster', true], ['network', true], ['host', false], ['vm', false], ['datastore', false]] as const)(
  'explains that %s has no metric alerts: %s',
  async (kind, shown) => {
    route()
    renderSection({ kind })
    await within(alertsRegion()).findByText('CPU 高負荷')
    expect(screen.queryByText(NO_METRIC_ALERTS_NOTE) !== null).toBe(shown)
  },
)

it('reports the current critical alarm and firing alert counts for the header', async () => {
  route()
  const reportCount = vi.fn()
  renderSection({ reportCount })
  await waitFor(() => expect(reportCount).toHaveBeenCalledWith('alerts', 1, false))
  await waitFor(() => expect(reportCount).toHaveBeenCalledWith('alarms', 1, false))
})

it('reads each part once in the advanced period when the detail tab comes back (not twice)', async () => {
  route()
  const { update } = renderSection()
  await within(alertsRegion()).findByText('CPU 高負荷')
  await waitFor(() => expect(calls('/api/alarms/history')).toHaveLength(1))
  update({ active: false })
  const later = { from: '2026-12-09T00:10:00.000Z', to: '2026-12-09T06:10:00.000Z' }
  update({ active: true, period: later, refreshRevision: 1 })
  await waitFor(() => expect(calls('/api/alarms/history')).toHaveLength(2))
  await act(async () => { await new Promise((r) => setTimeout(r, 50)) })
  expect(calls('/api/alarms/active')).toHaveLength(2)
  expect(calls('/api/entities/alerts')).toHaveLength(2)
  expect(calls('/api/alarms/history')).toHaveLength(2)
  expect(String(calls('/api/alarms/history')[1][0])).toContain(encodeURIComponent(later.from).replace(/%3A/g, '%3A'))
})

it('does not request anything while the detail tab is hidden', () => {
  route()
  renderSection({ active: false })
  expect(apiGet).not.toHaveBeenCalled()
})

it('re-reads every part when the panel moves the period, keeping the rows without a busy state', async () => {
  route()
  const { update } = renderSection()
  await within(alertsRegion()).findByText('CPU 高負荷')
  const before = { active: calls('/api/alarms/active').length, alerts: calls('/api/entities/alerts').length }
  let resolveAlerts: (value: unknown) => void = () => {}
  vi.mocked(apiGet).mockImplementation(async (path: string) => {
    if (path.startsWith('/api/entities/alerts')) return new Promise((r) => { resolveAlerts = r })
    return path.startsWith('/api/alarms/active') ? { vcenters: [source], items: [alarm], next_cursor: null } : historyPage
  })
  const later = { from: '2026-12-09T00:05:00.000Z', to: '2026-12-09T06:05:00.000Z' }
  update({ period: later, refreshRevision: 1 })
  await waitFor(() => expect(calls('/api/entities/alerts').length).toBe(before.alerts + 1))
  expect(calls('/api/alarms/active').length).toBe(before.active + 1)
  const history = new URL(`http://x${calls('/api/alarms/history').at(-1)![0]}`)
  expect(history.searchParams.get('from')).toBe(later.from)
  expect(history.searchParams.get('to')).toBe(later.to)
  // 取り直しの間も行を残し、読み込み中の印（aria-busy）を付けない
  expect(within(alertsRegion()).getByText('CPU 高負荷')).toBeInTheDocument()
  expect(alertsRegion().querySelector('[aria-busy="true"]')).toBeNull()
  await act(async () => { resolveAlerts({ enabled_rule_count: 3, items: [alert({ rule_name: '新しいアラート' })] }) })
  expect(await within(alertsRegion()).findByText('新しいアラート')).toBeInTheDocument()
})

it('keeps the alert rows after a failed refresh and reports the header count as stale', async () => {
  route()
  const reportCount = vi.fn()
  const { update } = renderSection({ reportCount })
  await within(alertsRegion()).findByText('CPU 高負荷')
  route({ alerts: new Error('down') })
  update({ refreshRevision: 1 })
  expect(await within(alertsRegion()).findByText(/発火中のアラートを取得できませんでした。.*表示中の一覧は/)).toBeInTheDocument()
  expect(within(alertsRegion()).getByText('CPU 高負荷')).toBeInTheDocument()
  await waitFor(() => expect(reportCount).toHaveBeenLastCalledWith('alerts', 1, true))
})

it('has no timer of its own (the panel moves the period for every section)', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  route()
  renderSection()
  await within(alertsRegion()).findByText('CPU 高負荷')
  const before = vi.mocked(apiGet).mock.calls.length
  await act(async () => { await vi.advanceTimersByTimeAsync(3 * 60_000) })
  expect(vi.mocked(apiGet).mock.calls.length).toBe(before)
})
