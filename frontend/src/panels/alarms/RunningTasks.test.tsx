import type { ReactNode } from 'react'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { apiGet, ApiError } from '../../api'
import { TimeZoneContext } from '../../datetime/timeZoneContext'
import { RunningTasks, RunningTaskSummary } from './RunningTasks'

vi.mock('../../api', async (importOriginal) => ({ ...await importOriginal<typeof import('../../api')>(), apiGet: vi.fn() }))
vi.mock('../../preferences/useAutoRefreshPreferences', () => ({ useAutoRefreshPreferences: () => ({ autoRefreshEnabled: false, autoRefreshIntervalMinutes: 1 }) }))
const VC = '11111111-1111-4111-8111-111111111111'
const source = (overrides: Record<string, unknown> = {}) => ({
  vcenter_id: VC, vcenter_name: 'vc A', status: 'ready', last_success_at: '2026-01-01T01:00:00Z',
  running_count: 2, queued_count: 1, long_count: 1, truncated: false, dropped_count: 0, ...overrides,
})
const task = (overrides: Record<string, unknown> = {}) => ({
  vcenter_id: VC, task_key: 'task-1', operation: 'VirtualMachine.clone', state: 'running',
  entity_moid: 'vm-1', entity_type: 'VirtualMachine', entity_name: 'vm one',
  queued_at: '2026-01-01T00:00:00Z', started_at: '2026-01-01T00:10:00Z', progress: 41, cancelable: true,
  reason: 'ユーザー操作', user_name: 'alice', parent_task_key: null, root_task_key: null, is_long: false, ...overrides,
})
const page = (items: unknown[], extra: Record<string, unknown> = {}) => ({ vcenters: [source()], items, next_cursor: null, ...extra })
const wrap = (child: ReactNode) => <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>{child}</TimeZoneContext.Provider>
const renderTasks = (props: Partial<Parameters<typeof RunningTasks>[0]> = {}) =>
  render(wrap(<RunningTasks active vcenterId="" entityMoid={null} {...props} />))
const rowOf = (text: string) => screen.getByText(text, { exact: false }).closest('tr')!
const taskRows = () => within(screen.getByRole('columnheader', { name: '経過' }).closest('table')!).getAllByRole('row').slice(1)

beforeEach(() => {
  vi.resetAllMocks()
  vi.useFakeTimers({ shouldAdvanceTime: true })
  vi.setSystemTime(new Date('2026-01-01T01:00:00Z'))
})
afterEach(() => vi.useRealTimers())

// ---- ダッシュボード ----
const summary = (overrides: Record<string, unknown> = {}) => ({
  status: 'ready', running_count: 2, queued_count: 1, long_count: 1, vcenters: [source()], ...overrides,
})

it('dashboard: shows counts, state word and a vCenter timeline link', async () => {
  vi.mocked(apiGet).mockResolvedValue(summary())
  render(wrap(<RunningTaskSummary />))
  expect(await screen.findByText(/正常.*実行中: 2.*待ち行列: 1.*長時間: 1/)).toBeInTheDocument()
  expect(vi.mocked(apiGet).mock.calls[0][0]).toBe('/api/tasks/running/summary')
  for (const name of ['実行中', '待ち行列', '長時間', '最終取得']) expect(screen.getByRole('columnheader', { name })).toBeInTheDocument()
  expect(within(screen.getByText('vc A').closest('tr')!).getByText('正常')).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'vc A の実行中のタスクをタイムラインで開く' })).toHaveAttribute('href', expect.stringContaining(`vcenter_id=${VC}`))
})

it.each([['stale', '古い情報（前回値）'], ['failed', '取得失敗（前回値）']])('dashboard: labels %s as previous values', async (status, label) => {
  vi.mocked(apiGet).mockResolvedValue(summary({ status: 'partial', running_count: 0, queued_count: 0, long_count: 0, vcenters: [source({ status, long_count: 4 })] }))
  render(wrap(<RunningTaskSummary />))
  expect(await screen.findByText(label)).toBeInTheDocument()
  expect(screen.getByText(/一部のみ取得.*実行中: 0/)).toBeInTheDocument()
  expect(within(screen.getByText('vc A').closest('tr')!).getAllByRole('cell')[5]).toHaveTextContent('—')
})

