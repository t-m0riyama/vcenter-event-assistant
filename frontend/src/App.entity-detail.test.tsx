/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('./panels/metrics/MetricsPanel', () => ({
  MetricsPanel: () => <div>グラフ</div>,
}))

import App from './App'
import { emptyViewResponse } from './test/timelineViewFixtures'

const VC = '11111111-1111-4111-8111-111111111111'
const ENTITY_HASH = `#/entity/${VC}/host-10`

const storage: Record<string, string> = {}
vi.stubGlobal('localStorage', {
  getItem: vi.fn((key: string) => storage[key] ?? null),
  setItem: vi.fn((key: string, value: string) => { storage[key] = value }),
  clear: vi.fn(() => { for (const key in storage) delete storage[key] }),
  removeItem: vi.fn((key: string) => { delete storage[key] }),
  length: 0,
  key: vi.fn((index: number) => Object.keys(storage)[index] ?? null),
})

function jsonResponse(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } })
}

const summaryBody = {
  target: { moid: 'host-10', entity_type: 'HostSystem', name: 'esx-01', removed_at: null },
  vcenter: { id: VC, name: 'vc-main' },
  status: 'ok',
  last_success_at: '2026-12-09T00:00:00Z',
  recorded_since: '2026-12-01T00:00:00Z',
  last_seen_name: null,
}

function installFetch() {
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url.includes('/api/config')) {
      return Promise.resolve(jsonResponse({ event_retention_days: 7, metric_retention_days: 7, perf_sample_interval_seconds: 300 }))
    }
    if (url.startsWith('/api/entities/summary')) return Promise.resolve(jsonResponse(summaryBody))
    if (url.endsWith('/api/vcenters')) return Promise.resolve(jsonResponse([]))
    if (url.endsWith('/api/incident-timeline/view') && init?.method === 'POST') {
      return Promise.resolve(jsonResponse(emptyViewResponse()))
    }
    return Promise.resolve(new Response('not found', { status: 404 }))
  }))
}

function tabNav(): HTMLElement {
  const el = document.querySelector('nav.tabs')
  if (!el) throw new Error('nav.tabs not found')
  return el as HTMLElement
}

function setHash(hash: string) {
  window.history.replaceState(null, '', `/${hash}`)
}

/** 入口のリンクを押したときと同じく、URL を変えて hashchange（oldURL つき）を送る。 */
function navigate(hash: string) {
  const oldURL = window.location.href
  setHash(hash)
  act(() => {
    window.dispatchEvent(new HashChangeEvent('hashchange', { oldURL, newURL: window.location.href }))
  })
}

async function entityHeading() {
  return await screen.findByRole('heading', { level: 2, name: '対象の詳細: esx-01（ホスト）' }, { timeout: 10_000 })
}

