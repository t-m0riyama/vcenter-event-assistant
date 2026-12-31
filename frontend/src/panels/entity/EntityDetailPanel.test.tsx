/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { TimeZoneProvider } from '../../datetime/TimeZoneProvider'
import { EntityDetailPanel } from './EntityDetailPanel'
import { ENTITY_SECTIONS, historySection, inventorySection, type EntitySection, type EntitySectionProps } from './entitySections'
import { REMOVED_STATES_NOTE } from './entityStates'

const VC = '11111111-1111-4111-8111-111111111111'
const OTHER_VC = '22222222-2222-4222-8222-222222222222'

type Summary = {
  target: { moid: string; entity_type: string | null; name: string; removed_at: string | null }
  vcenter: { id: string; name: string }
  status: 'unsupported_type' | 'not_recorded' | 'unknown_target' | 'absent_at_time' | 'stale' | 'ok'
  last_success_at: string | null
  recorded_since: string | null
  last_seen_name: string | null
}

function summary(overrides: Partial<Summary> = {}, target: Partial<Summary['target']> = {}): Summary {
  return {
    target: { moid: 'host-10', entity_type: 'HostSystem', name: 'esx-01', removed_at: null, ...target },
    vcenter: { id: VC, name: 'vc-main' },
    status: 'ok',
    last_success_at: '2026-12-09T00:00:00Z',
    recorded_since: '2026-12-01T00:00:00Z',
    last_seen_name: null,
    ...overrides,
  }
}

function jsonResponse(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } })
}

type Pending = { url: string; resolve: (response: Response) => void }
let calls: Pending[] = []

function installFetch() {
  calls = []
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => new Promise<Response>((resolve) => {
    calls.push({ url: String(input), resolve })
  })))
}

async function answer(index: number, response: Response) {
  await waitFor(() => expect(calls.length).toBeGreaterThan(index))
  await act(async () => {
    calls[index].resolve(response)
  })
}

function setHash(hash: string) {
  window.history.replaceState(null, '', `/${hash}`)
}

/** 入口のリンクを押したときと同じく、URL を変えて hashchange を送る。 */
function navigate(hash: string) {
  const oldURL = window.location.href
  setHash(hash)
  act(() => {
    window.dispatchEvent(new HashChangeEvent('hashchange', { oldURL, newURL: window.location.href }))
  })
}

/** 見出しの挙動だけを見るテストでは区画を描かない（区画の要求で fetch の順番がずれないように）。区画は個別に渡す。 */
const NO_SECTIONS: EntitySection[] = []

function renderPanel(props: Partial<Parameters<typeof EntityDetailPanel>[0]> = {}) {
  const onBack = vi.fn()
  const view = render(
    <TimeZoneProvider>
      <EntityDetailPanel active onBack={onBack} sections={NO_SECTIONS} {...props} />
    </TimeZoneProvider>,
  )
  const rerender = (next: Partial<Parameters<typeof EntityDetailPanel>[0]>) => view.rerender(
    <TimeZoneProvider>
      <EntityDetailPanel active onBack={onBack} sections={NO_SECTIONS} {...props} {...next} />
    </TimeZoneProvider>,
  )
  return { ...view, onBack, rerender }
}

function setVisibility(state: DocumentVisibilityState) {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state })
  document.dispatchEvent(new Event('visibilitychange'))
}

const STATE_RECORDING = {
  status: 'ok', first_success_at: '2026-12-01T00:00:00Z', last_started_at: '2026-12-09T05:55:00Z',
  last_success_at: '2026-12-09T05:56:00Z', last_failure_at: null, last_error: null, last_warning: null, last_warning_at: null,
}
const STATE_TARGET = { moid: 'host-10', entity_type: 'HostSystem', name: 'esx-01' }

function heading() {
  return screen.getByRole('heading', { level: 2 })
}