it('dashboard: pending has no previous-value note, and a healthy zero is shown', async () => {
  vi.mocked(apiGet).mockResolvedValueOnce(summary({ status: 'unavailable', vcenters: [source({ status: 'pending', last_success_at: null, running_count: null, queued_count: null, long_count: null })] }))
  const view = render(wrap(<RunningTaskSummary />))
  expect(await screen.findByText('初回取得待ち')).toBeInTheDocument()
  expect(screen.getByText('未取得')).toBeInTheDocument()
  expect(screen.queryByText(/実行中: 0/)).not.toBeInTheDocument()
  view.unmount()
  vi.mocked(apiGet).mockResolvedValueOnce(summary({ running_count: 0, queued_count: 0, long_count: 0, vcenters: [] }))
  render(wrap(<RunningTaskSummary />))
  expect(await screen.findByText(/正常.*実行中: 0.*待ち行列: 0.*長時間: 0/)).toBeInTheDocument()
})

it('dashboard: shows disabled without counts and reports a fetch failure', async () => {
  vi.mocked(apiGet).mockResolvedValueOnce(summary({ status: 'disabled', running_count: 0, queued_count: 0, long_count: 0, vcenters: [] }))
  const view = render(wrap(<RunningTaskSummary />))
  const region = await screen.findByRole('region', { name: '実行中のタスク' })
  await within(region).findByText('実行中のタスク: 収集は無効です（サーバーの設定）。')
  expect(screen.queryByText(/実行中: 0/)).not.toBeInTheDocument()
  // 収集が無効なら表は出さず 1 行にする（Issue #542）
  expect(within(region).queryByRole('table')).toBeNull()
  view.unmount()
  vi.mocked(apiGet).mockRejectedValueOnce(new Error('boom'))
  render(wrap(<RunningTaskSummary />))
  expect(await screen.findByText('実行中のタスクを取得できませんでした。')).toBeInTheDocument()
})

// ---- タイムライン ----
it('timeline: collapsed heading shows counts and a long badge, with the explanatory notes', async () => {
  vi.mocked(apiGet).mockResolvedValue(page([task()]))
  renderTasks()
  const note = await screen.findByText(/^実行中 2 件・待ち行列 1 件・最終取得/)
  const details = note.closest('details')!
  expect(details).not.toHaveAttribute('open')
  const badge = within(details).getByText('長時間 1 件')
  expect(badge).toHaveClass('badge', 'badge--critical')
  expect(vi.mocked(apiGet).mock.calls[0][0]).toBe('/api/tasks/running?')
  expect(screen.getByText('完了したタスクは、イベント（task.*）として一覧に入ります。')).toBeInTheDocument()
  expect(screen.getByText(/^対象は直接指定された moid に限ります。$/)).toBeInTheDocument()
  expect(screen.getByText(/収集アカウントから参照できるタスクのみ/)).toBeInTheDocument()
})

it('timeline: no long badge when nothing is long', async () => {
  vi.mocked(apiGet).mockResolvedValue(page([task()], { vcenters: [source({ long_count: 0 })] }))
  renderTasks()
  await screen.findByText(/^実行中 2 件/)
  expect(screen.queryByText(/長時間 \d+ 件/)).not.toBeInTheDocument()
})

