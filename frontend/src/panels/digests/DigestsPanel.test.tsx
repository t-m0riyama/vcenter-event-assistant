import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { DigestRead } from '../../api/schemas'
import { downloadTextFile } from '../../utils/downloadTextFile'
import { formatIsoDateOnlyInTimeZone, formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { TimeZoneProvider } from '../../datetime/TimeZoneProvider'
import { DISPLAY_TIME_ZONE_STORAGE_KEY } from '../../datetime/timeZoneStorage'
import { buildDigestDownloadFilename } from './buildDigestDownloadFilename'
import { getDigestBodyMarkdownForDisplay } from './getDigestBodyMarkdownForDisplay'
import { DIGEST_LIST_PAGE_SIZE, DigestsPanel } from './DigestsPanel'

vi.mock('../../utils/downloadTextFile', () => ({
  downloadTextFile: vi.fn(),
}))

function jsonResponse(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function renderDigests(onError: (e: string | null) => void = vi.fn()) {
  return render(
    <TimeZoneProvider>
      <DigestsPanel onError={onError} />
    </TimeZoneProvider>,
  )
}

function createDeferredResponse() {
  let resolve: ((value: Response) => void) | null = null
  const promise = new Promise<Response>((r) => {
    resolve = r
  })
  return {
    promise,
    resolve: (response: Response) => {
      if (resolve == null) throw new Error('deferred resolver is not ready')
      resolve(response)
    },
  }
}

describe('DigestsPanel', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('lists digests and shows LLM section and meta when llm_model is set', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input)
        if (url.startsWith('/api/digests?')) {
          return Promise.resolve(
            jsonResponse({
              items: [
                {
                  id: 1,
                  period_start: '2026-03-27T00:00:00Z',
                  period_end: '2026-03-28T00:00:00Z',
                  kind: 'daily',
                  body_markdown: '# T\n\n## LLM 要約\n\n- 要点A',
                  status: 'ok',
                  error_message: null,
                  llm_model: 'gpt-4o-mini',
                  created_at: '2026-03-28T01:00:00Z',
                },
              ],
              total: 1,
            }),
          )
        }
        return Promise.reject(new Error(`unexpected fetch: ${url}`))
      }),
    )

    renderDigests()

    await waitFor(() => {
      expect(screen.getByRole('navigation', { name: 'ダイジェスト一覧' })).toBeInTheDocument()
    })

    const listNav = screen.getByRole('navigation', { name: 'ダイジェスト一覧' })
    fireEvent.click(within(listNav).getByRole('button', { name: /日次/ }))

    await waitFor(() => {
      expect(screen.getByText(/LLM 要約あり（gpt-4o-mini）/)).toBeInTheDocument()
    })
    expect(screen.getByRole('heading', { level: 2, name: 'LLM 要約' })).toBeInTheDocument()
    expect(screen.getByText('要点A')).toBeInTheDocument()
  })

  it('hides ## LLM 要約 block when llm_model is null', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input)
        if (url.startsWith('/api/digests?')) {
          return Promise.resolve(
            jsonResponse({
              items: [
                {
                  id: 2,
                  period_start: '2026-03-27T00:00:00Z',
                  period_end: '2026-03-28T00:00:00Z',
                  kind: 'daily',
                  body_markdown: '# T\n\n## LLM 要約\n\n- 要点A',
                  status: 'ok',
                  error_message: null,
                  llm_model: null,
                  created_at: '2026-03-28T01:00:00Z',
                },
              ],
              total: 1,
            }),
          )
        }
        return Promise.reject(new Error(`unexpected fetch: ${url}`))
      }),
    )

    renderDigests()

    await waitFor(() => {
      expect(screen.getByRole('navigation', { name: 'ダイジェスト一覧' })).toBeInTheDocument()
    })

    fireEvent.click(within(screen.getByRole('navigation', { name: 'ダイジェスト一覧' })).getByRole('button', { name: /日次/ }))

    await waitFor(() => {
      expect(screen.getByRole('heading', { level: 1, name: 'T' })).toBeInTheDocument()
    })
    expect(screen.queryByRole('heading', { level: 2, name: 'LLM 要約' })).toBeNull()
    expect(screen.queryByText('要点A')).toBeNull()
    expect(screen.queryByText(/LLM 要約あり/)).toBeNull()
  })

  it('一覧ナビの各行に「作成」と秒なしの created_at を表示する', async () => {
    const prevTz = localStorage.getItem(DISPLAY_TIME_ZONE_STORAGE_KEY)
    localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'Asia/Tokyo')
    const createdAt = '2026-03-28T01:00:00Z'
    const expectedCreatedLine = `作成 ${formatIsoInTimeZone(createdAt, 'Asia/Tokyo', { omitSeconds: true })}`

    try {
      vi.stubGlobal(
        'fetch',
        vi.fn((input: RequestInfo | URL) => {
          const url = String(input)
          if (url.startsWith('/api/digests?')) {
            return Promise.resolve(
              jsonResponse({
                items: [
                  {
                    id: 10,
                    period_start: '2026-03-27T00:00:00Z',
                    period_end: '2026-03-28T00:00:00Z',
                    kind: 'daily',
                    body_markdown: '# T',
                    status: 'ok',
                    error_message: null,
                    llm_model: null,
                    created_at: createdAt,
                  },
                ],
                total: 1,
              }),
            )
          }
          return Promise.reject(new Error(`unexpected fetch: ${url}`))
        }),
      )

      renderDigests()

      await waitFor(() => {
        expect(screen.getByRole('navigation', { name: 'ダイジェスト一覧' })).toBeInTheDocument()
      })

      const listNav = screen.getByRole('navigation', { name: 'ダイジェスト一覧' })
      expect(within(listNav).getByText(expectedCreatedLine)).toBeInTheDocument()
    } finally {
      if (prevTz === null) {
        localStorage.removeItem(DISPLAY_TIME_ZONE_STORAGE_KEY)
      } else {
        localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, prevTz)
      }
    }
  })

  it('一覧ナビに開始日付のみ表示し、レンジや時刻付き開始ラベルは出さない', async () => {
    const prevTz = localStorage.getItem(DISPLAY_TIME_ZONE_STORAGE_KEY)
    localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'Asia/Tokyo')
    const periodStart = '2026-03-27T00:00:00Z'
    const periodEnd = '2026-03-28T00:00:00Z'
    const expectedStartDateLabel = formatIsoDateOnlyInTimeZone(periodStart, 'Asia/Tokyo')
    const rangeLabel = `${formatIsoInTimeZone(periodStart, 'Asia/Tokyo', { omitSeconds: true })} 〜 ${formatIsoInTimeZone(periodEnd, 'Asia/Tokyo', { omitSeconds: true })}`
    const startWithTimeLabel = formatIsoInTimeZone(periodStart, 'Asia/Tokyo', { omitSeconds: true })

    try {
      vi.stubGlobal(
        'fetch',
        vi.fn((input: RequestInfo | URL) => {
          const url = String(input)
          if (url.startsWith('/api/digests?')) {
            return Promise.resolve(
              jsonResponse({
                items: [
                  {
                    id: 11,
                    period_start: periodStart,
                    period_end: periodEnd,
                    kind: 'daily',
                    body_markdown: '# T',
                    status: 'ok',
                    error_message: null,
                    llm_model: null,
                    created_at: '2026-03-28T01:00:00Z',
                  },
                ],
                total: 1,
              }),
            )
          }
          return Promise.reject(new Error(`unexpected fetch: ${url}`))
        }),
      )

      renderDigests()

      await waitFor(() => {
        expect(screen.getByRole('navigation', { name: 'ダイジェスト一覧' })).toBeInTheDocument()
      })

      const listNav = screen.getByRole('navigation', { name: 'ダイジェスト一覧' })
      expect(within(listNav).getByText('日次')).toBeInTheDocument()
      expect(within(listNav).getByText(expectedStartDateLabel)).toBeInTheDocument()
      expect(within(listNav).queryByText('〜')).toBeNull()
      expect(within(listNav).queryByText(rangeLabel)).toBeNull()
      expect(within(listNav).queryByText(startWithTimeLabel)).toBeNull()
    } finally {
      if (prevTz === null) {
        localStorage.removeItem(DISPLAY_TIME_ZONE_STORAGE_KEY)
      } else {
        localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, prevTz)
      }
    }
  })

  it('一覧はスクロール領域にラップされ、詳細パネルに sticky 用クラスが付く', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input)
        if (url.startsWith('/api/digests?')) {
          return Promise.resolve(
            jsonResponse({
              items: [
                {
                  id: 99,
                  period_start: '2026-03-27T00:00:00Z',
                  period_end: '2026-03-28T00:00:00Z',
                  kind: 'daily',
                  body_markdown: '# T',
                  status: 'ok',
                  error_message: null,
                  llm_model: null,
                  created_at: '2026-03-28T01:00:00Z',
                },
              ],
              total: 1,
            }),
          )
        }
        return Promise.reject(new Error(`unexpected fetch: ${url}`))
      }),
    )

    const { container } = renderDigests()

    await waitFor(() => {
      expect(screen.getByRole('navigation', { name: 'ダイジェスト一覧' })).toBeInTheDocument()
    })

    expect(screen.getByTestId('digests-list-scroll-region')).toBeInTheDocument()
    expect(container.querySelector('.digests-detail.digests-detail--sticky')).not.toBeNull()
  })

  it('shows LLM failure badge for legacy ok + error_message rows', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input)
        if (url.startsWith('/api/digests?')) {
          return Promise.resolve(
            jsonResponse({
              items: [
                {
                  id: 3,
                  period_start: '2026-03-27T00:00:00Z',
                  period_end: '2026-03-28T00:00:00Z',
                  kind: 'daily',
                  body_markdown: '# X',
                  status: 'ok',
                  error_message: 'LLM 要約は省略（timeout）',
                  llm_model: null,
                  created_at: '2026-03-28T01:00:00Z',
                },
              ],
              total: 1,
            }),
          )
        }
        return Promise.reject(new Error(`unexpected fetch: ${url}`))
      }),
    )

    renderDigests()

    await waitFor(() => {
      expect(screen.getByRole('navigation', { name: 'ダイジェスト一覧' })).toBeInTheDocument()
    })

    const listNav = screen.getByRole('navigation', { name: 'ダイジェスト一覧' })
    expect(within(listNav).getByText('LLM 失敗')).toBeInTheDocument()

    fireEvent.click(within(listNav).getByRole('button', { name: /日次/ }))

    await waitFor(() => {
      expect(screen.getByText(/LLM 要約は省略/)).toBeInTheDocument()
    })
    expect(screen.getByText(/テンプレート本文は保存済みですが/)).toBeInTheDocument()
  })

  it('shows ok_llm_failed status badge in list', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input)
        if (url.startsWith('/api/digests?')) {
          return Promise.resolve(
            jsonResponse({
              items: [
                {
                  id: 4,
                  period_start: '2026-03-27T00:00:00Z',
                  period_end: '2026-03-28T00:00:00Z',
                  kind: 'daily',
                  body_markdown: '# X',
                  status: 'ok_llm_failed',
                  error_message: 'LLM 要約は省略（timeout）',
                  llm_model: null,
                  created_at: '2026-03-28T01:00:00Z',
                },
              ],
              total: 1,
            }),
          )
        }
        return Promise.reject(new Error(`unexpected fetch: ${url}`))
      }),
    )

    renderDigests()

    await waitFor(() => {
      expect(within(screen.getByRole('navigation', { name: 'ダイジェスト一覧' })).getByText('LLM 失敗')).toBeInTheDocument()
    })
  })

  it('shows error_message when digest has auxiliary error text', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input)
        if (url.startsWith('/api/digests?')) {
          return Promise.resolve(
            jsonResponse({
              items: [
                {
                  id: 3,
                  period_start: '2026-03-27T00:00:00Z',
                  period_end: '2026-03-28T00:00:00Z',
                  kind: 'daily',
                  body_markdown: '# X',
                  status: 'ok',
                  error_message: 'LLM 要約は省略（timeout）',
                  llm_model: null,
                  created_at: '2026-03-28T01:00:00Z',
                },
              ],
              total: 1,
            }),
          )
        }
        return Promise.reject(new Error(`unexpected fetch: ${url}`))
      }),
    )

    renderDigests()

    await waitFor(() => {
      expect(screen.getByRole('navigation', { name: 'ダイジェスト一覧' })).toBeInTheDocument()
    })

    fireEvent.click(within(screen.getByRole('navigation', { name: 'ダイジェスト一覧' })).getByRole('button', { name: /日次/ }))

    await waitFor(() => {
      expect(screen.getByText(/LLM 要約は省略/)).toBeInTheDocument()
    })
  })

  it('Markdown をダウンロードで downloadTextFile にファイル名と表示用本文を渡す', async () => {
    vi.mocked(downloadTextFile).mockClear()

    const digestRow: DigestRead = {
      id: 7,
      period_start: '2026-03-27T00:00:00Z',
      period_end: '2026-03-28T00:00:00Z',
      kind: 'daily',
      body_markdown: '# T\n\n## LLM 要約\n\n- x',
      status: 'ok',
      error_message: null,
      llm_model: null,
      created_at: '2026-03-28T01:00:00Z',
    }

    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input)
        if (url.startsWith('/api/digests?')) {
          return Promise.resolve(
            jsonResponse({
              items: [digestRow],
              total: 1,
            }),
          )
        }
        return Promise.reject(new Error(`unexpected fetch: ${url}`))
      }),
    )

    renderDigests()

    await waitFor(() => {
      expect(screen.getByRole('navigation', { name: 'ダイジェスト一覧' })).toBeInTheDocument()
    })

    fireEvent.click(within(screen.getByRole('navigation', { name: 'ダイジェスト一覧' })).getByRole('button', { name: /日次/ }))

    await waitFor(() => {
      expect(screen.getByRole('heading', { level: 1, name: 'T' })).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole('button', { name: /Markdown をダウンロード/i }))

    expect(downloadTextFile).toHaveBeenCalledTimes(1)
    expect(downloadTextFile).toHaveBeenCalledWith(
      buildDigestDownloadFilename(digestRow),
      getDigestBodyMarkdownForDisplay(digestRow),
    )
  })

  it('kind切替で kind クエリ連動・offset初期化・選択解除して再取得する', async () => {
    const fetchCalls: string[] = []
    const page2Digest: DigestRead = {
      id: 201,
      period_start: '2026-03-27T00:00:00Z',
      period_end: '2026-03-28T00:00:00Z',
      kind: 'daily',
      body_markdown: '# Page2',
      status: 'ok',
      error_message: null,
      llm_model: null,
      created_at: '2026-03-28T01:00:00Z',
    }
    const weeklyDigest: DigestRead = {
      id: 301,
      period_start: '2026-03-20T00:00:00Z',
      period_end: '2026-03-27T00:00:00Z',
      kind: 'weekly',
      body_markdown: '# Weekly',
      status: 'ok',
      error_message: null,
      llm_model: null,
      created_at: '2026-03-28T01:00:00Z',
    }

    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) => {
        const url = input instanceof Request ? input.url : String(input)
        fetchCalls.push(url)
        if (!url.includes('/api/digests?')) return Promise.reject(new Error(`unexpected fetch: ${url}`))
        const search = new URL(url, 'http://localhost').searchParams
        const kind = search.get('kind')
        const offset = search.get('offset')

        if (kind === 'weekly' && offset === '0') {
          return Promise.resolve(jsonResponse({ items: [weeklyDigest], total: 1 }))
        }
        if (kind === null && offset === String(DIGEST_LIST_PAGE_SIZE)) {
          return Promise.resolve(jsonResponse({ items: [page2Digest], total: DIGEST_LIST_PAGE_SIZE + 1 }))
        }
        if (kind === null && offset === '0') {
          return Promise.resolve(
            jsonResponse({
              items: [
                {
                  ...page2Digest,
                  id: 101,
                  body_markdown: '# Page1',
                },
              ],
              total: DIGEST_LIST_PAGE_SIZE + 1,
            }),
          )
        }
        if (kind === null) {
          return Promise.resolve(jsonResponse({ items: [page2Digest], total: DIGEST_LIST_PAGE_SIZE + 1 }))
        }
        return Promise.reject(new Error(`unexpected query: ${url}`))
      }),
    )

    renderDigests()

    await waitFor(() => {
      expect(screen.getByRole('navigation', { name: 'ダイジェスト一覧' })).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole('button', { name: '次へ' }))
    // 読み込みの間も 1 ページ目の行は残るので、2 ページ目が届くのを待ってから選ぶ
    await waitFor(() => {
      expect(screen.getByText(`全 ${DIGEST_LIST_PAGE_SIZE + 1} 件中 ${DIGEST_LIST_PAGE_SIZE + 1}–${DIGEST_LIST_PAGE_SIZE + 1} 件を表示`)).toBeInTheDocument()
    })
    const listNav = screen.getByRole('navigation', { name: 'ダイジェスト一覧' })
    fireEvent.click(within(listNav).getAllByRole('button')[0])
    await waitFor(() => {
      expect(screen.getByRole('heading', { level: 1, name: 'Page2' })).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole('button', { name: '週次' }))
    await waitFor(() => {
      expect(within(screen.getByRole('navigation', { name: 'ダイジェスト一覧' })).getByText('週次')).toBeInTheDocument()
    })
    expect(screen.getByText('左の一覧からダイジェストを選んでください。')).toBeInTheDocument()
    expect(fetchCalls.some((u) => u.includes('kind=weekly') && u.includes('offset=0'))).toBe(true)
  })

  it('0件表示は選択中kindに応じた文言を出す', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input)
        if (!url.startsWith('/api/digests?')) return Promise.reject(new Error(`unexpected fetch: ${url}`))
        return Promise.resolve(jsonResponse({ items: [], total: 0 }))
      }),
    )

    renderDigests()

    await waitFor(() => {
      expect(screen.getByText('保存済みのダイジェストはありません。')).toBeInTheDocument()
    })

    // 種別はボタンと同じ日本語の名前で示す（API の値の monthly などは出さない）
    fireEvent.click(screen.getByRole('button', { name: '月次' }))
    await waitFor(() => {
      expect(screen.getByText('月次の保存済みダイジェストはありません。')).toBeInTheDocument()
    })
    fireEvent.click(screen.getByRole('button', { name: '週次' }))
    await waitFor(() => {
      expect(screen.getByText('週次の保存済みダイジェストはありません。')).toBeInTheDocument()
    })
  })

  it('競合した古いレスポンスは最新状態を上書きしない', async () => {
    const firstRequest = createDeferredResponse()
    const secondRequest = createDeferredResponse()
    let callCount = 0

    vi.stubGlobal(
      'fetch',
      vi.fn(() => {
        callCount += 1
        if (callCount === 1) return firstRequest.promise
        if (callCount === 2) return secondRequest.promise
        return Promise.reject(new Error(`unexpected fetch call: ${callCount}`))
      }),
    )

    renderDigests()
    // 最初の取得の途中で種別を変える
    fireEvent.click(screen.getByRole('button', { name: '週次' }))
    await waitFor(() => expect(callCount).toBe(2))

    secondRequest.resolve(
      jsonResponse({
        items: [
          {
            id: 2,
            period_start: '2026-03-27T00:00:00Z',
            period_end: '2026-03-28T00:00:00Z',
            kind: 'weekly',
            body_markdown: '# Newest',
            status: 'ok',
            error_message: null,
            llm_model: null,
            created_at: '2026-03-28T02:00:00Z',
          },
        ],
        total: 1,
      }),
    )

    await waitFor(() => {
      expect(within(screen.getByRole('navigation', { name: 'ダイジェスト一覧' })).getByText('週次')).toBeInTheDocument()
    })

    firstRequest.resolve(
      jsonResponse({
        items: [
          {
            id: 3,
            period_start: '2026-03-20T00:00:00Z',
            period_end: '2026-03-27T00:00:00Z',
            kind: 'daily',
            body_markdown: '# Stale',
            status: 'ok',
            error_message: null,
            llm_model: null,
            created_at: '2026-03-28T03:00:00Z',
          },
        ],
        total: 1,
      }),
    )

    // 古い応答の処理を終えさせてから確かめる
    await act(async () => {})
    const listNav = screen.getByRole('navigation', { name: 'ダイジェスト一覧' })
    expect(within(listNav).getByText('週次')).toBeInTheDocument()
    expect(within(listNav).queryByText('日次')).toBeNull()
  })
})

