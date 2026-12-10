import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { jsonResponse } from '../../test/timelineViewFixtures'
import { TimelinePathChanges } from './TimelinePathChanges'
import { pathChangeText } from './pathChangeText'

const from = '2026-03-22T00:00:00Z'
const to = '2026-03-22T01:00:00Z'
const at = '2026-03-22T00:30:00Z'
const fullAt = '2026-03-22T00:50:00Z'
const lightAt = '2026-03-22T00:58:00Z'
const timeZone = 'UTC'
const vcenterId = '11111111-1111-4111-8111-111111111111'
const time = (value: string) => formatIsoInTimeZone(value, timeZone)
const SUMMARY = /^パスと LUN の変化/

function change(id: number, overrides: Record<string, unknown> = {}) {
  return {
    id, key: 'path', kind: 'change', path_name: 'vmhba2:C0:T1:L1', adapter: 'vmhba2', device_id: 'naa.600a',
    host_scoped: false, old_value: { state: 'active' }, new_value: { state: 'dead' }, truncated: false,
    changed_after: from, observed_at: at, ...overrides,
  }
}

function lunChange(id: number, overrides: Record<string, unknown> = {}) {
  return change(id, {
    key: 'lun', path_name: null, adapter: null,
    old_value: { operational: ['ok'], policy: 'VMW_PSP_RR', path_count: 2 },
    new_value: { operational: ['lostCommunication'], policy: 'VMW_PSP_RR', path_count: 1 },
    ...overrides,
  })
}

function lun(device: string, overrides: Record<string, unknown> = {}) {
  return {
    device_id: device, host_scoped: false, operational: ['ok'], policy: 'VMW_PSP_RR', path_count: 2,
    path_states: { active: 2 }, verified_at: fullAt, ...overrides,
  }
}

const response = {
  status: 'ok', first_success_at: from, last_started_at: to, last_success_at: to, last_failure_at: null,
  last_error: null, last_warning: null, last_warning_at: null,
  target: { moid: 'host-1', entity_type: 'HostSystem', name: 'esx-1' },
  recorded_since: from, full_interval_seconds: 3600, full_read_at: fullAt, full_status: 'ok', paths_verified_at: lightAt,
  luns: [
    lun('naa.600a', { path_states: { active: 1, dead: 1 } }),
    lun('t10.local1', { host_scoped: true, policy: 'VMW_PSP_FIXED', path_count: 1, path_states: { active: 1 } }),
  ],
  luns_total: 2, paths_total: 3, hidden_path_names: 0, hidden_luns: 0,
  changes: [change(2), lunChange(1)], changes_total: 2, hidden_change_names: 0, hidden_change_devices: 0, summary_over: 20,
}

function show(body: Record<string, unknown>, entityType: string | null = 'HostSystem') {
  const fetch = vi.fn<(url: string) => Promise<Response>>(async () => jsonResponse(body))
  vi.stubGlobal('fetch', fetch)
  render(
    <TimelinePathChanges
      vcenterId={vcenterId} entityMoid="host-1" entityType={entityType} from={from} to={to} timeZone={timeZone}
    />,
  )
  return fetch
}

function details() {
  return screen.getByText(SUMMARY, { selector: 'summary' }).closest('details')!
}

function open() {
  fireEvent.click(screen.getByText(SUMMARY, { selector: 'summary' }))
}

/** 折りたたみ（「ほか n を表示」）の外に出している項目の文。 */
function shownItems(list: HTMLElement) {
  return Array.from(list.querySelectorAll(':scope > li')).map((item) => item.textContent)
}

afterEach(() => vi.unstubAllGlobals())

