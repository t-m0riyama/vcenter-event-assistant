import type { ReactNode } from 'react'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { apiGet, ApiError } from '../../api'
import { TimeZoneContext } from '../../datetime/timeZoneContext'
import { AlarmSummary, CurrentAlarms } from './AlarmPanels'

vi.mock('../../api', async (importOriginal) => ({ ...await importOriginal<typeof import('../../api')>(), apiGet: vi.fn() }))
vi.mock('../../preferences/useAutoRefreshPreferences', () => ({ useAutoRefreshPreferences: () => ({ autoRefreshEnabled: false, autoRefreshIntervalMinutes: 1 }) }))
const source = { vcenter_id: '11111111-1111-4111-8111-111111111111', vcenter_name: 'source A', status: 'stale', last_success_at: '2026-01-01T00:00:00Z', red_count: 3, yellow_count: 0 }
const wrap = (child: ReactNode) => <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>{child}</TimeZoneContext.Provider>
beforeEach(() => vi.resetAllMocks())

it('shows current totals and labels previous values, with a vCenter timeline link', async () => {
  vi.mocked(apiGet).mockResolvedValue({ status: 'partial', red_count: 0, yellow_count: 0, vcenters: [source] })
  render(wrap(<AlarmSummary />))
  expect(await screen.findByText(/一部のみ取得.*重大: 0.*警告: 0/)).toBeInTheDocument()
  expect(screen.getByRole('columnheader', { name: '重大' })).toBeInTheDocument()
  expect(screen.getByRole('columnheader', { name: '警告' })).toBeInTheDocument()
  expect(screen.getByText('古い情報（前回値）')).toBeInTheDocument()
  expect(screen.getByText(/収集アカウントから参照できる/)).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'source A のアラームをタイムラインで開く' })).toHaveAttribute('href', expect.stringContaining(`vcenter_id=${source.vcenter_id}`))
})

it.each(['disabled', 'unavailable'] as const)('does not display counts for %s', async (status) => {
  vi.mocked(apiGet).mockResolvedValue({ status, red_count: 0, yellow_count: 0, vcenters: [] })
  render(wrap(<AlarmSummary />))
  await screen.findByText(status === 'disabled' ? '現在のアラーム: 収集は無効です（サーバーの設定）。' : /状態: 取得できません/)
  expect(screen.queryByText(/重大: 0/)).not.toBeInTheDocument()
})

it('collapses to one line without tables when collection is disabled (Issue #542)', async () => {
  vi.mocked(apiGet).mockResolvedValue({ status: 'disabled', red_count: 0, yellow_count: 0, vcenters: [{ ...source, status: 'disabled', red_count: null, yellow_count: null }] })
  render(wrap(<AlarmSummary />))
  const region = await screen.findByRole('region', { name: '現在のアラーム' })
  await within(region).findByText('現在のアラーム: 収集は無効です（サーバーの設定）。')
  expect(within(region).queryByRole('table')).toBeNull()
  expect(within(region).queryByRole('heading')).toBeNull()
})

it('shows a healthy zero', async () => {
  vi.mocked(apiGet).mockResolvedValue({ status: 'ready', red_count: 0, yellow_count: 0, vcenters: [] })
  render(wrap(<AlarmSummary />))
  expect(await screen.findByText(/正常.*重大: 0.*警告: 0/)).toBeInTheDocument()
})

it('summarizes only current alarm counts and keeps previous values in the disclosure', async () => {
  vi.mocked(apiGet).mockResolvedValue({
    vcenters: [source, { ...source, vcenter_id: 'source-b', vcenter_name: 'source B', status: 'ready', red_count: 0, yellow_count: 2 }],
    items: [],
    next_cursor: null,
  })
  render(wrap(<CurrentAlarms active vcenterId="" entityMoid={null} />))
  const counts = await screen.findByText(/^重大 0 件・警告 2 件・一部のみ取得・最終取得（最新）/)
  const details = counts.closest('details')!
  expect(details).not.toHaveAttribute('open')
  fireEvent.click(counts)
  expect(details).toHaveAttribute('open')
  expect(within(details).getByText('古い情報（前回値）')).toBeVisible()
})

