import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { SummaryPanel } from './SummaryPanel'
import { TimeZoneContext } from '../../datetime/timeZoneContext'
import { apiGet } from '../../api'
import { AuthContext, type AuthContextValue } from '../../auth/authContext'

vi.mock('../../api', () => ({ apiGet: vi.fn(), apiPost: vi.fn(), apiPut: vi.fn(), apiDelete: vi.fn() }))
vi.mock('../../preferences/useAutoRefreshPreferences', () => ({
  useAutoRefreshPreferences: () => ({ autoRefreshEnabled: false, autoRefreshIntervalMinutes: 1 }),
}))
vi.mock('../../preferences/useSummaryTopNotableMinScore', () => ({
  useSummaryTopNotableMinScore: () => ({ topNotableMinScore: 40, setTopNotableMinScore: vi.fn() }),
}))

const VC = '11111111-1111-4111-8111-111111111111'
const VC2 = '22222222-2222-4222-8222-222222222222'
const VC3 = '33333333-3333-4333-8333-333333333333'
const VC4 = '44444444-4444-4444-8444-444444444444'

const summary = {
  vcenter_count: 1,
  events_last_24h: 2,
  notable_events_last_24h: 1,
  top_notable_events: [
    {
      id: 1, vcenter_id: VC, occurred_at: '2026-10-03T01:00:00Z', event_type: 'HostConnectionLostEvent',
      message: 'ホストが切断', severity: 'warning', notable_score: 50, entity_name: 'esx01', entity_moid: 'host-10', entity_type: 'HostSystem', user_comment: null,
    },
    {
      id: 2, vcenter_id: VC2, occurred_at: '2026-10-03T02:00:00Z', event_type: 'VmPoweredOffEvent',
      message: 'VM 停止', severity: 'info', notable_score: 45, entity_name: null, entity_moid: 'vm-20', user_comment: null,
    },
  ],
  top_event_types_24h: [],
  high_cpu_hosts: [
    { vcenter_id: VC3, vcenter_label: 'vc-3', entity_name: 'esxi-cpu', entity_moid: 'host-1', value: 91.2, sampled_at: '2026-10-03T03:00:00Z' },
  ],
  high_mem_hosts: [
    { vcenter_id: VC4, vcenter_label: 'vc-4', entity_name: 'esxi-mem', entity_moid: 'host-2', value: 88.4, sampled_at: '2026-10-03T03:05:00Z' },
  ],
}

function show(onError: (e: string | null) => void = vi.fn()) {
  return render(
    <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>
      <SummaryPanel onError={onError} />
    </TimeZoneContext.Provider>,
  )
}

function linkParams(link: HTMLElement) {
  return new URLSearchParams(link.getAttribute('href')!.split('?')[1])
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(apiGet).mockResolvedValue(summary)
})

