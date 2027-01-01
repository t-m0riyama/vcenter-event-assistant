import type { ReactNode } from 'react'
import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { apiGet } from '../api'
import { TimeZoneProvider } from '../datetime/TimeZoneProvider'
import { ThemeProvider } from '../theme/ThemeProvider'
import { useMetricsPanelController } from './useMetricsPanelController'

vi.mock('../api', () => ({ apiGet: vi.fn() }))

/**
 * グラフの対象の欄と、選んだ時刻（Issue #548）。
 * `/api/metrics` の応答は本物の `MetricSeriesResponse`（`points` と `total`）の形にする。
 */
const VC = '00000000-0000-4000-8000-000000000001'
const HOST_METRIC = 'host.cpu.usage_pct'
const HOST_MEM = 'host.mem.usage_pct'
const VM_METRIC = 'vm.cpu.ready_pct'
const DS_METRIC = 'datastore.space.used_pct'
/** ホストが別の vCenter（候補の入れ替わりを確かめる）。 */
const VC_B = '00000000-0000-4000-8000-00000000000b'

/** 応答を変えるための値（テストごとに戻す）。 */
let emptyMetrics = new Set<string>()
let extraTotal = 0
let minuteShift = 0

function seriesFor(params: URLSearchParams) {
  const metric = params.get('metric_key')!
  const vcenterId = params.get('vcenter_id') ?? VC
  if (emptyMetrics.has(metric)) return { points: [], total: 0 }
  // 系列ごとに値を変える（隠した系列を最大値から外すことを見分ける）
  const entities = metric.startsWith('vm.')
    ? [['vm-42', 'web-01', 0], ['vm-7', 'db-01', 0]]
    : metric.startsWith('host.')
      ? vcenterId === VC_B ? [['host-5', 'esx-05', 0]] : [['host-2', 'esx-02', 0], ['host-1', 'esx-01', 10]]
      : [['datastore-1', 'ds-01', 0]]
  const moid = params.get('entity_moid')
  const points = entities
    .filter(([m]) => !moid || m === moid)
    .flatMap(([m, name, offset]) => [0, 5].map((minute) => ({
      sampled_at: `2026-12-08T01:${String(minute + minuteShift).padStart(2, '0')}:00Z`,
      value: minute + 1 + Number(offset), entity_name: name, entity_moid: m,
      metric_key: metric, vcenter_id: vcenterId, collector_id: 'vcenter',
    })))
  return { points, total: points.length + extraTotal }
}

function wrapper({ children }: { children: ReactNode }) {
  return <ThemeProvider><TimeZoneProvider>{children}</TimeZoneProvider></ThemeProvider>
}
const metricRequests = () => vi.mocked(apiGet).mock.calls
  .map(([url]) => url).filter((url) => url.startsWith('/api/metrics?'))
const lastParams = () => new URL(metricRequests().at(-1)!, 'http://test').searchParams

beforeEach(() => {
  localStorage.setItem('vea.displayTimeZone', 'UTC')
  emptyMetrics = new Set()
  extraTotal = 0
  minuteShift = 0
  vi.mocked(apiGet).mockReset().mockImplementation(async (path) => {
    if (path.startsWith('/api/metrics/keys')) return { metric_keys: [HOST_METRIC, HOST_MEM, VM_METRIC, DS_METRIC] }
    if (path.startsWith('/api/metrics?')) return seriesFor(new URL(path, 'http://test').searchParams)
    if (path.startsWith('/api/events/event-types')) return { event_types: [] }
    if (path.startsWith('/api/vcenters')) return [{ id: VC, name: 'vc-a' }, { id: VC_B, name: 'vc-b' }]
    return []
  })
})
afterEach(() => localStorage.removeItem('vea.displayTimeZone'))

