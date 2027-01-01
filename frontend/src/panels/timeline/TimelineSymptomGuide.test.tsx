/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { TimelineSymptomId } from '../../routing/timelineHash'
import { jsonResponse } from '../../test/timelineViewFixtures'
import { findSymptom, symptomTargetKind, symptomView } from './symptoms'
import { TimelineSymptomGuide, type SymptomEmptyClues } from './TimelineSymptomGuide'

const VC = '11111111-1111-4111-8111-111111111111'
const period = { from: '2026-03-22T00:00:00Z', to: '2026-03-23T00:00:00Z' }
/** 「異常なし」と読める文。案内のどこにも使わない。 */
const REASSURING = /異常なし|異常はありません|異常が無い|問題ありません|問題なし|正常/

const PROCEDURES = [
  { pattern_id: 'ha-failover', title: 'HA のフェイルオーバー', steps: [{ text: 'HA の状態を確かめる', commands: [] }] },
  { pattern_id: 'apd-timeout', title: 'APD のタイムアウト', steps: [{ text: 'パスを確かめる', commands: [] }] },
  {
    pattern_id: 'host-conn-flapping',
    title: 'ホストの接続の繰り返し',
    steps: [{ text: '管理ネットワークを確かめる', commands: [{ id: 'esxcli-network-nic-list', title: 'NIC の一覧' }] }],
  },
]

function show(symptom: TimelineSymptomId, options: {
  metrics?: { from: string; to: string; vcenterId: string | null; entityMoid: string | null; entityName: string | null } | null
  emptyClues?: Partial<SymptomEmptyClues> | null
} = {}) {
  const onOpenInMetrics = vi.fn()
  const onWiden = vi.fn()
  const onOpenCheck = vi.fn()
  const metrics = options.metrics === undefined ? { ...period, vcenterId: VC, entityMoid: 'host-7', entityName: 'esx01' } : options.metrics
  render(
    <TimelineSymptomGuide
      symptom={symptom}
      target={{ kind: symptomTargetKind(metrics?.entityMoid), detailHref: null }}
      onClose={vi.fn()}
      metrics={metrics}
      onOpenInMetrics={onOpenInMetrics}
      emptyClues={options.emptyClues ? {
        notes: [],
        widen: { kind: 'backward', onWiden },
        collection: { ...period, vcenterId: VC, vcenterCount: 1, sources: ['event', 'alert', 'metric', 'log'] },
        ...options.emptyClues,
      } : null}
      onOpenCheck={onOpenCheck}
    />,
  )
  return { onOpenInMetrics, onWiden, onOpenCheck, guide: screen.getByRole('region', { name: '症状の案内' }) }
}

