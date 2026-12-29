import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { AlertHistoryPanel } from './AlertHistoryPanel'
import { TimeZoneContext } from '../../datetime/timeZoneContext'
import { answerConfirm } from '../../test/confirmDialog'
import { AT, INCIDENT_DETAIL, INCIDENT_ID, INCIDENT_LIST, INCIDENT_TITLE, SNAPSHOT_ID } from '../../test/incidentFixtures'
import type { Role } from '../../api/schemas'
import { AUTH_DISABLED_ME, AuthContext } from '../../auth/authContext'
import { roleAtLeast } from '../../auth/roles'
import { apiDelete, apiGet, apiPost } from '../../api'
import { NEW_ALERTS_KNOWN_EVENT } from '../../alerts/newAlertCount'

vi.mock('../../api', () => ({ apiGet: vi.fn(), apiPost: vi.fn(), apiDelete: vi.fn() }))

const base = {
  rule_id: 1, rule_name: 'CPU', rule_type: 'metric_threshold', alert_level: 'warning',
  state: 'firing', context_key: 'host-1', notified_at: '2026-10-03T00:00:00Z',
  channel: 'email', success: null, error_message: null, can_resolve: false,
  last_attempt_at: null, next_attempt_at: null,
}

function show() {
  return render(
    <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>
      <AlertHistoryPanel onError={vi.fn()} />
    </TimeZoneContext.Provider>,
  )
}

beforeEach(() => vi.clearAllMocks())

describe('delivery history', () => {
  it('distinguishes waiting, retrying, successful, exhausted and skipped notifications', async () => {
    vi.mocked(apiGet).mockResolvedValue({ total: 5, items: [
      { ...base, id: 1, delivery_status: 'pending', attempt_count: 0 },
      { ...base, id: 2, delivery_status: 'retrying', success: false, attempt_count: 2,
        error_message: 'timeout', next_attempt_at: '2026-10-03T00:02:00Z' },
      { ...base, id: 3, delivery_status: 'succeeded', success: true, attempt_count: 3 },
      { ...base, id: 4, delivery_status: 'failed', success: false, attempt_count: 10, deadline_exceeded: true },
      { ...base, id: 5, delivery_status: 'skipped', channel: 'none', attempt_count: null },
    ] })
    show()
    expect(await screen.findByText('配送待ち')).toBeInTheDocument()
    expect(screen.getByText('再送待ち')).toHaveAttribute('title', 'timeout')
    expect(screen.getByText('成功')).toBeInTheDocument()
    expect(screen.getByText('打ち切り')).toBeInTheDocument()
    expect(screen.getByText('未送信')).toBeInTheDocument()
    expect(screen.getByText('試行: 2回')).toBeInTheDocument()
    expect(screen.getByText('試行: 不明回')).toBeInTheDocument()
    expect(screen.getByText(/次回:/)).toBeInTheDocument()
  })

  it('explains cancellation when deleting a queued notification', async () => {
    vi.mocked(apiGet).mockResolvedValue({ total: 1, items: [
      { ...base, id: 42, delivery_status: 'retrying', attempt_count: 1 },
    ] })
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    show()
    const row = (await screen.findByText('再送待ち')).closest('tr')!
    fireEvent.click(within(row).getByRole('button', { name: '削除' }))
    const dialog = await screen.findByRole('alertdialog', { name: '通知履歴の削除' })
    expect(dialog).toHaveTextContent(`「${base.rule_name}」の「${base.context_key}」の通知履歴を 1 件削除しますか？`)
    expect(dialog).toHaveTextContent('待機中の通知も取り消します。送信を始めた通知は取り消せません。')
    expect(apiDelete).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: '削除する' }))
    await waitFor(() => expect(apiDelete).toHaveBeenCalledWith('/api/alerts/history/42'))
    expect(confirm).not.toHaveBeenCalled()
    confirm.mockRestore()
  })

  it('selects rows on the page and bulk-deletes them', async () => {
    vi.mocked(apiGet).mockResolvedValue({ total: 2, items: [
      { ...base, id: 10, context_key: 'a', delivery_status: 'succeeded', success: true, attempt_count: 1 },
      { ...base, id: 11, context_key: 'b', delivery_status: 'pending', attempt_count: 0 },
    ] })
    vi.mocked(apiPost).mockResolvedValue({ deleted: 2 })
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    show()
    // ボタンは読み込み中から出ているので、行が届くのを待つ
    fireEvent.click(await screen.findByRole('checkbox', { name: 'このページの行をすべて選択' }))
    expect(screen.getByRole('button', { name: '選択した行を削除' })).toBeEnabled()
    expect(screen.getByRole('checkbox', { name: '通知 a を選択' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: '通知 b を選択' })).toBeChecked()
    fireEvent.click(screen.getByRole('button', { name: '選択した行を削除' }))
    const dialog = await answerConfirm('削除する', '通知履歴の削除')
    expect(dialog).toHaveTextContent('選択した通知履歴 2 件を削除しますか？')
    expect(dialog).toHaveTextContent('待機中の通知も取り消します')
    await waitFor(() =>
      expect(apiPost).toHaveBeenCalledWith('/api/alerts/history/bulk-delete', { ids: [10, 11] }),
    )
    confirm.mockRestore()
  })

  it('clears selection when the page changes', async () => {
    vi.mocked(apiGet).mockResolvedValue({ total: 120, items: [
      { ...base, id: 1, context_key: 'page-1', delivery_status: 'succeeded', success: true, attempt_count: 1 },
    ] })
    show()
    fireEvent.click(await screen.findByRole('checkbox', { name: '通知 page-1 を選択' }))
    expect(screen.getByRole('button', { name: '選択した行を削除' })).toBeEnabled()
    fireEvent.click(within(screen.getByRole('navigation', { name: 'ページ切り替え（上）' })).getByRole('button', { name: '次へ' }))
    await waitFor(() => expect(apiGet).toHaveBeenCalledWith('/api/alerts/history?limit=50&offset=50', expect.any(AbortSignal)))
    expect(screen.getByRole('button', { name: '選択した行を削除' })).toBeDisabled()
  })

  it('drops selection for rows that leave the page after a refresh', async () => {
    vi.mocked(apiGet).mockResolvedValue({ total: 2, items: [
      { ...base, id: 1, context_key: 'old', delivery_status: 'succeeded', success: true, attempt_count: 1 },
      { ...base, id: 2, context_key: 'keep', delivery_status: 'succeeded', success: true, attempt_count: 1 },
    ] })
    show()
    fireEvent.click(await screen.findByRole('checkbox', { name: '通知 old を選択' }))
    fireEvent.click(screen.getByRole('checkbox', { name: '通知 keep を選択' }))
    expect(screen.getByRole('button', { name: '選択した行を削除' })).toBeEnabled()
    vi.mocked(apiGet).mockResolvedValue({ total: 2, items: [
      { ...base, id: 3, context_key: 'new', delivery_status: 'succeeded', success: true, attempt_count: 1 },
      { ...base, id: 2, context_key: 'keep', delivery_status: 'succeeded', success: true, attempt_count: 1 },
    ] })
    fireEvent.click(screen.getByRole('button', { name: '再読み込み' }))
    expect(await screen.findByRole('checkbox', { name: '通知 new を選択' })).not.toBeChecked()
    expect(screen.getByRole('checkbox', { name: '通知 keep を選択' })).toBeChecked()
    expect(screen.queryByRole('checkbox', { name: '通知 old を選択' })).not.toBeInTheDocument()
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    vi.mocked(apiPost).mockResolvedValue({ deleted: 1 })
    fireEvent.click(screen.getByRole('button', { name: '選択した行を削除' }))
    const dialog = await answerConfirm('削除する', '通知履歴の削除')
    expect(dialog).toHaveTextContent('選択した通知履歴 1 件を削除しますか？')
    expect(dialog).not.toHaveTextContent('待機中の通知')
    await waitFor(() =>
      expect(apiPost).toHaveBeenCalledWith('/api/alerts/history/bulk-delete', { ids: [2] }),
    )
    confirm.mockRestore()
  })
})