describe('pathChangeText', () => {
  it.each([
    [change(1), 'vmhba2:C0:T1:L1（LUN naa.600a）: 状態 active → dead'],
    // 名前の形が vmhbaN:CN:TN:LN でないパスは、API が名前を返さない。アダプターで出す。
    [change(1, { path_name: null, adapter: 'vmhba64', device_id: 't10.local1', host_scoped: true }),
      'アダプター vmhba64 のパス（LUN t10.local1・このホストで区別するデバイス）: 状態 active → dead'],
    [change(1, { path_name: null, adapter: null, device_id: null }), '名前を出さないパス: 状態 active → dead'],
    [change(1, { kind: 'removed', new_value: null }), 'vmhba2:C0:T1:L1（LUN naa.600a）の記録が無くなった'],
    [change(1, { old_value: null }), 'vmhba2:C0:T1:L1（LUN naa.600a）を記録した（状態 dead）'],
    [change(1, { kind: 'summary', path_name: null, adapter: null, device_id: null, old_value: null, new_value: { removed: 25 } }),
      'パスの記録が一度に 25 本無くなった（20 本を超えたので 1 行にまとめています）'],
    [change(1, { truncated: true, old_value: null, new_value: null }),
      'vmhba2:C0:T1:L1（LUN naa.600a）の記録が変わった（値が長いため、中身は出していません）'],
    [lunChange(1), 'LUN naa.600a: 動作状態 ok → lostCommunication、パス数 2 → 1'],
    [lunChange(1, { new_value: { operational: ['ok'], policy: 'VMW_PSP_FIXED', path_count: 2 } }),
      'LUN naa.600a: ポリシー VMW_PSP_RR → VMW_PSP_FIXED'],
    [lunChange(1, { old_value: null }), 'LUN naa.600a を記録した'],
    [lunChange(1, { kind: 'removed', new_value: null, device_id: 't10.x', host_scoped: true }),
      'LUN t10.x（このホストで区別するデバイス）の記録が無くなった'],
    [lunChange(1, { kind: 'summary', device_id: null, old_value: null, new_value: { removed: 30 } }),
      'LUN の記録が一度に 30 個無くなった（20 個を超えたので 1 行にまとめています）'],
    [lunChange(1, { new_value: { operational: ['ok'], policy: 'VMW_PSP_RR', path_count: 2 } }), 'LUN naa.600a の記録が変わった'],
    // デバイス ID を返さなかった LUN の変化。
    [lunChange(1, { device_id: null }), 'ID を出さない LUN: 動作状態 ok → lostCommunication、パス数 2 → 1'],
  ])('変化の文（%o）', (item, text) => {
    expect(pathChangeText(item as Parameters<typeof pathChangeText>[0], 20)).toBe(text)
  })

  it('要約のしきい値は渡された値で書く', () => {
    const summary = change(1, { kind: 'summary', path_name: null, adapter: null, device_id: null, old_value: null, new_value: { removed: 40 } })
    expect(pathChangeText(summary as Parameters<typeof pathChangeText>[0], 30))
      .toBe('パスの記録が一度に 40 本無くなった（30 本を超えたので 1 行にまとめています）')
  })
})

