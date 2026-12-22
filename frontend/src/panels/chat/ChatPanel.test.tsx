import { readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'

import '../../App.css'
import type { Me } from '../../api/schemas'
import { AUTH_DISABLED_ME, AuthContext } from '../../auth/authContext'
import { TimeZoneProvider } from '../../datetime/TimeZoneProvider'
import { DISPLAY_TIME_ZONE_STORAGE_KEY } from '../../datetime/timeZoneStorage'
import { CHAT_MAX_STORED_MESSAGES_STORAGE_KEY } from '../../preferences/chatMaxStoredMessagesStorage'
import { ChatMaxStoredMessagesProvider } from '../../preferences/ChatMaxStoredMessagesProvider'
import { ChatSamplePromptsProvider } from '../../preferences/ChatSamplePromptsProvider'
import { ChatWebSearchPrefsProvider } from '../../preferences/ChatWebSearchPrefsProvider'
import {
  activateChatScope,
  AUTH_DISABLED_CHAT_OWNER,
  CHAT_PANEL_STORAGE_KEY,
  type ChatStorageScope,
  writeChatPanelSnapshot,
} from '../../preferences/chatPanelStorage'
import {
  CHAT_CUSTOM_SAMPLE_PROMPTS_STORAGE_KEY,
  CHAT_SAMPLE_PROMPTS_STORAGE_KEY,
} from '../../preferences/chatSamplePromptsStorage'
import {
  CHAT_WEB_SEARCH_PREFS_STORAGE_KEY,
  writeStoredChatWebSearchPrefs,
} from '../../preferences/chatWebSearchPrefsStorage'
import {
  CHAT_ASSISTANT_MESSAGE_LIST_TOP_MARGIN_PX,
  computeScrollTopToShowChildAtListTop,
} from './chatMessagesListScroll'
import type { ChatHandoffInput } from '../../hooks/chatHandoff'
import { answerConfirm } from '../../test/confirmDialog'
import { GENERATED } from '../../test/incidentLlmFixtures'
import { ChatPanel } from './ChatPanel'

/**
 * 送信・プレビューは、前の操作の loading・previewing が解けるまで押せない。
 * waitFor は通った後に setTimeout(0) を 1 回待つだけなので、前の操作の後始末（finally の setState）が
 * 後の回に回ると、押せないボタンを押してクリックが空振りする（負荷の高いときだけ落ちる）。
 * 処理中はボタンの名前も「送信中」「プレビューを生成中」に変わるため、取得ごと待ちの中に入れる。
 * 描画してから最初に押す箇所では、最初の確認で通るので待ちは実質ない。
 */
async function clickWhenEnabled(name: '送信' | 'プレビュー') {
  const button = await waitFor(() => {
    const el = screen.getByRole('button', { name })
    expect(el).toBeEnabled()
    return el
  })
  fireEvent.click(button)
}

// 画像の縮小は canvas 依存で happy-dom では動かないため、変換だけ差し替える
vi.mock('./attachments/downscaleImageAttachment', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('./attachments/downscaleImageAttachment')>()
  return {
    ...actual,
    downscaleImageAttachment: async (file: File) => ({
      kind: 'image' as const,
      filename: file.name,
      media_type: 'image/jpeg',
      data_base64: 'QUFB',
    }),
  }
})

const CHAT_PANEL_TEST_TIMEOUT_MS = 20_000