describe('通知先ごとの結果（Issue #576 の E4）', () => {
  const mail = { channel: 'email', destination: 'email', status: 'succeeded', deadline_exceeded: false,
    attempt_count: 1, next_attempt_at: null, error_message: null }
  const ops = { ...mail, channel: 'webhook', destination: 'ops' }
  const showItem = async (item: Record<string, unknown>) => {
    vi.mocked(apiGet).mockResolvedValue({ total: 1, items: [{ ...base, id: 1, attempt_count: 1, ...item }] })
    show()
    const row = (await screen.findAllByRole('row'))[1]
    return { result: row.querySelector('.col-status') as HTMLElement, state: row.querySelector('.col-state') as HTMLElement }
  }
  const lines = (result: HTMLElement) => within(within(result).getByRole('list', { name: '通知先ごとの結果' }))
    .getAllByRole('listitem').map((line) => line.textContent)

  it('multiple の行は、どこに届き、どこが失敗・未送信かを理由つきで出す', async () => {
    const { result } = await showItem({
      channel: 'multiple', delivery_status: 'retrying', success: false, attempt_count: 3, error_message: 'ops: HTTP 503',
      deliveries: [
        mail,
        { ...ops, status: 'retrying', attempt_count: 3, next_attempt_at: '2026-10-03T00:02:00Z', error_message: 'HTTP 503' },
        { ...ops, destination: 'gone', status: 'skipped', attempt_count: 0, error_message: '送り先 gone が ALERT_WEBHOOKS にありません' },
        { ...ops, destination: 'chat', status: 'pending', attempt_count: 0 },
      ],
    })
    expect(lines(result)).toEqual([
      'メール: 成功',
      expect.stringMatching(/^Webhook ops: 再送待ち（試行 3 回、次回 .*12:02:00.*）HTTP 503$/),
      'Webhook gone: 未送信送り先 gone が ALERT_WEBHOOKS にありません',
      'Webhook chat: 配送待ち（試行 0 回）',
    ])
    // まとめの結果と回数は重ねて出さない
    expect(within(result).queryByText('試行: 3回')).not.toBeInTheDocument()
  })

  it.each([
    ['まとめの理由の先頭に通知先の名前が付いても、期限切れは打ち切り、再送しない失敗は失敗', [
      { ...mail, status: 'failed', attempt_count: 0, deadline_exceeded: true, error_message: 'retry deadline exceeded: x' },
      { ...ops, status: 'failed', error_message: 'HTTP 400' },
    ], ['メール: 打ち切り（試行 0 回）retry deadline exceeded: x', 'Webhook ops: 失敗（試行 1 回）HTTP 400']],
    ['欄だけで決め、文では決めない', [
      { ...mail, status: 'failed', attempt_count: 9, error_message: 'retry deadline exceeded: x' },
      { ...ops, status: 'failed', deadline_exceeded: true, error_message: null },
    ], ['メール: 失敗（試行 9 回）retry deadline exceeded: x', 'Webhook ops: 打ち切り（試行 1 回）理由の記録がありません']],
  ])('%s', async (_name, deliveries, expected) => {
    const { result } = await showItem({
      channel: 'multiple', delivery_status: 'failed', success: false, deadline_exceeded: true, attempt_count: 9,
      error_message: 'email: retry deadline exceeded: x', deliveries,
    })
    expect(lines(result)).toEqual(expected)
  })

  it.each([
    [{ delivery_status: 'failed', attempt_count: 0, deadline_exceeded: true, error_message: 'smtp down' }, '打ち切り', 'smtp down'],
    [{ delivery_status: 'failed', attempt_count: 3, deadline_exceeded: false, error_message: 'retry deadline exceeded: x' }, '失敗', 'retry deadline exceeded: x'],
    [{ delivery_status: 'skipped', attempt_count: 0, error_message: 'ルールの通知先が空のため、送っていません' }, '未送信', 'ルールの通知先が空のため、送っていません'],
    // 理由が無くても、SMTP の未設定とは決めない
    [{ delivery_status: 'skipped', attempt_count: 0 }, '未送信', '理由の記録がありません'],
  ])('通知先がメール 1 つの行と、配送の無い行は、今までの形で出す: %j', async (item, label, title) => {
    const { result } = await showItem({ ...item, deliveries: item.delivery_status === 'failed' ? [{ ...mail, status: 'failed' }] : [] })
    expect(within(result).getByText(label)).toHaveAttribute('title', title)
    expect(within(result).getByText(`試行: ${item.attempt_count}回`)).toBeInTheDocument()
    expect(within(result).queryByRole('list')).not.toBeInTheDocument()
  })

  it('Webhook だけに送った行は、1 つでも送り先の名前を出す（メールで届いたと読ませない）', async () => {
    const { result, state } = await showItem({ channel: 'webhook', delivery_status: 'succeeded', success: true, deliveries: [ops] })
    expect(lines(result)).toEqual(['Webhook ops: 成功'])
    expect(state).toHaveTextContent(/^発火中$/)
  })

  it.each([
    ['resolved', '解消回復は未確認', '回復済み'],
    ['firing', '発火中まとめ先の変更', null],
  ])('webhook_only の %s は、普通の発火・回復と見分けられる', async (stateName, text, absent) => {
    const { result, state } = await showItem({
      state: stateName, notify_reason: 'webhook_only', channel: 'webhook', delivery_status: 'succeeded', deliveries: [ops],
    })
    expect(state).toHaveTextContent(new RegExp(`^${text}$`))
    expect(state.querySelector('.state-badge')).not.toHaveClass(stateName)
    if (absent) expect(state).not.toHaveTextContent(absent)
    expect(lines(result)).toEqual(['Webhook ops: 成功'])
    expect(result).toHaveTextContent('メールには送らず、Webhook だけに伝えます')
  })
})

