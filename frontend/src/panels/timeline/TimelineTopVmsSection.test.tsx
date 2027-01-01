import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

import { act, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { jsonResponse } from '../../test/timelineViewFixtures'
import { SavedTopVmsSection, TimelineTopVmsSection } from './TimelineTopVmsSection'

const from = '2026-03-22T00:00:00Z'
const to = '2026-03-22T01:00:00Z'
const at = '2026-03-22T00:10:00Z'
const heading = '負荷の高い VM'
const RANKING_NOTE = '記録した値の中で、指標ごとに最大値の高い VM です。ホストの負荷が高いとは限りません。'
const scope = { vcenterId: 'vc-1', hostMoid: 'host-1', timeZone: 'UTC' }
const response = { host_moid: 'host-1', is_host: true, host_peaks: [], metrics: [] }
const peak = (metric_key: string, peak_value: number) => ({ metric_key, peak_value, peak_at_utc: at })

const sectionProps = { ...scope, period: { from, to }, timelineFailed: false }
const vm = { vm_moid: 'vm-1', name: 'app-a', peak_value: 512_000_000, peak_at_utc: at, points: 2 }
const vmResponse = (name: string, host_moid = 'host-1') => ({
  ...response, host_moid, metrics: [{ metric_key: 'vm.cpu.ready_pct', vms: [{ ...vm, name }] }],
})

function renderSection() {
  return render(<TimelineTopVmsSection {...sectionProps} />)
}

describe('TimelineTopVmsSection', () => {
  const fetch = vi.fn()
  beforeEach(() => vi.stubGlobal('fetch', fetch.mockReset()))
  afterEach(() => vi.unstubAllGlobals())

  it('is_host:false の応答では区画を表示しない', async () => {
    let reply!: (response: Response) => void
    fetch.mockImplementation(() => new Promise<Response>((resolve) => { reply = resolve }))
    renderSection()
    await waitFor(() => expect(fetch).toHaveBeenCalled())
    expect(screen.queryByRole('region', { name: heading })).toBeNull()
    await act(async () => reply(jsonResponse({ ...response, is_host: false })))
    expect(screen.queryByRole('region', { name: heading })).toBeNull()
  })

  it.each([
    [[], '表示する VM がありません。ホストのディスク遅延の記録が無いため、この期間は、このコレクタで収集していない可能性があります。'],
    [[peak('host.disk.max_latency_ms', 0)], '表示する VM がありません。この期間は、VM が記録の対象にならなかったか、VM の値がすべて 0 だった可能性があります。'],
  ])('ディスク遅延の記録の有無で空の理由を説明する', async (host_peaks, message) => {
    fetch.mockResolvedValue(jsonResponse({ ...response, host_peaks }))
    renderSection()
    expect(await screen.findByText(message)).toBeVisible()
    expect(screen.queryByText(RANKING_NOTE)).toBeNull()
  })

  it('記録した値の中の上位であることを、今の結果と保存した結果の両方で説明する', async () => {
    fetch.mockResolvedValue(jsonResponse(vmResponse('app-a')))
    const { unmount } = renderSection()
    expect(await screen.findByText(RANKING_NOTE)).toBeVisible()
    unmount()
    render(<SavedTopVmsSection {...scope} data={vmResponse('app-saved')} message="" />)
    expect(screen.getByText(RANKING_NOTE)).toBeVisible()
  })

  it('ホストの最大値と VM の並び・単位・時刻を示す', async () => {
    fetch.mockResolvedValue(jsonResponse({
      ...response,
      host_peaks: [
        peak('host.cpu.ready_pct', 6.25), peak('host.cpu.usage_pct', 91),
        peak('host.disk.max_latency_ms', 32), peak('host.mem.state', 2),
      ],
      metrics: [{ metric_key: 'vm.mem.balloon_bytes', vms: [vm, { ...vm, vm_moid: 'vm-2', name: 'app-b', peak_value: 1000 }] }],
    }))
    renderSection()
    const group = within(await screen.findByRole('region', { name: heading }))
    expect(await group.findByText(/CPU 使用率 91% ／ メモリ状態 軽度の逼迫（soft） ／ CPU Ready 6.25% ／ ディスク遅延 32 ms/)).toBeVisible()
    expect(group.getByRole('heading', { name: 'バルーン' })).toBeVisible()
    const [first, second] = group.getAllByRole('listitem')
    expect(first).toHaveTextContent('app-a 512 MB')
    expect(second).toHaveTextContent('app-b 1 KB')
    expect(first.querySelector('time')).toHaveAttribute('datetime', at)
    expect(group.queryByRole('button')).toBeNull()
  })

  it.each([
    [() => new Response(null, { status: 404 }), 'この vCenter は登録されていません。'],
    [() => new Response(null, { status: 503 }), '負荷の高い VM を読み込めませんでした。'],
    [() => jsonResponse({ ...response, host_peaks: [peak('host.mem.state', 1), { ...peak('host.cpu.ready_pct', 4), peak_at_utc: 'invalid' }] }),
      '負荷の高い VM を読み込めませんでした。'],
  ])('失敗または不正な応答はステータスとして表示する', async (makeResponse, message) => {
    fetch.mockResolvedValue(makeResponse())
    renderSection()
    expect(await screen.findByRole('status')).toHaveTextContent(message)
    expect(screen.queryByRole('region', { name: heading })).toBeNull()
  })

  it('ホストと確定してから結果を表示し、再集計中は同じ対象の結果を保つ', async () => {
    const replies: Array<(response: Response) => void> = []
    fetch.mockImplementation(() => new Promise<Response>((resolve) => replies.push(resolve)))
    const { rerender } = renderSection()
    await waitFor(() => expect(replies).toHaveLength(1))
    expect(screen.queryByRole('region', { name: heading })).toBeNull()
    await act(async () => replies[0](jsonResponse(vmResponse('集計済み VM'))))
    rerender(<TimelineTopVmsSection {...sectionProps} period={null} />)
    expect(screen.getByText(/集計済み VM/)).toBeVisible()
    expect(fetch).toHaveBeenCalledTimes(1)
    rerender(<TimelineTopVmsSection {...sectionProps} hostMoid="host-2" period={null} />)
    expect(screen.queryByRole('region', { name: heading })).toBeNull()
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('期間と対象の切り替えで取り残された応答を表示しない', async () => {
    const replies: Array<(response: Response) => void> = []
    fetch.mockImplementation(() => new Promise<Response>((resolve) => replies.push(resolve)))
    const { rerender } = renderSection()
    await waitFor(() => expect(replies).toHaveLength(1))
    await act(async () => replies[0](jsonResponse(vmResponse('最初の VM'))))

    rerender(<TimelineTopVmsSection {...sectionProps} hostMoid="host-2" />)
    expect(screen.queryByText(/最初の VM/)).toBeNull()
    await waitFor(() => expect(replies).toHaveLength(2))
    const period = { from: to, to: '2026-03-22T02:00:00Z' }
    rerender(<TimelineTopVmsSection {...sectionProps} hostMoid="host-2" period={period} />)
    await waitFor(() => expect(replies).toHaveLength(3))
    rerender(<TimelineTopVmsSection {...sectionProps} hostMoid="host-3" period={period} />)
    await waitFor(() => expect(replies).toHaveLength(4))
    await act(async () => replies[3](jsonResponse(vmResponse('現在の VM', 'host-3'))))
    await act(async () => {
      replies[2](jsonResponse(vmResponse('前のホストの VM', 'host-2')))
      replies[1](jsonResponse(vmResponse('前の期間の VM', 'host-2')))
    })
    expect(screen.getByText(/現在の VM/)).toBeVisible()
    expect(screen.queryByText(/前の(ホスト|期間)の VM/)).toBeNull()
  })

  it('タイムラインの読み込み失敗では短いメッセージだけを表示する', () => {
    render(<TimelineTopVmsSection {...sectionProps} period={null} timelineFailed />)
    expect(screen.getByRole('status')).toHaveTextContent('タイムラインを読み込めなかったため、負荷の高い VM を出せません。')
    expect(screen.queryByRole('region', { name: heading })).toBeNull()
    expect(fetch).not.toHaveBeenCalled()
  })

  it('順位の番号をカード内に置く', async () => {
    fetch.mockResolvedValue(jsonResponse(vmResponse('app-a')))
    renderSection()
    expect(await screen.findByRole('list')).toHaveClass('timeline-top-vms__ranking')
    const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), 'TimelinePanel.css'), 'utf8')
    expect(css).toMatch(/\.timeline-top-vms__ranking\s*\{[^}]*list-style-position:\s*inside;/)
  })

  it('表示タイムゾーンの日本語形式でピーク時刻を表示する', async () => {
    fetch.mockResolvedValue(jsonResponse(vmResponse('app-a')))
    render(<TimelineTopVmsSection {...sectionProps} timeZone="Asia/Tokyo" />)
    expect(await screen.findByText('2026/03/22 9:10:00')).toHaveAttribute('datetime', at)
  })

  it('ホストの要約に区切りを入れる', async () => {
    fetch.mockResolvedValue(jsonResponse({ ...response, host_peaks: [peak('host.cpu.usage_pct', 44)] }))
    renderSection()
    expect(await screen.findByText(/^ホストの期間中の最大値：CPU 使用率 44% ／/)).toBeVisible()
  })

  it('既知の指標を指定順で表示し、未知の指標は最後に置く', async () => {
    fetch.mockResolvedValue(jsonResponse({
      ...response,
      metrics: [
        'vm.extra', 'vm.cpu.costop_pct', 'vm.disk.latency_ms',
        'vm.mem.swapped_bytes', 'vm.mem.balloon_bytes', 'vm.cpu.ready_pct',
      ].map((metric_key) => ({ metric_key, vms: [vm] })),
    }))
    renderSection()
    const group = within(await screen.findByRole('region', { name: heading }))
    expect(group.getAllByRole('heading', { level: 4 }).map((item) => item.textContent)).toEqual([
      'CPU Ready', 'Co-Stop', 'バルーン', 'スワップ', 'ディスク遅延', 'vm.extra',
    ])
  })

  it('% と ms を小数第 2 位までにし、末尾の 0 を省く', async () => {
    fetch.mockResolvedValue(jsonResponse({
      ...response,
      host_peaks: [peak('host.cpu.ready_pct', 6.5625), peak('host.disk.max_latency_ms', 12.3)],
      metrics: ['vm.cpu.ready_pct', 'vm.disk.latency_ms']
        .map((metric_key) => ({ metric_key, vms: [{ ...vm, peak_value: 2.625 }] })),
    }))
    renderSection()
    const group = within(await screen.findByRole('region', { name: heading }))
    expect(group.getByText(/CPU Ready 6\.56% ／ ディスク遅延 12\.3 ms$/)).toBeVisible()
    expect(group.getByText(/^app-a 2\.63%/)).toBeVisible()
    expect(group.getByText(/^app-a 2\.63 ms/)).toBeVisible()
  })
})

describe('SavedTopVmsSection（Issue #578 の PR G2）', () => {
  const fetch = vi.fn()
  beforeEach(() => vi.stubGlobal('fetch', fetch.mockReset()))
  afterEach(() => vi.unstubAllGlobals())

  it('保存した値を出し、API を呼ばない', () => {
    render(<SavedTopVmsSection {...scope} data={vmResponse('app-saved')} message="" />)
    const section = within(screen.getByRole('region', { name: heading }))
    expect(section.getByText('保存の時点の値です。')).toBeInTheDocument()
    expect(section.getByText(/app-saved/)).toBeInTheDocument()
    expect(fetch).not.toHaveBeenCalled()
  })

  it('値が無いときは理由を出す', () => {
    render(<SavedTopVmsSection {...scope} data={null} message="大きさの上限のため入れていません。" />)
    expect(within(screen.getByRole('region', { name: heading })).getByText('大きさの上限のため入れていません。')).toBeInTheDocument()
    expect(fetch).not.toHaveBeenCalled()
  })
})
