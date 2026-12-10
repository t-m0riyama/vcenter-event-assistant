import type { ReactNode } from 'react'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiGet } from '../../api'
import { TimeZoneContext } from '../../datetime/timeZoneContext'
import { AlarmHistory, AlarmHistoryView } from './AlarmHistory'

vi.mock('../../api', async (importOriginal) => ({ ...await importOriginal<typeof import('../../api')>(), apiGet: vi.fn() }))
const wrap = (child: ReactNode) => <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>{child}</TimeZoneContext.Provider>
beforeEach(() => vi.resetAllMocks())

const VC = '11111111-1111-4111-8111-111111111111'
const period = { from: '2026-01-01T01:00:00Z', to: '2026-01-01T02:00:00Z' }
const interval = (overrides: Record<string, unknown> = {}) => ({
  id: 'row-1', vcenter_id: VC, vcenter_name: 'vc A', alarm_key: 'key-1', alarm_name: 'Host CPU usage', alarm_moid: 'alarm-1',
  entity_name: 'esx-01', entity_moid: 'host-1', entity_type: 'HostSystem',
  triggered_at: '2026-01-01T01:10:00Z', last_triggered_at: '2026-01-01T01:10:00Z',
  first_seen_at: '2026-01-01T01:10:30Z', last_seen_at: '2026-01-01T01:20:00Z',
  ended_at: '2026-01-01T01:21:00Z', end_reason: 'cleared', gap_count: 0,
  max_severity: 'red', last_severity: 'red', acknowledged: false, state: 'cleared', ...overrides,
})
const page = (items: unknown[], extra: Record<string, unknown> = {}) => ({
  items, next_cursor: null, red_count: 1, yellow_count: 2, ...extra,
})
const renderHistory = (props: Partial<Parameters<typeof AlarmHistory>[0]> = {}) =>
  render(wrap(<AlarmHistory active vcenterId="" entityMoid={null} period={period} {...props} />))

it('shows the selected-period counts, highlights critical, and stays collapsed', async () => {
  vi.mocked(apiGet).mockResolvedValue(page([interval()]))
  renderHistory()
  const note = await screen.findByText('警告 2 件')
  const details = note.closest('details')!
  expect(details).not.toHaveAttribute('open')
  expect(within(details).getByText('選択期間のアラーム')).toBeInTheDocument()
  const badge = within(details).getByText('重大アラーム 1 件')
  expect(within(details).queryByText(/重大 1 件/)).not.toBeInTheDocument()
  expect(badge).toHaveClass('badge', 'badge--critical')
  expect(vi.mocked(apiGet).mock.calls[0][0]).toContain('/api/alarms/history?from=2026-01-01T01%3A00%3A00Z&to=2026-01-01T02%3A00%3A00Z')
  expect(screen.getByText(/アプリが 2 分ごとに取得した結果から作った区間です/)).toBeInTheDocument()
  expect(screen.getByText(/^選んだ期間に発生していた vCenter アラームを、発生から解消までの区間で並べます。対象は直接指定された moid に限ります/)).toBeInTheDocument()
  expect(screen.getByText(/gray・green に下がった場合も、解消として扱います/)).toBeInTheDocument()
})

it('does not highlight when there is no critical alarm', async () => {
  vi.mocked(apiGet).mockResolvedValue(page([], { red_count: 0, yellow_count: 1 }))
  renderHistory()
  await screen.findByText('重大 0 件・警告 1 件')
  expect(document.querySelector('.badge--critical')).toBeNull()
})