function jsonResponse(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

let chatStorageScope: ChatStorageScope | null

function chatTree(
  onError: (e: string | null) => void = vi.fn(),
  me: Me = AUTH_DISABLED_ME,
  handoff: ChatHandoffInput | null = null,
  onHandoffApplied?: () => void,
  active = true,
) {
  return (
    <TimeZoneProvider>
      <ChatMaxStoredMessagesProvider>
        <ChatWebSearchPrefsProvider>
          <ChatSamplePromptsProvider>
            <AuthContext.Provider value={{
              me, chatStorageScope, hasRole: () => true,
              logout: async () => {}, refresh: async () => {},
            }}>
              <ChatPanel onError={onError} handoff={handoff} onHandoffApplied={onHandoffApplied} active={active} />
            </AuthContext.Provider>
          </ChatSamplePromptsProvider>
        </ChatWebSearchPrefsProvider>
      </ChatMaxStoredMessagesProvider>
    </TimeZoneProvider>
  )
}

function renderChat(
  onError: (e: string | null) => void = vi.fn(),
  me: Me = AUTH_DISABLED_ME,
  handoff: ChatHandoffInput | null = null,
) {
  const result = render(chatTree(onError, me, handoff))
  return {
    ...result,
    /** 同じ木に、引き継ぎの条件だけ差し替えて描き直す。 */
    rerenderWithHandoff: (next: ChatHandoffInput | null) => result.rerender(chatTree(onError, me, next)),
  }
}

function messagesListElement(): HTMLElement {
  const el = document.querySelector('ul.chat-panel__messages')
  if (!el) throw new Error('ul.chat-panel__messages が見つかりません')
  return el as HTMLElement
}

function readPeriodContextPayloadFields(body: Record<string, unknown>) {
  return {
    from: body.from,
    to: body.to,
    vcenter_id: body.vcenter_id,
    include_period_metrics_cpu: body.include_period_metrics_cpu,
    include_period_metrics_memory: body.include_period_metrics_memory,
    include_period_metrics_disk_io: body.include_period_metrics_disk_io,
    include_period_metrics_network_io: body.include_period_metrics_network_io,
    metric_threshold_cpu_pct: body.metric_threshold_cpu_pct,
    metric_threshold_memory_pct: body.metric_threshold_memory_pct,
    metric_threshold_disk_pct: body.metric_threshold_disk_pct,
    metric_threshold_network_pct: body.metric_threshold_network_pct,
  }
}

/** チャットコンポーザー周りのスタイルが意図どおりか（happy-dom の getComputedStyle が弱いためソースを検査する） */
function readChatPanelCss(): string {
  const dir = path.dirname(fileURLToPath(import.meta.url))
  return readFileSync(path.join(dir, './ChatPanel.css'), 'utf8')
}

/**
 * 会話リストのスクロール寸法をテスト用に上書きする。
 * `scrollHeight` は可変（応答後にコンテンツが伸びた想定で `setScrollHeight` を呼ぶ）。
 */
function attachScrollableMessagesListMock(
  el: HTMLElement,
  init: {
    scrollHeight: number
    clientHeight: number
    scrollTop: number
  },
  options?: { onScrollTopSet?: (value: number) => void },
): { getScrollTop: () => number; setScrollHeight: (h: number) => void } {
  let scrollTop = init.scrollTop
  let scrollHeight = init.scrollHeight
  const clientHeight = init.clientHeight

  Object.defineProperty(el, 'clientHeight', {
    configurable: true,
    get: () => clientHeight,
  })
  Object.defineProperty(el, 'scrollHeight', {
    configurable: true,
    get: () => scrollHeight,
  })
  Object.defineProperty(el, 'scrollTop', {
    configurable: true,
    get: () => scrollTop,
    set(v: number) {
      options?.onScrollTopSet?.(v)
      scrollTop = v
    },
  })

  return {
    getScrollTop: () => scrollTop,
    setScrollHeight: (h: number) => {
      scrollHeight = h
    },
  }
}

describe(
  'ChatPanel',
  {
    timeout: CHAT_PANEL_TEST_TIMEOUT_MS,
  },
  () => {
  beforeEach(() => {
    chatStorageScope = activateChatScope(AUTH_DISABLED_CHAT_OWNER)
    sessionStorage.removeItem(CHAT_PANEL_STORAGE_KEY)
    localStorage.removeItem(CHAT_MAX_STORED_MESSAGES_STORAGE_KEY)
    localStorage.removeItem(CHAT_WEB_SEARCH_PREFS_STORAGE_KEY)
  })

  afterEach(() => {
    activateChatScope(null)
    vi.unstubAllGlobals()
    localStorage.removeItem(DISPLAY_TIME_ZONE_STORAGE_KEY)
    localStorage.removeItem(CHAT_SAMPLE_PROMPTS_STORAGE_KEY)
    localStorage.removeItem(CHAT_CUSTOM_SAMPLE_PROMPTS_STORAGE_KEY)
    sessionStorage.removeItem(CHAT_PANEL_STORAGE_KEY)
    localStorage.removeItem(CHAT_MAX_STORED_MESSAGES_STORAGE_KEY)
    localStorage.removeItem(CHAT_WEB_SEARCH_PREFS_STORAGE_KEY)
  })

  it('認証セッションを識別できない場合は送信とプレビューを無効にする', async () => {
    chatStorageScope = activateChatScope(null)
    const fetchMock = vi.fn(() => Promise.resolve(jsonResponse([])))
    vi.stubGlobal('fetch', fetchMock)
    renderChat(vi.fn(), { ...AUTH_DISABLED_ME, auth_enabled: true, username: 'alice', realm: 'local' })
    expect(screen.getByText(/セッションを識別できないため/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '送信' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'プレビュー' })).toBeDisabled()
    const draft = screen.getByPlaceholderText('質問を入力…')
    fireEvent.change(draft, { target: { value: '保存しない下書き' } })
    fireEvent.keyDown(draft, { key: 'Enter' })
    await waitFor(() => expect(fetchMock.mock.calls).toHaveLength(3)) // 設定・vCenter・保存した要約の一覧の取得のみ。
    expect(sessionStorage.getItem(CHAT_PANEL_STORAGE_KEY)).toBeNull()
  })

  it(
    '送信で POST /api/chat が呼ばれ、アシスタントの返答が表示される',
    async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/api/vcenters')) {
        return Promise.resolve(jsonResponse([]))
      }
      if (url.endsWith('/api/chat') && init?.method === 'POST') {
        expect(new Headers(init.headers).get('X-VEA-Expected-Principal')).toBe(AUTH_DISABLED_CHAT_OWNER)
        const body = JSON.parse(String(init.body))
        expect(body.messages?.length).toBeGreaterThanOrEqual(1)
        expect(body.messages?.[body.messages.length - 1]?.role).toBe('user')
        return Promise.resolve(
          jsonResponse({ assistant_content: 'モック回答', error: null }),
        )
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })
    vi.stubGlobal('fetch', fetchMock)

    renderChat()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalled()
    })

    fireEvent.change(screen.getByPlaceholderText('質問を入力…'), {
      target: { value: 'テスト質問' },
    })
    await clickWhenEnabled('送信')

    await waitFor(() => {
      expect(screen.getByText('モック回答')).toBeInTheDocument()
    })
    const chatPosts = fetchMock.mock.calls.filter(
      (c) => String(c[0]).endsWith('/api/chat') && (c[1] as RequestInit)?.method === 'POST',
    )
    expect(chatPosts.length).toBeGreaterThanOrEqual(1)
  },
    15_000,
  )

  it(
    'アシスタント応答の GFM テーブルを描画する',
    async () => {
      const tableMd = '|列A|列B|\n|---|---|\n|1|2|'
      const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        if (url.endsWith('/api/vcenters')) {
          return Promise.resolve(jsonResponse([]))
        }
        if (url.endsWith('/api/chat') && init?.method === 'POST') {
          return Promise.resolve(jsonResponse({ assistant_content: tableMd, error: null }))
        }
        return Promise.resolve(new Response('not found', { status: 404 }))
      })
      vi.stubGlobal('fetch', fetchMock)

      renderChat()
      await waitFor(() => expect(fetchMock).toHaveBeenCalled())

      fireEvent.change(screen.getByPlaceholderText('質問を入力…'), {
        target: { value: '表を出して' },
      })
      await clickWhenEnabled('送信')

      await waitFor(
        () => {
          expect(screen.getByRole('table')).toBeInTheDocument()
        },
        { timeout: 12_000 },
      )
      expect(screen.getByRole('columnheader', { name: '列A' })).toBeInTheDocument()
      expect(screen.getByRole('cell', { name: '2' })).toBeInTheDocument()
    },
    15_000,
  )

  it.each([
    ['LLM の要約の機能が無効', { incident_llm_summary_enabled: false, incident_llm_summary_available: false }],
    ['機能は有効で LLM が未設定', { incident_llm_summary_enabled: true, incident_llm_summary_available: false }],
  ])('%sでも、保存した要約の一覧を会話と別の区画に出す（Issue #555 の PR G）', async (_name, config) => {
    // 送信できない（セッションを識別できない）ときも出す。
    chatStorageScope = activateChatScope(null)
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url.endsWith('/api/config')) {
        return Promise.resolve(jsonResponse({ event_retention_days: 7, metric_retention_days: 7, perf_sample_interval_seconds: 300, ...config }))
      }
      if (url === '/api/incident-llm-texts') {
        return Promise.resolve(jsonResponse({ items: [{ ...GENERATED, incident_title: '保存した件名', incident_status: 'open' }], next_cursor: null }))
      }
      return Promise.resolve(jsonResponse([]))
    }))
    renderChat(vi.fn(), { ...AUTH_DISABLED_ME, auth_enabled: true, username: 'alice', realm: 'local' })
    const section = await screen.findByRole('region', { name: '保存した要約' })
    expect(within(section).getByRole('link', { name: /保存した件名/ })).toBeInTheDocument()
    expect(messagesListElement()).not.toHaveTextContent('保存した件名')
    expect(screen.getByRole('button', { name: '送信' })).toBeDisabled()
  })

  describe('タイムラインからの引き継ぎ', () => {
    const VC = '11111111-1111-4111-8111-111111111111'
    const FROM = '2026-03-22T02:00:30.123Z'
    const TO = '2026-03-22T03:00:30.123Z'
    const handoff = (over: Partial<ChatHandoffInput['focus']> = {}, nonce = 1): ChatHandoffInput => ({
      focus: { from: FROM, to: TO, vcenterId: VC, narrowedBy: [], fromSavedSnapshot: false, ...over },
      nonce,
    })
    const chatPosts: Record<string, unknown>[] = []
    const previewPosts: Record<string, unknown>[] = []
    const stubFetch = () => {
      chatPosts.length = 0
      previewPosts.length = 0
      vi.stubGlobal(
        'fetch',
        vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
          const url = String(input)
          if (url.endsWith('/api/vcenters')) return Promise.resolve(jsonResponse([{ id: VC, name: 'vc-main' }]))
          if (url.endsWith('/api/chat/preview') && init?.method === 'POST') {
            previewPosts.push(JSON.parse(String(init.body)) as Record<string, unknown>)
            return Promise.resolve(new Response('{}', { status: 500 }))
          }
          if (url.endsWith('/api/chat') && init?.method === 'POST') {
            chatPosts.push(JSON.parse(String(init.body)) as Record<string, unknown>)
            return Promise.resolve(jsonResponse({ assistant_content: 'x', error: null }))
          }
          return Promise.resolve(new Response('not found', { status: 404 }))
        }),
      )
    }
    const send = async (count = 1) => {
      fireEvent.change(screen.getByPlaceholderText('質問を入力…'), { target: { value: 'q' } })
      await clickWhenEnabled('送信')
      await waitFor(() => expect(chatPosts).toHaveLength(count))
    }
    const NOTE = { name: 'タイムラインからの引き継ぎ' }
    const savedConversation = (rangeParts?: Partial<Record<string, string>>) =>
      writeChatPanelSnapshot(
        chatStorageScope,
        {
          messages: [{ role: 'user', content: '前の質問' }, { role: 'assistant', content: '前の回答' }],
          rangeParts: { fromDate: '2026-01-01', fromTime: '00:00', toDate: '2026-01-02', toTime: '00:00', ...rangeParts },
          rollingDurationMs: null,
          vcenterId: '',
          includePeriodMetricsCpu: true,
          includePeriodMetricsMemory: false,
          includePeriodMetricsDiskIo: false,
          includePeriodMetricsNetworkIo: false,
          draft: '書きかけの質問',
        },
        50,
      )
    beforeEach(() => localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'UTC'))

    it('期間と vCenter が入り、メッセージは自動で送らない。送る期間は秒・ミリ秒まで引き継いだ値と完全に一致する', async () => {
      stubFetch()
      renderChat(vi.fn(), AUTH_DISABLED_ME, handoff())
      await waitFor(() => expect(screen.getByLabelText('開始日')).toHaveValue('2026-03-22'))
      expect(screen.getByLabelText('開始時刻')).toHaveValue('02:00')
      expect(screen.getByLabelText('終了時刻')).toHaveValue('03:00')
      await waitFor(() => expect(screen.getByRole('combobox', { name: /vCenter/ })).toHaveValue(VC))
      expect(chatPosts).toHaveLength(0)
      await send()
      expect(chatPosts[0]).toMatchObject({ vcenter_id: VC, from: FROM, to: TO })
    })

    it('90 日ちょうどの期間は、そのまま送れる（分の 59 秒へ延びて 90 日を超えない）', async () => {
      stubFetch()
      const onError = vi.fn()
      const from = '2026-01-01T02:00:00.000Z'
      const to = '2026-04-01T02:00:00.000Z'
      renderChat(onError, AUTH_DISABLED_ME, handoff({ from, to }))
      await waitFor(() => expect(screen.getByLabelText('開始日')).toHaveValue('2026-01-01'))
      await send()
      expect(chatPosts[0]).toMatchObject({ from, to })
      expect(onError).not.toHaveBeenCalledWith(expect.stringContaining('90 日'))
    })

    it('1 分の期間は 1 分のまま送る（119 秒に広げない）', async () => {
      stubFetch()
      const from = '2026-03-22T02:05:00.000Z'
      const to = '2026-03-22T02:06:00.000Z'
      renderChat(vi.fn(), AUTH_DISABLED_ME, handoff({ from, to }))
      await waitFor(() => expect(screen.getByLabelText('開始日')).toHaveValue('2026-03-22'))
      await send()
      expect(chatPosts[0]).toMatchObject({ from, to })
    })

    it('夏時間が戻る日（America/New_York）でも、期間がずれない', async () => {
      localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'America/New_York')
      stubFetch()
      const first = { from: '2026-11-01T05:30:00.000Z', to: '2026-11-01T06:30:00.000Z' }
      const view = renderChat(vi.fn(), AUTH_DISABLED_ME, handoff(first))
      await waitFor(() => expect(screen.getByLabelText('開始日')).toHaveValue('2026-11-01'))
      await send()
      expect(chatPosts[0]).toMatchObject(first)
      const second = { from: '2026-11-01T06:10:00.000Z', to: '2026-11-01T06:40:00.000Z' }
      view.rerenderWithHandoff(handoff(second, 2))
      await waitFor(() => expect(screen.getByLabelText('開始時刻')).toHaveValue('01:10'))
      await send(2)
      expect(chatPosts[1]).toMatchObject(second)
    })

    it('表示のタイムゾーン（Asia/Tokyo）で入力欄に入り、秒を含み日付をまたぐ期間もそのまま送る', async () => {
      localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'Asia/Tokyo')
      stubFetch()
      const range = { from: '2026-03-21T14:59:30.250Z', to: '2026-03-21T15:00:30.750Z' }
      renderChat(vi.fn(), AUTH_DISABLED_ME, handoff(range))
      await waitFor(() => expect(screen.getByLabelText('開始時刻')).toHaveValue('23:59'))
      expect(screen.getByLabelText('終了時刻')).toHaveValue('00:00')
      await send()
      expect(chatPosts[0]).toMatchObject(range)
    })

    it('開始の部品を編集したら、その側だけ部品から組み直し、終了は引き継いだ値のまま', async () => {
      stubFetch()
      renderChat(vi.fn(), AUTH_DISABLED_ME, handoff())
      await waitFor(() => expect(screen.getByLabelText('開始日')).toHaveValue('2026-03-22'))
      fireEvent.change(screen.getByLabelText('開始時刻'), { target: { value: '02:10' } })
      await send()
      expect(chatPosts[0]).toMatchObject({ from: '2026-03-22T02:10:00.000Z', to: TO })
    })

    it('夏時間の戻りをまたぎ、壁時計では終了が開始より前に見える期間も、送信とプレビューで引き継いだ値のまま使う', async () => {
      localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'America/New_York')
      stubFetch()
      const range = { from: '2026-11-01T05:50:00.000Z', to: '2026-11-01T06:10:00.000Z' }
      const onError = vi.fn()
      renderChat(onError, AUTH_DISABLED_ME, handoff(range))
      await waitFor(() => expect(screen.getByLabelText('開始時刻')).toHaveValue('01:50'))
      expect(screen.getByLabelText('終了時刻')).toHaveValue('01:10')
      fireEvent.change(screen.getByPlaceholderText('質問を入力…'), { target: { value: 'q' } })
      await clickWhenEnabled('プレビュー')
      await waitFor(() => expect(previewPosts).toHaveLength(1))
      expect(previewPosts[0]).toMatchObject(range)
      await send()
      expect(chatPosts[0]).toMatchObject(range)
      expect(onError).not.toHaveBeenCalledWith(expect.stringContaining('開始は終了より前'))
    })

    it('片側だけ編集したとき、編集した側の順序の逆転は従来どおり止める', async () => {
      localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'America/New_York')
      stubFetch()
      const onError = vi.fn()
      renderChat(onError, AUTH_DISABLED_ME, handoff({ from: '2026-11-01T05:50:00.000Z', to: '2026-11-01T06:10:00.000Z' }))
      await waitFor(() => expect(screen.getByLabelText('開始時刻')).toHaveValue('01:50'))
      fireEvent.change(screen.getByLabelText('終了時刻'), { target: { value: '00:30' } })
      fireEvent.change(screen.getByPlaceholderText('質問を入力…'), { target: { value: 'q' } })
      await clickWhenEnabled('送信')
      await waitFor(() => expect(onError).toHaveBeenCalledWith('開始は終了より前の時刻にしてください。'))
      expect(chatPosts).toHaveLength(0)
    })

    it('片側だけ編集したとき、編集した側の存在しない時刻は従来どおり止める', async () => {
      localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'America/New_York')
      stubFetch()
      const onError = vi.fn()
      renderChat(onError, AUTH_DISABLED_ME, handoff({ from: '2026-03-08T12:00:00.000Z', to: '2026-03-08T15:00:00.000Z' }))
      await waitFor(() => expect(screen.getByLabelText('開始日')).toHaveValue('2026-03-08'))
      fireEvent.change(screen.getByLabelText('終了時刻'), { target: { value: '02:30' } })
      fireEvent.change(screen.getByPlaceholderText('質問を入力…'), { target: { value: 'q' } })
      await clickWhenEnabled('送信')
      await waitFor(() => expect(onError).toHaveBeenCalledWith(expect.stringContaining('存在しません')))
      expect(chatPosts).toHaveLength(0)
    })

    it('編集の結果が 90 日を超えるときは、送信せず日本語のエラーを出す', async () => {
      stubFetch()
      const onError = vi.fn()
      renderChat(onError, AUTH_DISABLED_ME, handoff({ from: '2026-01-01T02:00:00.000Z', to: '2026-04-01T02:00:00.000Z' }))
      await waitFor(() => expect(screen.getByLabelText('開始日')).toHaveValue('2026-01-01'))
      fireEvent.change(screen.getByLabelText('終了時刻'), { target: { value: '02:01' } })
      fireEvent.change(screen.getByPlaceholderText('質問を入力…'), { target: { value: 'q' } })
      await clickWhenEnabled('送信')
      await waitFor(() => expect(onError).toHaveBeenCalledWith('期間は 90 日以内にしてください。'))
      expect(chatPosts).toHaveLength(0)
    })

    it('引き継いだ期間は sessionStorage に残り、開き直しても黙って変わらない', async () => {
      stubFetch()
      const view = renderChat(vi.fn(), AUTH_DISABLED_ME, handoff())
      await waitFor(() => expect(screen.getByLabelText('開始日')).toHaveValue('2026-03-22'))
      await waitFor(() =>
        expect(JSON.parse(sessionStorage.getItem(CHAT_PANEL_STORAGE_KEY) ?? '{}').exactRange).toMatchObject({
          from: FROM,
          to: TO,
        }),
      )
      view.unmount()
      renderChat()
      await waitFor(() => expect(screen.getByLabelText('開始日')).toHaveValue('2026-03-22'))
      await send()
      expect(chatPosts[0]).toMatchObject({ from: FROM, to: TO })
    })

    it('「直近 N」の追随を止める（引き継いだ期間のまま、時間が経っても直近に動かない）', async () => {
      stubFetch()
      renderChat(vi.fn(), AUTH_DISABLED_ME, handoff())
      await waitFor(() => expect(screen.getByLabelText('開始日')).toHaveValue('2026-03-22'))
      const summary = screen.getByText('表示期間').closest('summary')!
      expect(within(summary).queryByText(/直近/)).not.toBeInTheDocument()
      expect(within(summary).getByText(/^2026-03-22 ～ 2026-03-22$/)).toBeInTheDocument()
    })

    it('引き継いだら、会話の有無に関わらず注記を出し、絞り込みは引き継がれないことを書く', async () => {
      stubFetch()
      renderChat(vi.fn(), AUTH_DISABLED_ME, handoff())
      const note = await screen.findByRole('note', NOTE)
      expect(note).toHaveTextContent('タイムラインの期間と vCenter を引き継ぎました。')
      expect(note).toHaveTextContent('絞り込み（対象・種別・起点・最小スコア・しきい値）は引き継がれません。')
      expect(note).not.toHaveTextContent('反映されていません')
      expect(note).not.toHaveTextContent('以前の会話')
      expect(note).not.toHaveTextContent('スナップショット')
    })

    it('タイムラインで絞っていたものは、反映されていないことを書く', async () => {
      stubFetch()
      renderChat(vi.fn(), AUTH_DISABLED_ME, handoff({ narrowedBy: ['対象', '起点'] }))
      expect(await screen.findByRole('note', NOTE)).toHaveTextContent(
        'タイムラインで絞っていた対象・起点は、チャットの集計に反映されていません。',
      )
    })

    it('保存済みのスナップショットから渡したときは、現在のデータで集計することを書く', async () => {
      stubFetch()
      renderChat(vi.fn(), AUTH_DISABLED_ME, handoff({ fromSavedSnapshot: true }))
      expect(await screen.findByRole('note', NOTE)).toHaveTextContent(
        'チャットは現在のデータで集計します。元のデータが保持期間を過ぎていると、内容が少ないか空になります。',
      )
    })

    it('下書き・会話・ほかの条件は壊さず、会話があれば前の期間のものと書き、送信しても注記は残る', async () => {
      stubFetch()
      savedConversation()
      renderChat(vi.fn(), AUTH_DISABLED_ME, handoff())
      await waitFor(() => expect(screen.getByLabelText('開始日')).toHaveValue('2026-03-22'))
      expect(screen.getByPlaceholderText('質問を入力…')).toHaveValue('書きかけの質問')
      expect(screen.getByText('前の質問')).toBeInTheDocument()
      expect(screen.getByText('前の回答')).toBeInTheDocument()
      expect(screen.getByRole('checkbox', { name: /^CPU 使用率$/ })).toBeChecked()
      const note = screen.getByRole('note', NOTE)
      expect(note).toHaveTextContent('以前の会話は前の期間のものです。')
      await clickWhenEnabled('送信')
      await waitFor(() => expect(chatPosts).toHaveLength(1))
      expect(screen.getByRole('note', NOTE)).toBeInTheDocument()
    })

    it('「閉じる」で注記が消える', async () => {
      stubFetch()
      renderChat(vi.fn(), AUTH_DISABLED_ME, handoff())
      fireEvent.click(within(await screen.findByRole('note', NOTE)).getByRole('button', { name: '閉じる' }))
      expect(screen.queryByRole('note', NOTE)).not.toBeInTheDocument()
    })

    it('「会話をクリア」で注記が消える', async () => {
      stubFetch()
      savedConversation()
      renderChat(vi.fn(), AUTH_DISABLED_ME, handoff())
      await screen.findByRole('note', NOTE)
      fireEvent.click(screen.getByRole('button', { name: '会話をクリア' }))
      await answerConfirm('クリアする', '会話のクリア')
      await waitFor(() => expect(screen.queryByRole('note', NOTE)).not.toBeInTheDocument())
    })

    it('次の引き継ぎで注記が入れ替わる。同じ引き継ぎは再適用せず、適用したことを知らせる', async () => {
      stubFetch()
      const onApplied = vi.fn()
      const first = handoff({ narrowedBy: ['対象'] })
      const tree = (h: ChatHandoffInput | null) => chatTree(vi.fn(), AUTH_DISABLED_ME, h, onApplied)
      const view = render(tree(first))
      await waitFor(() => expect(onApplied).toHaveBeenCalledTimes(1))
      fireEvent.change(screen.getByLabelText('開始日'), { target: { value: '2026-04-01' } })
      view.rerender(tree(first))
      expect(screen.getByLabelText('開始日')).toHaveValue('2026-04-01')
      expect(onApplied).toHaveBeenCalledTimes(1)
      view.rerender(tree(handoff({ vcenterId: null, from: '2026-05-01T00:00:00.000Z', to: '2026-05-01T02:00:00.000Z' }, 2)))
      await waitFor(() => expect(screen.getByLabelText('開始日')).toHaveValue('2026-05-01'))
      expect(screen.getByRole('combobox', { name: /vCenter/ })).toHaveValue('')
      expect(screen.getByRole('note', NOTE)).not.toHaveTextContent('反映されていません')
    })

    it('90 日を超える期間は適用せず、理由を示す', async () => {
      stubFetch()
      const onError = vi.fn()
      const onApplied = vi.fn()
      render(chatTree(onError, AUTH_DISABLED_ME, handoff({ from: '2026-01-01T00:00:00.000Z', to: '2026-06-01T00:00:00.000Z' }), onApplied))
      await waitFor(() => expect(onError).toHaveBeenCalledWith(expect.stringContaining('90 日')))
      expect(onApplied).toHaveBeenCalled()
      expect(screen.getByLabelText('開始日')).not.toHaveValue('2026-01-01')
      expect(screen.queryByRole('note', NOTE)).not.toBeInTheDocument()
    })

    describe('出来事の説明（Issue #557）', () => {
      const EXPLAIN_NOTE = { name: '出来事の説明の下書き' }
      const DRAFT = '次の出来事について説明してください。\n- 種別: vim.event.HostConnectionLostEvent'

      it('期間・vCenter と質問の下書きが入り、送信もプレビューもしない。注記は説明の文にする', async () => {
        stubFetch()
        renderChat(vi.fn(), AUTH_DISABLED_ME, handoff({ origin: 'explain', draft: DRAFT }))
        await waitFor(() => expect(screen.getByPlaceholderText('質問を入力…')).toHaveValue(DRAFT))
        await waitFor(() => expect(screen.getByRole('combobox', { name: /vCenter/ })).toHaveValue(VC))
        expect(screen.getByLabelText('開始時刻')).toHaveValue('02:00')
        const note = screen.getByRole('note', EXPLAIN_NOTE)
        expect(note).toHaveTextContent('質問の下書きを入れました。送信するまで LLM には送りません。')
        expect(note).toHaveTextContent('チャットの集計は対象で絞りません')
        expect(screen.queryByRole('note', NOTE)).not.toBeInTheDocument()
        // 引き継ぎの後にしばらく待っても、送信・プレビューの要求は出ない
        await new Promise((r) => setTimeout(r, 50))
        expect(chatPosts).toHaveLength(0)
        expect(previewPosts).toHaveLength(0)
        // 利用者が送信すると、下書きのまま、引き継いだ期間で送る
        await clickWhenEnabled('送信')
        await waitFor(() => expect(chatPosts).toHaveLength(1))
        expect(chatPosts[0]).toMatchObject({ vcenter_id: VC, from: FROM, to: TO })
        expect(JSON.stringify(chatPosts[0].messages)).toContain('HostConnectionLostEvent')
      })

      it('書きかけの下書きは消さず、末尾に足す', async () => {
        stubFetch()
        savedConversation()
        renderChat(vi.fn(), AUTH_DISABLED_ME, handoff({ origin: 'explain', draft: DRAFT }))
        await waitFor(() => expect(screen.getByPlaceholderText('質問を入力…')).toHaveValue(`書きかけの質問\n\n${DRAFT}`))
        expect(screen.getByRole('note', EXPLAIN_NOTE)).toHaveTextContent('以前の会話は前の期間のものです。')
      })

      it('同じ質問がすでに下書きにあれば、もう一度は足さない（期間と注記は当てる）', async () => {
        stubFetch()
        const onApplied = vi.fn()
        const tree = (h: ChatHandoffInput | null) => chatTree(vi.fn(), AUTH_DISABLED_ME, h, onApplied)
        const view = render(tree(handoff({ origin: 'explain', draft: DRAFT })))
        await waitFor(() => expect(screen.getByPlaceholderText('質問を入力…')).toHaveValue(DRAFT))
        fireEvent.change(screen.getByLabelText('開始日'), { target: { value: '2026-04-01' } })
        view.rerender(tree(handoff({ origin: 'explain', draft: DRAFT }, 2)))
        await waitFor(() => expect(screen.getByLabelText('開始日')).toHaveValue('2026-03-22'))
        expect(screen.getByPlaceholderText('質問を入力…')).toHaveValue(DRAFT)
        expect(screen.getByRole('note', EXPLAIN_NOTE)).toBeInTheDocument()
      })

      it('保存結果の表示中に開いたときは、現在のデータで集計することを書く', async () => {
        stubFetch()
        renderChat(vi.fn(), AUTH_DISABLED_ME, handoff({ origin: 'explain', draft: DRAFT, fromSavedSnapshot: true }))
        expect(await screen.findByRole('note', EXPLAIN_NOTE)).toHaveTextContent('チャットは現在のデータで集計します。')
      })

      it('注記は、範囲の出来事と vCenter の無い出来事でも事実のとおりに書く', async () => {
        stubFetch()
        renderChat(
          vi.fn(),
          AUTH_DISABLED_ME,
          handoff({ origin: 'explain', draft: DRAFT, vcenterId: null, explainSpanned: true }),
        )
        const note = await screen.findByRole('note', EXPLAIN_NOTE)
        expect(note).toHaveTextContent('始まりの 30 分前から終わりの 30 分後まで')
        expect(note).toHaveTextContent('vCenter は指定なし（すべて）')
        expect(note).not.toHaveTextContent('出来事の vCenter')
        expect(note).not.toHaveTextContent('前後 30 分')
      })

      it('対象の名前を匿名化の登録として送信とプレビューに付け、開き直しても保ち、会話のクリアで外す', async () => {
        stubFetch()
        const first = renderChat(vi.fn(), AUTH_DISABLED_ME, handoff({ origin: 'explain', draft: DRAFT, entityName: 'vm-secret-01' }))
        await waitFor(() => expect(screen.getByPlaceholderText('質問を入力…')).toHaveValue(DRAFT))
        await clickWhenEnabled('プレビュー')
        await waitFor(() => expect(previewPosts).toHaveLength(1))
        expect(previewPosts[0].anonymize_entity_names).toEqual(['vm-secret-01'])
        // 下書きの保存は入力のたびではなく少し待ってから行うので、名前と下書きの両方が保存されるのを待つ
        await waitFor(() =>
          expect(JSON.parse(sessionStorage.getItem(CHAT_PANEL_STORAGE_KEY) ?? '{}')).toMatchObject({
            anonymizeEntityNames: ['vm-secret-01'],
            draft: DRAFT,
          }),
        )
        first.unmount()
        renderChat()
        await waitFor(() => expect(screen.getByPlaceholderText('質問を入力…')).toHaveValue(DRAFT))
        await clickWhenEnabled('送信')
        await waitFor(() => expect(chatPosts).toHaveLength(1))
        expect(chatPosts[0].anonymize_entity_names).toEqual(['vm-secret-01'])
        fireEvent.click(screen.getByRole('button', { name: '会話をクリア' }))
        await answerConfirm('クリアする', '会話のクリア')
        fireEvent.change(screen.getByPlaceholderText('質問を入力…'), { target: { value: '次の質問' } })
        await clickWhenEnabled('送信')
        await waitFor(() => expect(chatPosts).toHaveLength(2))
        expect(chatPosts[1]).not.toHaveProperty('anonymize_entity_names')
      })

      it('会話をクリアしても、下書きに残っている名前は匿名化の登録に残す', async () => {
        stubFetch()
        savedConversation()
        const draft = '次の出来事について説明してください。\n- 対象: vm-secret-01'
        renderChat(vi.fn(), AUTH_DISABLED_ME, handoff({ origin: 'explain', draft, entityName: 'vm-secret-01' }))
        await waitFor(() => expect(screen.getByPlaceholderText('質問を入力…')).toHaveValue(`書きかけの質問\n\n${draft}`))
        fireEvent.click(screen.getByRole('button', { name: '会話をクリア' }))
        await answerConfirm('クリアする', '会話のクリア')
        // 会話のクリアは下書きを消さない
        expect(screen.getByPlaceholderText('質問を入力…')).toHaveValue(`書きかけの質問\n\n${draft}`)
        await clickWhenEnabled('送信')
        await waitFor(() => expect(chatPosts).toHaveLength(1))
        expect(JSON.stringify(chatPosts[0].messages)).toContain('vm-secret-01')
        expect(chatPosts[0].anonymize_entity_names).toEqual(['vm-secret-01'])
      })

      describe('匿名化の登録の上限（20 件）', () => {
        const draftOf = (i: number) => `次の出来事について説明してください。\n- 対象: vm-n${i}`
        const draftWithoutEntityOf = (i: number) => `次の出来事について説明してください。\n- 種別: t${i}`
        const explainOf = (i: number) => ({
          origin: 'explain' as const,
          draft: draftOf(i),
          draftWithoutEntity: draftWithoutEntityOf(i),
          entityName: `vm-n${i}`,
        })

        async function openTwenty() {
          const onApplied = vi.fn()
          const tree = (h: ChatHandoffInput | null) => chatTree(vi.fn(), AUTH_DISABLED_ME, h, onApplied)
          const view = render(tree(handoff(explainOf(0), 1)))
          await waitFor(() => expect(onApplied).toHaveBeenCalledTimes(1))
          for (let i = 1; i < 20; i++) {
            view.rerender(tree(handoff(explainOf(i), i + 1)))
            await waitFor(() => expect(onApplied).toHaveBeenCalledTimes(i + 1))
          }
          return { view, tree, onApplied }
        }

        it('どの名前もまだ下書きにあるときは、21 件目の対象の行を入れず、名前も足さず、注記で知らせる', async () => {
          stubFetch()
          const { view, tree, onApplied } = await openTwenty()
          view.rerender(tree(handoff(explainOf(20), 21)))
          await waitFor(() => expect(onApplied).toHaveBeenCalledTimes(21))
          const draft = screen.getByPlaceholderText('質問を入力…') as HTMLTextAreaElement
          expect(draft.value).toContain(draftWithoutEntityOf(20))
          expect(draft.value).not.toContain('vm-n20')
          expect(draft.value).toContain('vm-n0\n')
          expect(screen.getByRole('note', EXPLAIN_NOTE)).toHaveTextContent('対象の名前は入れていません（匿名化の登録の上限）')
          await clickWhenEnabled('送信')
          await waitFor(() => expect(chatPosts).toHaveLength(1))
          const names = chatPosts[0].anonymize_entity_names as string[]
          expect(names).toHaveLength(20)
          expect(names).toContain('vm-n0')
          expect(names).not.toContain('vm-n20')
        })

        it('下書きにも会話にも無い名前から外して、21 件目の名前を入れる', async () => {
          stubFetch()
          const { view, tree, onApplied } = await openTwenty()
          // 利用者が下書きから最初の出来事を消す
          const box = screen.getByPlaceholderText('質問を入力…') as HTMLTextAreaElement
          fireEvent.change(box, { target: { value: box.value.replace(draftOf(0), '') } })
          view.rerender(tree(handoff(explainOf(20), 21)))
          await waitFor(() => expect(onApplied).toHaveBeenCalledTimes(21))
          expect(box.value).toContain(draftOf(20))
          expect(screen.getByRole('note', EXPLAIN_NOTE)).not.toHaveTextContent('匿名化の登録の上限')
          await clickWhenEnabled('送信')
          await waitFor(() => expect(chatPosts).toHaveLength(1))
          const names = chatPosts[0].anonymize_entity_names as string[]
          expect(names).toHaveLength(20)
          expect(names).not.toContain('vm-n0')
          expect(names).toContain('vm-n1')
          expect(names).toContain('vm-n20')
        })
      })
    })
  })

  it('「表示期間」の要約は、開き直しても「直近 N」か手入力かを保つ', async () => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(jsonResponse([]))))
    const first = renderChat()
    const summary = () => screen.getByText('表示期間').closest('summary')!
    expect(within(summary()).getByText('直近24時間')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '過去 7 日' }))
    expect(within(summary()).getByText('直近 7 日')).toBeInTheDocument()
    await waitFor(() =>
      expect(JSON.parse(sessionStorage.getItem(CHAT_PANEL_STORAGE_KEY) ?? '{}').rollingDurationMs).toBe(
        7 * 86400000,
      ),
    )
    first.unmount()
    const second = renderChat()
    await waitFor(() => expect(within(summary()).getByText('直近 7 日')).toBeInTheDocument())
    fireEvent.change(screen.getByLabelText('開始日'), { target: { value: '2026-01-01' } })
    await waitFor(() =>
      expect(JSON.parse(sessionStorage.getItem(CHAT_PANEL_STORAGE_KEY) ?? '{}').rollingDurationMs).toBeNull(),
    )
    second.unmount()
    renderChat()
    await waitFor(() => expect(within(summary()).getByText(/^2026-01-01 ～ /)).toBeInTheDocument())
  })

  it('コンポーザーは入力欄ラッパーが先・送信ボタンが後の子要素順になる', async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url.endsWith('/api/vcenters')) {
        return Promise.resolve(jsonResponse([]))
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })
    vi.stubGlobal('fetch', fetchMock)

    const { container } = renderChat()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalled()
    })

    const composer = container.querySelector('.chat-panel__composer')
    expect(composer).toBeInstanceOf(HTMLElement)
    const kids = composer ? Array.from(composer.children) : []
    expect(kids.length).toBe(3)
    expect(kids[0].className).toMatch(/chat-panel__composer-field/)
    expect(kids[1]).toBeInstanceOf(HTMLButtonElement)
    expect((kids[1] as HTMLButtonElement).getAttribute('aria-label')).toBe('プレビュー')
    expect(kids[2]).toBeInstanceOf(HTMLButtonElement)
    expect((kids[2] as HTMLButtonElement).getAttribute('aria-label')).toBe('送信')
  })

  it('ChatPanel.css でコンポーザーが横並び（flex-direction: row）になる', () => {
    const css = readChatPanelCss()
    expect(css).toMatch(/\.chat-panel__composer\s*\{[^}]*flex-direction:\s*row/s)
  })

  it('ChatPanel.css の狭い画面メディアクエリ内でコンポーザーが縦積みになる', () => {
    const css = readChatPanelCss()
    const mediaStart = css.indexOf('@media (max-width: 768px)')
    expect(mediaStart).toBeGreaterThanOrEqual(0)
    expect(css.slice(mediaStart)).toMatch(/\.chat-panel__composer[\s\S]*?flex-direction:\s*column/)
  })

  it('ChatPanel.css でコンポーザー内 textarea の上限幅が 560px より広い', () => {
    const css = readChatPanelCss()
    expect(css).toMatch(/\.chat-panel__composer\s+textarea\s*\{[^}]*max-width:\s*min\(\s*100%\s*,\s*960px\s*\)/s)
  })

  it('メッセージ入力 textarea は .chat-panel__composer-field 内にある', async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url.endsWith('/api/vcenters')) {
        return Promise.resolve(jsonResponse([]))
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })
    vi.stubGlobal('fetch', fetchMock)

    const { container } = renderChat()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalled()
    })

    const field = container.querySelector('.chat-panel__composer-field')
    expect(field).toBeInstanceOf(HTMLElement)
    expect(field?.querySelector('textarea[placeholder="質問を入力…"]')).toBeInstanceOf(
      HTMLTextAreaElement,
    )
  })

  it('サンプルをクリックするたび下書きへ即時追記され、クリック順が反映される', async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url.endsWith('/api/vcenters')) {
        return Promise.resolve(jsonResponse([]))
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })
    vi.stubGlobal('fetch', fetchMock)

    renderChat()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalled()
    })

    fireEvent.click(screen.getByRole('button', { name: 'サンプル「メトリクス併用」' }))
    fireEvent.click(screen.getByRole('button', { name: 'サンプル「期間の要約」' }))

    const ta = screen.getByPlaceholderText('質問を入力…') as HTMLTextAreaElement
    expect(ta.value).toContain('## メトリクス観測')
    expect(ta.value).toContain('## 上位イベント（重要度順）')
    expect(ta.value.indexOf('## メトリクス観測')).toBeLessThan(
      ta.value.indexOf('## 上位イベント（重要度順）'),
    )
  })

  it('サンプル挿入は既存下書きの末尾に追記する', async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url.endsWith('/api/vcenters')) {
        return Promise.resolve(jsonResponse([]))
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })
    vi.stubGlobal('fetch', fetchMock)

    renderChat()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalled()
    })

    fireEvent.change(screen.getByPlaceholderText('質問を入力…'), { target: { value: '既存' } })
    fireEvent.click(screen.getByRole('button', { name: 'サンプル「期間の要約」' }))

    const ta = screen.getByPlaceholderText('質問を入力…') as HTMLTextAreaElement
    expect(ta.value.startsWith('既存')).toBe(true)
    expect(ta.value).toContain('## 上位イベント（重要度順）')
  })

  it('送信中はサンプルチップが無効になる', async () => {
    let releasePost: (() => void) | undefined
    const postPromise = new Promise<Response>((resolve) => {
      releasePost = () => {
        resolve(jsonResponse({ assistant_content: '遅延回答', error: null }))
      }
    })

    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/api/vcenters')) {
        return Promise.resolve(jsonResponse([]))
      }
      if (url.endsWith('/api/chat') && init?.method === 'POST') {
        return postPromise
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })
    vi.stubGlobal('fetch', fetchMock)

    renderChat()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalled()
    })

    fireEvent.change(screen.getByPlaceholderText('質問を入力…'), { target: { value: 'q' } })
    await clickWhenEnabled('送信')

    await waitFor(() => {
      expect(screen.getByText('応答を生成しています…')).toBeInTheDocument()
    })

    expect(screen.getByRole('button', { name: 'サンプル「期間の要約」' })).toBeDisabled()

    releasePost?.()
    await waitFor(() => {
      expect(screen.getByText('遅延回答')).toBeInTheDocument()
    })
  })

  it('回答をコピーでクリップボードに該当アシスタント本文が入る', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    vi.stubGlobal('navigator', {
      ...navigator,
      clipboard: { writeText },
    })

    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/api/vcenters')) {
        return Promise.resolve(jsonResponse([]))
      }
      if (url.endsWith('/api/chat') && init?.method === 'POST') {
        return Promise.resolve(jsonResponse({ assistant_content: '最終回答', error: null }))
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })
    vi.stubGlobal('fetch', fetchMock)

    renderChat()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalled()
    })

    fireEvent.change(screen.getByPlaceholderText('質問を入力…'), {
      target: { value: 'q' },
    })
    await clickWhenEnabled('送信')
    await waitFor(() => {
      expect(screen.getByText('最終回答')).toBeInTheDocument()
    })

    const conversation = screen.getByRole('list', { name: '会話' })
    fireEvent.click(within(conversation).getByRole('button', { name: '回答をコピー' }))

    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith('最終回答')
    })
  })

  it(
    'アシスタントが2件のときそれぞれの回答をコピーできる',
    async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    vi.stubGlobal('navigator', {
      ...navigator,
      clipboard: { writeText },
    })

    let postCount = 0
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/api/vcenters')) {
        return Promise.resolve(jsonResponse([]))
      }
      if (url.endsWith('/api/chat') && init?.method === 'POST') {
        postCount += 1
        const body = JSON.parse(String(init.body)) as { messages?: { role: string; content: string }[] }
        const lastUser = [...(body.messages ?? [])].reverse().find((m) => m.role === 'user')
        if (postCount === 1) {
          expect(lastUser?.content).toBe('一問目')
          return Promise.resolve(jsonResponse({ assistant_content: '回答A', error: null }))
        }
        expect(lastUser?.content).toBe('二問目')
        return Promise.resolve(jsonResponse({ assistant_content: '回答B', error: null }))
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })
    vi.stubGlobal('fetch', fetchMock)

    renderChat()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalled()
    })

    const ta = screen.getByPlaceholderText('質問を入力…')
    fireEvent.change(ta, { target: { value: '一問目' } })
    await clickWhenEnabled('送信')
    await waitFor(() => {
      expect(postCount).toBe(1)
    })

    fireEvent.change(ta, { target: { value: '二問目' } })
    await clickWhenEnabled('送信')
    await waitFor(() => {
      expect(postCount).toBe(2)
    })

    const conversation = screen.getByRole('list', { name: '会話' })
    let copyButtons: HTMLButtonElement[] = []
    await waitFor(() => {
      copyButtons = within(conversation).getAllByRole('button', { name: '回答をコピー' }) as HTMLButtonElement[]
      expect(copyButtons.length).toBe(2)
    })

    fireEvent.click(copyButtons[0] as HTMLButtonElement)
    await waitFor(() => {
      expect(writeText).toHaveBeenLastCalledWith('回答A')
    })

    fireEvent.click(copyButtons[1] as HTMLButtonElement)
    await waitFor(() => {
      expect(writeText).toHaveBeenLastCalledWith('回答B')
    })
  },
    15_000,
  )

  it('Enter キーで送信される', async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/api/vcenters')) {
        return Promise.resolve(jsonResponse([]))
      }
      if (url.endsWith('/api/chat') && init?.method === 'POST') {
        return Promise.resolve(jsonResponse({ assistant_content: 'ok', error: null }))
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })
    vi.stubGlobal('fetch', fetchMock)

    renderChat()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalled()
    })

    const ta = screen.getByPlaceholderText('質問を入力…')
    fireEvent.change(ta, { target: { value: 'enter で送る' } })
    fireEvent.keyDown(ta, { key: 'Enter', code: 'Enter', shiftKey: false })

    await waitFor(() => {
      expect(screen.getByText('ok')).toBeInTheDocument()
    })
  })

  it('IME 確定中は Enter で送信しない', async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/api/vcenters')) {
        return Promise.resolve(jsonResponse([]))
      }
      if (url.endsWith('/api/chat') && init?.method === 'POST') {
        return Promise.resolve(jsonResponse({ assistant_content: 'no', error: null }))
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })
    vi.stubGlobal('fetch', fetchMock)

    renderChat()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalled()
    })

    const ta = screen.getByPlaceholderText('質問を入力…')
    fireEvent.change(ta, { target: { value: '変換中' } })
    fireEvent.compositionStart(ta)

    const evt = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true })
    Object.defineProperty(evt, 'isComposing', { value: true })
    ta.dispatchEvent(evt)

    const posts = fetchMock.mock.calls.filter(
      (c) => String(c[0]).endsWith('/api/chat') && (c[1] as RequestInit)?.method === 'POST',
    )
    expect(posts.length).toBe(0)

    fireEvent.compositionEnd(ta)
  })

  it('Shift+Enter では送信せず改行だけされる', async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      void init
      const url = String(input)
      if (url.endsWith('/api/vcenters')) {
        return Promise.resolve(jsonResponse([]))
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })
    vi.stubGlobal('fetch', fetchMock)

    renderChat()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalled()
    })

    const ta = screen.getByPlaceholderText('質問を入力…')
    fireEvent.change(ta, { target: { value: 'line1' } })
    fireEvent.keyDown(ta, { key: 'Enter', code: 'Enter', shiftKey: true })

    await waitFor(() => {
      expect(ta).toHaveValue('line1\n')
    })

    const posts = fetchMock.mock.calls.filter(
      (c) => String(c[0]).endsWith('/api/chat') && (c[1] as RequestInit)?.method === 'POST',
    )
    expect(posts.length).toBe(0)
  })

  it('会話をクリアで確認後にメッセージが空になる', async () => {
    // ブラウザ標準の confirm() に戻ったら、確定しないので会話が消えずに落ちる
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false)

    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/api/vcenters')) {
        return Promise.resolve(jsonResponse([]))
      }
      if (url.endsWith('/api/chat') && init?.method === 'POST') {
        return Promise.resolve(jsonResponse({ assistant_content: 'a', error: null }))
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })
    vi.stubGlobal('fetch', fetchMock)

    renderChat()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalled()
    })

    fireEvent.change(screen.getByPlaceholderText('質問を入力…'), {
      target: { value: 'q' },
    })
    await clickWhenEnabled('送信')
    await waitFor(() => {
      expect(screen.getByText('a')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole('button', { name: '会話をクリア' }))
    const dialog = await screen.findByRole('alertdialog', { name: '会話のクリア' })
    expect(dialog).toHaveTextContent('チャットの会話をすべて削除しますか？')
    expect(dialog).toHaveTextContent('このブラウザのタブに保存している会話も削除されます。この操作は元に戻せません。')
    // 確定するまでは消さない
    expect(screen.getByText('a')).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'クリアする' }))

    await waitFor(() => expect(screen.queryByText('a')).not.toBeInTheDocument())
    expect(screen.queryByText('q')).not.toBeInTheDocument()
    expect(confirmSpy).not.toHaveBeenCalled()
    confirmSpy.mockRestore()
  })

  it.each([
    ['キャンセル', false],
    ['タブを離れる', true],
  ])('会話をクリアの確認で%sと、会話は残る', async (_label, leave) => {
    writeChatPanelSnapshot(
      chatStorageScope,
      {
        messages: [{ role: 'user', content: '残る質問' }, { role: 'assistant', content: '残る回答' }],
        rangeParts: { fromDate: '2026-01-01', fromTime: '00:00', toDate: '2026-01-02', toTime: '23:59' },
        vcenterId: '',
        includePeriodMetricsCpu: false,
        includePeriodMetricsMemory: false,
        includePeriodMetricsDiskIo: false,
        includePeriodMetricsNetworkIo: false,
        draft: '',
      },
      200,
    )
    vi.stubGlobal('fetch', vi.fn(async () => jsonResponse([])))
    const view = render(chatTree())
    await screen.findByText('残る回答')
    fireEvent.click(screen.getByRole('button', { name: '会話をクリア' }))
    const dialog = await screen.findByRole('alertdialog', { name: '会話のクリア' })
    if (leave) {
      view.rerender(chatTree(vi.fn(), AUTH_DISABLED_ME, null, undefined, false))
      await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
      view.rerender(chatTree())
    } else {
      fireEvent.click(within(dialog).getByRole('button', { name: 'キャンセル' }))
    }
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(screen.getByText('残る回答')).toBeInTheDocument()
    expect(sessionStorage.getItem(CHAT_PANEL_STORAGE_KEY)).not.toBeNull()
  })

  it('送信中は会話リストにプレースホルダが表示され ul に aria-busy が付く', async () => {
    let resolveChat!: (r: Response) => void
    const chatPromise = new Promise<Response>((res) => {
      resolveChat = res
    })

    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/api/vcenters')) {
        return Promise.resolve(jsonResponse([]))
      }
      if (url.endsWith('/api/chat') && init?.method === 'POST') {
        return chatPromise
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })
    vi.stubGlobal('fetch', fetchMock)

    renderChat()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalled()
    })

    fireEvent.change(screen.getByPlaceholderText('質問を入力…'), {
      target: { value: '保留テスト' },
    })
    await clickWhenEnabled('送信')

    await waitFor(() => {
      expect(screen.getByText('応答を生成しています…')).toBeInTheDocument()
    })
    const sendBtn = screen.getByRole('button', { name: '送信中' })
    expect(sendBtn).toBeDisabled()
    expect(sendBtn).toHaveAttribute('aria-busy', 'true')
    expect(messagesListElement()).toHaveAttribute('aria-busy', 'true')

    resolveChat(jsonResponse({ assistant_content: '完了', error: null }))

    await waitFor(() => {
      expect(screen.queryByText('応答を生成しています…')).not.toBeInTheDocument()
    })
    expect(messagesListElement()).toHaveAttribute('aria-busy', 'false')
    const sendAfter = screen.getByRole('button', { name: '送信' })
    expect(sendAfter.getAttribute('aria-busy')).not.toBe('true')
  })

  it('送信時にメトリクス有効化フラグと CPU・メモリの閾値が POST 本文に含まれ、ディスクとネットワークの閾値は送らない', async () => {
    let sentBody: Record<string, unknown> | null = null
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/api/vcenters')) {
        return Promise.resolve(jsonResponse([]))
      }
      if (url.endsWith('/api/chat') && init?.method === 'POST') {
        const body = JSON.parse(String(init.body)) as {
          include_period_metrics_cpu?: boolean
          metric_threshold_cpu_pct?: number
          metric_threshold_memory_pct?: number
        }
        expect(body.include_period_metrics_cpu).toBe(true)
        expect(body.metric_threshold_cpu_pct).toBe(80)
        expect(body.metric_threshold_memory_pct).toBe(85)
        sentBody = body as Record<string, unknown>
        return Promise.resolve(jsonResponse({ assistant_content: 'x', error: null }))
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })
    vi.stubGlobal('fetch', fetchMock)

    renderChat()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalled()
    })

    fireEvent.click(screen.getByRole('checkbox', { name: /^CPU 使用率$/ }))
    fireEvent.change(screen.getByPlaceholderText('質問を入力…'), {
      target: { value: 'q' },
    })
    await clickWhenEnabled('送信')

    await waitFor(() => {
      const posts = fetchMock.mock.calls.filter(
        (c) => String(c[0]).endsWith('/api/chat') && (c[1] as RequestInit)?.method === 'POST',
      )
      expect(posts.length).toBeGreaterThanOrEqual(1)
    })
    expect(sentBody).toMatchObject({
      include_period_metrics_cpu: true,
      metric_threshold_cpu_pct: 80,
      metric_threshold_memory_pct: 85,
    })
    // 値が KB/s の指標に % の閾値は当てられないので、欄も送信もない（Issue #316）
    expect(sentBody).not.toHaveProperty('metric_threshold_disk_pct')
    expect(sentBody).not.toHaveProperty('metric_threshold_network_pct')
    expect(screen.queryByRole('spinbutton', { name: /ディスク|Disk/ })).toBeNull()
    expect(screen.queryByRole('spinbutton', { name: /ネットワーク|Network/ })).toBeNull()
  })

  it('WEB 調査情報トグルは表示せず、include_research を送らない（サーバ既定 true に委ねる）', async () => {
    const sentBodies: Record<string, unknown>[] = []
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/api/vcenters')) {
        return Promise.resolve(jsonResponse([]))
      }
      if (url.endsWith('/api/chat') && init?.method === 'POST') {
        sentBodies.push(JSON.parse(String(init.body)) as Record<string, unknown>)
        return Promise.resolve(jsonResponse({ assistant_content: 'x', error: null }))
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })
    vi.stubGlobal('fetch', fetchMock)

    renderChat()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalled()
    })

    expect(
      screen.queryByRole('checkbox', { name: /WEB 調査情報を応答に付記/ }),
    ).not.toBeInTheDocument()

    fireEvent.change(screen.getByPlaceholderText('質問を入力…'), {
      target: { value: 'q1' },
    })
    await clickWhenEnabled('送信')
    await waitFor(() => {
      expect(sentBodies).toHaveLength(1)
    })
    expect(sentBodies[0]).not.toHaveProperty('include_research')
  })

  it('WEB 検索トグルはサーバが利用可能なときだけ表示し、ON で enable_web_search: true を送る', async () => {
    writeStoredChatWebSearchPrefs({ scope: 'incidents', aggressiveness: 'aggressive' })
    const sentBodies: {
      enable_web_search?: boolean
      web_search_scope?: string
      web_search_aggressiveness?: string
    }[] = []
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/api/vcenters')) {
        return Promise.resolve(jsonResponse([]))
      }
      if (url.endsWith('/api/config')) {
        return Promise.resolve(
          jsonResponse({
            event_retention_days: 7,
            metric_retention_days: 7,
            perf_sample_interval_seconds: 300,
            chat_web_search_available: true,
          }),
        )
      }
      if (url.endsWith('/api/chat') && init?.method === 'POST') {
        const body = JSON.parse(String(init.body)) as {
          enable_web_search?: boolean
          web_search_scope?: string
          web_search_aggressiveness?: string
        }
        sentBodies.push(body)
        return Promise.resolve(jsonResponse({ assistant_content: 'x', error: null }))
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })
    vi.stubGlobal('fetch', fetchMock)

    renderChat()
    const toggle = await screen.findByRole('checkbox', { name: /WEB 検索を許可/ })
    expect(toggle).not.toBeChecked()

    fireEvent.change(screen.getByPlaceholderText('質問を入力…'), {
      target: { value: 'q1' },
    })
    await clickWhenEnabled('送信')
    await waitFor(() => {
      expect(sentBodies).toHaveLength(1)
    })
    expect(sentBodies[0]?.enable_web_search).toBe(false)
    expect(sentBodies[0]).not.toHaveProperty('web_search_scope')
    // 応答処理が終わるまでトグルは disabled のため、ここで待たないとクリックが無視されて
    // 2 通目が false のまま送られることがある（フレーク対策）
    await waitFor(() => {
      expect(toggle).not.toBeDisabled()
    })

    fireEvent.click(toggle)
    fireEvent.change(screen.getByPlaceholderText('質問を入力…'), {
      target: { value: 'q2' },
    })
    await clickWhenEnabled('送信')
    await waitFor(() => {
      expect(sentBodies).toHaveLength(2)
    })
    expect(sentBodies[1]?.enable_web_search).toBe(true)
    expect(sentBodies[1]?.web_search_scope).toBe('incidents')
    expect(sentBodies[1]?.web_search_aggressiveness).toBe('aggressive')
  })

  it('WEB 検索が利用不可（config 取得失敗含む）ならトグルを表示しない', async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url.endsWith('/api/vcenters')) {
        return Promise.resolve(jsonResponse([]))
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })
    vi.stubGlobal('fetch', fetchMock)

    renderChat()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalled()
    })
    expect(screen.queryByRole('checkbox', { name: /WEB 検索を許可/ })).toBeNull()
  })

  it('プレビュー時に変更した CPU・メモリの閾値を POST /api/chat/preview 本文へ送る', async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/api/vcenters')) {
        return Promise.resolve(jsonResponse([]))
      }
      if (url.endsWith('/api/chat/preview') && init?.method === 'POST') {
        const body = JSON.parse(String(init.body)) as {
          metric_threshold_cpu_pct?: number
          metric_threshold_memory_pct?: number
        }
        expect(body.metric_threshold_cpu_pct).toBe(81)
        expect(body.metric_threshold_memory_pct).toBe(82)
        return Promise.resolve(
          jsonResponse({
            context_block: 'ctx',
            conversation: [{ role: 'user', content: '質問' }],
          }),
        )
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })
    vi.stubGlobal('fetch', fetchMock)

    renderChat()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalled()
    })

    fireEvent.change(screen.getByRole('spinbutton', { name: 'CPU 使用率のしきい値（%）' }), {
      target: { value: '81' },
    })
    fireEvent.change(screen.getByRole('spinbutton', { name: 'メモリ使用率のしきい値（%）' }), {
      target: { value: '82' },
    })
    fireEvent.change(screen.getByPlaceholderText('質問を入力…'), {
      target: { value: '質問' },
    })
    await clickWhenEnabled('プレビュー')

    await waitFor(() => {
      const posts = fetchMock.mock.calls.filter(
        (c) => String(c[0]).endsWith('/api/chat/preview') && (c[1] as RequestInit)?.method === 'POST',
      )
      expect(posts.length).toBeGreaterThanOrEqual(1)
    })
  })

  it('送信とプレビューで期間コンテキスト本文のフィールド構成が一致する', async () => {
    let chatPayload: Record<string, unknown> | null = null
    let previewPayload: Record<string, unknown> | null = null

    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/api/vcenters')) {
        return Promise.resolve(
          jsonResponse([{ id: 'vc-1', name: 'vCenter 1' }]),
        )
      }
      if (url.endsWith('/api/chat/preview') && init?.method === 'POST') {
        previewPayload = JSON.parse(String(init.body)) as Record<string, unknown>
        return Promise.resolve(
          jsonResponse({
            context_block: 'ctx',
            conversation: [{ role: 'user', content: '質問' }],
          }),
        )
      }
      if (url.endsWith('/api/chat') && init?.method === 'POST') {
        chatPayload = JSON.parse(String(init.body)) as Record<string, unknown>
        return Promise.resolve(jsonResponse({ assistant_content: 'ok', error: null }))
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })
    vi.stubGlobal('fetch', fetchMock)

    renderChat()
    // 選択肢が届く前に選ぶと値は '' のままで、vCenter の項目を比べないまま通ってしまう。
    await waitFor(() => expect(screen.getByRole('option', { name: 'vCenter 1' })).toBeInTheDocument())

    fireEvent.change(screen.getByLabelText('vCenter'), { target: { value: 'vc-1' } })
    fireEvent.click(screen.getByRole('checkbox', { name: /^CPU 使用率$/ }))
    fireEvent.click(screen.getByRole('checkbox', { name: /^ネットワーク IO$/ }))
    fireEvent.change(screen.getByRole('spinbutton', { name: 'CPU 使用率のしきい値（%）' }), {
      target: { value: '91' },
    })
    fireEvent.change(screen.getByRole('spinbutton', { name: 'メモリ使用率のしきい値（%）' }), {
      target: { value: '77' },
    })

    fireEvent.change(screen.getByPlaceholderText('質問を入力…'), {
      target: { value: '質問' },
    })
    await clickWhenEnabled('送信')
    await waitFor(() => {
      expect(chatPayload).not.toBeNull()
    })

    fireEvent.change(screen.getByPlaceholderText('質問を入力…'), {
      target: { value: '質問' },
    })
    await clickWhenEnabled('プレビュー')
    await waitFor(() => {
      expect(previewPayload).not.toBeNull()
    })

    expect(chatPayload).not.toBeNull()
    expect(previewPayload).not.toBeNull()
    if (!chatPayload || !previewPayload) {
      throw new Error('送信またはプレビューの本文が取得できませんでした')
    }
    expect(chatPayload.vcenter_id).toBe('vc-1')
    expect(readPeriodContextPayloadFields(chatPayload)).toEqual(
      readPeriodContextPayloadFields(previewPayload),
    )
  })

  it('閾値の空入力や範囲外入力は API 本文へ反映しない', async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/api/vcenters')) {
        return Promise.resolve(jsonResponse([]))
      }
      if (url.endsWith('/api/chat') && init?.method === 'POST') {
        const body = JSON.parse(String(init.body)) as {
          metric_threshold_cpu_pct?: number
          metric_threshold_memory_pct?: number
        }
        expect(body.metric_threshold_cpu_pct).toBe(80)
        expect(body.metric_threshold_memory_pct).toBe(85)
        return Promise.resolve(jsonResponse({ assistant_content: 'ok', error: null }))
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })
    vi.stubGlobal('fetch', fetchMock)

    renderChat()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalled()
    })

    const cpu = screen.getByRole('spinbutton', { name: 'CPU 使用率のしきい値（%）' })
    const memory = screen.getByRole('spinbutton', { name: 'メモリ使用率のしきい値（%）' })

    fireEvent.change(cpu, { target: { value: '' } })
    fireEvent.change(memory, { target: { value: '101' } })

    fireEvent.blur(cpu)
    fireEvent.blur(memory)

    fireEvent.change(screen.getByPlaceholderText('質問を入力…'), {
      target: { value: '閾値ガード確認' },
    })
    await clickWhenEnabled('送信')

    await waitFor(() => {
      expect(screen.getByText('ok')).toBeInTheDocument()
    })
  })

  describe('sessionStorage 永続化', () => {
    it('送信後にチャットパネル状態が sessionStorage に保存される', async () => {
      const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        if (url.endsWith('/api/vcenters')) {
          return Promise.resolve(jsonResponse([]))
        }
        if (url.endsWith('/api/chat') && init?.method === 'POST') {
          return Promise.resolve(
            jsonResponse({ assistant_content: '永続テスト回答', error: null }),
          )
        }
        return Promise.resolve(new Response('not found', { status: 404 }))
      })
      vi.stubGlobal('fetch', fetchMock)

      renderChat()
      await waitFor(() => {
        expect(fetchMock).toHaveBeenCalled()
      })

      fireEvent.change(screen.getByPlaceholderText('質問を入力…'), {
        target: { value: '永続テスト質問' },
      })
      await clickWhenEnabled('送信')

      await waitFor(() => {
        expect(screen.getByText('永続テスト回答')).toBeInTheDocument()
      })

      await waitFor(() => {
        const raw = sessionStorage.getItem(CHAT_PANEL_STORAGE_KEY)
        expect(raw).toBeTruthy()
        const snap = JSON.parse(String(raw)) as { messages: { role: string; content: string }[] }
        const lastTwo = snap.messages.slice(-2)
        expect(lastTwo.length).toBe(2)
        expect(lastTwo[0]?.role).toBe('user')
        expect(lastTwo[0]?.content).toBe('永続テスト質問')
        expect(lastTwo[1]?.content).toContain('永続テスト回答')
      })
    })

    it('マウント時に保存済み会話を復元する', async () => {
      writeChatPanelSnapshot(
        chatStorageScope,
        {
          messages: [
            { role: 'user', content: '保存済み質問' },
            { role: 'assistant', content: '保存済み回答' },
          ],
          rangeParts: {
            fromDate: '2026-01-01',
            fromTime: '00:00',
            toDate: '2026-01-02',
            toTime: '23:59',
          },
          vcenterId: '',
          includePeriodMetricsCpu: false,
          includePeriodMetricsMemory: false,
          includePeriodMetricsDiskIo: false,
          includePeriodMetricsNetworkIo: false,
          draft: '',
        },
        200,
      )

      const fetchMock = vi.fn((input: RequestInfo | URL) => {
        const url = String(input)
        if (url.endsWith('/api/vcenters')) {
          return Promise.resolve(jsonResponse([]))
        }
        return Promise.resolve(new Response('not found', { status: 404 }))
      })
      vi.stubGlobal('fetch', fetchMock)

      renderChat()
      await waitFor(() => {
        expect(screen.getByText('保存済み回答')).toBeInTheDocument()
      })
      expect(screen.getByText('保存済み質問')).toBeInTheDocument()
    })

    it('会話をクリアでストレージキーが削除される', async () => {
      writeChatPanelSnapshot(
        chatStorageScope,
        {
          messages: [{ role: 'user', content: 'x' }],
          rangeParts: {
            fromDate: '2026-01-01',
            fromTime: '00:00',
            toDate: '2026-01-02',
            toTime: '23:59',
          },
          vcenterId: '',
          includePeriodMetricsCpu: false,
          includePeriodMetricsMemory: false,
          includePeriodMetricsDiskIo: false,
          includePeriodMetricsNetworkIo: false,
          draft: '',
        },
        200,
      )

      const fetchMock = vi.fn((input: RequestInfo | URL) => {
        const url = String(input)
        if (url.endsWith('/api/vcenters')) {
          return Promise.resolve(jsonResponse([]))
        }
        return Promise.resolve(new Response('not found', { status: 404 }))
      })
      vi.stubGlobal('fetch', fetchMock)

      renderChat()
      await waitFor(() => {
        expect(screen.getByText('x')).toBeInTheDocument()
      })

      fireEvent.click(screen.getByRole('button', { name: '会話をクリア' }))
      await answerConfirm('クリアする', '会話のクリア')

      await waitFor(() => {
        expect(sessionStorage.getItem(CHAT_PANEL_STORAGE_KEY)).toBeNull()
      })
    })
  })

  describe('メッセージリストの追従スクロール', () => {
    beforeAll(() => {
      const style = document.createElement('style')
      style.dataset.testChatScroll = '1'
      style.textContent = `.chat-panel__messages { position: relative; }`
      document.head.appendChild(style)
    })

    afterAll(() => {
      document.querySelector('style[data-test-chat-scroll="1"]')?.remove()
    })

    it('最下部付近にいるとき LLM 応答後に最新アシスタント先頭付近までスクロールする', async () => {
      let bumpScrollHeight: ((h: number) => void) | null = null

      const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        if (url.endsWith('/api/vcenters')) {
          return Promise.resolve(jsonResponse([]))
        }
        if (url.endsWith('/api/chat') && init?.method === 'POST') {
          bumpScrollHeight?.(1200)
          return Promise.resolve(
            jsonResponse({ assistant_content: 'モック回答', error: null }),
          )
        }
        return Promise.resolve(new Response('not found', { status: 404 }))
      })
      vi.stubGlobal('fetch', fetchMock)

      renderChat()
      await waitFor(() => {
        expect(fetchMock).toHaveBeenCalled()
      })

      const listEl = messagesListElement()
      const { getScrollTop, setScrollHeight } = attachScrollableMessagesListMock(listEl, {
        scrollHeight: 1000,
        clientHeight: 200,
        scrollTop: 800,
      })
      bumpScrollHeight = setScrollHeight
      fireEvent.scroll(listEl)

      fireEvent.change(screen.getByPlaceholderText('質問を入力…'), {
        target: { value: 'テスト質問' },
      })
      await clickWhenEnabled('送信')

      await waitFor(() => {
        expect(screen.getByText('モック回答')).toBeInTheDocument()
      })

      const lastAssistant = screen.getByText('モック回答').closest('li')
      expect(lastAssistant).toBeInstanceOf(HTMLElement)
      const childTop = (lastAssistant as HTMLElement).offsetTop
      expect(getScrollTop()).toBe(
        computeScrollTopToShowChildAtListTop({
          childOffsetTop: childTop,
          scrollHeight: 1200,
          clientHeight: 200,
          marginPx: CHAT_ASSISTANT_MESSAGE_LIST_TOP_MARGIN_PX,
        }),
      )
    })

    it('上にスクロールして履歴を見ているときは LLM 応答後もスクロール位置を変えない', async () => {
      let bumpScrollHeight: ((h: number) => void) | null = null
      const assignedScrollTops: number[] = []

      const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        if (url.endsWith('/api/vcenters')) {
          return Promise.resolve(jsonResponse([]))
        }
        if (url.endsWith('/api/chat') && init?.method === 'POST') {
          bumpScrollHeight?.(1200)
          return Promise.resolve(
            jsonResponse({ assistant_content: '下の返答', error: null }),
          )
        }
        return Promise.resolve(new Response('not found', { status: 404 }))
      })
      vi.stubGlobal('fetch', fetchMock)

      renderChat()
      await waitFor(() => {
        expect(fetchMock).toHaveBeenCalled()
      })

      const listEl = messagesListElement()
      const { getScrollTop, setScrollHeight } = attachScrollableMessagesListMock(
        listEl,
        {
          scrollHeight: 1000,
          clientHeight: 200,
          scrollTop: 0,
        },
        {
          onScrollTopSet: (v) => {
            assignedScrollTops.push(v)
          },
        },
      )
      bumpScrollHeight = setScrollHeight
      fireEvent.scroll(listEl)

      fireEvent.change(screen.getByPlaceholderText('質問を入力…'), {
        target: { value: '質問' },
      })
      await clickWhenEnabled('送信')

      await waitFor(() => {
        expect(screen.getByText('下の返答')).toBeInTheDocument()
      })

      expect(getScrollTop()).toBe(0)
      const maxScroll = 1200 - 200
      const lastAssistant = screen.getByText('下の返答').closest('li')
      expect(lastAssistant).toBeInstanceOf(HTMLElement)
      const alignTop = computeScrollTopToShowChildAtListTop({
        childOffsetTop: (lastAssistant as HTMLElement).offsetTop,
        scrollHeight: 1200,
        clientHeight: 200,
        marginPx: CHAT_ASSISTANT_MESSAGE_LIST_TOP_MARGIN_PX,
      })
      expect(assignedScrollTops).not.toContain(maxScroll)
      expect(assignedScrollTops).not.toContain(alignTop)
    })
  })

  it('プレビュー取得後もインシデント統合タイムラインをインライン表示しない', async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/api/vcenters')) {
        return Promise.resolve(jsonResponse([]))
      }
      if (url.endsWith('/api/chat/preview') && init?.method === 'POST') {
        return Promise.resolve(
          jsonResponse({
            context_block: 'ctx',
            conversation: [{ role: 'user', content: '質問 __LM_HOST_001__' }],
            incident_timeline: {
              columns: [
                {
                  timestamp_utc: '2026-05-07T00:00:00Z',
                  items: [
                    { timestamp_utc: '2026-05-07T00:00:00Z', kind: 'event', title: 'イベント' },
                    { timestamp_utc: '2026-05-07T00:00:00Z', kind: 'alert', title: 'アラート' },
                  ],
                  visible_items: [{ timestamp_utc: '2026-05-07T00:00:00Z', kind: 'alert', title: 'アラート' }],
                  hidden_count: 1,
                },
              ],
            },
          }),
        )
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })
    vi.stubGlobal('fetch', fetchMock)

    renderChat()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalled()
    })

    fireEvent.change(screen.getByPlaceholderText('質問を入力…'), {
      target: { value: '質問' },
    })
    await clickWhenEnabled('プレビュー')

    await waitFor(() => {
      expect(screen.getByText('プロンプトプレビュー')).toBeInTheDocument()
    })
    expect(screen.queryByText('インシデント統合タイムライン')).not.toBeInTheDocument()
    expect(screen.queryByText('アラート')).not.toBeInTheDocument()
    const highlight = screen.getByText('__LM_HOST_001__')
    expect(highlight.style.backgroundColor).toBe('var(--color-primary-fill)')
    expect(highlight.style.color).toBe('var(--color-on-primary)')
  })

  it('モーダルを閉じるとプレビューだけ閉じ、タイムラインは引き続きインライン表示されない', async () => {
    // 負荷が高いと、見出しが描かれてから showModal の effect が走るまでに「閉じる」を押せてしまう。
    // 開く前の close() は close イベントを起こさないので、開かないままでも閉じることを確かめる。
    const noShowModal = vi.spyOn(HTMLDialogElement.prototype, 'showModal').mockImplementation(() => {})
    onTestFinished(() => noShowModal.mockRestore())
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/api/vcenters')) {
        return Promise.resolve(jsonResponse([]))
      }
      if (url.endsWith('/api/chat/preview') && init?.method === 'POST') {
        return Promise.resolve(
          jsonResponse({
            context_block: 'ctx',
            conversation: [{ role: 'user', content: '質問' }],
            incident_timeline: {
              columns: [
                {
                  timestamp_utc: '2026-05-07T00:00:00Z',
                  items: [{ timestamp_utc: '2026-05-07T00:00:00Z', kind: 'alert', title: '重大アラート' }],
                  visible_items: [{ timestamp_utc: '2026-05-07T00:00:00Z', kind: 'alert', title: '重大アラート' }],
                  hidden_count: 0,
                },
              ],
            },
          }),
        )
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })
    vi.stubGlobal('fetch', fetchMock)

    renderChat()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalled()
    })

    fireEvent.change(screen.getByPlaceholderText('質問を入力…'), {
      target: { value: '質問' },
    })
    await clickWhenEnabled('プレビュー')

    await waitFor(() => {
      expect(screen.getByText('プロンプトプレビュー')).toBeInTheDocument()
    })

    expect(document.querySelector('dialog')?.open).toBe(false)
    fireEvent.click(screen.getByLabelText('閉じる'))

    await waitFor(() => {
      expect(screen.queryByText('プロンプトプレビュー')).not.toBeInTheDocument()
    })
    expect(screen.queryByText('インシデント統合タイムライン')).not.toBeInTheDocument()
    expect(screen.queryByText('重大アラート')).not.toBeInTheDocument()
  })

  describe('ファイル添付', () => {
    /** 添付ができる構成（画像対応・上限あり）を返す /api/config のモック。 */
    function attachmentFetchMock(
      onChatPost: (body: Record<string, unknown>) => Response,
      config: Record<string, unknown> = {},
    ) {
      return vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        if (url.endsWith('/api/vcenters')) {
          return Promise.resolve(jsonResponse([]))
        }
        if (url.endsWith('/api/config')) {
          // 負荷が高いと、設定は /api/vcenters より遅れて届く。その順番をいつも再現する。
          return new Promise<Response>((resolve) =>
            setTimeout(
              () =>
                resolve(
                  jsonResponse({
                    chat_web_search_available: false,
                    chat_attachment_images_available: true,
                    chat_attachment_max_files: 4,
                    chat_attachment_max_file_bytes: 10 * 1024 * 1024,
                    chat_attachment_max_text_chars: 100_000,
                    ...config,
                  }),
                ),
              50,
            ),
          )
        }
        if (url.endsWith('/api/chat') && init?.method === 'POST') {
          return Promise.resolve(onChatPost(JSON.parse(String(init.body))))
        }
        return Promise.resolve(new Response('not found', { status: 404 }))
      })
    }

    /** attachmentFetchMock の設定（4 件まで。既定の 5 件と違う）が画面に反映されるまで待つ。 */
    async function waitForAttachmentConfig() {
      await waitFor(() => expect(screen.getByText(/画像を 4 件/)).toBeInTheDocument())
    }

    function selectFiles(files: File[]) {
      const input = document.querySelector<HTMLInputElement>('.chat-panel__attachment-input')
      if (!input) throw new Error('添付の file input が見つかりません')
      fireEvent.change(input, { target: { files } })
    }

    it('見えないファイル入力は Tab と読み上げの対象から外し、操作は「ファイルを添付」に一本化する（Issue #516）', async () => {
      vi.stubGlobal('fetch', attachmentFetchMock(() => jsonResponse({ assistant_content: 'モック回答', error: null })))
      renderChat()
      await waitForAttachmentConfig()
      const input = document.querySelector<HTMLInputElement>('.chat-panel__attachment-input')!
      expect(input).toHaveAttribute('tabindex', '-1')
      expect(input).toHaveAttribute('aria-hidden', 'true')
      const click = vi.spyOn(input, 'click').mockImplementation(() => {})
      fireEvent.click(screen.getByRole('button', { name: /ファイルを添付/ }))
      expect(click).toHaveBeenCalledTimes(1)
    })

    it('テキストファイルを添付して送信すると attachments が POST され、送信後にクリアされる', async () => {
      const bodies: Record<string, unknown>[] = []
      const fetchMock = attachmentFetchMock((body) => {
        bodies.push(body)
        return jsonResponse({ assistant_content: 'モック回答', error: null })
      })
      vi.stubGlobal('fetch', fetchMock)

      renderChat()
      await waitFor(() => expect(fetchMock).toHaveBeenCalled())

      selectFiles([new File(['kernel panic'], 'vmkernel.log', { type: 'text/plain' })])
      // 読み取り完了（サイズ表示に変わる）まで待つ
      await waitFor(() => {
        expect(screen.getByText('12B')).toBeInTheDocument()
      })

      fireEvent.change(screen.getByPlaceholderText('質問を入力…'), {
        target: { value: 'このログは？' },
      })
      await clickWhenEnabled('送信')

      await waitFor(() => expect(bodies.length).toBe(1))
      const attachments = bodies[0].attachments as Record<string, unknown>[]
      expect(attachments).toEqual([
        {
          kind: 'text',
          filename: 'vmkernel.log',
          media_type: 'text/plain',
          text: 'kernel panic',
          truncated: false,
        },
      ])

      // 添付は送信したターン限り
      await waitFor(() => {
        expect(screen.getByText('添付 1 件: vmkernel.log')).toBeInTheDocument()
      })
      expect(
        document.querySelector('.chat-panel__attachment-list'),
      ).not.toBeInTheDocument()
    })

    it('画像を添付すると匿名化されない旨を警告する', async () => {
      const fetchMock = attachmentFetchMock(() =>
        jsonResponse({ assistant_content: 'ok', error: null }),
      )
      vi.stubGlobal('fetch', fetchMock)

      renderChat()
      // 画像を受け付けるかは /api/config で決まる。反映前に選ぶと、対応外としてはじかれる。
      await waitForAttachmentConfig()

      selectFiles([new File(['x'], 'shot.png', { type: 'image/png' })])

      await waitFor(() => {
        expect(screen.getByText(/画像は匿名化されず/)).toBeInTheDocument()
      })
    })

    it('対応外の形式はエラーとして表示し、送信を止める', async () => {
      const onError = vi.fn()
      const bodies: Record<string, unknown>[] = []
      const fetchMock = attachmentFetchMock((body) => {
        bodies.push(body)
        return jsonResponse({ assistant_content: 'ok', error: null })
      })
      vi.stubGlobal('fetch', fetchMock)

      renderChat(onError)
      await waitFor(() => expect(fetchMock).toHaveBeenCalled())

      selectFiles([new File(['x'], 'manual.pdf', { type: 'application/pdf' })])
      await waitFor(() => {
        expect(screen.getByText(/対応していない形式です/)).toBeInTheDocument()
      })

      fireEvent.change(screen.getByPlaceholderText('質問を入力…'), {
        target: { value: '見て' },
      })
      await clickWhenEnabled('送信')

      await waitFor(() => {
        expect(onError).toHaveBeenCalledWith(expect.stringContaining('添付ファイル'))
      })
      expect(bodies).toHaveLength(0)
    })

    it('添付を外せる', async () => {
      const fetchMock = attachmentFetchMock(() =>
        jsonResponse({ assistant_content: 'ok', error: null }),
      )
      vi.stubGlobal('fetch', fetchMock)

      renderChat()
      await waitFor(() => expect(fetchMock).toHaveBeenCalled())

      selectFiles([new File(['x'], 'a.log', { type: 'text/plain' })])
      await waitFor(() => expect(screen.getByText('a.log')).toBeInTheDocument())

      fireEvent.click(screen.getByRole('button', { name: '添付「a.log」を外す' }))
      await waitFor(() => expect(screen.queryByText('a.log')).not.toBeInTheDocument())
    })

    it('添付が無効化された構成では添付欄を出さない', async () => {
      const fetchMock = attachmentFetchMock(
        () => jsonResponse({ assistant_content: 'ok', error: null }),
        { chat_attachment_max_files: 0 },
      )
      vi.stubGlobal('fetch', fetchMock)

      renderChat()
      await waitFor(() => expect(fetchMock).toHaveBeenCalled())

      await waitFor(() => {
        expect(screen.queryByRole('button', { name: /ファイルを添付/ })).not.toBeInTheDocument()
      })
    })
  })
  },
)
