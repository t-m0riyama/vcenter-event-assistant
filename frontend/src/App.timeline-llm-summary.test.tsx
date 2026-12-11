/**
 * @vitest-environment happy-dom
 */
import { render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Me, Role } from './api/schemas'
import { AuthContext } from './auth/authContext'
import { roleAtLeast } from './auth/roles'

vi.mock('./panels/metrics/MetricsPanel', () => ({ MetricsPanel: () => <div /> }))
vi.mock('./panels/chat/ChatPanel', () => ({ ChatPanel: () => <div /> }))

import App from './App'
import { INCIDENT_LIST } from './test/incidentFixtures'
import { emptyViewResponse, jsonResponse } from './test/timelineViewFixtures'

const SECTION = 'LLM で要約'
const urls: string[] = []

function renderAs(role: Role) {
  const me: Me = { auth_enabled: true, username: `${role}-user`, display_name: null, role, realm: 'local', can_change_password: true }
  return render(
    <AuthContext.Provider value={{ me, hasRole: (r) => roleAtLeast(me.role, r), logout: async () => {}, refresh: async () => {} }}>
      <App />
    </AuthContext.Provider>,
  )
}

/** 区画が読むインシデントの一覧（解決済みも含める問い合わせ）か、プレビューの要求か。 */
/** `GET /config` が時間切れのキーを返すか（古いサーバーは返さない）。 */
let timeoutKey = true
const sectionRequests = () => urls.filter((url) => url.includes('/llm-texts') || (url.includes('/api/incidents?') && url.includes('status=resolved')))

describe('App: タイムラインの LLM の要約の区画（Issue #555 の PR E1）', () => {
  beforeEach(() => {
    timeoutKey = true
    localStorage.clear()
    urls.length = 0
    window.history.replaceState(null, '', '/#/timeline')
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      urls.push(url)
      if (url.includes('/api/config')) {
        return Promise.resolve(jsonResponse({
          event_retention_days: 7, metric_retention_days: 7, perf_sample_interval_seconds: 300,
          incident_llm_summary_enabled: true, incident_llm_summary_available: true,
          ...(timeoutKey && { incident_llm_summary_timeout_seconds: 120 }),
        }))
      }
      if (url.endsWith('/api/incident-timeline/view') && init?.method === 'POST') return Promise.resolve(jsonResponse(emptyViewResponse()))
      if (url.includes('/api/incidents?')) return Promise.resolve(jsonResponse(INCIDENT_LIST))
      return Promise.resolve(jsonResponse([]))
    }))
  })
  afterEach(() => vi.unstubAllGlobals())

  it('operator には区画を出し、インシデントの一覧を読む', async () => {
    renderAs('operator')
    expect(await screen.findByRole('region', { name: SECTION }, { timeout: 10_000 })).toBeInTheDocument()
    // 区画が出てから一覧を読む要求が出るまでに間があるので、待つ（負荷が高いと 1 回落ちた）。
    await waitFor(() => expect(sectionRequests().length).toBeGreaterThan(0), { timeout: 10_000 })
  })

  it('時間切れのキーを返さないサーバーでは、operator にも区画を出さない', async () => {
    timeoutKey = false
    renderAs('operator')
    await screen.findByText(/読み込んだ期間/, {}, { timeout: 10_000 })
    expect(screen.queryByRole('region', { name: SECTION })).toBeNull()
    expect(sectionRequests()).toEqual([])
  })

  it('viewer には区画を出さず、一覧もプレビューも要求しない', async () => {
    renderAs('viewer')
    await screen.findByText(/読み込んだ期間/, {}, { timeout: 10_000 })
    expect(screen.queryByRole('region', { name: SECTION })).toBeNull()
    expect(sectionRequests()).toEqual([])
  })
})