it('keeps the table columns, including the fallback identifiers and the empty end time', async () => {
  vi.mocked(apiGet).mockResolvedValue(page([
    interval({ alarm_name: '', entity_name: '', max_severity: 'yellow', last_severity: 'yellow', state: 'open', ended_at: null, end_reason: null }),
  ]))
  renderHistory()
  const table = within(await screen.findByRole('table'))
  expect(table.getAllByRole('columnheader').map((cell) => cell.textContent)).toEqual([
    'vCenter（接続元）', '重要度（最大）', 'アラーム', '対象', '発生', '解消', '状態', '操作',
  ])
  const cells = table.getAllByRole('cell')
  expect(cells.slice(0, 4).map((cell) => cell.textContent)).toEqual(['vc A', '警告', 'alarm-1', 'host-1 (HostSystem, host-1)'])
  expect(cells[4]).toHaveTextContent('1:10:00 AM')
  expect(cells[5]).toHaveTextContent('—')
  expect(cells[6]).toHaveTextContent('発生中')
  expect(within(cells[7]).getByRole('link', { name: /alarm-1.*host-1.*前後をタイムラインで開く/ })).toHaveTextContent('タイムライン')
})

it('shows the cleared window as a range, or only the end when it is within two intervals', async () => {
  vi.mocked(apiGet).mockResolvedValue(page([
    interval({ id: 'wide', alarm_name: 'wide', last_seen_at: '2026-01-01T01:12:00Z', ended_at: '2026-01-01T01:30:00Z' }),
    interval({ id: 'narrow', alarm_name: 'narrow', last_seen_at: '2026-01-01T01:20:00Z', ended_at: '2026-01-01T01:24:00Z' }),
    interval({ id: 'edge', alarm_name: 'edge', last_seen_at: '2026-01-01T01:20:00Z', ended_at: '2026-01-01T01:24:01Z' }),
  ]))
  renderHistory()
  const cell = (name: string) => within(screen.getByText(name).closest('tr')!).getAllByRole('cell')[5]
  await screen.findByText('wide')
  expect(cell('wide')).toHaveTextContent(/1:12:00 AM.*〜.*1:30:00 AM.*の間/)
  expect(cell('narrow')).not.toHaveTextContent('〜')
  expect(cell('narrow')).toHaveTextContent('1:24:00 AM')
  expect(cell('edge')).toHaveTextContent('〜')
})

it('labels each state, the interrupted collection, and intervals that started before the period', async () => {
  vi.mocked(apiGet).mockResolvedValue(page([
    interval({ id: 'a', alarm_name: 'open one', state: 'open', ended_at: null, end_reason: null }),
    interval({ id: 'b', alarm_name: 'stale one', state: 'open_unknown', ended_at: null, end_reason: null, last_seen_at: '2026-01-01T01:30:00Z' }),
    interval({ id: 'c', alarm_name: 'cleared one', gap_count: 2 }),
    interval({ id: 'd', alarm_name: 'unknown one', state: 'unknown', end_reason: 'unknown', triggered_at: '2025-12-31T23:00:00Z' }),
    interval({ id: 'e', alarm_name: 'down one', max_severity: 'red', last_severity: 'yellow' }),
  ]))
  renderHistory()
  const row = async (name: string) => within((await screen.findByText(name)).closest('tr')!)
  expect((await row('open one')).getByText('発生中')).toBeInTheDocument()
  expect((await row('stale one')).getByText(/状態不明（最終確認 .*1:30:00 AM）/)).toBeInTheDocument()
  const cleared = await row('cleared one')
  expect(cleared.getByText('解消')).toBeInTheDocument()
  expect(cleared.getByText('途中で取得が途切れた')).toBeInTheDocument()
  const unknown = await row('unknown one')
  expect(unknown.getByText('不明（接続先の変更など）')).toBeInTheDocument()
  expect(unknown.getByText('期間より前')).toBeInTheDocument()
  expect(unknown.getAllByRole('cell')[5]).toHaveTextContent('—')
  expect((await row('open one')).queryByText('期間より前')).not.toBeInTheDocument()
  expect((await row('down one')).getByText('重大（最後は警告）')).toBeInTheDocument()
})

it('links a row to the timeline around the same entity and start time', async () => {
  vi.mocked(apiGet).mockResolvedValue(page([interval()]))
  renderHistory()
  const link = await screen.findByRole('link', { name: /Host CPU usage.*esx-01.*前後をタイムラインで開く/ })
  const href = link.getAttribute('href')!
  expect(href).toContain('#/timeline?')
  expect(href).toContain(`vcenter_id=${VC}`)
  expect(href).toContain('entity_moid=host-1')
  expect(href).toContain('anchor=2026-01-01T01%3A10%3A00.000Z')
})