describe('App の対象の詳細', () => {
  beforeEach(() => {
    localStorage.clear()
    installFetch()
  })
  afterEach(() => {
    vi.restoreAllMocks()
    setHash('#/summary')
  })

  it('タブの並びに出さず、表示中はどのタブにも選択の印を付けない', async () => {
    setHash(ENTITY_HASH)
    render(<App />)
    await entityHeading()
    const buttons = within(tabNav()).getAllByRole('button')
    expect(buttons.map((b) => b.textContent?.trim())).not.toContain('対象の詳細')
    for (const button of buttons) expect(button).not.toHaveAttribute('aria-current')
  })

  it('詳細画面からタブを押すと履歴に積む（置き換えない）', async () => {
    setHash('#/events')
    render(<App />)
    await waitFor(() => expect(within(tabNav()).getByRole('button', { name: 'イベント' })).toHaveAttribute('aria-current', 'page'))
    navigate(ENTITY_HASH)
    await entityHeading()

    const replace = vi.spyOn(window.history, 'replaceState')
    const lengthBefore = window.history.length
    expect(window.location.hash).toBe(ENTITY_HASH)
    fireEvent.click(within(tabNav()).getByRole('button', { name: 'ログ' }))
    await waitFor(() => expect(window.location.hash).toBe('#/logs'))
    // replaceState で #/logs にしていない（ハッシュの代入で積んだ）
    expect(replace.mock.calls.some((call) => String(call[2]).endsWith('#/logs'))).toBe(false)
    expect(window.history.length).toBe(lengthBefore + 1)
    await waitFor(() => expect(within(tabNav()).getByRole('button', { name: 'ログ' })).toHaveAttribute('aria-current', 'page'))
  })

  it('タブの画面どうしの切り替えは、今までどおり置き換える', async () => {
    setHash('#/events')
    render(<App />)
    await waitFor(() => expect(within(tabNav()).getByRole('button', { name: 'イベント' })).toHaveAttribute('aria-current', 'page'))
    const replace = vi.spyOn(window.history, 'replaceState')
    fireEvent.click(within(tabNav()).getByRole('button', { name: 'ログ' }))
    await waitFor(() => expect(window.location.hash).toBe('#/logs'))
    expect(replace.mock.calls.some((call) => String(call[2]).endsWith('#/logs'))).toBe(true)
  })

  it('「戻る」は入る直前の画面へ移る。詳細画面の中で対象を移っても、最初に入る前の画面を覚えている', async () => {
    setHash('#/events')
    render(<App />)
    await waitFor(() => expect(within(tabNav()).getByRole('button', { name: 'イベント' })).toHaveAttribute('aria-current', 'page'))
    navigate(ENTITY_HASH)
    await entityHeading()
    navigate(`#/entity/${VC}/host-11`)
    fireEvent.click(await screen.findByRole('button', { name: '戻る' }))
    await waitFor(() => expect(window.location.hash).toBe('#/events'))
    await waitFor(() => expect(within(tabNav()).getByRole('button', { name: 'イベント' })).toHaveAttribute('aria-current', 'page'))
    // 押したボタンは隠れた詳細画面に残るので、フォーカスを移った先へ移す。イベントの画面には h2 が無いので、タブのボタンへ
    await waitFor(() => expect(within(tabNav()).getByRole('button', { name: 'イベント' })).toHaveFocus())
  })

  it('URL を直接開いたときの「戻る」は概要へ移る', async () => {
    setHash(ENTITY_HASH)
    render(<App />)
    await entityHeading()
    const back = screen.getByRole('button', { name: '戻る' })
    back.focus()
    fireEvent.click(back)
    await waitFor(() => expect(window.location.hash).toBe('#/summary'))
    // 移った先のパネル（概要）の見出しへフォーカスを移す
    await waitFor(() => {
      const focused = document.activeElement
      expect(focused?.tagName).toBe('H2')
      expect(focused?.closest('[hidden]')).toBeNull()
      expect(focused?.closest('[data-main-tab-panel="summary"]')).not.toBeNull()
    })
  })

  it('ほかのタブのパネルは、詳細画面の表示中に URL を書き換えない', async () => {
    setHash('#/summary')
    render(<App />)
    for (const name of ['タイムライン', 'インシデント', 'イベント', 'ログ']) {
      fireEvent.click(await within(tabNav()).findByRole('button', { name }))
      await waitFor(() => expect(within(tabNav()).getByRole('button', { name })).toHaveAttribute('aria-current', 'page'))
    }
    // タイムラインは遅延読み込みなので、URL に条件を書くまで待つ
    fireEvent.click(within(tabNav()).getByRole('button', { name: 'タイムライン' }))
    await waitFor(() => expect(window.location.hash).toMatch(/^#\/timeline\?/), { timeout: 10_000 })
    navigate(`${ENTITY_HASH}?range=6h`)
    await entityHeading()
    // 「書き換えられないこと」を確かめるので、待つ合図が無い。ほかのパネルの effect が走りきるだけの時間を置く
    await new Promise((resolve) => setTimeout(resolve, 200))
    expect(window.location.hash).toBe(`${ENTITY_HASH}?range=6h`)
  })
})
