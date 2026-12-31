/** @vitest-environment happy-dom */
import { Profiler } from 'react'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { GENERIC_API_ERROR } from '../../api'
import { LogsPanel } from './LogsPanel'
import { NEW_LOG_PATTERN_EXAMPLE } from '../../test/timelineViewFixtures'
import { TimeZoneProvider } from '../../datetime/TimeZoneProvider'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import type { Role } from '../../api/schemas'
import { AUTH_DISABLED_ME, AuthContext } from '../../auth/authContext'
import { INCIDENT_DETAIL, INCIDENT_ID, INCIDENT_LIST, INCIDENT_TITLE } from '../../test/incidentFixtures'
import { parseTimelineHash } from '../../routing/timelineHash'

/** 上のページ切り替え。下にも同じボタンと件数があるので、上に絞って探す。 */
const pager = () => within(screen.getByRole('navigation', { name: 'ページ切り替え（上）' }))

const row = {
  id: 1, vcenter_id: 'vc-1', source_id: 'esxi-1', host: 'esxi.local', log_kind: 'vmkernel',
  file_generation: 'gen-1', byte_offset: 12, occurred_at: null,
  collected_at: '2026-10-02T10:00:00Z', effective_at: '2026-10-02T10:00:00Z', severity: 'error', message: 'Storage error\n stack trace',
}
const response = (data: unknown) => Promise.resolve(new Response(JSON.stringify(data), { status: 200 }))

afterEach(() => { localStorage.removeItem('vea.displayTimeZone'); vi.useRealTimers(); vi.unstubAllGlobals(); window.history.replaceState(null, '', '/') })

function collectorResponse(status: 'failed' | 'ok') {
  return response({ generation: 1, collectors: [{
    id: 'vea.remote.logs', display_name: 'VEA Remote Logs', source: 'external', status: 'enabled',
    error: null, version: '0.2.0', api_version: 1, data_kinds: ['log'], interval_seconds: 60, timeout_seconds: 45,
    runs: [{ vcenter_id: 'vc-1', vcenter_name: 'vcenter8-01', status, collector_version: '0.2.0',
      last_started_at: null, last_success_at: null, last_failure_at: null,
      events_inserted: 0, metrics_inserted: 0, logs_inserted: 0,
      error: status === 'failed' ? 'worker exited before responding: collector execution failed' : null,
    }],
  }] })
}