async function ready({ vcenterId = VC, metric = HOST_METRIC }: { vcenterId?: string; metric?: string } = {}) {
  // onError は外で 1 つだけ作る。描画のたびに作ると、取得に失敗したとき「失敗 → 再描画 → 再取得」が止まらない
  const onError = vi.fn()
  const hook = renderHook(() => useMetricsPanelController(onError, 300), { wrapper })
  await waitFor(() => expect(metricRequests().length).toBeGreaterThan(0))
  await waitFor(() => expect(hook.result.current.loading).toBe(false))
  if (vcenterId) {
    act(() => hook.result.current.setVcenterId(vcenterId))
    await waitFor(() => expect(lastParams().get('vcenter_id')).toBe(vcenterId))
  }
  act(() => hook.result.current.setMetricKey(metric))
  await waitFor(() => expect(lastParams().get('metric_key')).toBe(metric))
  await waitFor(() => expect(hook.result.current.loading).toBe(false))
  return hook
}

describe('グラフの対象の欄（Issue #548）', () => {
  it('vCenter が「すべて」のあいだは選べない（moid は vCenter の中でだけ一意）', async () => {
    const { result } = await ready({ vcenterId: '' })
    expect(result.current.targetChoice).toEqual({ status: 'needs-vcenter', options: [] })
  })

  it('ホストの指標では、読み込んだ系列のホストを名前の順に候補にし、選ぶとそのホストで絞って読み直す', async () => {
    const { result } = await ready()
    await waitFor(() => expect(result.current.targetChoice.status).toBe('ready'))
    expect(result.current.targetChoice.options).toEqual([
      { moid: 'host-1', name: 'esx-01' },
      { moid: 'host-2', name: 'esx-02' },
    ])
    act(() => result.current.selectTarget('host-2'))
    await waitFor(() => expect(lastParams().get('entity_moid')).toBe('host-2'))
    expect(lastParams().get('metric_key')).toBe(HOST_METRIC)
    expect(result.current.entityFilter).toEqual({ moid: 'host-2', name: 'esx-02', kind: 'host' })
    // 絞ったあとも、前の候補を残す（ほかのホストへ切り替えられる）
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.targetChoice.options.map((o) => o.moid)).toEqual(['host-1', 'host-2'])
    act(() => result.current.selectTarget(''))
    await waitFor(() => expect(lastParams().get('entity_moid')).toBeNull())
    expect(result.current.entityFilter).toBeNull()
  })

  it('同じ種類の指標へ替えても対象を保ち、種類の違う指標へ替えると外す', async () => {
    const { result } = await ready()
    await waitFor(() => expect(result.current.targetChoice.status).toBe('ready'))
    act(() => result.current.selectTarget('host-1'))
    await waitFor(() => expect(lastParams().get('entity_moid')).toBe('host-1'))
    act(() => result.current.setMetricKey(HOST_MEM))
    await waitFor(() => expect(lastParams().get('metric_key')).toBe(HOST_MEM))
    expect(lastParams().get('entity_moid')).toBe('host-1')
    act(() => result.current.setMetricKey(VM_METRIC))
    await waitFor(() => expect(lastParams().get('metric_key')).toBe(VM_METRIC))
    expect(lastParams().get('entity_moid')).toBeNull()
    expect(result.current.entityFilter).toBeNull()
    // VM の指標では VM が候補になる
    await waitFor(() => expect(result.current.targetChoice.options.map((o) => o.moid)).toEqual(['vm-7', 'vm-42']))
  })

  it('同じ種類のほかの指標へ替えて点が 0 件なら、前の指標の候補を残さない', async () => {
    emptyMetrics = new Set([HOST_MEM])
    const { result } = await ready()
    await waitFor(() => expect(result.current.targetChoice.options).toHaveLength(2))
    act(() => result.current.setMetricKey(HOST_MEM))
    await waitFor(() => expect(lastParams().get('metric_key')).toBe(HOST_MEM))
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.targetChoice).toMatchObject({ status: 'ready', options: [] })
  })

  it('vCenter を替えると、替えた先の vCenter の候補に入れ替える', async () => {
    const { result } = await ready()
    await waitFor(() => expect(result.current.targetChoice.options.map((o) => o.moid)).toEqual(['host-1', 'host-2']))
    act(() => result.current.setVcenterId(VC_B))
    await waitFor(() => expect(lastParams().get('vcenter_id')).toBe(VC_B))
    await waitFor(() => expect(result.current.targetChoice.options).toEqual([{ moid: 'host-5', name: 'esx-05' }]))
  })

  it('点が表示の上限で切れているときは、候補が一部だと示す', async () => {
    const { result } = await ready()
    await waitFor(() => expect(result.current.targetChoice.options).toHaveLength(2))
    expect(result.current.targetChoice.partial).toBeFalsy()
    extraTotal = 100
    act(() => result.current.setMetricKey(HOST_MEM))
    await waitFor(() => expect(result.current.metricTotal).toBe(104))
    await waitFor(() => expect(result.current.targetChoice.partial).toBe(true))
  })

  it('データストアの指標では選べない（対象の絞り込みは VM とホストだけ）', async () => {
    const { result } = await ready({ metric: DS_METRIC })
    expect(result.current.targetChoice).toEqual({ status: 'unsupported-metric', options: [] })
  })

  it('タイムラインから写したホストを、ホストの指標で絞る。候補に無くても選択肢に出す', async () => {
    const { result } = await ready()
    act(() => {
      result.current.applyTimelineCondition({
        from: '2026-12-08T01:00:00.000Z', to: '2026-12-08T01:30:00.000Z', vcenterId: VC,
        entity: 'esx-09', entityMoid: 'host-9', anchor: null,
      })
    })
    await waitFor(() => expect(lastParams().get('entity_moid')).toBe('host-9'))
    expect(result.current.targetChoice.options).toContainEqual({ moid: 'host-9', name: 'esx-09' })
  })
})

