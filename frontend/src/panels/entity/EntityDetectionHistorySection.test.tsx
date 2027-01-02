import type { ReactNode } from 'react'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { ApiError, apiGet } from '../../api'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { historyDate } from '../timeline/detectionHistory'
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
/** パターンの一覧（``GET /api/event-patterns``）。0 件のときの題を引く。 */
const CATALOG = [{
  id: 'host-conn-flapping', title: 'ホストの切断の繰り返し', description: '', level: 'error', kind: 'repeat',
  steps: [{ event_types: ['x'] }], within_minutes: 10, min_count: 3, subject: null,
}]
let catalog: unknown = CATALOG
function respond(...values: Answer[]) {
  answers = values
  vi.mocked(apiGet).mockImplementation(async (path: string) => {
    if (path === '/api/event-patterns') {
      if (catalog instanceof Error) throw catalog
      return catalog
    }
    const value = answers.length > 1 ? answers.shift() : answers[0]
    if (value instanceof Error) throw value
    return value
  })
}
type Deferred = { promise: Promise<unknown>; resolve: (value: unknown) => void }
const deferred = (): Deferred => {
  let resolve!: (value: unknown) => void
  const promise = new Promise((res) => { resolve = res })
  return { promise, resolve }
}
/** 要求の URL で答えを決める（遅れて届く応答の再現に使う）。 */
function route(answer: (path: string, n: number) => unknown) {
  let n = 0
  vi.mocked(apiGet).mockImplementation(async (path: string) => {
    if (path === '/api/event-patterns') return CATALOG
    n += 1
    return answer(path, n)
  })
}
const timeOnly = (iso: string) => new Intl.DateTimeFormat(undefined, { timeStyle: 'medium', timeZone: 'UTC' }).format(new Date(iso))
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
  catalog = CATALOG
  vi.useFakeTimers({ shouldAdvanceTime: true })
  vi.setSystemTime(NOW)
})
afterEach(() => vi.useRealTimers())

it('対象の検知の記録を新しい順の表で出し、件数は目安、行からその時刻のタイムラインを開ける', async () => {
  respond(page({ items: [
    row({ device_id: 'naa.600a', pattern_id: 'pdl', title: 'PDL', level: 'critical', first_utc: '2026-11-30T23:50:00Z' }), row(),
  ] }))
  renderSection()
  const table = await screen.findByRole('table')
  expect(query(0)).toEqual({ vcenter_id: VC, entity_moid: 'host-1' })
  expect(within(table).getByRole('columnheader', { name: '件数（目安）' })).toBeInTheDocument()
  const [, pdl, flap] = within(table).getAllByRole('row')
  expect(within(pdl).getByText('PDL')).toBeInTheDocument()
  expect(within(pdl).getByText('naa.600a')).toBeInTheDocument()
  // 日をまたぐ回は終わりも日付から、同じ日なら終わりは時刻だけ
  expect(within(pdl).getByText(
    `${formatIsoInTimeZone('2026-11-30T23:50:00Z', 'UTC')} ～ ${formatIsoInTimeZone('2026-12-01T01:20:00Z', 'UTC')}`,
  )).toBeInTheDocument()
  expect(within(flap).getByText(
    `${formatIsoInTimeZone('2026-12-01T01:00:00Z', 'UTC')} ～ ${timeOnly('2026-12-01T01:20:00Z')}`,
  )).toBeInTheDocument()
  expect(within(flap).getByText('4')).toBeInTheDocument()
  // 同じ名前のリンクが並ぶので、始まりの日時を名前に入れる
  const link = within(flap).getByRole('link', {
    name: `その時刻のタイムライン（${formatIsoInTimeZone('2026-12-01T01:00:00Z', 'UTC')} から）`,
  })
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
  expect(screen.queryByText(/自動の読み直しを止めています/)).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '続きを読み込む' }))
  expect(await screen.findByText('2 ページ目')).toBeInTheDocument()
  expect(query(1)).toEqual({ vcenter_id: VC, entity_moid: 'host-1', cursor: 'c1' })
  expect(screen.getAllByRole('row')).toHaveLength(3)
  // 増えた行の数を読み上げで知らせ、自動の読み直しを止めていることを書く
  expect(screen.getByRole('status')).toHaveTextContent('1 件を読み足しました（表示中 2 件）。')
  expect(screen.getByText(/続きを読んだ一覧を残すため、自動の読み直しを止めています/)).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '続きを読み込む' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '先頭から読み直す' }))
  expect(await screen.findByText('読み直し')).toBeInTheDocument()
  expect(query(2)).toEqual({ vcenter_id: VC, entity_moid: 'host-1' })
  expect(screen.queryByText('2 ページ目')).not.toBeInTheDocument()
  expect(screen.queryByText(/自動の読み直しを止めています/)).not.toBeInTheDocument()
})