describe('pagination', () => {
  it('requests one page at a time and moves with the bottom controls too', async () => {
    vi.mocked(apiGet).mockResolvedValue({ total: 120, items: [
      { ...base, id: 1, delivery_status: 'succeeded', success: true, attempt_count: 1 },
    ] })
    show()
    await waitFor(() => expect(apiGet).toHaveBeenCalledWith('/api/alerts/history?limit=50&offset=0', expect.any(AbortSignal)))
    // ページ切り替えは読み込み中から出ているので、件数が届くのを待つ
    const top = screen.getByRole('navigation', { name: 'ページ切り替え（上）' })
    expect(await within(top).findByText('全 120 件中 1–50 件を表示')).toBeInTheDocument()
    const bottom = screen.getByRole('navigation', { name: 'ページ切り替え（下）' })
    fireEvent.click(within(bottom).getByRole('button', { name: '次へ' }))
    await waitFor(() => expect(apiGet).toHaveBeenCalledWith('/api/alerts/history?limit=50&offset=50', expect.any(AbortSignal)))
    expect(within(top).getByText('全 120 件中 51–100 件を表示')).toBeInTheDocument()
  })

  it('goes back to the last page when the current page becomes empty', async () => {
    vi.mocked(apiGet).mockResolvedValue({ total: 60, items: [
      { ...base, id: 1, delivery_status: 'succeeded', success: true, attempt_count: 1 },
    ] })
    show()
    const top = screen.getByRole('navigation', { name: 'ページ切り替え（上）' })
    await within(top).findByText('全 60 件中 1–50 件を表示')
    fireEvent.click(within(top).getByRole('button', { name: '次へ' }))
    await waitFor(() => expect(apiGet).toHaveBeenCalledWith('/api/alerts/history?limit=50&offset=50', expect.any(AbortSignal)))
    vi.mocked(apiGet).mockResolvedValue({ total: 50, items: [] })
    fireEvent.click(screen.getByRole('button', { name: '再読み込み' }))
    await waitFor(() => expect(within(top).getByText('全 50 件中 1–50 件を表示')).toBeInTheDocument())
  })

  it('ignores a response for a page the user has already left', async () => {
    let resolveFirstPage: (value: unknown) => void = () => {}
    vi.mocked(apiGet).mockImplementation((path: string) => {
      if (path.endsWith('offset=0')) {
        return new Promise((resolve) => {
          resolveFirstPage = resolve
        })
      }
      return Promise.resolve({ total: 120, items: [
        { ...base, id: 2, context_key: 'page-2', delivery_status: 'succeeded', success: true, attempt_count: 1 },
      ] })
    })
    show()
    await waitFor(() => expect(apiGet).toHaveBeenCalledWith('/api/alerts/history?limit=50&offset=0', expect.any(AbortSignal)))
    // 最初の応答を待たずに次のページへ進むため、件数が分かっている状態を作る。
    resolveFirstPage({ total: 120, items: [
      { ...base, id: 1, context_key: 'page-1', delivery_status: 'succeeded', success: true, attempt_count: 1 },
    ] })
    expect(await screen.findByText('page-1')).toBeInTheDocument()
    vi.mocked(apiGet).mockImplementation((path: string) => {
      if (path.endsWith('offset=0')) {
        return new Promise((resolve) => {
          resolveFirstPage = resolve
        })
      }
      return Promise.resolve({ total: 120, items: [
        { ...base, id: 2, context_key: 'page-2', delivery_status: 'succeeded', success: true, attempt_count: 1 },
      ] })
    })
    // 1 ページ目の再取得（応答待ち）の間に 2 ページ目へ進む。
    fireEvent.click(screen.getByRole('button', { name: '再読み込み' }))
    const top = screen.getByRole('navigation', { name: 'ページ切り替え（上）' })
    fireEvent.click(within(top).getByRole('button', { name: '次へ' }))
    expect(await screen.findByText('page-2')).toBeInTheDocument()
    // 古い 1 ページ目の応答が後から届いても、2 ページ目の表示は変わらない。
    resolveFirstPage({ total: 120, items: [
      { ...base, id: 3, context_key: 'stale-page-1', delivery_status: 'succeeded', success: true, attempt_count: 1 },
    ] })
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(screen.queryByText('stale-page-1')).not.toBeInTheDocument()
    expect(screen.getByText('page-2')).toBeInTheDocument()
    expect(within(top).getByText('全 120 件中 51–100 件を表示')).toBeInTheDocument()
  })

  it('解消の処理中に別のページへ移ったら、処理後の再取得は今のページで行う', async () => {
    vi.mocked(apiGet).mockImplementation((path: string) =>
      Promise.resolve({ total: 120, items: [
        {
          ...base,
          id: path.endsWith('offset=0') ? 1 : 2,
          context_key: path.endsWith('offset=0') ? 'page-1' : 'page-2',
          rule_type: 'event_score',
          delivery_status: 'succeeded',
          success: true,
          attempt_count: 1,
          can_resolve: true,
        },
      ] }),
    )
    let finishResolve: () => void = () => {}
    vi.mocked(apiPost).mockImplementation(
      () =>
        new Promise((resolve) => {
          finishResolve = () => resolve(undefined)
        }),
    )
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    show()
    const row = (await screen.findByText('page-1')).closest('tr')!
    fireEvent.click(within(row).getByRole('button', { name: '解消' }))
    await answerConfirm('解消する', 'アラートの解消')
    const top = screen.getByRole('navigation', { name: 'ページ切り替え（上）' })
    fireEvent.click(within(top).getByRole('button', { name: '次へ' }))
    expect(await screen.findByText('page-2')).toBeInTheDocument()
    vi.mocked(apiGet).mockClear()
    finishResolve()
    await waitFor(() => expect(apiGet).toHaveBeenCalled())
    expect(vi.mocked(apiGet).mock.calls.every(([path]) => String(path).endsWith('offset=50'))).toBe(true)
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(screen.queryByText('page-1')).not.toBeInTheDocument()
    expect(screen.getByText('page-2')).toBeInTheDocument()
    confirm.mockRestore()
  })
})

describe('タイムラインで見る', () => {
  const VC = '11111111-1111-4111-8111-111111111111'

  it('metric の行は発生時刻の前後・vCenter・対象で、event_score の行は時刻だけのリンクになる', async () => {
    vi.mocked(apiGet).mockResolvedValue({ total: 2, items: [
      { ...base, id: 1, rule_name: 'CPU 高負荷', context_key: `${VC}:host-1`, delivery_status: 'succeeded', success: true,
        attempt_count: 1, notified_at: '2026-10-03T03:00:00Z', occurred_at: '2026-10-03T01:00:00Z',
        vcenter_id: VC, entity_name: 'esx01', entity_moid: 'host-1' },
      { ...base, id: 2, rule_name: 'スコア', rule_type: 'event_score', context_key: 'VmPoweredOffEvent',
        delivery_status: 'succeeded', success: true, attempt_count: 1,
        occurred_at: '2026-10-03T02:00:00Z', vcenter_id: null, entity_name: null },
    ] })
    show()
    const metric = await screen.findByRole('link', { name: /^CPU 高負荷・esx01（.*1:00:00.*）をタイムラインで見る$/ })
    const mp = new URLSearchParams(metric.getAttribute('href')!.split('?')[1])
    expect(mp.get('anchor')).toBe('2026-10-03T01:00:00.000Z')
    expect(mp.get('from')).toBe('2026-10-03T00:30:00.000Z')
    expect(mp.get('to')).toBe('2026-10-03T01:30:00.000Z')
    expect(mp.get('vcenter_id')).toBe(VC)
    expect(mp.get('entity')).toBe('esx01')
    expect(mp.get('entity_moid')).toBe('host-1')
    const es = screen.getAllByRole('link', { name: /スコア・VmPoweredOffEvent（.*）をタイムラインで見る/ })[0]
    const ep = new URLSearchParams(es.getAttribute('href')!.split('?')[1])
    expect(ep.get('anchor')).toBe('2026-10-03T02:00:00.000Z')
    expect(ep.has('vcenter_id')).toBe(false)
    expect(ep.has('entity')).toBe(false)
  })

  it('対象名を解決できない通知は vCenter と moid で開く', async () => {
    vi.mocked(apiGet).mockResolvedValue({ total: 1, items: [
      { ...base, id: 1, rule_name: 'CPU 高負荷', context_key: `${VC}:host-1`, delivery_status: 'succeeded',
        success: true, attempt_count: 1, occurred_at: '2026-10-03T01:00:00Z',
        vcenter_id: VC, entity_name: null, entity_moid: 'host-1' },
    ] })
    show()
    const link = await screen.findByRole('link', { name: /CPU 高負荷・.*host-1（.*）をタイムラインで見る/ })
    const params = new URLSearchParams(link.getAttribute('href')!.split('?')[1])
    expect(params.get('vcenter_id')).toBe(VC)
    expect(params.get('entity_moid')).toBe('host-1')
    expect(params.has('entity')).toBe(false)
  })

  it('occurred_at が無い（古いサーバ）ときは notified_at を起点にする', async () => {
    vi.mocked(apiGet).mockResolvedValue({ total: 1, items: [
      { ...base, id: 1, delivery_status: 'succeeded', success: true, attempt_count: 1 },
    ] })
    show()
    const link = await screen.findByRole('link', { name: /をタイムラインで見る/ })
    expect(new URLSearchParams(link.getAttribute('href')!.split('?')[1]).get('anchor')).toBe('2026-10-03T00:00:00.000Z')
  })
})