describe('LogsPanel', () => {
  describe('型ごとの集計', () => {
    const pattern = {
      ...NEW_LOG_PATTERN_EXAMPLE,
      last_utc: '2026-03-22T00:15:00Z',
    }

    const patternPage = (items = [pattern]) => response({ items, total: items.length, truncated: false, pending_count: 0 })
    const busy = () => Promise.resolve(new Response('{}', { status: 503, headers: { 'Retry-After': '1' } }))
    const linkedHash = '#/logs?vcenter_id=vc-1&from=2026-03-22T00:00:00Z&to=2026-03-22T01:00:00Z'

    function renderPatterns({
      linked = true,
      patternKey,
      timeZone = 'UTC',
      patterns = () => response({ items: [pattern], total: 201, truncated: true, pending_count: 4 }),
    }: { linked?: boolean; patternKey?: string; timeZone?: string; patterns?: (params: URLSearchParams) => Promise<Response> } = {}) {
      localStorage.setItem('vea.displayTimeZone', timeZone)
      if (linked) {
        window.history.replaceState(null, '', linkedHash + (patternKey ? `&pattern_key=${encodeURIComponent(patternKey)}` : ''))
      }
      const fetchMock = vi.fn((input: RequestInfo | URL) => {
        const { pathname, searchParams } = new URL(String(input), 'http://test')
        if (pathname === '/api/vcenters') return response([{ id: 'vc-1', name: 'Lab' }, { id: pattern.vcenter_id, name: pattern.vcenter_name }])
        if (pathname === '/api/plugins/collectors') return collectorResponse('ok')
        if (pathname === '/api/logs/patterns') return patterns(searchParams)
        return response({ items: [row], total: 1 })
      })
      vi.stubGlobal('fetch', fetchMock)
      const onError = vi.fn()
      render(<TimeZoneProvider><LogsPanel onError={onError} /></TimeZoneProvider>)
      const requests = (path: string) => fetchMock.mock.calls
        .map(([input]) => new URL(String(input), 'http://test'))
        .filter(({ pathname }) => pathname === path)
      return { requests, patternRequests: () => requests('/api/logs/patterns'), onError }
    }

    const openPatterns = () => fireEvent.click(screen.getByRole('button', { name: '型ごと' }))
    const advance = async (ms: number) => {
      await act(async () => { await vi.advanceTimersByTimeAsync(ms) })
    }

    it('一覧から集計に切り替え、型の行を押すと vCenter と型で絞った一覧を開く', async () => {
      const { requests } = renderPatterns()
      await screen.findByText('Storage error')
      expect(screen.getByRole('button', { name: '一覧' })).toHaveAttribute('aria-pressed', 'true')
      // 認証が無効（既定のコンテキスト）なら、一覧のログの行には「インシデントに追加」が出る（Issue #548）。
      // 本文を閉じた行の中にあるので hidden も数える。
      expect(screen.getAllByRole('button', { name: 'インシデントに追加', hidden: true }).length).toBeGreaterThan(0)
      fireEvent.change(screen.getByLabelText('vCenter'), { target: { value: '' } })
      fireEvent.click(screen.getByRole('button', { name: '型ごと' }))
      const template = await screen.findByRole('button', { name: pattern.template })
      // 型の行には付けない。
      expect(screen.queryByRole('button', { name: 'インシデントに追加', hidden: true })).not.toBeInTheDocument()
      const tr = template.closest('tr')
      const utcFormat = new Intl.DateTimeFormat(undefined, { dateStyle: 'short', timeStyle: 'medium', timeZone: 'UTC' })
      const timestamps = ['2026-03-22T00:10:00Z', '2026-03-22T00:15:00Z', '2026-03-21T00:00:00Z']
      for (const value of ['vmkernel', 'vc-pattern', '3', '警告', ...timestamps.map((at) => utcFormat.format(new Date(at)))]) {
        expect(tr).toHaveTextContent(value)
      }
      expect(screen.getByText(/全 201 個の型のうち.*1 個/)).toBeInTheDocument()
      expect(screen.getByText(/型の計算待ち.*4 件/)).toBeInTheDocument()
      expect(screen.queryByText('Storage error')).not.toBeInTheDocument()
      expect(Object.fromEntries(requests('/api/logs/patterns')[0].searchParams)).toEqual({
        from: '2026-03-22T00:00:00Z', to: '2026-03-22T01:00:00Z',
      })
      fireEvent.click(tr!)
      await screen.findByText('Storage error')
      expect(screen.getByRole('button', { name: '一覧' })).toHaveAttribute('aria-pressed', 'true')
      expect(screen.getByText(/型で絞り込み中/)).toHaveTextContent(pattern.template)
      // 型ごとの表は型で絞らないので、型ごとに戻ったら絞り込み中の表示を出さない
      fireEvent.click(screen.getByRole('button', { name: '型ごと' }))
      expect(screen.queryByText(/型で絞り込み中/)).not.toBeInTheDocument()
      fireEvent.click(screen.getByRole('button', { name: '一覧' }))
      expect(screen.getByText(/型で絞り込み中/)).toHaveTextContent(pattern.template)
      expect(Object.fromEntries(requests('/api/logs').at(-1)!.searchParams)).toMatchObject({
        vcenter_id: pattern.vcenter_id, pattern_key: pattern.pattern_key, offset: '0',
      })
      expect(screen.getByText('絞り込み条件').closest('summary')).toHaveTextContent('型「Storage retry')
      openPatterns()
      await screen.findByRole('table', { name: 'ログの型ごとの集計' })
      expect(requests('/api/logs/patterns').at(-1)!.searchParams.has('pattern_key')).toBe(false)

      fireEvent.click(screen.getByRole('button', { name: '一覧' }))
      fireEvent.click(screen.getByRole('button', { name: '型の絞り込みを解除' }))
      await waitFor(() => {
        const params = requests('/api/logs').at(-1)!.searchParams
        expect(params.has('pattern_key')).toBe(false)
        expect(params.has('vcenter_id')).toBe(false)
      })
      expect(screen.getByLabelText('vCenter')).toHaveValue('')
    })

    it('ログタブが開いた後に受け取った型のリンクを、夏時間の切り替えをまたいでも適用する', async () => {
      const { requests } = renderPatterns({ linked: false, timeZone: 'America/New_York' })
      await screen.findByText('Storage error')
      fireEvent.click(screen.getByRole('button', { name: '型ごと' }))
      const params = new URLSearchParams({
        vcenter_id: pattern.vcenter_id,
        pattern_key: pattern.pattern_key,
        from: '2026-11-01T05:50:00Z',
        to: '2026-11-01T06:10:00Z',
      })
      window.location.hash = `#/logs?${params}`
      await waitFor(() => expect(Object.fromEntries(requests('/api/logs').at(-1)!.searchParams)).toMatchObject(
        Object.fromEntries(params),
      ))
      expect(screen.getByRole('button', { name: '一覧' })).toHaveAttribute('aria-pressed', 'true')
      expect(screen.getByText(/型で絞り込み中/)).toBeInTheDocument()
      await waitFor(() => expect(screen.getByRole('button', { name: 'CSV をダウンロード' })).toBeEnabled())
    })

    it('期間を指定していないときは集計を要求しない', async () => {
      const { requests } = renderPatterns({ linked: false })
      await screen.findByText('Storage error')
      fireEvent.click(screen.getByRole('button', { name: '型ごと' }))
      expect(screen.getByText(/開始と終了を指定/)).toBeInTheDocument()
      expect(requests('/api/logs/patterns')).toHaveLength(0)
    })

    it.each([
      { detail: { code: 'log_pattern_scan_limit' }, limit: true },
      { detail: [{ type: 'datetime_from_date_parsing', loc: ['query', 'from'], msg: 'Input should be a valid datetime or date' }], limit: false },
    ])('422 の理由に合った案内を出す（上限超過 $limit）', async ({ detail, limit }) => {
      const { onError } = renderPatterns({
        patterns: () => Promise.resolve(new Response(JSON.stringify({ detail }), { status: 422 })),
      })
      await screen.findByText('Storage error')
      fireEvent.click(screen.getByRole('button', { name: '型ごと' }))
      if (limit) {
        expect(await screen.findByText(/期間を短くするか、条件を追加して絞り込んでください/)).toBeInTheDocument()
      } else {
        await waitFor(() => expect(onError).toHaveBeenCalledWith('from: 日時の形式（例: 2026-12-07T09:00:00+09:00）で入力してください'))
        expect(screen.queryByText(/期間を短くするか、条件を追加して絞り込んでください/)).not.toBeInTheDocument()
      }
    })
    it.each([true, false])('503 の Retry-After を待って 1 回だけ再試行する（回復 %s）', async (recovers) => {
      const fetchPatterns = vi.fn()
        .mockImplementationOnce(busy)
        .mockImplementationOnce(recovers ? () => patternPage() : busy)
      const { patternRequests } = renderPatterns({ patterns: fetchPatterns })
      await screen.findByText('Storage error')
      vi.useFakeTimers()
      openPatterns()
      await advance(400)
      expect(patternRequests()).toHaveLength(1)
      expect(screen.getByRole('status')).toHaveTextContent('読み込み中')
      await advance(999)
      expect(patternRequests()).toHaveLength(1)
      await advance(1)
      expect(patternRequests()).toHaveLength(2)
      if (recovers) expect(screen.getByRole('button', { name: pattern.template })).toBeInTheDocument()
      else expect(screen.getByText('集計が混み合っています。しばらくしてから再度お試しください。')).toBeInTheDocument()
      await advance(2_000)
      expect(patternRequests()).toHaveLength(2)
    })

    it('本文と接続先IDを続けて入力しても最後の条件だけで集計する', async () => {
      const { patternRequests } = renderPatterns()
      await screen.findByText('Storage error')
      openPatterns()
      await screen.findByRole('button', { name: pattern.template })
      fireEvent.click(screen.getByText('絞り込み条件'))
      const field = screen.getByLabelText('本文（含む）')
      const source = screen.getByLabelText('接続先ID')
      vi.useFakeTimers()
      fireEvent.change(field, { target: { value: 'st' } })
      await advance(100)
      fireEvent.change(field, { target: { value: 'storage' } })
      await advance(100)
      fireEvent.change(source, { target: { value: 'esxi-1' } })
      await advance(399)
      expect(patternRequests()).toHaveLength(1)
      await advance(1)
      expect(patternRequests()).toHaveLength(2)
      expect(Object.fromEntries(patternRequests()[1].searchParams)).toMatchObject({
        source_id: 'esxi-1', message_contains: 'storage',
      })
    })

    it('読み込み中と空の結果を表示し、条件変更後に到着した結果を表示しない', async () => {
      const pending: Array<(result: Response) => void> = []
      const { patternRequests } = renderPatterns({
        patterns: () => new Promise((resolve) => { pending.push(resolve) }),
      })
      await screen.findByText('Storage error')
      openPatterns()
      expect(screen.getByRole('status')).toHaveTextContent('読み込み中')
      await waitFor(() => expect(patternRequests()).toHaveLength(1))
      await act(async () => { pending[0](await patternPage()) })
      expect(screen.getByRole('button', { name: pattern.template })).toBeInTheDocument()

      const field = screen.getByLabelText('本文（含む）')
      fireEvent.change(field, { target: { value: 'older' } })
      expect(screen.queryByRole('button', { name: pattern.template })).not.toBeInTheDocument()
      await waitFor(() => expect(patternRequests()).toHaveLength(2))
      fireEvent.change(field, { target: { value: 'newer' } })
      await act(async () => { pending[1](await patternPage()) })
      expect(screen.queryByRole('button', { name: pattern.template })).not.toBeInTheDocument()
      await waitFor(() => expect(patternRequests()).toHaveLength(3))
      await act(async () => { pending[2](await patternPage([])) })
      expect(screen.getByText('条件に一致する集計済みの型はありません')).toBeInTheDocument()
    })

    it('集計の一般エラーを表示する', async () => {
      const { onError, patternRequests } = renderPatterns({
        patterns: () => Promise.resolve(new Response('{}', { status: 500 })),
      })
      await screen.findByText('Storage error')
      openPatterns()
      await waitFor(() => expect(onError).toHaveBeenCalledWith(GENERIC_API_ERROR))
      expect(patternRequests()).toHaveLength(1)
      expect(screen.queryByText('読み込み中…')).not.toBeInTheDocument()
    })

    it('リンク先の型名の取得を 503 後に再試行し、通常の集計から型キーを外す', async () => {
      const lookup = vi.fn().mockImplementationOnce(busy).mockImplementationOnce(() => patternPage())
      const { patternRequests } = renderPatterns({
        patternKey: pattern.pattern_key,
        patterns: (params) => params.has('pattern_key') ? lookup() : patternPage([]),
      })
      expect(await screen.findByText(pattern.template, { selector: 'code' }, { timeout: 5_000 })).toBeInTheDocument()
      expect(lookup).toHaveBeenCalledTimes(2)
      expect(Object.fromEntries(patternRequests()[0].searchParams)).toEqual({
        vcenter_id: 'vc-1', pattern_key: pattern.pattern_key, from: '2026-03-22T00:00:00Z', to: '2026-03-22T01:00:00Z',
      })
      openPatterns()
      await screen.findByText('条件に一致する集計済みの型はありません')
      expect(patternRequests()).toHaveLength(3)
      expect(patternRequests().at(-1)!.searchParams.has('pattern_key')).toBe(false)
    })

    it.each(['解除', 'vCenter を変更'])('型名を取得できないリンクでキーを表示し、型の指定を外す（%s）', async (action) => {
      const { requests, patternRequests, onError } = renderPatterns({
        patternKey: '0123456789abcdef',
        patterns: () => patternPage([]),
      })
      await screen.findByText('Storage error')
      expect(screen.getByText('型で絞り込み中（キー 01234567…）')).toBeInTheDocument()
      await waitFor(() => expect(patternRequests()).toHaveLength(1))
      if (action === '解除') fireEvent.click(screen.getByRole('button', { name: '型の絞り込みを解除' }))
      else fireEvent.change(screen.getByLabelText('vCenter'), { target: { value: pattern.vcenter_id } })
      const expectedVCenter = action === '解除' ? 'vc-1' : pattern.vcenter_id
      await waitFor(() => {
        const params = requests('/api/logs').at(-1)!.searchParams
        expect(params.has('pattern_key')).toBe(false)
        expect(params.get('vcenter_id')).toBe(expectedVCenter)
      })
      expect(screen.queryByText(/型で絞り込み中/)).not.toBeInTheDocument()
      expect(window.location.hash).not.toContain('pattern_key=')
      expect(window.location.hash).toContain('from=')
      expect(onError).not.toHaveBeenCalledWith(expect.any(String))
    })

  })

  it('clears recovered collection errors on polling without reloading log pages and stops on unmount', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    let status: 'failed' | 'ok' = 'failed'
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes('/api/vcenters')) return response([])
      if (url.includes('/api/plugins')) return collectorResponse(status)
      return response({ items: [row], total: 1 })
    })
    vi.stubGlobal('fetch', fetchMock)
    const { unmount } = render(<TimeZoneProvider><LogsPanel onError={vi.fn()} /></TimeZoneProvider>)
    await screen.findByText(/worker exited before responding/)
    await screen.findByText('Storage error')
    const logRequests = () => fetchMock.mock.calls.filter(([url]) => String(url).startsWith('/api/logs')).length
    const before = logRequests()
    status = 'ok'
    await act(async () => { await vi.advanceTimersByTimeAsync(30_000) })
    expect(screen.queryByLabelText('ログ収集状況')).not.toBeInTheDocument()
    expect(logRequests()).toBe(before)
    const total = fetchMock.mock.calls.length
    unmount()
    await act(async () => { await vi.advanceTimersByTimeAsync(30_000) })
    fireEvent(window, new Event('focus'))
    expect(fetchMock.mock.calls).toHaveLength(total)
  })

  it('refreshes collection errors on focus and keeps saved logs usable when status fetching fails', async () => {
    let fail = true
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes('/api/vcenters')) return response([])
      if (url.includes('/api/plugins')) return fail ? Promise.reject(new Error('offline')) : collectorResponse('ok')
      return response({ items: [row], total: 1 })
    })
    vi.stubGlobal('fetch', fetchMock)
    render(<TimeZoneProvider><LogsPanel onError={vi.fn()} /></TimeZoneProvider>)
    await screen.findByText('Storage error')
    await screen.findByText('収集状況を更新できません: offline')
    expect(screen.getByRole('button', { name: 'CSV をダウンロード' })).toBeEnabled()
    fail = false
    fireEvent(window, new Event('focus'))
    await waitFor(() => expect(screen.queryByLabelText('ログ収集状況')).not.toBeInTheDocument())
    expect(fetchMock.mock.calls.filter(([url]) => String(url).startsWith('/api/logs'))).toHaveLength(1)
  })

  it('pauses collection status requests on another tab and refreshes when returning', async () => {
    let status: 'failed' | 'ok' = 'failed'
    const onError = vi.fn()
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes('/api/vcenters')) return response([])
      if (url.includes('/api/plugins')) return collectorResponse(status)
      return response({ items: [row], total: 1 })
    })
    vi.stubGlobal('fetch', fetchMock)
    const { rerender } = render(<TimeZoneProvider><LogsPanel onError={onError} active /></TimeZoneProvider>)
    await screen.findByText(/worker exited before responding/)
    rerender(<TimeZoneProvider><LogsPanel onError={onError} active={false} /></TimeZoneProvider>)
    const before = fetchMock.mock.calls.length
    fireEvent(window, new Event('focus'))
    expect(fetchMock.mock.calls).toHaveLength(before)
    status = 'ok'
    rerender(<TimeZoneProvider><LogsPanel onError={onError} active /></TimeZoneProvider>)
    await waitFor(() => expect(screen.queryByLabelText('ログ収集状況')).not.toBeInTheDocument())
    expect(fetchMock.mock.calls.filter(([url]) => String(url).startsWith('/api/logs'))).toHaveLength(1)
  })

  it('keeps saved log search usable when the latest collection failed', async () => {
    const onError = vi.fn()
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes('/api/vcenters')) return response([{ id: 'vc-1', name: 'vcenter8-01' }])
      if (url.includes('/api/plugins')) return response({ generation: 1, collectors: [{
        id: 'vea.remote.logs', display_name: 'VEA Remote Logs', source: 'external', status: 'enabled',
        error: null, version: '0.2.0', api_version: 1, data_kinds: ['log'], interval_seconds: 60, timeout_seconds: 45,
        runs: [{ vcenter_id: 'vc-1', vcenter_name: 'vcenter8-01', status: 'failed', collector_version: '0.2.0',
          last_started_at: null, last_success_at: null, last_failure_at: '2026-10-03T00:00:00Z',
          events_inserted: 0, metrics_inserted: 0, logs_inserted: 0, error: 'ValueError: collector execution failed' }],
      }] })
      return response({ items: [row], total: 1 })
    }))
    render(<TimeZoneProvider><LogsPanel onError={onError} /></TimeZoneProvider>)
    await waitFor(() => expect(screen.getByText('Storage error')).toBeInTheDocument())
    expect(screen.getByLabelText('ログ収集状況').closest('details')).toBeNull()
    expect(screen.getByLabelText('ログ収集状況')).toHaveTextContent('保存済みログの検索は引き続き利用できます')
    expect(screen.getByText(/vcenter8-01: ValueError/)).toBeInTheDocument()
    expect(screen.getByText(/期間を広げても、サーバーの過去ログを追加取得/)).toBeInTheDocument()
    expect(onError).not.toHaveBeenCalledWith(expect.any(String))
  })

  it('searches the linked range, displays raw text and unparsed time, and links back to events', async () => {
    window.history.replaceState(null, '', '#/logs?vcenter_id=vc-1&from=2026-10-02T09%3A55%3A25Z&to=2026-10-02T10%3A05%3A25Z')
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes('/api/vcenters')) return response([{ id: 'vc-1', name: 'Lab' }])
      if (url.includes('/api/plugins')) return response({ generation: 1, collectors: [] })
      return response({ items: [row], total: 1 })
    })
    vi.stubGlobal('fetch', fetchMock)
    render(<TimeZoneProvider><LogsPanel onError={vi.fn()} /></TimeZoneProvider>)
    await waitFor(() => expect(screen.getByText('Storage error')).toBeInTheDocument())
    // 重大度はタイムラインと同じ語で出す（Issue #550）。絞り込みと CSV は error のまま。
    expect(within(screen.getByText('Storage error').closest('tr')!).getByText('エラー')).toHaveClass('badge--error')
    expect(screen.getByText('発生時刻未解析（取得時刻）')).toBeInTheDocument()
    expect(screen.getByText('Storage error stack trace', { exact: false, selector: 'pre' })).toBeInTheDocument()
    const url = new URL(String(fetchMock.mock.calls.find(([input]) => String(input).startsWith('/api/logs'))![0]), 'http://test')
    expect(url.searchParams.get('from')).toBe('2026-10-02T09:55:25Z')
    expect(url.searchParams.get('vcenter_id')).toBe('vc-1')
    expect(screen.getByText('同じ期間のイベント').getAttribute('href')).toContain('#/events?')
    fireEvent.click(screen.getByText('絞り込み条件'))
    fireEvent.change(screen.getByLabelText('本文（含む）'), { target: { value: 'Storage' } })
    await waitFor(() => expect(fetchMock.mock.calls.some(([input]) => String(input).includes('message_contains=Storage'))).toBe(true))
  })

  it('summarizes collapsed filters and resets pagination when filters or the range change', async () => {
    localStorage.setItem('vea.displayTimeZone', 'UTC')
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes('/api/vcenters')) return response([{ id: 'vc-1', name: 'Lab' }])
      if (url.includes('/api/plugins')) return response({ generation: 1, collectors: [] })
      return response({ items: [row], total: 101 })
    })
    vi.stubGlobal('fetch', fetchMock)
    render(<TimeZoneProvider><LogsPanel onError={vi.fn()} /></TimeZoneProvider>)
    await waitFor(() => expect(pager().getByText('全 101 件中 1–50 件を表示')).toBeInTheDocument())
    const summary = screen.getByText('絞り込み条件').closest('summary')!
    const details = summary.closest('details')!
    expect(details).not.toHaveAttribute('open')
    expect(summary).toHaveTextContent('開始指定なし ～ 終了指定なし')
    expect(summary).toHaveTextContent('条件なし')

    const lastLogRequest = () => new URL(String(fetchMock.mock.calls.filter(([input]) => String(input).startsWith('/api/logs')).at(-1)![0]), 'http://test')
    fireEvent.click(pager().getByRole('button', { name: '次へ' }))
    await waitFor(() => expect(pager().getByText('全 101 件中 51–100 件を表示')).toBeInTheDocument())
    expect(lastLogRequest().searchParams.get('offset')).toBe('50')
    fireEvent.click(summary)
    expect(details).toHaveAttribute('open')
    fireEvent.change(screen.getByLabelText('接続先ID'), { target: { value: 'esxi-1' } })
    const kindSelect = screen.getByLabelText('ログ種別')
    expect(within(kindSelect).getAllByRole('option').map((o) => o.textContent)).toEqual([
      'すべて', 'vmkernel', 'hostd', 'vpxa', 'vobd', 'fdm', 'vpxd',
    ])
    for (const kind of ['vobd', 'fdm']) {
      fireEvent.change(kindSelect, { target: { value: kind } })
      await waitFor(() => expect(lastLogRequest().searchParams.get('log_kind')).toBe(kind))
    }
    fireEvent.change(kindSelect, { target: { value: 'hostd' } })
    // 選択肢は語で出し、値は英語のまま（Issue #550）
    const severitySelect = screen.getByLabelText('重大度')
    expect(within(severitySelect).getAllByRole('option').map((o) => [(o as HTMLOptionElement).value, o.textContent])).toEqual([
      ['', 'すべて'], ['panic', 'panic'], ['critical', 'クリティカル'], ['error', 'エラー'], ['warning', '警告'],
      ['info', '情報'], ['debug', 'debug'], ['verbose', 'verbose'],
    ])
    fireEvent.change(severitySelect, { target: { value: 'error' } })
    fireEvent.change(screen.getByLabelText('本文（含む）'), { target: { value: 'Storage' } })
    await waitFor(() => expect(lastLogRequest().searchParams.get('message_contains')).toBe('Storage'))
    expect(lastLogRequest().searchParams.get('offset')).toBe('0')
    expect(lastLogRequest().searchParams.get('source_id')).toBe('esxi-1')
    expect(lastLogRequest().searchParams.get('log_kind')).toBe('hostd')
    expect(lastLogRequest().searchParams.get('severity')).toBe('error')
    fireEvent.click(summary)
    expect(details).not.toHaveAttribute('open')
    expect(summary).toHaveTextContent('接続先ID「esxi-1」 · 種別「hostd」 · 重大度「エラー」 · 本文「Storage」')

    await waitFor(() => expect(pager().getByRole('button', { name: '次へ' })).toBeEnabled())
    fireEvent.click(pager().getByRole('button', { name: '次へ' }))
    await waitFor(() => expect(pager().getByText('全 101 件中 51–100 件を表示')).toBeInTheDocument())
    fireEvent.click(summary)
    fireEvent.click(screen.getByRole('button', { name: '過去 24 時間' }))
    await waitFor(() => expect(lastLogRequest().searchParams.has('from')).toBe(true))
    expect(lastLogRequest().searchParams.has('to')).toBe(true)
    expect(lastLogRequest().searchParams.get('offset')).toBe('0')
    expect(summary).not.toHaveTextContent('開始指定なし')
    fireEvent.change(screen.getByLabelText('開始日'), { target: { value: '2026-01-01' } })
    await waitFor(() => expect(lastLogRequest().searchParams.get('from')).toContain('2026-01-01'))
  })

  async function renderPagination() {
    window.history.replaceState(null, '', '#/logs?vcenter_id=vc-1&from=2026-10-02T09%3A55%3A25Z&to=2026-10-02T10%3A05%3A25Z')
    const data = { total: 101 }
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes('/api/vcenters')) return response([{ id: 'vc-1', name: 'Lab' }])
      if (url.includes('/api/plugins')) return response({ generation: 1, collectors: [] })
      return response({ items: [row], total: data.total })
    })
    vi.stubGlobal('fetch', fetchMock)
    render(<TimeZoneProvider><LogsPanel onError={vi.fn()} /></TimeZoneProvider>)
    await pager().findByText('全 101 件中 1–50 件を表示')
    // These controls keep their identity across page updates. Query each only once.
    const pageSize = screen.getByLabelText('表示件数')
    const next = pager().getByRole('button', { name: '次へ' })
    const previous = pager().getByRole('button', { name: '前へ' })
    const status = screen.getByRole('status')
    const lastLogRequest = () => new URL(String(fetchMock.mock.calls.filter(([input]) => String(input).startsWith('/api/logs')).at(-1)![0]), 'http://test')
    const expectPage = async (text: string) => {
      await waitFor(() => expect(status).toHaveTextContent(text))
    }
    return { data, pageSize, next, previous, lastLogRequest, expectPage }
  }

  it('resets pagination and preserves linked filters when selecting a smaller page size', async () => {
    const { pageSize, next, previous, lastLogRequest, expectPage } = await renderPagination()
    expect(pageSize).toHaveValue('50')
    expect(lastLogRequest().searchParams.get('limit')).toBe('50')
    fireEvent.click(next)
    await expectPage('全 101 件中 51–100 件を表示')

    fireEvent.change(pageSize, { target: { value: '20' } })
    await expectPage('全 101 件中 1–20 件を表示')
    expect(lastLogRequest().searchParams.get('limit')).toBe('20')
    expect(lastLogRequest().searchParams.get('offset')).toBe('0')
    expect(lastLogRequest().searchParams.get('vcenter_id')).toBe('vc-1')
    expect(lastLogRequest().searchParams.get('from')).toBe('2026-10-02T09:55:25Z')
    expect(lastLogRequest().searchParams.get('to')).toBe('2026-10-02T10:05:25Z')
    expect(previous).toBeDisabled()
    fireEvent.click(next)
    await expectPage('全 101 件中 21–40 件を表示')
    expect(lastLogRequest().searchParams.get('offset')).toBe('20')
  })

  it('corrects the requested offset when the total shrinks below the selected page size', async () => {
    const { data, pageSize, next, previous, lastLogRequest, expectPage } = await renderPagination()
    fireEvent.change(pageSize, { target: { value: '20' } })
    await expectPage('全 101 件中 1–20 件を表示')
    fireEvent.click(next)
    await expectPage('全 101 件中 21–40 件を表示')

    data.total = 15
    fireEvent.click(next)
    await expectPage('全 15 件中 1–15 件を表示')
    expect(lastLogRequest().searchParams.get('limit')).toBe('20')
    expect(lastLogRequest().searchParams.get('offset')).toBe('0')
    expect(previous).toBeDisabled()
    expect(next).toBeDisabled()
  })

  it('navigates the final page and disables next when a larger page size covers all results', async () => {
    const { pageSize, next, previous, lastLogRequest, expectPage } = await renderPagination()
    fireEvent.change(pageSize, { target: { value: '100' } })
    await expectPage('全 101 件中 1–100 件を表示')
    expect(lastLogRequest().searchParams.get('limit')).toBe('100')
    fireEvent.click(next)
    await expectPage('全 101 件中 101–101 件を表示')
    expect(lastLogRequest().searchParams.get('offset')).toBe('100')
    expect(next).toBeDisabled()
    fireEvent.click(previous)
    await expectPage('全 101 件中 1–100 件を表示')
    expect(lastLogRequest().searchParams.get('offset')).toBe('0')

    fireEvent.change(pageSize, { target: { value: '200' } })
    await expectPage('全 101 件中 1–101 件を表示')
    expect(lastLogRequest().searchParams.get('limit')).toBe('200')
    expect(next).toBeDisabled()
  })

  async function startPageCorrection(total: number) {
    const pending: { params: URLSearchParams; resolve: (value: Response) => void; reject: (reason: Error) => void }[] = []
    const statuses: (string | null)[] = []
    const onError = vi.fn()
    let deferLogs = false
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes('/api/vcenters')) return response([])
      if (url.includes('/api/plugins')) return response({ generation: 1, collectors: [] })
      if (!deferLogs) return response({ items: [row], total: 101 })
      return new Promise<Response>((resolve, reject) => {
        pending.push({ params: new URL(url, 'http://test').searchParams, resolve, reject })
      })
    })
    vi.stubGlobal('fetch', fetchMock)
    render(<TimeZoneProvider><Profiler id="logs" onRender={() => {
      statuses.push(screen.getByRole('status').textContent)
    }}><LogsPanel onError={onError} /></Profiler></TimeZoneProvider>)
    await pager().findByText('全 101 件中 1–50 件を表示')
    fireEvent.change(screen.getByLabelText('表示件数'), { target: { value: '20' } })
    await pager().findByText('全 101 件中 1–20 件を表示')
    fireEvent.click(pager().getByRole('button', { name: '次へ' }))
    await pager().findByText('全 101 件中 21–40 件を表示')
    deferLogs = true
    fireEvent.click(pager().getByRole('button', { name: '次へ' }))
    await waitFor(() => expect(pending).toHaveLength(1))
    expect(pending[0].params.get('offset')).toBe('40')
    statuses.length = 0
    await act(async () => {
      pending[0].resolve(await response({ items: [{ ...row, message: 'Out-of-range response' }], total }))
    })
    await waitFor(() => expect(pending).toHaveLength(2))
    return { pending, statuses, onError }
  }

  it.each([
    { total: 15, offset: '0', text: '全 15 件中 1–15 件を表示' },
    { total: 35, offset: '20', text: '全 35 件中 21–35 件を表示' },
    { total: 0, offset: '0', text: '全 0 件' },
  ])('keeps loading until the corrected page completes when total becomes $total', async ({ total, offset, text }) => {
    const { pending, statuses } = await startPageCorrection(total)
    expect(pending[1].params.get('offset')).toBe(offset)
    expect(pending[1].params.get('limit')).toBe('20')
    // Inspect every committed render, including the handoff between requests.
    expect(statuses.length).toBeGreaterThan(0)
    expect(statuses.every((status) => status === '読み込み中…')).toBe(true)
    expect(screen.queryByText('Out-of-range response', { selector: 'summary' })).not.toBeInTheDocument()
    expect(pager().queryByText(text)).not.toBeInTheDocument()
    for (const name of ['前へ', '次へ', 'CSV をダウンロード']) {
      for (const button of screen.getAllByRole('button', { name })) expect(button).toBeDisabled()
    }
    await act(async () => {
      pending[1].resolve(await response({ items: total ? [{ ...row, message: 'Corrected page' }] : [], total }))
    })
    await pager().findByText(text)
    expect(pager().queryByText('読み込み中…')).not.toBeInTheDocument()
    expect(pager().getByRole('button', { name: '次へ' })).toBeDisabled()
    if (total) {
      expect(screen.getByText('Corrected page', { selector: 'summary' })).toBeInTheDocument()
      expect(screen.getByRole('button', { name: 'CSV をダウンロード' })).toBeEnabled()
    } else {
      expect(screen.getByText('条件に一致するログはありません')).toBeInTheDocument()
      expect(screen.getByRole('button', { name: 'CSV をダウンロード' })).toBeDisabled()
    }
    const previous = pager().getByRole('button', { name: '前へ' })
    if (offset === '0') expect(previous).toBeDisabled()
    else expect(previous).toBeEnabled()
    expect(pending).toHaveLength(2)
  })

  it('補正したページの取得に失敗したら、一覧の位置に理由と「再試行」を出し、再試行で回復する', async () => {
    const { pending, onError } = await startPageCorrection(15)
    await act(async () => { pending[1].reject(new Error('corrected page offline')) })
    expect(screen.getByRole('alert')).toHaveTextContent('ログを取得できませんでした。corrected page offline')
    expect(onError).not.toHaveBeenCalledWith('corrected page offline')
    expect(pager().queryByText('読み込み中…')).not.toBeInTheDocument()
    expect(pager().getByRole('status')).toHaveTextContent('全 — 件')
    // 別のページの一覧は残さない（件数の分からない一覧は出さず、CSV も止める）
    expect(screen.queryByText('Storage error', { selector: 'summary' })).not.toBeInTheDocument()
    expect(screen.queryByText('Out-of-range response', { selector: 'summary' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'CSV をダウンロード' })).toBeDisabled()

    fireEvent.click(screen.getByRole('button', { name: '再試行' }))
    await waitFor(() => expect(pending).toHaveLength(3))
    expect(pending[2].params.get('offset')).toBe('0')
    await act(async () => {
      pending[2].resolve(await response({ items: [{ ...row, message: 'Corrected page' }], total: 15 }))
    })
    expect(screen.getByText('Corrected page', { selector: 'summary' })).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(pager().getByText('全 15 件中 1–15 件を表示')).toBeInTheDocument()
  })

  it('ignores a stale corrected response without clearing the newer request loading state', async () => {
    const { pending, onError } = await startPageCorrection(15)
    fireEvent.click(screen.getByText('絞り込み条件'))
    fireEvent.change(screen.getByLabelText('本文（含む）'), { target: { value: 'new filter' } })
    await waitFor(() => expect(pending).toHaveLength(3))
    expect(pending[2].params.get('message_contains')).toBe('new filter')
    expect(pending[2].params.get('offset')).toBe('0')
    await act(async () => {
      pending[1].resolve(await response({ items: [{ ...row, message: 'Stale corrected page' }], total: 15 }))
    })
    expect(pager().getByText('読み込み中…')).toBeInTheDocument()
    expect(screen.queryByText('Stale corrected page', { selector: 'summary' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'CSV をダウンロード' })).toBeDisabled()
    await act(async () => {
      pending[2].resolve(await response({ items: [{ ...row, message: 'New filtered page' }], total: 1 }))
    })
    expect(screen.getByText('New filtered page', { selector: 'summary' })).toBeInTheDocument()
    expect(pager().getByText('全 1 件中 1–1 件を表示')).toBeInTheDocument()
    expect(onError).not.toHaveBeenCalledWith(expect.any(String))
  })

  it('clears loading for an invalid range and ignores a pending corrected response', async () => {
    const { pending, onError } = await startPageCorrection(15)
    fireEvent.click(screen.getByText('絞り込み条件'))
    fireEvent.change(screen.getByLabelText('開始日'), { target: { value: '2026-01-02' } })
    await waitFor(() => expect(pending).toHaveLength(3))
    fireEvent.change(screen.getByLabelText('終了日'), { target: { value: '2026-01-01' } })
    await waitFor(() => expect(pager().queryByText('読み込み中…')).not.toBeInTheDocument())
    expect(onError).toHaveBeenCalledWith(expect.any(String))
    expect(screen.getByRole('button', { name: 'CSV をダウンロード' })).toBeDisabled()
    await act(async () => {
      for (const request of pending.slice(1)) {
        request.resolve(await response({ items: [{ ...row, message: 'Stale range page' }], total: 15 }))
      }
    })
    expect(screen.queryByText('Stale range page', { selector: 'summary' })).not.toBeInTheDocument()
    expect(pending).toHaveLength(3)
  })

  describe('一覧の状態', () => {
    // happy-dom は history.replaceState でも hashchange を遅れて送る（ブラウザは送らない）。型の絞り込みの解除や vCenter の変更
    // （removeLinkedPattern）の後はテストの中だけ相関リンクを開き直したことになり、一覧の要求が 1 回増える。要求の数を数えるときは気をつける。
    type Pending = { url: URL; resolve: (value: Response) => void; reject: (reason: Error) => void }
    /** ログの一覧の要求を止めておき、テストから応答を返す */
    function renderDeferred(onError = vi.fn()) {
      const pending: Pending[] = []
      const fetchMock = vi.fn((input: RequestInfo | URL) => {
        const url = new URL(String(input), 'http://test')
        if (url.pathname === '/api/vcenters') return response([{ id: 'vc-1', name: 'Lab' }])
        if (url.pathname === '/api/plugins/collectors') return response({ generation: 1, collectors: [] })
        if (url.pathname === '/api/logs/patterns') return response({ items: [], total: 0, truncated: false, pending_count: 0 })
        return new Promise<Response>((resolve, reject) => { pending.push({ url, resolve, reject }) })
      })
      vi.stubGlobal('fetch', fetchMock)
      const view = render(<TimeZoneProvider><LogsPanel onError={onError} /></TimeZoneProvider>)
      const listRequests = () => fetchMock.mock.calls
        .map(([input]) => new URL(String(input), 'http://test'))
        .filter(({ pathname }) => pathname === '/api/logs')
      return { ...view, pending, listRequests, onError }
    }
    const listContainer = () => document.querySelector('.logs-panel .list-state')!

    it('最初の応答が届くまでは「一致するログはありません」を出さず、読み込み中を示す', async () => {
      const { pending } = renderDeferred()
      await waitFor(() => expect(pending).toHaveLength(1))
      expect(screen.queryByText('条件に一致するログはありません')).not.toBeInTheDocument()
      expect(listContainer()).toHaveAttribute('aria-busy', 'true')
      expect(pager().getByRole('status')).toHaveTextContent('読み込み中…')
      await act(async () => { pending[0].resolve(await response({ items: [], total: 0 })) })
      expect(screen.getByText('条件に一致するログはありません')).toBeInTheDocument()
      expect(listContainer()).not.toHaveAttribute('aria-busy')
    })

    it('取得の失敗は上の帯ではなく一覧の位置に出し、「再試行」で取り直す', async () => {
      const { pending, onError } = renderDeferred()
      await waitFor(() => expect(pending).toHaveLength(1))
      await act(async () => { pending[0].reject(new Error('logs offline')) })
      expect(screen.getByRole('alert')).toHaveTextContent('ログを取得できませんでした。logs offline')
      expect(onError).not.toHaveBeenCalledWith('logs offline')
      expect(screen.queryByText('条件に一致するログはありません')).not.toBeInTheDocument()
      expect(pager().getByRole('button', { name: '次へ' })).toBeDisabled()

      fireEvent.click(screen.getByRole('button', { name: '再試行' }))
      await waitFor(() => expect(pending).toHaveLength(2))
      expect(screen.getByRole('button', { name: '再試行中…' })).toHaveAttribute('aria-disabled', 'true')
      await act(async () => { pending[1].resolve(await response({ items: [row], total: 1 })) })
      expect(screen.getByText('Storage error', { selector: 'summary' })).toBeInTheDocument()
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    })

    it('型ごとの表示の間は一覧を取らず、一覧に戻ったら取り直す', async () => {
      localStorage.setItem('vea.displayTimeZone', 'UTC')
      window.history.replaceState(null, '', '#/logs?vcenter_id=vc-1&from=2026-10-02T09%3A55%3A25Z&to=2026-10-02T10%3A05%3A25Z')
      // happy-dom は replaceState でも hashchange を遅れて送る。描画の前に流し、相関リンクを開き直したことにしない
      await new Promise((resolve) => setTimeout(resolve, 0))
      const { pending, listRequests } = renderDeferred()
      await waitFor(() => expect(pending).toHaveLength(1))
      await act(async () => { pending[0].resolve(await response({ items: [row], total: 1 })) })
      fireEvent.click(screen.getByRole('button', { name: '型ごと' }))
      await screen.findByText('条件に一致する集計済みの型はありません')
      expect(listRequests()).toHaveLength(1)
      fireEvent.click(screen.getByRole('button', { name: '一覧' }))
      await waitFor(() => expect(listRequests()).toHaveLength(2))
    })

    it('同じ条件の相関リンクで開き直しても、一覧を取り直す', async () => {
      window.history.replaceState(null, '', '/')
      // リンクを押したときと同じく hash を書き換える（hashchange は 1 回だけ届く。happy-dom は replaceState でも送るので、自分では送らない）
      const open = async () => {
        window.location.hash = '#/'
        await act(async () => {
          window.location.hash = '#/logs?vcenter_id=vc-1&from=2026-10-02T09%3A55%3A25Z&to=2026-10-02T10%3A05%3A25Z'
          await new Promise((resolve) => setTimeout(resolve, 0))
        })
      }
      const { pending, listRequests, unmount } = renderDeferred()
      await waitFor(() => expect(pending).toHaveLength(1))
      await act(async () => { pending[0].resolve(await response({ items: [row], total: 1 })) })
      await open()
      await waitFor(() => expect(listRequests()).toHaveLength(2))
      await open()
      await waitFor(() => expect(listRequests()).toHaveLength(3))
      expect(listRequests()[2].search).toBe(listRequests()[1].search)
      // 遅れて届く hashchange と応答を、次のテストに持ち越さない
      unmount()
      window.history.replaceState(null, '', '/')
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 20))
      })
    })

    it('対象の詳細画面から入る前の URL へ戻ったときは、相関リンクとして取り込み直さない（Issue #553 の PR H のレビュー）', async () => {
      const LINK = '#/logs?vcenter_id=vc-1&from=2026-10-02T09%3A55%3A25Z&to=2026-10-02T10%3A05%3A25Z'
      const go = async (hash: string) => {
        await act(async () => {
          window.location.hash = hash
          await new Promise((resolve) => setTimeout(resolve, 0))
        })
      }
      window.history.replaceState(null, '', '/')
      const { pending, listRequests, unmount } = renderDeferred()
      await waitFor(() => expect(pending).toHaveLength(1))
      await act(async () => { pending[0].resolve(await response({ items: [row], total: 1 })) })
      await go('#/summary')
      await go(LINK)
      await waitFor(() => expect(listRequests()).toHaveLength(2))
      await act(async () => { pending[1].resolve(await response({ items: [row], total: 1 })) })
      await go('#/entity/11111111-1111-4111-8111-111111111111/host-10')
      await go(LINK)
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 20))
      })
      expect(listRequests()).toHaveLength(2)
      unmount()
      window.history.replaceState(null, '', '/')
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 20))
      })
    })

    it('失敗したままタブを離れて戻ったら取り直す', async () => {
      const { pending, rerender, listRequests, onError } = renderDeferred()
      await waitFor(() => expect(pending).toHaveLength(1))
      await act(async () => { pending[0].reject(new Error('logs offline')) })
      rerender(<TimeZoneProvider><LogsPanel onError={onError} active={false} /></TimeZoneProvider>)
      expect(listRequests()).toHaveLength(1)
      rerender(<TimeZoneProvider><LogsPanel onError={onError} active /></TimeZoneProvider>)
      await waitFor(() => expect(listRequests()).toHaveLength(2))
    })
  })
})

