/**
 * @vitest-environment happy-dom
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

vi.mock('./panels/metrics/MetricsPanel', () => ({ MetricsPanel: () => <div /> }))
vi.mock('./panels/chat/ChatPanel', () => ({ ChatPanel: () => <div /> }))

import App from './App'
import { AT, SNAPSHOT_ID } from './test/incidentFixtures'
import { emptyViewResponse, jsonResponse } from './test/timelineViewFixtures'
// 遅延読み込みを先に済ませる。全体を並べて流すと描画に 1 秒以上かかることがあるので、区画の待ちも長くする
import './panels/timeline/TimelinePanel'

const alert = (id: number) => ({
  id, rule_id: 1, rule_name: 'CPU', rule_type: 'metric_threshold', alert_level: 'warning', state: 'firing', context_key: `host-${id}`,
  notified_at: AT, occurred_at: AT, channel: 'email', success: true, error_message: null, delivery_status: 'succeeded',
  attempt_count: 1, last_attempt_at: null, next_attempt_at: null, can_resolve: false,
  evidence_snapshot_id: SNAPSHOT_ID, evidence_status: 'complete', evidence_reason: null, evidence_saved: true, evidence_linkable: true,
})
const range = { from: '2026-03-22T00:00:00Z', to: '2026-03-22T01:00:00Z' }

beforeEach(() => {
  localStorage.clear()
  window.history.replaceState(null, '', '/#/alerts')
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const { pathname } = new URL(String(input), location.href)
    if (pathname === '/api/alerts/history') return jsonResponse({ items: [alert(41), alert(42)], total: 2 })
    if (pathname === '/api/config') return jsonResponse({ event_retention_days: 7, metric_retention_days: 7, perf_sample_interval_seconds: 300 })
    if (pathname === '/api/incident-timeline/view') return jsonResponse(emptyViewResponse())
    if (pathname.endsWith(`${SNAPSHOT_ID}/evidence`)) return jsonResponse({
      snapshot_id: SNAPSHOT_ID, capture_status: 'complete', capture_error: null, fired_at: AT, captured_at: AT, has_material: true,
      lines: ['- 材料の状態: 集めました。'], running_tasks: null, entity_states: null,
    })
    if (pathname.endsWith(SNAPSHOT_ID)) return jsonResponse({
      snapshot_id: SNAPSHOT_ID, ...range, timestamp_utc: AT, operator_note: 'CPU の発火', build_request_payload: range,
      view_request: null, has_result: false, result: null,
    })
    return jsonResponse([])
  }))
})
afterEach(() => vi.unstubAllGlobals())

it('通知履歴の「発火時の材料」からタイムラインの区画へ移り、「通知履歴に戻る」で同じ行のボタンへ戻る', async () => {
  render(<App />)
  const buttons = await screen.findAllByRole('button', { name: /^発火時の材料/ })
  for (let count = 1; count <= 2; count += 1) {
    fireEvent.click(buttons[1])
    const region = await screen.findByRole('region', { name: /^発火時の材料/ }, { timeout: 5_000 })
    expect(location.hash).toMatch(/^#\/timeline/)
    expect(await within(region).findByText('材料の状態: 集めました。')).toBeVisible()
    await waitFor(() => expect(within(region).getByRole('heading')).toHaveFocus())
    fireEvent.click(within(region).getByRole('button', { name: '通知履歴に戻る' }))
    await waitFor(() => expect(buttons[1]).toHaveFocus())
    expect(location.hash).toBe('#/alerts')
  }
  // 戻り先は 1 回で消す。後でタブから通知履歴へ入っても、前の行へフォーカスを移さない
  const tabs = within(document.querySelector<HTMLElement>('nav.tabs')!)
  for (const name of [/^概要/, /^通知履歴/]) {
    const tab = tabs.getByRole('button', { name })
    tab.focus()
    fireEvent.click(tab)
  }
  expect(location.hash).toBe('#/alerts')
  expect(tabs.getByRole('button', { name: /^通知履歴/ })).toHaveFocus()
}, 20_000)
