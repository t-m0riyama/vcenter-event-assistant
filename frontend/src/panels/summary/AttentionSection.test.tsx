import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { AttentionSection } from './AttentionSection'
import { TimeZoneContext } from '../../datetime/timeZoneContext'
import { apiGet } from '../../api'

vi.mock('../../api', async (importOriginal) => ({ ...await importOriginal<typeof import('../../api')>(), apiGet: vi.fn() }))
vi.mock('../../preferences/useAutoRefreshPreferences', () => ({
  useAutoRefreshPreferences: () => ({ autoRefreshEnabled: false, autoRefreshIntervalMinutes: 1 }),
}))

const VC = '11111111-1111-4111-8111-111111111111'
const VC2 = '22222222-2222-4222-8222-222222222222'
const INC = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'

function alert(i: number, extra: Record<string, unknown> = {}) {
  return {
    rule_id: i, rule_name: `rule-${i}`, rule_type: 'metric_threshold', alert_level: 'error', context_key: `${VC}:host-${i}`,
    fired_at: `2026-12-08T0${i}:00:00Z`, vcenter_id: VC, vcenter_name: 'vc-a', entity_moid: `host-${i}`, entity_name: `esxi-${i}`,
    ...extra,
  }
}

const firing = {
  total: 5,
  enabled_rule_count: 4,
  items: [alert(1, { alert_level: 'critical' }), alert(2), alert(3, { rule_type: 'event_score', vcenter_id: null, vcenter_name: null, entity_moid: null, entity_name: null, context_key: 'VmFailoverFailed' })],
}

const source = (id: string, status: string, red: number | null) => ({
  vcenter_id: id, vcenter_name: id === VC ? 'vc-a' : 'vc-b', status, last_success_at: '2026-12-08T00:00:00Z', red_count: red, yellow_count: 0,
})

function alarm(key: string, vcenterId: string, severity: 'red' | 'yellow', at: string) {
  return {
    vcenter_id: vcenterId, alarm_key: key, alarm_name: `alarm-${key}`, alarm_moid: 'alarm-1', entity_name: `vm-${key}`,
    entity_moid: `vm-${key}`, entity_type: 'VirtualMachine', severity, triggered_at: at, acknowledged: false,
  }
}

const alarms = {
  vcenters: [source(VC, 'ready', 2), source(VC2, 'stale', 1)],
  items: [
    // 古い情報（stale）の重大アラームは、件数にも行にも入れない
    alarm('s1', VC2, 'red', '2026-12-08T09:00:00Z'),
    alarm('r1', VC, 'red', '2026-12-08T08:00:00Z'),
    alarm('r2', VC, 'red', '2026-12-08T07:00:00Z'),
    alarm('y1', VC, 'yellow', '2026-12-08T06:00:00Z'),
  ],
  next_cursor: null,
}

const patterns = {
  total: 1,
  pattern_count: 8,
  omitted_patterns: [],
  evaluated_at: '2026-12-08T10:00:00Z',
  items: [{
    pattern_id: 'host-conn-flapping', title: 'ホストの切断の繰り返し', level: 'error', vcenter_id: VC, vcenter_name: 'vc-a',
    entity_moid: 'host-1', entity_name: 'esxi-1', entity_type: 'HostSystem',
    first_utc: '2026-12-08T04:00:00Z', last_utc: '2026-12-08T05:00:00Z', event_count: 3, device_id: null,
  }],
}

const incidents = {
  total: 1,
  items: [{
    id: INC, title: 'ストレージ遅延', status: 'monitoring', level: 'error', assignee: null, started_at: null, resolved_at: null,
    created_by: 'u', updated_by: 'u', created_at: '2026-12-08T00:00:00Z', updated_at: '2026-12-08T03:00:00Z',
    revision: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', event_count: 0, alert_count: 0, snapshot_count: 0,
  }],
}

type Responses = { firing?: unknown; alarms?: unknown; patterns?: unknown; incidents?: unknown }

function respond(overrides: Responses = {}) {
  const r = { firing, alarms, patterns, incidents, ...overrides }
  vi.mocked(apiGet).mockImplementation(async (path: string) => {
    const pick = (value: unknown) => {
      if (value instanceof Error) throw value
      return value
    }
    if (path.startsWith('/api/dashboard/firing-alerts')) return pick(r.firing)
    if (path.startsWith('/api/alarms/active')) return pick(r.alarms)
    if (path.startsWith('/api/dashboard/detected-patterns')) return pick(r.patterns)
    if (path.startsWith('/api/incidents')) return pick(r.incidents)
    throw new Error(`unexpected ${path}`)
  })
}

const timeZone = { timeZone: 'UTC', setTimeZone: vi.fn() }
const tree = (active = true, summaryFailed = false) => (
  <TimeZoneContext.Provider value={timeZone}>
    <AttentionSection active={active} summaryFailed={summaryFailed} />
  </TimeZoneContext.Provider>
)

function card(name: string) {
  return screen.getByRole('region', { name })
}

function linkParams(link: HTMLElement) {
  return new URLSearchParams(link.getAttribute('href')!.split('?')[1])
}