it('shows an empty state and a failure message', async () => {
  vi.mocked(apiGet).mockResolvedValueOnce(page([], { red_count: 0, yellow_count: 0 }))
  const view = renderHistory()
  expect(await screen.findByText('この期間に発生していたアラームはありません。')).toBeInTheDocument()
  view.unmount()
  vi.mocked(apiGet).mockRejectedValueOnce(new Error('boom'))
  renderHistory()
  expect(await screen.findByText('選択期間のアラームを取得できませんでした。')).toBeInTheDocument()
  expect(screen.getAllByText('取得失敗').length).toBeGreaterThan(0)
})

it('keeps the rows while refreshing and after a failed refresh, with a retry', async () => {
  vi.mocked(apiGet)
    .mockResolvedValueOnce(page([interval({ alarm_name: 'before' })]))
    .mockRejectedValueOnce(new Error('boom'))
    .mockResolvedValueOnce(page([interval({ alarm_name: 'after' })]))
  const view = renderHistory({ refreshRevision: 0 })
  await screen.findByText('before')
  view.rerender(wrap(<AlarmHistory active vcenterId="" entityMoid={null} period={period} refreshRevision={1} />))
  expect(screen.getByText('before')).toBeInTheDocument()
  expect(await screen.findByText(/^更新に失敗しました（.+ の結果を表示しています）。$/)).toBeInTheDocument()
  expect(screen.getByText('before')).toBeInTheDocument()
  expect(screen.queryByText('取得失敗')).not.toBeInTheDocument()
  expect(screen.getByText('before').closest('details')!.querySelector('summary')!).toHaveTextContent(/・更新失敗$/)
  expect(screen.getByText(/^更新に失敗しました/).closest('[role="alert"]')).not.toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '選択期間のアラームを再試行' }))
  expect(await screen.findByText('after')).toBeInTheDocument()
  expect(screen.getByText('after').closest('details')!.querySelector('summary')!).not.toHaveTextContent('更新失敗')
})

it('does not announce the failure where the panel failure banner already does', async () => {
  vi.mocked(apiGet).mockRejectedValueOnce(new Error('boom'))
  renderHistory({ announceError: false })
  const text = await screen.findByText('選択期間のアラームを取得できませんでした。')
  expect(text.closest('[role="alert"]')).toBeNull()
})

it('keeps the rows while only the period moves forward when asked (the entity detail screen)', async () => {
  let resolveNext: (value: unknown) => void = () => {}
  vi.mocked(apiGet)
    .mockResolvedValueOnce(page([interval({ alarm_name: 'before' })]))
    .mockImplementationOnce(() => new Promise((r) => { resolveNext = r }))
    .mockRejectedValueOnce(new Error('boom'))
  const later = { from: '2026-01-01T01:05:00Z', to: '2026-01-01T02:05:00Z' }
  const view = renderHistory({ keepRowsWhilePeriodAdvances: true })
  await screen.findByText('before')
  view.rerender(wrap(<AlarmHistory active vcenterId="" entityMoid={null} period={later} keepRowsWhilePeriodAdvances />))
  expect(screen.getByText('before')).toBeInTheDocument()
  resolveNext(page([interval({ alarm_name: 'after' })]))
  expect(await screen.findByText('after')).toBeInTheDocument()
  // 次に期間が進んで失敗しても、前の行を残して更新の失敗を出す
  view.rerender(wrap(<AlarmHistory active vcenterId="" entityMoid={null} period={period} keepRowsWhilePeriodAdvances />))
  expect(await screen.findByText(/^更新に失敗しました/)).toBeInTheDocument()
  expect(screen.getByText('after')).toBeInTheDocument()
})

it('does not request while the timeline load is pending', () => {
  renderHistory({ loading: true })
  expect(apiGet).not.toHaveBeenCalled()
  expect(screen.getByText('読み込み中…')).toBeInTheDocument()
  expect(screen.queryByText('期間を確認してください')).not.toBeInTheDocument()
})