it('絞りを外して同じパターンに戻ると、1 ページ目だけなので自動の読み直しを止めない（レビューの R3）', async () => {
  route((path, n) => (path.includes('cursor=')
    ? page({ items: [row({ title: '2 ページ目' })] })
    : page({ items: [row({ title: `1 ページ目 ${n}` })], next_cursor: 'c1' })))
  const view = renderSection({ pattern: 'host-conn-flapping' })
  await screen.findByText('1 ページ目 1')
  fireEvent.click(screen.getByRole('button', { name: '続きを読み込む' }))
  await screen.findByText('2 ページ目')
  view.rerender(wrap(<EntityDetectionHistorySection {...props({ pattern: null, refreshRevision: 1 })} />))
  await screen.findByText('1 ページ目 3')
  view.rerender(wrap(<EntityDetectionHistorySection {...props({ pattern: 'host-conn-flapping', refreshRevision: 1 })} />))
  await screen.findByText('1 ページ目 4')
  view.rerender(wrap(<EntityDetectionHistorySection {...props({ pattern: 'host-conn-flapping', refreshRevision: 2 })} />))
  expect(await screen.findByText('1 ページ目 5')).toBeInTheDocument()
})

it('続きの読み込み中に絞りを替えて戻っても、古い続きを新しい 1 ページ目に足さない（レビューの R2・M8）', async () => {
  const slow = deferred()
  route((path, n) => (path.includes('cursor=') ? slow.promise : page({ items: [row({ title: `1 ページ目 ${n}` })], next_cursor: 'c1' })))
  const view = renderSection({ pattern: 'host-conn-flapping' })
  await screen.findByText('1 ページ目 1')
  fireEvent.click(screen.getByRole('button', { name: '続きを読み込む' }))
  view.rerender(wrap(<EntityDetectionHistorySection {...props({ pattern: null })} />))
  await screen.findByText('1 ページ目 3')
  view.rerender(wrap(<EntityDetectionHistorySection {...props({ pattern: 'host-conn-flapping' })} />))
  await screen.findByText('1 ページ目 4')
  await act(async () => { slow.resolve(page({ items: [row({ title: '古い続き' })] })) })
  expect(screen.queryByText('古い続き')).not.toBeInTheDocument()
  expect(screen.getAllByRole('row')).toHaveLength(2)
  expect(screen.getByRole('button', { name: '続きを読み込む' })).toBeInTheDocument()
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
  // 記録の始まりは、タイムラインのカードと同じ形（設定のタイムゾーンの日付）
  expect(await screen.findByText(
    `記録の始まり（${historyDate(SINCE, 'UTC')}）以降、この対象の障害パターンの検知は記録されていません。`,
  )).toBeInTheDocument()
})

it.each([['行があるとき', [row()]], ['0 件のとき', []]])('記録の始まりが遅いパターンを、始まりの日時を添えて知らせる（%s）', async (_name, items) => {
  const started = '2026-12-01T00:00:00Z'
  const at = (value: string) => formatIsoInTimeZone(value, 'UTC', { omitSeconds: true })
  const names = ['B', 'C', 'D', 'E', 'F', 'G'].map((title) => ({ pattern_id: title, title, recorded_since: started }))
  respond(page({ items, later_starts: [{ pattern_id: 'pdl', title: 'PDL', recorded_since: null }, ...names] }))
  renderSection()
  expect(await screen.findByText(
    `一部のパターンは、記録の始まりが vCenter の記録の始まり（${at(SINCE)}）より後です: PDL（まだ記録していません）、`
    + `${['B', 'C', 'D', 'E'].map((title) => `${title}（${at(started)} から）`).join('、')}、ほか 2 件。`,
  )).toBeInTheDocument()
})