describe('タイムラインで見る', () => {
  it('要注意イベントの行に、発生時刻・vCenter・対象で開くリンクを置く', async () => {
    show()
    const link = await screen.findByRole('link', { name: /^esx01（.*1:00:00.*）をタイムラインで見る$/ })
    const p = linkParams(link)
    expect(p.get('anchor')).toBe('2026-10-03T01:00:00.000Z')
    expect(p.get('from')).toBe('2026-10-03T00:30:00.000Z')
    expect(p.get('to')).toBe('2026-10-03T01:30:00.000Z')
    expect(p.get('vcenter_id')).toBe(VC)
    expect(p.get('entity')).toBe('esx01')
    expect(p.get('entity_moid')).toBe('host-10')
  })

  it('名前が無い要注意イベントは vCenter と moid を渡し、リンクの名前には event_type を使う', async () => {
    show()
    const link = await screen.findByRole('link', { name: /^VmPoweredOffEvent（.*2:00:00.*）をタイムラインで見る$/ })
    const p = linkParams(link)
    expect(p.get('anchor')).toBe('2026-10-03T02:00:00.000Z')
    expect(p.get('vcenter_id')).toBe(VC2)
    expect(p.get('entity_moid')).toBe('vm-20')
    expect(p.has('entity')).toBe(false)
  })

  it('高 CPU と高メモリの行は、それぞれの行の時刻・vCenter・ホスト名を持ち、aria-label で表を区別できる', async () => {
    show()
    const cpu = await screen.findByRole('link', { name: /^esxi-cpu・CPU（.*3:00:00.*）をタイムラインで見る$/ })
    const cp = linkParams(cpu)
    expect(cp.get('anchor')).toBe('2026-10-03T03:00:00.000Z')
    expect(cp.get('from')).toBe('2026-10-03T02:30:00.000Z')
    expect(cp.get('to')).toBe('2026-10-03T03:30:00.000Z')
    expect(cp.get('vcenter_id')).toBe(VC3)
    expect(cp.get('entity')).toBe('esxi-cpu')
    expect(cp.get('entity_moid')).toBe('host-1')

    const mem = screen.getAllByRole('link', { name: /^esxi-mem・メモリ（.*3:05:00.*）をタイムラインで見る$/ })
    expect(mem).toHaveLength(1)
    const mp = linkParams(mem[0])
    expect(mp.get('anchor')).toBe('2026-10-03T03:05:00.000Z')
    expect(mp.get('from')).toBe('2026-10-03T02:35:00.000Z')
    expect(mp.get('to')).toBe('2026-10-03T03:35:00.000Z')
    expect(mp.get('vcenter_id')).toBe(VC4)
    expect(mp.get('entity')).toBe('esxi-mem')
    expect(mp.get('entity_moid')).toBe('host-2')
  })

  it('3 つの表は横スクロールの入れ物に入っている', async () => {
    show()
    await screen.findByText('ホストが切断')
    const tables = document.querySelectorAll('table')
    const withLinks = [...tables].filter((t) => t.querySelector('a.timeline-link'))
    expect(withLinks).toHaveLength(3)
    for (const t of withLinks) expect(t.parentElement).toHaveClass('table-scroll')
  })

  it('リンクは行の末尾の操作の列に入る', async () => {
    show()
    const row = (await screen.findByText('ホストが切断')).closest('tr')!
    expect(within(row).getByRole('link', { name: /をタイムラインで見る$/ })).toBeInTheDocument()
  })
})

