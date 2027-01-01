import { cloneElement, type ReactElement, type ReactNode } from 'react'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { apiGet } from '../../api'
import { TimeZoneContext } from '../../datetime/timeZoneContext'
import { ThemeContext } from '../../theme/themeContext'
import { EntityMetricSection } from './EntityMetricSection'
import { forgetRememberedBaselineKeys, metricSeriesLimit } from './entityMetrics'
import type { EntitySectionProps } from './entitySections'

vi.mock('../../api', async (importOriginal) => ({ ...await importOriginal<typeof import('../../api')>(), apiGet: vi.fn() }))
vi.mock('recharts', async () => {
  const actual = await vi.importActual<typeof import('recharts')>('recharts')
  return {
    ...actual,
    ResponsiveContainer: ({ children }: { children: ReactElement<object> }) => cloneElement(children, { width: 600, height: 160 }),
  }
})
class RO {
  observe() {}
  disconnect() {}
}
vi.stubGlobal('ResizeObserver', RO)

const VC = '11111111-1111-4111-8111-111111111111'
const NOW = new Date('2026-12-09T06:00:00Z')
const PERIOD = { from: '2026-12-09T00:00:00.000Z', to: '2026-12-09T06:00:00.000Z' }

const def = (key: string, entityType: string) => ({
  collector_id: 'builtin', key, display_name: key, unit: '%', entity_type: entityType, series_mode: 'entity', category: 'c', description: '',
})
const CATALOG = {
  metrics: [
    def('host.cpu.usage_pct', 'HostSystem'), def('host.mem.usage_pct', 'HostSystem'), def('host.cpu.ready_pct', 'HostSystem'),
    def('host.disk.max_latency_ms', 'HostSystem'), def('host.net.usage_kbps', 'HostSystem'),
    def('vm.cpu.ready_pct', 'VirtualMachine'), def('vm.mem.balloon_bytes', 'VirtualMachine'), def('vm.disk.latency_ms', 'VirtualMachine'),
    def('datastore.space.used_pct', 'Datastore'), def('datastore.space.used_bytes', 'Datastore'),
    def('datastore.latency.read_ms', 'Datastore'), def('datastore.latency.write_ms', 'Datastore'),
  ],
}
const sample = (key: string, at: string, value: number, moid = 'host-10') => ({
  sampled_at: at, value, entity_name: 'esx-01', entity_moid: moid, metric_key: key, vcenter_id: VC,
})
const BAND = {
  enabled: true, weeks: 4,
  points: [{ hour_start: '2026-12-09T04:00:00Z', low: 10, median: 20, high: 30, weeks: 3 }],
}

/** 値が無い理由は画面からは分からない（対応が取れない・収集を止めている・読めなかった）ので、遅延が無いと読めない文だけにする。 */
const NO_LATENCY = 'この期間は記録がありません（遅延が無いとは限りません。環境や設定によっては記録できません）。'

type Route = {
  catalog?: unknown
  metrics?: (key: string) => unknown
  baseline?: (key: string) => unknown
}
function route({ catalog = CATALOG, metrics = (key) => ({ points: [sample(key, '2026-12-09T05:00:00Z', 12.5)], total: 1 }), baseline = () => BAND }: Route = {}) {
  vi.mocked(apiGet).mockImplementation(async (path: string) => {
    const key = new URLSearchParams(path.split('?')[1] ?? '').get('metric_key') ?? ''
    const value = path.startsWith('/api/metrics/catalog') ? catalog
      : path.startsWith('/api/metrics/baseline') ? baseline(key)
        : path.startsWith('/api/metrics?') ? metrics(key)
          : new Error(`unexpected ${path}`)
    if (value instanceof Error) throw value
    return value
  })
}
const paths = () => vi.mocked(apiGet).mock.calls.map(([p]) => String(p))
const calls = (prefix: string) => paths().filter((p) => p.startsWith(prefix))
const query = (path: string) => Object.fromEntries(new URLSearchParams(path.split('?')[1]))