it('highlights a positive current critical count in the collapsed heading', async () => {
  vi.mocked(apiGet).mockResolvedValue({
    vcenters: [{ ...source, status: 'ready', red_count: 2, yellow_count: 0 }],
    items: [],
    next_cursor: null,
  })
  render(wrap(<CurrentAlarms active vcenterId="" entityMoid={null} />))
  const badge = await screen.findByText('重大アラーム 2 件')
  expect(badge).toHaveClass('badge', 'badge--critical')
  expect(badge.closest('details')).not.toHaveAttribute('open')
})

it.each([
  { name: 'zero current alarms', sources: [{ ...source, status: 'ready', red_count: 0 }] },
  { name: 'previous alarms only', sources: [source] },
])('does not highlight $name in the heading', async ({ sources }) => {
  vi.mocked(apiGet).mockResolvedValue({ vcenters: sources, items: [], next_cursor: null })
  render(wrap(<CurrentAlarms active vcenterId="" entityMoid={null} />))
  await screen.findByText(/現在のアラーム/)
  expect(screen.queryByText(/重大アラーム \d+ 件/)).not.toBeInTheDocument()
})

it('excludes disabled vCenters from completeness and labels the disabled scope', async () => {
  const disabled = { ...source, status: 'disabled', red_count: null, yellow_count: null }
  const ready = { ...source, vcenter_id: 'source-b', status: 'ready', red_count: 1, yellow_count: 0 }
  vi.mocked(apiGet)
    .mockResolvedValueOnce({ vcenters: [disabled, ready], items: [], next_cursor: null })
    .mockResolvedValueOnce({ vcenters: [disabled], items: [], next_cursor: null })
  const view = render(wrap(<CurrentAlarms active vcenterId="" entityMoid={null} />))
  const counts = await screen.findByText(/^重大 1 件・警告 0 件・最終取得/)
  expect(counts).not.toHaveTextContent('一部のみ取得')
  view.rerender(wrap(<CurrentAlarms active vcenterId={source.vcenter_id} entityMoid={null} />))
  expect(await screen.findByText('収集無効')).toBeVisible()
})

it.each([['stale', 'red', '重大'], ['failed', 'yellow', '警告']] as const)('marks %s alarm rows as previous values and labels %s severity', async (status, severity, label) => {
  vi.mocked(apiGet).mockResolvedValue({
    vcenters: [{ ...source, status }],
    items: [{ vcenter_id: source.vcenter_id, alarm_key: 'key', alarm_name: 'alarm A', alarm_moid: 'alarm-1', entity_name: 'vm', entity_moid: 'vm-1', entity_type: 'VirtualMachine', severity, triggered_at: '2026-01-01T00:00:00Z', acknowledged: false }],
    next_cursor: null,
  })
  render(wrap(<CurrentAlarms active vcenterId={source.vcenter_id} entityMoid={null} />))
  const row = (await screen.findByText('alarm A')).closest('tr')!
  expect(within(row).getByText('前回値')).toBeInTheDocument()
  expect(within(row).getByText(label)).toBeInTheDocument()
  expect(screen.getByText(/収集アカウントから参照できる/)).toBeInTheDocument()
})

it('does not render the previous scope while the new scope is loading', async () => {
  vi.mocked(apiGet).mockResolvedValueOnce({ vcenters: [source], items: [], next_cursor: null })
    .mockImplementationOnce(() => new Promise(() => {}))
  const view = render(wrap(<CurrentAlarms active vcenterId={source.vcenter_id} entityMoid={null} />))
  await screen.findByText('source A')
  view.rerender(wrap(<CurrentAlarms active vcenterId="other" entityMoid={null} />))
  expect(screen.queryByText('source A')).not.toBeInTheDocument()
  expect(screen.getByText('読み込み中…')).toBeInTheDocument()
})