it('timeline: renders every column, the elapsed time and a long badge in the elapsed cell', async () => {
  vi.mocked(apiGet).mockResolvedValue(page([
    task({ is_long: true }),
    task({ task_key: 'task-2', operation: 'Folder.move', state: 'queued', started_at: null, queued_at: '2026-01-01T00:55:00Z', progress: null, entity_moid: null, entity_name: null, entity_type: null, reason: 'スケジュール', user_name: null }),
  ]))
  renderTasks()
  await screen.findByText('VirtualMachine.clone')
  const headers = within(screen.getByRole('columnheader', { name: '経過' }).closest('table')!).getAllByRole('columnheader')
  expect(headers.map((h) => h.textContent)).toEqual(['vCenter（接続元）', '操作', '対象', '状態', '開始', '経過', '進み具合', '理由'])
  const running = within(rowOf('VirtualMachine.clone')).getAllByRole('cell')
  expect(running[0]).toHaveTextContent('vc A')
  expect(running[2]).toHaveTextContent('vm one (VirtualMachine, vm-1)')
  expect(running[3]).toHaveTextContent('実行中')
  expect(running[4]).toHaveTextContent(/12:10:00 AM/)
  expect(running[5]).toHaveTextContent('50 分')
  expect(within(running[5]).getByText('長時間')).toHaveClass('badge', 'badge--critical')
  expect(running[6]).toHaveTextContent('41%')
  expect(running[7]).toHaveTextContent('ユーザー操作')
  const queued = within(rowOf('Folder.move')).getAllByRole('cell')
  expect(queued[3]).toHaveTextContent('待ち行列')
  expect(queued[4]).toHaveTextContent(/12:55:00 AM.*待ち始め/)
  expect(queued[5]).toHaveTextContent('5 分')
  expect(within(queued[5]).queryByText('長時間')).not.toBeInTheDocument()
  expect(queued[6]).toHaveTextContent('—')
  expect(queued[2]).toHaveTextContent('—')
})

it('timeline: indents child tasks under the parent, and marks a child whose parent is not listed', async () => {
  vi.mocked(apiGet).mockResolvedValue(page([
    task({ task_key: 'child-b', operation: 'child B', parent_task_key: 'parent', root_task_key: 'parent' }),
    task({ task_key: 'parent', operation: 'parent op' }),
    task({ task_key: 'grand', operation: 'grandchild', parent_task_key: 'child-b', root_task_key: 'parent' }),
    task({ task_key: 'lone-child', operation: 'lone child', parent_task_key: 'gone', root_task_key: 'gone' }),
  ]))
  renderTasks()
  await screen.findByText('parent op')
  const order = taskRows().map((row) => [row.textContent?.match(/parent op|child B|grandchild|lone child/)?.[0], row.getAttribute('data-depth')])
  expect(order).toEqual([['parent op', '0'], ['child B', '1'], ['grandchild', '2'], ['lone child', '0']])
  expect(within(rowOf('lone child')).getByText('親のタスクは一覧にありません')).toBeInTheDocument()
  expect(within(rowOf('child B')).queryByText('親のタスクは一覧にありません')).not.toBeInTheDocument()
})

it.each([['stale', '古い情報（前回値）'], ['failed', '取得失敗（前回値）']])('timeline: marks %s rows as previous values with the last fetch time, and excludes them from the heading', async (status, label) => {
  vi.mocked(apiGet).mockResolvedValue(page([task()], { vcenters: [source({ status, last_success_at: '2026-01-01T00:20:00Z', long_count: 4 })] }))
  renderTasks()
  const row = (await screen.findByText('VirtualMachine.clone')).closest('tr')!
  expect(within(row).getByText('実行中（前回値）')).toBeInTheDocument()
  // 経過は最終取得（00:20）の時点で数え、いまの時刻では数えない。長時間のバッジも出さない。
  expect(within(row).getAllByRole('cell')[5]).toHaveTextContent('10 分最終取得の時点')
  expect(within(row).queryByText('長時間')).not.toBeInTheDocument()
  expect(screen.getByText(label)).toBeInTheDocument()
  expect(within(screen.getAllByText('vc A')[0].closest('tr')!).getAllByRole('cell')[5]).toHaveTextContent('—')
  expect(screen.getByText(/^現在の件数を取得できません・最終取得 /)).toBeInTheDocument()
  expect(screen.queryByText(/長時間 \d+ 件/)).not.toBeInTheDocument()
  expect(screen.getByText(/最後に成功したときの前回値です/)).toBeInTheDocument()
})