function stubProcedures(...responses: Array<() => Response>) {
  const fetchMock = vi.fn((input: RequestInfo | URL) => {
    if (!String(input).endsWith('/api/event-patterns/procedures')) return Promise.resolve(new Response('not found', { status: 404 }))
    const next = responses.length > 1 ? responses.shift()! : responses[0]
    return Promise.resolve(next())
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

// 収集の状態の取得は、各テストで差し替えないかぎり 404 で返す
beforeEach(() => vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(new Response('not found', { status: 404 })))))
afterEach(() => vi.unstubAllGlobals())

describe('症状の案内のメトリクス（Issue #554 の PR2）', () => {
  it('症状で確かめるメトリクスを日本語の名前で並べ、押すと読み込んだ期間・vCenter・対象でグラフを開く', () => {
    const { guide, onOpenInMetrics } = show('host-down')
    const list = within(guide).getByRole('list', { name: '確かめるメトリクス' })
    expect(within(list).getAllByRole('button').map((b) => b.getAttribute('aria-label'))).toEqual([
      'CPU 使用率をグラフで開く（esx01）',
      'メモリ使用率をグラフで開く（esx01）',
    ])
    fireEvent.click(within(list).getByRole('button', { name: 'CPU 使用率をグラフで開く（esx01）' }))
    expect(onOpenInMetrics).toHaveBeenCalledWith({
      ...period, vcenterId: VC, markerUtc: null, metricKey: 'host.cpu.usage_pct', entityMoid: 'host-7', entityName: 'esx01',
    })
  })

  it('対象の種類に合わない指標は対象を渡さずに開き、データストアの容量はすべてのデータストアのグラフと添える', () => {
    const { guide, onOpenInMetrics } = show('storage', { metrics: { ...period, vcenterId: VC, entityMoid: 'datastore-3', entityName: 'ds01' } })
    const button = within(guide).getByRole('button', { name: '容量の使用率をグラフで開く（すべてのデータストア）' })
    fireEvent.click(button)
    expect(onOpenInMetrics.mock.calls[0][0]).not.toHaveProperty('entityMoid')
    expect(within(guide).getByRole('button', { name: 'ディスク遅延をグラフで開く（対象で絞らない）' })).toBeInTheDocument()
  })

  it('結果を読み込むまでは押せない', () => {
    const { guide } = show('host-down', { metrics: null })
    for (const button of within(within(guide).getByRole('list', { name: '確かめるメトリクス' })).getAllByRole('button')) {
      expect(button).toBeDisabled()
    }
    expect(guide).toHaveTextContent('メトリクスは、読み込むと同じ期間でグラフを開けます。')
  })

  it('メトリクスの無い症状では欄を出さない', () => {
    const { guide } = show('unknown')
    expect(within(guide).queryByRole('list', { name: '確かめるメトリクス' })).toBeNull()
  })
})

describe('症状の案内の対応手順（Issue #554 の PR2）', () => {
  it('開くと手順を取得し、表の順に手順と診断コマンドの名前を出して、実行はインシデントからと添える。閉じて開き直しても取り直さない', async () => {
    const fetchMock = stubProcedures(() => jsonResponse(PROCEDURES))
    const { guide } = show('host-down')
    const toggle = within(guide).getByRole('button', { name: '対応手順（4 件）' })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(fetchMock).not.toHaveBeenCalled()
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(within(guide).getByText('対応手順を読み込み中…')).toBeInTheDocument()
    const panel = await within(guide).findByRole('list', { name: '対応手順' })
    // 表の順（host-conn-flapping → host-reconnect-failed → ha-failover → nic-link-flapping）。応答に無いものは出さない
    expect(within(panel).getAllByRole('heading').map((h) => h.textContent)).toEqual(['ホストの接続の繰り返し', 'HA のフェイルオーバー'])
    expect(panel).toHaveTextContent('管理ネットワークを確かめる')
    expect(panel).toHaveTextContent('診断コマンド: NIC の一覧')
    expect(guide).toHaveTextContent('診断コマンドの実行は、インシデントの詳細から行います（admin が、サーバーで診断を有効にしているときだけ）。')
    fireEvent.click(toggle)
    expect(within(guide).queryByRole('list', { name: '対応手順' })).toBeNull()
    fireEvent.click(toggle)
    expect(within(guide).getByRole('list', { name: '対応手順' })).toBeInTheDocument()
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('取得に失敗したら理由と再試行を出し、再試行で取り直す', async () => {
    stubProcedures(() => jsonResponse({ detail: 'boom' }, 500), () => jsonResponse(PROCEDURES))
    const { guide } = show('storage')
    fireEvent.click(within(guide).getByRole('button', { name: '対応手順（3 件）' }))
    const alert = await within(guide).findByRole('alert')
    expect(alert).toHaveTextContent('対応手順を取得できませんでした。')
    await act(async () => fireEvent.click(within(guide).getByRole('button', { name: '対応手順を再試行' })))
    const panel = await within(guide).findByRole('list', { name: '対応手順' })
    expect(within(panel).getAllByRole('heading').map((h) => h.textContent)).toEqual(['APD のタイムアウト'])
  })

  it('権限が無いときは、その旨だけを出し、再試行は出さない', async () => {
    stubProcedures(() => jsonResponse({ detail: 'forbidden' }, 403))
    const { guide } = show('host-down')
    fireEvent.click(within(guide).getByRole('button', { name: '対応手順（4 件）' }))
    await waitFor(() => expect(guide).toHaveTextContent('対応手順を見る権限がありません。'))
    expect(within(guide).queryByRole('button', { name: '対応手順を再試行' })).toBeNull()
  })

  it('応答に症状の手順が 1 つも無ければ、その旨を出す', async () => {
    stubProcedures(() => jsonResponse([]))
    const { guide } = show('network')
    fireEvent.click(within(guide).getByRole('button', { name: '対応手順（1 件）' }))
    await waitFor(() => expect(guide).toHaveTextContent('この症状の対応手順は見つかりませんでした。'))
  })

  it('表に手順の無い症状では、欄を出さず、取得もしない', () => {
    const fetchMock = stubProcedures(() => jsonResponse(PROCEDURES))
    const { guide } = show('vm-slow', { metrics: { ...period, vcenterId: VC, entityMoid: 'vm-42', entityName: 'db-01' } })
    expect(within(guide).queryByRole('button', { name: /^対応手順/ })).toBeNull()
    expect(fetchMock).not.toHaveBeenCalled()
  })
})

describe('症状の案内の見るところ', () => {
  it('開閉で出し、行き先のある項目はボタンにして押すと行き先を渡す。行き先の無い項目は文だけ', () => {
    const { guide, onOpenCheck } = show('vm-slow', { metrics: { ...period, vcenterId: VC, entityMoid: 'vm-42', entityName: 'db-01' } })
    const toggle = within(guide).getByRole('button', { name: '見るところ（3 件）' })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    const list = within(guide).getByRole('list', { name: '見るところ' })
    fireEvent.click(within(list).getByRole('button', { name: '出来事の一覧のメトリクスの超過' }))
    expect(onOpenCheck).toHaveBeenCalledWith('list')
    expect(within(list).queryByRole('button', { name: /負荷の高い VM の区画は/ })).toBeNull()
    expect(list).toHaveTextContent('負荷の高い VM の区画は、VM が載っているホストで絞ると出ます')
  })
})

describe('症状の案内の、手掛かりが 0 件のとき（Issue #554 の PR2）', () => {
  it('0 件のときだけ、数えたもの・入っていないもの・「期間を前へ広げる」を出す。短い知らせは status で読み上げる', () => {
    const { guide, onWiden } = show('host-down', {
      emptyClues: { notes: ['この条件ではログを読み込んでいません', '平常との比較はならし中'] },
    })
    const empty = within(guide).getByRole('region', { name: '手掛かりが見つからないとき' })
    expect(within(empty).getByText('この条件では、障害パターン・構成変更・初出・平常比較で自動で見つけた手掛かりは 0 件でした。'))
      .toHaveAttribute('role', 'status')
    expect(empty).toHaveTextContent('最初の兆候と影響の大きい対象は数えていません。')
    expect(within(within(empty).getByRole('list', { name: '手掛かりに入っていないもの' })).getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      'この条件ではログを読み込んでいません', '平常との比較はならし中',
    ])
    fireEvent.click(within(empty).getByRole('button', { name: '期間を前へ広げる' }))
    expect(onWiden).toHaveBeenCalledTimes(1)
    expect(empty).toHaveTextContent('終わりはそのままで、始まりを前へ広げます。')
  })

  it('一覧も空なら一覧の「期間を広げる」を指し、上限なら広げられないことを出す（どちらもボタンは出さない）', () => {
    const list = show('host-down', { emptyClues: { widen: { kind: 'list' } } }).guide
    expect(list).toHaveTextContent('出来事の一覧の「期間を広げる」で、期間を広げられます。')
    expect(within(list).queryByRole('button', { name: /広げる/ })).toBeNull()
    list.parentElement!.remove()
    const limit = show('host-down', { emptyClues: { widen: { kind: 'limit' } } }).guide
    expect(limit).toHaveTextContent('これ以上広げられません（期間の上限は 90 日です）。')
    expect(within(limit).queryByRole('button', { name: /広げる/ })).toBeNull()
  })

  it('収集の状態を読み込み中・失敗（再試行）・注記の順に出す', async () => {
    let fail = true
    const responders: Array<() => Response> = []
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (fail) return new Promise<Response>((resolve) => responders.push(() => {
        resolve(new Response('boom', { status: 500 }))
        return new Response()
      }))
      if (url.startsWith('/api/plugins/collectors/event-spans')) return Promise.resolve(jsonResponse({ items: [], total: 0 }))
      if (url.startsWith('/api/plugins/collectors')) {
        return Promise.resolve(jsonResponse({
          collectors: [{ id: 'builtin.vcenter.events', display_name: 'vCenter Events', status: 'failed', data_kinds: ['event'], runs: [] }],
        }))
      }
      if (url.startsWith('/api/metrics/catalog')) return Promise.resolve(jsonResponse({ metrics: [] }))
      return Promise.resolve(new Response('not found', { status: 404 }))
    }))
    const { guide } = show('unknown', { emptyClues: {} })
    const empty = within(guide).getByRole('region', { name: '手掛かりが見つからないとき' })
    expect(empty).toHaveTextContent('収集の状態を確かめています…')
    await act(async () => { for (const respond of responders.splice(0)) respond() })
    expect(await within(empty).findByText(/収集の状態を取得できませんでした。/)).toBeInTheDocument()
    fail = false
    fireEvent.click(within(empty).getByRole('button', { name: '収集の状態を再試行' }))
    const notes = await within(empty).findByRole('list', { name: '収集の状態' })
    expect(within(notes).getAllByRole('listitem').map((li) => li.textContent)).toEqual(['vCenter Events（イベント）は読み込みに失敗しています。'])
  })

  it('vCenter が 1 つも無ければ、収集の状態を取得せずにそのことを出す', () => {
    const { guide } = show('unknown', { emptyClues: { collection: { ...period, vcenterId: null, vcenterCount: 0, sources: ['event'] } } })
    expect(guide).toHaveTextContent('vCenter が登録されていません。')
    expect(vi.mocked(fetch)).not.toHaveBeenCalled()
  })

  it('0 件でなければ出さない', () => {
    const { guide } = show('host-down')
    expect(within(guide).queryByRole('region', { name: '手掛かりが見つからないとき' })).toBeNull()
  })

  it('案内のどこにも「異常なし」と読める文を使わない（注記のある場合と無い場合）', () => {
    for (const notes of [[], ['この条件ではログを読み込んでいません', 'ログは対象名が無いため集計していません', '構成変更は判定していません']]) {
      const { guide } = show('unknown', { emptyClues: { notes } })
      expect(guide.textContent).not.toMatch(REASSURING)
      guide.parentElement!.remove()
    }
  })
})

