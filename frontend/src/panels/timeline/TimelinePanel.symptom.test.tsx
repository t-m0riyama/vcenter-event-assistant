/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { TimeZoneProvider } from '../../datetime/TimeZoneProvider'
import { buildTimelineHash, DEFAULT_TIMELINE_CONDITIONS } from '../../routing/timelineHash'
import { emptyViewResponse, installTimelineFetchMock, jsonResponse, VIEW_RESPONSE_EXAMPLE } from '../../test/timelineViewFixtures'
import { ThemeProvider } from '../../theme/ThemeProvider'
import { findSymptom, symptomTimelineHash, symptomView } from './symptoms'
import { TimelinePanel } from './TimelinePanel'

const VC = '11111111-1111-4111-8111-111111111111'

let harness: ReturnType<typeof installTimelineFetchMock>

function show(onNavigate = vi.fn(), options: { snapshots?: unknown[]; setup?: (h: typeof harness) => void } = {}) {
  harness = installTimelineFetchMock({ vcenters: [{ id: VC, name: 'vc-main' }], snapshots: options.snapshots })
  options.setup?.(harness)
  vi.stubGlobal('fetch', vi.fn(harness.fetchMock))
  render(
    <ThemeProvider>
      <TimeZoneProvider>
        <TimelinePanel onError={vi.fn()} onNavigate={onNavigate} />
      </TimeZoneProvider>
    </ThemeProvider>,
  )
  return onNavigate
}

async function answer(index: number) {
  await waitFor(() => expect(harness.calls.length).toBeGreaterThan(index))
  await act(async () => harness.calls[index].resolve(jsonResponse(emptyViewResponse())))
}

/** 行はあるが、自動で見つけた手掛かりが 0 件の結果。 */
const withItems = (overrides: Record<string, unknown> = {}) =>
  emptyViewResponse({ items: VIEW_RESPONSE_EXAMPLE.items, total_items: VIEW_RESPONSE_EXAMPLE.items.length, ...overrides })

async function answerWith(index: number, body: unknown, status = 200) {
  await waitFor(() => expect(harness.calls.length).toBeGreaterThan(index))
  await act(async () => harness.calls[index].resolve(jsonResponse(body, status)))
}

const guideRegion = () => screen.getByRole('region', { name: '症状の案内' })
const emptyRegion = () => within(guideRegion()).queryByRole('region', { name: '手掛かりが見つからないとき' })

/** 見るところは開閉の中にある。開いて一覧を返す。 */
function openChecks(guide: HTMLElement) {
  fireEvent.click(within(guide).getByRole('button', { name: /^見るところ/ }))
  return within(guide).getByRole('list', { name: '見るところ' })
}

afterEach(() => {
  vi.unstubAllGlobals()
  window.history.replaceState(null, '', '/')
})