it('timeline: shows truncation and dropped count, collection disabled, and an empty list', async () => {
  vi.mocked(apiGet).mockResolvedValueOnce(page([], { vcenters: [source({ truncated: true, dropped_count: 7 })] }))
  const view = renderTasks()
  expect(await screen.findByText('件数の上限のため 7 件を省略')).toBeInTheDocument()
  expect(screen.getByText('現在表示できる実行中のタスクはありません。取得状態を確認してください。')).toBeInTheDocument()
  view.unmount()
  vi.mocked(apiGet).mockResolvedValueOnce(page([], { vcenters: [source({ status: 'disabled', last_success_at: null, running_count: null, queued_count: null, long_count: null })] }))
  renderTasks()
  expect(await screen.findByText('収集無効')).toBeInTheDocument()
})

it('timeline: reports a fetch failure', async () => {
  vi.mocked(apiGet).mockRejectedValue(new Error('boom'))
  renderTasks()
  expect(await screen.findByText('実行中のタスクを取得できませんでした。')).toBeInTheDocument()
  expect(screen.getByText('取得失敗')).toBeInTheDocument()
})

it('timeline: filters by vCenter and direct entity only when the vCenter is given', async () => {
  vi.mocked(apiGet).mockResolvedValue(page([]))
  const view = renderTasks({ vcenterId: VC, entityMoid: 'vm-7' })
  await screen.findByText(/^実行中 2 件/)
  expect(vi.mocked(apiGet).mock.calls[0][0]).toBe(`/api/tasks/running?vcenter_id=${VC}&entity_moid=vm-7`)
  view.unmount()
  vi.mocked(apiGet).mockClear()
  renderTasks({ vcenterId: '', entityMoid: 'vm-7' })
  await screen.findByText(/^実行中 2 件/)
  expect(vi.mocked(apiGet).mock.calls[0][0]).toBe('/api/tasks/running?')
})

it('timeline: loads more by cursor without duplicating or dropping rows', async () => {
  vi.mocked(apiGet)
    .mockResolvedValueOnce(page([task({ task_key: 'a', operation: 'op a' }), task({ task_key: 'b', operation: 'op b' })], { next_cursor: 'cur 1' }))
    .mockResolvedValueOnce(page([task({ task_key: 'b', operation: 'op b' }), task({ task_key: 'c', operation: 'op c' })]))
  renderTasks()
  await screen.findByText('op a')
  fireEvent.click(screen.getByRole('button', { name: 'さらに表示' }))
  await screen.findByText('op c')
  expect(vi.mocked(apiGet).mock.calls[1][0]).toBe('/api/tasks/running?cursor=cur+1')
  expect(taskRows().map((row) => row.textContent?.match(/op [abc]/)?.[0])).toEqual(['op a', 'op b', 'op c'])
  expect(screen.queryByRole('button', { name: 'さらに表示' })).not.toBeInTheDocument()
})

it('timeline: restarts from the first page when the acquisition state changed between pages', async () => {
  // 1 ページ目のあとに取得が失敗した。続きの行を「正常」の状態で出すと、前回値が現在の値に見える。
  const failed = { vcenters: [source({ status: 'failed', last_success_at: '2026-01-01T00:58:00Z' })] }
  vi.mocked(apiGet)
    .mockResolvedValueOnce(page([task({ task_key: 'a', operation: 'op a', is_long: true })], { next_cursor: 'cur' }))
    .mockResolvedValueOnce(page([task({ task_key: 'b', operation: 'op b', is_long: true })], failed))
    .mockResolvedValueOnce(page([task({ task_key: 'a', operation: 'op a', is_long: true })], failed))
  renderTasks()
  await screen.findByText('op a')
  fireEvent.click(screen.getByRole('button', { name: 'さらに表示' }))
  await waitFor(() => expect(vi.mocked(apiGet)).toHaveBeenCalledTimes(3))
  expect(vi.mocked(apiGet).mock.calls[2][0]).toBe('/api/tasks/running?')
  await screen.findByText(/最後に成功したときの前回値です/)
  expect(screen.queryByText('op b')).not.toBeInTheDocument()
  const cells = within(rowOf('op a')).getAllByRole('cell')
  expect(cells[5]).toHaveTextContent('48 分')
  expect(within(cells[5]).queryByText('長時間')).not.toBeInTheDocument()
})