it('filters by current direct entity, and restarts pagination on 409', async () => {
  const page = { vcenters: [source], items: [], next_cursor: 'old' }
  vi.mocked(apiGet).mockResolvedValueOnce(page).mockRejectedValueOnce(new ApiError('conflict', 409)).mockResolvedValueOnce({ ...page, next_cursor: null })
  render(wrap(<CurrentAlarms active vcenterId={source.vcenter_id} entityMoid="vm-7" />))
  await screen.findByRole('button', { name: '続きを表示' })
  expect(vi.mocked(apiGet).mock.calls[0][0]).toContain('entity_moid=vm-7')
  expect(vi.mocked(apiGet).mock.calls[0][0]).not.toContain('from=')
  fireEvent.click(screen.getByRole('button', { name: '続きを表示' }))
  await waitFor(() => expect(apiGet).toHaveBeenCalledTimes(3))
  expect(vi.mocked(apiGet).mock.calls[1][0]).toContain('cursor=old')
  expect(vi.mocked(apiGet).mock.calls[2][0]).not.toContain('cursor=')
})

it('dashboard: reports a failed first load without a stale table', async () => {
  vi.mocked(apiGet).mockRejectedValueOnce(new Error('down'))
  render(wrap(<AlarmSummary />))
  expect(await screen.findByText('アラームを取得できませんでした。')).toBeInTheDocument()
  expect(screen.queryByRole('table')).not.toBeInTheDocument()
})

it('timeline: reports a failed first load in the heading and the body', async () => {
  vi.mocked(apiGet).mockRejectedValueOnce(new Error('down'))
  render(wrap(<CurrentAlarms active vcenterId={source.vcenter_id} entityMoid="vm-1" />))
  expect(await screen.findByText('取得失敗')).toBeInTheDocument()
  expect(screen.getByText('アラームを取得できませんでした。')).toBeInTheDocument()
  expect(screen.queryByRole('table')).not.toBeInTheDocument()
})

const alarmItem = (name: string) => ({
  vcenter_id: source.vcenter_id, alarm_key: name, alarm_name: name, alarm_moid: 'alarm-1', entity_name: 'vm', entity_moid: 'vm-1',
  entity_type: 'VirtualMachine', severity: 'red', triggered_at: '2026-01-01T00:00:00Z', acknowledged: false,
})
const readySource = { ...source, status: 'ready' }

it('timeline: keeps the rows while refreshing and after a failed refresh, with a retry', async () => {
  vi.mocked(apiGet)
    .mockResolvedValueOnce({ vcenters: [readySource], items: [alarmItem('alarm A')], next_cursor: null })
    .mockRejectedValueOnce(new Error('down'))
    .mockResolvedValueOnce({ vcenters: [readySource], items: [alarmItem('alarm B')], next_cursor: null })
  const view = render(wrap(<CurrentAlarms active vcenterId={source.vcenter_id} entityMoid="vm-1" refreshRevision={0} />))
  await screen.findByText('alarm A')
  view.rerender(wrap(<CurrentAlarms active vcenterId={source.vcenter_id} entityMoid="vm-1" refreshRevision={1} />))
  expect(screen.getByText('alarm A')).toBeInTheDocument()
  expect(await screen.findByText(/^更新に失敗しました（.+ の結果を表示しています）。$/)).toBeInTheDocument()
  expect(screen.getByText('alarm A')).toBeInTheDocument()
  // 見出しは前の結果の件数のまま（「取得失敗」にしない）。閉じていても失敗が分かるよう「更新失敗」を足す
  expect(screen.queryByText('取得失敗')).not.toBeInTheDocument()
  const summary = () => screen.getByText('alarm A').closest('details')!.querySelector('summary')!
  expect(summary()).toHaveTextContent(/・更新失敗$/)
  // 本体の失敗の帯と重ならない場所では、失敗を読み上げる（frontend.md）
  expect(screen.getByText(/^更新に失敗しました/).closest('[role="alert"]')).not.toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '現在のアラームを再試行' }))
  expect(await screen.findByText('alarm B')).toBeInTheDocument()
  expect(screen.queryByText(/更新に失敗しました/)).not.toBeInTheDocument()
  expect(screen.getByText('alarm B').closest('details')!.querySelector('summary')!).not.toHaveTextContent('更新失敗')
})