describe('タイムラインの症状の入口と案内（Issue #554）', () => {
  it('症状から開いていなければ、手掛かりの要約の行に入口を出し、選んだ症状の URL を onNavigate で開く', async () => {
    window.history.replaceState(null, '', '/#/timeline')
    const onNavigate = show()
    await answer(0)
    expect(screen.queryByRole('region', { name: '症状の案内' })).toBeNull()
    const lead = document.querySelector<HTMLElement>('.timeline-lead')!
    fireEvent.click(within(lead).getByRole('button', { name: '症状から調査を始める' }))
    const dialog = screen.getByRole('dialog', { name: '症状から調査を始める' })
    fireEvent.click(within(dialog).getByRole('radio', { name: 'ネットワークがつながらない' }))
    fireEvent.click(within(dialog).getByRole('button', { name: 'タイムラインを開く' }))
    expect(onNavigate).toHaveBeenCalledWith(symptomTimelineHash(findSymptom('network')!, null))
  })

  it('症状の URL で開くと、症状の条件で読み込み、案内と見るところを出し、症状の手掛かりのタブを開く', async () => {
    const target = { vcenterId: VC, moid: 'vm-42', name: 'db-01' }
    window.history.replaceState(null, '', `/${symptomTimelineHash(findSymptom('vm-slow')!, target)}`)
    show()
    await answer(0)
    expect(harness.calls[0].body).toMatchObject({
      vcenter_id: VC, entity: 'db-01', entity_moid: 'vm-42', sources: ['event', 'alert', 'metric'],
    })
    const guide = screen.getByRole('region', { name: '症状の案内' })
    expect(guide).toHaveTextContent('症状「VM が遅い」から調査しています')
    expect(guide).toHaveTextContent('原因は判定していません')
    // 見るところは閉じて始め、開くと出す
    expect(within(guide).queryByRole('list', { name: '見るところ' })).toBeNull()
    expect(within(openChecks(guide)).getAllByRole('listitem').map((li) => li.textContent))
      .toEqual(symptomView(findSymptom('vm-slow')!, 'VirtualMachine').checks.map((c) => c.label))
    // 対象を選んだときは、対象の詳細（状態の変化）へのリンクを出す
    expect(within(guide).getByRole('link', { name: '対象の詳細を開く（状態の変化）' }).getAttribute('href'))
      .toBe(`#/entity/${VC}/vm-42?range=6h`)
    expect(await screen.findByRole('tab', { name: /^初出と平常比較/ })).toHaveAttribute('aria-selected', 'true')
    // 案内があるあいだ、要約の行の入口は出さない（案内の中に「選び直す」入口がある）
    expect(document.querySelector('.timeline-lead')!.querySelector('button.timeline-lead__symptom')).toBeNull()
  })

  it('手掛かりが 0 件なら「期間を前へ広げる」を出し、押すと始まりだけを広げて読み直し、案内は残る。タブの件数と食い違わない', async () => {
    const range = { mode: 'fixed' as const, from: '2026-03-22T00:00:00.000Z', to: '2026-03-22T01:00:00.000Z' }
    window.history.replaceState(null, '', `/${buildTimelineHash({ ...DEFAULT_TIMELINE_CONDITIONS, range }, 'unknown')}`)
    show()
    await answerWith(0, withItems())
    const empty = await within(guideRegion()).findByRole('region', { name: '手掛かりが見つからないとき' })
    expect(within(empty).getByText(/障害パターン・構成変更・初出・平常比較で自動で見つけた手掛かりは 0 件でした/)).toHaveAttribute('role', 'status')
    // 案内が 0 件と言うあいだ、手掛かりのタブの障害・変更・初出と平常比較に 1 以上の件数は出ない
    expect(screen.getByRole('tab', { name: /^検知と変更/ }).getAttribute('aria-label')).not.toMatch(/障害 [1-9]|変更 [1-9]/)
    expect(screen.getByRole('tab', { name: /^初出と平常比較/ }).getAttribute('aria-label')).not.toMatch(/[1-9] 件/)
    fireEvent.click(within(empty).getByRole('button', { name: '期間を前へ広げる' }))
    await waitFor(() => expect(harness.calls).toHaveLength(2))
    // 終わりはそのまま、始まりだけを前へ（1 時間 → 2 時間）
    expect(harness.calls[1].body).toMatchObject({ from: '2026-03-21T23:00:00.000Z', to: '2026-03-22T01:00:00.000Z' })
    expect(window.location.hash).toContain('symptom=unknown')
    expect(guideRegion()).toBeInTheDocument()
  })

  it('一覧も空なら、案内には広げるボタンを出さず、一覧の「期間を広げる」を指す', async () => {
    window.history.replaceState(null, '', `/${symptomTimelineHash(findSymptom('unknown')!, null)}`)
    show()
    await answerWith(0, emptyViewResponse())
    const empty = await within(guideRegion()).findByRole('region', { name: '手掛かりが見つからないとき' })
    expect(within(empty).queryByRole('button', { name: /広げる/ })).toBeNull()
    expect(empty).toHaveTextContent('出来事の一覧の「期間を広げる」で、期間を広げられます。')
    expect(screen.getByText('この期間に出来事はありません。')).toBeInTheDocument()
  })

  it('期間が上限の 90 日なら、広げるボタンを出さず「これ以上広げられません」と出す', async () => {
    const range = { mode: 'fixed' as const, from: '2025-12-22T00:00:00.000Z', to: '2026-03-22T00:00:00.000Z' }
    window.history.replaceState(null, '', `/${buildTimelineHash({ ...DEFAULT_TIMELINE_CONDITIONS, range }, 'unknown')}`)
    show()
    await answerWith(0, withItems())
    const empty = await within(guideRegion()).findByRole('region', { name: '手掛かりが見つからないとき' })
    expect(within(empty).queryByRole('button', { name: /広げる/ })).toBeNull()
    expect(empty).toHaveTextContent('これ以上広げられません（期間の上限は 90 日です）。')
  })

  describe('0 件の案内を出さないとき（読み込み中・失敗・条件の変更の直後・保存結果・決まっていない対象）', () => {
    async function showEmpty() {
      window.history.replaceState(null, '', `/${symptomTimelineHash(findSymptom('unknown')!, null)}`)
      show()
      await answerWith(0, withItems())
      await within(guideRegion()).findByRole('region', { name: '手掛かりが見つからないとき' })
    }

    it('同じ条件の読み直しの間は出さず、読み終えたら出す', async () => {
      await showEmpty()
      fireEvent.click(screen.getByRole('button', { name: '更新' }))
      await waitFor(() => expect(harness.calls).toHaveLength(2))
      expect(emptyRegion()).toBeNull()
      await answerWith(1, withItems())
      expect(await within(guideRegion()).findByRole('region', { name: '手掛かりが見つからないとき' })).toBeInTheDocument()
    })

    it('読み込みに失敗したら出さない', async () => {
      await showEmpty()
      fireEvent.click(screen.getByRole('button', { name: '更新' }))
      await answerWith(1, { detail: 'boom' }, 500)
      await waitFor(() => expect(emptyRegion()).toBeNull())
    })

    it('条件を変えた直後（新しい結果の待ち）は、前の結果で出さない', async () => {
      await showEmpty()
      fireEvent.click(within(emptyRegion()!).getByRole('button', { name: '期間を前へ広げる' }))
      expect(emptyRegion()).toBeNull()
      await waitFor(() => expect(harness.calls).toHaveLength(2))
      expect(emptyRegion()).toBeNull()
    })

    it('保存結果を表示している間は出さない', async () => {
      const snapshotId = '00000000-0000-4000-8000-0000000000aa'
      const request = {
        from: '2026-03-10T00:00:00Z', to: '2026-03-10T03:00:00Z', vcenter_id: VC, entity: '', anchor: null, min_score: 40,
        sources: ['event', 'alert'], metric_threshold_cpu_pct: 90, metric_threshold_memory_pct: 88,
        metric_threshold_disk_pct: 75, metric_threshold_network_pct: 75, item_limit: 500,
      }
      const item = {
        snapshot_id: snapshotId, from: request.from, to: request.to, operator_note: '結果つきメモ',
        timestamp_utc: '2026-03-10T03:30:00Z', build_request_payload: { from: request.from, to: request.to, vcenter_id: VC },
        has_result: true, view_request: request,
      }
      window.history.replaceState(null, '', `/${symptomTimelineHash(findSymptom('unknown')!, null)}`)
      show(vi.fn(), {
        snapshots: [item],
        setup: (h) => h.extra.set(`/api/incident-timeline/snapshots/manual/${snapshotId}`, () =>
          jsonResponse({ ...item, result: withItems({ from_utc: request.from, to_utc: request.to }) })),
      })
      await answerWith(0, withItems())
      await within(guideRegion()).findByRole('region', { name: '手掛かりが見つからないとき' })
      fireEvent.click(screen.getByRole('button', { name: /スナップショット/ }))
      fireEvent.click(await screen.findByRole('button', { name: '結果つきメモ' }))
      await screen.findByRole('note', { name: '保存結果を表示中' })
      expect(screen.queryByRole('region', { name: '手掛かりが見つからないとき' })).toBeNull()
    })

    it('対象の名前が moid に決まっていなければ出さない', async () => {
      const conditions = { ...DEFAULT_TIMELINE_CONDITIONS, vcenterId: VC, entity: 'db-01', entityMoid: null }
      window.history.replaceState(null, '', `/${buildTimelineHash(conditions, 'unknown')}`)
      show()
      await answerWith(0, withItems())
      await screen.findByRole('tab', { name: /^検知と変更/ })
      expect(guideRegion()).toBeInTheDocument()
      expect(emptyRegion()).toBeNull()
    })
  })

  describe('0 件のときの、収集していないデータの注記', () => {
    const collectors = (status: string) => ({
      generation: 1, management_enabled: false, reload_required: false,
      collectors: [
        { id: 'builtin.vcenter.events', display_name: 'vCenter Events', status, error: null, data_kinds: ['event'], runs: [] },
      ],
    })

    it('収集の状態を読み込み、手掛かりの元になるコレクタの無効を出す', async () => {
      window.history.replaceState(null, '', `/${symptomTimelineHash(findSymptom('unknown')!, null)}`)
      const urls: string[] = []
      show(vi.fn(), {
        setup: (h) => {
          h.extra.set('/api/plugins/collectors/event-spans', (url) => {
            urls.push(url)
            return jsonResponse({ items: [], total: 0 })
          })
          h.extra.set('/api/plugins/collectors', () => jsonResponse(collectors('disabled')))
          h.extra.set('/api/metrics/catalog', () => jsonResponse({ metrics: [] }))
        },
      })
      await answerWith(0, withItems())
      const empty = await within(guideRegion()).findByRole('region', { name: '手掛かりが見つからないとき' })
      expect(await within(empty).findByText('vCenter Events（イベント）の収集は無効です。')).toBeInTheDocument()
      // 取りきった範囲は、読み込んだ結果の期間で引く
      expect(new URL(urls[0], 'http://x').searchParams.get('from')).toBe('2026-03-22T00:00:00Z')
    })

    it('収集の状態を見る権限が無ければ、注記を出さず、確かめられないことだけを出す', async () => {
      window.history.replaceState(null, '', `/${symptomTimelineHash(findSymptom('unknown')!, null)}`)
      show(vi.fn(), {
        setup: (h) => {
          h.extra.set('/api/plugins/collectors/event-spans', () => jsonResponse({ items: [], total: 0 }))
          h.extra.set('/api/plugins/collectors', () => jsonResponse({ detail: 'forbidden' }, 403))
          h.extra.set('/api/metrics/catalog', () => jsonResponse({ metrics: [] }))
        },
      })
      await answerWith(0, withItems())
      const empty = await within(guideRegion()).findByRole('region', { name: '手掛かりが見つからないとき' })
      expect(await within(empty).findByText('収集の状態は確かめられません。')).toBeInTheDocument()
      expect(within(empty).queryByRole('list', { name: '収集の状態' })).toBeNull()
    })
  })

  it('見るところの項目を押すと、その手掛かりのタブを開いて見出しへ移る', async () => {
    window.history.replaceState(null, '', `/${symptomTimelineHash(findSymptom('vm-slow')!, { vcenterId: VC, moid: 'vm-42', name: 'db-01' })}`)
    show()
    await answerWith(0, withItems())
    await screen.findByRole('tab', { name: /^初出と平常比較/ })
    fireEvent.click(screen.getByRole('tab', { name: /^検知と変更/ }))
    const checks = openChecks(guideRegion())
    fireEvent.click(within(checks).getByRole('button', { name: '自動で見つけた手掛かりの「初出と平常比較」' }))
    expect(screen.getByRole('tab', { name: /^初出と平常比較/ })).toHaveAttribute('aria-selected', 'true')
    expect(document.activeElement).toBe(screen.getByRole('heading', { name: '自動で見つけた手掛かり' }))
  })

  it('手掛かりが 1 件でもあれば、0 件の案内は出さない', async () => {
    window.history.replaceState(null, '', `/${symptomTimelineHash(findSymptom('unknown')!, null)}`)
    show()
    await waitFor(() => expect(harness.calls).toHaveLength(1))
    await act(async () => harness.calls[0].resolve(jsonResponse(emptyViewResponse({
      highlights: { first_signal: null, top_entities: [], new_event_types: [], detected_patterns_total: 1 },
    }))))
    await screen.findByRole('tab', { name: /^検知と変更/ })
    expect(screen.queryByRole('region', { name: '手掛かりが見つからないとき' })).toBeNull()
  })

  it('確かめるメトリクスは、読み込んだ結果の期間・vCenter・対象でグラフを開く', async () => {
    const target = { vcenterId: VC, moid: 'host-7', name: 'esx01' }
    window.history.replaceState(null, '', `/${symptomTimelineHash(findSymptom('host-down')!, target)}`)
    const onOpenInMetrics = vi.fn()
    harness = installTimelineFetchMock({ vcenters: [{ id: VC, name: 'vc-main' }] })
    vi.stubGlobal('fetch', vi.fn(harness.fetchMock))
    render(
      <ThemeProvider>
        <TimeZoneProvider>
          <TimelinePanel onError={vi.fn()} onOpenInMetrics={onOpenInMetrics} />
        </TimeZoneProvider>
      </ThemeProvider>,
    )
    await answer(0)
    const guide = screen.getByRole('region', { name: '症状の案内' })
    fireEvent.click(within(guide).getByRole('button', { name: 'CPU 使用率をグラフで開く（esx01）' }))
    expect(onOpenInMetrics).toHaveBeenCalledWith({
      from: '2026-03-22T00:00:00Z', to: '2026-03-22T01:00:00Z', vcenterId: VC, markerUtc: null,
      metricKey: 'host.cpu.usage_pct', entityMoid: 'host-7', entityName: 'esx01',
    })
  })

  it('VM が遅いでホストを選ぶと、そのホストの負荷の高い VM の区画を見るところに出す', async () => {
    window.history.replaceState(null, '', `/${symptomTimelineHash(findSymptom('vm-slow')!, { vcenterId: VC, moid: 'host-7', name: 'esx-1' })}`)
    show()
    await answer(0)
    expect(openChecks(guideRegion())).toHaveTextContent('負荷の高い VM（このホストの上位の VM）')
  })

  it('対象を選んでいなければ、対象で絞ったときだけの区画を見るところに出さず、詳細のリンクも出さない', async () => {
    window.history.replaceState(null, '', `/${symptomTimelineHash(findSymptom('host-down')!, null)}`)
    show()
    await answer(0)
    const guide = screen.getByRole('region', { name: '症状の案内' })
    expect(openChecks(guide)).not.toHaveTextContent('絞った対象')
    expect(within(guide).queryByRole('link', { name: /対象の詳細/ })).toBeNull()
  })

  it('症状の対象の種類でない対象の URL では、合わないことを添え、対象なしの見るところを出す', async () => {
    window.history.replaceState(null, '', `/${symptomTimelineHash(findSymptom('vm-slow')!, { vcenterId: VC, moid: 'datastore-3', name: 'ds-1' })}`)
    show()
    await answer(0)
    const guide = screen.getByRole('region', { name: '症状の案内' })
    const checks = openChecks(guide)
    expect(guide).toHaveTextContent('絞った対象（データストア）は、この症状で選べる対象（VM・ホスト）ではありません。見るところは、対象を選ばないときのものです。')
    expect(within(checks).getAllByRole('listitem').map((li) => li.textContent))
      .toEqual(symptomView(findSymptom('vm-slow')!, null).checks.map((c) => c.label))
  })

  it('「案内を閉じる」で案内と URL の症状を外し、読み直さない。フォーカスは要約の行の入口へ移す', async () => {
    window.history.replaceState(null, '', `/${symptomTimelineHash(findSymptom('host-down')!, null)}`)
    show()
    await answer(0)
    fireEvent.click(within(screen.getByRole('region', { name: '症状の案内' })).getByRole('button', { name: '案内を閉じる' }))
    expect(screen.queryByRole('region', { name: '症状の案内' })).toBeNull()
    expect(document.activeElement).toBe(document.querySelector('.timeline-lead button.timeline-lead__symptom'))
    await waitFor(() => expect(window.location.hash).not.toContain('symptom'))
    expect(window.location.hash).toContain('range=24h')
    expect(harness.calls).toHaveLength(1)
  })
})