describe('対象の列', () => {
  const VC = '11111111-1111-4111-8111-111111111111'

  it('entity_name があれば名前を主に出し、context_key は補助として残す。無ければ context_key を出す', async () => {
    vi.mocked(apiGet).mockResolvedValue({ total: 3, items: [
      { ...base, id: 1, context_key: `${VC}:host-1`, entity_name: 'esx01', vcenter_id: VC,
        delivery_status: 'succeeded', success: true, attempt_count: 1 },
      { ...base, id: 2, rule_type: 'event_score', context_key: 'VmPoweredOffEvent', entity_name: null,
        delivery_status: 'succeeded', success: true, attempt_count: 1 },
      { ...base, id: 3, context_key: 'host-legacy', delivery_status: 'succeeded', success: true, attempt_count: 1 },
    ] })
    show()
    const rows = (await screen.findAllByRole('row')).slice(1)
    const cell = (r: HTMLElement) => r.querySelector('.col-context') as HTMLElement
    expect(within(cell(rows[0])).getByText('esx01')).toBeInTheDocument()
    expect(within(cell(rows[0])).getByText(`${VC}:host-1`)).toHaveClass('context-key-note')
    expect(cell(rows[1])).toHaveTextContent('VmPoweredOffEvent')
    expect(cell(rows[1]).querySelector('.context-key-note')).toBeNull()
    expect(cell(rows[2])).toHaveTextContent('host-legacy')
    expect(cell(rows[2]).querySelector('.context-key-note')).toBeNull()
  })
})

it('共通の対象の鍵の行は表示名を出し、context_key を補助に残し、vCenter と時刻だけで開く（Issue #573 の PR F）', async () => {
  const vcenter = '11111111-1111-4111-8111-111111111111'
  const key = `${vcenter}:@cluster/domain-c1:host-conn-flapping`
  vi.mocked(apiGet).mockResolvedValue({ total: 1, items: [{
    ...base, id: 1, rule_name: 'flap', rule_type: 'event_pattern', context_key: key,
    vcenter_id: vcenter, entity_name: null, entity_moid: null,
    scope_kind: 'cluster', scope_value: 'domain-c1', scope_name: 'クラスタ cl-01',
    occurred_at: '2026-10-03T01:00:00Z', delivery_status: 'succeeded', success: true, attempt_count: 1,
  }] })
  show()
  const rows = (await screen.findAllByRole('row')).slice(1)
  const cell = rows[0].querySelector('.col-context') as HTMLElement
  expect(within(cell).getByText('クラスタ cl-01')).toHaveClass('entity-name')
  expect(within(cell).getByText(key)).toHaveClass('context-key-note')
  const link = await screen.findByRole('link', { name: /flap・クラスタ cl-01.*をタイムラインで見る/ })
  const params = new URLSearchParams(link.getAttribute('href')!.split('?')[1])
  expect(params.get('vcenter_id')).toBe(vcenter)
  expect(params.has('entity')).toBe(false)
  expect(params.has('entity_moid')).toBe(false)
})

it('対象を列に持つ行は表記と条件を出し、UUID を含む鍵を画面に出さない（Issue #576 の PR B1b）', async () => {
  const vcenter = '11111111-1111-4111-8111-111111111111'
  const key = `${vcenter}:host-1:HostConnectionLostEvent`
  const target = {
    ...base, vcenter_id: vcenter, occurred_at: '2026-10-03T01:00:00Z', delivery_status: 'succeeded', success: true, attempt_count: 1,
  }
  vi.mocked(apiGet).mockResolvedValue({ total: 3, items: [
    { ...target, id: 1, rule_name: '切断', rule_type: 'event_score', context_key: key, entity_name: 'esx01', entity_moid: 'host-1',
      target_label: 'esx01（vc01）', condition: 'HostConnectionLostEvent', can_resolve: true },
    { ...target, id: 2, rule_name: '期限', rule_type: 'entity_state', context_key: `${vcenter}::vcenter_certificate`,
      entity_name: null, entity_moid: null, target_label: 'vc01 の証明書', condition: 'vcenter_certificate', stage: 'expired' },
    { ...target, id: 3, rule_name: '表記なし', rule_type: 'entity_state', context_key: `${vcenter}::license`,
      entity_name: null, entity_moid: null, condition: 'license' },
  ] })
  vi.mocked(apiPost).mockResolvedValue(undefined)
  const { container } = show()
  const cells = (await screen.findAllByRole('row')).slice(1).map((row) => row.querySelector('.col-context') as HTMLElement)
  expect(within(cells[0]).getByText('esx01（vc01）')).toHaveClass('entity-name')
  expect(within(cells[0]).getByText('HostConnectionLostEvent')).toHaveClass('context-key-note')
  expect(within(cells[1]).getByText('vc01 の証明書')).toHaveClass('entity-name')
  // 状態と期限の条件は、名前と段で出す（イベントスコアの条件は、イベントの種別のまま）
  expect(within(cells[1]).getByText('vCenter の証明書の期限（期限切れ）')).toHaveClass('context-key-note')
  expect(within(cells[2]).getByText('ライセンスの期限')).toHaveClass('context-key')
  expect(container.textContent).not.toContain(vcenter)
  const params = (name: RegExp) => new URLSearchParams(screen.getByRole('link', { name }).getAttribute('href')!.split('?')[1])
  // リンクは表記ではなく、対象の名前と moid で絞る
  const named = params(/^切断・esx01（vc01） \/ HostConnectionLostEvent.*をタイムラインで見る/)
  expect([named.get('entity'), named.get('entity_moid'), named.get('vcenter_id')]).toEqual(['esx01', 'host-1', vcenter])
  const nameless = params(/^期限・vc01 の証明書 \/ vCenter の証明書の期限（期限切れ）.*をタイムラインで見る/)
  expect([nameless.get('entity'), nameless.get('entity_moid'), nameless.get('vcenter_id')]).toEqual([null, null, vcenter])

  fireEvent.click(screen.getByRole('button', { name: '解消' }))
  const dialog = await screen.findByRole('alertdialog', { name: 'アラートの解消' })
  expect(dialog).toHaveTextContent('「切断」の対象「esx01（vc01） / HostConnectionLostEvent」を解消しますか？')
  fireEvent.click(within(dialog).getByRole('button', { name: '解消する' }))
  // サーバーには、今までどおり鍵を送る
  await waitFor(() => expect(apiPost).toHaveBeenCalledWith('/api/alerts/states/resolve', { rule_id: base.rule_id, context_key: key }))
})

it('障害パターンは vCenter と発生時刻で開き、対象のアラートを解消できる', async () => {
  const vcenter = '11111111-1111-4111-8111-111111111111'
  const key = `${vcenter}:domain-c1:ha-failover`
  vi.mocked(apiGet).mockResolvedValue({ total: 1, items: [{
    ...base, id: 1, rule_name: 'HA', rule_type: 'event_pattern', context_key: key,
    vcenter_id: vcenter, entity_name: 'Cluster', entity_moid: 'domain-c1',
    occurred_at: '2026-10-03T01:00:00Z', can_resolve: true,
  }] })
  vi.mocked(apiPost).mockResolvedValue(undefined)
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
  try {
    show()
    const link = await screen.findByRole('link', { name: /HA・Cluster.*をタイムラインで見る/ })
    const params = new URLSearchParams(link.getAttribute('href')!.split('?')[1])
    expect(params.get('anchor')).toBe('2026-10-03T01:00:00.000Z')
    expect(params.get('vcenter_id')).toBe(vcenter)
    expect(params.has('entity')).toBe(false)
    expect(params.has('entity_moid')).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: '解消' }))
    const dialog = await screen.findByRole('alertdialog', { name: 'アラートの解消' })
    expect(dialog).toHaveTextContent(`の障害パターンの対象「${key}」を解消しますか？`)
    expect(dialog).toHaveTextContent('回復通知を登録します。登録済みの発火通知は引き続き配送されます。')
    expect(apiPost).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: '解消する' }))
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith('/api/alerts/states/resolve', {
      rule_id: base.rule_id, context_key: key,
    }))
    expect(confirm).not.toHaveBeenCalled()
  } finally {
    confirm.mockRestore()
  }
})