it('遅いパターンが無いときと、項目の無い応答では、始まりの注記を出さない', async () => {
  respond(page({ later_starts: [] }), page())
  const view = renderSection()
  await screen.findByRole('table')
  expect(screen.queryByText(/一部のパターンは/)).not.toBeInTheDocument()
  view.unmount()
  renderSection()
  await screen.findByRole('table')
  expect(screen.queryByText(/一部のパターンは/)).not.toBeInTheDocument()
})

it('始まりの遅いパターンがあるときの 0 件は、vCenter の始まり以降に無いと言い切らない', async () => {
  respond(page({ items: [], later_starts: [{ pattern_id: 'pdl', title: 'PDL', recorded_since: null }] }))
  renderSection()
  expect(await screen.findByText(
    '記録した範囲では、この対象の障害パターンの検知はありません。記録の始まりはパターンによって違います。',
  )).toBeInTheDocument()
  expect(screen.queryByText(/以降、この対象の障害パターンの検知は記録されていません/)).not.toBeInTheDocument()
})

it('パターンで絞ったときの「まだ無い」は、vCenter とパターンのどちらの場合にも当たる文にする', async () => {
  respond(page({ status: 'not_recorded', reason: 'no_cursor', recorded_since: null }))
  renderSection({ pattern: 'host-conn-flapping' })
  expect(await screen.findByText('この vCenter の検知の記録がまだ無いか、このパターンを今の条件でまだ記録していません。')).toBeInTheDocument()
})

it('パターンで絞って 0 件のときは、パターンの一覧から題を引いて出す（引けなければ ID）', async () => {
  respond(page({ items: [] }))
  const view = renderSection({ pattern: 'host-conn-flapping' })
  expect(await screen.findByText('パターン「ホストの切断の繰り返し」の検知だけを出しています。')).toBeInTheDocument()
  view.unmount()
  catalog = new Error('boom')
  renderSection({ pattern: 'host-conn-flapping' })
  expect(await screen.findByText(/以降、この対象の障害パターンの検知は記録されていません/)).toBeInTheDocument()
  expect(screen.getByText('パターン「host-conn-flapping」の検知だけを出しています。')).toBeInTheDocument()
})

it('知らないパターンの ID（422）は再試行ではなく、すべてのパターンの表示を勧める（レビューの R4）', async () => {
  respond(new ApiError('unknown pattern', 422, null, null, 'unknown pattern'))
  renderSection({ pattern: 'no-such-pattern' })
  expect(await screen.findByText('このパターンは知らない ID です（no-such-pattern）。すべてのパターンを表示してください。'))
    .toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /再試行/ })).not.toBeInTheDocument()
  expect(screen.queryByText('パターン「no-such-pattern」の検知だけを出しています。')).not.toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'すべてのパターンを表示' })).toHaveAttribute('href', `#/entity/${VC}/host-1?range=24h`)
  // 絞っていないときの 422 は、ほかの失敗と同じく再試行を出す
  respond(new ApiError('bad', 422, null, null, 'bad'))
  renderSection()
  expect(await screen.findByRole('button', { name: '障害パターンの検知の記録を再試行' })).toBeInTheDocument()
})

function renderInFrame(overrides: Partial<EntitySectionProps> = {}) {
  const scrolled = vi.fn()
  const view = render(wrap(
    <section aria-labelledby="h">
      <h3 id="h" tabIndex={-1}>過去の障害パターンの検知</h3>
      <EntityDetectionHistorySection {...props(overrides)} />
    </section>,
  ))
  const section = view.container.querySelector('section')!
  section.scrollIntoView = scrolled
  return { ...view, scrolled, heading: screen.getByRole('heading', { name: '過去の障害パターンの検知' }) }
}

it('パターンで絞って開いたときは、読み込んだ後に区画へ移り、区画の見出しに焦点を置く（レビューの E2）', async () => {
  respond(page())
  const { scrolled, heading } = renderInFrame({ pattern: 'host-conn-flapping' })
  await screen.findByRole('table')
  await waitFor(() => expect(heading).toHaveFocus())
  expect(scrolled).toHaveBeenCalledTimes(1)
})