it('timeline: keeps appending when only the acquisition time of a healthy vCenter moved', async () => {
  vi.mocked(apiGet)
    .mockResolvedValueOnce(page([task({ task_key: 'a', operation: 'op a' })], { next_cursor: 'cur' }))
    .mockResolvedValueOnce(page([task({ task_key: 'b', operation: 'op b' })], { vcenters: [source({ last_success_at: '2026-01-01T01:02:00Z' })] }))
  renderTasks()
  await screen.findByText('op a')
  fireEvent.click(screen.getByRole('button', { name: 'さらに表示' }))
  await screen.findByText('op b')
  expect(screen.getByText('op a')).toBeInTheDocument()
  expect(vi.mocked(apiGet)).toHaveBeenCalledTimes(2)
})

it('timeline: shows a retry message when the next page fails, and restarts from the first page on an invalid cursor', async () => {
  vi.mocked(apiGet)
    .mockResolvedValueOnce(page([task()], { next_cursor: 'cur' }))
    .mockRejectedValueOnce(new Error('boom'))
    .mockRejectedValueOnce(new ApiError('bad cursor', 422))
    .mockResolvedValueOnce(page([task({ operation: 'fresh' })]))
  renderTasks()
  await screen.findByText('VirtualMachine.clone')
  fireEvent.click(screen.getByRole('button', { name: 'さらに表示' }))
  expect(await screen.findByText('続きを取得できませんでした。')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'さらに表示' }))
  expect(await screen.findByText('fresh')).toBeInTheDocument()
  expect(vi.mocked(apiGet).mock.calls[3][0]).toBe('/api/tasks/running?')
  expect(screen.queryByText('続きを取得できませんでした。')).not.toBeInTheDocument()
})

it('timeline: does not show the previous scope, and ignores a late response of the previous scope', async () => {
  let resolveOld: (value: unknown) => void = () => {}
  vi.mocked(apiGet)
    .mockImplementationOnce(() => new Promise((resolve) => { resolveOld = resolve }))
    .mockResolvedValueOnce(page([task({ operation: 'new scope op' })], { vcenters: [source({ vcenter_id: 'other', vcenter_name: 'vc B' })] }))
  const view = renderTasks({ vcenterId: VC })
  view.rerender(wrap(<RunningTasks active vcenterId="other" entityMoid={null} />))
  await screen.findByText('new scope op')
  await act(async () => resolveOld(page([task({ operation: 'old scope op' })])))
  expect(screen.queryByText('old scope op')).not.toBeInTheDocument()
  expect(screen.getByText('new scope op')).toBeInTheDocument()
})

it('timeline: drops extra pages of the old scope when the scope changes mid-pagination', async () => {
  let resolveMore: (value: unknown) => void = () => {}
  vi.mocked(apiGet)
    .mockResolvedValueOnce(page([task({ operation: 'old first' })], { next_cursor: 'cur' }))
    .mockImplementationOnce(() => new Promise((resolve) => { resolveMore = resolve }))
    .mockResolvedValueOnce(page([task({ operation: 'new first' })]))
  const view = renderTasks({ vcenterId: VC })
  await screen.findByText('old first')
  fireEvent.click(screen.getByRole('button', { name: 'さらに表示' }))
  view.rerender(wrap(<RunningTasks active vcenterId="other" entityMoid={null} />))
  await screen.findByText('new first')
  await act(async () => resolveMore(page([task({ task_key: 'late', operation: 'old late' })])))
  expect(screen.queryByText('old late')).not.toBeInTheDocument()
  expect(screen.queryByText('old first')).not.toBeInTheDocument()
})