describe('EntityDetailPanel', () => {
  beforeEach(() => {
    installFetch()
  })
  afterEach(() => {
    vi.useRealTimers()
    setVisibility('visible')
    vi.unstubAllGlobals()
    setHash('#/summary')
  })

  it('URL の対象の見出しを読み、名前・種類・vCenter・moid・記録の状態を出す', async () => {
    setHash(`#/entity/${VC}/host-10`)
    renderPanel()
    expect(screen.getByText('見出しを読み込み中…')).toBeInTheDocument()
    await waitFor(() => expect(calls).toHaveLength(1))
    expect(calls[0].url).toBe(`/api/entities/summary?vcenter_id=${VC}&entity_moid=host-10`)
    await answer(0, jsonResponse(summary()))

    expect(heading()).toHaveTextContent('対象の詳細: esx-01（ホスト）')
    const facts = screen.getByRole('group', { name: '対象の情報' })
    expect(within(facts).getByText('vc-main')).toBeInTheDocument()
    expect(within(facts).getByText('host-10')).toBeInTheDocument()
    expect(within(facts).getByText('記録あり')).toBeInTheDocument()
    expect(screen.queryByText(/メトリクスと現在の状態の記録がありません/)).not.toBeInTheDocument()
  })

  it('moid に記号が入っても、エンコードして問い合わせる', async () => {
    setHash(`#/entity/${VC}/vm%201%2Fa`)
    renderPanel()
    await waitFor(() => expect(calls).toHaveLength(1))
    expect(calls[0].url).toBe(`/api/entities/summary?vcenter_id=${VC}&entity_moid=vm+1%2Fa`)
  })

  it.each([
    ['unknown_target', summary({ status: 'unknown_target', last_seen_name: 'old-esx' }, { name: 'host-10' }),
      'この対象は、構成の記録に見つかりません。', '対象の詳細: old-esx（ホスト）'],
    ['absent_at_time', summary({ status: 'absent_at_time' }, { removed_at: '2026-12-08T03:00:00Z' }),
      /^現在の一覧にありません（.+ に見えなくなりました）。$/, '対象の詳細: esx-01（ホスト）'],
    ['unsupported_type', summary({ status: 'unsupported_type' }, { entity_type: 'Folder', name: 'group-d1', moid: 'group-d1' }),
      'この種類の対象（Folder）の詳細は出せません。', '対象の詳細: group-d1（Folder）'],
    ['not_recorded', summary({ status: 'not_recorded', recorded_since: null, last_success_at: null }, { entity_type: null, name: 'host-10' }),
      'まだ構成を収集していません。', '対象の詳細: host-10（種類不明）'],
    ['stale', summary({ status: 'stale' }),
      /^構成の記録が古くなっています（最後の同期: .+）。$/, '対象の詳細: esx-01（ホスト）'],
  ] as const)('%s の文を見出しに出す', async (_status, body, message, title) => {
    setHash(`#/entity/${VC}/host-10`)
    renderPanel()
    await answer(0, jsonResponse(body))
    expect(heading()).toHaveTextContent(title)
    expect(screen.getByText(message)).toBeInTheDocument()
  })

  it('vCenter が登録されていなければ 404 の文を出し、区画を描かない', async () => {
    const section = vi.fn(() => <p>区画の中身</p>)
    const sections: EntitySection[] = [{ id: 'events', title: '直近のイベント', appliesTo: historySection, render: section }]
    setHash(`#/entity/${VC}/host-10`)
    renderPanel({ sections })
    await answer(0, jsonResponse({ detail: 'vCenter not found' }, 404))
    expect(screen.getByText('この vCenter は登録されていません。')).toBeInTheDocument()
    expect(screen.queryByText('区画の中身')).not.toBeInTheDocument()
    expect(section).not.toHaveBeenCalled()
    expect(screen.queryByRole('button', { name: /再試行/ })).not.toBeInTheDocument()
  })

  it('見出しに、区画の応答から作った現在の重大アラームと発火中のアラートの件数を出す（PR C）', async () => {
    setHash(`#/entity/${VC}/host-10`)
    const reported: { report?: EntitySectionProps['reportCount'] } = {}
    const sections: EntitySection[] = [{
      id: 'alarms', title: 'アラームとアラート', appliesTo: historySection,
      render: ({ reportCount }) => { reported.report = reportCount; return <p>区画</p> },
    }]
    renderPanel({ sections })
    await answer(0, jsonResponse(summary()))
    const facts = screen.getByRole('group', { name: '対象の情報' })
    // 区画が知らせるまでは分からない（0 件と書かない）
    expect(within(facts).getByText('現在の重大アラーム').nextSibling).toHaveTextContent('—')
    expect(within(facts).getByText('発火中のアラート').nextSibling).toHaveTextContent('—')
    act(() => {
      reported.report?.('alarms', 2)
      reported.report?.('alerts', 0)
    })
    expect(within(facts).getByText('現在の重大アラーム').nextSibling).toHaveTextContent('2 件')
    expect(within(facts).getByText('発火中のアラート').nextSibling).toHaveTextContent('0 件')
    // 自動更新で区画が新しくなると、見出しも同じ値になる
    act(() => reported.report?.('alerts', 1))
    expect(within(facts).getByText('発火中のアラート').nextSibling).toHaveTextContent('1 件')
    // 取り直しに失敗した区画の件数は、前回の値だと分かるようにする
    act(() => reported.report?.('alarms', 2, true))
    expect(within(facts).getByText('現在の重大アラーム').nextSibling).toHaveTextContent('2 件（更新失敗・前回値）')
  })

  it('期間を 1 回だけ決めて全区画に渡し、見出しに絶対の期間を出す。見えるようになったら全区画の期間を進める', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.setSystemTime(new Date('2026-12-09T06:00:00Z'))
    const seen: Record<string, EntitySectionProps['period'][]> = { a: [], b: [] }
    const sections: EntitySection[] = ['a', 'b'].map((id) => ({
      id, title: id, appliesTo: historySection,
      render: ({ period }) => { seen[id].push(period); return <p>{id}</p> },
    }))
    setHash(`#/entity/${VC}/host-10?range=6h`)
    renderPanel({ sections })
    await answer(0, jsonResponse(summary()))
    expect(seen.a.at(-1)).toEqual({ from: '2026-12-09T00:00:00.000Z', to: '2026-12-09T06:00:00.000Z' })
    expect(seen.b.at(-1)).toEqual(seen.a.at(-1))
    expect(screen.getByText(/^対象の期間: .+ 〜 .+$/)).toBeInTheDocument()

    act(() => setVisibility('hidden'))
    act(() => { vi.setSystemTime(new Date('2026-12-09T06:10:00Z')) })
    act(() => setVisibility('visible'))
    expect(seen.a.at(-1)).toEqual({ from: '2026-12-09T00:10:00.000Z', to: '2026-12-09T06:10:00.000Z' })
    expect(seen.b.at(-1)).toEqual(seen.a.at(-1))
    vi.useRealTimers()
  })

  function stubSectionFetch() {
    const urls: string[] = []
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      urls.push(url)
      return jsonResponse(url.startsWith('/api/entities/summary') ? summary()
        : url.startsWith('/api/inventory/entity-state-changes') ? { ...STATE_RECORDING, target: STATE_TARGET, recorded_since: '2026-12-01T00:00:00Z', items: [], total: 0, next_cursor: null }
        : url.startsWith('/api/inventory/entity-states') ? { ...STATE_RECORDING, target: STATE_TARGET, items: [] }
        : url.startsWith('/api/events') ? { total: 0, items: [] }
        : url.startsWith('/api/entities/alerts') ? { enabled_rule_count: 0, items: [] }
          : url.startsWith('/api/alarms/active') ? { vcenters: [], items: [], next_cursor: null }
            : { items: [], next_cursor: null, red_count: 0, yellow_count: 0 })
    }))
    const count = (prefix: string) => urls.filter((url) => url.startsWith(prefix)).length
    const lastWindow = (prefix: string) => {
      const params = new URL(`http://x${urls.filter((url) => url.startsWith(prefix)).at(-1)}`).searchParams
      return { from: params.get('from'), to: params.get('to') }
    }
    return { count, lastWindow }
  }

  it('隠れている間に間隔を過ぎても読まず、見えるようになったら全部分をちょうど 1 回、進めた期間で読み直す', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.setSystemTime(new Date('2026-12-09T06:00:00Z'))
    const { count, lastWindow } = stubSectionFetch()
    setHash(`#/entity/${VC}/host-10?range=6h`)
    renderPanel({ sections: ENTITY_SECTIONS })
    await waitFor(() => expect(count('/api/entities/alerts')).toBe(1))
    await waitFor(() => expect(count('/api/alarms/history')).toBe(1))
    expect(lastWindow('/api/alarms/history')).toEqual({ from: '2026-12-09T00:00:00.000Z', to: '2026-12-09T06:00:00.000Z' })
    act(() => setVisibility('hidden'))
    await act(async () => { await vi.advanceTimersByTimeAsync(10 * 60_000) })
    expect(count('/api/entities/alerts')).toBe(1)
    const shownAt = Date.now()
    act(() => setVisibility('visible'))
    await waitFor(() => expect(count('/api/entities/alerts')).toBe(2))
    await waitFor(() => expect(count('/api/alarms/history')).toBe(2))
    await act(async () => { await vi.advanceTimersByTimeAsync(1_000) })
    expect(count('/api/entities/alerts')).toBe(2)
    expect(count('/api/alarms/active')).toBe(2)
    expect(count('/api/alarms/history')).toBe(2)
    // 見出しも 1 回だけ読み直す（消えた・戻ったを関係の区画に渡すため）
    expect(count('/api/entities/summary')).toBe(2)
    // 現在の状態の区画（ホスト）は 7 本ずつ（今の値・センサー・ハードウェア・ライセンス・物理 NIC の 5 本と、変化・物理 NIC の変化の 2 本）
    await waitFor(() => expect(count('/api/inventory/entity-states')).toBe(10))
    expect(count('/api/inventory/entity-state-changes')).toBe(4)
    // 要求の期間が、見えるようになった時刻まで進んでいる（見出しの「対象の期間」と同じ窓）
    expect(lastWindow('/api/alarms/history')).toEqual({
      from: new Date(shownAt - 6 * 3_600_000).toISOString(), to: new Date(shownAt).toISOString(),
    })
    // 自動更新しないイベントと構成の差分の区画も、パネルが進めた同じ窓で読み直す
    await waitFor(() => expect(count('/api/events')).toBe(2))
    await waitFor(() => expect(count('/api/inventory/config-diffs')).toBe(2))
    expect(lastWindow('/api/events')).toEqual(lastWindow('/api/alarms/history'))
    expect(lastWindow('/api/inventory/config-diffs')).toEqual(lastWindow('/api/alarms/history'))
    vi.useRealTimers()
  })

  it('詳細画面のタブを離れて戻ると、全部分をちょうど 1 回、進めた期間で読み直す', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.setSystemTime(new Date('2026-12-09T06:00:00Z'))
    const { count, lastWindow } = stubSectionFetch()
    setHash(`#/entity/${VC}/host-10?range=6h`)
    const { rerender } = renderPanel({ sections: ENTITY_SECTIONS })
    await waitFor(() => expect(count('/api/alarms/history')).toBe(1))
    await waitFor(() => expect(count('/api/entities/alerts')).toBe(1))
    await waitFor(() => expect(count('/api/alarms/active')).toBe(1))
    rerender({ active: false })
    await act(async () => { await vi.advanceTimersByTimeAsync(3 * 60_000) })
    expect(count('/api/entities/alerts')).toBe(1)
    const shownAt = Date.now()
    rerender({ active: true })
    await waitFor(() => expect(count('/api/alarms/history')).toBe(2))
    await act(async () => { await vi.advanceTimersByTimeAsync(1_000) })
    expect(count('/api/entities/alerts')).toBe(2)
    expect(count('/api/alarms/active')).toBe(2)
    expect(count('/api/alarms/history')).toBe(2)
    expect(count('/api/entities/summary')).toBe(2)
    expect(count('/api/inventory/entity-states')).toBe(10)
    expect(count('/api/inventory/entity-state-changes')).toBe(4)
    expect(lastWindow('/api/alarms/history').to).toBe(new Date(shownAt).toISOString())
    vi.useRealTimers()
  })

  it('vCenter 以外の 404（経路が無い古いサーバーなど）は、一般の失敗と同じく理由と再試行を出す', async () => {
    setHash(`#/entity/${VC}/host-10`)
    renderPanel()
    await answer(0, jsonResponse({ detail: 'Not Found' }, 404))
    expect(screen.queryByText('この vCenter は登録されていません。')).not.toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent(/^見出しを読み込めませんでした/)
    fireEvent.click(screen.getByRole('button', { name: '見出しを再試行' }))
    await answer(1, jsonResponse(summary()))
    expect(heading()).toHaveTextContent('対象の詳細: esx-01（ホスト）')
  })

  it('種類が範囲外なら区画を描かない。種類が分からなければ、種類で決まる区画だけ外す', async () => {
    const sections: EntitySection[] = [
      { id: 'events', title: '直近のイベント', appliesTo: historySection, render: () => <p>イベントの中身</p> },
      { id: 'metrics', title: '主なメトリクス', appliesTo: inventorySection('host'), render: () => <p>メトリクスの中身</p> },
    ]
    setHash(`#/entity/${VC}/group-d1`)
    const view = renderPanel({ sections })
    await answer(0, jsonResponse(summary({ status: 'unsupported_type' }, { entity_type: 'Folder', moid: 'group-d1' })))
    expect(screen.queryByText('イベントの中身')).not.toBeInTheDocument()
    view.unmount()

    calls = []
    setHash(`#/entity/${VC}/host-99`)
    renderPanel({ sections })
    await answer(0, jsonResponse(summary({ status: 'unknown_target' }, { entity_type: null, moid: 'host-99', name: 'host-99' })))
    expect(screen.getByRole('region', { name: '直近のイベント' })).toHaveTextContent('イベントの中身')
    expect(screen.queryByText('メトリクスの中身')).not.toBeInTheDocument()
  })

  it.each([
    ['not_recorded', summary({ status: 'not_recorded', recorded_since: null, last_success_at: null, last_seen_name: 'esx-01' }, { name: 'host-10' })],
    ['unknown_target', summary({ status: 'unknown_target', last_seen_name: 'esx-01' }, { name: 'host-10' })],
  ] as const)('%s は、見出しには補った種類を出すが、構成の記録で決まる区画は出さない', async (_status, body) => {
    const sections: EntitySection[] = [
      { id: 'events', title: '直近のイベント', appliesTo: historySection, render: () => <p>イベントの中身</p> },
      { id: 'metrics', title: '主なメトリクス', appliesTo: inventorySection('host'), render: () => <p>メトリクスの中身</p> },
    ]
    setHash(`#/entity/${VC}/host-10`)
    renderPanel({ sections })
    await answer(0, jsonResponse(body))
    expect(heading()).toHaveTextContent('対象の詳細: esx-01（ホスト）')
    expect(screen.getByRole('region', { name: '直近のイベント' })).toBeInTheDocument()
    expect(screen.queryByText('メトリクスの中身')).not.toBeInTheDocument()
  })

  it('見出しの名前が届いたら、控えめな読み上げの領域で知らせる（フォーカスは読み込みの前に移るため）', async () => {
    setHash(`#/entity/${VC}/host-10`)
    const { container } = renderPanel()
    const live = container.querySelector('.entity-detail [aria-live="polite"]')
    expect(live).not.toBeNull()
    expect(live).toHaveTextContent('')
    await answer(0, jsonResponse(summary()))
    expect(live).toHaveTextContent('対象の詳細: esx-01（ホスト）を開きました。')
  })

  it.each([
    ['ClusterComputeResource', 'クラスタ'],
    ['DistributedVirtualPortgroup', 'ネットワーク'],
  ])('%s では、メトリクスと現在の状態が無いことを見出しの下に 1 行で書く', async (entityType, label) => {
    setHash(`#/entity/${VC}/obj-1`)
    renderPanel()
    await answer(0, jsonResponse(summary({}, { entity_type: entityType, name: 'obj', moid: 'obj-1' })))
    expect(heading()).toHaveTextContent(`対象の詳細: obj（${label}）`)
    expect(screen.getByText('クラスタとネットワークには、メトリクスと現在の状態の記録がありません（収集していない種類のため）。'))
      .toBeInTheDocument()
  })

  it('読めない URL では問い合わせず、理由を出す', async () => {
    setHash('#/entity/not-a-uuid/host-10')
    renderPanel()
    expect(screen.getByText('この URL では対象を開けません。vCenter の ID が UUID の形ではありません。')).toBeInTheDocument()
    expect(heading()).toHaveTextContent('対象の詳細')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(calls).toHaveLength(0)
  })

  it('失敗したら見出しの区画に理由と再試行を出す', async () => {
    setHash(`#/entity/${VC}/host-10`)
    renderPanel()
    await answer(0, jsonResponse({ detail: 'boom' }, 500))
    const retry = screen.getByRole('button', { name: '見出しを再試行' })
    fireEvent.click(retry)
    await answer(1, jsonResponse(summary()))
    expect(heading()).toHaveTextContent('対象の詳細: esx-01（ホスト）')
  })

  it('知らない期間は 24h で開いて理由を出し、期間を変えると URL に書く（フォーカスは移さない）', async () => {
    setHash(`#/entity/${VC}/host-10?range=7d`)
    renderPanel()
    await answer(0, jsonResponse(summary()))
    expect(screen.getByText('期間の指定（7d）は使えないため、直近 24 時間で表示しています。')).toBeInTheDocument()
    const select = screen.getByRole('combobox', { name: '期間' })
    expect(select).toHaveValue('24h')
    expect(heading()).toHaveFocus()

    select.focus()
    fireEvent.change(select, { target: { value: '6h' } })
    expect(window.location.hash).toBe(`#/entity/${VC}/host-10?range=6h`)
    expect(select).toHaveFocus()
    expect(screen.queryByText(/期間の指定（7d）/)).not.toBeInTheDocument()
    // 期間だけの変更では見出しを読み直さない
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(calls).toHaveLength(1)
  })

  it('パターンで絞って開いた詳細で期間を変えても、URL の pattern を残し、区画に渡し続ける（レビューの E1）', async () => {
    const probe: EntitySection = {
      id: 'probe', title: '絞り', appliesTo: historySection,
      render: ({ pattern, range }) => <p>絞り {String(pattern)} {range}</p>,
    }
    setHash(`#/entity/${VC}/host-10?pattern=host-conn-flapping`)
    renderPanel({ sections: [probe] })
    await answer(0, jsonResponse(summary()))
    expect(await screen.findByText('絞り host-conn-flapping 24h')).toBeInTheDocument()
    fireEvent.change(screen.getByRole('combobox', { name: '期間' }), { target: { value: '6h' } })
    expect(window.location.hash).toBe(`#/entity/${VC}/host-10?range=6h&pattern=host-conn-flapping`)
    expect(await screen.findByText('絞り host-conn-flapping 6h')).toBeInTheDocument()
  })

  it('「タイムラインで見る」は同じ vCenter・対象・期間でタイムラインを開く', async () => {
    setHash(`#/entity/${VC}/host-10?range=6h`)
    renderPanel()
    await answer(0, jsonResponse(summary()))
    const link = screen.getByRole('link', { name: 'タイムラインで見る' })
    const href = link.getAttribute('href') ?? ''
    expect(href.startsWith('#/timeline?')).toBe(true)
    const params = new URLSearchParams(href.split('?')[1])
    expect(params.get('range')).toBe('6h')
    expect(params.get('vcenter_id')).toBe(VC)
    expect(params.get('entity_moid')).toBe('host-10')
  })

  it('性能の収集の間隔を区画に渡す（メトリクスの区画が limit を決める。読む前は null）', async () => {
    const probe: EntitySection = {
      id: 'probe', title: '間隔', appliesTo: historySection,
      render: ({ perfSampleIntervalSeconds }) => <p>間隔 {String(perfSampleIntervalSeconds)}</p>,
    }
    setHash(`#/entity/${VC}/host-10`)
    const view = renderPanel({ sections: [probe] })
    await answer(0, jsonResponse(summary()))
    expect(await screen.findByText('間隔 null')).toBeInTheDocument()
    view.rerender({ sections: [probe], perfSampleIntervalSeconds: 60 })
    expect(await screen.findByText('間隔 60')).toBeInTheDocument()
  })

  it('見出しに、区画から知らされた紐付くインシデントの件数を出す（PR F）', async () => {
    setHash(`#/entity/${VC}/host-10`)
    const reported: { report?: EntitySectionProps['reportCount'] } = {}
    const sections: EntitySection[] = [{
      id: 'incidents', title: 'インシデント', appliesTo: historySection,
      render: ({ reportCount }) => { reported.report = reportCount; return <p>区画</p> },
    }]
    renderPanel({ sections })
    await answer(0, jsonResponse(summary()))
    const facts = screen.getByRole('group', { name: '対象の情報' })
    expect(within(facts).getByText('紐付くインシデント').nextSibling).toHaveTextContent('—')
    act(() => reported.report?.('incidents', 3))
    expect(within(facts).getByText('紐付くインシデント').nextSibling).toHaveTextContent('3 件')
    act(() => reported.report?.('incidents', 3, true))
    expect(within(facts).getByText('紐付くインシデント').nextSibling).toHaveTextContent('3 件（更新失敗・前回値）')
  })

  it('見出しの消えた時刻を区画に渡す（関係の区画が、消えた対象の影響範囲を読まないため）', async () => {
    const probe: EntitySection = {
      id: 'probe', title: '消えた時刻', appliesTo: historySection,
      render: ({ removedAt }) => <p>消えた {String(removedAt)}</p>,
    }
    setHash(`#/entity/${VC}/host-10`)
    renderPanel({ sections: [probe] })
    await answer(0, jsonResponse(summary({ status: 'absent_at_time' }, { removed_at: '2026-12-08T03:00:00Z' })))
    expect(await screen.findByText('消えた 2026-12-08T03:00:00Z')).toBeInTheDocument()
  })

  it('関係する対象のリンクで別の対象へ移ると、前の対象の関係を出さず、移った先の関係を読む（PR F）', async () => {
    const relations = ENTITY_SECTIONS.filter((s) => s.id === 'relations')
    const impact = (target: Record<string, unknown>, groups: unknown[]) => ({
      target, at: '2026-12-09T00:00:00Z', status: 'ok', recorded_since: '2026-12-01T00:00:00Z',
      last_success_at: '2026-12-09T00:00:00Z', observed_before: null, observed_after: null, groups, changes: null,
    })
    setHash(`#/entity/${VC}/host-10?range=6h`)
    renderPanel({ sections: relations })
    await answer(0, jsonResponse(summary()))
    await waitFor(() => expect(calls).toHaveLength(2))
    expect(calls[1].url).toBe(`/api/inventory/impact?vcenter_id=${VC}&entity_moid=host-10`)
    await answer(1, jsonResponse(impact(
      { moid: 'host-10', entity_type: 'HostSystem', name: 'esx-01' },
      [{ relation: 'vms', items: [{ moid: 'vm-20', entity_type: 'VirtualMachine', name: 'guest-1', removed: false }], total: 1 }],
    )))
    const link = await screen.findByRole('link', { name: 'guest-1' })
    expect(link).toHaveAttribute('href', `#/entity/${VC}/vm-20?range=6h`)

    navigate(link.getAttribute('href')!)
    // 移った直後（見出しが届く前）から、前の対象の関係は出さない
    expect(screen.queryByRole('link', { name: 'guest-1' })).not.toBeInTheDocument()
    await answer(2, jsonResponse(summary({}, { moid: 'vm-20', entity_type: 'VirtualMachine', name: 'guest-1' })))
    await waitFor(() => expect(calls).toHaveLength(4))
    expect(calls[3].url).toBe(`/api/inventory/impact?vcenter_id=${VC}&entity_moid=vm-20`)
    await answer(3, jsonResponse(impact(
      { moid: 'vm-20', entity_type: 'VirtualMachine', name: 'guest-1' },
      [{ relation: 'hosts', items: [{ moid: 'host-10', entity_type: 'HostSystem', name: 'esx-01', removed: false }], total: 1 }],
    )))
    expect(await screen.findByRole('link', { name: 'esx-01' })).toHaveAttribute('href', `#/entity/${VC}/host-10?range=6h`)
    expect(heading()).toHaveTextContent('対象の詳細: guest-1（VM）')
  })

  it('「戻る」で onBack を呼ぶ', async () => {
    setHash(`#/entity/${VC}/host-10`)
    const { onBack } = renderPanel()
    await answer(0, jsonResponse(summary()))
    fireEvent.click(screen.getByRole('button', { name: '戻る' }))
    expect(onBack).toHaveBeenCalledTimes(1)
  })

  it('隠れている間は読み込まず、表示に戻ったら読み直す', async () => {
    setHash(`#/entity/${VC}/host-10`)
    const view = renderPanel({ active: false })
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(calls).toHaveLength(0)
    view.rerender({ active: true })
    await answer(0, jsonResponse(summary()))
    expect(heading()).toHaveTextContent('esx-01')

    // 隠れて戻ると、表示を残したまま取り直す
    view.rerender({ active: false })
    view.rerender({ active: true })
    await waitFor(() => expect(calls).toHaveLength(2))
    expect(heading()).toHaveTextContent('esx-01')
    expect(screen.queryByText('見出しを読み込み中…')).not.toBeInTheDocument()
  })

  it('隠れている間の URL の変更（ほかのタブ）は読まない', async () => {
    setHash(`#/entity/${VC}/host-10`)
    const view = renderPanel()
    await answer(0, jsonResponse(summary()))
    view.rerender({ active: false })
    navigate('#/events')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(calls).toHaveLength(1)
    expect(heading()).toHaveTextContent('esx-01')
  })

  it('対象を変えた直後に前の対象の応答が届いても表示しない', async () => {
    setHash(`#/entity/${VC}/host-10`)
    renderPanel()
    await waitFor(() => expect(calls).toHaveLength(1))
    navigate(`#/entity/${OTHER_VC}/vm-20`)
    await waitFor(() => expect(calls).toHaveLength(2))
    expect(calls[1].url).toContain(`vcenter_id=${OTHER_VC}`)
    await answer(0, jsonResponse(summary()))
    expect(screen.queryByText(/esx-01/)).not.toBeInTheDocument()
    await answer(1, jsonResponse(summary({ vcenter: { id: OTHER_VC, name: 'vc-2' } }, { moid: 'vm-20', entity_type: 'VirtualMachine', name: 'guest-1' })))
    expect(heading()).toHaveTextContent('対象の詳細: guest-1（VM）')
  })

  it('入ったとき（表示に戻ったとき・対象を変えたとき）は見出しにフォーカスを移す', async () => {
    setHash(`#/entity/${VC}/host-10`)
    const view = renderPanel({ active: false })
    const outside = document.createElement('button')
    document.body.append(outside)
    outside.focus()
    view.rerender({ active: true })
    expect(heading()).toHaveFocus()
    expect(heading()).toHaveAttribute('tabindex', '-1')

    outside.focus()
    navigate(`#/entity/${VC}/host-11`)
    expect(heading()).toHaveFocus()
    outside.remove()
  })

  describe('見出しの読み直し（パネルが期間を進めたとき）', () => {
    const REMOVED = summary({ status: 'absent_at_time' }, { removed_at: '2026-12-08T03:00:00Z' })
    const impactBody = {
      target: { moid: 'host-10', entity_type: 'HostSystem', name: 'esx-01' }, at: '2026-12-09T00:00:00Z', status: 'ok',
      recorded_since: '2026-12-01T00:00:00Z', last_success_at: '2026-12-09T00:00:00Z', observed_before: null, observed_after: null,
      groups: [{ relation: 'vms', items: [{ moid: 'vm-20', entity_type: 'VirtualMachine', name: 'guest-1', removed: false }], total: 1 }],
      changes: null,
    }

    /** 見出しは ``heads`` を順に返す（尽きたら最後の値。``'fail'`` は 500）。関係は常に同じ影響範囲。 */
    function stubHeads(heads: (Summary | 'fail')[]) {
      const urls: string[] = []
      let next = 0
      vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input)
        urls.push(url)
        if (url.startsWith('/api/entities/summary')) {
          const head = heads[Math.min(next++, heads.length - 1)]
          return head === 'fail' ? jsonResponse({ detail: 'boom' }, 500) : jsonResponse(head)
        }
        return jsonResponse(impactBody)
      }))
      return (prefix: string) => urls.filter((url) => url.startsWith(prefix)).length
    }

    const relations = () => ENTITY_SECTIONS.filter((s) => s.id === 'relations')

    it('開いている間に対象が一覧に戻ったら、自動更新の読み直しで関係を読み、見出しは読み込み中に戻らない', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true })
      const count = stubHeads([REMOVED, summary()])
      setHash(`#/entity/${VC}/host-10`)
      renderPanel({ sections: relations() })
      expect(await screen.findByText(/現在の関係はありません/)).toBeInTheDocument()
      expect(count('/api/inventory/impact')).toBe(0)
      expect(screen.getByText('消えた時刻')).toBeInTheDocument()

      await act(async () => { await vi.advanceTimersByTimeAsync(5 * 60_000) })
      expect(screen.queryByText('見出しを読み込み中…')).not.toBeInTheDocument()
      expect(await screen.findByRole('link', { name: 'guest-1' })).toBeInTheDocument()
      expect(screen.queryByText('消えた時刻')).not.toBeInTheDocument()
      expect(count('/api/entities/summary')).toBe(2)
      expect(count('/api/inventory/impact')).toBe(1)
      expect(heading()).toHaveTextContent('対象の詳細: esx-01（ホスト）')
    })

    it('開いている間に対象が消えたら、自動更新の読み直しで関係の区画が注記に切り替わる', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true })
      const count = stubHeads([summary(), REMOVED])
      setHash(`#/entity/${VC}/host-10`)
      renderPanel({ sections: relations() })
      expect(await screen.findByRole('link', { name: 'guest-1' })).toBeInTheDocument()

      await act(async () => { await vi.advanceTimersByTimeAsync(5 * 60_000) })
      expect(await screen.findByText(/現在の関係はありません/)).toBeInTheDocument()
      expect(screen.queryByRole('link', { name: 'guest-1' })).not.toBeInTheDocument()
      expect(screen.getByText('消えた時刻')).toBeInTheDocument()
      expect(count('/api/entities/summary')).toBe(2)
      // 同じ自動更新で関係の区画も読み直す（見出しと並んで出る）。見出しが消えたと知らせた後は読まない
      expect(count('/api/inventory/impact')).toBe(2)
      await act(async () => { await vi.advanceTimersByTimeAsync(5 * 60_000) })
      expect(count('/api/entities/summary')).toBe(3)
      expect(count('/api/inventory/impact')).toBe(2)
    })

    it('読み直しに失敗しても、前の見出しを残す', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true })
      const count = stubHeads([summary(), 'fail'])
      setHash(`#/entity/${VC}/host-10`)
      renderPanel()
      await waitFor(() => expect(heading()).toHaveTextContent('対象の詳細: esx-01（ホスト）'))
      await act(async () => { await vi.advanceTimersByTimeAsync(5 * 60_000) })
      await waitFor(() => expect(count('/api/entities/summary')).toBe(2))
      expect(await screen.findByText(/^見出しを読み込めませんでした/)).toBeInTheDocument()
      expect(heading()).toHaveTextContent('対象の詳細: esx-01（ホスト）')
      expect(screen.getByRole('group', { name: '対象の情報' })).toHaveTextContent('vc-main')
      expect(screen.queryByText('見出しを読み込み中…')).not.toBeInTheDocument()
    })

    it('自動更新では、見出しと現在の状態の区画を 1 回ずつ読み直し、状態の持ち越しの表示を読み込み中に戻さず更新する', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true })
      vi.setSystemTime(new Date('2026-12-09T06:00:00Z'))
      const urls: string[] = []
      let carried = true
      vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input)
        urls.push(url)
        if (url.startsWith('/api/entities/summary')) return jsonResponse(summary())
        if (url.startsWith('/api/inventory/entity-state-changes')) {
          return jsonResponse({ ...STATE_RECORDING, target: STATE_TARGET, recorded_since: '2026-12-01T00:00:00Z', items: [], total: 0, next_cursor: null })
        }
        const key = new URL(`http://x${url}`).searchParams.get('key')
        const items = key === null ? [{
          key: 'host.connection', key_label: '接続の状態', element: '', value: { connection_state: 'connected' }, truncated: false,
          verified_at: '2026-12-09T05:00:00Z', carried_over: carried,
        }] : []
        return jsonResponse({ ...STATE_RECORDING, target: STATE_TARGET, items })
      }))
      const count = (prefix: string) => urls.filter((url) => url.startsWith(prefix)).length
      setHash(`#/entity/${VC}/host-10?range=6h`)
      renderPanel({ sections: ENTITY_SECTIONS.filter((s) => s.id === 'states') })
      expect(await screen.findByText(/^前回の値（今回は読めませんでした。/)).toBeInTheDocument()
      await act(async () => { await vi.advanceTimersByTimeAsync(1_000) })
      expect(count('/api/entities/summary')).toBe(1)
      expect(count('/api/inventory/entity-states')).toBe(5)
      expect(count('/api/inventory/entity-state-changes')).toBe(2)

      carried = false
      await act(async () => { await vi.advanceTimersByTimeAsync(5 * 60_000) })
      // 読み直しの間も今の状態の表を出したまま（読み込み中に戻らない）
      expect(screen.getByRole('table', { name: '今の状態' })).toBeInTheDocument()
      await waitFor(() => expect(screen.queryByText(/^前回の値（今回は読めませんでした。/)).not.toBeInTheDocument())
      await act(async () => { await vi.advanceTimersByTimeAsync(1_000) })
      expect(screen.queryByText('見出しを読み込み中…')).not.toBeInTheDocument()
      expect(screen.queryByText(/現在の状態を読み込み中/)).not.toBeInTheDocument()
      // 見出しの読み直しで区画を作り直さない（状態の区画は自分の読み直しの 1 回だけ）
      expect(count('/api/entities/summary')).toBe(2)
      expect(count('/api/inventory/entity-states')).toBe(10)
      expect(count('/api/inventory/entity-state-changes')).toBe(4)
    })

    it('開いている間に対象が消えたら、現在の状態の区画は 1 行の注記に切り替わり、その後は状態を読まない', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true })
      vi.setSystemTime(new Date('2026-12-09T06:00:00Z'))
      const urls: string[] = []
      let head = 0
      vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input)
        urls.push(url)
        if (url.startsWith('/api/entities/summary')) return jsonResponse(head++ === 0 ? summary() : REMOVED)
        if (url.startsWith('/api/inventory/entity-state-changes')) {
          return jsonResponse({ ...STATE_RECORDING, target: STATE_TARGET, recorded_since: '2026-12-01T00:00:00Z', items: [], total: 0, next_cursor: null })
        }
        return jsonResponse({ ...STATE_RECORDING, target: STATE_TARGET, items: [] })
      }))
      const count = (prefix: string) => urls.filter((url) => url.startsWith(prefix)).length
      setHash(`#/entity/${VC}/host-10?range=6h`)
      renderPanel({ sections: ENTITY_SECTIONS.filter((s) => s.id === 'states') })
      await act(async () => { await vi.advanceTimersByTimeAsync(1_000) })
      expect(count('/api/inventory/entity-states')).toBe(5)
      expect(count('/api/inventory/entity-state-changes')).toBe(2)

      await act(async () => { await vi.advanceTimersByTimeAsync(5 * 60_000) })
      expect(await screen.findByText(REMOVED_STATES_NOTE)).toBeInTheDocument()
      // 同じ自動更新で区画も並んで読み直す。見出しが消えたと知らせた後は読まない
      const states = count('/api/inventory/entity-states')
      const changes = count('/api/inventory/entity-state-changes')
      expect(states).toBe(10)
      expect(changes).toBe(4)
      await act(async () => { await vi.advanceTimersByTimeAsync(5 * 60_000) })
      expect(count('/api/entities/summary')).toBe(3)
      expect(count('/api/inventory/entity-states')).toBe(states)
      expect(count('/api/inventory/entity-state-changes')).toBe(changes)
    })

    it('見出しの要求は、自動更新で 1 本増え、詳細画面のタブに戻ったときは 1 本だけ、期間の種類を変えても増えない', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true })
      const count = stubHeads([summary()])
      setHash(`#/entity/${VC}/host-10?range=6h`)
      const view = renderPanel()
      await waitFor(() => expect(count('/api/entities/summary')).toBe(1))
      await act(async () => { await vi.advanceTimersByTimeAsync(1_000) })
      expect(count('/api/entities/summary')).toBe(1)

      // 自動更新の間隔ごとに 1 本
      await act(async () => { await vi.advanceTimersByTimeAsync(5 * 60_000) })
      expect(count('/api/entities/summary')).toBe(2)

      // 期間の種類を変えても、見出しは読み直さない（対象は同じ）
      fireEvent.change(screen.getByLabelText('期間'), { target: { value: '24h' } })
      await act(async () => { await vi.advanceTimersByTimeAsync(1_000) })
      expect(count('/api/entities/summary')).toBe(2)

      // 詳細画面のタブを離れて戻ると 1 本（二重にしない）
      view.rerender({ active: false })
      await act(async () => { await vi.advanceTimersByTimeAsync(1_000) })
      view.rerender({ active: true })
      await act(async () => { await vi.advanceTimersByTimeAsync(1_000) })
      expect(count('/api/entities/summary')).toBe(3)

      // ページが隠れて見えるようになったときも 1 本
      act(() => setVisibility('hidden'))
      await act(async () => { await vi.advanceTimersByTimeAsync(1_000) })
      act(() => setVisibility('visible'))
      await act(async () => { await vi.advanceTimersByTimeAsync(1_000) })
      expect(count('/api/entities/summary')).toBe(4)
    })
  })
})
