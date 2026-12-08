/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { AUTH_DISABLED_ME, AuthContext } from '../../auth/authContext'
import { TimeZoneProvider } from '../../datetime/TimeZoneProvider'
import { DISPLAY_TIME_ZONE_STORAGE_KEY } from '../../datetime/timeZoneStorage'
import type { ChatHandoffInput } from '../../hooks/chatHandoff'
import { publishTimelineConditionShare } from '../../hooks/timelineConditionShare'
import { ChatMaxStoredMessagesProvider } from '../../preferences/ChatMaxStoredMessagesProvider'
import { ChatSamplePromptsProvider } from '../../preferences/ChatSamplePromptsProvider'
import { ChatWebSearchPrefsProvider } from '../../preferences/ChatWebSearchPrefsProvider'
import {
  activateChatScope,
  AUTH_DISABLED_CHAT_OWNER,
  CHAT_PANEL_STORAGE_KEY,
  type ChatStorageScope,
} from '../../preferences/chatPanelStorage'
import { ChatPanel } from './ChatPanel'

const VC = '11111111-1111-4111-8111-111111111111'
const shared = {
  from: '2026-12-08T01:00:15.250Z',
  to: '2026-12-08T01:30:45.750Z',
  vcenterId: VC,
  entity: 'esx-01',
  entityMoid: 'host-1',
  anchor: '2026-12-08T01:15:00.000Z',
}

let scope: ChatStorageScope | null
const chatPosts: Record<string, unknown>[] = []
const jsonResponse = (data: unknown) => new Response(JSON.stringify(data), { status: 200, headers: { 'Content-Type': 'application/json' } })

function show(handoff: ChatHandoffInput | null = null) {
  return render(
    <TimeZoneProvider>
      <ChatMaxStoredMessagesProvider>
        <ChatWebSearchPrefsProvider>
          <ChatSamplePromptsProvider>
            <AuthContext.Provider value={{ me: AUTH_DISABLED_ME, chatStorageScope: scope, hasRole: () => true, logout: async () => {}, refresh: async () => {} }}>
              <ChatPanel onError={vi.fn()} handoff={handoff} onHandoffApplied={vi.fn()} />
            </AuthContext.Provider>
          </ChatSamplePromptsProvider>
        </ChatWebSearchPrefsProvider>
      </ChatMaxStoredMessagesProvider>
    </TimeZoneProvider>,
  )
}

const button = () => screen.getByRole('button', { name: 'タイムラインの条件を使う' })

beforeEach(() => {
  scope = activateChatScope(AUTH_DISABLED_CHAT_OWNER)
  sessionStorage.removeItem(CHAT_PANEL_STORAGE_KEY)
  localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'UTC')
  chatPosts.length = 0
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url.endsWith('/api/vcenters')) return Promise.resolve(jsonResponse([{ id: VC, name: 'vc-main' }]))
    if (url.endsWith('/api/chat') && init?.method === 'POST') {
      chatPosts.push(JSON.parse(String(init.body)) as Record<string, unknown>)
      return Promise.resolve(jsonResponse({ assistant_content: 'x', error: null }))
    }
    return Promise.resolve(new Response('not found', { status: 404 }))
  }))
})

afterEach(() => {
  activateChatScope(null)
  vi.unstubAllGlobals()
  localStorage.removeItem(DISPLAY_TIME_ZONE_STORAGE_KEY)
  sessionStorage.removeItem(CHAT_PANEL_STORAGE_KEY)
})

describe('チャット: タイムラインの条件を使う（Issue #549）', () => {
  it('タイムラインを読み込んでいなければ押せない。保存結果の表示中も押せない', async () => {
    show()
    expect(button()).toBeDisabled()
    expect(button()).toHaveAccessibleDescription('タイムラインを読み込むと使えます')
    act(() => publishTimelineConditionShare({ status: 'saved' }))
    expect(button()).toHaveAccessibleDescription('タイムラインは保存結果の表示中です')
  })

  it('押すと期間と vCenter を写し、送る期間は秒・ミリ秒まで一致する。自動で送らず、対象と起点は写さないと知らせる', async () => {
    localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'Asia/Kolkata')
    show()
    await waitFor(() => expect(screen.getByRole('option', { name: 'vc-main' })).toBeInTheDocument())
    act(() => publishTimelineConditionShare({ status: 'loaded', condition: shared }))
    fireEvent.click(button())
    expect(screen.getByLabelText('開始日')).toHaveValue('2026-12-08')
    expect(screen.getByLabelText('開始時刻')).toHaveValue('06:30')
    expect(screen.getByLabelText('終了時刻')).toHaveValue('07:00')
    expect(screen.getByRole('combobox', { name: /vCenter/ })).toHaveValue(VC)
    expect(document.querySelector('[aria-live="polite"]')).toHaveTextContent(
      'タイムラインの条件を写しました（期間・vCenter）。対象・起点はこのタブでは使えないため写していません。',
    )
    await new Promise((r) => setTimeout(r, 30))
    expect(chatPosts).toHaveLength(0)
    fireEvent.change(screen.getByPlaceholderText('質問を入力…'), { target: { value: 'q' } })
    fireEvent.click(screen.getByRole('button', { name: '送信' }))
    await waitFor(() => expect(chatPosts).toHaveLength(1))
    expect(chatPosts[0]).toMatchObject({ from: shared.from, to: shared.to, vcenter_id: VC })
  })

  it('押さなければ、タイムラインの条件が変わってもチャットの条件は変わらない', async () => {
    show()
    await waitFor(() => expect(screen.getByRole('option', { name: 'vc-main' })).toBeInTheDocument())
    const before = (screen.getByLabelText('開始時刻') as HTMLInputElement).value
    act(() => publishTimelineConditionShare({ status: 'loaded', condition: shared }))
    expect(screen.getByLabelText('開始時刻')).toHaveValue(before)
    expect(screen.getByRole('combobox', { name: /vCenter/ })).toHaveValue('')
  })

  it('タイムラインからの引き継ぎの注記が出ていれば閉じ、知らせを重ねない', async () => {
    show({ focus: { from: shared.from, to: shared.to, vcenterId: VC, narrowedBy: [], fromSavedSnapshot: false }, nonce: 1 })
    expect(await screen.findByRole('note', { name: 'タイムラインからの引き継ぎ' })).toBeInTheDocument()
    act(() => publishTimelineConditionShare({ status: 'loaded', condition: { ...shared, entity: '', entityMoid: null, anchor: null } }))
    fireEvent.click(button())
    expect(screen.queryByRole('note', { name: 'タイムラインからの引き継ぎ' })).not.toBeInTheDocument()
    expect(document.querySelector('[aria-live="polite"]')).toHaveTextContent('タイムラインの条件を写しました（期間・vCenter）。')
  })
})
