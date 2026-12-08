/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { apiGet } from '../api'
import { publishTimelineConditionShare, useTimelineConditionShare } from '../hooks/timelineConditionShare'
import { activateChatScope } from '../preferences/chatPanelStorage'
import { AuthGate } from './AuthGate'
import { useAuth } from './useAuth'

/** 前の利用者のタイムラインの条件を、ログアウト・利用者の切り替えの後に残さない（Issue #549 のレビュー 1）。 */
const ALICE = {
  auth_enabled: true, username: 'alice', display_name: 'Alice', role: 'admin', realm: 'local',
  can_change_password: true, principal_id: 'alice:1',
}
const BOB = { ...ALICE, username: 'bob', display_name: 'Bob', principal_id: 'bob:1' }
const LOCAL_ONLY = { auth_enabled: true, realms: [{ id: 'local', name: 'ローカル', kind: 'local' }] }
const LOADED = {
  status: 'loaded' as const,
  condition: { from: '2026-12-08T01:00:00.000Z', to: '2026-12-08T02:00:00.000Z', vcenterId: 'vc-a', entity: 'esx-a', entityMoid: null, anchor: null },
}

const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } })

function ShareStatus() {
  return <p data-testid="share">{useTimelineConditionShare().status}</p>
}

function Probe() {
  const { me, logout, refresh } = useAuth()
  return (
    <div>
      <p>ようこそ {me.username}</p>
      <button type="button" onClick={() => void logout()}>出る</button>
      <button type="button" onClick={() => void refresh()}>照合</button>
      <button type="button" onClick={() => void apiGet('/api/protected').catch(() => {})}>保護された API</button>
    </div>
  )
}

function show(handler: (url: string) => Response) {
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => Promise.resolve(handler(String(input)))))
  render(
    <>
      <ShareStatus />
      <AuthGate><Probe /></AuthGate>
    </>,
  )
}

const share = () => screen.getByTestId('share')

afterEach(() => {
  activateChatScope(null)
  vi.unstubAllGlobals()
})

describe('AuthGate とタイムラインの条件の受け渡し', () => {
  it('ログアウトすると、タイムラインの条件を未読み込みに戻す', async () => {
    show((url) => {
      if (url === '/api/auth/me') return json(ALICE)
      if (url === '/api/auth/realms') return json(LOCAL_ONLY)
      if (url === '/api/auth/logout') return new Response(null, { status: 204 })
      return json({}, 404)
    })
    await screen.findByText('ようこそ alice')
    act(() => publishTimelineConditionShare(LOADED))
    expect(share()).toHaveTextContent('loaded')
    fireEvent.click(screen.getByRole('button', { name: '出る' }))
    expect(await screen.findByLabelText('ユーザー名')).toBeInTheDocument()
    expect(share()).toHaveTextContent('none')
  })

  it('別の利用者に切り替わると、タイムラインの条件を未読み込みに戻す', async () => {
    let me = ALICE
    show((url) => (url === '/api/auth/me' ? json(me) : json({}, 404)))
    await screen.findByText('ようこそ alice')
    act(() => publishTimelineConditionShare(LOADED))
    me = BOB
    fireEvent.click(screen.getByRole('button', { name: '照合' }))
    expect(await screen.findByText('ようこそ bob')).toBeInTheDocument()
    expect(share()).toHaveTextContent('none')
  })

  it('同じ利用者の照合では、タイムラインの条件を残す', async () => {
    show((url) => (url === '/api/auth/me' ? json(ALICE) : json({}, 404)))
    await screen.findByText('ようこそ alice')
    act(() => publishTimelineConditionShare(LOADED))
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '照合' }))
    })
    expect(screen.getByText('ようこそ alice')).toBeInTheDocument()
    expect(share()).toHaveTextContent('loaded')
  })
})