describe('要注意イベントの対象の列（Issue #543）', () => {
  function withVcenters(vcenters: unknown) {
    vi.mocked(apiGet).mockImplementation(async (path: string) => {
      if (path.startsWith('/api/vcenters')) {
        if (vcenters instanceof Error) throw vcenters
        return vcenters
      }
      return summary
    })
  }

  function notableTable() {
    return screen.getByText('ホストが切断').closest('table')!
  }

  it('見出しに「対象」があり、対象名と「—」を出す', async () => {
    withVcenters([{ id: VC, name: 'vc-tokyo' }])
    show()
    await screen.findByText('ホストが切断')
    const headers = within(notableTable()).getAllByRole('columnheader').map((h) => h.textContent)
    expect(headers).toEqual(['時刻', '種別', 'ガイド', '対象', 'スコア', 'メッセージ', '運用メモ', '操作'])
    const index = headers.indexOf('対象')
    const named = screen.getByText('ホストが切断').closest('tr')!
    expect(within(named).getAllByRole('cell')[index]).toHaveTextContent(/^esx01$/)
    const unnamed = screen.getByText('VM 停止').closest('tr')!
    expect(within(unnamed).getAllByRole('cell')[index]).toHaveTextContent(/^—$/)
    expect(document.querySelector('.event-entity-cell__vcenter')).toBeNull()
  })

  it('対象名から、その対象の詳細画面を開く。タイムラインは行の操作の列から開く（Issue #553 の PR H）', async () => {
    withVcenters([{ id: VC, name: 'vc-tokyo' }])
    show()
    const link = await screen.findByRole('link', { name: 'esx01 の詳細を開く' })
    expect(link.getAttribute('href')).toBe(`#/entity/${VC}/host-10`)
    const row = link.closest('tr')!
    expect(within(row).getAllByRole('link', { name: /をタイムラインで見る$/ })).toHaveLength(1)
  })

  it('vCenter が 2 台以上のときは、対象の下に vCenter 名を添える', async () => {
    withVcenters([{ id: VC, name: 'vc-tokyo' }, { id: VC2, name: 'vc-osaka' }])
    show()
    const named = (await screen.findByText('ホストが切断')).closest('tr')!
    expect(await within(named).findByText('vc-tokyo', { selector: '.event-entity-cell__vcenter' })).toBeInTheDocument()
    const unnamed = screen.getByText('VM 停止').closest('tr')!
    expect(within(unnamed).getByText('vc-osaka', { selector: '.event-entity-cell__vcenter' })).toBeInTheDocument()
  })

  it('vCenter の一覧を取れなくても、概要は出して vCenter 名だけを省く', async () => {
    const onError = vi.fn()
    withVcenters(new Error('boom'))
    render(
      <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>
        <SummaryPanel onError={onError} />
      </TimeZoneContext.Provider>,
    )
    expect(await screen.findByRole('link', { name: 'esx01 の詳細を開く' })).toBeInTheDocument()
    await waitFor(() => expect(vi.mocked(apiGet).mock.calls.some(([p]) => p.startsWith('/api/vcenters'))).toBe(true))
    expect(document.querySelector('.event-entity-cell__vcenter')).toBeNull()
    expect(onError).not.toHaveBeenCalledWith(expect.stringContaining('boom'))
  })

  it('種別は点の後で折り返せるようにする（対象の列に幅を回す）', async () => {
    withVcenters([{ id: VC, name: 'vc-tokyo' }])
    show()
    await screen.findByText('ホストが切断')
    const cell = notableTable().querySelector('td.summary-notable-type-cell')!
    expect(cell.textContent).toBe('HostConnectionLostEvent')
    expect(within(notableTable()).getByText('VmPoweredOffEvent')).toHaveClass('summary-notable-type-cell')
  })

  it('vCenter の一覧はタブに戻ったときに取り直し、前の要求の遅れた応答で上書きしない', async () => {
    let resolveFirst!: (value: unknown) => void
    let vcenterCalls = 0
    vi.mocked(apiGet).mockImplementation(async (path: string) => {
      if (path.startsWith('/api/vcenters')) {
        vcenterCalls += 1
        if (vcenterCalls === 1) return new Promise((resolve) => { resolveFirst = resolve })
        return [{ id: VC, name: 'vc-new' }, { id: VC2, name: 'vc-osaka' }]
      }
      return summary
    })
    const tree = (active: boolean) => (
      <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>
        <SummaryPanel onError={vi.fn()} active={active} />
      </TimeZoneContext.Provider>
    )
    const { rerender } = render(tree(true))
    await screen.findByText('ホストが切断')
    expect(vcenterCalls).toBe(1)
    rerender(tree(false))
    rerender(tree(true))
    expect(await screen.findByText('vc-new', { selector: '.event-entity-cell__vcenter' })).toBeInTheDocument()
    expect(vcenterCalls).toBe(2)
    await act(async () => { resolveFirst([{ id: VC, name: 'vc-old' }, { id: VC2, name: 'vc-osaka' }]) })
    expect(screen.queryByText('vc-old')).not.toBeInTheDocument()
    expect(screen.getByText('vc-new', { selector: '.event-entity-cell__vcenter' })).toBeInTheDocument()
  })
})