it('timeline: refetches when the refresh revision changes', async () => {
  vi.mocked(apiGet).mockResolvedValueOnce(page([task({ operation: 'before' })])).mockResolvedValueOnce(page([task({ operation: 'after' })]))
  const view = renderTasks({ refreshRevision: 0 })
  await screen.findByText('before')
  view.rerender(wrap(<RunningTasks active vcenterId="" entityMoid={null} refreshRevision={1} />))
  await waitFor(() => expect(screen.getByText('after')).toBeInTheDocument())
  expect(apiGet).toHaveBeenCalledTimes(2)
})

it('timeline: keeps the rows while refreshing and after a failed refresh, with a retry', async () => {
  vi.mocked(apiGet)
    .mockResolvedValueOnce(page([task({ operation: 'before' })]))
    .mockRejectedValueOnce(new Error('down'))
    .mockResolvedValueOnce(page([task({ operation: 'after' })]))
  const view = renderTasks({ refreshRevision: 0 })
  await screen.findByText('before')
  view.rerender(wrap(<RunningTasks active vcenterId="" entityMoid={null} refreshRevision={1} />))
  expect(screen.getByText('before')).toBeInTheDocument()
  expect(await screen.findByText(/^更新に失敗しました（.+ の結果を表示しています）。$/)).toBeInTheDocument()
  expect(screen.getByText('before')).toBeInTheDocument()
  expect(screen.queryByText('取得失敗')).not.toBeInTheDocument()
  expect(screen.getByText('before').closest('details')!.querySelector('summary')!).toHaveTextContent(/・更新失敗$/)
  expect(screen.getByText(/^更新に失敗しました/).closest('[role="alert"]')).not.toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '実行中のタスクを再試行' }))
  expect(await screen.findByText('after')).toBeInTheDocument()
  expect(screen.getByText('after').closest('details')!.querySelector('summary')!).not.toHaveTextContent('更新失敗')
})

it('timeline: does not announce the failure where the panel failure banner already does', async () => {
  vi.mocked(apiGet).mockRejectedValueOnce(new Error('down'))
  render(wrap(<RunningTasks active vcenterId="" entityMoid={null} announceError={false} />))
  const text = await screen.findByText(/実行中のタスクを取得できませんでした。/)
  expect(text.closest('[role="alert"]')).toBeNull()
})

it('dashboard: keeps the counts after a failed automatic refresh', async () => {
  vi.mocked(apiGet).mockResolvedValueOnce(summary({ running_count: 7 })).mockRejectedValueOnce(new Error('down'))
  render(wrap(<RunningTaskSummary />))
  await screen.findByText(/実行中: 7/)
  await act(async () => { await vi.advanceTimersByTimeAsync(5 * 60_000) })
  expect(await screen.findByText(/^更新に失敗しました（.+ の結果を表示しています）。$/)).toBeInTheDocument()
  expect(screen.getByText(/実行中: 7/)).toBeInTheDocument()
  expect(screen.queryByText('実行中のタスクを取得できませんでした。')).not.toBeInTheDocument()
})

it('dashboard: shows the failure and a retry when a refresh after "disabled" fails (PR #631 Codex)', async () => {
  vi.mocked(apiGet)
    .mockResolvedValueOnce(summary({ status: 'disabled', vcenters: [] }))
    .mockRejectedValueOnce(new Error('down'))
    .mockResolvedValueOnce(summary({ running_count: 5 }))
  render(wrap(<RunningTaskSummary />))
  await screen.findByText('実行中のタスク: 収集は無効です（サーバーの設定）。')
  await act(async () => { await vi.advanceTimersByTimeAsync(5 * 60_000) })
  const notice = await screen.findByText(/^更新に失敗しました（.+ の結果を表示しています）。$/)
  expect(notice.closest('[role="alert"]')).not.toBeNull()
  expect(screen.getByText('実行中のタスク: 収集は無効です（サーバーの設定）。')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '実行中のタスクを再試行' }))
  expect(await screen.findByText(/実行中: 5/)).toBeInTheDocument()
  expect(screen.queryByText(/更新に失敗しました/)).not.toBeInTheDocument()
})