describe('ログの行をインシデントに追加する（Issue #548）', () => {
  // 同じ本文のログが続くことは多い。ダイアログの要約と送る id で、押した行を見分ける。
  const first = { ...row, id: 1, host: 'esxi-a.local', effective_at: '2026-10-02T10:00:00Z' }
  const second = { ...row, id: 2, host: 'esxi-b.local', log_kind: 'hostd', effective_at: '2026-10-02T10:05:00Z' }

  function renderLogs(role: Role = 'operator', linkResponse: () => unknown = () => ({
    added: 1, results: [{ id: 2, result: 'added', link_id: 9 }],
  }), items: unknown[] = [first, second]) {
    HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) { this.open = true }
    localStorage.setItem('vea.displayTimeZone', 'UTC')
    const posts: { path: string; body: unknown }[] = []
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const { pathname } = new URL(String(input), 'http://test')
      if (pathname === '/api/vcenters') return response([{ id: 'vc-1', name: 'Lab' }])
      if (pathname === '/api/plugins/collectors') return collectorResponse('ok')
      if (pathname.startsWith('/api/incidents')) {
        if (init?.method === 'POST') {
          posts.push({ path: pathname, body: JSON.parse(String(init.body)) })
          return Promise.resolve(new Response(JSON.stringify(linkResponse()), { status: pathname === '/api/incidents' ? 201 : 200 }))
        }
        return response(INCIDENT_LIST)
      }
      return response({ items, total: items.length })
    })
    vi.stubGlobal('fetch', fetchMock)
    const roles: Role[] = ['viewer', 'operator', 'admin']
    render(
      <AuthContext.Provider value={{
        me: { ...AUTH_DISABLED_ME, role },
        hasRole: (minimum) => roles.indexOf(role) >= roles.indexOf(minimum),
        logout: vi.fn(),
        refresh: vi.fn(),
      }}>
        <TimeZoneProvider><LogsPanel onError={vi.fn()} /></TimeZoneProvider>
      </AuthContext.Provider>,
    )
    return { posts }
  }

  /** 行の本文を開く（ボタンは本文の詳しい内容の中にあり、閉じた行の高さを変えない）。 */
  async function openRow(host: string) {
    const tr = (await screen.findByText(host)).closest('tr')!
    fireEvent.click(within(tr).getByText('Storage error', { selector: 'summary' }))
    return within(tr)
  }

  async function chooseIncident(dialog: ReturnType<typeof within>) {
    await dialog.findByRole('option', { name: INCIDENT_TITLE })
    fireEvent.change(dialog.getByRole('combobox', { name: '未解決のインシデント' }), { target: { value: INCIDENT_ID } })
    fireEvent.click(dialog.getByRole('button', { name: '追加' }))
  }

  it('押した行の時刻・接続先・種別・本文をダイアログに出し、その行の id と effective_at を既存のインシデントに送る', async () => {
    const { posts } = renderLogs()
    const tr = await openRow('esxi-b.local')
    fireEvent.click(tr.getByRole('button', { name: 'インシデントに追加' }))
    const dialog = within(screen.getByRole('dialog', { name: 'インシデントに追加' }))
    const summary = dialog.getByText(/esxi-b\.local/)
    expect(summary).toHaveTextContent(formatIsoInTimeZone(second.effective_at, 'UTC'))
    expect(summary).toHaveTextContent('hostd')
    expect(summary).toHaveTextContent('Storage error')
    expect(summary).not.toHaveTextContent('esxi-a.local')
    await chooseIncident(dialog)
    expect(await dialog.findByText('1 件を追加しました')).toBeVisible()
    expect(posts).toEqual([{
      path: `/api/incidents/${INCIDENT_ID}/logs`,
      body: { items: [{ id: 2, occurred_at: second.effective_at }] },
    }])
  })

  it('新しいインシデントを作って紐付ける。ログが保持期間で消えていたら、見つからなかったと出す', async () => {
    const { posts } = renderLogs('operator', () => ({
      incident: INCIDENT_DETAIL,
      link_results: { events: [], alerts: [], snapshots: [], logs: [{ id: 1, result: 'not_found' }] },
    }))
    const tr = await openRow('esxi-a.local')
    fireEvent.click(tr.getByRole('button', { name: 'インシデントに追加' }))
    const dialog = within(screen.getByRole('dialog', { name: 'インシデントに追加' }))
    fireEvent.change(dialog.getByRole('combobox', { name: '追加先' }), { target: { value: 'new' } })
    fireEvent.change(dialog.getByRole('textbox', { name: '件名' }), { target: { value: 'ストレージの遅延' } })
    fireEvent.click(dialog.getByRole('button', { name: '作成' }))
    expect(await dialog.findByRole('status')).toHaveTextContent('インシデントを作成しました。1 件は見つかりませんでした')
    expect(posts).toEqual([{
      path: '/api/incidents',
      body: { title: 'ストレージの遅延', logs: [{ id: 1, occurred_at: first.effective_at }] },
    }])
  })

  it('紐付けの上限を超えたときは、イベントと同じ文言で出す', async () => {
    renderLogs('operator', () => ({ added: 0, results: [{ id: 2, result: 'limit_exceeded' }] }))
    const tr = await openRow('esxi-b.local')
    fireEvent.click(tr.getByRole('button', { name: 'インシデントに追加' }))
    const dialog = within(screen.getByRole('dialog', { name: 'インシデントに追加' }))
    await chooseIncident(dialog)
    expect(await dialog.findByText('1 件は紐付けの上限を超えています')).toBeVisible()
  })

  it('要約は、発生時刻未解析を一覧と同じ言い方で添え、先頭の空の行を飛ばし、絵文字の途中で切らず、本文を双方向の制御文字から囲う', async () => {
    const head = `${'あ'.repeat(78)}😀`
    renderLogs('operator', undefined, [
      { ...row, id: 3, host: 'blank-head', occurred_at: null, message: '\n  \n実際の本文\n続き' },
      { ...row, id: 4, host: 'emoji-edge', message: `${head}後ろの文字` },
      { ...row, id: 5, host: 'bidi', message: '‮abc' },
    ])
    const open = async (host: string) => {
      const tr = within((await screen.findByText(host)).closest('tr')!)
      fireEvent.click(tr.getByRole('button', { name: 'インシデントに追加', hidden: true }))
      const dialog = within(screen.getByRole('dialog', { name: 'インシデントに追加' }))
      return { tr, dialog }
    }
    const blank = await open('blank-head')
    // 行の本文の見出しも、空の行ではなく最初の中身のある行を出す。
    expect(blank.tr.getByText('実際の本文', { selector: 'summary' })).toBeInTheDocument()
    expect(blank.dialog.getByText(/blank-head/)).toHaveTextContent('発生時刻未解析（取得時刻）')
    expect(blank.dialog.getByText('実際の本文', { selector: 'bdi' })).toBeVisible()
    fireEvent.click(blank.dialog.getByRole('button', { name: 'キャンセル' }))

    const emoji = await open('emoji-edge')
    // 80 文字に収める（79 文字＋…）。79 文字目の絵文字を分断しない。
    expect(emoji.dialog.getByText(`${head}…`, { selector: 'bdi' })).toBeVisible()
    fireEvent.click(emoji.dialog.getByRole('button', { name: 'キャンセル' }))

    const bidi = await open('bidi')
    expect(bidi.dialog.getByText('‮abc', { selector: 'bdi', normalizer: (text) => text })).toBeVisible()
  })

  it('viewer には出さない', async () => {
    renderLogs('viewer')
    const tr = await openRow('esxi-b.local')
    expect(tr.getByRole('link', { name: '前後5分のイベント' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'インシデントに追加' })).not.toBeInTheDocument()
  })
})