describe('vCenter が 0 台のときの案内', () => {
  function showAs(isAdmin: boolean) {
    const auth = { me: { username: 'u' }, hasRole: (role: string) => isAdmin || role !== 'admin', logout: vi.fn(), refresh: vi.fn() } as unknown as AuthContextValue
    return render(
      <AuthContext.Provider value={auth}>
        <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>
          <SummaryPanel onError={vi.fn()} />
        </TimeZoneContext.Provider>
      </AuthContext.Provider>,
    )
  }

  it('admin には、設定 › vCenter を開くリンクを出す', async () => {
    vi.mocked(apiGet).mockResolvedValue({ ...summary, vcenter_count: 0 })
    showAs(true)
    const guide = await screen.findByRole('region', { name: 'vCenter が登録されていません' })
    expect(within(guide).getByRole('link', { name: '設定 › vCenter を開く' })).toHaveAttribute('href', '#/settings/vcenters')
  })

  it('admin 以外には、管理者に登録を依頼するよう案内し、リンクは出さない', async () => {
    vi.mocked(apiGet).mockResolvedValue({ ...summary, vcenter_count: 0 })
    showAs(false)
    const guide = await screen.findByRole('region', { name: 'vCenter が登録されていません' })
    expect(guide).toHaveTextContent('管理者に登録を依頼してください。')
    expect(within(guide).queryByRole('link')).toBeNull()
  })

  it('ほかのタブで登録してから戻ると読み直し、案内を消す', async () => {
    vi.mocked(apiGet).mockResolvedValue({ ...summary, vcenter_count: 0 })
    const auth = { me: { username: 'u' }, hasRole: () => true, logout: vi.fn(), refresh: vi.fn() } as unknown as AuthContextValue
    // App と同じく同じ関数を渡し続ける（毎回作ると load が作り直され、初回の読み込みが走り直してしまう）
    const onError = vi.fn()
    const timeZone = { timeZone: 'UTC', setTimeZone: vi.fn() }
    const tree = (active: boolean) => (
      <AuthContext.Provider value={auth}>
        <TimeZoneContext.Provider value={timeZone}>
          <SummaryPanel onError={onError} active={active} />
        </TimeZoneContext.Provider>
      </AuthContext.Provider>
    )
    const { rerender } = render(tree(true))
    await screen.findByRole('region', { name: 'vCenter が登録されていません' })
    rerender(tree(false))
    vi.mocked(apiGet).mockResolvedValue({ ...summary, vcenter_count: 1 })
    rerender(tree(true))
    await waitFor(() => expect(screen.queryByRole('region', { name: 'vCenter が登録されていません' })).toBeNull())
  })

  it('1 台以上あれば出さない', async () => {
    showAs(true)
    await screen.findByText('登録 vCenter')
    expect(screen.queryByRole('region', { name: 'vCenter が登録されていません' })).toBeNull()
  })
})