it('timeline: does not request while the tab is inactive', () => {
  renderTasks({ active: false })
  expect(apiGet).not.toHaveBeenCalled()
})

it('timeline: shows that the section is the current state when a saved result is open', async () => {
  vi.mocked(apiGet).mockResolvedValue(page([]))
  renderTasks({ showingSaved: true })
  expect(await screen.findByText(/^現在の状態（保存結果の時点ではありません）・実行中 2 件/)).toBeInTheDocument()
})

it('timeline: attaches children by parent_task_key even without root_task_key, and keeps vCenters apart', async () => {
  vi.mocked(apiGet).mockResolvedValue(page([
    task({ task_key: 'p', operation: 'parent A' }),
    task({ task_key: 'c', operation: 'child A', parent_task_key: 'p', root_task_key: null }),
    task({ vcenter_id: 'vc-b', task_key: 'p', operation: 'parent B' }),
    task({ vcenter_id: 'vc-b', task_key: 'c', operation: 'child B', parent_task_key: 'p', root_task_key: 'p' }),
    task({ vcenter_id: 'vc-b', task_key: 'x', operation: 'other B', parent_task_key: 'p', root_task_key: 'p' }),
  ], { vcenters: [source(), source({ vcenter_id: 'vc-b', vcenter_name: 'vc B' })] }))
  renderTasks()
  await screen.findByText('parent A')
  const names = taskRows().map((row) => [row.textContent?.match(/(parent|child|other) [AB]/)?.[0], row.getAttribute('data-depth')])
  expect(names).toEqual([['parent A', '0'], ['child A', '1'], ['parent B', '0'], ['child B', '1'], ['other B', '1']])
  expect(screen.queryByText('親のタスクは一覧にありません')).not.toBeInTheDocument()
})

it('timeline: survives parent cycles and deep nesting', async () => {
  vi.mocked(apiGet).mockResolvedValue(page([
    task({ task_key: 'a', operation: 'cycle a', parent_task_key: 'b' }),
    task({ task_key: 'b', operation: 'cycle b', parent_task_key: 'a' }),
    task({ task_key: 'self', operation: 'self ref', parent_task_key: 'self' }),
    ...[0, 1, 2, 3, 4, 5, 6].map((n) => task({ task_key: `d${n}`, operation: `deep ${n}`, parent_task_key: n === 0 ? null : `d${n - 1}` })),
  ]))
  renderTasks()
  await screen.findByText('cycle a')
  const rows = taskRows()
  expect(rows).toHaveLength(10)
  const depth = (name: string) => rows.find((row) => row.textContent?.includes(name))!.getAttribute('data-depth')
  expect(depth('deep 6')).toBe('6')
  const indent = (name: string) => rows.find((row) => row.textContent?.includes(name))!.querySelector('span')!.style.paddingInlineStart
  expect(indent('deep 6')).toBe('6em')
  expect(indent('deep 5')).toBe('6em')
  expect(indent('deep 3')).toBe('4.5em')
})

it('timeline: does not update state after unmount while loading more', async () => {
  let resolveMore: (value: unknown) => void = () => {}
  const errors = vi.spyOn(console, 'error').mockImplementation(() => {})
  vi.mocked(apiGet)
    .mockResolvedValueOnce(page([task()], { next_cursor: 'cur' }))
    .mockImplementationOnce(() => new Promise((resolve) => { resolveMore = resolve }))
  const view = renderTasks()
  await screen.findByText('VirtualMachine.clone')
  fireEvent.click(screen.getByRole('button', { name: 'さらに表示' }))
  const signal = vi.mocked(apiGet).mock.calls[1][1] as AbortSignal
  view.unmount()
  expect(signal.aborted).toBe(true)
  await act(async () => resolveMore(page([task({ task_key: 'late' })])))
  expect(errors).not.toHaveBeenCalled()
  errors.mockRestore()
})