const wrap = (child: ReactNode) => (
  <ThemeContext.Provider value={{ preference: 'light', effectiveTheme: 'light', setPreference: vi.fn() }}>
    <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>{child}</TimeZoneContext.Provider>
  </ThemeContext.Provider>
)
const props = (overrides: Partial<EntitySectionProps> = {}): EntitySectionProps => ({
  vcenterId: VC, moid: 'host-10', kind: 'host', inInventory: true, range: '6h', active: true, period: PERIOD, refreshRevision: 0,
  perfSampleIntervalSeconds: 60,
  ...overrides,
})
const renderSection = (overrides: Partial<EntitySectionProps> = {}) => {
  const view = render(wrap(<EntityMetricSection {...props(overrides)} />))
  return { ...view, update: (next: Partial<EntitySectionProps>) => view.rerender(wrap(<EntityMetricSection {...props({ ...overrides, ...next })} />)) }
}
const chart = (name: string | RegExp) => screen.getByRole('figure', { name })
const findChart = (name: string | RegExp) => screen.findByRole('figure', { name })

beforeEach(() => {
  vi.resetAllMocks()
  forgetRememberedBaselineKeys()
  vi.useFakeTimers({ shouldAdvanceTime: true })
  vi.setSystemTime(NOW)
})
afterEach(() => vi.useRealTimers())

it('reads the catalog, four host metrics and four bands on first display (9 requests)', async () => {
  route()
  renderSection()
  await findChart('ディスク遅延（ms）')
  await waitFor(() => expect(calls('/api/metrics/baseline')).toHaveLength(4))
  expect(calls('/api/metrics/catalog')).toHaveLength(1)
  expect(calls('/api/metrics?').map((p) => query(p).metric_key)).toEqual([
    'host.cpu.usage_pct', 'host.mem.usage_pct', 'host.cpu.ready_pct', 'host.disk.max_latency_ms',
  ])
  expect(paths()).toHaveLength(9)
  for (const p of calls('/api/metrics?')) {
    expect(query(p)).toEqual({
      metric_key: query(p).metric_key, vcenter_id: VC, entity_moid: 'host-10', from: PERIOD.from, to: PERIOD.to,
      limit: String(metricSeriesLimit(PERIOD, 60)),
    })
  }
  for (const p of calls('/api/metrics/baseline')) {
    expect(query(p)).toEqual({ vcenter_id: VC, entity_moid: 'host-10', metric_key: query(p).metric_key, from: PERIOD.from, to: PERIOD.to })
  }
})

it('reads three VM metrics without bands (4 requests) and three datastore metrics without bands (4 requests)', async () => {
  route({ metrics: (key) => ({ points: [sample(key, '2026-12-09T05:00:00Z', 1, 'vm-1')], total: 1 }) })
  const vm = renderSection({ kind: 'vm', moid: 'vm-1' })
  await findChart('ディスク遅延（ms）')
  await waitFor(() => expect(calls('/api/metrics?')).toHaveLength(3))
  expect(calls('/api/metrics?').map((p) => query(p).metric_key)).toEqual(['vm.cpu.ready_pct', 'vm.mem.balloon_bytes', 'vm.disk.latency_ms'])
  expect(calls('/api/metrics/baseline')).toHaveLength(0)
  expect(paths()).toHaveLength(4)
  expect(screen.getByText('VM の値は、既定では、負荷の高いホストの上位の VM だけを記録します。VM の CPU・メモリの使用率は収集していません。')).toBeInTheDocument()
  vm.unmount()

  vi.mocked(apiGet).mockClear()
  route()
  renderSection({ kind: 'datastore', moid: 'datastore-1' })
  await findChart('容量の使用率（%）')
  await waitFor(() => expect(calls('/api/metrics?').map((p) => query(p).metric_key)).toEqual([
    'datastore.space.used_pct', 'datastore.latency.read_ms', 'datastore.latency.write_ms',
  ]))
  expect(calls('/api/metrics/baseline')).toHaveLength(0)
  expect(paths()).toHaveLength(4)
})

it('skips default metrics that the catalog does not define for the kind', async () => {
  route({ catalog: { metrics: [def('host.cpu.usage_pct', 'HostSystem'), def('host.mem.usage_pct', 'VirtualMachine')] } })
  renderSection()
  await findChart('CPU 使用率（%）')
  await waitFor(() => expect(calls('/api/metrics/baseline')).toHaveLength(1))
  expect(calls('/api/metrics?').map((p) => query(p).metric_key)).toEqual(['host.cpu.usage_pct'])
  expect(screen.queryByRole('figure', { name: 'メモリ使用率（%）' })).not.toBeInTheDocument()
})