describe('症状を替えたときの案内（Issue #554 の PR2）', () => {
  const PROCEDURES = [
    { pattern_id: 'host-conn-flapping', title: 'ホストの接続の繰り返し', steps: [{ text: '管理ネットワークを確かめる', commands: [] }] },
    { pattern_id: 'ha-failover', title: 'HA のフェイルオーバー', steps: [{ text: 'HA の状態を確かめる', commands: [] }] },
    { pattern_id: 'apd-timeout', title: 'APD のタイムアウト', steps: [{ text: 'パスを確かめる', commands: [] }] },
    { pattern_id: 'pdl', title: 'PDL', steps: [{ text: 'デバイスを確かめる', commands: [] }] },
  ]

  it('手順と見るところを開いた後で別の症状の URL を開くと、閉じて件数を替え、開き直すと新しい症状の手順と項目だけを出す', async () => {
    window.history.replaceState(null, '', `/${symptomTimelineHash(findSymptom('host-down')!, null)}`)
    const procedureCalls: string[] = []
    show(vi.fn(), {
      setup: (h) => h.extra.set('/api/event-patterns/procedures', (url) => {
        procedureCalls.push(url)
        return jsonResponse(PROCEDURES)
      }),
    })
    await answerWith(0, withItems())
    const procedures = () => within(guideRegion()).getByRole('list', { name: '対応手順' })
    fireEvent.click(within(guideRegion()).getByRole('button', { name: '対応手順（4 件）' }))
    await waitFor(() => expect(within(procedures()).getAllByRole('heading').map((h) => h.textContent))
      .toEqual(['ホストの接続の繰り返し', 'HA のフェイルオーバー']))
    openChecks(guideRegion())

    // 「症状から調査を始める」で選んだときと同じく、別の症状の URL を開く。
    // どちらの症状も直近 24 時間・すべての種別なので、読み直さずに症状だけが替わり、案内は同じ部品のまま残る
    window.history.replaceState(null, '', `/${symptomTimelineHash(findSymptom('storage')!, null)}`)
    fireEvent(window, new HashChangeEvent('hashchange'))
    await waitFor(() => expect(guideRegion()).toHaveTextContent('症状「データストアにアクセスできない、容量が足りない」から調査しています'))
    expect(harness.calls).toHaveLength(1)
    const guide = guideRegion()
    const toggle = within(guide).getByRole('button', { name: '対応手順（3 件）' })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(within(guide).queryByRole('list', { name: '対応手順' })).toBeNull()
    expect(within(guide).getByRole('button', { name: /^見るところ/ })).toHaveAttribute('aria-expanded', 'false')
    expect(guide).not.toHaveTextContent('HA のフェイルオーバー')

    fireEvent.click(toggle)
    await waitFor(() => expect(within(procedures()).getAllByRole('heading').map((h) => h.textContent)).toEqual(['APD のタイムアウト', 'PDL']))
    expect(procedureCalls).toHaveLength(2)
    expect(within(openChecks(guide)).getAllByRole('listitem').map((li) => li.textContent))
      .toEqual(symptomView(findSymptom('storage')!, null).checks.map((c) => c.label))
    // 確かめるメトリクスも、新しい症状のものだけ
    expect(within(within(guide).getByRole('list', { name: '確かめるメトリクス' })).getAllByRole('button').map((b) => b.textContent))
      .toEqual(['容量の使用率', 'ディスク遅延'])
  })
})