it('timeline: does not announce the failure where the panel failure banner already does', async () => {
  vi.mocked(apiGet).mockRejectedValueOnce(new Error('down'))
  render(wrap(<CurrentAlarms active vcenterId={source.vcenter_id} entityMoid="vm-1" announceError={false} />))
  const text = await screen.findByText('アラームを取得できませんでした。')
  expect(text.closest('[role="alert"]')).toBeNull()
})

it('reports a stale current critical count after a failed refresh', async () => {
  vi.mocked(apiGet)
    .mockResolvedValueOnce({ vcenters: [readySource], items: [alarmItem('alarm A')], next_cursor: null })
    .mockRejectedValueOnce(new Error('down'))
  const onCount = vi.fn()
  const view = render(wrap(<CurrentAlarms active vcenterId={source.vcenter_id} entityMoid="vm-1" refreshRevision={0} onCurrentRedCount={onCount} />))
  await waitFor(() => expect(onCount).toHaveBeenLastCalledWith(3, false))
  view.rerender(wrap(<CurrentAlarms active vcenterId={source.vcenter_id} entityMoid="vm-1" refreshRevision={1} onCurrentRedCount={onCount} />))
  await waitFor(() => expect(onCount).toHaveBeenLastCalledWith(3, true))
})

it('timeline: offers a retry after a failed first load', async () => {
  vi.mocked(apiGet).mockRejectedValueOnce(new Error('down')).mockResolvedValueOnce({ vcenters: [readySource], items: [alarmItem('alarm A')], next_cursor: null })
  render(wrap(<CurrentAlarms active vcenterId={source.vcenter_id} entityMoid="vm-1" />))
  fireEvent.click(await screen.findByRole('button', { name: '現在のアラームを再試行' }))
  expect(await screen.findByText('alarm A')).toBeInTheDocument()
})

it('timeline: a refresh after loading more returns to the first page', async () => {
  vi.mocked(apiGet)
    .mockResolvedValueOnce({ vcenters: [readySource], items: [alarmItem('alarm A')], next_cursor: 'c1' })
    .mockResolvedValueOnce({ vcenters: [readySource], items: [alarmItem('alarm A2')], next_cursor: null })
    .mockResolvedValueOnce({ vcenters: [readySource], items: [alarmItem('alarm A')], next_cursor: 'c1' })
  const view = render(wrap(<CurrentAlarms active vcenterId={source.vcenter_id} entityMoid="vm-1" refreshRevision={0} />))
  fireEvent.click(await screen.findByRole('button', { name: '続きを表示' }))
  await screen.findByText('alarm A2')
  view.rerender(wrap(<CurrentAlarms active vcenterId={source.vcenter_id} entityMoid="vm-1" refreshRevision={1} />))
  // 取り直しの間は続きのページも残し、届いたら 1 ページ目に戻す
  expect(screen.getByText('alarm A2')).toBeInTheDocument()
  await waitFor(() => expect(screen.queryByText('alarm A2')).not.toBeInTheDocument())
  expect(screen.getByText('alarm A')).toBeInTheDocument()
  expect(await screen.findByRole('button', { name: '続きを表示' })).toBeInTheDocument()
})