describe('一覧の状態', () => {
  const digest = (id: number, kind = 'daily'): DigestRead => ({
    id,
    period_start: '2026-03-27T00:00:00Z',
    period_end: '2026-03-28T00:00:00Z',
    kind,
    body_markdown: `# Digest ${id}`,
    status: 'ok',
    error_message: null,
    llm_model: null,
    created_at: '2026-03-28T01:00:00Z',
  })
  const panel = (onError: (e: string | null) => void, active = true) => (
    <TimeZoneProvider>
      <DigestsPanel onError={onError} active={active} />
    </TimeZoneProvider>
  )
  /** 届いた要求を順に返す。``respond`` に渡した関数が返す値を応答にする */
  function stubFetch(respond: (url: URL) => Promise<Response>) {
    const urls: URL[] = []
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = new URL(input instanceof Request ? input.url : String(input), 'http://localhost')
      urls.push(url)
      return respond(url)
    }))
    return urls
  }
  const rowButton = (index: number) =>
    within(screen.getByRole('navigation', { name: 'ダイジェスト一覧' })).getAllByRole('button')[index]

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('最初の応答が届くまでは「全 0 件」や空の文を出さず、種別と「再読み込み」を残したまま読み込み中を示す', async () => {
    const first = createDeferredResponse()
    stubFetch(() => first.promise)
    const { container } = render(panel(vi.fn()))
    expect(screen.getByRole('button', { name: '週次' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '再読み込み' })).toBeInTheDocument()
    expect(screen.queryByText('全 0 件')).not.toBeInTheDocument()
    expect(screen.queryByText('保存済みのダイジェストはありません。')).not.toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('読み込み中…')
    expect(container.querySelector('.list-state')).toHaveAttribute('aria-busy', 'true')
    await act(async () => first.resolve(jsonResponse({ items: [], total: 0 })))
    expect(screen.getByText('保存済みのダイジェストはありません。')).toBeInTheDocument()
    expect(screen.getByText('全 0 件')).toBeInTheDocument()
  })

  it('取得の失敗は上の帯ではなく一覧の位置に出し、「再試行」で取り直す', async () => {
    const onError = vi.fn()
    let fail = true
    stubFetch(() => fail
      ? Promise.resolve(jsonResponse({ detail: 'digests offline' }, 503))
      : Promise.resolve(jsonResponse({ items: [digest(1)], total: 1 })))
    render(panel(onError))
    expect(await screen.findByRole('alert')).toHaveTextContent('ダイジェストを取得できませんでした。')
    expect(onError).not.toHaveBeenCalledWith(expect.any(String))
    expect(screen.getByRole('status')).toHaveTextContent('全 — 件')
    expect(screen.queryByText('保存済みのダイジェストはありません。')).not.toBeInTheDocument()
    fail = false
    fireEvent.click(screen.getByRole('button', { name: '再試行' }))
    expect(await screen.findByRole('navigation', { name: 'ダイジェスト一覧' })).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.getByText('全 1 件')).toBeInTheDocument()
  })

  it('「再読み込み」は一覧と選んだ本文を残したまま取り直し、失敗しても残して取得した時刻を示す', async () => {
    const next = { response: Promise.resolve(jsonResponse({ items: [digest(1)], total: 1 })) }
    const urls = stubFetch(() => next.response)
    render(panel(vi.fn()))
    await screen.findByRole('navigation', { name: 'ダイジェスト一覧' })
    fireEvent.click(rowButton(0))
    expect(await screen.findByRole('heading', { level: 1, name: 'Digest 1' })).toBeInTheDocument()

    const pending = createDeferredResponse()
    next.response = pending.promise
    fireEvent.click(screen.getByRole('button', { name: '再読み込み' }))
    await waitFor(() => expect(urls).toHaveLength(2))
    // 読み込み中に切り替えず、一覧と本文を出したまま
    expect(screen.getByRole('heading', { level: 1, name: 'Digest 1' })).toBeInTheDocument()
    expect(screen.getByText('全 1 件')).toBeInTheDocument()
    await act(async () => pending.resolve(jsonResponse({ detail: 'down' }, 503)))
    expect(screen.getByRole('alert')).toHaveTextContent(/表示中の一覧は .* に取得したものです。/)
    expect(screen.getByRole('heading', { level: 1, name: 'Digest 1' })).toBeInTheDocument()
    // 件数は今の値がわからないので出さない
    expect(within(screen.getByRole('navigation', { name: 'ページ切り替え（下）' })).getByText('全 — 件')).toBeInTheDocument()
  })

  it('別の種別の取得が失敗したら前の一覧と選択を消し、取り直せても前の本文を出し直さない', async () => {
    let failWeekly = true
    const weekly = createDeferredResponse()
    stubFetch((url) => {
      if (url.searchParams.get('kind') === 'weekly' && failWeekly) return weekly.promise
      // 種別に関わらず同じ ID の行を返す（選択が残っていれば本文が出てしまう）
      return Promise.resolve(jsonResponse({ items: [digest(1)], total: 1 }))
    })
    render(panel(vi.fn()))
    await screen.findByRole('navigation', { name: 'ダイジェスト一覧' })
    fireEvent.click(rowButton(0))
    expect(await screen.findByRole('heading', { level: 1, name: 'Digest 1' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '週次' }))
    // 読み込みの間に残っている前の一覧の行を選び直す
    fireEvent.click(rowButton(0))
    await act(async () => weekly.resolve(jsonResponse({ detail: 'down' }, 503)))
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(screen.queryByRole('navigation', { name: 'ダイジェスト一覧' })).not.toBeInTheDocument()

    failWeekly = false
    fireEvent.click(screen.getByRole('button', { name: '再試行' }))
    expect(await screen.findByRole('navigation', { name: 'ダイジェスト一覧' })).toBeInTheDocument()
    expect(screen.getByText('左の一覧からダイジェストを選んでください。')).toBeInTheDocument()
  })

  it('件数が減って今のページが範囲の外になったら、空の文を出さずに最後のページへ戻す', async () => {
    const pageTwo = { total: DIGEST_LIST_PAGE_SIZE + 1 }
    const corrected = createDeferredResponse()
    let holdCorrected = false
    const urls = stubFetch((url) => {
      const offset = Number(url.searchParams.get('offset'))
      if (holdCorrected && offset === 0) return corrected.promise
      return Promise.resolve(jsonResponse({
        items: offset < pageTwo.total ? [digest(offset === 0 ? 1 : 2)] : [],
        total: pageTwo.total,
      }))
    })
    render(panel(vi.fn()))
    await screen.findByRole('navigation', { name: 'ダイジェスト一覧' })
    fireEvent.click(screen.getByRole('button', { name: '次へ' }))
    await screen.findByText(`全 ${DIGEST_LIST_PAGE_SIZE + 1} 件中 ${DIGEST_LIST_PAGE_SIZE + 1}–${DIGEST_LIST_PAGE_SIZE + 1} 件を表示`)

    // 保持期間の削除で 2 ページ目が無くなった
    pageTwo.total = 3
    holdCorrected = true
    fireEvent.click(screen.getByRole('button', { name: '再読み込み' }))
    await waitFor(() => expect(urls.at(-1)?.searchParams.get('offset')).toBe('0'))
    // 補正したページの取得を待つ間は、空の文も「全 0 件」も出さない
    expect(screen.queryByText('保存済みのダイジェストはありません。')).not.toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('読み込み中…')
    await act(async () => corrected.resolve(jsonResponse({ items: [digest(1)], total: 3 })))
    expect(screen.getByText('全 3 件中 1–3 件を表示')).toBeInTheDocument()
  })

  it('失敗したままタブを離れて戻ったら取り直す（成功していれば取り直さない）', async () => {
    let fail = true
    const urls = stubFetch(() => fail
      ? Promise.resolve(jsonResponse({ detail: 'down' }, 503))
      : Promise.resolve(jsonResponse({ items: [digest(1)], total: 1 })))
    const { rerender } = render(panel(vi.fn()))
    await screen.findByRole('alert')
    rerender(panel(vi.fn(), false))
    fail = false
    rerender(panel(vi.fn(), true))
    expect(await screen.findByRole('navigation', { name: 'ダイジェスト一覧' })).toBeInTheDocument()
    expect(urls).toHaveLength(2)

    rerender(panel(vi.fn(), false))
    rerender(panel(vi.fn(), true))
    await act(async () => {})
    expect(urls).toHaveLength(2)
  })
})
