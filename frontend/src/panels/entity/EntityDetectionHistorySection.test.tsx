import type { ReactNode } from 'react'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { apiGet } from '../../api'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { TimeZoneContext } from '../../datetime/timeZoneContext'
import { parseTimelineHash } from '../../routing/timelineHash'
import { EntityDetectionHistorySection } from './EntityDetectionHistorySection'
import type { EntitySectionProps } from './entitySections'

vi.mock('../../api', async (importOriginal) => ({ ...await importOriginal<typeof import('../../api')>(), apiGet: vi.fn() }))

const VC = '11111111-1111-4111-8111-111111111111'
const NOW = new Date('2026-12-09T06:00:00Z')
const SINCE = '2026-09-10T06:00:00Z'
let seq = 0
const row = (overrides: Record<string, unknown> = {}) => {
  seq += 1
  return {
    id: seq, pattern_id: 'host-conn-flapping', title: 'ホストの切断の繰り返し', level: 'error', unit_kind: 'entity',
    subject_key: 'host-1', device_id: null, entity_type: 'HostSystem', name: 'esx-1',
    first_utc: '2026-12-01T01:00:00Z', last_utc: '2026-12-01T01:20:00Z', event_count: 4, host_count: null, host_overflow: false,
    ...overrides,
  }
}
const page = (overrides: Record<string, unknown> = {}) => ({
  status: 'recorded', reason: null, recorded_since: SINCE, window_days: 90, items: [row()], next_cursor: null, ...overrides,
})

type Answer = unknown | Error
let answers: Answer[] = []
function respond(...values: Answer[]) {
  answers = values
  vi.mocked(apiGet).mockImplementation(async () => {
    const value = answers.length > 1 ? answers.shift() : answers[0]
    if (value instanceof Error) throw value
    return value
  })
}
const calls = () => vi.mocked(apiGet).mock.calls.map(([p]) => String(p)).filter((p) => p.startsWith('/api/event-patterns/history'))
const query = (n: number) => Object.fromEntries(new URLSearchParams(calls()[n].split('?')[1]))
const wrap = (child: ReactNode) => <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>{child}</TimeZoneContext.Provider>
const props = (overrides: Partial<EntitySectionProps> = {}): EntitySectionProps => ({
  vcenterId: VC, moid: 'host-1', kind: 'host', inInventory: true, range: '24h', active: true,
  period: { from: '2026-12-08T06:00:00.000Z', to: '2026-12-09T06:00:00.000Z' }, refreshRevision: 0,
  eventRetentionDays: 7, ...overrides,
})
const renderSection = (overrides: Partial<EntitySectionProps> = {}) => render(wrap(<EntityDetectionHistorySection {...props(overrides)} />))

beforeEach(() => {
  vi.resetAllMocks()
  seq = 0
  vi.useFakeTimers({ shouldAdvanceTime: true })
  vi.setSystemTime(NOW)
})
afterEach(() => vi.useRealTimers())

it('対象の検知の記録を新しい順の表で出し、件数は目安、行からその時刻のタイムラインを開ける', async () => {
  respond(page({ items: [row({ device_id: 'naa.600a', pattern_id: 'pdl', title: 'PDL', level: 'critical' }), row()] }))
  renderSection()
  const table = await screen.findByRole('table')
  expect(query(0)).toEqual({ vcenter_id: VC, entity_moid: 'host-1' })
  expect(within(table).getByRole('columnheader', { name: '件数（目安）' })).toBeInTheDocument()
  const [, pdl, flap] = within(table).getAllByRole('row')
  expect(within(pdl).getByText('PDL')).toBeInTheDocument()
  expect(within(pdl).getByText('naa.600a')).toBeInTheDocument()
  expect(within(flap).getByText(
    `${formatIsoInTimeZone('2026-12-01T01:00:00Z', 'UTC')} ～ ${formatIsoInTimeZone('2026-12-01T01:20:00Z', 'UTC')}`,
  )).toBeInTheDocument()
  expect(within(flap).getByText('4')).toBeInTheDocument()
  const link = within(flap).getByRole('link', { name: /タイムライン/ })
  const parsed = parseTimelineHash(link.getAttribute('href')!)?.conditions
  expect(parsed).toMatchObject({ vcenterId: VC, entityMoid: 'host-1', anchor: '2026-12-01T01:00:00.000Z' })
  expect(parsed?.range).toEqual({ mode: 'fixed', from: '2026-12-01T00:30:00.000Z', to: '2026-12-01T01:50:00.000Z' })
  // 保持期間と、まとまりを含まないこと。
  expect(screen.getByText(/イベントは 7 日で消えます。記録は 90 日残ります。/)).toBeInTheDocument()
  expect(screen.getByText(/まとまり（2 台以上）の記録は含みません/)).toBeInTheDocument()
})

it('パターンで絞って開いたときは条件を見せ、すべてのパターンに戻せる', async () => {
  respond(page())
  renderSection({ pattern: 'host-conn-flapping' })
  await screen.findByRole('table')
  expect(query(0)).toEqual({ vcenter_id: VC, entity_moid: 'host-1', pattern: 'host-conn-flapping' })
  expect(screen.getByText('パターン「ホストの切断の繰り返し」の検知だけを出しています。')).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'すべてのパターンを表示' })).toHaveAttribute(
    'href', `#/entity/${VC}/host-1?range=24h`,
  )
})