it('does not request anything for an unusable period', () => {
  renderHistory({ period: null })
  expect(apiGet).not.toHaveBeenCalled()
  expect(screen.getByText('期間を確認してください')).toBeInTheDocument()
})

it('loads the next page and keeps earlier rows', async () => {
  vi.mocked(apiGet)
    .mockResolvedValueOnce(page([interval({ id: 'p1', alarm_name: 'first page' })], { next_cursor: 'c1' }))
    .mockResolvedValueOnce(page([interval({ id: 'p2', alarm_name: 'second page' })], { red_count: null, yellow_count: null }))
  renderHistory({ vcenterId: VC, entityMoid: 'host-1' })
  await screen.findByText('first page')
  expect(vi.mocked(apiGet).mock.calls[0][0]).toContain('entity_moid=host-1')
  fireEvent.click(await screen.findByRole('button', { name: 'さらに表示' }))
  await screen.findByText('second page')
  expect(screen.getByText('first page')).toBeInTheDocument()
  expect(vi.mocked(apiGet).mock.calls[1][0]).toContain('cursor=c1')
  expect(screen.queryByRole('button', { name: 'さらに表示' })).not.toBeInTheDocument()
  // 続きのページが件数を上書きしない
  expect(screen.getByText('警告 2 件')).toBeInTheDocument()
})

it('reports a failed next page without dropping rows', async () => {
  vi.mocked(apiGet)
    .mockResolvedValueOnce(page([interval({ alarm_name: 'first page' })], { next_cursor: 'c1' }))
    .mockRejectedValueOnce(new Error('boom'))
  renderHistory()
  await screen.findByText('first page')
  fireEvent.click(await screen.findByRole('button', { name: 'さらに表示' }))
  expect(await screen.findByText('続きを取得できませんでした。')).toBeInTheDocument()
  expect(screen.getByText('first page')).toBeInTheDocument()
})

it('refetches when the period changes and never shows the previous period meanwhile', async () => {
  vi.mocked(apiGet)
    .mockResolvedValueOnce(page([interval({ alarm_name: 'old period' })]))
    .mockImplementationOnce(() => new Promise(() => {}))
  const view = renderHistory()
  await screen.findByText('old period')
  view.rerender(wrap(<AlarmHistory active vcenterId="" entityMoid={null} period={{ from: '2026-01-02T01:00:00Z', to: '2026-01-02T02:00:00Z' }} />))
  await waitFor(() => expect(apiGet).toHaveBeenCalledTimes(2))
  expect(vi.mocked(apiGet).mock.calls[1][0]).toContain('from=2026-01-02')
  expect(screen.queryByText('old period')).not.toBeInTheDocument()
  expect(screen.getByText('読み込み中…')).toBeInTheDocument()
})

it('labels a saved snapshot view as fetched separately', async () => {
  vi.mocked(apiGet).mockResolvedValue(page([interval()]))
  renderHistory({ showingSaved: true })
  expect(await screen.findByText(/^別途取得・警告 2 件/)).toBeInTheDocument()
  expect(screen.getByText(/保存時点の内容ではなく、現在の記録から別途取得しています/)).toBeInTheDocument()
})

it('AlarmHistoryView shows the first page given by the caller and fetches only the following pages', async () => {
  vi.mocked(apiGet).mockResolvedValue(page([interval({ id: 'row-2', alarm_name: 'second' })]))
  const path = '/api/alarms/history?from=a&to=b'
  render(wrap(
    <AlarmHistoryView
      page={{ path, data: page([interval()], { next_cursor: 'c1' }), error: false, loading: false, lastData: null }}
      period={period}
    />,
  ))
  expect(screen.getByText('Host CPU usage')).toBeInTheDocument()
  expect(apiGet).not.toHaveBeenCalled()
  fireEvent.click(await screen.findByRole('button', { name: 'さらに表示' }))
  expect(await screen.findByText('second')).toBeInTheDocument()
  expect(vi.mocked(apiGet).mock.calls[0][0]).toBe(`${path}&cursor=c1`)
})