describe('対処が必要なもの（Issue #542）', () => {
  const empty = {
    firing: { total: 0, enabled_rule_count: 1, items: [] },
    alarms: { vcenters: [], items: [], next_cursor: null },
    patterns: { total: 0, pattern_count: 8, omitted_patterns: [], evaluated_at: '2026-12-08T00:00:00Z', items: [] },
    incidents: { total: 0, items: [] },
    disabled: (counts: Record<string, number>) => ({ status: 'disabled', vcenters: [], ...counts }),
  }

  function byPath(summaryResponse: unknown, firingResponse: unknown = empty.firing) {
    vi.mocked(apiGet).mockImplementation(async (path: string) => {
      if (path.startsWith('/api/dashboard/summary')) {
        if (summaryResponse instanceof Error) throw summaryResponse
        return summaryResponse
      }
      if (path.startsWith('/api/dashboard/firing-alerts')) {
        if (firingResponse instanceof Error) throw firingResponse
        return firingResponse
      }
      if (path.startsWith('/api/alarms/active')) return empty.alarms
      if (path.startsWith('/api/dashboard/detected-patterns')) return empty.patterns
      if (path.startsWith('/api/incidents')) return empty.incidents
      if (path.startsWith('/api/alarms/summary')) return empty.disabled({ red_count: 0, yellow_count: 0 })
      if (path.startsWith('/api/tasks/running/summary')) return empty.disabled({ running_count: 0, queued_count: 0, long_count: 0 })
      if (path.startsWith('/api/vcenters')) return []
      throw new Error(`unexpected ${path}`)
    })
  }

  it('概要の先頭に置き、その下に統計と要注意イベントの表を続ける', async () => {
    byPath(summary)
    show()
    const section = await screen.findByRole('region', { name: '対処が必要なもの' })
    const stats = await screen.findByText('登録 vCenter')
    const notable = screen.getByText('要注意イベント（上位）')
    expect(section.compareDocumentPosition(stats) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(stats.compareDocumentPosition(notable) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('アラームとタスクの収集が無効なら、表を出さず 1 行ずつの案内にし、要注意イベントの表の後に置く', async () => {
    byPath(summary)
    show()
    const alarms = await screen.findByText('現在のアラーム: 収集は無効です（サーバーの設定）。')
    const tasks = await screen.findByText('実行中のタスク: 収集は無効です（サーバーの設定）。')
    expect(screen.queryByRole('heading', { name: '現在のアラーム' })).toBeNull()
    expect(screen.queryByRole('heading', { name: '実行中のタスク' })).toBeNull()
    const notableTable = screen.getByText('ホストが切断').closest('table')!
    expect(notableTable.compareDocumentPosition(alarms) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(alarms.compareDocumentPosition(tasks) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('概要の本体を読めなくても、対処が必要なものは出す', async () => {
    byPath(new Error('summary down'))
    show()
    expect(await screen.findByText('概要を読み込めませんでした。上部のメッセージを確認してください。')).toBeInTheDocument()
    expect(await screen.findByText('確かめた範囲で、対処が必要なものはありません（アラームは確かめていません）。')).toBeInTheDocument()
  })

  it('概要の本体も区画も失敗したら、失敗は上の帯（onError）だけで知らせ、区画には理由と再試行だけを出す', async () => {
    byPath(new Error('down'), new Error('down'))
    const onError = vi.fn()
    show(onError)
    const box = await screen.findByRole('region', { name: '発火中のアラート' })
    expect(await within(box).findByText('発火中のアラートを取得できませんでした。down')).toBeInTheDocument()
    expect(within(box).getByRole('button', { name: '発火中のアラートを再試行' })).toBeInTheDocument()
    expect(onError).toHaveBeenLastCalledWith('down')
    expect(screen.queryAllByRole('alert')).toHaveLength(0)
  })

  it('本体も区画も失敗している間に自動更新が走っても、区画の失敗を alert にしない（帯は結果が出てから変える）', async () => {
    let releaseSummary: () => void = () => undefined
    let summaryCalls = 0
    vi.mocked(apiGet).mockImplementation(async (path: string) => {
      if (path.startsWith('/api/dashboard/summary')) {
        summaryCalls += 1
        if (summaryCalls === 1) throw new Error('down')
        await new Promise<void>((resolve) => { releaseSummary = resolve })
        throw new Error('down')
      }
      if (path.startsWith('/api/dashboard/firing-alerts')) throw new Error('down')
      if (path.startsWith('/api/alarms/active')) return empty.alarms
      if (path.startsWith('/api/dashboard/detected-patterns')) return empty.patterns
      if (path.startsWith('/api/incidents')) return empty.incidents
      if (path.startsWith('/api/alarms/summary')) return empty.disabled({ red_count: 0, yellow_count: 0 })
      if (path.startsWith('/api/tasks/running/summary')) return empty.disabled({ running_count: 0, queued_count: 0, long_count: 0 })
      if (path.startsWith('/api/vcenters')) return []
      throw new Error(`unexpected ${path}`)
    })
    const onError = vi.fn()
    const view = show(onError)
    const box = await screen.findByRole('region', { name: '発火中のアラート' })
    await within(box).findByText('発火中のアラートを取得できませんでした。down')
    expect(onError).toHaveBeenLastCalledWith('down')
    // タブを離れて戻ると、本体を silent に取り直す。応答を待つ間も帯は消さず、区画の失敗は alert にならない
    view.rerender(
      <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>
        <SummaryPanel onError={onError} active={false} />
      </TimeZoneContext.Provider>,
    )
    view.rerender(
      <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>
        <SummaryPanel onError={onError} active />
      </TimeZoneContext.Provider>,
    )
    await waitFor(() => expect(summaryCalls).toBe(2))
    expect(onError).not.toHaveBeenCalledWith(null)
    expect(screen.queryAllByRole('alert')).toHaveLength(0)
    releaseSummary()
    await waitFor(() => expect(onError).toHaveBeenCalledTimes(2))
    expect(onError).toHaveBeenLastCalledWith('down')
    expect(screen.queryAllByRole('alert')).toHaveLength(0)
  })

  it('アラームとタスクの欄だけが失敗したら、欄の中で alert にし、本体の取り直しが失敗して帯が出ている間は外す', async () => {
    let summaryCalls = 0
    vi.mocked(apiGet).mockImplementation(async (path: string) => {
      if (path.startsWith('/api/dashboard/summary')) {
        summaryCalls += 1
        if (summaryCalls === 1) return summary
        throw new Error('down')
      }
      if (path.startsWith('/api/dashboard/firing-alerts')) return empty.firing
      if (path.startsWith('/api/alarms/active')) return empty.alarms
      if (path.startsWith('/api/dashboard/detected-patterns')) return empty.patterns
      if (path.startsWith('/api/incidents')) return empty.incidents
      if (path.startsWith('/api/alarms/summary')) throw new Error('alarms down')
      if (path.startsWith('/api/tasks/running/summary')) throw new Error('tasks down')
      if (path.startsWith('/api/vcenters')) return []
      throw new Error(`unexpected ${path}`)
    })
    const onError = vi.fn()
    const view = show(onError)
    await screen.findByText('ホストが切断')
    await waitFor(() => {
      const text = screen.queryAllByRole('alert').map((el) => el.textContent).join('|')
      expect(text).toMatch(/アラームを取得できませんでした。/)
      expect(text).toMatch(/実行中のタスクを取得できませんでした。/)
    })
    // タブを離れて戻ると本体を取り直し、失敗すると上の帯が出る。その間は欄の失敗を読み上げない（文言は残す）
    for (const active of [false, true]) {
      view.rerender(
        <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>
          <SummaryPanel onError={onError} active={active} />
        </TimeZoneContext.Provider>,
      )
    }
    await waitFor(() => expect(onError).toHaveBeenLastCalledWith('down'))
    await waitFor(() => expect(screen.queryAllByRole('alert')).toHaveLength(0))
    expect(screen.getByText(/^アラームを取得できませんでした。/)).toBeInTheDocument()
    expect(screen.getByText(/^実行中のタスクを取得できませんでした。/)).toBeInTheDocument()
  })

  it('区画だけが失敗したら、その区画の中に alert と再試行を出す', async () => {
    byPath(summary, new Error('firing down'))
    show()
    const box = await screen.findByRole('region', { name: '発火中のアラート' })
    expect(await within(box).findByRole('alert')).toHaveTextContent('発火中のアラートを取得できませんでした。firing down')
    expect(within(box).getByRole('button', { name: '発火中のアラートを再試行' })).toBeInTheDocument()
    expect(await screen.findByText('ホストが切断')).toBeInTheDocument()
    expect(screen.getAllByRole('alert')).toHaveLength(1)
  })

  it('概要の本体の読み込みが終わっても、対処が必要なものを取り直さない（作り直さない）', async () => {
    byPath(summary)
    show()
    await screen.findByText('ホストが切断')
    await screen.findByText(/確かめた範囲で/)
    const calls = vi.mocked(apiGet).mock.calls.filter(([p]) => p.startsWith('/api/dashboard/firing-alerts'))
    expect(calls).toHaveLength(1)
  })
})

describe('症状から調査を始める入口（Issue #554）', () => {
  it('viewer にも「対処が必要なもの」の見出しの行に入口を出し、選んだ症状のタイムラインを onNavigate で開く', async () => {
    const auth = { me: { username: 'u' }, hasRole: (role: string) => role === 'viewer', logout: vi.fn(), refresh: vi.fn() } as unknown as AuthContextValue
    const onNavigate = vi.fn()
    render(
      <AuthContext.Provider value={auth}>
        <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>
          <SummaryPanel onError={vi.fn()} onNavigate={onNavigate} />
        </TimeZoneContext.Provider>
      </AuthContext.Provider>,
    )
    const section = screen.getByRole('region', { name: '対処が必要なもの' })
    const head = section.querySelector<HTMLElement>('.summary-attention__head')!
    fireEvent.click(within(head).getByRole('button', { name: '症状から調査を始める' }))
    const dialog = screen.getByRole('dialog', { name: '症状から調査を始める' })
    fireEvent.click(within(dialog).getByRole('radio', { name: '何が起きたか分からない（アラートだけ受け取った）' }))
    fireEvent.click(within(dialog).getByRole('button', { name: 'タイムラインを開く' }))
    expect(onNavigate).toHaveBeenCalledWith('#/timeline?range=6h&symptom=unknown')
  })
})