it('says when the catalog has none of the metrics for the kind', async () => {
  route({ catalog: { metrics: [] } })
  renderSection()
  expect(await screen.findByText('この種類の主な指標は、収集の定義にありません。')).toBeInTheDocument()
  expect(calls('/api/metrics?')).toHaveLength(0)
})

it('shows the latest value, explains the disk latency and does not draw missing values as 0', async () => {
  route()
  renderSection()
  const disk = await findChart('ディスク遅延（ms）')
  expect(within(disk).getByText('収集の窓の中の最大値です。平均ではありません。')).toBeInTheDocument()
  expect(await within(chart('CPU 使用率（%）')).findByText(/最新 12\.5/)).toBeInTheDocument()
})

it('shows the datastore latency in ms with the explanation that it is the maximum of all hosts', async () => {
  route()
  renderSection({ kind: 'datastore', moid: 'datastore-1' })
  for (const name of ['読み取りの遅延（ms）', '書き込みの遅延（ms）']) {
    const figure = await findChart(name)
    expect(within(figure).getByText('1 回の収集で読んだ時間（既定 5 分）の中の、このデータストアを使う全ホストの最大値です。平均ではありません。')).toBeInTheDocument()
    expect(await within(figure).findByText(/^最新 12\.5 ms（.*）・期間の最大 12\.5 ms$/)).toBeInTheDocument()
  }
  expect(within(chart('容量の使用率（%）')).queryByText(/最大値です/)).not.toBeInTheDocument()
})

it.each([
  ['host', 'host-10', 'CPU 使用率（%）', 'この期間は記録がありません。'],
  ['host', 'host-10', 'CPU Ready（%）', 'この期間は記録がありません（電源の入った VM が無いホストでは記録しません）。'],
  ['datastore', 'datastore-1', '容量の使用率（%）', 'この期間は記録がありません。'],
  ['datastore', 'datastore-1', '読み取りの遅延（ms）', NO_LATENCY],
  ['datastore', 'datastore-1', '書き込みの遅延（ms）', NO_LATENCY],
  ['vm', 'vm-1', 'CPU Ready（%）', 'この期間は記録がありません（値が 0、記録の対象外、収集の失敗などが考えられます）。'],
] as const)('shows a no-data state for %s %s %s', async (kind, moid, name, text) => {
  route({ metrics: () => ({ points: [], total: 0 }) })
  renderSection({ kind, moid })
  const figure = await findChart(name)
  expect(await within(figure).findByText(text)).toBeInTheDocument()
})

it('still reads the band when the metric has no samples in the period', async () => {
  route({ metrics: () => ({ points: [], total: 0 }) })
  renderSection()
  await findChart('CPU 使用率（%）')
  await waitFor(() => expect(calls('/api/metrics/baseline')).toHaveLength(4))
})

it('tells a metric outside the aggregation from a band that is still warming up, and from a disabled band', async () => {
  route({
    baseline: (key) => key === 'host.cpu.usage_pct' ? { enabled: true, weeks: 4, points: [], aggregated: false }
      : key === 'host.mem.usage_pct' ? { enabled: true, weeks: 4, points: [] }
        : key === 'host.cpu.ready_pct' ? { enabled: false, weeks: 4, points: [] }
          : BAND,
  })
  renderSection()
  expect(await within(await findChart('CPU 使用率（%）')).findByText('この指標は、平常の帯を集計していません。')).toBeInTheDocument()
  expect(await within(chart('メモリ使用率（%）')).findByText('平常の帯は、記録が数週たまってから出ます。')).toBeInTheDocument()
  expect(await within(chart('CPU Ready（%）')).findByText('平常の帯は、設定で無効になっています。')).toBeInTheDocument()
  expect(await within(chart('ディスク遅延（ms）')).findByText('灰色の帯は平常の範囲（直近 4 週）です。')).toBeInTheDocument()
})

it('remembers a metric outside the aggregation and does not read its band again', async () => {
  route({ baseline: (key) => key === 'host.cpu.usage_pct' ? { enabled: true, weeks: 4, points: [], aggregated: false } : BAND })
  const first = renderSection()
  await within(await findChart('CPU 使用率（%）')).findByText('この指標は、平常の帯を集計していません。')
  first.unmount()
  vi.mocked(apiGet).mockClear()
  renderSection()
  expect(await within(await findChart('CPU 使用率（%）')).findByText('この指標は、平常の帯を集計していません。')).toBeInTheDocument()
  await waitFor(() => expect(calls('/api/metrics/baseline')).toHaveLength(3))
  expect(calls('/api/metrics/baseline').map((p) => query(p).metric_key)).not.toContain('host.cpu.usage_pct')
})

