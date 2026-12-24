import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { AttentionSection } from './AttentionSection'
import { TimeZoneContext } from '../../datetime/timeZoneContext'
import { apiGet } from '../../api'

vi.mock('../../api', async (importOriginal) => ({ ...await importOriginal<typeof import('../../api')>(), apiGet: vi.fn() }))
const auto = vi.hoisted(() => ({
  enabled: false,
  /** 最後の描画で useIntervalWhenEnabled に渡した値 */
  interval: null as null | { enabled: boolean; ms: number; tick: () => void },
}))
vi.mock('../../preferences/useAutoRefreshPreferences', () => ({
  useAutoRefreshPreferences: () => ({ autoRefreshEnabled: auto.enabled, autoRefreshIntervalMinutes: 1 }),
}))
vi.mock('../../hooks/useIntervalWhenEnabled', () => ({
  useIntervalWhenEnabled: (enabled: boolean, ms: number, tick: () => void) => {
    auto.interval = { enabled, ms, tick }
  },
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
const tree = (active = true, summaryFailed = false, vcenterNameOf?: (id: string) => string | undefined) => (
  <TimeZoneContext.Provider value={timeZone}>
    <AttentionSection active={active} summaryFailed={summaryFailed} vcenterNameOf={vcenterNameOf} />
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
  auto.enabled = false
  auto.interval = null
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
    // 通知履歴は発火中で絞れないので、残りの件数を示して通知履歴を開くだけにする
    expect(within(alerts).getByText(/ほか 2 件/)).toBeInTheDocument()
    expect(within(alerts).getByRole('link', { name: '通知履歴を開く' })).toHaveAttribute('href', '#/alerts')
    // 同じルールが並んでも見分けられるよう、リンクの文字に対象名を添え、省略したときの全体を title で見せる
    expect(link).toHaveTextContent('rule-1・esxi-1')
    expect(link).toHaveAttribute('title', 'rule-1・esxi-1')
  })

  it('共通の対象の鍵の行は表示名を出し、vCenter と時刻だけでタイムラインを開く（Issue #573 の PR F）', async () => {
    respond({ firing: { total: 1, enabled_rule_count: 1, items: [{
      rule_id: 9, rule_name: 'flap', rule_type: 'event_pattern', alert_level: 'error',
      context_key: `${VC}:@cluster/domain-c1:host-conn-flapping`, fired_at: '2026-12-08T02:00:00Z',
      vcenter_id: VC, vcenter_name: 'vc-a', entity_moid: null, entity_name: null,
      scope_kind: 'cluster', scope_value: 'domain-c1', scope_name: 'クラスタ cl-01',
    }] } })
    render(tree())
    const alerts = card('発火中のアラート')
    const link = await within(alerts).findByRole('link', { name: /^flap（クラスタ cl-01・.*2:00:00.*）をタイムラインで開く$/ })
    expect(link).toHaveTextContent('flap・クラスタ cl-01')
    const p = linkParams(link)
    expect(p.get('vcenter_id')).toBe(VC)
    expect(p.has('entity')).toBe(false)
    expect(p.has('entity_moid')).toBe(false)
  })

  it('対象を列に持つ行は対象名と条件を出し、名前の無い行は通知の表記を出す（Issue #576 の PR B1b）', async () => {
    const row = { alert_level: 'error', fired_at: '2026-12-08T02:00:00Z', vcenter_id: VC, vcenter_name: 'vc-a' }
    respond({ firing: { total: 2, enabled_rule_count: 1, items: [
      { ...row, rule_id: 9, rule_name: '切断', rule_type: 'event_score', context_key: `${VC}:host-1:HostEvent`,
        entity_moid: 'host-1', entity_name: 'esx01', target_label: 'esx01（vc-a）', condition: 'HostEvent' },
      { ...row, rule_id: 10, rule_name: '期限', rule_type: 'entity_state', context_key: `${VC}::vcenter_certificate`,
        entity_moid: null, entity_name: null, target_label: 'vc-a の証明書', condition: 'vcenter_certificate', stage: 'expiring' },
    ] } })
    render(tree())
    const alerts = card('発火中のアラート')
    const named = await within(alerts).findByRole('link', { name: /^切断（esx01・/ })
    expect(named).toHaveTextContent('切断・esx01')
    expect(linkParams(named).get('entity_moid')).toBe('host-1')
    expect(within(alerts).getByText(/・HostEvent$/)).toBeInTheDocument()
    expect(within(alerts).getByText(/・vCenter の証明書の期限（期限が近い）$/)).toBeInTheDocument()
    const nameless = within(alerts).getByRole('link', { name: /^期限（vc-a の証明書・/ })
    // 表記は対象の名前ではないので、絞り込みには使わない
    expect(linkParams(nameless).get('vcenter_id')).toBe(VC)
    expect(linkParams(nameless).has('entity')).toBe(false)
    expect(alerts.textContent).not.toContain(VC)
  })

  it('vCenter が 2 台以上なら、行の下の段に vCenter 名を添える（1 台なら添えない）', async () => {
    const view = render(tree(true, false, (id) => (id === VC ? 'vc-a' : undefined)))
    const alerts = card('発火中のアラート')
    await within(alerts).findAllByRole('listitem')
    expect(within(alerts).getAllByText(/・vc-a$/).length).toBeGreaterThan(0)
    view.rerender(tree(true, false, () => undefined))
    expect(within(alerts).queryAllByText(/・vc-a$/)).toHaveLength(0)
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

  it('重大アラームが 3 件より多ければ、残りの件数の重大アラームをタイムラインで見るリンクを出す', async () => {
    const reds = ['a', 'b', 'c', 'd', 'e'].map((k, i) => alarm(k, VC, 'red', `2026-12-08T0${i}:00:00Z`))
    respond({ alarms: { vcenters: [source(VC, 'ready', 5)], items: reds, next_cursor: null } })
    render(tree())
    const box = card('重大アラーム')
    const more = await within(box).findByRole('link', { name: 'ほか 2 件の重大アラームをタイムラインで見る' })
    expect(more.getAttribute('href')).toMatch(/^#\/timeline/)
    expect(within(box).getAllByRole('listitem')).toHaveLength(3)
  })

  it('重大アラームの件数はあるのに行が取れないときは、「ありません」と言わない', async () => {
    respond({ alarms: { vcenters: [source(VC, 'ready', 4)], items: [], next_cursor: 'next' } })
    render(tree())
    const box = card('重大アラーム')
    expect(await within(box).findByText('重大アラームの行はタイムラインで確かめてください')).toBeInTheDocument()
    expect(within(box).queryByText(/重大アラームはありません/)).toBeNull()
    expect(within(box).getByTestId('attention-count')).toHaveTextContent('4 件')
    expect(within(box).getByRole('link', { name: 'ほか 4 件の重大アラームをタイムラインで見る' })).toBeInTheDocument()
  })

  it.each([
    ['取得できていない vCenter だけ', [source(VC, 'failed', null)], 'アラームを取得できていないため、確かめていません'],
    ['vCenter が未登録', [], 'vCenter が登録されていないため、確かめていません'],
  ])('アラームを確かめられないとき（%s）は理由を示し、件数を「—」にする', async (_name, vcenters, text) => {
    respond({ alarms: { vcenters, items: [], next_cursor: null } })
    render(tree())
    const box = card('重大アラーム')
    expect(await within(box).findByText(text)).toBeInTheDocument()
    expect(within(box).getByTestId('attention-count')).toHaveTextContent('—')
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

  it('まとまりの行は 1 行で、共通の対象と台数を出し、vCenter と期間だけでタイムラインを開く（Issue #573 の PR D）', async () => {
    const member = patterns.items[0]
    respond({
      patterns: {
        ...patterns,
        total: 20,
        rows_total: 4,
        items: [
          {
            ...member, pattern_id: 'pdl', title: 'PDL', level: 'critical', device_id: 'naa.6a',
            group: {
              scope_kind: 'device', scope_moid: null, scope_name: null, device_id: 'naa.6a', host_count: 16,
              first_utc: '2026-12-08T03:00:00Z', last_utc: '2026-12-08T06:00:00Z', event_count: 40,
            },
          },
          {
            ...member,
            group: {
              scope_kind: 'cluster', scope_moid: 'domain-c1', scope_name: 'cl01', device_id: null, host_count: 3,
              first_utc: '2026-12-08T04:00:00Z', last_utc: '2026-12-08T05:00:00Z', event_count: 9,
            },
          },
          member,
        ],
      },
    })
    render(tree())
    const box = card('障害パターン（直近 24 時間）')
    // 件数はまとまりを 1 件と数える（rows_total）。
    await waitFor(() => expect(within(box).getByTestId('attention-count')).toHaveTextContent('4 件'))
    const device = within(box).getByRole('link', { name: /^PDL（デバイス naa\.6a のホスト 16 台・.*6:00:00.*）をタイムラインで開く$/ })
    expect(device).toHaveTextContent('PDL・デバイス naa.6a のホスト 16 台')
    const p = linkParams(device)
    expect(p.get('vcenter_id')).toBe(VC)
    expect(p.get('entity_moid')).toBeNull()
    expect(p.get('entity')).toBeNull()
    expect(p.get('anchor')).toBe('2026-12-08T06:00:00.000Z')
    expect(Date.parse(p.get('from')!)).toBeLessThanOrEqual(Date.parse('2026-12-08T03:00:00Z'))
    expect(device.closest('li')).toHaveTextContent('40 件')
    expect(within(box).getByRole('link', { name: /^ホストの切断の繰り返し（クラスタ cl01 のホスト 3 台・/ })).toBeInTheDocument()
    // 単独の検知は今の形のまま。残りは rows_total から数える。
    expect(within(box).getByRole('link', { name: /^ホストの切断の繰り返し（esxi-1・/ })).toBeInTheDocument()
    expect(within(box).getByRole('link', { name: 'ほか 1 件の障害パターンをタイムラインで見る' })).toBeInTheDocument()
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
    const alerts = card('発火中のアラート')
    expect(within(alerts).getByText('有効なアラートルールが無いため、確かめていません')).toBeInTheDocument()
    // 確かめていないので「0 件」ではなく「—」
    expect(within(alerts).getByTestId('attention-count')).toHaveTextContent('—')
    expect(await screen.findByText('確かめた範囲で、対処が必要なものはありません（アラーム・アラートは確かめていません）。')).toBeInTheDocument()
  })

  it('判定を省いた障害パターンがあれば、確かめた範囲を言い、全体の 1 行にも括弧で添える', async () => {
    respond({
      firing: { total: 0, enabled_rule_count: 2, items: [] },
      alarms: { vcenters: [source(VC, 'ready', 0)], items: [], next_cursor: null },
      patterns: { ...patterns, total: 0, items: [], omitted_patterns: ['pdl'] },
      incidents: { total: 0, items: [] },
    })
    render(tree())
    const box = card('障害パターン（直近 24 時間）')
    expect(await within(box).findByText('件数が多いため、1 パターンの判定を省きました')).toBeInTheDocument()
    expect(within(box).getByText('8 パターンのうち 7 パターンで、検知はありません')).toBeInTheDocument()
    expect(await screen.findByText('確かめた範囲で、対処が必要なものはありません（障害パターンの一部は確かめていません）。')).toBeInTheDocument()
  })

  it('一部の vCenter しか取得できていなければ、全体の 1 行に括弧で添える', async () => {
    respond({
      firing: { total: 0, enabled_rule_count: 2, items: [] },
      alarms: { vcenters: [source(VC, 'ready', 0), source(VC2, 'stale', 1)], items: [], next_cursor: null },
      patterns: { ...patterns, total: 0, items: [] },
      incidents: { total: 0, items: [] },
    })
    render(tree())
    expect(await screen.findByText('確かめた範囲で、対処が必要なものはありません（一部の vCenter のアラームは確かめていません）。')).toBeInTheDocument()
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
    fireEvent.click(within(box).getByRole('button', { name: '障害パターン（直近 24 時間）を再試行' }))
    expect(await within(box).findByRole('link', { name: /ホストの切断の繰り返し/ })).toBeInTheDocument()
  })

  it('概要の本体の失敗を上の帯が知らせている間は、区画の失敗を alert として重ねず、理由と再試行だけを出す', async () => {
    respond({ patterns: new Error('boom') })
    const view = render(tree(true, true))
    const box = card('障害パターン（直近 24 時間）')
    expect(await within(box).findByText('障害パターンを取得できませんでした。boom')).toBeInTheDocument()
    expect(within(box).getByRole('button', { name: '障害パターン（直近 24 時間）を再試行' })).toBeInTheDocument()
    expect(screen.queryAllByRole('alert')).toHaveLength(0)
    // 帯が消えたら（本体が取れたら）、残っている区画の失敗を区画の中の alert で知らせる
    view.rerender(tree(true, false))
    expect(within(box).getByRole('alert')).toHaveTextContent('障害パターンを取得できませんでした。boom')
  })

  it('自動更新は、設定が有効でタブを表示している間だけ動き、4 つの区画を取り直す', async () => {
    auto.enabled = true
    const view = render(tree(true))
    await waitFor(() => expect(within(card('未解決のインシデント')).getByTestId('attention-count')).toHaveTextContent('1 件'))
    expect(auto.interval).toMatchObject({ enabled: true, ms: 60_000 })
    respond({ incidents: { ...incidents, total: 6 } })
    act(() => auto.interval!.tick())
    await waitFor(() => expect(within(card('未解決のインシデント')).getByTestId('attention-count')).toHaveTextContent('6 件'))
    view.rerender(tree(false))
    expect(auto.interval!.enabled).toBe(false)
    auto.enabled = false
    view.rerender(tree(true))
    expect(auto.interval!.enabled).toBe(false)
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