describe('ログの行からタイムラインを開く（Issue #548）', () => {
  const VC_UUID = '00000000-0000-4000-8000-0000000000aa'
  const timed = {
    ...row, id: 11, vcenter_id: VC_UUID, host: 'esxi-t.local',
    occurred_at: '2026-10-02T10:00:00.123456Z', effective_at: '2026-10-02T10:00:00.123456Z',
  }

  function renderRows(role: Role, items: unknown[] = [timed]) {
    localStorage.setItem('vea.displayTimeZone', 'UTC')
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const { pathname } = new URL(String(input), 'http://test')
      if (pathname === '/api/vcenters') return response([{ id: VC_UUID, name: 'Lab' }])
      if (pathname === '/api/plugins/collectors') return collectorResponse('ok')
      return response({ items, total: items.length })
    }))
    const roles: Role[] = ['viewer', 'operator', 'admin']
    render(
      <AuthContext.Provider value={{
        me: { ...AUTH_DISABLED_ME, role },
        hasRole: (minimum) => roles.indexOf(role) >= roles.indexOf(minimum),
        logout: vi.fn(),
        refresh: vi.fn(),
      }}>
        <TimeZoneProvider><LogsPanel onError={vi.fn()} /></TimeZoneProvider>
      </AuthContext.Provider>,
    )
  }

  async function timelineLinkOf(host: string) {
    const tr = within((await screen.findByText(host)).closest('tr')!)
    fireEvent.click(tr.getByText('Storage error', { selector: 'summary' }))
    return tr.getByRole('link', { name: /をタイムラインで見る/ })
  }

  it('行を開いた中の「タイムライン」は、ログの時刻を起点に、その行の vCenter で前後 30 分を開く（対象は付けない）', async () => {
    renderRows('operator')
    const link = await timelineLinkOf('esxi-t.local')
    expect(link).toHaveTextContent('タイムライン')
    expect(link).toHaveAccessibleName(`esxi-t.local のログ（${formatIsoInTimeZone(timed.effective_at, 'UTC')}）をタイムラインで見る`)
    const parsed = parseTimelineHash(link.getAttribute('href')!)
    expect(parsed?.issue).toBeNull()
    // マイクロ秒はミリ秒に切り捨てる（切り上げると起点がログより後になる）
    expect(parsed?.conditions.anchor).toBe('2026-10-02T10:00:00.123Z')
    expect(parsed?.conditions.range).toEqual({ mode: 'fixed', from: '2026-10-02T09:30:00.123Z', to: '2026-10-02T10:30:00.123Z' })
    expect(parsed?.conditions.vcenterId).toBe(VC_UUID)
    // ログの接続先はホスト名・IP・vCenter のことがあり、vSphere の対象名と一致するとは限らないので絞らない
    expect(parsed?.conditions.entity).toBe('')
    expect(parsed?.conditions.entityMoid).toBeNull()
  })

  it('発生時刻が未解析の行は、一覧と同じ取得時刻（effective_at）を起点にする', async () => {
    renderRows('operator', [{ ...timed, occurred_at: null, effective_at: '2026-10-02T11:00:00Z' }])
    const link = await timelineLinkOf('esxi-t.local')
    expect(parseTimelineHash(link.getAttribute('href')!)?.conditions.anchor).toBe('2026-10-02T11:00:00.000Z')
  })

  it('viewer にも出す（タイムラインは閲覧だけ）', async () => {
    renderRows('viewer')
    expect(await timelineLinkOf('esxi-t.local')).toBeInTheDocument()
  })
})