it('通知から作るときに件名を下書きし、通知の発生時刻をそのまま送る', async () => {
  vi.mocked(apiGet).mockResolvedValue({ total: 1, items: [
    { ...base, id: 42, occurred_at: AT, entity_name: 'demo-esxi', delivery_status: 'succeeded', attempt_count: 1 },
  ] })
  vi.mocked(apiPost).mockResolvedValue({
    incident: INCIDENT_DETAIL, link_results: { events: [], alerts: [{ id: 42, result: 'added', link_id: 1 }], snapshots: [] },
  })
  show()
  fireEvent.click(await screen.findByRole('button', { name: 'インシデントを作る' }))
  const dialog = within(screen.getByRole('dialog', { name: 'インシデントを作る' }))
  expect(dialog.getByRole('textbox', { name: '件名' })).toHaveValue('CPU — demo-esxi')
  fireEvent.click(dialog.getByRole('button', { name: '作成' }))
  expect(await dialog.findByText('インシデントを作成しました。1 件を追加しました')).toBeVisible()
  expect(apiPost).toHaveBeenCalledWith('/api/incidents', { title: 'CPU — demo-esxi', alerts: [{ id: 42, occurred_at: AT }] })
})

it('共通の対象の鍵の通知から作るときは、件名に共通の対象の表記を使う（鍵をそのまま出さない）', async () => {
  vi.mocked(apiGet).mockResolvedValue({ total: 1, items: [{
    ...base, id: 43, occurred_at: AT, rule_type: 'event_pattern',
    context_key: '00000000-0000-4000-8000-000000000001:@cluster/domain-c1:pdl', entity_moid: null, entity_name: null,
    scope_kind: 'cluster', scope_value: 'domain-c1', scope_name: 'クラスタ cl-01',
    delivery_status: 'succeeded', attempt_count: 1,
  }] })
  show()
  fireEvent.click(await screen.findByRole('button', { name: 'インシデントを作る' }))
  const dialog = within(screen.getByRole('dialog', { name: 'インシデントを作る' }))
  expect(dialog.getByRole('textbox', { name: '件名' })).toHaveValue('CPU — クラスタ cl-01')
})


it('定期更新で送信元の行が消えても、ダイアログと送信結果が残る', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  try {
    vi.mocked(apiGet).mockResolvedValue({ total: 1, items: [
      { ...base, id: 42, occurred_at: AT, entity_name: 'demo-esxi', delivery_status: 'succeeded', attempt_count: 1 },
    ] })
    let finish: (value: unknown) => void = () => {}
    vi.mocked(apiPost).mockImplementation(() => new Promise((resolve) => { finish = resolve }))
    show()
    fireEvent.click(await screen.findByRole('button', { name: 'インシデントを作る' }))
    const dialog = screen.getByRole('dialog', { name: 'インシデントを作る' })
    expect(dialog.parentElement).toBe(document.body)
    fireEvent.click(within(dialog).getByRole('button', { name: '作成' }))
    vi.mocked(apiGet).mockResolvedValue({ total: 0, items: [] })
    await act(async () => { await vi.advanceTimersByTimeAsync(30_000) })
    expect(screen.getByText('通知履歴はありません。')).toBeInTheDocument()
    expect(screen.getByRole('dialog', { name: 'インシデントを作る' })).toBe(dialog)
    expect(within(dialog).getByRole('button', { name: 'キャンセル' })).toBeDisabled()
    await act(async () => { finish({
      incident: INCIDENT_DETAIL, link_results: { events: [], alerts: [{ id: 42, result: 'added', link_id: 1 }], snapshots: [] },
    }) })
    expect(within(dialog).getByText('インシデントを作成しました。1 件を追加しました')).toBeVisible()
    await act(async () => { await vi.advanceTimersByTimeAsync(30_000) })
    expect(within(dialog).getByRole('link', { name: 'インシデントを開く' })).toBeVisible()
  } finally {
    vi.useRealTimers()
  }
})


it('タブを離れたら送信中だけ操作を保ち、別タブにはダイアログを出さない', async () => {
  vi.mocked(apiGet).mockResolvedValue({ total: 1, items: [
    { ...base, id: 42, occurred_at: AT, entity_name: 'demo-esxi', delivery_status: 'succeeded', attempt_count: 1 },
  ] })
  let finish: (value: unknown) => void = () => {}
  vi.mocked(apiPost).mockImplementation(() => new Promise((resolve) => { finish = resolve }))
  const onError = vi.fn()
  const zone = { timeZone: 'UTC', setTimeZone: vi.fn() }
  const panel = (active: boolean) => (
    <TimeZoneContext.Provider value={zone}>
      <AlertHistoryPanel onError={onError} active={active} />
    </TimeZoneContext.Provider>
  )
  const { rerender } = render(panel(true))
  fireEvent.click(await screen.findByRole('button', { name: 'インシデントを作る' }))
  rerender(panel(false))
  expect(screen.queryByRole('dialog')).toBeNull()
  rerender(panel(true))
  expect(screen.queryByRole('dialog')).toBeNull()

  fireEvent.click(screen.getByRole('button', { name: 'インシデントを作る' }))
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '作成' }))
  rerender(panel(false))
  expect(screen.queryByRole('dialog')).toBeNull()
  await act(async () => { finish({
    incident: INCIDENT_DETAIL, link_results: { events: [], alerts: [{ id: 42, result: 'added', link_id: 1 }], snapshots: [] },
  }) })
  expect(screen.queryByRole('dialog')).toBeNull()
  rerender(panel(true))
  const link = await screen.findByRole('link', { name: 'インシデントを開く' })
  expect(link).toHaveClass('timeline-link')
  expect(link).toHaveAttribute('href', `#/incidents/${INCIDENT_DETAIL.id}`)
})