it('パターンが無いときは、区画へ移らず焦点も動かさない', async () => {
  respond(page())
  const { scrolled, heading } = renderInFrame()
  await screen.findByRole('table')
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)) })
  expect(heading).not.toHaveFocus()
  expect(scrolled).not.toHaveBeenCalled()
})

it('壊れた応答と失敗は、一覧の位置に理由と再試行を出す', async () => {
  respond({ status: 'recorded', items: [{ id: 'x' }] }, page())
  renderSection()
  expect(await screen.findByRole('alert')).toHaveTextContent('障害パターンの検知の記録を取得できませんでした。')
  fireEvent.click(screen.getByRole('button', { name: '障害パターンの検知の記録を再試行' }))
  expect(await screen.findByRole('table')).toBeInTheDocument()
})

// --- 飛んでいる要求の応答が、後から始めた操作の結果を上書きしない（PR #677 の Codex の指摘） ---------------

type Pending = { path: string; resolve: (value: unknown) => void; reject: (error: unknown) => void }
/** 履歴の要求をすべて手で解決する（届く順を入れ替える）。 */
function manual(): Pending[] {
  const pending: Pending[] = []
  vi.mocked(apiGet).mockImplementation((path: string) => {
    if (path === '/api/event-patterns') return Promise.resolve(CATALOG)
    return new Promise((resolve, reject) => { pending.push({ path: String(path), resolve, reject }) })
  })
  return pending
}
const settle = async (p: Pending, value: unknown) => {
  await act(async () => { if (value instanceof Error) p.reject(value); else p.resolve(value) })
}
/** 表の行のパターンの題（印の後の文字）。 */
const titles = () => screen.queryAllByRole('row').slice(1)
  .map((r) => within(r).getAllByRole('cell')[0].querySelector('span:last-of-type')?.textContent)
const first = () => page({ items: [row({ title: '1 ページ目' })], next_cursor: 'c1' })

it.each([['読み直しが先'], ['続きが先']])(
  '自動の読み直しが飛んでいる間に続きを押すと、読み直しの応答で読み足しを戻さない（%s）',
  async (order) => {
    const pending = manual()
    const view = renderSection()
    await waitFor(() => expect(pending).toHaveLength(1))
    await settle(pending[0], first())
    await screen.findByText('1 ページ目')
    view.rerender(wrap(<EntityDetectionHistorySection {...props({ refreshRevision: 1 })} />))
    await waitFor(() => expect(pending).toHaveLength(2))
    fireEvent.click(screen.getByRole('button', { name: '続きを読み込む' }))
    await waitFor(() => expect(pending).toHaveLength(3))
    expect(pending[2].path).toContain('cursor=c1')
    const refresh = () => settle(pending[1], page({ items: [row({ title: '読み直し' })], next_cursor: 'c1' }))
    const more = () => settle(pending[2], page({ items: [row({ title: '2 ページ目' })] }))
    if (order === '読み直しが先') { await refresh(); await more() } else { await more(); await refresh() }
    expect(titles()).toEqual(['1 ページ目', '2 ページ目'])
    expect(screen.getByText(/自動の読み直しを止めています/)).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('1 件を読み足しました（表示中 2 件）。')
  },
)

it('自動の読み直しが失敗で返っても、その後に始めた続きの一覧に失敗を出さない', async () => {
  const pending = manual()
  const view = renderSection()
  await waitFor(() => expect(pending).toHaveLength(1))
  await settle(pending[0], first())
  view.rerender(wrap(<EntityDetectionHistorySection {...props({ refreshRevision: 1 })} />))
  await waitFor(() => expect(pending).toHaveLength(2))
  fireEvent.click(screen.getByRole('button', { name: '続きを読み込む' }))
  await waitFor(() => expect(pending).toHaveLength(3))
  await settle(pending[1], new Error('boom'))
  await settle(pending[2], page({ items: [row({ title: '2 ページ目' })] }))
  expect(titles()).toEqual(['1 ページ目', '2 ページ目'])
  expect(screen.queryByText(/障害パターンの検知の記録を取得できませんでした/)).not.toBeInTheDocument()
})

