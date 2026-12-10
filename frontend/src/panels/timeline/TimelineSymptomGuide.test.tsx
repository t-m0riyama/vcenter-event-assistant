/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { TimelineSymptomId } from '../../routing/timelineHash'
import { jsonResponse } from '../../test/timelineViewFixtures'
import { symptomTargetKind } from './symptoms'
import { TimelineSymptomGuide } from './TimelineSymptomGuide'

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
  emptyClues?: { notes: string[] } | null
} = {}) {
  const onOpenInMetrics = vi.fn()
  const onWiden = vi.fn()
  const metrics = options.metrics === undefined ? { ...period, vcenterId: VC, entityMoid: 'host-7', entityName: 'esx01' } : options.metrics
  render(
    <TimelineSymptomGuide
      symptom={symptom}
      target={{ kind: symptomTargetKind(metrics?.entityMoid), detailHref: null }}
      onClose={vi.fn()}
      metrics={metrics}
      onOpenInMetrics={onOpenInMetrics}
      emptyClues={options.emptyClues ?? null}
      onWiden={onWiden}
    />,
  )
  return { onOpenInMetrics, onWiden, guide: screen.getByRole('region', { name: '症状の案内' }) }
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

  it('対象の種類に合わない指標は「対象で絞らない」と添えて、対象を渡さずに開く', () => {
    const { guide, onOpenInMetrics } = show('storage', { metrics: { ...period, vcenterId: VC, entityMoid: 'datastore-3', entityName: 'ds01' } })
    const button = within(guide).getByRole('button', { name: '容量の使用率をグラフで開く（対象で絞らない）' })
    fireEvent.click(button)
    expect(onOpenInMetrics.mock.calls[0][0]).not.toHaveProperty('entityMoid')
  })

  it('結果を読み込むまでは押せない', () => {
    const { guide } = show('host-down', { metrics: null })
    for (const button of within(within(guide).getByRole('list', { name: '確かめるメトリクス' })).getAllByRole('button')) {
      expect(button).toBeDisabled()
    }
    expect(guide).toHaveTextContent('読み込むと、同じ期間でグラフを開けます。')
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

describe('症状の案内の、手掛かりが 0 件のとき（Issue #554 の PR2）', () => {
  it('0 件のときだけ、入っていないものと「期間を広げる」を出す', () => {
    const { guide, onWiden } = show('host-down', {
      emptyClues: { notes: ['この条件ではログを読み込んでいません', '平常との比較はならし中'] },
    })
    const empty = within(guide).getByRole('region', { name: '手掛かりが見つからないとき' })
    expect(empty).toHaveTextContent('この条件では、自動で見つけた手掛かりは 0 件でした。')
    expect(within(empty).getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      'この条件ではログを読み込んでいません', '平常との比較はならし中',
    ])
    fireEvent.click(within(empty).getByRole('button', { name: '期間を広げる' }))
    expect(onWiden).toHaveBeenCalledTimes(1)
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