describe('一覧の状態', () => {
  const okRow = { ...base, id: 7, context_key: 'host-7', delivery_status: 'succeeded', success: true, attempt_count: 1 }
  function deferred<T>() {
    let resolve!: (value: T) => void
    let reject!: (reason: unknown) => void
    const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
    return { promise, resolve, reject }
  }
  const panel = (onError: (message: string | null) => void, active = true) => (
    <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>
      <AlertHistoryPanel onError={onError} active={active} />
    </TimeZoneContext.Provider>
  )
  const top = () => within(screen.getByRole('navigation', { name: 'ページ切り替え（上）' }))

  it('最初の応答が届くまでは「通知履歴はありません」を出さず、操作の行を残したまま読み込み中を示す', async () => {
    const first = deferred<unknown>()
    vi.mocked(apiGet).mockReturnValue(first.promise as never)
    const { container } = render(panel(vi.fn()))
    expect(screen.queryByText('通知履歴はありません。')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '再読み込み' })).toBeInTheDocument()
    expect(top().getByRole('status')).toHaveTextContent('読み込み中…')
    expect(container.querySelector('.list-state')).toHaveAttribute('aria-busy', 'true')
    await act(async () => first.resolve({ total: 0, items: [] }))
    expect(screen.getByText('通知履歴はありません。')).toBeInTheDocument()
    expect(top().getByRole('status')).toHaveTextContent('全 0 件')
  })

  it('取得の失敗は上の帯ではなく一覧の位置に出し、「再試行」で取り直す', async () => {
    const onError = vi.fn()
    vi.mocked(apiGet).mockRejectedValueOnce(new Error('history offline'))
    render(panel(onError))
    expect(await screen.findByRole('alert')).toHaveTextContent('通知履歴を取得できませんでした。history offline')
    expect(onError).not.toHaveBeenCalledWith(expect.stringContaining('history offline'))
    expect(top().getByRole('status')).toHaveTextContent('全 — 件')
    expect(screen.queryByText('通知履歴はありません。')).not.toBeInTheDocument()
    vi.mocked(apiGet).mockResolvedValue({ total: 1, items: [okRow] })
    fireEvent.click(screen.getByRole('button', { name: '再試行' }))
    expect(await screen.findByText('host-7')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('定期更新が失敗しても表示中の一覧を残し、取得した時刻を示す', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      vi.mocked(apiGet).mockResolvedValue({ total: 1, items: [okRow] })
      render(panel(vi.fn()))
      expect(await screen.findByText('host-7')).toBeInTheDocument()
      vi.mocked(apiGet).mockRejectedValue(new Error('history offline'))
      await act(async () => { await vi.advanceTimersByTimeAsync(30_000) })
      expect(screen.getByRole('alert')).toHaveTextContent(/history offline 表示中の一覧は .* に取得したものです。/)
      expect(screen.getByText('host-7')).toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it('削除の後は、進行中の定期更新に合流せずに取り直し、削除の前の一覧を出さない', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    try {
      vi.mocked(apiGet).mockResolvedValue({ total: 1, items: [okRow] })
      render(panel(vi.fn()))
      expect(await screen.findByText('host-7')).toBeInTheDocument()
      // 定期更新を始め、応答を待たせる（削除の前の一覧を持つ）
      const beforeDelete = deferred<unknown>()
      vi.mocked(apiGet).mockReturnValueOnce(beforeDelete.promise as never)
      await act(async () => { await vi.advanceTimersByTimeAsync(30_000) })
      const calls = vi.mocked(apiGet).mock.calls.length
      vi.mocked(apiDelete).mockResolvedValue(undefined)
      vi.mocked(apiGet).mockResolvedValue({ total: 0, items: [] })
      fireEvent.click(screen.getByRole('button', { name: '削除' }))
      await answerConfirm('削除する', '通知履歴の削除')
      await waitFor(() => expect(vi.mocked(apiGet).mock.calls.length).toBe(calls + 1))
      expect(await screen.findByText('通知履歴はありません。')).toBeInTheDocument()
      await act(async () => beforeDelete.resolve({ total: 1, items: [okRow] }))
      expect(screen.queryByText('host-7')).not.toBeInTheDocument()
    } finally {
      confirm.mockRestore()
      vi.useRealTimers()
    }
  })

  it('解消に失敗したら、理由をそのまま上の帯に出す（「Error:」を付けない）', async () => {
    const onError = vi.fn()
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    vi.mocked(apiGet).mockResolvedValue({ total: 1, items: [{ ...okRow, can_resolve: true }] })
    vi.mocked(apiPost).mockRejectedValue(new Error('resolve failed'))
    try {
      render(panel(onError))
      fireEvent.click(await screen.findByRole('button', { name: '解消' }))
      await answerConfirm('解消する', 'アラートの解消')
      await waitFor(() => expect(onError).toHaveBeenCalledWith('resolve failed'))
    } finally {
      confirm.mockRestore()
    }
  })

  it.each([
    ['キャンセル', false],
    ['タブを離れる', true],
  ])('削除と解消の確認で%sと、何も送らない', async (_label, leave) => {
    vi.mocked(apiGet).mockResolvedValue({ total: 1, items: [{ ...okRow, can_resolve: true }] })
    const view = render(panel(vi.fn()))
    await screen.findByText('host-7')
    fireEvent.click(screen.getByRole('checkbox', { name: '通知 host-7 を選択' }))
    for (const [button, title] of [['削除', '通知履歴の削除'], ['解消', 'アラートの解消'], ['選択した行を削除', '通知履歴の削除']] as const) {
      fireEvent.click(screen.getByRole('button', { name: button }))
      const dialog = await screen.findByRole('alertdialog', { name: title })
      if (leave) {
        view.rerender(panel(vi.fn(), false))
        await waitFor(() => expect(screen.queryByRole('alertdialog', { hidden: true })).not.toBeInTheDocument())
        view.rerender(panel(vi.fn(), true))
      } else {
        fireEvent.click(within(dialog).getByRole('button', { name: 'キャンセル' }))
      }
      await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    }
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(apiDelete).not.toHaveBeenCalled()
    expect(apiPost).not.toHaveBeenCalled()
  })

  it('今のページが範囲の外になったら、補正したページが届くまで空の一覧を出さない', async () => {
    vi.mocked(apiGet).mockResolvedValue({ total: 60, items: [okRow] })
    render(panel(vi.fn()))
    expect(await screen.findByText('host-7')).toBeInTheDocument()
    fireEvent.click(top().getByRole('button', { name: '次へ' }))
    await waitFor(() => expect(top().getByRole('status')).toHaveTextContent('全 60 件中 51–60 件を表示'))
    const corrected = deferred<unknown>()
    vi.mocked(apiGet).mockImplementation(((path: string) =>
      path.endsWith('offset=0') ? corrected.promise : Promise.resolve({ total: 50, items: [] })) as never)
    fireEvent.click(screen.getByRole('button', { name: '再読み込み' }))
    await waitFor(() => expect(apiGet).toHaveBeenCalledWith('/api/alerts/history?limit=50&offset=0', expect.any(AbortSignal)))
    expect(screen.queryByText('通知履歴はありません。')).not.toBeInTheDocument()
    expect(top().getByRole('status')).toHaveTextContent('読み込み中…')
    await act(async () => corrected.resolve({ total: 50, items: [{ ...okRow, context_key: 'page-1' }] }))
    expect(screen.getByText('page-1')).toBeInTheDocument()
    expect(top().getByRole('status')).toHaveTextContent('全 50 件中 1–50 件を表示')
  })

  it('別のページの取得に失敗して一覧を消したら、選択も消す（見えない行を一括削除しない）', async () => {
    vi.mocked(apiGet).mockResolvedValue({ total: 120, items: [okRow] })
    render(panel(vi.fn()))
    expect(await screen.findByText('host-7')).toBeInTheDocument()
    const nextPage = deferred<unknown>()
    vi.mocked(apiGet).mockReturnValue(nextPage.promise as never)
    fireEvent.click(top().getByRole('button', { name: '次へ' }))
    // 次のページを読み込む間も前のページの行は残り、選べる
    fireEvent.click(screen.getByRole('checkbox', { name: '通知 host-7 を選択' }))
    expect(screen.getByRole('button', { name: '選択した行を削除' })).toBeEnabled()
    await act(async () => nextPage.reject(new Error('history offline')))
    expect(screen.queryByText('host-7')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '選択した行を削除' })).toBeDisabled()
  })

  it('失敗したままタブを離れて戻ったら取り直す', async () => {
    const onError = vi.fn()
    vi.mocked(apiGet).mockRejectedValue(new Error('history offline'))
    const { rerender } = render(panel(onError))
    await screen.findByRole('alert')
    const calls = vi.mocked(apiGet).mock.calls.length
    rerender(panel(onError, false))
    vi.mocked(apiGet).mockResolvedValue({ total: 1, items: [okRow] })
    rerender(panel(onError, true))
    await waitFor(() => expect(vi.mocked(apiGet).mock.calls.length).toBe(calls + 1))
    expect(await screen.findByText('host-7')).toBeInTheDocument()
  })

  it('取得できていてもタブを離れて戻ったら、表示を残したまま取り直す（新しい発火を一覧に出し、件数を消すため）', async () => {
    const onError = vi.fn()
    vi.mocked(apiGet).mockResolvedValue({ total: 1, items: [okRow] })
    const { rerender } = render(panel(onError))
    expect(await screen.findByText('host-7')).toBeInTheDocument()
    const calls = vi.mocked(apiGet).mock.calls.length
    rerender(panel(onError, false))
    vi.mocked(apiGet).mockResolvedValue({ total: 1, items: [{ ...okRow, context_key: 'host-8' }] })
    rerender(panel(onError, true))
    await waitFor(() => expect(vi.mocked(apiGet).mock.calls.length).toBe(calls + 1))
    expect(await screen.findByText('host-8')).toBeInTheDocument()
  })

  it('件数の基準が分かったら、表示中だけ取り直す（開いたまま読み込み直したタブで件数を消すため）', async () => {
    const onError = vi.fn()
    vi.mocked(apiGet).mockResolvedValue({ total: 1, items: [okRow] })
    const { rerender } = render(panel(onError, false))
    await waitFor(() => expect(apiGet).toHaveBeenCalled())
    const hiddenCalls = vi.mocked(apiGet).mock.calls.length
    act(() => { window.dispatchEvent(new Event(NEW_ALERTS_KNOWN_EVENT)) })
    expect(vi.mocked(apiGet).mock.calls.length).toBe(hiddenCalls)
    rerender(panel(onError, true))
    expect(await screen.findByText('host-7')).toBeInTheDocument()
    const calls = vi.mocked(apiGet).mock.calls.length
    act(() => { window.dispatchEvent(new Event(NEW_ALERTS_KNOWN_EVENT)) })
    await waitFor(() => expect(vi.mocked(apiGet).mock.calls.length).toBe(calls + 1))
    expect(screen.getByText('host-7')).toBeInTheDocument()
  })
})