describe('TimelinePathChanges', () => {
  it.each(['Datastore', 'VirtualMachine', null])('起点がホストでない（%s）なら欄を出さず、読まない', (entityType) => {
    const fetch = show(response, entityType)
    expect(screen.queryByText(SUMMARY)).toBeNull()
    expect(fetch).not.toHaveBeenCalled()
  })

  it('開いたときだけ、ホストと期間で読み、LUN の今の値と変化を出す。開き直したら読み直す', async () => {
    const fetch = show(response)
    expect(fetch).not.toHaveBeenCalled()
    open()
    const box = within(details())
    await box.findByText('今の LUN（2 件・パス 3 本）')
    const url = new URL(fetch.mock.calls[0][0], 'http://localhost')
    expect(url.pathname).toBe('/api/inventory/storage/paths')
    expect(Object.fromEntries(url.searchParams)).toEqual({ vcenter_id: vcenterId, host_moid: 'host-1', from, to })
    expect(screen.getByText('パスと LUN の変化（2 件）', { selector: 'summary' })).toBeInTheDocument()
    const lunList = box.getByRole('list', { name: '今の LUN（2 件・パス 3 本）' })
    expect(shownItems(lunList)).toEqual([
      'naa.600a: パス active 1・dead 1、動作状態 ok、ポリシー VMW_PSP_RR',
      't10.local1（このホストで区別するデバイス）: パス active 1、動作状態 ok、ポリシー VMW_PSP_FIXED',
    ])
    // 今の値であること（期間の値ではない）を添え、デバイス ID は影響範囲の LUN のグループと同じ等幅で出す。
    expect(box.getByText('（表示中の期間ではなく、最新の記録の値）')).toBeInTheDocument()
    expect(Array.from(lunList.querySelectorAll('.timeline-impact__device')).map((el) => el.textContent))
      .toEqual(['naa.600a', 't10.local1'])
    expect(shownItems(box.getByRole('list', { name: '期間中の変化（2 件）' }))).toEqual([
      `${time(at)}\u3000vmhba2:C0:T1:L1（LUN naa.600a）: 状態 active → dead`,
      `${time(at)}\u3000LUN naa.600a: 動作状態 ok → lostCommunication、パス数 2 → 1`,
    ])
    // 新しさは、一覧（full）の時刻と、パスの状態を確かめた時刻（light を含む）を分けて出す。
    expect(box.getByText(`LUN とパスの一覧（full）を最後に読んだ時刻: ${time(fullAt)}`)).toBeInTheDocument()
    expect(box.getByText(
      `パスの状態を最後に確かめた時刻: ${time(lightAt)}（light はパスの状態だけを確かめます。LUN とアダプターは一覧（full）を読んだときのものです）`,
    )).toBeInTheDocument()
    open()
    open()
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
  })

  it('名前を出さないパスの本数と、表示中の変化のうち名前を出さない件数を出す', async () => {
    show({ ...response, hidden_path_names: 2, hidden_change_names: 1 })
    open()
    const box = within(details())
    expect(await box.findByText('今のパスのうち 2 本は、名前が vmhbaN:CN:TN:LN の形でないため、名前を出していません。'))
      .toBeInTheDocument()
    expect(box.getByText(
      '表示中の変化のうち 1 件は、パスの名前が vmhbaN:CN:TN:LN の形でないため、名前を出していません（アダプターが vmhbaN の形ならアダプターで、そうでなければ「名前を出さないパス」と出しています）。',
    )).toBeInTheDocument()
  })

  it('デバイス ID が想定の形でない LUN と変化は、ID を出さずに数を出す', async () => {
    show({ ...response, hidden_luns: 3, hidden_change_devices: 2 })
    open()
    const box = within(details())
    expect(await box.findByText('デバイス ID が想定の形でない LUN が 3 件あり、一覧に出していません。')).toBeInTheDocument()
    expect(box.getByText('表示中の変化のうち 2 件は、デバイス ID が想定の形でないため、ID を出していません。')).toBeInTheDocument()
  })

  it('期間を変えたら、前の期間の LUN と変化を消して読み直し、前の期間の応答が後から届いても出さない', async () => {
    const later = { from: '2026-03-23T00:00:00Z', to: '2026-03-23T01:00:00Z' }
    let resolveFirst: (value: Response) => void = () => {}
    let resolveSecond: (value: Response) => void = () => {}
    const fetch = vi.fn<(url: string) => Promise<Response>>()
      .mockResolvedValueOnce(jsonResponse(response))
      .mockImplementationOnce(() => new Promise((resolve) => { resolveFirst = resolve }))
      .mockImplementationOnce(() => new Promise((resolve) => { resolveSecond = resolve }))
    vi.stubGlobal('fetch', fetch)
    const props = { vcenterId, entityMoid: 'host-1', entityType: 'HostSystem', timeZone }
    const { rerender } = render(<TimelinePathChanges {...props} from={from} to={to} />)
    open()
    const box = within(details())
    await box.findByText('今の LUN（2 件・パス 3 本）')
    // 期間 1 → 期間 2 → 期間 3。期間 2 の応答は、期間 3 の応答より後に届く。
    rerender(<TimelinePathChanges {...props} from={later.from} to={later.to} />)
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
    expect(box.queryByText('今の LUN（2 件・パス 3 本）')).toBeNull()
    expect(box.queryByText('期間中の変化（2 件）')).toBeNull()
    expect(details().querySelector('[aria-busy="true"]')).not.toBeNull()
    const third = { from: '2026-03-24T00:00:00Z', to: '2026-03-24T01:00:00Z' }
    rerender(<TimelinePathChanges {...props} from={third.from} to={third.to} />)
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(3))
    expect(new URL(fetch.mock.calls[2][0], 'http://localhost').searchParams.get('from')).toBe(third.from)
    await act(async () => { resolveSecond(jsonResponse({ ...response, luns: [lun('naa.3')], luns_total: 1, paths_total: 1 })) })
    await box.findByText('今の LUN（1 件・パス 1 本）')
    await act(async () => { resolveFirst(jsonResponse({ ...response, luns: [lun('naa.2a'), lun('naa.2b'), lun('naa.2c')], luns_total: 3 })) })
    await Promise.resolve()
    expect(box.queryByText('今の LUN（3 件・パス 3 本）')).toBeNull()
    expect(box.getByText('今の LUN（1 件・パス 1 本）')).toBeInTheDocument()
  })

  it('多い LUN と変化は 10 件を出して残りを畳み、中の折りたたみの開閉では読み直さない', async () => {
    const luns = Array.from({ length: 200 }, (_, index) => lun(`naa.${String(index).padStart(3, '0')}`))
    const changes = Array.from({ length: 195 }, (_, index) => change(1000 - index))
    const fetch = show({ ...response, luns, luns_total: 230, changes, changes_total: 260 })
    open()
    const box = within(details())
    const lunList = await box.findByRole('list', { name: '今の LUN（230 件・パス 3 本）' })
    expect(shownItems(lunList)).toHaveLength(10)
    const moreLuns = box.getByText('ほか 190 件を表示', { selector: 'summary' })
    expect(moreLuns.closest('details')!.querySelectorAll('li')).toHaveLength(190)
    expect(box.getByText('ほか 30 件は一覧に出していません（一覧は 200 件まで）。')).toBeInTheDocument()
    expect(shownItems(box.getByRole('list', { name: '期間中の変化（260 件）' }))).toHaveLength(10)
    expect(box.getByText('ほか 185 件を表示', { selector: 'summary' })).toBeInTheDocument()
    expect(box.getByText('ほか 65 件は一覧に出していません（一覧は 195 件まで）。')).toBeInTheDocument()
    fireEvent.click(moreLuns)
    fireEvent(moreLuns.closest('details')!, new Event('toggle'))
    await Promise.resolve()
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(box.getByText('今の LUN（230 件・パス 3 本）')).toBeInTheDocument()
  })

  // 記録の状態 × 一覧（full）の状態 × LUN と変化の件数。確かめていないものを「無い」と言い切らない。
  const failing = { last_success_at: from, last_failure_at: to }
  const none = { luns: [], luns_total: 0, paths_total: 0, changes: [], changes_total: 0, paths_verified_at: null }
  const LUN_NONE = '最後に読んだ一覧（full）に、このホストの LUN はありませんでした。'
  const EMPTY = 'この期間に記録された変化はありません。'
  const NOT_READ = 'このホストの LUN とパスの一覧（full）を読んだ記録は、今はありません。'
  it.each([
    ['無効・何も無い', { status: 'disabled', ...none, full_status: 'not_read', full_read_at: null },
      ['LUN とパスの記録は無効です。'], [LUN_NONE, EMPTY, /まだ読んでいません/]],
    ['無効・前の記録がある', { status: 'disabled' },
      ['LUN とパスの記録は無効です。無効にする前に記録した値と変化を出しています。'], [EMPTY]],
    ['未記録', { status: 'not_recorded', first_success_at: null, recorded_since: null, ...none, full_status: 'not_read', full_read_at: null },
      ['LUN とパスはまだ記録していません。'], [LUN_NONE, EMPTY, /まだ読んでいません/, /一覧（full）/]],
    ['失敗が続いている', { ...failing, ...none, full_status: 'ok' },
      [`LUN とパスの記録は失敗が続いています（最後の成功 ${time(from)}）。その後の変化は反映していません。`, LUN_NONE, EMPTY], []],
    ['full が遅れている', { ...none, full_status: 'delayed', full_read_at: from },
      [`LUN とパスの一覧（full）は ${time(from)} から読み直していません（full の間隔は 60 分）。`, LUN_NONE, EMPTY], []],
    ['full の時刻が無い（確かめられなかったホスト）', { full_status: 'skipped', full_read_at: null, changes: [], changes_total: 0 },
      ['このホストの LUN とパスの一覧（full）を読んだ時刻の記録がありません（記録の回で、接続中でメンテナンスモードでないと確かめられなかったホストは、時刻を消します）。出している値は、その前に読んだときのものです。',
        '今の LUN（2 件・パス 3 本）', EMPTY], [LUN_NONE]],
    ['full の時刻が無く、LUN も無い', { ...none, full_status: 'skipped', full_read_at: null },
      [/^このホストの LUN とパスの一覧（full）を読んだ時刻の記録がありません/, EMPTY], [LUN_NONE]],
    ['full の時刻も行も無い', { ...none, full_status: 'not_read', full_read_at: null },
      [NOT_READ, EMPTY], [LUN_NONE, /まだ読んでいません/]],
    // インベントリから消えたホストや vCenter の入れ替わりの後。過去の変化は残っている。
    ['full の時刻も行も無いが、期間中の変化はある', { ...none, full_status: 'not_read', full_read_at: null, changes: [change(2)], changes_total: 1 },
      [NOT_READ, '期間中の変化（1 件）'], [LUN_NONE, EMPTY, /まだ読んでいません/]],
    ['記録を始める前の期間を含む', { ...none, recorded_since: at },
      [LUN_NONE, `この期間に記録された変化はありません（記録は ${time(at)} から）。`], [EMPTY]],
  ] as const)('%s', async (_name, overrides, present, absent) => {
    show({ ...response, ...overrides })
    open()
    const box = within(details())
    for (const text of present) expect(await box.findByText(text)).toBeInTheDocument()
    for (const text of absent) expect(box.queryByText(text)).toBeNull()
  })

  it('読み直しが失敗したら、前の応答が「無効」でも失敗と再試行を出し、前の注記を残さない', async () => {
    const fetch = vi.fn<(url: string) => Promise<Response>>()
      .mockResolvedValueOnce(jsonResponse({ ...response, status: 'disabled', ...{ luns: [], luns_total: 0, changes: [], changes_total: 0 } }))
      .mockResolvedValue(jsonResponse({ detail: 'boom' }, 500))
    vi.stubGlobal('fetch', fetch)
    render(<TimelinePathChanges vcenterId={vcenterId} entityMoid="host-1" entityType="HostSystem" from={from} to={to} timeZone={timeZone} />)
    open()
    const box = within(details())
    await box.findByText('LUN とパスの記録は無効です。')
    open()
    open()
    expect(await box.findByRole('alert')).toBeInTheDocument()
    expect(box.queryByText('LUN とパスの記録は無効です。')).toBeNull()
    expect(box.queryByText(/表示中の一覧は/)).toBeNull()
    fireEvent.click(box.getByRole('button', { name: 'パスと LUN の変化を再試行' }))
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(3))
  })
})