it('timeline: links each row to the timeline around the trigger time with the vCenter and moid only', async () => {
  vi.mocked(apiGet).mockResolvedValueOnce({ vcenters: [readySource], items: [alarmItem('alarm A')], next_cursor: null })
  render(wrap(<CurrentAlarms active vcenterId={source.vcenter_id} entityMoid="vm-1" timelineLinks />))
  const row = (await screen.findByText('alarm A')).closest('tr')!
  const link = within(row).getByRole('link', { name: /alarm A.*タイムラインで開く/ })
  const href = link.getAttribute('href')!
  expect(href).toContain(`vcenter_id=${source.vcenter_id}`)
  expect(href).toContain('entity_moid=vm-1')
  expect(href).toContain('anchor=2026-01-01T00%3A00%3A00.000Z')
  expect(href).not.toContain('entity=')
})

it('timeline: has no link column unless asked (the timeline screen keeps its table)', async () => {
  vi.mocked(apiGet).mockResolvedValueOnce({ vcenters: [readySource], items: [alarmItem('alarm A')], next_cursor: null })
  render(wrap(<CurrentAlarms active vcenterId={source.vcenter_id} entityMoid="vm-1" />))
  const row = (await screen.findByText('alarm A')).closest('tr')!
  expect(within(row).queryByRole('link')).not.toBeInTheDocument()
})

it('dashboard: keeps the counts after a failed automatic refresh', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  try {
    vi.mocked(apiGet)
      .mockResolvedValueOnce({ status: 'ready', red_count: 4, yellow_count: 0, vcenters: [] })
      .mockRejectedValueOnce(new Error('down'))
    render(wrap(<AlarmSummary />))
    await screen.findByText(/重大: 4/)
    await vi.advanceTimersByTimeAsync(5 * 60_000)
    expect(await screen.findByText(/^更新に失敗しました（.+ の結果を表示しています）。$/)).toBeInTheDocument()
    expect(screen.getByText(/重大: 4/)).toBeInTheDocument()
    expect(screen.queryByText('アラームを取得できませんでした。')).not.toBeInTheDocument()
  } finally {
    vi.useRealTimers()
  }
})

it('dashboard: shows the failure and a retry when a refresh after "disabled" fails (PR #631 Codex)', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  try {
    vi.mocked(apiGet)
      .mockResolvedValueOnce({ status: 'disabled', red_count: 0, yellow_count: 0, vcenters: [] })
      .mockRejectedValueOnce(new Error('down'))
      .mockResolvedValueOnce({ status: 'ready', red_count: 2, yellow_count: 0, vcenters: [] })
    render(wrap(<AlarmSummary />))
    await screen.findByText('現在のアラーム: 収集は無効です（サーバーの設定）。')
    await vi.advanceTimersByTimeAsync(5 * 60_000)
    // 「収集無効」は前回の結果。取り直しの失敗を隠さず、古い表示の注記と再試行を出す
    const notice = await screen.findByText(/^更新に失敗しました（.+ の結果を表示しています）。$/)
    expect(notice.closest('[role="alert"]')).not.toBeNull()
    expect(screen.getByText('現在のアラーム: 収集は無効です（サーバーの設定）。')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'アラームを再試行' }))
    expect(await screen.findByText(/正常.*重大: 2/)).toBeInTheDocument()
    expect(screen.queryByText(/更新に失敗しました/)).not.toBeInTheDocument()
  } finally {
    vi.useRealTimers()
  }
})

it('says the current alarms are not the saved result when a saved result is open', async () => {
  vi.mocked(apiGet).mockResolvedValue({ vcenters: [{ ...source, status: 'ready' }], items: [], next_cursor: null })
  render(wrap(<CurrentAlarms active vcenterId="" entityMoid={null} showingSaved />))
  expect(await screen.findByText(/^現在の状態（保存結果の時点ではありません）・重大 3 件/)).toBeInTheDocument()
})