describe('発火時の材料（Issue #577 の PR F2b-2）', () => {
  const row = { ...base, id: 42, occurred_at: AT, entity_name: 'demo-esxi', delivery_status: 'succeeded', attempt_count: 1 }
  const evidenceRow = (extra: Record<string, unknown> = {}) => ({
    ...row, evidence_snapshot_id: SNAPSHOT_ID, evidence_status: 'complete', evidence_reason: null,
    evidence_saved: true, evidence_linkable: true, ...extra,
  })
  // 実際の応答と同じく、取り直すたびに新しい配列を返す
  const respond = (...items: unknown[]) => vi.mocked(apiGet).mockImplementation(async () => ({ total: items.length, items: [...items] }))
  const button = () => screen.findByRole('button', { name: /^発火時の材料/ })

  type Props = Partial<Parameters<typeof AlertHistoryPanel>[0]>
  const panel = (props: Props = {}, role: Role = 'admin') => (
    <AuthContext.Provider value={{
      me: { ...AUTH_DISABLED_ME, role }, hasRole: (minimum) => roleAtLeast(role, minimum), logout: vi.fn(), refresh: vi.fn(),
    }}>
      <TimeZoneContext.Provider value={UTC}>
        <AlertHistoryPanel onError={noop} onOpenEvidence={noop} {...props} />
      </TimeZoneContext.Provider>
    </AuthContext.Provider>
  )
  const noop = () => {}
  const UTC = { timeZone: 'UTC', setTimeZone: noop }

  it('viewer にも出し、スナップショットと通知の行の ID を渡して開く', async () => {
    respond(evidenceRow())
    const onOpenEvidence = vi.fn()
    render(panel({ onOpenEvidence }, 'viewer'))
    const open = await button()
    expect(open).toHaveTextContent('発火時の材料')
    expect(open).toHaveAccessibleName(/CPU・demo-esxi/)
    expect(open).not.toHaveAttribute('aria-describedby')
    fireEvent.click(open)
    expect(onOpenEvidence).toHaveBeenCalledExactlyOnceWith(SNAPSHOT_ID, 42)
    expect(screen.queryByRole('button', { name: 'インシデントに追加' })).toBeNull()
  })

  it.each([
    ['skipped', '上限: 全体で 50 件まで', '上限: 全体で 50 件まで'],
    ['failed', '期限切れ', '期限切れ'],
    ['pending', '接続できません', '前の試みの失敗: 接続できません（やり直しています）'],
    ['partial', '接続できません', '前の試みの失敗: 接続できません（やり直しています）'],
  ])('%s の行もいつでも押せ、理由は見える文字で出してボタンに結ぶ', async (status, reason, text) => {
    respond(evidenceRow({ evidence_status: status, evidence_reason: reason, evidence_saved: false, evidence_linkable: false }))
    render(panel())
    const open = await button()
    expect(open).toBeEnabled()
    expect(screen.getByText(text)).toBeVisible()
    expect(open).toHaveAccessibleDescription(text)
    expect(open).not.toHaveAttribute('title')
  })

  it.each([
    ['材料の行が無い', { evidence_snapshot_id: null, evidence_status: null, evidence_reason: null, evidence_saved: false, evidence_linkable: false }],
    ['欄を返さない古いサーバー', {}],
  ])('%s 通知には何も足さず、紐付けの結果にも材料の文を出さない', async (_name, extra) => {
    respond({ ...row, ...extra })
    vi.mocked(apiPost).mockResolvedValue({
      incident: INCIDENT_DETAIL, link_results: { events: [], alerts: [{ id: 42, result: 'added', link_id: 1 }], snapshots: [] },
    })
    render(panel())
    fireEvent.click(await screen.findByRole('button', { name: 'インシデントを作る' }))
    expect(screen.queryByText(/材料/)).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '作成' }))
    expect(await screen.findByText('インシデントを作成しました。1 件を追加しました')).toBeVisible()
    expect(apiPost).toHaveBeenCalledWith('/api/incidents', { title: 'CPU — demo-esxi', alerts: [{ id: 42, occurred_at: AT }] })
  })

  it.each([
    [true, { snapshot_ids: [SNAPSHOT_ID] }, [{ id: SNAPSHOT_ID, result: 'added', link_id: 2 }], '発火時の材料: 追加しました'],
    [false, {}, [], '発火時の材料は紐付けませんでした'],
  ])('evidence_linkable が %s の行のインシデントの作成', async (linkable, sent, snapshots, text) => {
    // 状態からは紐付けられそうでも、サーバーの evidence_linkable だけで決める
    respond(evidenceRow({ evidence_status: linkable ? 'failed' : 'complete', evidence_linkable: linkable }))
    vi.mocked(apiPost).mockResolvedValue({
      incident: INCIDENT_DETAIL, link_results: { events: [], alerts: [{ id: 42, result: 'added', link_id: 1 }], snapshots },
    })
    render(panel())
    fireEvent.click(await screen.findByRole('button', { name: 'インシデントを作る' }))
    const dialog = within(screen.getByRole('dialog', { name: 'インシデントを作る' }))
    fireEvent.click(dialog.getByRole('button', { name: '作成' }))
    expect(await dialog.findByRole('status')).toHaveTextContent(`インシデントを作成しました。通知: 1 件を追加しました。${text}`)
    expect(apiPost).toHaveBeenCalledWith('/api/incidents', { title: 'CPU — demo-esxi', alerts: [{ id: 42, occurred_at: AT }], ...sent })
  })

  it('「インシデントに追加」は通知と材料の 2 本を送り、材料だけ失敗しても、同じ行からもう一度追加すると材料が付く', async () => {
    vi.mocked(apiGet).mockImplementation(async (url) => (
      url.startsWith('/api/incidents') ? INCIDENT_LIST : { total: 1, items: [evidenceRow()] }
    ))
    let attempt = 0
    vi.mocked(apiPost).mockImplementation(async (url) => {
      if (url.endsWith('/alerts')) return { added: 1, results: [{ id: 42, result: attempt === 0 ? 'added' : 'already_linked', link_id: 1 }] }
      attempt += 1
      if (attempt === 1) throw new Error('混み合っています')
      return { added: 1, results: [{ id: SNAPSHOT_ID, result: 'added', link_id: 2 }] }
    })
    render(panel())
    const add = async () => {
      fireEvent.click(await screen.findByRole('button', { name: 'インシデントに追加' }))
      const dialog = within(screen.getByRole('dialog', { name: 'インシデントに追加' }))
      await dialog.findByRole('option', { name: INCIDENT_TITLE })
      fireEvent.change(dialog.getByRole('combobox', { name: '未解決のインシデント' }), { target: { value: INCIDENT_ID } })
      fireEvent.click(dialog.getByRole('button', { name: '追加' }))
      return { dialog, status: await dialog.findByRole('status') }
    }
    const first = await add()
    expect(first.status).toHaveTextContent('通知: 1 件を追加しました。発火時の材料: 送信に失敗しました。混み合っています')
    const sent = [
      [`/api/incidents/${INCIDENT_ID}/alerts`, { items: [{ id: 42, occurred_at: AT }] }],
      [`/api/incidents/${INCIDENT_ID}/snapshots`, { snapshot_ids: [SNAPSHOT_ID] }],
    ]
    expect(vi.mocked(apiPost).mock.calls).toEqual(sent)
    const element = screen.getByRole<HTMLDialogElement>('dialog', { name: 'インシデントに追加' })
    element.close()
    fireEvent(element, new Event('close'))
    expect(screen.queryByRole('dialog')).toBeNull()
    const second = await add()
    expect(second.status).toHaveTextContent('通知: 1 件はすでに紐付いています。発火時の材料: 追加しました')
    expect(vi.mocked(apiPost).mock.calls).toEqual([...sent, ...sent])
  })

  describe('区画から戻る', () => {
    /** 一覧を読み終えてタブを離れ、材料の区画から戻る。 */
    const comeBack = async (whileAway?: () => void) => {
      const onEvidenceReturned = vi.fn()
      const view = render(panel({ onEvidenceReturned }))
      await screen.findAllByText('demo-esxi')
      view.rerender(panel({ active: false, onEvidenceReturned }))
      whileAway?.()
      await act(async () => { view.rerender(panel({ active: true, evidenceReturn: 42, onEvidenceReturned })) })
      expect(onEvidenceReturned).toHaveBeenCalledOnce()
      return { rerender: () => act(async () => { view.rerender(panel({ onEvidenceReturned })) }) }
    }

    it('その行のボタンへフォーカスを移し、後の取り直しで奪い直さない', async () => {
      respond(evidenceRow({ id: 41 }), evidenceRow())
      const { rerender } = await comeBack()
      const buttons = await screen.findAllByRole('button', { name: /^発火時の材料/ })
      expect(buttons[1]).toHaveFocus()
      const refresh = screen.getByRole('button', { name: '再読み込み' })
      act(() => refresh.focus())
      await rerender()
      await act(async () => { fireEvent.click(refresh) })
      expect(refresh).toHaveFocus()
    })

    it('戻った直後の取り直しで行が消えたら、一覧の表へ移す', async () => {
      respond(evidenceRow({ id: 41 }), evidenceRow())
      await comeBack(() => respond(evidenceRow({ id: 41 })))
      await waitFor(() => expect(screen.getAllByRole('button', { name: /^発火時の材料/ })).toHaveLength(1))
      expect(screen.getByRole('table', { name: '通知履歴' })).toHaveFocus()
    })

    it('戻った後に利用者がほかへ移っていたら、取り直しで行が消えてもフォーカスを奪わない', async () => {
      respond(evidenceRow({ id: 41 }), evidenceRow())
      let finish: (value: unknown) => void = () => {}
      await comeBack(() => vi.mocked(apiGet).mockImplementation(() => new Promise((resolve) => { finish = resolve })))
      const refresh = screen.getByRole('button', { name: '再読み込み' })
      act(() => refresh.focus())
      await act(async () => { finish({ total: 1, items: [evidenceRow({ id: 41 })] }) })
      expect(screen.getAllByRole('button', { name: /^発火時の材料/ })).toHaveLength(1)
      expect(refresh).toHaveFocus()
    })

    it('戻った直後の取り直しが済んだら、後の更新で行が消えても一覧へフォーカスを移さない', async () => {
      respond(evidenceRow({ id: 41 }), evidenceRow())
      await comeBack()
      act(() => (document.activeElement as HTMLElement).blur())
      respond(evidenceRow({ id: 41 }))
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: '再読み込み' })) })
      expect(screen.getAllByRole('button', { name: /^発火時の材料/ })).toHaveLength(1)
      expect(document.body).toHaveFocus()
    })

    it('戻った直後の取り直しで収集が終わり、理由が消えても、フォーカスはボタンに残る', async () => {
      respond(evidenceRow({ evidence_status: 'partial', evidence_reason: '接続できません' }))
      await comeBack(() => respond(evidenceRow()))
      await waitFor(() => expect(screen.queryByText(/前の試みの失敗/)).toBeNull())
      expect(await button()).toHaveFocus()
    })

    it('戻ったときに行がもう無ければ一覧の表へ移す', async () => {
      respond(evidenceRow({ id: 41 }))
      await comeBack()
      expect(screen.getByRole('table', { name: '通知履歴' })).toHaveFocus()
    })

    it('行が無く表へ移した後の取り直しで一覧が空になっても、一覧の容器へ移す', async () => {
      respond(evidenceRow({ id: 41 }))
      await comeBack(() => respond())
      const empty = await screen.findByText('通知履歴はありません。')
      expect(empty.parentElement).toHaveFocus()
    })

    it('一覧が空になって表も無ければ、一覧の容器へ移す', async () => {
      respond(evidenceRow())
      await comeBack(() => respond())
      const empty = await screen.findByText('通知履歴はありません。')
      expect(empty.parentElement).toHaveFocus()
    })
  })
})