describe('症状・対象・期間を替えたとき、前の症状・条件の中身を案内に残さない（Issue #554 の PR2）', () => {
  type Props = Parameters<typeof TimelineSymptomGuide>[0]
  const base = (symptom: TimelineSymptomId, overrides: Partial<Props> = {}): Props => ({
    symptom,
    target: { kind: 'HostSystem', detailHref: null },
    onClose: vi.fn(),
    metrics: { ...period, vcenterId: VC, entityMoid: 'host-7', entityName: 'esx01' },
    onOpenInMetrics: vi.fn(),
    emptyClues: null,
    onOpenCheck: vi.fn(),
    ...overrides,
  })
  const guide = () => screen.getByRole('region', { name: '症状の案内' })
  const headings = () => within(within(guide()).getByRole('list', { name: '対応手順' })).getAllByRole('heading').map((h) => h.textContent)
  const ALL = [...PROCEDURES, { pattern_id: 'pdl', title: 'PDL', steps: [{ text: 'デバイスを確かめる', commands: [] }] }]

  it('手順を開いた後で症状を替えると、手順を閉じて件数を替え、開き直すと新しい症状の手順を取り直す', async () => {
    const fetchMock = stubProcedures(() => jsonResponse(ALL))
    const { rerender } = render(<TimelineSymptomGuide {...base('host-down')} />)
    fireEvent.click(within(guide()).getByRole('button', { name: '対応手順（4 件）' }))
    expect(await within(guide()).findByRole('list', { name: '対応手順' })).toBeInTheDocument()
    expect(headings()).toEqual(['ホストの接続の繰り返し', 'HA のフェイルオーバー'])
    rerender(<TimelineSymptomGuide {...base('storage')} />)
    const toggle = within(guide()).getByRole('button', { name: '対応手順（3 件）' })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(within(guide()).queryByRole('list', { name: '対応手順' })).toBeNull()
    fireEvent.click(toggle)
    await waitFor(() => expect(headings()).toEqual(['APD のタイムアウト', 'PDL']))
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('手順の取得中に症状を替えると、前の症状の応答は捨て、新しい症状の手順だけを出す', async () => {
    const pending: Array<(r: Response) => void> = []
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => String(input).endsWith('/api/event-patterns/procedures')
      ? new Promise<Response>((resolve) => pending.push(resolve))
      : Promise.resolve(new Response('not found', { status: 404 }))))
    const { rerender } = render(<TimelineSymptomGuide {...base('host-down')} />)
    fireEvent.click(within(guide()).getByRole('button', { name: '対応手順（4 件）' }))
    rerender(<TimelineSymptomGuide {...base('storage')} />)
    // 前の要求の応答が、症状を替えた後に届く
    await act(async () => pending[0](jsonResponse(ALL)))
    fireEvent.click(within(guide()).getByRole('button', { name: '対応手順（3 件）' }))
    expect(within(guide()).getByText('対応手順を読み込み中…')).toBeInTheDocument()
    expect(pending).toHaveLength(2)
    await act(async () => pending[1](jsonResponse(ALL)))
    expect(headings()).toEqual(['APD のタイムアウト', 'PDL'])
    expect(guide()).not.toHaveTextContent('HA のフェイルオーバー')
  })

  it('見るところは、症状を替えると閉じ、開き直すと新しい症状の項目を出す。対象を替えたときは開いたまま項目を替える', () => {
    const { rerender } = render(<TimelineSymptomGuide {...base('host-down')} />)
    fireEvent.click(within(guide()).getByRole('button', { name: /^見るところ/ }))
    const items = () => within(within(guide()).getByRole('list', { name: '見るところ' })).getAllByRole('listitem').map((li) => li.textContent)
    expect(items()).toEqual(symptomView(findSymptom('host-down')!, 'HostSystem').checks.map((c) => c.label))
    rerender(<TimelineSymptomGuide {...base('storage')} />)
    const toggle = within(guide()).getByRole('button', { name: /^見るところ/ })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(within(guide()).queryByRole('list', { name: '見るところ' })).toBeNull()
    fireEvent.click(toggle)
    expect(items()).toEqual(symptomView(findSymptom('storage')!, 'HostSystem').checks.map((c) => c.label))
    // 同じ症状で対象を替えたときは、開いたまま、新しい対象の種類の項目にする
    rerender(<TimelineSymptomGuide {...base('storage', {
      target: { kind: 'Datastore', detailHref: null },
      metrics: { ...period, vcenterId: VC, entityMoid: 'datastore-5', entityName: 'ds01' },
    })} />)
    expect(items()).toEqual(symptomView(findSymptom('storage')!, 'Datastore').checks.map((c) => c.label))
  })

  it('確かめるメトリクスは、症状・対象・期間を替えると、新しいものだけで並べて開く', () => {
    const onOpenInMetrics = vi.fn()
    const { rerender } = render(<TimelineSymptomGuide {...base('host-down', { onOpenInMetrics })} />)
    const names = () => within(within(guide()).getByRole('list', { name: '確かめるメトリクス' })).getAllByRole('button').map((b) => b.getAttribute('aria-label'))
    expect(names()).toEqual(['CPU 使用率をグラフで開く（esx01）', 'メモリ使用率をグラフで開く（esx01）'])
    const later = { from: '2026-03-24T00:00:00Z', to: '2026-03-25T00:00:00Z' }
    rerender(<TimelineSymptomGuide {...base('storage', {
      onOpenInMetrics,
      target: { kind: 'Datastore', detailHref: null },
      metrics: { ...later, vcenterId: VC, entityMoid: 'datastore-5', entityName: 'ds01' },
    })} />)
    expect(names()).toEqual([
      '容量の使用率をグラフで開く（すべてのデータストア）', '読み取りの遅延をグラフで開く（すべてのデータストア）',
      '書き込みの遅延をグラフで開く（すべてのデータストア）', 'ディスク遅延をグラフで開く（対象で絞らない）',
    ])
    fireEvent.click(within(guide()).getByRole('button', { name: '容量の使用率をグラフで開く（すべてのデータストア）' }))
    // 新しい期間で、対象で絞らずに開く（前の対象のホストを渡さない）
    expect(onOpenInMetrics).toHaveBeenCalledWith({ ...later, vcenterId: VC, markerUtc: null, metricKey: 'datastore.space.used_pct' })
  })

  it('0 件の案内は、0 件でなくなれば消し、注記と広げ方は新しい条件のものだけを出す', () => {
    const collection = { ...period, vcenterId: null, vcenterCount: 0, sources: ['event' as const] }
    const { rerender } = render(<TimelineSymptomGuide {...base('host-down', {
      emptyClues: { notes: ['この条件ではログを読み込んでいません'], widen: { kind: 'limit' }, collection },
    })} />)
    const empty = () => within(guide()).queryByRole('region', { name: '手掛かりが見つからないとき' })
    expect(empty()).toHaveTextContent('これ以上広げられません')
    rerender(<TimelineSymptomGuide {...base('storage', { emptyClues: { notes: [], widen: { kind: 'list' }, collection } })} />)
    expect(empty()).not.toHaveTextContent('この条件ではログを読み込んでいません')
    expect(empty()).not.toHaveTextContent('これ以上広げられません')
    expect(empty()).toHaveTextContent('出来事の一覧の「期間を広げる」で、期間を広げられます。')
    rerender(<TimelineSymptomGuide {...base('storage')} />)
    expect(empty()).toBeNull()
  })

  describe('収集の状態の注記', () => {
    const OTHER = '22222222-2222-4222-8222-222222222222'
    /** 直近の収集はどちらの vCenter も失敗。`hold` の vCenter の応答は、テストが返すまで待たせる。 */
    function stubCollection(hold: string | null = null) {
      const held: Array<() => void> = []
      const calls: string[] = []
      vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
        const url = String(input)
        calls.push(url)
        const respond = (): Response => {
          if (url.startsWith('/api/plugins/collectors/event-spans')) return jsonResponse({ items: [], total: 0 })
          if (url.startsWith('/api/plugins/collectors')) {
            return jsonResponse({
              collectors: [{
                id: 'builtin.vcenter.events', display_name: 'vCenter Events', status: 'enabled', data_kinds: ['event'],
                runs: [{ vcenter_id: VC, vcenter_name: 'vc-a', status: 'failed' }, { vcenter_id: OTHER, vcenter_name: 'vc-b', status: 'failed' }],
              }],
            })
          }
          if (url.startsWith('/api/metrics/catalog')) return jsonResponse({ metrics: [] })
          return new Response('not found', { status: 404 })
        }
        if (hold && url.startsWith('/api/plugins/collectors/event-spans') && url.includes(`vcenter_id=${hold}`)) {
          return new Promise<Response>((resolve) => held.push(() => resolve(respond())))
        }
        return Promise.resolve(respond())
      }))
      return { held, spans: () => calls.filter((u) => u.startsWith('/api/plugins/collectors/event-spans')) }
    }
    const clues = (vcenterId: string, range = period): SymptomEmptyClues => ({
      notes: [], widen: { kind: 'list' }, collection: { ...range, vcenterId, vcenterCount: 2, sources: ['event'] },
    })
    const notes = () => within(within(guide()).getByRole('list', { name: '収集の状態' })).getAllByRole('listitem').map((li) => li.textContent)
    const FAILED_A = 'vCenter Events（イベント）の直近の収集が失敗しています（vc-a）。'
    const FAILED_B = 'vCenter Events（イベント）の直近の収集が失敗しています（vc-b）。'

    it('vCenter を替えると取り直し、新しい vCenter の注記だけを出す', async () => {
      const { spans } = stubCollection()
      const { rerender } = render(<TimelineSymptomGuide {...base('unknown', { emptyClues: clues(VC) })} />)
      await waitFor(() => expect(notes()).toEqual([FAILED_A]))
      rerender(<TimelineSymptomGuide {...base('unknown', { emptyClues: clues(OTHER) })} />)
      await waitFor(() => expect(notes()).toEqual([FAILED_B]))
      expect(spans()).toHaveLength(2)
    })

    it('期間を替えると取り直し、新しい期間で引く', async () => {
      const { spans } = stubCollection()
      const { rerender } = render(<TimelineSymptomGuide {...base('unknown', { emptyClues: clues(VC) })} />)
      await waitFor(() => expect(notes()).toEqual([FAILED_A]))
      const later = { from: '2026-03-24T00:00:00Z', to: '2026-03-25T00:00:00Z' }
      rerender(<TimelineSymptomGuide {...base('unknown', { emptyClues: clues(VC, later) })} />)
      await waitFor(() => expect(spans()).toHaveLength(2))
      expect(new URL(spans()[1], 'http://x').searchParams.get('from')).toBe(later.from)
    })

    it('取得中に vCenter を替えると、前の vCenter の応答は捨てる', async () => {
      const { held } = stubCollection(VC)
      const { rerender } = render(<TimelineSymptomGuide {...base('unknown', { emptyClues: clues(VC) })} />)
      await waitFor(() => expect(held.length).toBeGreaterThan(0))
      rerender(<TimelineSymptomGuide {...base('unknown', { emptyClues: clues(OTHER) })} />)
      await waitFor(() => expect(notes()).toEqual([FAILED_B]))
      await act(async () => { for (const respond of held.splice(0)) respond() })
      expect(notes()).toEqual([FAILED_B])
    })

    it('同じ期間で症状を替えると、取り直さずに新しい症状の注記にする', async () => {
      const { spans } = stubCollection()
      const { rerender } = render(<TimelineSymptomGuide {...base('unknown', { emptyClues: clues(VC) })} />)
      await waitFor(() => expect(notes()).toEqual([FAILED_A]))
      rerender(<TimelineSymptomGuide {...base('vm-slow', {
        target: { kind: 'VirtualMachine', detailHref: null },
        metrics: { ...period, vcenterId: VC, entityMoid: 'vm-42', entityName: 'db-01' },
        emptyClues: clues(VC),
      })} />)
      expect(notes()).toContain('VM の指標は、既定では、負荷の高いホストの上位の VM だけを記録します。')
      rerender(<TimelineSymptomGuide {...base('unknown', { emptyClues: clues(VC) })} />)
      expect(notes()).toEqual([FAILED_A])
      expect(spans()).toHaveLength(1)
    })
  })
})