it('続きを読み込み、先頭から読み直すと 1 ページ目に戻る（ページの間で延びた行の抜けを直す）', async () => {
  respond(page({ next_cursor: 'c1' }), page({ items: [row({ title: '2 ページ目' })], next_cursor: null }), page({ items: [row({ title: '読み直し' })] }))
  renderSection()
  await screen.findByRole('table')
  expect(screen.getByText(/ページを送る間に記録が延びると、行が抜けることがあります/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '続きを読み込む' }))
  expect(await screen.findByText('2 ページ目')).toBeInTheDocument()
  expect(query(1)).toEqual({ vcenter_id: VC, entity_moid: 'host-1', cursor: 'c1' })
  expect(screen.getAllByRole('row')).toHaveLength(3)
  expect(screen.queryByRole('button', { name: '続きを読み込む' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '先頭から読み直す' }))
  expect(await screen.findByText('読み直し')).toBeInTheDocument()
  expect(query(2)).toEqual({ vcenter_id: VC, entity_moid: 'host-1' })
  expect(screen.queryByText('2 ページ目')).not.toBeInTheDocument()
})

it('続きを読んだ後は自動の読み直しで 1 ページ目に戻さず、絞りを外したら読み直しを止めない', async () => {
  respond(page({ next_cursor: 'c1' }), page({ items: [row({ title: '2 ページ目' })] }), page({ items: [row({ title: '絞りなし' })] }), page({ items: [row({ title: '自動の読み直し' })] }))
  const view = renderSection({ pattern: 'host-conn-flapping' })
  await screen.findByRole('table')
  fireEvent.click(screen.getByRole('button', { name: '続きを読み込む' }))
  expect(await screen.findByText('2 ページ目')).toBeInTheDocument()
  view.rerender(wrap(<EntityDetectionHistorySection {...props({ pattern: 'host-conn-flapping', refreshRevision: 1 })} />))
  await Promise.resolve()
  expect(calls()).toHaveLength(2)
  view.rerender(wrap(<EntityDetectionHistorySection {...props({ pattern: null, refreshRevision: 1 })} />))
  expect(await screen.findByText('絞りなし')).toBeInTheDocument()
  expect(query(2)).toEqual({ vcenter_id: VC, entity_moid: 'host-1' })
  view.rerender(wrap(<EntityDetectionHistorySection {...props({ pattern: null, refreshRevision: 2 })} />))
  expect(await screen.findByText('自動の読み直し')).toBeInTheDocument()
  expect(calls()).toHaveLength(4)
})

it('続きの読み込みに失敗したら、読んだ行を残して理由を出し、もう一度押せる', async () => {
  respond(page({ next_cursor: 'c1' }), new Error('boom'), page({ items: [row({ title: '2 ページ目' })] }))
  renderSection()
  await screen.findByRole('table')
  fireEvent.click(screen.getByRole('button', { name: '続きを読み込む' }))
  expect(await screen.findByText(/続きを取得できませんでした/)).toBeInTheDocument()
  expect(screen.getAllByRole('row')).toHaveLength(2)
  fireEvent.click(screen.getByRole('button', { name: '続きを読み込む' }))
  expect(await screen.findByText('2 ページ目')).toBeInTheDocument()
})

it.each([
  ['disabled', '検知の記録を止めているため、新しい検知は記録されません。'],
  ['no_cursor', 'この vCenter の検知の記録はまだありません。'],
  ['stale', '検知の記録のジョブが動いていないため、最近の検知が載っていないことがあります。'],
  ['later', '記録していないため、一覧がすべてとは限りません。'],
  [null, '記録していないため、一覧がすべてとは限りません。'],
])('記録していない（%s）ときは理由を出し、0 件を「無い」と言い切らない', async (reason, text) => {
  respond(page({ status: 'not_recorded', reason, items: [], recorded_since: null }))
  renderSection()
  expect(await screen.findByText(text)).toBeInTheDocument()
  expect(screen.getByText('記録された検知はありません。')).toBeInTheDocument()
  expect(screen.queryByText(/記録されていません/)).not.toBeInTheDocument()
})

it('記録しているときの 0 件は、記録の始まりの日時を添えて出す', async () => {
  respond(page({ items: [] }))
  renderSection()
  expect(await screen.findByText(
    `記録の始まり（${formatIsoInTimeZone(SINCE, 'UTC')}）以降、この対象の障害パターンの検知は記録されていません。`,
  )).toBeInTheDocument()
})

it('壊れた応答と失敗は、一覧の位置に理由と再試行を出す', async () => {
  respond({ status: 'recorded', items: [{ id: 'x' }] }, page())
  renderSection()
  expect(await screen.findByRole('alert')).toHaveTextContent('障害パターンの検知の記録を取得できませんでした。')
  fireEvent.click(screen.getByRole('button', { name: '障害パターンの検知の記録を再試行' }))
  expect(await screen.findByRole('table')).toBeInTheDocument()
})

it('隠れている間は読まない', async () => {
  respond(page())
  renderSection({ active: false })
  await Promise.resolve()
  expect(calls()).toHaveLength(0)
})