it('知らせなかった行は、理由を見える文字で出し、SMTP 未設定とは書かない（Issue #576 の PR B2a）', async () => {
  const skipped = { ...base, delivery_status: 'skipped', channel: 'none', attempt_count: 0 }
  vi.mocked(apiGet).mockResolvedValue({ total: 6, items: [
    { ...skipped, id: 1, notify_reason: 'rate_limit' },
    { ...skipped, id: 2, notify_reason: 'cooldown' },
    { ...skipped, id: 3, notify_reason: 'not_opened' },
    { ...skipped, id: 4, notify_reason: 'webhook_only' },
    { ...skipped, id: 5, notify_reason: 'constructor' },
    { ...skipped, id: 6 },
  ] })
  show()
  const cells = (await screen.findAllByRole('row')).slice(1).map((row) => row.querySelector('.col-status') as HTMLElement)
  expect(cells.map((cell) => cell.querySelector('.delivery-reason')?.textContent)).toEqual([
    '通知の上限のため送っていません',
    '再通知の間隔の中のため送っていません',
    '発火を知らせていないため送っていません',
    'メールには送らず、Webhook だけに伝えます',
    '理由: constructor',
    undefined,
  ])
  expect(cells.map((cell) => within(cell).getByText('未送信').getAttribute('title'))).toEqual([
    null, null, null, null, null, '理由の記録がありません',
  ])
})

it('発火を知らせていない行の解消では、回復通知を送らないと書く（Issue #576 の PR B2b）', async () => {
  vi.mocked(apiGet).mockResolvedValue({ total: 1, items: [
    { ...base, id: 1, rule_type: 'event_score', delivery_status: 'skipped', notify_reason: 'rate_limit', can_resolve: true, resolves_silently: true },
  ] })
  show()
  fireEvent.click(await screen.findByRole('button', { name: '解消' }))
  const dialog = await screen.findByRole('alertdialog', { name: 'アラートの解消' })
  expect(dialog).toHaveTextContent('今回の発火を知らせていないため、回復通知は送りません。通知履歴には残ります。')
  expect(dialog).not.toHaveTextContent('回復通知を登録します')
})