it('lays out the name and severity, target and action, and interval and state in three card lines', () => {
  const items = [
    interval({ last_severity: 'yellow', gap_count: 1, triggered_at: '2026-01-01T00:50:00Z', ended_at: '2026-01-01T01:30:00Z' }),
    interval({ id: 'open', alarm_name: '', entity_name: '', max_severity: 'yellow', last_severity: 'yellow', state: 'open', ended_at: null, end_reason: null }),
    interval({ id: 'stale', state: 'open_unknown', ended_at: null, end_reason: null }),
    interval({ id: 'unknown', state: 'unknown', ended_at: null, end_reason: 'unknown' }),
  ]
  render(wrap(
    <AlarmHistoryView layout="cards" period={period} page={{ path: null, data: page(items), loading: false, error: false, lastData: null }} />,
  ))
  expect(screen.queryByRole('table')).not.toBeInTheDocument()
  const [cleared, running, stale, unknown] = screen.getAllByRole('listitem')
  expect(cleared.children).toHaveLength(3)
  const [headline, target, timing] = Array.from(cleared.children)
  expect(headline).toHaveTextContent('Host CPU usage')
  const badge = within(headline as HTMLElement).getByText('重大')
  expect(badge).toHaveClass('badge', 'badge--critical')
  expect(badge).toHaveAttribute('title', '重要度（最大）: 重大')
  expect(headline).toHaveTextContent('（最後は警告）')
  expect(target).toHaveTextContent('esx-01 (HostSystem, host-1)')
  const link = within(target as HTMLElement).getByRole('link', { name: /Host CPU usage.*esx-01.*前後をタイムラインで開く/ })
  const params = new URLSearchParams(link.getAttribute('href')?.split('?')[1])
  expect(params.get('vcenter_id')).toBe(VC)
  expect(params.get('entity_moid')).toBe('host-1')
  expect(params.get('anchor')).toBe('2026-01-01T00:50:00.000Z')
  expect(timing).toHaveTextContent(/発生 .*12:50:00 AM（期間より前）.*解消 .*1:20:00 AM.*〜.*1:30:00 AM.*の間.*解消/)
  expect(timing).not.toHaveTextContent('〜 解消')
  expect(timing).toHaveTextContent('途中で取得が途切れた')
  expect(running.children[0]).toHaveTextContent('alarm-1')
  expect(within(running).getByText('警告')).toHaveClass('badge', 'badge--warning')
  expect(running.children[1]).toHaveTextContent('host-1 (HostSystem, host-1)')
  expect(running.children[2]).toHaveTextContent('発生中')
  expect(stale.children[2]).toHaveTextContent(/状態不明（最終確認 .*1:20:00 AM）/)
  expect(unknown.children[2]).toHaveTextContent('不明（接続先の変更など）')
  for (const card of [running, stale, unknown]) {
    expect(card.children[2]).not.toHaveTextContent(/解消|—/)
  }
})

it.each(['vc B', 'vc A'])('shows vCenter on all cards once a second vCenter becomes visible through pagination (%s)', async (secondName) => {
  const path = '/api/alarms/history?from=a&to=b'
  const next = interval({ id: 'second', alarm_name: 'second source', vcenter_id: '22222222-2222-4222-8222-222222222222', vcenter_name: secondName })
  vi.mocked(apiGet).mockResolvedValue(page([next], { red_count: null, yellow_count: null }))
  render(wrap(
    <AlarmHistoryView
      layout="cards"
      period={period}
      page={{ path, data: page([interval()], { next_cursor: 'c1' }), loading: false, error: false, lastData: null }}
    />,
  ))
  expect(screen.getByRole('listitem').children[1]).not.toHaveTextContent('vc A')
  fireEvent.click(await screen.findByRole('button', { name: 'さらに表示' }))
  await screen.findByText('second source')
  const [first, second] = screen.getAllByRole('listitem')
  expect(first.children[1]).toHaveTextContent('vCenter vc A')
  expect(second.children[1]).toHaveTextContent(`vCenter ${secondName}`)
  expect(vi.mocked(apiGet).mock.calls[0][0]).toBe(`${path}&cursor=c1`)
  expect(screen.queryByRole('button', { name: 'さらに表示' })).not.toBeInTheDocument()
})