beforeEach(() => {
  vi.resetAllMocks()
  respond()
})

describe('対処が必要なもの（Issue #542）', () => {
  it('4 種類の件数を出す。重大アラームは取得できた vCenter の重大だけを数える', async () => {
    render(tree())
    const section = await screen.findByRole('region', { name: '対処が必要なもの' })
    await waitFor(() => expect(within(card('発火中のアラート')).getByTestId('attention-count')).toHaveTextContent('5 件'))
    expect(within(section).getByRole('region', { name: '重大アラーム' })).toBeInTheDocument()
    await waitFor(() => expect(within(card('重大アラーム')).getByTestId('attention-count')).toHaveTextContent('2 件'))
    expect(within(card('障害パターン（直近 24 時間）')).getByTestId('attention-count')).toHaveTextContent('1 件')
    expect(within(card('未解決のインシデント')).getByTestId('attention-count')).toHaveTextContent('1 件')
  })

  it('発火中のアラートは先頭の 3 行と残りの件数を出し、各行から起点付きのタイムラインを開く', async () => {
    render(tree())
    const alerts = card('発火中のアラート')
    const link = await within(alerts).findByRole('link', { name: /^rule-1（esxi-1・.*1:00:00.*）をタイムラインで開く$/ })
    const p = linkParams(link)
    expect(p.get('anchor')).toBe('2026-12-08T01:00:00.000Z')
    expect(p.get('vcenter_id')).toBe(VC)
    expect(p.get('entity_moid')).toBe('host-1')
    expect(p.get('entity')).toBe('esxi-1')
    expect(within(alerts).getAllByRole('listitem')).toHaveLength(3)
    expect(within(alerts).getByText('クリティカル')).toBeInTheDocument()
    // 対象の無い event_score のアラートは、時刻だけで開く
    const scoreLink = within(alerts).getByRole('link', { name: /^rule-3（.*3:00:00.*）をタイムラインで開く$/ })
    expect(linkParams(scoreLink).has('vcenter_id')).toBe(false)
    expect(within(alerts).getByRole('link', { name: 'ほか 2 件を通知履歴で見る' })).toHaveAttribute('href', '#/alerts')
  })

  it('重大アラームは取得できた vCenter の重大だけを行に出し、一部の vCenter が古いことを添える', async () => {
    render(tree())
    const box = card('重大アラーム')
    const link = await within(box).findByRole('link', { name: /^alarm-r1（vm-r1・.*8:00:00.*）をタイムラインで開く$/ })
    const p = linkParams(link)
    expect(p.get('anchor')).toBe('2026-12-08T08:00:00.000Z')
    expect(p.get('vcenter_id')).toBe(VC)
    expect(p.get('entity_moid')).toBe('vm-r1')
    expect(within(box).getAllByRole('listitem')).toHaveLength(2)
    expect(within(box).queryByText(/alarm-s1/)).toBeNull()
    expect(within(box).queryByText(/alarm-y1/)).toBeNull()
    expect(within(box).getByText('1/2 台の vCenter だけを確かめました')).toBeInTheDocument()
  })

  it('障害パターンの行は、検知の区間を含むタイムラインを開く', async () => {
    render(tree())
    const box = card('障害パターン（直近 24 時間）')
    const link = await within(box).findByRole('link', { name: /^ホストの切断の繰り返し（esxi-1・.*5:00:00.*）をタイムラインで開く$/ })
    const p = linkParams(link)
    expect(p.get('anchor')).toBe('2026-12-08T05:00:00.000Z')
    expect(Date.parse(p.get('from')!)).toBeLessThanOrEqual(Date.parse('2026-12-08T04:00:00Z'))
    expect(p.get('entity_moid')).toBe('host-1')
    expect(within(box).getByText('エラー')).toBeInTheDocument()
  })

  it('インシデントの行は詳細を開く。対応中と様子見だけを 3 件まで取る', async () => {
    render(tree())
    const box = card('未解決のインシデント')
    const link = await within(box).findByRole('link', { name: 'ストレージ遅延' })
    expect(link).toHaveAttribute('href', `#/incidents/${INC}`)
    expect(within(box).getByText('様子見')).toBeInTheDocument()
    const path = vi.mocked(apiGet).mock.calls.map(([p]) => p).find((p) => p.startsWith('/api/incidents'))!
    const q = new URLSearchParams(path.split('?')[1])
    expect(q.getAll('status')).toEqual(['open', 'monitoring'])
    expect(q.get('limit')).toBe('3')
  })

  it('該当が無いときは、何を確かめたかが分かる 1 行を出す', async () => {
    respond({
      firing: { total: 0, enabled_rule_count: 2, items: [] },
      alarms: { vcenters: [source(VC, 'ready', 0)], items: [], next_cursor: null },
      patterns: { ...patterns, total: 0, items: [] },
      incidents: { total: 0, items: [] },
    })
    render(tree())
    expect(await within(card('発火中のアラート')).findByText('有効なルール 2 件で、発火中のアラートはありません')).toBeInTheDocument()
    expect(await within(card('重大アラーム')).findByText('1 台の vCenter で、重大アラームはありません')).toBeInTheDocument()
    expect(await within(card('障害パターン（直近 24 時間）')).findByText('組み込みの 8 パターンで、検知はありません')).toBeInTheDocument()
    expect(await within(card('未解決のインシデント')).findByText('対応中・様子見のインシデントはありません')).toBeInTheDocument()
    expect(await screen.findByText('確かめた範囲で、対処が必要なものはありません。')).toBeInTheDocument()
  })

  it('アラームの収集が無効なら、重大アラームは確かめていないと示し、件数を 0 と出さない', async () => {
    respond({
      firing: { total: 0, enabled_rule_count: 0, items: [] },
      alarms: { vcenters: [source(VC, 'disabled', null)], items: [], next_cursor: null },
      patterns: { ...patterns, total: 0, items: [] },
      incidents: { total: 0, items: [] },
    })
    render(tree())
    const box = card('重大アラーム')
    expect(await within(box).findByText('アラームの収集が無効のため、確かめていません')).toBeInTheDocument()
    expect(within(box).getByTestId('attention-count')).toHaveTextContent('—')
    expect(within(card('発火中のアラート')).getByText('有効なアラートルールが無いため、確かめていません')).toBeInTheDocument()
    expect(await screen.findByText('確かめた範囲で、対処が必要なものはありません（アラーム・アラートは確かめていません）。')).toBeInTheDocument()
  })

  it('判定を省いた障害パターンがあれば添える', async () => {
    respond({ patterns: { ...patterns, total: 0, items: [], omitted_patterns: ['pdl'] } })
    render(tree())
    expect(await within(card('障害パターン（直近 24 時間）')).findByText('件数が多いため、1 パターンの判定を省きました')).toBeInTheDocument()
  })

  it('1 つの区画の取得に失敗しても、ほかの区画は出し、その区画だけ再試行できる', async () => {
    respond({ patterns: new Error('boom') })
    render(tree())
    const box = card('障害パターン（直近 24 時間）')
    expect(await within(box).findByRole('alert')).toHaveTextContent('障害パターンを取得できませんでした。boom')
    expect(await within(card('未解決のインシデント')).findByRole('link', { name: 'ストレージ遅延' })).toBeInTheDocument()
    expect(within(box).getByTestId('attention-count')).toHaveTextContent('—')
    expect(screen.queryByText(/確かめた範囲で/)).toBeNull()
    respond()
    fireEvent.click(within(box).getByRole('button', { name: '再試行' }))
    expect(await within(box).findByRole('link', { name: /ホストの切断の繰り返し/ })).toBeInTheDocument()
  })

  it('概要の本体の失敗を上の帯が知らせている間は、区画の失敗を alert として重ねず、理由と再試行だけを出す', async () => {
    respond({ patterns: new Error('boom') })
    const view = render(tree(true, true))
    const box = card('障害パターン（直近 24 時間）')
    expect(await within(box).findByText('障害パターンを取得できませんでした。boom')).toBeInTheDocument()
    expect(within(box).getByRole('button', { name: '再試行' })).toBeInTheDocument()
    expect(screen.queryAllByRole('alert')).toHaveLength(0)
    // 帯が消えたら（本体が取れたら）、残っている区画の失敗を区画の中の alert で知らせる
    view.rerender(tree(true, false))
    expect(within(box).getByRole('alert')).toHaveTextContent('障害パターンを取得できませんでした。boom')
  })

  it('ほかのタブから戻ると、表示を残したまま取り直す', async () => {
    const view = render(tree(true))
    await waitFor(() => expect(within(card('未解決のインシデント')).getByTestId('attention-count')).toHaveTextContent('1 件'))
    view.rerender(tree(false))
    respond({ incidents: { ...incidents, total: 4 } })
    view.rerender(tree(true))
    await waitFor(() => expect(within(card('未解決のインシデント')).getByTestId('attention-count')).toHaveTextContent('4 件'))
  })

  it('取り直しの応答が前の応答より先に届いても、前の応答で上書きしない', async () => {
    let resolveFirst: (value: unknown) => void = () => undefined
    const first = new Promise((resolve) => { resolveFirst = resolve })
    let calls = 0
    vi.mocked(apiGet).mockImplementation(async (path: string) => {
      if (!path.startsWith('/api/incidents')) {
        if (path.startsWith('/api/dashboard/firing-alerts')) return firing
        if (path.startsWith('/api/alarms/active')) return alarms
        return patterns
      }
      calls += 1
      return calls === 1 ? first : { ...incidents, total: 7 }
    })
    const view = render(tree(true))
    await waitFor(() => expect(calls).toBe(1))
    view.rerender(tree(false))
    view.rerender(tree(true))
    await waitFor(() => expect(within(card('未解決のインシデント')).getByTestId('attention-count')).toHaveTextContent('7 件'))
    resolveFirst({ ...incidents, total: 1 })
    await new Promise((r) => setTimeout(r, 0))
    expect(within(card('未解決のインシデント')).getByTestId('attention-count')).toHaveTextContent('7 件')
  })
})