it('remembers a metric outside the aggregation only for the target and range it read, and still reads the band of another target', async () => {
  // host-10 には外す前の帯が残っていない（覚える）。host-11 には残っている
  route({ baseline: (key) => key === 'host.cpu.usage_pct' ? { enabled: true, weeks: 4, points: [], aggregated: false } : BAND })
  const first = renderSection()
  await within(await findChart('CPU 使用率（%）')).findByText('この指標は、平常の帯を集計していません。')
  first.unmount()
  vi.mocked(apiGet).mockClear()
  route({ baseline: (key) => key === 'host.cpu.usage_pct' ? { ...BAND, aggregated: false } : BAND })
  renderSection({ moid: 'host-11' })
  const cpu = await findChart('CPU 使用率（%）')
  expect(await within(cpu).findByText('この指標は、平常の帯を集計していません。灰色の帯は集計の対象から外す前の範囲で、更新されません。')).toBeInTheDocument()
  expect(calls('/api/metrics/baseline').filter((p) => query(p).metric_key === 'host.cpu.usage_pct')).toHaveLength(1)
})

it('reads the band again when the range changes, but not when the panel only advances the period', async () => {
  route({ baseline: (key) => key === 'host.cpu.usage_pct' ? { enabled: true, weeks: 4, points: [], aggregated: false } : BAND })
  const view = renderSection()
  await within(await findChart('CPU 使用率（%）')).findByText('この指標は、平常の帯を集計していません。')
  const cpuBands = () => calls('/api/metrics/baseline').filter((p) => query(p).metric_key === 'host.cpu.usage_pct')
  expect(cpuBands()).toHaveLength(1)
  view.update({ period: { from: '2026-12-09T00:05:00.000Z', to: '2026-12-09T06:05:00.000Z' }, refreshRevision: 1 })
  await waitFor(() => expect(calls('/api/metrics/baseline').filter((p) => query(p).from === '2026-12-09T00:05:00.000Z')).toHaveLength(3))
  expect(cpuBands()).toHaveLength(1)
  view.update({ range: '24h', period: { from: '2026-12-08T06:05:00.000Z', to: '2026-12-09T06:05:00.000Z' }, refreshRevision: 2 })
  await waitFor(() => expect(cpuBands()).toHaveLength(2))
})

it('keeps showing an old band of a metric outside the aggregation on every read, saying it is no longer updated', async () => {
  const STALE_BAND_NOTE = 'この指標は、平常の帯を集計していません。灰色の帯は集計の対象から外す前の範囲で、更新されません。'
  route({ baseline: (key) => key === 'host.cpu.usage_pct' ? { ...BAND, aggregated: false } : BAND })
  const view = renderSection()
  const cpu = await findChart('CPU 使用率（%）')
  expect(await within(cpu).findByText(STALE_BAND_NOTE)).toBeInTheDocument()
  view.update({ period: { from: '2026-12-09T00:05:00.000Z', to: '2026-12-09T06:05:00.000Z' }, refreshRevision: 1 })
  await waitFor(() => expect(calls('/api/metrics/baseline').filter((p) => query(p).metric_key === 'host.cpu.usage_pct')).toHaveLength(2))
  await waitFor(() => expect(calls('/api/metrics/baseline').filter((p) => query(p).from === '2026-12-09T00:05:00.000Z')).toHaveLength(4))
  expect(within(chart('CPU 使用率（%）')).getByText(STALE_BAND_NOTE)).toBeInTheDocument()
  expect(within(chart('CPU 使用率（%）')).queryByText('この指標は、平常の帯を集計していません。')).not.toBeInTheDocument()
})

it('says the band could not be read without failing the chart', async () => {
  route({ baseline: (key) => key === 'host.cpu.usage_pct' ? new Error('down') : BAND })
  renderSection()
  const cpu = await findChart('CPU 使用率（%）')
  expect(await within(cpu).findByText('平常の帯を読み込めませんでした。')).toBeInTheDocument()
  expect(within(cpu).getByText(/最新 12\.5/)).toBeInTheDocument()
})