it.each([['読み直しが先'], ['続きが先']])(
  '続きの読み込み中に「先頭から読み直す」を押すと、古い続きを足さない（%s）',
  async (order) => {
    const pending = manual()
    renderSection()
    await waitFor(() => expect(pending).toHaveLength(1))
    await settle(pending[0], first())
    fireEvent.click(await screen.findByRole('button', { name: '続きを読み込む' }))
    await waitFor(() => expect(pending).toHaveLength(2))
    await settle(pending[1], page({ items: [row({ title: '2 ページ目' })], next_cursor: 'c2' }))
    fireEvent.click(await screen.findByRole('button', { name: '続きを読み込む' }))
    await waitFor(() => expect(pending).toHaveLength(3))
    fireEvent.click(screen.getByRole('button', { name: '先頭から読み直す' }))
    await waitFor(() => expect(pending).toHaveLength(4))
    const more = () => settle(pending[2], page({ items: [row({ title: '古い続き' })] }))
    const reload = () => settle(pending[3], page({ items: [row({ title: '読み直し' })], next_cursor: 'c1' }))
    if (order === '読み直しが先') { await reload(); await more() } else { await more(); await reload() }
    expect(titles()).toEqual(['読み直し'])
    expect(screen.queryByText(/自動の読み直しを止めています/)).not.toBeInTheDocument()
  },
)

it('続きの読み込み中に対象を替えて戻っても、古い続きを前の一覧に足して見せない', async () => {
  const pending = manual()
  const view = renderSection()
  await waitFor(() => expect(pending).toHaveLength(1))
  await settle(pending[0], first())
  fireEvent.click(await screen.findByRole('button', { name: '続きを読み込む' }))
  await waitFor(() => expect(pending).toHaveLength(2))
  view.rerender(wrap(<EntityDetectionHistorySection {...props({ moid: 'host-2' })} />))
  await waitFor(() => expect(pending).toHaveLength(3))
  // 別の対象の 1 ページ目が届く前に、前の対象の続きが届く
  await settle(pending[1], page({ items: [row({ title: '古い続き' })] }))
  view.rerender(wrap(<EntityDetectionHistorySection {...props({ moid: 'host-1' })} />))
  await waitFor(() => expect(pending).toHaveLength(4))
  expect(screen.queryByText('古い続き')).not.toBeInTheDocument()
  await settle(pending[3], page({ items: [row({ title: '戻った 1 ページ目' })] }))
  expect(titles()).toEqual(['戻った 1 ページ目'])
})

it.each([['離れている間'], ['戻った後']])(
  '続きの読み込み中にタブを離れて戻ると、1 ページ目を読み直し、古い続きを足さない（続きが届くのは%s）',
  async (when) => {
    const pending = manual()
    const view = renderSection()
    await waitFor(() => expect(pending).toHaveLength(1))
    await settle(pending[0], first())
    fireEvent.click(await screen.findByRole('button', { name: '続きを読み込む' }))
    await waitFor(() => expect(pending).toHaveLength(2))
    view.rerender(wrap(<EntityDetectionHistorySection {...props({ active: false })} />))
    const more = () => settle(pending[1], page({ items: [row({ title: '古い続き' })] }))
    if (when === '離れている間') await more()
    view.rerender(wrap(<EntityDetectionHistorySection {...props({ active: true })} />))
    await waitFor(() => expect(pending).toHaveLength(3))
    expect(screen.queryByText('古い続き')).not.toBeInTheDocument()
    await settle(pending[2], page({ items: [row({ title: '戻った 1 ページ目' })] }))
    if (when === '戻った後') await more()
    expect(titles()).toEqual(['戻った 1 ページ目'])
  },
)

it('続きを 2 回続けて押しても、1 ページ分だけ読み足す', async () => {
  const pending = manual()
  renderSection()
  await waitFor(() => expect(pending).toHaveLength(1))
  await settle(pending[0], first())
  const button = await screen.findByRole('button', { name: '続きを読み込む' })
  fireEvent.click(button)
  fireEvent.click(button)
  await waitFor(() => expect(pending).toHaveLength(2))
  await settle(pending[1], page({ items: [row({ title: '2 ページ目' })] }))
  expect(pending).toHaveLength(2)
  expect(titles()).toEqual(['1 ページ目', '2 ページ目'])
})

it('隠れている間は読まない', async () => {
  respond(page())
  renderSection({ active: false })
  await Promise.resolve()
  expect(calls()).toHaveLength(0)
})