describe('保存した区間（Issue #578 の PR G2）', () => {
  const savedPage = (items: unknown[]) => ({ path: null, data: page(items, { red_count: 0, yellow_count: 0 }), loading: false, error: false, lastData: null })
  const intervals = (items: unknown[], observations: unknown[], total = items.length) =>
    ({ items, total, truncated: total > items.length, observations }) as never

  it('保存した区間を上限で切ったときは全件数を添え、重大・警告は保存した分から数えたと書き、別途取得とは書かない', () => {
    const red = { path: null, data: page([interval()], { red_count: 1, yellow_count: 0 }), loading: false, error: false, lastData: null }
    render(wrap(<AlarmHistoryView showingSaved period={period} page={red} saved={{ kind: 'saved', intervals: intervals([interval()], [], 5) }} />))
    expect(screen.getByText('保存した 1 件のうち重大 1 件')).toBeInTheDocument()
    expect(screen.getByText('保存の時点・保存した 1 件のうち警告 0 件（全 5 件）')).toBeInTheDocument()
    expect(screen.queryByText(/重大アラーム/)).toBeNull()
    expect(screen.getByText('保存の時点の区間です（状態も保存の時点のもの）。全 5 件のうち 1 件を保存しています。')).toBeInTheDocument()
    expect(screen.queryByText(/別途取得/)).toBeNull()
  })

  it('0 件は観測の状態を添え、「アラームはありません」とは書かない', () => {
    const observations = [{ vcenter_id: VC, vcenter_name: 'vc A', status: 'ready' }]
    render(wrap(<AlarmHistoryView showingSaved period={period} page={savedPage([])} saved={{ kind: 'saved', intervals: intervals([], observations) }} />))
    expect(screen.getByText('記録された区間はありません（アラームの観測（保存の時点）: vc A は観測中）。')).toBeInTheDocument()
    expect(screen.queryByText('観測していないため、アラームが無かったとは言えません。')).toBeNull()
    expect(screen.queryByText(/発生していたアラームはありません/)).toBeNull()
  })

  it('区間があり、観測していない vCenter があれば、入っていない区間があると書く', () => {
    const observations = [{ vcenter_id: VC, vcenter_name: 'vc A', status: 'ready' }, { vcenter_id: 'v2', vcenter_name: 'vc B', status: 'stale' }]
    render(wrap(<AlarmHistoryView showingSaved period={period} page={savedPage([interval()])} saved={{ kind: 'saved', intervals: intervals([interval()], observations) }} />))
    expect(screen.getByText('アラームの観測（保存の時点）:')).toBeInTheDocument()
    expect(screen.getByRole('list', { name: 'アラームの観測（保存の時点）' })).toHaveTextContent('vc A は観測中vc B は最新の観測が古い')
    expect(screen.getByText('観測していない間の区間は入っていません。')).toBeInTheDocument()
    expect(screen.getByText('Host CPU usage')).toBeInTheDocument()
  })

  it('全件数が保存した件数より少ない形でも、件数を矛盾させない', () => {
    render(wrap(<AlarmHistoryView showingSaved period={period} page={savedPage([interval(), interval({ id: 'row-2' })])} saved={{ kind: 'saved', intervals: intervals([interval(), interval({ id: 'row-2' })], [], 1) }} />))
    expect(screen.queryByText(/全 1 件/)).toBeNull()
    expect(screen.queryByText(/保存した 2 件のうち/)).toBeNull()
  })

  it('保存した結果に入っていない理由を出す', () => {
    render(wrap(<AlarmHistoryView showingSaved period={period} page={{ path: null, data: null, loading: false, error: false, lastData: null }} saved={{ kind: 'message', text: '大きさの上限のため入れていません。' }} />))
    expect(screen.getByText('保存した結果に入っていません', { exact: true })).toBeInTheDocument()
    expect(screen.queryByText(/保存の時点・/)).toBeNull()
    expect(screen.getByText('大きさの上限のため入れていません。')).toBeInTheDocument()
  })
})