describe('グラフで選んだ時刻（Issue #548）', () => {
  it('選んだ時刻は、vCenter・指標・対象・期間を替えると外す。読み直し（自動更新）では保つ', async () => {
    const { result } = await ready()
    const t = Date.parse('2026-12-08T01:05:00Z')
    act(() => result.current.pickTime(t))
    expect(result.current.pickedTimeMs).toBe(t)
    const before = metricRequests().length
    act(() => result.current.runMetricsAutoRefresh())
    await waitFor(() => expect(metricRequests()).toHaveLength(before + 1))
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.pickedTimeMs).toBe(t)
    // 自動更新 1 回で、系列は 1 回だけ取りに行く
    await new Promise((r) => setTimeout(r, 30))
    expect(metricRequests()).toHaveLength(before + 1)

    act(() => result.current.setMetricKey(HOST_MEM))
    expect(result.current.pickedTimeMs).toBeNull()
    // 元の指標に戻しても、前に選んだ時刻は戻らない（隠すだけでなく、選択そのものを外す）。
    await waitFor(() => expect(result.current.loading).toBe(false))
    act(() => result.current.setMetricKey(HOST_METRIC))
    await waitFor(() => expect(lastParams().get('metric_key')).toBe(HOST_METRIC))
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.pickedTimeMs).toBeNull()
    act(() => result.current.setMetricKey(HOST_MEM))
    await waitFor(() => expect(result.current.loading).toBe(false))

    act(() => result.current.pickTime(t))
    await waitFor(() => expect(result.current.targetChoice.status).toBe('ready'))
    act(() => result.current.selectTarget('host-1'))
    expect(result.current.pickedTimeMs).toBeNull()

    act(() => result.current.pickTime(t))
    act(() => result.current.applyRollingPreset(6 * 3_600_000))
    expect(result.current.pickedTimeMs).toBeNull()
  })

  it('タイムラインからグラフを開き直すと（期間が替わる）、前に選んだ時刻は外す', async () => {
    type Replay = Parameters<typeof useMetricsPanelController>[2]
    const hook = renderHook(
      ({ replay }: { replay: Replay }) => useMetricsPanelController(vi.fn(), 300, replay),
      { wrapper, initialProps: { replay: null as Replay } },
    )
    // 点を押せるのは、今の条件の点を読み込んだあと（最大値が出ている）。
    await waitFor(() => expect(hook.result.current.chartPeak).not.toBeNull())
    const t = Date.parse('2026-12-08T01:05:00Z')
    act(() => hook.result.current.pickTime(t))
    expect(hook.result.current.pickedTimeMs).toBe(t)
    hook.rerender({
      replay: {
        focus: { from: '2026-12-08T02:00:00.000Z', to: '2026-12-08T03:00:00.000Z', vcenterId: hook.result.current.vcenterId },
        nonce: 1,
      },
    })
    await waitFor(() => expect(hook.result.current.loading).toBe(false))
    expect(hook.result.current.pickedTimeMs).toBeNull()
  })

  it('直近 N 時間の自動更新で X 軸の範囲が進み、選んだ時刻が範囲の外に出たら、選んだ時刻を外す', async () => {
    const { result } = await ready()
    const t = Date.parse('2026-12-08T01:00:00Z')
    act(() => result.current.pickTime(t))
    expect(result.current.pickedTimeMs).toBe(t)
    // 点が 01:10〜01:15 に進む（01:00 は範囲の外）
    minuteShift = 10
    const before = metricRequests().length
    act(() => result.current.runMetricsAutoRefresh())
    await waitFor(() => expect(metricRequests()).toHaveLength(before + 1))
    await waitFor(() => expect(result.current.loading).toBe(false))
    await waitFor(() => expect(result.current.pickedTimeMs).toBeNull())
    // 範囲が戻っても、外した時刻は戻さない
    minuteShift = 0
    act(() => result.current.runMetricsAutoRefresh())
    await waitFor(() => expect(result.current.loading).toBe(false))
    await new Promise((r) => setTimeout(r, 30))
    expect(result.current.pickedTimeMs).toBeNull()
  })

  it('最大値の時刻は、表示している系列の最大の点の時刻。隠した系列は使わない', async () => {
    const { result } = await ready()
    await waitFor(() => expect(result.current.chartPeak).not.toBeNull())
    // esx-01（host-1）の 01:05 が 16 で最大
    expect(result.current.chartPeak).toMatchObject({ tMs: Date.parse('2026-12-08T01:05:00Z'), value: 16 })
    const host1 = result.current.chartModel.metricSeries.find((s) => s.moid === 'host-1')!
    act(() => result.current.onMetricsLegendClick({ dataKey: host1.dataKey } as never))
    await waitFor(() => expect(result.current.chartPeak).toMatchObject({ value: 6 }))
    expect(result.current.chartPeak?.tMs).toBe(Date.parse('2026-12-08T01:05:00Z'))
  })

  it('vCenter を替えて読み込みが失敗したら、前の vCenter の最大値を今の vCenter のものとして出さない', async () => {
    const { result } = await ready()
    await waitFor(() => expect(result.current.chartPeak).toMatchObject({ value: 16 }))
    // 替えた先の系列の取得だけ失敗させる。前の vCenter の点はグラフに残る。
    const base = vi.mocked(apiGet).getMockImplementation()!
    vi.mocked(apiGet).mockImplementation(async (path, ...rest) => {
      if (path.startsWith('/api/metrics?') && path.includes(VC_B)) throw new Error('boom')
      return base(path, ...rest)
    })
    act(() => result.current.setVcenterId(VC_B))
    await waitFor(() => expect(lastParams().get('vcenter_id')).toBe(VC_B))
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.vcenterId).toBe(VC_B)
    expect(result.current.chartPeak).toBeNull()
    // 残っている前の vCenter の点を押しても、今の vCenter の「選んだ時刻」にはしない。
    act(() => result.current.pickTime(Date.parse('2026-12-08T01:05:00Z')))
    expect(result.current.pickedTimeMs).toBeNull()
    // あとで今の vCenter の読み込みが成功しても、前の vCenter の点を押した時刻は出てこない（押した時点で受け付けない）。
    vi.mocked(apiGet).mockImplementation(base)
    act(() => result.current.runMetricsAutoRefresh())
    await waitFor(() => expect(result.current.chartPeak).not.toBeNull())
    expect(result.current.pickedTimeMs).toBeNull()
  })
})