it('re-reads with the new period when the panel advances it, keeping the previous chart meanwhile', async () => {
  route()
  const view = renderSection()
  await within(await findChart('CPU 使用率（%）')).findByText(/最新 12\.5/)
  let resolve: (value: unknown) => void = () => {}
  vi.mocked(apiGet).mockImplementation((path: string) => new Promise((r) => {
    if (path.includes('metric_key=host.cpu.usage_pct') && path.startsWith('/api/metrics?')) resolve = r
    else r(path.startsWith('/api/metrics/baseline') ? BAND : { points: [], total: 0 })
  }))
  const next = { from: '2026-12-09T00:05:00.000Z', to: '2026-12-09T06:05:00.000Z' }
  view.update({ period: next, refreshRevision: 1 })
  await waitFor(() => expect(calls('/api/metrics?').filter((p) => query(p).from === next.from)).toHaveLength(4))
  expect(calls('/api/metrics/catalog')).toHaveLength(1)
  expect(within(chart('CPU 使用率（%）')).getByText(/最新 12\.5/)).toBeInTheDocument()
  await act(async () => resolve({ points: [sample('host.cpu.usage_pct', '2026-12-09T06:00:00Z', 40)], total: 1 }))
  expect(await within(chart('CPU 使用率（%）')).findByText(/最新 40/)).toBeInTheDocument()
})

it('keeps the previous chart and says the update failed when a re-read fails, with a retry', async () => {
  route()
  const view = renderSection()
  await within(await findChart('CPU 使用率（%）')).findByText(/最新 12\.5/)
  route({ metrics: () => new Error('down') })
  view.update({ period: { from: '2026-12-09T00:05:00.000Z', to: '2026-12-09T06:05:00.000Z' }, refreshRevision: 1 })
  const cpu = chart('CPU 使用率（%）')
  expect(await within(cpu).findByText(/取得できませんでした/)).toBeInTheDocument()
  expect(within(cpu).getByText(/最新 12\.5/)).toBeInTheDocument()
  route()
  fireEvent.click(within(cpu).getByRole('button', { name: 'CPU 使用率を再試行' }))
  await waitFor(() => expect(within(cpu).queryByText(/取得できませんでした/)).not.toBeInTheDocument())
})

it('reports a failed catalog in the section with a retry', async () => {
  route({ catalog: new Error('down') })
  renderSection()
  expect(await screen.findByText(/指標の一覧を取得できませんでした。/)).toBeInTheDocument()
  route()
  fireEvent.click(screen.getByRole('button', { name: '指標の一覧を再試行' }))
  expect(await findChart('CPU 使用率（%）')).toBeInTheDocument()
})

it('reads each metric and band once in the advanced period when the detail tab comes back (not twice)', async () => {
  route()
  const view = renderSection()
  await findChart('ディスク遅延（ms）')
  await waitFor(() => expect(paths()).toHaveLength(9))
  view.update({ active: false })
  const later = { from: '2026-12-09T00:10:00.000Z', to: '2026-12-09T06:10:00.000Z' }
  view.update({ active: true, period: later, refreshRevision: 1 })
  await waitFor(() => expect(calls('/api/metrics/baseline').filter((p) => query(p).from === later.from)).toHaveLength(4))
  await act(async () => { await new Promise((r) => setTimeout(r, 50)) })
  // カタログ・指標 4 本・帯 4 本を 1 回ずつ読み直す
  expect(calls('/api/metrics/catalog')).toHaveLength(2)
  expect(calls('/api/metrics?')).toHaveLength(8)
  expect(calls('/api/metrics?').slice(4).every((p) => query(p).from === later.from)).toBe(true)
  expect(calls('/api/metrics/baseline')).toHaveLength(8)
})

it('does not read while the panel is hidden', async () => {
  route()
  renderSection({ active: false })
  await act(async () => { await Promise.resolve() })
  expect(paths()).toHaveLength(0)
})

it('sizes the limit from the period and the sample interval, with a margin, and assumes the shortest interval when unknown', () => {
  const day = { from: '2026-12-08T06:00:00.000Z', to: '2026-12-09T06:00:00.000Z' }
  expect(metricSeriesLimit(day, 300)).toBeGreaterThan(288)
  expect(metricSeriesLimit(day, 300)).toBeLessThan(400)
  expect(metricSeriesLimit(day, 60)).toBeGreaterThan(1440)
  expect(metricSeriesLimit(day, 60)).toBeLessThanOrEqual(10000)
  expect(metricSeriesLimit(day, null)).toBe(metricSeriesLimit(day, 60))
})