describe('点が欠けたことの知らせ（Issue #563）', () => {
  const NEWER = '点が多いため、新しい側を表示していません。'
  const clearRange = { fromDate: '', fromTime: '', toDate: '', toTime: '' }

  it('条件に合う点が取得した点と同じ数なら出さず、多いと出す。対象を絞ると文が変わる', async () => {
    const hook = await ready()
    expect(hook.result.current.truncationNotice).toBeNull()
    extraTotal = 1
    act(() => hook.result.current.reloadMetricsSeries())
    await waitFor(() => expect(hook.result.current.truncationNotice)
      .toBe(`${NEWER}期間を短くするか、対象を 1 つに絞ってください。`))
    act(() => hook.result.current.selectTarget('host-1'))
    await waitFor(() => expect(hook.result.current.truncationNotice).toBe(`${NEWER}期間を短くしてください。`))
  })

  it('読めない点を除いて点が減っただけなら、点が多いとは知らせない', async () => {
    const answer = vi.mocked(apiGet).getMockImplementation()!
    vi.mocked(apiGet).mockImplementation(async (path) => {
      const data = await answer(path)
      if (!path.startsWith('/api/metrics?')) return data
      const { points, total } = data as ReturnType<typeof seriesFor>
      return { points: points.map((p, i) => (i === 0 ? { ...p, value: null } : p)), total }
    })
    const hook = await ready()
    await waitFor(() => expect(hook.result.current.points.length).toBe(hook.result.current.metricTotal! - 1))
    expect(hook.result.current.truncationNotice).toBeNull()
  })

  it('データストアの指標では、対象を絞ることを勧めない', async () => {
    extraTotal = 1
    const hook = await ready({ metric: DS_METRIC })
    await waitFor(() => expect(hook.result.current.truncationNotice).toBe(`${NEWER}期間を短くしてください。`))
  })

  it('再読み込みの間も、同じ条件の点が残っている間は出したままにする', async () => {
    extraTotal = 1
    const hook = await ready()
    await waitFor(() => expect(hook.result.current.truncationNotice).not.toBeNull())
    const answer = vi.mocked(apiGet).getMockImplementation()!
    let respond = () => {}
    const held = new Promise<void>((resolve) => { respond = resolve })
    vi.mocked(apiGet).mockImplementation(async (path) => {
      if (path.startsWith('/api/metrics?')) await held
      return answer(path)
    })
    act(() => hook.result.current.reloadMetricsSeries())
    await waitFor(() => expect(hook.result.current.loading).toBe(true))
    expect(hook.result.current.truncationNotice).not.toBeNull()
    respond()
    await waitFor(() => expect(hook.result.current.loading).toBe(false))
  })

  it('期間を消すと、期間の指定を勧める文に変わる。取得に失敗して前の点が残ったら、前の点の文のままにする', async () => {
    extraTotal = 1
    const hook = await ready()
    await waitFor(() => expect(hook.result.current.truncationNotice).toContain(NEWER))
    const answer = vi.mocked(apiGet).getMockImplementation()!
    vi.mocked(apiGet).mockImplementation(async (path) => {
      if (path.startsWith('/api/metrics?')) throw new Error('failed')
      return answer(path)
    })
    const before = metricRequests().length
    act(() => hook.result.current.onGraphRangeFieldsChange(clearRange))
    await waitFor(() => expect(metricRequests().length).toBeGreaterThan(before))
    expect(lastParams().has('from')).toBe(false)
    await waitFor(() => expect(hook.result.current.loading).toBe(false))
    expect(hook.result.current.truncationNotice).toContain(NEWER)

    vi.mocked(apiGet).mockImplementation(answer)
    act(() => hook.result.current.reloadMetricsSeries())
    await waitFor(() => expect(hook.result.current.truncationNotice)
      .toBe('点が多いため、新しい側を表示していません。期間を指定してください。'))
  })

  it('指標を替えた先の取得に失敗したら、前の指標の点の知らせを出さない', async () => {
    extraTotal = 1
    const hook = await ready()
    await waitFor(() => expect(hook.result.current.truncationNotice).not.toBeNull())
    const answer = vi.mocked(apiGet).getMockImplementation()!
    vi.mocked(apiGet).mockImplementation(async (path) => {
      if (path.startsWith('/api/metrics?')) throw new Error('failed')
      return answer(path)
    })
    act(() => hook.result.current.setMetricKey(DS_METRIC))
    await waitFor(() => expect(lastParams().get('metric_key')).toBe(DS_METRIC))
    await waitFor(() => expect(hook.result.current.loading).toBe(false))
    expect(hook.result.current.points.length).toBeGreaterThan(0)
    expect(hook.result.current.truncationNotice).toBeNull()
  })
})
